"""build: a source relation without a row, or a hierarchy without an edge, is not a pass (source:rows, allow_empty).

Why: with an empty stock table every stage of the demo passed with exit 0. No shape can be violated by a table without
rows, the closure of no edge is empty, and the gold comparisons of the measures over it compare NULL with 0. A script
that reads only the exit code saw nothing. build now asks every entity's relation for one row (EXISTS, never a count)
and is not_run when one has none, naming the entity. entities.<name>.allow_empty = true accepts an empty relation and
leaves a not_proven line; it never changes anything for a relation that has rows. An edge table whose rows all lack one
end gives an empty hierarchy as well: the same check is not_run then, unless hierarchies.<name>.allow_empty is true.

The unit tests run the check and the next action with a stand-in connection; the integration tests (skipped unless
SXC_TEST_ADMIN_DSN names a superuser connection) empty a table of a throw-away demo database.
"""

import copy
import io
import json
import os
import sqlite3
import tempfile
import types
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, evidence, ident, report, stage_build, sweep
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_ENV, EXIT_FAIL, EXIT_PASS, Result, StageError
from test_report_evidence import ORDER, STAGE_CHECKS, recorded, write_stage

COLUMNS = {"sxc_demo.part": ["part_id", "part_class"], "sxc_demo.bom_line": ["parent_id", "child_id", "line_no", "qty_per"],
           "sxc_demo.sales_order": ["order_id", "part_id", "status", "qty_open", "qty_total", "due_date"],
           "sxc_demo.stock": ["part_id", "location_id", "qty"]}
NEXT = ("[{entity}] has no rows: load rows into {table}, or set allow_empty = true in [{entity}] if the table is meant "
        "to be empty; then rerun build")
FLAT = ("no row of {table} has both parent_id and child_id: correct parent and child in [hierarchies.has_component] or the rows, "
        "or set allow_empty = true there if no item is meant to have a parent; then rerun build")
TABLES = ('version = 1\n[source]\nschemas = ["sxc_demo"]\n[entities.part]\ntable = "sxc_demo.part"\nkey = ["part_id"]\n'
          '[entities.stock]\ntable = "sxc_demo.stock"\nkey = ["part_id", "location_id"]\n')
MEASURE = '[measures.on_hand]\nentity = "stock"\ncolumn = "qty"\nagg = "sum"\nby = "part_id"\nnode = "part"\n'
SHAPE = '[[shapes]]\nid = "qty_not_negative"\ntarget = "stock"\npath = "qty"\nmin_inclusive = 0\n'


class Relations:
    """pg8000 stand-in: the catalog answer of every relation in `tables`, and EXISTS answered from `empty`; no row of the
    relations in `flat` has both ends of an edge."""

    def __init__(self, tables=COLUMNS, empty=(), unreadable=(), error=None, flat=()):
        self.tables, self.empty, self.unreadable, self.error = tables, set(empty), set(unreadable), error
        self.flat = set(flat)
        self.statements: list[str] = []
        self.columns = None

    def run(self, sql, **params):
        self.statements.append(sql)
        if sql == stage_build.SOURCE_SQL:
            name = f"{params['s']}.{params['t']}"
            self.columns = [{"name": n} for n in ("found", "usage", "readable", "columns")]
            return [[name in self.tables, True, name not in self.unreadable, self.tables.get(name, [])]]
        if "EXISTS" in sql:
            table = next(t for t in self.tables if ident.qualified(t) in sql)
            if self.error and self.error[0] == table:
                raise Exception({"C": self.error[1], "M": "a message that must not be shown"})
            self.columns = [{"name": "exists"}]
            return [[table not in self.empty and not (table in self.flat and "IS NOT NULL" in sql)]]
        return []


def demo(*allow_empty: str) -> config.Config:
    cfg = config.load(pgfixture.DEMO_CONFIG)
    for name in allow_empty:
        cfg.entities[name].allow_empty = True
    return cfg


def flat_demo() -> config.Config:
    cfg = demo()
    cfg.hierarchies["has_component"].allow_empty = True
    return cfg


def rows_check(conn, cfg) -> tuple:
    res = Result("build")
    stage_build.source_rows(conn, cfg, res)
    (check,) = res.checks
    return check, res


class SourceRowsTest(unittest.TestCase):
    def test_relations_with_rows_pass_with_the_number_of_entities(self):
        conn = Relations()
        check, res = rows_check(conn, demo())
        self.assertEqual((check.id, check.status, check.detail, res.not_proven), ("source:rows", "pass", {"entities": 4}, []))
        self.assertEqual(conn.statements[2:-1], [f"SELECT EXISTS (SELECT 1 FROM {ident.qualified(e.table)})"
                                                 for e in demo().entities.values()]
                         + ['SELECT EXISTS (SELECT 1 FROM "sxc_demo"."bom_line" WHERE "parent_id" IS NOT NULL AND "child_id" IS '
                            'NOT NULL)'], "one EXISTS per entity and per hierarchy, never a count")
        self.assertEqual((conn.statements[0], conn.statements[-1]), ("BEGIN TRANSACTION READ ONLY", "ROLLBACK"))

    def test_an_empty_relation_is_not_run_and_named(self):
        check, res = rows_check(Relations(empty=["sxc_demo.stock"]), demo())
        self.assertEqual((check.status, check.config_ref, check.detail),
                         ("not_run", "entities.stock", {"reason": "empty_source", "empty": "entities.stock", "entities": 4}))
        self.assertEqual(res.status, "not_run")
        self.assertIn("NOT_RUN source:rows  [entities.stock]  reason=empty_source empty=entities.stock",
                      sxc._summary(res, None, False), "the console names the entity")

    def test_two_empty_relations_are_both_named(self):
        check, _res = rows_check(Relations(empty=["sxc_demo.stock", "sxc_demo.part"]), demo())
        self.assertEqual((check.config_ref, check.detail["empty"]), ("entities.part", "entities.part, entities.stock"))

    def test_allow_empty_accepts_the_state_and_leaves_a_line(self):
        check, res = rows_check(Relations(empty=["sxc_demo.stock"]), demo("stock"))
        self.assertEqual((check.status, check.detail), ("pass", {"entities": 4, "accepted_empty": "entities.stock"}))
        self.assertEqual(res.not_proven, ["source:rows: entities.stock has no rows, which allow_empty = true accepts; "
                                          "nothing about its data is proven"])

    def test_allow_empty_says_nothing_while_the_relation_has_rows(self):
        check, res = rows_check(Relations(), demo("stock"))
        self.assertEqual((check.status, check.detail, res.not_proven), ("pass", {"entities": 4}, []))

    def test_a_hierarchy_without_an_edge_is_not_run_and_named(self):
        check, res = rows_check(Relations(flat=["sxc_demo.bom_line"]), demo())
        self.assertEqual((check.status, check.config_ref, check.detail), ("not_run", "hierarchies.has_component", {
            "reason": "empty_source", "empty": "hierarchies.has_component", "entities": 4}))
        self.assertEqual(stage_build.next_action(demo(), res), FLAT.format(table="sxc_demo.bom_line"))
        _check, res = rows_check(Relations(empty=["sxc_demo.stock"], flat=["sxc_demo.bom_line"]), demo())
        self.assertEqual(stage_build.next_action(demo(), res),
                         NEXT.format(entity="entities.stock", table="sxc_demo.stock").replace("then rerun build", "")
                         + FLAT.format(table="sxc_demo.bom_line"))

    def test_a_hierarchy_is_named_only_when_its_own_edge_table_has_rows_and_is_not_accepted(self):
        for name, conn, cfg, status, more in (
                ("no row", Relations(empty=["sxc_demo.bom_line"]), demo(), "not_run",
                 {"reason": "empty_source", "empty": "entities.bom_line"}),
                ("no row, accepted", Relations(empty=["sxc_demo.bom_line"]), demo("bom_line"), "pass",
                 {"accepted_empty": "entities.bom_line"}),
                ("no edge, accepted", Relations(flat=["sxc_demo.bom_line"]), flat_demo(), "pass", {})):
            with self.subTest(name):
                check, _res = rows_check(conn, cfg)
                self.assertEqual((check.status, check.detail), (status, {"entities": 4, **more}))

    def test_only_the_accepted_relation_is_accepted(self):
        check, res = rows_check(Relations(empty=["sxc_demo.stock", "sxc_demo.sales_order"]), demo("stock"))
        self.assertEqual((check.status, check.detail["empty"], check.detail["accepted_empty"]),
                         ("not_run", "entities.sales_order", "entities.stock"))
        self.assertEqual(len(res.not_proven), 1, "the accepted one stays disclosed")

    def test_a_database_error_is_an_error_with_its_sqlstate(self):
        check, res = rows_check(Relations(error=("sxc_demo.stock", "57014")), demo())
        self.assertEqual((check.status, check.config_ref, check.detail),
                         ("error", "entities.stock", {"sqlstate": "57014", "entities": 4}))
        self.assertNotIn("a message that must not be shown", json.dumps(res.to_dict()))
        self.assertIn("source.statement_timeout_ms", stage_build.next_action(demo(), res))

    def test_a_missing_or_unreadable_relation_stops_the_build(self):
        """sales_order without the shape that reads it: only its entity names the table, and the catalog check that runs
        before anything is built asks for it as well."""
        cfg = demo()
        cfg.shapes = [s for s in cfg.shapes if s.target != "sales_order"]
        without = {t: c for t, c in COLUMNS.items() if t != "sxc_demo.sales_order"}
        keyless = {**COLUMNS, "sxc_demo.sales_order": ["part_id"]}
        for conn, code, text in (
                (Relations(tables=without), EXIT_CONFIG, "[entities.sales_order]: table sxc_demo.sales_order does not exist"),
                (Relations(tables=keyless), EXIT_CONFIG, "[entities.sales_order]: column order_id not found"),
                (Relations(unreadable=["sxc_demo.sales_order"]), EXIT_ENV, "used by [entities.sales_order]")):
            with self.subTest(text=text), self.assertRaises(StageError) as caught:
                stage_build.check_sources(conn, cfg, list(cfg.hierarchies.values()))
            self.assertEqual(caught.exception.exit_code, code)
            self.assertIn(text, str(caught.exception))

    def test_the_catalog_is_asked_once_per_relation(self):
        conn, cfg = Relations(), demo()
        stage_build.check_sources(conn, cfg, list(cfg.hierarchies.values()))
        self.assertEqual(conn.statements, [stage_build.SOURCE_SQL] * len(cfg.entities))

    def refused(self, conn, cfg) -> str:
        with self.assertRaises(StageError) as caught:
            stage_build.check_sources(conn, cfg, list(cfg.hierarchies.values()))
        self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
        return str(caught.exception)

    def test_a_wrong_table_or_key_is_named_at_its_entity(self):
        """Also where a shape, a hierarchy or a measure reads the table: the message named that entry, and the next step
        told the user to correct it, although it names neither the table nor the key."""
        for name, key in (("part", "part_id"), ("bom_line", "line_no"), ("bom_line", "child_id"), ("sales_order", "order_id"),
                          ("stock", "location_id")):
            table = f"sxc_demo.{name}"
            for shapes in (True, False):
                with self.subTest(entity=name, key=key, shapes=shapes):
                    cfg = demo()
                    cfg.shapes = cfg.shapes if shapes else []
                    self.assertEqual(self.refused(Relations(tables={t: c for t, c in COLUMNS.items() if t != table}), cfg),
                                     f"crosscheck.toml [entities.{name}]: table {table} does not exist in the connected database "
                                     "(fix the entity, or load the data first)")
                    self.assertEqual(self.refused(Relations(tables={**COLUMNS, table: [c for c in COLUMNS[table] if c != key]}), cfg),
                                     f"crosscheck.toml [entities.{name}]: column {key} not found in {table}")

    def test_a_wrong_column_of_another_entry_is_named_there(self):
        for entry, setting, value, text in (
                (lambda c: c.shapes[1], "path", "quantity", "[shapes[1] qty_positive]: column quantity not found in sxc_demo.bom_line"),
                (lambda c: c.hierarchies["has_component"], "parent", "above", "[hierarchies.has_component]: column above not found in "),
                (lambda c: c.hierarchies["has_component"], "child", "below", "[hierarchies.has_component]: column below not found in "),
                (lambda c: c.hierarchies["has_component"], "quantity", "n", "[hierarchies.has_component]: column n not found in "),
                (lambda c: c.measures["on_hand"], "by", "item", "[measures.on_hand.by]: column item not found in sxc_demo.stock")):
            with self.subTest(text):
                cfg = demo()
                setattr(entry(cfg), setting, value)
                self.assertIn(text, self.refused(Relations(), cfg))

    def test_next_action_names_the_entry_and_both_ways_out(self):
        _check, res = rows_check(Relations(empty=["sxc_demo.stock"]), demo())
        self.assertEqual(stage_build.next_action(demo(), res),
                         NEXT.format(entity="entities.stock", table="sxc_demo.stock"))
        _check, res = rows_check(Relations(empty=["sxc_demo.stock", "sxc_demo.part"]), demo())
        self.assertEqual(stage_build.next_action(demo(), res),
                         "[entities.part], [entities.stock] have no rows: load rows into sxc_demo.part, sxc_demo.stock, or "
                         "set allow_empty = true in the entries whose table is meant to be empty; then rerun build")

    def test_the_check_has_an_evidence_rule(self):
        self.assertEqual(evidence.check_kind("build", "source:rows", {}), "structural")


class BuildOrderTest(unittest.TestCase):
    """run() with the database calls replaced: when the check runs, and when it does not."""

    def build(self, cfg):
        calls, conn = [], mock.MagicMock()
        conn.run.side_effect = lambda sql, **_params: [[0, 0]] if "count(" in sql else []    # a check that counts finds 0
        with tempfile.TemporaryDirectory(prefix="sxc_t_empty_") as tmp, \
                mock.patch.object(stage_build.db, "connect", return_value=conn), \
                mock.patch.object(stage_build, "check_sources", lambda *a: calls.append("sources")), \
                mock.patch.object(stage_build.node_keys, "check_types", lambda c, g: calls.append("types")), \
                mock.patch.object(stage_build, "source_rows", lambda c, g, res: (
                    calls.append("rows"), res.add("source:rows", "pass", "", entities=4))), \
                mock.patch.object(stage_build.node_keys, "add_checks", lambda c, g, res: calls.append("keys")), \
                mock.patch.object(stage_build, "ensure_output_schema", lambda *a: calls.append("schema") or []), \
                mock.patch.object(stage_build, "build_shapes", lambda c, g, res, ex: calls.append("shapes")), \
                mock.patch.object(stage_build, "build_closure", lambda c, g, h, res, ex: calls.append("closure")):
            res = stage_build.run(cfg, types.SimpleNamespace(hierarchy=""), Path(tmp))
        return res, calls

    def test_the_check_comes_before_the_output_schema_is_touched(self):
        _res, calls = self.build(demo())
        self.assertEqual(calls, ["sources", "types", "rows", "keys", "schema", "shapes", "closure"])

    def loaded(self, *entries: str) -> config.Config:
        return config.loads("".join((TABLES, *entries)).encode("utf-8"), pgfixture.DEMO_CONFIG)

    def test_a_build_with_nothing_to_build_stays_not_run(self):
        """One passing check would turn a configuration without shapes, hierarchies and measures into a passing build."""
        res, calls = self.build(self.loaded())
        self.assertEqual(calls, ["sources", "types", "shapes"])           # no question to the rows and no output schema
        self.assertEqual((res.checks, res.status, res.not_proven), ([], "not_run", []))
        self.assertEqual(res.next_safe_action, "the configuration has no [[shapes]], [hierarchies] or [measures] entries, so build "
                                               "has nothing to check: add some, then rerun build")

    def test_measures_alone_are_checked_and_nothing_is_made(self):
        """Whoever compares only gold SQL with Cube needs no shape and no hierarchy, and no output schema."""
        res, calls = self.build(self.loaded(MEASURE))
        self.assertEqual(calls, ["sources", "types", "rows", "keys", "shapes"])
        self.assertEqual((res.status, res.not_proven), ("pass", [stage_build.NOTHING_MADE]))
        self.assertTrue(res.next_safe_action.startswith("run `sxc.py cube`"), res.next_safe_action)
        res, calls = self.build(self.loaded(MEASURE, SHAPE))              # the neighbour: one shape, and build makes something
        self.assertEqual((calls, res.not_proven), (["sources", "types", "rows", "keys", "schema", "shapes"], []))

    def test_an_empty_table_of_a_measure_stays_not_run(self):
        check, _res = rows_check(Relations(empty=["sxc_demo.stock"]), self.loaded(MEASURE))
        self.assertEqual((check.status, check.detail["empty"]), ("not_run", "entities.stock"))


class ReportTest(unittest.TestCase):
    def test_an_empty_source_makes_the_report_not_run(self):
        for status, overall in (("pass", "pass"), ("not_run", "not_run")):
            with self.subTest(source_rows=status), tempfile.TemporaryDirectory(prefix="sxc_t_empty_") as tmp:
                out = Path(tmp)
                for minute, stage in enumerate(ORDER):
                    checks = list(STAGE_CHECKS[stage])
                    if stage == "build":
                        checks.insert(0, ("source:rows", status, "entities.stock", {"reason": "empty_source",
                                                                                  "empty": "entities.stock"}))
                    write_stage(out, stage, checks, minute, recorded() if stage == "verify" else None)
                res = report.run(config.load(pgfixture.DEMO_CONFIG), types.SimpleNamespace(), out)
                self.assertEqual(res.status, overall)
                if status == "not_run":
                    self.assertEqual(res.exit_code(), EXIT_FAIL)
                    self.assertIn("reason=empty_source empty=entities.stock", (out / "report.md").read_text(encoding="utf-8"))


class AllowEmptySettingTest(unittest.TestCase):
    TABLE, EDGE = 'table = "sxc_demo.stock"\n', 'edge = "bom_line"\n'

    def load(self, line: str, after: str = TABLE) -> config.Config:
        text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
        self.assertEqual(text.count(after), 1)
        return config.loads(text.replace(after, after + line + "\n").encode("utf-8"), pgfixture.DEMO_CONFIG)

    def test_default_and_both_values(self):
        self.assertEqual({e.allow_empty for e in config.load(pgfixture.DEMO_CONFIG).entities.values()}, {False})
        for text, value in (("allow_empty = true", True), ("allow_empty = false", False)):
            cfg = self.load(text)
            self.assertIs(cfg.entities["stock"].allow_empty, value)
            self.assertIs(cfg.entities["part"].allow_empty, False)
            self.assertIs(cfg.hierarchy().allow_empty, False)
            self.assertIs(self.load(text, self.EDGE).hierarchy().allow_empty, value)

    def test_anything_but_a_boolean_is_refused_with_its_place(self):
        for value in ('"true"', "1", "0", "[]", '"SECRET-ENTRY"'):
            for after, place in ((self.TABLE, "entities.stock"), (self.EDGE, "hierarchies.has_component")):
                with self.subTest(value=value, place=place), self.assertRaises(StageError) as caught:
                    self.load(f"allow_empty = {value}", after)
                self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
                self.assertIn(f"[{place}.allow_empty]", str(caught.exception))
                self.assertIn("true or false", str(caught.exception))
                self.assertNotIn("SECRET-ENTRY", str(caught.exception))

    def test_the_reference_names_the_stratum_that_an_empty_hierarchy_still_has(self):
        """It said that no stratum has a value then, so that the v1 of every gold query over strata is not_run; with `empty`,
        which the demo uses, v1 compares no row and passes."""
        item = "(SELECT 0 AS children, 0 AS parents, 0 AS inner_children, 1 AS in_node_table) AS f"      # an item without a line
        with closing(sqlite3.connect(":memory:")) as lite:
            left = [name for name, where in sweep.PREDICATES.items() if lite.execute(f"SELECT 1 FROM {item} WHERE {where}").fetchall()]
        self.assertEqual(left, ["empty"])
        text = (pgfixture.ROOT / "skills/semantic-crosscheck/references/config.md").read_text(encoding="utf-8")
        (row,) = (line for line in text.splitlines() if line.startswith("| `allow_empty` |") and "empty hierarchy" in line)
        self.assertEqual([name for name in config.STRATA if f"`{name}`" in row], left)


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class EmptyTablePgTest(unittest.TestCase):
    NAME = "sxc_t_empty_source"

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture(cls.NAME, "clean")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        admin = pgfixture._admin(cls.NAME)
        try:
            admin.run("TRUNCATE sxc_demo.stock")
            for view, rows in (("no_stock", "* FROM sxc_demo.stock"), ("no_part", "* FROM sxc_demo.part WHERE false"),
                               ("part_renamed", "'T-' || part_id AS part_id, part_class, unit, procure, name FROM sxc_demo.part")):
                admin.run(f"CREATE VIEW sxc_demo.{view} AS SELECT {rows}")
                admin.run(f'GRANT SELECT ON sxc_demo.{view} TO "{cls.fx.check}"')
            for view, parent, child, where in (
                    ("no_parent", "NULL::text", "child_id", "true"), ("no_child", "parent_id", "NULL::text", "true"),
                    ("no_line", "parent_id", "child_id", "false"),
                    ("one_line", "CASE WHEN n = 1 THEN parent_id END", "child_id", "true")):
                admin.run(f"CREATE VIEW sxc_demo.{view} AS SELECT {parent} AS parent_id, {child} AS child_id, line_no, qty_per "
                          f"FROM (SELECT *, row_number() OVER (ORDER BY parent_id, child_id, line_no) AS n "
                          f"FROM sxc_demo.bom_line) b WHERE {where}")
                admin.run(f'GRANT SELECT ON sxc_demo.{view} TO "{cls.fx.check}"')
        finally:
            admin.close()
        tmp = tempfile.TemporaryDirectory(prefix="sxc_t_empty_")
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        (cls.tmp / "gold").mkdir()
        for sql in (pgfixture.DEMO_CONFIG.parent / "gold").iterdir():
            (cls.tmp / "gold" / sql.name).write_bytes(sql.read_bytes())

    def setUp(self):
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)

    def build(self, table_line: str = 'table = "sxc_demo.stock"\n', edges: str = 'table = "sxc_demo.bom_line"\n',
              parts: str = 'table = "sxc_demo.part"\n', hierarchy: str = ""):
        text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8").replace('table = "sxc_demo.stock"\n', table_line)
        text = text.replace('table = "sxc_demo.bom_line"\n', edges).replace('table = "sxc_demo.part"\n', parts)
        text = text.replace('edge = "bom_line"\n', 'edge = "bom_line"\n' + hierarchy)
        path = self.tmp / "crosscheck.toml"
        path.write_text(text, encoding="utf-8", newline="\n")
        out = Path(tempfile.mkdtemp(dir=self.tmp))
        console = io.StringIO()
        with redirect_stdout(console):
            code = sxc.main(["build", "--config", str(path), "--out", str(out)])
        checks = {c["id"]: c for c in json.loads((out / "build" / "result.json").read_text(encoding="utf-8"))["checks"]}
        return code, console.getvalue(), checks

    def test_an_empty_table_ends_with_exit_1_and_names_the_entity(self):
        code, console, checks = self.build()
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertEqual(checks["source:rows"]["status"], "not_run")
        self.assertIn("NOT_RUN source:rows  [entities.stock]  reason=empty_source empty=entities.stock entities=4", console)
        self.assertIn(NEXT.format(entity="entities.stock", table="sxc_demo.stock"), console)
        self.assertEqual({c["status"] for cid, c in checks.items() if cid != "source:rows"}, {"pass"},
                         "the shapes and the closure are still built")

    def test_an_accepted_empty_table_passes_with_a_line(self):
        code, console, checks = self.build('table = "sxc_demo.stock"\nallow_empty = true\n')
        self.assertEqual(code, EXIT_PASS, console)
        self.assertEqual(checks["source:rows"]["detail"], {"entities": 4, "accepted_empty": "entities.stock"})
        self.assertIn("NOT PROVEN  source:rows: entities.stock has no rows", console)

    def test_a_view_without_rows_counts_as_empty(self):
        code, console, checks = self.build('table = "sxc_demo.no_stock"\n')
        self.assertEqual((code, checks["source:rows"]["detail"]["empty"]), (EXIT_FAIL, "entities.stock"), console)
        code, _console, checks = self.build('table = "sxc_demo.part"\n'.replace("sxc_demo.part", "sxc_demo.no_stock")
                                            + "allow_empty = true\n")
        self.assertEqual((code, checks["source:rows"]["status"]), (EXIT_PASS, "pass"))

    def test_an_empty_table_of_items_says_nothing_about_its_key(self):
        """Every line then violates child_exists, but the key of the items is no more likely to be wrong than any other
        entry. With allow_empty = true the advice about the key was even the first thing to do."""
        no_part, accepted, key = 'table = "sxc_demo.no_part"\n', "allow_empty = true\n", "entities.part.key"
        for name, parts, edges, violated, named in (
                ("no items", no_part, "bom_line", True, False), ("no items, accepted", no_part + accepted, "bom_line", True, False),
                ("no line either", no_part + accepted, "no_line", False, False),
                ("items of another name", 'table = "sxc_demo.part_renamed"\n', "bom_line", True, True)):
            with self.subTest(name):
                _code, console, checks = self.build('table = "sxc_demo.stock"\n' + accepted,
                                                    f'table = "sxc_demo.{edges}"\n' + accepted, parts)
                step = console.partition("next: ")[2]
                self.assertEqual(checks["shape:child_exists"]["status"], "fail" if violated else "pass", console)
                self.assertEqual(("no_key_found" in checks["shape:child_exists"]["detail"], key + ": no child_id" in step),
                                 (named, named), step)
                self.assertEqual("load rows into sxc_demo.no_part" in step, name == "no items", step)

    def test_rows_without_a_complete_edge_are_not_run_unless_the_hierarchy_accepts_them(self):
        for view in ("no_parent", "no_child"):
            for accepted, code, source in (("", EXIT_FAIL, "not_run"), ("allow_empty = true\n", EXIT_PASS, "pass")):
                with self.subTest(view, accepted=accepted):
                    closure, rows, lines = self.hierarchy(f'table = "sxc_demo.{view}"\n', accepted)
                    self.assertEqual((closure["status"], closure["detail"]["edges"], rows), ("pass", 0, source))
                    self.assertEqual(lines, [f"  NOT PROVEN  hierarchies.has_component: no row of sxc_demo.{view} has both "
                                             "parent_id and child_id, so the hierarchy is empty and nothing about it is checked"])
                    self.assertEqual(self.code, code, self.console)
                    self.assertEqual("next: " + FLAT.format(table=f"sxc_demo.{view}") in self.console, not accepted, self.console)

    def test_one_complete_edge_or_no_row_at_all_leaves_no_such_line(self):
        for view, extra, edges, source in (("one_line", "", 1, "pass"), ("no_line", "", 0, "not_run"),
                                           ("no_line", "allow_empty = true\n", 0, "pass")):
            with self.subTest(view, extra=extra):
                closure, rows, lines = self.hierarchy(f'table = "sxc_demo.{view}"\n{extra}')
                self.assertEqual((closure["status"], closure["detail"]["edges"], rows), ("pass", edges, source))
                self.assertEqual(lines, ["  NOT PROVEN  source:rows: entities.bom_line, entities.stock have no rows, which "
                                         "allow_empty = true accepts; nothing about their data is proven"] if extra else [])

    def hierarchy(self, edges: str, hierarchy: str = "") -> tuple:
        """The closure check, the status of source:rows and the NOT PROVEN lines about the edge table or the hierarchy."""
        self.code, self.console, checks = self.build('table = "sxc_demo.stock"\nallow_empty = true\n', edges, hierarchy=hierarchy)
        return checks["closure:has_component"], checks["source:rows"]["status"], [
            line for line in self.console.splitlines()
            if "NOT PROVEN" in line and ("hierarchies.has_component" in line or "entities.bom_line" in line)]


class DigestTest(unittest.TestCase):
    """allow_empty takes part in what other stages lock or compare, and only when it is set; the challenge contract,
    which refuses check ids it does not know, knows the new one."""

    def test_the_challenge_statement_knows_the_check(self):
        from semantic_crosscheck import challenge_contract
        build = {"checks": [{"id": "source:rows", "status": "pass"}, {"id": "closure:has_component", "status": "pass"},
                            *({"id": f"shape:{s.id}", "status": "pass"} for s in demo().shapes)]}
        expected = challenge_contract.expected_statement(demo())
        expected["required"] = {"build": expected["required"]["build"]}
        got = challenge_contract.statement_check(demo(), {}, {"expected": expected}, Path("."), results_override={"build": build})
        self.assertEqual((got["status"], got["unknown_ids"], got["missing_ids"]), ("pass", [], []))

    def test_the_contract_lock_notices_it(self):
        from semantic_crosscheck import contracts
        before, same = contracts.build_lock(demo()), contracts.build_lock(demo())
        self.assertEqual(before["lock_sha256"], same["lock_sha256"])
        self.assertNotEqual(before["lock_sha256"], contracts.build_lock(demo("stock"))["lock_sha256"])
        self.assertNotEqual(before["lock_sha256"], contracts.build_lock(flat_demo())["lock_sha256"])

    def test_impact_names_the_check(self):
        from semantic_crosscheck import spanner_cg
        for path, new in (("entities.stock", demo("stock")), ("hierarchies.has_component.allow_empty", flat_demo())):
            with self.subTest(path):
                text = json.dumps(spanner_cg.impact_report(demo(), copy.deepcopy(new)))
                self.assertIn("source:rows", text)
                self.assertIn(path, text)


if __name__ == "__main__":
    unittest.main()
