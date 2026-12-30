"""Measures that read a column of another table by its key (entities.<name>.lookup), without a server: what the configuration
accepts and refuses, the SQL that the model and V3 get, the digests, the mutants and what the other stages say.
test_v0680_lookup_pg.py runs the same shop (lookupworld.py) with PostgreSQL and Cube.
"""

import json
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import lookupworld as world
from semantic_crosscheck import (challenge_contract, compare, config, console, constant_sensitivity, contracts, cube_gen, evidence, expect, measure_checks,
                                 mutate, next_step, node_keys, origin, shape_q, stage_cube, stage_verify)
from bakeryworld import columns_of
from semantic_crosscheck.result import EXIT_CONFIG, Check, Result, StageError
from test_measure_kinds_stages import StageTest
from test_v0670_messages import TypeConn

FOLDER = tempfile.mkdtemp(prefix="sxc_t_lookup_")
TYPES = {f"shop.{name}": dict(column.split(" ", 1) for column in columns.replace("numeric(5,2)", "numeric").replace("numeric(10,2)", "numeric")
                              .replace("numeric(10,3)", "numeric").split(", ")) for name, (columns, _rows) in world.TABLES.items()}
ORDER = 'entity = "order"\nby = "shop_id"\n'
ENTRY = 'entity = "capacity_entry"\nby = "work_center_no"\n'
COUNT = ORDER + 'column = "order_id"\nagg = "count"\n'
RUN = ENTRY + 'column = "run_time"\nagg = "sum"\n'


def tearDownModule():
    shutil.rmtree(FOLDER, True)


class Catalog:
    """What the generator asks a server for: the columns of a table, the names of time zones, whether a table exists."""

    def __init__(self, **types):
        self.types = {**TYPES, **{f"shop.{name}": {**TYPES[f"shop.{name}"], **columns} for name, columns in types.items()}}

    def run(self, sql, **params):
        if "information_schema.columns" in sql:
            return [list(row) for row in self.types[f"{params['s']}.{params['t']}"].items()]
        if "pg_timezone_names" in sql:
            return [[name] for name in params["names"]]
        if "to_regclass" in sql:
            return [[True]]
        raise AssertionError(sql)


def load(measures: dict | str | None = None, gold: dict | None = None, **more):
    """The configuration of the shop with these measures (one entry: measures.m); without arguments the whole shop."""
    measures = {"m": measures} if isinstance(measures, str) else measures
    gold = gold if gold is not None or measures is None else {}
    return config.load(world.write(Path(tempfile.mkdtemp(dir=FOLDER)), world.text(measures, gold, **more)))


def model_of(cfg, **types) -> dict:
    return cube_gen.generate(cfg, Catalog(**types))[0]


def cube_of(measures: dict | str, name: str = "m", **more) -> dict:
    return next(c for c in model_of(load(measures, **more))["cubes"] if c["name"] == f"m_{name}")


class Refusals(unittest.TestCase):
    """Exit 2, the entry and what to write. test_config_refusals.py holds one case per refusal; here are the ones that a person
    is likely to meet, in the words of the shop."""

    def refused(self, *arguments, **more) -> str:
        with self.assertRaises(StageError) as caught:
            load(*arguments, **more)
        self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
        return str(caught.exception)

    def test_a_name_without_quotes(self):
        for setting, value, shown in (("filter", '["new"]', "[...]"), ("filter_normalized", '["NEW"]', "[...]"), ("filter_not", '["new"]', "[...]"),
                                      ("filter_range", "{ min_inclusive = 1 }", "{ min_inclusive = ... }")):
            with self.subTest(setting):
                self.assertEqual(self.refused(COUNT + f"{setting} = {{ customer.customer_type = {value} }}\n"),
                                 f"crosscheck.toml [measures.m]: {setting}: a name with a dot needs quotes in TOML. Write {setting} = "
                                 f'{{ "customer.customer_type" = {shown} }}')

    def test_circles_are_named(self):
        for lookups, wanted in (
                ({"order": {"a": '{ entity = "customer", by = "b.customer_id" }', "b": '{ entity = "customer", by = "c.customer_id" }',
                            "c": '{ entity = "customer", by = "a.customer_id" }'}}, "lookup.a]: a -> b -> c -> a is a circle"),
                ({"order": {"a": '{ entity = "customer", by = "a.customer_id" }'}}, "lookup.a]: a -> a is a circle"),
                ({"order": {"start": '{ entity = "customer", by = "a.customer_id" }', "a": '{ entity = "customer", by = "b.customer_id" }',
                            "b": '{ entity = "customer", by = "a.customer_id" }'}}, "lookup.a]: a -> b -> a is a circle")):
            with self.subTest(wanted):
                message = self.refused(COUNT, lookups=lookups)
                self.assertIn(f"[entities.order.{wanted}: one of these lookups has to start from a column of the own table", message)

    def test_a_lookup_that_does_not_exist(self):
        for setting in ('column = "buyer.name"\nby = "shop_id"\nagg = "max"\n', 'column = "order_id"\nby = "buyer.name"\nagg = "count"\n',
                        'column = "order_id"\nby = "shop_id"\nagg = "count"\ndate_column = "buyer.since"\n'):
            with self.subTest(setting):
                self.assertIn('[measures.m]: entities.order has no lookup buyer. Add it to entities.order, such as lookup = { buyer = "<the column '
                              'that holds its key>" }, or name a column of the own table', self.refused('entity = "order"\n' + setting))
        self.assertIn("[measures.m.filter_not]: entities.order has no lookup buyer", self.refused(COUNT + 'filter_not = { "buyer.kind" = ["x"] }\n'))
        self.assertIn("[measures.m.factor]: entities.order has no lookup unit", self.refused(
            ORDER + 'column = "order_id"\nagg = "sum"\nfactor = "unit.minutes"\n'))
        message = self.refused(COUNT, lookups={"order": {"country": '{ entity = "country", by = "buyer.country_code" }'}})
        self.assertIn("[entities.order.lookup.country]: entities.order has no lookup buyer", message)

    def test_only_measures_read_lookups(self):
        for section in ('[[shapes]]\nid = "s"\ntarget = "order"\npath = "customer.customer_id"\nclass = "customer"\n',):
            with self.assertRaises(StageError) as caught:
                load(COUNT, rest=world.REST + section)
            self.assertIn("invalid identifier: 'customer.customer_id'", str(caught.exception))

    def test_a_number_as_factor_and_a_factor_without_a_sum(self):
        for setting in ("factor", "divisor"):
            for number in ("60", "0.5", "0", "true"):
                self.assertIn(f'[measures.m]: {setting} must name a column with numbers, such as "unit.minutes". For a fixed number add a measure '
                              'with agg = "combine" and one term, such as terms = { m = ' + {
                                  "factor": "60 }", "divisor": "0.0166666666666667 } to divide by 60: terms multiply, so write 1 divided by the number, "
                                  "and name decimals for its gold column"}[setting], self.refused(RUN + f"{setting} = {number}\n"))
            self.assertEqual(getattr(load(RUN + f'{setting} = "unit.minutes"\n').measures["m"], setting), "unit.minutes")
            for agg in ("count", "min", "max", "count_distinct"):
                with self.subTest(setting=setting, agg=agg):
                    self.assertIn(f'[measures.m]: {setting} is only for agg = "sum" or "avg", and this measure has agg = "{agg}"',
                                  self.refused(ENTRY + f'column = "run_time"\nagg = "{agg}"\n{setting} = "unit.minutes"\n'))
        self.assertIn("a combine measure takes factor from the measures that it names",
                      self.refused({"r": RUN, "m": 'agg = "combine"\nterms = { r = 2 }\nfactor = "unit.minutes"\n'}))

    def test_one_term(self):
        for terms in ("{ r = 1 }", "{ r = 1.0 }", "{}"):
            with self.subTest(terms):
                self.assertIn("[measures.m]: terms needs at least two measures, each with a factor, such as { revenue = 1, cost = -1 }, or one "
                              "measure with a factor other than 1, such as { consumption = -1 }",
                              self.refused({"r": RUN, "m": f'agg = "combine"\nterms = {terms}\n'}))
        for terms in ("{ r = -1 }", "{ r = 0.001 }", "{ r = 60 }"):
            self.assertEqual(len(load({"r": RUN, "m": f'agg = "combine"\nterms = {terms}\n'}).measures["m"].parts), 1)

    def test_a_quotient_needs_decimals(self):
        """run_time has a divisor, all_hours and used_hours contain it. run_minutes has a factor only: its sums are exact."""
        capacity = {key: value for key, value in world.GOLD["capacity"].items() if key != "decimals"}
        for column in ("setup_hours", "run_time", "all_hours", "used_hours", "avg_run_minutes", "setup_share"):
            with self.subTest(column):
                decimals = {name: places for name, places in world.GOLD["capacity"]["decimals"].items() if name != column}
                self.assertIn(f"{column} shows measures.{column}, the result of a division, whose last digits depend on how it is written. Say how "
                              f"many decimals the gold SQL rounds to, for example decimals = {{ {column} = 2 }}",
                              self.refused(None, {"capacity": {**capacity, "decimals": decimals}}))
        self.assertNotIn("run_minutes", world.GOLD["capacity"]["decimals"])
        self.assertEqual(len(load().gold), len(world.GOLD))


class Names(unittest.TestCase):
    """unit.minutes is called unit__minutes in the rows of a measure."""

    def entry(self, length: int) -> dict:
        lookup = "u" * (length - len("__minutes"))
        return {"measures": RUN + f'factor = "{lookup}.minutes"\n',
                "lookups": {"capacity_entry": {lookup: '{ entity = "time_factor", by = "cap_unit_code" }'}}}

    def test_63_characters_together(self):
        sql = cube_of(**self.entry(63))["sql"]
        self.assertIn(f'l1."minutes" AS "{"u" * 54}__minutes"', sql)
        with self.assertRaises(StageError) as caught:
            load(**self.entry(64))
        self.assertIn(f"[entities.capacity_entry.lookup.{'u' * 55}]: measures.m reads {'u' * 55}.minutes as {'u' * 55}__minutes, which has 64 "
                      "characters, and PostgreSQL ends a name after 63: give the lookup a shorter name", str(caught.exception))

    def test_a_name_that_a_column_has(self):
        """Also a column that only the key reads: the rows of a dated measure hold it."""
        for own in ("by", "key"):
            entry = 'column = "run_time"\nagg = "sum"\nfactor = "unit.minutes"\nentity = "capacity_entry"\n'
            by = "unit__minutes" if own == "by" else "work_center_no"
            text = world.text({"m": entry + f'by = "{by}"\n'}, {})
            if own == "key":
                text = text.replace('key = ["entry_no"]', 'key = ["unit__minutes"]')
            with self.subTest(own), self.assertRaises(StageError) as caught:
                config.load(world.write(Path(tempfile.mkdtemp(dir=FOLDER)), text))
            self.assertIn("[entities.capacity_entry.lookup.unit]: measures.m reads unit.minutes as unit__minutes, and that is the name of "
                          "unit__minutes too: give the lookup another name", str(caught.exception))


class GeneratedSql(unittest.TestCase):
    maxDiff = None

    def test_a_filter_on_another_table(self):
        self.assertEqual(cube_of(COUNT + 'filter = { "customer.customer_type" = ["new"] }\n')["sql"],
                         'SELECT t."shop_id" AS key, count(t."order_id") AS value FROM (SELECT t."order_id", t."shop_id", l1."customer_type" AS '
                         '"customer__customer_type" FROM "shop"."orders" t LEFT JOIN "shop"."customer" l1 ON l1."customer_id" = t."bill_to_id") t '
                         'WHERE t."shop_id" IS NOT NULL AND t."customer__customer_type" IN (\'new\') GROUP BY t."shop_id"')

    def test_factor_and_divisor(self):
        """Three lookups: the unit of the entry, the setup table with one row, and from there the unit to show."""
        self.assertEqual(cube_of(RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n')["sql"],
                         'SELECT t."work_center_no" AS key, sum(t."run_time"::numeric * t."unit__minutes"::numeric / t."target__minutes"::numeric) AS '
                         'value FROM (SELECT t."run_time", t."work_center_no", t."entry_no", l1."minutes" AS "unit__minutes", l3."minutes" AS '
                         '"target__minutes" FROM "shop"."capacity_entry" t LEFT JOIN "shop"."time_factor" l1 ON l1."unit_code" = t."cap_unit_code" LEFT '
                         'JOIN "shop"."setup" l2 ON true LEFT JOIN "shop"."time_factor" l3 ON l3."unit_code" = l2."show_capacity_in") t WHERE '
                         't."work_center_no" IS NOT NULL GROUP BY t."work_center_no"')

    def test_a_factor_of_the_own_table_joins_nothing(self):
        sql = cube_of(ENTRY + 'column = "run_time"\nagg = "sum"\nfactor = "quantity"\n')["sql"]
        self.assertEqual(sql, 'SELECT t."work_center_no" AS key, sum(t."run_time"::numeric * t."quantity"::numeric) AS value FROM '
                              '"shop"."capacity_entry" t WHERE t."work_center_no" IS NOT NULL GROUP BY t."work_center_no"')

    def test_what_is_not_used_is_not_joined(self):
        """An entity with lookups gives a measure of its own columns the text that it had without them, and types stay integer."""
        for measure in (COUNT, RUN, RUN + 'date_column = "posted_on"\nfilter = { kind = ["RUN"] }\n', ENTRY + 'column = "run_time"\nagg = "avg"\n'):
            with self.subTest(measure):
                self.assertEqual(cube_of(measure), cube_of(measure, lookups={}))
        self.assertIn('sum(t."run_time") AS value FROM "shop"."capacity_entry" t WHERE', cube_of(RUN)["sql"])
        self.assertNotIn("types", model_of(load({"m": COUNT + 'filter = { "customer.customer_type" = ["new"] }\n'})))

    def test_a_key_of_two_columns(self):
        self.assertIn('LEFT JOIN "shop"."routing_line" l1 ON l1."order_no" = t."order_no" AND l1."line_no" = t."line_no") t',
                      cube_of(ENTRY + 'column = "quantity"\nagg = "sum"\nfactor = "line.unit_cost"\n')["sql"])

    def test_the_entity_itself(self):
        sql = cube_of('entity = "product"\nby = "parent.parent_id"\ncolumn = "product_id"\nagg = "count"\n')["sql"]
        self.assertEqual(sql, 'SELECT t."parent__parent_id" AS key, count(t."product_id") AS value FROM (SELECT t."product_id", l1."parent_id" AS '
                              '"parent__parent_id" FROM "shop"."product" t LEFT JOIN "shop"."product" l1 ON l1."product_id" = t."parent_id") t WHERE '
                              't."parent__parent_id" IS NOT NULL GROUP BY t."parent__parent_id"')

    def test_rows_with_a_date(self):
        """The date and the shop stand on the order. The rows keep the key of the order line, which the measure does not name."""
        cube = cube_of('entity = "order_line"\nby = "order.shop_id"\ncolumn = "amount"\nagg = "sum"\ndate_column = "order.ordered_on"\n')
        self.assertEqual(cube["sql"], 'SELECT json_build_array(t."line_id")::text AS sxc_pk, t."order__shop_id" AS key, '
                                      '(t."order__ordered_on"::timestamp AT TIME ZONE \'UTC\') AS ts, t."amount" AS v FROM (SELECT t."amount", t."line_id", l1."shop_id" AS '
                                      '"order__shop_id", l1."ordered_on" AS "order__ordered_on" FROM "shop"."order_line" t LEFT JOIN "shop"."orders" l1 '
                                      'ON l1."order_id" = t."order_id") t WHERE t."order__shop_id" IS NOT NULL')

    def test_the_days_of_a_time_zone_on_another_table(self):
        """The rows, the range and the mutant that counts days in UTC all read the timestamp of the order."""
        cfg = load('entity = "order_line"\nby = "product_id"\ncolumn = "amount"\nagg = "sum"\ndate_column = "order.ordered_on"\n'
                   'timezone = "Asia/Seoul"\nfilter_range = { "order.ordered_on" = { max_inclusive = 2026-01-31 } }\n')
        model = model_of(cfg, orders={"ordered_on": cube_gen.TIMESTAMPTZ})
        sql = next(c for c in model["cubes"] if c["name"] == "m_m")["sql"]
        self.assertIn("(date_trunc('milliseconds', t.\"order__ordered_on\" AT TIME ZONE 'Asia/Seoul') AT TIME ZONE 'UTC') AS ts", sql)
        self.assertIn("t.\"order__ordered_on\" < '2026-02-01 00:00:00 Asia/Seoul'", sql)
        utc = next(m for m in mutate.operators(cfg, model) if m.operator == "dated_days_in_utc")
        sql = next(c for c in utc.model["cubes"] if c["name"] == "m_m")["sql"]
        self.assertIn('t."order__ordered_on" AS ts', sql)
        self.assertIn("t.\"order__ordered_on\" < '2026-02-01 00:00:00 UTC'", sql)

    def test_one_term_is_the_measure_times_its_factor(self):
        sql = cube_of({"r": RUN, "m": 'agg = "combine"\nterms = { r = -1 }\n'})["sql"]
        self.assertEqual(sql, 'SELECT key, sum(value) AS value FROM (SELECT t."work_center_no" AS key, -sum(t."run_time") AS value FROM '
                              '"shop"."capacity_entry" t WHERE t."work_center_no" IS NOT NULL GROUP BY t."work_center_no") p GROUP BY key')

    def test_the_model_keeps_the_types_that_a_mutant_needs(self):
        model = model_of(load(RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n'))
        self.assertEqual(model["types"], {"capacity_entry": {"run_time": "integer", "work_center_no": "text", "unit.minutes": "integer",
                                                             "target.minutes": "integer"}})
        self.assertEqual(json.loads(json.dumps(model)), model)

    def test_a_floating_point_factor_is_read_as_it_is_shown(self):
        """real and double precision become numeric before the product, and the member names the column for the next step."""
        cfg = load(RUN + 'factor = "unit.minutes"\n')
        cube = next(c for c in model_of(cfg, time_factor={"minutes": "real"})["cubes"] if c["name"] == "m_m")
        self.assertIn('sum(t."run_time"::numeric * t."unit__minutes"::double precision::numeric) AS value', cube["sql"])
        self.assertEqual(cube["measures"][0]["meta"], {"sxc_kind": "number", "sxc_type": "real", "sxc_column": "unit.minutes"})


class Total(unittest.TestCase):
    """V3 finds a looked-up value by a subquery: a repeated key stops it, where the join of the model counts a row twice."""
    maxDiff = None

    def total(self, measures, name="m") -> str:
        cfg = load(measures)
        return shape_q.measure_total_sql(cfg, cfg.measures[name], model_of(cfg).get("types"))

    def test_a_lookup_of_a_lookup(self):
        self.assertEqual(self.total(COUNT + 'filter_not = { "country.region" = ["EU"] }\n'),
                         'SELECT count(t."order_id") FROM (SELECT t."order_id", t."shop_id", (SELECT l."region" FROM "shop"."country" l WHERE '
                         'l."country_code" = (SELECT l."country_code" FROM "shop"."customer" l WHERE l."customer_id" = t."bill_to_id")) AS '
                         '"country__region" FROM "shop"."orders" t) t WHERE t."shop_id" IS NOT NULL AND t."country__region" NOT IN (\'EU\')')

    def test_the_only_row(self):
        self.assertIn('(SELECT l."minutes" FROM "shop"."time_factor" l WHERE l."unit_code" = (SELECT l."show_capacity_in" FROM "shop"."setup" l)) AS '
                      '"target__minutes"', self.total(RUN + 'divisor = "target.minutes"\n'))

    def test_every_total_reads_the_rows_without_a_join(self):
        """Also for the parts of combine and ratio, and never through the function that gives the model its rows."""
        cfg = load()
        types = model_of(cfg)["types"]
        for m in cfg.measures.values():
            with self.subTest(m.name):
                sql = shape_q.measure_total_sql(cfg, m, types)
                self.assertNotIn("JOIN", sql)
                self.assertGreater(sql.count("(SELECT l."), 0)


class Digests(unittest.TestCase):
    def extras(self, measure: str = COUNT + 'filter = { "customer.customer_type" = ["new"] }\n', **more) -> dict:
        return load(measure, **more).measures["m"].extras

    def test_a_measure_carries_the_lookups_that_it_uses(self):
        found = self.extras(RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n')
        self.assertEqual(found, {"factor": "unit.minutes", "divisor": "target.minutes", "lookup": {
            "unit": {"entity": "time_factor", "by": ["cap_unit_code"]}, "setup": {"entity": "manufacturing_setup", "only_row": True},
            "target": {"entity": "time_factor", "by": ["setup.show_capacity_in"]}}})
        self.assertEqual(self.extras(COUNT), {})                        # its entity has lookups, and it reads none

    def test_a_changed_lookup_changes_them(self):
        other = {"order": {"customer": '{ entity = "customer", by = "ship_to_id" }', "country": '{ entity = "country", by = "customer.country_code" }'}}
        self.assertNotEqual(self.extras(), self.extras(lookups=other))
        region = COUNT + 'filter_not = { "country.region" = ["EU"] }\n'
        self.assertNotEqual(self.extras(region), self.extras(region, lookups=other))       # the lookup from which it goes on


class Mutants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load()
        cls.model = model_of(cls.cfg)
        cls.before = json.dumps(cls.model)
        cls.mutants = {(m.operator, m.target): m for m in mutate.operators(cls.cfg, cls.model)}

    def targets(self, operator: str) -> set:
        return {target for op, target in self.mutants if op == operator}

    def cube(self, operator: str, target: str) -> dict:
        return next(c for c in self.mutants[operator, target].model["cubes"] if c["name"] == f"m_{target.partition('.')[0]}")

    def test_every_filter_over_a_lookup_has_the_operators_of_today(self):
        self.assertLessEqual({"new_orders", "new_sales_by_day"}, self.targets("measure_filter_drop"))
        self.assertEqual(self.targets("measure_normalization_drop"), {"new_orders_any"})
        self.assertEqual(self.targets("measure_filter_not_drop"), {"orders_outside_eu.country.region"})
        self.assertEqual(self.targets("measure_range_drop"), {"late_orders.customer.joined_on", "mid_vat_orders.country.vat"})
        self.assertEqual(self.targets("measure_range_edge"), {f"{name}.{bound}" for name in ("late_orders.customer.joined_on", "mid_vat_orders.country.vat")
                                                              for bound in ("min_exclusive", "max_inclusive")})
        for operator, target, gone in (("measure_filter_drop", "new_orders", " AND t.\"customer__customer_type\" IN ('new')"),
                                       ("measure_filter_not_drop", "orders_outside_eu.country.region", " AND t.\"country__region\" NOT IN ('EU')")):
            old = next(c for c in self.model["cubes"] if c["name"] == f"m_{target.partition('.')[0]}")["sql"]
            self.assertIn(gone, old)
            self.assertEqual(self.cube(operator, target)["sql"], old.replace(gone, ""))
        self.assertIn('t."country__vat" >= 8.1', self.cube("measure_range_edge", "mid_vat_orders.country.vat.min_exclusive")["sql"])
        self.assertIn("t.\"customer__customer_type\" IN ('NEW')", self.cube("measure_normalization_drop", "new_orders_any")["sql"])

    def test_a_value_without_its_factor_or_divisor(self):
        factors = {"line_g", "run_minutes", "run_time", "avg_run_minutes", "avg_run_time", "cost", "run_by_day", "avg_run_by_day"}
        divisors = {"setup_hours", "run_time", "avg_setup_hours", "avg_run_time", "run_by_day", "setup_by_day", "avg_run_by_day"}
        self.assertEqual((self.targets("measure_factor_drop"), self.targets("measure_divisor_drop")), (factors, divisors))
        self.assertIn('sum(t."run_time"::numeric / t."target__minutes"::numeric) AS value', self.cube("measure_factor_drop", "run_time")["sql"])
        self.assertIn('sum(t."run_time"::numeric * t."unit__minutes"::numeric) AS value', self.cube("measure_divisor_drop", "run_time")["sql"])
        self.assertNotIn("target", self.cube("measure_divisor_drop", "run_time")["sql"])
        for (operator, _target), mutant in self.mutants.items():
            if operator in ("measure_factor_drop", "measure_divisor_drop"):
                self.assertIn("IS DISTINCT FROM", mutant.witness_sql)
        self.assertEqual(json.dumps(self.model), self.before)

    def test_a_divisor_of_0_that_only_the_mutant_reads(self):
        """A filter can be there to leave the rows with the divisor 0 out. The mutant without it gives them no value, for the witness and
        for Cube, instead of a division by zero. The model keeps its division, which has to stop at such a row, and so does every
        mutant that reads the rows of the model."""
        divided = ENTRY + 'column = "run_time"\nagg = "sum"\ndivisor = "unit.minutes"\n'
        only, dated = 'filter = { "unit.unit_code" = ["MIN"] }\n', 'date_column = "posted_on"\n'
        cfg = load({"f": divided + only, "n": divided + 'filter_not = { "unit.unit_code" = ["LUMP"] }\n', "d": divided + only + dated,
                    "r": divided + 'filter_range = { "unit.minutes" = { min_exclusive = 0 } }\n', "a": divided.replace('"sum"', '"avg"') + only,
                    "z": divided + 'filter_normalized = { "unit.unit_code" = ["MIN"] }\n', "c": 'agg = "combine"\nterms = { f = 1, r = 1 }\n',
                    "q": 'agg = "ratio"\nnumerator = "f"\ndenominator = "r"\nscale = 1\n', "plain": COUNT + 'filter = { "customer.customer_type" = ["new"] }\n'})
        model = model_of(cfg)
        before, seen = json.dumps(model), {}
        for mutant in mutate.operators(cfg, model):
            if mutant.operator in ("measure_filter_drop", "measure_normalization_drop", "measure_filter_not_drop", "measure_range_drop",
                                   "measure_range_edge", "measure_part_filter_drop", "measure_agg_to_max", "measure_term_sign"):
                name = mutant.target.partition(".")[0]
                sql = next(c for c in mutant.model["cubes"] if c["name"] == f"m_{name}")["sql"]
                seen.setdefault((mutant.operator, name), []).append((sql.count(' / t."unit__minutes"::numeric'), sql.count(' / NULLIF(t."unit__minutes"::numeric, 0)')))
        self.assertEqual(seen, {**{("measure_filter_drop", name): [(0, 1)] for name in "fda"}, ("measure_filter_drop", "plain"): [(0, 0)],
                                ("measure_normalization_drop", "z"): [(0, 1)], ("measure_filter_not_drop", "n"): [(0, 1)],
                                ("measure_range_drop", "r"): [(0, 1)], ("measure_range_edge", "r"): [(0, 1)],
                                ("measure_part_filter_drop", "c"): [(0, 2)] * 2, ("measure_part_filter_drop", "q"): [(0, 2)] * 2,
                                ("measure_term_sign", "c"): [(2, 0)] * 2, **{("measure_agg_to_max", name): [(1, 0)] for name in "fndrz"},
                                ("measure_agg_to_max", "c"): [(2, 0)], ("measure_agg_to_max", "plain"): [(0, 0)]})
        self.assertEqual(json.dumps(model), before)

    def test_a_day_without_a_value_counts_only_without_a_factor_or_divisor(self):
        rows, only = ENTRY + 'column = "run_time"\n', 'filter = { "unit.unit_code" = ["MIN"] }\ndate_column = "posted_on"\n'
        cfg = load({"divided": rows + 'agg = "sum"\ndivisor = "unit.minutes"\n' + only, "times": rows + 'agg = "avg"\nfactor = "unit.minutes"\n' + only,
                    "mean": rows + 'agg = "avg"\n' + only, "sum": rows + 'agg = "sum"\n' + only,
                    "both": 'agg = "combine"\nterms = { divided = 1, sum = 1 }\n', "twice": 'agg = "combine"\nterms = { sum = 2 }\n'})
        counted = {}
        for mutant in mutate.operators(cfg, model_of(cfg)):
            if mutant.operator in ("measure_filter_drop", "measure_part_filter_drop"):
                counted.setdefault(mutant.target.partition(".")[0], set()).add("OR a.g IS NULL OR b.g IS NULL" in mutant.witness_sql)
        # "sum" has the witness that counts rows and pairs of a key and a day.
        self.assertEqual(counted, {"divided": {False}, "times": {False}, "mean": {True}, "sum": {False}, "both": {False}, "twice": {True}})

    def test_a_combine_with_one_term_keeps_it(self):
        self.assertEqual(self.targets("measure_term_drop"), {f"{name}.{part}" for name, parts in (
            ("all_hours", ("run_time", "setup_hours")), ("all_hours_by_day", ("run_by_day", "setup_by_day"))) for part in parts})
        self.assertLessEqual({"line_kg.line_g", "used_hours.run_time"}, self.targets("measure_term_sign"))

    def test_the_list_of_targets_is_the_list_of_mutants(self):
        self.assertEqual(list(self.mutants), evidence.operator_targets(self.cfg))
        for operator, target in self.mutants:
            if operator in evidence.KIND_OPERATORS:
                self.assertTrue(evidence.operator_facet(self.cfg, operator, target).endswith("]"), (operator, target))
        for operator in ("measure_factor_drop", "measure_divisor_drop"):
            self.assertIn("measures.run_time", evidence.remedy(operator, "run_time"))


class Types(unittest.TestCase):
    """What a configuration cannot know and the catalog does: the entry and the table."""

    def refusal(self, measure: str, lookups: dict | None = None, **types) -> str:
        with self.assertRaises(ValueError) as caught:
            cube_gen.generate(load(measure, lookups=lookups), Catalog(**types))
        return stage_cube.config_message(caught.exception)

    def test_the_table_that_lacks_the_column(self):
        self.assertIn("[measures.m]: column 'customer_kind' not found in shop.customer",
                      self.refusal(COUNT + 'filter = { "customer.customer_kind" = ["new"] }\n'))
        self.assertIn("[measures.m]: column 'zone' not found in shop.country", self.refusal(COUNT + 'filter = { "country.zone" = ["EU"] }\n'))
        self.assertIn("[entities.order.lookup.customer]: column 'payer_id' not found in shop.orders", self.refusal(
            COUNT + 'filter = { "customer.customer_type" = ["new"] }\n', {"order": {"customer": '"payer_id"'}}))

    def test_a_factor_is_a_number(self):
        for setting in ("factor", "divisor"):
            self.assertIn(f"[measures.m]: {setting} needs a numeric column, and unit.unit_code has the type text",
                          self.refusal(RUN + f'{setting} = "unit.unit_code"\n'))
            self.assertIn(f"[measures.m]: {setting} needs a numeric column, and run_time has the type text",
                          self.refusal(RUN + f'{setting} = "unit.minutes"\n', capacity_entry={"run_time": "text"}))
        self.assertIn('[measures.m]: agg = "avg" needs a numeric column, and customer.customer_type has the type text',
                      self.refusal(ORDER + 'column = "customer.customer_type"\nagg = "avg"\n'))


class LinesOfCube(unittest.TestCase):
    def test_a_sum_with_a_factor_does_not_depend_on_the_order_of_the_rows(self):
        """The cube stage says so about a sum of floating-point numbers. With a factor or a divisor the sum is one of numeric."""
        cfg = load({"m": RUN + 'factor = "unit.minutes"\n', "d": RUN + 'divisor = "unit.minutes"\n', "own": RUN})
        types = {"capacity_entry": {"run_time": "real", "unit.minutes": "double precision"}}
        self.assertEqual(measure_checks._type_lines(list(cfg.measures.values()), types), [f"measures.own: {measure_checks.FLOAT_NOTE}"])
        for name, value in (("m", '::double precision::numeric * t."unit__minutes"::numeric'), ("d", '::double precision::numeric / t."unit__minutes"::numeric')):
            self.assertIn(f'sum(t."run_time"{value})', cube_gen.amount(cfg.measures[name], "sum", types["capacity_entry"], False, False))


class Origin(unittest.TestCase):
    """The state of the source data holds what a lookup finds: otherwise a changed factor would leave a PASS standing."""

    def test_the_columns_that_a_pass_belongs_to(self):
        cfg = load({"new": COUNT + 'filter = { "country.region" = ["EU"] }\n', "hours": RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n'},
                   lookups={"order": world.LOOKUPS["order"], "capacity_entry": world.LOOKUPS["capacity_entry"]}, rest="")
        found = origin.configured_columns(cfg)
        self.assertEqual({name: found[name] for name in ("order", "customer", "country", "capacity_entry", "time_factor", "manufacturing_setup")}, {
            "order": {"order_id", "shop_id", "bill_to_id"}, "customer": {"customer_id", "country_code"}, "country": {"country_code", "region"},
            "capacity_entry": {"entry_no", "work_center_no", "run_time", "cap_unit_code", "order_no", "line_no"}, "time_factor": {"unit_code", "minutes"},
            "manufacturing_setup": {"setup_id", "show_capacity_in"}})
        self.assertEqual(found["shop"], {"shop_id"})                      # nothing looks it up and nothing measures it


class BuildChecks(unittest.TestCase):
    def test_a_filter_value_that_the_column_of_another_table_refuses(self):
        """The question reads the joined rows as the model does, and the message names the table that holds the column."""
        cfg = load(COUNT + 'filter = { "customer.joined_on" = ["soon"], shop_id = ["1"] }\n')
        asked = ('SELECT t."customer__joined_on" FROM (SELECT t."order_id", t."shop_id", l1."joined_on" AS "customer__joined_on" '
                 'FROM "shop"."orders" t LEFT JOIN "shop"."customer" l1 ON l1."customer_id" = t."bill_to_id") t')
        for refused, told in (({"'soon'": "22007"}, "crosscheck.toml [measures.m.filter]: joined_on of shop.customer has the type date, which "
                               "does not take a value given here. Write values of that type"), ({}, "")):
            conn, said = TypeConn(refused, {"joined_on": "date"}), ""
            try:
                node_keys.check_filters(conn, cfg)
            except StageError as e:
                said = str(e)
            self.assertEqual((said, any(sql.startswith(asked) for sql in conn.asked)), (told, bool(told)), conn.asked)

    def test_what_build_counts(self):
        cfg = load({"m": COUNT})                                          # no measure reads a lookup, and every one is counted
        self.assertTrue(node_keys.has_checks(cfg))
        self.assertEqual([ref for ref, _entity, _found in node_keys.lookups(cfg)],
                         [f"entities.{entity}.lookup.{name}" for entity, names in (
                             ("order", ("customer", "country")), ("product", ("parent",)), ("order_line", ("order", "buyer", "product")),
                             ("capacity_entry", ("setup", "target", "center", "unit", "line"))) for name in names])
        self.assertEqual(node_keys.node_entities(load({"m": COUNT}, rest="")),
                         ["customer", "country", "product", "order", "time_factor", "work_center", "routing_line"])
        without = load({"m": COUNT}, lookups={}, rest="")
        self.assertEqual((node_keys.has_checks(without), node_keys.node_entities(without)), (False, []))
        self.assertTrue(node_keys.has_checks(load({"m": RUN + 'factor = "quantity"\n'}, lookups={}, rest="")))

    def test_the_next_step_names_the_lookup_that_finds_no_factor(self):
        """A wrong key column finds no row or another one, while the table of the factor is complete. So the lookup comes before the table."""
        unit, target = 'factor = "unit.minutes"\n', 'divisor = "target.minutes"\n'
        cfg = load({"hours": RUN + unit, "avg_hours": RUN.replace('"sum"', '"avg"') + unit, "shown": RUN + unit + target,
                    "own": RUN + 'factor = "quantity"\ndivisor = "line_no"\n', "half": RUN + 'factor = "quantity"\n',
                    "far": 'entity = "order_line"\nby = "product_id"\ncolumn = "product.weight_g"\nagg = "sum"\nfactor = "buyer.customer_id"\n'})

        def said(**details) -> list:
            found = Result("build")
            for name, detail in details.items():
                found.add(f"factor:{name}", "fail", f"measures.{name}", **{"rows": 50, "no_factor": 0, "no_divisor": 0, **detail})
            return node_keys.clauses(cfg, found)
        lookup = "entities.capacity_entry.lookup.unit"
        start, by = "unit.minutes is NULL for 12 row(s) that have a run_time", f"correct by of {lookup} (cap_unit_code) if it names the wrong column, "

        def rest(name: str) -> str:
            return f", or leave out with a filter in measures.{name} the rows that have none on purpose"
        complete = "complete minutes in shop.time_factor (entities.time_factor)"
        self.assertEqual(said(hours={"no_factor": 12, "no_factor_row": 12}, avg_hours={"no_factor": 12, "no_factor_row": 12}), [
            f"measures.hours: {start}, for which {lookup} finds no row: {by}add the missing rows to shop.time_factor (entities.time_factor){rest('hours')}",
            f"measures.avg_hours: {start}, for which {lookup} finds no row: as for measures.hours"])
        self.assertEqual(said(hours={"no_factor": 12, "no_factor_row": 5}),
                         [f"measures.hours: {start}, and for 5 of them {lookup} finds no row: {by}{complete}, add the missing rows to shop.time_factor "
                          f"(entities.time_factor){rest('hours')}"])
        # a key that is NULL: the looked-up table is complete, so the key is named and that table only for the other rows
        empty, key = " (cap_unit_code is NULL for {})", "complete cap_unit_code in shop.capacity_entry (entities.capacity_entry)"
        add = "add the missing rows to shop.time_factor (entities.time_factor)"
        for found, said_of, todo in (
                ({"no_factor_row": 12, "no_factor_key": {"cap_unit_code": 12}}, f", for which {lookup} finds no row{empty.format(12)}", key),
                ({"no_factor_row": 12, "no_factor_key": {"cap_unit_code": 5}}, f", for which {lookup} finds no row{empty.format(5)}", f"{key}, {add}"),
                ({"no_factor_row": 5, "no_factor_key": {"cap_unit_code": 5}}, f", and for 5 of them {lookup} finds no row{empty.format(5)}",
                 f"{key} and minutes in shop.time_factor (entities.time_factor)")):
            with self.subTest(found):
                self.assertEqual(said(hours={"no_factor": 12, **found}), [f"measures.hours: {start}{said_of}: {by}{todo}{rest('hours')}"])
        self.assertEqual(said(hours={"no_factor": 12}), [f"measures.hours: {start}: {by}{complete}{rest('hours')}"])
        self.assertEqual(said(shown={"no_divisor": 50, "no_divisor_row": 50}), [
            "measures.shown: target.minutes is NULL or 0 for 50 row(s) that have a run_time, for which entities.capacity_entry.lookup.target finds no row: "
            "correct by of entities.capacity_entry.lookup.target (setup.show_capacity_in) if it names the wrong column, add the missing rows to "
            f"shop.time_factor (entities.time_factor){rest('shown')}"])
        # the lookups that one goes on from, and that of the column, which decides which rows have a value
        ways = ("entities.order_line.lookup.buyer (order.bill_to_id), entities.order_line.lookup.order (order_id) or "
                "entities.order_line.lookup.product (product_id)")
        self.assertEqual(said(far={"no_factor": 3}), [
            f"measures.far: buyer.customer_id is NULL for 3 row(s) that have a product.weight_g: correct by of {ways} if it names the wrong column, "
            f"complete customer_id in shop.customer (entities.customer){rest('far')}"])
        # the neighbour: no lookup finds a factor or a divisor of the own table, whose words stay as they were
        table = "in shop.capacity_entry (entities.capacity_entry)"
        self.assertEqual(said(own={"no_factor": 3, "no_divisor": 2}, half={"no_factor": 3}), [
            "measures.own: quantity is NULL for 3 row(s) that have a run_time and line_no is NULL or 0 for 2 row(s) that have a run_time: complete "
            f"quantity {table} and line_no {table}{rest('own')}",
            f"measures.half: quantity is NULL for 3 row(s) that have a run_time: complete quantity {table}{rest('half')}"])

    def test_the_rows_without_a_factor_are_counted_in_one_query(self):
        cfg = load({"both": RUN + 'factor = "line.unit_cost"\ndivisor = "target.minutes"\n', "own": RUN + 'factor = "quantity"\n',
                    "only": RUN + 'factor = "setup.setup_id"\n'})
        both, own, only = (node_keys.factor_statement(cfg, cfg.measures[name]) for name in ("both", "own", "only"))
        for text in ('."order_no" AS "sxc_factor_row"', '."unit_code" AS "sxc_divisor_row"', "(WHERE t.sxc_factor_row IS NULL)", "(WHERE t.sxc_divisor_row IS NULL)"):
            self.assertIn(text, both)
        for sql in (own, only):                                               # the own row and the only row are always there
            self.assertNotIn("sxc_", sql)
            self.assertEqual(sql.count("(WHERE false)"), 3)
        for text in ('AS "sxc_factor_key0"', 'AS "sxc_factor_key1"', "(WHERE t.sxc_factor_key0 IS NULL)",
                     "(WHERE t.sxc_factor_key1 IS NULL AND NOT (t.sxc_factor_key0 IS NULL))", "(WHERE t.sxc_divisor_key0 IS NULL)"):
            self.assertIn(text, both)

    def test_the_next_step_after_a_total_that_stopped(self):
        cfg = load({"hours": RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n', "new": COUNT})
        said = {code: stage_verify._error_action(Check("v3:total:m_hours.value", "error", detail, "measures.hours"), cfg) for code, detail in (
            ("21000", {"sqlstate": "21000"}), ("400", {"http_status": 400, "error": "CubeError"}))}
        self.assertEqual(said["21000"], "v3:total:m_hours.value could not run (21000), because a lookup found more than one row: rerun build and "
                         "correct what node_key:time_factor, lookup:capacity_entry:setup name, then rerun build, cube and verify")
        self.assertEqual(said["400"], "Cube rejected the query of v3:total:m_hours.value (HTTP 400), as it does when a divisor is 0. Read factor:hours in "
                         "the result of build first, then check the members, filters and parameters of measures.hours, then rerun verify")
        self.assertEqual(stage_verify._error_action(Check("v3:total:m_new.value", "error", {"http_status": 400}, "measures.new"), cfg),
                         "Cube rejected the query of v3:total:m_new.value (HTTP 400): check the members, filters and parameters of measures.new, then "
                         "rerun verify")

    def test_the_next_step_after_a_total_that_took_too_long(self):
        """V3 searches the looked-up table once per row: without an index on its key a higher limit alone is no remedy."""
        cfg = load({"hours": RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n', "cost": RUN + 'factor = "line.unit_cost"\n', "plain": RUN,
                    "both": 'agg = "combine"\nterms = { hours = 1, cost = 1 }\n'})

        def said(name: str) -> str:
            return stage_verify._error_action(Check(f"v3:total:m_{name}.value", "error", {"sqlstate": "57014"}, f"measures.{name}"), cfg)
        factor, line = "unit_code of shop.time_factor (entities.time_factor.key)", "order_no, line_no of shop.routing_line (entities.routing_line.key)"
        limit = "or raise the time limit in crosscheck.toml, then rerun verify"
        self.assertEqual(said("hours"), f"v3:total:m_hours.value hit source.statement_timeout_ms: it looks for {factor} once per row, so make sure that an "
                                        f"index on this key exists, {limit}")
        self.assertIn(f"it looks for {factor} and {line} once per row, so make sure that an index on these keys exists, {limit}", said("both"))
        # the neighbours: a measure without a lookup and another check keep their text
        for check_id, ref in (("v3:total:m_plain.value", "measures.plain"), ("v1:q", "gold[0] q")):
            self.assertEqual(stage_verify._error_action(Check(check_id, "error", {"sqlstate": "57014"}, ref), cfg),
                             f"{check_id} hit source.statement_timeout_ms: raise it in crosscheck.toml, then rerun verify")

    def test_the_warning_of_the_report(self):
        def said(*ids) -> list:
            return console.warnings_md([{"id": i, "stage": "build", "config_ref": "x", "violations": 2} for i in ids])[2:-1 - len(ids)]
        violated = 'Rows violate these rules, which pass because of `severity = "warning"`.'
        alone = "Rows hold a key that the looked-up table does not have. The columns of the lookup are NULL for them, so filters leave them out."
        self.assertEqual([said("lookup:order:customer"), said("shape:s"), said("shape:s", "lookup:order:customer")], [[alone], [violated], [violated, alone]])


class NextStep(unittest.TestCase):
    ROWS = 40                                            # of every gold query below, each with a value in every column

    def after(self, measures, gold: dict, differing: dict, **more) -> str:
        """The next step after the V1 checks of authored gold queries. gold: id -> columns, differing: id -> {column: rows that differ}."""
        cfg = load({name: world.MEASURES[name] for name in measures}, {name: columns_of(world.GOLD[name], columns) for name, columns in gold.items()}, **more)
        found = Result("verify")
        for i, g in enumerate(cfg.gold):
            columns = differing.get(g.id, {})
            found.add(f"v1:{g.id}", "fail" if columns else "pass", f"gold[{i}] {g.id}", gold_rows=self.ROWS, mismatched_columns=dict(sorted(columns.items())))
        found.evidence = {"gold": [{"id": g.id, "kind": "authored", "nonempty_comparisons": 1, "comparisons": 1,
                                    "value_rows": dict.fromkeys(g.map.values(), self.ROWS)} for g in cfg.gold]}
        return next_step.after_differences(cfg, found, {})

    def test_lookups_that_explain_the_same_differences_are_named_together(self):
        """run_time and avg_run_time read a factor and a divisor of the same table by two lookups. Whichever of them is wrong, both values
        differ, so naming the first of them would send a reader to the right entry."""
        names = ("run_time", "avg_run_time")
        gold = {"capacity": names, "capacity_section": names}
        said = self.after(names, gold, {name: dict.fromkeys(names, 30) for name in gold})
        lookups = {name: f"entities.capacity_entry.lookup.{name}" for name in ("center", "unit", "setup", "target")}
        self.assertTrue(said.startswith(f"{lookups['center']}: columns avg_run_time and run_time differ in capacity and capacity_section; either "
                                        f"{lookups['center']}, {lookups['unit']}, {lookups['setup']}, {lookups['target']} or the gold SQL is wrong. Compare "
                                        "its entity (entities.work_center), by (work_center_no), "), said)
        for lookup, found in (("unit", "entities.time_factor by cap_unit_code"), ("setup", "the only row of entities.manufacturing_setup"),
                              ("target", "entities.time_factor by setup.show_capacity_in")):
            self.assertIn(f"{lookups[lookup]} ({found})", said)

    def test_a_measure_that_differs_elsewhere_confirms_no_lookup(self):
        """The orders are found by the wrong one of two key columns. By chance the late orders of the two sections agree, and only the other gold
        query shows that this measure is wrong as well. Before, the right table of the customers was named and the lookup was not."""
        names = ("new_orders", "customer_types", "late_orders")
        gold = {"orders": names, "orders_section": names}
        differing = {"orders": {"new_orders": 30, "customer_types": 25, "late_orders": 9}, "orders_section": {"new_orders": 35, "customer_types": 31}}
        said = self.after(names, gold, differing)
        self.assertTrue(said.startswith("entities.order.lookup.customer: columns customer_types, late_orders and new_orders differ in orders and "
                                        "orders_section; either entities.order.lookup.customer or the gold SQL is wrong. Compare its entity "
                                        "(entities.customer) and by (bill_to_id), then "), said)
        # the neighbours: only one gold query differs and another one confirms the measures, so the gold SQL of the first is the likely place
        self.assertTrue(self.after(names, gold, {"orders": differing["orders"]}).startswith("gold[0] orders: "))
        # and a measure that agrees in every gold query confirms the lookup: new_orders alone is wrong
        said = self.after(names, gold, {name: {"new_orders": 30} for name in gold})
        self.assertTrue(said.startswith("measures.new_orders: "), said)
        self.assertNotIn("lookup.", said)

    def test_a_largest_value_confirms_no_lookup(self):
        """The newest customer of forty shops can be the same whichever customer the orders are given to."""
        names = ("new_orders", "customer_types", "newest_customer")
        gold = {"orders": names, "orders_section": names}
        said = self.after(names, gold, {name: {"new_orders": 30, "customer_types": 25} for name in gold})
        self.assertTrue(said.startswith("entities.order.lookup.customer: columns customer_types and new_orders differ in orders and orders_section; "), said)

    def test_a_table_is_named_with_the_lookups_that_find_it(self):
        """A factor and a divisor come from one table by a lookup each. The table explains more than either of them, and the sentence
        names the lookups with it, because a wrong key column finds wrong rows of a right table."""
        names = ("run_minutes", "setup_hours", "cost")                      # cost agrees, and so the table of the entries is the right one
        gold = {"capacity": names, "capacity_section": names}
        said = self.after(names, gold, {name: {"run_minutes": 30, "setup_hours": 30} for name in gold})
        self.assertTrue(said.startswith("entities.time_factor: columns run_minutes and setup_hours differ in capacity and capacity_section; either "
                                        "entities.time_factor, entities.capacity_entry.lookup.unit, entities.capacity_entry.lookup.target or the gold "
                                        "SQL is wrong. Compare its table (shop.time_factor), key (unit_code), entities.capacity_entry.lookup.unit "
                                        "(entities.time_factor by cap_unit_code) and entities.capacity_entry.lookup.target (entities.time_factor by "
                                        "setup.show_capacity_in), then measures.run_minutes and measures.setup_hours, "), said)
        # the neighbour: a table that no lookup finds is named as before
        names = ("shop_pieces",)
        said = self.after(names, {"shop_lines": ("pieces",)}, {"shop_lines": {"pieces": 30}})
        self.assertNotIn("entities.shop.lookup", said)

    def test_a_lookup_that_explains_more_is_named_alone(self):
        """The neighbours: setup_hours has no factor, so the two lookups of the divisor explain more than that of the factor. And the
        lookup of the country explains less than the one of the customer from which it goes on."""
        names = ("run_time", "setup_hours")
        said = self.after(names, {"capacity": names, "capacity_section": names}, {name: dict.fromkeys(names, 30) for name in ("capacity", "capacity_section")})
        self.assertIn("either entities.capacity_entry.lookup.setup, entities.capacity_entry.lookup.target or the gold SQL is wrong", said)
        self.assertNotIn("lookup.unit", said)
        names = ("new_orders", "avg_vat")
        said = self.after(names, {"orders": names}, {"orders": dict.fromkeys(names, 30)})
        self.assertTrue(said.startswith("entities.order.lookup.customer: columns avg_vat and new_orders differ in orders; either entities.order.lookup.customer or the "
                                        "gold SQL is wrong. Compare its entity (entities.customer) and by (bill_to_id), then "), said)
        self.assertNotIn("lookup.country", said)

    def noted(self, cfg, model, shown, gold=100.0) -> str:
        """The next step when the gold SQL returned one value and Cube another one, from the comparison to the sentence."""
        found, differing = Result("verify"), {}
        compared = compare.compare_rows(cfg.gold[0], [{"work_center_no": "W1", "run_minutes": gold}], [{"work_center_no": "W1", "run_minutes": shown}],
                                        {"run_minutes": "number"})
        next_step.remember(differing, "capacity", {}, compared)
        found.add("v1:capacity", compare.status(compared), "gold[0] capacity", stratum="all", **stage_verify._detail(compared))
        self.assertNotIn("apart", found.checks[0].detail)                     # a number that comes from values stays out of the result
        return stage_verify._next_action(found, cfg, {}, next_step.float_notes(cfg, model, found, differing))

    def test_a_floating_point_factor_hides_no_wrong_lookup(self):
        """The model multiplies in numeric and gold SQL often in double precision, so their last digits differ. A wrong key column gives
        another amount or none, and the note about last digits would hide it."""
        cfg = load({"run_minutes": world.MEASURES["run_minutes"]}, {"capacity": columns_of(world.GOLD["capacity"], ("run_minutes",))})
        model = model_of(cfg, time_factor={"minutes": "double precision"})
        for shown in (Decimal(150), Decimal("100.0000002"), None, Decimal(0)):
            with self.subTest(shown=shown):
                said = self.noted(cfg, model, shown)
                self.assertIn("entities.capacity_entry.lookup.unit", said)
                self.assertNotIn("last digits", said)
        # the neighbours: last digits, also of an amount that is left when two large ones cancel out
        for shown, gold in ((Decimal("100.00000000000001"), 100.0), (Decimal(0), 5.8e-11)):
            with self.subTest(shown=shown):
                self.assertTrue(self.noted(cfg, model, shown, gold).startswith("measures.run_minutes: column unit.minutes is double precision, whose last digits "))
        # PostgreSQL adds real in single precision: over a million rows of 0.1, two right sums are 0.95 % apart
        single = model_of(cfg, time_factor={"minutes": "real"})
        for shown, last in ((Decimal("100.95"), True), (Decimal(102), False)):
            with self.subTest(shown=shown):
                self.assertEqual("column unit.minutes is real, whose last digits " in self.noted(cfg, single, shown), last)
        # one binding with last digits and another one with a wrong amount: the largest difference counts
        differing = {}
        for apart in (1e-13, 0.5, 1e-13):
            next_step.remember(differing, "capacity", {}, {"mismatched_columns": {"run_minutes": 1}, "apart": {"run_minutes": apart}})
        self.assertEqual((differing["capacity"]["apart"], next_step.float_notes(cfg, model, None, differing)), ({"run_minutes": 0.5}, {}))

    def test_a_total_with_a_factor_is_exact(self):
        """Both sides of V3 compute the product in numeric, so a difference there has another reason than the type of the factor."""
        types = {"time_factor": {"minutes": "double precision"}, "capacity_entry": {"setup_minutes": "real"}}
        cfg = load({"m": RUN + 'factor = "unit.minutes"\n', "plain": ENTRY + 'column = "setup_minutes"\nagg = "sum"\n',
                    "both": 'agg = "combine"\nterms = { m = 1, plain = 1 }\n'})
        notes = next_step.float_notes(cfg, model_of(cfg, **types))
        self.assertEqual(set(notes), {"m_m.value", "m_plain.value", "m_both.value"})
        for name, noted in (("m", False), ("plain", True), ("both", True)):
            with self.subTest(name):
                found = Result("verify")
                found.add(f"v3:total:m_{name}.value", "fail", f"measures.{name}", equal=False)
                said = stage_verify._next_action(found, cfg, {}, notes)
                self.assertEqual("measures.plain: column setup_minutes is real, whose last digits " in said, noted, said)
                self.assertEqual("no gold SQL is involved" in said, not noted, said)

    def test_a_floating_point_factor_is_named_with_its_table(self):
        cfg = load({"m": RUN + 'factor = "unit.minutes"\n', "d": RUN + 'factor = "unit.minutes"\ndivisor = "target.minutes"\n', "own": RUN})
        notes = next_step.float_notes(cfg, model_of(cfg, time_factor={"minutes": "double precision"}))
        self.assertEqual(set(notes), {"m_m.value"})                       # the gold SQL rounds a quotient
        self.assertIn("measures.m: column unit.minutes is double precision", notes["m_m.value"])
        self.assertIn("use the view as the table of entities.time_factor", notes["m_m.value"])


class Readers(StageTest):
    """The other stages that read measures. Each one judges a measure with a lookup rightly or says which one it cannot judge;
    none leaves the lookup out in silence. The stages run through the command line, and a connection would be an error."""

    def setUp(self):
        super().setUp()
        self.path = world.write(self.folder, world.text())
        self.cfg = config.load(self.path)
        self.beyond = [m.name for m in self.cfg.measures.values() if m.parts or m.joined or m.factor or m.divisor]

    def test_contracts_and_impact_see_a_lookup(self):
        lock = self.folder / "lock.json"
        self.stage("contracts", "--snapshot", lock)
        path = self.folder / "changed.toml"
        text = self.path.read_text(encoding="utf-8")
        path.write_text(text.replace('by = "setup.show_capacity_in"', 'by = "cap_unit_code"'), encoding="utf-8")
        result = self.stage("contracts", "--check", lock, path=path)[2]
        drift = next(c for c in result["checks"] if c["id"] == "contracts:drift")
        before, after = (contracts.build_lock(cfg)["declarations"] for cfg in (self.cfg, config.load(path)))
        divided = {f"measure:{m.name}" for m in self.cfg.measures.values() if m.divisor}
        self.assertEqual({name for name in before if before[name] != after[name]}, {"entity:capacity_entry"} | divided)
        self.assertEqual((drift["status"], drift["detail"]["drifted_count"]), ("fail", len(divided) + 1))
        self.stage("impact", "--config-new", path)
        report = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
        self.assertIn("entities.capacity_entry", {entry["path"] for entry in report["changed_entries"]})
        self.assertLessEqual({"lookup:capacity_entry:target", "lookup:capacity_entry:unit"}, set(report["concrete_check_ids"]))
        self.assertIn("build", report["must_rerun_stages"])

    def test_impact_of_a_factor(self):
        path = self.folder / "changed.toml"
        path.write_text(self.path.read_text(encoding="utf-8").replace('factor = "line.unit_cost"', 'factor = "line.line_no"'), encoding="utf-8")
        self.stage("impact", "--config-new", path)
        report = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
        self.assertEqual([entry["path"] for entry in report["changed_entries"]], ["measures.cost.factor"])
        self.assertLessEqual({"factor:cost", "v3:total:m_cost.value", "v4:measure_factor_drop:cost"}, set(report["concrete_check_ids"]))

    def test_odcs_leaves_out_and_names_them(self):
        target = self.folder / "contract.yaml"
        code, said, result = self.stage("odcs", "--export", target)
        self.assertEqual((code, self.unsupported(result)), (1, [f"measures.{name}" for name in self.beyond]))
        self.assertIn("are made of other measures or read more than one column (lookup, factor, divisor)", result["next_safe_action"])
        text = target.read_text(encoding="utf-8")
        self.assertEqual(self.beyond, list(world.MEASURES))                # each measure of the shop is one of them
        self.assertNotIn("sxcMeasures", text)

    def test_ossie_describes_them(self):
        target = self.folder / "model.yaml"
        code, said, result = self.stage("ossie", "--export", target)
        self.assertEqual(code, 0, result["checks"])
        model = json.loads(target.read_text(encoding="utf-8").partition("semantic_model:\n")[2])[0]
        described = {m["measure"]: m for m in json.loads(model["custom_extensions"][0]["data"])["measures_without_metric"]}
        self.assertEqual((model.get("metrics", []), set(described)), ([], set(world.MEASURES)))
        self.assertEqual((described["run_time"]["factor"], described["run_time"]["divisor"], sorted(described["run_time"]["lookup"])),
                         ("unit.minutes", "target.minutes", ["center", "setup", "target", "unit"]))
        self.assertIn("a lookup, factor or divisor reads more than their column", said)
        fields = {d["name"]: {f["name"] for f in d["fields"]} for d in model["datasets"]}
        self.assertLessEqual({"customer_id", "joined_on", "country_code"}, fields["customer"])
        self.assertLessEqual({"unit_code", "minutes"}, fields["time_factor"])
        self.assertNotIn("customer.joined_on", fields["order"])
        links = {r["name"]: r for r in model["relationships"]}
        self.assertEqual((links["lookup_order_customer"]["from"], links["lookup_order_customer"]["to"]), ("order", "customer"))
        self.assertEqual(links["lookup_order_country"]["from"], "customer")                 # it goes on from the customer
        self.assertNotIn("lookup_capacity_entry_setup", links)                              # only_row: no column refers to the row

    def test_grain_and_measure_oracle_name_the_measure(self):
        contract = {"measure": "new_orders", "source": {"entity": "order", "table": "shop.orders", "key": ["order_id"]}, "group_by": ["shop_id"],
                    "aggregate": {"function": "count", "column": "order_id"}, "filters": {"exact": {}, "normalized": {}},
                    "output": {"cube": "m_new_orders", "key": ["key"], "value": "value", "reaggregate": "sum"},
                    "node": {"entity": "shop", "table": "shop.shops", "key": ["shop_id"]},
                    "join": {"relationship": "one_to_one", "node_key": ["shop_id"], "output_key": ["key"]},
                    "null_policy": {"operation": "exclude", "allow_excluded_rows": True}}
        code, _said, result = self.stage("grain", "--spec", self.document("grain.json", {"schema_version": 1, "contracts": [contract]}))
        self.assertEqual((code, self.unsupported(result)), (1, ["measures.new_orders"]))
        for measure, entity, column in (("new_orders", "order", "order_id"), ("shop_pieces", "order_line", "pieces"), ("cost", "capacity_entry", "quantity")):
            with self.subTest(measure):
                spec = {"schema_version": 1, "entity": entity, "column": column, "aggregation": "count" if measure == "new_orders" else "sum", "where": [],
                        "cube_query": {"measures": [f"m_{measure}.value"]}}
                code, _said, result = self.stage("measure-oracle", "--spec", self.document("oracle.json", spec))
                self.assertEqual((code, self.unsupported(result)), (1, [f"measures.{measure}"]))

    def test_a_business_contract_cannot_name_a_looked_up_grain(self):
        def judged(measure, gold, grain):
            binding = {"measure": measure, "gold": gold, "cube_member": f"m_{measure}.value"}
            context = {"unit": "pieces", "grain": grain, "population": "all", "aggregation": self.cfg.measures[measure].agg, "denominator": "not_applicable",
                       "time_basis": "none", "timezone": "not_applicable"}
            metric = {"id": measure, "label": measure, "aliases": [], "definition": "made up", "review": "reviewed", "binding": binding, "context": context,
                      "period_kind": "none"}
            plan = {"metric_id": measure, "term": measure, "binding": binding, "context": context, "period": {"kind": "none"}}
            code, _said, result = self.stage("semantic-preflight", "--contract", self.document("c.json", {"version": 1, "metrics": [metric]}),
                                             "--plan", self.document("p.json", {"version": 1, "selections": [plan]}))
            return code, [c["detail"]["reason"] for c in result["checks"] if c["id"].startswith("contract_")]
        self.assertEqual(judged("shop_pieces", "shop_lines", "shop_id"), (1, ["unsupported_measure_kind"]))
        self.assertEqual(judged("new_orders", "orders", "shop_id"), (0, ["declarations_match"]))        # its own column, whatever the filter reads

    def test_constants_are_looked_for_where_they_stand(self):
        found = {c["target"]: c["column_ref"] for c in constant_sensitivity.extract_constants(self.cfg) if c["target"].startswith(("mid_vat", "late_"))}
        self.assertEqual(found, {"mid_vat_orders.filter_range.country.vat.min_exclusive": "country.vat",
                                 "mid_vat_orders.filter_range.country.vat.max_inclusive": "country.vat",
                                 "late_orders.filter_range.customer.joined_on.min_exclusive": "customer.joined_on",
                                 "late_orders.filter_range.customer.joined_on.max_inclusive": "customer.joined_on"})

    def test_a_challenge_knows_the_new_checks_only_where_they_are(self):
        self.assertLessEqual({"lookup:", "factor:"}, set(challenge_contract.expected_statement(self.cfg)["allowed_prefixes"]))
        self.assertFalse({"lookup:", "factor:"} & set(challenge_contract.expected_statement(load({"m": COUNT}, lookups={}))["allowed_prefixes"]))

    def test_expect_copies_the_looked_up_tables(self):
        """The fixture has the tables of all entities, so a case can fill the table that a lookup finds."""
        self.assertLessEqual({"shop.customer", "shop.time_factor", "shop.setup"}, set(expect.fixture_relations(self.cfg)))


if __name__ == "__main__":
    unittest.main()
