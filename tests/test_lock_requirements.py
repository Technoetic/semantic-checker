"""requirements/*.lock.txt and tools/lock_requirements.py, without network and without uv."""

import contextlib
import importlib.util
import io
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("lock_requirements", ROOT / "tools" / "lock_requirements.py")
tool = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = tool                      # the dataclass looks its module up while it is created
SPEC.loader.exec_module(tool)

NAMES = ("core", "reason", "sql-structure", "witness")
DIGESTS = ("a" * 64, "b" * 64)
CORE = "# comment\npg==1.0\n"
CORE_LOCK = (f"# written by a tool\npg==1.0 \\\n    --hash=sha256:{DIGESTS[0]} \\\n    --hash=sha256:{DIGESTS[1]}\n    # via -r core.txt\n"
             f"six==1.17 ; python_full_version < '3.12' \\\n    --hash=sha256:{DIGESTS[0]}\n    # via pg\n")
AGREE = "lock files: direct packages, versions, form and `# via` lines agree (pip compares the hashes with the files)\n"
RUN = f"Run `{tool.UPDATE}`. For a package that only the lock files name, add `--upgrade`.\n"


def entry(name: str, *via: str, version: str = "1.0") -> str:
    """The block of one package in a lock file."""
    lines = [f"    # via {via[0]}\n"] if len(via) == 1 else ["    # via\n"] * bool(via) + [f"    #   {source}\n" for source in via]
    return f"{name}=={version} \\\n    --hash=sha256:{DIGESTS[0]}\n" + "".join(lines)


class CommittedLocksTest(unittest.TestCase):
    def setUp(self):
        self.locks = {name: tool.read_lock(ROOT / "requirements" / f"{name}.lock.txt") for name in NAMES}

    def test_the_lock_files_are_complete(self):
        self.assertEqual(tool.check(ROOT), [])
        for name, locked in self.locks.items():
            for package, entry in locked.items():
                with self.subTest(file=name, package=package):
                    self.assertTrue(entry.hashes)

    def test_indirect_packages_of_the_database_driver_are_pinned(self):
        self.assertEqual(set(self.locks["core"]), {"pg8000", "scramp", "asn1crypto", "python-dateutil", "tzdata"})
        self.assertEqual([name for name, entry in self.locks["core"].items() if entry.direct], ["pg8000"])

    def test_third_party_names_every_indirect_package(self):
        text = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
        table = text.split("| Package | Pulled in by | Licence |\n", 1)[1].split("\n\n", 1)[0].splitlines()[1:]
        rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in table]
        self.assertEqual({len(row) for row in rows}, {3})
        indirect = {name for locked in self.locks.values() for name, entry in locked.items() if not entry.direct}
        self.assertEqual([row[0] for row in rows], sorted(row[0] for row in rows))
        self.assertEqual({row[0] for row in rows}, indirect)

    def test_ci_installs_from_the_lock_files_with_hashes(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        flat = re.sub(r"\s+", " ", workflow)
        self.assertNotRegex(flat, r"pip (?:install|download)(?:(?! run: ).)*? -r requirements/[a-z-]+\.txt")
        for command in ("pip install --disable-pip-version-check --require-hashes -r requirements/core.lock.txt"
                        " -r requirements/witness.lock.txt -r requirements/sql-structure.lock.txt",
                        "pip install --disable-pip-version-check --require-hashes -r requirements/reason.lock.txt"
                        " -r requirements/witness.lock.txt -r requirements/sql-structure.lock.txt",
                        "pip download --disable-pip-version-check --require-hashes -r requirements/reason.lock.txt"):
            with self.subTest(command=command):
                self.assertIn(command, flat)
        audit = flat.split("pip_audit", 1)[1].split("- name:", 1)[0]
        for name in NAMES:
            self.assertIn(f"-r requirements/{name}.lock.txt", audit)


class CheckTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "requirements").mkdir()

    def write(self, **files):
        for name, text in files.items():
            (self.root / "requirements" / (name.replace("_lock", ".lock") + ".txt")).write_text(text, encoding="utf-8")

    def run_main(self, *argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tool.main([*argv, "--repo", str(self.root)])
        return code, out.getvalue(), err.getvalue()

    def test_a_complete_pair_passes(self):
        self.write(core=CORE, core_lock=CORE_LOCK, more="-r core.txt\nz3==4.0; python_version >= \"3.13\"\n",
                   more_lock=CORE_LOCK + f"z3==4.0 ; python_full_version >= '3.13' \\\n    --hash=sha256:{DIGESTS[1]}\n"
                                         "    # via\n    #   -r more.txt\n    #   six\n")
        self.assertEqual(self.run_main("check"), (0, AGREE, ""))

    def test_an_indirect_package_that_is_missing_or_that_nobody_needs_is_named(self):
        missing = "requirements/core.lock.txt: {} is missing, although `# via` names it for {}.\n"
        unused = "requirements/core.lock.txt: {} is there, but no direct package brings it in (`# via`).\n"
        for name, blocks, expected in (
                ("one step below", entry("tz", "date") + entry("num", "date"), missing.format("date", "num, tz")),
                ("two steps below", entry("tz", "date") + entry("zone", "tz"), missing.format("date", "tz")),
                ("one of two parents", entry("tz", "date", "pg"), missing.format("date", "tz")),
                ("no parent", entry("tz"), unused.format("tz")),
                ("only itself", entry("tz", "tz"), unused.format("tz")),
                ("in a circle", entry("tz", "zone") + entry("zone", "tz"), unused.format("tz") + unused.format("zone"))):
            with self.subTest(name):
                self.write(core=CORE, core_lock=CORE_LOCK + blocks)
                code, out, err = self.run_main("check")
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(out, f"{expected}lock files: {expected.count(chr(10))} difference(s). {RUN}")

    def test_packages_that_somebody_needs_are_no_finding(self):
        """Several parents, a parent with extras or a marker, another spelling of its name, and a chain in any order."""
        for name, blocks in (("several parents", entry("tz", "pg", "six")), ("extras", entry("tz", "pg[ssl,x]")),
                             ("a marker", entry("tz", "six ; python_version >= '3.12'")),
                             ("spelling", entry("a.b", "zone_info") + entry("Zone-Info", "pg")),
                             ("a chain", entry("a", "b") + entry("b", "c", "a") + entry("c", "pg"))):
            with self.subTest(name):
                self.write(core=CORE, core_lock=CORE_LOCK + blocks)
                self.assertEqual(self.run_main("check"), (0, AGREE, ""))

    def test_other_hashes_for_the_same_version_are_named(self):
        """One changed or missing hash; a package in one file only, or in two versions, is no matter of the hashes."""
        more = {"more": "-r core.txt\n"}
        for changed in (CORE_LOCK.replace("b" * 64, "c" * 64), CORE_LOCK.replace(f" \\\n    --hash=sha256:{DIGESTS[1]}", "")):
            with self.subTest(changed):
                self.assertNotEqual(changed, CORE_LOCK)
                self.write(core=CORE, core_lock=CORE_LOCK, **more, more_lock=changed)
                self.assertEqual(self.run_main("check")[:2], (
                    1, "requirements/: pg 1.0 has other hashes in core.lock.txt than in more.lock.txt.\n"
                       f"lock files: 1 difference(s). {RUN}"))
        self.write(core=CORE, core_lock=CORE_LOCK, **more, more_lock=CORE_LOCK + entry("tz", "pg"))
        self.assertEqual(self.run_main("check"), (0, AGREE, ""))
        self.write(core=CORE, core_lock=CORE_LOCK, **more, more_lock=CORE_LOCK.replace("six==1.17", "six==1.18").replace("a" * 64, "d" * 64))
        self.assertNotIn("six 1.1", self.run_main("check")[1])

    def test_a_direct_package_that_is_missing_is_named_once(self):
        self.write(core=CORE, core_lock=entry("six", "pg", version="1.17"))
        self.assertEqual(self.run_main("check")[:2], (
            1, "requirements/core.lock.txt: pg 1.0 from requirements/core.txt is missing.\n"
               f"lock files: 1 difference(s). {RUN}"))

    def test_a_file_that_cannot_be_read_is_a_message_without_its_folder(self):
        self.write(core=CORE, core_lock=CORE_LOCK, more="# comment\n-r other.txt\n", more_lock=CORE_LOCK)
        self.assertEqual(self.run_main("check"), (
            2, "", "lock files: requirements/more.txt: line 2 includes other.txt, and there is no such file.\n"))
        for name in ("more.lock.txt", "more.txt"):
            with self.subTest(name):
                self.write(more=CORE, more_lock=CORE_LOCK)
                (self.root / "requirements" / name).write_bytes(b"\xff\xfe\x00")
                self.assertEqual(self.run_main("check"), (
                    2, "", f"lock files: requirements/{name}: cannot be read (UnicodeDecodeError).\n"))

    def test_every_difference_is_named(self):
        cases = {
            "another version": (CORE.replace("1.0", "1.1"), CORE_LOCK, "core.lock.txt: pg is 1.0, but requirements/core.txt says 1.1."),
            "a new package": (CORE + "new==3\n", CORE_LOCK, "core.lock.txt: new 3 from requirements/core.txt is missing."),
            "a removed package": ("six==1.17\n", CORE_LOCK, "core.lock.txt: pg is there as a direct package, but"),
            "no hash": (CORE, CORE_LOCK.replace(f"    --hash=sha256:{DIGESTS[0]}\n    # via pg\n", ""), "core.lock.txt: six has no SHA-256."),
        }
        for name, (plain, lock, message) in cases.items():
            with self.subTest(case=name):
                self.write(core=plain, core_lock=lock)
                code, out, _err = self.run_main("check")
                self.assertEqual(code, 1)
                self.assertIn(message, out)
                self.assertIn("Run `python tools/lock_requirements.py update`.", out)

    def test_two_lock_files_must_agree_and_every_file_needs_its_partner(self):
        self.write(core=CORE, core_lock=CORE_LOCK, more=CORE, more_lock=CORE_LOCK.replace("1.17", "1.16"), alone=CORE,
                   left_lock=CORE_LOCK)
        code, out, _err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("six differs between the lock files: 1.16 ; python_full_version < '3.12' in more.lock.txt, 1.17", out)
        # `update` keeps the locked version of an indirect package such as six, so `update` alone would change nothing.
        self.assertTrue(out.endswith(RUN), out[-200:])
        self.assertIn("requirements/alone.txt: there is no lock file alone.lock.txt.", out)
        self.assertIn("requirements/left.lock.txt: there is no requirement file for it.", out)

    def test_other_lines_are_refused(self):
        for line in ("--index-url https://example.invalid/simple", "pg @ https://example.invalid/pg.whl", "-r other.txt",
                     "pg>=1.0 \\", "    --hash=md5:" + "a" * 32, "pg==1.0 \\"):
            with self.subTest(line=line):
                self.write(core=CORE, core_lock=CORE_LOCK + line + "\n")
                code, out, err = self.run_main("check")
                self.assertEqual((code, out), (2, ""))
                self.assertIn("requirements/core.lock.txt: line 9", err)
        self.write(core="pg>=1.0\n", core_lock=CORE_LOCK)
        code, _out, err = self.run_main("check")
        self.assertEqual(code, 2)
        self.assertIn("requirements/core.txt: line 1 is not an exact version", err)

    def test_an_empty_folder_is_not_complete(self):
        self.assertEqual(self.run_main("check")[0], 2)

    def test_update_needs_the_stated_uv_version(self):
        self.write(core=CORE, core_lock=CORE_LOCK)
        with mock.patch.object(tool.shutil, "which", return_value=None):
            code, _out, err = self.run_main("update")
        self.assertEqual(code, 2)
        self.assertIn(f"python -m pip install uv=={tool.UV_VERSION}", err)
        other = subprocess.CompletedProcess([], 0, "uv 0.1.0 (abc)\n", "")
        with mock.patch.object(tool.shutil, "which", return_value="uv"), \
                mock.patch.object(tool.subprocess, "run", return_value=other) as run:
            code, _out, err = self.run_main("update")
        self.assertEqual((code, run.call_count), (2, 1))
        self.assertIn("uv 0.1.0 is installed, but the lock files are written with uv " + tool.UV_VERSION, err)

    def test_update_compiles_each_plain_file_and_writes_lf(self):
        self.write(core=CORE, core_lock=CORE_LOCK)

        def run(command, **options):
            if command[1:] == ["--version"]:
                return subprocess.CompletedProcess(command, 0, f"uv {tool.UV_VERSION} (abc)\n", "")
            commands.append(command)
            target = Path(options["cwd"]) / command[-1]
            target.write_bytes(CORE_LOCK.encode().replace(b"\n", b"\r\n"))
            self.assertFalse([name for name in options["env"] if name.upper().startswith("UV_")])
            return subprocess.CompletedProcess(command, 0)
        commands = []
        with mock.patch.object(tool.shutil, "which", return_value="uv"), mock.patch.object(tool.subprocess, "run", side_effect=run), \
                mock.patch.dict(tool.os.environ, {"UV_INDEX_URL": "https://example.invalid"}):
            code, out, _err = self.run_main("update", "--upgrade")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(commands), 1)
        self.assertLessEqual({"--universal", "--generate-hashes", "--no-config", "--upgrade", "core.txt"}, set(commands[0]))
        self.assertEqual((self.root / "requirements" / "core.lock.txt").read_bytes(), CORE_LOCK.encode())


if __name__ == "__main__":
    unittest.main()
