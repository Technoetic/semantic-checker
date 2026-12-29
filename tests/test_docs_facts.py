"""Lists and formats that the documents restate, held against the code they come from.

Why: the documents list what the code knows better: the stages that refuse --config, the stages that read SXC_DEBUG,
the stages that have no command page, the allowed top-level tables, the stages whose check ids a page covers. Nothing
failed when such a list fell behind the code, and an outside reading of v0.66.0 found several that had. Each test here
derives the list from the code and compares it with the document in both directions, so a new stage or table fails the
test until the documents name it. No database or network is needed.
"""

import datetime
import re
import unittest

import pgfixture
import sxc
import test_docs_catalogue as catalogue
from test_docs_cli import stage_options

from semantic_crosscheck import canon, config, db

ROOT = pgfixture.ROOT
SKILL_DIR = ROOT / "skills" / "semantic-crosscheck"
CLI = ROOT / "docs" / "reference" / "cli.md"
README = ROOT / "README.md"
CONFIG_MD = SKILL_DIR / "references" / "config.md"
COMMON = {"--config", "--out", "--quiet", "--universe"}          # listed once for all stages
COMMAND_OF = {"cube-install": "xc-install.md", "semantic-preflight": "xc-preflight.md"}
NAMES = re.compile(r"`([a-z][a-z0-9-]*)`")


def read(path) -> str:
    return path.read_text(encoding="utf-8")


def line_with(path, *needles: str) -> str:
    found = [line for line in read(path).split("\n") if all(n in line for n in needles)]
    if len(found) != 1:
        raise AssertionError(f"{path.name}: {len(found)} lines with {needles}")
    return found[0]


def refuse_config() -> set[str]:
    return set(sxc._STANDALONE_NO_CFG) | {"sql-structure"}       # sql-structure has a command line of its own


class StageListsTest(unittest.TestCase):
    def test_stages_that_refuse_a_configuration(self):
        line = line_with(CLI, "설정을 읽지 않는", "`--config`를 거부합니다")
        listed = set(NAMES.findall(line.split("설정을 읽지 않는", 1)[1].split("는 `--config`를 거부", 1)[0]))
        self.assertEqual(listed, refuse_config())
        self.assertIn(f"설정을 읽지 않는 {len(listed)}개 단계", line)

    def test_stages_that_print_a_traceback(self):
        expected = set(sxc.STAGES) - set(sxc.DIAGNOSTIC_STAGES) - {"sql-structure"}
        for path in (README, CONFIG_MD):
            with self.subTest(document=path.name):
                row = line_with(path, "| `SXC_DEBUG` |")
                self.assertEqual(set(NAMES.findall(row.split("|")[2])), expected)

    def test_stages_without_a_command_page_are_named_in_the_readme(self):
        pages = {p.name for p in (ROOT / "commands").glob("xc-*.md")}
        without = {s for s in sxc.STAGES if COMMAND_OF.get(s, f"xc-{s}.md") not in pages}
        line = line_with(README, "명령 없이 `sxc.py`로만 실행하는 단계는")
        listed = set(NAMES.findall(line.split("명령 없이 `sxc.py`로만 실행하는 단계는", 1)[1].split("입니다", 1)[0]))
        self.assertEqual(listed, without)

    def test_every_option_stands_with_its_stage(self):
        """An option belongs to the table rows of its stage (or, for reason, to the paragraph about explanations)."""
        text = read(CLI)
        for stage in sxc.STAGES:
            rows = [line for line in text.split("\n") if line.startswith(f"| `{stage}` |")]
            if stage == "reason":
                rows.append(text.split("The opt-in reason diagnostic accepts", 1)[1].split("\n\n", 1)[0])
            place = "\n".join(rows)
            for option in stage_options(stage) - COMMON:
                with self.subTest(stage=stage, option=option):
                    self.assertRegex(place, rf"{re.escape(option)}(?![\w-])")
        common = text.split("**공통 옵션**", 1)[1].split("\n| ", 1)[0]
        for option in COMMON:
            with self.subTest(common=option):
                self.assertIn(f"- `{option}", common)

    def test_check_list_covers_or_names_every_stage(self):
        page = ROOT / "docs" / "reference" / "check-ids.md"
        text = read(page)
        rows = " ".join(line.split("|")[1] for line in text.split("\n") if line.startswith("|"))
        left_out = line_with(page, "이 표에 없는 검사는 설계 문서 6절에만 있습니다")
        for stage, pattern in catalogue.catalogue():
            if stage == "any":
                continue
            with self.subTest(stage=stage, check=pattern):
                self.assertTrue(stage in rows or stage.replace("-", "_") in rows or f"`{stage}`" in left_out)


class ConfigurationTest(unittest.TestCase):
    def test_top_level_tables(self):
        section = read(CONFIG_MD).split("## Top level", 1)[1].split("\n## ", 1)[0]
        sentence = section.split("The other top-level keys are", 1)[1].split("any other key", 1)[0]
        self.assertEqual(set(re.findall(r"`([a-z_]+)`", sentence)) | {"version"}, set(config.TABLES))


class ReportTest(unittest.TestCase):
    """What `report` asks for and what it notices, in the pages that an agent and a user open first."""

    def test_reason_is_asked_for_under_the_condition_of_the_program(self):
        """report.required_stages: an [ontology], or a shape that is not one of shapes.only_in_sql. The program itself
        is tested on both sides in test_firstrun_report."""
        for path, start in ((SKILL_DIR / "SKILL.md", "`report` requires `build`, `cube` and `verify`"),
                            (ROOT / "SECURITY.md", "requires `build`, `cube` and `verify`")):
            passage = " ".join(read(path).split(start, 1)[1][:420].split())
            for name in ("`reason`", "`[ontology]`", "without an `sql_violation`", "`verify.shacl_pairs = true`"):
                with self.subTest(document=path.name, name=name):
                    self.assertIn(name, passage)

    def test_changes_after_the_check_are_named_with_their_limits(self):
        origin_py = read(SKILL_DIR / "scripts" / "semantic_crosscheck" / "origin.py")
        reasons = set(re.findall(r'"why": "([a-z_]+_changed)"', origin_py))
        self.assertEqual(reasons, {"data_changed", "database_changed", "generated_files_changed", "generated_tables_changed"})
        for path, start in ((SKILL_DIR / "SKILL.md", "`report` reads the database and the files again"), (README, "- **오래된 결과**")):
            passage = read(path).split(start, 1)[1].split("\n- ", 1)[0]
            for name in sorted(reasons) + ["`source.data_fingerprint", '"disclose"', '"off"', "DSN"]:
                with self.subTest(document=path.name, name=name):
                    self.assertIn(name, passage)


class TimeFormTest(unittest.TestCase):
    def test_documents_show_the_form_that_is_compared(self):
        moment = datetime.datetime(2026, 1, 5, 10, 30, 0, 123999)
        self.assertEqual(canon.canon(moment, "time"), "2026-01-05T10:30:00.123")
        self.assertEqual(canon.canon("2026-01-05T10:30:00.123", "time"), "2026-01-05T10:30:00.123")
        row = line_with(ROOT / "docs" / "design.md", "| `time` | `YYYY-MM-DD")
        self.assertIn("| `time` | `YYYY-MM-DDTHH:MM:SS.mmm` in UTC", row)
        self.assertIn("Times are compared in UTC, to the millisecond", read(SKILL_DIR / "references" / "pitfalls.md"))
        self.assertIn("'YYYY-MM-DDTHH:MM:SS.mmm' in UTC", canon.__doc__)

    def test_the_entry_about_the_date_style_names_both_failures_and_an_option_that_is_read(self):
        """With DateStyle German a min or max over a date fails, and so does a gold query whose key is a date."""
        entry = read(SKILL_DIR / "references" / "pitfalls.md").split("a `DateStyle` that is not ISO", 1)[1].split("\n- ", 1)[0]
        for part in ("a min or max over a `date` or `timestamp` column", "a gold query with such a column as its key"):
            with self.subTest(part=part):
                self.assertIn(part, " ".join(entry.split()))
        options = [db.parse_dsn(f"postgresql://check@localhost/demo?options={value}", "SXC_PG_DSN")["options"]
                   for value in re.findall(r"-c%20DateStyle[\w%]*", entry)]
        self.assertEqual(options, ["-c DateStyle=ISO", "-c DateStyle=ISO,DMY"])


if __name__ == "__main__":
    unittest.main()
