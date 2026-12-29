"""Lists and formats that the documents restate, held against the code they come from.

Why: the documents list what the code knows better: the stages that refuse --config, the stages that read SXC_DEBUG,
the stages that have no command of their own, the allowed top-level tables, the stages whose check ids a page covers,
the functions of the package that a page names. Nothing
failed when such a list fell behind the code, and an outside reading of v0.66.0 found several that had. Each test here
derives the list from the code and compares it with the document in both directions, so a new stage or table fails the
test until the documents name it. No database or network is needed.
"""

import ast
import contextlib
import datetime
import io
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
import test_docs_catalogue as catalogue
from test_docs_cli import COMMAND_DOC, STAGE_PAGE, stage_options

from semantic_crosscheck import canon, config

ROOT = pgfixture.ROOT
SKILL_DIR = ROOT / "skills" / "semantic-crosscheck"
CLI = ROOT / "docs" / "reference" / "cli.md"
README = ROOT / "README.md"
CONFIG_MD = SKILL_DIR / "references" / "config.md"
COMMON = {"--config", "--out", "--quiet", "--universe"}          # listed once for all stages
DEV = ROOT / "commands" / "xc-dev.md"
NAMES = re.compile(r"`([a-z][a-z0-9-]*)`")
FILE_ENDINGS = ("jar", "json", "md", "properties", "py", "sql", "toml", "yaml")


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

    def test_stages_without_a_command_of_their_own_are_named_in_xc_dev(self):
        listed = [NAMES.findall(line.split("|")[1])[0] for line in read(DEV).split("\n") if line.startswith("| [`")]
        self.assertCountEqual(listed, set(sxc.STAGES) - set(COMMAND_DOC))

    def test_stages_that_refuse_a_universe(self):
        """The stages that read no configuration, and those that read one without applying `[universes]`."""
        refuse = {stage for stage in sxc.STAGES if "--universe" not in stage_options(stage)}
        self.assertLessEqual(refuse_config(), refuse)
        line = line_with(CLI, "설정을 읽지 않는 16개 단계와", "이 옵션을 거부합니다")
        design = read(ROOT / "docs" / "design.md").split("in\n  every stage that does not apply it (the sixteen above,", 1)[1]
        page = read(ROOT / "docs" / "stages" / "universes.md").split("Every stage that reads `crosscheck.toml`, except", 1)[1]
        places = {"cli.md": line.split("16개 단계와", 1)[1].split("는 이 옵션을", 1)[0], "design.md": design.split(")", 1)[0],
                  "universes.md": page.split(", accepts", 1)[0]}
        for name, listed in places.items():
            with self.subTest(document=name):
                self.assertEqual(set(NAMES.findall(listed)), refuse - refuse_config())
        dev = read(DEV).split("also takes `--config FILE` and, except", 1)[1].split("`--universe ID`", 1)[0]
        self.assertEqual(set(NAMES.findall(dev)), refuse - refuse_config() - set(COMMAND_DOC))

    def test_the_reference_starts_with_one_row_for_each_stage(self):
        """Its tables are the groups of `sxc.py --help`, in the same order. A row holds all options of its stage and leads to
        the page of the stage. The tools of a release stand at the end."""
        text = read(CLI)
        sections = text.split("\n## ")[1:]
        self.assertTrue(sections[-1].startswith("릴리스 검증 도구\n"))
        tables = [re.findall(r"(?m)^\| `([a-z0-9-]+)` \| (.+) \|$", part) for part in sections[:len(sxc.GROUPS)]]
        self.assertEqual([[stage for stage, _row in rows] for rows in tables], [list(group) for group in sxc.GROUPS.values()])
        for stage, row in (found for rows in tables for found in rows):
            links = {(CLI.parent / target).resolve() for target in re.findall(r"\]\(([^)#]+)", row)}
            with self.subTest(stage=stage):
                self.assertTrue(links & {STAGE_PAGE[stage], ROOT / "docs" / f"{stage}.md"})
            for option in stage_options(stage) - COMMON:
                with self.subTest(stage=stage, option=option):
                    self.assertRegex(row, rf"{re.escape(option)}(?![\w-])")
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
            if stage in ("any", "optional"):
                continue
            with self.subTest(stage=stage, check=pattern):
                self.assertTrue(stage in rows or stage.replace("-", "_") in rows or f"`{stage}`" in left_out)


class MissingPartsTest(unittest.TestCase):
    """How a stage ends when its database, its program or the Cube adapter is missing. A script that waits for exit code 3
    has to know the exceptions: until v0.68.0 the reference named two of eight. Every stage that needs one of them runs
    once without all of them, except cube-install (it downloads) and reason and verify (they need the result of build)."""

    def test_the_pages_name_every_stage_that_does_not_end_with_3(self):
        ended = {1: set(), 2: set(), 3: set()}
        with tempfile.TemporaryDirectory(prefix="sxc_t_missing_") as folder:
            root = Path(folder)
            for name in ("demo", "examples"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns(".sxc"))
            examples, demo = root / "examples", ["--config", root / "demo" / "crosscheck.toml"]
            other = shutil.copy(demo[1], root / "demo" / "other.toml")
            query = root / "query.sql"
            query.write_text("SELECT part_id FROM part\n", encoding="utf-8")     # a table that counterexample generates
            calls = {"doctor": demo, "demo": demo, "build": demo, "cube": demo, "rdfunit": demo, "ontop": demo,
                     "robot": [*demo, "--other-config", other], "odcs": [*demo, "--export", root / "contract.yaml"],
                     "check-model": ["--config", examples / "check-model" / "cube-check.toml"],
                     "expect": ["--config", examples / "expect" / "crosscheck.toml", "--allow-fixture-database"],
                     "data-rules": ["--config", examples / "data-rules" / "crosscheck.toml"],
                     "measure-oracle": ["--config", examples / "measure-oracle" / "crosscheck.toml",
                                        "--spec", examples / "measure-oracle" / "sum.json"],
                     "grain": ["--config", examples / "grain" / "crosscheck.toml", "--spec", examples / "grain" / "contract.json"],
                     "counterexample": ["--reference-sql", query, "--candidate-sql", query],
                     "cube-replay": ["--mutation-operator", "measure_agg_to_max", "--allow-scratch-schema"],
                     "plan-compare": ["--spec", examples / "plan-compare" / "integer-index.json"],
                     "tlp": ["--spec", examples / "tlp" / "sum-null.json"], "morph-kgc": [], "shacl-corpus": []}
            env = {name: value for name, value in os.environ.items() if not name.startswith(("SXC_", "PG", "JAVA"))}
            env |= {"PATH": folder, "SXC_CUBE_HOME": str(root / "none")}
            for stage, argv in calls.items():
                with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()) as said, \
                        contextlib.redirect_stderr(said), self.subTest(stage=stage):
                    code = sxc.main([stage, *map(str, argv), "--out", str(root / "out" / stage)])
                    self.assertIn(code, ended, said.getvalue())
                    ended[code].add(stage)
        named = {1: set(), 2: set()}
        for part in line_with(CLI, "| **3** |").split("예외: ", 1)[1].split(", "):
            named[int(re.findall(r" ([123])(?:[ .]|$)", part)[-1])] |= set(NAMES.findall(part))
        self.assertEqual(named, {1: ended[1], 2: ended[2]})
        dev = " ".join(read(DEV).split()).split("end with 1 and `not_run` checks instead:", 1)[1].split(". ", 1)[0]
        self.assertEqual(set(NAMES.findall(dev)), ended[1] - set(COMMAND_DOC))


class ConfigurationTest(unittest.TestCase):
    def test_top_level_tables(self):
        section = read(CONFIG_MD).split("## Top level", 1)[1].split("\n## ", 1)[0]
        sentence = section.split("The other top-level keys are", 1)[1].split("any other key", 1)[0]
        self.assertEqual(set(re.findall(r"`([a-z_]+)`", sentence)) | {"version"}, set(config.TABLES))


class OneMaintainerTest(unittest.TestCase):
    """What SECURITY.md says about an installation when nobody works on the project any more."""

    OPENS = {"cube_client.py",         # the Cube server on 127.0.0.1 that the stage started
             "cube_install.py",        # npm and the releases of Cube, when the user installs the adapter
             "oops.py"}                # `reason --oops` uploads the ontology, only when it is asked for
    PYTHON, NODE = re.compile(r"urlopen|build_opener|HTTPS?Connection\("), re.compile(r"\bfetch\(|https?\.(?:get|request)\(")

    def test_the_plugin_contacts_no_server_of_this_project(self):
        page = " ".join(read(ROOT / "SECURITY.md").split())
        self.assertIn("no stage contacts a server of this project, nothing in the plugin reports its use, and Cube's telemetry "
                      "is switched off", page)
        opens = set()
        for path in SKILL_DIR.rglob("*"):
            if path.suffix in (".py", ".js", ".cjs", ".mjs", ".json") and "node_modules" not in path.parts:
                text = read(path)
                with self.subTest(file=path.name):
                    self.assertNotIn("github.com/technoetic", text.lower())
                if (self.PYTHON if path.suffix == ".py" else self.NODE).search(text):
                    opens.add(path.name)
        self.assertEqual(opens, self.OPENS)
        self.assertIn('"CUBEJS_TELEMETRY": "false"', read(SKILL_DIR / "scripts" / "semantic_crosscheck" / "cube_run.py"))

    def test_the_lock_files_that_the_page_names_exist(self):
        for name in ("requirements/core.lock.txt", "requirements/reason.lock.txt",
                     "skills/semantic-crosscheck/adapters/cube/package-lock.json"):
            with self.subTest(file=name):
                self.assertTrue((ROOT / name).is_file())


class PythonNamesTest(unittest.TestCase):
    """`module.name` in a page of the present state must stand in the package, as a definition or in a quoted text (a
    check id, a file name, a field of a result). References to sources may name a function that was removed when the
    same entry says so."""

    REMOVED = "0.68.0에서 제거"

    def test_functions_that_a_page_names_exist(self):
        defined, quoted = {}, set()
        for path in sorted((SKILL_DIR / "scripts" / "semantic_crosscheck").glob("*.py")):
            names = defined.setdefault(path.stem, set())
            for node in ast.walk(ast.parse(read(path))):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    names.add(node.name)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    names.add(node.id)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    quoted.update(re.findall(r"\w+", node.value))
        used = 0
        pages = [page for page in (*catalogue.user_documents(), *sorted((ROOT / "docs").glob("*.md")))
                 if page.parent.name != "releases" and page.name != "CHANGELOG.md"]     # these tell what was
        for page in dict.fromkeys(pages):
            for entry in re.split(r"\n(?=- |\n|\|)", read(page)):
                for module, name in re.findall(r"(?<![\w./-])([a-z][a-z0-9_]*)\.([A-Za-z_]\w*)(?!\w|\*)", entry):
                    if module in defined and name not in FILE_ENDINGS:
                        used += 1
                        if self.REMOVED not in entry:
                            with self.subTest(document=page.name, name=f"{module}.{name}"):
                                self.assertIn(name, defined[module] | quoted)
        self.assertGreater(used, 100)


class TimeFormTest(unittest.TestCase):
    def test_documents_show_the_form_that_is_compared(self):
        moment = datetime.datetime(2026, 1, 5, 10, 30, 0, 123999)
        self.assertEqual(canon.canon(moment, "time"), "2026-01-05T10:30:00.123")
        self.assertEqual(canon.canon("2026-01-05T10:30:00.123", "time"), "2026-01-05T10:30:00.123")
        row = line_with(ROOT / "docs" / "design.md", "| `time` | `YYYY-MM-DD")
        self.assertIn("| `time` | `YYYY-MM-DDTHH:MM:SS.mmm` in UTC", row)
        self.assertIn("Times are compared in UTC, to the millisecond", read(SKILL_DIR / "references" / "pitfalls.md"))
        self.assertIn("'YYYY-MM-DDTHH:MM:SS.mmm' in UTC", canon.__doc__)


if __name__ == "__main__":
    unittest.main()
