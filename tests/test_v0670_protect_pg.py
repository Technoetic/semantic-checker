"""v0.67.0, build and doctor against PostgreSQL 17: nothing that the tool did not make is changed or deleted.

Skipped unless SXC_TEST_ADMIN_DSN is set. Every class works in its own throw-away database with its own loader and
check roles (tests/pgfixture.py); the names are always taken from the fixture object.
"""

import contextlib
import copy
import io
import json
import os
import shutil
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import (closure, config, cube_gen, cube_run, db, marks, runtime_provenance, shapes, stage_build,
                                 write_access)
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_FAIL, EXIT_PASS, StageError

PREFIX = "sxc_t_v0670"
DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
CLOSURE, CYCLES = "sxc_out.has_component_closure", "sxc_out.has_component_cycles"
VIEWS = tuple(f"sxc_out.v_shape_{s}" for s in ("child_exists", "qty_positive", "stock_nonnegative", "open_le_total"))
CUBE_READY = pgfixture.available() and shutil.which("node") is not None and cube_run.installed(cube_run.cube_home())


def cli(*argv) -> tuple[int, str]:
    """sxc.main with the console output captured."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = sxc.main(list(argv))
    return code, buf.getvalue()


def check_of(result: dict, check_id: str) -> dict:
    found = [c for c in result["checks"] if c["id"] == check_id]
    if len(found) != 1:
        raise AssertionError(f"{check_id}: {len(found)} checks")
    return found[0]


class ProtectCase(unittest.TestCase):
    """One fixture database per class; setUp gives every test an empty output schema of the check role."""

    database = ""
    variant = "clean"

    @classmethod
    def setUpClass(cls):
        if not pgfixture.available():
            raise unittest.SkipTest("SXC_TEST_ADMIN_DSN is not set")
        cls.fx = pgfixture.PgFixture(f"{PREFIX}_{cls.database}", cls.variant, owner="xc_v0670_owner",
                                     check="xc_v0670_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.cfg = config.load(pgfixture.DEMO_CONFIG)

    def setUp(self):
        # another test class may have pointed the DSNs at its own database
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)
        os.environ["SXC_PG_OWNER_DSN"] = pgfixture.dsn_for(self.fx.owner, self.fx.name)
        self.admin("DROP SCHEMA IF EXISTS sxc_out CASCADE", f'CREATE SCHEMA sxc_out AUTHORIZATION "{self.fx.check}"')

    # ---- SQL as the three roles ---------------------------------------------------------------------
    def _run(self, conn, statements) -> list:
        try:
            rows = []
            for sql in statements:
                rows = conn.run(sql)
            return rows or []
        finally:
            conn.close()

    def admin(self, *statements) -> list:
        return self._run(pgfixture._admin(self.fx.name), statements)

    def as_check(self, *statements) -> list:
        return self._run(db.connect("SXC_PG_DSN"), statements)

    def as_owner(self, *statements) -> list:
        return self._run(db.connect("SXC_PG_OWNER_DSN"), statements)

    def scalar(self, sql: str):
        return self.admin(sql)[0][0]

    def exists(self, relation: str) -> bool:
        return self.scalar(f"SELECT to_regclass('{relation}') IS NOT NULL")

    def relations(self, schema: str = "sxc_out") -> list:
        return [r[0] for r in self.admin("SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = "
                                         f"c.relnamespace WHERE n.nspname = '{schema}' AND c.relkind IN "
                                         "('r', 'p', 'v', 'm', 'S') ORDER BY 1")]

    # ---- the command line ----------------------------------------------------------------------------
    def config_file(self, *changes) -> Path:
        """The demo configuration with (old, new[, number of places]) text changes, in a folder of its own."""
        text = DEMO
        for old, new, *places in changes:
            self.assertEqual(text.count(old), places[0] if places else 1, old)
            text = text.replace(old, new)
        path = Path(tempfile.mkdtemp(dir=self.tmp)) / "crosscheck.toml"
        path.write_text(text, encoding="utf-8", newline="\n")
        for name in ("gold", "queries"):
            source = pgfixture.DEMO_CONFIG.parent / name
            if source.is_dir():
                (path.parent / name).mkdir()
                for f in source.glob("*.sql"):
                    (path.parent / name / f.name).write_bytes(f.read_bytes())
        return path

    def build(self, *extra, cfg: Path | None = None) -> tuple:
        """(exit code, console text, result.json as a dict) of `sxc.py build`."""
        out = Path(tempfile.mkdtemp(dir=self.tmp)) / "out"
        code, console = cli("build", "--config", str(cfg or pgfixture.DEMO_CONFIG), "--out", str(out), *extra)
        self.last_out = out
        path = out / "build" / "result.json"
        return code, console, json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


class ForeignObjectTest(ProtectCase):
    """P1: objects that build did not make keep their rows and their definition, whatever their name is."""

    database = "foreign"
    OWN_CLOSURE = (f"CREATE TABLE {CLOSURE} (ancestor text, descendant text, min_depth int, max_depth int, "
                   "path_count numeric, qty numeric, note text, PRIMARY KEY (ancestor, descendant))",
                   f"INSERT INTO {CLOSURE} SELECT 'OWN' || g, 'X' || g, 1, 1, 1, 1, 'mine' FROM generate_series(1, 50) g")
    OWN_CYCLES = (f"CREATE TABLE {CYCLES} AS SELECT 'OWN' || g AS id, 'my notes' AS note FROM generate_series(1, 50) g",)
    OWN_VIEW = (f"CREATE VIEW {VIEWS[0]} AS SELECT 'a'::text AS parent_id, 'b'::text AS child_id, 1 AS line_no",)

    def facts(self) -> tuple:
        return (self.scalar(f"SELECT count(*) FROM {CLOSURE} WHERE ancestor LIKE 'OWN%'"),
                self.scalar(f"SELECT count(*) FROM {CYCLES} WHERE id LIKE 'OWN%'"),
                self.scalar(f"SELECT pg_get_viewdef('{VIEWS[0]}'::regclass)"), self.relations())

    def test_objects_of_the_same_owner_stop_the_build_unchanged(self):
        self.as_check(*self.OWN_CLOSURE, *self.OWN_CYCLES, *self.OWN_VIEW)
        before = self.facts()
        self.assertEqual(before[:2], (50, 50))
        code, console, result = self.build()
        self.assertEqual(code, EXIT_CONFIG, console)
        self.assertEqual(self.facts(), before)              # nothing changed, and nothing else was created
        stage = check_of(result, "stage")
        statements = [f"DROP VIEW {VIEWS[0]};", f"DROP TABLE {CLOSURE};", f"DROP TABLE {CYCLES};"]
        self.assertEqual((stage["detail"]["reason"], stage["detail"]["objects"], stage["detail"]["statements"]),
                         ("unmarked_objects", 3, statements))
        self.assertIn("source.output_schema", stage["detail"]["message"])
        for statement in statements:                        # every object at once, each with its own statement
            self.assertIn(f"\n  {statement}\n", console)
        self.assertIn("v0.66", console)

    def test_objects_of_another_owner_stop_the_build_unchanged(self):
        self.admin(f'GRANT USAGE, CREATE ON SCHEMA sxc_out TO "{self.fx.owner}"')
        self.as_owner(*self.OWN_CYCLES)
        code, console, _result = self.build()
        self.assertEqual(code, EXIT_CONFIG, console)
        self.assertEqual(self.scalar(f"SELECT count(*) FROM {CYCLES}"), 50)
        self.assertEqual(self.relations(), ["has_component_cycles"])

    def test_expect_names_the_fixture_database(self):
        """expect builds in the database of --dsn-env: there, and not in the operational one, the statements belong."""
        self.as_check(*self.OWN_CYCLES)
        env = {"SXC_EXPECT_DSN": os.environ["SXC_PG_DSN"], "SXC_PG_DSN": "", "SXC_PG_OWNER_DSN": ""}
        with mock.patch.dict(os.environ, env):
            code, console = cli("expect", "--config", str(pgfixture.ROOT / "examples" / "expect" / "crosscheck.toml"),
                                "--allow-fixture-database", "--out", str(Path(tempfile.mkdtemp(dir=self.tmp)) / "out"))
        self.assertEqual(code, EXIT_CONFIG, console)
        self.assertIn(f"\n  DROP TABLE {CYCLES};\n", console)
        self.assertIn("in the database of SXC_EXPECT_DSN and rerun this stage", console)
        self.assertEqual((self.scalar(f"SELECT count(*) FROM {CYCLES}"), self.relations()), (50, ["has_component_cycles"]))

    def test_every_kind_of_relation_gets_the_statement_that_removes_it(self):
        self.as_check(f"CREATE VIEW {CLOSURE} AS SELECT 1 AS a", f"CREATE SEQUENCE {CYCLES}",
                      f"CREATE TABLE {VIEWS[0]} (a int)", f"CREATE MATERIALIZED VIEW {VIEWS[1]} AS SELECT 1 AS a",
                      f"CREATE TABLE {VIEWS[2]} (a int) PARTITION BY LIST (a)", f"CREATE TYPE {VIEWS[3]} AS (a int)")
        code, console, result = self.build()
        self.assertEqual(code, EXIT_CONFIG, console)
        statements = check_of(result, "stage")["detail"]["statements"]
        self.assertEqual(sorted(s.split(" sxc_out.")[0] for s in statements),
                         ["DROP MATERIALIZED VIEW", "DROP SEQUENCE", "DROP TABLE", "DROP TABLE", "DROP TYPE", "DROP VIEW"])
        self.as_check(*statements)                           # the statements run as they are printed
        self.assertEqual(self.relations(), [])
        self.assertEqual(self.build()[0], EXIT_PASS)

    def test_a_table_that_only_shares_the_columns_is_foreign_too(self):
        """The mark decides, not the shape of the table: the columns of a closure are easy to have by chance."""
        self.as_check(f"CREATE TABLE {CLOSURE} (ancestor text, descendant text, min_depth int, max_depth int, "
                      "path_count numeric, qty numeric, PRIMARY KEY (ancestor, descendant))",
                      f"INSERT INTO {CLOSURE} VALUES ('A', 'B', 1, 1, 1, 1)",
                      f"COMMENT ON TABLE {CLOSURE} IS 'closure of the planning team'")
        self.assertEqual(self.build()[0], EXIT_CONFIG)
        self.assertEqual(self.scalar(f"SELECT count(*) FROM {CLOSURE}"), 1)

    def test_a_generated_table_that_was_renamed_belongs_to_the_user(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.as_check(f"ALTER TABLE {CLOSURE} RENAME TO kept_closure")
        rows = self.scalar("SELECT count(*) FROM sxc_out.kept_closure")
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.assertEqual(self.scalar("SELECT count(*) FROM sxc_out.kept_closure"), rows)
        self.as_check(f"DROP TABLE {CLOSURE}", f"ALTER TABLE sxc_out.kept_closure RENAME TO {CYCLES.split('.')[1]}")
        self.assertEqual(self.build()[0], EXIT_CONFIG)       # the mark of a closure table under the name of a cycle table
        self.assertEqual(self.scalar(f"SELECT count(*) FROM {CYCLES}"), rows)

    def test_a_table_in_public_named_like_a_working_table_is_left_alone(self):
        """v0.66 ran DROP TABLE IF EXISTS sxc_edge without a schema, which found this one."""
        self.admin("CREATE TABLE public.sxc_edge (note text)", "INSERT INTO public.sxc_edge VALUES ('mine')",
                   f'ALTER TABLE public.sxc_edge OWNER TO "{self.fx.check}"')
        self.addCleanup(self.admin, "DROP TABLE IF EXISTS public.sxc_edge")
        code, console, result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        self.assertEqual(self.scalar("SELECT count(*) FROM public.sxc_edge"), 1)
        self.assertEqual(check_of(result, "closure:has_component")["detail"]["pairs"],
                         self.fx.data["expected"]["closure_pairs"])

    def test_the_transactions_ask_again(self):
        """An object that appears after the first look is still protected by the look inside the transaction."""
        conn = db.connect("SXC_PG_DSN")
        try:
            conn.run(self.OWN_CYCLES[0])
            with self.assertRaises(marks.ForeignObjects) as e, db.write_tx(conn):
                closure.build(conn, self.cfg, self.cfg.hierarchy())
            self.assertEqual(e.exception.exit_code, EXIT_CONFIG)
            conn.run(self.OWN_VIEW[0])
            with self.assertRaises(marks.ForeignObjects), db.write_tx(conn):
                shapes.create_views(conn, self.cfg)
        finally:
            conn.close()
        self.assertEqual(self.scalar(f"SELECT count(*) FROM {CYCLES}"), 50)
        self.assertEqual(self.relations(), ["has_component_cycles", "v_shape_child_exists"])


class MarkedObjectTest(ProtectCase):
    """P1: objects that carry the mark are rebuilt as before, and the console says what a rebuild took away."""

    database = "marked"

    def comments(self) -> dict:
        return dict(self.admin("SELECT c.relname::text, obj_description(c.oid, 'pg_class') FROM pg_class c JOIN "
                               "pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'sxc_out' AND c.relkind IN "
                               "('r', 'v') ORDER BY 1"))

    def test_a_second_build_passes_and_keeps_marks_and_rows(self):
        code, console, _result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        first = self.comments()
        self.assertEqual(sorted(first), sorted([CLOSURE.split(".")[1], *(v.split(".")[1] for v in VIEWS)]))
        for text in first.values():
            self.assertRegex(text, r"^semantic-crosscheck (closure table: hierarchy|shape view: shape) \w+, "
                                   r"definition [0-9a-f]{64}$")
        code, console, result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        self.assertEqual(self.comments(), first)
        self.assertEqual(check_of(result, "closure_apply:has_component")["detail"],
                         {"merge": {"insert": 0, "update": 0, "delete": 0}, "table_vs_recompute_diff": 0})
        self.assertNotIn("replaced", console)
        self.assertNotIn("deleted", console)

    def test_an_edited_configuration_replaces_its_objects_and_says_so_once(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        edited = self.config_file(('on_cycle = "error"', 'on_cycle = "report"'),
                                  ('path = "qty"\nmin_inclusive = 0', 'path = "qty"\nmin_inclusive = -1'))
        code, console, result = self.build(cfg=edited)
        self.assertEqual(code, EXIT_PASS, console)
        lines = [line for line in console.splitlines() if "replaced" in line]
        self.assertEqual(len(lines), 1, console)
        self.assertIn(CLOSURE, lines[0])
        self.assertIn("sxc_out.v_shape_stock_nonnegative", lines[0])
        self.assertNotIn("v_shape_child_exists", lines[0])
        self.assertIn("the entry in crosscheck.toml has changed, or another configuration writes to sxc_out as well", lines[0])
        self.assertTrue(check_of(result, "closure_apply:has_component")["detail"]["other_definition_replaced"])
        code, console, _result = self.build(cfg=edited)
        self.assertEqual(code, EXIT_PASS, console)
        self.assertNotIn("replaced", console)                # the new definition is the known one now

    def test_two_configurations_that_share_an_output_schema_are_told(self):
        """The later build takes the closure of the other configuration away; it says so and counts the rows."""
        self.as_owner("CREATE TABLE sxc_demo.bom_small AS SELECT * FROM sxc_demo.bom_line ORDER BY 1, 2, 3 LIMIT 300",
                      f'GRANT SELECT ON sxc_demo.bom_small TO "{self.fx.check}"')
        self.addCleanup(self.admin, "DROP TABLE IF EXISTS sxc_demo.bom_small CASCADE")
        self.assertEqual(self.build()[0], EXIT_PASS)
        code, console, result = self.build(cfg=self.config_file(('table = "sxc_demo.bom_line"', 'table = "sxc_demo.bom_small"')))
        self.assertEqual(code, EXIT_PASS, console)
        gone = check_of(result, "closure_apply:has_component")["detail"]["merge"]["delete"]
        self.assertGreater(gone, 80000)
        self.assertIn(f"NOTE  {CLOSURE}: {gone} rows deleted that the definition of this build does not give\n", console)
        self.assertNotIn("no longer give", console)          # no row of the source table changed
        self.assertRegex(console, rf"NOTE  .*{CLOSURE}.*: replaced, .* another configuration writes to sxc_out as well")

    def test_a_new_depth_limit_is_not_another_closure(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        code, console, _result = self.build(cfg=self.config_file(("max_depth = 32", "max_depth = 31")))
        self.assertEqual(code, EXIT_PASS, console)
        self.assertNotIn("replaced", console)

    def test_an_output_schema_of_v066_needs_its_drop_statements_once(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        for name in self.comments():                         # what v0.66 left: the same objects without a mark
            kind = "TABLE" if name.endswith("_closure") else "VIEW"
            self.as_check(f"COMMENT ON {kind} sxc_out.{name} IS NULL")
        code, console, result = self.build()
        self.assertEqual(code, EXIT_CONFIG, console)
        statements = check_of(result, "stage")["detail"]["statements"]
        self.assertEqual(statements, [f"DROP VIEW {v};" for v in sorted(VIEWS)] + [f"DROP TABLE {CLOSURE};"])
        self.as_check(*statements)
        code, console, _result = self.build()
        self.assertEqual(code, EXIT_PASS, console)

    def test_rows_deleted_from_the_closure_are_counted_on_the_console(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        for n, rows in ((7, "7 rows"), (1, "1 row")):
            with self.subTest(n):
                self.as_check(f"INSERT INTO {CLOSURE} SELECT 'GONE' || g, 'X', 1, 1, 1, 1 FROM generate_series(1, {n}) g")
                code, console, result = self.build()
                self.assertEqual(code, EXIT_PASS, console)
                self.assertEqual(check_of(result, "closure_apply:has_component")["detail"]["merge"],
                                 {"insert": 0, "update": 0, "delete": n})
                self.assertIn(f"NOTE  {CLOSURE}: {rows} deleted that the current rows of sxc_demo.bom_line no longer give\n",
                              console)
                self.assertNotIn("GONE", console)
        self.assertNotIn("deleted", self.build()[1])         # not when there is nothing to report


class ClosureColumnTest(ProtectCase):
    """P1: a closure table that no longer fits the edge table's key type is created again; a dependent view of the user
    stops that with an error instead of being dropped."""

    database = "columns"
    KEYS = "sxc_demo.int_edge"

    def setUp(self):
        super().setUp()
        self.as_owner(f"DROP TABLE IF EXISTS {self.KEYS} CASCADE",
                      f"CREATE TABLE {self.KEYS} (parent_id int, child_id int, line_no int, qty_per numeric)",
                      f"INSERT INTO {self.KEYS} VALUES (1, 2, 1, 2), (2, 3, 1, 5)")
        self.h_cfg = copy.deepcopy(self.cfg)
        self.h_cfg.entities["bom_line"].table = self.KEYS
        self.h_cfg.shapes = []

    def run_build(self):
        return stage_build.run(self.h_cfg, types.SimpleNamespace(hierarchy=""), Path(tempfile.mkdtemp(dir=self.tmp)))

    def test_another_key_type_creates_the_table_again(self):
        self.assertEqual(self.run_build().status, "pass")
        self.as_owner(f"ALTER TABLE {self.KEYS} ALTER parent_id TYPE text, ALTER child_id TYPE text")
        res = self.run_build()
        self.assertEqual(res.status, "pass", [c.detail for c in res.checks])
        apply = next(c for c in res.checks if c.id == "closure_apply:has_component")
        self.assertEqual(apply.detail, {"merge": {"insert": 3, "update": 0, "delete": 3}, "table_vs_recompute_diff": 0,
                                        "table_recreated": True})
        self.assertTrue(any("created again" in n and "3 old rows" in n for n in res._note_lines), res._note_lines)
        self.assertEqual(self.scalar("SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid = "
                                     f"'{CLOSURE}'::regclass AND attname = 'ancestor'"), "text")

    def test_a_dependent_view_is_never_dropped(self):
        self.assertEqual(self.run_build().status, "pass")
        self.as_check(f"CREATE VIEW sxc_out.my_view AS SELECT ancestor FROM {CLOSURE}")
        self.as_owner(f"ALTER TABLE {self.KEYS} ALTER parent_id TYPE text, ALTER child_id TYPE text")
        res = self.run_build()
        failed = next(c for c in res.checks if c.id == "closure:has_component")
        self.assertEqual((failed.status, failed.detail["sqlstate"]), ("error", "2BP01"))
        self.assertIn("drop that dependent object", res.next_safe_action)
        self.assertEqual(self.scalar("SELECT count(*) FROM sxc_out.my_view"), 3)


class CleanTest(ProtectCase):
    """detect-4: the views of a build hold the source tables in place, and `build --clean` gives them back."""

    database = "clean"
    ALTER = "ALTER TABLE sxc_demo.stock ALTER COLUMN qty TYPE numeric(20,6)"

    def refused(self, sql: str) -> str:
        """SQLSTATE of a statement of the loader role that is rolled back in any case, '' when PostgreSQL takes it."""
        conn = db.connect("SXC_PG_OWNER_DSN")
        try:
            conn.run("BEGIN")
            conn.run(sql)
            return ""
        except Exception as e:
            return shapes.sqlstate(e)
        finally:
            conn.run("ROLLBACK")
            conn.close()

    def later(self, stage: str, *extra) -> tuple:
        """(exit code, console) of a stage that uses the output directory of the last build."""
        return cli(stage, "--config", str(pgfixture.DEMO_CONFIG), "--out", str(self.last_out), *extra)

    def test_the_source_tables_can_be_changed_again(self):
        self.assertEqual(self.refused(self.ALTER), "")
        code, console, _result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        lines = [line for line in console.splitlines() if "depend on" in line]
        self.assertEqual(len(lines), 1, console)
        self.assertIn("NOTE  sxc_out: 4 view(s) now depend on 4 source table(s)", lines[0])
        self.assertEqual([self.refused(sql) for sql in (self.ALTER, "ALTER TABLE sxc_demo.stock DROP COLUMN qty",
                                                        "DROP TABLE sxc_demo.stock")], ["0A000", "2BP01", "2BP01"])
        code, console, result = self.build("--clean=views")
        self.assertEqual((code, result["status"]), (EXIT_FAIL, "not_run"), console)
        self.assertEqual(self.relations(), ["has_component_closure"])
        self.assertEqual([self.refused(sql) for sql in (self.ALTER, "DROP TABLE sxc_demo.stock")], ["", ""])
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.assertEqual(self.refused(self.ALTER), "0A000")

    def test_everything_that_build_made_goes_and_nothing_else(self):
        other = self.config_file(('id = "qty_positive"', 'id = "qty_positive_old"'), ("has_component", "had_component", DEMO.count("has_component")))
        self.assertEqual(self.build(cfg=other)[0], EXIT_PASS)               # objects the configuration no longer names
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.as_check("CREATE TABLE sxc_out.my_notes AS SELECT 1 AS a", "CREATE VIEW sxc_out.my_view AS SELECT 1 AS a")
        code, console, result = self.build("--clean")
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertEqual(self.relations(), ["my_notes", "my_view"])
        detail = check_of(result, "build:clean")["detail"]
        self.assertEqual((detail["reason"], detail["views"], detail["tables"], detail["unmarked_left"]),
                         ("cleaned", 5, 2, 2))
        self.assertIn("v_shape_qty_positive_old", detail["objects"])
        self.assertNotIn("my_", console)
        self.assertEqual(self.build()[0], EXIT_PASS)

    def test_later_stages_and_the_report_cannot_pass_on_a_cleaned_schema(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        out = self.last_out
        self.assertEqual(cli("build", "--config", str(pgfixture.DEMO_CONFIG), "--out", str(out), "--clean=views")[0], EXIT_FAIL)
        self.assertEqual(sorted(p.name for p in (out / "build").iterdir()), ["build.sql", "result.json"])
        code, console = self.later("reason", "--only", "shacl")
        self.assertEqual(code, EXIT_CONFIG, console)
        self.assertIn("run `sxc.py build` first", console)
        code, console = self.later("report")
        self.assertEqual(code, EXIT_FAIL, console)
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertNotEqual(report["status"], "pass")
        self.assertIn("stage:build", console)

    def test_no_source_table_is_needed(self):
        """The tables may be gone already, and a configured revision query that reads them is not asked."""
        cfg = self.config_file(('output_schema = "sxc_out"', 'output_schema = "sxc_out"\ndata_revision_sql_file = "revision.sql"'))
        (cfg.parent / "revision.sql").write_text("SELECT count(*)::text FROM sxc_demo.stock", encoding="utf-8")
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.admin("ALTER SCHEMA sxc_demo RENAME TO sxc_demo_gone")
        self.addCleanup(self.admin, "ALTER SCHEMA sxc_demo_gone RENAME TO sxc_demo")
        self.assertNotEqual(self.build(cfg=cfg)[0], EXIT_PASS)
        code, console, result = self.build("--clean", cfg=cfg)
        self.assertEqual((code, result["checks"][0]["detail"]["reason"]), (EXIT_FAIL, "cleaned"), console)
        self.assertEqual(self.relations(), [])

    def test_nothing_is_dropped_when_something_else_reads_a_view(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.as_check(f"CREATE VIEW sxc_out.report_of_mine AS SELECT * FROM {VIEWS[1]}")
        before = self.relations()
        code, console, result = self.build("--clean")
        self.assertEqual((code, result["status"]), (EXIT_FAIL, "error"), console)
        detail = check_of(result, "build:clean")["detail"]
        self.assertEqual((detail["reason"], detail["objects"]), ("dependent_objects", ["v_shape_qty_positive"]))
        self.assertEqual(self.relations(), before)
        self.assertIn("DROP VIEW sxc_out.v_shape_qty_positive;", console)
        self.assertNotIn("report_of_mine", console)
        self.as_check("DROP VIEW sxc_out.report_of_mine")
        self.assertEqual(check_of(self.build("--clean")[2], "build:clean")["detail"]["reason"], "cleaned")
        self.assertEqual(self.relations(), [])

    def test_a_marked_object_of_another_role_stops_everything(self):
        """In a schema of its own the check role may drop what others own there; in a borrowed one it may not."""
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.admin(f'ALTER SCHEMA sxc_out OWNER TO "{self.fx.owner}"',
                   f'GRANT USAGE, CREATE ON SCHEMA sxc_out TO "{self.fx.check}"',
                   f'ALTER TABLE {CLOSURE} OWNER TO "{self.fx.owner}"')
        before = self.relations()
        code, console, result = self.build("--clean")
        self.assertEqual((code, check_of(result, "build:clean")["detail"]["reason"]), (EXIT_FAIL, "not_owner"), console)
        self.assertEqual(self.relations(), before)

    def test_shapes_that_read_generated_objects_are_dropped_in_the_right_order(self):
        text = ('\n[[shapes]]\nid = "z_reader"\ntarget = "part"\nseverity = "warning"\nsql_violation = "t.part_id IN '
                f'(SELECT parent_id FROM {VIEWS[1]}) AND t.part_id IN (SELECT ancestor FROM {CLOSURE})"\n')
        self.assertEqual(self.build()[0], EXIT_PASS)               # the closure that the predicate reads
        cfg = self.config_file()
        cfg.write_text(cfg.read_text(encoding="utf-8") + text, encoding="utf-8", newline="\n")
        code, console, _result = self.build(cfg=cfg)
        self.assertEqual(code, EXIT_PASS, console)
        self.assertIn("5 view(s) now depend on 4 source table(s)", console)
        code, console, result = self.build("--clean", cfg=cfg)
        self.assertEqual(check_of(result, "build:clean")["detail"]["reason"], "cleaned", console)
        self.assertEqual(self.relations(), [])

    def test_a_missing_output_schema_is_already_clean(self):
        self.admin("DROP SCHEMA sxc_out CASCADE")
        code, console, _result = self.build("--clean")
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertIn("dropped 0 view(s) and 0 table(s) of build", console)


class QuantityTest(ProtectCase):
    """N11: a line without a quantity adds nothing to the sums of the closure, and build says how many there are."""

    database = "quantity"
    LINES = ("('T-X', 'T-Y', 1, 1)", "('T-X', 'T-Z', 2, NULL)", "('T-Z', 'T-Y', 1, 1)", "('T-W', 'T-V', 1, 3)",
             "('T-W', 'T-V', 2, NULL)", "('T-W', NULL, 3, 5)", "('T-W', NULL, 4, NULL)")

    def setUp(self):
        super().setUp()
        self.as_owner("DELETE FROM sxc_demo.bom_line WHERE parent_id LIKE 'T-%'",
                      "DELETE FROM sxc_demo.part WHERE part_id LIKE 'T-%'")

    def add_lines(self) -> None:
        self.as_owner("ALTER TABLE sxc_demo.bom_line DROP CONSTRAINT IF EXISTS bom_line_pkey",
                      "ALTER TABLE sxc_demo.bom_line ALTER child_id DROP NOT NULL, ALTER qty_per DROP NOT NULL",
                      "INSERT INTO sxc_demo.part (part_id, part_class, unit, procure, name) SELECT v.id, p.part_class, "
                      "p.unit, p.procure, 'T' FROM unnest(ARRAY['T-V', 'T-W', 'T-X', 'T-Y', 'T-Z']) v(id), "
                      "(SELECT * FROM sxc_demo.part ORDER BY part_id LIMIT 1) p",
                      f"INSERT INTO sxc_demo.bom_line (parent_id, child_id, line_no, qty_per) VALUES {', '.join(self.LINES)}")

    def test_lines_without_a_quantity_are_counted_and_not_proven(self):
        self.add_lines()
        code, console, result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        detail = check_of(result, "closure:has_component")["detail"]
        self.assertEqual((detail["null_quantity_lines"], detail["null_quantity_edges"], detail["null_endpoint_lines"]),
                         (2, 1, 2))                          # T-W|T-V has a filled line beside the empty one: no empty edge
        lines = [line for line in result["not_proven"] if "quantity" in line]
        self.assertEqual(len(lines), 1, result["not_proven"])
        self.assertTrue(lines[0].startswith("hierarchies.has_component: 2 line(s) of sxc_demo.bom_line have no quantity "
                                            "(qty_per)"), lines[0])
        self.assertEqual(console.count(f"NOT PROVEN  {lines[0]}"), 1, console)
        self.assertNotIn("T-", console)
        # what the note and the documents say: the known part is summed, and only a pair without one is empty
        self.assertEqual([tuple(r) for r in self.admin(f"SELECT ancestor, descendant, path_count::int, qty::int FROM {CLOSURE} "
                                                       "WHERE ancestor LIKE 'T-%' ORDER BY 1, 2")],
                         [("T-W", "T-V", 1, 3), ("T-X", "T-Y", 2, 1), ("T-X", "T-Z", 1, None), ("T-Z", "T-Y", 1, 1)])
        self.assertNotIn("give NULL", detail["note"])
        self.assertIn("left out of the sums", detail["note"])

    def test_a_hierarchy_with_all_quantities_says_nothing(self):
        code, console, result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        detail = check_of(result, "closure:has_component")["detail"]
        self.assertEqual((detail["null_quantity_lines"], detail["null_quantity_edges"]), (0, 0))
        self.assertNotIn("note", detail)
        self.assertFalse([line for line in result["not_proven"] if "quantity" in line])

    def test_a_closure_that_was_not_written_makes_no_statement_about_its_sums(self):
        self.add_lines()
        code, console, result = self.build(cfg=self.config_file(("max_depth = 32", "max_depth = 7")))
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertEqual(check_of(result, "closure:has_component")["detail"]["null_quantity_lines"], 2)
        self.assertFalse([line for line in result["not_proven"] if "quantity" in line])


class DepthLimitTest(ProtectCase):
    """TESTS-1: the demo hierarchy is eight levels deep. A limit of seven fails and writes nothing, eight passes."""

    database = "depth"

    def limited(self, depth: int) -> tuple:
        return self.build(cfg=self.config_file(("max_depth = 32", f"max_depth = {depth}")))

    def test_one_level_too_few_fails_and_leaves_no_closure_table(self):
        code, console, result = self.limited(7)
        self.assertEqual(code, EXIT_FAIL, console)
        check = check_of(result, "closure:has_component")
        self.assertEqual((check["status"], check["detail"]["reason"], check["detail"]["max_depth"],
                          check["detail"]["closure_applied"]), ("fail", "depth_limit", 7, False))
        self.assertFalse([c for c in result["checks"] if c["id"].startswith("closure_apply:")])
        self.assertFalse(self.exists(CLOSURE))
        self.assertIn("raise hierarchies.has_component.max_depth", console)

    def test_the_exact_depth_passes_with_every_pair(self):
        code, console, result = self.limited(8)
        self.assertEqual(code, EXIT_PASS, console)
        detail = check_of(result, "closure:has_component")["detail"]
        self.assertEqual((detail["pairs"], detail["max_depth"]), (87860, 8))
        self.assertEqual(self.fx.data["expected"]["closure_pairs"], 87860)
        self.assertEqual(self.scalar(f"SELECT count(*) FROM {CLOSURE}"), 87860)

    def test_the_closure_of_an_earlier_build_stays_when_the_limit_is_exceeded(self):
        self.assertEqual(self.limited(8)[0], EXIT_PASS)
        before = self.scalar(f"SELECT md5(string_agg(t::text, ',' ORDER BY ancestor, descendant)) FROM {CLOSURE} t")
        code, console, result = self.limited(7)
        self.assertEqual((code, check_of(result, "closure:has_component")["status"]), (EXIT_FAIL, "fail"), console)
        self.assertEqual(self.scalar(f"SELECT md5(string_agg(t::text, ',' ORDER BY ancestor, descendant)) FROM {CLOSURE} t"),
                         before)


class ClosureApplyTest(ProtectCase):
    """TESTS-5: closure_apply compares the rows of the table with the recomputation in both directions. A trigger of the
    user on the closure table makes each kind of difference."""

    database = "apply"
    ANY_ROW = f"ctid = (SELECT ctid FROM {CLOSURE} LIMIT 1)"

    def meddle(self, event: str, body: str) -> None:
        self.as_check(f"CREATE FUNCTION sxc_out.meddle() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {body} END $$",
                      f"CREATE TRIGGER meddle BEFORE {event} ON {CLOSURE} FOR EACH ROW EXECUTE FUNCTION sxc_out.meddle()")

    def assert_difference(self, rows: int) -> None:
        code, console, result = self.build()
        check = check_of(result, "closure_apply:has_component")
        self.assertEqual((code, check["status"], check["detail"]["table_vs_recompute_diff"]), (EXIT_FAIL, "fail", rows), console)
        self.assertIn("differs from its recomputation", console)

    def test_a_row_that_could_not_be_deleted(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.meddle("DELETE", "RETURN NULL;")
        self.as_check(f"INSERT INTO {CLOSURE} VALUES ('GONE', 'X', 1, 1, 1, 1)")
        self.assert_difference(1)

    def test_a_row_that_could_not_be_inserted(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.meddle("INSERT", "RETURN NULL;")
        self.as_check(f"DELETE FROM {CLOSURE} WHERE {self.ANY_ROW}")
        self.assert_difference(1)

    def test_a_row_with_another_quantity_in_a_table_of_the_same_size(self):
        self.assertEqual(self.build()[0], EXIT_PASS)
        self.meddle("INSERT", "NEW.qty = NEW.qty + 1; RETURN NEW;")
        self.as_check(f"DELETE FROM {CLOSURE} WHERE {self.ANY_ROW}")
        self.assert_difference(2)
        self.assertEqual(self.scalar(f"SELECT count(*) FROM {CLOSURE}"), self.fx.data["expected"]["closure_pairs"])


class NoWriteTest(ProtectCase):
    """P2: doctor follows every way from the check role to a source table. Each failing case first proves, as the check
    role, that the rows really can be changed that way."""

    database = "roles"
    FOUR = {"held": "", "member_of_owner": False, "schema_owner": False, "schema_create": False}
    CONFIG = """version = 1
[source]
schemas = ["src"]
output_schema = "sxc_out"
[entities.plain]
table = "src.plain"
key = ["id"]
[entities.part]
table = "src.part"
key = ["id"]
[entities.par]
table = "src.par"
key = ["id"]
[entities.vw]
table = "src.vw"
key = ["id"]
[measures.q]
entity = "plain"
column = "qty"
agg = "sum"
by = "id"
"""
    GOLD = """[[gold]]
id = "{0}"
sql = "gold/{0}.sql"
key = "id"
[gold.cube_query]
dimensions = ["m_q.key"]
measures = ["m_q.value"]
[gold.map]
id = "m_q.key"
q = "m_q.value"
"""
    ONLY_GOLD = "SELECT g.id AS id, sum(p.qty) AS q FROM src.goldonly g JOIN src.plain p ON p.id = g.id GROUP BY g.id"
    TABLES = ("CREATE TABLE src.plain (id int, qty int)",
              "CREATE TABLE src.part (id int, qty int) PARTITION BY RANGE (id)",
              "CREATE TABLE src.part_a PARTITION OF src.part FOR VALUES FROM (0) TO (100)",
              "CREATE TABLE src.par (id int, qty int)", "CREATE TABLE src.child () INHERITS (src.par)",
              "CREATE TABLE hid.base (id int, qty int)", "CREATE VIEW src.inner_vw AS SELECT * FROM hid.base",
              "CREATE VIEW src.vw AS SELECT * FROM src.inner_vw", "CREATE TABLE src.goldonly (id int, qty int)",
              "CREATE TABLE hid.gold_base (id int, qty int)", "CREATE VIEW src.gold_vw AS SELECT * FROM hid.gold_base",
              *(f"INSERT INTO {t} SELECT g, g FROM generate_series(1, 5) g" for t in
                ("src.plain", "src.part", "src.child", "hid.base", "src.goldonly", "hid.gold_base")))
    FIX = "LANGUAGE sql {} SECURITY DEFINER AS 'UPDATE src.plain SET qty = 0 WHERE id = n'"

    @classmethod
    def setUpClass(cls):
        cls.others = []                                       # dropped after the fixture database is gone
        cls.addClassCleanup(cls.drop_roles)
        super().setUpClass()
        cls.writer, cls.group = f"{cls.fx.check}_writer", f"{cls.fx.check}_group"
        conn = pgfixture._admin(cls.fx.name)
        try:
            for role in (cls.writer, cls.group):
                conn.run(f'DROP ROLE IF EXISTS "{role}"')
                conn.run(f'CREATE ROLE "{role}"')
                cls.others.append(role)
            for schema in ("src", "hid"):
                conn.run(f'CREATE SCHEMA {schema} AUTHORIZATION "{cls.fx.owner}"')
            conn.run(f'SET ROLE "{cls.fx.owner}"')
            for sql in cls.TABLES:
                conn.run(sql)
            conn.run(f'GRANT USAGE ON SCHEMA src TO "{cls.fx.check}", "{cls.writer}"')
            conn.run(f'GRANT SELECT ON ALL TABLES IN SCHEMA src TO "{cls.fx.check}", "{cls.writer}"')
            conn.run("RESET ROLE")
        finally:
            conn.close()

    @classmethod
    def drop_roles(cls):
        if not cls.others:                                     # skipped: there is no database
            return
        conn = pgfixture._admin()
        try:
            for role in cls.others:
                conn.run(f'DROP ROLE IF EXISTS "{role}"')
        finally:
            conn.close()

    def grant(self, *statements, undo) -> None:
        """Statements of the superuser with {check}, {writer}, {group}, {owner} and {db}; `undo` runs after the test."""
        names = {"check": f'"{self.fx.check}"', "writer": f'"{self.writer}"', "group": f'"{self.group}"',
                 "owner": f'"{self.fx.owner}"', "db": f'"{self.fx.name}"'}
        self.addCleanup(self.admin, *(sql.format(**names) for sql in undo))
        self.admin(*(sql.format(**names) for sql in statements))

    def can_change(self, relation: str, *statements) -> bool:
        """Whether these statements, run as the check role, change the rows of the relation (rolled back)."""
        count = f"SELECT count(*), coalesce(sum(qty), 0) FROM {relation}"
        conn = db.connect("SXC_PG_DSN")
        try:
            conn.run("BEGIN")
            before = conn.run(count)
            for sql in statements:
                conn.run(sql.format(check=f'"{self.fx.check}"', writer=f'"{self.writer}"'))
            conn.run("RESET ROLE")
            return conn.run(count) != before
        except Exception as e:
            self.assertEqual(shapes.sqlstate(e), "42501")
            return False
        finally:
            conn.run("ROLLBACK")
            conn.close()

    def doctor(self, gold: dict | None = None, entities: str = CONFIG, shapes: dict | None = None) -> tuple:
        """(exit code, {check name after privileges:: detail} of the failed no_write checks, console, result). shapes are
        {id: sql_violation} over the rows of src.plain."""
        folder = Path(tempfile.mkdtemp(dir=self.tmp))
        (folder / "gold").mkdir()
        text = entities
        for gold_id, sql in ({"g": self.ONLY_GOLD} if gold is None else gold).items():
            text += self.GOLD.format(gold_id)
            (folder / "gold" / f"{gold_id}.sql").write_text(sql, encoding="utf-8")
        for shape_id, sql in (shapes or {}).items():
            text += f'[[shapes]]\nid = "{shape_id}"\ntarget = "plain"\nsql_violation = """{sql}"""\n'
        (folder / "crosscheck.toml").write_text(text, encoding="utf-8")
        code, console = cli("doctor", "--config", str(folder / "crosscheck.toml"), "--out", str(folder / "out"))
        result = json.loads((folder / "out" / "doctor" / "result.json").read_text(encoding="utf-8"))
        failed = {c["id"].partition(":")[2]: c["detail"] for c in result["checks"] if "no_write" in c["id"] and c["status"] == "fail"}
        self.assertEqual([c["id"] for c in result["checks"] if c["status"] not in ("pass", "fail")], [])
        self.assertEqual([c["id"] for c in result["checks"] if c["status"] == "fail" and "no_write" not in c["id"]], [])
        self.assertEqual(code, EXIT_FAIL if failed else EXIT_PASS, console)
        return code, failed, console, result

    def assert_found(self, expected: dict, words: str) -> None:
        """Exactly these no_write checks fail, with these findings beyond the four that are always there."""
        _code, failed, _console, result = self.doctor()
        self.assertEqual({name: {k: v for k, v in detail.items() if k not in self.FOUR and k != "tables" or k == "held" and v}
                          for name, detail in failed.items()}, expected)
        self.assertIn(words, result["next_safe_action"])
        self.assertLessEqual(result["next_safe_action"].count(". "), 1)            # at most two sentences

    # ---- what must keep passing -----------------------------------------------------------------------
    def test_a_role_that_only_reads_passes(self):
        code, failed, console, result = self.doctor()
        self.assertEqual((code, failed), (EXIT_PASS, {}), console)
        for entity in ("plain", "part", "par", "vw"):
            self.assertEqual(check_of(result, f"privileges:no_write:{entity}")["detail"], self.FOUR)
        gold = check_of(result, "privileges:no_write_gold:g")                      # src.plain is an entity already
        self.assertEqual((gold["config_ref"], gold["detail"]), ("gold[0] g", {"tables": 1, "held": ""}))
        lines = [line for line in result["not_proven"] if line.startswith("privileges:no_write")]
        self.assertEqual(lines, [write_access.UNCHECKED])

    def test_a_gold_query_that_reads_only_entities_and_generated_tables_has_no_check(self):
        self.as_check("CREATE TABLE sxc_out.own_table (id int, qty int)")
        _code, failed, _console, result = self.doctor(gold={
            "a": "SELECT id, qty AS q FROM src.plain", "b": "SELECT v.id, v.qty AS q FROM src.vw v JOIN sxc_out.own_table o USING (id)"})
        self.assertEqual((failed, [c["id"] for c in result["checks"] if "no_write_gold" in c["id"]]), ({}, []))

    def test_a_membership_that_gives_nothing_passes(self):
        self.grant("GRANT DELETE ON src.plain TO {writer}", "GRANT {writer} TO {check} WITH INHERIT FALSE, SET FALSE",
                   undo=("REVOKE {writer} FROM {check}", "REVOKE DELETE ON src.plain FROM {writer}"))
        self.assertFalse(self.can_change("src.plain", "SET LOCAL ROLE {writer}", "DELETE FROM src.plain"))
        self.assertEqual(self.doctor()[1], {})

    def test_an_inherited_role_does_not_pass_on_its_right_to_switch(self):
        """SET ROLE needs SET on every step from the check role: an inherited group does not hand its own SET on."""
        self.grant("GRANT DELETE ON src.plain TO {writer}", "GRANT {writer} TO {group} WITH INHERIT FALSE, SET TRUE",
                   "GRANT {group} TO {check} WITH INHERIT TRUE, SET FALSE",
                   undo=("REVOKE {group} FROM {check}", "REVOKE {writer} FROM {group}", "REVOKE DELETE ON src.plain FROM {writer}"))
        self.assertFalse(self.can_change("src.plain", "SET LOCAL ROLE {writer}", "DELETE FROM src.plain"))
        self.assertEqual(self.doctor()[1], {})

    def test_maintain_and_references_pass_and_are_named_as_not_checked(self):
        self.grant("GRANT MAINTAIN, REFERENCES ON src.plain TO {check}", undo=("REVOKE MAINTAIN, REFERENCES ON src.plain FROM {check}",))
        _code, failed, console, _result = self.doctor()
        self.assertEqual(failed, {})
        self.assertIn("the privileges MAINTAIN and REFERENCES, which change no rows of a table\n", console)

    def test_a_foreign_key_that_passes_changes_on_is_named_as_not_checked(self):
        self.as_owner("CREATE TABLE src.grp AS SELECT id FROM src.plain", "ALTER TABLE src.grp ADD PRIMARY KEY (id)",
                      "ALTER TABLE src.plain ADD CONSTRAINT grp_fk FOREIGN KEY (id) REFERENCES src.grp ON DELETE CASCADE")
        self.addCleanup(self.as_owner, "ALTER TABLE src.plain DROP CONSTRAINT grp_fk", "DROP TABLE src.grp")
        self.grant("GRANT SELECT, DELETE ON src.grp TO {check}", undo=())
        self.assertTrue(self.can_change("src.plain", "DELETE FROM src.grp WHERE id < 3"))
        _code, failed, console, _result = self.doctor()
        self.assertEqual(failed, {})
        document = (pgfixture.ROOT / "commands" / "xc-doctor.md").read_text(encoding="utf-8")
        for text in (console, " ".join(document.split())):
            self.assertIn("foreign keys with CASCADE or SET NULL", text)

    # ---- materialized views: MAINTAIN allows REFRESH -------------------------------------------------------
    MV = CONFIG + '[entities.mv]\ntable = "src.mv"\nkey = ["id"]\n'

    def materialized(self) -> None:
        """src.mv over src.plain, which got one more row after the view was filled."""
        self.as_owner("CREATE MATERIALIZED VIEW src.mv AS SELECT * FROM src.plain", "INSERT INTO src.plain VALUES (77, 77)",
                      f'GRANT SELECT ON src.mv TO "{self.fx.check}", "{self.writer}"')
        self.addCleanup(self.as_owner, "DROP MATERIALIZED VIEW src.mv", "DELETE FROM src.plain WHERE id = 77")

    def test_a_materialized_view_that_the_check_role_only_reads(self):
        self.materialized()
        self.grant("GRANT MAINTAIN ON src.plain TO {check}", undo=("REVOKE MAINTAIN ON src.plain FROM {check}",))
        self.assertFalse(self.can_change("src.mv", "REFRESH MATERIALIZED VIEW src.mv"))
        self.assertEqual(self.doctor(entities=self.MV)[1], {})

    def test_maintain_on_a_materialized_view(self):
        self.materialized()
        self.grant("GRANT MAINTAIN ON src.mv TO {check}", undo=("REVOKE MAINTAIN ON src.mv FROM {check}",))
        self.assertTrue(self.can_change("src.mv", "REFRESH MATERIALIZED VIEW src.mv"))
        _code, failed, _console, result = self.doctor(entities=self.MV)
        self.assertEqual(failed, {"no_write:mv": {**self.FOUR, "held": "MAINTAIN"}})
        self.assertIn("run REVOKE MAINTAIN ON src.mv FROM <check role>", result["next_safe_action"])
        self.assertLessEqual(result["next_safe_action"].count(". "), 1)

    def test_maintain_on_a_materialized_view_that_only_gold_sql_reads(self):
        self.materialized()
        self.grant("GRANT MAINTAIN ON src.mv TO {check}", undo=("REVOKE MAINTAIN ON src.mv FROM {check}",))
        _code, failed, _console, result = self.doctor(gold={"g": "SELECT id, qty AS q FROM src.mv"})
        self.assertEqual(failed, {"no_write_gold:g": {"tables": 1, "held": "MAINTAIN"}})
        self.assertIn("REVOKE MAINTAIN ON", result["next_safe_action"])

    def test_maintain_on_a_materialized_view_through_another_role(self):
        self.materialized()
        self.grant("GRANT MAINTAIN ON src.mv TO {writer}", "GRANT {writer} TO {check} WITH INHERIT FALSE, SET TRUE",
                   undo=("REVOKE {writer} FROM {check}", "REVOKE MAINTAIN ON src.mv FROM {writer}"))
        self.assertTrue(self.can_change("src.mv", "SET LOCAL ROLE {writer}", "REFRESH MATERIALIZED VIEW src.mv"))
        self.assertEqual(self.doctor(entities=self.MV)[1], {"no_write:mv": {**self.FOUR, "by_set_role": "MAINTAIN"}})

    def test_the_predefined_role_that_maintains_everything(self):
        self.materialized()
        self.grant("GRANT pg_maintain TO {check}", undo=("REVOKE pg_maintain FROM {check}",))
        self.assertTrue(self.can_change("src.mv", "REFRESH MATERIALIZED VIEW src.mv"))
        _code, failed, _console, result = self.doctor(entities=self.MV)
        self.assertEqual(failed, {"no_write:mv": {**self.FOUR, "held": "MAINTAIN", "by_set_role": "MAINTAIN"}},
                         "ordinary tables still pass")
        self.assertIn("REVOKE pg_maintain FROM <check role>", result["next_safe_action"])

    def test_maintain_on_a_materialized_view_under_a_view(self):
        self.materialized()
        self.as_owner("CREATE VIEW src.over_mv AS SELECT * FROM src.mv", f'GRANT SELECT ON src.over_mv TO "{self.fx.check}"')
        self.addCleanup(self.as_owner, "DROP VIEW src.over_mv")
        self.grant("GRANT MAINTAIN ON src.mv TO {check}", undo=("REVOKE MAINTAIN ON src.mv FROM {check}",))
        self.assertTrue(self.can_change("src.over_mv", "REFRESH MATERIALIZED VIEW src.mv"))
        self.assertEqual(self.doctor(entities=self.MV.replace('"src.mv"', '"src.over_mv"'))[1],
                         {"no_write:mv": {**self.FOUR, "related_tables": 1}})

    # ---- other roles ----------------------------------------------------------------------------------
    def test_a_role_that_the_check_role_can_switch_to(self):
        self.grant("GRANT UPDATE, DELETE ON src.plain TO {writer}", "GRANT {writer} TO {check} WITH INHERIT FALSE, SET TRUE",
                   undo=("REVOKE {writer} FROM {check}", "REVOKE UPDATE, DELETE ON src.plain FROM {writer}"))
        self.assertTrue(self.can_change("src.plain", "SET LOCAL ROLE {writer}", "DELETE FROM src.plain WHERE id < 3"))
        self.assert_found({"no_write:plain": {"by_set_role": "UPDATE,DELETE"}}, "the check role can switch to a role that may change src.plain")

    def test_a_role_two_steps_away(self):
        self.grant("GRANT UPDATE (qty) ON src.plain TO {writer}", "GRANT {writer} TO {group} WITH INHERIT FALSE, SET TRUE",
                   "GRANT {group} TO {check} WITH INHERIT FALSE, SET TRUE",
                   undo=("REVOKE {group} FROM {check}", "REVOKE {writer} FROM {group}", "REVOKE UPDATE (qty) ON src.plain FROM {writer}"))
        self.assertTrue(self.can_change("src.plain", "SET LOCAL ROLE {writer}", "UPDATE src.plain SET qty = 0"))
        self.assert_found({"no_write:plain": {"by_set_role": "UPDATE"}}, "can switch to a role")

    def test_the_predefined_role_that_writes_everything(self):
        self.grant("GRANT pg_write_all_data TO {check} WITH INHERIT FALSE, SET TRUE", undo=("REVOKE pg_write_all_data FROM {check}",))
        self.assertTrue(self.can_change("src.plain", "SET LOCAL ROLE pg_write_all_data", "INSERT INTO src.plain VALUES (9, 9)"))
        _code, failed, _console, _result = self.doctor()
        self.assertEqual(sorted(failed), ["no_write:par", "no_write:part", "no_write:plain", "no_write:vw", "no_write_gold:g"])
        self.assertEqual(failed["no_write:plain"]["by_set_role"], "INSERT,UPDATE,DELETE")

    def test_rights_that_a_membership_hands_on_lead_to_the_membership(self):
        """REVOKE on the tables changes nothing then. Rights that the membership does not have are named as before."""
        words = {"membership": "Revoke the membership", "tables": "revoke INSERT, UPDATE, DELETE, TRUNCATE and TRIGGER on them"}
        self.grant("GRANT pg_write_all_data TO {check}", undo=("REVOKE pg_write_all_data FROM {check}",))
        for step, other, grant in (("membership", "tables", ()),
                                   ("tables", "membership", ("GRANT TRUNCATE ON ALL TABLES IN SCHEMA src TO {check}",))):
            with self.subTest(step):
                self.grant(*grant, undo=("REVOKE TRUNCATE ON ALL TABLES IN SCHEMA src FROM {check}",))
                _code, failed, _console, result = self.doctor()
                held = failed["no_write:par"]["held"]
                self.assertEqual((held, failed["no_write:par"]["by_set_role"]),
                                 ("INSERT,UPDATE,DELETE" + (",TRUNCATE" if grant else ""), "INSERT,UPDATE,DELETE"))
                self.assertIn(words[step], result["next_safe_action"])
                self.assertNotIn(words[other], result["next_safe_action"])

    def test_the_admin_option_on_a_writing_role(self):
        self.grant("GRANT UPDATE ON src.plain TO {writer}", "GRANT {writer} TO {check} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE",
                   undo=("REVOKE {writer} FROM {check} CASCADE", "REVOKE UPDATE ON src.plain FROM {writer}"))
        self.assertTrue(self.can_change("src.plain", "GRANT {writer} TO {check} WITH INHERIT TRUE", "UPDATE src.plain SET qty = 0"))
        self.assert_found({"no_write:plain": {"by_set_role": "UPDATE"}}, "ADMIN OPTION on that role")

    def test_the_admin_option_of_a_role_that_is_only_inherited(self):
        self.grant("GRANT UPDATE ON src.plain TO {writer}", "GRANT {writer} TO {group} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE",
                   "GRANT {group} TO {check} WITH INHERIT TRUE, SET FALSE",
                   undo=("REVOKE {group} FROM {check}", "REVOKE {writer} FROM {group} CASCADE", "REVOKE UPDATE ON src.plain FROM {writer}"))
        self.assertTrue(self.can_change("src.plain", "GRANT {writer} TO {check} WITH INHERIT TRUE", "UPDATE src.plain SET qty = 0"))
        self.assert_found({"no_write:plain": {"by_set_role": "UPDATE"}}, "can switch to a role")

    def test_the_login_role_of_a_session_that_starts_as_another_role(self):
        self.grant("GRANT DELETE ON src.plain TO {check}", "GRANT {writer} TO {check}", "GRANT TEMPORARY ON DATABASE {db} TO {writer}",
                   "GRANT CREATE, USAGE ON SCHEMA sxc_out TO {writer}", "ALTER ROLE {check} SET role = {writer}",
                   undo=("ALTER ROLE {check} RESET role", "REVOKE ALL ON SCHEMA sxc_out FROM {writer}",
                         "REVOKE ALL ON DATABASE {db} FROM {writer}", "REVOKE {writer} FROM {check}",
                         "REVOKE DELETE ON src.plain FROM {check}"))
        self.assertFalse(self.can_change("src.plain", "DELETE FROM src.plain WHERE id < 3"))
        self.assertTrue(self.can_change("src.plain", "SET LOCAL ROLE NONE", "DELETE FROM src.plain WHERE id < 3"))
        self.assert_found({"no_write:plain": {"by_set_role": "DELETE"}}, "can switch to a role")

    # ---- related tables ---------------------------------------------------------------------------------
    def test_one_partition(self):
        self.grant("GRANT DELETE ON src.part_a TO {check}", undo=("REVOKE DELETE ON src.part_a FROM {check}",))
        self.assertTrue(self.can_change("src.part", "DELETE FROM src.part_a WHERE id < 4"))
        self.assert_found({"no_write:part": {"related_tables": 1}}, "the check role can change 1 table(s) behind src.part")

    def test_the_parent_of_a_partition_that_is_the_entity(self):
        self.grant("GRANT DELETE ON src.part TO {check}", undo=("REVOKE DELETE ON src.part FROM {check}",))
        self.assertTrue(self.can_change("src.part_a", "DELETE FROM src.part"))
        _code, failed, _console, _result = self.doctor(entities=self.CONFIG.replace('"src.part"', '"src.part_a"'))
        self.assertEqual(failed, {"no_write:part": {**self.FOUR, "related_tables": 1}})

    def test_an_inheritance_child(self):
        self.grant("GRANT UPDATE ON src.child TO {check}", undo=("REVOKE UPDATE ON src.child FROM {check}",))
        self.assertTrue(self.can_change("src.par", "UPDATE src.child SET qty = 0"))
        self.assert_found({"no_write:par": {"related_tables": 1}}, "an inheritance parent or child")

    def test_the_table_under_a_view_of_a_view(self):
        self.grant("GRANT USAGE ON SCHEMA hid TO {check}", "GRANT UPDATE ON hid.base TO {check}",
                   undo=("REVOKE ALL ON hid.base FROM {check}", "REVOKE ALL ON SCHEMA hid FROM {check}"))
        self.assertTrue(self.can_change("src.vw", "UPDATE hid.base SET qty = 0"))
        self.assert_found({"no_write:vw": {"related_tables": 1}}, "a table under the view")

    def test_the_owner_of_the_schema_of_a_table_under_a_view(self):
        self.grant("ALTER SCHEMA hid OWNER TO {check}", undo=("ALTER SCHEMA hid OWNER TO {owner}",))
        self.assert_found({"no_write:vw": {"related_tables": 1}}, "a table under the view")

    # ---- functions ----------------------------------------------------------------------------------------
    def test_a_definer_function_that_writes(self):
        self.grant('SET ROLE {owner}', "CREATE FUNCTION src.fix(n int) RETURNS void " + self.FIX.format("VOLATILE"),
                   undo=("DROP FUNCTION src.fix(int)",))        # PUBLIC may execute a new function
        self.assertTrue(self.can_change("src.plain", "SELECT src.fix(1)"))
        self.assert_found({name: {"definer_functions": 1} for name in
                           ("no_write:plain", "no_write:part", "no_write:par", "no_write:vw", "no_write_gold:g")},
                          "may call 1 SECURITY DEFINER function(s)")

    def test_a_definer_function_that_a_role_one_switch_away_may_call(self):
        self.grant('SET ROLE {owner}', "CREATE FUNCTION src.fix(n int) RETURNS void " + self.FIX.format("VOLATILE"),
                   "REVOKE EXECUTE ON FUNCTION src.fix(int) FROM PUBLIC", "GRANT EXECUTE ON FUNCTION src.fix(int) TO {writer}",
                   "RESET ROLE", "GRANT {writer} TO {check} WITH INHERIT FALSE",
                   undo=("REVOKE {writer} FROM {check}", "DROP FUNCTION src.fix(int)"))
        self.assertTrue(self.can_change("src.plain", "SET LOCAL ROLE {writer}", "SELECT src.fix(1)"))
        self.assertEqual(self.doctor()[1]["no_write:plain"], {**self.FOUR, "definer_functions": 1})

    def test_definer_functions_whose_text_can_write(self):
        """A body written as BEGIN ATOMIC is not in pg_proc.prosrc, and dynamic SQL can be anything."""
        for statement in ("CREATE FUNCTION src.fix() RETURNS void LANGUAGE sql SECURITY DEFINER "
                          "BEGIN ATOMIC UPDATE src.plain SET qty = 0; END",
                          "CREATE FUNCTION src.fix() RETURNS void LANGUAGE sql SECURITY DEFINER AS "
                          "'/* first */ UPDATE src.plain SET qty = 0; /* second */'",
                          "CREATE FUNCTION src.fix() RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS "
                          "'BEGIN eXecute ''up'' || ''date src.plain SET qty = 0''; END'",
                          "CREATE FUNCTION src.fix() RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS "
                          "'BEGIN EXECUTE format(''delete from src.%I'', ''plain''); END'",
                          "CREATE FUNCTION src.fix() RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS "
                          "'BEGIN DO $d$ BEGIN UPDATE src.plain SET qty = 0; END $d$; END'",
                          "CREATE FUNCTION src.fix() RETURNS void LANGUAGE sql SECURITY DEFINER AS "
                          "'SELECT ''last read''; UPDATE src.plain SET qty = 0'",
                          "CREATE FUNCTION src.fix() RETURNS void LANGUAGE sql SECURITY DEFINER "
                          "SET standard_conforming_strings = off AS $f$SELECT 'it\\''; UPDATE src.plain SET qty = 0; SELECT '\\''$f$"):
            with self.subTest(statement):
                self.as_owner(statement)
                try:
                    self.assertTrue(self.can_change("src.plain", "SELECT src.fix()"))
                    self.assertEqual(self.doctor()[1]["no_write:plain"], {**self.FOUR, "definer_functions": 1})
                finally:
                    self.as_owner("DROP FUNCTION src.fix()")

    WRITING = ("/* a */ UPDATE t SET x = 1; /* b */", "/*** a ***/\nDELETE FROM t;\n/** b **/", "UPDATE/**/t SET x = 1",
               "-- see /* here\nUPDATE t SET x = 1 -- and */ there", "SELECT '--'; UPDATE t SET x = 1",
               "SELECT '/*'; UPDATE t SET x = 1; SELECT '*/'", 'SELECT 1 AS "a--b"; UPDATE t SET x = 1',
               "-- don't\nSELECT '--'; UPDATE t SET x = 1", "SELECT 'it''s', '--'; UPDATE t SET x = 1",
               "SELECT E'\\'', '--'; UPDATE t SET x = 1", "SELECT 1 AS \"it's\", '--'; UPDATE t SET x = 1",
               "SELECT 'last update: '; DELETE FROM t", "SELECT $q$it's$q$; UPDATE t SET x = 'b'", "EXECUTE 'update t set x = 1'",
               "EXECUTE format('delete from %I', 't')", "SELECT 'x'; DO 'BEGIN DELETE FROM t; END'")
    READING = ("/* don't update\n rows */ SELECT 1 -- or delete", "/* insert */ SELECT 1; /*** delete ***/",
               "SELECT 'it''s' -- don't update\n, 1 /* or delete */", "SELECT last_update, updated FROM t", "SELECT 1\n-- delete",
               "SELECT 'last update: ' || count(*) FROM t", "SELECT 'a -- b', 'insert /*', '*/ delete'",
               "SELECT E'it\\'s an update'", "SELECT $q$don't delete$q$, $$ or insert $$", 'SELECT 1 AS "update", 2 AS "a""drop"',
               "SELECT 'how to execute an update'", "SELECT date'2026-01-01', 'grant'")

    def test_what_is_a_statement_in_the_text_of_a_function(self):
        """A statement that writes counts wherever comments and strings stand, and a word inside one of them does not:
        such a function is undecided."""
        table = self.scalar("SELECT CAST('src.plain'::regclass::oid AS bigint)")
        self.addCleanup(self.as_owner, "DROP FUNCTION IF EXISTS src.fix()")
        owner, check = db.connect("SXC_PG_OWNER_DSN"), db.connect("SXC_PG_DSN")
        self.addCleanup(owner.close)
        self.addCleanup(check.close)
        owner.run("SET check_function_bodies = off")                          # the tables of these texts do not exist
        for texts, expected in ((self.WRITING, (1, 0)), (self.READING, (0, 1))):
            for text in texts:
                with self.subTest(text):
                    owner.run("CREATE OR REPLACE FUNCTION src.fix() RETURNS void LANGUAGE sql SECURITY DEFINER AS "
                              f"$body${text}$body$")
                    found = write_access.to_tables(check, db.server_version_num(check), {"plain": [table]})["plain"]
                    self.assertEqual((found.functions, found.undecided_functions), expected)

    def test_a_definer_function_that_only_says_update(self):
        self.grant('SET ROLE {owner}', "CREATE FUNCTION src.state() RETURNS text LANGUAGE sql SECURITY DEFINER AS "
                   "$f$SELECT 'last update: ' || count(*) FROM src.plain$f$", undo=("DROP FUNCTION src.state()",))
        self.assertFalse(self.can_change("src.plain", "SELECT src.state()"))
        code, failed, console, result = self.doctor()
        self.assertEqual((code, failed), (EXIT_PASS, {}), console)
        self.assertIn("may use 1 SECURITY DEFINER function(s)", console)

    def test_the_remedy_says_that_a_function_may_write(self):
        """The function writes, but to a table that no entry of the configuration reads: doctor cannot tell."""
        self.grant('SET ROLE {owner}', "CREATE TABLE hid.log (at timestamptz)",
                   "CREATE FUNCTION src.note() RETURNS void LANGUAGE sql SECURITY DEFINER AS 'INSERT INTO hid.log VALUES (now())'",
                   undo=("DROP FUNCTION src.note()", "DROP TABLE hid.log"))
        _code, failed, _console, result = self.doctor()
        self.assertEqual(failed["no_write:plain"], {**self.FOUR, "definer_functions": 1})
        self.assertIn("1 SECURITY DEFINER function(s) that may write and whose owner may change", result["next_safe_action"])

    def test_definer_functions_that_cannot_be_judged_are_not_proven(self):
        self.grant('SET ROLE {owner}',
                   "CREATE FUNCTION src.look(n int) RETURNS bigint LANGUAGE sql STABLE SECURITY DEFINER AS "
                   "'SELECT count(*) FROM src.plain WHERE id = n'",
                   "CREATE FUNCTION src.plus(n int) RETURNS int LANGUAGE sql SECURITY DEFINER AS "
                   "'/* no update of\n rows */ SELECT n + 1 -- or delete'",
                   "CREATE FUNCTION src.audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS "
                   "'BEGIN UPDATE src.plain SET qty = 0; RETURN NEW; END'",
                   undo=("DROP FUNCTION src.look(int)", "DROP FUNCTION src.plus(int)", "DROP FUNCTION src.audit()"))
        _code, failed, console, result = self.doctor()
        self.assertEqual(failed, {}, console)
        lines = [line for line in result["not_proven"] if "SECURITY DEFINER" in line and line.startswith("privileges:no_write")]
        self.assertEqual(len(lines), 1, result["not_proven"])
        self.assertIn("may use 3 SECURITY DEFINER function(s)", lines[0])

    def test_definer_functions_that_lead_nowhere_are_not_mentioned(self):
        self.grant("CREATE FUNCTION hid.fix(n int) RETURNS void " + self.FIX.format("VOLATILE"),          # no USAGE on hid
                   "CREATE FUNCTION src.locked(n int) RETURNS void " + self.FIX.format("VOLATILE"),
                   "REVOKE EXECUTE ON FUNCTION src.locked(int) FROM PUBLIC",
                   "CREATE FUNCTION src.harmless() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
                   "ALTER FUNCTION src.harmless() OWNER TO {group}",
                   undo=("DROP FUNCTION hid.fix(int)", "DROP FUNCTION src.locked(int)", "DROP FUNCTION src.harmless()"))
        self.assertFalse(self.can_change("src.plain", "SELECT src.locked(1)"))
        _code, failed, _console, result = self.doctor()
        self.assertEqual((failed, [line for line in result["not_proven"] if "function(s)" in line]), ({}, []))

    def test_the_statements_of_the_document_name_the_objects(self):
        """Results only count; commands/xc-doctor.md has the statements that list the objects in psql."""
        document = (pgfixture.ROOT / "commands" / "xc-doctor.md").read_text(encoding="utf-8")
        block = document.split("### Which object is it?")[1].split("```sql\n")[1].split("```")[0]
        tables, functions, rest = block.split(";")
        self.assertEqual((rest.strip(), self.as_check(tables), self.as_check(functions)), ("", [], []))
        self.grant("GRANT DELETE ON src.part_a TO {check}", "GRANT UPDATE ON src.plain TO {writer}",
                   "GRANT {writer} TO {check} WITH INHERIT FALSE", 'SET ROLE {owner}',
                   "CREATE FUNCTION src.fix(n int) RETURNS void " + self.FIX.format("VOLATILE"),
                   undo=("DROP FUNCTION src.fix(int)", "REVOKE {writer} FROM {check}", "REVOKE UPDATE ON src.plain FROM {writer}",
                         "REVOKE DELETE ON src.part_a FROM {check}"))
        self.assertEqual([r[0] for r in self.as_check(tables)], ["src.part_a"])
        self.assertEqual([r[0] for r in self.as_check(f'SET ROLE "{self.writer}"', tables)], ["src.plain"])
        self.assertEqual([(r[0], r[2]) for r in self.as_check(functions)], [("src.fix(integer)", "v")])

    # ---- what the role is -----------------------------------------------------------------------------------
    def assert_attribute(self, name: str) -> None:
        _code, failed, _console, result = self.doctor()
        self.assertEqual(sorted(failed), ["no_write:par", "no_write:part", "no_write:plain", "no_write:vw", "no_write_gold:g"])
        self.assertEqual({d["role_attributes"] for d in failed.values()}, {name})
        self.assertIn(f"more than a reader ({name})", result["next_safe_action"])

    def test_a_superuser(self):
        self.grant("ALTER ROLE {check} SUPERUSER", undo=("ALTER ROLE {check} NOSUPERUSER",))
        self.assertTrue(self.can_change("src.plain", "DELETE FROM src.plain"))
        self.assert_attribute("SUPERUSER")

    def test_a_role_that_can_become_a_superuser(self):
        self.grant("ALTER ROLE {writer} SUPERUSER", "GRANT {writer} TO {check} WITH INHERIT FALSE",
                   undo=("REVOKE {writer} FROM {check}", "ALTER ROLE {writer} NOSUPERUSER"))
        self.assertTrue(self.can_change("src.plain", "SET LOCAL ROLE {writer}", "DELETE FROM src.plain"))
        self.assert_attribute("SUPERUSER")

    def test_a_role_that_creates_roles(self):
        self.grant("ALTER ROLE {check} CREATEROLE", undo=("ALTER ROLE {check} NOCREATEROLE",))
        self.assert_attribute("CREATEROLE")

    def test_the_owner_of_the_database(self):
        self.grant("ALTER DATABASE {db} OWNER TO {check}", undo=("ALTER DATABASE {db} OWNER TO postgres",))
        self.assert_attribute("database_owner")

    def test_a_role_that_runs_programs_on_the_server(self):
        self.grant("GRANT pg_execute_server_program TO {check}", undo=("REVOKE pg_execute_server_program FROM {check}",))
        self.assert_attribute("pg_execute_server_program")

    def test_a_role_that_writes_files_on_the_server(self):
        self.grant("GRANT pg_write_server_files TO {check}", undo=("REVOKE pg_write_server_files FROM {check}",))
        self.assert_attribute("pg_write_server_files")
        self.grant("REVOKE pg_write_server_files FROM {check}", undo=())
        self.assertEqual(self.doctor()[1], {})

    # ---- tables that only gold SQL reads ---------------------------------------------------------------------
    def test_a_table_that_only_gold_sql_reads(self):
        self.grant("GRANT DELETE ON src.goldonly TO {check}", undo=("REVOKE DELETE ON src.goldonly FROM {check}",))
        self.assertTrue(self.can_change("src.goldonly", "DELETE FROM src.goldonly WHERE id < 3"))
        self.assert_found({"no_write_gold:g": {"held": "DELETE"}}, "the 1 table(s) that only gold query g reads")

    def test_a_membership_that_gives_the_right_to_a_table_without_an_entity(self):
        """The check role inherits the right and cannot switch to its role: REVOKE on the table changes nothing then."""
        self.grant("GRANT DELETE ON src.goldonly TO {writer}", "GRANT {writer} TO {check} WITH INHERIT TRUE, SET FALSE",
                   undo=("REVOKE {writer} FROM {check}", "REVOKE DELETE ON src.goldonly FROM {writer}"))
        self.assertTrue(self.can_change("src.goldonly", "DELETE FROM src.goldonly WHERE id < 3"))
        for name, entries in (("no_write_gold:g", {}), ("no_write_shape:limits", {"gold": {}, "shapes": {"limits": self.LIMITS}})):
            with self.subTest(name):
                _code, failed, _console, result = self.doctor(**entries)
                self.assertEqual(failed, {name: {"tables": 1, "held": "DELETE"}})
                self.assertIn("on them (or its membership in a role that has these rights)", result["next_safe_action"])

    def test_a_table_under_a_view_that_only_gold_sql_reads(self):
        self.grant("GRANT USAGE ON SCHEMA hid TO {check}", "GRANT UPDATE ON hid.gold_base TO {check}",
                   undo=("REVOKE ALL ON hid.gold_base FROM {check}", "REVOKE ALL ON SCHEMA hid FROM {check}"))
        self.assertTrue(self.can_change("src.gold_vw", "UPDATE hid.gold_base SET qty = 0"))
        _code, failed, _console, _result = self.doctor(gold={"g": "SELECT id, qty AS q FROM src.gold_vw"})
        self.assertEqual(failed, {"no_write_gold:g": {"tables": 2, "held": "UPDATE"}})

    def test_a_gold_query_that_cannot_be_prepared_is_named(self):
        self.grant("GRANT DELETE ON src.goldonly TO {check}", undo=("REVOKE DELETE ON src.goldonly FROM {check}",))
        _code, failed, _console, result = self.doctor(gold={"a": "SELECT id, qty AS q FROM src.not_there", "g": self.ONLY_GOLD})
        self.assertEqual(sorted(failed), ["no_write_gold:g"])                 # the next query is still looked at
        lines = [line for line in result["not_proven"] if "gold queries" in line]
        self.assertEqual(len(lines), 1, result["not_proven"])
        self.assertIn("could not prepare the gold queries a (SQLSTATE 42P01)", lines[0])
        self.assertNotIn("not_there", json.dumps(result))

    # ---- tables that only an sql_violation reads -------------------------------------------------------------
    LIMITS = "EXISTS (SELECT 1 FROM src.goldonly g WHERE g.id = t.id AND g.qty < t.qty) -- no table of an entity"

    def test_a_table_that_only_an_sql_violation_reads(self):
        """build reads it, so nothing may write to it either; doctor did not say a word about such a table."""
        _code, failed, _console, result = self.doctor(gold={}, shapes={"own": "t.qty < 0", "limits": self.LIMITS})
        check = check_of(result, "privileges:no_write_shape:limits")
        self.assertEqual((failed, check["status"], check["config_ref"], check["detail"]),
                         ({}, "pass", "shapes[1] limits", {"tables": 1, "held": ""}))
        self.grant("GRANT DELETE ON src.goldonly TO {check}", undo=("REVOKE DELETE ON src.goldonly FROM {check}",))
        self.assertTrue(self.can_change("src.goldonly", "DELETE FROM src.goldonly WHERE id < 3"))
        _code, failed, _console, result = self.doctor(gold={}, shapes={"own": "t.qty < 0", "limits": self.LIMITS})
        self.assertEqual(failed, {"no_write_shape:limits": {"tables": 1, "held": "DELETE"}})
        self.assertIn("can change the 1 table(s) that only the sql_violation of shape limits reads", result["next_safe_action"])
        self.assertLessEqual(result["next_safe_action"].count(". "), 1)

    def test_a_table_under_a_view_that_only_an_sql_violation_reads(self):
        self.grant("GRANT USAGE ON SCHEMA hid TO {check}", "GRANT UPDATE ON hid.gold_base TO {check}",
                   undo=("REVOKE ALL ON hid.gold_base FROM {check}", "REVOKE ALL ON SCHEMA hid FROM {check}"))
        _code, failed, _console, _result = self.doctor(shapes={"limits": "t.qty > (SELECT max(qty) FROM src.gold_vw)"})
        self.assertEqual(failed, {"no_write_shape:limits": {"tables": 2, "held": "UPDATE"}})

    def test_an_sql_violation_over_tables_of_entities_has_no_check(self):
        """What a predicate over its own row, over another entity, or over a table of the output schema reads is covered."""
        self.as_check("CREATE TABLE sxc_out.own_table (id int, qty int)")
        _code, failed, _console, result = self.doctor(shapes={
            "own": "t.qty < 0 /* a :name */", "other": "EXISTS (SELECT 1 FROM src.vw v WHERE v.id = t.id AND v.qty::int > 90)",
            "output": "t.id IN (SELECT id FROM sxc_out.own_table)"})
        self.assertEqual((failed, [c["id"] for c in result["checks"] if "no_write_shape" in c["id"]]), ({}, []))
        self.assertEqual([line for line in result["not_proven"] if "could not prepare" in line], [])

    def test_an_array_slice_in_an_sql_violation(self):
        """build sends the predicate as it is. The driver takes the `:2` of a slice for a parameter, so doctor said of a
        correct shape that PostgreSQL could not prepare it, and did not look at the tables that it reads."""
        part = "(ARRAY[t.id, t.id])[1:2] = ARRAY[0, 0]"
        predicates = {"own": f"{part} -- it's :x", "limits": f"{part} OR {self.LIMITS}"}
        _code, failed, _console, result = self.doctor(gold={}, shapes=predicates)
        self.assertEqual([line for line in result["not_proven"] if "could not prepare" in line], [])
        self.assertEqual((failed, [c["id"] for c in result["checks"] if "no_write_shape" in c["id"]]),
                         ({}, ["privileges:no_write_shape:limits"]))
        self.grant("GRANT DELETE ON src.goldonly TO {check}", undo=("REVOKE DELETE ON src.goldonly FROM {check}",))
        self.assertEqual(self.doctor(gold={}, shapes=predicates)[1], {"no_write_shape:limits": {"tables": 1, "held": "DELETE"}})

    def test_an_sql_violation_never_runs_in_doctor(self):
        """A text of two statements is refused, not run, and neither is a parameter taken for one."""
        _code, _failed, _console, result = self.doctor(gold={}, shapes={
            "two": "t.id < 0); SELECT pg_sleep(60); SELECT (true", "colon": "t.qty > :x"})
        lines = [line for line in result["not_proven"] if "could not prepare" in line]
        self.assertEqual(len(lines), 1, result["not_proven"])
        self.assertIn("the sql_violation of the shapes two (SQLSTATE 42601), colon (SQLSTATE 42601), so doctor", lines[0])

    def test_an_sql_violation_that_cannot_be_prepared_is_named(self):
        self.grant("GRANT DELETE ON src.goldonly TO {check}", undo=("REVOKE DELETE ON src.goldonly FROM {check}",))
        _code, failed, _console, result = self.doctor(gold={}, shapes={
            "a": "t.id IN (SELECT id FROM src.not_there)", "b": "t.missing > 0", "limits": self.LIMITS})
        self.assertEqual(sorted(failed), ["no_write_shape:limits"])            # the next shape is still looked at
        lines = [line for line in result["not_proven"] if "could not prepare" in line]
        self.assertEqual(len(lines), 1, result["not_proven"])
        self.assertIn("the sql_violation of the shapes a (SQLSTATE 42P01), b (SQLSTATE 42703), so doctor does not know", lines[0])
        self.assertNotIn("not_there", json.dumps(result))


class ConnectionTest(ProtectCase):
    """P6: the parameters of the DSN that have an effect, and how long a statement may take."""

    database = "connection"

    def connect(self, query: str = ""):
        with mock.patch.dict(os.environ, {"SXC_PG_DSN": os.environ["SXC_PG_DSN"] + query}):
            conn = db.connect("SXC_PG_DSN")
        self.addCleanup(conn.close)
        return conn

    def test_the_session_has_what_the_dsn_asks_for(self):
        conn = self.connect("?application_name=nightly&connect_timeout=7&options=-c%20work_mem%3D7MB%20-c%20search_path%3Dsxc_out")
        self.assertEqual([conn.run(f"SHOW {name}")[0][0] for name in ("application_name", "work_mem", "search_path")],
                         ["nightly", "7MB", "sxc_out"])
        self.assertEqual(conn._usock.gettimeout(), db.CONNECT_TIMEOUT_S)         # the 7 seconds were for the attempt
        self.assertEqual(self.connect().run("SHOW application_name")[0][0], "semantic-crosscheck")

    def test_an_option_that_the_server_refuses(self):
        with self.assertRaises(StageError) as caught:
            self.connect("?options=-c%20no_such_setting%3D1")
        self.assertIn("DatabaseError, SQLSTATE 42704", str(caught.exception))

    def test_a_statement_may_run_as_long_as_its_own_limit_allows(self):
        """The limit of the connection attempt stayed on the socket and ended every statement after 30 seconds."""
        conn = self.connect()                                # a busy computer needs longer than 3 seconds for a session
        conn._usock.settimeout(3)                            # what an attempt with this limit leaves behind
        with mock.patch.object(db, "CONNECT_TIMEOUT_S", 3):
            for transaction in (db.read_only, db.write_tx):
                with self.subTest(transaction.__name__):
                    with transaction(conn, 20000):
                        self.assertEqual(conn.run("SELECT count(*) FROM pg_sleep(4)"), [[1]])
                    self.assertEqual(conn._usock.gettimeout(), 3)

    def test_the_runtime_probe_keeps_its_own_deadline(self):
        """It opens its connection itself, with a short limit for every read, also inside read_only()."""
        conn = runtime_provenance._connect("SXC_PG_DSN")
        self.addCleanup(conn.close)
        limits = [conn._usock.gettimeout()]
        with db.read_only(conn, 1000):
            limits.append(conn._usock.gettimeout())
        self.assertEqual([*limits, conn._usock.gettimeout()], [runtime_provenance.PROBE_TIMEOUT_S] * 3)

    def test_a_server_that_falls_silent_does_not_hold_the_tool(self):
        conn = self.connect()
        with mock.patch.object(db, "CONNECT_TIMEOUT_S", 1):
            start = time.monotonic()
            with self.assertRaises(Exception) as caught:
                with db.read_only(conn, 1000):
                    conn.run("SET LOCAL statement_timeout = 0")
                    conn.run("SELECT pg_sleep(60)")
            self.assertLess(time.monotonic() - start, pgfixture.limit(30), caught.exception)


@unittest.skipUnless(CUBE_READY, "SXC_TEST_ADMIN_DSN, Node.js and the Cube adapter are needed")
class CubeTextTest(ProtectCase):
    """P4: a filter value that the configuration accepts selects the same rows in Cube as in PostgreSQL. Next to each value
    stands a decoy, the text that a wrong escape would ask for; the quantities are powers of two, so a sum names its rows."""

    database = "cubetext"
    ROWS = (("O'Brien", 1), ("OBrien", 2), ("O''Brien", 4), ("50%", 8), ("50", 16), ("50%%", 32), ('say "hi"', 64),
            ("say hi", 128), ('say \\"hi\\"', 256), ("\ud655\uc815", 512), ("\ud655", 1024), ("", 2048), (" ", 4096),
            ("null", 8192), (None, 16384), ("back\\slash", 32768), ("backslash", 65536), ("FIRM", 131072),
            ("a\u2028b", 1 << 18), ("a\u2029b", 1 << 19), ("a\x85b", 1 << 20), ("a b", 1 << 21), ("a\nb", 1 << 22),
            ("a\r\nb", 1 << 23), ("a\tb", 1 << 24))
    FILTERS = {"quote": ("filter", ["O'Brien"], 1), "percent": ("filter", ["50%"], 8), "double": ("filter", ['say "hi"'], 64),
               "korean": ("filter", ["\ud655\uc815"], 512), "empty": ("filter", [""], 2048),
               "all": ("filter", ["O'Brien", "50%", 'say "hi"', "\ud655\uc815", ""], 1 + 8 + 64 + 512 + 2048),
               "trimmed": ("filter_normalized", ["O'BRIEN", "50%", 'SAY "HI"', "\ud655\uc815", ""], 1 + 8 + 64 + 512 + 2048 + 4096),
               "separators": ("filter", ["a\u2028b", "a\u2029b", "a\x85b"], (1 << 18) + (1 << 19) + (1 << 20)),
               "tab": ("filter", ["a\tb"], 1 << 24), "firm": ("filter", ["FIRM"], 131072)}
    # what _lit wrote until v0.66 for values that the configuration refuses now
    UNSAFE = {"m_backslash": "back\\slash", "m_newline": "a\nb", "m_crlf": "a\r\nb"}

    client = None

    def setUp(self):
        super().setUp()
        if self.client is None:
            type(self).client = self.start()

    def start(self):
        """One Cube server for all tests of the class, with the DSN's parameters that Cube has to pass on."""
        self.as_owner("CREATE TABLE sxc_demo.labelled (id int PRIMARY KEY, part_id text, label text, qty numeric)",
                      "CREATE TABLE sxc_demo.labelled_part AS SELECT 'P1' AS part_id",
                      f'GRANT SELECT ON sxc_demo.labelled, sxc_demo.labelled_part TO "{self.fx.check}"')
        owner = db.connect("SXC_PG_OWNER_DSN")
        try:
            for i, (label, qty) in enumerate(self.ROWS):
                owner.run("INSERT INTO sxc_demo.labelled VALUES (:i, 'P1', :l, :q)", i=i, l=label, q=qty)
        finally:
            owner.close()
        text = ('version = 1\n[source]\nschemas = ["sxc_demo"]\n[entities.item]\ntable = "sxc_demo.labelled"\nkey = ["id"]\n'
                '[entities.part]\ntable = "sxc_demo.labelled_part"\nkey = ["part_id"]\n')
        for name, (key, values, _expected) in self.FILTERS.items():
            text += (f'[measures.{name}]\nentity = "item"\ncolumn = "qty"\nagg = "sum"\nby = "part_id"\nnode = "part"\n'
                     f"{key} = {{ label = {json.dumps(values, ensure_ascii=False)} }}\n")
        cfg = config.loads(text.encode("utf-8"), self.tmp / "crosscheck.toml")
        conn = db.connect("SXC_PG_DSN")
        try:
            cubes = cube_gen.generate(cfg, conn)[0]["cubes"]
        finally:
            conn.close()
        part, firm = (next(c for c in cubes if c["name"] == name) for name in ("part", "m_firm"))
        for name, value in self.UNSAFE.items():
            cubes.append({**firm, "name": name, "sql": firm["sql"].replace("'FIRM'", f"'{value}'")})
            part["joins"].append({"name": name, "relationship": "one_to_one", "sql": f'{{CUBE}}."part_id" = {{{name}}}.key'})
        names = ("application_name", "work_mem", "default_transaction_read_only")
        session = {"name": "session", "sql": "SELECT " + ", ".join(f"current_setting('{n}') AS {n}" for n in names),
                   "dimensions": [{"name": n, "sql": n, "type": "string"} for n in names]}
        cube_gen.write_model({"cubes": [*cubes, session]}, self.tmp / "cube" / "model")
        os.environ["SXC_PG_DSN"] += ("?application_name=nightly&options=-c%20work_mem%3D3MB"
                                     "%20-c%20default_transaction_read_only%3Doff")
        server = cube_run.serve(cfg, self.tmp / "cube", self.tmp / "cube" / "server.log")
        client = server.__enter__()
        type(self).addClassCleanup(server.__exit__, None, None, None)
        return client

    def total(self, cube: str, *others: str) -> int | None:
        """The value of the cube for P1, alone or next to the values of other cubes (Cube writes its SQL in another way then)."""
        key = "part.part_id" if others else f"{cube}.key"
        rows = self.client.load({"dimensions": [key], "measures": [f"{name}.value" for name in (cube, *others)]})
        self.assertEqual([r[key] for r in rows], ["P1"])
        return None if rows[0][f"{cube}.value"] is None else int(rows[0][f"{cube}.value"])

    def test_accepted_values_select_their_own_rows(self):
        for name, (_key, _values, expected) in self.FILTERS.items():
            for others in ((), ("m_percent",) if name == "firm" else ("m_firm",)):
                with self.subTest(name, others=others):
                    self.assertEqual(self.total(f"m_{name}", *others), expected)

    def test_refused_values_would_select_other_rows(self):
        """Why they are refused. When a later Cube takes one of them literally, this test fails and the limit can go."""
        rows = dict(self.ROWS)
        self.assertEqual(self.total("m_backslash"), rows["backslash"])
        self.assertEqual(self.total("m_crlf"), rows["a\nb"])
        self.assertEqual(self.total("m_newline"), rows["a\nb"])                  # right by itself
        self.assertIsNone(self.total("m_newline", "m_firm"))                    # and no row next to another measure

    def test_the_options_of_the_dsn_reach_cube_and_its_transactions_stay_read_only(self):
        names = [f"session.{n}" for n in ("application_name", "work_mem", "default_transaction_read_only")]
        self.assertEqual(self.client.load({"dimensions": names}), [dict(zip(names, ("nightly", "3MB", "on"), strict=True))])


del ProtectCase   # the base class has no tests of its own

if __name__ == "__main__":
    unittest.main()
