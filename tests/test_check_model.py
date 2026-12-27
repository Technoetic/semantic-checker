"""Stage check-model without a database and without Cube: the mapping file, the gold SQL text and the comparison."""
import datetime as dt
import pathlib
import sys
import tempfile
import unittest
from unittest import mock
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "semantic-crosscheck" / "scripts"))

from semantic_crosscheck import model_compare as compare  # noqa: E402
from semantic_crosscheck import model_config as mc  # noqa: E402
from semantic_crosscheck import model_facts, stage_check_model  # noqa: E402
from semantic_crosscheck.result import StageError  # noqa: E402


def member(name, kind="dimension", type_="string", **more):
    return {"name": name, "kind": kind, "public": True, "type": type_, "agg": None, "alias": None, "sql": "SELECT 1", **more}


def cube(name, view=False, source="default"):
    return {"name": name, "file": f"cubes/{name}.yml", "view": view, "data_source": source, "pre_aggregations": 0,
            "key_names": [] if view else ["id"], "joins_left_out": 0, "rows": None}


FACTS = {
    "cubes": [cube("stock"), cube("orders"), cube("overview", view=True), cube("remote", source="lake")],
    "members": [
        member("stock.item_id"), member("stock.secret", public=False), member("stock.counted_on", type_="time"),
        member("stock.on_hand", "measure", "number", agg="sum"), member("stock.main_only", "segment", None),
        member("orders.item_id"), member("orders.count", "measure", "number", agg="count"),
        member("overview.on_hand", "measure", "number", agg="sum", alias="stock.on_hand"),
        member("remote.item_id"),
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
        self.assertEqual(sql.statement, "SELECT * FROM (\nSELECT * FROM t ORDER BY 1 LIMIT 5\n) AS sxc_gold\nWHERE (\n"
                                        "on_hand > $1\n)\nLIMIT 100")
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

    def tally(self, body, *cases, tz=UTC):
        entry = resolved(body)
        members, total = mc.Members(FACTS), compare.Tally(entry)
        for gold, cube in cases:
            fields = [target.key for target in entry.map.values()]
            total.add({}, *compare.canonical_case(entry, members, [dict(zip(entry.map, row)) for row in gold],
                                                  [dict(zip(fields, row)) for row in cube], tz))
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

    def test_decimals_allow_half_a_unit_and_no_more(self):
        body = MAP + "decimals = { on_hand = 2 }\n"
        self.assertEqual(self.tally(body, ([("a", Decimal("1.01"))], [("a", "1.005")]))[0].failed, 0)
        self.assertEqual(self.tally(body, ([("a", Decimal("1.01"))], [("a", "1.0049")]))[0].failed, 1)
        self.assertEqual(self.tally(MAP, ([("a", Decimal("1.01"))], [("a", "1.0100001")]))[0].failed, 1)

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
        self.assertIn("rounding", self.pattern([(1000.01, 1000.0100001), (7000.02, 7000.0200003), (900, 900.0000001)]))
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

    def test_no_line_holds_a_row_value(self):
        _, lines = self.tally(MAP, ([("SECRET-KEY", 734291), ("x", 1)], [("OTHER-KEY", "918273"), ("x", "555666")]))
        text = " ".join(lines)
        for value in ("SECRET", "OTHER", "734291", "918273", "555666"):
            self.assertNotIn(value, text)


class ChangedData(unittest.TestCase):
    """A difference counts only when the gold SQL gives the same answer once more."""

    def compare(self, second_answer):
        entry = resolved(MAP)
        run = object.__new__(stage_check_model.Run)
        run.cfg, run.members, run.conn, run.client = load(MAP), mc.Members(FACTS), None, None
        sql = mock.Mock(own_parameters=[], parameters=[])
        sql.rows.side_effect = [[{"item_id": "a", "on_hand": 1}, {"item_id": "b", "on_hand": 2}], second_answer]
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


if __name__ == "__main__":
    unittest.main()
