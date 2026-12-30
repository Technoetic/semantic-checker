"""A hierarchy without a quantity column: every line counts as 1 (category trees, org charts, charts of accounts).

Why: `quantity` was required and a constant was refused, so the plain table category(id, parent_id, name) could not be
connected at all. Without the key, qty is the number of ways from the ancestor to the descendant, and a repeated line is a
way of its own. The counterparts: an empty or constant name is still a mistake, a hierarchy with a quantity column gives
what it gave before, and a wrong closure row or a wrong direction of the tree is found.

TreeInOneTableTest runs the example of references/config.md ("A tree in one table") as it stands there, through every stage.
"""

import contextlib
import copy
import io
import json
import os
import random
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
import test_closure_oracle
from semantic_crosscheck import closure, closure_oracle, config, data_rules_eval, db, origin, ossie, stage_build
from semantic_crosscheck.config import Entity, Hierarchy
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError
from test_docs_quickstart import _prerequisites

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
CONFIG_MD = pgfixture.ROOT / "skills" / "semantic-crosscheck" / "references" / "config.md"
WITH_QUANTITY = 'quantity = "qty_per"\n'


def console(*argv) -> tuple[int, str]:
    with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
        code = sxc.main([*map(str, argv)])
    return code, said.getvalue()


class ConfigurationTest(unittest.TestCase):
    def load(self, quantity: str):
        self.assertEqual(DEMO.count(WITH_QUANTITY), 1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "crosscheck.toml"
            path.write_text(DEMO.replace(WITH_QUANTITY, quantity), encoding="utf-8", newline="\n")
            shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", Path(folder) / "gold")
            return config.load(path)

    def test_the_key_may_be_left_out(self):
        self.assertEqual(self.load("").hierarchies["has_component"].quantity, "")
        self.assertEqual(self.load(WITH_QUANTITY).hierarchies["has_component"].quantity, "qty_per")

    def test_an_empty_name_and_a_constant_are_refused(self):
        for value in ('""', '"1"', "1", "1.0", "true", '"Qty"', '"1 AS qty"'):
            with self.subTest(value=value), self.assertRaises(StageError) as refused:
                self.load(f"quantity = {value}\n")
            self.assertEqual(refused.exception.exit_code, EXIT_CONFIG)
            self.assertEqual(str(refused.exception), "crosscheck.toml [hierarchies.has_component.quantity]: must be the name "
                             "of a column (lower-case letters, digits and _); leave the key out when every line counts as 1. "
                             f"If the column has another name, {config._COLUMN_VIEW}")

    def test_no_other_part_takes_the_missing_name_for_a_column(self):
        """The columns that the fingerprint of the source data and the Ossie export name."""
        columns = {}
        for quantity in ("", WITH_QUANTITY):
            cfg = self.load(quantity)
            cfg.shapes = [s for s in cfg.shapes if s.path != "qty_per"]          # a rule that reads the column in any case
            fields = {f["name"] for f in ossie._dataset_fields(cfg, cfg.entities["bom_line"])}
            columns[quantity] = origin.configured_columns(cfg)["bom_line"], fields
        for without, named in zip(*columns.values()):
            self.assertEqual((named - without, without - named, "" in without), ({"qty_per"}, set(), False))


@unittest.skipUnless(pgfixture.available(), "set SXC_TEST_ADMIN_DSN to run integration tests")
class WaysPgTest(unittest.TestCase):
    """build and the independent re-calculation, on one table read with and without its quantity column."""

    # A has B twice; the diamond A-B-D and A-C-D; a root, and a line whose child is not filled in
    LINES = [("A", "B", 5), ("A", "B", 7), ("A", "C", 2), ("B", "D", 3), ("C", "D", None), (None, "A", 1), ("D", None, 1)]
    #        ancestor, descendant: shortest, longest, paths, qty
    WAYS = {("A", "B"): (1, 1, 1, 2), ("A", "C"): (1, 1, 1, 1), ("B", "D"): (1, 1, 1, 1), ("C", "D"): (1, 1, 1, 1),
            ("A", "D"): (2, 2, 2, 3)}
    SUMS = {("A", "B"): (1, 1, 1, 12), ("A", "C"): (1, 1, 1, 2), ("B", "D"): (1, 1, 1, 3), ("C", "D"): (1, 1, 1, None),
            ("A", "D"): (2, 2, 2, 36)}

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_ways", "clean", owner="xc_ways_owner", check="xc_ways_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        cls.conn = cls.fx.check_conn()
        cls.addClassCleanup(cls.conn.close)
        cls.admin = pgfixture._admin(cls.fx.name)
        cls.addClassCleanup(cls.admin.close)
        cls.admin.run("CREATE TABLE sxc_demo.link (parent text, child text, qty numeric)")
        cls.admin.run(f'GRANT SELECT ON sxc_demo.link TO "{cls.fx.check}"')
        cls.cfg = copy.deepcopy(config.load(pgfixture.DEMO_CONFIG))
        cls.cfg.entities["link"] = Entity("link", "sxc_demo.link", ["parent", "child"])

    def fill(self, lines) -> None:
        with db.write_tx(self.admin):
            self.admin.run("TRUNCATE sxc_demo.link")
            for p, c, q in lines:
                self.admin.run("INSERT INTO sxc_demo.link VALUES (:p, :c, CAST(:q AS numeric))", p=p, c=c,
                               q=None if q is None else str(q))

    def built(self, quantity: str, **more):
        """(closure rows, details of the checks by id) after build, with the re-calculation agreeing."""
        h = Hierarchy("ways", "link", "part", "parent", "child", quantity, **more)
        self.cfg.hierarchies = {"ways": h}
        with db.write_tx(self.conn):
            checks, _sql = closure.build(self.conn, self.cfg, h)
        self.assertEqual([c[1] for c in checks], ["pass"] * 2, checks)
        rows = self.conn.run("SELECT ancestor, descendant, min_depth, max_depth, path_count, qty FROM sxc_out.ways_closure")
        self.assertEqual(self.judged()[0], "pass", self.judged())
        return {(a, d): tuple(rest) for a, d, *rest in rows}, {c[0]: c[3] for c in checks}

    def judged(self):
        return closure_oracle.run(self.conn, self.cfg, self.cfg.hierarchies["ways"])

    def test_every_line_is_a_way(self):
        self.fill(self.LINES)
        rows, detail = self.built("")
        self.assertEqual(rows, self.WAYS)
        self.assertEqual({k: v for k, v in detail["closure:ways"].items() if k.startswith("null_") or k == "edges"},
                         {"edges": 4, "null_endpoint_lines": 2, "null_quantity_lines": 0, "null_quantity_edges": 0})
        rows, detail = self.built("qty")                    # the same table with its quantity gives what it gave before
        self.assertEqual(rows, self.SUMS)
        self.assertEqual((detail["closure:ways"]["null_quantity_lines"], detail["closure:ways"]["null_quantity_edges"]), (1, 1))
        self.assertEqual(detail["closure_apply:ways"]["merge"], {"insert": 0, "update": 5, "delete": 0})

    def test_a_wrong_closure_row_is_found(self):
        self.fill(self.LINES)
        for change, wrong in (("UPDATE sxc_out.ways_closure SET qty = 2 WHERE ancestor = 'A' AND descendant = 'D'", "mismatched_columns"),
                              ("DELETE FROM sxc_out.ways_closure WHERE ancestor = 'A' AND descendant = 'D'", "missing_pairs")):
            with self.subTest(change=change):
                self.built("")
                with db.write_tx(self.conn):
                    self.conn.run(change)
                status, detail = self.judged()
                self.assertEqual((status, detail[wrong]), ("fail", {"qty": 1} if wrong == "mismatched_columns" else 1), detail)

    def test_no_quantity_is_the_same_as_a_quantity_of_1(self):
        seen = {"rows": 0, "cycles": 0, "several": 0}
        for seed in range(5000, 5040):
            lines, _depth = test_closure_oracle.ReportModePropertyTest.graph(random.Random(seed))
            self.fill([(p, c, 1) for p, c, _q in lines])
            with self.subTest(seed=seed):
                ones, detail = self.built("qty", on_cycle="report")
                rows, _detail = self.built("", on_cycle="report")
                self.assertEqual(rows, ones)
            seen["rows"] += bool(rows)
            seen["cycles"] += bool(detail["closure:ways"].get("dropped_cycle_edges"))
            seen["several"] += any(r[3] != r[2] for r in rows.values())
        self.assertGreater(min(seen.values()), 5, seen)

    def test_build_says_nothing_about_quantities_that_nobody_named(self):
        self.fill(self.LINES)
        said = {}
        for quantity in ("", "qty"):
            self.built(quantity)
            res = Result("build")
            stage_build.build_closure(self.conn, self.cfg, self.cfg.hierarchies["ways"], res, [])
            said[quantity] = [line for line in res.not_proven if "quantity" in line]
        self.assertEqual(said[""], [])
        self.assertRegex(said["qty"][0], r"hierarchies\.ways: 1 line\(s\) of sxc_demo\.link have no quantity \(qty\)")


class LineSumsTest(unittest.TestCase):
    """The part of the Python evaluation of data rules that reads the lines of a hierarchy."""

    def test_without_a_quantity_the_lines_are_counted(self):
        rows = [{"p": "A", "c": "S", "q": 4}, {"p": "A", "c": "S", "q": 3}, {"p": "B", "c": "S", "q": 1}, {"p": None, "c": "S", "q": 1}]
        self.assertEqual(data_rules_eval._line_sums(rows, "p", "c", ""), {("A", "S"): 2, ("B", "S"): 1})
        self.assertEqual(data_rules_eval._line_sums(rows, "p", "c", "q"), {("A", "S"): 7, ("B", "S"): 1})


RULES = """version = 1

[[rule]]
id = "twins"
kind = "same_signature"
severity = "warning"
attrs = ["part_class"]
subject = "member"
  [[rule.example]]
  spec = "two items with the same parts, as often, are probably one item"
  rows.item = [{ item = "A", part_class = "F" }, { item = "B", part_class = "F" }, { item = "C", part_class = "F" }]
  rows.link = [
    { parent = "A", child = "S" }, { parent = "A", child = "S" }, { parent = "B", child = "S" }, { parent = "B", child = "S" },
    { parent = "C", child = "S" },
  ]
  expect = [{ group_id = "A", member = "A" }, { group_id = "A", member = "B" }]
"""
RULES_CONFIG = """version = 1
[source]
schemas = ["sxc_demo"]
[entities.item]
table = "sxc_demo.item"
key = ["item"]
[entities.link]
table = "sxc_demo.link"
key = ["parent", "child"]
[hierarchies.ways]
edge = "link"
node = "item"
parent = "parent"
child = "child"
{quantity}
[data_rules]
file = "data-rules.toml"
"""


@unittest.skipUnless(pgfixture.available(), "set SXC_TEST_ADMIN_DSN to run integration tests")
class SignatureRulePgTest(unittest.TestCase):
    """same_signature compares (child, sum of the quantities); without a quantity (child, number of lines)."""

    def setUp(self):
        self.fx = pgfixture.PgFixture("sxc_t_ways_rules", "clean", owner="xc_ways_owner", check="xc_ways_check")
        self.addCleanup(self.fx.teardown)
        self.fx.setup()
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        for statement in (
                "CREATE TABLE sxc_demo.item (item text PRIMARY KEY, part_class text)",
                "CREATE TABLE sxc_demo.link (parent text, child text, qty numeric)",
                "INSERT INTO sxc_demo.item VALUES ('A', 'F'), ('B', 'F'), ('C', 'F'), ('S', 'R')",
                # A and B have two lines each, B and C a quantity of 3 each
                "INSERT INTO sxc_demo.link VALUES ('A', 'S', 1), ('A', 'S', 1), ('B', 'S', 1), ('B', 'S', 2), ('C', 'S', 3)",
                f'GRANT SELECT ON sxc_demo.item, sxc_demo.link TO "{self.fx.check}"'):
            admin.run(statement)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def members(self, quantity: str, rules: str = RULES) -> list:
        (self.folder / "crosscheck.toml").write_text(RULES_CONFIG.format(quantity=quantity), encoding="utf-8", newline="\n")
        (self.folder / "data-rules.toml").write_text(rules, encoding="utf-8", newline="\n")
        for stage in ("build", "data-rules"):
            code, text = console(stage, "--config", self.folder / "crosscheck.toml", "--out", self.folder / "out")
            self.assertEqual(code, 0, text)
        result = json.loads((self.folder / "out" / "data_rules" / "result.json").read_text(encoding="utf-8"))
        checks = {c["id"]: c for c in result["checks"]}
        self.assertEqual({c["status"] for c in result["checks"]}, {"pass"}, text)
        conn = self.fx.check_conn()
        self.addCleanup(conn.close)
        rows = conn.run("SELECT group_id, member FROM sxc_out.v_rule_twins ORDER BY ord")
        self.assertEqual(checks["rule_xcheck:twins"]["detail"]["py_outputs"], len(rows))
        return [tuple(r) for r in rows]

    def test_both_evaluations_count_the_lines(self):
        self.assertEqual(self.members(""), [("A", "A"), ("A", "B")])
        with_quantity = RULES.replace('child = "S" }', 'child = "S", qty = "1" }')
        self.assertEqual(self.members('quantity = "qty"', with_quantity), [("B", "B"), ("B", "C")])


def tree_example() -> tuple[str, str]:
    """(crosscheck.toml, gold SQL) of the section "A tree in one table" of references/config.md."""
    text = CONFIG_MD.read_text(encoding="utf-8")
    section = text.split("\n### A tree in one table\n")[1].split("\n## ")[0]
    toml, sql = (re.findall(rf"```{language}\n(.*?)```", section, re.S) for language in ("toml", "sql"))
    if (len(toml), len(sql)) != (1, 1):
        raise AssertionError(f"one toml and one sql block expected, found {len(toml)} and {len(sql)}")
    return toml[0], sql[0]


@unittest.skipIf(_prerequisites(), _prerequisites() or "ready")
class TreeInOneTableTest(unittest.TestCase):
    """shop.category (id, parent_id, name): edge table and node table are one, the roots have no parent."""

    STAGES = ("doctor", "build", "reason", "cube", "verify", "report")

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_tree", "clean", owner="xc_ways_owner", check="xc_ways_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        admin = pgfixture._admin(cls.fx.name)
        try:
            for statement in (
                    f'CREATE SCHEMA shop AUTHORIZATION "{cls.fx.owner}"', f'GRANT USAGE ON SCHEMA shop TO "{cls.fx.check}"',
                    "CREATE TABLE shop.category (id text PRIMARY KEY, parent_id text REFERENCES shop.category, name text NOT NULL)",
                    "INSERT INTO shop.category SELECT 'c' || i, CASE WHEN i > 2 THEN 'c' || (i + 1) / 3 END, 'Category ' || i "
                    "FROM generate_series(1, 40) i ORDER BY i",
                    f'GRANT SELECT ON shop.category TO "{cls.fx.check}"'):
                admin.run(statement)
        finally:
            admin.close()
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)

    def run_stages(self, name: str, toml: str, stages) -> dict:
        """{stage: (exit code, console, result)} of a project with this configuration."""
        folder = self.folder / name
        (folder / "gold").mkdir(parents=True)
        (folder / "crosscheck.toml").write_text(toml, encoding="utf-8", newline="\n")
        (folder / "gold" / "below.sql").write_text(tree_example()[1], encoding="utf-8", newline="\n")
        seen = {}
        dsn = pgfixture.dsn_for(self.fx.check, self.fx.name)
        with mock.patch.dict(os.environ, {"SXC_PG_DSN": dsn}):
            for stage in stages:
                code, text = console(*stage.split(), "--config", folder / "crosscheck.toml", "--out", folder / "out")
                result = json.loads((folder / "out" / stage.split()[0] / "result.json").read_text(encoding="utf-8"))
                seen[stage] = code, text, {c["id"]: c for c in result["checks"]}
        return seen

    def test_the_documented_example_passes_every_stage(self):
        toml, _sql = tree_example()
        self.assertNotIn("quantity", toml)
        seen = self.run_stages("documented", toml + '\n[ontology]\nhierarchy = "subcategory"\n', self.STAGES)
        self.assertEqual({stage: code for stage, (code, _text, _checks) in seen.items()}, dict.fromkeys(self.STAGES, 0),
                         "\n".join(text for code, text, _checks in seen.values() if code))
        built = seen["build"][2]["closure:subcategory"]["detail"]
        self.assertEqual((built["edges"], built["null_endpoint_lines"], built["multi_path_pairs"]), (38, 2, 0))
        self.assertNotIn("quantity", seen["build"][1])
        self.assertEqual(seen["verify"][2]["v3:closure_oracle:subcategory"]["status"], "pass")
        for change in ("closure_path_count_one", "closure_qty_single_path"):
            self.assertIn(f"v4:{change}:subcategory equivalent on this data", seen["verify"][1])

    def test_a_tree_upside_down_is_found(self):
        toml, _sql = tree_example()
        turned = toml.replace('parent = "parent_id"\nchild = "id"', 'parent = "id"\nchild = "parent_id"')
        self.assertNotEqual(turned, toml)
        seen = self.run_stages("turned", turned, ("build", "cube", "verify --only v1"))
        self.assertEqual([code for code, _text, _checks in seen.values()], [0, 0, 1])
        code, text, checks = seen["verify --only v1"]
        self.assertEqual(checks["v1:below"]["status"], "fail")
        self.assertRegex(text, r"next: hierarchies\.subcategory: .* parent \(id\) and child \(parent_id\)")


if __name__ == "__main__":
    unittest.main()
