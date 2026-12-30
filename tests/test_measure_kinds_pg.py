"""The bakery of bakeryworld.py with PostgreSQL 17 and the pinned Cube: what the generated model answers for averages, distinct
counts, ratios, combinations, exclusions, ranges, local days and running totals, and what the stages say about it.

  RightTest     gold SQL that is written in another way agrees with Cube per key, by class and by period, and every total,
                group and pair of V3 agrees; the only new lines are those about rounding, floating point and spelling. A count
                by day over uuid, boolean and date columns passes with its mutant too
  MistakeTest   13 mistakes in the configuration and 15 in the gold SQL, side by side with the right entries: each fails and
                the next step names the measure, and every right entry still agrees
  ExampleTest   the examples of references/config.md as they are printed there, with the view, and the mutants of every new
                operator: an authored gold query finds each, except two of measures that no gold query compares by themselves;
                a view that loses rows fails
  ExpectedTest  expected rows written by hand for four order lines: right values pass, a wrong value and a wrong month fail
  SpellingTest, OtherTypesTest   what the generated SQL and the messages say about columns of the server, without Cube

Skipped unless SXC_TEST_ADMIN_DSN names a superuser connection and the Cube adapter is installed (SXC_CUBE_HOME) with node on
PATH. test_measure_kinds.py holds what can be tested without a server.
"""

import contextlib
import dataclasses
import datetime
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse, urlunparse

import bakeryworld as bakery
import pgfixture
import sxc
from semantic_crosscheck import config, cube_gen, cube_run, evidence, measure_checks, next_step, periods
from semantic_crosscheck.result import Result
from test_docs_kinds import examples
from test_measure_kinds import LOOKUP_OPERATORS

READY = pgfixture.available() and shutil.which("node") is not None and cube_run.installed(cube_run.cube_home())
NEW_OPERATORS = [op for op in evidence.KIND_OPERATORS if op not in LOOKUP_OPERATORS]


@unittest.skipUnless(READY, "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class BakeryTest(unittest.TestCase):
    maxDiff = None
    fixture = "sxc_t_kinds"

    @classmethod
    def setUpClass(cls):
        environment = mock.patch.dict(os.environ)
        environment.start()
        cls.addClassCleanup(environment.stop)
        cls.set_up_database()

    @classmethod
    def set_up_database(cls):
        cls.fx = bakery.Bakery(cls.fixture)
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="sxc_t_kinds_pg_"))
        self.addCleanup(shutil.rmtree, self.folder, True)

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

    def said_about_measures(self, cube: dict, *starts: str):
        """cube has exactly these not_proven lines about measures, in this order."""
        lines = [line for line in cube["not_proven"] if line.startswith(("measures.", "filters over"))]
        self.assertEqual([line[:len(start)] for line, start in zip(lines, starts)], list(starts))
        self.assertEqual(len(lines), len(starts), lines)

    @staticmethod
    def with_status(result: dict, *status: str) -> list[str]:
        return [c["id"] for c in result["checks"] if c["status"] in status]


class RightTest(BakeryTest):
    # config.md: growth between two fixed periods is a ratio of two measures with a filter_range each
    FEBRUARY = bakery.MEASURES["january_sales"].replace("2026-01-01", "2026-02-01").replace("2026-01-31", "2026-02-28")
    GROWTH = """SELECT product_id, round(100 * coalesce(sum(amount) FILTER (WHERE day >= DATE '2026-02-01'), 0)
       / nullif(sum(amount) FILTER (WHERE day < DATE '2026-02-01'), 0), 1) AS percent
FROM (SELECT product_id, amount, (ordered_at AT TIME ZONE 'Asia/Seoul')::date AS day FROM bake.order_line) o
WHERE product_id IS NOT NULL AND day BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' GROUP BY product_id
"""
    # pieces is an integer column with the numbers 1 to 9: a billion times one of them is more than an integer holds
    BILLION = {"pieces": bakery.MEASURES["weight"].replace("weight", "pieces"),
               "crumbs": 'agg = "combine"\nterms = { pieces = 1000000000, loss = -1 }\n',
               "pieces_by_day": bakery.MEASURES["sales_by_day"].replace("amount", "pieces"),
               "crumbs_by_day": 'agg = "combine"\nterms = { pieces_by_day = 1000000000, sales_by_day = -1 }\n'}
    CRUMBS = {"crumbs": """SELECT p.product_class, sum(x.crumbs) AS profit FROM bake.product p
LEFT JOIN (SELECT product_id, 1e9 * pieces AS crumbs FROM bake.order_line UNION ALL SELECT product_id, -loss FROM bake.waste) x
  ON x.product_id = p.product_id GROUP BY p.product_class
""", "month_crumbs": bakery.SQL["month_sales"].replace("sum(o.amount)", "1e9 * sum(o.pieces) - coalesce(sum(o.amount), 0)")}

    def test_right_configuration(self):
        berlin, berlin_gold, files = bakery.local_days("berlin_sales", "Europe/Berlin", periods.GRANULARITIES)     # summer time from 29 March
        measures = {**bakery.MEASURES, **berlin, **self.BILLION, "february_sales": self.FEBRUARY,
                    "growth": 'agg = "ratio"\nnumerator = "february_sales"\ndenominator = "january_sales"\nscale = 100\n'}
        crumbs = {"crumbs": bakery.one_column(bakery.GOLD["margin_class"], "profit", "crumbs", "profit"),
                  "month_crumbs": bakery.one_column(bakery.GOLD["month_sales"], "shown", "crumbs_by_day", "sales_by_day")}
        gold = {**bakery.GOLD, **berlin_gold, **{name: {**entry, "sql": name} for name, entry in crumbs.items()}, "growth": {
            "sql": "growth", "key": ["product_id"], "decimals": {"percent": 1}, "map": {"product_id": "m_growth.key", "percent": "m_growth.value"},
            "cube_query": {"dimensions": ["m_growth.key"], "measures": ["m_growth.value"]}}}
        bakery.write(self.folder, bakery.text(measures, gold), {**files, **self.CRUMBS, "growth": self.GROWTH})
        self.stage("build")
        cube = self.stage("cube")
        self.said_about_measures(cube, "measures.weight: a sum, minimum or maximum over real", "filters over text: no row of this data")
        self.assertNotIn("WARN", self.said)
        verify = self.stage("verify", "--only", "v1,v2,v3", code=1)                          # 1: V4 did not run
        self.assertEqual(self.with_status(verify, "fail", "error"), [])
        self.assertEqual(self.with_status(verify, "not_run"), ["scope:v4"])
        passed = self.with_status(verify, "pass")
        self.assertEqual({i for i in passed if i.startswith("v1:")}, {f"v1:{name}" for name in gold})
        self.assertLessEqual({f"v3:total:m_{name}.value" for name in measures}, set(passed))
        self.assertIn("v3:additive:m_crumbs.value:product.product_class", passed)
        self.assertEqual([line for line in verify["not_proven"] if line.startswith("gold:")],
                         [f"gold:{name} {column}: compared to {digits} decimal{'s' if digits > 1 else ''}" for name, g in gold.items()
                          for column, digits in g.get("decimals", {}).items()])

    def test_a_count_by_day_over_values_that_are_no_numbers(self):
        """Its mutant asks for a maximum, which uuid and boolean do not have and which is no number for a date: until v0.67.0 verify
        ended with an error (42883) for a right configuration."""
        columns = {"id": "md5(line_id::text)::uuid", "gift": "is_gift", "day": "ordered_at::date"}
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        admin.run(f"CREATE VIEW bake.line_types AS SELECT line_id, product_id, ordered_at, {', '.join(f'{sql} AS {c}' for c, sql in columns.items())}"
                  " FROM bake.order_line")
        admin.run(f'GRANT SELECT ON bake.line_types TO "{self.fx.check}"')
        entry = bakery.MEASURES["sales_by_day"].replace('"order_line"', '"line_types"').replace('agg = "sum"', 'agg = "count"')
        entry = entry.replace('filter_not = { entry_type = ["TRANSFER"] }\n', 'node = "product"\n')
        sql = bakery.SQL["month_sales"].replace("bake.order_line", "bake.line_types").replace(" AND o.entry_type <> 'TRANSFER'", "")
        gold = {c: {**bakery.one_column(bakery.GOLD["month_sales"], "shown", f"n_{c}", "sales_by_day"), "sql": c} for c in columns}
        text = bakery.text({f"n_{c}": entry.replace('"amount"', f'"{c}"') for c in columns}, gold, 'mutation_operators = ["measure_agg_to_max"]\n')
        bakery.write(self.folder, text + '\n[entities.line_types]\ntable = "bake.line_types"\nkey = ["line_id"]\n',
                     {c: sql.replace("sum(o.amount)", f"count(o.{c})") for c in columns})
        self.stage("build")
        self.stage("cube")
        verify = self.stage("verify", "--only", "v1,v3,v4", code=1)                          # 1: V2 did not run
        self.assertEqual(self.with_status(verify, "fail", "error", "not_run"), ["scope:v2"])
        found = {c["id"]: c["detail"]["detection"] for c in verify["checks"] if c["id"].startswith("v4:")}
        self.assertEqual(found, {f"v4:measure_agg_to_max:n_{c}": "authored" for c in columns})

    def test_the_last_day_of_the_calendar(self):
        """9999-12-31 stands for "still valid". Each of its four bounds selects what it says, also those that no configuration
        may name but a mutant does: they ask for the day after, which PostgreSQL knows and Python does not."""
        bakery.write(self.folder, bakery.text({"m": bakery.MEASURES["january_sales"]}, {}))
        measure = config.load(self.folder / "crosscheck.toml").measures["m"]
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        for kind in ("date", "timestamp", "timestamptz"):
            rows = (f"(SELECT k AS product_id, CAST(v AS {kind}) AS ordered_at FROM (VALUES ('1 day before', '9999-12-30 23:59:59+09'), "
                    "('2 last day', '9999-12-31 23:59:59+09'), ('3 no end', 'infinity')) v(k, v)) t")
            for bound, wanted in (("min_inclusive", [2, 3]), ("min_exclusive", [3]), ("max_inclusive", [1, 2]), ("max_exclusive", [1])):
                with self.subTest(kind=kind, bound=bound):
                    where = cube_gen.where_sql(dataclasses.replace(measure, filter_range={"ordered_at": {bound: datetime.date.max}}))
                    found = admin.run(f"SELECT t.product_id FROM {rows} WHERE {where} ORDER BY 1")
                    self.assertEqual([int(row[0][0]) for row in found], wanted)


class MistakeTest(BakeryTest):
    def test_every_mistake_is_found_and_named(self):
        wrong, wrong_gold = bakery.wrong_measures()
        files, wrong_files = bakery.wrong_sql()
        right = {query: bakery.GOLD[query] for query in {q for _b, q, _c in bakery.WRONG.values()} | {q for q, *_ in bakery.WRONG_SQL.values()}}
        spelled = {"burnt": bakery.MEASURES["loss"] + 'filter = { kind = ["BURNT", "dropped"] }\n'}
        bakery.write(self.folder, bakery.text({**bakery.MEASURES, **wrong, **spelled}, {**right, **wrong_gold, **wrong_files}), files)
        cube = self.stage("cube")
        self.assertEqual([line.split() for line in self.said.splitlines() if "WARN" in line],     # a third of 600 rows says burnt
                         [["WARN", "cube:filter_spelling:burnt:kind", "[measures.burnt.filter.kind]", "severity=warning", "violations=200"]])
        self.said_about_measures(cube, "measures.weight: a sum, minimum or maximum over real", "measures.sales_by_utc_day: days are days in UTC")

        verify = self.stage("verify", "--only", "v1", code=1)
        self.assertEqual(set(self.with_status(verify, "fail")), {f"v1:{name}" for name in (*wrong_gold, *wrong_files)})
        self.assertEqual(set(self.with_status(verify, "pass")), {f"v1:{name}" for name in right})
        named = {f"v1:w_{name}": f"measures.{name}" for name in bakery.WRONG}
        named |= {f"v1:s_{name}": f"measures.{measure}" for name, (*_, measure) in bakery.WRONG_SQL.items()}
        cfg = config.load(self.folder / "crosscheck.toml")
        for check in verify["checks"]:
            if check["status"] == "fail":
                with self.subTest(check["id"]):
                    alone = Result("verify")
                    alone.add(check["id"], "fail", check["config_ref"], **check["detail"])
                    self.assertRegex(next_step.after_differences(cfg, alone, {}), rf"{re.escape(named[check['id']])}\b")


class ExampleTest(BakeryTest):
    OTHERS = ("avg_price", "customers", "paid_lines")
    BY_CLASS = """SELECT p.product_class, round(100 * (coalesce(sum(o.amount), 0) - coalesce(sum(o.cost), 0)) / nullif(sum(o.amount), 0), 2) AS margin_pct
FROM bake.product p LEFT JOIN bake.order_line o ON o.product_id = p.product_id AND o.entry_type <> 'TRANSFER'
GROUP BY p.product_class
"""

    def as_owner(self, sql: str):
        admin = pgfixture._admin(self.fx.name)
        try:
            admin.run(sql)
        finally:
            admin.close()

    def test_examples_and_the_mutants_of_every_operator(self):
        toml, views, files = examples()
        self.assertEqual(sorted(files), ["customers_30_days", "discount", "margin", "sales_by_month", "sales_until"])
        for name, view in views.items():
            self.as_owner(view)
            self.as_owner(f'GRANT SELECT ON bake.{name} TO "{self.fx.check}"')
        lines = bakery.columns_of(bakery.GOLD["lines_class"], self.OTHERS)
        by_class = {"sql": "margin_by_class", "key": ["product_class"], "decimals": {"margin_pct": 2},
                    "map": {"product_class": "product.product_class", "margin_pct": "m_margin_pct.value"},
                    "cube_query": {"dimensions": ["product.product_class"], "measures": ["m_margin_pct.value"]}}
        bakery.write(self.folder, bakery.text({name: bakery.MEASURES[name] for name in self.OTHERS}, {"lines_class": lines, "by_class": by_class},
                                              f"mutation_operators = {json.dumps(NEW_OPERATORS)}\n") + "\n" + toml,
                     {**files, "margin_by_class": self.BY_CLASS})
        self.stage("build")
        self.stage("cube")
        result = self.stage("verify")
        mutants = {c["id"]: c for c in result["checks"] if c["id"].startswith("v4:")}
        targets = {f"v4:{op}:{target}" for op, target in evidence.operator_targets(config.load(self.folder / "crosscheck.toml"))
                   if op in NEW_OPERATORS}
        self.assertEqual({i.split(":")[1] for i in targets}, set(NEW_OPERATORS))
        self.assertEqual(set(mutants), targets)
        self.assertEqual({c["status"] for c in result["checks"]}, {"pass"})
        authored = {i for i, c in mutants.items() if c["detail"]["detection"] == "authored"}
        self.assertEqual({i.split(":")[1] for i in authored}, set(NEW_OPERATORS))
        self.assertEqual(targets - authored, {f"v4:measure_filter_not_drop:{name}.entry_type" for name in ("revenue", "cost")})

        self.as_owner(views["order_line_discount"].replace("CREATE VIEW", "CREATE OR REPLACE VIEW").rstrip() + " WHERE l.product_id <> 'P0002'")
        result = self.stage("verify", "--only", "v1", "--gold", "discount", code=1)
        self.assertEqual(self.with_status(result, "fail"), ["v1:discount"])
        self.assertIn("measures.discount", result["next_safe_action"])


class ExpectedTest(BakeryTest):
    ROWS = """
INSERT INTO bake.product VALUES ('P1', 'bread', 0.5), ('P2', 'bread', 0.2), ('P3', 'cake', 0.1);
INSERT INTO bake.recipe_line VALUES ('P1', 'P3', 1, 0.5);
INSERT INTO bake.waste VALUES (1, 'P1', 'burnt', 2, 1.00, '2026-01-31', '2026-01-31 08:00');
INSERT INTO bake.order_line VALUES
 (1, 1, 'P1', 'C1', 'SALE', false, 1, 10.00, 4.00, 10.00, 1, '2026-01-31 23:30+09'),
 (2, 2, 'P1', 'C1', 'SALE', false, 2, 20.00, 11.00, 5.00, 1, '2026-02-01 00:30+09'),
 (3, 3, 'P1', 'C2', 'TRANSFER', false, 1, 99.00, 1.00, NULL, 1, '2026-02-03 10:00+09'),
 (4, 4, 'P2', 'C2', 'SALE', true, 1, 0, 3.00, 7.00, 1, '2026-02-10 10:00+09')"""
    MARGIN = """rows = [
 { product_id = "P1", revenue = 30, cost = 15, loss = 1, profit = 14, margin_pct = "46.67" },
 { product_id = "P2", revenue = 0, cost = 3, loss = { null = true }, profit = -3, margin_pct = { null = true } },
 { product_id = "P3", revenue = { null = true }, cost = { null = true }, loss = { null = true }, profit = { null = true }, margin_pct = { null = true } }]
"""
    LINES = """rows = [
 { product_id = "P1", avg_price = "7.5", customers = 1, paid_lines = 2, gift_share = 0 },
 { product_id = "P2", avg_price = 7, customers = 1, paid_lines = 0, gift_share = 1 },
 { product_id = "P3", avg_price = { null = true }, customers = 0, paid_lines = 0, gift_share = { null = true } }]
"""
    MONTHS = """params = { date_from = "2025-12-01", date_to = "2026-04-30" }
rows = [{ product_id = "P1", period = "2026-01-01", shown = 10 }, { product_id = "P1", period = 2026-02-01, shown = 20 },
 { product_id = "P2", period = "2026-02-01 00:00:00", shown = 0 }]
"""
    ENV = "SXC_T_KINDS_EXPECT_DSN"

    @classmethod
    def set_up_database(cls):
        name = pgfixture.run_name("sxc_t_kinds_expect")
        admin = pgfixture._admin()
        try:
            admin.run(f'CREATE DATABASE "{name}"')
        finally:
            admin.close()
        cls.addClassCleanup(pgfixture._drop, [name], [])
        os.environ[cls.ENV] = urlunparse(urlparse(os.environ[pgfixture.ADMIN_ENV])._replace(path="/" + name))
        for variable in ("SXC_PG_DSN", "SXC_PG_OWNER_DSN"):
            os.environ.pop(variable, None)
        admin = pgfixture._admin(name)
        try:
            for statement in ("CREATE SCHEMA bake", "CREATE SCHEMA bake_out", *bakery.TABLES.split(";\n"), *cls.ROWS.split(";\n")):
                if "generate_series" not in statement and statement.strip():
                    admin.run(statement)
        finally:
            admin.close()

    def test_rows_written_by_hand(self):
        def case(rows: str) -> str:
            return f'\n[[gold.expect]]\nsource = "authored"\nspec = "the four order lines above"\n{rows}'

        cases = {"margin": [self.MARGIN, self.MARGIN.replace("46.67", "46.68")],
                 "lines": [self.LINES, self.LINES.replace("customers = 1, paid_lines = 2", "customers = 2, paid_lines = 2")],
                 "month_sales": [self.MONTHS, self.MONTHS.replace("2026-02-01, shown = 20", "2026-03-01, shown = 20")]}
        gold = {**bakery.GOLD, "lines": bakery.columns_of(bakery.GOLD["lines"], ("avg_price", "customers", "paid_lines", "gift_share"))}
        entries = [bakery.text(bakery.MEASURES, {})]
        for name, written in cases.items():
            entries += [bakery.text({}, {name: gold[name]}).removeprefix(bakery.HEAD), *map(case, written)]
        bakery.write(self.folder, "\n".join(entries))
        result = self.stage("expect", "--allow-fixture-database", "--dsn-env", self.ENV, code=1)
        found = {c["id"]: (c["status"], c["detail"].get("reason")) for c in result["checks"] if "[" in c["id"]}
        self.assertEqual(found, {f"expect:{name}[{i}]": ("fail", "common_mode") if i else ("pass", None) for name in cases for i in (0, 1)})
        self.assertEqual([line for line in result["not_proven"] if "decimals" in line],
                         ["expect gold:margin margin_pct: compared to 2 decimals", "expect gold:lines avg_price: compared to 2 decimals",
                          "expect gold:lines gift_share: compared to 4 decimals"])


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class SpellingTest(unittest.TestCase):
    """Rows in another spelling of a filter value are found whatever the server makes of capital letters: for most of them ß has
    none, and a database with locale C knows those of a to z only."""
    ROWS = ("Außen", "AUßEN", "außen", " Außen ", "Gebühr", "GEBÜHR", "gebühr", " Gebühr ", "Sale", "SALE", "sale", "sales", None)

    def test_capital_letters_that_the_server_does_not_know(self):
        folder = Path(tempfile.mkdtemp(prefix="sxc_t_kinds_spelled_"))
        self.addCleanup(shutil.rmtree, folder, True)
        for number, locale in enumerate(("", " TEMPLATE template0 ENCODING 'UTF8' LOCALE 'C'")):
            name = pgfixture.run_name(f"sxc_t_kinds_spelled{number}")
            admin = pgfixture._admin()
            try:
                admin.run(f'CREATE DATABASE "{name}"{locale}')
            finally:
                admin.close()
            self.addCleanup(pgfixture._drop, [name], [])
            admin = pgfixture._admin(name)
            self.addCleanup(admin.close)
            admin.run("CREATE SCHEMA bake")
            admin.run("CREATE TABLE bake.order_line (product_id text, entry_type text)")
            admin.run("INSERT INTO bake.order_line SELECT 'P', unnest(CAST(:rows AS text[]))", rows=list(self.ROWS))
            for values, wanted in ((["Außen"], 3), (["Gebühr"], 3), (["GEBÜHR"], 3), (["Sale"], 2), (["Sale", "außen"], 5), (["sales"], 0)):
                for setting in ("filter", "filter_not"):
                    with self.subTest(locale=locale or "that of the server", setting=setting, values=values):
                        entry = f'column = "product_id"\nagg = "count"\n{setting} = {{ entry_type = {json.dumps(values, ensure_ascii=False)} }}\n'
                        cfg = config.load(bakery.write(folder, bakery.text({"m": 'entity = "order_line"\nby = "product_id"\n' + entry}, {})))
                        _texts, sql = measure_checks.spelling_sql(cfg, cfg.measures["m"], {"entry_type": "text"})
                        self.assertEqual(admin.run(sql), [[wanted]])


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class OtherTypesTest(unittest.TestCase):
    """A distinct count of an enum, an amount of money, an array or JSON is refused with the name of the type and a way out, and
    with the view that the message asks for the count is that of the column."""
    HEAD = """version = 1
[source]
schemas = ["bake"]
output_schema = "bake_out"
[entities.thing]
table = "bake.{table}"
key = ["id"]
[measures.m]
entity = "thing"
by = "part"
column = "{column}"
agg = "count_distinct"
"""

    def test_the_view_of_the_message(self):
        folder, name = Path(tempfile.mkdtemp(prefix="sxc_t_kinds_types_")), pgfixture.run_name("sxc_t_kinds_types")
        self.addCleanup(shutil.rmtree, folder, True)
        admin = pgfixture._admin()
        try:
            admin.run(f'CREATE DATABASE "{name}"')
        finally:
            admin.close()
        self.addCleanup(pgfixture._drop, [name], [])
        admin = pgfixture._admin(name)
        self.addCleanup(admin.close)
        types = {"grade": "bake.grade", "price": "money", "tags": "text[]", "note": "jsonb"}
        admin.run("CREATE SCHEMA bake")
        admin.run("CREATE TYPE bake.grade AS ENUM ('new', 'old')")
        admin.run("CREATE TABLE bake.thing (id integer PRIMARY KEY, part text, " + ", ".join(f"{c} {t}" for c, t in types.items()) + ")")
        admin.run("""INSERT INTO bake.thing SELECT i, 'P' || i % 3, (ARRAY['new', 'old', NULL])[i % 5 % 3 + 1]::bake.grade, (i % 4)::numeric::money,
                     ARRAY[(i % 2)::text], jsonb_build_object('a', i % 6) FROM generate_series(1, 40) i""")
        casts = {c: f"{c}::text" for c in types}
        if admin.run("SELECT 1 FROM pg_available_extensions WHERE name = 'citext'"):
            admin.run("CREATE EXTENSION citext SCHEMA bake")
            admin.run("ALTER TABLE bake.thing ADD code bake.citext")
            admin.run("UPDATE bake.thing SET code = (ARRAY['ja', 'JA', 'Ja', 'nein'])[id % 4 + 1]")
            types["code"], casts["code"] = "bake.citext", "lower(code::text)"
        admin.run("CREATE VIEW bake.thing_text AS SELECT id, part, " + ", ".join(f"{cast} AS {c}" for c, cast in casts.items()) + " FROM bake.thing")
        for column, kind in types.items():
            with self.subTest(column):
                def generate(table):
                    path = bakery.write(folder, self.HEAD.format(table=table, column=column))
                    return cube_gen.generate(config.load(path), admin)[0]
                with self.assertRaisesRegex(ValueError, re.escape(f"{column} has the type {kind}. Cast it to text")):
                    generate("thing")
                sql = next(c["sql"] for c in generate("thing_text")["cubes"] if c["name"] == "m_m")
                self.assertEqual(admin.run(f"SELECT key, count(v) FROM ({sql}) c GROUP BY 1 ORDER BY 1"),
                                 admin.run(f"SELECT part, count(DISTINCT {column}) FROM bake.thing GROUP BY 1 ORDER BY 1"))


if __name__ == "__main__":
    unittest.main()
