"""v0.68.0: a mistake in the second configuration of impact and report is told as one of that file.

`impact --config-new other.toml` and `report --blast-radius other.toml` read two configurations. A mistake in the second one
was told as one of crosscheck.toml, and impact named neither the file nor the key. No database is needed.
"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck.result import EXIT_CONFIG

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
OPTIONS = {"impact": "--config-new", "report": "--blast-radius"}
WHY = "is refused, and doctor with this file as --config prints why"
# what stands in the demo, what stands there in the second file, the place, the key, what is said about it
MISTAKES = (
    ("[measures.on_hand]\n", "[measures.on_hand]\ncolour = 1\n", "measures.on_hand", "colour",
     "unknown configuration key colour (allowed: entity, column, agg, by, "),
    ('[measures.on_hand]\nentity = "stock"\n', "[measures.on_hand]\n", "measures.on_hand", "entity",
     "missing required key(s): entity"),
    ('[measures.on_hand]\nentity = "stock"\n', '[measures.on_hand]\nentity = ["stok"]\n', "measures.on_hand", "entity",
     "entity must be a string"),
    ('[measures.on_hand]\nentity = "stock"\n', '[measures.on_hand]\nentity = "stok"\n', "measures.on_hand", "entity",
     f"entity {WHY}"),
    ('agg = "sum"\nby = "part_id"\nfilter_normalized = { location_id = ["CONSIGN"] }', 'agg = "avgg"\nby = "part_id"',
     "measures.consigned", "agg", "agg must be one of ('sum', 'count', 'min', 'max')"),
    ("max_depth = 32", "max_depth = 99", "hierarchies.has_component.max_depth", "", "must be an integer 1..64"),
    ('parent = "parent_id"', 'parent = "child_id"', "hierarchies.has_component", "parent or child", f"parent or child {WHY}"),
    ('path = "qty_per"\nmin_exclusive = 0', 'path = "qty_per"\nmin_exclusive = true', "shapes[1] qty_positive", "min_exclusive",
     f"min_exclusive {WHY}"),
    ('sql = "gold/q01_explosion.sql"', 'sql = "gold/gone.sql"', "gold[0] q01_explosion", "sql", f"sql {WHY}"),
    ('part_class = "has_component_descendant.part_class"', 'part_class = "part_class"', "gold[0] q01_explosion", "map.part_class",
     f"map.part_class {WHY}"),
    ('no_children = ["raw"]', 'no_children = ["bought"]', "ontology.no_children", "", f"the value {WHY}"),
    ('iri = "https://example.org/sxc-demo#"', 'iri = "https://example.org/부품#"', "ontology.iri", "", f"the value {WHY}"),
    ('iri = "https://example.org/sxc-demo#"', 'iri = "https://example.org/부품%20a#"', "ontology.iri", "", f"the value {WHY}"),
    ('location_id = ["CONSIGN"]', 'location_id = [739155]', "measures.consigned", "filter_normalized.location_id[0]",
     f"filter_normalized.location_id[0] {WHY}"),
    ('hierarchy = "has_component"', 'hierarchy = "has_part"', "ontology.hierarchy", "", f"the value {WHY}"),
    ('column = "qty"\nagg = "sum"\nby = "part_id"\nfilter_normalized = { location_id = ["MAIN", "SUB"] }',
     'column = "On Hand"\nagg = "sum"\nby = "part_id"', "", "measures.on_hand.column", f"measures.on_hand.column {WHY}"),
    ('path = "child_id"\nclass = "part"', 'path = "ChildId"\nclass = "part"', "", "path in [shapes[0] child_exists]",
     f"path in [shapes[0] child_exists] {WHY}"),
    ("version = 1\n", "version 1\n", "", "", "Expected '=' after a key in a key/value pair (at line 3, column 9)"),
)
# A name can be a pasted secret: ODD is no plain identifier, LONG is one that is too long.
ODD, LONG = "postgresql://app:SECRET@host/db", "secret" * 12
NAMES = (     # what stands in the demo, what stands there in the second file, what is told after the name of the file
    ("[measures.on_hand]\n", f'[measures.on_hand]\n"{ODD}" = 1\n',
     " [measures.on_hand]: unknown configuration key (allowed: entity, "),
    ('filter = { status = ["FIRM"] }\nclosure_join', f'filter = {{ "{ODD}" = ["FIRM"] }}\nclosure_join',
     f": measures.firm_open.filter {WHY}"),
    ("version = 1\n", f'version = 1\n["{ODD}"]\n', ": unknown top-level key (expected version, source, "),
    ("version = 1\n", f'version = 1\n["x]: {ODD}"]\n', ": unknown top-level key (expected version, source, "),
    ("version = 1\n", f'version = 1\n[entities."{ODD}"]\n[entities."{ODD}"]\n', f": line 5, column 44 {WHY}"),
    ("version = 1\n", f'version = 1\nx = {{ "{ODD}" = 1, "{ODD}" = 2 }}\n', f": line 4, column 83 {WHY}"),
    ("[source]\n", f'[source]\n"password {ODD}" = 1\n', " [source]: credentials are never stored in the config: "),
    ("[entities.part]\n", f"[entities.{LONG}]\n", " [entities]: the name has 72 characters, at most 63 are allowed"),
    ("[hierarchies.has_component]\n", f"[hierarchies.{LONG[:60]}]\n",
     " [hierarchies]: the name has 60 characters, at most 52 are allowed, "),
    ('id = "child_exists"', f'id = "{LONG[:60]}"', " [shapes[0]]: the name has 60 characters, at most 55 are allowed, "),
    ('id = "q01_explosion"', f'id = "{LONG}"', " [gold[0]]: the name has 72 characters, at most 63 are allowed"),
    ('id = "q01_explosion"', f'id = "{ODD}"\ncolour = 1', " [gold[0]]: unknown configuration key colour (allowed: id, sql, "),
    ("[measures.on_hand]\n", "[measures.on_hand]\n[measures.on_hand]\n",      # a plain name is told
     ": Cannot declare ('measures', 'on_hand') twice (at line "),
)
VALUES = ("stok", "avgg", "child_id", "ChildId", "True", "gone.sql", "bought", "부품", "%EB", "739155", "has_part", "On Hand")   # of the second file


class SecondFileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sxc_t_second_")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "private-folder").mkdir()
        for folder in (self.dir, self.dir / "private-folder"):
            (folder / "gold").mkdir()
            for sql in (pgfixture.DEMO_CONFIG.parent / "gold").glob("*.sql"):
                (folder / "gold" / sql.name).write_bytes(sql.read_bytes())
        self.main = self.write(self.dir / "crosscheck.toml", DEMO)
        self.other = self.dir / "private-folder" / "other.toml"

    def write(self, path: Path, text: str) -> Path:
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def console(self, stage: str, main: Path, second: Path) -> tuple[int, str]:
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = sxc.main([stage, "--config", str(main), OPTIONS[stage], str(second), "--out", str(self.dir / "out")])
        return code, said.getvalue()

    def stored(self, stage: str) -> str:
        result = json.loads((self.dir / "out" / stage / "result.json").read_text(encoding="utf-8"))
        return json.dumps(result, ensure_ascii=False)

    def test_a_mistake_in_the_second_file_is_told_with_the_option_the_file_and_the_key(self):
        for old, new, place, key, words in MISTAKES:
            self.assertEqual(DEMO.count(old), 1, old)
            self.write(self.other, DEMO.replace(old, new))
            for stage, option in OPTIONS.items():
                with self.subTest(new=new, stage=stage):
                    code, text = self.console(stage, self.main, self.other)
                    self.assertEqual(code, EXIT_CONFIG, text)
                    file = f"{option} other.toml"
                    told = f"{file}{f' [{place}]' if place else ''}: {words}"
                    where = " in ".join(filter(None, (key, f"[{place}]" if place else "")))
                    act = f"orrect {f'{where} of ' if where else ''}{file}, then rerun {stage}"
                    if stage == "impact":     # its results hold no message, so the next step says it all
                        self.assertIn(f"reason=invalid_diagnostic_inputs option={option}\n", text)
                        self.assertIn(f"  next: {told}", text)
                        self.assertIn(f". C{act}\n", text)
                    else:
                        self.assertIn(f"  message={told}", text)
                        self.assertIn(f"  next: c{act}\n", text)
                    self.assertNotIn("crosscheck.toml", text)
                    self.assertNotIn("private-folder", text)
                    said = text + self.stored(stage)
                    if not key.startswith("parent"):   # allowed is the name of a key, and child_id is one there
                        self.assertEqual([value for value in VALUES if value in said], [])

    def test_a_name_that_is_no_plain_one_is_not_repeated(self):
        for old, new, told in NAMES:
            self.assertEqual(DEMO.count(old), 1, old)
            self.write(self.other, DEMO.replace(old, new))
            for stage, option in OPTIONS.items():
                with self.subTest(new=new, stage=stage):
                    code, text = self.console(stage, self.main, self.other)
                    self.assertEqual(code, EXIT_CONFIG, text)
                    self.assertIn(f"{'  next: ' if stage == 'impact' else '  message='}{option} other.toml{told}", text)
                    self.assertRegex(text, f"[Cc]orrect .*{option} other.toml, then rerun {stage}\n")
                    self.assertNotIn("secret", (text + self.stored(stage)).lower())

    def test_a_mistake_in_the_main_file_is_told_as_before(self):
        broken = self.write(self.dir / "old.toml", DEMO.replace("[measures.on_hand]\n", "[measures.on_hand]\ncolour = 1\n"))
        code, text = self.console("impact", broken, self.main)
        self.assertEqual(code, EXIT_CONFIG)
        self.assertIn("reason=invalid_diagnostic_inputs\n  next: [measures.on_hand] in crosscheck.toml is refused: doctor with the "
                      "same --config prints why. Correct it, then rerun impact\n", text)
        code, text = self.console("report", broken, self.main)
        self.assertEqual(code, EXIT_CONFIG)
        self.assertIn("message=crosscheck.toml [measures.on_hand]: unknown configuration key colour (allowed: entity, ", text)
        self.assertIn("  next: correct [measures.on_hand] in crosscheck.toml, then rerun report\n", text)
        self.write(broken, DEMO.replace('location_id = ["CONSIGN"]', "location_id = [739155]"))
        code, text = self.console("report", broken, self.main)
        self.assertEqual(code, EXIT_CONFIG)
        self.assertIn("message=crosscheck.toml [measures.consigned]: filter_normalized 'location_id': values must be upper-case and "
                      "trimmed (739155)", text)

    def test_a_second_file_that_does_not_exist_is_told_as_before(self):
        for stage, option in OPTIONS.items():
            with self.subTest(stage):
                code, text = self.console(stage, self.main, self.dir / "gone.toml")
                self.assertEqual(code, EXIT_CONFIG)
                self.assertIn(f"  next: {option}: there is no such file or directory. Check the path, then rerun {stage}\n", text)

    def test_a_right_second_file_is_compared(self):
        self.write(self.other, DEMO.replace("sweep_k = 40", "sweep_k = 41"))
        code, text = self.console("impact", self.main, self.other)
        self.assertEqual(code, 0, text)
        found = json.loads((self.dir / "out" / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
        self.assertEqual([entry["path"] for entry in found["changed_entries"]], ["verify.sweep_k"])


if __name__ == "__main__":
    unittest.main()
