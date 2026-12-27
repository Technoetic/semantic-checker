"""Fourteen commands, and one page for every stage that has none.

Why: until v0.67.0 almost every stage had a command of its own, and every session loaded the names and descriptions of
all of them. Fourteen commands are left. `xc-dev` runs the other stages, and the page of such a stage stands below docs/.
What was enforced for its command page still holds there: the page says how to run the stage with a command line that the
parser accepts, the files that it names exist, and the section to read before a run is short. The tables of `xc-dev` name
exactly the stages without a command, with a link to the page that `sxc.py` names when the stage stops.
The options of the stages are compared in tests/test_docs_cli.py. No database or network is needed.
"""

import re
import unittest
from pathlib import Path

import pgfixture
import sxc
from test_docs_cli import COMMAND_DOC, COMMANDS, PAGES, parses, read
from test_docs_facts import refuse_config
from test_packaging import frontmatter, invocations

ROOT = pgfixture.ROOT
DEV = COMMANDS / "xc-dev.md"
FOURTEEN = {"xc-install", "xc-doctor", "xc-demo", "xc-build", "xc-reason", "xc-cube", "xc-verify", "xc-report", "xc-expect",
            "xc-measure-oracle", "xc-data-rules", "xc-contracts", "xc-check-model", "xc-dev"}
SCRIPT = "skills/semantic-crosscheck/scripts/sxc.py"
FILES = re.compile(r"(?<![\w./-])((?:examples|requirements|docs|demo|tools)/[\w./-]*[\w/])")
MAX_SECTION = 8000            # bytes that an assistant reads before it runs a stage
MAX_WORDS = 12


def without_command() -> dict:
    return {stage: page for stage, page in PAGES.items() if stage not in COMMAND_DOC}


def running(page: Path) -> str:
    """The section "Running it" of a page, from its heading to the next heading of the same level."""
    parts = re.split(r"(?m)^(?=## )", read(page))
    return next((part for part in parts if "Running it" in part.split("\n", 1)[0]), "")


def tables() -> dict:
    """{heading: [(stage, page, what it is for)]} of the two tables of xc-dev."""
    out = {}
    for part in re.split(r"(?m)^## ", read(DEV))[1:]:
        rows = re.findall(r"(?m)^\| \[`([a-z0-9-]+)`\]\(\.\./([^)]+)\) \| ([^|]+) \|$", part)
        out[part.split("\n", 1)[0]] = [(stage, page, words.strip()) for stage, page, words in rows]
    return out


class CommandsTest(unittest.TestCase):
    def test_there_are_fourteen_commands(self):
        self.assertEqual({path.stem for path in COMMANDS.glob("*.md")}, FOURTEEN)

    def test_every_other_stage_stands_in_one_of_the_two_tables(self):
        found = tables()
        self.assertEqual(len(found), 2)
        reads, own = found.values()
        self.assertEqual({stage for stage, *_ in own}, refuse_config() | {"self-audit"})
        self.assertCountEqual([stage for stage, *_ in (*reads, *own)], without_command())
        for rows in (reads, own):
            self.assertEqual(rows, sorted(rows))
        for stage, page, words in (*reads, *own):
            with self.subTest(stage=stage):
                self.assertEqual(ROOT / page, PAGES[stage])
                self.assertLessEqual(len(words.split()), MAX_WORDS)


class PageTest(unittest.TestCase):
    def test_every_page_says_how_to_run_its_stage(self):
        for stage, page in without_command().items():
            with self.subTest(stage=stage):
                section = running(page)
                self.assertTrue(section, "no section \"Running it\"")
                self.assertLessEqual(len(section.encode("utf-8")), MAX_SECTION)
                self.assertIn(stage, [argv[0] for _script, argv in invocations(section)])
                for script, argv in invocations(read(page)):
                    self.assertEqual(script, SCRIPT)
                    self.assertTrue(parses(argv), argv)

    def test_a_page_below_docs_is_no_command(self):
        """Without front matter and placeholders: a reader of the repository can use the page as it stands."""
        for stage, page in without_command().items():
            with self.subTest(stage=stage):
                self.assertEqual(frontmatter(page), {})
                self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", read(page))
                self.assertNotIn("$ARGUMENTS", read(page))

    def test_the_files_that_the_pages_name_exist(self):
        for stage, page in without_command().items():
            for name in FILES.findall(read(page)):
                with self.subTest(stage=stage, file=name):
                    self.assertTrue((ROOT / name).exists())

    def test_codex_finds_the_page_of_every_stage(self):
        text = read(ROOT / "skills" / "semantic-crosscheck" / "references" / "codex.md")
        for stage, page in PAGES.items():
            with self.subTest(stage=stage):
                self.assertRegex(text, rf"(?m)^\| [^|]*`{stage}`[^|]* \| \[{re.escape(page.name)}\]"
                                       rf"\(\.\./\.\./\.\./{re.escape(page.relative_to(ROOT).as_posix())}\) \|")


if __name__ == "__main__":
    unittest.main()
