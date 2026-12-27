"""v0.67.0, build and doctor against PostgreSQL 17: nothing that the tool did not make is changed or deleted.

Skipped unless SXC_TEST_ADMIN_DSN is set. Every class works in its own throw-away database with its own loader and
check roles (tests/pgfixture.py); the names are always taken from the fixture object.
"""

import contextlib
import copy
import io
import json
import os
import tempfile
import types
import unittest
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import closure, config, db, marks, shapes, stage_build
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_FAIL, EXIT_PASS

PREFIX = "sxc_t_v0670"
DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
CLOSURE, CYCLES = "sxc_out.has_component_closure", "sxc_out.has_component_cycles"
VIEWS = tuple(f"sxc_out.v_shape_{s}" for s in ("child_exists", "qty_positive", "stock_nonnegative", "open_le_total"))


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
        self.assertTrue(check_of(result, "closure_apply:has_component")["detail"]["other_definition_replaced"])
        code, console, _result = self.build(cfg=edited)
        self.assertEqual(code, EXIT_PASS, console)
        self.assertNotIn("replaced", console)                # the new definition is the known one now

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
        self.as_check(f"INSERT INTO {CLOSURE} SELECT 'GONE' || g, 'X', 1, 1, 1, 1 FROM generate_series(1, 7) g")
        code, console, result = self.build()
        self.assertEqual(code, EXIT_PASS, console)
        self.assertEqual(check_of(result, "closure_apply:has_component")["detail"]["merge"],
                         {"insert": 0, "update": 0, "delete": 7})
        self.assertIn(f"NOTE  {CLOSURE}: 7 rows deleted", console)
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


del ProtectCase   # the base class has no tests of its own

if __name__ == "__main__":
    unittest.main()
