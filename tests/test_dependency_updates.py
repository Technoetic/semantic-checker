""".github/dependabot.yml: one pull request has to change a lock file and its generated copy under antigravity/ together.

Dependabot itself runs on GitHub only. These tests read the file and check what a correct pull request needs: every
folder with a lock or requirement file stands in one entry with its copy, and its commits pass the leak scan.
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "skills" / "semantic-crosscheck" / "scripts"))
import leak_scan  # noqa: E402
from semantic_crosscheck import purrdf_shacl, sql_structure  # noqa: E402

CONFIG = ROOT / ".github" / "dependabot.yml"
COPY = "/antigravity"
FILES = {"npm": "package-lock.json", "pip": "core.lock.txt"}
MESSAGE = """build(deps): bump the npm-packages group across 2 directories with 1 update

Bumps [@example/parser](https://github.com/example/parser) from 3.0.7 to 3.0.11.
- [Commits](https://github.com/example/parser/compare/v3.0.7...v3.0.11)

---
updated-dependencies:
- dependency-name: "@example/parser"
  dependency-version: 3.0.11
  dependency-type: indirect
  dependency-group: npm-packages
...

Signed-off-by: dependabot[bot] <support@github.com>
"""


def entries() -> dict[str, dict]:
    """Ecosystem -> directories, limit and groups; reads the plain layout this file uses, not YAML in general."""
    out = {}
    for block in re.split(r"(?m)^  - package-ecosystem: ", CONFIG.read_text(encoding="utf-8"))[1:]:
        name, body = block.split("\n", 1)
        groups = {}
        for group in re.split(r"(?m)^      (?=[a-z-]+:$)", body.split("    groups:\n", 1)[1])[1:]:
            key, rest = group.split(":\n", 1)
            groups[key] = dict(re.findall(r"(?m)^        ([a-z-]+): (.+)$", rest))
        out[name] = {"directories": re.findall(r"(?m)^      - (/\S+)$", body.split("    schedule:\n", 1)[0]),
                     "limit": re.search(r"(?m)^    open-pull-requests-limit: (\d+)", body)[1], "groups": groups}
    return out


class WorkflowImageTest(unittest.TestCase):
    def test_every_container_image_is_pinned_by_digest(self):
        images = [(path.name, name) for path in sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
                  for name in re.findall(r"(?m)^[ \t]*(?:-\s+)?(?:image|container):[ \t]*(.+)$", path.read_text(encoding="utf-8"))]
        self.assertEqual([path for path, name in images], ["tests.yml"] * 6)
        for (_, image), version in zip(images, (17, 13, 14, 15, 16)):
            with self.subTest(version=version):
                self.assertRegex(image, rf"^postgres:{version}@sha256:[0-9a-f]{{64}}$")
        self.assertEqual(images[-1][1], "${{ matrix.image }}")


class DependabotFileTest(unittest.TestCase):
    def setUp(self):
        self.entries = entries()

    def test_every_folder_stands_in_one_entry_with_its_copy(self):
        self.assertEqual(set(self.entries), set(FILES))
        for ecosystem, name in FILES.items():
            found = {"/" + path.parent.relative_to(ROOT).as_posix() for path in ROOT.rglob(name)
                     if not {"node_modules", ".git"} & set(path.relative_to(ROOT).parts)}
            roots = {folder for folder in found if not folder.startswith(COPY + "/")}
            with self.subTest(ecosystem=ecosystem):
                self.assertTrue(roots)
                self.assertEqual(sorted(self.entries[ecosystem]["directories"]),
                                 sorted(roots | {COPY + folder for folder in roots}))

    def test_only_grouped_security_updates(self):
        for ecosystem, entry in self.entries.items():
            with self.subTest(ecosystem=ecosystem):
                self.assertEqual(entry["limit"], "0")
                self.assertTrue(entry["groups"])
                for group in entry["groups"].values():
                    self.assertEqual(group["applies-to"], "security-updates")
                self.assertIn('["*"]', [group["patterns"] for group in entry["groups"].values()])

    def test_the_cube_packages_have_a_pull_request_of_their_own(self):
        groups = self.entries["npm"]["groups"]
        self.assertEqual(groups["cube-packages"]["patterns"], '["@cubejs-backend/*"]')
        self.assertEqual(groups["npm-packages"]["exclude-patterns"], groups["cube-packages"]["patterns"])
        package = json.loads((ROOT / "skills/semantic-crosscheck/adapters/cube/package.json").read_text(encoding="utf-8"))
        self.assertTrue(any(name.startswith("@cubejs-backend/") for name in package["dependencies"]))


class DependabotCommitTest(unittest.TestCase):
    def hits(self, allowed) -> list[tuple[str, list[str]]]:
        rules = leak_scan.Rules(allow=allowed)
        return [(line, rules.line_hits(line)) for line in MESSAGE.splitlines() if rules.line_hits(line)]

    def test_the_sign_off_address_is_allowed_and_was_the_reason_of_the_refusal(self):
        allowed = leak_scan.load_allowlist(ROOT / "tools" / "leak-allow.txt")
        self.assertEqual(self.hits(allowed), [])
        self.assertEqual(self.hits([entry for entry in allowed if entry != "support@github.com"]),
                         [("Signed-off-by: dependabot[bot] <support@github.com>", ["email"])])


class ProgramVersionTest(unittest.TestCase):
    def test_a_version_that_the_program_names_is_the_pinned_one(self):
        """The program refuses every pglast but PGLAST_VERSION, so an update of the pin alone breaks `sql-structure`. The
        tests that run pglast or purrdf need the package installed; this one shows the difference without it."""
        pins = {}
        for name in ("sql-structure.txt", "reason.txt"):
            text = (ROOT / "requirements" / name).read_text(encoding="utf-8")
            pins.update(re.findall(r"(?m)^([a-z0-9-]+)==([0-9][\w.]*)", text))
        self.assertEqual(sql_structure.PGLAST_VERSION, "v" + pins["pglast"])
        self.assertEqual(purrdf_shacl.PINNED_VERSION, pins["purrdf"])


class ContributorGuideTest(unittest.TestCase):
    def test_the_commands_for_a_one_sided_pull_request_are_written_down(self):
        text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        section = text.split("## Dependency updates\n", 1)[1].split("\n## ", 1)[0]
        for command in ("python tools/lock_requirements.py update", "python tools/check_npm_advisories.py",
                        "python tools/build_antigravity_package.py build", "gh pr checkout"):
            with self.subTest(command=command):
                self.assertIn(command, section)

    def test_every_edit_that_the_tests_ask_for_is_written_down(self):
        """After an update of a package these places have to follow, or a test fails: test_packaging (the row of a direct
        package), test_npm_advisories (the number of entries, the overrides), test_v0540 (the counts of two engines),
        test_v0560 (Cube), ProgramVersionTest (the constants of the program) and test_lock_requirements (the indirect
        packages). Without them in the guide such a pull request stays red and nobody knows why."""
        text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        python = text.split("\n- Python: ", 1)[1].split("\n- npm: ", 1)[0]
        cases = text.split("These cases need a hand edit", 1)[1].split("\n\nThe Dependabot part was tested", 1)[0]
        for part, edits in (
            (python, ("`pglast`: change `PGLAST_VERSION` in `sql_structure.py`", "`PINNED_VERSION` in `purrdf_shacl.py`",
                      '"Pulled in by" of `THIRD_PARTY.md` too, and for `core.lock.txt` the names in')),
            (cases, ("a direct package, Python or npm: change its row in `THIRD_PARTY.md`", '"Known npm advisories"',
                     "`overrides` in the `package.json`", "`pglast`: change `PGLAST_VERSION`", "`shacl` or `purrdf`: count again",
                     "an indirect Python package is new or gone", "A pull request for Cube",
                     "the root folder only: the build command alone",
                     "the copy under `antigravity/` only: make the same change in the root folder first",
                     "so correct that file first when it is the one with the old version",
                     "that only the lock files name, add `--upgrade`")),
        ):
            for edit in edits:
                with self.subTest(edit=edit):
                    self.assertIn(edit, " ".join(part.split()))
        page = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
        self.assertIn("\n### Known npm advisories\n", page)
        self.assertIn("\n| Package | Pulled in by | Licence |\n", page)


if __name__ == "__main__":
    unittest.main()
