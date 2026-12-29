"""v0.68.0: a name that is too long in the SQL of Cube is refused in stage cube, with the characters that have to go.

Cube reads a member back as <cube>__<member> and joins the cubes of a query to a measure as <cube of the measure>_key_<cube>.
PostgreSQL ends a name after 63 characters, so with a hierarchy of 41 letters the demo passed build and cube, and verify
ended with HTTP 500 and sent the reader to a correct gold query. The limits here were measured with Cube 1.8.47. No database
is needed.
"""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, cube_gen, cube_run, stage_cube
from semantic_crosscheck.result import EXIT_CONFIG, StageError
from test_mutate import CatalogConn

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
RENAMED = {   # the name in the demo -> how its configuration writes it
    "has_component": r"\bhas_component(?=\]|\"|_)", "part": r"(?<=entities\.)part\b|(?<=\")part(?=[\".])",
    "firm_open": r"(?<=measures\.)firm_open\b|(?<=\bm_)firm_open\b", "on_hand": r"(?<=measures\.)on_hand\b|(?<=\bm_)on_hand\b"}


def renamed(**names) -> str:
    """The demo configuration with other names; a number gives a name of that length."""
    text = DEMO
    for old, new in names.items():
        text, places = re.subn(RENAMED[old], new if isinstance(new, str) else old[0] * new, text)
        assert places, old
    return text


def refusal(text: str) -> str:
    """The message with which the names of a configuration are refused, or "" when they fit."""
    cfg = config.loads(text.encode("utf-8"), pgfixture.DEMO_CONFIG)
    try:
        stage_cube.check_names(cfg, cube_gen.generate(cfg, CatalogConn())[0])
    except StageError as e:
        assert e.exit_code == EXIT_CONFIG
        return str(e)
    return ""


class LongNamesTest(unittest.TestCase):
    def test_the_measured_limits(self):
        """The longest names with which verify passed, and those one character longer, with which Cube answered an error."""
        for fits, one_more, place in (
                ({"has_component": 40}, {"has_component": 41}, "hierarchies.{h}"),
                ({"part": 51}, {"part": 52}, "entities.{p}"),
                ({"firm_open": 41}, {"firm_open": 42}, "measures.{f}"),
                ({"firm_open": 46, "has_component": 8}, {"firm_open": 47, "has_component": 8}, "measures.{f}"),
                ({"firm_open": 24, "has_component": 30}, {"firm_open": 25, "has_component": 30}, "measures.{f}"),
                ({"firm_open": 14, "has_component": 40}, {"firm_open": 15, "has_component": 40}, "measures.{f}"),
                ({"on_hand": 54}, {"on_hand": 55}, "measures.{o}")):
            with self.subTest(fits=fits):
                self.assertEqual(refusal(renamed(**fits)), "")
                entry = place.format(**{old[0]: old[0] * new for old, new in one_more.items()})
                text = refusal(renamed(**one_more))
                self.assertTrue(text.startswith(f"crosscheck.toml [{entry}]: "), text)
                self.assertIn(" 1 character(s) shorter", text)
        self.assertEqual(refusal(DEMO), "")

    def test_the_message_names_the_member_the_query_and_the_length(self):
        long = "h" * 44
        self.assertEqual(
            refusal(renamed(has_component=44)),
            f"crosscheck.toml [hierarchies.{long}]: Cube reads {long}_descendant.part_class (gold[0] q01_explosion) under the name "
            f"{long}_descendant__part_class, which has 67 characters, and PostgreSQL ends a name after 63. Make the name of the "
            "hierarchy 4 character(s) shorter, or give part_class a shorter name in a view")
        long = "p" * 55
        self.assertEqual(
            refusal(renamed(part=55)),
            f"crosscheck.toml [entities.{long}]: Cube reads {long}.part_class (gold[2] q03_stock) under the name {long}__part_class, "
            "which has 67 characters, and PostgreSQL ends a name after 63. Make the name of the entity 4 character(s) shorter, or give "
            "part_class a shorter name in a view")
        measure, h = "f" * 45, "h" * 12
        self.assertEqual(
            refusal(renamed(firm_open=45, has_component=12)),
            f"crosscheck.toml [measures.{measure}]: Cube joins this measure (gold[1] q02_where_used) with the names m_{measure}_key_{h}_ancestor "
            f"and m_{measure}_key_{h}_closure, and PostgreSQL ends a name after 63 characters, where they are still the same. Make the "
            f"name of the measure or of hierarchies.{h} 3 character(s) shorter")

    def test_what_verify_asks_itself_counts_without_a_gold_query(self):
        for names, entry, member in (({"on_hand": 55}, "measures." + "o" * 55, "m_" + "o" * 55 + ".value"),
                                     ({"has_component": 44}, "hierarchies." + "h" * 44, "h" * 44 + "_descendant.part_class"),
                                     ({"part": 54}, "entities." + "p" * 54, "p" * 54 + ".part_class")):
            with self.subTest(entry):
                text = refusal(renamed(**names).partition("[[gold]]")[0])
                self.assertTrue(text.startswith(f"crosscheck.toml [{entry}]: Cube reads {member} (a check of verify) under "), text)

    def test_a_column_of_a_closure_or_a_measure_has_a_fixed_name(self):
        """No view can give it a shorter one."""
        text = renamed(has_component=46).replace('class_column = "part_class"', 'class_column = ""').partition("[[gold]]")[0]
        long = "h" * 46
        self.assertEqual(refusal(text),
                         f"crosscheck.toml [hierarchies.{long}]: Cube reads {long}_closure.ancestor (a check of verify) under the name "
                         f"{long}_closure__ancestor, which has 64 characters, and PostgreSQL ends a name after 63. Make the name of "
                         "the hierarchy 1 character(s) shorter")
        self.assertNotIn("view", refusal(renamed(on_hand=60)))

    def test_only_a_member_that_is_asked_for_counts(self):
        """The table of a long entity can have columns that no query reads."""
        text = renamed(part=52).replace('class_column = "part_class"', 'class_column = ""')
        self.assertIn("part_class", refusal(text))
        text = text.partition("[[gold]]")[0]
        self.assertEqual(refusal(text), "")

    def test_a_period_adds_its_length(self):
        self.assertEqual(stage_cube.read_as({"dimensions": ["a.b"], "measures": ["m_x.value"], "timeDimensions": [
            {"dimension": "m_x.ts", "granularity": "quarter", "dateRange": ["2026-01-01", "2026-12-31"]},
            {"dimension": "m_x.ts", "dateRange": ["2026-01-01", "2026-12-31"]}]}),
            [("a.b", "a__b"), ("m_x.value", "m_x__value"), ("m_x.ts", "m_x__ts_quarter")])

    def test_names_of_twenty_characters_always_fit(self):
        """What references/config.md promises: hierarchies, measures, entities and columns, also with a period."""
        name = "n" * 20
        self.assertLessEqual(max(len(f"{name}_descendant__{name}_quarter"), len(f"m_{name}__denominator"),
                                 len(f"m_{name}_key_{name}_a")), stage_cube.KEPT)
        self.assertEqual(refusal(renamed(has_component=20, firm_open=20, on_hand=20, part=20)), "")

    def test_the_stage_stops_before_it_writes_or_starts_anything(self):
        with tempfile.TemporaryDirectory(prefix="sxc_t_names_") as d:
            path, out, said = Path(d) / "crosscheck.toml", Path(d) / "out", io.StringIO()
            path.write_text(renamed(has_component=41), encoding="utf-8", newline="\n")
            (Path(d) / "gold").mkdir()
            for sql in (pgfixture.DEMO_CONFIG.parent / "gold").glob("*.sql"):
                (Path(d) / "gold" / sql.name).write_bytes(sql.read_bytes())
            cfg = config.load(path)
            with (mock.patch.object(stage_cube, "generate", return_value=cube_gen.generate(cfg, CatalogConn())),
                  mock.patch.object(cube_run, "serve", side_effect=AssertionError("Cube was started")),
                  contextlib.redirect_stdout(said), contextlib.redirect_stderr(said)):
                code = sxc.main(["cube", "--config", str(path), "--out", str(out)])
            self.assertEqual(code, EXIT_CONFIG, said.getvalue())
            self.assertIn(f"next: correct [hierarchies.{'h' * 41}] in crosscheck.toml, then rerun cube", said.getvalue())
            self.assertFalse((out / "cube" / "model").exists())
            self.assertEqual(json.loads((out / "cube" / "result.json").read_text(encoding="utf-8"))["status"], "error")


if __name__ == "__main__":
    unittest.main()
