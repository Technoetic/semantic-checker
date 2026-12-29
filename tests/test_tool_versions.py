"""Jena and the W3C suite have one version, one commit and one checksum each: tool_versions.py.

The workflow must take them from there, and a document may name another version only with the date of its run.
"""

import hashlib
import http.client
import io
import os
import re
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock
import urllib.error
import urllib.request
import zipfile

import pgfixture
from semantic_crosscheck import coverage_matrix, shacl_corpus, tool_versions

ROOT = pgfixture.ROOT
WORKFLOW = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
DOCUMENTS = ("THIRD_PARTY.md", "docs/design.md", "docs/references.md", "docs/shacl-corpus.md", "docs/shacl-engines.md",
             "skills/semantic-crosscheck/SKILL.md", "skills/semantic-crosscheck/references/codex.md")
JENA = re.compile(r"(?:Jena(?: SHACL)?(?: version)? |apache-jena-)(\d+\.\d+\.\d+)")
MEASURED = re.compile(r"\b20\d\d-\d\d-\d\d\b|[Mm]easured in v\d")
SUITE_COMMIT = re.compile(r"data-shapes.{0,160}?\b([0-9a-f]{40})\b", re.S)
MAY_NAME_NONE = ("docs/references.md", "skills/semantic-crosscheck/SKILL.md")


def stale(text):
    """Other Jena versions in paragraphs without a date, and other commits of the W3C repository."""
    paragraphs = [" ".join(part.split()) for part in re.split(r"\n\s*\n", text)]
    return ([version for part in paragraphs if not MEASURED.search(part)
             for version in JENA.findall(part) if version != tool_versions.JENA_VERSION]
            + [commit for commit in SUITE_COMMIT.findall(text) if commit != tool_versions.W3C_COMMIT])


def step(name):
    """The inline Python of one workflow step."""
    block = WORKFLOW.split(f"      - name: {name}\n", 1)[1].split("\n      - ", 1)[0]
    return textwrap.dedent(re.search(r"python - <<'EOF'\n(.*?)\n +EOF$", block, re.S | re.M)[1])


class DocumentTest(unittest.TestCase):
    def test_documents_name_the_pinned_versions(self):
        texts = {name: (ROOT / name).read_text(encoding="utf-8") for name in DOCUMENTS}
        for name, text in texts.items():
            with self.subTest(name):
                self.assertEqual(stale(text), [])
                self.assertNotIn("dlcdn.apache.org", text)      # keeps the newest version only; old links die
        for name in DOCUMENTS:
            if name not in MAY_NAME_NONE:
                self.assertIn(tool_versions.JENA_VERSION, JENA.findall(" ".join(texts[name].split())), name)
        for name in ("THIRD_PARTY.md", "docs/references.md", "docs/shacl-corpus.md"):
            self.assertIn(tool_versions.W3C_COMMIT, SUITE_COMMIT.findall(texts[name]), name)
        for checksum in (tool_versions.JENA_ARCHIVE_SHA512, tool_versions.W3C_ARCHIVE_SHA256, shacl_corpus.W3C_SUITE_SHA256):
            self.assertIn(checksum, texts["docs/shacl-corpus.md"])

    def test_an_old_version_is_found_and_a_dated_run_may_name_one(self):
        old = "1dfcd9f30cab70ac02b049611eeba451fa1308e7"
        self.assertEqual(stale(f"The tested Apache Jena\n6.2.0 needs Java 21.\n\npinned at w3c/data-shapes\n`{old}` (2026-10-09)"),
                         ["6.2.0", old])
        self.assertEqual(stale("On 2026-10-24, with Apache Jena 6.2.0, all passed.\n\nAs measured in v0.53.0, Jena 6.2.0 passed."), [])

    def test_the_coverage_report_names_the_versions_of_the_workflow(self):
        self.assertIn(f"java-version: '{tool_versions.CI_JAVA}'", WORKFLOW)
        target = coverage_matrix.PLATFORM_MATRIX["linux-x64-glibc"]["notes"]
        self.assertIn(f"Java {tool_versions.CI_JAVA}, Jena {tool_versions.JENA_VERSION}, ", target)
        report = coverage_matrix.build_coverage_report(Path("missing"), system="linux", machine="x86_64", libc="glibc")
        self.assertEqual(report["runtime_boundaries"]["java_ci_tested"], f"OpenJDK {tool_versions.CI_JAVA}")
        self.assertEqual(shacl_corpus.W3C_SUITE_COMMIT, tool_versions.W3C_COMMIT)


class WorkflowStepTest(unittest.TestCase):
    """The download steps run only in CI, so their Python runs here with small archives of our own."""

    def run_step(self, name, archive, failing=(), **pins):
        asked, failing = [], list(failing)

        def urlopen(url, timeout):
            asked.append(url)
            if failing:
                raise failing.pop(0)
            return io.BytesIO(archive)

        with tempfile.TemporaryDirectory() as tmp:
            environment = Path(tmp) / "environment"
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_ENV": str(environment)}), \
                    mock.patch.multiple(tool_versions, **pins), mock.patch("builtins.print"), \
                    mock.patch.object(urllib.request, "urlopen", urlopen):
                exec(compile(step(name), name, "exec"), {"__name__": "step"})
            files = sorted(path.relative_to(tmp).as_posix() for path in Path(tmp).rglob("*") if path.is_file())
            return asked, files, environment.read_text(encoding="utf-8").replace(tmp, "").replace("\\", "/")

    def test_versions_and_checksums_stand_in_one_module_only(self):
        self.assertIsNone(JENA.search(WORKFLOW))
        for value in (tool_versions.W3C_COMMIT, tool_versions.W3C_ARCHIVE_SHA256, tool_versions.JENA_ARCHIVE_SHA512[:64]):
            self.assertNotIn(value, WORKFLOW)

    def test_jena_is_extracted_only_with_the_pinned_checksum(self):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("apache-jena-9.8.7/lib/jena-shacl-9.8.7.jar", b"jar")
        name = "Install the verified Apache Jena distribution"
        with self.assertRaisesRegex(SystemExit, "Jena archive checksum mismatch"):
            self.run_step(name, packed.getvalue(), JENA_VERSION="9.8.7")
        good = dict(JENA_VERSION="9.8.7", JENA_ARCHIVE_SHA512=hashlib.sha512(packed.getvalue()).hexdigest())
        central = "https://repo1.maven.org/maven2/org/apache/jena/apache-jena/9.8.7/apache-jena-9.8.7.zip"
        apache = "https://archive.apache.org/dist/jena/binaries/apache-jena-9.8.7.zip"
        rest = (["environment", "sxc-jena/apache-jena-9.8.7/lib/jena-shacl-9.8.7.jar"],
                "SXC_JENA_HOME=/sxc-jena/apache-jena-9.8.7\n")
        self.assertEqual(self.run_step(name, packed.getvalue(), **good), ([central], *rest))
        # One server that does not answer stops neither the tests nor a release. The checksum decides for both.
        for error in (urllib.error.URLError("unreachable"), TimeoutError(), http.client.IncompleteRead(b"")):
            with self.subTest(type(error).__name__):
                self.assertEqual(self.run_step(name, packed.getvalue(), [error], **good), ([central, apache], *rest))
        with self.assertRaisesRegex(SystemExit, "no server gave the Jena archive"):
            self.run_step(name, packed.getvalue(), [TimeoutError(), TimeoutError()], **good)

    def test_the_w3c_suite_is_extracted_only_with_the_pinned_checksum(self):
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as archive:
            for path in ("LICENSE.md", "data-shapes-test-suite/tests/core/a.ttl", "shacl12-test-suite/tests/b.ttl", "other/c.ttl"):
                info = tarfile.TarInfo("w3c-data-shapes-1234567/" + path)
                info.size = 1
                archive.addfile(info, io.BytesIO(b"x"))
        name = "Fetch the pinned W3C SHACL test suite"
        with self.assertRaisesRegex(SystemExit, "W3C suite archive checksum mismatch"):
            self.run_step(name, packed.getvalue(), W3C_COMMIT="a" * 40)
        good = dict(W3C_COMMIT="a" * 40, W3C_ARCHIVE_SHA256=hashlib.sha256(packed.getvalue()).hexdigest())
        self.assertEqual(self.run_step(name, packed.getvalue(), **good), (
            ["https://codeload.github.com/w3c/data-shapes/legacy.tar.gz/" + "a" * 40],
            ["environment", "sxc-w3c-data-shapes/LICENSE.md", "sxc-w3c-data-shapes/data-shapes-test-suite/tests/core/a.ttl",
             "sxc-w3c-data-shapes/shacl12-test-suite/tests/b.ttl"],
            "SXC_W3C_SHACL_SUITE=/sxc-w3c-data-shapes\n"))


if __name__ == "__main__":
    unittest.main()
