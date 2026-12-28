"""v0.67.0: a mistake in crosscheck.toml is named at the entry where it stands, and the console shows the whole message.

No database is needed. What only PostgreSQL can show is in test_v0670_messages_pg.py.
"""

import contextlib
import io
import re
import tempfile
import unittest
from dataclasses import fields
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import config, console, naming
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
        self.assertEqual(str(caught.exception), "crosscheck.toml: invalid identifier: 'Qty-Positive' (use ^[a-z_][a-z0-9_]*$)")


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


if __name__ == "__main__":
    unittest.main()
