"""Integration tests: a pass belongs to one database, one state of the source data and the generated tables and files.

build and report run for real through sxc.main on a throw-away database. reason, cube and verify are stand-ins that
return a prepared result (cube writes the real model files): origin.py works around them as around the real stages, and
that is what is tested here. Every change is made in the database or in a copy of the finished run and taken back."""

import contextlib
import dataclasses
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, cube_gen, data_rules_sql, db, origin, provenance, report, stage_cube, stage_reason, stage_verify
from semantic_crosscheck.result import Result

ENV, OWNER_ENV = "SXC_PG_DSN", "SXC_PG_OWNER_DSN"
STAGES = ("build", "reason", "cube", "verify")
NO_DOCTOR = ("stage doctor was not run, so the check role's privileges (read-only on the source tables) and the optional components were "
             "not verified")
# read by gold SQL only: a table through a view, and a table by its name
EXTRA_GOLD = """
[[gold]]
id = "q06_plants"
sql = "gold/q06_plants.sql"
key = "part_id"
[gold.cube_query]
dimensions = ["part.part_id"]
[gold.map]
part_id = "part.part_id"
"""
EXTRA_SQL = """SELECT p.part_id, count(v.plant_id) + (SELECT count(*) FROM sxc_demo.holiday h WHERE h.day > DATE '2026-01-01') AS n
FROM sxc_demo.part p LEFT JOIN sxc_demo.v_plant v ON v.city = p.part_class
GROUP BY p.part_id
"""
# build writes a view for each rule and, because of the subject, v_rules_subjects
DATA_RULES = """version = 1

[[rule]]
id = "big_quantity"
kind = "row"
entity = "bom_line"
severity = "violation"
where = [{ column = "qty_per", op = "gt", value = "500" }]
report = { columns = ["parent_id", "child_id", "qty_per"] }

[[rule]]
id = "unknown_parent"
kind = "row"
entity = "bom_line"
severity = "violation"
where = [{ end = "parent", exists = false }]
report = { distinct = "parent_id" }
subject = "parent_id"
"""


def setUpModule():
    if not pgfixture.available():
        raise unittest.SkipTest("SXC_TEST_ADMIN_DSN is not set")


def quiet(argv: list) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = sxc.main([str(a) for a in argv])
    return code, buf.getvalue()


def lines(console: str) -> list[str]:
    """The NOT PROVEN lines without the one every run without a revision query has."""
    return [line.split("NOT PROVEN", 1)[1].strip() for line in console.splitlines()
            if "NOT PROVEN" in line and provenance.UNBOUND_NOTE not in line and "runtime evidence is unbound" not in line]


class OriginCase(unittest.TestCase):
    """One database and one finished run for all tests of a class."""
    database = "sxc_test_origin"

    @classmethod
    def setUpClass(cls):
        environ = mock.patch.dict(os.environ)       # the fixture sets the DSN variables: other modules must not see them
        environ.start()
        cls.addClassCleanup(environ.stop)
        cls.fixture = pgfixture.PgFixture(cls.database).setup()
        cls.addClassCleanup(cls.fixture.teardown)
        cls.home = Path(tempfile.mkdtemp(prefix="sxc_origin_"))
        cls.addClassCleanup(shutil.rmtree, cls.home, True)
        cls.owner("CREATE TABLE sxc_demo.plant (plant_id text PRIMARY KEY, city text NOT NULL, note text)",
                  "INSERT INTO sxc_demo.plant VALUES ('P1', 'raw', 'a'), ('P2', 'assembly', 'b')",
                  # the other columns hold values that a session setting writes in another way
                  "CREATE TABLE sxc_demo.holiday (day date PRIMARY KEY, seen timestamptz DEFAULT '2026-01-01 08:00+09', "
                  "pause interval DEFAULT '1 day 2 hours', share float8 DEFAULT 0.1::float8 + 0.2::float8, code bytea DEFAULT '\\x00ff')",
                  "INSERT INTO sxc_demo.holiday VALUES ('2026-05-05'), ('2025-05-05')",
                  "CREATE VIEW sxc_demo.v_plant AS SELECT plant_id, lower(city) AS city FROM sxc_demo.plant",
                  "CREATE VIEW sxc_demo.v_stock AS SELECT part_id, location_id, qty FROM sxc_demo.stock",
                  "CREATE VIEW sxc_demo.v_part AS SELECT part_id, part_class, unit FROM sxc_demo.part")
        cls.config = cls.project("demo")
        cls.finished = cls.home / "finished"
        for stage in STAGES:
            code, console = cls.stage(stage, cls.finished)
            assert code == 0, console

    @classmethod
    def owner(cls, *statements, env=OWNER_ENV):
        conn = db.connect(env)
        try:
            for sql in statements:
                conn.run(sql)
        finally:
            conn.close()

    @classmethod
    def project(cls, name: str, **setting) -> Path:
        """A copy of the demo configuration with v_stock as the stock entity and one more gold query."""
        folder = cls.home / name
        shutil.copytree(pgfixture.DEMO_CONFIG.parent, folder)
        text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8").replace('table = "sxc_demo.stock"', 'table = "sxc_demo.v_stock"')
        text = text.replace("statement_timeout_ms = 120000", "\n".join(
            f"{k} = {json.dumps(v)}" for k, v in {"statement_timeout_ms": 120000, **setting}.items()))
        (folder / "crosscheck.toml").write_text(text + EXTRA_GOLD, encoding="utf-8", newline="\n")
        (folder / "gold" / "q06_plants.sql").write_text(EXTRA_SQL, encoding="utf-8", newline="\n")
        stock = folder / "gold" / "q03_stock.sql"
        stock.write_text(stock.read_text(encoding="utf-8").replace("sxc_demo.stock s", "sxc_demo.v_stock s"), encoding="utf-8", newline="\n")
        return folder / "crosscheck.toml"

    @classmethod
    def stage(cls, name: str, out: Path, status: str = "pass", during=lambda: None, config=None) -> tuple[int, str]:
        def run(cfg, _args, folder):
            during()
            res = Result(name)
            if name == "cube":
                cube_gen.write_model(stage_cube.generate(cfg)[0], Path(folder) / "cube" / "model")
            res.add(f"{name}:stand_in", status)
            res.next_safe_action = "" if status == "pass" else "change the configuration or gold SQL"
            return res
        argv = [name, "--config", config or cls.config, "--out", out]
        if name == "build":
            return quiet(argv)
        module = {"reason": stage_reason, "cube": stage_cube, "verify": stage_verify}[name]
        with mock.patch.object(module, "run", run):
            return quiet(argv)

    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="run_", dir=self.home)) / ".sxc"
        shutil.copytree(self.finished, self.out)

    def change(self, do: str, undo: str, env=OWNER_ENV):
        self.owner(do, env=env)
        self.addCleanup(self.owner, undo, env=env)

    def report(self, out=None, config=None) -> tuple[int, str, dict]:
        out = out or self.out
        code, console = quiet(["report", "--config", config or self.config, "--out", out])
        return code, console, json.loads((out / "report.json").read_text(encoding="utf-8"))

    def recorded(self, stage: str, out=None) -> dict:
        return json.loads(((out or self.out) / stage / "result.json").read_text(encoding="utf-8"))["origin"]

    def assert_stale(self, why: str, *names, stages=STAGES, out=None, config=None) -> dict:
        """report is not_run, and each of the stages is stale for this reason and with these names."""
        code, console, found = self.report(out, config)
        self.assertEqual((code, found["status"]), (1, "not_run"), console)
        stale = {item["stage"]: item for item in found["stale"]}
        for stage in stages:
            self.assertEqual((stale[stage]["why"], stale[stage]["names"]), (why, list(names)), found["stale"])
            check = next(c for c in json.loads(((out or self.out) / "report" / "result.json").read_text(encoding="utf-8"))["checks"]
                         if c["id"] == f"stage:{stage}")
            self.assertEqual((check["status"], check["detail"]["why"], check["detail"]["names"], check["detail"]["last_status"]),
                             ("not_run", why, origin.listed(list(names)), "pass"))
        return found

    def assert_pass(self, *extra, out=None, config=None) -> dict:
        """report passes with exactly these extra NOT PROVEN lines."""
        code, console, found = self.report(out, config)
        self.assertEqual((code, found["status"], found["stale"]), (0, "pass", []), console)
        self.assertEqual(lines(console), [*extra, NO_DOCTOR])
        return found


class PassBelongsToItsData(OriginCase):
    def test_an_untouched_run_passes_without_a_new_line(self):
        found = self.assert_pass()
        self.assertEqual(found["origin"], {"schema_version": 1, "mode": "require", "database": "ok", "relations": 6, "generated": 5,
                                           "files": len(self.recorded("build")["files"]) + len(self.recorded("cube")["files"]),
                                           "disclosed": []})
        self.assertEqual([n for n in found["not_proven"] if "database" in n], [provenance.UNBOUND_NOTE])
        self.assertIn("Compared with the database now: 6 source tables or views, 5 generated tables or views",
                      (self.out / "report.md").read_text(encoding="utf-8"))

    def test_the_record_holds_counts_names_and_digests_only(self):
        build, reason, cube, verify = (self.recorded(s) for s in STAGES)
        self.assertEqual(set(build["source"]["relations"]), {"entities.part", "entities.bom_line", "entities.sales_order", "entities.stock"})
        self.assertEqual(set(build["generated"]), {"closure:has_component", *(f"view:shape:{s}" for s in (
            "child_exists", "qty_positive", "stock_nonnegative", "open_le_total"))})
        self.assertEqual((build["generated"], build["database_sha256"], build["database_form"]),
                         (verify["generated"], verify["database_sha256"], "control"))
        self.assertEqual((build["source"], reason["generated"]), (cube["source"], build["generated"]))
        self.assertNotIn("generated", cube)
        self.assertEqual(verify["files"], cube["files"])
        self.assertIn("cube/model.json", cube["files"])
        self.assertIn("build/shapes.ttl", build["files"])
        self.assertNotIn("build/result.json", build["files"])
        gold = [v["names"] for k, v in verify["source"]["relations"].items() if k.startswith("gold.")]
        self.assertEqual(gold, [["gold.q06_plants"], ["gold.q06_plants"]])
        conn = self.fixture.check_conn()
        try:
            number, oid = conn.run("SELECT (SELECT system_identifier::text FROM pg_control_system()), oid::text FROM pg_database "
                                   "WHERE datname = current_database()")[0]
        finally:
            conn.close()
        for stage in STAGES:
            text = (self.out / stage / "result.json").read_text(encoding="utf-8")
            for secret in (number, self.fixture.name, self.fixture.check, f'"{oid}"', "127.0.0.1", "MAIN"):
                self.assertNotIn(secret, text, stage)

    def test_changed_source_data_is_no_pass(self):
        for name, do, undo in (
                ("a measured value", "UPDATE sxc_demo.stock SET qty = qty + 1", "UPDATE sxc_demo.stock SET qty = qty - 1"),
                ("a bad row arrives", "INSERT INTO sxc_demo.stock SELECT part_id, 'NEW', -5 FROM sxc_demo.part LIMIT 1",
                 "DELETE FROM sxc_demo.stock WHERE location_id = 'NEW'"),
                ("the view of the entity", "CREATE OR REPLACE VIEW sxc_demo.v_stock AS SELECT part_id, location_id, qty FROM sxc_demo.stock "
                                           "WHERE qty > 10",
                 "CREATE OR REPLACE VIEW sxc_demo.v_stock AS SELECT part_id, location_id, qty FROM sxc_demo.stock")):
            with self.subTest(name):
                self.assert_pass()
                self.owner(do)
                try:
                    found = self.assert_stale("data_changed", "entities.stock")
                finally:
                    self.owner(undo)
                self.assertEqual(found["next_safe_action"],
                                 "rerun the stale stages (build, reason, cube, verify), in this order, then rerun report")
                self.assertIn("the source data is not the data that build read: entities.stock",
                              (self.out / "report.md").read_text(encoding="utf-8"))
        self.assert_pass()

    def test_changed_columns_and_several_entities_are_named(self):
        for column in ("part_id", "qty_open", "status", "due_date", "qty_total"):       # the last one only in a sql_violation
            with self.subTest(column):
                kind = "date" if column == "due_date" else "numeric" if column.startswith("qty") else "text"
                new = {"date": "due_date + 1", "numeric": f"{column} + 1", "text": f"{column} || 'x'"}[kind]
                old = {"date": "due_date - 1", "numeric": f"{column} - 1", "text": f"left({column}, -1)"}[kind]
                self.owner(f"UPDATE sxc_demo.sales_order SET {column} = {new}")
                try:
                    self.assert_stale("data_changed", "entities.sales_order")
                finally:
                    self.owner(f"UPDATE sxc_demo.sales_order SET {column} = {old}")
        self.change("UPDATE sxc_demo.part SET part_class = part_class || 'x'", "UPDATE sxc_demo.part SET part_class = left(part_class, -1)")
        self.change("UPDATE sxc_demo.bom_line SET qty_per = qty_per + 1", "UPDATE sxc_demo.bom_line SET qty_per = qty_per - 1")
        self.assert_stale("data_changed", "entities.bom_line", "entities.part")

    def test_a_repeated_row_and_a_null_are_changes(self):
        self.owner("ALTER TABLE sxc_demo.stock DROP CONSTRAINT stock_pkey", "ALTER TABLE sxc_demo.stock ALTER part_id DROP NOT NULL",
                   "ALTER TABLE sxc_demo.stock ALTER qty DROP NOT NULL", "CREATE TABLE sxc_demo.kept AS TABLE sxc_demo.stock")
        self.addCleanup(self.owner, "TRUNCATE sxc_demo.stock", "INSERT INTO sxc_demo.stock TABLE sxc_demo.kept",
                        "DROP TABLE sxc_demo.kept", "ALTER TABLE sxc_demo.stock ADD PRIMARY KEY (part_id, location_id)")
        self.assert_pass()
        self.owner("INSERT INTO sxc_demo.stock SELECT * FROM sxc_demo.stock LIMIT 1")
        self.assert_stale("data_changed", "entities.stock")
        self.owner("TRUNCATE sxc_demo.stock", "INSERT INTO sxc_demo.stock TABLE sxc_demo.kept")
        self.assert_pass()
        self.owner("UPDATE sxc_demo.stock SET qty = NULL WHERE qty = 0 OR part_id = (SELECT min(part_id) FROM sxc_demo.stock)")
        self.assert_stale("data_changed", "entities.stock")

    def test_harmless_changes_still_pass(self):
        moved = self.home / "somewhere else"
        for name, do, undo in (
                ("index", ["CREATE INDEX stock_qty ON sxc_demo.stock (qty)"], ["DROP INDEX sxc_demo.stock_qty"]),
                ("order of the rows", ["CREATE TABLE sxc_demo.kept AS TABLE sxc_demo.stock", "TRUNCATE sxc_demo.stock",
                                       "INSERT INTO sxc_demo.stock SELECT * FROM sxc_demo.kept ORDER BY qty DESC, part_id DESC, location_id"],
                 ["DROP TABLE sxc_demo.kept"]),
                ("vacuum", ["VACUUM FULL ANALYZE sxc_demo.sales_order"], []),
                ("unused column added", ["ALTER TABLE sxc_demo.part ADD COLUMN colour text DEFAULT 'red'"],
                 ["ALTER TABLE sxc_demo.part DROP COLUMN colour"]),
                ("unused column renamed", ["ALTER TABLE sxc_demo.part RENAME COLUMN procure TO source_kind"],
                 ["ALTER TABLE sxc_demo.part RENAME COLUMN source_kind TO procure"]),
                # `unit` occurs in q02, but in a comment
                ("unused column changed", ["UPDATE sxc_demo.part SET unit = unit || '!'"], ["UPDATE sxc_demo.part SET unit = left(unit, -1)"]),
                ("other table", ["CREATE TABLE sxc_demo.other AS SELECT 1 AS id"], ["DROP TABLE sxc_demo.other"]),
                ("folder copied", [], [])):
            with self.subTest(name):
                self.owner(*do)
                try:
                    if name == "folder copied":
                        shutil.copytree(self.config.parent, moved)
                        shutil.copytree(self.out, moved / ".sxc")
                        self.assert_pass(out=moved / ".sxc", config=moved / "crosscheck.toml")
                    else:
                        self.assert_pass()
                finally:
                    self.owner(*undo)

    def test_what_only_gold_sql_reads_makes_only_verify_stale(self):
        undo_view = "CREATE OR REPLACE VIEW sxc_demo.v_plant AS SELECT plant_id, lower(city) AS city FROM sxc_demo.plant"
        for name, do, undo in (
                ("table", "INSERT INTO sxc_demo.holiday VALUES ('2026-12-25')", "DELETE FROM sxc_demo.holiday WHERE day = '2026-12-25'"),
                ("table under the view", "INSERT INTO sxc_demo.plant VALUES ('P3', 'raw', 'c')", "DELETE FROM sxc_demo.plant WHERE plant_id = 'P3'"),
                ("view", "CREATE OR REPLACE VIEW sxc_demo.v_plant AS SELECT plant_id, upper(city) AS city FROM sxc_demo.plant", undo_view)):
            with self.subTest(name):
                self.owner(do)
                try:
                    found = self.assert_stale("data_changed", "gold.q06_plants", stages=("verify",))
                finally:
                    self.owner(undo)
                self.assertEqual([item["stage"] for item in found["stale"]], ["verify"])
        # a column of the table that the view does not show changes nothing that is read
        self.change("UPDATE sxc_demo.plant SET note = note || '!'", "UPDATE sxc_demo.plant SET note = left(note, -1)")
        self.assert_pass()

    def test_a_column_of_an_entity_that_only_gold_sql_reads(self):
        by_name = "SELECT p.part_id, count(p.unit) AS n FROM sxc_demo.part p GROUP BY p.part_id"
        by_position = "SELECT p.a AS part_id, count(p.c) AS n FROM sxc_demo.part AS p(a, b, c) GROUP BY p.a"
        config, out = self.project("column"), self.home / "column-out"
        for stages, sql in ((STAGES, by_name), (("verify",), by_position)):
            (config.parent / "gold" / "q06_plants.sql").write_text(sql + "\n", encoding="utf-8", newline="\n")
            for stage in stages:
                code, console = self.stage(stage, out, config=config)
                self.assertEqual(code, 0, console)
            self.assert_pass(out=out, config=config)
            for column in ("unit", "procure"):
                with self.subTest(sql=sql, column=column):
                    self.owner(f"UPDATE sxc_demo.part SET {column} = {column} || '!'")
                    try:
                        if column == "unit" or sql == by_position:        # behind an alias list every column counts
                            found = self.assert_stale("data_changed", "entities.part", stages=("verify",), out=out, config=config)
                            self.assertEqual([item["stage"] for item in found["stale"]], ["verify"])
                        else:
                            self.assert_pass(out=out, config=config)      # named nowhere
                    finally:
                        self.owner(f"UPDATE sxc_demo.part SET {column} = left({column}, -1)")

    def test_which_texts_read_a_column_by_position(self):
        """`unit` is named by none of these texts (one of them writes it with an escape)."""
        plain = self.project("texts")
        on_view = plain.parent / "on-view.toml"
        on_view.write_text(plain.read_text(encoding="utf-8").replace('table = "sxc_demo.part"', 'table = "sxc_demo.v_part"'),
                           encoding="utf-8", newline="\n")
        joined = "(sxc_demo.part p JOIN sxc_demo.v_stock s ON s.part_id = p.part_id)"
        every_list = """WITH RECURSIVE w(node, depth) AS (SELECT l.child_id, 1 FROM sxc_demo.bom_line l UNION ALL
                SELECT l.child_id, w.depth + 1 FROM w JOIN sxc_demo.bom_line l ON (l.parent_id = w.node) WHERE w.depth < 3),
            m AS MATERIALIZED (SELECT node, max(depth) AS depth FROM w GROUP BY node)
            SELECT p.part_id, count(*) + sum(CAST(m.depth AS numeric(12,2)) + m.depth::numeric(12,2) + g.n + u.v) AS n
            FROM sxc_demo.part AS p LEFT JOIN m ON (m.node = p.part_id) CROSS JOIN generate_series(1, 3) AS g(n), unnest(ARRAY[1, 2]) AS u(v)
            WHERE p.part_class IN ('raw', 'component') GROUP BY p.part_id"""
        for name, path, sql, seen in (
                ("with AS", plain, "SELECT p.a AS part_id, count(p.c) AS n FROM sxc_demo.part AS p(a, b, c) GROUP BY p.a", True),
                ("without AS", plain, "SELECT a AS part_id, count(c) AS n FROM sxc_demo.part p (a, b, c) GROUP BY a", True),
                ("on a view", on_view, "SELECT a AS part_id, count(c) AS n FROM sxc_demo.v_part p(a, b, c) GROUP BY a", True),
                ("on a join", plain, f"SELECT a AS part_id, count(c) AS n FROM {joined} AS j(a, b, c) GROUP BY a", True),
                ("escaped", plain, 'SELECT p.part_id, count(p.U&"un\\0069t") AS n FROM sxc_demo.part p GROUP BY p.part_id', True),
                ("a plain alias", plain, "SELECT p.part_id, count(p.part_class) AS n FROM sxc_demo.part AS p GROUP BY (p.part_id)", False),
                ("a plain alias on a view", on_view, "SELECT p.part_id, count(*) AS n FROM sxc_demo.v_part p GROUP BY p.part_id", False),
                ("lists of other kinds", plain, every_list, False)):
            with self.subTest(name):
                (plain.parent / "gold" / "q06_plants.sql").write_text(sql, encoding="utf-8", newline="\n")
                cfg = config.load(path)
                cfg.gold = [g for g in cfg.gold if g.id == "q06_plants"]

                def read() -> dict:
                    state = origin._observe(cfg, source=True, generated=False, gold=True)
                    self.assertEqual((state["reason"], state["unexplained"]), ("", 0))
                    return {tuple(v.get("names", [label])): v["sha256"] for label, v in state["relations"].items()}
                before = read()
                self.owner("UPDATE sxc_demo.part SET unit = unit || '!'")
                try:
                    after = read()
                finally:
                    self.owner("UPDATE sxc_demo.part SET unit = left(unit, -1)")
                self.assertEqual({key for key in before if before[key] != after[key]}, {("entities.part",)} if seen else set())

    def test_an_array_slice_in_a_predicate(self):
        """The `:2` of a slice is no parameter: PostgreSQL gets the predicate as build sends it. The gold queries beside it have
        parameters."""
        for predicate, seen in (("(ARRAY[t.qty_open, t.qty_open])[1:2] IS NULL", False), ("(ARRAY[t.qty_open])[1:qty_total::int] IS NULL", True)):
            with self.subTest(predicate):
                cfg = config.load(self.config)
                cfg.shapes = [dataclasses.replace(s, sql_violation=predicate) if s.sql_violation else s for s in cfg.shapes]

                def read() -> dict:
                    state = origin._observe(cfg, source=True, generated=False, gold=True)
                    self.assertEqual((state["reason"], state["unexplained"]), ("", 0))
                    return state["relations"]["entities.sales_order"]
                before = read()
                self.owner("UPDATE sxc_demo.sales_order SET qty_total = qty_total + 1")
                try:
                    self.assertEqual(read() != before, seen)         # the demo names qty_total nowhere else
                finally:
                    self.owner("UPDATE sxc_demo.sales_order SET qty_total = qty_total - 1")

    def test_session_settings_of_the_check_role_change_nothing(self):
        """They decide how PostgreSQL writes a date, a time or a number as text, which is what a digest is made of."""
        def role(verb: str):
            conn = pgfixture._admin()
            try:
                for name, value in (("datestyle", "SQL, DMY"), ("timezone", "Asia/Kathmandu"), ("intervalstyle", "iso_8601"),
                                    ("extra_float_digits", "0"), ("bytea_output", "escape")):
                    conn.run(f'ALTER ROLE "{self.fixture.check}" IN DATABASE "{self.fixture.name}" '
                             + (f"SET {name} = '{value}'" if verb == "SET" else f"RESET {name}"))
            finally:
                conn.close()
        role("SET")
        self.addCleanup(role, "RESET")
        conn = self.fixture.check_conn()
        try:
            self.assertEqual(conn.run("SELECT day::text, seen::text, pause::text, share::text, code::text FROM sxc_demo.holiday "
                                      "WHERE extract(year FROM day) = 2026"),
                             [["05/05/2026", "01/01/2026 04:45:00 +0545", "P1DT2H", "0.3", "\\000\\377"]])
        finally:
            conn.close()
        self.assert_pass()
        self.change("UPDATE sxc_demo.holiday SET seen = seen + interval '1 hour'", "UPDATE sxc_demo.holiday SET seen = seen - interval '1 hour'")
        self.assert_stale("data_changed", "gold.q06_plants", stages=("verify",))
        self.change("UPDATE sxc_demo.sales_order SET due_date = due_date + 1", "UPDATE sxc_demo.sales_order SET due_date = due_date - 1")
        self.assert_stale("data_changed", "entities.sales_order", stages=("build", "reason", "cube"))

    def test_one_reading_is_one_snapshot(self):
        """Rows that change while the tables are read one after the other belong to the next reading."""
        cfg, contents, changed = config.load(self.config), origin._contents, []

        def read() -> dict:
            return origin._observe(cfg, source=True, generated=False, gold=True)["relations"]

        def changing(*args) -> list:
            if not changed:
                changed.append("UPDATE sxc_demo.stock SET qty = qty + 1")
                self.change(changed[0], "UPDATE sxc_demo.stock SET qty = qty - 1")
            return contents(*args)
        before = read()
        with mock.patch.object(origin, "_contents", changing):
            during = read()
        self.assertEqual((len(changed), during), (1, before))
        self.assertEqual({label for label, state in read().items() if state != before[label]}, {"entities.stock"})

    def test_a_helper_view_in_the_output_schema_is_source_data(self):
        """The check role can create objects nowhere else, so its own views for gold SQL are there."""
        first, second = (f"CREATE OR REPLACE VIEW sxc_out.v_helper AS SELECT part_id, {c} AS class FROM sxc_demo.part"
                         for c in ("part_class", "upper(part_class)"))
        self.change(first, "DROP VIEW sxc_out.v_helper", env=ENV)
        config, out = self.project("helper"), self.home / "helper-out"
        (config.parent / "gold" / "q06_plants.sql").write_text(
            "SELECT h.part_id, count(h.class) + count(c.descendant) + (SELECT count(*) FROM sxc_out.v_shape_qty_positive) AS n "
            "FROM sxc_out.v_helper h LEFT JOIN sxc_out.has_component_closure c ON c.ancestor = h.part_id GROUP BY h.part_id\n",
            encoding="utf-8", newline="\n")
        for stage in STAGES:
            code, console = self.stage(stage, out, config=config)
            self.assertEqual(code, 0, console)
        gold = [v["names"] for k, v in self.recorded("verify", out)["source"]["relations"].items() if k.startswith("gold.")]
        self.assertEqual(gold, [["gold.q06_plants"]])      # the helper; what build wrote is compared as `generated`
        self.assert_pass(out=out, config=config)
        self.change(second, first, env=ENV)
        self.assert_stale("data_changed", "gold.q06_plants", stages=("verify",), out=out, config=config)

    def test_changed_generated_tables_are_no_pass(self):
        pair = "(SELECT ancestor, descendant FROM sxc_out.has_component_closure ORDER BY 1, 2 LIMIT 1)"
        view = self.definition("v_shape_open_le_total")
        for name, do, undo, label in (
                ("a quantity", f"UPDATE sxc_out.has_component_closure SET qty = qty + 1 WHERE (ancestor, descendant) = {pair}",
                 f"UPDATE sxc_out.has_component_closure SET qty = qty - 1 WHERE (ancestor, descendant) = {pair}", "closure:has_component"),
                ("emptied", "CREATE TABLE sxc_out.kept AS TABLE sxc_out.has_component_closure; TRUNCATE sxc_out.has_component_closure",
                 "INSERT INTO sxc_out.has_component_closure TABLE sxc_out.kept; DROP TABLE sxc_out.kept", "closure:has_component"),
                ("dropped", "ALTER TABLE sxc_out.has_component_closure RENAME TO gone",
                 "ALTER TABLE sxc_out.gone RENAME TO has_component_closure", "closure:has_component"),
                ("a view", f"CREATE OR REPLACE VIEW sxc_out.v_shape_open_le_total AS {view.rstrip(';')} LIMIT 0",
                 f"CREATE OR REPLACE VIEW sxc_out.v_shape_open_le_total AS {view}", "view:shape:open_le_total")):
            with self.subTest(name):
                self.owner(*do.split("; "), env=ENV)
                try:
                    found = self.assert_stale("generated_tables_changed", label, stages=("build", "reason", "verify"))
                finally:
                    self.owner(*undo.split("; ") if name == "emptied" else [undo], env=ENV)
                self.assertEqual([(i["stage"], i["why"]) for i in found["stale"] if i["stage"] == "cube"], [("cube", "stale_dependency")])
                self.assertIn("(build, reason, cube, verify)", found["next_safe_action"])
        self.assert_pass()

    def test_changed_views_of_the_data_rules_are_no_pass(self):
        config, out = self.project("rules"), self.home / "rules-out"
        (config.parent / "data-rules.toml").write_text(DATA_RULES, encoding="utf-8", newline="\n")
        config.write_text(config.read_text(encoding="utf-8") + '\n[data_rules]\nfile = "data-rules.toml"\n', encoding="utf-8",
                          newline="\n")
        self.addCleanup(self.owner, "DROP VIEW IF EXISTS sxc_out.v_rules_subjects, sxc_out.v_rule_unknown_parent, "
                        "sxc_out.v_rule_big_quantity", env=ENV)
        for stage in STAGES:
            code, console = self.stage(stage, out, config=config)
            self.assertEqual(code, 0, console)
        self.assertEqual({name for name in self.recorded("build", out)["generated"] if name.startswith("view:rule")},
                         {"view:rule:big_quantity", "view:rule:unknown_parent", "view:rules_subjects"})
        self.assert_pass(report.DATA_RULES_NOTE, out=out, config=config)
        # Somebody else's view with such a name is not one of build's: it does not make the results stale.
        self.addCleanup(self.owner, "DROP VIEW IF EXISTS sxc_out.v_rule_of_somebody", env=ENV)
        self.owner("CREATE VIEW sxc_out.v_rule_of_somebody AS SELECT 1 AS a", env=ENV)
        self.assert_pass(report.DATA_RULES_NOTE, out=out, config=config)
        for view, do, label in (
                ("v_rule_big_quantity", "CREATE OR REPLACE VIEW {} AS SELECT * FROM ({}) AS q LIMIT 0", "view:rule:big_quantity"),
                ("v_rules_subjects", "DROP VIEW {}", "view:rules_subjects"),
                ("v_rule_big_quantity", "COMMENT ON VIEW {} IS 'mine now'", "view:rule:big_quantity")):
            with self.subTest(view, do=do):
                text = self.definition(view).rstrip(";")
                self.owner(do.format(f"sxc_out.{view}", text), env=ENV)
                try:
                    self.assert_stale("generated_tables_changed", label, stages=("build", "reason", "verify"), out=out, config=config)
                    self.assert_pass()          # a run of a configuration without data rules: these views are not its own
                finally:
                    self.owner(f"CREATE OR REPLACE VIEW sxc_out.{view} AS {text}", f"COMMENT ON VIEW sxc_out.{view} IS "
                               f"'{data_rules_sql.view_marker(view)}'", env=ENV)
        self.assert_pass(report.DATA_RULES_NOTE, out=out, config=config)

    def definition(self, view: str) -> str:
        conn = self.fixture.check_conn()
        try:
            return conn.run("SELECT pg_get_viewdef(CAST(:v AS regclass))", v=f"sxc_out.{view}")[0][0]
        finally:
            conn.close()

    def test_work_on_the_review_file_is_still_a_pass(self):
        review = self.out / "build" / "fk_review.sql"
        text = review.read_text(encoding="utf-8")
        self.assertNotIn(origin.FOR_REVIEW, self.recorded("build")["files"])
        for name, do in (("edited", lambda: review.write_text(text + "-- agreed with the owner\n", encoding="utf-8")), ("removed", review.unlink),
                         ("written by hand", lambda: review.write_text("-- to be discussed\n", encoding="utf-8"))):
            with self.subTest(name):
                do()
                self.assert_pass()

    def test_edited_generated_files_are_no_pass(self):
        yaml = next((self.out / "cube" / "model").glob("m_on_hand.yml"))
        text = yaml.read_text(encoding="utf-8")
        shapes = self.out / "build" / "shapes.ttl"
        for name, do, undo, label, stages in (
                ("a Cube file", lambda: yaml.write_text(text.replace("sum", "max", 1), encoding="utf-8", newline="\n"),
                 lambda: yaml.write_text(text, encoding="utf-8", newline="\n"), "cube/model/m_on_hand.yml", ("cube", "verify")),
                ("one more Cube file", lambda: (yaml.parent / "extra.js").write_text("cube('extra', {})", encoding="utf-8"),
                 lambda: (yaml.parent / "extra.js").unlink(), "cube/model/extra.js", ("cube", "verify")),
                ("a Cube file with another name", lambda: (yaml.parent / "secret of someone.yml").write_text("x", encoding="utf-8"),
                 lambda: (yaml.parent / "secret of someone.yml").unlink(), origin.OTHER_YAML, ("cube", "verify")),
                ("a removed Cube file", yaml.unlink, lambda: yaml.write_text(text, encoding="utf-8", newline="\n"),
                 "cube/model/m_on_hand.yml", ("cube", "verify")),
                ("a file of build", lambda: shapes.write_bytes(shapes.read_bytes() + b"\n"),
                 lambda: shapes.write_bytes(shapes.read_bytes()[:-1]), "build/shapes.ttl", ("build",))):
            with self.subTest(name):
                do()
                try:
                    found = self.assert_stale("generated_files_changed", label, stages=stages)
                finally:
                    undo()
                self.assertEqual(found["next_safe_action"].split(" (")[1].split(")")[0],
                                 "cube, verify" if stages[0] == "cube" else "build, reason, cube, verify")
                # cube stops at the first three of these and writes the others again
                self.assertEqual(found["next_safe_action"].startswith(f"move {label} out of cube/model/, because cube stops"),
                                 name in ("a Cube file", "a Cube file with another name"), found["next_safe_action"])
        self.assert_pass()


class PassBelongsToItsDatabase(OriginCase):
    database = "sxc_test_origin_a"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        second = pgfixture.PgFixture(cls.database + "b")
        cls.addClassCleanup(second.teardown)
        cls.first, cls.other = cls.fixture.name, second.name
        admin = pgfixture._admin()
        try:
            admin.run(f'DROP DATABASE IF EXISTS "{cls.other}" WITH (FORCE)')
            admin.run(f'CREATE DATABASE "{cls.other}" TEMPLATE "{cls.first}"')        # equal rows, equal generated tables
        finally:
            admin.close()

    def on(self, database: str | None):
        """The environment with the DSN of this database, or without the variable."""
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        if database is None:
            os.environ.pop(ENV)
        else:
            os.environ[ENV] = pgfixture.dsn_for(self.fixture.check, database)

    def test_verify_on_another_database_than_build_is_no_pass(self):
        self.on(self.other)
        self.assertEqual(self.stage("verify", self.out)[0], 0)
        for database, stale, name in ((self.other, ("build", "reason", "cube"), ENV), (self.first, ("verify",), ENV),
                                      (None, ("build", "reason", "cube"), "verify")):
            with self.subTest(database):
                self.on(database)
                found = self.assert_stale("database_changed", name, stages=stale)
                self.assertIn(f"rerun the stale stages ({stale[0]}, ", found["next_safe_action"].replace("(verify)", "(verify, "))
        self.assertIn("build ran on another database than the one of verify", (self.out / "report.md").read_text(encoding="utf-8"))

    def test_a_run_on_one_database_is_no_pass_for_another(self):
        self.on(self.other)
        self.assertIn(f"{ENV} names another database than the one that was checked: correct the variable",
                      self.assert_stale("database_changed", ENV)["next_safe_action"])

    def test_equal_rows_of_two_databases_have_different_digests(self):
        """So nobody confirms a guess about a small table with a result file: the salt is the identity of the database."""
        cfg, states = config.load(self.config), []
        for database in (self.first, self.other):
            self.on(database)
            state = origin._observe(cfg, source=True, generated=True, gold=True)
            states.append({**state["relations"], **state["generated"]})
        first, other = states
        self.assertEqual({label: s.get("rows") for label, s in first.items()}, {label: s.get("rows") for label, s in other.items()})
        self.assertEqual([label for label in first if first[label]["sha256"] == other[label]["sha256"]], [])

    def test_without_the_variable_the_saved_results_are_judged_alone(self):
        self.on(None)
        line = (f"{ENV} is not set, so the database was not contacted: changes of the source data or the generated tables after the last "
                "stage are not seen")
        found = self.assert_pass(line)
        self.assertEqual((found["origin"]["database"], found["not_proven"][:2]), ("not_contacted", [provenance.UNBOUND_NOTE, line]))
        self.assertIn("The database was not read.", (self.out / "report.md").read_text(encoding="utf-8"))
        # what the files show is still seen
        (self.out / "cube" / "model.json").write_text("{}", encoding="utf-8")
        self.assert_stale("generated_files_changed", "cube/model.json", stages=("cube", "verify"))

    def test_data_that_changed_between_two_stages_is_seen_without_the_variable(self):
        self.owner("UPDATE sxc_demo.stock SET qty = qty + 1")
        try:
            self.assertEqual(self.stage("verify", self.out)[0], 0)
        finally:
            self.owner("UPDATE sxc_demo.stock SET qty = qty - 1")
        self.on(None)
        found = self.assert_stale("data_changed", "entities.stock", stages=("build", "reason", "cube"))
        self.assertNotIn("verify", [i["stage"] for i in found["stale"] if i["why"] == "data_changed"])

    def test_a_database_that_cannot_be_reached_is_no_pass(self):
        gone = self.first + "_gone"
        for name, dsn in (("no server", "postgresql://nobody@127.0.0.1:9/nowhere"),
                          ("no such database", pgfixture.dsn_for(self.fixture.check, gone))):
            with self.subTest(name):
                self.on(self.first)
                os.environ[ENV] = dsn
                found = self.assert_stale("database_unreachable", ENV)
                self.assertTrue(found["next_safe_action"].startswith(f"{ENV} names a database that cannot be reached: start the server"))
                self.assertEqual(found["origin"]["database"], "unreachable")
                self.assertNotIn("nowhere", json.dumps(found))
                self.assertNotIn(gone, json.dumps(found))

    def test_a_role_without_the_control_function_is_bound_by_name_and_oid(self):
        def right(verb):
            conn = pgfixture._admin(self.first)
            try:
                conn.run(f"{verb} EXECUTE ON FUNCTION pg_catalog.pg_control_system() {'FROM' if verb == 'REVOKE' else 'TO'} PUBLIC")
            finally:
                conn.close()
        right("REVOKE")
        self.addCleanup(right, "GRANT")
        out = self.out.parent / "again"
        for stage in STAGES:
            self.assertEqual(self.stage(stage, out)[0], 0)
        self.assertEqual({self.recorded(s, out)["database_form"] for s in STAGES}, {"catalog"})
        self.assert_pass(out=out)
        self.on(self.other)
        self.assert_stale("database_changed", ENV, out=out)

    def test_a_stage_that_ran_without_the_variable_is_named(self):
        def without():
            patched = mock.patch.dict(os.environ)
            patched.start()
            self.addCleanup(patched.stop)
        without()
        dsn = os.environ.pop(ENV)
        with mock.patch.object(stage_cube, "generate", return_value=({"cubes": []}, [])):    # Cube has a DSN of its own
            code, console = self.stage("cube", self.out)
        self.assertEqual(code, 0, console)
        self.assertIn(f"source data was not compared: {ENV} was not set. A later change of it is not seen", lines(console))
        os.environ[ENV] = dsn
        found = self.assert_stale("data_unverified", ENV, stages=("cube",))
        self.assertIn(f"the source data of cube could not be compared: {ENV} was not set", (self.out / "report.md").read_text(encoding="utf-8"))
        self.assertEqual(found["next_safe_action"], "rerun the stale stages (cube, verify), in this order, then rerun report")


class SettingAndLimits(OriginCase):
    database = "sxc_test_origin_c"

    def run_all(self, name: str, **setting) -> tuple[Path, Path, dict]:
        config, out, consoles = self.project(name, **setting), self.home / f"{name}-out", {}
        for stage in STAGES:
            code, consoles[stage] = self.stage(stage, out, config=config)
            self.assertEqual(code, 0, consoles[stage])
        return config, out, consoles

    def test_disclose_passes_and_names_what_changed(self):
        config, out, consoles = self.run_all("disclose", data_fingerprint="disclose")
        self.assertEqual([lines(c) for c in consoles.values()], [[], [], [], []])
        self.assert_pass(out=out, config=config)
        self.change("UPDATE sxc_demo.stock SET qty = qty + 1", "UPDATE sxc_demo.stock SET qty = qty - 1")
        found = self.assert_pass('source data changed after the checks: entities.stock (build, reason, cube, verify; '
                                 'source.data_fingerprint = "disclose")', out=out, config=config)
        self.assertEqual(found["origin"]["disclosed"], ["build", "cube", "reason", "verify"])
        # the setting is about source data: generated objects count as always
        pair = "(SELECT ancestor, descendant FROM sxc_out.has_component_closure ORDER BY 1, 2 LIMIT 1)"
        self.change(f"UPDATE sxc_out.has_component_closure SET qty = qty + 1 WHERE (ancestor, descendant) = {pair}",
                    f"UPDATE sxc_out.has_component_closure SET qty = qty - 1 WHERE (ancestor, descendant) = {pair}", env=ENV)
        self.assert_stale("generated_tables_changed", "closure:has_component", stages=("build", "reason", "verify"), out=out, config=config)

    def test_off_reads_no_source_data_and_says_so(self):
        off = 'source data is not compared (source.data_fingerprint = "off"), so a later change of it is not seen'
        # counted, because a reading never raises: an exception inside it would only become its reason
        with mock.patch.object(origin, "_Reads", side_effect=AssertionError("source data was read")) as reads:
            config, out, consoles = self.run_all("off", data_fingerprint="off")
            self.assertEqual([lines(c) for c in consoles.values()], [[off]] * 4)
            for stage in STAGES:
                self.assertEqual(self.recorded(stage, out)["source"], {"mode": "off", "status": "unavailable", "reason": "off",
                                                                      "relations": {}, "changed": []})
            self.change("UPDATE sxc_demo.stock SET qty = qty + 1", "UPDATE sxc_demo.stock SET qty = qty - 1")
            self.assert_pass(off, out=out, config=config)
            pair = "(SELECT ancestor, descendant FROM sxc_out.has_component_closure ORDER BY 1, 2 LIMIT 1)"
            self.change(f"UPDATE sxc_out.has_component_closure SET qty = qty + 1 WHERE (ancestor, descendant) = {pair}",
                        f"UPDATE sxc_out.has_component_closure SET qty = qty - 1 WHERE (ancestor, descendant) = {pair}", env=ENV)
            self.assert_stale("generated_tables_changed", "closure:has_component", stages=("build", "reason", "verify"), out=out,
                              config=config)
        reads.assert_not_called()

    def test_a_reading_that_takes_too_long_is_no_pass_and_names_the_remedy(self):
        self.owner("CREATE OR REPLACE VIEW sxc_demo.v_plant AS SELECT plant_id, lower(city) || left(pg_sleep(1)::text, 0) AS city "
                   "FROM sxc_demo.plant")
        self.addCleanup(self.owner, "CREATE OR REPLACE VIEW sxc_demo.v_plant AS SELECT plant_id, lower(city) AS city FROM sxc_demo.plant")
        config, out, consoles = self.run_all("slow", statement_timeout_ms=1000)
        said = "source data was not compared: reading gold.q06_plants took longer than source.statement_timeout_ms"
        self.assertEqual([lines(consoles[s]) for s in STAGES], [[], [], [], [said + ". A later change of it is not seen"]])
        found = self.assert_stale("data_unverified", "gold.q06_plants", stages=("verify",), out=out, config=config)
        self.assertEqual([i["stage"] for i in found["stale"]], ["build", "reason", "cube", "verify"])
        self.assertEqual(found["next_safe_action"], "reading gold.q06_plants took longer than source.statement_timeout_ms: raise "
                         'source.statement_timeout_ms, or set source.data_fingerprint = "disclose". Then run every stage from build on '
                         "again and rerun report")
        config, out, _consoles = self.run_all("slow-disclosed", statement_timeout_ms=1000, data_fingerprint="disclose")
        self.assert_pass(said + ' (build, reason, cube, verify; source.data_fingerprint = "disclose")', out=out, config=config)

    def test_a_reading_may_take_longer_than_the_connection_attempt(self):
        """The driver keeps the time limit of the attempt on its socket; statement_timeout_ms alone ends a reading."""
        self.owner("CREATE OR REPLACE VIEW sxc_demo.v_plant AS SELECT plant_id, lower(city) || left(pg_sleep(1)::text, 0) AS city "
                   "FROM sxc_demo.plant")                  # two rows, so two seconds without an answer
        self.addCleanup(self.owner, "CREATE OR REPLACE VIEW sxc_demo.v_plant AS SELECT plant_id, lower(city) AS city FROM sxc_demo.plant")
        attempt = db.connect

        def connect(env_name: str):
            conn = attempt(env_name)
            conn._usock.settimeout(1)      # as after an attempt with one second; a real one may need more on a busy PC
            return conn
        with mock.patch.object(db, "connect", connect):
            state = origin._observe(config.load(self.config), source=True, generated=False, gold=True)
        self.assertEqual((state["reason"], state["names"], len(state["relations"])), ("", [], 6))

    def test_a_table_the_role_may_not_read_is_no_pass_and_names_the_remedy(self):
        role = self.fixture.check
        self.change(f"REVOKE SELECT ON sxc_demo.sales_order FROM {role}", f"GRANT SELECT ON sxc_demo.sales_order TO {role}")
        code, console = self.stage("verify", self.out)
        self.assertEqual((code, lines(console)), (0, ["source data was not compared: the check role may not read entities.sales_order. "
                                                      "A later change of it is not seen"]))
        found = self.assert_stale("data_unverified", "entities.sales_order")
        self.assertEqual(found["next_safe_action"], "the check role may not read entities.sales_order: grant the check role SELECT on it, "
                         'or set source.data_fingerprint = "disclose". Then run every stage from build on again and rerun report')

    def test_a_configured_column_the_role_may_not_read_is_no_pass(self):
        role = self.fixture.check
        self.owner(f"REVOKE SELECT ON sxc_demo.sales_order FROM {role}",
                   f"GRANT SELECT (order_id, part_id, status, qty_total, due_date) ON sxc_demo.sales_order TO {role}")
        self.addCleanup(self.owner, f"REVOKE SELECT (order_id, part_id, status, qty_total, due_date) ON sxc_demo.sales_order FROM {role}",
                        f"GRANT SELECT ON sxc_demo.sales_order TO {role}")
        self.assertEqual(self.stage("verify", self.out)[0], 0)
        self.assert_stale("data_unverified", "entities.sales_order")

    def test_what_only_gold_sql_reads_and_the_role_may_not_is_counted(self):
        role = self.fixture.check
        self.change(f"REVOKE SELECT ON sxc_demo.holiday FROM {role}", f"GRANT SELECT ON sxc_demo.holiday TO {role}")
        code, console = self.stage("verify", self.out)
        self.assertEqual((code, lines(console)), (0, [
            "the check role may not read 1 table(s) or view(s), or columns of them, that gold SQL or sql_violation names, so a change "
            "there is not seen",
            "1 gold or sql_violation text(s) could not be explained by PostgreSQL, so tables that only they read may be missing from the "
            "comparison"]))
        self.assertEqual(self.recorded("verify")["source"]["unreadable"], 1)
        self.assert_pass()

    def test_a_missing_table_of_an_entity_is_no_pass(self):
        self.change("ALTER TABLE sxc_demo.sales_order RENAME TO gone", "ALTER TABLE sxc_demo.gone RENAME TO sales_order")
        self.assert_stale("data_unverified", "entities.sales_order", stages=("cube",))
        self.assertIn("the source data of cube could not be compared: entities.sales_order is not in the database",
                      (self.out / "report.md").read_text(encoding="utf-8"))
        # the generated view names the table that is gone, which is seen first
        self.assert_stale("generated_tables_changed", "view:shape:open_le_total", stages=("build", "reason", "verify"))

    def test_rows_that_change_while_verify_runs(self):
        def during():
            self.owner("UPDATE sxc_demo.stock SET qty = qty + 1")
        self.addCleanup(self.owner, "UPDATE sxc_demo.stock SET qty = qty - 2")
        code, console = self.stage("verify", self.out, during=during)
        line = "source data changed while verify ran: entities.stock. The checks may have read different rows"
        self.assertEqual((code, lines(console)), (0, [line]))
        self.assertEqual((self.recorded("verify")["source"]["status"], self.recorded("verify")["source"]["changed"]),
                         ("changed", ["entities.stock"]))
        found = self.assert_stale("data_changed", "entities.stock")
        self.assertEqual(found["next_safe_action"], "entities.stock changed while the checks ran: use a quiet copy of the database, or set "
                         'source.data_fingerprint = "disclose" where the data never rests. Then rerun the stale stages '
                         "(build, reason, cube, verify), in this order, then rerun report")

        code, console = self.stage("verify", self.out, status="fail", during=during)
        self.assertEqual((code, lines(console)), (1, [line]))
        saved = json.loads((self.out / "verify" / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["next_safe_action"], "entities.stock changed while verify ran: repeat the stages on a quiet copy of the "
                         "database before you change the configuration or gold SQL. If it still does not pass there: change the "
                         "configuration or gold SQL")

    def test_a_quiet_failure_keeps_its_advice(self):
        self.assertEqual(self.stage("verify", self.out, status="fail")[0], 1)
        saved = json.loads((self.out / "verify" / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["next_safe_action"], saved["origin"]["source"]["status"]), ("change the configuration or gold SQL", "stable"))

    def test_no_connection_stays_open_beside_a_stage(self):
        def others():
            conn = pgfixture._admin()
            try:
                return conn.run("SELECT count(*) FROM pg_stat_activity WHERE datname = :d AND usename = :u", d=self.fixture.name,
                                u=self.fixture.check)[0][0]
            finally:
                conn.close()
        opened, seen = [], []
        connect = origin.connect

        def counting(*args):
            opened.append(others())
            return connect(*args)
        with mock.patch.object(origin, "connect", counting):
            self.assertEqual(self.stage("verify", self.out, during=lambda: seen.append(others()))[0], 0)
        self.assertEqual((opened, seen), ([0, 0], [0]))


class ReportAudit(OriginCase):
    database = "sxc_test_origin_d"

    def audit(self, out=None) -> tuple[int, dict]:
        code, _console = quiet(["report-audit", "--config", self.config, "--out", out or self.out])
        return code, json.loads(((out or self.out) / "report_audit" / "result.json").read_text(encoding="utf-8"))

    def without(self):
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop(ENV)
        return patched

    def test_audit_repeats_the_comparison_with_the_database(self):
        self.assert_pass()
        self.assertEqual(self.audit()[0], 0)
        self.change("UPDATE sxc_demo.stock SET qty = qty + 1", "UPDATE sxc_demo.stock SET qty = qty - 1")
        code, saved = self.audit()
        self.assertEqual((code, saved["status"]), (1, "fail"))
        self.assertIn("dominator:stale:build", saved["checks"][3]["detail"]["finding_ids"])
        self.assert_stale("data_changed", "entities.stock")
        self.assertEqual(self.audit()[0], 0)

    def test_audit_derives_what_has_to_be_moved_out_of_the_model(self):
        (self.out / "cube" / "model" / "mine.yml").write_text("cubes: []\n", encoding="utf-8")
        found = self.assert_stale("generated_files_changed", "cube/model/mine.yml", stages=("cube", "verify"))
        self.assertTrue(found["next_safe_action"].startswith("move cube/model/mine.yml out of cube/model/"), found["next_safe_action"])
        self.assertEqual(self.audit()[0], 0)

    def test_audit_without_the_variable(self):
        self.assert_pass()
        patched = self.without()
        code, saved = self.audit()
        self.assertEqual((code, [n for n in saved["not_proven"] if ENV in n]),
                         (0, [f"report-audit: {ENV} is not set, so what report.json says about its comparison with the database was taken "
                              "as it is"]))
        patched.stop()
        self.change("UPDATE sxc_demo.stock SET qty = qty + 1", "UPDATE sxc_demo.stock SET qty = qty - 1")
        self.assert_stale("data_changed", "entities.stock")
        self.without()
        code, saved = self.audit()
        self.assertEqual((code, {c["detail"]["reason"] for c in saved["checks"]}, saved["next_safe_action"]),
                         (1, {"database_not_contacted"}, f"set {ENV} as for report, then rerun report-audit"))

    def test_audit_of_a_report_that_did_not_read_the_database(self):
        patched = self.without()
        self.report()
        self.assertEqual(self.audit()[0], 0)
        patched.stop()
        self.assertEqual(self.audit()[0], 0)
        view = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        view["origin"]["database"] = "ok"                      # claims more than report did
        (self.out / "report.json").write_text(json.dumps(view), encoding="utf-8")
        code, saved = self.audit()
        self.assertEqual((code, saved["checks"][3]["detail"]["finding_ids"]), (1, ["root:origin"]))


if __name__ == "__main__":
    unittest.main()
