"""The kinds of measures avg, count_distinct, combine and ratio, the filters filter_not and filter_range and the setting
timezone, without a server: the SQL that the generator writes, the values that count as the same, the mutants and the
evidence. test_measure_kinds_pg.py runs the same configuration with PostgreSQL and Cube.
"""

import dataclasses
import datetime
import json
import shutil
import tempfile
import unittest
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import bakeryworld as bakery
from semantic_crosscheck import (canon, compare, config, console, constant_sensitivity, cube_gen, db, evidence, measure_checks, mutate,
                                 shape_q, stage_cube, stage_verify)
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError

TIMESTAMPTZ = "timestamp with time zone"
COLUMNS = {
    "bake.product": {"product_id": "text", "product_class": "text", "kg_per_piece": "numeric"},
    "bake.recipe_line": {"parent_id": "text", "child_id": "text", "line_no": "integer", "qty": "numeric"},
    "bake.customer": {"customer_id": "text", "city": "text", "joined_on": "date"},
    "bake.order_line": {"line_id": "integer", "order_no": "integer", "product_id": "text", "customer_id": "text",
                        "entry_type": "text", "is_gift": "boolean", "pieces": "integer", "amount": "numeric", "cost": "numeric",
                        "unit_price": "numeric", "weight": "double precision", "ordered_at": TIMESTAMPTZ},
    "bake.waste": {"waste_id": "integer", "product_id": "text", "kind": "text", "pieces": "integer", "loss": "numeric",
                   "wasted_on": "date", "logged_at": "timestamp without time zone"},
}
LINE = 'entity = "order_line"\nby = "product_id"\n'
LOOKUP_OPERATORS = {"measure_factor_drop", "measure_divisor_drop"}      # no measure of the bakery has them (test_v0680_lookup.py)
FOLDER = tempfile.mkdtemp(prefix="sxc_t_kinds_")


def tearDownModule():
    shutil.rmtree(FOLDER, True)


class Catalog:
    """What cube_gen asks a server for: the columns of a table, the names of time zones, whether a table exists."""

    def run(self, sql, **params):
        if "information_schema.columns" in sql:
            return [list(row) for row in COLUMNS[f"{params['s']}.{params['t']}"].items()]
        if "pg_timezone_names" in sql:
            return [[name] for name in params["names"] if name != "Asia/Tomsk"]
        if "to_regclass" in sql:
            return [[True]]
        raise AssertionError(sql)


def load(measures: dict, gold: dict | None = None, **more):
    return config.load(bakery.write(Path(tempfile.mkdtemp(dir=FOLDER)), bakery.text(measures, gold or {}, **more)))


def cube_of(entries: dict | str, name: str = "m") -> dict:
    entries = {"m": entries} if isinstance(entries, str) else entries
    model, _notes = cube_gen.generate(load(entries), Catalog())
    return next(c for c in model["cubes"] if c["name"] == f"m_{name}")


class GeneratedSql(unittest.TestCase):
    maxDiff = None
    FROM = 'FROM "bake"."order_line" t WHERE t."product_id" IS NOT NULL'

    def test_average(self):
        cube = cube_of(LINE + 'column = "unit_price"\nagg = "avg"\n')
        self.assertEqual(cube["sql"], f'SELECT t."product_id" AS key, sum(t."unit_price") AS numerator, count(t."unit_price") AS '
                                      f'denominator {self.FROM} GROUP BY t."product_id"')
        self.assertEqual([(m["name"], m["type"], m["sql"]) for m in cube["measures"]],
                         [("value", "number", "COALESCE({numerator}, 0) / NULLIF({denominator}, 0)"),
                          ("numerator", "sum", "{CUBE}.numerator"), ("denominator", "sum", "{CUBE}.denominator")])

    def test_average_of_other_numbers_is_exact(self):
        """A sum over double precision depends on the order of the rows, and an integer quotient would lose its decimals."""
        self.assertIn('sum(t."pieces"::numeric) AS numerator', cube_of(LINE + 'column = "pieces"\nagg = "avg"\n')["sql"])
        self.assertIn('sum(t."weight"::numeric) AS numerator', cube_of(LINE + 'column = "weight"\nagg = "avg"\n')["sql"])

    def test_distinct_count(self):
        cube = cube_of(LINE + 'column = "customer_id"\nagg = "count_distinct"\n')
        self.assertEqual(cube["sql"], f'SELECT DISTINCT t."product_id" AS key, t."customer_id" AS v {self.FROM}')
        self.assertEqual(cube["measures"], [{"name": "value", "sql": "{CUBE}.v", "type": "count_distinct",
                                             "meta": {"sxc_kind": "number"}}])
        self.assertEqual([(d["name"], d.get("primary_key", False), d.get("public", True)) for d in cube["dimensions"]],
                         [("sxc_pk", True, True), ("key", False, True)])

    def test_combine_adds_its_terms_up_per_key(self):
        entries = {"revenue": bakery.MEASURES["revenue"], "loss": bakery.MEASURES["loss"],
                   "m": 'agg = "combine"\nterms = { revenue = 1.5, loss = -1 }\n'}
        self.assertEqual(cube_of(entries)["sql"],
                         f'SELECT key, sum(value) AS value FROM (SELECT t."product_id" AS key, sum(t."amount") * 1.5 AS value {self.FROM} '
                         'AND t."entry_type" NOT IN (\'TRANSFER\') GROUP BY t."product_id" UNION ALL SELECT t."product_id" AS key, '
                         '-sum(t."loss") AS value FROM "bake"."waste" t WHERE t."product_id" IS NOT NULL GROUP BY t."product_id") p '
                         "GROUP BY key")

    def test_a_whole_number_is_exact_before_a_factor(self):
        """1000 times an integer can be more than an integer holds. A factor of 1 or -1 cannot, and numeric and double precision
        need no help: their SQL stays."""
        for column, agg, factor, per_key, per_row in (
                ("pieces", "sum", 1000, 'sum(t."pieces")::numeric * 1000', 't."pieces"::numeric * 1000'),
                ("pieces", "sum", -2, 'sum(t."pieces")::numeric * -2', 't."pieces"::numeric * -2'),
                ("pieces", "sum", 1, 'sum(t."pieces")', 't."pieces"'), ("pieces", "sum", -1, '-sum(t."pieces")', '-t."pieces"'),
                ("line_id", "count", 1000, 'count(t."line_id")::numeric * 1000', 'CASE WHEN t."line_id" IS NULL THEN 0 ELSE 1 END::numeric * 1000'),
                ("amount", "sum", 1000, 'sum(t."amount") * 1000', 't."amount" * 1000'),
                ("weight", "sum", 1000, 'sum(t."weight") * 1000', 't."weight" * 1000')):
            for dated, wanted in ((False, f"{per_key} AS value "), (True, f"{per_row} AS v ")):
                with self.subTest(column=column, agg=agg, factor=factor, dated=dated):
                    part = LINE + f'column = "{column}"\nagg = "{agg}"\n' + ('date_column = "ordered_at"\n' if dated else "")
                    cfg = load({"a": part, "b": part, "m": f'agg = "combine"\nterms = {{ a = {factor}, b = 1 }}\n'})
                    model = cube_gen.generate(cfg, Catalog())[0]
                    self.assertIn(f" {wanted}", next(c for c in model["cubes"] if c["name"] == "m_m")["sql"])
                    self.assertIn(f" {per_row} AS v ", shape_q._rows_of(cfg, cfg.measures["m"], "term", model["types"]))      # the NULL group of V3
                    cast = "::numeric" if "::numeric" in per_key else ""
                    self.assertIn(f" COALESCE(p0, 0){cast} * {factor} + ", shape_q.measure_total_sql(cfg, cfg.measures["m"], model["types"]))

    def test_ratio(self):
        cube = cube_of({"revenue": LINE + 'column = "amount"\nagg = "sum"\n', "lines": LINE + 'column = "line_id"\nagg = "count"\n',
                        "m": 'agg = "ratio"\nnumerator = "revenue"\ndenominator = "lines"\nscale = 0.5\n'})
        self.assertEqual(cube["sql"], 'SELECT key, sum(numerator) AS numerator, sum(denominator) AS denominator FROM (SELECT t."product_id" '
                                      f'AS key, sum(t."amount") AS numerator, NULL::numeric AS denominator {self.FROM} GROUP BY t."product_id" '
                                      f'UNION ALL SELECT t."product_id" AS key, NULL::numeric AS numerator, count(t."line_id") AS denominator '
                                      f'{self.FROM} GROUP BY t."product_id") p GROUP BY key')
        self.assertEqual(cube["measures"][0]["sql"], "COALESCE({numerator}, 0) * 0.5 / NULLIF({denominator}, 0)")

    def test_a_dated_measure_keeps_single_rows_with_their_local_time(self):
        cube = cube_of({"by_day": LINE + 'column = "amount"\nagg = "sum"\ndate_column = "ordered_at"\ntimezone = "Asia/Seoul"\n',
                        "lines": LINE + 'column = "line_id"\nagg = "count"\ndate_column = "ordered_at"\ntimezone = "Asia/Seoul"\n',
                        "m": 'agg = "ratio"\nnumerator = "by_day"\ndenominator = "lines"\n'})
        local = "(date_trunc('milliseconds', t.\"ordered_at\" AT TIME ZONE 'Asia/Seoul') AT TIME ZONE 'UTC') AS ts"
        self.assertEqual(cube["sql"].split(" UNION ALL ")[1],
                         f"SELECT json_build_array('denominator.lines', t.\"line_id\")::text AS sxc_pk, t.\"product_id\" AS key, {local}, "
                         f'NULL::numeric AS numerator, CASE WHEN t."line_id" IS NULL THEN 0 ELSE 1 END AS denominator {self.FROM}')
        self.assertEqual([d["name"] for d in cube["dimensions"]], ["sxc_pk", "key", "ts"])

    def test_filters(self):
        where = cube_of(LINE + 'column = "line_id"\nagg = "count"\nfilter = { is_gift = [true], pieces = [1, 2] }\n'
                        'filter_not = { entry_type = ["TRANSFER", "It\'s"] }\nfilter_range = { amount = { min_exclusive = 0 }, '
                        'unit_price = { min_inclusive = "0.50", max_exclusive = 1e2 } }\n')["sql"].split(" WHERE ")[1].split(" GROUP BY ")[0]
        self.assertEqual(where, 't."product_id" IS NOT NULL AND t."is_gift" IN (true) AND t."pieces" IN (1, 2) AND '
                                't."entry_type" NOT IN (\'TRANSFER\', \'It\'\'s\') AND t."amount" > 0 AND t."unit_price" >= 0.50 AND '
                                't."unit_price" < 100.0')

    def test_a_day_is_all_of_its_moments(self):
        """The four bounds of a day, on a column with a time of day."""
        for bound, day, wanted in (("min_inclusive", "2026-01-31", ">= '2026-01-31 00:00:00 UTC'"),
                                   ("min_exclusive", "2026-01-31", ">= '2026-02-01 00:00:00 UTC'"),
                                   ("max_inclusive", "2026-01-31", "< '2026-02-01 00:00:00 UTC'"),
                                   ("max_exclusive", "2026-01-31", "< '2026-01-31 00:00:00 UTC'")):
            with self.subTest(bound):
                entry = LINE + f'column = "line_id"\nagg = "count"\nfilter_range = {{ ordered_at = {{ {bound} = "{day}" }} }}\n'
                self.assertIn(f't."ordered_at" {wanted}', cube_of(entry)["sql"])
        self.assertIn("< '2026-02-01 00:00:00 Asia/Seoul'", cube_of(bakery.MEASURES["january_sales"])["sql"])

    def test_joins(self):
        """One row per key can be joined one to one; a distinct count has several; single rows with a date are not joined."""
        model, _notes = cube_gen.generate(load(bakery.MEASURES), Catalog())
        joins = {j["name"]: j["relationship"] for j in next(c for c in model["cubes"] if c["name"] == "product")["joins"]}
        dated = {name for name in bakery.MEASURES if "by_day" in name or name == "january_sales"}
        self.assertEqual(set(joins), {f"m_{name}" for name in bakery.MEASURES if name not in dated})
        self.assertEqual({name for name, kind in joins.items() if kind != "one_to_one"}, {"m_customers"})

    def test_the_model_keeps_types_only_for_the_new_kinds(self):
        today = {"m": LINE + 'column = "amount"\nagg = "sum"\nfilter_not = { entry_type = ["TRANSFER"] }\n'}
        self.assertNotIn("types", cube_gen.generate(load(today), Catalog())[0])
        model, _notes = cube_gen.generate(load({**today, "a": LINE + 'column = "pieces"\nagg = "avg"\n'}), Catalog())
        self.assertEqual(model["types"], {"order_line": {"pieces": "integer", "product_id": "text"}})
        self.assertEqual(json.loads(json.dumps(model)), model)


class TypesDoNotFit(unittest.TestCase):
    """What a configuration cannot know and the catalog does. Every message names the measure and what to write."""

    CASES = (
        ('column = "colour"\nagg = "avg"\n', "column 'colour' not found in bake.order_line"),
        ('column = "amount"\nagg = "sum"\nfilter_not = { colour = ["red"] }\n', "column 'colour' not found in bake.order_line"),
        ('column = "entry_type"\nagg = "avg"\n', 'agg = "avg" needs a numeric column, and entry_type has the type text'),
        ('column = "amount"\nagg = "sum"\nfilter = { entry_type = [true] }\n', "filter needs a boolean column for true and false"),
        ('column = "amount"\nagg = "sum"\nfilter_not = { amount = [false] }\n', "filter_not needs a boolean column for true and false"),
        ('column = "amount"\nagg = "sum"\nfilter_range = { entry_type = { min_inclusive = 1 } }\n',
         "filter_range.entry_type needs a numeric column for a number, and entry_type has the type text"),
        ('column = "amount"\nagg = "sum"\nfilter_range = { cost = { min_inclusive = "2026-01-01" } }\n',
         "filter_range.cost needs a date or timestamp column for a day, and cost has the type numeric"),
    )

    def refusal(self, measures: dict) -> str:
        with self.assertRaises(ValueError) as caught:
            cube_gen.generate(load(measures), Catalog())
        message = stage_cube.config_message(caught.exception)
        self.assertTrue(message.startswith("crosscheck.toml [measures.m]: "), message)
        return message

    def test_each_refusal_names_the_measure(self):
        for entry, wanted in self.CASES:
            with self.subTest(wanted):
                self.assertIn(f"[measures.m]: {wanted}", self.refusal({"m": LINE + entry}))

    def test_a_distinct_count_of_another_type(self):
        """The columns view of the catalog calls every enum and every type of an extension USER-DEFINED, and every array ARRAY."""
        real = {"grade": "bake.grade", "code": "citext", "tags": "text[]"}
        run = Catalog.run

        def answer(catalog, sql, **params):
            return [[real[params["c"]]]] if "format_type" in sql else run(catalog, sql, **params)
        needs = 'agg = "count_distinct" needs a column with text, numbers, dates, timestamps or booleans, and '
        view = " in a view and name the view as the table of the entity"
        lines = {**COLUMNS["bake.order_line"], "grade": "USER-DEFINED", "code": "USER-DEFINED", "tags": "ARRAY", "price": "money"}
        with mock.patch.object(Catalog, "run", answer), mock.patch.dict(COLUMNS, {"bake.order_line": lines}):
            for column, said in (("grade", "bake.grade. Cast it to text"), ("tags", "text[]. Cast it to text"), ("price", "money. Cast it to text"),
                                 ("code", "citext. Cast it to text in one spelling, for example lower(code::text),")):
                with self.subTest(column):
                    self.assertIn(f"[measures.m]: {needs}{column} has the type {said}{view} (",
                                  self.refusal({"m": LINE + f'column = "{column}"\nagg = "count_distinct"\n'}))
            self.assertIn("grade has the type bake.grade (", self.refusal({"m": LINE + 'column = "grade"\nagg = "avg"\n'}))
            cube_gen.generate(load({"m": LINE + 'column = "customer_id"\nagg = "count_distinct"\n'}), Catalog())

    def test_timezone(self):
        waste = 'entity = "waste"\nby = "product_id"\ncolumn = "pieces"\nagg = "sum"\ntimezone = "Asia/Seoul"\n'
        for column, kind in (("wasted_on", "date"), ("logged_at", "timestamp without time zone")):
            message = self.refusal({"m": waste + f'date_column = "{column}"\n'})
            self.assertIn("[measures.m]: timezone needs a date_column of type timestamp with time zone", message)
            self.assertIn(f"{column} has the type {kind}", message)
            self.assertIn("remove timezone", message)
        entry = LINE + 'column = "amount"\nagg = "sum"\ndate_column = "ordered_at"\ntimezone = "Asia/Tomsk"\n'
        self.assertIn("[measures.m]: PostgreSQL knows no timezone Asia/Tomsk", self.refusal({"m": entry}))

    def test_parts(self):
        lines = LINE + 'column = "line_id"\nagg = "count"\n'
        by_number = 'entity = "order_line"\nby = "order_no"\ncolumn = "amount"\nagg = "sum"\n'
        message = self.refusal({"lines": lines, "orders": by_number, "m": 'agg = "ratio"\nnumerator = "orders"\ndenominator = "lines"\n'})
        self.assertIn("[measures.m]: the keys of its measures have different types (orders: number, lines: string)", message)
        text = LINE + 'column = "customer_id"\nagg = "sum"\n'
        message = self.refusal({"lines": lines, "names": text, "m": 'agg = "combine"\nterms = { lines = 1, names = 1 }\n'})
        self.assertIn("[measures.m]: measures.names sums a column that is not numeric", message)

    def test_the_right_configuration_is_accepted(self):
        model, notes = cube_gen.generate(load(bakery.MEASURES, bakery.GOLD), Catalog())
        self.assertEqual(notes, [])
        self.assertEqual({c["name"] for c in model["cubes"] if c["name"].startswith("m_")}, {f"m_{name}" for name in bakery.MEASURES})


UTC, SEOUL = datetime.timezone.utc, datetime.timezone(datetime.timedelta(hours=9))


class SameValues(unittest.TestCase):
    """What verify, expect and check-model count as the same value of a gold query and of Cube."""

    def compared(self, gold_rows, cube_rows, decimals=None, kinds=None, zero=()):
        gold = config.Gold("g", "g.sql", ["k"], {}, {"k": "product.product_id", "v": "m_x.value"}, zero_if_null=list(zero),
                           decimals=decimals or {})
        found = compare.compare_rows(gold, [{"k": "a", "v": v} for v in gold_rows], [{"k": "a", "v": v} for v in cube_rows],
                                     {"k": "string", "v": "number"} if kinds is None else kinds)
        return compare.status(found), found

    def test_half_a_unit_of_the_last_decimal_is_the_same(self):
        """The gold SQL rounds 12.345 to 12.35 (or 12.34 with another rule): both are half a unit away."""
        for shown, value, decimals, wanted in (
                ("12.35", "12.345", 2, "pass"), ("12.34", "12.345", 2, "pass"), ("12.35", "12.3449999", 2, "fail"),
                ("12.34", "12.3450001", 2, "fail"), ("-12.35", "-12.345", 2, "pass"), ("-12.35", "-12.3449", 2, "fail"),
                ("12.34", "12.346", 2, "fail"), ("12", "12.5", 0, "pass"), ("12", "12.51", 0, "fail"), ("0.33", "0.3333333333", 2, "pass"),
                (Decimal("0.0"), "0.05", 1, "pass"), (None, "0.001", 2, "fail"), ("0.00", None, 2, "fail"), ("12.35", "12.35", 2, "pass")):
            with self.subTest(gold=shown, cube=value, decimals=decimals):
                self.assertEqual(self.compared([shown], [value], {"v": decimals})[0], wanted)

    def test_the_last_digits_of_a_division_do_not_decide(self):
        """20, 20 and 23 minutes are 1.05 hours. Divided per row they add up to 1.04999999999999999999, which is as near to 1.1."""
        for shown, value, decimals, wanted in (
                ("1.1", "1.04999999999999999999", 1, "pass"), ("1.1", "1.05", 1, "pass"), ("1.0", "1.05", 1, "pass"),
                ("1.0", "1.05000000000000000001", 1, "pass"), ("1.1", "1.0499", 1, "fail"), ("1.0", "1.0501", 1, "fail"),
                ("1.1", "1.04999999999999999999", None, "fail"), ("1.05", "1.04999999999999999999", None, "fail"),
                ("12.35", "12.3449999999999999", 2, "pass"), ("12.35", "12.344999", 2, "fail"), ("-1.1", "-1.04999999999999999999", 1, "pass")):
            with self.subTest(gold=shown, cube=value, decimals=decimals):
                self.assertEqual(self.compared([shown], [value], {} if decimals is None else {"v": decimals})[0], wanted)

    def test_a_difference_of_one_unit_is_found_at_every_size(self):
        """The allowance is a millionth of a unit whatever the size of the numbers is: it never grows with them."""
        for decimals in range(21):
            unit = Decimal(1).scaleb(-decimals)
            for size in ("0", "7", "1234567", "9" * 30):
                value = Decimal(size + "." + "3" * decimals) if decimals else Decimal(size)
                for part, wanted in (("1", False), ("0.6", False), ("0.500002", False), ("0.5000005", True), ("0.5", True), ("0.4", True)):
                    with localcontext(prec=100):                       # the default of 28 digits would round the numbers of this test
                        pairs = [(sign * value, sign * value + way * unit * Decimal(part)) for sign in (1, -1) for way in (1, -1)]
                    for gold, cube in pairs:
                        self.assertEqual(canon.same(gold, cube, "number", decimals), wanted, (decimals, size, part))

    def test_a_value_inside_the_allowance_shows_nothing(self):
        """What agrees with 0 cannot show a mistake, so gold_values may not count it."""
        self.assertEqual(self.compared(["0.05000000000000000001"], ["0"], {"v": 1})[0], "pass")
        self.assertEqual(self.compared(["0.05000000000000000001"], ["0"], {"v": 1})[1]["value_rows"]["v"], 0)
        self.assertEqual(self.compared(["0.0501"], ["0.0501"], {"v": 1})[1]["value_rows"]["v"], 1)

    def test_every_other_column_is_exact(self):
        self.assertEqual(self.compared(["12.35"], ["12.345"])[0], "fail")
        self.assertEqual(self.compared(["12.350"], ["12.35"])[0], "pass")
        self.assertFalse(canon.same("12.35", "12.350000001", "number"))

    def test_a_null_that_the_gold_sql_shows_as_zero(self):
        self.assertEqual(self.compared(["0.00"], [None], {"v": 2}, zero=["v"])[0], "pass")
        self.assertEqual(self.compared(["0.01"], [None], {"v": 2}, zero=["v"])[0], "fail")

    def test_a_value_that_rounds_to_zero_shows_nothing(self):
        """gold_values asks whether a query showed a value of the measure. 0.00 for 0.004 does not."""
        self.assertEqual(self.compared(["0.00"], ["0.004"], {"v": 2}, zero=["v"])[1]["value_rows"]["v"], 0)
        self.assertEqual(self.compared(["0.004"], ["0.004"], zero=["v"])[1]["value_rows"]["v"], 1)

    def test_one_line_per_rounded_column(self):
        gold = load(bakery.MEASURES, bakery.GOLD).gold
        self.assertEqual(compare.decimals_lines(gold[0]), ["gold:margin margin_pct: compared to 2 decimals"])
        self.assertEqual(compare.decimals_lines(config.Gold("g", "g.sql", ["k"], {}, {}, decimals={"v": 1})),
                         ["gold:g v: compared to 1 decimal"])
        self.assertEqual(sum(len(compare.decimals_lines(g)) for g in gold), 8)

    def periods(self, name: str, value):
        """The value of the period column of a gold query of the bakery, in the form that Cube gives a period."""
        cfg = load(bakery.MEASURES, bakery.GOLD)
        gold = next(g for g in cfg.gold if g.id == name)
        return canon.canon(compare.read_times(cfg, gold, [{"product_id": "a", "period": value, "shown": 1}])[0]["period"], "time")

    def test_a_period_is_a_date_a_timestamp_or_a_moment(self):
        """date_trunc('month', ...) of a date, of a local time and of a moment name the same month."""
        february = canon.canon("2026-02-01T00:00:00.000", "time")
        for value in (datetime.date(2026, 2, 1), datetime.datetime(2026, 2, 1), datetime.datetime(2026, 2, 1, tzinfo=SEOUL),
                      datetime.datetime(2026, 1, 31, 15, tzinfo=UTC), "2026-02", "2026-02-01"):
            with self.subTest(value=value):
                self.assertEqual(self.periods("month_sales", value), february)
        self.assertEqual(self.periods("month_waste", datetime.datetime(2026, 2, 1, tzinfo=UTC)), february)

    def test_a_day_inside_the_period_is_no_period(self):
        february = canon.canon("2026-02-01T00:00:00.000", "time")
        for value in (datetime.date(2026, 2, 2), datetime.datetime(2026, 2, 1, tzinfo=UTC), datetime.datetime(2026, 1, 31), "february"):
            with self.subTest(value=value):
                self.assertNotEqual(self.periods("month_sales", value), february)

    def test_a_week_starts_on_monday(self):
        self.assertEqual(self.periods("week_sales", datetime.date(2026, 2, 2)), canon.canon("2026-02-02T00:00:00.000", "time"))
        self.assertEqual(datetime.date(2026, 2, 2).isoweekday(), 1)


class Answers:
    """A connection and a Cube at once: the SQL value of a measure, and what Cube answers for its member."""

    def __init__(self, sql_value, cube_value):
        self.sql_value, self.cube_value, self.asked = sql_value, cube_value, []

    def run(self, sql, **_params):
        if not sql.startswith(("SELECT", "WITH")):
            return []
        self.asked.append(sql)
        return [[self.sql_value]]

    def load(self, query):
        return [{member: self.cube_value for member in query["measures"]}]


class Totals(unittest.TestCase):
    """V3 total: SQL that is written from the configuration against the total that Cube answers."""
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.cfg = load(bakery.MEASURES, bakery.GOLD)
        cls.model = cube_gen.generate(cls.cfg, Catalog())[0]
        cls.tests = {t["measure"]: t for t in shape_q.tests(cls.cfg, cls.model) if t["kind"] == "total" and "measure" in t}

    def judged(self, measure, sql_value, cube_value):
        answers = Answers(sql_value, cube_value)
        return shape_q.run_test(answers, answers, self.cfg, self.model, self.tests[measure])[0]

    def test_a_moment_is_compared_as_a_moment(self):
        """N4: Cube shows 13:00 as text and PostgreSQL as a datetime; without the type of the member the two were text."""
        noon = datetime.datetime(2026, 1, 1, 13, 0)
        for measure, sql_value, cube_value, wanted in (
                ("first_waste", noon, "2026-01-01T13:00:00.000", "pass"),
                ("first_waste", datetime.datetime(2026, 1, 1), "2026-01-01T00:00:00.000", "pass"),
                ("last_order", noon.replace(tzinfo=UTC), "2026-01-01T13:00:00.000", "pass"),
                ("last_order", datetime.datetime(2026, 1, 1, 22, 0, tzinfo=SEOUL), "2026-01-01T13:00:00.000", "pass"),
                ("first_waste", noon, "2026-01-01T13:00:01.000", "fail"),
                ("last_order", datetime.datetime(2026, 1, 1, 13, 0, tzinfo=SEOUL), "2026-01-01T13:00:00.000", "fail"),
                ("first_waste", noon, None, "fail"), ("first_waste", None, None, "pass")):
            with self.subTest(measure=measure, sql=sql_value, cube=cube_value):
                self.assertEqual(self.judged(measure, sql_value, cube_value), wanted)

    def test_a_quotient_may_end_in_other_digits(self):
        """PostgreSQL gives 1/3 sixteen or twenty digits, depending on how the division is written."""
        for measure in ("margin_pct", "avg_price"):
            for sql_value, cube_value, wanted in (
                    (Decimal("33.33333333333333333333"), "33.3333333333333333", "pass"), (Decimal("-0.3333333333333333"), "-0.33333333333333333333", "pass"),
                    (Decimal("33.3333333"), "33.3333334", "fail"), (Decimal("1000000001"), "1000000000", "pass"),
                    (Decimal("100000001"), "100000000", "fail"), (None, "0", "fail"), (None, None, "pass"), (Decimal(0), "0.0000", "pass"),
                    (Decimal(0), "0.0000000000000001", "fail")):
                with self.subTest(measure=measure, sql=sql_value, cube=cube_value):
                    self.assertEqual(self.judged(measure, sql_value, cube_value), wanted)

    def test_every_other_total_is_exact(self):
        for measure in ("revenue", "profit", "customers", "paid_lines", "sales_by_day", "profit_by_day"):
            with self.subTest(measure):
                self.assertEqual(self.judged(measure, Decimal("1000000001"), "1000000001.00"), "pass")
                self.assertEqual(self.judged(measure, Decimal("1000000001"), "1000000000"), "fail")

    def total(self, name):
        return shape_q.measure_total_sql(self.cfg, self.cfg.measures[name], self.model["types"])

    def test_the_sql_is_the_definition_in_the_configuration(self):
        lines = 'FROM "bake"."order_line" t WHERE t."product_id" IS NOT NULL'
        self.assertEqual(self.total("avg_price"), f'SELECT avg(t."unit_price") {lines}')
        self.assertEqual(self.total("customers"), f'SELECT count(DISTINCT t."customer_id") {lines} AND t."entry_type" IN (\'SALE\')')
        loss = '(SELECT sum(t."loss") FROM "bake"."waste" t WHERE t."product_id" IS NOT NULL)'
        sums = [f'(SELECT sum(t."{column}") {lines} AND t."entry_type" NOT IN (\'TRANSFER\'))' for column in ("amount", "cost")]
        self.assertEqual(self.total("profit"),
                         "SELECT CASE WHEN COALESCE(p0, p1, p2) IS NOT NULL THEN COALESCE(p0, 0) * 1 + COALESCE(p1, 0) * -1 + "
                         f"COALESCE(p2, 0) * -1 END FROM (SELECT {sums[0]} AS p0, {sums[1]} AS p1, {loss} AS p2) parts")
        self.assertEqual(self.total("margin_pct"),
                         "SELECT (COALESCE(p0, 0)::numeric * 1 + COALESCE(p1, 0)::numeric * -1 + COALESCE(p2, 0)::numeric * -1) * 100 / "
                         f"NULLIF(COALESCE(p3, 0)::numeric * 1, 0) FROM (SELECT {sums[0]} AS p0, {sums[1]} AS p1, {loss} AS p2, "
                         f"{sums[0]} AS p3) parts")

    def test_what_adds_up_is_added_up_and_the_rest_is_named(self):
        found = {}
        for t in shape_q.tests(self.cfg, self.model):
            if t["kind"] == "additive" and t["measure"].startswith("m_"):
                found.setdefault(t["measure"], set()).add(t["dimension"])
        both = {"product.product_class", "made_from_ancestor.product_class", "made_from_descendant.product_class"}
        self.assertEqual({m for m, dims in found.items() if m.startswith(("m_margin_pct", "m_profit", "m_avg", "m_gift"))},
                         {"m_profit.value", "m_margin_pct.numerator", "m_margin_pct.denominator", "m_avg_price.numerator",
                          "m_avg_price.denominator", "m_gift_share.numerator", "m_gift_share.denominator", "m_gifts.value"})
        self.assertLessEqual(found["m_margin_pct.numerator"], both)
        lines = shape_q.not_applicable(self.cfg, self.model)
        self.assertEqual([line for line in lines if "m_" in line and "do not add up" in line],
                         ["v3:additive:m_margin_pct.value, m_avg_price.value, m_customers.value, m_gift_share.value: not applicable: the "
                          "groups of an average, a ratio or a distinct count do not add up to its total; the numerators and denominators "
                          "of averages and ratios are checked instead"])

    def test_a_configuration_with_the_kinds_of_today_gets_no_line(self):
        cfg = load({name: bakery.MEASURES[name] for name in ("weight", "sales", "last_order", "waste_by_day")})
        model = cube_gen.generate(cfg, Catalog())[0]
        self.assertFalse([line for line in shape_q.not_applicable(cfg, model) if "do not add up" in line])
        self.assertFalse([t for t in shape_q.tests(cfg, model) if "types" in t])
        only = load({"customers": bakery.MEASURES["customers"]})
        line = [x for x in shape_q.not_applicable(only, cube_gen.generate(only, Catalog())[0]) if "do not add up" in x]
        self.assertTrue(line[0].endswith("do not add up to its total"), line)


class Mutants(unittest.TestCase):
    """Every part of a new kind that a person can get wrong has a mutant, and a run without it says so."""
    TARGETS = {
        "measure_average_of_averages": ["margin_pct", "avg_price", "gift_share", "margin_by_day", "price_by_day"],
        "measure_average_counts_nulls": ["avg_price", "price_by_day"],
        "measure_distinct_to_count": ["customers", "customers_by_day"],
        "measure_parts_swap": ["margin_pct", "gift_share", "margin_by_day"],
        "measure_scale_drop": ["margin_pct", "margin_by_day"],
        "measure_part_filter_drop": ["profit.revenue", "profit.cost", "margin_pct.numerator", "margin_pct.denominator",
                                     "gift_share.numerator", "gift_share.denominator", "profit_by_day.sales_by_day",
                                     "profit_by_day.cost_by_day", "margin_by_day.numerator", "margin_by_day.denominator"],
        "measure_term_drop": ["profit.revenue", "profit.cost", "profit.loss", "profit_by_day.sales_by_day", "profit_by_day.cost_by_day"],
        "measure_term_sign": ["profit.revenue", "profit.cost", "profit.loss", "profit_by_day.sales_by_day", "profit_by_day.cost_by_day"],
        "measure_filter_not_drop": ["revenue.entry_type", "cost.entry_type", "paid_lines.entry_type", "sales_by_day.entry_type",
                                    "cost_by_day.entry_type"],
        "measure_range_drop": ["paid_lines.amount", "mid_price_lines.unit_price", "january_waste.wasted_on", "january_sales.ordered_at"],
        "measure_range_edge": ["paid_lines.amount.min_exclusive", "mid_price_lines.unit_price.min_inclusive",
                               "mid_price_lines.unit_price.max_exclusive", "january_waste.wasted_on.min_inclusive",
                               "january_waste.wasted_on.max_inclusive", "january_sales.ordered_at.min_inclusive",
                               "january_sales.ordered_at.max_inclusive"],
        "dated_days_in_utc": ["sales_by_day", "cost_by_day", "profit_by_day", "margin_by_day", "price_by_day", "customers_by_day",
                              "january_sales"],
    }

    @classmethod
    def setUpClass(cls):
        cls.cfg = load(bakery.MEASURES, bakery.GOLD)
        cls.model = cube_gen.generate(cls.cfg, Catalog())[0]
        cls.before = json.dumps(cls.model)
        cls.mutants = mutate.operators(cls.cfg, cls.model)

    def test_every_setting_has_its_mutants(self):
        found = {}
        for m in self.mutants:
            if m.operator in evidence.KIND_OPERATORS:
                found.setdefault(m.operator, []).append(m.target)
        self.assertEqual(found, self.TARGETS)
        self.assertEqual(set(found), set(evidence.KIND_OPERATORS) - LOOKUP_OPERATORS)
        self.assertEqual([(m.operator, m.target) for m in self.mutants], evidence.operator_targets(self.cfg))

    def test_a_mutant_changes_the_cube_of_its_measure_only(self):
        self.assertEqual(json.dumps(self.model), self.before)
        for m in self.mutants:
            if m.operator not in evidence.KIND_OPERATORS:
                continue
            with self.subTest(operator=m.operator, target=m.target):
                cube = f"m_{m.target.partition('.')[0]}"
                old, new = ({c["name"]: c for c in model["cubes"]} for model in (self.model, m.model))
                changed = {name for name in old if json.dumps(old[name]) != json.dumps(new[name])}
                joined = {"product"} if m.operator == "measure_distinct_to_count" and cube == "m_customers" else set()
                self.assertLessEqual({cube}, changed)
                self.assertLessEqual(changed, {cube} | joined)
                self.assertEqual(m.config_ref, f"measures.{cube[2:]}")
                self.assertTrue(m.witness_sql.startswith(("SELECT", "WITH")))
                self.assertTrue(evidence.operator_facet(self.cfg, m.operator, m.target).endswith("]"))

    def cube(self, operator, target):
        mutant = next(m for m in self.mutants if (m.operator, m.target) == (operator, target))
        return next(c for c in mutant.model["cubes"] if c["name"] == f"m_{target.partition('.')[0]}")

    def test_what_the_mutants_say(self):
        value = {m["name"]: m for m in self.cube("measure_scale_drop", "margin_pct")["measures"]}["value"]
        self.assertEqual(value["sql"], "COALESCE({numerator}, 0) / NULLIF({denominator}, 0)")
        value = self.cube("measure_average_of_averages", "avg_price")["measures"][0]
        self.assertEqual((value["type"], value["sql"]), ("avg", "COALESCE({CUBE}.numerator, 0) / NULLIF({CUBE}.denominator, 0)"))
        self.assertIn('count(*) AS denominator', self.cube("measure_average_counts_nulls", "avg_price")["sql"])
        self.assertEqual(self.cube("measure_distinct_to_count", "customers")["measures"][0]["type"], "sum")
        self.assertIn('t."amount" >= 0', self.cube("measure_range_edge", "paid_lines.amount.min_exclusive")["sql"])
        self.assertIn("< '2026-01-31 00:00:00 UTC'", self.cube("measure_range_edge", "january_waste.wasted_on.max_inclusive")["sql"])
        self.assertNotIn("TRANSFER", self.cube("measure_part_filter_drop", "margin_pct.denominator")["sql"].split("UNION ALL")[-1])
        self.assertIn('sum(t."cost") AS value', self.cube("measure_term_sign", "profit.cost")["sql"])
        self.assertNotIn("cost", self.cube("measure_term_drop", "profit.cost")["sql"])
        self.assertNotIn("Asia/Seoul", self.cube("dated_days_in_utc", "sales_by_day")["sql"])

    def test_the_operators_of_a_run_follow_from_the_configuration(self):
        today = load({name: bakery.MEASURES[name] for name in ("weight", "sales", "last_order", "waste_by_day")})
        self.assertEqual(evidence.catalogue(today), evidence.MUTATION_OPERATORS)
        self.assertEqual(mutate.selected(today), mutate.OPERATORS)
        self.assertEqual(evidence.catalogue(self.cfg), (*evidence.MUTATION_OPERATORS, *(op for op in evidence.KIND_OPERATORS
                                                                                        if op not in LOOKUP_OPERATORS)))
        self.assertEqual(mutate.left_out(self.cfg), [])
        fewer = load(bakery.MEASURES, bakery.GOLD, verify='mutation_operators = ["measure_filter_drop", "measure_term_sign"]\n')
        self.assertEqual(mutate.selected(fewer), ("measure_filter_drop", "measure_term_sign"))
        self.assertEqual(len(mutate.left_out(fewer)), 19)

    def test_an_operator_that_no_measure_has(self):
        cfg = load({"sales": bakery.MEASURES["sales"]}, verify='mutation_operators = ["measure_filter_drop", "measure_term_sign"]\n')
        with self.assertRaises(StageError) as caught:
            mutate.selected(cfg)
        self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
        self.assertEqual(str(caught.exception), "crosscheck.toml [verify.mutation_operators]: no measure of this configuration has what "
                                                "measure_term_sign changes; leave it out")

    def test_what_has_no_mutant_is_said(self):
        """Which other column could be meant is not known, so no mutant reads one."""
        self.assertEqual(mutate.column_note(self.cfg),
                         "v4: no mutant reads another column, because which one could be meant is not known: only a gold query that "
                         "compares measures.avg_price, measures.customers, measures.price_by_day, measures.customers_by_day shows a "
                         "wrong one")
        self.assertEqual(mutate.column_note(load({"sales": bakery.MEASURES["sales"]})), "")


class EndsOfTheCalendar(unittest.TestCase):
    """9999-12-31 stands for "still valid" in many tables and 0001-01-01 for "always". Python knows no day beyond them."""

    @staticmethod
    def until(bound: str, day: str):
        return load({"m": LINE + f'column = "line_id"\nagg = "count"\nfilter_range = {{ ordered_at = {{ {bound} = "{day}" }} }}\n'})

    def test_the_other_edge_of_the_last_day(self):
        """The mutant of a bound can name the day after the bound."""
        for bound, day, wanted in (("min_inclusive", "9999-12-31", ">= '10000-01-01 00:00:00 UTC'"),
                                   ("max_exclusive", "9999-12-31", "< '10000-01-01 00:00:00 UTC'"),
                                   ("min_inclusive", "9999-12-30", ">= '9999-12-31 00:00:00 UTC'"),
                                   ("max_exclusive", "9999-12-30", "< '9999-12-31 00:00:00 UTC'")):
            with self.subTest(bound=bound, day=day):
                cfg = self.until(bound, day)
                mutant = next(m for m in mutate.operators(cfg, cube_gen.generate(cfg, Catalog())[0]) if m.operator == "measure_range_edge")
                self.assertIn(f't."ordered_at" {wanted}', next(c for c in mutant.model["cubes"] if c["name"] == "m_m")["sql"])

    def test_the_plan_of_constant_sensitivity(self):
        """Its synthetic values lie one day before and up to two days after a day of the configuration."""
        for day in ("9999-12-31", "9999-12-30", "0001-01-01", "2026-01-31"):
            for place in ("filter_range", "expect"):
                with self.subTest(day=day, place=place):
                    cfg = self.until("min_inclusive", day if place == "filter_range" else "2026-01-31")
                    if place == "expect":
                        shown = [SimpleNamespace(params={"until": datetime.date.fromisoformat(day)})]
                        gold = config.Gold("g", "g.sql", ["k"], {}, {"k": "product.product_id"}, expect=shown)
                        cfg = dataclasses.replace(cfg, gold=[gold])
                    plan = constant_sensitivity.sensitivity_plan(cfg, 4)["constants"]
                    self.assertEqual([len({case["value_digest"] for case in c["cases"]}) for c in plan], [4] * len(plan))
                    found = {c["config_ref"].partition(".")[0]: (c["value"], c["mutated"]) for c in constant_sensitivity.extract_constants(cfg)}
                    after = {"9999-12-31": "10000-01-01", "9999-12-30": "9999-12-31", "0001-01-01": "0001-01-02", "2026-01-31": "2026-02-01"}
                    self.assertEqual(found["gold[g]" if place == "expect" else "measures"], (day, after[day]))


class Facets(unittest.TestCase):
    """What an authored gold query has to show about a measure: its value and every setting that the value depends on."""

    def facets(self, *names):
        cfg = load({name: bakery.MEASURES[name] for name in names})
        return [f.id for f in evidence.facets(cfg) if f.element == f"measures.{names[-1]}"]

    def test_every_setting_is_a_facet(self):
        self.assertEqual(self.facets("revenue", "cost", "loss", "profit", "margin_pct"),
                         ["m_margin_pct.value", "m_margin_pct.value[ratio]", "m_margin_pct.value[scale]", "m_margin_pct.value[numerator]",
                          "m_margin_pct.value[denominator]", "product+m_margin_pct"])
        self.assertEqual(self.facets("revenue", "cost", "loss", "profit"),
                         ["m_profit.value", "m_profit.value[revenue]", "m_profit.value[cost]", "m_profit.value[loss]",
                          "made_from_closure+m_profit", "product+m_profit"])
        self.assertEqual(self.facets("customers"),
                         ["m_customers.value", "m_customers.value[count_distinct]", "m_customers.value[filter]", "product+m_customers"])
        self.assertEqual(self.facets("paid_lines"),
                         ["m_paid_lines.value", "m_paid_lines.value[filter_not.entry_type]", "m_paid_lines.value[filter_range.amount]",
                          "product+m_paid_lines"])
        self.assertEqual(self.facets("price_by_day"),
                         ["m_price_by_day.value", "m_price_by_day.value[avg]", "m_price_by_day.ts[timezone]", "m_price_by_day.ts"])

    def test_the_facets_of_today_stay(self):
        self.assertEqual(self.facets("sales"), ["m_sales.value", "product+m_sales"])
        self.assertEqual(self.facets("waste_by_day"), ["m_waste_by_day.value", "m_waste_by_day.ts"])

    def test_an_accepted_gap_can_name_a_setting(self):
        cfg = load(bakery.MEASURES, bakery.GOLD, verify='accepted_gaps = ["m_margin_pct.value[scale]", "m_sales_by_day.ts[timezone]", '
                                                        '"v4:measure_range_edge:paid_lines.amount.min_exclusive"]\n')
        self.assertLessEqual(set(cfg.verify.accepted_gaps), evidence.accepted_names(cfg))

    def test_every_operator_has_a_remedy_that_names_the_measure(self):
        for operator in evidence.KIND_OPERATORS:
            text = evidence.remedy(operator, "paid_lines.amount.min_exclusive")
            self.assertTrue(text == evidence.GENERIC_REMEDY or "measures.paid_lines" in text and "amount" not in text, text)

    def test_a_shorter_list_of_operators_is_said(self):
        recorded = {"operators_selected": 2, "operators_not_selected": [op for op in evidence.MUTATION_OPERATORS if op != "measure_filter_drop"],
                    "operators_of_kinds": ["measure_term_sign"], "generated_only": [], **{b: 0 for b in evidence.MUTANT_BUCKETS}}
        self.assertEqual(evidence._mutation(recorded)["operators_of_kinds"], ["measure_term_sign"])
        for broken in ({"operators_of_kinds": ["measure_filter_drop"]}, {"operators_of_kinds": ["x"]}, {"operators_of_kinds": "x"},
                       {"operators_of_kinds": []}, {"operators_of_kinds": ["measure_term_sign", "measure_term_sign"]}, {"operators_selected": 3}):
            self.assertIsNone(evidence._mutation({**recorded, **broken}), broken)


class Rows:
    """The catalog and the counts that measure_checks asks for. counts: measure -> counts of its text filters, or an error."""

    def __init__(self, *counts):
        self.counts, self.asked = list(counts), []

    def run(self, sql, **params):
        if "information_schema.columns" in sql:
            return Catalog().run(sql, **params)
        if not sql.startswith("SELECT count(*)"):
            return []
        self.asked.append(sql)
        answer = self.counts.pop(0) if self.counts else [0] * sql.count("FILTER")
        if isinstance(answer, Exception):
            raise answer
        return [answer]

    def close(self):
        pass


class LinesOfCube(unittest.TestCase):
    def said(self, *names, counts=(), entries=None):
        self.rows, res = Rows(*counts), Result("cube")
        with mock.patch.object(db, "connect", return_value=self.rows):
            measure_checks.run(load(entries or {name: bakery.MEASURES[name] for name in names}), res)
        return res

    def test_values_of_floating_point_numbers(self):
        """N9: weight is double precision, amount is numeric. An average is calculated in numeric, and a count has no such digits."""
        named = {f"{agg}_weight": LINE + f'column = "weight"\nagg = "{agg}"\n' for agg in ("sum", "min", "max")}
        others = {f"{agg}_{column}": LINE + f'column = "{column}"\nagg = "{agg}"\n' for agg, column in
                  (("avg", "weight"), ("count", "weight"), ("count_distinct", "weight"), ("sum", "amount"), ("max", "amount"))}
        self.assertEqual(self.said(entries={**named, **others}).not_proven,
                         [f"measures.sum_weight, measures.min_weight, measures.max_weight: {measure_checks.FLOAT_NOTE}"])
        self.assertTrue(measure_checks.FLOAT_NOTE.startswith("a sum, minimum or maximum over real or double precision "))
        self.assertIn("Cast the column to numeric in a view", measure_checks.FLOAT_NOTE)
        self.assertEqual(self.said(entries=others).not_proven, [])

    def test_days_in_utc(self):
        dated = {name: LINE + 'column = "amount"\nagg = "sum"\ndate_column = "ordered_at"\n' + more for name, more in
                 (("by_utc_day", ""), ("by_day", 'timezone = "Asia/Seoul"\n'))}
        january = LINE + 'column = "amount"\nagg = "sum"\nfilter_range = { ordered_at = { min_inclusive = "2026-01-01" } }\n'
        self.assertEqual(self.said(entries={**dated, "january": january}).not_proven,
                         [f"measures.by_utc_day, measures.january: {measure_checks.UTC_NOTE}"])
        self.assertEqual(self.said("january_sales", "waste_by_day", "first_waste", "last_order").not_proven, [])

    def test_no_other_spelling_is_one_line_for_the_run(self):
        """ALT-1: on clean data filter and filter_normalized select the same rows, so nothing shows which one is right."""
        res = self.said("revenue", "customers", "paid_lines", "sales", "loss")
        self.assertEqual((res.checks, res.not_proven), ([], [measure_checks.SPELLING_NOTE]))
        self.assertEqual(len(self.rows.asked), 4)
        self.assertEqual(self.said("loss", "january_waste").not_proven, [])

    def test_rows_in_another_spelling_are_counted(self):
        res = self.said("revenue", "customers", counts=([0], [7]))
        self.assertEqual([(c.id, c.status, c.config_ref, c.detail) for c in res.checks],
                         [("cube:filter_spelling:customers:entry_type", "pass", "measures.customers.filter.entry_type",
                           {"severity": "warning", "violations": 7})])
        self.assertEqual((res.status, res.not_proven), ("pass", []))
        self.assertEqual([w["violations"] for w in console.warnings({"cube": [vars(c) for c in res.checks]})], [7])

    def test_what_is_counted(self):
        """The capital form of a value as Python and as PostgreSQL write it, the latter also of its small letters."""
        def spelled(*values):
            return f"upper(btrim({name})) IN ({', '.join(form for v in values for form in (repr(v.upper()), f'upper({v!r})', f'upper({v.lower()!r})'))})"

        self.said("paid_lines")
        name = 't."entry_type"'
        self.assertEqual(self.rows.asked, [
            f"SELECT count(*) FILTER (WHERE {spelled('TRANSFER', 'STAFF')} AND NOT {name} IN ('TRANSFER', 'STAFF')) "
            f'FROM "bake"."order_line" t WHERE t."product_id" IS NOT NULL AND t."is_gift" IN (false) AND {name} NOT IN '
            f"('TRANSFER', 'STAFF') AND t.\"amount\" > 0"])
        self.said("sales")
        self.assertEqual(self.rows.asked, [
            f"SELECT count(*) FILTER (WHERE {spelled('SALE')} AND NOT {name} IN ('SALE')) FROM "
            f"\"bake\".\"order_line\" t WHERE t.\"product_id\" IS NOT NULL AND {spelled('SALE')}"])
        self.said(entries={"m": LINE + 'column = "line_id"\nagg = "count"\nfilter = { entry_type = ["Außen"] }\n'})
        self.assertIn(f"{spelled('Außen')} AND NOT {name} IN ('Außen')", self.rows.asked[0])
        self.assertIn("IN ('AUSSEN', upper('Außen'), upper('außen'))", self.rows.asked[0])

    def test_a_count_that_was_not_possible_is_said(self):
        res = self.said("revenue", "customers", counts=(OSError("private text"),))
        self.assertEqual(res.not_proven, ["measures.revenue: other spellings of its filter values were not counted (OSError)",
                                          measure_checks.SPELLING_NOTE])
        self.assertEqual(self.said("revenue", counts=(OSError(),)).not_proven,
                         ["measures.revenue: other spellings of its filter values were not counted (OSError)"])

    def test_the_section_of_the_report(self):
        def section(*ids):
            return "\n".join(console.warnings_md([{"stage": "cube", "id": i, "config_ref": "r", "violations": 1} for i in ids]))
        rule, spelled = "because of `severity", "in another spelling"
        self.assertIn(rule, section("shape:s"))
        self.assertNotIn(spelled, section("shape:s"))
        self.assertIn(spelled, section("cube:filter_spelling:m:c"))
        self.assertNotIn(rule, section("cube:filter_spelling:m:c"))
        both = section("shape:s", "cube:filter_spelling:m:c")
        self.assertTrue(rule in both and spelled in both)


class GoldSettings(unittest.TestCase):
    """What only the model knows about a gold query."""

    def refused(self, **changes) -> str:
        cfg = load(bakery.MEASURES, {"times": {**bakery.GOLD["times"], **changes}})
        with self.assertRaises(StageError) as caught:
            stage_cube.check_kinds(cfg, cube_gen.generate(cfg, Catalog())[0])
        self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
        return str(caught.exception)

    def test_decimals_of_a_time(self):
        self.assertEqual(self.refused(decimals={"last_order": 2}), "crosscheck.toml [gold[0] times]: decimals is for a number, and "
                                                                   "m_last_order.value (last_order) is a time: remove it")

    def test_an_empty_granularity(self):
        """Without the key a time dimension only limits the days. An empty text is not that: Cube refuses it (HTTP 400)."""
        measure, gold = {"sales_by_day": bakery.MEASURES["sales_by_day"]}, bakery.GOLD["window_sales"]
        self.assertNotIn("granularity", gold["cube_query"]["timeDimensions"][0])
        load(measure, {"window_sales": gold})
        cut = {**gold["cube_query"], "timeDimensions": [{**gold["cube_query"]["timeDimensions"][0], "granularity": ""}]}
        with self.assertRaisesRegex(StageError, "granularity must be one of day, week, month, quarter, year"):
            load(measure, {"window_sales": {**gold, "cube_query": cut}})

    def test_the_right_queries_are_accepted(self):
        cfg = load(bakery.MEASURES, bakery.GOLD)
        stage_cube.check_kinds(cfg, cube_gen.generate(cfg, Catalog())[0])
        self.assertEqual(stage_verify._compared(cfg.gold[0]), set(cfg.gold[0].map.values()))


if __name__ == "__main__":
    unittest.main()
