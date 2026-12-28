"""build checks the columns that [measures] names, and that the key of a node table names one row.

Why: a wrong `by` passed doctor, build and reason and stopped only in cube. An item table with several rows per item
number passed doctor, build, reason and cube; verify then failed on a total and pointed at the measure. The Cube model
joins closures and measures to the node table by its key and takes for granted that one row has one key.

The offline tests need no database. NodeKeyOnPostgresTest runs build through the command line on relations made for it in
a throw-away database (skipped unless SXC_TEST_ADMIN_DSN names a superuser connection).
"""

import contextlib
import copy
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import config, spanner_cg, stage_build
from semantic_crosscheck.config import Entity, Measure
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_FAIL, EXIT_PASS, Result

PART = '[entities.part]\ntable = "sxc_demo.part"\nkey = ["part_id"]\n'
ON_HAND = '[measures.on_hand]\nentity = "stock"\ncolumn = "qty"\nagg = "sum"\nby = "part_id"\n'
CONSIGNED = '[measures.consigned]\nentity = "stock"\ncolumn = "qty"\nagg = "sum"\nby = "part_id"\n'


def step(cfg, **detail) -> str:
    """The next step of a build whose node_key check of the entity part holds this detail."""
    from semantic_crosscheck import node_keys
    res = Result("build")
    res.add("shape:qty_positive", "pass", "shapes[1] qty_positive", violations=0)
    res.add("node_key:part", "fail", "entities.part.key", **detail)
    self_named = node_keys.clauses(cfg, res)
    action = stage_build.next_action(cfg, res)
    assert all(clause in action for clause in self_named), action
    return action


class NodeKeyWordsTest(unittest.TestCase):
    """Without a database: which columns and entities are looked at, and what the next step says."""

    def setUp(self):
        self.cfg = config.load(pgfixture.DEMO_CONFIG)

    def test_every_column_setting_of_a_measure_is_looked_up(self):
        from semantic_crosscheck import node_keys
        found = {(ref, table, tuple(columns)) for ref, table, columns in node_keys.measure_columns(self.cfg)}
        self.assertEqual({row for row in found if row[0].startswith(("measures.on_hand.", "measures.firm_open_dated."))}, {
            ("measures.on_hand.column", "sxc_demo.stock", ("qty",)),
            ("measures.on_hand.by", "sxc_demo.stock", ("part_id",)),
            ("measures.on_hand.filter_normalized", "sxc_demo.stock", ("location_id",)),
            ("measures.firm_open_dated.column", "sxc_demo.sales_order", ("qty_open",)),
            ("measures.firm_open_dated.by", "sxc_demo.sales_order", ("part_id",)),
            ("measures.firm_open_dated.date_column", "sxc_demo.sales_order", ("due_date",)),
            ("measures.firm_open_dated.filter", "sxc_demo.sales_order", ("status",))})

    def test_the_node_of_a_hierarchy_and_of_a_measure(self):
        from semantic_crosscheck import node_keys
        self.assertEqual(node_keys.node_entities(self.cfg), ["part"])
        other = copy.deepcopy(self.cfg)
        other.entities["site"] = Entity("site", "sxc_demo.site", ["plant", "area"])
        other.measures["received"] = Measure("received", "stock", "qty", "sum", "location_id", node="site")
        self.assertEqual(node_keys.node_entities(other), ["part", "site"])
        other.hierarchies.clear()
        other.measures = {"received": other.measures["received"]}
        self.assertEqual(node_keys.node_entities(other), ["site"])
        other.measures["received"].node = ""
        self.assertEqual(node_keys.node_entities(other), [])

    def test_the_next_step_names_the_key(self):
        repeated = step(self.cfg, reason="duplicate_keys", null_keys=0, duplicate_keys=3)
        self.assertTrue(repeated.startswith("entities.part.key: 3 value(s) of part_id are in more than one row of "
                                            "sxc_demo.part"), repeated)
        self.assertNotIn("NULL", repeated)
        empty = step(self.cfg, reason="null_keys", null_keys=2, duplicate_keys=0)
        self.assertTrue(empty.startswith("entities.part.key: part_id is NULL in 2 row(s) of sxc_demo.part"), empty)
        self.assertNotIn("more than one row", empty)
        both = step(self.cfg, reason="null_keys", null_keys=2, duplicate_keys=3)
        self.assertIn("3 value(s) of part_id are in more than one row of sxc_demo.part", both)
        self.assertIn("NULL in 2 row(s)", both)
        for text in (repeated, empty, both):
            self.assertIn("one row per part_id", text)
            self.assertTrue(text.endswith("then rerun build"), text)
            self.assertLessEqual(text.count(". "), 1, text)              # at most two sentences

    def test_a_changed_measure_column_makes_build_run_again(self):
        """impact lists the stages a change concerns: build looks up the columns and asks for the aggregate over them."""
        for setting, value, build in (("by", "location_id", True), ("column", "part_id", True), ("node", "stock", True),
                                      ("agg", "max", True), ("closure_join", "descendant", False)):
            with self.subTest(setting=setting):
                new = copy.deepcopy(self.cfg)
                setattr(new.measures["on_hand"], setting, value)
                report = spanner_cg.impact_report(self.cfg, new)
                self.assertEqual("build" in report["must_rerun_stages"], build)
                self.assertEqual("build" in report["reusable_stages"], not build)
                self.assertEqual("node_key:" in report["check_id_prefixes"], setting == "node")
        new = copy.deepcopy(self.cfg)
        new.entities["part"].key = ["name"]
        self.assertIn("node_key:part", spanner_cg.impact_report(self.cfg, new)["concrete_check_ids"])


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class NodeKeyOnPostgresTest(unittest.TestCase):
    database = "sxc_t_node_key"

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture(cls.database, "clean")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        a = pgfixture._admin(cls.database)
        try:
            for statement in (
                    f'SET ROLE "{cls.fx.owner}"',
                    "SET search_path = sxc_demo",
                    # two rows per raw part, as a table with revisions has them
                    "CREATE VIEW part_revision AS SELECT 1 AS rev, p.* FROM part p UNION ALL "
                    "SELECT 2, p.* FROM part p WHERE part_class = 'raw'",
                    "CREATE VIEW part_latest AS SELECT DISTINCT ON (part_id) * FROM part_revision ORDER BY part_id, rev DESC",
                    "CREATE VIEW part_gap AS SELECT * FROM part UNION ALL SELECT NULL, 'raw', unit, procure, name FROM "
                    "(SELECT * FROM part LIMIT 2) p",
                    "CREATE TABLE site (plant text, area text)",
                    "INSERT INTO site VALUES ('A', 'x'), ('A', 'y'), ('B', 'x')",
                    "CREATE VIEW site_twice AS SELECT * FROM site UNION ALL SELECT * FROM site",
                    "CREATE TABLE doc (payload json)",
                    "INSERT INTO doc VALUES ('{}')"):
                a.run(statement)
            cls.raw = a.run("SELECT count(*) FROM sxc_demo.part WHERE part_class = 'raw'")[0][0]
        finally:
            a.close()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", cls.tmp / "gold")
        cls.text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")

    def setUp(self):
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)

    def build(self, *changes, text: str = "", extra=()) -> tuple[int, str, dict]:
        """(exit code, console, result.json) of build with a changed copy of the demo configuration."""
        text = text or self.text
        for old, new in changes:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        (self.tmp / "crosscheck.toml").write_text(text, encoding="utf-8", newline="\n")
        out = Path(tempfile.mkdtemp(dir=self.tmp))
        said = io.StringIO()                      # a stage that stops writes to stderr
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = sxc.main(["build", "--config", str(self.tmp / "crosscheck.toml"), "--out", str(out), *extra])
        return code, said.getvalue(), json.loads((out / "build" / "result.json").read_text(encoding="utf-8"))

    @staticmethod
    def found(result: dict, check_id: str) -> dict:
        return next(({**c["detail"], "status": c["status"], "config_ref": c["config_ref"]}
                     for c in result["checks"] if c["id"] == check_id), {})

    def test_the_demo_passes(self):
        code, said, result = self.build()
        self.assertEqual(code, EXIT_PASS, said)
        self.assertEqual(self.found(result, "node_key:part"),
                         {"status": "pass", "config_ref": "entities.part.key", "null_keys": 0, "duplicate_keys": 0})
        self.assertEqual([c["id"] for c in result["checks"] if c["id"].startswith("node_key:")], ["node_key:part"])

    def test_a_column_that_does_not_exist_stops_build_with_the_measure(self):
        for setting, old, new, column in (
                ("by", ON_HAND, ON_HAND.replace('by = "part_id"', 'by = "item"'), "item"),
                ("column", ON_HAND, ON_HAND.replace('column = "qty"', 'column = "quantity"'), "quantity"),
                ("date_column", 'date_column = "due_date"', 'date_column = "due"', "due"),
                ("filter_normalized", CONSIGNED + "filter_normalized = { location_id", CONSIGNED + "filter_normalized = { place",
                 "place"),
                ("filter", 'filter = { status = ["FIRM"] }\nclosure_join', 'filter = { state = ["FIRM"] }\nclosure_join',
                 "state")):
            measure = {"date_column": "firm_open_dated", "filter": "firm_open", "filter_normalized": "consigned"}.get(
                setting, "on_hand")
            with self.subTest(setting=setting):
                code, said, result = self.build((old, new))
                self.assertEqual(code, EXIT_CONFIG, said)
                self.assertIn(f"crosscheck.toml [measures.{measure}.{setting}]: column {column} not found in sxc_demo.", said)
                self.assertEqual([c["id"] for c in result["checks"]], ["stage"])   # nothing was built

    def test_a_repeated_node_key_fails_and_is_named(self):
        """Every other check of build passes, so without this one the stage would pass."""
        code, said, result = self.build((PART, PART.replace("sxc_demo.part", "sxc_demo.part_revision")))
        self.assertEqual(code, EXIT_FAIL, said)
        self.assertEqual(self.found(result, "node_key:part"),
                         {"status": "fail", "config_ref": "entities.part.key", "null_keys": 0, "duplicate_keys": self.raw,
                          "reason": "duplicate_keys"})
        self.assertEqual({c["id"] for c in result["checks"] if c["status"] != "pass"}, {"node_key:part"})
        self.assertIn("next: entities.part.key: ", said)
        self.assertIn("sxc_demo.part_revision", said)
        for text in (said, json.dumps(result)):
            self.assertNotIn("P-0", text)                                            # counts, never a key

    def test_a_view_with_one_row_per_key_passes(self):
        code, said, _result = self.build((PART, PART.replace("sxc_demo.part", "sxc_demo.part_latest")))
        self.assertEqual(code, EXIT_PASS, said)

    def test_a_node_row_without_a_key_fails(self):
        code, said, result = self.build((PART, PART.replace("sxc_demo.part", "sxc_demo.part_gap")))
        self.assertEqual(code, EXIT_FAIL, said)
        check = self.found(result, "node_key:part")
        self.assertEqual((check["status"], check["reason"], check["null_keys"], check["duplicate_keys"]),
                         ("fail", "null_keys", 2, 0))
        self.assertIn("next: entities.part.key: part_id is NULL in 2 row(s) of sxc_demo.part_gap", said)

    def test_a_key_of_two_columns_counts_as_a_whole(self):
        entity = '[entities.site]\ntable = "sxc_demo.site"\nkey = ["plant", "area"]\n\n'
        node = (ON_HAND, ON_HAND + 'node = "site"\n')
        code, said, result = self.build((PART, entity + PART), node)
        self.assertEqual(code, EXIT_PASS, said)
        self.assertEqual(self.found(result, "node_key:site")["duplicate_keys"], 0)
        code, said, result = self.build((PART, entity.replace("sxc_demo.site", "sxc_demo.site_twice") + PART), node)
        self.assertEqual(code, EXIT_FAIL, said)
        self.assertEqual(self.found(result, "node_key:site")["duplicate_keys"], 3)
        self.assertIn("entities.site.key: 3 value(s) of plant, area are in more than one row of sxc_demo.site_twice", said)

    def test_a_key_that_postgres_cannot_compare_is_no_pass(self):
        entity = '[entities.doc]\ntable = "sxc_demo.doc"\nkey = ["payload"]\n\n'
        code, said, result = self.build((PART, entity + PART), (ON_HAND, ON_HAND + 'node = "doc"\n'))
        self.assertEqual(code, EXIT_FAIL, said)
        check = self.found(result, "node_key:doc")
        self.assertEqual((check["status"], check["sqlstate"]), ("error", "42883"))
        self.assertEqual(self.found(result, "node_key:part")["status"], "pass")          # the others still ran
        self.assertIn("entities.doc.key", said.split("next: ", 1)[1])

    def test_rows_of_a_measure_may_repeat_and_miss_the_node(self):
        """Only the node table needs a unique key: the table of a measure has many rows per node, some without one."""
        measured = '[entities.stock]\ntable = "sxc_demo.stock"\nkey = ["part_id", "location_id"]\n'
        a = pgfixture._admin(self.database)
        try:
            a.run(f'SET ROLE "{self.fx.owner}"')
            a.run("CREATE OR REPLACE VIEW sxc_demo.stock_gap AS SELECT * FROM sxc_demo.stock UNION ALL "
                  "SELECT NULL, 'MAIN', 1")
        finally:
            a.close()
        code, said, _result = self.build((measured, measured.replace("sxc_demo.stock", "sxc_demo.stock_gap")))
        self.assertEqual(code, EXIT_PASS, said)

    def test_a_partial_build_still_checks_the_key(self):
        change = (PART, PART.replace("sxc_demo.part", "sxc_demo.part_revision"))
        code, said, result = self.build(change, extra=("--hierarchy", "has_component"))
        self.assertEqual((code, self.found(result, "node_key:part")["status"]), (EXIT_FAIL, "fail"), said)

    def test_a_configuration_with_nothing_to_build_stays_not_run(self):
        """One passing key check must not turn a build without shapes and hierarchies into a pass."""
        head = self.text[:self.text.index("[hierarchies.has_component]")]
        measure = (ON_HAND + 'node = "part"\n')
        code, said, result = self.build(text=head + measure)
        self.assertEqual((code, result["checks"]), (EXIT_FAIL, []), said)
        code, said, _result = self.build(text=head + measure.replace('by = "part_id"', 'by = "item"'))
        self.assertEqual(code, EXIT_CONFIG, said)


if __name__ == "__main__":
    unittest.main()
