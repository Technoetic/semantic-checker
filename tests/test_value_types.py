"""Measures over columns whose values Cube and PostgreSQL write differently, and entities on materialized views.

Why: a max over timestamps failed v3:total on every configuration, because the two spellings of one time were compared as
text. A materialized view passed doctor and build, then cube called it missing. A check that always fails cannot be
corrected by anybody, so a person learns to ignore it.

The unit tests need no server. The integration tests use a throw-away database, one of them with Cube.
"""

import datetime as dt
import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pgfixture
from semantic_crosscheck import config, cube_gen, cube_run, db, shape_q
from test_compare_unit import FakeClient, FakeConn, demo_cfg, demo_model

ENABLED = pgfixture.available() and shutil.which("node") is not None and cube_run.installed(cube_run.cube_home())
NEEDS_CUBE = "needs node on PATH and an installed Cube adapter (SXC_CUBE_HOME)"
SEOUL = dt.timezone(dt.timedelta(hours=9))

ENTITIES = """version = 1
[source]
schemas = ["sxc_demo"]
output_schema = "sxc_out"
[entities.item]
table = "sxc_demo.item"
key = ["item_id"]
[entities.event]
table = "sxc_demo.event"
key = ["event_id"]
"""


def measure(name: str, column: str, agg: str, entity: str = "event") -> str:
    return (f'[measures.{name}]\nentity = "{entity}"\ncolumn = "{column}"\nagg = "{agg}"\nby = "item_id"\n'
            'node = "item"\n')


class TotalOfAMeasureTest(unittest.TestCase):
    """v3:total compares the two totals as the kind of the measure: the type of its column for min and max."""

    def total(self, agg: str, kind: str, cube_value, sql_value) -> tuple:
        cfg = demo_cfg()
        cfg.measures["on_hand"].agg = agg
        model = demo_model(cfg)
        cube = next(c for c in model["cubes"] if c["name"] == "m_on_hand")
        cube["measures"][0]["meta"]["sxc_kind"] = kind
        test = next(t for t in shape_q.tests(cfg, model) if t["id"] == "total:m_on_hand.value")
        return shape_q.run_test(FakeConn(rows=[[sql_value]]), FakeClient(data=[{"m_on_hand.value": cube_value}]),
                                cfg, model, test)

    def test_one_time_in_two_spellings_passes(self):
        for cube_value, sql_value in (
                ("2026-01-05T10:30:00.000", dt.datetime(2026, 1, 5, 10, 30)),
                ("2026-01-05T10:30:00.123", dt.datetime(2026, 1, 5, 10, 30, 0, 123456)),      # Cube cuts to milliseconds
                ("2026-01-05T01:30:00.000", dt.datetime(2026, 1, 5, 10, 30, tzinfo=SEOUL)),   # a session in Seoul
                ("2026-01-04T15:00:00.000", dt.datetime(2026, 1, 5, tzinfo=SEOUL)),
                ("2026-01-05T00:00:00.000", dt.datetime(2026, 1, 5)),
                ("2026-01-05T00:00:00.000", dt.date(2026, 1, 5)),
                (None, None)):
            with self.subTest(cube=cube_value, sql=sql_value):
                self.assertEqual(self.total("max", "time", cube_value, sql_value), ("pass", {"equal": True}))

    def test_another_time_fails(self):
        for cube_value, sql_value in (
                ("2026-01-05T10:30:01.000", dt.datetime(2026, 1, 5, 10, 30)),
                ("2026-01-05T10:30:00.124", dt.datetime(2026, 1, 5, 10, 30, 0, 123456)),
                ("2026-01-05T10:30:00.000", dt.datetime(2026, 1, 5, 10, 30, tzinfo=SEOUL)),
                (None, dt.datetime(2026, 1, 5, 10, 30)),
                ("2026-01-05T10:30:00.000", None)):
            with self.subTest(cube=cube_value, sql=sql_value):
                self.assertEqual(self.total("max", "time", cube_value, sql_value), ("fail", {"equal": False}))

    def test_text_codes_and_numbers_keep_their_rules(self):
        self.assertEqual(self.total("min", "string", "007", "007")[0], "pass")
        self.assertEqual(self.total("min", "string", "007", "7")[0], "fail")
        self.assertEqual(self.total("min", "string", "1.10", "1.1")[0], "fail")
        self.assertEqual(self.total("sum", "number", "10.5", Decimal("10.500"))[0], "pass")
        self.assertEqual(self.total("sum", "number", "10.6", Decimal("10.5"))[0], "fail")
        self.assertEqual(self.total("count", "number", None, 0), ("pass", {"equal": True, "null_as_zero": True}))

    def test_closure_totals_have_no_column_type(self):
        cfg = demo_cfg()
        for t in shape_q.tests(cfg, demo_model(cfg)):
            if t["kind"] == "total" and "hierarchy" in t:
                client = FakeClient(data=[{t["members"][0]: "12"}])
                self.assertEqual(shape_q.run_test(FakeConn(scalar=Decimal("12.0")), client, cfg, {}, t)[0], "pass")


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class ValueTypesPgTest(unittest.TestCase):
    NAME = "sxc_t_value_types"
    TIMES = {"last_booked": "booked", "last_seen": "seen", "last_day": "day", "last_midnight": "midnight", "never": "never"}

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture(cls.NAME)
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        a = pgfixture._admin(cls.NAME)
        try:
            for statement in (
                    f'ALTER ROLE "{cls.fx.check}" IN DATABASE "{cls.fx.name}" SET timezone = \'America/New_York\'',
                    f'SET ROLE "{cls.fx.owner}"',
                    "SET search_path = sxc_demo",
                    "CREATE TABLE item (item_id text PRIMARY KEY, kind text)",
                    "INSERT INTO item SELECT 'I' || g, CASE WHEN g < 4 THEN 'made' ELSE 'raw' END FROM generate_series(1, 12) g",
                    "CREATE TABLE event (event_id int PRIMARY KEY, item_id text, booked timestamp, seen timestamptz, day date, "
                    "midnight timestamp, never timestamptz, code text, qty numeric, rate double precision, share real, "
                    "half double precision)",
                    "INSERT INTO event SELECT g, 'I' || (g % 12 + 1), timestamp '2026-01-01 08:15:30.123456' + g * interval '5 h', "
                    "timestamptz '2026-01-01 08:15:30.987654+09' + g * interval '7 h', date '2026-01-01' + g, "
                    "timestamp '2026-01-01' + g * interval '1 day', NULL, lpad(g::text, 3, '0'), g + 0.5, (g + 160) / 3.0, "
                    # row 1 and row 13 of one item cancel out; the 1 in between is lost only when all rows are added in order
                    "CASE g WHEN 1 THEN 33554432 WHEN 2 THEN 1 WHEN 13 THEN -33554432 ELSE 0 END, g / 2.0 "
                    "FROM generate_series(1, 200) g",
                    "CREATE VIEW event_exact AS SELECT event_id, item_id, rate::numeric AS rate FROM event",
                    "CREATE MATERIALIZED VIEW event_copy AS SELECT event_id, item_id, qty, booked FROM event",
                    "CREATE MATERIALIZED VIEW part_of AS SELECT 'I' || g / 3 AS parent, 'I' || g AS child, g::numeric AS qty "
                    "FROM generate_series(3, 12) g",
                    "CREATE DOMAIN amount AS numeric(10, 2)",
                    "CREATE DOMAIN labels AS text[]",
                    "CREATE TYPE mood AS ENUM ('ok', 'bad')",
                    "CREATE TABLE kinds (k int, t text, v varchar(8), c char(3), n numeric(12, 2), d date, ts timestamp(3), "
                    "tz timestamptz, b boolean, u uuid, dom amount, doms labels, arr int[], e mood, r real, f float8, secret text)",
                    "CREATE VIEW kinds_view AS SELECT * FROM kinds",
                    "CREATE MATERIALIZED VIEW kinds_copy AS SELECT * FROM kinds",
                    "CREATE MATERIALIZED VIEW locked AS SELECT * FROM kinds",
                    f'REVOKE SELECT ON kinds, kinds_view, kinds_copy, locked FROM "{cls.fx.check}"',
                    *(f'GRANT SELECT (k, t, v, c, n, d, ts, tz, b, u, dom, doms, arr, e, r, f) ON {t} TO "{cls.fx.check}"'
                      for t in ("kinds", "kinds_view", "kinds_copy"))):
                a.run(statement)
        finally:
            a.close()
        tmp = tempfile.TemporaryDirectory(prefix="sxc_t_value_types_")
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)

    def setUp(self):
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)

    def load(self, text: str):
        path = self.tmp / "crosscheck.toml"
        path.write_text(text, encoding="utf-8", newline="\n")
        return config.load(path)

    def test_a_materialized_view_has_the_columns_of_a_table(self):
        conn = db.connect("SXC_PG_DSN")
        self.addCleanup(conn.close)
        table, view, copy = (cube_gen.columns(conn, f"sxc_demo.{t}") for t in ("kinds", "kinds_view", "kinds_copy"))
        self.assertEqual((view, copy), (table, table))
        self.assertEqual(dict(table), {
            "k": "integer", "t": "text", "v": "character varying", "c": "character", "n": "numeric", "d": "date",
            "ts": "timestamp without time zone", "tz": "timestamp with time zone", "b": "boolean", "u": "uuid",
            "dom": "numeric", "doms": "ARRAY", "arr": "ARRAY", "e": "USER-DEFINED", "r": "real", "f": "double precision"},
            "the column that the check role may not read is left out")

    def test_a_missing_or_unreadable_relation_keeps_its_message(self):
        conn = db.connect("SXC_PG_DSN")
        self.addCleanup(conn.close)
        for table in ("sxc_demo.gone", "sxc_demo.locked"):
            with self.subTest(table), self.assertRaises(ValueError) as caught:
                cube_gen.generate(self.load(ENTITIES.replace("sxc_demo.event", table)), conn)
            self.assertEqual(str(caught.exception), f"entities.event: table {table} not found or not readable")

    @unittest.skipUnless(ENABLED, NEEDS_CUBE)
    def test_a_total_over_times_agrees_and_one_second_is_found(self):
        cfg = self.load(ENTITIES + "".join(measure(n, c, "max") for n, c in self.TIMES.items())
                        + measure("first_booked", "booked", "min") + measure("first_code", "code", "min")
                        + measure("moved", "qty", "sum") + measure("moves", "event_id", "count"))
        conn = db.connect("SXC_PG_DSN")
        self.addCleanup(conn.close)
        self.assertEqual(db.scalar(conn, "SHOW timezone"), "America/New_York")
        model, _notes = cube_gen.generate(cfg, conn)
        for cube in [c for c in model["cubes"] if c["name"] in ("m_last_booked", "m_last_seen")]:
            late = {**cube, "name": cube["name"] + "_late"}
            late["measures"] = [{**cube["measures"][0], "sql": "{CUBE}.value + interval '1 second'"}]
            model["cubes"].append(late)
        run_dir = self.tmp / "times"
        cube_gen.write_model(model, run_dir / "model")
        tests = [t for t in shape_q.tests(cfg, model) if t["kind"] == "total"]
        self.assertEqual(len(tests), 9)
        with cube_run.serve(cfg, run_dir) as client:
            for zone in ("America/New_York", "UTC", "Asia/Seoul"):
                conn.run(f"SET timezone = '{zone}'")
                self.assertEqual({t["id"]: shape_q.run_test(conn, client, cfg, model, t) for t in tests},
                                 {t["id"]: ("pass", {"equal": True}) for t in tests}, zone)
            for t in [t for t in tests if t["measure"] in ("last_booked", "last_seen")]:
                late = {**t, "members": [t["members"][0].replace(".value", "_late.value")]}
                if "kinds" in t:
                    late["kinds"] = {late["members"][0]: t["kinds"][t["members"][0]]}
                self.assertEqual(shape_q.run_test(conn, client, cfg, model, late), ("fail", {"equal": False}), t["id"])


if __name__ == "__main__":
    unittest.main()
