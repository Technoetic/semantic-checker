"""README.en.md, the English front page, against README.md, the installation page, the quick start and the code.

Why: README.md is in Korean. A page that exists twice drifts apart: a version, a limit or a command is changed in one of the
two and stays old in the other, and nobody who reads only one of them can see it. These tests hold the commands, the
versions, the limits, the kinds of measures, the example and the pictures of the English page to the same sources as those of
the Korean one. No database or network is needed.
"""

import json
import re
import unittest

import test_docs_quickstart as quickstart
import test_docs_readme as front          # not its test class by name: unittest would run it here once more
from test_docs_readme import EVIDENCE, INSTALL, README, ROOT, anchors_of, read

from semantic_crosscheck import VERSION, closure_oracle, config, cube_client, cube_run, db, demo, doctor, stage_check_model
from semantic_crosscheck.result import EXIT_FAIL, EXIT_PASS

PAGE = ROOT / "README.en.md"
IMAGES = ROOT / "docs" / "images"
HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
KINDS = {"avg": "averages", "count_distinct": "distinct counts", "sum": "sums", "count": "counts", "min": "smallest", "max": "largest values"}


class EnglishPageTest(unittest.TestCase):
    def picture(self, name: str) -> tuple[str, str]:
        block = read(PAGE).split(f"<!-- md-viz:start:{name} -->\n", 1)[1].split(f"<!-- md-viz:end:{name} -->", 1)[0]
        return block, re.search(r'<img [^>]*alt="([^"]*)"', block).group(1)

    def test_the_two_pages_link_to_each_other(self):
        self.assertIn("한국어 | [English](README.en.md)", read(README).split("\n## ", 1)[0])
        self.assertIn("[한국어](README.md) | English", read(PAGE).split("\n## ", 1)[0])

    def test_it_is_written_in_english_and_nothing_is_left_open(self):
        text = read(PAGE)
        self.assertEqual(HANGUL.findall(text.replace("[한국어](README.md)", "")), [])
        self.assertNotIn("<<", text)
        self.assertLessEqual(len(text.encode("utf-8")), front.FrontPageTest.BYTES)
        self.assertLess(text.index("```"), front.FrontPageTest.FIRST_COMMAND)

    def test_every_block_of_the_korean_page_stands_here_in_the_same_order(self):
        """The blocks that only this page has, for readers who cannot use the Korean pages, are those of these pages."""
        korean, english = quickstart.code_blocks(read(README)), quickstart.code_blocks(read(PAGE))
        self.assertGreaterEqual(len(korean), 5)
        self.assertEqual([block for block in english if block in korean], korean)
        elsewhere = {line.strip() for path in (INSTALL, ROOT / "docs" / "quick-start.md") for block in quickstart.code_blocks(read(path))
                     for line in block}
        for block in english:
            if block in korean:
                continue
            for line in filter(None, map(str.strip, block)):
                with self.subTest(line=line):
                    self.assertIn(line, elsewhere)

    def test_links_reach_their_page_and_section(self):
        links = [target for target in re.findall(r"(?<!!)\]\(([^)\s]+)\)", read(PAGE)) if "://" not in target]
        self.assertGreater(len(links), 30)
        for target in links:
            name, _, anchor = target.partition("#")
            with self.subTest(target=target):
                path = (ROOT / name) if name else PAGE
                self.assertTrue(path.exists())
                if anchor:
                    self.assertIn(anchor, anchors_of(path))

    def test_a_link_to_a_korean_page_says_so(self):
        """A reader who does not read Korean must not have to open a page to find that out."""
        named = 0
        for line in read(PAGE).split("\n"):
            for name in re.findall(r"\]\(((?:docs|commands|skills|examples)/[^)#\s]+\.md)", line):
                prose = re.sub(r"(?ms)^```.*?^```$", "", read(ROOT / name))
                if len(HANGUL.findall(prose)) > len(prose) / 10:
                    named += 1
                    with self.subTest(page=name):
                        self.assertIn("in Korean", line)
        self.assertGreater(named, 5)

    def test_versions_and_limits_are_those_of_the_code(self):
        text = read(PAGE)
        needs = text.split('<a id="requirements"></a>\n', 1)[1].split("\n### ", 1)[0]
        for name, version in (("Python", ".".join(map(str, doctor.MIN_PYTHON))), ("PostgreSQL", str(db.MIN_SERVER_VERSION // 10000)),
                              ("Java", str(doctor.MIN_JAVA)), ("Node.js", str(cube_run.MIN_NODE))):
            with self.subTest(component=name):
                self.assertIn(f"- **{name} {version} or later**", needs)
        self.assertEqual(stage_check_model.OLDEST_SERVER, db.MIN_SERVER_VERSION)
        self.assertIn(f"**PostgreSQL {stage_check_model.OLDEST_SERVER // 10000} or later**: all database checks, including `check-model`",
                      needs)
        closure = closure_oracle.Limits()
        self.assertIn(f"up to {closure.max_raw_rows:,} relations, {closure.max_nodes:,} items and {closure.max_pairs:,} pairs", text)
        self.assertIn(f"at most {cube_client.DEFAULT_LIMIT:,} rows per query", text)
        kinds = re.search(r"`crosscheck\.toml` makes ([^.]*)\.", text).group(1)
        self.assertEqual(sorted(agg for agg in config.AGGS if agg not in KINDS), [], "a new kind: name it here and on the page")
        for name in KINDS.values():
            with self.subTest(kind=name):
                self.assertIn(name, kinds)
        self.assertEqual(set(re.findall(r"\d+\.\d+\.\d+", text)) - {"127.0.0"}, {VERSION})

    def test_the_failing_run_and_the_demo_are_told_with_the_right_numbers(self):
        text = read(PAGE)
        shown = text.split("```text\n[sxc check-model] ", 1)[1].split("\n", 1)[0]
        counts = {word: int(n) for n, word in re.findall(r"(\d+) (pass|fail|error|not_run)", shown)}
        self.assertIn(f"{counts['fail']} of {sum(counts.values())} checks failed. The exit code is {EXIT_FAIL}.", text)
        self.assertIn(f"All seven end with exit code {EXIT_PASS}.", text)
        self.assertEqual(len(quickstart.ORDER), 7)
        self.assertEqual(read(EVIDENCE).count(f"v{VERSION}") > 0, True)

    def test_the_pictures_count_like_the_expected_output(self):
        self.assertEqual(re.findall(r"<!-- md-viz:start:([\w-]+) -->", read(PAGE)), front.FrontPageTest.PICTURES)
        for name in front.FrontPageTest.PICTURES:
            block, alt = self.picture(name)
            files = re.findall(r'(?:srcset|src)="([^"]+)"', block)
            with self.subTest(picture=name):
                self.assertEqual(files[0], files[1].replace(".svg", "-dark.svg"))
                self.assertTrue(alt and all(file.startswith("docs/images/en/") and (ROOT / file).is_file() for file in files))
                self.assertEqual(HANGUL.findall(alt + "".join(read(ROOT / file) for file in files)), [])
        for name in ("demo-stage-checks", "clean-demo-evidence"):
            korean, english = (json.loads(read(folder / f"{name}.json")) for folder in (IMAGES, IMAGES / "en"))
            values = [[item["value"] for panel in source.get("panels", [source]) for item in panel["items"]] for source in (korean, english)]
            with self.subTest(picture=name):
                self.assertEqual(*values)       # tests/test_docs_readme.py holds the Korean numbers to the expected output
                for file in (f"{name}.svg", f"{name}-dark.svg"):
                    drawing = read(IMAGES / "en" / file)
                    for panel in english.get("panels", [english]):
                        for item in panel["items"]:
                            self.assertIn(f">{item['text']}<", drawing)
        stages = {stage: (int(re.search(r"(\d+) pass", item["summary"]).group(1)), len(item["not_proven"]))
                  for stage, item in quickstart.expected_output().items()}
        alt = self.picture("stages")[1]
        self.assertIn(f"{stages['verify'][0]} of {sum(n for n, _ in stages.values())} checks", alt)
        self.assertIn(f"{sum(n for _, n in stages.values())} in all", alt)
        authored = next(item["value"] for item in json.loads(read(IMAGES / "en" / "clean-demo-evidence.json"))["panels"][0]["items"]
                        if item["label"].startswith("authored"))
        self.assertIn(f"{authored} of them were compared with gold SQL", read(PAGE))

    def test_the_first_picture_counts_the_errors_that_the_demo_plants(self):
        planted, alt = demo.build(True)["expected"], self.picture("hero")[1]
        for words, key in (("missing parts", "orphan_children"), ("cycle", "cycle"), ("negative stock rows", "negative_stock_rows"),
                           ("raw material with a child", "raw_with_child"), ("spellings of a location", "location_variants")):
            with self.subTest(planted=key):
                self.assertIn(f"{planted[key]} {words}", alt)


if __name__ == "__main__":
    unittest.main()
