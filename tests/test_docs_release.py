"""Release documents: changelog, release notes, install and uninstall commands, security contact.

Why: these are the lines people copy on the day of a release. A changelog entry left "Unreleased", release notes
without the checksum and evidence sections, or an install command whose plugin or marketplace name differs from
the manifests make the first contact with the project fail. The names and the version come from the manifests and
semantic_crosscheck.VERSION, so a version bump that forgets a document fails here.
"""

import json
import re
import unittest
from datetime import date
from pathlib import Path

import pgfixture

from semantic_crosscheck import VERSION, evidence

ROOT = pgfixture.ROOT
README = ROOT / "README.md"
INSTALL = ROOT / "docs" / "install.md"
CHANGELOG = ROOT / "CHANGELOG.md"
NOTES = ROOT / "docs" / "releases" / f"v{VERSION}.md"
NAME = "semantic-crosscheck"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def manifest(rel: str) -> dict:
    return json.loads(read(ROOT / rel))


def release_date() -> date:
    m = re.search(rf"^## \[{re.escape(VERSION)}\] - (\d{{4}}-\d{{2}}-\d{{2}})$", read(CHANGELOG), re.M)
    if not m:
        raise AssertionError(f"CHANGELOG.md has no dated entry for {VERSION}")
    return date.fromisoformat(m.group(1))


class ChangelogTest(unittest.TestCase):
    def test_entry_is_dated_and_linked(self):
        text = read(CHANGELOG)
        released = release_date()
        self.assertNotRegex(text, rf"## \[{re.escape(VERSION)}\] - Unreleased")
        self.assertIn(f"[{VERSION}]: https://github.com/Technoetic/semantic-checker/releases/tag/v{VERSION}", text)
        self.assertIn(f"docs/releases/v{VERSION}.md", text)
        self.assertIn(released.isoformat(), read(NOTES))

    def test_the_functions_that_were_removed_are_listed(self):
        """docs/references.md names each public one with its module, and none of them exists any more."""
        entry = read(CHANGELOG).split("\n## [0.68.0]", 1)[1].split("\n## [", 1)[0]
        note = read(ROOT / "docs" / "releases" / "v0.68.0.md")
        section = read(ROOT / "docs" / "references.md").split('<a id="removed-in-v0-68-0"></a>\n', 1)[1].split("\n## ", 1)[0]
        listed = [(module, name) for module, names in re.findall(r"(?m)^- `(\w+)`: (.+)$", section)
                  for name in re.findall(r"`(\w+)`", names)]
        self.assertEqual(len(set(listed)), len(listed))
        for text, words in ((entry, "**Removed.** {} public functions and classes"), (note, "package: {} functions and classes"),
                            (section, "공개 함수와 클래스 {}개")):
            self.assertIn(words.format(len(listed)), text)
        for page in (entry, note):
            self.assertIn("references.md#removed-in-v0-68-0)", page)
        for module, name in listed:
            with self.subTest(module=module, name=name):
                source = read(ROOT / "skills" / NAME / "scripts" / "semantic_crosscheck" / f"{module}.py")
                self.assertNotRegex(source, rf"(?m)^(?:def|class) {name}\b")

    def test_the_numbers_of_the_entry_are_counted(self):
        """Sizes in units of 1,000 bytes. An entry of a later version without these sentences passes."""
        entry = " ".join(read(CHANGELOG).split(f"\n## [{VERSION}]", 1)[1].split("\n## [", 1)[0].split())
        note = " ".join(read(NOTES).split())
        skill, readme = (round(len(path.read_bytes()) / 1000) for path in (ROOT / "skills" / NAME / "SKILL.md", README))
        for said in re.findall(r"the skill has (\d+) kB", entry) + re.findall(r"the skill from \d+ kB to (\d+) kB", note):
            self.assertEqual(int(said), skill)
        for said in re.findall(r"README went from \d+ kB to (\d+) kB", note):
            self.assertEqual(int(said), readme)
        words = {word: n for n, word in enumerate("ten eleven twelve thirteen fourteen fifteen sixteen".split(), 10)}
        for said in re.findall(r"V4 has (\w+) new operators", entry):
            self.assertEqual(words[said], len(evidence.KIND_OPERATORS))

    def test_entry_names_the_tools_and_documents_shipped(self):
        text = read(CHANGELOG)
        for item in ("tools/leak_scan.py", ".githooks", "docs/design.md", "docs/setup-roles.sql", "security policy", "CI"):
            with self.subTest(item=item):
                self.assertIn(item, text)


class ReleaseNotesTest(unittest.TestCase):
    def test_sections_checksums_and_evidence_placeholders(self):
        text = read(NOTES)
        for heading in ("## What it is", "## Highlights", "## Install", "## Verification evidence", "## Checksums",
                        "## Known limitations"):
            with self.subTest(heading=heading):
                self.assertIn(heading, text)
        self.assertIn("SHA256SUMS", text)
        evidence = text.split("## Verification evidence", 1)[1].split("\n## ", 1)[0]
        rows = [line for line in evidence.split("\n") if line.startswith("| ") and "---" not in line][1:]
        self.assertGreaterEqual(len(rows), 5)
        for label in ("Unit tests", "Integration tests", "CI run", "Leak scan", "Independent verification"):
            with self.subTest(evidence=label):
                self.assertTrue(any(label in row for row in rows))
        self.assertIn(f"--ref v{VERSION}", text)

    def test_the_lock_that_a_new_default_makes_old_is_named_before_the_update(self):
        """A lock of v0.67.0 holds `true` for this setting, and the same configuration gives another value now
        (tests/test_pair_witness.py: false for the default, which `true` is since v0.68.0)."""
        rows = read(ROOT / "docs" / "releases" / "v0.68.0.md").split("Some runs end differently", 1)[1].split("\n\nIf you", 1)[0]
        row, = [line for line in rows.split("\n") if "existence_witness = true" in line]
        self.assertRegex(row, r"^\| `contracts --check` and `report --spec-lock` .*\| passes \| fails as drift .*write the lock again \|$")
        self.assertIn("already said `existence_witness = true`: write such a lock again", read(CHANGELOG))

    def test_readme_links_the_release_notes(self):
        self.assertIn(f"](docs/releases/v{VERSION}.md)", read(README))


class InstallCommandTest(unittest.TestCase):
    def test_install_and_uninstall_use_the_manifest_names(self):
        claude = manifest(".claude-plugin/marketplace.json")["name"]
        codex = manifest(".agents/plugins/marketplace.json")["name"]
        plugin = manifest(".claude-plugin/plugin.json")["name"]
        self.assertEqual(plugin, manifest(".codex-plugin/plugin.json")["name"])
        text = read(INSTALL)
        for line in ("/plugin marketplace add Technoetic/semantic-checker", f"/plugin install {plugin}@{claude}",
                     f"/plugin uninstall {plugin}@{claude}", f"/plugin marketplace remove {claude}",
                     f"codex plugin marketplace add Technoetic/semantic-checker --ref v{VERSION}", f"codex plugin add {plugin}@{codex}",
                     f"codex plugin remove {plugin}@{codex}", f"codex plugin marketplace remove {codex}"):
            with self.subTest(command=line):
                self.assertIn(line, text)

    def test_python_requirements_are_installed_by_absolute_path_from_the_plugin(self):
        text = read(INSTALL)
        self.assertIn('python -m pip install -r "<plugin root>/requirements/reason.txt"', text)
        self.assertIn("\n## 제거\n", text)
        self.assertTrue(read(ROOT / "docs" / "troubleshooting.md").startswith("# 문제 해결\n"))

    def test_the_requirements_name_every_minimum(self):
        section = read(INSTALL).split('<a id="requirements"></a>', 1)[1].split('\n<a id="', 1)[0]
        for fact in ("Python 3.11", "PostgreSQL 17", "Java 11", "Node.js 22", "glibc 2.34"):
            with self.subTest(fact=fact):
                self.assertIn(fact, section)

    def test_security_contact_and_maintainer_checklist(self):
        text = read(ROOT / "SECURITY.md")
        self.assertIn("https://github.com/Technoetic/semantic-checker/security/advisories/new", text)
        self.assertIn("private vulnerability reporting", text)
        self.assertIn("git config core.hooksPath .githooks", text)
        self.assertIn("## TLS", text)


if __name__ == "__main__":
    unittest.main()
