"""Measures that read a column of another table by its key (entities.<name>.lookup), without a server: what the configuration
accepts and refuses, the SQL that the model and V3 get, the digests, the mutants and what the other stages say.
test_v0680_lookup_pg.py runs the same shop (lookupworld.py) with PostgreSQL and Cube.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import lookupworld as world
from semantic_crosscheck import config, cube_gen, evidence, mutate, shape_q, stage_cube
from semantic_crosscheck.result import EXIT_CONFIG, StageError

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
    """What the generator asks a server for: the columns of a table, whether a table exists."""

    def __init__(self, **types):
        self.types = {**TYPES, **{f"shop.{name}": {**TYPES[f"shop.{name}"], **columns} for name, columns in types.items()}}

    def run(self, sql, **params):
        if "information_schema.columns" in sql:
            return [list(row) for row in self.types[f"{params['s']}.{params['t']}"].items()]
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
            self.assertIn(f'[measures.m]: {setting} must name a column with numbers, such as "unit.minutes". For a fixed number add a measure '
                          'with agg = "combine" and one term, such as terms = { m = 60 }', self.refused(RUN + f"{setting} = 60\n"))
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


if __name__ == "__main__":
    unittest.main()
