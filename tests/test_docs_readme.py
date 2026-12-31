"""The README and the pages that took its sections over, against the facts they restate outside the quick-start
commands.

Why: a reader takes these places as facts about this checkout. A navigation link that lands on another section, a
count in the prose that differs from the block above it, an example of a failing run that the code no longer
prints, or a release archive command for another version all read as documentation of this checkout while
describing something else. Two of these had happened at v0.22.0: two navigation links landed on other sections, and
the count of NOT PROVEN lines in the prose differed from the block above it. The example of a failing run and the
release archive command did not exist then and are pinned from the start. The dated record under the archive
command is about one published release, so it must not change with the version. The tests compare the documents with
their own anchors and expected-output block, with the compatibility goldens of tests/fixtures/compat_v0_21_1 (which
tests/test_data_rules_compat.py holds against the current code), with semantic_crosscheck.VERSION and with the
release dates in CHANGELOG.md. Since v0.27.0 the reference sections (stages and options, reading results, check ids,
optional diagnostics) are documents of their own in docs/reference/; since v0.68.0 the other long sections are pages in
docs/. README.md keeps every old anchor and is short, with a command on its first screen; its pictures, commands, versions
and limits are held to the quick start, the example and the code. The tests hold those anchors, the links between the
documents, and the column of the requirements table that gives each minimum version's upstream end of support. No database
or network is needed.
"""

import json
import re
import unicodedata
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture
import test_docs_quickstart as quickstart
from test_docs_cli import stage_parsers

from semantic_crosscheck import (VERSION, closure_oracle, config, cube_client, cube_run, db, demo, doctor, provenance, report,
                                 runtime_provenance, stage_check_model, write_access)
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_FAIL, EXIT_PASS

ROOT = pgfixture.ROOT
README = ROOT / "README.md"
CHANGELOG = ROOT / "CHANGELOG.md"
GOLDEN = ROOT / "tests" / "fixtures" / "compat_v0_21_1"
REFERENCE = ROOT / "docs" / "reference"
RESULTS = REFERENCE / "results.md"
# The pages that took over sections of README.md in v0.68.0.
PAGES = [ROOT / "docs" / f"{name}.md" for name in ("install", "quick-start", "concepts", "data-versions", "limits",
                                                   "troubleshooting", "security-model", "evidence")]
INSTALL, EVIDENCE = PAGES[0], PAGES[-1]
ANCHOR = re.compile(r'<a id="([a-z0-9-]+)"></a>')
# The dated record of the archive comparison: the day of the check and the release whose asset was compared.
RECORD = re.compile(r"확인 기록\((\d{4}-\d{2}-\d{2}), v(\d+\.\d+\.\d+) 자산\)")
NOTE = "NOT PROVEN  "


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def anchors_of(path: Path) -> set[str]:
    """The targets a link can name in this document: explicit anchors and the ones GitHub gives its headings."""
    text = read(path)
    prose = re.sub(r"(?ms)^```.*?^```$", "", text)
    slugs = {re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
             for heading in re.findall(r"^#{1,6} (.+)$", prose, re.M)}
    return set(ANCHOR.findall(text)) | slugs


def section_behind(text: str, anchor: str) -> tuple[str, str]:
    """(heading line, text) of the section that an anchor opens; anchors may stand on several lines above one heading."""
    rest = text.split(f'<a id="{anchor}"></a>\n', 1)[1].split("\n")
    while ANCHOR.fullmatch(rest[0]):
        rest.pop(0)
    level = len(rest[0]) - len(rest[0].lstrip("#"))
    end = next((i for i, line in enumerate(rest[1:], 1) if re.match(r"#{1,%d} " % max(level, 1), line)), len(rest))
    return rest[0], "\n".join(rest[1:end])


class AnchorTest(unittest.TestCase):
    """Links from outside to a section that README.md had until v0.67.0 still lead to its text. The anchor stays in
    README.md, and the section below it links to the page that holds the text now. Anchors of moved sections stand
    together above one heading."""

    # The anchors of README.md at v0.67.0 -> where the text stands now; None: still a section of README.md.
    OLD = {
        "quick-start-with-the-demo": "docs/quick-start.md", "overview": "docs/concepts.md#overview",
        "why-cross-layer-verification": "docs/concepts.md#why-cross-layer-verification", "layers": "docs/concepts.md#layers",
        "verification": "docs/concepts.md#verification", "requirements": "docs/install.md#requirements",
        "install": "docs/install.md", "claude-code": "docs/install.md#claude-code", "codex": "docs/install.md#codex",
        "update": "docs/install.md#update", "antigravity": "docs/install.md#antigravity",
        "plugin-setup": "docs/install.md#plugin-setup", "environment-variables": "docs/install.md#environment-variables",
        "stages": "docs/reference/cli.md", "counterexamples-and-freshness": "docs/data-versions.md",
        "reading-results": "docs/reference/results.md", "evidence-kinds": "docs/reference/results.md#evidence-kinds",
        "reading-a-failure": "docs/reference/results.md#reading-a-failure", "check-catalogue": "docs/reference/check-ids.md",
        "security-model": "docs/security-model.md", "troubleshooting": "docs/troubleshooting.md",
        "standalone-checks": "docs/reference/cli.md", "limitations-and-not-proven": "docs/limits.md",
        "development": "docs/evidence.md", "uninstall": "docs/install.md#uninstall", "license": None, "recent-changes": None,
        "optional-diagnostic-contracts": "docs/reference/cli.md#optional-diagnostic-contracts",
        "offline-business-definition-preflight": "docs/reference/cli.md#offline-business-definition-preflight",
    }

    def test_every_old_anchor_of_the_readme_leads_to_its_text(self):
        text = read(README)
        for anchor, target in self.OLD.items():
            with self.subTest(anchor=anchor):
                self.assertEqual(text.count(f'<a id="{anchor}"></a>'), 1)
                heading, body = section_behind(text, anchor)
                self.assertRegex(heading, r"^#{2,3} \S")
                if target is None:
                    continue
                self.assertIn(f"]({target})", body)
                page, _, fragment = target.partition("#")
                self.assertTrue((ROOT / page).is_file())
                if fragment:
                    self.assertIn(fragment, ANCHOR.findall(read(ROOT / page)))

    def test_the_changelog_promises_these_anchors_only(self):
        """The anchors that GitHub made from the old headings are gone with the headings: `#설치`, `#결과-읽기` and others."""
        entry = " ".join(read(CHANGELOG).split("\n## [0.68.0]", 1)[1].split("\n## [", 1)[0].split())
        said = re.search(r"Old links to its marks, such as (.+?), still lead to the text; a link to a heading that moved opens", entry)
        self.assertLessEqual(set(re.findall(r"`#([a-z-]+)`", said.group(1))), set(self.OLD))
        self.assertNotIn("설치", anchors_of(README))

    def test_anchors_sit_above_their_headings(self):
        for path in (README, *PAGES):
            lines = read(path).split("\n")
            anchors = [m.group(1) for m in map(ANCHOR.fullmatch, lines) if m]
            with self.subTest(document=path.name):
                self.assertEqual(sorted(anchors), sorted(set(anchors)), "an anchor id is defined twice")
                self.assertEqual(anchors, ANCHOR.findall(read(path)), "an anchor stands on a line of its own")
            for i, line in enumerate(lines):
                if ANCHOR.fullmatch(line):
                    below = next(item for item in lines[i + 1:] if not ANCHOR.fullmatch(item))
                    with self.subTest(document=path.name, anchor=line):
                        self.assertRegex(below, r"^#{2,3} \S")

    def test_no_section_stands_twice_in_a_page(self):
        """Two branches that bring the same section merge without a conflict: cli.md once held a table of 41 rows twice."""
        pages = {*ROOT.glob("*.md"), *ROOT.glob("docs/**/*.md"), *ROOT.glob("commands/*.md"), *ROOT.glob("skills/**/*.md")}
        for path in sorted(pages - {ROOT / "CHANGELOG.md"}):
            prose = re.sub(r"(?ms)^```.*?^```$", "", read(path))
            found = ANCHOR.findall(prose) + re.findall(r"^## .+$", prose, re.M)
            with self.subTest(document=path.relative_to(ROOT).as_posix()):
                self.assertEqual(sorted(found), sorted(set(found)))

    def test_links_with_an_anchor_reach_it(self):
        """In README.md, in the pages that took its sections over and in docs/reference/, and in every document of this
        repository that links to an anchor of README.md."""
        documents = [README, *PAGES, *sorted(REFERENCE.glob("*.md"))]
        for path in documents:
            for target in sorted(set(re.findall(r"\]\(([^)\s:]*#[^)\s]+)\)", read(path)))):
                name, fragment = target.split("#", 1)
                with self.subTest(document=path.name, link=target):
                    self.assertIn(fragment, anchors_of((path.parent / name).resolve() if name else path))
        others = [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md"), *ROOT.glob("commands/*.md"), *ROOT.glob("skills/**/*.md")]
        for path in others:
            for target, fragment in re.findall(r"\]\(([^)\s]*)#([^)\s]+)\)", read(path)):
                local = (path.parent / target).resolve() == README if "://" not in target else (
                    re.fullmatch(r"https://github\.com/Technoetic/semantic-checker(?:/blob/[^/]+/README\.md)?", target))
                if local:
                    with self.subTest(document=path.name, readme_anchor=fragment):
                        self.assertIn(fragment, ANCHOR.findall(read(README)))

    def test_links_reach_their_heading_in_the_package_too(self):
        """The Antigravity package has the same pages below its own README.md, which has other headings."""
        package = ROOT / "antigravity"
        for path in [*ROOT.glob("*.md"), *ROOT.glob("docs/**/*.md"), *package.glob("**/*.md")]:
            prose = re.sub(r"(?ms)^```.*?^```$", "", read(path))
            for name, fragment in re.findall(r"\]\(([^)\s:#]*)#([^)\s]+)\)", prose):
                target = (path.parent / name).resolve() if name else path
                if target.suffix == ".md":
                    with self.subTest(document=path.relative_to(ROOT).as_posix(), link=f"{name}#{fragment}"):
                        self.assertIn(fragment, anchors_of(target))

    def test_the_table_of_topics_links_no_page_twice(self):
        links = re.findall(r"\]\(([\w-]+\.md)\)", section_behind(read(ROOT / "docs" / "concepts.md"), "more-documents")[1])
        self.assertGreater(len(links), 15)
        self.assertEqual(sorted(links), sorted(set(links)))


class FrontPageTest(unittest.TestCase):
    """Since v0.68.0 README.md is a front page: short, with the first command on the first screen. Whatever it repeats
    from a page, from the example, from the code or from the clean demo is the same there."""

    BYTES, FIRST_COMMAND = 25_000, 3_000          # at most this many bytes; the first code block within these characters
    PICTURES = ["hero", "stages", "layers", "evidence"]
    KINDS = {"avg": "평균", "count_distinct": "서로 다른 값의 개수", "sum": "합계", "count": "개수", "min": "최솟값", "max": "최댓값"}      # measures.agg -> its name in the text

    def picture(self, name: str) -> tuple[str, str]:
        """(the block between the markers, the alt text)"""
        block = read(README).split(f"<!-- md-viz:start:{name} -->\n", 1)[1].split(f"<!-- md-viz:end:{name} -->", 1)[0]
        return block, re.search(r'<img [^>]*alt="([^"]*)"', block).group(1)

    def test_it_is_short_and_begins_with_a_command(self):
        text = read(README)
        self.assertLessEqual(len(text.encode("utf-8")), self.BYTES)
        self.assertLess(text.index("```"), self.FIRST_COMMAND)
        install = section_behind(read(INSTALL), "claude-code")[1]
        self.assertEqual(quickstart.code_blocks(text)[0], quickstart.code_blocks(install)[0])

    def test_headings_are_plain_text_and_nothing_moves(self):
        text = read(README)
        for heading in re.findall(r"^#{1,6} (.+)$", re.sub(r"(?ms)^```.*?^```$", "", text), re.M):
            with self.subTest(heading=heading):
                self.assertEqual([c for c in heading if unicodedata.category(c)[0] in "SC"], [], "a symbol or an emoji")
        self.assertNotIn("```mermaid", text)
        self.assertNotIn(".gif", text)

    def test_the_four_pictures_have_a_light_and_a_dark_file(self):
        self.assertEqual(re.findall(r"<!-- md-viz:start:([\w-]+) -->", read(README)), self.PICTURES)
        for name in self.PICTURES:
            block, alt = self.picture(name)
            files = [re.search(r'media="\(prefers-color-scheme: dark\)" srcset="([^"]+)"', block).group(1),
                     re.search(r'<img src="([^"]+)"', block).group(1)]
            with self.subTest(picture=name):
                self.assertTrue(alt)
                self.assertEqual(files[0], files[1].replace(".svg", "-dark.svg"))
                self.assertTrue(all((ROOT / file).is_file() for file in files))

    # Links to pages that are written in English: the text cannot be the heading of the page.
    ENGLISH = {"English": "README.en.md", "예제": "examples/check-model/README.md", "check-model": "docs/check-model.md",
               "설정 레퍼런스": "skills/semantic-crosscheck/references/config.md",
               "자주 틀리는 곳": "skills/semantic-crosscheck/references/pitfalls.md",
               "선택 진단": "docs/reference/cli.md#optional-diagnostic-contracts",
               "업무 정의 사전 점검": "docs/reference/cli.md#offline-business-definition-preflight",
               "보안 정책": "SECURITY.md", "설계 문서": "docs/design.md"}

    def test_a_link_is_named_like_the_heading_it_leads_to(self):
        prose = re.sub(r"(?ms)^```.*?^```$", "", read(README))
        links = [link for link in re.findall(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)", prose) if "://" not in link[1]]
        self.assertGreater(len(links), 35)
        for label, target in links:
            name, _, anchor = target.partition("#")
            with self.subTest(link=label, target=target):
                if label == name or label in self.ENGLISH:
                    self.assertEqual(target, self.ENGLISH.get(label, name))
                    continue
                page = read(ROOT / (name or "README.md"))
                heading = section_behind(page, anchor)[0] if anchor else page.split("\n", 1)[0]
                self.assertIn(label, heading.replace("`", ""))

    def test_the_first_picture_counts_the_errors_that_the_demo_plants(self):
        planted, alt = demo.build(True)["expected"], self.picture("hero")[1]
        labels = {"없는 부품": "orphan_children", "순환": "cycle", "음수 재고": "negative_stock_rows", "원자재 하위 부품": "raw_with_child",
                  "변형": "location_variants"}
        shown = {label: int(n) for label in labels for n in re.findall(rf"{label} (\d+)건[은과]", alt)}
        self.assertGreaterEqual(len(shown), 3, "the picture has other words now: give its labels here")
        for label, number in shown.items():
            with self.subTest(label=label):
                self.assertEqual(number, planted[labels[label]])

    def drawn(self, name: str, data: str) -> dict:
        """The numbers a picture was drawn from; each of them stands in both files of the picture."""
        source = json.loads(read(ROOT / "docs" / "images" / data))
        items = [item for panel in source.get("panels", [source]) for item in panel["items"]]
        for file in re.findall(r'(?:srcset|src)="([^"]+)"', self.picture(name)[0]):
            drawing = read(ROOT / file)
            for item in items:
                with self.subTest(file=file, label=item["label"]):
                    self.assertIn(item["text"], drawing)
        return {item["label"]: item["value"] for item in items}

    def test_the_picture_of_the_stages_counts_like_the_expected_output(self):
        stages = {stage: (int(re.search(r"(\d+) pass", item["summary"]).group(1)), len(item["not_proven"]))
                  for stage, item in quickstart.expected_output().items()}
        _, alt = self.picture("stages")
        shown = {stage: (int(n), int(more or 0)) for stage, n, more in re.findall(r"(\w+): (\d+)건(?: \(미증명 (\d+)\))?", alt)}
        self.assertEqual(shown, stages)
        self.assertIn(f"검사 {sum(n for n, _ in stages.values())}건", alt)
        self.assertIn(f"총 {sum(n for _, n in stages.values())}줄", alt)
        self.assertEqual(self.drawn("stages", "demo-stage-checks.json"), {stage: n for stage, (n, _) in stages.items()})

    def test_the_picture_of_the_evidence_counts_like_the_expected_output(self):
        lines = quickstart.expected_output()["report"]["evidence"]
        by_kind = next(line for line in lines if "checks by kind" in line)
        kinds = {kind: int(n) for kind, n in re.findall(r"(\w+) (\d+)/\d+", by_kind)}
        mutants = next(line for line in lines if "  mutants (" in line)
        split = [int(re.search(rf"(\d+) {words}", mutants).group(1))
                 for words in ("killed with authored detection", "killed by generated checks only", "equivalent")]
        block, alt = self.picture("evidence")
        self.assertIn(f"{sum(kinds.values())}건: 생성 계층 {kinds['generated']}건, 직접 작성 {kinds['authored']}건", alt)
        rows = [(name, int(n)) for name, n in re.findall(r"^\| (.+?) \| (\d+)건 \|$", block, re.M)]
        self.assertEqual({re.search(r", (\w+) \(", name).group(1): n for name, n in rows if name.startswith("근거")}, kinds)
        self.assertEqual([n for name, n in rows if name.startswith("V4")], split)
        drawn = self.drawn("evidence", "clean-demo-evidence.json")
        self.assertEqual({label.split(" (")[0]: n for label, n in drawn.items() if label.split(" (")[0] in kinds}, kinds)
        self.assertEqual(sum(drawn.values()), sum(kinds.values()) + sum(split))
        self.assertIn(f"사람이 쓴 gold SQL과 비교한 것은 {kinds['authored']}건", read(README))

    def test_the_demo_runs_the_commands_of_the_quick_start(self):
        def commands(text):
            return [line for block in quickstart.code_blocks(text) for line in block if "--config demo/crosscheck.toml" in line]
        front = commands(read(README))
        self.assertEqual(front, commands(quickstart.quick_start())[:len(quickstart.ORDER)])
        self.assertEqual([quickstart.commands([line])[0] for line in front], quickstart.clean_run())
        self.assertEqual(len(front), 7)
        self.assertIn(f"일곱 명령의 종료 코드는 모두 {EXIT_PASS}입니다", read(README))

    def test_the_steps_of_the_quick_start_are_named_by_their_numbers(self):
        page = quickstart.quick_start()
        steps = re.findall(r"^## (\d)\. (.+)$", page, re.M)
        self.assertEqual([n for n, _ in steps], ["1", "2", "3", "4"])
        for (_, title), words in zip(steps, ("두 역할 준비", "Cube 어댑터 설치", f"정상 데이터(clean) {len(quickstart.ORDER)}단계 검증", "dirty")):
            with self.subTest(step=title):
                self.assertIn(words, title)
        self.assertEqual(re.findall(r"\[빠른 시작\]\(docs/quick-start\.md\)의 (\d)단계와 (\d)단계", read(README)), [("1", "2")] * 2)
        self.assertEqual(re.findall(r"(\d)단계의 `doctor`", page), ["3"])

    def test_the_failing_run_is_explained_like_it_is_printed(self):
        """tests/test_check_model_pg.py compares the shown run with a real one; the table below it has to fit the shown run."""
        text = read(README)
        shown = text.split("```text\n[sxc check-model] ", 1)[1].split("\n```", 1)[0]
        counts = {word: int(n) for n, word in re.findall(r"(\d+) (pass|fail|error|not_run)", shown.split("\n", 1)[0])}
        self.assertEqual(set(counts), {"pass", "fail", "error", "not_run"})
        self.assertIn(f"검사 {sum(counts.values())}개 가운데 {counts['fail']}개가 실패했습니다. 종료 코드는 {EXIT_FAIL}입니다.", text)
        names = re.findall(r"^\| `([^`]+)` \|", text.split(shown, 1)[1].split("\n\n", 2)[1], re.M)
        self.assertEqual(len(names), 3)
        for name in names:
            for part in name.split("…"):
                with self.subTest(row=name):
                    self.assertIn(part.strip(), shown)

    def test_the_mapping_is_the_one_of_the_example(self):
        example = ROOT / "examples" / "check-model"
        shipped = read(example / "cube-check.toml").rstrip("\n").split("\n")
        self.assertLessEqual(len(shipped), 40)
        self.assertIn(shipped, quickstart.code_blocks(read(README)))
        # The mistake that the text describes can be made in the model as it is; test_check_model_pg.py runs it.
        self.assertEqual(read(example / "model" / "parts.yml").count(re.search(r"필터 `([^`]+)`를", read(README)).group(1)), 1)

    def test_minimums_limits_and_kinds_are_those_of_the_code(self):
        text = read(README)
        needs = section_behind(text, "requirements")[1]
        for name, version in (("Python", ".".join(map(str, doctor.MIN_PYTHON))), ("PostgreSQL", str(db.MIN_SERVER_VERSION // 10000)),
                              ("Java", str(doctor.MIN_JAVA)), ("Node.js", str(cube_run.MIN_NODE))):
            with self.subTest(component=name):
                self.assertIn(f"- **{name} {version} 이상**", needs)
        self.assertEqual(stage_check_model.OLDEST_SERVER, db.MIN_SERVER_VERSION)
        self.assertIn(f"**PostgreSQL {stage_check_model.OLDEST_SERVER // 10000} 이상**: `check-model`을 포함한 데이터베이스 검사", needs)
        limits = section_behind(text, "limitations-and-not-proven")[1]
        closure = closure_oracle.Limits()
        self.assertIn(f"관계 {closure.max_raw_rows:,}줄, 항목 {closure.max_nodes:,}개, 펼친 쌍 {closure.max_pairs:,}개까지", limits)
        self.assertIn(f"질의마다 {cube_client.DEFAULT_LIMIT:,}행까지", limits)
        self.assertIn(f"원본 관계 {closure.max_raw_rows:,}줄, 노드 {closure.max_nodes:,}개, 폐포 {closure.max_pairs:,}쌍",
                      read(ROOT / "docs" / "limits.md"))
        self.assertIn(f"만드는 지표는 {', '.join(self.KINDS[agg] for agg in config.AGGS)}입니다", limits)

    def test_a_pass_of_v4_and_the_first_stage_after_a_change_are_told_like_on_their_pages(self):
        text = read(README)
        row = next(line for line in read(ROOT / "docs" / "concepts.md").split("\n") if line.startswith("| **V4"))
        self.assertIn("다시 실행한 검사 항목 하나라도 실패하는가?", row)
        self.assertIn("답이 달라지는 변이를 아무 검사도 알아채지 못하면 V4가 실패합니다", section_behind(text, "verification")[1])
        changed = next(line for line in read(RESULTS).split("\n") if line.startswith("| `data_changed` |"))
        stage = re.search(r"`(\w+)`부터 모든 단계를 다시 실행", changed).group(1)
        self.assertIn(f"이때는 `{stage}`부터 다시 실행합니다", section_behind(text, "limitations-and-not-proven")[1])


class FirstCommandTest(unittest.TestCase):
    """What both front pages say about the first command. Until v0.68.0 they said that doctor fails until everything is
    ready; without --require it passes while Java and Cube are missing, and lines below the PASS name them."""

    SAID = {README: ("`FAIL`이면 Python, 데이터베이스 연결, PostgreSQL 가운데 준비되지 않은 것이 있습니다",
                     "Java와 Cube는 없어도 `PASS`이고, `NOT PROVEN … is not ready` 줄", "`--require core,reason,cube`를 붙이면 이것도 `FAIL`"),
            ROOT / "README.en.md": ("`FAIL` means that Python, the connection or PostgreSQL is not ready",
                                    "can be missing beside a `PASS`: a line `NOT PROVEN … is not ready`",
                                    "With `--require core,reason,cube` they lead to `FAIL` too")}

    def doctor(self, connected: bool, require=None):
        def database(_cfg, res, _hints, _have_pg8000):
            res.add("connect", "pass" if connected else "fail", "")

        absent = (False, {}, "install it")
        probes = {f"probe_{name}": mock.Mock(return_value=absent) for name in ("module", "java", "node", "adapter", "native")}
        with mock.patch.multiple(doctor, _database=database, _have_pg8000=lambda: True, **probes):
            return doctor.run(None, SimpleNamespace(require=require), ROOT)

    def test_the_pages_say_what_makes_it_fail(self):
        self.assertEqual(self.doctor(connected=False).status, "fail")
        ready = self.doctor(connected=True)
        self.assertEqual(ready.status, "pass")
        for part in ("reason:java", "cube:adapter"):
            self.assertTrue(any(line.startswith(f"{part} is not ready: ") for line in ready.not_proven), part)
        self.assertEqual(self.doctor(connected=True, require=["core", "reason", "cube"]).status, "fail")
        for path, sentences in self.SAID.items():
            for sentence in sentences:
                with self.subTest(document=path.name, sentence=sentence):
                    self.assertIn(sentence, read(path))


class QuickStartProseTest(unittest.TestCase):
    def test_prose_counts_the_not_proven_lines_of_the_expected_output(self):
        expected = quickstart.expected_output()
        notes = [line for item in expected.values() for line in item["not_proven"]]
        unbound = (NOTE + provenance.UNBOUND_NOTE, NOTE + runtime_provenance.UNBOUND_NOTE)
        revision, runtime = notes.count(unbound[0]), notes.count(unbound[1])
        self.assertEqual(expected["doctor"]["not_proven"], [NOTE + write_access.UNCHECKED])
        other = {stage: sum(1 for line in item["not_proven"] if line not in unbound) for stage, item in expected.items()}
        prose = quickstart.quick_start()
        self.assertEqual(re.findall(r"`NOT PROVEN` (\d+)줄", prose), [str(len(notes))])
        self.assertIn(f"## 정상 데모의 기대 출력과 NOT PROVEN {len(notes)}줄\n", prose)
        self.assertEqual(re.findall(r"안내가 나옵니다\((\d+)줄\)", prose), [str(revision), str(runtime)])
        rest = re.search(r"나머지 (\d+)줄은 ([^.]*)입니다", prose)
        self.assertIsNotNone(rest)
        self.assertEqual(int(rest.group(1)), sum(other.values()))
        self.assertEqual({stage: int(n) for stage, n in re.findall(r"(\w+)의 (\d+)줄", rest.group(2))},
                         {stage: n for stage, n in other.items() if n}, "every stage with other lines, and its number")

    def test_the_start_with_own_data_names_the_stages_that_report_asks_for(self):
        """A configuration without [[shapes]] and [ontology], as the page proposes it, needs every named stage and no reason."""
        section = section_behind(quickstart.quick_start(), "own-data")[1]
        order = re.findall(r"`(\w+)`", re.search(r"\*\*차례로 실행합니다\.\*\* (.+?)입니다\.", section).group(1))
        path = ROOT / "demo" / "crosscheck.toml"
        tables = re.split(r"(?m)^(?=\[)", read(path))
        small = "".join(table for table in tables if not table.startswith(("[[shapes]]", "[ontology]", "[[ontology.")))
        join = re.search(r'`(closure_join = "\w+")`', section).group(1)
        self.assertEqual(small.count('closure_join = "ancestor"'), 1)
        cfg = config.loads(small.replace('closure_join = "ancestor"', join).encode("utf-8"), path)
        self.assertEqual(order, ["doctor", *report.required_stages(cfg), "report"])
        self.assertIn("reason", report.required_stages(config.load(path)))
        parts = next(a for a in stage_parsers()["verify"]._actions if "--only" in a.option_strings).default
        self.assertIn(f"`verify --only {','.join(parts[:-1])}`가 빠릅니다. 오래 걸리는 {parts[-1].upper()}를", section)

    def test_prose_gives_the_exit_codes_of_the_runs(self):
        prose, promised = quickstart.quick_start(), quickstart.promised_exit_codes()
        for fact in (f"모든 명령의 기대 종료 코드는 **{EXIT_PASS}**입니다", f"이 순서에서 `cube`는 {promised['cube']}으로 끝납니다",
                     f"dirty부터 시작하면 `cube`도 {EXIT_FAIL}로 끝납니다"):
            with self.subTest(fact=fact):
                self.assertIn(fact, prose)

    def test_prose_explains_the_lines_of_the_block_above_it(self):
        """The list of the EVIDENCE lines gives their numbers, and the table names only checks that stand in the block."""
        expected, prose = quickstart.expected_output(), quickstart.quick_start()
        lines = expected["report"]["evidence"]

        def numbers(pattern: str) -> list[str]:
            return list(next(found.groups() for found in map(re.compile(pattern).search, lines) if found))

        by_hand, generated = numbers(r"  mutants .*: (\d+) killed with authored detection, (\d+) killed by generated checks only")
        equal, = numbers(r"(\d+) equivalent")
        compared, total, more = map(int, numbers(r"facets: (\d+) of (\d+) compared .*?, (\d+) more detected by an authored mutant kill"))
        with_rows, = numbers(r"gold queries with authored expected rows: (\d+) of")
        rules, = numbers(r"rules without independent evidence: (\d+)")
        for fact in (f"`EVIDENCE` {len(lines)}줄",
                     f"사람이 쓴 항목이 검출 {by_hand}, 생성 계층끼리의 검사만 검출 {generated}, 이 데이터에서 동등 {equal}",
                     f"{total}개 중 {compared}개를 값이 있는 행으로 비교, {more}개는 사람이 쓴 항목의 변이 검출, "
                     f"{total - compared - more}개는 근거 없음",
                     f"데모는 {with_rows}개입니다", f"독립 근거가 없는 규칙 {rules}개의 이름"):
            with self.subTest(fact=fact):
                self.assertIn(fact, prose)
        block = "\n".join(line for item in expected.values() for line in item["not_proven"])
        table = prose.split("| 나머지 줄 | 뜻 |\n", 1)[1].split("\n\n", 1)[0]
        named = set(re.findall(r"`([a-z0-9]+[:.][\w:.+]+)`", " ".join(line.split("|")[1] for line in table.split("\n"))))
        self.assertGreater(len(named), 7)
        for name in sorted(named):
            with self.subTest(name=name):
                self.assertIn(name, block)


class FailureExampleTest(unittest.TestCase):
    def test_failing_run_is_the_compatibility_golden(self):
        """The two console blocks of the section are the goldens, without the `exit N` line capture.py puts first, and
        the counts the prose gives are the ones in the golden result."""
        section = read(RESULTS).split('<a id="reading-a-failure"></a>\n', 1)[1].split('\n<a id="', 1)[0]
        blocks = ["\n".join(block) + "\n" for block in quickstart.code_blocks(section)]
        goldens = []
        for name in ("build_fail", "report_fail"):
            first, rest = read(GOLDEN / name / "console.txt").split("\n", 1)
            self.assertEqual(first, "exit 1")
            goldens.append(rest)
            self.assertIn(f"](../../tests/fixtures/compat_v0_21_1/{name}/console.txt)", section)
        self.assertEqual(blocks, goldens)
        checks = json.loads(read(GOLDEN / "build_fail" / "result.json"))["checks"]
        statuses = [c["status"] for c in checks]
        self.assertEqual((statuses.count("fail"), statuses.count("pass"), len(checks)), (2, 6, 8))
        self.assertIn("검사 두 개가 실패", section)
        self.assertIn("통과한 검사 6개", section)
        counts = goldens[0].split("checks: ", 1)[1].split("  ->", 1)[0]
        self.assertIn(f"| 첫 줄의 `{counts}` |", section, "first line of the table")
        warning = next(c for c in checks if c["id"] == "shape:stock_nonnegative")
        self.assertEqual((warning["status"], warning["detail"]["severity"], warning["detail"]["violations"]),
                         ("pass", "warning", 1))
        self.assertIn("위반 1건을 보고하고 통과한 `shape:stock_nonnegative`", section)


class ReferenceSplitTest(unittest.TestCase):
    """v0.27.0 moved the reference sections of the README into docs/reference/. README.md names every one of these
    documents, and each of them has a title, and its anchors stand above headings."""

    def test_the_readme_links_the_reference_documents(self):
        docs = {path.name: path for path in sorted(REFERENCE.glob("*.md"))}
        self.assertEqual(sorted(docs), ["check-ids.md", "cli.md", "results.md"])
        links = re.findall(r"\]\(docs/reference/([a-z-]+\.md)(?:#[a-z0-9-]+)?\)", read(README))
        self.assertGreaterEqual(len(links), 6)
        self.assertEqual(set(links), set(docs))
        for name, path in docs.items():
            lines = read(path).split("\n")
            self.assertTrue(lines[0].startswith("# "), f"{name} has no title")
            for i, line in enumerate(lines):
                if ANCHOR.fullmatch(line):
                    with self.subTest(document=name, anchor_line=line):
                        self.assertRegex(lines[i + 1], r"^## \S")


class SupportWindowTest(unittest.TestCase):
    """v0.27.0 gives, for each minimum runtime, the date or month its upstream support ends and the page it was read
    from (checked 2026-12-27). The dates are the projects' published schedules, not something this checkout enforces,
    so the test holds the column, the dates and their sources, and nothing in it fails when one of the dates passes."""

    ROWS = {"Python + pg8000": ("2027-10", "https://peps.python.org/pep-0664/"),
            "PostgreSQL": ("2029-11-08", "https://www.postgresql.org/support/versioning/"),
            "Java": ("2032-01", "https://adoptium.net/support/"),
            "Node.js + npm": ("2027-04-30", "https://github.com/nodejs/Release")}

    def test_requirements_table_gives_each_minimum_its_upstream_end_of_support(self):
        section = read(INSTALL).split('<a id="requirements"></a>\n', 1)[1].split('\n<a id="', 1)[0]
        table = [line for line in section.split("\n") if line.startswith("|")]
        self.assertEqual(table[0], "| 구성 요소 | 필요한 단계 | 요구 버전 | 최소 버전의 상류 지원 종료 |")
        for line in table[1:]:
            with self.subTest(row=line[:40]):
                self.assertEqual(len(re.findall(r"(?<!\\)\|", line)), 5, "every row has four cells")
        for name, (day, source) in self.ROWS.items():
            with self.subTest(component=name):
                row = next(line for line in table[2:] if line.startswith(f"| {name}"))
                last = row.rsplit(" | ", 1)[1]
                self.assertIn(day, last)
                self.assertIn(f"]({source})", last)
        self.assertIn("2026-12-27에 확인", section)
        self.assertIn("Node.js 22(2027-04-30)", section)


class ReleaseArchiveTest(unittest.TestCase):
    def test_archive_command_names_this_version(self):
        commands = [
            line
            for block in quickstart.code_blocks(read(EVIDENCE))
            for line in block
            if "tools/build_release_zip.py" in line
        ]
        self.assertEqual(
            commands,
            [
                f"python tools/build_release_zip.py --ref v{VERSION} "
                f"-o semantic-checker-{VERSION}.zip"
            ],
        )

    def test_links_commands_and_folders_name_this_version(self):
        """Everything that a user copies: download links, tags of clone and marketplace, cache folders, the badge."""
        # A link to one section of a release note is about that release and keeps its version.
        places = re.compile(r"(?:/releases/(?:download|tag)/v|/tree/v|releases/v|--ref v|--branch v|Release-v|verify(?:-asset)? v|"
                            r"/semantic-crosscheck/|semantic-(?:checker|crosscheck)-)(\d+\.\d+\.\d+)(?!\d|\.md#)")
        found = {}
        for path in (README, *PAGES):
            text = read(path)
            recorded = {release for _day, release in RECORD.findall(text)}
            for version in places.findall(text):
                if version not in recorded:
                    found.setdefault(path.name, []).append(version)
        self.assertEqual(sorted(found), ["README.md", "evidence.md", "install.md"])
        self.assertEqual({version for versions in found.values() for version in versions}, {VERSION})
        self.assertGreaterEqual(len(found["evidence.md"]), 10)
        for asset in ("verification.json", "SHA256SUMS", f"semantic-checker-{VERSION}.zip"):
            with self.subTest(asset=asset):
                self.assertIn(f"/releases/download/v{VERSION}/{asset})", read(EVIDENCE))

    def test_the_update_section_asks_for_what_the_release_note_asks_for(self):
        section = read(INSTALL).split("\n## 새 버전으로 바꾸기\n", 1)[1].split("\n<a id=", 1)[0]
        after = section.split("**바꾼 다음.**", 1)[1]
        link, = re.findall(r"\]\((releases/v[\d.]+\.md)#([\w-]+)\)", after)
        note = read(ROOT / "docs" / link[0])
        heading, = (title for title in re.findall(r"^## (.+)$", note, re.M) if title.lower().replace(" ", "-") == link[1])
        steps = note.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
        for word in ("`cube-install`", "`build`", "`DROP`", "psql", "v0.66.0"):
            with self.subTest(word=word):
                self.assertIn(word, after)
                self.assertIn(word, steps)
        self.assertIn(f"`build`가 종료 코드 {EXIT_CONFIG}로 한 번 멈추고", after)
        self.assertIn(f"exit code {EXIT_CONFIG}", steps)
        for version in re.findall(r"(v[\d.]+\d) 이하에서 올리면", read(README)):
            self.assertIn(f"{version} 이하에서 올리면 첫 `build`가", after)

    def test_the_contributing_guide_names_the_pages_with_the_version(self):
        """Whoever changes the version finds them there: commands with the tag, links to it and the badge."""
        place = re.compile(rf"(?:Release-|(?:download|tag|tree|releases|ref|branch|verify|verify-asset)[ /])v{re.escape(VERSION)}\b")
        pages = {path.relative_to(ROOT).as_posix() for path in (*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md"))
                 if place.search(read(path))}
        rules = read(ROOT / "CONTRIBUTING.md").split("\n## Releases\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(set(re.findall(r"`((?:docs/)?[\w.-]+\.md)`", rules)) - {"CHANGELOG.md"}, pages - {"CHANGELOG.md"})

    def test_plugin_and_marketplace_names_are_those_of_the_manifests(self):
        claude, codex = (json.loads(read(ROOT / folder / "marketplace.json")) for folder in (".claude-plugin", ".agents/plugins"))
        found = 0
        for path in (README, INSTALL):
            text = read(path)
            for tool, plugin, market in re.findall(r"(codex |claude |/)plugin \w+ ([\w-]+)@([\w-]+)", text):
                data, found = codex if tool == "codex " else claude, found + 1
                with self.subTest(document=path.name, tool=tool, plugin=plugin):
                    self.assertEqual((market, plugin), (data["name"], data["plugins"][0]["name"]))
            for tool, market in re.findall(r"(codex |claude |/)plugin marketplace (?:remove|update) ([\w-]+)", text):
                with self.subTest(document=path.name, tool=tool, marketplace=market):
                    self.assertEqual(market, (codex if tool == "codex " else claude)["name"])
        self.assertGreater(found, 6)

    def test_the_archive_is_built_as_the_page_says(self):
        tool, text = read(ROOT / "tools" / "build_release_zip.py"), read(EVIDENCE)
        system = re.search(r"info\.create_system = (\d+)", tool).group(1)
        level, = set(re.findall(r"compresslevel=(\d)", tool))
        self.assertIn(f"Unix 메타데이터(`create_system = {system}`), 압축 수준(deflate `-{level}`)", text)
        sections = re.findall(r"(?ms)^## \[(\d+\.\d+\.\d+)\](.*?)(?=^## \[|\Z)", read(CHANGELOG))
        first = next(version for version, body in sections if "Add `tools/build_release_zip.py`" in body)
        self.assertIn(f"이 도구는 v{first}부터 씁니다", text)

    def test_archive_record_names_a_release_and_is_not_dated_before_it(self):
        """The record under the command says on which day the command's result was compared with a published asset,
        and of which release. It is history: a version bump changes the command, not the record. A record rewritten
        for a version without a dated changelog entry, or for a release dated after the day of the check, fails."""
        records = RECORD.findall(read(EVIDENCE))
        self.assertTrue(records, "no dated record of the archive comparison")
        changelog = read(CHANGELOG)
        for checked, release in records:
            with self.subTest(record=f"{checked} v{release}"):
                released = re.search(rf"^## \[{re.escape(release)}\] - (\d{{4}}-\d{{2}}-\d{{2}})$", changelog, re.M)
                self.assertIsNotNone(released, "the record names a version without a dated changelog entry")
                self.assertGreaterEqual(date.fromisoformat(checked), date.fromisoformat(released.group(1)),
                                        "the record is dated before the release it names")


if __name__ == "__main__":
    unittest.main()
