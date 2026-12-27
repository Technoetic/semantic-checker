"""The kinds of measures avg, count_distinct, combine and ratio, the filters filter_not and filter_range and the setting
timezone, without a server: the SQL that the generator writes, the values that count as the same, the mutants and the
evidence. test_measure_kinds_pg.py runs the same configuration with PostgreSQL and Cube.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import bakeryworld as bakery
from semantic_crosscheck import config, cube_gen, stage_cube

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


if __name__ == "__main__":
    unittest.main()
