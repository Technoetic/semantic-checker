"""v0.67.0: a mistake in crosscheck.toml is named at the entry where it stands, and the console shows the whole message.

No database is needed. What only PostgreSQL can show is in test_v0670_messages_pg.py.
"""

import contextlib
import copy
import io
import re
import tempfile
import unittest
from dataclasses import fields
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
    """pg8000 stand-in that refuses the EXPLAIN statements which hold a text, with the SQLSTATE given for it."""

    def __init__(self, refused: dict, types: dict):
        self.refused, self.types, self.asked = refused, types, []

    def run(self, sql: str, **params):
        if "format_type" in sql:
            return [[self.types.get(params["c"], "text")]]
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

    def stop(self, refused: dict, **types) -> str:
        """The message build stops with, or "" when it goes on."""
        self.conn = TypeConn(refused, types)
        try:
            node_keys.check_types(self.conn, self.cfg)
        except StageError as e:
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

    def test_an_aggregate_that_postgresql_does_not_have_is_named_with_its_type(self):
        self.cfg.measures["consigned"].column = "location_id"
        self.assertEqual(self.stop({'sum(t."location_id")': "42883"}, location_id="character varying(20)"),
                         "crosscheck.toml [measures.consigned.column]: PostgreSQL has no sum for location_id, whose type is "
                         "character varying(20). Name the column that holds the values, or choose another agg")

    def test_a_by_of_another_type_than_the_key_is_named_with_both_types(self):
        self.cfg.measures["on_hand"].by = "location_no"
        self.assertEqual(self.stop({'= t."location_no"': "42883"}, location_no="integer"),
                         "crosscheck.toml [measures.on_hand.by]: PostgreSQL cannot compare location_no (integer) with part_id "
                         "(text), the key of entities.part. Name the column of sxc_demo.stock that holds this key, or correct "
                         "the key")

    def test_a_key_that_no_measure_can_be_compared_with_is_named_itself(self):
        self.cfg.entities["part"].key = ["row_no"]
        self.assertEqual(self.stop({'n."row_no" = t.': "42883"}, row_no="bigint"),
                         "crosscheck.toml [entities.part.key]: PostgreSQL cannot compare row_no (bigint) with by of any measure "
                         "joined to this entity, such as part_id (text) in measures.firm_open. Name the column of sxc_demo.part "
                         "that holds the values of these columns")

    def test_two_measures_with_one_column_are_one_witness(self):
        self.cfg.measures = {name: self.cfg.measures[name] for name in ("on_hand", "consigned")}
        text = self.stop({'= t."part_id"': "42883"}, part_id="integer")
        self.assertTrue(text.startswith("crosscheck.toml [measures.on_hand.by]: "), text)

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
