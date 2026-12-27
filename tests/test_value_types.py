"""Measures over columns whose values Cube and PostgreSQL write differently, and entities on materialized views.

Why: a max over timestamps failed v3:total on every configuration, because the two spellings of one time were compared as
text. A check that always fails cannot be corrected by anybody, so a person learns to ignore it.

The unit tests need no server. The integration tests start one Cube over a throw-away database.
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


@unittest.skipUnless(ENABLED, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class ValueTypesWithCubeTest(unittest.TestCase):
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
                    "midnight timestamp, never timestamptz, code text, qty numeric, rate double precision, share real)",
                    "INSERT INTO event SELECT g, 'I' || (g % 12 + 1), timestamp '2026-01-01 08:15:30.123456' + g * interval '5 h', "
                    "timestamptz '2026-01-01 08:15:30.987654+09' + g * interval '7 h', date '2026-01-01' + g, "
                    "timestamp '2026-01-01' + g * interval '1 day', NULL, lpad(g::text, 3, '0'), g + 0.5, g / 3.0, g / 3.0 "
                    "FROM generate_series(1, 200) g"):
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
