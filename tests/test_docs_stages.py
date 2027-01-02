"""Fourteen commands, one page for every stage that has none, and three groups in `sxc.py --help`.

Why: until v0.67.0 almost every stage had a command of its own, and every session loaded the names and descriptions of
all of them. Fourteen commands are left. `xc-dev` runs the other stages, and the page of such a stage stands below docs/.
What was enforced for its command page still holds there: the page says how to run the stage with a command line that the
parser accepts, the files that it names exist, and the section to read before a run is short. The tables of `xc-dev` name
exactly the stages without a command, with a link to the page that `sxc.py` names when the stage stops, and `--help`
describes these stages with the same words.
The options of the stages are compared in tests/test_docs_cli.py. SKILL.md is held to its size and its order, and to the
code where it lists stages and exit codes. No database or network is needed.
"""

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import challenge_contract, config, report, stage_maturity
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_ENV, EXIT_FAIL, EXIT_PASS
from test_docs_cli import COMMAND_DOC, COMMANDS, STAGE_PAGE, parses, read, stage_parsers
from test_docs_facts import refuse_config
from test_packaging import frontmatter, invocations

ROOT = pgfixture.ROOT
DEV = COMMANDS / "xc-dev.md"
SKILL = ROOT / "skills" / "semantic-crosscheck" / "SKILL.md"
FOURTEEN = {"xc-install", "xc-doctor", "xc-demo", "xc-build", "xc-reason", "xc-cube", "xc-verify", "xc-report", "xc-expect",
            "xc-measure-oracle", "xc-data-rules", "xc-contracts", "xc-check-model", "xc-dev"}
SCRIPT = "skills/semantic-crosscheck/scripts/sxc.py"
FILES = re.compile(r"(?<![\w./-])((?:examples|requirements|docs|demo|tools)/[\w./-]*[\w/])")
MAX_SECTION = 8000            # bytes that an assistant reads before it runs a stage
MAX_WORDS = 12


def without_command() -> dict:
    return {stage: page for stage, page in STAGE_PAGE.items() if stage not in COMMAND_DOC}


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


class SkillTest(unittest.TestCase):
    """An assistant reads all of SKILL.md whenever it uses the skill. Until v0.67.0 it had 37,885 bytes, and the first
    command line stood at byte 15,326."""

    ORDER = ["Which way fits", "Running a stage", "Rules that keep a result honest", "Reading a result", "After a failure",
             "Single stages", "Where the rest stands"]

    def sections(self) -> dict:
        parts = re.split(r"(?m)^## ", read(SKILL))[1:]
        return {part.split("\n", 1)[0]: part.split("\n", 1)[1] for part in parts}

    def test_it_is_short_and_a_command_line_comes_early(self):
        raw = SKILL.read_bytes()
        self.assertLessEqual(len(raw), 20_000)
        self.assertTrue(0 < raw.find(b'scripts/sxc.py" ') < 5_000)

    def test_the_order_is_the_choice_the_run_the_rules_and_the_result(self):
        self.assertEqual(list(self.sections()), self.ORDER)
        ways = re.findall(r"(?m)^\d\. \*\*(.+?)\*\* Use (?:the )?`?([a-z-]+)`?", self.sections()["Which way fits"])
        self.assertEqual([way for _when, way in ways], ["check-model", "pipeline"])

    def test_it_names_the_same_unsuitable_cases_as_the_readme_and_asks_for_no_hierarchy(self):
        """An assistant sees only this file. It once said nothing of dbt and named a hierarchy as what the pipeline is for."""
        ways = " ".join(self.sections()["Which way fits"].split())
        self.assertIn("is optional: measures and gold SQL alone are enough", ways)
        unsuitable = ways.split("Do not use it for:", 1)[1]
        self.assertIn("- dbt models, a semantic layer other than Cube, or data outside PostgreSQL", unsuitable)
        front = read(ROOT / "README.md").split("**맞지 않는 곳**", 1)[1].split("\n## ", 1)[0]
        for name in ("PostgreSQL이 아닌", "dbt 모델", "Cube가 아닌 시맨틱 레이어", "OWL"):
            self.assertIn(name, front)

    def test_it_names_no_version_of_this_plugin(self):
        """In which release something came stands in the changelog."""
        self.assertEqual(re.findall(r"(?i)\bsince v?\d[\d.]*|\bv\d+\.\d+|(?<![\d.])0\.\d+\.\d+", read(SKILL)), [])

    def test_the_stages_and_exit_codes_are_those_of_the_code(self):
        sections = self.sections()
        steps = re.findall(r"(?m)^\d\. `([a-z-]+)`: ", sections["Running a stage"])
        self.assertEqual(steps, [stage for stage in sxc.PIPELINE if stage not in ("demo", "cube-install")])
        for stage in ("demo", "cube-install"):
            self.assertIn(f"- `{stage}` ", sections["Running a stage"])
        alone = re.findall(r"(?m)^- `([a-z-]+)`: ", sections["Single stages"])
        self.assertEqual(sorted(alone), sorted(sxc.GROUPS["useful on its own"]))
        codes = re.findall(r"(?m)^\| (\d) \|", sections["Reading a result"])
        self.assertEqual([int(code) for code in codes], [EXIT_PASS, EXIT_FAIL, EXIT_CONFIG, EXIT_ENV])

    def test_it_names_every_stage_that_report_can_require(self):
        with tempfile.TemporaryDirectory(prefix="sxc_t_required_") as folder:
            project = Path(folder) / "demo"
            shutil.copytree(ROOT / "demo", project, ignore=shutil.ignore_patterns(".sxc"))
            path = project / "crosscheck.toml"
            table = '\n[semantic_preflight]\ncontract = "contract.json"\nplan = "plan.json"\n'
            path.write_text(read(path) + table, encoding="utf-8", newline="\n")
            required = report.required_stages(config.load(path))
        self.assertEqual(set(required), {"build", "reason", "cube", "verify", "semantic_preflight"})
        sections = self.sections()
        needs = [bullet for bullet in re.split(r"(?m)^- ", sections["Reading a result"])
                 if re.search(r"`report`\W+(?:(?:also )?requires|passes only when)\b", bullet)]
        for stage in required:
            with self.subTest(stage=stage):
                self.assertIn(f"`{stage.replace('_', '-')}`", " ".join(needs))
        self.assertIn("`[semantic_preflight]`", sections["Single stages"])


class CommandsTest(unittest.TestCase):
    def test_there_are_fourteen_commands(self):
        self.assertEqual({path.stem for path in COMMANDS.glob("*.md")}, FOURTEEN)

    def test_every_other_stage_stands_in_one_of_the_two_tables(self):
        found = tables()
        self.assertEqual(len(found), 2)
        reads, own = found.values()
        self.assertEqual({stage for stage, *_ in own}, refuse_config() | {"self-audit", "change-audit"})
        self.assertCountEqual([stage for stage, *_ in (*reads, *own)], without_command())
        for rows in (reads, own):
            self.assertEqual(rows, sorted(rows))
        for stage, page, words in (*reads, *own):
            with self.subTest(stage=stage):
                self.assertEqual(ROOT / page, STAGE_PAGE[stage])
                self.assertLessEqual(len(words.split()), MAX_WORDS)

    def test_xc_dev_says_where_results_go_without_out(self):
        """Each of the three stages runs in one folder and gets its files from another one."""
        examples = ROOT / "examples"
        cases = (("next to the configuration", "input", ["decisions", "--config", "crosscheck.toml"]),
                 ("for `sql-structure` next to the SQL file", "input",
                  ["sql-structure", "--sql", "half-open.sql", "--expect", "half-open.expect.json"]),
                 ("for a stage without a configuration in the working directory", "here", ["boundary-schema", "--spec", "integer.json"]))
        text = " ".join(read(DEV).split())
        for words, place, argv in cases:
            with self.subTest(stage=argv[0]), tempfile.TemporaryDirectory(prefix="sxc_t_place_") as folder:
                root = Path(folder).resolve()      # Windows and macOS give a second name of the folder
                given, here = root / "input", root / "here"
                here.mkdir()
                shutil.copytree(ROOT / "demo", given, ignore=shutil.ignore_patterns(".sxc"))
                for file in (*(examples / "sql-structure").glob("half-open.*"), examples / "boundary-schema" / "integer.json"):
                    shutil.copy(file, given)
                paths = [str(given / word) if "." in word else word for word in argv]
                with contextlib.chdir(here), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    sxc.main(paths)
                self.assertEqual([path.relative_to(root).as_posix() for path in root.rglob("result.json")],
                                 [f"{place}/.sxc/{argv[0].replace('-', '_')}/result.json"])
                self.assertIn(words, text)


class HelpTest(unittest.TestCase):
    def test_the_stages_stand_in_three_groups(self):
        """The pipeline in the order in which it runs, the other stages with a command, then the stages of xc-dev."""
        pipeline, useful, others = sxc.GROUPS.values()
        self.assertEqual(pipeline, tuple(sxc.PIPELINE))
        self.assertEqual(set(pipeline), {stage for stage, (level, _) in stage_maturity.REGISTRY.items() if level == "stable"})
        self.assertEqual({*pipeline, *useful}, set(COMMAND_DOC) | {"cube-install"})
        self.assertEqual(others, tuple(sorted(without_command())))
        text = sxc.parser().format_help()
        parts = re.split(r"(?m)^  (pipeline|useful on its own|for developers and special cases):$", text)
        self.assertEqual(parts[1::2], list(sxc.GROUPS))
        for title, listed in zip(parts[1::2], parts[2::2]):
            with self.subTest(group=title):
                self.assertEqual(re.findall(r"(?m)^    ([a-z][a-z0-9-]+)(?:  .*)?$", listed), list(sxc.GROUPS[title]))

    def test_help_describes_a_stage_of_xc_dev_as_its_table_does(self):
        texts = {choice.dest: choice.help for action in sxc.parser()._actions if action.dest == "stage"
                 for choice in action._choices_actions}
        self.assertEqual(set(texts), set(sxc.STAGES))
        for stage, _page, words in (row for rows in tables().values() for row in rows):
            with self.subTest(stage=stage):
                self.assertEqual(texts[stage], words[0].lower() + words[1:])
                self.assertTrue(stage_parsers()[stage].description)

    def test_the_list_of_challenge_is_said_to_come_from_the_configuration(self):
        """Nobody writes it: `challenge build` derives the checks that have to be there from crosscheck.toml."""
        cfg = config.load(pgfixture.DEMO_CONFIG)
        required = challenge_contract.expected_statement(cfg)["required"]
        self.assertLessEqual({f"v1:{gold.id}" for gold in cfg.gold}, set(required["verify"]))
        words = next(words for rows in tables().values() for stage, _page, words in rows if stage == "challenge")
        row = next(row for row in read(ROOT / "docs" / "reference" / "cli.md").split("\n") if row.startswith("| `challenge` |"))
        for text, wanted, wrong in ((words, "configuration", "separately written"), (row, "설정에서", "따로 적은")):
            with self.subTest(text=text[:60]):
                self.assertIn(wanted, text)
                self.assertNotIn(wrong, text)


class MaturityTest(unittest.TestCase):
    def test_the_pages_say_where_the_lists_of_doctor_stand(self):
        """`doctor --maturity` prints no list: until v0.68.0 two pages said that it shows them."""
        with tempfile.TemporaryDirectory(prefix="sxc_t_maturity_") as folder, mock.patch.dict(os.environ):
            os.environ.pop("SXC_PG_DSN", None)
            with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
                sxc.main(["doctor", "--maturity", "--out", folder])
            checks = json.loads(read(Path(folder) / "doctor" / "result.json"))["checks"]
        lists = {check["id"]: set(check["detail"]["names"].split(",")) for check in checks if check["id"].startswith("maturity:")}
        self.assertEqual(set().union(*lists.values()), set(sxc.STAGES))
        for level in stage_maturity.LEVELS:
            self.assertIn(f"maturity:{level}", lists)
            self.assertNotIn(level, said.getvalue())
        for path in (DEV, ROOT / "docs/reference/cli.md", ROOT / "docs/stages/oracle-ledger.md",
                     ROOT / "skills/semantic-crosscheck/references/codex.md"):
            for line in re.split(r"\n(?=\n|\|)|(?<=\.) ", read(path)):
                if "`doctor --maturity`" in line or "doctor --maturity` writes" in line:
                    with self.subTest(document=path.name):
                        self.assertIn("doctor/result.json", line)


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

    def test_what_is_refused_with_the_configuration_is_not_called_a_failed_check(self):
        """An option that nobody can select and a universe without a parent stop every stage before its checks."""
        option = '[decisions.how.options.%s]\n'
        tables = "\n[decisions.how]\n" + option % "total" + option % "mean" + 'excluded = "a reason"\n'
        universe = '[universes.late]\nderived_from = "early"\ndecisions = { how = "total" }\n'
        entry = "[measures.firm_open]\n"
        cases = (("decisions", (), 'decision = "how.mean"\n', ""), ("decisions", (), 'decision = "how.median"\n', ""),
                 ("universes", ("--out-root", "."), "", universe))
        for stage, more, line, extra in cases:
            with self.subTest(stage=stage, line=line), tempfile.TemporaryDirectory(prefix="sxc_t_refused_") as folder:
                project, out = Path(folder) / "demo", Path(folder) / "out"
                shutil.copytree(ROOT / "demo", project, ignore=shutil.ignore_patterns(".sxc"))
                path = project / "crosscheck.toml"
                path.write_text(read(path).replace(entry, entry + line, 1) + tables + extra, encoding="utf-8", newline="\n")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code = sxc.main([stage, "--config", str(path), "--out", str(out), *more])
                checks = json.loads(read(out / stage / "result.json"))["checks"]
                self.assertEqual((code, [check["id"] for check in checks]), (EXIT_CONFIG, ["stage"]))
                bullets = [" ".join(part.split()) for part in re.split(r"(?m)^- ", read(STAGE_PAGE[stage]))]
                row = next(row for row in read(ROOT / "docs" / "design.md").split("\n") if row.startswith(f"| {stage} |"))
                self.assertTrue([part for part in bullets if part.startswith(f"`{stage}:") and "(exit code 2)" in part])
                self.assertIn("when the configuration is read (exit 2)", row)
                self.assertNotRegex(row, r"`fail`(?:/exit 2)? on ")
                self.assertNotIn("`decisions:selected` fails", " ".join(bullets))

    def test_a_page_says_what_universe_changes_beside_the_run(self):
        """`--universe` also decides which results count, and in `impact` it concerns two files. The behaviour is tested in
        test_universe_results.py and test_v0620_challenge_contract.py."""
        pages = {"universes": "accept a result of the pipeline only for the selection that it was made with",
                 "challenge": "results of another selection fail `challenge:sources` (`stage_universe_mismatch`)",
                 "impact": "applies the options of this universe to both files"}
        for stage, words in pages.items():
            with self.subTest(stage=stage):
                self.assertIn(words, " ".join(running(STAGE_PAGE[stage]).split()))

    def test_census_compares_no_names_of_tests_with_include_fixtures(self):
        with tempfile.TemporaryDirectory(prefix="sxc_t_names_") as folder:
            project, out = Path(folder).resolve() / "project", Path(folder).resolve() / "out"
            shutil.copytree(ROOT / "demo", project, ignore=shutil.ignore_patterns(".sxc"))
            path = project / "crosscheck.toml"
            double = project / "tests" / Path(config.load(path).gold[0].sql).name
            double.parent.mkdir()
            double.write_text("SELECT 1\n", encoding="utf-8", newline="\n")
            found = []
            for more in ((), ("--include-fixtures",)):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    sxc.main(["census", "--config", str(path), "--root", str(project), "--out", str(out), *more])
                checks = json.loads(read(out / "census" / "result.json"))["checks"]
                found.append(next(check["status"] for check in checks if check["id"] == "census:name_collision"))
        self.assertEqual(found, ["fail", "pass"])
        option = next(part for part in re.split(r"(?m)^- ", running(STAGE_PAGE["census"])) if "--include-fixtures" in part)
        self.assertIn("Their names are then not compared", " ".join(option.split()))

    def test_codex_finds_the_page_of_every_stage(self):
        text = read(ROOT / "skills" / "semantic-crosscheck" / "references" / "codex.md")
        for stage, page in STAGE_PAGE.items():
            with self.subTest(stage=stage):
                self.assertRegex(text, rf"(?m)^\| [^|]*`{stage}`[^|]* \| \[{re.escape(page.name)}\]"
                                       rf"\(\.\./\.\./\.\./{re.escape(page.relative_to(ROOT).as_posix())}\) \|")


if __name__ == "__main__":
    unittest.main()
