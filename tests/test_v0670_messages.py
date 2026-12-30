"""v0.67.0: a mistake in crosscheck.toml is named at the entry where it stands, and the console shows the whole message.

No database is needed. What only PostgreSQL can show is in test_v0670_messages_pg.py.
"""

import contextlib
import copy
import io
import re
import shutil
import tempfile
import unittest
from dataclasses import fields
from datetime import date
from decimal import Decimal
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import config, console, cube_gen, marks, naming, node_keys, shapes, stage_build
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")


class ConsoleTest(unittest.TestCase):
    def stopped(self, stage: str, old: str, new: str) -> str:
        """The console of a stage that refuses the demo configuration with one change."""
        self.assertEqual(DEMO.count(old), 1, old)
        said = io.StringIO()
        with tempfile.TemporaryDirectory(prefix="sxc_t_messages_") as d:
            path = Path(d) / "crosscheck.toml"
            path.write_text(DEMO.replace(old, new), encoding="utf-8", newline="\n")
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                code = sxc.main([stage, "--config", str(path), "--out", str(Path(d) / "out")])
        self.assertEqual(code, EXIT_CONFIG, said.getvalue())
        return said.getvalue()

    def test_the_wrong_key_comes_first_and_the_list_of_allowed_keys_is_whole(self):
        """The console cut a message after 300 characters: for [verify] inside the list and before the wrong key."""
        allowed = ", ".join(f.name for f in fields(config.Verify))
        message = f"message=crosscheck.toml [verify]: unknown configuration key sweepk (allowed: {allowed})"
        self.assertGreater(len(message), sxc.BRIEF)
        for stage in ("build", "verify"):
            with self.subTest(stage):
                text = self.stopped(stage, "sweep_k = 40", "sweepk = 40")
                self.assertIn(message + "\n", text)
                self.assertIn(f"next: correct [verify] in crosscheck.toml, then rerun {stage}", text)

    def test_a_key_that_is_no_plain_name_is_not_repeated(self):
        text = self.stopped("build", "sweep_k = 40", '"p4ss=word" = 40')
        self.assertIn("crosscheck.toml [verify]: unknown configuration key (allowed: sweep_k, ", text)
        self.assertNotIn("p4ss", text)

    def test_only_the_message_of_a_stopped_stage_is_whole(self):
        long, res = "crosscheck.toml [verify]: " + "x" * 900, Result("build")
        res.add("stage", "error", "", message=long)
        res.add("shape:a", "error", "shapes[0] a", reason="y" * 900)
        stage, shape = (console.check_line("ERROR", c, sxc.BRIEF) for c in res.checks)
        self.assertTrue(stage.endswith("message=" + long), stage)
        self.assertEqual(len(shape.partition("reason=")[2]), sxc.BRIEF - len("reason="))


class NameLengthTest(unittest.TestCase):
    """PostgreSQL ends a name after 63 characters, and build and cube make longer names from the ids. A hierarchy of 53
    characters passed build and stopped cube, one of 56 ended build with an internal error, and no message gave a length."""

    KINDS = {   # section -> (the id in the demo, how the texts of the demo write it, the longest id, the names made from it)
        "hierarchies": ("has_component", r"\bhas_component(?=\]|\"|_)", 52, lambda cfg, n: (
            naming.closure_table(cfg, n), naming.cycles_table(cfg, n), naming.cube_ancestor(n), naming.cube_descendant(n))),
        "shapes": ("qty_positive", r"\bqty_positive\b", 55, lambda cfg, n: (naming.shape_view(cfg, n),)),
        "measures": ("on_hand", r"(?<=measures\.)on_hand\b|(?<=\bm_)on_hand\b", 61, lambda cfg, n: (naming.cube_measure(n),)),
        "entities": ("stock", r"(?<=entities\.)stock\b|(?<=\")stock(?=\")", 63, lambda cfg, n: (naming.cube_entity(n),)),
        "gold": ("q01_explosion", r"(?<=\")q01_explosion(?=\")", 63, lambda cfg, n: ())}

    def load(self, section: str, length: int):
        old, pattern, _longest, _made = self.KINDS[section]
        text, places = re.subn(pattern, old[0] * length, DEMO)
        self.assertGreater(places, 0)
        return config.loads(text.encode("utf-8"), pgfixture.DEMO_CONFIG), old[0] * length

    def test_the_longest_allowed_id_gives_names_that_postgresql_takes(self):
        for section, (_old, _pattern, longest, made) in self.KINDS.items():
            with self.subTest(section):
                cfg, name = self.load(section, longest)
                self.assertLessEqual(max([len(n.rpartition(".")[2]) for n in made(cfg, name)], default=0), 63)

    def test_one_character_more_is_refused_at_its_entry_with_the_limit(self):
        """Also where a gold query uses the closure, which used to be named instead of the hierarchy."""
        place = {"hierarchies": "hierarchies.{}", "shapes": "shapes[1] {}", "measures": "measures.{}", "entities": "entities.{}",
                 "gold": "gold[0] {}"}
        for section, (_old, _pattern, longest, _made) in self.KINDS.items():
            for length in (longest + 1, 64, 90):
                with self.subTest(section, length=length), self.assertRaises(StageError) as caught:
                    _cfg, _name = self.load(section, length)
                name = self.KINDS[section][0][0] * length
                self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
                self.assertTrue(str(caught.exception).startswith(f"crosscheck.toml [{place[section].format(name)}]: the name has "
                                                                 f"{length} characters, at most {longest} are allowed"),
                                str(caught.exception))

    def test_a_name_of_another_form_keeps_its_message(self):
        with self.assertRaises(StageError) as caught:
            config.loads(DEMO.replace("qty_positive", "Qty-Positive").encode("utf-8"), pgfixture.DEMO_CONFIG)
        self.assertEqual(str(caught.exception),
                         "crosscheck.toml [shapes[1] Qty-Positive]: invalid identifier: 'Qty-Positive' (use ^[a-z_][a-z0-9_]*$)")


class SameColumnTest(unittest.TestCase):
    def test_parent_and_child_with_the_same_column_are_refused(self):
        """Every row was a cycle of one item, and build asked for other rows or on_cycle = "report"."""
        with self.assertRaises(StageError) as caught:
            config.loads(DEMO.replace('child = "child_id"', 'child = "parent_id"').encode("utf-8"), pgfixture.DEMO_CONFIG)
        self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
        self.assertEqual(str(caught.exception),
                         "crosscheck.toml [hierarchies.has_component]: parent and child are the same column 'parent_id': name the "
                         "column of the item above as parent and the column of the item below it as child")

    def test_the_two_columns_the_other_way_round_are_loaded(self):
        text = DEMO.replace('parent = "parent_id"\nchild = "child_id"', 'parent = "child_id"\nchild = "parent_id"')
        self.assertNotEqual(text, DEMO)
        h = config.loads(text.encode("utf-8"), pgfixture.DEMO_CONFIG).hierarchies["has_component"]
        self.assertEqual((h.parent, h.child), ("child_id", "parent_id"))


class TypeConn:
    """pg8000 stand-in that refuses the EXPLAIN statements which hold a text, with the SQLSTATE given for it. `counted` is
    what the scan of the node table finds, (rows without a key, repeated keys), or the SQLSTATE it ends with."""

    def __init__(self, refused: dict, types: dict, counted=(0, 0)):
        self.refused, self.types, self.counted, self.asked = refused, types, counted, []

    def run(self, sql: str, **params):
        if "format_type" in sql:
            return [[self.types.get(params["c"], "text")]]
        if sql.startswith("SELECT coalesce(sum(n) FILTER"):
            self.asked.append("counted")
            if isinstance(self.counted, str):
                raise Exception({"S": "ERROR", "C": self.counted, "M": "a message that no result repeats"})
            return [list(self.counted)]
        if sql.startswith("EXPLAIN "):
            self.asked.append(sql.removeprefix("EXPLAIN "))
            code = next((code for text, code in self.refused.items() if text in sql), "")
            if code:
                raise Exception({"S": "ERROR", "C": code, "M": "a message that no result repeats"})
        elif not sql.startswith(("BEGIN", "SET LOCAL", "ROLLBACK", "SAVEPOINT", "RELEASE")):
            raise AssertionError(sql)
        return []


class MeasureTypeTest(unittest.TestCase):
    """build asks PostgreSQL whether the aggregate and the join of every measure exist for the types of their columns.
    Before, build and cube passed, and verify named the correct gold query after HTTP 400."""

    def setUp(self):
        self.cfg = config.load(pgfixture.DEMO_CONFIG)

    def change(self, *changes) -> None:
        """The demo configuration with changed lines, read as a stage reads it."""
        text = DEMO
        for old, new in changes:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        with tempfile.TemporaryDirectory(prefix="sxc_t_messages_") as d:
            shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", Path(d) / "gold")
            path = Path(d) / "crosscheck.toml"
            path.write_text(text, encoding="utf-8", newline="\n")
            self.cfg = config.load(path)

    def stop(self, refused: dict, counted=(0, 0), **types) -> str:
        """The message build stops with, or "" when it goes on. `step` is the next step that the message brings along; without
        one the console says to correct the entry of the message."""
        self.conn, self.step = TypeConn(refused, types, counted), ""
        try:
            node_keys.check_types(self.conn, self.cfg)
        except StageError as e:
            self.step = getattr(e, "next_action", "")
            self.assertEqual(e.exit_code, EXIT_CONFIG)
            self.assertLessEqual(len(re.findall(r"\.(?: |$)", str(e))), 2, str(e))
            self.assertNotIn("no result repeats", str(e))
            return str(e)
        return ""

    def test_nothing_is_asked_twice_and_nothing_stops_when_postgresql_has_everything(self):
        self.assertEqual(self.stop({}), "")
        self.assertEqual(self.conn.asked, [
            'SELECT sum(t."qty_open") FROM "sxc_demo"."sales_order" t',
            'SELECT 1 FROM "sxc_demo"."part" n, "sxc_demo"."sales_order" t WHERE n."part_id" = t."part_id"',
            'SELECT sum(t."qty") FROM "sxc_demo"."stock" t',
            'SELECT 1 FROM "sxc_demo"."part" n, "sxc_demo"."stock" t WHERE n."part_id" = t."part_id"'])

    def test_the_question_uses_the_expression_of_the_cube_model(self):
        types = {c: "text" for c in ("part_id", "location_id", "qty", "qty_open", "status", "due_date", "order_id")}
        self.stop({})
        for m in self.cfg.measures.values():
            value = f'{m.agg}(t."{m.column}")'
            self.assertTrue(any(value in sql for sql in self.conn.asked), m.name)
            if not m.date_column:
                self.assertIn(value, cube_gen.measure_cube(self.cfg, m, types)["sql"])

    def filters(self, refused: dict, **settings) -> str:
        """What check_filters stops with for on_hand with these filters; self.conn.asked holds what it asked."""
        m = self.cfg.measures["on_hand"]
        for key in node_keys.FILTERS:
            setattr(m, key, settings.get(key, {}))
        self.conn = TypeConn(refused, {"priority": "integer"})
        self.cfg.measures = {"on_hand": m}
        try:
            node_keys.check_filters(self.conn, self.cfg)
        except StageError as e:
            self.assertEqual(e.exit_code, EXIT_CONFIG)
            return str(e)
        return ""

    def test_a_filter_value_that_the_type_of_its_column_refuses_is_named_without_the_value(self):
        """`>= 5` on an integer passed doctor, build and cube, and verify had an HTTP 400 for every query of the measure."""
        for code in ("22P02", "22007", "22008", "22003"):
            for setting in ("filter", "filter_not"):
                with self.subTest(code=code, setting=setting):
                    said = self.filters({"'>= 5'": code}, **{setting: {"location_id": ["MAIN"], "priority": [">= 5"]}})
                    self.assertEqual(said, f"crosscheck.toml [measures.on_hand.{setting}]: priority of sxc_demo.stock has the type "
                                           "integer, which does not take a value given here. Write values of that type")
        said = self.filters({"IN ('FIRM')": "22P02"}, filter={"priority": ["FIRM"]}, filter_not={"location_id": ["X"]})
        self.assertIn("[measures.on_hand.filter]: priority of", said)

    def test_only_a_refused_value_stops_the_build(self):
        wrong = {"filter": {"priority": [">= 5"]}}
        for code in ("42501", "42P01", "57014"):
            self.assertEqual(self.filters({"'>= 5'": code}, **wrong), "", code)
        for code in ("22012", "42883"):
            self.assertEqual(self.filters({'FROM "sxc_demo"."stock"': code}, **wrong), "", "the column itself cannot be planned")
        self.assertIn("which PostgreSQL cannot compare with a value given here", self.filters({"'>= 5'": "42883"}, **wrong))

    def test_a_filter_is_asked_once_and_as_the_model_writes_it(self):
        self.assertEqual((self.filters({}), self.conn.asked), ("", []))
        node_keys.check_filters(None, self.cfg)                     # without a filter not even a transaction
        settings = {"filter": {"status": ["FIRM"]}, "filter_normalized": {"location_id": ["MAIN", "SUB"]},
                    "filter_not": {"priority": ["9"]}, "filter_range": {"priority": {"min_inclusive": Decimal(1)}}}
        self.assertEqual((self.filters({}, **settings), len(self.conn.asked)), ("", 4))
        for clause, asked in zip(cube_gen.where_clauses(self.cfg.measures["on_hand"])[1:], self.conn.asked, strict=True):
            self.assertTrue(asked.endswith(f'FROM "sxc_demo"."stock" t WHERE t."part_id" IS NOT NULL AND {clause}'), asked)
        self.cfg.measures["on_hand"].timezone = "Asia/Seoul"        # a zone that PostgreSQL does not know has class 22 too
        self.filters({}, filter_range={"priority": {"min_inclusive": date(2026, 1, 1)}})
        self.assertTrue(self.conn.asked[0].endswith("AND t.\"priority\" >= '2026-01-01 00:00:00 UTC'"), self.conn.asked)

    def test_an_aggregate_that_postgresql_does_not_have_is_named_with_its_type(self):
        self.cfg.measures["consigned"].column = "location_id"
        self.assertEqual(self.stop({'sum(t."location_id")': "42883"}, location_id="character varying(20)"),
                         "crosscheck.toml [measures.consigned.column]: PostgreSQL has no sum for location_id, whose type is "
                         "character varying(20). Name the column that holds the values, or choose another agg")

    ON_HAND = '[measures.on_hand]\nentity = "stock"\ncolumn = "qty"\nagg = "sum"\nby = "part_id"\n'
    FIRM = 'by = "part_id"\nfilter = { status = ["FIRM"] }\nclosure_join = "ancestor"\n'
    ORDERS = '[measures.orders]\nentity = "sales_order"\ncolumn = "order_id"\nagg = "count"\nby = "order_id"\n\n'
    BOTH = "correct [{}] or [{}] in crosscheck.toml, then rerun build"

    def test_a_by_of_another_type_than_the_key_is_named_with_both_types(self):
        """Both sides, because the types do not say which of them is wrong."""
        self.change((self.ON_HAND, self.ON_HAND.replace("part_id", "location_no") + 'node = "part"\n'))
        self.assertEqual(self.stop({'= t."location_no"': "42883"}, location_no="integer"),
                         "crosscheck.toml [measures.on_hand.by]: PostgreSQL cannot compare location_no (integer) with part_id "
                         "(text), the key of entities.part. Name the column of sxc_demo.stock that holds this key, or correct "
                         "entities.part.key")
        self.assertEqual(self.step, "")   # parent_id and the other measures fit part_id, so the next step keeps to `by`

    def test_the_next_step_names_the_key_as_well_when_nothing_fits_it(self):
        """One measure and a unique column that is not the key: the next step named only `by`, which was right."""
        place = '[entities.place]\ntable = "sxc_demo.place"\nkey = ["place_code"]\n\n'
        self.change((self.ON_HAND, place + self.ON_HAND.replace("part_id", "place_no") + 'node = "place"\n'))
        refused = {'= t."place_no"': "42883"}
        start = "crosscheck.toml [measures.on_hand.by]: PostgreSQL cannot compare place_no (integer) with place_code (text), the key "
        self.assertTrue(self.stop(refused, place_no="integer").startswith(start))
        self.assertEqual(self.step, self.BOTH.format("measures.on_hand.by", "entities.place.key"))
        self.cfg.measures["consigned"].node = "place"      # its part_id can be compared with place_code
        self.assertTrue(self.stop(refused, place_no="integer").startswith(start))
        self.assertEqual(self.step, "")

    def test_a_node_that_the_file_leaves_out_is_named_itself(self):
        """The user never wrote entities.part here: `by` can be right, and the entity it belongs to is missing."""
        start = ("crosscheck.toml [measures.on_hand.node]: node is not set, so entities.part is used, and PostgreSQL cannot compare "
                 "{} (integer) with its key part_id (text). Set node to the entity whose key {} holds")
        for by, refused, fits in (
                ("order_id", 'n."part_id" = t."order_id"', " (its type fits entities.sales_order)"),
                ("location_no", 'n."part_id" = t."location_no"', " (its type fits entities.sales_order)"),
                ("location_no", '= t."location_no"', "")):
            with self.subTest(by=by, fits=fits):
                self.change((self.ON_HAND, self.ON_HAND.replace("part_id", by)))
                self.assertEqual(self.stop({refused: "42883"}, **{by: "integer"}),
                                 start.format(by, by) + fits + ", or correct measures.on_hand.by")
                self.assertEqual(self.step, self.BOTH.format("measures.on_hand.node", "measures.on_hand.by"))

    def test_the_key_of_the_own_rows_is_rather_a_wrong_by_than_a_missing_node(self):
        """The step led to node alone and offered the measure's own entity. With it build and cube passed, and verify asked for
        node again after HTTP 400."""
        refused = {'n."part_id" = t."order_id"': "42883"}
        self.change((self.ON_HAND, self.ORDERS + self.ON_HAND))
        self.assertEqual(self.stop(refused, order_id="integer"),
                         "crosscheck.toml [measures.orders.by]: node is not set, so entities.part is used, and PostgreSQL cannot compare "
                         "order_id (integer) with its key part_id (text). Name the column of sxc_demo.sales_order that holds this key "
                         "(order_id is the key of the measure's own rows), or set node to the entity whose key order_id holds")
        self.assertEqual(self.step, self.BOTH.format("measures.orders.by", "measures.orders.node"))
        head = '[entities.order_head]\ntable = "sxc_demo.order_head"\nkey = ["order_id"]\n\n'   # another entity has this key
        self.change((self.ON_HAND, head + self.ORDERS + self.ON_HAND))
        self.assertIn(" Set node to the entity whose key order_id holds (its type fits entities.order_head), or correct "
                      "measures.orders.by", self.stop(refused, order_id="integer"))
        self.assertEqual(self.step, self.BOTH.format("measures.orders.node", "measures.orders.by"))
        self.change((self.ON_HAND, self.ORDERS.replace('by = "order_id"', 'by = "customer_no"') + self.ON_HAND))
        self.assertIn(" Set node to the entity whose key customer_no holds, or correct measures.orders.by",
                      self.stop({'n."part_id" = t."customer_no"': "42883"}, customer_no="integer"))

    def test_an_entity_with_the_name_of_the_column_is_offered_alone(self):
        more = "".join(f'[entities.{name}]\ntable = "sxc_demo.{name}"\nkey = ["{key}"]\n\n'
                       for name, key in (("place", "place_id"), ("customer", "customer_id"), ("staff", "staff_id")))
        for by, wanted in (("customer_id", " (its type fits entities.customer), "),
                           ("made_by", " (its type fits entities.sales_order, entities.place, entities.customer and 1 more), ")):
            with self.subTest(by):
                self.change((self.ON_HAND, more + self.ON_HAND.replace("part_id", by)))
                self.assertIn(wanted, self.stop({f'n."part_id" = t."{by}"': "42883"}, **{by: "integer"}))

    def test_a_measure_joined_to_the_closure_keeps_by_when_node_is_left_out(self):
        """closure_join needs a node of the hierarchy in `by`, so another entity is no way out."""
        self.change((self.FIRM, self.FIRM.replace("part_id", "order_id")))
        text = self.stop({'n."part_id" = t."order_id"': "42883"}, order_id="integer")
        self.assertTrue(text.startswith("crosscheck.toml [measures.firm_open.by]: PostgreSQL cannot compare order_id (integer) with "
                                        "part_id (text), the key of entities.part. "), text)
        self.assertNotIn("node", text)
        self.assertEqual(self.step, "")

    def test_a_column_that_is_no_key_is_named_with_its_counts(self):
        """Repeated or empty keys are certain; the types alone leave open which side is wrong. The column can still be the right
        one, in a table that repeats its rows, so the step offers the table as node_key does."""
        self.change((self.ON_HAND, self.ON_HAND.replace("part_id", "location_no") + 'node = "part"\n'))
        refused = {'= t."location_no"': "42883"}
        for counted, said in (((0, 4), "4 value(s) of part_id are in more than one row of sxc_demo.part"),
                              ((2, 0), "part_id is NULL in 2 row(s) of sxc_demo.part"),
                              ((2, 4), "4 value(s) of part_id are in more than one row of sxc_demo.part and part_id is NULL in 2 "
                                       "row(s) of sxc_demo.part")):
            with self.subTest(counted=counted):
                self.assertEqual(self.stop(refused, counted, location_no="integer"),
                                 f"crosscheck.toml [entities.part.key]: {said}, and PostgreSQL cannot compare part_id (text) with "
                                 "location_no (integer), the by of measures.on_hand. Name the column that identifies one row, or make "
                                 "table a view with one row per part_id")
                self.assertEqual(self.step, self.BOTH.format("entities.part.key", "entities.part.table"))
        for counted in ((0, 0), "57014"):      # a key, or nothing known about it: the types decide
            with self.subTest(counted=counted):
                self.assertIn("[measures.on_hand.by]", self.stop(refused, counted, location_no="integer"))
                self.assertEqual(self.conn.asked.count("counted"), 1)
        self.setUp()                           # and nothing is counted while every join exists: node_key does that later
        self.assertEqual((self.stop({}, (0, 4)), self.conn.asked.count("counted")), ("", 0))

    def test_a_key_that_no_measure_can_be_compared_with_is_named_itself(self):
        self.cfg.entities["part"].key = ["row_no"]
        self.assertEqual(self.stop({'n."row_no" = t.': "42883"}, row_no="bigint"),
                         "crosscheck.toml [entities.part.key]: PostgreSQL cannot compare row_no (bigint) with by of any measure "
                         "joined to this entity, such as part_id (text) in measures.firm_open. Name the column of sxc_demo.part "
                         "that holds the values of these columns")
        self.assertEqual(self.step, "")

    def test_two_measures_with_one_column_are_one_witness(self):
        self.change((self.ON_HAND, self.ON_HAND + 'node = "part"\n'))
        self.cfg.measures = {name: self.cfg.measures[name] for name in ("on_hand", "consigned")}
        text = self.stop({'= t."part_id"': "42883"}, part_id="integer")
        self.assertTrue(text.startswith("crosscheck.toml [measures.on_hand.by]: "), text)

    def test_the_parent_of_the_hierarchy_is_a_witness_for_the_key(self):
        """A key that fits the hierarchy is not the mistake, however many measures do not fit it; one that fits neither is."""
        self.change((self.ON_HAND, self.ON_HAND.replace("part_id", "order_id")))
        self.cfg.measures = {name: self.cfg.measures[name] for name in ("on_hand", "consigned")}
        self.cfg.measures["consigned"].by = "location_no"
        text = self.stop({'n."part_id" = t."order_id"': "42883", 'n."part_id" = t."location_no"': "42883"})
        self.assertTrue(text.startswith("crosscheck.toml [measures.on_hand.node]: "), text)
        lines = '[measures.lines]\nentity = "bom_line"\ncolumn = "qty_per"\nagg = "sum"\nby = "parent_id"\n\n'
        for only in ("on_hand", "lines"):      # lines: the parent column itself, which two entries name then
            with self.subTest(only):
                self.change((self.ON_HAND, lines + self.ON_HAND))
                self.cfg.measures = {only: self.cfg.measures[only]}
                self.cfg.entities["part"].key = ["row_no"]
                text = self.stop({'n."row_no" = t.': "42883"}, row_no="bigint")
                self.assertTrue(text.startswith("crosscheck.toml [entities.part.key]: PostgreSQL cannot compare row_no (bigint) "), text)

    def test_config_md_says_which_entry_the_message_names(self):
        """The row of `by` said "node when this entry leaves it out", also with closure_join, and that a key is named as soon as
        nothing fits it, also with one measure. Each part of the sentence stands beside the message it describes."""
        path = pgfixture.DEMO_CONFIG.parents[1] / "skills/semantic-crosscheck/references/config.md"
        section = path.read_text(encoding="utf-8").partition("\n## `[measures.<name>]`\n")[2]      # a lookup has a row `by`, too
        row = next(line for line in section.splitlines() if line.startswith("| `by` |"))
        rule = row.partition(" The message names ")[2].removesuffix(" |")
        place = '[entities.place]\ntable = "sxc_demo.place"\nkey = ["place_code"]\n\n'
        other = self.ON_HAND.replace("part_id", "place_no")
        key, node, both = [part.strip() for part in rule.split(";")]
        self.assertIn("(without a hierarchy, two measures with different columns have to show it)", key)
        self.assertEqual(node, "`node` and `by` when this entry leaves `node` out and has no `closure_join`")
        self.assertEqual(both, "and otherwise `by` and the key.")
        for case, change, column, counted, place_of, also in (
                ("repeated values", (self.ON_HAND, place + other + 'node = "place"\n'), "place_no", (0, 1), "entities.place.key", ""),
                ("one measure", (self.ON_HAND, place + other + 'node = "place"\n'), "place_no", (0, 0), "measures.on_hand.by",
                 "entities.place.key"),
                ("node left out", (self.ON_HAND, other), "place_no", (0, 0), "measures.on_hand.node", "measures.on_hand.by"),
                ("and closure_join", (self.FIRM, self.FIRM.replace("part_id", "place_no")), "place_no", (0, 0),
                 "measures.firm_open.by", "entities.part.key")):
            with self.subTest(case):
                self.change(change)
                text = self.stop({f'= t."{column}"': "42883"}, counted)
                self.assertTrue(text.startswith(f"crosscheck.toml [{place_of}]: "), text)
                self.assertIn(also, text)
                self.assertEqual("node" in text, case == "node left out", text)

    def test_only_a_missing_function_or_operator_counts(self):
        """A timeout, a lacking privilege or a missing file is reported by the checks that read the rows."""
        for code in ("57014", "42501", "58P01", "42P22", "XX000"):
            with self.subTest(code):
                self.assertEqual(self.stop({"SELECT": code}), "")

    def test_a_relation_that_cannot_be_planned_says_nothing_about_the_types(self):
        """A view over a function that is gone gives the same SQLSTATE for every query."""
        self.assertEqual(self.stop({'"sxc_demo"."stock"': "42883"}), "")
        self.assertEqual(self.stop({'"sxc_demo"."part"': "42883"}), "")

    def test_a_key_without_an_equality_operator_stays_with_its_own_check(self):
        """node_key:<entity> reports it as an error of the key."""
        self.assertEqual(self.stop({'n."part_id" = ': "42883", 'WHERE a."part_id" = b."part_id"': "42883"}), "")

    def test_a_measure_that_cube_does_not_join_is_not_asked_for_a_join(self):
        dated, pair = copy.deepcopy(self.cfg), copy.deepcopy(self.cfg)
        dated.measures = {"firm_open_dated": dated.measures["firm_open_dated"]}
        pair.entities["part"].key = ["part_id", "name"]
        for cfg in (dated, pair):
            self.cfg = cfg
            self.assertEqual(self.stop({" = ": "42883"}), "")
            self.assertFalse([sql for sql in self.conn.asked if " = " in sql])


class ShapeConn:
    """pg8000 stand-in for the shape views of build: how many rows violate, and whether one row finds its key."""

    def __init__(self, violations: int, found):
        self.violations, self.found, self.asked = violations, found, []

    def run(self, sql: str, **params):
        if sql.startswith("SELECT count(*) FROM"):
            return [[self.violations]]
        if sql.startswith("SELECT EXISTS "):
            self.asked.append(sql)
            if isinstance(self.found, str):
                raise Exception({"C": self.found})
            return [[self.found]]
        return []


class KeyOfAClassShapeTest(unittest.TestCase):
    """When no row of the target finds its item, the key of the class entity is a likelier mistake than every row."""

    NEXT = ("shapes failed: inspect the violating keys in sxc_out.v_shape_child_exists, then fix the data or the [[shapes]] "
            "entries; then rerun build")

    def setUp(self):
        self.cfg = config.load(pgfixture.DEMO_CONFIG)
        self.cfg.shapes = [s for s in self.cfg.shapes if s.id == "child_exists"]
        self.cfg.source.output_schema = "sxc_out"

    def step(self, violations: int, found) -> str:
        res, self.conn = Result("build"), ShapeConn(violations, found)
        stage_build.build_shapes(self.conn, self.cfg, res, [])
        self.detail = res.checks[0].detail
        return stage_build.next_action(self.cfg, res)

    def test_the_key_is_named_beside_the_data_and_the_shape(self):
        self.assertEqual(self.step(9, False),
                         "entities.part.key: no child_id of sxc_demo.bom_line is in part_id of sxc_demo.part, so compare this key with "
                         "path (child_id) of shapes[0] child_exists first; " + self.NEXT)
        self.assertEqual((self.detail["violations"], self.detail["no_key_found"]), (9, True))
        self.assertEqual(self.conn.asked, ['SELECT EXISTS (SELECT 1 FROM "sxc_demo"."bom_line" t JOIN "sxc_demo"."part" c ON '
                                           'c."part_id" = t."child_id") OR NOT EXISTS (SELECT 1 FROM "sxc_demo"."part")'])

    def test_a_few_missing_items_are_a_matter_of_the_data(self):
        for found in (True, "57014"):          # a question that cannot be answered changes nothing
            with self.subTest(found):
                self.assertEqual(self.step(3, found), self.NEXT)
                self.assertNotIn("no_key_found", self.detail)

    def test_a_key_that_another_shape_finds_is_not_the_mistake(self):
        """Then the path of the shape is: `fix the [[shapes]] entries` names it."""
        other = copy.deepcopy(self.cfg.shapes[0])
        other.id, other.path = "parent_exists", "parent_id"
        self.cfg.shapes.append(other)
        for detail, named in (({"violations": 0}, False), ({"violations": 2}, False), ({"violations": 9, "no_key_found": True}, True)):
            with self.subTest(detail):
                res = Result("build")
                res.add("shape:child_exists", "fail", "shapes[0] child_exists", violations=9, no_key_found=True, view="sxc_out.a")
                res.add("shape:parent_exists", "fail" if detail["violations"] else "pass", "shapes[1] parent_exists",
                        view="sxc_out.b", **detail)
                text = stage_build.next_action(self.cfg, res)
                self.assertEqual(text.count("entities.part.key: no child_id of sxc_demo.bom_line is in part_id"), int(named), text)
                self.assertEqual(text.count("entities.part.key"), int(named), text)
                self.assertIn("shapes failed: inspect the violating keys in sxc_out.a", text)

    def test_only_a_class_shape_with_violations_is_asked(self):
        self.assertIn("run `sxc.py reason`", self.step(0, False))
        self.assertEqual(self.conn.asked, [])
        self.cfg.shapes[0].severity = "warning"
        self.assertIn("run `sxc.py reason`", self.step(9, False))
        self.cfg.shapes = [s for s in config.load(pgfixture.DEMO_CONFIG).shapes if s.id == "qty_positive"]
        self.assertTrue(self.step(9, False).startswith("shapes failed: "))
        self.assertEqual(self.conn.asked, [])


if __name__ == "__main__":
    unittest.main()
