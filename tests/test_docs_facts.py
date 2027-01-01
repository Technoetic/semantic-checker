"""Lists and formats that the documents restate, held against the code they come from.

Why: the documents list what the code knows better: the stages that refuse --config, the stages that read SXC_DEBUG,
the stages that have no command of their own, the allowed top-level tables, the stages whose check ids a page covers,
the functions of the package that a page names. Nothing
failed when such a list fell behind the code, and an outside reading of v0.66.0 found several that had. Each test here
derives the list from the code and compares it with the document in both directions, so a new stage or table fails the
test until the documents name it. Since v0.68.0 the sections of README.md are pages of their own; PageFactsTest holds the
defaults, limits and counts that they repeat. No database or network is needed.
"""

import ast
import contextlib
import dataclasses
import datetime
import io
import json
import os
import re
import shutil
import ssl
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
import test_docs_catalogue as catalogue
from test_docs_cli import COMMAND_DOC, STAGE_PAGE, load_text, stage_options, stage_parsers, with_value

from semantic_crosscheck import (bom_exhaustive, canon, config, cube_client, cube_install, cube_run, db, doctor, evidence,
                                 metamorphic, mutate, next_step, origin, provenance, report, runtime_provenance, shacl_check,
                                 stage_check_model)
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_ENV, EXIT_FAIL

ROOT = pgfixture.ROOT
SKILL_DIR = ROOT / "skills" / "semantic-crosscheck"
CLI = ROOT / "docs" / "reference" / "cli.md"
INSTALL = ROOT / "docs" / "install.md"
DATA_VERSIONS = ROOT / "docs" / "data-versions.md"
LIMITS = ROOT / "docs" / "limits.md"
PAGES = [ROOT / "README.md", INSTALL, DATA_VERSIONS, LIMITS,
         *(ROOT / "docs" / f"{name}.md" for name in ("quick-start", "concepts", "troubleshooting", "security-model", "evidence"))]
TROUBLE = ROOT / "docs" / "troubleshooting.md"
SECURITY_MODEL = ROOT / "docs" / "security-model.md"
CONFIG_MD = SKILL_DIR / "references" / "config.md"
PACKAGE = SKILL_DIR / "scripts" / "semantic_crosscheck"
COMMON = {"--config", "--out", "--quiet", "--universe"}          # listed once for all stages
DEV = ROOT / "commands" / "xc-dev.md"
NAMES = re.compile(r"`([a-z][a-z0-9-]*)`")
NUMERALS = {2: "두", 3: "세", 4: "네", 5: "다섯", 6: "여섯"}          # in front of a noun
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
        for path in (INSTALL, CONFIG_MD):
            with self.subTest(document=path.name):
                row = line_with(path, "| `SXC_DEBUG` |")
                self.assertEqual(set(NAMES.findall(row.split("|")[2])), expected)
                self.assertRegex(row, "`counterexample --constraint-audit`, [^`]*`(?:spec_source|expect)`[^`]*`(?:spec_source|expect)`")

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


def defaults(table) -> dict:
    return {f.name: f.default for f in dataclasses.fields(table)}


class PageFactsTest(unittest.TestCase):
    def test_settings_that_bind_a_result(self):
        """The table at the top of data-versions.md gives the default of each setting, and the text names every value."""
        text = read(DATA_VERSIONS)
        shown = {name: default for name, default in re.findall(r"^\| `(\w+)` \| ([^|]+) \|", text, re.M)}
        source = defaults(config.Source)
        self.assertEqual(shown, {"data_fingerprint": f'`"{source["data_fingerprint"]}"`',
                                 "data_revision_sql_file": f'`"{source["data_revision_sql_file"]}"`'
                                 if source["data_revision_sql_file"] else "없음",
                                 "runtime_evidence": f"`{str(source['runtime_evidence']).lower()}`"})
        for value in config.DATA_FINGERPRINT:
            with self.subTest(value=value):
                self.assertIn(f'`"{value}"`', text)

    def test_named_settings_exist(self):
        tables = {"source": config.Source, "verify": config.Verify, "cube": config.Cube, "ontology": config.Ontology}
        found = 0
        for path in PAGES:
            for table, key in re.findall(r"`(source|verify|cube|ontology)\.([a-z_]+)(?: = [^`]*)?`", read(path)):
                found += 1
                with self.subTest(document=path.name, key=f"{table}.{key}"):
                    self.assertIn(key, defaults(tables[table]))
        self.assertGreater(found, 10)

    def test_limits_and_defaults(self):
        text, verify = read(LIMITS), defaults(config.Verify)
        cap, server = f"{config.PAIR_KEY_CAP:,}", stage_check_model.OLDEST_SERVER // 10000
        for fact in (f"`crosscheck.toml`의 지표는 {', '.join(f'`{agg}`' for agg in config.AGGS)}입니다",
                     f"키가 {cap}개를 넘으면 {cap}개를 골라",
                     f"`verify.pair_key_budget`(기본 {verify['pair_key_budget']})", f"최대 {cap}키씩 나눠 비교합니다",
                     f"질의마다 {cube_client.DEFAULT_LIMIT:,}행",
                     f"두 열은 {'·'.join(f'`{name}`' for name in shacl_check.PAIR_TYPES)}이고",
                     f"| 지표 쌍의 키 | {cap}개. `verify.pair_key_budget`으로 바꿉니다. | 표본 {cap}개만 비교 |",
                     f"| {verify['shacl_max_rows']:,}행. `verify.shacl_max_rows`로 바꿉니다. |",
                     f"| {verify['owl_max_individuals']:,}개. `verify.owl_max_individuals`로 바꿉니다. |",
                     f"`check-model`을 포함한 모든 데이터베이스 검사에는 PostgreSQL {server} 이상이 필요합니다."):
            with self.subTest(fact=fact):
                self.assertIn(fact, text)
        self.assertEqual(server, db.MIN_SERVER_VERSION // 10000)
        self.assertIn(f"**PostgreSQL {server} 이상** (`check-model` 포함)", read(INSTALL))

    def test_numbers_that_stand_in_one_sentence_only(self):
        """A changed minimum, version or exit code has to reach these sentences, too."""
        postgres, java = db.MIN_SERVER_VERSION // 10000, doctor.MIN_JAVA
        purrdf = re.search(r'^purrdf==.*python_version >= "([\d.]+)"', read(ROOT / "requirements" / "reason.txt"), re.M).group(1)
        share, = set(re.findall(r'"d(\d+)_keys"', read(PACKAGE / "shape_q.py")))
        fullstack, = re.findall(r"SXC_TEST_FULLSTACK: '(\w+)'", read(ROOT / ".github" / "workflows" / "tests.yml"))
        facts = {
            INSTALL: (f"(Eclipse Temurin {java})", f"PostgreSQL {postgres}이 필요한 까닭은", f"- Java {java}, 그리고 macOS와 Linux arm64에서",
                      f"Python {purrdf}부터는 purrdf도"),
            LIMITS: (f"Cube는 {config.CUBE_VERSION}로 고정합니다", f"{share}% 탐지 한계(`d{share}_keys`)", f"{share}% 확률로 찾는다는"),
            DATA_VERSIONS: (f"차이를 찾으면 `fail`이고 종료 코드는 {EXIT_FAIL}입니다", f"관계가 깨지면 종료 코드 {EXIT_FAIL}과 ",
                            f"`fail`과 종료 코드 {EXIT_FAIL}이 정상입니다"),
            TROUBLE: (f"| 종료 코드 {EXIT_FAIL}과 예외 종류·위치 |",),
            SECURITY_MODEL: (f"participant PG as PostgreSQL {postgres}\n",),
            ROOT / "docs" / "quick-start.md": (f"전용 PostgreSQL {postgres} 데이터베이스에 넣고",),
            ROOT / "docs" / "concepts.md": (f"| PostgreSQL {postgres}, `WITH RECURSIVE`",),
            ROOT / "docs" / "evidence.md": (f"전용 PostgreSQL {postgres} 서버의 superuser 연결을", f"`SXC_TEST_FULLSTACK={fullstack}`에서는"),
        }
        for path, texts in facts.items():
            for text in texts:
                with self.subTest(document=path.name, text=text):
                    self.assertIn(text, read(path))
        code = read(PACKAGE.parent / "sxc.py") + read(PACKAGE / "cube_run.py")
        for name in ("SXC_DEBUG", "SXC_CUBE_DEBUG"):
            on, = set(re.findall(rf'os\.environ\.get\("{name}"\) == "(\w+)"', code))
            shown = {value for path in PAGES for value in re.findall(rf"`{name}=([^`]*)`", read(path))}
            with self.subTest(variable=name):
                self.assertIn(f"| `{on}`이면 ", line_with(INSTALL, f"| `{name}` |"))
                self.assertEqual(shown, {on})

    def test_kinds_of_evidence(self):
        section = read(ROOT / "docs" / "concepts.md").split("### 근거의 종류\n", 1)[1].split('\n<a id="', 1)[0]
        self.assertEqual(re.findall(r"^- `(\w+)`: ", section, re.M), list(evidence.REPORT_KINDS))

    def test_options_of_the_counterexample_search(self):
        text = read(DATA_VERSIONS)
        scope = (f"부품은 {bom_exhaustive.MIN_PARTS}~{bom_exhaustive.MAX_PARTS}개, BOM 줄은 1~{bom_exhaustive.MAX_LINES}개, "
                 f"같은 두 부품 사이의 줄은 최대 {bom_exhaustive.MAX_LINES_PER_PAIR}개, "
                 f"`qty_per`는 {' 또는 '.join(map(str, bom_exhaustive.QUANTITIES))}입니다")
        cases = f"{bom_exhaustive.cases_total():,}"
        default = {option: a.default for a in stage_parsers()["counterexample"]._actions for option in a.option_strings}
        for fact in (f"작은 BOM {len(bom_exhaustive.structures()):,}종을 두 가지 부품 이름 배치로 모두 실행합니다({cases}건)", scope,
                     f"생략하거나 {cases} 이상이어야", f"V4의 {len(mutate.OPERATORS)}개 연산자",
                     f"`--solver-timeout-ms {default['--solver-timeout-ms']}`", f"기본은 `{default['--shrink-strategy']}`입니다",
                     f"바꾸는 방법은 {NUMERALS[len(metamorphic.RELATIONS)]} 가지입니다",
                     f"정확한 수량과도 비교합니다(`{metamorphic.ORACLE_ID}`)"):
            with self.subTest(fact=fact):
                self.assertIn(fact, text)
        self.assertEqual(len(bom_exhaustive.PLACEMENTS), 2)
        known = stage_options("counterexample") | stage_options("reason")
        for option in re.findall(r"`(--[a-z][a-z0-9-]*)", text):
            with self.subTest(option=option):
                self.assertIn(option, known)

    def test_versions_of_glibc(self):
        (a, b), (c, d) = cube_install.GLIBC_MIN["linux-x64-glibc"], cube_install.GLIBC_MIN["linux-arm64-glibc"]
        self.assertIn(f"x64는 **glibc {a}.{b}** 이상, arm64는 **glibc {c}.{d}** 이상", read(INSTALL))
        self.assertIn(f"glibc가 x64는 {a}.{b}, arm64는 {c}.{d} 이상이어야",
                      line_with(ROOT / "docs" / "troubleshooting.md", "cube_install:smoke"))

    def test_the_size_of_the_adapter_is_the_same_everywhere(self):
        pages = [ROOT / "README.md", ROOT / "docs" / "quick-start.md", ROOT / "commands" / "xc-install.md"]
        self.assertEqual(len({n for path in pages for n in re.findall(r"(?:약|about) (\d+) MB", read(path))}), 1)

    def test_the_stages_that_run_v1_to_v5(self):
        stages = {}
        for stage, pattern in catalogue.catalogue():
            if re.match(r"v[1-5]:", pattern):
                stages.setdefault(stage, set()).add(pattern[:2].upper())
        self.assertEqual(set(stages), {"verify", "reason"})
        first, *_, last = sorted(stages["verify"])
        self.assertIn(f"{first}부터 {last}까지는 `verify`가, {'·'.join(stages['reason'])}는 `reason`이 실행합니다", read(PAGES[0]))

    def test_sentences_name_the_stage_that_does_it(self):
        """With another name in it, such a sentence still names a stage that exists; only the code knows that it is wrong."""
        def stage(start: str) -> str:
            found, = {name for name, pattern in catalogue.catalogue() if pattern.startswith(start) and name != "any"}
            return found

        def module(text: str) -> str:
            found, = (path.stem.removeprefix("stage_").replace("_", "-") for path in PACKAGE.glob("*.py") if text in read(path))
            return found

        front, quick, concepts = PAGES[0], ROOT / "docs" / "quick-start.md", ROOT / "docs" / "concepts.md"
        loads, installs = module("db.connect(cfg.source.owner_dsn_env)"), module('[npm, "ci", "--ignore-scripts"')
        judges, compares, rights = stage("stage:"), stage("shacl:pair:"), stage("privileges:")
        binds = "·".join(f"`{name}`" for name in origin.DATA_STAGES)
        for path, fact in (
                (front, f"원본에 쓰는 명령은 가상 데이터를 넣는 `{loads}`뿐입니다"), (front, f"아래의 `{loads}` 명령까지 마친 뒤 `check-model --config"),
                (front, f"`{installs}`을 한 번 실행하면 설치되고"), (quick, f"- loader 역할은 `{loads}`에서만 씁니다"),
                (quick, f"- `{installs}`은 npm으로 고정된 패키지를"), (INSTALL, f"| `SXC_PG_OWNER_DSN` | `{loads}` |"),
                (INSTALL, f"기록이 없거나 다르면 `{judges}`는 그 결과를 최신으로 인정하지 않습니다"),
                (concepts, f"{binds}가 검사하는 모델은 이 설정에서 생성한 것입니다"),
                (DATA_VERSIONS, f"{binds}는 시작과 끝에 원본 테이블을 읽어 해시를 남깁니다. `{judges}`는 한 번 더 읽어 견줍니다"),
                (DATA_VERSIONS, f"그리고 `{judges}`가 실제 DB에서 버전을 조회하고"),
                (LIMITS, f"`not_run`인 쌍 검사가 있으면 `{compares}`과 `{judges}`는 통과할 수 없습니다"),
                (TROUBLE, f"- `{installs}`은 npm 프록시 설정을 사용합니다"), (TROUBLE, f"- `{loads}`에서는 loader의 `PGPASSWORD`를"),
                (TROUBLE, f"`verify.owl_max_individuals`를 검토하고 `{compares}`을 다시 실행합니다"),
                (SECURITY_MODEL, f"은 `{loads}`가 가상 데이터를 넣을 때만 씁니다"), (SECURITY_MODEL, f"| **DB 권한** | `{rights}`가 검사 역할의")):
            with self.subTest(document=path.name, fact=fact):
                self.assertIn(fact, read(path))
        self.assertIn(f"Load the demo data with the stage `{loads}`", read(ROOT / "examples" / "check-model" / "README.md"))
        layers = {"PostgreSQL": ("closure:",), "SHACL": ("shape:", "shacl:"), "OWL · HermiT": ("owl:", "v5:"),
                  "Cube Core": ("cube:gold_members", "v1:")}
        for layer, checks in layers.items():
            with self.subTest(layer=layer):
                shown = NAMES.findall(line_with(concepts, f"| **{layer}** |").rsplit("|", 2)[1])
                self.assertEqual(shown, list(dict.fromkeys(stage(start) for start in checks)))

    def test_the_stage_with_a_database_of_its_own(self):
        own = [name for name, parser in stage_parsers().items() for option in parser._actions if option.default == "SXC_EXPECT_DSN"]
        self.assertEqual(NAMES.findall(line_with(INSTALL, "| `SXC_EXPECT_DSN` |").split("|")[2]), own)
        self.assertEqual(re.findall(r"`([a-z-]+)` 제외", line_with(INSTALL, "| `SXC_PG_DSN` |")), own)

    def test_commands_that_are_not_called_like_their_stage(self):
        runs = {path.stem: re.search(r'scripts/sxc\.py" (\S+)', read(path)).group(1) for path in (ROOT / "commands").glob("xc-*.md")}
        others = {name: stage for name, stage in runs.items() if name != f"xc-{stage}" and not stage.startswith("<")}
        text = read(INSTALL)
        self.assertEqual(dict(re.findall(r"`/(xc-[a-z-]+)`[은는] `([a-z-]+)` 단계", text)), others)
        self.assertIn(f"`/xc-<단계>`입니다. {'하나' if len(others) == 1 else NUMERALS[len(others)] + ' 가지'}만 다릅니다", text)
        named = re.findall(r"`([a-z-]+)`은 `/semantic-crosscheck:(xc-[a-z-]+)`입니다", read(PAGES[0]))
        self.assertEqual(named, [(others["xc-install"], "xc-install")])

    def test_the_platforms_of_the_cube_adapter(self):
        """README.md and the table of install.md name every platform with a pinned native module, and no other."""
        names, kinds = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}, {}
        for system, kind, _ in (key.split("-") for key in cube_install.PLATFORMS):
            kinds.setdefault(names[system], set()).add(kind)
        for path, words in ((PAGES[0], ("Cube는 ", "에서 실행됩니다")), (INSTALL, ("지원 플랫폼 |", "| —"))):
            line = line_with(path, *words).split(words[0], 1)[1].split(words[1], 1)[0]
            shown = {name: set(re.split("[·/]", listed)) for name, listed in re.findall(r"(\w+) ((?:x64|arm64)(?:[·/]arm64)?)", line)}
            with self.subTest(document=path.name):
                self.assertEqual(shown, kinds)

    def test_the_stages_that_start_cube(self):
        """The row of SXC_CUBE_HOME names them all; README.md names those among its own commands that need Node.js."""
        starts = {"stage_cube": "cube", "stage_verify": "verify", "mutate": "verify", "stage_check_model": "check-model",
                  "expect": "expect", "cube_replay": "cube-replay", "measure_oracle": "measure-oracle"}
        found = {path.stem for path in PACKAGE.glob("*.py") if re.search(r"^\s+(?:with|serving =) cube_run\.serve\(", read(path), re.M)}
        self.assertEqual(found - {"cube_run"}, set(starts))
        stages = set(starts.values())
        self.assertEqual(set(NAMES.findall(line_with(INSTALL, "| `SXC_CUBE_HOME` |").split("|")[2])), stages | {"cube-install", "doctor"})
        self.assertLessEqual(set(NAMES.findall(line_with(INSTALL, "| Node.js + npm |").split("|")[2])), stages | {"cube-install"})
        front = read(PAGES[0])
        used = set(re.findall(r"^python \S+/sxc\.py ([a-z-]+)", front, re.M))
        self.assertEqual(set(NAMES.findall(line_with(PAGES[0], "- **Node.js"))), used & (stages | {"cube-install"}))

    def test_the_stages_that_look_for_java(self):
        readers = {"doctor": "doctor", "owl": "reason", "elk": "reason", "stage_reason": "reason", "shacl_corpus": "shacl-corpus"}
        self.assertEqual({path.stem for path in PACKAGE.glob("*.py") if "SXC_JAVA" in read(path)}, set(readers))
        self.assertEqual(set(NAMES.findall(line_with(INSTALL, "| `SXC_JAVA` |").split("|")[2])), set(readers.values()))

    def test_what_the_ci_runs(self):
        workflow = read(ROOT / ".github" / "workflows" / "tests.yml")
        systems, pythons = (re.search(rf"^        {key}: \[(.+)\]$", workflow, re.M).group(1).replace("'", "").split(", ")
                            for key in ("os", "python"))
        line = line_with(INSTALL, "- 단위 테스트는 ")
        self.assertEqual(sorted(re.findall(r"`(macos-[\w-]+)`", line)), sorted(name for name in systems if name.startswith("macos")))
        mac = re.findall(r"macOS (\d+) [^`]*`macos-(\d+)", line)
        self.assertEqual([named for named, _ in mac], [runner for _, runner in mac])
        self.assertEqual(len(mac), 2)
        self.assertIn(f"Python {'과 '.join(pythons)}으로", line)
        postgres, java, node = (re.search(rf"{key}(\d+)", workflow).group(1)
                                for key in ("image: postgres:", "java-version: '", "node-version: '"))
        self.assertIn(f"PostgreSQL {postgres}, Java {java}, Node.js {node}로", line_with(INSTALL, "- 통합 테스트와 데모는 "))
        linked = {name for path in PAGES for name in re.findall(r"/actions/workflows/([\w.-]+)", read(path))}
        self.assertEqual(linked, {"tests.yml"})

    def test_messages_and_exit_codes(self):
        """A user looks for the message on the screen; the exit code is the one that the stage returns."""
        text = read(DATA_VERSIONS)
        for note in (provenance.UNBOUND_NOTE, runtime_provenance.UNBOUND_NOTE):
            with self.subTest(note=note[:30]):
                self.assertIn(f"`{note.split(':', 1)[0]}`로 시작하는 `NOT PROVEN` 줄", text)
        printed = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = sxc.main(["build", "--config", str(Path(folder) / "missing.toml")])
        self.assertIn("--config missing.toml: no such file", printed.getvalue())
        self.assertEqual(code, EXIT_CONFIG)
        text = read(TROUBLE)
        for fact in (f"`--config <name>: no such file`과 종료 코드 {code}", f"`demo`의 종료 코드 {EXIT_CONFIG}",
                     f"`reason`의 종료 코드 {EXIT_ENV}", f"`cube-install`의 종료 코드 {EXIT_ENV}",
                     f"Cube를 쓰는 단계의 종료 코드 {EXIT_ENV}", f"평문으로 내려가는 대신 종료 코드 {EXIT_ENV}으로 거부합니다"):
            with self.subTest(fact=fact):
                self.assertIn(fact, text)

    def test_the_modes_that_check_a_server_certificate(self):
        def meaning(mode):
            context = db.ssl_context(mode, "system", "SXC_PG_DSN")
            return "checked" if isinstance(context, ssl.SSLContext) else "encrypted" if context else "offered" if context is None else "off"

        modes = {}
        for mode in db.SSLMODES:
            modes.setdefault(meaning(mode), []).append(f"`{mode}`")
        text = read(TROUBLE)
        for fact in (f"서버 인증서를 검증하는 것은 `sslmode={'와 '.join(modes['checked'])[1:]}뿐입니다",
                     f"{'·'.join(modes['encrypted'])}는 인증서를 검증하지 않고 암호화만 합니다",
                     f"{'와 '.join(modes['offered'])}는 Python 단계에서만 씁니다"):
            with self.subTest(fact=fact):
                self.assertIn(fact, text)

    def test_the_cube_adapter_listens_and_reads_as_the_pages_say(self):
        server = read(SKILL_DIR / "adapters" / "cube" / "server.js")
        address = re.search(r"app\.listen\([^\n]*, '([\d.]+)'", server).group(1)
        self.assertIn(f"이 컴퓨터(`{address}`)에서만 접속을 받습니다", read(PAGES[0]))
        self.assertIn(f"`{address}`에서만 접속을 받고", read(SECURITY_MODEL))
        self.assertEqual({shown for path in PAGES for shown in re.findall(r"(?<![\d.])(?:\d+\.){3}\d+(?!\d|\.\d)", read(path))}, {address})
        session = re.search(r"`PGOPTIONS=(-c \w+=\w+)`", read(SECURITY_MODEL)).group(1)
        self.assertIn(f" {session} ", read(PACKAGE / "cube_run.py"))
        self.assertIn('[npm, "ci", "--ignore-scripts"', read(PACKAGE / "cube_install.py"))
        self.assertIn("`npm ci --ignore-scripts`", read(SECURITY_MODEL))
        (planner, value), = cube_run.PLANNER_ENV.items()
        self.assertIn(f"(`{planner}={value}`)", read(INSTALL))

    def test_the_stages_that_only_read_the_database(self):
        """Both security pages name them: the stages of README.md whose modules open no transaction that writes."""
        writers = {path.stem.removeprefix("stage_").replace("_", "-") for path in PACKAGE.glob("*.py") if "with db.write_tx(" in read(path)}
        self.assertEqual(writers, {"demo", "build", "cube-replay"})
        readers = set(re.findall(r"^python \S+/sxc\.py ([a-z-]+)", read(PAGES[0]), re.M)) - writers - {"cube-install"}
        row = line_with(SECURITY_MODEL, "| **원본 읽기** |")
        policy = re.search(r"says what it does not follow\. (.+?) read in `READ ONLY` transactions", read(ROOT / "SECURITY.md"))
        for name, listed in (("security-model.md", row.split("은 시간 제한이 있는 `READ ONLY`", 1)[0]), ("SECURITY.md", policy.group(1))):
            with self.subTest(document=name):
                self.assertEqual(set(NAMES.findall(listed)), readers)
        level, = set(re.findall(r'isolation="([a-z ]+)"', read(PACKAGE / "stage_data_rules.py")))
        self.assertIn(f"`data-rules`는 하나의 `{level.upper()}` 스냅샷으로 읽고", row)

    def test_the_default_places_that_a_user_deletes(self):
        """The folder of the Cube adapter on every system, and the output schema."""
        row = line_with(INSTALL, "| Cube 어댑터 |")
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()

            def default(system: str, **variables) -> str:
                with mock.patch.dict(os.environ, variables), mock.patch.object(sys, "platform", system), \
                        mock.patch.object(Path, "home", return_value=home):
                    for name in {"SXC_CUBE_HOME", "LOCALAPPDATA", "XDG_CACHE_HOME"} - set(variables):
                        os.environ.pop(name, None)
                    return cube_run.cube_home().relative_to(home).as_posix()

            windows = default("win32", LOCALAPPDATA=str(home)).replace("/", "\\")
            for place in (f"%LOCALAPPDATA%\\{windows}", f"$XDG_CACHE_HOME/{default('linux', XDG_CACHE_HOME=str(home))}",
                          f"~/{default('linux')}"):
                with self.subTest(place=place):
                    self.assertIn(f"`{place}`", row)
        self.assertIn(f"`DROP SCHEMA {defaults(config.Source)['output_schema']} CASCADE`", read(INSTALL))

    def test_the_gold_queries_that_need_the_closure(self):
        """Without a closure in the database these fail; quick-start.md gives their number."""
        gold = tomllib.loads(read(ROOT / "demo" / "crosscheck.toml"))["gold"]
        number = sum("_closure." in json.dumps(query["cube_query"]) for query in gold)
        self.assertIn(f"폐포를 쓰는 {NUMERALS[number]} gold 질의의", read(ROOT / "docs" / "quick-start.md"))

    def test_the_folders_of_the_contributing_guide_exist(self):
        tree = read(ROOT / "CONTRIBUTING.md").split("## Folders", 1)[1].split("```")[1]
        names = re.findall(r"^[├└]── (\S+)", tree, re.M)
        self.assertGreater(len(names), 15)
        self.assertEqual([name for name in names if name.endswith(".md")], sorted(path.name for path in ROOT.glob("*.md")))
        for name in names:
            with self.subTest(name=name):
                self.assertTrue((ROOT / name).is_dir() if name.endswith("/") else (ROOT / name).is_file())


class PageNamesTest(unittest.TestCase):
    """What stands in code style on README.md and its pages: a user copies it, or looks for it in a result or a file."""

    NOT_OURS = {"q_e", "HTTPS_PROXY"}      # a letter of the formula for BOM quantities; a variable that npm and Python read

    @classmethod
    def setUpClass(cls):
        kinds = {".py", ".js", ".json", ".toml", ".sql", ".yml", ".txt", ".csv"}
        files = [path for folder in ("skills", "tools", "demo", "examples", "requirements", ".github")
                 for path in (ROOT / folder).rglob("*")
                 if path.suffix in kinds and path.name != "package-lock.json" and ".sxc" not in path.parts]
        cls.source = "\n".join(read(path) for path in (*files, ROOT / "docs" / "setup-roles.sql"))
        cls.files = {path.name for path in (*files, *(ROOT / "docs").rglob("*"), *ROOT.glob("*"))}
        # without code blocks (test_packaging.py parses their commands) and without open places (<<COMMANDS: ...>>)
        cls.spans = {path: re.findall(r"`([^`\n]+)`", re.sub(r"(?ms)^\s*```.*?^\s*```$|<<[A-Z]+: .*?>>", "", read(path)))
                     for path in PAGES}

    def each(self, pattern: str):
        """(page, match) of a pattern in the code spans of every page"""
        for path, spans in self.spans.items():
            for name in sorted({name for span in spans for name in re.findall(pattern, span)}):
                yield path.name, name

    def test_names_are_known_to_the_code(self):
        found = 0
        for page, name in self.each(r"(?<![\w./-])(?:PG[A-Z]{4,}|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![\w-])"):
            if name not in self.NOT_OURS:
                found += 1
                with self.subTest(document=page, name=name):
                    self.assertTrue(re.search(rf"\b{name}\b", self.source), "no file of the plugin has this name in it")
        self.assertGreater(found, 60)
        for path in PAGES:                  # a variable also where it is set, in a code block
            for name in sorted(set(re.findall(r"\b(?:SXC_[A-Z_]+|PG[A-Z]{4,})\b", read(path))) - self.NOT_OURS):
                with self.subTest(document=path.name, variable=name):
                    self.assertTrue(re.search(rf"\b{name}\b", self.source))
        for page, name in self.each(r"\b([a-z_]+_)<\w+>"):        # v_shape_<id>
            with self.subTest(document=page, name=name):
                self.assertRegex(self.source, rf"\b{name}")
        for page, heading in self.each(r"^#+ .+$"):              # of a file that a stage writes
            with self.subTest(document=page, heading=heading):
                self.assertIn(f'"{heading}"', self.source)

    def test_options_exist(self):
        """`--option` alone is an option of some stage; behind a stage (`build --clean`) it is one of that stage, and a value
        behind it is one that the option takes."""
        options = {stage: stage_options(stage) for stage in stage_parsers()}
        for page, option in self.each(r"^(--[a-z][a-z0-9-]*)"):
            with self.subTest(document=page, option=option):
                self.assertIn(option, set().union(*options.values()))
        found = 0
        for page, command in self.each(r"^(?:.*sxc\.py )?((?:%s) .*--.*)$" % "|".join(sorted(options, key=len, reverse=True))):
            found, stage = found + 1, command.split(" ", 1)[0]
            with self.subTest(document=page, command=command):
                self.assertLessEqual(set(re.findall(r"--[a-z][a-z0-9-]*", command)), options[stage])
                choices = {option: action.choices for action in stage_parsers()[stage]._actions for option in action.option_strings}
                choices["--require"] = doctor.COMPONENTS
                for option, value in re.findall(r"(--[a-z][a-z0-9-]*)[= ]([\w,]+)", command):
                    self.assertLessEqual(set(value.split(",")), set(choices[option] or value.split(",")))
        self.assertGreater(found, 3)

    def test_stages_and_slash_commands_exist(self):
        """A stage is named as "`x` 단계"; a command with or without the name of the plugin in front."""
        found = 0
        for path in PAGES:
            for name in sorted(set(re.findall(r"`([a-z][a-z-]*)`(?:\]\([^)]*\))? 단계", read(path)))):
                found += 1
                with self.subTest(document=path.name, stage=name):
                    self.assertIn(name, sxc.STAGES)
        self.assertGreater(found, 3)
        for page, name in self.each(r"^/(?:semantic-crosscheck:)?(xc-[a-z0-9-]+)"):
            with self.subTest(document=page, command=name):
                self.assertTrue((ROOT / "commands" / f"{name}.md").is_file())

    def test_files_exist_or_are_written(self):
        for page, name in self.each(r"[\w.-]+\.(?:json|log|md|sql|toml|txt|csv|js|py|yml)\b"):
            with self.subTest(document=page, file=name):
                self.assertTrue(name in self.files or name in self.source)

    def test_paths_of_the_repository_exist(self):
        """In commands and in the text; a path below .sxc is written by a run."""
        found = 0
        for path in PAGES:
            for name in sorted(set(re.findall(r"(?<![\w./>-])(?:examples|demo|docs|requirements|skills|tools|tests)/[\w./-]+", read(path)))):
                if "/.sxc" not in name:
                    found += 1
                    with self.subTest(document=path.name, path=name):
                        self.assertTrue((ROOT / name.rstrip(".")).exists())
        self.assertGreater(found, 30)

    def test_settings_with_a_value_are_accepted(self):
        tables, found = {"on_cycle": "hierarchies.h", "runtime_evidence": "source"}, 0
        for page, setting in self.each(r"^(?:(?:source|verify|cube)\.)?[a-z_]+ = (?:\"[a-z_]+\"|true|false|\d+)$"):
            name, value = setting.split(" = ")
            table, _, key = name.rpartition(".")
            table = table or tables.get(name)
            if table:
                found += 1
                with self.subTest(document=page, setting=setting):
                    load_text(with_value(table, key, value))
        self.assertGreater(found, 5)

    def test_tables_are_documented(self):
        known = read(CONFIG_MD) + read(ROOT / "docs" / "data-rules.md")
        for page, table in self.each(r"^\[\[?[a-z_.]+\]\]?$"):
            with self.subTest(document=page, table=table):
                self.assertIn(table, known)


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
        skill = read(SKILL_DIR / "SKILL.md").split("`report` reads the database and the files again", 1)[1].split("\n- ", 1)[0]
        results = read(ROOT / "docs" / "reference" / "results.md").split('<a id="changed-after-the-check"></a>', 1)[1].split("\n<a id", 1)[0]
        for document, passage, names in (("SKILL.md", skill, ["`source.data_fingerprint", '"disclose"', '"off"', "DSN"]),
                                         ("results.md", results, [])):
            for name in sorted(reasons) + names:
                with self.subTest(document=document, name=name):
                    self.assertIn(name, passage)
        for page in (TROUBLE, DATA_VERSIONS):
            with self.subTest(document=page.name):
                self.assertIn("(reference/results.md#changed-after-the-check)", read(page))


    def test_the_old_results_that_an_update_leaves_unnoticed(self):
        """install.md said that every result of an earlier version is stale, while report counts an old doctor as a pass."""
        old = {stage: {"status": "pass", "checks": [], "inputs": {"engine_sha256": "0"}} for stage in report.PIPELINE}
        noticed = [stage for stage in report.PIPELINE if stage in report.staleness(old, {"engine_sha256": "1"})]
        self.assertEqual(noticed, ["build", "reason", "cube", "verify"])
        self.assertIn("doctor", report.staleness(old, {"engine_sha256": "1"}, require_doctor=True))
        update = read(INSTALL).split("**바꾼 다음.**", 1)[1].split("\n<a id", 1)[0]
        self.assertIn(f"v0.67.0 이하에서 만든 {'·'.join(f'`{s}`' for s in noticed)}의 결과는 모두 오래된 결과입니다", update)
        self.assertIn("`doctor`는 새 버전에서 다시 실행합니다", update)
        fingerprint = " ".join(read(CONFIG_MD).split("### What the engine fingerprint covers", 1)[1].split("\n### ", 1)[0].split())
        self.assertIn("finds the results of `build`, `reason`, `cube` and `verify` of an earlier version stale", fingerprint)
        self.assertIn("so run `doctor` again after an update", fingerprint)

    def test_build_runs_again_after_a_change_of_any_entry(self):
        """report compares the digest of the whole file for every stage, so a changed measure makes the result of build stale as
        well. The page named only entities, hierarchies and shapes."""
        self.assertIn("config_sha256", report.INPUTS["build"])
        bullet = read(ROOT / "commands" / "xc-build.md").split("\n- Again after ", 1)[1].split("\n- ", 1)[0]
        self.assertTrue(" ".join(bullet.split()).startswith("every change to `crosscheck.toml`, whichever entry it concerns (also a "
                                                            "measure, a gold query or a comment"), bullet)


class WrongKeyTest(unittest.TestCase):
    def test_when_gold_queries_alone_name_the_key_of_a_node_table(self):
        """docs/design.md promised the key first for any two measures. Two that look it up by one column are left to a run with
        V3, because a mistake in that measure shows in both."""
        bullet = " ".join(read(ROOT / "docs" / "design.md").split("\n- The key of a node entity (", 1)[1].split("\n- ", 1)[0].split())
        for words in ("When only gold queries show it, as in a run without V3, there must be no column by which all that show it look "
                      "the key up", "a run with V3 decides"):
            self.assertIn(words, bullet)
        stock, orders = ("stock", "part_id"), ("orders", "part_id")
        for second, v3, named in ((orders, False, True), (stock, False, False), (stock, True, True)):
            with self.subTest(second=second, v3=v3):
                lost = {("on_hand", frozenset({stock})), ("another", frozenset({second}))}
                search = SimpleNamespace(lost={"part": (lost, {"q1", "q2"}, v3)})
                self.assertEqual(next_step._Search.wrong_key(search, "part"), named)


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
        entry = read(SKILL_DIR / "references" / "pitfalls.md").split("only the ISO style is read right", 1)[1].split("\n- ", 1)[0]
        for part in ("a min or max over such a column", "a gold query with such a column as its key"):
            with self.subTest(part=part):
                self.assertIn(part, " ".join(entry.split()))
        options = [db.parse_dsn(f"postgresql://check@localhost/demo?options={value}", "SXC_PG_DSN")["options"]
                   for value in re.findall(r"-c%20DateStyle[\w%]*", entry)]
        self.assertEqual(options, ["-c DateStyle=ISO,DMY"])


if __name__ == "__main__":
    unittest.main()
