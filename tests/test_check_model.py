"""Stage check-model without a database and without Cube: the mapping file, the gold SQL text and the comparison."""
import contextlib
import datetime as dt
import io
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "semantic-crosscheck" / "scripts"))

import sxc  # noqa: E402
from semantic_crosscheck import model_compare as compare  # noqa: E402
from semantic_crosscheck import model_config as mc  # noqa: E402
from semantic_crosscheck import model_draft, model_facts, model_report, model_values, stage_check_model  # noqa: E402
from semantic_crosscheck.cube_client import CubeError, CubeRowLimitError  # noqa: E402
from semantic_crosscheck.result import Result, StageError  # noqa: E402


def member(name, kind="dimension", type_="string", **more):
    return {"name": name, "kind": kind, "public": True, "type": type_, "agg": None, "alias": None, "sql": "SELECT 1", **more}


def cube(name, view=False, source="default"):
    return {"name": name, "file": f"cubes/{name}.yml", "view": view, "data_source": source, "pre_aggregations": 0,
            "key_names": [] if view else ["id"], "joins_left_out": 0, "rows": None}


FACTS = {
    "cubes": [cube("stock"), cube("orders"), cube("overview", view=True), cube("remote", source="lake"), cube("private")],
    "members": [
        member("stock.id", public=False), member("stock.item_id"), member("stock.secret", public=False), member("stock.counted_on", type_="time"),
        member("stock.on_hand", "measure", "number", agg="sum"), member("stock.mean", "measure", "number", agg="avg"),
        member("stock.main_only", "segment", None),
        member("orders.item_id"), member("orders.count", "measure", "number", agg="count"),
        member("overview.on_hand", "measure", "number", agg="sum", alias="stock.on_hand"),
        member("remote.item_id"), member("private.id", public=False),
    ],
}
MAP = '[gold.a]\nmap = { item_id = "stock.item_id", on_hand = "stock.on_hand" }\n'


def load(body, head="version = 1\n"):
    return mc.loads(head + body, "cube-check.toml", pathlib.Path("base"))


def resolved(body):
    cfg = load(body)
    mc.resolve(cfg, mc.Members(FACTS))
    return cfg.files["a"]


class MappingFile(unittest.TestCase):
    def refused(self, body, *parts, head="version = 1\n", model=False):
        with self.assertRaises(StageError) as caught:
            resolved(body) if model else load(body, head)
        self.assertEqual(caught.exception.exit_code, 2)
        for part in parts:
            self.assertIn(part, str(caught.exception))

    def test_everything_the_format_offers(self):
        cfg = load('''
[model]
path = "model"
gold = "reports"
dsn_env = "PLANT_DSN"
timezone = "Asia/Seoul"
null_is_zero = true
ignore_zero_rows = true
max_cases = 5
statement_timeout_ms = 1000
max_rows = 10
env = ["PLANT_SCHEMA"]
[gold.a]
map = { day = "stock.counted_on.day", on_hand = "stock.on_hand", item_id = "stock.item_id" }
filter = { "stock.item_id" = ":item", "orders.item_id" = { operator = "notEquals", values = ["x", 1.50] } }
dates = { "stock.counted_on" = [":year-01-01", 2026-12-31] }
segments = ["stock.main_only"]
cases = [{ item = "A", year = 2026 }]
key = ["day"]
where = "on_hand > 0"
decimals = { on_hand = 2 }
null_is_zero = false
allow_empty = true
[gold.b]
skip = "a list, no measure"
''')
        self.assertEqual((cfg.model, cfg.gold), (pathlib.Path("base/model"), pathlib.Path("base/reports")))
        self.assertEqual((cfg.dsn_env, cfg.timezone, cfg.max_cases, cfg.env), ("PLANT_DSN", "Asia/Seoul", 5, ["PLANT_SCHEMA"]))
        entry = cfg.files["a"]
        self.assertEqual(entry.map["day"], mc.Target("stock.counted_on", "day"))
        self.assertEqual(entry.map["day"].key, "stock.counted_on.day")
        self.assertEqual(entry.filter["stock.item_id"], [("equals", [":item"])])
        self.assertEqual(entry.filter["orders.item_id"][0][0], "notEquals")
        self.assertFalse(entry.null_is_zero)          # the entry decides against [model]
        self.assertTrue(entry.ignore_zero_rows)       # [model] is the default
        self.assertEqual(cfg.files["b"].skip, "a list, no measure")

    def test_what_is_not_understood_is_refused(self):
        self.refused("", "version = 1", head="")
        self.refused("", "version = 1", head="version = true\n")
        self.refused("x = [", "no valid TOML")
        self.refused("[modle]\n", "unknown key 'modle'", "near: model")
        self.refused("[model]\npaht = 'm'\n", "[model]", "near: path")
        self.refused("[model]\nmax_rows = true\n", "max_rows")
        self.refused("[model]\nnull_is_zero = 1\n", "true or false")
        self.refused("[model]\ntimezone = \"UTC'; x\"\n", "timezone")
        self.refused("[model]\ndsn_env = 'postgresql://h/d'\n", "NAME of an environment variable")
        for name in ("PGPASSWORD", "CUBEJS_DB_PASS", "SXC_PG_DSN", "NODE_OPTIONS", "node_options"):
            self.refused(f"[model]\nenv = ['{name}']\n", name)
        self.refused("[gold.a]\n", "[gold.a]", "needs map")
        self.refused("[gold.a]\nmap = {}\n", "map")
        self.refused("[gold.a]\nskip = ' '\n", "skip")
        self.refused(MAP + "skip = 'why'\n", "skip stands alone")
        self.refused(MAP + "filtr = {}\n", "near: filter")
        self.refused("[gold.a]\nmap = { x = 'stock' }\n", "map.x", "cube.member")
        self.refused("[gold.a]\nmap = { x = 'stock.counted_on.minute' }\n", "minute", "month")
        self.refused(MAP + "filter = { 'stock.item_id' = [] }\n", "at least one value")
        self.refused(MAP + "filter = { 'stock.item_id' = { operator = 'equal', values = ['x'] } }\n", "near: equals")
        self.refused(MAP + "filter = { 'stock.item_id' = { operator = 'set', values = ['x'] } }\n", "takes no values")
        self.refused(MAP + "dates = { 'stock.counted_on' = ['2026-01-01'] }\n", "[from, to]")
        self.refused(MAP + "cases = []\n", "cases")
        self.refused(MAP + "key = ['itm_id']\n", "near: item_id")
        self.refused(MAP + "decimals = { on_hand = -1 }\n", "decimals")

    def test_members_are_held_against_the_model(self):
        entry = resolved(MAP)
        self.assertEqual((entry.key, entry.measures), (["item_id"], ["on_hand"]))
        self.refused("[gold.a]\nmap = { x = 'stock.on_hnd' }\n", "map.x", "stock.on_hnd", "near: stock.on_hand", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.secret' }\n", "not public", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.id' }\n", "is a primary key", "public: true", model=True)
        self.refused("[gold.a]\nmap = { x = 'private.id' }\n", "is not public", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.main_only' }\n", "is a segment", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.item_id.day' }\n", "no time dimension", model=True)
        self.refused("[gold.a]\nmap = { x = 'remote.item_id' }\n", "data source 'lake'", model=True)
        self.refused(MAP + "filter = { 'orders.itemid' = 'x' }\n", "near: orders.item_id", model=True)
        self.refused(MAP + "dates = { 'stock.item_id' = ['2026-01-01', '2026-01-02'] }\n", "no time dimension", model=True)
        self.refused(MAP + "segments = ['stock.on_hand']\n", "not a segment", model=True)
        self.refused(MAP + "key = ['on_hand']\n", "is a measure", model=True)
        self.refused(MAP + "decimals = { item_id = 2 }\n", "no measure", model=True)

    def test_a_view_member_knows_its_origin(self):
        members = mc.Members(FACTS)
        self.assertEqual(members.origin("overview.on_hand"), "stock.on_hand")
        self.assertEqual(members.origin("stock.on_hand"), "stock.on_hand")


def gold_sql(text, entry=None, max_rows=100):
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "a.sql"
        path.write_text(text, encoding="utf-8")
        return compare.GoldSql(path, entry, max_rows)


class GoldStatement(unittest.TestCase):
    def test_parameters_are_found_only_where_they_are_parameters(self):
        sql = gold_sql("""-- :no
SELECT ':no', E'it\\'s :no', $t$ :no ' $t$, ":no", x::text, a[1:2] /* :no /* ; */ :no */ -- '
FROM t WHERE a = :one AND b = :two AND c = :one;
""")
        self.assertEqual(sql.parameters, ["one", "two"])
        self.assertIn("a = $1 AND b = $2 AND c = $1\n)", sql.statement)
        self.assertNotIn("--", sql.statement)
        self.assertNotIn("/*", sql.statement)
        self.assertIn("a[1:2]", sql.statement)
        self.assertIn("':no', E'it\\'s :no', $t$ :no ' $t$, \":no\", x::text", sql.statement)

    def test_where_wraps_the_statement_with_its_order_and_limit(self):
        entry = resolved(MAP + "where = 'on_hand > :least -- all'\n")
        sql = gold_sql("SELECT * FROM t ORDER BY 1 LIMIT 5 ;\n", entry)
        self.assertEqual(sql.statement, "SELECT sxc_gold.*, (\non_hand > $1\n) IS TRUE AS sxc_compared FROM (\n"
                                        "SELECT * FROM t ORDER BY 1 LIMIT 5\n) AS sxc_gold\nLIMIT 100")
        self.assertEqual((sql.own_parameters, sql.parameters), ([], ["least"]))

    def test_nothing_to_run_is_refused(self):
        for text in ("-- only a comment\n", " ; ", "SELECT 1 /* open"):
            with self.assertRaises(StageError):
                gold_sql(text)


class Cases(unittest.TestCase):
    MEMBERS = mc.Members(FACTS)

    def check(self, body, sql):
        entry = resolved(MAP + body)
        compare.check_cases("[gold.a]", entry, gold_sql(sql, entry), self.MEMBERS)
        return entry, gold_sql(sql, entry)

    def refused(self, body, sql, *parts):
        with self.assertRaises(StageError) as caught:
            self.check(body, sql)
        for part in parts:
            self.assertIn(part, str(caught.exception))

    def test_only_a_whole_filter_value_can_come_from_the_model(self):
        entry, sql = self.check("filter = { 'stock.item_id' = ':item' }\n", "SELECT :item")
        self.assertEqual(compare.model_values_of(entry, sql), ("item", "stock.item_id"))
        self.refused("", "SELECT :item", ":item", "a.sql", "cases")
        self.refused("filter = { 'stock.item_id' = ':item' }\n", "SELECT :item, :other", ":item")
        self.refused("filter = { 'stock.item_id' = { operator = 'gt', values = [':item'] } }\n", "SELECT :item", ":item")
        self.refused("filter = { 'stock.item_id' = ':item' }\ndates = { 'stock.counted_on' = [':item', ':item'] }\n",
                     "SELECT :item", ":item")
        self.refused("filter = { 'stock.counted_on' = ':item' }\n", "SELECT :item", "cannot give the values")

    def test_cases_and_parameters_have_to_match(self):
        self.refused("cases = [{ item = 'x' }, { itm = 'x' }]\n", "SELECT :item", "case 2", ":item")
        self.refused("cases = [{ item = 'x', oter = 1 }]\n", "SELECT :item", "'oter'", "nothing uses")
        self.refused("cases = [{ year = 26 }]\ndates = { 'stock.counted_on' = [':year-01-01', ':year-12-31'] }\n",
                     "SELECT 1", "2026-01-31")
        self.refused("dates = { 'stock.counted_on' = ['2026-02-01', '2026-01-01'] }\n", "SELECT 1", "after the last day")
        self.refused("dates = { 'stock.counted_on' = ['2026-02-30', '2026-03-01'] }\n", "SELECT 1", "2026-01-31")

    def test_the_question_to_cube(self):
        entry = resolved("""[gold.a]
map = { month = "stock.counted_on.month", item_id = "stock.item_id", on_hand = "stock.on_hand", same = "stock.on_hand" }
filter = { "stock.item_id" = ":items", "orders.item_id" = { operator = "set" }, "orders.count" = { operator = "gt", values = [0.50, true] } }
dates = { "stock.counted_on" = [":year-01-01", 2026-12-31] }
segments = ["stock.main_only"]
""")
        query = compare.cube_query("here", entry, {"items": ["a", 7], "year": 2026}, "Asia/Seoul", 10)
        self.assertEqual(query, {
            "measures": ["stock.on_hand"], "dimensions": ["stock.item_id"], "segments": ["stock.main_only"],
            "timeDimensions": [{"dimension": "stock.counted_on", "granularity": "month",
                                "dateRange": ["2026-01-01", "2026-12-31"]}],
            "filters": [{"member": "stock.item_id", "operator": "equals", "values": ["a", "7"]},
                        {"member": "orders.item_id", "operator": "set"},
                        {"member": "orders.count", "operator": "gt", "values": ["0.50", "true"]}],
            "timezone": "Asia/Seoul", "limit": 10})

    def test_what_the_mapping_gives_to_cube(self):
        def given(body):
            return compare.mapped_parameters(resolved(MAP + body))
        self.assertEqual(given("cases = [{ year = 2026 }]\n"), [])
        self.assertEqual(given("cases = [{ year = 2026 }]\nwhere = 'on_hand > :year'\n"), [])
        self.assertEqual(given("dates = { 'stock.counted_on' = [':year-01-01', ':year-12-31'] }\n"), ["year", "year"])
        self.assertEqual(given("filter = { 'stock.item_id' = ['x', ':item'] }\n"), ["item"])

    def test_the_sample_does_not_depend_on_the_order(self):
        values = [str(n) for n in range(50)]
        self.assertEqual(compare.sample(values, 5), compare.sample(values[::-1], 5))
        self.assertEqual(len(compare.sample(values, 5)), 5)


class Values(unittest.TestCase):
    UTC = dt.timezone.utc

    def test_labels_of_periods(self):
        def start(value, granularity, tz=self.UTC):
            return compare.period_start(value, granularity, tz)
        for value, granularity, expected in (
                ("2026-01", "month", "2026-01-01"), ("202601", "month", "2026-01-01"), ("2026/01", "month", "2026-01-01"),
                (dt.date(2026, 1, 1), "month", "2026-01-01"), ("2026-Q3", "quarter", "2026-07-01"),
                ("2026-W01", "week", "2025-12-29"), (2026, "year", "2026-01-01"), (Decimal("2026"), "year", "2026-01-01"),
                (2026.0, "year", "2026-01-01"), ("20260131", "day", "2026-01-31"), ("2026-01-31", "day", "2026-01-31")):
            with self.subTest(value=value):
                self.assertEqual(start(value, granularity), start(f"{expected}T00:00:00.000", granularity))
        self.assertEqual(start("2026-01-31 07", "hour"), start("2026-01-31T07:00:00.000", "hour"))
        seoul = dt.timezone(dt.timedelta(hours=9))
        self.assertEqual(start(dt.datetime(2026, 1, 1, tzinfo=seoul), "month", seoul), start("2026-01", "month"))
        self.assertNotEqual(start(dt.datetime(2026, 1, 1, tzinfo=seoul), "month"), start("2026-01", "month"))
        # What names no period, or another day of it, must not match one.
        for value in ("January", "2026-13", 1, "1", dt.date(2026, 1, 15)):
            self.assertNotEqual(start(value, "month"), start("2026-01", "month"))
        self.assertIsNone(start(None, "month"))

    def test_a_month_of_a_date_column_is_read_on_the_clock_of_the_server(self):
        # date_trunc('month', <date>) gives midnight of the server's zone as a moment. The clock tells what it showed.
        seoul = dt.timezone(dt.timedelta(hours=9))
        for granularity, start in (("month", dt.datetime(2026, 3, 1)), ("week", dt.datetime(2026, 3, 2)), ("day", dt.datetime(2026, 3, 5)),
                                   ("quarter", dt.datetime(2026, 4, 1)), ("year", dt.datetime(2026, 1, 1))):
            with self.subTest(granularity=granularity):
                moment = start.replace(tzinfo=seoul).astimezone(self.UTC)
                want = compare.period_start(f"{start.date()}T00:00:00.000", granularity, self.UTC)
                self.assertNotEqual(compare.period_start(moment, granularity, self.UTC), want)
                self.assertEqual(compare.period_start(moment, granularity, self.UTC, {moment: start}), want)
        # What starts no period on either clock stays as it is, and the time zone of the query comes first.
        other = dt.datetime(2026, 3, 1, 5, tzinfo=self.UTC)
        self.assertEqual(compare.period_start(other, "month", self.UTC, {other: dt.datetime(2026, 3, 1, 14)}),
                         compare.period_start(other, "month", self.UTC))
        own = {"m": dt.datetime(2026, 3, 1, tzinfo=self.UTC), "n": 1}
        entry = mc.GoldFile("a", map={"m": mc.Target("stock.counted_on", "month"), "n": mc.Target("stock.on_hand")})
        self.assertEqual(compare.server_clock(None, entry, [own, {"m": None, "n": 2}], self.UTC), {})   # nobody is asked

    def tally(self, body, *cases, tz=UTC, left_out=()):
        entry = resolved(body)
        members, total = mc.Members(FACTS), compare.Tally(entry)
        gone = [dict(zip(entry.map, row)) for row in left_out]
        for gold, cube in cases:
            fields = [target.key for target in entry.map.values()]
            gold = compare.GoldRows([dict(zip(entry.map, row)) for row in gold], gone)
            total.add({}, *compare.canonical_case(entry, members, gold, [dict(zip(fields, row)) for row in cube], tz), len(gone))
        return total, compare.describe(total, members, lambda member: "cubes/x.yml:1", [])

    def test_equal_values_in_other_forms(self):
        total, lines = self.tally(MAP, ([("a", Decimal("1.50")), (None, 2), ("01", None)],
                                        [("a", "1.5"), (None, "2.000"), ("01", None)]))
        self.assertEqual((total.failed, total.rows, lines), (0, 3, []))
        self.assertEqual(total.without_values(), [])

    def test_keys_are_compared_exactly(self):
        total, lines = self.tally(MAP, ([("a ", 1), ("01", 1)], [("a", "1"), ("1", "1")]))
        self.assertEqual((total.failed, total.rows, total.only_gold, total.only_cube), (1, 0, 2, 2))
        self.assertIn("another form of the value", " ".join(lines))

    def test_a_moment_is_compared_in_the_time_zone_of_the_query(self):
        body = "[gold.a]\nmap = { at = 'stock.counted_on', on_hand = 'stock.on_hand' }\n"
        seoul = dt.timezone(dt.timedelta(hours=9))
        gold = [(dt.datetime(2025, 12, 31, 15, tzinfo=self.UTC), 7)]
        for tz, cube, failed in ((seoul, "2026-01-01T00:00:00.000", 0), (seoul, "2025-12-31T15:00:00.000", 1),
                                 (self.UTC, "2025-12-31T15:00:00.000", 0)):
            with self.subTest(tz=tz, cube=cube):
                self.assertEqual(self.tally(body, (gold, [(cube, 7)]), tz=tz)[0].failed, failed)

    def test_repeated_keys_never_pass(self):
        total, lines = self.tally(MAP, ([("a", 1), ("a", 1)], [("a", "1")]))
        self.assertEqual((total.failed, total.repeated_gold), (1, 1))
        self.assertIn("more than one gold row", lines[0])

    def test_null_and_zero_are_different_until_the_file_says_otherwise(self):
        rows = ([("a", None), ("b", None), ("c", None), ("d", 5)], [("a", 0), ("b", "0.0"), ("c", 0), ("d", 5)])
        total, lines = self.tally(MAP, rows)
        self.assertEqual(total.failed, 1)
        self.assertIn("null_is_zero", lines[1])
        self.assertEqual(self.tally(MAP + "null_is_zero = true\n", rows)[0].failed, 0)

    def test_a_code_of_zeros_is_no_number(self):
        """Cube calls a measure of type max a number, over a column of texts too. There 00 was read as 0, and 0 counts as nothing."""
        for gold, cube, failed in (("00", "00", 0), ("00", None, 1), ("00", "0", 1), ("000", "00", 1), ("0E5", "0", 1),
                                   ("00.00", None, 1), ("0E-5", None, 1), ("-00", None, 1), ("0", None, 0), ("0.00", None, 0), (0, "0.0", 0),
                                   # what to_char makes of the number 0 with FM990.99, FM999.00, S9 and (without the blank) 9.0EEEE
                                   ("0.", None, 0), (".00", "0", 0), ("+0", 0, 0), ("0.0e+00", "0", 0), ("12.50", 12.5, 0), ("01", "1", 0)):
            with self.subTest(gold=gold, cube=cube):
                total, lines = self.tally(MAP + "null_is_zero = true\n", ([("a", gold)], [("a", cube)]))
                self.assertEqual((total.failed, "NULL on one side" in " ".join(lines)), (failed, False))
        total, lines = self.tally(MAP, ([("a", "00"), ("b", "14")], [("b", "14")]))
        self.assertEqual((total.only_gold, total.with_value, total.only_zero_rows()), (1, {"on_hand": 2}, False), lines)

    def test_null_beside_zero_is_told_from_the_first_row(self):
        """For a class without orders the gold SQL gives 0 and Cube gives NULL. Neither a cube nor a measure is wrong then."""
        for rows in (([("a", 0)], [("a", None)]), ([("a", None), ("b", 5)], [("a", "0.0"), ("b", 5)])):
            total, lines = self.tally(MAP, rows)
            self.assertIn("NULL on one side and 0 on the other", lines[1])
            self.assertEqual(self.step(total, joins=["stock.orders"]), "set null_is_zero = true for this file when NULL and 0 mean the "
                                                                       "same in it; otherwise one of the two is wrong")
        for rows in (([("a", 0), ("b", 5)], [("a", None), ("b", 6)]), ([("a", 0), ("b", 5)], [("a", None)])):
            self.assertIn("compare the definition of ", self.step(self.tally(MAP, rows)[0]))

    def test_only_what_the_gold_sql_says_can_be_lost(self):
        def lost(gold, cube, missing=True, body=MAP):
            total = compare.Tally(resolved(body))
            total.add({}, gold, cube, 0, missing)
            return total.failed, total.lost, total.details().get("values_that_the_model_lost", 0)
        row, zero = {"item_id": "a", "on_hand": "5"}, {"item_id": "a", "on_hand": "0"}
        self.assertEqual(lost([row], []), (1, 1, 1))
        self.assertEqual(lost([row], [], missing=False), (1, 0, 0))
        self.assertEqual(lost([row], [row]), (0, 0, 0))
        self.assertEqual(lost([zero], []), (1, 0, 0))                           # a model without this row can be right
        self.assertEqual(lost([], []), (0, 0, 0))
        # `decimals` makes 0.0045 the same as 0 beside a value of the model. Without one it stays an answer.
        small, coarse = {"item_id": "a", "on_hand": "0.0045"}, MAP + "decimals = { on_hand = 2 }\n"
        self.assertEqual((lost([small], [], body=coarse), lost([small], [zero], body=coarse)), ((1, 1, 1), (0, 0, 0)))
        self.assertEqual([compare.Tally(resolved(coarse)).answers(rows) for rows in ([zero, small], [zero], [])], [True, False, False])
        # A code of zeros and an empty text are answers. `ignore_zero_rows` leaves out a row of empty texts and none with a code, and
        # nobody is told to set it where it is set. An agreement on empty texts proves nothing.
        texts, strict = (compare.Tally(resolved(MAP + more)) for more in ("ignore_zero_rows = true\n", ""))
        code, empty = ({"item_id": "a", "on_hand": text} for text in ("00", ""))
        self.assertEqual([(texts.answers([row]), texts.tells([row])) for row in (code, empty, zero)], [(True, True), (True, False), (False, False)])
        for total, expected in ((texts, (1, 1, 1, False)), (strict, (2, 2, 1, False))):
            total.add({}, [code], [])
            total.add({}, [zero], [])
            self.assertEqual((total.failed, total.only_gold, total.zero_only, total.only_zero_rows()), expected)
            total.add({}, [empty], [])
        self.assertEqual((texts.failed, texts.zero_only, strict.failed, strict.zero_only), (1, 2, 3, 1))
        only_rows = "[gold.a]\nmap = { item_id = 'stock.item_id' }\n"
        self.assertEqual((lost([{"item_id": "a"}], [], body=only_rows), lost([], [], body=only_rows)), ((1, 1, 1), (0, 0, 0)))

    def test_rows_of_zeros(self):
        rows = ([("a", 5), ("b", 0), ("c", None)], [("a", 5), ("d", "0")])
        total, lines = self.tally(MAP, rows)
        self.assertEqual((total.failed, total.only_gold, total.only_cube), (1, 2, 1))
        self.assertIn("ignore_zero_rows", lines[-1])
        self.assertEqual(self.tally(MAP + "ignore_zero_rows = true\n", rows)[0].failed, 0)
        total, _ = self.tally(MAP + "ignore_zero_rows = true\n", ([("a", 5), ("b", 1)], [("a", 5)]))
        self.assertEqual((total.failed, total.only_gold), (1, 1))
        # A file without a measure has no zeros: a missing row is always a difference.
        total, _ = self.tally("[gold.a]\nmap = { item_id = 'stock.item_id' }\nignore_zero_rows = true\n", ([("a",)], []))
        self.assertEqual(total.failed, 1)

    def test_agreement_on_nothing_is_no_value(self):
        zeros = ([("a", 0), ("b", None)], [("a", 0), ("b", None)])
        self.assertEqual(self.tally(MAP, zeros)[0].without_values(), ["a.on_hand"])
        self.assertEqual(self.tally(MAP, ([], []))[0].without_values(), ["a.on_hand"])
        self.assertEqual(self.tally(MAP, ([("a", 1)], []))[0].without_values(), [])     # it fails for another reason
        self.assertEqual(self.tally("[gold.a]\nmap = { item_id = 'stock.item_id' }\n", ([], []))[0].without_values(), ["a"])

    def test_a_case_that_agrees_on_nothing_is_counted(self):
        cases = ([("a", 1)], [("a", 1)]), ([], []), ([("a", 0), ("b", None)], [("a", 0), ("b", None)]), ([], [("a", 1)])
        total, _ = self.tally(MAP, *cases)
        self.assertEqual((total.cases, total.failed, total.empty_cases), (4, 1, [2, 3]))
        self.assertEqual(total.details()["cases_without_values"], 2)
        # A file that compares no measure compares its rows.
        total, _ = self.tally("[gold.a]\nmap = { item_id = 'stock.item_id' }\n", ([("a",)], [("a",)]), ([], []))
        self.assertEqual(total.empty_cases, [2])

    def test_decimals_that_cannot_tell_a_value_from_zero_prove_nothing(self):
        always_zero = ([("a", Decimal("0.231")), ("b", Decimal("0.187"))], [("a", 0), ("b", 0)])
        total, _ = self.tally(MAP + "decimals = { on_hand = 0 }\n", always_zero)
        self.assertEqual((total.failed, total.without_values(), total.within, total.finer),
                         (0, ["a.on_hand"], {"on_hand": 2}, {"on_hand": 2}))
        self.assertEqual(self.tally(MAP + "decimals = { on_hand = 3 }\n", always_zero)[0].failed, 1)
        # The ordinary use: the gold value is rounded and Cube is not. It counts, and nothing is held against it.
        rounded = ([("a", Decimal("0.23")), ("b", Decimal("5.00")), ("c", 0)], [("a", "0.2312"), ("b", 5), ("c", "0.001")])
        total, _ = self.tally(MAP + "decimals = { on_hand = 2 }\n", rounded)
        self.assertEqual((total.failed, total.without_values(), total.within, total.finer), (0, [], {"on_hand": 2}, {"on_hand": 0}))
        # A row that only one side has is no row of zeros because its value lies below the tolerance.
        total, _ = self.tally(MAP + "decimals = { on_hand = 0 }\nignore_zero_rows = true\n", ([("a", Decimal("0.4")), ("b", 5)], [("b", 5)]))
        self.assertEqual((total.failed, total.only_gold), (1, 1))

    def test_where_leaves_out_the_same_keys_on_both_sides(self):
        gold, cube = [("a", 1), ("b", 2)], [("a", 1), ("b", 2), ("c", 3)]
        self.assertEqual(self.tally(MAP, (gold, cube))[0].only_cube, 1)
        total, _ = self.tally(MAP, (gold, cube), left_out=[("c", 9), ("d", 4)])
        self.assertEqual((total.failed, total.rows, total.left_out), (0, 2, 2))
        # A Cube row that the gold SQL does not know at all, and a key that also has a compared row, stay in.
        self.assertEqual(self.tally(MAP, (gold, [*cube, ("x", 1)]), left_out=[("c", 9)])[0].only_cube, 1)
        self.assertEqual(self.tally(MAP, (gold, [("a", 1), ("b", 7)]), left_out=[("b", 9)])[0].failed, 1)

    def test_decimals_allow_half_a_unit_and_no_more(self):
        body = MAP + "decimals = { on_hand = 2 }\n"
        self.assertEqual(self.tally(body, ([("a", Decimal("1.01"))], [("a", "1.005")]))[0].failed, 0)
        self.assertEqual(self.tally(body, ([("a", Decimal("1.01"))], [("a", "1.0049")]))[0].failed, 1)
        self.assertEqual(self.tally(MAP, ([("a", Decimal("1.01"))], [("a", "1.0100001")]))[0].failed, 1)

    def test_the_last_digits_of_a_division_do_not_decide(self):
        body = MAP + "decimals = { on_hand = 1 }\n"
        self.assertEqual(self.tally(body, ([("a", Decimal("1.1"))], [("a", "1.04999999999999999999")]))[0].failed, 0)
        self.assertEqual(self.tally(body, ([("a", Decimal("1.1"))], [("a", "1.0499")]))[0].failed, 1)
        self.assertEqual(self.tally(MAP, ([("a", Decimal("1.05"))], [("a", "1.04999999999999999999")]))[0].failed, 1)
        # A gold value that agrees with 0 in this way still proves nothing.
        total, _ = self.tally(body, ([("a", Decimal("0.05000000000000000001"))], [("a", "0")]))
        self.assertEqual((total.failed, total.without_values()), (0, ["a.on_hand"]))

    def pattern(self, pairs, body=MAP):
        lines = self.tally(body, ([(str(i), g) for i, (g, _) in enumerate(pairs)],
                                  [(str(i), str(c)) for i, (_, c) in enumerate(pairs)]))[1]
        return next((line for line in lines if line.startswith("looks like")), "")

    def test_what_a_difference_looks_like(self):
        self.assertIn("leaves rows out", self.pattern([(5, 4), (7, 3), (9, 2)]))
        self.assertIn("counts rows", self.pattern([(5, 6), (7, 8), (9, 12)]))
        self.assertIn("factor of 100", self.pattern([(5, 500), (7, 700), (9, 900)]))
        self.assertIn("factor of 1/60", self.pattern([(60, 1), (120, 2), (30, 0.5)]))
        self.assertIn("multiplied by a join", self.pattern([(5, 10), (7, 21), (9, 36)]))
        # One factor in every row is a unit first of all, whatever its size, also in negative values.
        for factor in (2, 10, 12):
            self.assertIn(f"one constant factor of {factor} (a unit, or a join that", self.pattern([(5, 5 * factor), (-7, -7 * factor), (9, 9 * factor)]))
        self.assertIn("counts rows", self.pattern([(1, 2), (1, 2), (1, 2)]))                 # ones and twos show no factor
        self.assertIn("rounding", self.pattern([(1000.01, 1000.0100001), (7000.02, 7000.0200003), (900, 900.0000001)]))
        self.assertIn("decimals = { on_hand = 1 }", self.pattern([(2.5, 2.4583), (3.1, 3.1333), (4, 4.0412)]))
        # Whole numbers are never rounded: here one row is missing in every large sum.
        large = [(190000001, 190000000), (190000200, 190000187), (190000300, 190000292)]
        self.assertIn("leaves rows out", self.pattern(large))
        self.assertIn("leaves rows out", self.pattern([(g + Decimal("0.25"), c + Decimal("0.05")) for g, c in large]))
        # A factor also shows through a gold value that is rounded as `decimals` says, but not in values near the tolerance.
        hours = [(Decimal("150.3"), "2.50512"), (Decimal("98.7"), "1.6449"), (Decimal("201.2"), "3.353999")]
        one = MAP + "decimals = { on_hand = 1 }\n"
        self.assertIn("factor of 1/60", self.pattern(hours, one))
        self.assertEqual(self.pattern(hours), "looks like: the measure leaves rows out (compare its filter with the gold SQL)")
        self.assertNotIn("factor", self.pattern([(Decimal("0.3"), "0.06"), (Decimal("0.4"), "0.05"), (Decimal("0.2"), "0.07")], one))
        # No guess: too few rows, no common direction, or one row in five that does not fit.
        self.assertEqual(self.pattern([(5, 4), (7, 3)]), "")
        self.assertEqual(self.pattern([(5, 4), (7, 9), (9, 2)]), "")
        self.assertEqual(self.pattern([(5, 4), (7, 3), (9, 2), (9, 2), (1, 2)]), "")

    def test_rows_in_another_period(self):
        body = "[gold.a]\nmap = { m = 'stock.counted_on.month', on_hand = 'stock.on_hand' }\n"
        gold = [("2026-01", 10), ("2026-02", 20), ("2026-03", 30)]
        moved = [("2026-01-01T00:00:00.000", 12), ("2026-02-01T00:00:00.000", 23), ("2026-03-01T00:00:00.000", 25)]
        lost = [("2026-01-01T00:00:00.000", 9), ("2026-02-01T00:00:00.000", 19), ("2026-03-01T00:00:00.000", 29)]
        self.assertIn("stock.counted_on puts the rows into another period", self.tally(body, (gold, moved))[1][1])
        self.assertIn("leaves rows out", self.tally(body, (gold, lost))[1][1])

    def test_only_a_measure_that_adds_up_shows_that_rows_moved(self):
        """The averages of some periods add up to almost the same total whatever is wrong with them."""
        times = [f"2026-0{month}-01T00:00:00.000" for month in (1, 2, 3)]
        body = """[gold.a]
map = { m = "stock.counted_on.month", on_hand = "stock.on_hand", mean = "stock.mean" }
dates = { "stock.counted_on" = ["2026-01-01", "2026-03-31"] }
"""
        gold = [("2026-01", 10, 40), ("2026-02", 20, 41), ("2026-03", 30, 42)]
        def hints(sums, means, agg):
            members = [{**m, "agg": agg} if m["name"] == "stock.mean" else m for m in FACTS["members"]]
            with mock.patch.dict(FACTS, members=members):
                total, lines = self.tally(body, (gold, list(zip(times, sums, means))))
            return total, [line for line in lines if "another period" in line]
        for agg in ("avg", "min", "max", "number"):
            with self.subTest(agg=agg):
                total, lines = hints((10, 20, 30), (39, 42, 42.5), agg)               # rows of the average are wrong, none moved
                self.assertEqual((total.failed, lines, compare.key_suspects(total)), (1, [], []))
                total, lines = hints((12, 23, 25), (39, 42, 42.5), agg)               # the sum shows that rows moved
                self.assertEqual((len(lines), compare.key_suspects(total)), (1, ["stock.counted_on"]))
        for agg in compare.ADDITIVE:
            with self.subTest(agg=agg):
                self.assertEqual(len(hints((10, 20, 30), (39, 42, 42.5), agg)[1]), 1)

    def test_days_missing_from_a_list_without_measures(self):
        body = "[gold.a]\nmap = { d = 'stock.counted_on.day' }\n"
        gold = [(f"2026-01-0{day}",) for day in range(1, 5)]
        for cube, count in (([("2026-01-01T00:00:00.000",)], 3), ([], 4)):
            with self.subTest(count=count):
                total, lines = self.tally(body, (gold, cube))
                self.assertIn(f"{count} days missing from the model", " ".join(lines))
                self.assertNotIn("time zone", " ".join(lines))
                self.assertNotIn("timezone", " ".join(lines))
                self.assertFalse(total.moved)

    def test_a_missing_period_does_not_show_that_rows_moved(self):
        def hints(measure, gold, cube):
            body = (f"[gold.a]\nmap = {{ d = 'stock.counted_on.day', n = 'stock.{measure}' }}\n"
                    "dates = { 'stock.counted_on' = ['2026-01-01', '2026-01-31'] }\n")
            total, lines = self.tally(body, ([(f"2026-01-{day:02}", value) for day, value in gold.items()],
                                             [(f"2026-01-{day:02}T00:00:00.000", value) for day, value in cube.items()]))
            return total.failed, len([line for line in lines if "another period" in line]), len(compare.key_suspects(total))
        days = dict.fromkeys(range(1, 31), 10)
        lost = {day: value for day, value in days.items() if day != 5}
        for measure in ("mean", "on_hand"):                                      # one day of an average, a small day of a sum
            with self.subTest(measure=measure):
                self.assertEqual(hints(measure, {**days, 5: 1}, lost), (1, 0, 1))
                self.assertEqual(hints(measure, lost, {**days, 5: 1}), (1, 0, 1))
        few = {day: 1 if day in (5, 6, 7) else 100 for day in days}
        self.assertEqual(hints("on_hand", few, {day: n for day, n in few.items() if n > 1}), (1, 1, 1))      # three days
        moved = {**lost, 31: 10}                                                 # a day over midnight: one row on each side
        self.assertEqual(hints("on_hand", days, moved), (1, 1, 1))
        self.assertEqual(hints("mean", days, moved), (1, 0, 1))

    BODY = """[gold.a]
map = { m = "stock.counted_on.month", item_id = "stock.item_id", on_hand = "stock.on_hand" }
filter = { "orders.item_id" = "x" }
segments = ["stock.main_only"]
"""

    def step(self, total, **more):
        detail = {**total.details(), "key_members": compare.key_suspects(total),
                  "also_used": [name for _, name in compare.also_used(total.entry)], **more}
        return model_report._gold_step("a", "fail", detail)

    def test_the_other_members_of_the_query_are_named(self):
        gold = [("2026-01", "a", 1), ("2026-02", "a", 2)]
        same = [("2026-01-01T00:00:00.000", "a", 1), ("2026-02-01T00:00:00.000", "a", 3)]
        total, lines = self.tally(self.BODY, (gold, same))
        self.assertIn("also used in this query: segment stock.main_only (cubes/x.yml:1), filter orders.item_id (cubes/x.yml:1)", lines)
        self.assertEqual(self.step(total), "compare the definition of stock.on_hand with a.sql, then the other members that this "
                                           "query uses; one of the two is wrong")
        self.assertFalse([line for line in lines if line.startswith("key ")])          # every key has its partner
        # A row that only one side has: the members of the key come first.
        total, lines = self.tally(self.BODY, (gold, [same[0], ("2026-02-01T00:00:00.000", "b", 2)]))
        self.assertIn("key m <- stock.counted_on.month (cubes/x.yml:1)", lines)
        self.assertIn("key item_id <- stock.item_id (cubes/x.yml:1)", lines)
        self.assertTrue(self.step(total, joins=["stock.orders"]).startswith(
            "compare the definition of stock.counted_on, stock.item_id with a.sql, then the condition of the join stock.orders, "))

    def test_the_step_for_rows_in_another_period_begins_with_the_time_member(self):
        body = "[gold.a]\nmap = { m = 'stock.counted_on.month', on_hand = 'stock.on_hand' }\n"
        total, _ = self.tally(body, ([("2026-01", 10), ("2026-02", 20), ("2026-03", 30)],
                                     [("2026-01-01T00:00:00.000", 12), ("2026-02-01T00:00:00.000", 23), ("2026-03-01T00:00:00.000", 25)]))
        self.assertIn("the definition of stock.counted_on, stock.on_hand", self.step(total))

    def test_the_step_for_rows_of_zeros_accuses_nobody(self):
        total, _ = self.tally(MAP, ([("a", 5), ("b", 0)], [("a", 5)]))
        self.assertIn("set ignore_zero_rows = true", self.step(total, joins=["stock.orders"]))
        total, _ = self.tally(MAP, ([("a", 5), ("b", 0), ("c", 1)], [("a", 5)]))
        self.assertNotIn("ignore_zero_rows", self.step(total))

    def test_a_key_that_is_too_narrow_names_the_column_to_add(self):
        body = "[gold.a]\nmap = { item_id = 'stock.item_id', at = 'stock.counted_on', on_hand = 'stock.on_hand' }\nkey = ['item_id']\n"
        rows = [("a", dt.datetime(2026, 1, 1), 1), ("a", dt.datetime(2026, 1, 2), 1)]
        total, lines = self.tally(body, (rows, [("a", "2026-01-01T00:00:00.000", 1), ("a", "2026-01-02T00:00:00.000", 1)]))
        self.assertIn("add at to key", lines[0])
        self.assertIn("complete the key", self.step(total))
        self.assertIn("add the missing column to map", self.tally(MAP, ([("a", 1), ("a", 1)], [("a", 1)]))[1][0])

    def test_no_line_holds_a_row_value(self):
        _, lines = self.tally(MAP, ([("SECRET-KEY", 734291), ("x", 1)], [("OTHER-KEY", "918273"), ("x", "555666")]))
        text = " ".join(lines)
        for value in ("SECRET", "OTHER", "734291", "918273", "555666"):
            self.assertNotIn(value, text)


class Joins(unittest.TestCase):
    def test_the_joins_of_a_query_go_through_the_cubes_in_between(self):
        def between(cubes, *joins):
            return compare.joins_between(set(cubes), [dict(zip(("from", "to"), join.split("."))) for join in joins])
        chain = ("pay.visit", "visit.garage", "visit.driver", "garage.fines")
        self.assertEqual(between(["pay", "garage"], *chain), ["pay.visit", "visit.garage"])
        self.assertEqual(between(["driver", "garage"], *chain, "garage.driver"), ["garage.driver"])
        self.assertEqual(between(["pay", "driver", "garage"], *chain), ["pay.visit", "visit.driver", "visit.garage"])
        self.assertEqual(between(["pay"], *chain), [])
        self.assertEqual(between(["driver", "fines"], *chain), [])          # visit reaches both, but no cube of the query does
        self.assertEqual(between(["a", "b"], "a.b", "b.a"), ["a.b"])

    def test_the_join_path_of_a_view_decides_the_way(self):
        joins = [dict(zip(("from", "to"), join.split("."))) for join in
                 ("visits.clinics", "visits.vets", "clinics.vets", "clinics.visits", "visits.animals", "lines.visits")]
        def between(cubes, *asked):
            return compare.joins_between(set(cubes), joins, list(asked))
        longer = ("visits.clinics", "clinics.vets")
        self.assertEqual(between(["visits", "vets"]), ["visits.vets"])                       # no view: the shortest way
        self.assertEqual(between(["visits", "vets"], "visits.vets"), ["visits.vets"])
        self.assertEqual(between(["visits", "vets"], *longer), ["clinics.vets", "visits.clinics"])
        self.assertEqual(between(["vets"], *longer), ["clinics.vets", "visits.clinics"])     # the view starts at visits
        # Members of a cube beside those of the view: the rest of the way is the shortest one.
        self.assertEqual(between(["visits", "vets", "animals"], *longer), ["clinics.vets", "visits.animals", "visits.clinics"])
        self.assertEqual(between(["lines", "vets"], *longer), ["clinics.vets", "lines.visits", "visits.clinics"])
        # Two ways to one cube in one query: Cube takes one of them, and which one is not known here.
        self.assertEqual(between(["visits", "vets"], "visits.vets", *longer), [])

    def test_the_joins_that_the_members_of_a_view_need(self):
        def needed(joins, own=(), shortest=(), body=MAP.replace("stock.on_hand", "overview.on_hand")):
            members = [{**m, "joins": joins, "sql_joins": own} if m["name"] == "overview.on_hand" else m for m in FACTS["members"]]
            return compare.view_joins(resolved(body), mc.Members({**FACTS, "members": members}), shortest)
        file = ["cubes/overview.yml"]
        self.assertEqual(needed(["parts.stock"]), (["parts.stock"], file))
        self.assertEqual(needed(["parts.stock"], body=MAP), ([], []))
        # The file is named only for a join that is not on the shortest way and that the join_path brings.
        self.assertEqual(needed(["parts.stock"], shortest=["parts.stock"]), (["parts.stock"], []))
        self.assertEqual(needed(["stock.sites"], own=["stock.sites"]), (["stock.sites"], []))
        longer = ["links.stock", "parts.links"]
        self.assertEqual(needed(longer, shortest=["parts.stock"]), (longer, file))
        self.assertEqual(needed([*longer, "stock.sites"], own=["stock.sites"], shortest=["parts.stock"]), ([*longer, "stock.sites"], file))
        self.assertEqual(needed(["parts.stock", "stock.sites"], own=["stock.sites"], shortest=["parts.stock"])[1], [])


class NextSteps(unittest.TestCase):
    """What to do has to fit the reason: a check that could not run says nothing about a key or a relationship."""

    def step(self, name, status, **detail):
        res = Result("check-model")
        res.add(name, status, "", **detail)
        return model_report.next_step(res.checks[0])

    def test_a_check_that_could_not_run_accuses_neither_the_key_nor_the_relationship(self):
        for name in ("model:key:stock", "model:join:items.stock"):
            self.assertIn("could not run", self.step(name, "error", sqlstate="42P01"))
        self.assertIn("primary key", self.step("model:key:stock", "fail", repeated_keys=2))
        self.assertIn("relationship", self.step("model:join:items.stock", "fail", relationship="one_to_one"))
        self.assertIn("statement_timeout_ms", self.step("model:join:items.stock", "error", sqlstate="57014"))

    def test_the_reason_decides_what_to_do(self):
        self.assertEqual(self.step("stage", "error", reason="interrupted"), "run it again")
        self.assertIn("what the message names", self.step("stage", "error", message="--config x: no such file"))
        self.assertIn("folder that holds only the cubes", self.step("model:compile", "fail", cube="module is not defined"))
        self.assertIn("place that Cube names", self.step("model:compile", "fail", cube="a cube: x"))
        self.assertNotIn("where", self.step("gold:a", "error", side="gold", case=1))
        self.assertIn("check where in the mapping", self.step("gold:a", "error", side="gold", case=1, condition="where"))
        asked = self.step("gold:a", "error", side="cube", case=1, error="CubeError", http_status=400)
        self.assertTrue(asked.startswith("Cube could not answer; rerun with SXC_CUBE_DEBUG=1"), asked)     # no member is broken
        asked = self.step("gold:a", "error", side="cube", case=1, error="CubeError", broken_members=["stock.on_hand"])
        self.assertIn("look first at the members that model:members names, then rerun with SXC_CUBE_DEBUG=1", asked)

    def test_rows_that_the_model_lost_are_told_first(self):
        """The cube can have the wrong table, a dimension the wrong column, and a join the wrong condition."""
        lost = {"values_that_the_model_lost": 1, "lost_rows": {"cube": "parts", "file": "p.yml", "member": "sales.class"}}
        first = ("the model leaves rows out or gives these values another form, or a.sql or its filter in the mapping is wrong; compare the sql "
                 "or sql_table of the cube parts (p.yml){} and the dimension sales.class with a.sql")
        self.assertEqual(self.step("gold:a", "fail", failed=1, key_members=["parts.id"], **lost), first.format(""))
        self.assertEqual(self.step("gold:a", "fail", failed=1, joins=["orders.parts"], **lost), first.format(", the join orders.parts"))
        self.assertEqual(self.step("gold:a", "fail", failed=3, members=["parts.n"], **lost),
                         f"{first.format('')}; then compare the definition of parts.n with a.sql; one of the two is wrong")
        self.assertEqual(self.step("gold:a", "fail", failed=1, joins=["orders.parts"], joins_without_rows=["orders.parts"], **lost),
                         "correct the condition of the join orders.parts, which connects no rows at all")

    def test_a_value_that_the_user_never_wrote_is_no_case_to_look_at(self):
        """Without `cases` nobody but the program knows the value of case 4."""
        step = self.step("gold:a", "error", side="gold", case=4, sqlstate="22012", value_from="s.part.class")
        self.assertEqual(step, "write the values into cases, or run a.sql by itself: it fails for a value of s.part.class that the model "
                               "does not have")

    def test_a_query_of_cube_that_took_too_long_is_told_as_on_the_other_side(self):
        def cube(e, **more):
            return self.step("gold:a", "error", side="cube", **more, **compare.cube_error(mock.Mock(errors=[]), e))
        stopped = "the query was stopped after statement_timeout_ms; raise it under [model]"
        self.assertEqual(self.step("gold:a", "error", side="gold", case=1, sqlstate="57014"), stopped)
        self.assertEqual(cube(CubeError("timed out waiting for Cube"), case=1), stopped)
        self.assertEqual(cube(CubeError("timed out waiting for Cube"), parameter_values="failed"), stopped)
        self.assertIn("Cube could not answer", cube(CubeError("HTTP 400 from Cube"), case=1))
        self.assertIn("raise max_rows", cube(CubeError("result reached the limit"), case=1))
        self.assertIn("or write the values into cases", cube(CubeRowLimitError("result reached the limit"), parameter_values="failed"))

    def test_the_first_line_names_what_cube_did_and_not_its_text(self):
        res = Result("check-model")
        res.add("gold:a", "error", "", side="cube", error="CubeError", cube="timeout")
        res.add("model:compile", "fail", "", cube="a.yml Errors: x")
        gold, compiled = (model_report.block(check) for check in res.checks)
        self.assertEqual(gold[0], "ERROR gold:a  side=cube error=CubeError cube=timeout")
        self.assertEqual(compiled[:2], ["FAIL model:compile", "  a.yml Errors: x"])


class CompileContext(unittest.TestCase):
    """Cube's refusal of COMPILE_CONTEXT is an error of this check and no contradiction; everything else stays a failure."""
    CONTEXT = "COMPILE_CONTEXT can't be used unless contextToAppId is defined. Please see https://docs.cube.dev/x."

    def members(self, *errors):
        res = Result("check-model")
        members = [member(f"stock.m{i}", error=error) if error else member(f"stock.m{i}") for i, error in enumerate(errors)]
        conn = mock.Mock()
        conn.prepare_statement.return_value = ("s", [], None)
        model_facts.check_members(res, conn, {"members": members}, lambda name: True, lambda name: "a.yml:1")
        return res.checks[0]

    def test_members(self):
        check = self.members(self.CONTEXT, None, self.CONTEXT)
        self.assertEqual((check.status, check.detail["reason"], check.detail["broken"]), ("error", "needs_compile_context", 2))
        self.assertIn("no mistake of the model", model_report.next_step(check))
        self.assertIn("a package or a file beside them", model_report.next_step(self.members("ENOENT: no such file or directory")))
        for errors in ((self.CONTEXT, "stock.x cannot be resolved"), ("stock.x cannot be resolved",)):
            check = self.members(*errors)
            self.assertEqual((check.status, check.detail.get("reason")), ("fail", None))
            self.assertIn("compare the SQL of these members", model_report.next_step(check))

    def test_keys_and_joins(self):
        for error, status, words in ((self.CONTEXT, "error", "no mistake of the model"), ("x cannot be resolved", "fail", "correct first")):
            with self.subTest(status=status):
                res = Result("check-model")
                facts = {"cubes": [{**cube("stock"), "rows": {"error": error}}],
                         "joins": [{"from": "stock", "to": "orders", "relationship": "one_to_many", "error": error}]}
                model_facts.check_keys(res, None, 1, facts)
                model_facts.check_joins(res, None, 1, facts, lambda name: True)
                self.assertEqual([(check.id, check.status) for check in res.checks],
                                 [("model:key:stock", status), ("model:join:stock.orders", status)])
                for check in res.checks:
                    self.assertIn(words, model_report.next_step(check))
                    self.assertIn(f"  {error}", model_report.block(check))

    def test_a_compile_error(self):
        self.assertEqual(model_facts.needs_more(f"a.js Errors:\n{self.CONTEXT}"), {"reason": "needs_compile_context"})
        self.assertEqual(model_facts.needs_more("Cannot find module 'left-pad'"), {"reason": "needs_more_than_the_model_folder"})
        self.assertEqual(model_facts.needs_more("a.js Errors:\nCOMPILE_CONTEXTS is not defined"), {})

    def test_jinja_that_reads_it(self):
        """Cube says only "undefined value in <file>:<line>"; what stands in the Jinja tags of this line decides."""
        def reason(line, source, name="sub\\t.yml"):
            return model_facts.needs_more(f"undefined value in {name}:{line}", {"sub/t.yml": source.encode()}).get("reason")
        read = "COMPILE_CONTEXT.securityContext.tenant"
        for line, source in ((2, f"cubes:\nsql: x = '{{{{ {read} }}}}'"), (1, f"{{% set tenant = {read} %}}\n"),
                             (2, f"cubes:\n{{%- if {read} == 't1' %}}\n{{% endif %}}"), (2, f"{{% set tenant =\n  {read} %}}\n"),
                             (2, "{% if COMPILE_CONTEXT.a[\n'b'] %}\n{% endif %}")):
            with self.subTest(source=source):
                self.assertEqual(reason(line, source), "needs_compile_context")
                self.assertEqual(reason(line, source, "sub/t.yml"), "needs_compile_context")
        for line, source in ((1, "sql: '{{ nobody.x }}'"), (1, "sql: '{{ nobody.x }}' -- COMPILE_CONTEXT"), (1, "{{ COMPILE_CONTEXTS.a.b }}"),
                             (1, f"{{{{ nobody.x }}}}\n{{{{ {read} }}}}"), (2, f"{{{{ {read} }}}}\n{{{{ nobody.x }}}}"),
                             (1, f"{{# {{{{ {read} }}}} #}} {{{{ nobody.x }}}}"), (9, f"{{{{ {read} }}}}")):
            with self.subTest(source=source):
                self.assertIsNone(reason(line, source))
        self.assertIsNone(reason(1, f"{{{{ {read} }}}}", "other.yml"))


class NotProven(unittest.TestCase):
    def test_every_version_that_was_not_tried_is_named(self):
        def lines(server):
            run = mock.Mock(structure_only=True, server=server, facts={"cubes": []}, without_key=[], empty_joins={}, python_files=0)
            return [line for line in model_report.not_proven(run) if "PostgreSQL" in line]
        for server in (13, 14, 15, 16, 17):
            self.assertEqual(lines(server), [])
        for server in (12, 18, 19):
            self.assertEqual(lines(server), [
                f"this stage is tested with PostgreSQL 13, 14, 15, 16, 17. The server has version {server}"])

    def test_the_values_of_a_parameter_that_nobody_asked_for(self):
        def lines(**more):
            values = model_values.Values(**{"parameter": "c", "member": "a.b", "asked": ["secret"], "known": 1, "null": "",
                                            "sources": [model_values.Source("s.t", "(sxc_row.b)::text")], **more})
            return list(model_report._not_asked(mock.Mock(values={"f": values, "refused": values}, compared={"f": None})))
        self.assertEqual(lines(), [])
        self.assertEqual(lines(known=3), ["f (:c: 1 of 3 values of a.b)"])
        self.assertEqual(lines(missing=["secret"], lost=2, null="a.b"), ["f (:c: 1 of 2 in s.t.b that a.b does not show, NULL in a.b)"])
        self.assertEqual(lines(missing=["secret"], lost=2, more=True), ["f (:c: 1 of at least 2 in s.t.b that a.b does not show)"])
        self.assertEqual((lines(known=3, sources=[]), lines(known=3, answered=True)), ([], []))        # model:cases names the file

    def test_a_file_whose_values_nobody_knows(self):
        source = model_values.Source("s.t", "(sxc_row.b)::text")
        alone, others = (model_values.Values("c", "a.b", ["secret"], 3, "", sources, answered=True) for sources in ([], [source]))
        first, second = ("only the model could give the values of f (:c, 1 of 3 values of a.b)",
                         "the gold SQL returns rows or an error for a value that these columns do not have: g (:c, compared with s.t.b)")
        self.assertEqual(model_report.values_not_known({"f": alone}), first)
        self.assertEqual(model_report.values_not_known({"f": alone, "g": others}), f"{first}\n{second}")


class PlanOfTheGoldSql(unittest.TestCase):
    """What a statement compares with its parameter, read from the texts that EXPLAIN (VERBOSE, FORMAT JSON) gives."""

    def test_the_other_side_of_an_equals_sign(self):
        for text, found in (
                ("(p.class = $1)", {"p.class"}), ("($1 = p.class)", {"p.class"}), ("(p.class = ($1))", {"p.class"}),
                ("((p.class)::text = ($1)::text)", {"(p.class)::text"}), ("(p.class = (($1)::character varying)::text)", {"p.class"}),
                ("((p.letters = ($1)::bpchar) AND p.open)", {"p.letters"}), ("((($1)::date IS NULL) OR (p.class = $1))", {"p.class"}),
                ("((p.class = $1) OR (q.class = $1))", {"p.class", "q.class"}),
                ("(($1 IS NULL) OR (p.class = $1))", {"p.class"}), ("(($1 IS NOT NULL) AND (p.class = $1))", {"p.class"}),
                ("sum(s.qty) FILTER (WHERE (p.class = $1))", {"p.class"}), ("CASE WHEN (p.class = $1) THEN 1 ELSE 0 END", {"p.class"}),
                ("(COALESCE(p.class, ' = $1)('::text) = $1)", {"COALESCE(p.class, ' = $1)('::text)"}),
                ('(p."it\'s = $1) (" = $1)', {'p."it\'s = $1) ("'}), ("((p.a || p.b) = $1)", {"(p.a || p.b)"})):
            with self.subTest(text=text):
                self.assertEqual(model_values.compared(text), found)

    def test_any_other_use_is_not_known(self):
        for text in ("(p.class ~~ $1)", "(p.class <> $1)", "(p.n >= ($1)::integer)", "(p.class = lower($1))", "lower($1)", "($1 = $1)",
                     "(p.class = ANY (string_to_array($1, ','::text)))", "(p.class = ANY (ARRAY[$1, 'x'::text]))", "($1 = ANY (p.tags))", "($1 = ALL (p.tags))",
                     "(p.class = ($1 || 'x'::text))", "(p.class OPERATOR(public.=) $1)", "COALESCE($1, p.class)", "(NOT ($1)::boolean)",
                     "((p.class = $1) OR (p.name ~~ $1))"):
            with self.subTest(text=text):
                self.assertIsNone(model_values.compared(text))

    def test_the_form_of_a_day_and_of_a_moment(self):
        """PostgreSQL reads 2026-03-02 AM, 2026-03-02 Mon and 2026-03-02 (AM) as the same day, and 14:30:60 as 14:31."""
        days = ("2026-03-02", "20260302", "2026-3-2", "2026/03/02", "02.03.2026", "3/2/2026")
        midnight, clock = ("T00:00:00.000", " 00:00", " 00:00:00"), ("T14:30:00.123", " 14:30", " 9:05:01.123456", " 23:59:59.1000000")
        # The server writes a zone behind the clock, once with seconds: 1900-01-01 00:00:00+08:27:52. Which one it is, the form does not tell.
        zones, bad = ("+09", "Z", "+09:00", "-0530", "+08:27:52"), (" AM", " Mon", " (AM)", "+09", "Z", " 14:30 PM", " 14:30:60", " 24:00", " 14:30:00.1234567", " 14", "-1", "*")
        midnight, clock = ((*texts, *(texts[-1] + zone for zone in zones)) for texts in (midnight, clock[:-1]))
        for kind, more, wrong in (("date", midnight, (*clock, *bad)), ("timestamp", (*midnight, *clock), bad), ("timestamptz", (*midnight, *clock), bad)):
            form = model_values._KINDS[kind].form
            for text in (day + end for day in days for end in ("", *more)):
                self.assertIsNotNone(re.fullmatch(form, text), (kind, text))
            for text in (*("2026-03-02" + end for end in wrong), "2026-03", "infinity", "today", "2026-03/02", " 2026-03-02", "2026-03-02\n", "March 2, 2026"):
                self.assertIsNone(re.fullmatch(form, text), (kind, text))
        form = model_values._KINDS["time"].form
        for text, known in (("09:30", True), ("9:30:05.5", True), ("24:00", True), ("24:00:00", True), ("09:30:60", False), ("09:30 PM", False),
                            ("2026-03-02 09:30", False), ("09:30+09", False), ("0930", False), ("09:30:00.1234567", False)):
            self.assertEqual(bool(re.fullmatch(form, text)), known, text)

    def test_a_cast_that_can_give_two_values_the_same_form(self):
        """CAST(:part AS varchar(6)) finds P-1001 for P-1001-B too. No row has that value, so nobody would ask for it."""
        for cast in ("character varying(6)", "character(4)", "numeric(10,2)", "integer", "date", "timestamp without time zone",
                     "timestamp(0) without time zone", "name", '"char"', 'shop."odd (type"', "text[]"):
            for shown in (f"($1)::{cast}", f"((($1)::text)::{cast})::text"):
                with self.subTest(shown=shown):
                    self.assertIsNone(model_values.compared(f"(p.class = {shown})"))
        # It depends on the type of the parameter: date_part('year', day) = CAST(:year AS integer) keeps every year, but 2^53 + 1 is
        # no other double precision than 2^53, and 1.50 is no other number than 1.5.
        words = {"text", "character varying"}
        for kind, kept in (("text", {"bpchar"}), ("int4", {"numeric", "double precision"}), ("int8", {"numeric"}), ("numeric", {"numeric"}),
                           ("float8", set()), ("date", set())):
            casts = model_values._KINDS[kind].casts
            found = {cast for cast in (*words, "bpchar", "numeric", "double precision", "real", "bigint", "timestamp with time zone")
                     if model_values.compared(f"(p.n = ($1)::{cast})", casts)}
            self.assertEqual(found, words | kept, kind)
            plan = self.scan(Filter="(p.n = ($1)::numeric)")
            self.assertEqual(len(model_values.plan_sources(plan, casts)), int("numeric" in kept), kind)

    def scan(self, alias="p", **more):
        return {"Node Type": "Seq Scan", "Schema": "s", "Relation Name": "part", "Alias": alias, "Filter": f"({alias}.class = $1)", **more}

    def node(self, kind, *plans, **more):
        return {"Node Type": kind, "Alias": "x", "Plans": [{"Parent Relationship": "Outer", **plan} for plan in plans], **more}

    def test_the_table_of_each_expression(self):
        found = {(("s", "part"), "sxc_row.class")}
        self.assertEqual(model_values.plan_sources(self.scan()), found)
        self.assertEqual(model_values.plan_sources(self.scan('a "b".c', Filter='("a ""b"".c".class = $1)')), found)
        self.assertEqual(model_values.plan_sources(self.node("Limit", self.scan("part_1"), self.scan("part_2", Output=["part_2.n"]))), found)
        self.assertEqual(model_values.plan_sources(self.scan("$1", Schema="$1", Filter='("$1".class = $1)')), {(("$1", "part"), "sxc_row.class")})
        self.assertEqual(model_values.plan_sources(self.scan(Filter="(p.class > 'a'::text)")), set())
        for text in ("((p.a || q.b) = $1)", "('all'::text = $1)", "(x.class = $1)", "((SubPlan 1) = $1)"):
            with self.subTest(text=text):
                self.assertEqual(model_values.plan_sources(self.node("Hash Join", self.scan(), self.scan("q"), **{"Join Filter": text})), set())

    def test_a_parameter_that_leaves_under_another_name(self):
        """SELECT :class AS class is harmless in the result, but a subquery can compare this column with anything."""
        found, own = {(("s", "part"), "sxc_row.class")}, self.scan(Output=["p.id", "($1)::text"])
        for plan in (own, self.node("Sort", own), self.node("Subquery Scan", own, Alias="sxc_gold"), self.scan(**{"Group Key": ["$1"]})):
            self.assertEqual(model_values.plan_sources(plan), found)
        for plan in (self.node("Subquery Scan", own), self.node("Limit", {**own, "Parent Relationship": "InitPlan"}),
                     self.node("Subquery Scan", self.node("Sort", own)), self.scan(Filter="($1)::boolean"),
                     self.scan(**{"Grouping Sets": [{"Group Keys": [["p.class"], ["$1"]]}]}),
                     *(self.node("Nested Loop", self.scan(), {"Node Type": kind, "Alias": "v"}) for kind in ("Values Scan", "Foreign Scan"))):
            with self.subTest(plan=plan):
                self.assertEqual(model_values.plan_sources(plan), set())

    def joined(self, kind, outer, inner, text):
        return self.node("Hash Join", outer, {**inner, "Parent Relationship": "Inner"}, **{"Join Type": kind, "Filter": text})

    def test_above_a_union_a_column_has_the_name_of_the_first_part(self):
        """SELECT count(*) FILTER (WHERE class = :class) FROM a view over two tables: the plan names one of them."""
        count, both = "count(*) FILTER (WHERE ({}.class = $1))", {(("s", "part"), "sxc_row.class"), (("s", "tool"), "sxc_row.class")}
        a, b = self.scan("a", Filter="", Output=["a.class"]), self.scan("b", Filter="", Output=["b.class"], **{"Relation Name": "tool"})
        self.assertEqual(model_values.plan_sources(self.node("Aggregate", a, Output=[count.format("a")])), {(("s", "part"), "sxc_row.class")})
        for kind in ("Append", "Merge Append", "SetOp", "Recursive Union", "A Node Of The Future"):
            with self.subTest(kind=kind):
                self.assertEqual(model_values.plan_sources(self.node("Aggregate", self.node(kind, a, b), Output=[count.format("a")])), set())
        # Each part counts for itself. The node above only repeats what the first part has computed.
        parts = [self.node("Aggregate", scan, Output=[count.format(scan["Alias"])]) for scan in (a, b)]
        self.assertEqual(model_values.plan_sources(self.node("Limit", self.node("Append", *parts), Output=[f"({count.format('a')})"])), both)
        summed = self.node("Aggregate", self.node("Append", *parts), Output=[f"sum(({count.format('a')}))"])
        self.assertEqual(model_values.plan_sources(summed), both)

    def test_the_parameter_as_a_part_of_a_union(self):
        """WHERE class IN (SELECT old_class ... WHERE new_class = :class UNION ALL SELECT :class)."""
        names = self.scan("n", Filter="(n.new_class = $1)", Output=["n.old_class"], **{"Relation Name": "names"})
        own, part = {"Node Type": "Result", "Output": ["$1"]}, self.scan(Filter="", Output=["p.id", "p.class"])
        seen, hidden = (("s", "part"), "sxc_row.class"), (("s", "names"), "sxc_row.new_class")

        def plan(shown, *parts, **more):
            union = {**self.node("Append", *parts), "Parent Relationship": "Inner"}
            return self.node("Aggregate", self.node("Hash Join", part, union, **{"Join Type": "Semi", "Hash Cond": f"(p.class = {shown})"}), **more)
        self.assertEqual(model_values.plan_sources(plan("n.old_class", names, own)), set())
        self.assertEqual(model_values.plan_sources(plan("n.old_class", names, self.node("Append", names, own))), set())
        self.assertEqual(model_values.plan_sources(plan("($1)", own, names)), {seen, hidden})
        # A label that every part has, and one at the end of the statement.
        labelled = [{**names, "Output": ["$1", "n.old_class"]}, {**own, "Output": ["$1", "'x'::text"]}]
        grouped = {"Group Key": ["($1)"], "Output": ["($1)", "count(*)"]}
        self.assertEqual(model_values.plan_sources(self.node("Aggregate", self.node("Append", *labelled), **grouped)), {hidden})
        self.assertEqual(model_values.plan_sources(self.node("Limit", self.node("Append", names, own))), {hidden})
        self.assertEqual(model_values.plan_sources(self.node("Aggregate", self.node("Append", own, names), **grouped)), set())

    def test_a_value_that_is_missing_behind_an_outer_join(self):
        """The row of NULLs gives another value than the expression has when all of it is NULL."""
        named, computed = "(COALESCE(p.class, 'none'::text) = $1)", "(COALESCE((CASE WHEN p.open THEN 'a'::text ELSE 'b'::text END), 'none'::text) = $1)"
        case, plain = computed[11:computed.index("), 'none'")], ["p.id", 'p."a.b"']
        other = {"Node Type": "Seq Scan", "Schema": "s", "Relation Name": "sale", "Alias": "q", "Output": ["q.id"]}
        for kind, outer, inner, text, known in (
                ("Left", other, plain, named, True), ("Left", other, [case], computed, False), ("Left", [case], other, computed, True),
                ("Right", [case], other, computed, False), ("Right", other, [case], computed, True), ("Inner", other, [case], computed, True),
                ("Full", [case], other, computed, False), ("Full", other, plain, named, True), ("Of The Future", [case], other, computed, False),
                # A constant of the other side, and the same table on a second way: LATERAL (SELECT p.class WHERE p.open).
                ("Left", plain, {**other, "Output": ["'yes'::text"]}, "(COALESCE(('yes'::text), p.class) = $1)", False),
                ("Inner", plain, {**other, "Output": ["'yes'::text"]}, "(COALESCE(('yes'::text), p.class) = $1)", True),
                ("Left", plain, {"Node Type": "Result", "Output": ["p.class"]}, "(COALESCE((p.class), p.name) = $1)", False)):
            sides = [self.scan(Filter="", Output=side) if isinstance(side, list) else side for side in (outer, inner)]
            with self.subTest(kind=kind, text=text):
                self.assertEqual(len(model_values.plan_sources(self.joined(kind, *sides, text))), int(known))
                below = self.node("Sort", self.joined(kind, sides[0], self.node("Hash", sides[1], Output=sides[1]["Output"]), ""), Filter=text)
                self.assertEqual(len(model_values.plan_sources(below)), int(known))

    def test_a_subquery_that_another_node_runs_as_well(self):
        """PostgreSQL prints it below the first of these nodes only, and with the names of that one."""
        inside = {**self.node("Aggregate", self.scan("m", Filter="(p.class = $1)")), "Parent Relationship": "SubPlan", "Subplan Name": "SubPlan 1"}
        first = self.node("Seq Scan", inside, Alias="p", Schema="s", Output=["p.id"], Filter="((SubPlan 1) > 0)", **{"Relation Name": "part"})
        second = self.scan("q", Filter="((SubPlan 1) > 0)", Output=["q.id"])
        found = {(("s", "part"), "sxc_row.class")}
        self.assertEqual(model_values.plan_sources(first), found)
        self.assertEqual(model_values.plan_sources(self.node("Append", first, {**second, "Filter": "((SubPlan 10) > 0)"})), found)
        self.assertEqual(model_values.plan_sources(self.node("Append", first, second)), set())
        # One that compares a column of its own table reads that table for every one of them.
        own = {**inside, "Plans": [self.scan("m", Filter="(m.class = $1)")]}
        self.assertEqual(model_values.plan_sources(self.node("Append", {**first, "Plans": [own]}, second)), found)

    def test_a_comparison_that_is_computed_again_above_a_union(self):
        """sum((class = :class)::int) over a view of two tables, one of which hands class = :class on as a column."""
        text, found = "(a.class = $1)", {(("s", "part"), "sxc_row.class")}
        for first, known in ((["a.class", text], False), ([text], True)):
            parts = [self.scan("a", Filter="", Output=first), self.scan("b", Filter="", Output=["b.class", "false"][-len(first):])]
            for above in (f"sum((({text}))::integer)", f"bool_or(({text}))"):
                with self.subTest(first=first, above=above):
                    self.assertEqual(model_values.plan_sources(self.node("Aggregate", self.node("Append", *parts), Output=[above])), found if known else set())
        self.assertEqual(model_values.plan_sources(self.node("Aggregate", self.scan("a", Filter="", Output=["a.class", text]), Output=[f"bool_or(({text}))"])), found)

    def test_a_condition_beside_a_subquery_that_names_another_column(self):
        """SELECT (SELECT ... WHERE m.id = p.id) FROM part AS p WHERE p.class = :class"""
        inside = {"Node Type": "Seq Scan", "Schema": "s", "Relation Name": "more", "Alias": "m", "Output": ["m.id", "p.name"], "Parent Relationship": "SubPlan"}
        self.assertEqual(model_values.plan_sources(self.node("Seq Scan", inside, Alias="p", Schema="s", Filter="(p.class = $1)", **{"Relation Name": "part"})),
                         {(("s", "part"), "sxc_row.class")})

    def test_a_value_that_nobody_has(self):
        def nobody(kind, taken=(), labels=()):
            return model_values.nobody(kind, list(labels), set(taken))
        self.assertEqual((nobody("text"), nobody("bpchar", ["sxc-nobody-10"])), (["sxc-nobody-10"], ["sxc-nobody-11"]))
        self.assertEqual((nobody("numeric"), nobody("int4"), nobody("float8")), (["-20010"],) * 3)
        self.assertEqual((nobody("date"), nobody("timestamptz"), nobody("time")), (["1000-01-10"], ["1000-01-10"], ["23:59:58.765410"]))
        self.assertEqual((nobody("inet"), nobody("uuid")[0][-2:]), (["203.0.113.10"], "10"))
        self.assertEqual((nobody("bool"), nobody("bool", ["true"]), nobody("bool", ["true", "false"])), (["true"], ["false"], []))
        self.assertEqual((nobody("enum", ["ok"], ["ok", "bad"]), nobody("enum", ["ok"], ["ok"])), (["bad"], []))
        self.assertIsNone(nobody("text", [f"sxc-nobody-{n}" for n in range(10, 99)]))
        # Every type that is known has a value for nobody. These would round or cut it, or take two values for one.
        self.assertEqual([kind for kind, known in model_values._KINDS.items() if "{}" not in known.nobody], ["bool", "enum"])
        self.assertEqual({"", "money", "interval", "timetz", "name", "char", "json", "_text", "regclass"} & set(model_values._KINDS), set())

    def test_grouping_sets_empty_one_column_after_the_other(self):
        for text, output, known in (("(COALESCE(p.class, 'all'::text) = $1)", ["p.class"], True), ("(COALESCE(p.class, p.name) = $1)", ["p.class", "p.name"], False),
                                    ("(COALESCE((upper(p.class)), 'all'::text) = $1)", ["upper(p.class)"], False)):
            with self.subTest(text=text):
                plan = self.node("Aggregate", self.scan(Filter="", Output=output), **{"Grouping Sets": [{"Group Keys": [output, []]}], "Filter": text})
                self.assertEqual(len(model_values.plan_sources(plan)), int(known))

    def test_tables_whose_columns_have_other_names(self):
        for text, names in (("FROM shop.part AS p (id, class)", ["part"]), ('from "a (b" p(id)', ["a (b"]), ("FROM a, ONLY b AS c (x)", ["b"]),
                            ("FROM (part p (id) JOIN tool USING (id))", ["part"]), ('LEFT JOIN "x"p("Y" , z) ON true', ["x"]), ("FROM Part * AS p (id)", ["part"]),
                            ("FROM ONLY (shop.part) AS p (id)", ["part"]), ("FROM only( part )p(id)", ["part"]), ("FROM db.shop . part p (id)", ["part"]),
                            ("FROM part /* all */ AS p (id)", ["part"]), ("FROM part -- all\n p (id, class)", ["part"]), ("FROM part AS p /* new */ (id)", ["part"]),
                            ("FROM only (SELECT 1) AS p (id)", []), ("FROM (SELECT id FROM part) AS p (id)", []),
                            ("FROM part WHERE (open)", []), ("JOIN part USING (id)", []), ("JOIN part ON (open)", []), ("FROM part AS p WHERE p.a IN (b, c)", []),
                            ("FROM unnest(a, b) AS part (x)", []), ("WITH part (a, b) AS (SELECT 1, 2)", []), ("FROM part AS p, f(a, b)", [])):
            with self.subTest(text=text):
                self.assertEqual(model_values.renamed(text), set(names))

    def test_the_columns_are_named_and_no_constant(self):
        source = model_values.Source("s.part", """COALESCE(sxc_row.a, sxc_row."B c", 'sxc_row.secret'::text)""")
        self.assertEqual(source.places(), ["s.part.a", 's.part."B c"'])


class MissingRights(unittest.TestCase):
    step = NextSteps.step

    def test_a_right_that_the_role_lacks_comes_before_the_sql(self):
        def members(*codes):
            return self.step("model:members", "fail", problems=[{"member": "a.b", "error": "x", "sqlstate": code} for code in codes])
        usual = "compare the SQL of these members with the tables of the database"
        self.assertIn("GRANT USAGE ON SCHEMA", members("42501", "42501"))
        self.assertNotIn(usual, members("42501", "42501"))
        self.assertIn("GRANT USAGE ON SCHEMA", members("42703", "42501"))
        self.assertTrue(members("42703", "42501").endswith(f"for the others, {usual}"))
        self.assertEqual(members("42703", "42P01"), usual)
        # What is wrong besides the right keeps its own advice: a time dimension that fails only by month needs brackets.
        by_month = self.step("model:members", "fail", problems=[{"member": "a.b", "error": "x", "sqlstate": "42501"},
                                                                {"member": "a.day", "error": "x", "sqlstate": "22007", "only_by_month": True}])
        self.assertIn("for the others, put the SQL of a.day into brackets", by_month)
        self.assertNotIn(usual, by_month)
        for side in ("gold", "cube"):
            self.assertIn("GRANT USAGE ON SCHEMA", self.step("gold:a", "error", side=side, case=1, sqlstate="42501"))
        self.assertIn("run a.sql by itself", self.step("gold:a", "error", side="gold", case=1, sqlstate="42703"))
        # PostgreSQL prepares a statement without the right to read, so model:members can pass before a key or a join fails.
        for name in ("model:key:stock", "model:join:items.stock"):
            grant = self.step(name, "error", sqlstate="42501")
            self.assertIn("GRANT USAGE ON SCHEMA and SELECT ON TABLE to it, or EXECUTE ON FUNCTION when they name a function", grant)
            self.assertTrue(grant.endswith("then rerun"), grant)
            self.assertIn("correct first what model:members", self.step(name, "error", sqlstate="42703"))

    def test_a_time_dimension_that_fails_only_by_month_is_told_so(self):
        def refuse(sql, _):
            if "bad" in sql:
                raise ValueError("secret")
            return "s", [], None
        usual = "compare the SQL of these members with the tables of the database"
        month = member("stock.shift", type_="time", sql="bad", plain_sql="good")
        both = member("stock.day", type_="time", sql="bad", plain_sql="bad")
        other = member("stock.item", sql="bad")
        for members, marked, start, end in (([month], 1, "put the SQL of stock.shift into brackets", "another type than time"),
                                            ([month, other], 1, "put the SQL of stock.shift into brackets", f"for the others, {usual}"),
                                            ([both, other], 0, usual, usual)):
            res = Result("check-model")
            model_facts.check_members(res, mock.Mock(prepare_statement=refuse), {"members": members}, lambda name: True, lambda name: "a.yml:1")
            lines = "\n".join(model_report.block(res.checks[0]))
            self.assertEqual((res.checks[0].status, lines.count("only when it is asked by month")), ("fail", marked))
            step = model_report.next_step(res.checks[0])
            self.assertTrue(step.startswith(start) and step.endswith(end), step)
            self.assertEqual("to_timestamp({CUBE}.epoch)" in step, bool(marked))
            self.assertNotIn("secret", lines)

    def test_nothing_compared_has_three_causes(self):
        def coverage(body):
            run = object.__new__(stage_check_model.Run)
            run.cfg, run.compared, run.res = load(body), {}, Result("check-model")
            run._check_coverage()
            return run.res.checks[0].status, model_report.next_step(run.res.checks[0])
        skip = "[gold.b]\nskip = 'why'\n"
        for body, words in (("", "map a gold file in cube-check.toml (check-model --init"), (skip, "remove its skip line"),
                            (MAP, "what the gold files above name"), (MAP + skip, "what the gold files above name")):
            with self.subTest(body=body):
                status, step = coverage(body)
                self.assertEqual(status, "not_run")
                self.assertIn(words, step)


class ForgottenParameter(unittest.TestCase):
    """A parameter that filter and dates do not give to Cube: only a difference makes it worth a word."""

    def check(self, body, sql, cube_value):
        entry = resolved(MAP + body)
        run = object.__new__(stage_check_model.Run)
        run.cfg, run.members, run.conn, run.client, run.res = load(MAP), mc.Members(FACTS), None, None, Result("check-model")
        run.facts, run.empty_joins, run.compared, run.values, run._place = {"joins": []}, {}, {}, {}, lambda member: "a.yml:1"
        statement = mock.Mock(own_parameters=gold_sql(sql, entry).own_parameters, parameters=[])
        statement.rows.side_effect = lambda *_: compare.GoldRows([{"item_id": "a", "on_hand": 1}])
        with mock.patch.object(compare, "ask_cube", return_value=[{"stock.item_id": "a", "stock.on_hand": cube_value}]):
            run._compare_file(entry, statement)
        return run.res.checks[0].status, model_report.block(run.res.checks[0])

    def test_a_difference_names_it_first(self):
        usual = "compare the definition of stock.on_hand with a.sql"
        for body, sql, missing in (
                ("cases = [{ year = 2026 }]\n", "SELECT :year", ":year"),
                ("cases = [{ least = 1 }]\nwhere = 'on_hand > :least'\n", "SELECT :least", ":least"),
                ("cases = [{ item = 'a', year = 1 }]\nfilter = { 'stock.item_id' = ':item' }\n", "SELECT :item, :year", ":year"),
                ("cases = [{ a = 1, b = 2 }]\n", "SELECT :a, :b", ":a, :b")):
            with self.subTest(body=body):
                status, lines = self.check(body, sql, 5)
                self.assertEqual((status, lines[1]), ("fail", "  used by the gold SQL only, in no filter and no dates entry of the "
                                                              f"mapping: {missing}"))
                self.assertTrue(lines[-1].startswith(f"next: gold:a: Cube was asked without {missing}; "), lines[-1])
                self.assertIn(f"otherwise {usual}", lines[-1])

    def test_nothing_is_said_where_cube_gets_it_or_nothing_differs(self):
        for body, sql in (("", "SELECT 1"), ("cases = [{ least = 1 }]\nwhere = 'on_hand > :least'\n", "SELECT 1"),
                          ("cases = [{ item = 'a' }]\nfilter = { 'stock.item_id' = ['x', ':item'] }\n", "SELECT :item"),
                          ("cases = [{ year = 2026 }]\ndates = { 'stock.counted_on' = [':year-01-01', ':year-12-31'] }\n",
                           "SELECT :year")):
            with self.subTest(body=body):
                status, lines = self.check(body, sql, 5)
                self.assertEqual(status, "fail")
                self.assertTrue(lines[-1].startswith("next: gold:a: compare the definition of stock.on_hand with a.sql"), lines)
                self.assertNotIn("used by the gold SQL only", "".join(lines))
        status, lines = self.check("cases = [{ year = 2026 }]\n", "SELECT :year", 1)
        self.assertEqual(status, "pass")
        self.assertNotIn(":year", "".join(lines))


class Draft(unittest.TestCase):
    """The lines of one gold file in the draft of --init."""

    def entry(self, sql, *columns):
        conn = mock.Mock()
        conn.prepare_statement.return_value = ("s", [{"name": column} for column in columns], None)
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "a.sql"
            path.write_text(sql, encoding="utf-8")
            return model_draft._entry("a", path, conn, model_draft._Matcher(mc.Members(FACTS), lambda member: True))

    def test_a_parameter_that_fits_no_dimension_needs_cases_and_a_place_in_the_query(self):
        for sql, needs, days in (
                ("SELECT :year", "cases for :year, and a filter or dates entry that gives :year to Cube", [":year-01-01", ":year-12-31"]),
                ("SELECT :from_date, :to_date", "cases for :from_date, :to_date, and a filter or dates entry that gives :from_date, "
                                                ":to_date to Cube", [":from_date", ":to_date"]),
                ("SELECT :counted_on, :secret", "cases for :counted_on, :secret, and a filter or dates entry that gives :counted_on, "
                                                ":secret to Cube", [":counted_on", ":secret"])):
            with self.subTest(sql=sql):
                lines, ready = self.entry(sql, "count")
                self.assertFalse(ready)
                self.assertEqual(load("\n".join(lines)).files["a"].skip, f"needs {needs}; fill them in below and remove this line")
                # The proposal is TOML as soon as the comment signs go, and its made-up member is refused until it is replaced.
                body = "\n".join([lines[0], *(line[2:] for line in lines[2:])])
                self.assertEqual(load(body).files["a"].dates, {"cube.time_dimension": tuple(days)})
                with self.assertRaisesRegex(StageError, "cube.time_dimension"):
                    resolved(body)

    def test_several_members_of_one_name_are_not_told_as_none(self):
        none, several = "no member found, please map by hand", "several members have the same name; choose one for each column"
        for columns, reason in ((["secret", "x"], none), (["on_hand"], several), (["item_id", "on_hand"], several), (["on_hand", "x"], several)):
            with self.subTest(columns=columns):
                lines, ready = self.entry("SELECT 1", *columns)
                self.assertEqual((ready, load("\n".join(lines)).files["a"].skip), (False, reason))
        self.assertIn('# column "on_hand": several members have this name: stock.on_hand, overview.on_hand', lines)
        # A certain match decides for its cube, and the file gets its entry as before.
        self.assertEqual(self.entry("SELECT 1", "item_id", "count"),
                         (["[gold.a]", 'map = { item_id = "orders.item_id", count = "orders.count" }'], True))

    def test_what_has_a_source_stays_as_it_was(self):
        self.assertEqual(self.entry("SELECT 1", "count", "secret"),
                         (["[gold.a]", 'map = { count = "orders.count" }', '# column "secret": no member with this name'], True))
        self.assertEqual(self.entry("SELECT :item_id", "count"),
                         (["[gold.a]", 'map = { count = "orders.count" }', 'filter = { "orders.item_id" = ":item_id" }'], True))
        lines, ready = self.entry("SELECT :item_id, :year", "count")
        self.assertFalse(ready)
        self.assertIn("a filter or dates entry that gives :year to Cube", lines[1])


class ChangedData(unittest.TestCase):
    """A difference counts only when the gold SQL gives the same answer once more."""

    def compare(self, second_answer):
        entry = resolved(MAP)
        run = object.__new__(stage_check_model.Run)
        run.cfg, run.members, run.conn, run.client, run.values = load(MAP), mc.Members(FACTS), None, None, {}
        sql = mock.Mock(own_parameters=[], parameters=[])
        sql.rows.side_effect = [compare.GoldRows([{"item_id": "a", "on_hand": 1}, {"item_id": "b", "on_hand": 2}]),
                                compare.GoldRows(second_answer)]
        with mock.patch.object(compare, "ask_cube", return_value=[{"stock.item_id": "a", "stock.on_hand": 1}]):
            return run._compare_cases(entry, sql, compare.Tally(entry))

    def test_the_gold_query_is_asked_again_after_a_difference(self):
        self.assertIsNone(self.compare([{"item_id": "b", "on_hand": Decimal("2.0")}, {"item_id": "a", "on_hand": 1}]))
        self.assertEqual(self.compare([{"item_id": "a", "on_hand": 1}]), {"reason": "data_changed"})


class ModelFolder(unittest.TestCase):
    YAML = b"""cubes:
  # name: stock
  - sql_table: s
    name: stock
    dimensions:
      - {name: on_hand, sql: x, type: string}
    measures:
      - name: first
        type: count
      - title: On hand
        name: "on_hand"
  - name: orders
    measures:
      - name: later
"""
    JS = b"""cube('stock', {
  measures: { first: { type: `count` },
    on_hand: { sql: `qty`, type: `sum` } },
});
cube('orders', { measures: { later: { type: `count` } } });
"""

    def test_the_line_of_a_definition(self):
        files = {"a.yml": self.YAML, "a.js": self.JS}
        self.assertEqual(model_facts.place(files, "a.yml", "stock.on_hand", "measure"), "a.yml:11")
        self.assertEqual(model_facts.place(files, "a.yml", "stock.on_hand", "dimension"), "a.yml:6")
        self.assertEqual(model_facts.place(files, "a.yml", "stock.later", "measure"), "a.yml")
        self.assertEqual(model_facts.place(files, "a.js", "stock.on_hand", "measure"), "a.js:3")
        self.assertEqual(model_facts.place(files, "a.js", "stock.later", "measure"), "a.js")

    def test_a_compile_error_names_no_local_path(self):
        run = pathlib.Path("base").resolve() / "run-1"
        error = (f"Compile errors:\nA Errors:\nCannot find module 'left-pad'\nRequire stack:\n- {run.parent / 'cube' / 'a.js'}\n"
                 f"- {run.parent / 'cube' / 'package.json'}\nB Errors:\nENOENT: no such file or directory, open "
                 f"'{run / 'model' / 'x.json'}'\n    at Object.open ({run.parent / 'cube' / 'a.js'}:1:2)\n    at b")
        text = model_facts._short(error, run)
        self.assertNotIn(str(run.parent), text)
        self.assertNotIn("Require stack", text)
        for part in ("Cannot find module 'left-pad'", "B Errors:", "ENOENT"):
            self.assertIn(part, text)

    def test_what_is_copied_and_what_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder).resolve()
            model, out = root / "model", root / "model" / ".sxc"
            out.mkdir(parents=True)
            (out / "old.yml").write_text("x", encoding="utf-8")
            (model / "a.yml").write_text("cubes: []\n", encoding="utf-8")
            (model / "notes.txt").write_text("x", encoding="utf-8")
            (model / "globals.py").write_text("from cube import TemplateContext\ntemplate = TemplateContext()\n", encoding="utf-8")
            files = model_facts.model_files(model, out)
            self.assertEqual(sorted(files), ["a.yml", "globals.py", "notes.txt"])
            self.assertEqual(model_facts.copy_model(files, root / "run"), 1)
            self.assertEqual([p.name for p in (root / "run" / "model").iterdir()], ["a.yml"])
            files["globals.py"] += b"\n@" + b"template.function('table')\ndef table(): return 'x'\n"
            with self.assertRaisesRegex(StageError, "globals.py.*cannot run Python"):
                model_facts.copy_model(files, root / "run2")
            with self.assertRaisesRegex(StageError, "no .yml, .yaml or .js"):
                model_facts.copy_model({"notes.txt": b""}, root / "run3")
            with self.assertRaisesRegex(StageError, "is no folder"):
                model_facts.model_files(root / "none", out)


class OutputFolder(unittest.TestCase):
    """The stage replaces and removes only what it made itself. No server is needed: the runs end at the connection."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.stage = self.root / ".sxc" / "check-model"
        self.write("model/a.yml", "cubes: []\n")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def files(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def run_stage(self, *args, out=".sxc", model="model"):
        text = io.StringIO()
        named = [] if model is None else ["--model", str(self.root / model)]
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text), mock.patch.dict(os.environ):
            os.environ.pop("SXC_PG_DSN", None)
            code = sxc.main(["check-model", *named, "--out", str(self.root / out), *args])
        return code, text.getvalue()

    def refused(self, *parts, **where):
        before = self.files()
        code, text = self.run_stage(**where)
        self.assertEqual(code, 2, text)
        self.assertEqual(self.files(), before)
        for part in parts:
            self.assertIn(part, text)
        self.assertNotIn(str(self.root), text)

    def test_a_folder_that_the_stage_did_not_make_stays_as_it_is(self):
        for name in ("summary.md", "server.log", "run/notes.txt", "result.json"):
            with self.subTest(name=name):
                path = self.write(f"check-model/{name}", "mine\n")
                self.refused("check-model", "was not made by this stage", out=".")
                shutil.rmtree(self.root / "check-model")
                self.assertFalse(path.exists())
        self.write("check-model", "a file\n")
        self.refused("is a file", out=".")
        self.write("out.txt", "a file\n")
        self.refused("is a file", out="out.txt")

    def test_an_output_folder_that_holds_the_model_the_gold_or_the_mapping_is_refused(self):
        for folder in ("check-model/run", "check-model", "check-model/deep/er"):
            with self.subTest(folder=folder):
                self.write(f"{folder}/b.yml", "cubes: []\n")
                # also when the stage made the folder in an earlier run
                self.write("check-model/.sxc-check-model", "run-0123456789ab\n")
                self.refused("holds the model", out=".", model=folder)
                shutil.rmtree(self.root / "check-model")
        self.refused("is the folder of the model itself", out="model")
        self.write(".sxc/check-model/.sxc-check-model", "run-0123456789ab\n")
        self.write(".sxc/check-model/run-0123456789ab/a.sql", "SELECT 1\n")
        self.write("cube-check.toml", "version = 1\n[model]\npath = 'model'\ngold = '.sxc/check-model/run-0123456789ab'\n")
        before = self.files()
        code, text = self.run_stage("--config", str(self.root / "cube-check.toml"), model=None)
        self.assertEqual((code, self.files()), (2, before), text)
        self.assertIn("holds the gold SQL", text)
        config = self.write(".sxc/check-model/summary.md", "version = 1\n")
        code, text = self.run_stage("--config", str(config))
        self.assertEqual((code, config.read_text(encoding="utf-8")), (2, "version = 1\n"), text)
        self.assertIn("holds the mapping", text)

    def test_its_own_folder_is_used_again_and_only_its_own_files_go(self):
        self.stage.mkdir(parents=True)                                  # an empty folder belongs to nobody
        self.assertEqual(self.run_stage()[0], 3)
        self.assertEqual(sorted(p.name for p in self.stage.iterdir()), [".sxc-check-model", "result.json", "summary.md"])
        # A run that was killed leaves its copy, and a user can put a file beside it.
        copy = (self.stage / ".sxc-check-model").read_text(encoding="utf-8").split()[0]
        self.write(f".sxc/check-model/{copy}/model/a.yml", "cubes: []\n")
        self.write(".sxc/check-model/server.log", "old\n")
        (self.stage / "result.json").unlink()
        mine = [self.write(f".sxc/check-model/{name}", "mine\n") for name in ("notes.txt", "run/notes.txt", "run-of-may/a.txt")]
        self.assertEqual(self.run_stage()[0], 3)
        self.assertEqual({p.read_text(encoding="utf-8") for p in mine}, {"mine\n"})
        self.assertFalse((self.stage / copy).exists())
        self.assertFalse((self.stage / "server.log").exists())
        self.assertIn("SXC_PG_DSN", (self.stage / "summary.md").read_text(encoding="utf-8"))

    def test_a_marker_that_names_something_else_removes_nothing(self):
        mine = self.write(".sxc/check-model/keep/a.txt", "mine\n"), self.write("model2/a.yml", "mine\n")
        self.write(".sxc/check-model/.sxc-check-model", "keep ../../model2 run-0123456789ab/../keep\n")
        self.assertEqual(self.run_stage()[0], 3)
        self.assertEqual({p.read_text(encoding="utf-8") for p in mine}, {"mine\n"})

    def test_a_folder_without_a_mapping_file_is_told_so(self):
        with contextlib.chdir(self.root):
            code, text = self.run_stage(model=None)
            self.assertEqual(code, 2, text)
            self.assertIn("no cube-check.toml in this folder", text)
            self.assertNotIn("no model", text)
            code, text = self.run_stage("--config", "other.toml", model=None)
            self.assertEqual(code, 2, text)
            self.assertIn("--config other.toml: no such file", text)
            self.assertEqual(self.run_stage("--structure-only")[0], 3)        # goes on to the connection
            self.write("cube-check.toml", "version = 1\n")
            code, text = self.run_stage(model=None)
            self.assertEqual(code, 2, text)
            self.assertIn('no model: write path = "..." under [model] in cube-check.toml', text)

    def test_a_refused_command_leaves_no_earlier_verdict(self):
        self.assertEqual(self.run_stage()[0], 3)
        with self.assertRaises(SystemExit):
            self.run_stage("--no-such-option")
        self.assertEqual([p.name for p in self.stage.iterdir()], [".sxc-check-model"])
        self.assertEqual(self.run_stage()[0], 3)
        self.write("cube-check.toml", "version = 2\n")
        self.assertEqual(self.run_stage("--config", str(self.root / "cube-check.toml"))[0], 2)
        self.assertEqual([p.name for p in self.stage.iterdir()], [".sxc-check-model"])

    def test_an_output_folder_inside_the_model_hides_no_model_file(self):
        # A folder made by sxc is left out; any other folder can hold cubes, so only the stage's own part is left out.
        cubes = self.write("model/cubes/b.yml", "cubes: []\n").parent
        self.write("model/cubes/check-model/run-0123456789ab/model/b.yml", "cubes: []\n")
        self.write("model/.sxc/.gitignore", "*\n")
        self.write("model/.sxc/cube/model/c.yml", "cubes: []\n")
        left_out = stage_check_model._output_in_model
        read = model_facts.model_files(self.root / "model", left_out(cubes))
        self.assertIn("cubes/b.yml", read)
        self.assertNotIn("cubes/check-model/run-0123456789ab/model/b.yml", read)
        read = model_facts.model_files(self.root / "model", left_out(self.root / "model" / ".sxc"))
        self.assertNotIn(".sxc/cube/model/c.yml", read)
        self.assertIn("cubes/b.yml", read)


if __name__ == "__main__":
    unittest.main()
