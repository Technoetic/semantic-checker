"""Lookups on the shop of lookupworld.py with PostgreSQL 17 and the pinned Cube.

  WorldTest     the gold SQL that was written by hand returns the numbers that Python computes from the rows (no Cube, no
                generated SQL: the two sides of the expectations agree with each other)
  RightTest     30 measures with lookups: what build counts, every gold query, every total, group and pair of V3; and the whole
                pipeline with every mutant of a filter, a factor or a divisor over a lookup and a report that passes
  DivisorTest   a unit with the factor 0 that a filter leaves out: verify and its mutants pass, also for a measure with a date and a gold
                query by month; without that filter the query stops
  MistakeTest   ten wrong entries, each side by side with the right ones, and gold SQL with the wrong key: the next step names
                the measure and the lookup behind it, and never a right entry alone
  ChangeTest    rows that change. After a PASS a factor, a customer or the setup row is another one: the report is not_run. What
                build says about a repeated and a missing key, two rows for only_row, a value without a factor and a divisor
                of 0, and V3 stops where a join would count a row twice
  RefusedTest   a wrong column of a lookup or of a measure and types that do not fit: exit 2 in build with the name of the entry

Skipped unless SXC_TEST_ADMIN_DSN names a superuser connection; the classes that serve a model also need the Cube adapter
(SXC_CUBE_HOME) with node on PATH. test_v0680_lookup.py holds what can be tested without a server.
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

import lookupworld as world
import pgfixture
import sxc
from bakeryworld import columns_of, one_column
from semantic_crosscheck import config, cube_run, evidence, next_step, node_keys
from semantic_crosscheck.result import EXIT_CONFIG, Result

READY = pgfixture.available() and shutil.which("node") is not None and cube_run.installed(cube_run.cube_home())
OPERATORS = ["measure_filter_drop", "measure_normalization_drop", "measure_filter_not_drop", "measure_range_drop", "measure_range_edge",
             "measure_factor_drop", "measure_divisor_drop"]
CUBE = '[cube]\nversion = "1.8.47"\nport = 0\n'


def plain(value):
    """A cell of either side: numbers as Decimal without trailing zeros."""
    return Decimal(value).normalize() + 0 if isinstance(value, (int, Decimal)) else value


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class WorldTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.fx = world.Shop("sxc_t_lookup_world")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def test_the_gold_sql_returns_the_numbers_of_python(self):
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        for name, gold in world.GOLD.items():
            for params in gold.get("param_sets", [{}]):
                with self.subTest(name, **params):
                    rows = admin.run(world.SQL[name], **params)
                    width = len(gold["key"])
                    got = {tuple(row[:width]): tuple(map(plain, row[width:])) for row in rows}
                    self.assertEqual(len(got), len(rows))
                    self.assertEqual(got, {key: tuple(map(plain, values)) for key, values in world.expected(name, params).items()})

    def test_the_rows_hold_what_the_tests_are_about(self):
        """Every case of the specification is in the data: otherwise a test over it shows nothing."""
        orders = {o[0]: o for o in world.ORDERS}
        customers = {c[0] for c in world.CUSTOMER}
        self.assertIsNone(orders[7][1])
        self.assertNotIn(orders[8][1], customers)
        self.assertGreater(sum(o[1] != o[2] for o in world.ORDERS), 40)
        self.assertEqual({e[3] for e in world.ENTRY}, {None, "MIN", "HOUR", "DAY"})
        self.assertGreater(sum(e[3] is None and e[4] is not None and e[1] is not None for e in world.ENTRY), 0)
        self.assertTrue(any(e[3] == "MIN" and e[4] == 90 for e in world.ENTRY))          # 90 * 1 / 60 = 1.5
        self.assertGreater(world.ENTRY[88][4] * 1440, 2 ** 31)
        self.assertIn(date(2025, 12, 25), [c[3] for c in world.CUSTOMER])                # the bounds of late_orders
        self.assertIn(date(2026, 3, 20), [c[3] for c in world.CUSTOMER])


class ShopTest(unittest.TestCase):
    maxDiff = None
    fixture = "sxc_t_lookup"

    @classmethod
    def setUpClass(cls):
        environment = mock.patch.dict(os.environ)
        environment.start()
        cls.addClassCleanup(environment.stop)
        cls.fx = world.Shop(cls.fixture)
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="sxc_t_lookup_pg_"))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def write(self, *arguments, files: dict | None = None, **more):
        world.write(self.folder, world.text(*arguments, **more), files)

    def stage(self, name: str, *args, code: int = 0) -> dict:
        """result.json of a stage that has to end with this exit code."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            got = sxc.main([name, "--config", str(self.folder / "crosscheck.toml"), "--out", str(self.folder / "out"), *args])
        self.said = said.getvalue()
        path = self.folder / "out" / name / "result.json"
        self.assertTrue(path.is_file(), self.said)
        result = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(got, code, [c for c in result["checks"] if c["status"] != "pass"] or self.said)
        return result

    @staticmethod
    def details(result: dict, *prefixes: str) -> dict:
        return {c["id"]: (c["status"], {k: v for k, v in c["detail"].items()}) for c in result["checks"] if c["id"].startswith(prefixes)}


def counted(entity: str, lookup: str) -> tuple[int, int]:
    """The rows of an entity and those whose lookup has a key that is not there, from the rows of lookupworld.py."""
    customers, countries = {c[0]: c[2] for c in world.CUSTOMER}, {c[0] for c in world.COUNTRY}
    orders, products = {o[0]: o[1] for o in world.ORDERS}, {p[0] for p in world.PRODUCT}
    missing = {
        ("order", "customer"): [o for o in world.ORDERS if o[1] is not None and o[1] not in customers],
        ("order", "country"): [o for o in world.ORDERS if customers.get(o[1]) is not None and customers[o[1]] not in countries],
        ("order_line", "order"): [line for line in world.LINE if line[1] is not None and line[1] not in orders],
        ("order_line", "buyer"): [line for line in world.LINE if orders.get(line[1]) is not None and orders[line[1]] not in customers],
        ("order_line", "product"): [line for line in world.LINE if line[2] is not None and line[2] not in products],
        ("product", "parent"): [p for p in world.PRODUCT if p[1] is not None and p[1] not in products],
        ("capacity_entry", "line"): [e for e in world.ENTRY if e[8] is not None and (e[7], e[8]) not in {row[:2] for row in world.ROUTING}],
    }.get((entity, lookup), [])
    return len({"order": world.ORDERS, "order_line": world.LINE, "product": world.PRODUCT, "capacity_entry": world.ENTRY}[entity]), len(missing)


@unittest.skipUnless(READY, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class RightTest(ShopTest):
    PIPELINE = ("new_orders", "new_orders_any", "orders_outside_eu", "late_orders", "run_time", "setup_hours", "avg_run_time", "cost", "run_by_day")

    def test_every_measure(self):
        self.write(rest=world.REST + '\n[ontology]\nhierarchy = "parts"\nclass_column = "section"\n')
        build = self.stage("build")
        looked_up = ["product", "shop", "work_center", "customer", "country", "order", "time_factor", "routing_line"]
        self.assertEqual(self.details(build, "node_key:"),
                         {f"node_key:{name}": ("pass", {"null_keys": 0, "duplicate_keys": 0}) for name in looked_up})
        wanted = {f"lookup:{entity}:{name}": counted(entity, name) for entity, own in world.LOOKUPS.items() for name in own if name != "setup"}
        self.assertEqual(self.details(build, "lookup:"), {
            "lookup:capacity_entry:setup": ("pass", {"rows": 1}),
            **{i: ("pass", {"rows": rows, "without_row": lost, **({"severity": "warning", "violations": lost} if lost else {})})
               for i, (rows, lost) in wanted.items()}})
        self.assertEqual({i for i, (_rows, lost) in wanted.items() if lost},
                         {"lookup:order:customer", "lookup:order:country", "lookup:order_line:buyer", "lookup:capacity_entry:line"})
        factors = self.details(build, "factor:")
        self.assertEqual(set(factors), {f"factor:{name}" for name, entry in world.MEASURES.items() if "factor = " in entry or "divisor = " in entry})
        self.assertEqual({(status, d["no_factor"], d["no_divisor"]) for status, d in factors.values()}, {("pass", 0, 0)})
        self.assertEqual(factors["factor:run_minutes"][1]["rows"], sum(e[1] is not None and e[2] == "RUN" and e[4] is not None for e in world.ENTRY))

        self.stage("cube")
        verify = self.stage("verify", "--only", "v1,v2,v3", code=1)                          # 1: V4 did not run
        status = {c["id"]: c["status"] for c in verify["checks"]}
        self.assertEqual({i: found for i, found in status.items() if found != "pass"}, {"scope:v4": "not_run"})
        self.assertLessEqual({f"v1:{name}" for name in world.GOLD} | {f"v3:total:m_{name}.value" for name in world.MEASURES}, set(status))
        cfg = config.load(self.folder / "crosscheck.toml")
        parts = {"avg": ("numerator", "denominator"), "ratio": ("numerator", "denominator"), "sum": ("value",), "count": ("value",), "combine": ("value",)}
        self.assertEqual({i.split(":")[2] for i in status if i.startswith("v3:additive:m_")},
                         {f"m_{m.name}.{part}" for m in cfg.measures.values() if not m.dated for part in parts.get(m.agg, ())})
        self.assertIn("v3:additive:m_grandchildren.value:product.section", status)            # its key comes through a lookup
        self.assertIn("v3:pair:m_shop_pieces.value+m_shop_weight.value", status)

    def test_the_whole_pipeline(self):
        gold = {"orders": columns_of(world.GOLD["orders"], self.PIPELINE), "capacity": columns_of(world.GOLD["capacity"], self.PIPELINE),
                "month_run": world.GOLD["month_run"]}
        self.write({name: world.MEASURES[name] for name in self.PIPELINE}, gold, rest=CUBE, verify=f"mutation_operators = {json.dumps(OPERATORS)}\n")
        self.stage("build")
        self.stage("cube")
        verify = self.stage("verify")
        mutants = {c["id"]: c["detail"]["detection"] for c in verify["checks"] if c["id"].startswith("v4:")}
        cfg = config.load(self.folder / "crosscheck.toml")
        self.assertEqual(mutants, {f"v4:{op}:{target}": "authored" for op, target in evidence.operator_targets(cfg) if op in OPERATORS})
        self.assertEqual({i.split(":")[1] for i in mutants}, set(OPERATORS))
        self.assertEqual({c["status"] for c in verify["checks"]}, {"pass"})
        self.assertEqual(self.stage("report")["status"], "pass")
        report = (self.folder / "out" / "report.md").read_text(encoding="utf-8")
        self.assertIn("lookup:order:customer", report)
        self.assertIn("Rows hold a key that the looked-up table does not have.", report)


@unittest.skipUnless(READY, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class DivisorTest(ShopTest):
    """Entries in a unit whose factor is 0, left out with a filter as build asks for: the same configuration has to pass verify, whose
    mutants lack that filter."""
    fixture = "sxc_t_lookup_divisor"
    DIVIDED = world._ENTRY + 'column = "run_time"\nagg = "sum"\ndivisor = "unit.minutes"\n'
    MEASURES = {   # the last word: what the filter leaves out beside the unit with the factor 0
        "in_range": DIVIDED + 'filter_range = { "unit.minutes" = { min_exclusive = 0 } }\n',                 # nothing
        "not_lump": DIVIDED + 'filter_not = { "unit.unit_code" = ["LUMP"] }\n',                               # nothing
        "any_case": DIVIDED + 'filter_normalized = { "unit.unit_code" = ["MIN", "HOUR", "DAY"] }\n',          # nothing
        "hourly": DIVIDED + 'filter = { "unit.unit_code" = ["MIN", "HOUR"] }\n',                              # entries in days
        "avg_hourly": DIVIDED.replace('"sum"', '"avg"') + 'filter = { "unit.unit_code" = ["MIN", "HOUR"] }\n',  # entries in days
        "hour_share": 'agg = "ratio"\nnumerator = "hourly"\ndenominator = "in_range"\nscale = 100\n',
    }
    SQL = """SELECT w.work_center_no, round(sum(e.run_time / nullif(f.minutes, 0)::numeric), 4) AS in_range,
       round(sum(e.run_time / nullif(f.minutes, 0)::numeric), 4) AS not_lump, round(sum(e.run_time / nullif(f.minutes, 0)::numeric), 4) AS any_case,
       round(sum(e.run_time / f.minutes::numeric) FILTER (WHERE f.unit_code IN ('MIN', 'HOUR')), 4) AS hourly,
       round(avg(e.run_time / f.minutes::numeric) FILTER (WHERE f.unit_code IN ('MIN', 'HOUR')), 4) AS avg_hourly,
       round(100 * sum(e.run_time / f.minutes::numeric) FILTER (WHERE f.unit_code IN ('MIN', 'HOUR'))
             / nullif(sum(e.run_time / nullif(f.minutes, 0)::numeric), 0), 4) AS hour_share
FROM shop.work_center w LEFT JOIN shop.capacity_entry e USING (work_center_no) LEFT JOIN shop.time_factor f ON f.unit_code = e.cap_unit_code
GROUP BY w.work_center_no
"""
    CHANGE = """mutation_operators = ["measure_filter_drop", "measure_normalization_drop", "measure_filter_not_drop", "measure_range_drop",
                      "measure_range_edge", "measure_part_filter_drop"]
"""

    def test_a_filter_that_leaves_out_the_divisor_0(self):
        gold = {"times": world._shown("times", "work_center.work_center_no", {name: name for name in self.MEASURES}, decimals=dict.fromkeys(self.MEASURES, 4))}
        self.write(self.MEASURES, gold, rest=CUBE, files={"times": self.SQL}, verify=self.CHANGE)
        self.fx.as_owner("INSERT INTO shop.time_factor VALUES ('LUMP', 0, 0)",
                         "INSERT INTO shop.capacity_entry SELECT 1000 + n, 'W' || 1 + n % 4, 'RUN', 'LUMP', 30 * n FROM generate_series(1, 9) n")
        build = self.stage("build")
        self.assertEqual({status for status, _detail in self.details(build, "factor:").values()}, {"pass"})
        self.stage("cube")
        verify = self.stage("verify")
        self.assertEqual({i: (status, d["detection"]) for i, (status, d) in self.details(verify, "v4:").items()},
                         {f"v4:{change}": ("pass", "authored") for change in ("measure_filter_drop:hourly", "measure_filter_drop:avg_hourly",
                                                                              "measure_part_filter_drop:hour_share.numerator")})
        self.assertEqual({line for line in verify["not_proven"] if line.endswith(" equivalent on this data")}, {
            f"v4:{change} equivalent on this data" for change in (
                "measure_normalization_drop:any_case", "measure_filter_not_drop:not_lump.unit.unit_code", "measure_range_drop:in_range.unit.minutes",
                "measure_range_edge:in_range.unit.minutes.min_exclusive", "measure_part_filter_drop:hour_share.denominator")})
        self.assertEqual(self.stage("report")["status"], "pass")

    def test_a_day_that_only_the_divisor_0_has(self):
        """A dated measure and a gold query by month. The entry with the divisor 0 is the only one of its day, and entries without a unit
        have days of their own as well. A filter that keeps out nothing but such rows changes no value, so nobody has to show single
        days; a filter that keeps out entries in days too is noticed as before."""
        dated, shown = 'date_column = "posted_on"\n', "round(sum(e.run_time::numeric / nullif(f.minutes, 0)), 4)"
        measures = {"above_0": self.DIVIDED + 'filter_range = { "unit.minutes" = { min_exclusive = 0 } }\n' + dated,
                    "below_day": self.DIVIDED + 'filter_range = { "unit.minutes" = { min_exclusive = 0, max_exclusive = 1440 } }\n' + dated}
        sql = {"above_0": world._MONTH.format(shown, " AND f.minutes > 0"), "below_day": world._MONTH.format(shown, " AND f.minutes > 0 AND f.minutes < 1440")}
        self.write(measures, {name: world._monthly(name, name, "work_center_no", decimals={"shown": 4}) for name in sql}, rest=CUBE, files=sql,
                   verify='mutation_operators = ["measure_range_drop", "measure_range_edge"]\n')
        self.addCleanup(self.fx.as_owner, "DELETE FROM shop.capacity_entry WHERE entry_no = 3000", "DELETE FROM shop.time_factor WHERE unit_code = 'FLAT'")
        self.fx.as_owner("INSERT INTO shop.time_factor VALUES ('FLAT', 0, 0)",
                         "INSERT INTO shop.capacity_entry VALUES (3000, 'W1', 'RUN', 'FLAT', 30, NULL, '2026-03-05')")
        self.assertNotIn(date(2026, 3, 5), {e[6] for e in world.ENTRY if e[1] == "W1"})
        self.stage("build")
        self.stage("cube")
        verify = self.stage("verify")
        self.assertEqual({i: (status, d["detection"]) for i, (status, d) in self.details(verify, "v4:").items()},
                         {f"v4:{change}": ("pass", "authored") for change in ("measure_range_drop:below_day.unit.minutes",
                                                                              "measure_range_edge:below_day.unit.minutes.max_exclusive")})
        self.assertEqual({line for line in verify["not_proven"] if line.endswith(" equivalent on this data")}, {
            f"v4:{change} equivalent on this data" for change in ("measure_range_drop:above_0.unit.minutes", "measure_range_edge:above_0.unit.minutes.min_exclusive",
                                                                  "measure_range_edge:below_day.unit.minutes.min_exclusive")})

    def test_a_divisor_0_among_the_rows_of_the_measure_still_stops(self):
        """The neighbour: without a filter build names the rows, and V3 and every mutant stop instead of leaving them out in silence."""
        self.write({"bare": self.DIVIDED + 'filter = { "unit.unit_code" = ["MIN", "ZERO"] }\n'}, {}, rest=CUBE, verify='mutation_operators = ["measure_filter_drop"]\n')
        self.fx.as_owner("INSERT INTO shop.time_factor VALUES ('ZERO', 0, 0)", "INSERT INTO shop.capacity_entry VALUES (2000, 'W1', 'RUN', 'ZERO', 30)")
        try:
            build = self.stage("build", code=1)
            self.assertEqual(self.details(build, "factor:")["factor:bare"][1]["no_divisor"], 1)
            self.stage("cube")
            verify = self.stage("verify", code=1)
        finally:
            self.fx.as_owner("DELETE FROM shop.time_factor WHERE unit_code = 'ZERO'", "DELETE FROM shop.capacity_entry WHERE entry_no = 2000")
        self.assertEqual(self.details(verify, "v3:total:")["v3:total:m_bare.value"][0], "error")
        self.assertIn("factor:bare", verify["next_safe_action"])


@unittest.skipUnless(READY, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class HalfTest(ShopTest):
    """20, 20 and 23 minutes are 1.05 hours, exactly half a unit of the first decimal. The model divides each row and adds up to
    1.04999999999999999999, so that the right gold SQL, which divides the sum, failed."""
    fixture = "sxc_t_lookup_half"
    MEASURE = world._ENTRY + 'column = "run_time"\nagg = "sum"\ndivisor = "unit.minutes"\nfilter = { kind = ["HALF"] }\n'
    SQL = """SELECT e.work_center_no, round(sum({0}){1}, 1) AS hours FROM shop.capacity_entry e JOIN shop.time_factor f ON f.unit_code = e.cap_unit_code
WHERE e.kind = 'HALF' GROUP BY e.work_center_no, f.minutes
"""

    def test_both_ways_to_divide_agree_and_one_unit_more_does_not(self):
        self.fx.as_owner("INSERT INTO shop.capacity_entry SELECT 3000 + n, w, 'HALF', 'HOUR', m FROM (VALUES (1, 'W1', 20), (2, 'W1', 20), (3, 'W1', 23), "
                         "(4, 'W2', 60)) AS half (n, w, m)")
        sql = {"sum_first": self.SQL.format("e.run_time::numeric", " / f.minutes"), "row_first": self.SQL.format("e.run_time::numeric / f.minutes", "")}
        sql["one_more"] = sql["sum_first"].replace(", 1) AS", ", 1) + 0.1 AS")
        shown = {"key": ["work_center_no"], "cube_query": {"dimensions": ["m_half.key"], "measures": ["m_half.value"]},
                 "map": {"work_center_no": "m_half.key", "hours": "m_half.value"}, "decimals": {"hours": 1}}
        gold = {name: {"sql": name, **shown} for name in sql}
        gold["fixed"] = {"sql": "sum_first", **json.loads(json.dumps(shown).replace("m_half.", "m_fixed."))}       # what divisor = 60 is told to write
        whole = self.MEASURE.replace('divisor = "unit.minutes"\n', "")
        self.write({"half": self.MEASURE, "whole": whole, "fixed": 'agg = "combine"\nterms = { whole = 0.0166666666666667 }\n'}, gold, rest=CUBE, files=sql)
        self.stage("build")
        self.stage("cube")
        verify = self.stage("verify", "--only", "v1", code=1)
        self.assertEqual({i: (status, d["mismatched_columns"]) for i, (status, d) in self.details(verify, "v1:").items()},
                         {"v1:sum_first": ("pass", {}), "v1:row_first": ("pass", {}), "v1:fixed": ("pass", {}), "v1:one_more": ("fail", {"hours": 2})})


_NEW, _TIME = world.MEASURES["new_orders"], world.MEASURES["run_time"]
WRONG = {   # wrong entry: (its text, the gold query, the column with the right values, what the next step has to name with the measure)
    "ship_to": (_NEW.replace("customer.", "receiver."), "orders", "new_orders", "entities.order.lookup.receiver (entities.customer by ship_to_id)"),
    "ship_to_vat": (world.MEASURES["avg_vat"].replace("country.", "receiver_country."), "orders", "avg_vat",
                    "entities.order.lookup.receiver (entities.customer by ship_to_id)"),
    "vat_type": (world.MEASURES["customer_types"].replace("customer_type", "country_code"), "orders", "customer_types", "column (customer.country_code)"),
    "seconds": (_TIME.replace("unit.minutes", "unit.seconds"), "capacity", "run_time", "factor (unit.seconds)"),
    "exchanged": (_TIME.replace("unit.minutes", "x").replace("target.minutes", "unit.minutes").replace('"x"', '"target.minutes"'), "capacity", "run_time",
                  "factor (target.minutes), divisor (unit.minutes)"),
    "no_divisor": (_TIME.replace(world._HOURS, ""), "capacity", "run_time", "factor (unit.minutes), agg (sum)"),
    "no_factor": (_TIME.replace('factor = "unit.minutes"\n', ""), "capacity", "run_time", "column (run_time), divisor (target.minutes)"),
    "blocked": (_TIME.replace(world._OPEN, 'filter = { kind = ["RUN"] }\n'), "capacity", "run_time", "filter (kind)"),
    "joined": (world.MEASURES["sales_by_day"].replace("order.ordered_on", "buyer.joined_on"), "month_sales", "shown", "date_column (buyer.joined_on)"),
    "children": (world.MEASURES["grandchildren"].replace("parent.parent_id", "parent_id"), "products", "grandchildren", "by (parent_id)"),
}


@unittest.skipUnless(READY, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class MistakeTest(ShopTest):
    fixture = "sxc_t_lookup_wrong"
    RECEIVER = {"receiver": '{ entity = "customer", by = "ship_to_id" }', "receiver_country": '{ entity = "country", by = "receiver.country_code" }'}

    def after(self, verify: dict, *failed: str) -> str:
        """The next step for these checks beside every check that passed."""
        found = Result("verify")
        for c in verify["checks"]:
            if c["id"] in failed or c["status"] == "pass":
                found.add(c["id"], c["status"], c["config_ref"], **c["detail"])
        return next_step.after_differences(config.load(self.folder / "crosscheck.toml"), found, {})

    def test_a_wrong_entry_beside_the_right_ones(self):
        gold = {f"w_{name}": one_column(world.GOLD[query], column, name, world.GOLD[query]["map"][column].split(".")[0].removeprefix("m_"))
                for name, (_entry, query, column, _named) in WRONG.items()}
        gold["s_ship_to"] = {**world.GOLD["orders"], "sql": "s_ship_to"}
        right = {query: world.GOLD[query] for query in ("orders", "capacity", "month_sales", "products")}
        self.write({**world.MEASURES, **{name: entry for name, (entry, *_) in WRONG.items()}}, {**right, **gold},
                   {**world.LOOKUPS, "order": {**world.LOOKUPS["order"], **self.RECEIVER}},
                   files={"s_ship_to": world.SQL["orders"].replace("o.bill_to_id", "o.ship_to_id")})
        self.stage("cube")
        verify = self.stage("verify", "--only", "v1", code=1)
        status = {c["id"]: c["status"] for c in verify["checks"]}
        self.assertEqual({i for i, found in status.items() if found == "fail"}, {f"v1:{name}" for name in gold})
        self.assertEqual({i for i, found in status.items() if found == "pass"}, {f"v1:{name}" for name in right})
        for name, (*_, named) in WRONG.items():
            with self.subTest(name):
                said = self.after(verify, f"v1:w_{name}")
                self.assertTrue(said.startswith(f"measures.{name}: "), said)
                self.assertIn(named, said)
        self.assertIn("or the gold SQL is wrong", self.after(verify, "v1:s_ship_to"))         # five shops confirm no entry for sure

    def test_the_one_lookup_of_all_measures_is_wrong(self):
        """Every order is found by the wrong column and nothing beside it is right: the next step names the lookup, too."""
        lookups = {**world.LOOKUPS, "order": {**world.LOOKUPS["order"], "customer": self.RECEIVER["receiver"]}}
        self.write({name: world.MEASURES[name] for name in ("new_orders", "avg_vat", "shop_pieces")},
                   {"orders": columns_of(world.GOLD["orders"], ("new_orders", "avg_vat")),
                    "shop_lines": columns_of(world.GOLD["shop_lines"], ("pieces",))}, lookups, rest=CUBE)
        self.stage("cube")
        verify = self.stage("verify", "--only", "v1", code=1)
        self.assertEqual([c["id"] for c in verify["checks"] if c["status"] == "fail"], ["v1:orders"])
        said = verify["next_safe_action"]
        self.assertTrue(said.startswith("entities.order.lookup.customer: columns avg_vat and new_orders differ in orders; "), said)
        self.assertIn("by (ship_to_id)", said)


BY_HEART = """SELECT w.work_center_no, round(sum(e.run_time::numeric * CASE e.cap_unit_code WHEN 'MIN' THEN 1 WHEN 'HOUR' THEN 60 ELSE 1440 END) / 60, 4) AS hours
FROM shop.work_center w LEFT JOIN shop.capacity_entry e ON e.work_center_no = w.work_center_no AND e.kind = 'RUN'
GROUP BY w.work_center_no
"""
HOURS = {"sql": "hours", "key": ["work_center_no"], "decimals": {"hours": 4}, "map": {"work_center_no": "work_center.work_center_no", "hours": "m_hours.value"},
         "cube_query": {"dimensions": ["work_center.work_center_no"], "measures": ["m_hours.value"]}}
HOURS_ENTRY = world._RUN + 'agg = "sum"\ndivisor = "target.minutes"\nfilter = { kind = ["RUN"] }\n'


@unittest.skipUnless(READY, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class ChangeTest(ShopTest):
    fixture = "sxc_t_lookup_change"

    def test_a_changed_row_of_a_looked_up_table_ends_a_pass(self):
        """The gold SQL knows the factors by heart, so nothing but the configuration names shop.time_factor.minutes."""
        self.write({"hours": HOURS_ENTRY, "new_orders": _NEW}, {"hours": HOURS}, rest=CUBE, files={"hours": BY_HEART},
                   verify='mutation_operators = ["measure_factor_drop"]\n')
        for stage in ("build", "cube", "verify"):
            self.stage(stage)
        self.assertEqual(self.stage("report")["status"], "pass")
        for change, back, status in (
                ("time_factor SET seconds = seconds + 1", "time_factor SET seconds = seconds - 1", "pass"),      # no setting names it
                ("customer SET joined_on = joined_on + 1", "customer SET joined_on = joined_on - 1", "pass"),
                ("time_factor SET minutes = 61 WHERE unit_code = 'HOUR'", "time_factor SET minutes = 60 WHERE unit_code = 'HOUR'", "not_run"),
                ("customer SET customer_type = 'loyal' WHERE customer_id = 1", "customer SET customer_type = 'new' WHERE customer_id = 1", "not_run"),
                ("setup SET show_capacity_in = 'MIN'", "setup SET show_capacity_in = 'HOUR'", "not_run"),
                ("orders SET bill_to_id = 2 WHERE order_id = 1", "orders SET bill_to_id = 6 WHERE order_id = 1", "not_run")):
            with self.subTest(change):
                self.fx.as_owner(f"UPDATE shop.{change}")
                try:
                    self.assertEqual(self.stage("report", code=0 if status == "pass" else 1)["status"], status, self.said)
                finally:
                    self.fx.as_owner(f"UPDATE shop.{back}")
        self.assertEqual(self.stage("report")["status"], "pass")

    def test_what_build_says_about_the_rows(self):
        names = ("new_orders", "run_time", "setup_hours", "cost")
        self.write({name: world.MEASURES[name] for name in names}, {}, rest=CUBE)
        run = sum(e[1] is not None and e[2] == "RUN" and e[4] is not None and not world._BLOCKED[e[1]] for e in world.ENTRY)
        days = sum(e[1] is not None and e[2:4] == ("RUN", "DAY") and e[4] is not None and not world._BLOCKED[e[1]] for e in world.ENTRY)
        setup = sum(e[1] is not None and e[5] is not None for e in world.ENTRY)
        repeated = {"reason": "lookup_not_unique"}
        for change, back, expected, named in (
                (["INSERT INTO shop.time_factor VALUES ('HOUR', 60, 3600)"],
                 ["DELETE FROM shop.time_factor WHERE unit_code = 'HOUR'", "INSERT INTO shop.time_factor VALUES ('HOUR', 60, 3600)"],
                 {"node_key:time_factor": ("fail", {"null_keys": 0, "duplicate_keys": 1, "reason": "duplicate_keys"}),
                  "factor:run_time": ("not_run", {**repeated, "lookup": "unit"}), "factor:setup_hours": ("not_run", {**repeated, "lookup": "target"})},
                 "entities.time_factor.key: "),
                (["INSERT INTO shop.customer VALUES (NULL, 'new', 'DE', DATE '2026-01-01')"], ["DELETE FROM shop.customer WHERE customer_id IS NULL"],
                 {"node_key:customer": ("fail", {"null_keys": 1, "duplicate_keys": 0, "reason": "null_keys"})}, "entities.customer.key: "),
                (["INSERT INTO shop.setup VALUES (2, 'MIN')"], ["DELETE FROM shop.setup WHERE setup_id = 2"],
                 {"lookup:capacity_entry:setup": ("fail", {"rows": 2, "reason": "not_one_row"}),
                  "lookup:capacity_entry:target": ("not_run", {**repeated, "lookup": "setup"}),
                  "factor:run_time": ("not_run", {**repeated, "lookup": "setup"}), "factor:setup_hours": ("not_run", {**repeated, "lookup": "setup"})},
                 "entities.capacity_entry.lookup.setup: only_row needs exactly one row in shop.setup, which has 2"),
                (["UPDATE shop.capacity_entry SET cap_unit_code = 'WEEK' WHERE entry_no = 1"],
                 ["UPDATE shop.capacity_entry SET cap_unit_code = 'HOUR' WHERE entry_no = 1"],
                 {"factor:run_time": ("fail", {"rows": run, "no_factor": 1, "no_divisor": 0, "reason": "no_factor", "no_factor_row": 1})},
                 "measures.run_time: unit.minutes is NULL for 1 row(s) that have a run_time, for which entities.capacity_entry.lookup.unit finds no row: "
                 "correct by of entities.capacity_entry.lookup.unit (cap_unit_code) if it names the wrong column, add the missing rows to shop.time_factor "),
                (["UPDATE shop.capacity_entry SET cap_unit_code = NULL WHERE entry_no IN (1, 13)"],      # 13 has no run_time: not counted
                 ["UPDATE shop.capacity_entry SET cap_unit_code = 'HOUR' WHERE entry_no IN (1, 13)"],
                 {"factor:run_time": ("fail", {"rows": run, "no_factor": 1, "no_divisor": 0, "reason": "no_factor", "no_factor_row": 1,
                                               "no_factor_key": {"cap_unit_code": 1}})},
                 "measures.run_time: unit.minutes is NULL for 1 row(s) that have a run_time, for which entities.capacity_entry.lookup.unit finds no row "
                 "(cap_unit_code is NULL for 1): correct by of entities.capacity_entry.lookup.unit (cap_unit_code) if it names the wrong column, "
                 "complete cap_unit_code in shop.capacity_entry (entities.capacity_entry), or leave out"),
                (["UPDATE shop.capacity_entry SET cap_unit_code = CASE entry_no WHEN 1 THEN 'WEEK' END WHERE entry_no IN (1, 4)"],
                 ["UPDATE shop.capacity_entry SET cap_unit_code = 'HOUR' WHERE entry_no IN (1, 4)"],
                 {"factor:run_time": ("fail", {"rows": run, "no_factor": 2, "no_divisor": 0, "reason": "no_factor", "no_factor_row": 2,
                                               "no_factor_key": {"cap_unit_code": 1}})},
                 "finds no row (cap_unit_code is NULL for 1): correct by of entities.capacity_entry.lookup.unit (cap_unit_code) if it names the wrong "
                 "column, complete cap_unit_code in shop.capacity_entry (entities.capacity_entry), add the missing rows to shop.time_factor "),
                (["UPDATE shop.time_factor SET minutes = NULL WHERE unit_code = 'DAY'"], ["UPDATE shop.time_factor SET minutes = 1440 WHERE unit_code = 'DAY'"],
                 {"factor:run_time": ("fail", {"rows": run, "no_factor": days, "no_divisor": 0, "reason": "no_factor"})},
                 f"measures.run_time: unit.minutes is NULL for {days} row(s) that have a run_time: correct by of entities.capacity_entry.lookup.unit "
                 "(cap_unit_code) if it names the wrong column, complete minutes in shop.time_factor (entities.time_factor), or "),
                (["UPDATE shop.setup SET show_capacity_in = NULL"], ["UPDATE shop.setup SET show_capacity_in = 'HOUR'"],
                 {"factor:run_time": ("fail", {"rows": run, "no_factor": 0, "no_divisor": run, "reason": "no_divisor", "no_divisor_row": run,
                                               "no_divisor_key": {"setup.show_capacity_in": run}}),
                  "factor:setup_hours": ("fail", {"rows": setup, "no_factor": 0, "no_divisor": setup, "reason": "no_divisor", "no_divisor_row": setup,
                                                  "no_divisor_key": {"setup.show_capacity_in": setup}})},
                 "if it names the wrong column, complete show_capacity_in in shop.setup (entities.manufacturing_setup), or leave out"),
                (["UPDATE shop.time_factor SET minutes = 0 WHERE unit_code = 'HOUR'"], ["UPDATE shop.time_factor SET minutes = 60 WHERE unit_code = 'HOUR'"],
                 {"factor:run_time": ("fail", {"rows": run, "no_factor": 0, "no_divisor": run, "reason": "no_divisor"}),
                  "factor:setup_hours": ("fail", {"rows": setup, "no_factor": 0, "no_divisor": setup, "reason": "no_divisor"})},
                 f"measures.run_time: target.minutes is NULL or 0 for {run} row(s) that have a run_time")):
            with self.subTest(change[0]):
                self.fx.as_owner(*change)
                try:
                    build = self.stage("build", code=1)
                finally:
                    self.fx.as_owner(*back)
                self.assertEqual({i: found for i, found in self.details(build, "node_key:", "lookup:", "factor:").items() if found[0] != "pass"}, expected)
                self.assertIn(named, build["next_safe_action"])
        self.stage("build")

    def test_a_missing_factor_is_counted_at_the_lookup_that_loses_it(self):
        """The factor of a line is found through its order and the customer of that order: either key can be NULL, and the customer missing."""
        self.write({"far": world._LINE + 'column = "pieces"\nagg = "sum"\nfactor = "buyer.customer_id"\n'}, {}, rest=CUBE)
        orders, customers = {o[0]: o[1] for o in world.ORDERS}, {c[0] for c in world.CUSTOMER}
        lines = [line for line in world.LINE if line[2] is not None and line[3] is not None]
        no_order = sum(line[1] is None for line in lines)
        no_buyer = sum(line[1] is not None and orders[line[1]] is None for line in lines)
        unknown = sum(line[1] is not None and orders[line[1]] is not None and orders[line[1]] not in customers for line in lines)
        self.assertTrue(no_order and no_buyer and unknown)
        lost = no_order + no_buyer + unknown
        build = self.stage("build", code=1)
        self.assertEqual(self.details(build, "factor:"), {"factor:far": ("fail", {
            "rows": len(lines), "no_factor": lost, "no_divisor": 0, "reason": "no_factor", "no_factor_row": lost,
            "no_factor_key": {"order_id": no_order, "order.bill_to_id": no_buyer}})})
        self.assertIn("complete order_id in shop.order_line (entities.order_line) and bill_to_id in shop.orders (entities.order), add the missing rows to "
                      "shop.orders (entities.order) or shop.customer (entities.customer), or leave out", build["next_safe_action"])

    def test_a_lookup_is_counted_with_one_join(self):
        """Not with a search of the looked-up table per row, which takes minutes for 150,000 rows and 50,000 keys without an index."""
        self.write({"new_orders": _NEW}, {}, rest=CUBE)
        cfg = config.load(self.folder / "crosscheck.toml")
        conn = pgfixture._admin(self.fx.name)
        self.addCleanup(conn.close)
        for ref, entity, lookup in node_keys.lookups(cfg):
            if not lookup.only_row:
                plan = "\n".join(row[0] for row in conn.run(f"EXPLAIN {node_keys.lookup_statement(cfg, entity, lookup)}"))
                self.assertIn("Anti Join", plan, ref)
                self.assertNotIn("SubPlan", plan, ref)

    def test_v3_stops_where_a_join_counts_twice(self):
        """Cube joins and counts the row twice. The other side asks for one value, so PostgreSQL stops instead of doing the same."""
        self.write({"hours": HOURS_ENTRY}, {}, rest=CUBE)
        self.stage("cube")
        day = "INSERT INTO shop.time_factor VALUES ('DAY', 1440, 86400)"
        for change, back, found, named in (
                (day, ["DELETE FROM shop.time_factor WHERE unit_code = 'DAY'", day], ("sqlstate", "21000"), "node_key:time_factor"),
                ("UPDATE shop.time_factor SET minutes = 0 WHERE unit_code = 'HOUR'", ["UPDATE shop.time_factor SET minutes = 60 WHERE unit_code = 'HOUR'"],
                 ("http_status", 400), "factor:hours")):                       # a divisor of 0 already stops the query of Cube
            with self.subTest(found):
                self.fx.as_owner(change)
                try:
                    verify = self.stage("verify", "--only", "v3", code=1)
                finally:
                    self.fx.as_owner(*back)
                total = next(c for c in verify["checks"] if c["id"] == "v3:total:m_hours.value")
                self.assertEqual((total["status"], total["detail"].get(found[0])), ("error", found[1]), total)
                self.assertIn(named, verify["next_safe_action"])


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class RefusedTest(ShopTest):
    fixture = "sxc_t_lookup_refused"

    def test_build_names_the_wrong_entry(self):
        def order(customer: str) -> dict:
            return {**world.LOOKUPS, "order": {"customer": f'{{ entity = "customer", by = "{customer}" }}'}}

        for measure, lookups, named in (
                (_NEW, order("bill_to"), ("entities.order.lookup.customer", "bill_to", "shop.orders")),
                (_NEW, order("shop_id"), ("entities.order.lookup.customer", "shop_id (text)", "customer_id (integer)", "entities.customer")),
                (_NEW.replace("customer.customer_type", "customer.type"), world.LOOKUPS, ("measures.m.filter", "type", "shop.customer")),
                (_TIME.replace("unit.minutes", "unit.minuts"), world.LOOKUPS, ("measures.m.factor", "minuts", "shop.time_factor")),
                (_TIME.replace("unit.minutes", "unit.unit_code"), world.LOOKUPS, ("measures.m.factor", "the type of unit.unit_code is text")),
                (_TIME.replace("target.minutes", "target.unit_code"), world.LOOKUPS, ("measures.m.divisor", "the type of target.unit_code is text")),
                (_NEW, {**world.LOOKUPS, "product": {"parent": '{ entity = "product", by = "parent" }'}},      # no measure reads it
                 ("entities.product.lookup.parent", "parent", "shop.product"))):
            with self.subTest(named[:2]):
                self.write({"m": measure}, {}, lookups, rest=CUBE)
                said = io.StringIO()
                with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                    code = sxc.main(["build", "--config", str(self.folder / "crosscheck.toml"), "--out", str(self.folder / "out")])
                self.assertEqual(code, EXIT_CONFIG, said.getvalue())
                for words in named:
                    self.assertIn(words, said.getvalue())


if __name__ == "__main__":
    unittest.main()
