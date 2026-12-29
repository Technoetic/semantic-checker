"""The reviewed list of npm advisories and tools/check_npm_advisories.py, without network and without npm."""

import contextlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "semantic-crosscheck" / "scripts"))
from semantic_crosscheck import procutil  # noqa: E402

SPEC = importlib.util.spec_from_file_location("check_npm_advisories", ROOT / "tools" / "check_npm_advisories.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

ADAPTERS = ROOT / "skills" / "semantic-crosscheck" / "adapters"
IDS = ("GHSA-2222-3333-4444", "GHSA-5555-6666-7777")


def lock(**versions) -> dict:
    return {"packages": {"node_modules/" + name: {"version": version} for name, version in versions.items()}}


def report(*advisories, **extra) -> dict:
    """An `npm audit --json` document for (id, package, severity) triples, with one package that is only affected."""
    items = {}
    for ghsa, package, severity in advisories:
        item = items.setdefault(package, {"name": package, "severity": severity, "via": [],
                                          "nodes": ["node_modules/" + package]})
        item["via"].append({"name": package, "severity": severity, "url": "https://github.com/advisories/" + ghsa})
    if items:
        items["parent"] = {"name": "parent", "severity": "high", "via": [next(iter(items))], "nodes": ["node_modules/parent"]}
    return {"auditReportVersion": 2, "vulnerabilities": items, **extra}


def entry(ghsa=IDS[0], package="tar", installed=("7.5.24",), severity="high", **extra) -> dict:
    return {"id": ghsa, "package": package, "installed": list(installed), "severity": severity, "loaded": False,
            "reason": "synthetic", "reviewed": "2026-12-27", **extra}


class CommittedListTest(unittest.TestCase):
    def setUp(self):
        self.locks = tool.lock_files(ROOT)
        self.listed = tool.load_list(ROOT, set(self.locks))

    def installed(self, adapter: str, package: str) -> list[str]:
        return sorted({v["version"] for k, v in self.locks[adapter]["packages"].items()
                       if k == "node_modules/" + package or k.endswith("/node_modules/" + package)})

    def test_entries_name_the_versions_in_the_lock_files(self):
        self.assertEqual(set(self.listed), {"cube", "shacl-engine"})
        for adapter, entries in self.listed.items():
            for item in entries.values():
                with self.subTest(adapter=adapter, id=item["id"]):
                    self.assertEqual(self.installed(adapter, item["package"]), sorted(item["installed"]))

    def test_versions_with_the_advisories_closed_in_0_67_0_do_not_come_back(self):
        def number(version):
            return tuple(int(part) for part in version.split("-")[0].split("."))
        for version in self.installed("cube", "tar"):
            self.assertGreaterEqual(number(version), (8, 0, 2))
        for version in self.installed("cube", "basic-ftp"):
            self.assertGreaterEqual(number(version), (6, 2, 4))
        for version in self.installed("cube", "graphql-scalars"):
            self.assertFalse((1, 24, 1) <= number(version) <= (2, 0, 0), version)

    def test_the_overrides_are_in_the_lock_file(self):
        package = json.loads((ADAPTERS / "cube" / "package.json").read_text(encoding="utf-8"))
        cube = package["dependencies"]["@cubejs-backend/server-core"]
        overrides = package["overrides"]
        self.assertEqual(overrides["@cubejs-infra/post-installer"], {"@cubejs-backend/shared": cube})
        self.assertEqual(set(overrides["get-uri"]), {"basic-ftp"})
        for parent, versions in overrides.items():          # also one that a later update adds: CONTRIBUTING.md, "npm"
            for name, version in (versions if isinstance(versions, dict) else {parent: versions}).items():
                with self.subTest(below=parent, package=name):
                    self.assertIn(version, self.installed("cube", name))
        self.assertEqual(self.installed("cube", "@cubejs-backend/shared"), [cube])

    def test_the_reasons_still_describe_the_code(self):
        # cron-parser: the generated model has no refresh key. domutils: the runner has a Turtle parser and no other.
        generator = (ROOT / "skills/semantic-crosscheck/scripts/semantic_crosscheck/cube_gen.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"refresh_?key|pre_?aggregations|cron", generator, re.I))
        runner = (ADAPTERS / "shacl-engine" / "runner.mjs").read_text(encoding="utf-8")
        self.assertEqual(sorted(re.findall(r"from '([^']+)'", runner)),
                         ["@rdfjs/data-model", "@rdfjs/dataset", "@rdfjs/parser-n3", "node:fs/promises", "node:stream",
                          "shacl-engine/Validator.js", "shacl-engine/sparql.js"])

    def test_the_documents_give_the_same_numbers(self):
        cube, engine = len(self.listed["cube"]), len(self.listed["shacl-engine"])
        text = " ".join((ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8").split())
        self.assertIn(f"npm advisories: {cube} for the Cube adapter and {engine} for the shacl-engine adapter", text)
        self.assertIn("tools/npm-advisories.json", (ROOT / "SECURITY.md").read_text(encoding="utf-8"))

    def test_ci_runs_the_comparison(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("run: python tools/check_npm_advisories.py\n", workflow)


class CompareTest(unittest.TestCase):
    def differences(self, entries, *advisories, **versions) -> list[str]:
        versions = versions or {"tar": "7.5.24"}
        found = tool.reported(report(*advisories), lock(parent="1.0.0", **versions))
        return tool.compare("cube", {item["id"]: item for item in entries}, found)

    def test_an_exact_list_has_no_differences(self):
        self.assertEqual(self.differences([entry()], (IDS[0], "tar", "high")), [])
        self.assertEqual(self.differences([]), [])

    def test_a_new_advisory_is_named_with_its_package(self):
        lines = self.differences([entry()], (IDS[0], "tar", "high"), (IDS[1], "tar", "moderate"))
        self.assertEqual(lines, [f"cube: {IDS[1]} (tar 7.5.24, moderate) is not in tools/npm-advisories.json. "
                                 "Update the package, or add an entry that says why it may stay."])

    def test_a_stale_entry_is_named(self):
        lines = self.differences([entry(), entry(IDS[1], "gone", ["1.0.0"])], (IDS[0], "tar", "high"))
        self.assertEqual(lines, [f"cube: {IDS[1]} (gone 1.0.0, high) is listed, but npm no longer reports it. "
                                 "Remove the entry from tools/npm-advisories.json."])

    def test_another_package_version_or_severity_needs_a_new_review(self):
        for item in (entry(package="other"), entry(installed=["7.5.23"]), entry(severity="moderate"),
                     entry(installed=["7.5.24", "8.0.0"])):
            with self.subTest(item=item):
                lines = self.differences([item], (IDS[0], "tar", "high"))
                self.assertEqual(len(lines), 1)
                self.assertIn(f"cube: {IDS[0]} is listed as ", lines[0])
                self.assertIn("but npm reports tar 7.5.24, high.", lines[0])

    def test_every_installed_copy_counts(self):
        doc = report((IDS[0], "tar", "high"))
        doc["vulnerabilities"]["tar"]["nodes"].append("node_modules/a/node_modules/tar")
        tree = lock(tar="7.5.24", parent="1.0.0")
        tree["packages"]["node_modules/a/node_modules/tar"] = {"version": "7.4.0"}
        self.assertEqual(tool.reported(doc, tree)[IDS[0]]["installed"], ["7.4.0", "7.5.24"])

    def test_an_advisory_without_a_ghsa_id_gives_no_result(self):
        doc = report((IDS[0], "tar", "high"))
        doc["vulnerabilities"]["tar"]["via"][0]["url"] = "https://npmjs.example/advisories/1"
        with self.assertRaisesRegex(tool.NoResult, "without a GHSA id"):
            tool.reported(doc, lock(tar="7.5.24", parent="1.0.0"))


class RepositoryTest(unittest.TestCase):
    """main() on a synthetic repository; npm is replaced by its report."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        folder = self.root / tool.ADAPTERS / "cube"
        folder.mkdir(parents=True)
        (folder / "package-lock.json").write_text(json.dumps(lock(tar="7.5.24", parent="1.0.0")), encoding="utf-8")
        (self.root / "tools").mkdir()

    def write(self, entries, **changes):
        doc = {"schema": tool.SCHEMA, "adapters": {"cube": entries}, **changes}
        (self.root / tool.LIST).write_text(json.dumps(doc), encoding="utf-8")

    def run_main(self, *answers) -> tuple[int, str, str]:
        """answers: what each start of npm gives: a document, a text, or an exception."""
        def start(command, **options):
            answer = next(queue)
            if isinstance(answer, BaseException):
                raise answer
            text = answer if isinstance(answer, str) else json.dumps(answer)
            return subprocess.CompletedProcess(command, 1, text, "")
        queue = iter(answers)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tool, "_npm", return_value="npm"), mock.patch.object(tool.time, "sleep"), \
                mock.patch.object(tool.subprocess, "run", side_effect=start) as run, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tool.main(["--repo", str(self.root)])
        self.starts = [call.args[0] for call in run.call_args_list]
        return code, out.getvalue(), err.getvalue()

    def test_exit_0_for_an_exact_list(self):
        self.write([entry()])
        code, out, err = self.run_main(report((IDS[0], "tar", "high")))
        self.assertEqual((code, out, err), (0, "npm advisories: cube 1; all listed in tools/npm-advisories.json\n", ""))
        self.assertEqual(self.starts, [["npm", "audit", "--package-lock-only", "--json",
                                        "--registry=https://registry.npmjs.org/"]])

    def test_exit_1_for_a_new_id_and_for_a_stale_entry(self):
        self.write([])
        self.assertEqual(self.run_main(report((IDS[0], "tar", "high")))[0], 1)
        self.write([entry(), entry(IDS[1])])
        code, out, _err = self.run_main(report((IDS[0], "tar", "high")))
        self.assertEqual(code, 1)
        self.assertIn(IDS[1], out)
        self.assertIn("1 differ from tools/npm-advisories.json", out)

    def test_a_failed_request_is_repeated_and_never_counts_as_no_advisories(self):
        self.write([])
        failed = {"message": "request failed", "error": {"code": "ENOTFOUND"}}
        code, out, err = self.run_main(failed, "", OSError("no such file"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no result", err)
        self.assertEqual(len(self.starts), 3)
        self.assertEqual(self.run_main(failed, report())[0], 0)
        self.assertEqual(self.run_main(subprocess.TimeoutExpired("npm", 1), {"vulnerabilities": {}}, report())[0], 0)

    def test_an_invalid_list_gives_no_result(self):
        cases = {"twice": [entry(), entry()], "keys": [{"id": IDS[0]}], "id": [entry("CVE-2026-1")],
                 "severity": [entry(severity="bad")], "loaded": [entry(loaded="no")], "reason": [entry(reason=" ")],
                 "versions": [entry(installed=[])], "date": [entry(reviewed="yesterday")]}
        for name, entries in cases.items():
            with self.subTest(case=name):
                self.write(entries)
                code, _out, err = self.run_main()
                self.assertEqual(code, 2)
                self.assertIn("tools/npm-advisories.json", err)
        for changes in ({"schema": "v0"}, {"adapters": {}}, {"adapters": {"cube": [], "other": []}}, {"more": 1}):
            with self.subTest(changes=changes):
                self.write([], **changes)
                self.assertEqual(self.run_main()[0], 2)
        (self.root / tool.LIST).write_text('{"schema": "a", "schema": "b"}', encoding="utf-8")
        self.assertEqual(self.run_main()[0], 2)

    def test_a_missing_npm_gives_no_result(self):
        self.write([])
        with mock.patch.object(procutil, "which", return_value=None), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(tool.main(["--repo", str(self.root)]), 2)
        self.assertIn("npm is not on PATH", err.getvalue())


if __name__ == "__main__":
    unittest.main()
