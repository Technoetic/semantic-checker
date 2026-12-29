"""Measures over columns whose values Cube and PostgreSQL write differently, and entities on materialized views.

Why: a max over timestamps failed v3:total on every configuration, because the two spellings of one time were compared as
text. A sum over double precision numbers depends on the order of addition, and the next step blamed the configuration or
the gold SQL for its last digit. A materialized view passed doctor and build, then cube called it missing. A check that
always fails and a next step that names the wrong place cannot be corrected by anybody, so a person learns to ignore them.

The unit tests need no server. The integration tests use a throw-away database, two of them with Cube.
"""

import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, cube_gen, cube_run, db, next_step, shape_q, stage_verify
from semantic_crosscheck.result import Result
from test_compare_unit import DEMO_COLUMNS, FakeClient, FakeConn, demo_cfg, demo_model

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

    def test_a_model_file_without_the_value_still_gives_the_test(self):
        """Somebody edited cube/model.json: Cube says what is missing, and verify does not end before that."""
        cfg = demo_cfg()
        model = demo_model(cfg)
        next(c for c in model["cubes"] if c["name"] == "m_on_hand")["measures"] = []
        self.assertIn("total:m_on_hand.value", [t["id"] for t in shape_q.tests(cfg, model)])

    def test_closure_totals_have_no_column_type(self):
        cfg = demo_cfg()
        for t in shape_q.tests(cfg, demo_model(cfg)):
            if t["kind"] == "total" and "hierarchy" in t:
                client = FakeClient(data=[{t["members"][0]: "12"}])
                self.assertEqual(shape_q.run_test(FakeConn(scalar=Decimal("12.0")), client, cfg, {}, t)[0], "pass")


class FloatMeasureTest(unittest.TestCase):
    """The next step of verify when a measure over a real or double precision column differs (sxc_demo.stock.qty here)."""
    NOTE = ("measures.on_hand: column qty is {}, whose last digits differ between Cube and PostgreSQL and with the order of "
            "addition; cast it to numeric in a view, use the view as the table of entities.stock and read it in the gold SQL too")
    ALONE = ", then rerun build, cube and verify. A difference that stays after that has another cause"

    def step(self, *checks, column_type: str = "double precision", agg: str = "sum", tried=None) -> tuple[str, str]:
        """(the next step, the next step that verify would give without looking at the column type)"""
        cfg = demo_cfg()
        cfg.measures["on_hand"].agg = agg
        stock = [(c, column_type if c == "qty" else t) for c, t in DEMO_COLUMNS["sxc_demo.stock"]]
        with mock.patch.dict(DEMO_COLUMNS, {"sxc_demo.stock": stock}):
            model = demo_model(cfg)
        res = Result("verify")
        for cid, ref, detail in checks:
            res.add(cid, "fail", ref, **detail)
        return (stage_verify._next_action(res, cfg, tried, next_step.float_notes(cfg, model)),
                stage_verify._next_action(res, cfg, tried))

    @staticmethod
    def differs(gold: str, *columns, **detail) -> tuple:
        return f"v1:{gold}", f"gold[x] {gold}", {"gold_rows": 9, "mismatched_columns": dict.fromkeys(columns, 2), **detail}

    def test_a_difference_of_a_float_measure_names_the_type_first(self):
        total = ("v3:total:m_on_hand.value", "measures.on_hand", {"equal": False})
        additive = ("v3:additive:m_on_hand.value:part.part_class", "measures.on_hand", {"equal": False, "orphan_rows": 0})
        for column_type in ("double precision", "real"):
            for check in (self.differs("q03_stock", "on_hand"), total, additive):
                with self.subTest(check=check[0], column_type=column_type):
                    self.assertEqual(self.step(check, column_type=column_type)[0], self.NOTE.format(column_type) + self.ALONE)

    def test_another_difference_next_to_it_is_still_named(self):
        note = self.NOTE.format("double precision")
        both = [self.differs("q03_stock", "on_hand"), self.differs("q02_where_used", "firm_open")]
        for checks in (both, both[::-1]):
            self.assertEqual(self.step(*checks)[0], note + self.ALONE + "; also look at measures.firm_open (column firm_open "
                             "differs in q02_where_used)")
        self.assertEqual(self.step(self.differs("q02_where_used", duplicate_keys_gold=2), both[0])[0],
                         note + self.ALONE + "; also look at gold[1] q02_where_used (a key came more than once in q02_where_used)")
        said, before = self.step(("v3:additive:m_on_hand.value:part.part_class", "measures.on_hand", {"orphan_rows": 3}))
        self.assertEqual(said, f"{note}; also {before}")

    def test_the_quantity_of_a_hierarchy_without_an_exact_value_is_named_as_well(self):
        """The closure oracle could not read it, so qty can differ in its last digits like a measure over such a column."""
        cfg = demo_cfg()
        model = demo_model(cfg)
        note = ("hierarchies.has_component: quantity (qty_per) of sxc_demo.bom_line is real or double precision, or holds NaN or "
                "an infinity, so the closure has no exact quantity to compare; cast it to numeric in a view, correct NaN and "
                "infinite values, use the view as the table of entities.bom_line and read it in the gold SQL too")
        gold, total = self.differs("q01_explosion", "qty"), ("v3:total:has_component_closure.qty", "hierarchies.has_component", {})
        for reason, check, first in (
                ("unsupported_quantity", gold, True), ("unsupported_quantity", total, True),
                ("unsupported_quantity", self.differs("q01_explosion", "path_count"), False),
                ("budget_exceeded", gold, False), ("budget_exceeded", total, False)):
            with self.subTest(check=check[0], columns=check[2].get("mismatched_columns"), reason=reason):
                res = Result("verify")
                res.add("v3:closure_oracle:has_component", "not_run", "hierarchies.has_component", reason=reason, limit="max_nodes")
                res.add(check[0], "fail", check[1], **check[2])
                before = stage_verify._next_action(res, cfg, None, next_step.float_notes(cfg, model))
                self.assertEqual(before.split("; also, ")[1].startswith(note), reason == "unsupported_quantity", before)
                self.assertNotIn("numeric", before.split("; also, ")[0])
                said = stage_verify._next_action(res, cfg, None, next_step.float_notes(cfg, model, res))
                self.assertEqual(said, note + self.ALONE if first else before)       # and it is said once

    def test_a_quantity_that_is_no_number_is_named_although_it_ends_the_additive_test(self):
        """With an [ontology] the sum over the classes of the parts ends in a ValueError. The step is the one that a run without
        an [ontology] gets for the same quantity."""
        cfg = demo_cfg()
        model = demo_model(cfg)

        def step(member: str, value: str, oracle: dict) -> str:
            test = next(t for t in shape_q.tests(cfg, model) if t["kind"] == "additive" and t["measure"] == member)
            client = FakeClient(data=[{member: value, test["dimension"]: "raw"}])
            status, detail = shape_q.run_test(FakeConn(rows=[[None, 0, 0]]), client, cfg, model, test)
            self.assertEqual((status, detail), ("error", {"error": "ValueError"}))
            res = Result("verify")
            res.add("v3:closure_oracle:has_component", "not_run" if oracle else "pass", "hierarchies.has_component", **oracle)
            res.add(f"v3:{test['id']}", status, test["config_ref"], **detail)
            said = stage_verify._next_action(res, cfg, None, next_step.float_notes(cfg, model, res))
            self.assertEqual(res.status, "error")
            return said
        unread = {"reason": "unsupported_quantity"}
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(value):
                self.assertEqual(step("has_component_closure.qty", value, unread),
                                 "hierarchies.has_component: quantity (qty_per) of sxc_demo.bom_line is real or double precision, or holds "
                                 "NaN or an infinity, so the closure has no exact quantity to compare; cast it to numeric in a view, "
                                 "correct NaN and infinite values, use the view as the table of entities.bom_line and read it in the gold "
                                 "SQL too, then rerun build, reason, cube and verify")
        for member, oracle in (("has_component_closure.qty", {}), ("has_component_closure.pairs", unread), ("m_on_hand.value", unread),
                               ("has_component_closure.qty", {"reason": "budget_exceeded", "limit": "max_nodes"})):
            with self.subTest(member=member, oracle=oracle):
                self.assertRegex(step(member, "NaN", oracle), rf"^v3:additive:{member}:\S+ could not run \(ValueError\): fix the gold SQL, ")

    def test_everything_else_keeps_its_text(self):
        float_total = ("v3:total:m_on_hand.value", "measures.on_hand", {"equal": False})
        for name, checks, setting in (
                ("another measure", [self.differs("q02_where_used", "firm_open")], {}),
                ("a change that removes the difference", [self.differs("q03_stock", "on_hand")],
                 {"tried": {"q03_stock": {"zero_if_null": ["on_hand"]}}}),
                ("rows on one side only", [self.differs("q03_stock", missing_in_cube=2)], {}),
                ("another total", [("v3:total:m_firm_open.value", "measures.firm_open", {"equal": False})], {}),
                ("a pair of measures", [("v3:pair:m_firm_open.value+m_on_hand.value", "measures.firm_open", {})], {}),
                ("a numeric column", [self.differs("q03_stock", "on_hand")], {"column_type": "numeric"}),
                ("the total of a numeric column", [float_total], {"column_type": "numeric"}),
                ("a count", [self.differs("q03_stock", "on_hand")], {"agg": "count"}),
                ("the total of a count", [float_total], {"agg": "count"})):
            with self.subTest(name):
                said, before = self.step(*checks, **setting)
                self.assertEqual(said, before)
                self.assertNotIn("double precision", said)

    def test_a_term_of_a_combine_brings_its_type_along(self):
        """The sum of a combine is as inexact as its terms. A ratio is calculated in numeric, whatever its columns are."""
        cfg = demo_cfg()
        cfg.measures["free"] = config.Measure(name="free", agg="combine", terms={"firm_open": Decimal(-1), "on_hand": Decimal(1)})
        cfg.measures["cover"] = config.Measure(name="cover", agg="ratio", numerator="on_hand", denominator="firm_open", scale=Decimal(1))
        config.check_measures(cfg)
        stock = [(c, "real" if c == "qty" else t) for c, t in DEMO_COLUMNS["sxc_demo.stock"]]
        with mock.patch.dict(DEMO_COLUMNS, {"sxc_demo.stock": stock}):
            notes = next_step.float_notes(cfg, demo_model(cfg))
        self.assertEqual({m: notes[m] for m in ("m_on_hand.value", "m_free.value")},
                         dict.fromkeys(("m_on_hand.value", "m_free.value"), self.NOTE.format("real")))
        self.assertNotIn("m_cover.value", notes)
        self.assertNotIn("m_firm_open.value", notes)

    def test_the_model_of_other_columns_does_not_change(self):
        meta = [m.get("meta") for c in demo_model(demo_cfg())["cubes"] for m in c["measures"] if m.get("meta")]
        self.assertEqual(meta, [{"sxc_kind": "number"}] * 4)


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
    def test_float_measures_and_materialized_views_through_the_stages(self):
        text = (ENTITIES + '[entities.part_of]\ntable = "sxc_demo.part_of"\nkey = ["parent", "child"]\n'
                '[entities.event_exact]\ntable = "sxc_demo.event_exact"\nkey = ["event_id"]\n'
                '[entities.event_copy]\ntable = "sxc_demo.event_copy"\nkey = ["event_id"]\n'
                '[hierarchies.contains]\nedge = "part_of"\nnode = "item"\nparent = "parent"\nchild = "child"\n'
                'quantity = "qty"\n' + measure("max_rate", "rate", "max") + measure("sum_share", "share", "sum")
                + measure("rates", "rate", "count") + measure("max_half", "half", "max")
                + measure("exact_rate", "rate", "max", "event_exact") + measure("exact_sum", "rate", "sum", "event_exact")
                + measure("moved", "qty", "sum", "event_copy") + measure("last_booked", "booked", "max", "event_copy"))
        golds = {}
        for name, member, column, agg, table in (
                ("max_rate", "max_rate", "rate", "max", "event"), ("exact_rate", "exact_rate", "rate", "max", "event_exact"),
                ("moved", "moved", "qty", "sum", "event_copy"), ("half_way", "exact_rate", "rate", "max", "event")):
            golds[name] = (f"SELECT i.item_id, {agg}(e.{column}) AS value FROM sxc_demo.item i "
                           f"LEFT JOIN sxc_demo.{table} e ON e.item_id = i.item_id GROUP BY i.item_id")
            text += (f'[[gold]]\nid = "{name}"\nsql = "{name}.sql"\nkey = "item_id"\n[gold.cube_query]\n'
                     f'dimensions = ["item.item_id"]\nmeasures = ["m_{member}.value"]\n[gold.map]\n'
                     f'item_id = "item.item_id"\nvalue = "m_{member}.value"\n')
        project = Path(tempfile.mkdtemp(dir=self.tmp))
        (project / "crosscheck.toml").write_text(text, encoding="utf-8", newline="\n")
        for name, sql in golds.items():
            (project / f"{name}.sql").write_text(sql + "\n", encoding="utf-8", newline="\n")
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            codes = [sxc.main([*stage, "--config", str(project / "crosscheck.toml"), "--out", str(project / "out")])
                     for stage in (["build"], ["cube"], ["verify", "--only", "v1,v2,v3"])]
        self.assertEqual(codes, [0, 0, 1], said.getvalue())
        result = json.loads((project / "out" / "verify" / "result.json").read_text(encoding="utf-8"))
        failed = {c["id"] for c in result["checks"] if c["status"] == "fail"}
        self.assertTrue({"v1:max_rate", "v2:max_rate:all", "v3:total:m_sum_share.value"} <= failed, failed)
        half = {"v1:half_way", "v2:half_way:all"}   # the entity reads the numeric view, its gold SQL still reads the table
        self.assertTrue(half <= failed, failed)
        self.assertFalse({i for i in failed - half if "max_rate" not in i and "sum_share" not in i},
                         "numeric values, a count, exact halves and the columns of a materialized view agree")
        self.assertEqual(result["next_safe_action"], "measures.max_rate: column rate is double precision, whose last digits "
                         "differ between Cube and PostgreSQL and with the order of addition; cast it to numeric in a view, "
                         "use the view as the table of entities.event and read it in the gold SQL too, then rerun build, cube "
                         "and verify. A difference that stays after that has another cause; also look at gold[3] half_way "
                         "(column value differs in half_way)")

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
