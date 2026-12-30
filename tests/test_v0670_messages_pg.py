"""v0.67.0 against PostgreSQL 17: a mistake is named at the entry of crosscheck.toml where it stands.

Skipped unless SXC_TEST_ADMIN_DSN is set. The database, the roles and the build helper are those of the base class of
test_v0670_protect_pg. The same rules without a database are in test_v0670_messages.py and test_next_step.py.
"""

import shutil
import unittest

import test_v0670_protect_pg as protect
from semantic_crosscheck import config, cube_run, db, node_keys
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_FAIL, EXIT_PASS, StageError

DatabaseCase = protect.CleanTest.__bases__[0]     # that module removes the name of its base class, which has no tests


class TypeNameTest(DatabaseCase):
    """A type in the output schema that has the name of a table or view of build."""

    database = "types"

    def test_an_enum_and_a_domain_are_named_and_stay(self):
        for statement, check_id, name in (
                ("CREATE TYPE sxc_out.has_component_closure AS ENUM ('a')", "closure:has_component", "has_component_closure"),
                ("CREATE DOMAIN sxc_out.v_shape_qty_positive AS int", "shape:qty_positive", "v_shape_qty_positive")):
            with self.subTest(name):
                self.setUp()
                self.as_check(statement)
                code, console, result = self.build()
                self.assertEqual((code, protect.check_of(result, check_id)["detail"]["sqlstate"]), (EXIT_FAIL, "42710"), console)
                self.assertIn(f"a type named {name}", result["next_safe_action"])
                self.assertIn("drop or rename that type, then rerun build", result["next_safe_action"])
                self.assertEqual(self.scalar(f"SELECT count(*) FROM pg_type WHERE typname = '{name}' AND typrelid = 0"), 1)

    def test_the_row_types_of_the_tools_own_tables_are_no_obstacle(self):
        for _run in range(2):
            code, console, _result = self.build()
            self.assertEqual(code, EXIT_PASS, console)


class MeasureTypeTest(DatabaseCase):
    """The aggregate and the join of a measure are asked of PostgreSQL itself, so a type only has to work."""

    database = "measure_types"
    COLUMNS = ("item text, item_varchar varchar(40), item_char char(40), item_domain sxc_demo.item_no, small smallint, no integer, "
               "big bigint, share numeric(12, 3), amount sxc_demo.amount, note text, day date, at timestamptz, doc json, "
               "grade sxc_demo.grade, colour sxc_demo.colour, flag boolean, made timestamp")
    GOOD = [("count", "note", "item"), ("count", "doc", "item"), ("count", "grade", "item"),
            *((agg, column, "item") for agg in ("min", "max") for column in ("day", "at", "note", "item_varchar", "share", "grade")),
            *(("sum", column, "item") for column in ("small", "no", "big", "share", "amount")),
            *(("sum", "no", by) for by in ("item_varchar", "item_char", "item_domain"))]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        self = cls("test_every_type_that_works_passes")
        self.admin(f'SET ROLE "{cls.fx.owner}"', "SET search_path = sxc_demo",
                   "CREATE DOMAIN item_no AS text", "CREATE DOMAIN amount AS numeric(12, 2)",
                   "CREATE TYPE grade AS ENUM ('a', 'b')", "CREATE TYPE colour AS ENUM ('red', 'blue')",
                   f"CREATE TABLE typed ({cls.COLUMNS}, PRIMARY KEY (item, no))",
                   "INSERT INTO typed SELECT part_id, part_id, part_id, part_id, 1, 1, 1, 1.5, 2, 'n', '2026-01-01', now(), '{}', "
                   "'a', 'red', true, '2026-01-01' FROM part",
                   f"CREATE TABLE typed_parts ({cls.COLUMNS}) PARTITION BY LIST (small)",
                   "CREATE TABLE typed_parts_1 PARTITION OF typed_parts FOR VALUES IN (1)",
                   "INSERT INTO typed_parts SELECT * FROM typed",
                   "CREATE VIEW typed_view AS SELECT * FROM typed",
                   "CREATE VIEW typed_zero AS SELECT item, no / 1 AS no, 1 / 0 AS note, share FROM typed",
                   "CREATE TABLE numbered (id integer PRIMARY KEY)", "INSERT INTO numbered VALUES (1)",
                   "CREATE TABLE graded (grade grade PRIMARY KEY)", "INSERT INTO graded VALUES ('a'), ('b')",
                   "CREATE VIEW part_numbered AS SELECT row_number() OVER ()::int AS row_no, p.* FROM part p",
                   f'GRANT SELECT ON ALL TABLES IN SCHEMA sxc_demo TO "{cls.fx.check}"')

    def measures(self, *rows, relation: str = "typed", more: str = "") -> tuple:
        """A change of the demo configuration: an entity over the relation and a measure per (agg, column, by[, settings])."""
        said = [f'[entities.typed]\ntable = "sxc_demo.{relation}"\nkey = ["item", "no"]\n\n{more}']
        for i, (agg, column, by, *settings) in enumerate(rows):
            said.append(f'[measures.typed_{i}]\nentity = "typed"\ncolumn = "{column}"\nagg = "{agg}"\nby = "{by}"\n'
                        + "".join(f"{line}\n" for line in settings))
        return "[measures.firm_open]\n", "\n".join(said) + "\n[measures.firm_open]\n"

    def asked(self, *changes) -> str:
        """The message that check_types stops with on the server, or "" when every aggregate and join exists."""
        conn = db.connect("SXC_PG_DSN")
        try:
            node_keys.check_types(conn, config.load(self.config_file(*changes)))
        except StageError as e:
            self.assertEqual(e.exit_code, EXIT_CONFIG)
            return str(e)
        finally:
            conn.close()
        return ""

    def test_every_type_that_works_passes(self):
        for relation in ("typed", "typed_parts", "typed_view"):
            with self.subTest(relation):
                self.assertEqual(self.asked(self.measures(*self.GOOD, relation=relation)), "")
        code, console, _result = self.build(cfg=self.config_file(self.measures(*self.GOOD)))
        self.assertEqual(code, EXIT_PASS, console)

    VALUES = ('item = ["x", "it\'s :odd"], item_varchar = ["x"], item_char = ["x"], item_domain = ["x"], small = ["1"], no = ["5"], '
              'big = [5], share = ["1.5"], amount = ["2"], day = ["2026-01-01"], at = ["2026-01-01 10:00+09"], made = ["2026-01-01"], '
              'grade = ["a"], flag = [true]')

    def filtered(self, *settings, relation: str = "typed") -> str:
        """The message that build stops with for a measure over the typed table with these lines, or ""."""
        conn = db.connect("SXC_PG_DSN")
        try:
            node_keys.check_filters(conn, config.load(self.config_file(self.measures(("sum", "share", "item", *settings), relation=relation))))
        except StageError as e:
            self.assertEqual(e.exit_code, EXIT_CONFIG)
            return str(e)
        finally:
            conn.close()
        return ""

    def test_every_filter_that_postgresql_takes_passes(self):
        for relation in ("typed", "typed_parts", "typed_view"):
            for line in (f"filter = {{ {self.VALUES} }}", f"filter_not = {{ {self.VALUES} }}",
                         'filter_normalized = { item = ["X"], item_varchar = ["X"], item_char = ["X"], item_domain = ["X"] }',
                         "filter_range = { small = { min_inclusive = 1 }, share = { min_exclusive = 0.5 }, amount = { max_inclusive = 9 }, "
                         "day = { min_inclusive = 2026-01-01 }, at = { max_inclusive = 2026-01-31 }, made = { min_exclusive = 2026-01-01 } }"):
                with self.subTest(line.split(" ")[0], relation=relation):
                    self.assertEqual(self.filtered(line, relation=relation), "")
        self.assertEqual(self.filtered('date_column = "at"', 'timezone = "Asia/Seoul"',
                                       "filter_range = { at = { min_inclusive = 2026-01-01 } }"), "")
        code, console, _result = self.build(cfg=self.config_file(self.measures(("sum", "share", "item", f"filter = {{ {self.VALUES} }}"))))
        self.assertEqual(code, EXIT_PASS, console)

    def test_a_filter_value_that_postgresql_refuses_is_named_with_the_type(self):
        for setting, column, value, kind in (
                ("filter", "no", '[">= 5"]', "integer"), ("filter_not", "no", '["5", "five"]', "integer"),
                ("filter", "small", '["40000"]', "smallint"), ("filter", "share", '["1,5"]', "numeric(12,3)"),
                ("filter", "amount", '["much"]', "sxc_demo.amount"), ("filter", "day", '["2026-13-01"]', "date"),
                ("filter", "at", '["soon"]', "timestamp with time zone"), ("filter", "grade", '["c"]', "sxc_demo.grade"),
                ("filter_not", "flag", '["maybe"]', "boolean"), ("filter_range", "no", "{ min_inclusive = 2026-01-01 }", "integer")):
            with self.subTest(setting=setting, column=column):
                good = 'big = { min_inclusive = 1 }' if setting == "filter_range" else 'item = ["x"]'
                self.assertEqual(self.filtered(f"{setting} = {{ {good}, {column} = {value} }}"),
                                 f"crosscheck.toml [measures.typed_0.{setting}]: {column} of sxc_demo.typed has the type {kind}, which "
                                 "does not take a value given here. Write values of that type")

    def test_other_errors_of_a_filter_are_left_to_the_checks_that_read_rows(self):
        self.assertEqual(self.filtered('filter = { note = ["5"] }', relation="typed_zero"), "")       # 22012, whatever the filter is
        self.assertEqual(self.filtered('filter = { note = [5] }', relation="typed_zero"), "")

    def test_a_filter_value_of_another_type_is_named_with_the_type(self):
        """PostgreSQL has no = for text and integer. build and cube passed, and verify had an HTTP 400 that did not name the filter."""
        for setting, column, value, kind in (
                ("filter", "item", "[5]", "text"), ("filter", "item_varchar", "[5]", "character varying(40)"), ("filter", "item_char", "[5]", "character(40)"),
                ("filter", "item_domain", "[5]", "sxc_demo.item_no"), ("filter", "grade", "[1]", "sxc_demo.grade"), ("filter", "flag", "[1]", "boolean"),
                ("filter", "day", "[20260101]", "date"), ("filter_not", "no", "[true]", "integer"), ("filter_not", "note", "[5]", "text"),
                ("filter_range", "day", "{ min_inclusive = 1 }", "date"), ("filter_range", "note", '{ max_exclusive = "1" }', "text")):
            with self.subTest(setting=setting, column=column):
                good = "big = { min_inclusive = 1 }" if setting == "filter_range" else 'share = ["1.5"]'
                self.assertEqual(self.filtered(f"{setting} = {{ {good}, {column} = {value} }}"),
                                 f"crosscheck.toml [measures.typed_0.{setting}]: {column} of sxc_demo.typed has the type {kind}, which "
                                 "PostgreSQL cannot compare with a value given here. Write values of that type (text in quotes), or cast the "
                                 "column in a view")
        self.assertEqual(self.filtered('filter_normalized = { item = ["X"], no = ["5"] }'),
                         "crosscheck.toml [measures.typed_0.filter_normalized]: no of sxc_demo.typed has the type integer, and only text has capital "
                         "letters and blanks. Use filter for this column")
        self.assertEqual(self.filtered("filter = { no = [5], small = [1], share = [1], amount = [2], big = [5] }"), "")

    def test_keys_of_other_types_and_measures_without_a_join_pass(self):
        nodes = ('[entities.numbered]\ntable = "sxc_demo.numbered"\nkey = ["id"]\n\n'
                 '[entities.graded]\ntable = "sxc_demo.graded"\nkey = ["grade"]\n\n')
        rows = [("sum", "share", "small", 'node = "numbered"'), ("sum", "share", "no", 'node = "numbered"'),
                ("sum", "share", "big", 'node = "numbered"'), ("sum", "share", "grade", 'node = "graded"'),
                ("sum", "share", "no", 'date_column = "day"'), ("sum", "share", "day", 'node = "typed"')]
        self.assertEqual(self.asked(self.measures(*rows, more=nodes)), "")

    def test_a_foreign_table_is_only_planned(self):
        if not self.admin("SELECT 1 FROM pg_available_extensions WHERE name = 'file_fdw'"):
            self.skipTest("the server has no file_fdw")
        place = self.scalar("SELECT current_setting('data_directory')").replace("'", "''") + "/no such file"
        self.admin("CREATE EXTENSION file_fdw", "CREATE SERVER files FOREIGN DATA WRAPPER file_fdw",
                   f"CREATE FOREIGN TABLE sxc_demo.far (item text) SERVER files OPTIONS (filename '{place}')",
                   f'GRANT SELECT ON sxc_demo.far TO "{self.fx.check}"')
        far = ('[entities.far]\ntable = "sxc_demo.far"\nkey = ["item"]\n\n[measures.far]\nentity = "far"\nagg = "{}"\n'
               'column = "item"\nby = "item"\n\n[measures.firm_open]\n')
        self.assertEqual(self.asked(("[measures.firm_open]\n", far.format("count"))), "")
        self.assertIn("[measures.far.column]", self.asked(("[measures.firm_open]\n", far.format("sum"))))

    def test_an_aggregate_that_does_not_exist_is_named(self):
        for agg, column, kind in (("sum", "note", "text"), ("sum", "item_varchar", "character varying(40)"), ("sum", "day", "date"),
                                  ("sum", "item_domain", "sxc_demo.item_no"), ("min", "doc", "json"), ("sum", "grade", "sxc_demo.grade")):
            with self.subTest(agg=agg, column=column):
                self.assertIn(f"crosscheck.toml [measures.typed_1.column]: PostgreSQL has no {agg} for {column}, whose type is "
                              f"{kind}. ", self.asked(self.measures(("count", column, "item"), (agg, column, "item"))))

    def test_a_by_that_cannot_be_compared_with_the_key_is_named(self):
        numbered = '[entities.numbered]\ntable = "sxc_demo.numbered"\nkey = ["id"]\n\n'
        for by, kind, fits in (("no", "integer", " (its type fits entities.numbered)"), ("day", "date", ""), ("grade", "sxc_demo.grade", "")):
            with self.subTest(by):
                self.assertIn(f"crosscheck.toml [measures.typed_0.by]: PostgreSQL cannot compare {by} ({kind}) with part_id (text), "
                              "the key of entities.part. ", self.asked(self.measures(("sum", "share", by, 'node = "part"'))))
                self.assertIn(f"crosscheck.toml [measures.typed_0.node]: node is not set, so entities.part is used, and PostgreSQL cannot "
                              f"compare {by} ({kind}) with its key part_id (text). Set node to the entity whose key {by} holds{fits}, or "
                              "correct measures.typed_0.by", self.asked(self.measures(("sum", "share", by), more=numbered)))
        graded = '[entities.graded]\ntable = "sxc_demo.graded"\nkey = ["grade"]\n\n'
        self.assertIn("PostgreSQL cannot compare colour (sxc_demo.colour) with grade (sxc_demo.grade), the key of entities.graded. ",
                      self.asked(self.measures(("sum", "share", "colour", 'node = "graded"'), more=graded)))

    def test_a_node_column_that_is_no_key_is_named_with_its_count(self):
        """The key of the node was the mistake and the message named the correct `by`: node_key would have counted, but the
        stage stopped before it. A column that is no key but has the right type is still left to node_key."""
        place = '[entities.place]\ntable = "sxc_demo.typed"\nkey = ["small"]\n\n'
        self.assertIn("crosscheck.toml [entities.place.key]: 1 value(s) of small are in more than one row of sxc_demo.typed, and "
                      "PostgreSQL cannot compare small (smallint) with item (text), the by of measures.typed_0. Name the column that "
                      "identifies one row, or make table a view with one row per small",
                      self.asked(self.measures(("sum", "share", "item", 'node = "place"'), more=place)))
        code, console, result = self.build(cfg=self.config_file(self.measures(("sum", "share", "no", 'node = "place"'), more=place)))
        self.assertEqual((code, protect.check_of(result, "node_key:place")["detail"]["duplicate_keys"]), (EXIT_FAIL, 1), console)

    def test_the_build_stops_before_it_makes_anything(self):
        part = '[entities.part]\ntable = "sxc_demo.part"\nkey = ["part_id"]\n'
        titled = part.replace("entities.part", "entities.titled") + "\n"
        for change, wanted, *other in (
                (self.measures(("sum", "share", "item", 'filter = { no = [">= 5"] }')),
                 "[measures.typed_0.filter]: no of sxc_demo.typed has the type integer, which does not take a value given here. "),
                (self.measures(("sum", "note", "item")), "[measures.typed_0.column]: PostgreSQL has no sum for note, whose type"),
                ((part, part.replace("sxc_demo.part", "sxc_demo.part_numbered").replace("part_id", "row_no")),
                 "[entities.part.key]: PostgreSQL cannot compare row_no (integer) with by of any measure joined to this entity, "
                 "such as part_id (text) in measures.firm_open. "),
                (self.measures(("sum", "share", "no")),
                 "[measures.typed_0.node]: node is not set, so entities.part is used, and ", "measures.typed_0.by"),
                (self.measures(("sum", "share", "no", 'node = "titled"'), more=titled),
                 "[measures.typed_0.by]: PostgreSQL cannot compare no (integer) with part_id (text), the key of entities.titled. ",
                 "entities.titled.key")):
            with self.subTest(wanted):
                self.setUp()
                code, console, result = self.build(cfg=self.config_file(change))
                self.assertEqual(code, EXIT_CONFIG, console)
                self.assertEqual(([c["id"] for c in result["checks"]], self.relations()), (["stage"], []))
                self.assertIn("crosscheck.toml " + wanted, result["checks"][0]["detail"]["message"])
                places = " or ".join(f"[{entry}]" for entry in (wanted[1:].split("]")[0], *other))
                self.assertIn(f"next: correct {places} in crosscheck.toml, then rerun build", console)

    def test_a_view_over_a_function_that_is_gone_is_not_a_mistake_of_the_measure(self):
        """The function in the view is planned with the query, so its error has the SQLSTATE of a missing aggregate."""
        self.admin(f'SET ROLE "{self.fx.owner}"', "SET search_path = sxc_demo",
                   "CREATE FUNCTION later(integer) RETURNS integer LANGUAGE plpgsql AS 'BEGIN RETURN $1; END'",
                   "CREATE FUNCTION outer_one(integer) RETURNS integer LANGUAGE sql STABLE AS 'SELECT sxc_demo.later($1)'",
                   "CREATE VIEW typed_broken AS SELECT item, sxc_demo.outer_one(no) AS no FROM typed",
                   "DROP FUNCTION later(integer)", f'GRANT SELECT ON typed_broken TO "{self.fx.check}"')
        with self.assertRaises(Exception) as caught:
            self.as_check('EXPLAIN SELECT sum(t."no") FROM sxc_demo.typed_broken t')
        self.assertEqual(caught.exception.args[0]["C"], "42883")
        self.assertEqual(self.asked(self.measures(("sum", "no", "item"), relation="typed_broken")), "")


class WrongKeyTest(DatabaseCase):
    """The key of the node table is another unique column, as with an id and a code: nothing in the data finds it."""

    database = "wrong_key"
    PART = '[entities.part]\ntable = "sxc_demo.part"\nkey = ["part_id"]\n'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        self = cls("test_a_few_missing_items_are_a_matter_of_the_data")
        self.admin(f'SET ROLE "{cls.fx.owner}"', "SET search_path = sxc_demo",
                   "CREATE VIEW part_titled AS SELECT 'T-' || part_id AS title, p.* FROM part p",
                   "CREATE VIEW part_few AS SELECT * FROM part WHERE part_id NOT IN "
                   "(SELECT child_id FROM bom_line ORDER BY child_id LIMIT 2)",
                   f'GRANT SELECT ON ALL TABLES IN SCHEMA sxc_demo TO "{cls.fx.check}"')

    def part(self, table: str, key: str):
        return self.config_file((self.PART, self.PART.replace("sxc_demo.part", f"sxc_demo.{table}").replace("part_id", key)))

    def test_a_few_missing_items_are_a_matter_of_the_data(self):
        code, _console, result = self.build(cfg=self.part("part_few", "part_id"))
        self.assertEqual(code, EXIT_FAIL)
        self.assertEqual(result["next_safe_action"],
                         "shapes failed: inspect the violating keys in sxc_out.v_shape_child_exists, then fix the data or the "
                         "[[shapes]] entries; then rerun build")

    def test_build_and_verify_name_the_key(self):
        path = self.part("part_titled", "title")
        code, console, result = self.build(cfg=path)
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertTrue(result["next_safe_action"].startswith(
            "entities.part.key: no child_id of sxc_demo.bom_line is in title of sxc_demo.part_titled, so compare this key with path "
            "(child_id) of shapes[0] child_exists first; shapes failed: "), result["next_safe_action"])
        if not (cube_run.installed(cube_run.cube_home()) and shutil.which("node")):
            self.skipTest("the part with Cube needs the Cube adapter (SXC_CUBE_HOME) with node on PATH")
        options = ("--config", str(path), "--out", str(self.last_out))
        self.assertEqual(protect.cli("cube", *options)[0], EXIT_PASS)
        code, console = protect.cli("verify", "--only", "v1,v2,v3", *options)
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertRegex(console, r"FAIL +v3:additive:m_on_hand\.value:part\.part_class .*no_value_joined=True")
        step = console.split("next: ", 1)[1]
        self.assertTrue(step.startswith("entities.part.key: columns part_class, "), step)
        self.assertIn("Compare title of sxc_demo.part_titled with measures.firm_open.by (part_id), ", step)
        self.assertNotIn("also look at", step)


del DatabaseCase

if __name__ == "__main__":
    unittest.main()
