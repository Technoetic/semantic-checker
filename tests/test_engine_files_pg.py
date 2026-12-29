"""The files that count for the fingerprint of the pipeline, compared with the files that real runs of it use.

Why: semantic_crosscheck/engine_files.py reads from the code which files the eight stages can load. If it missed one, a
stored verify would still count after that file has changed (a false pass). Here every stage runs on the demo data in a
process of its own. sys.modules tells which modules it loaded, and an audit hook writes down every path that Python opens
or hands to another program. Each file of the skill among them has to be one of the files that count.

Needs the test server, Java, Node.js and the installed Cube adapter; without them the test is skipped.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import cube_run, engine_files, owl

READY = bool(pgfixture.available() and shutil.which("node") and owl.java_executable() and cube_run.installed(cube_run.cube_home()))
SKILL = pgfixture.SCRIPTS.parent
# the options make a run load further modules; one operator and one gold query keep verify short
RUNS = (["cube-install"], ["doctor", "--require", "core,reason,cube", "--maturity", "--coverage"], ["demo"], ["build"],
        ["reason", "--synthetic-witnesses", "--astrea"], ["cube"], ["verify", "--gold", "q03_stock"],
        ["report", "--epistemic-audit", "--failure-attribution"])
DRIVER = r"""
import json, os, sys
scripts, log, used = sys.argv[1], sys.argv[2], []


def note(event, given):
    if event == "open" and not fingerprint(sys._getframe(1)):
        used.append(given[0])
    elif event == "subprocess.Popen":      # the arguments are one text on Windows and a list elsewhere
        used.extend([given[0], *([given[1]] if isinstance(given[1], (str, bytes)) else given[1])])


def fingerprint(frame):     # it reads every file that counts, so what it opens says nothing
    while frame is not None:
        if frame.f_code.co_name == "engine_fingerprint":
            return True
        frame = frame.f_back
    return False


sys.path.insert(0, scripts)
sys.addaudithook(note)
import sxc
code = sxc.main(sys.argv[3:])
names = sorted(name for name in sys.modules if name.split(".")[0] in ("sxc", "semantic_crosscheck"))
paths = [os.fsdecode(path) for path in list(used) if isinstance(path, (str, bytes, os.PathLike))]
with open(log, "w", encoding="utf-8") as stream:
    json.dump({"exit": code, "modules": names, "paths": paths}, stream)
"""


def same(path) -> str:
    """A path as text that can be searched in another one, whatever its slashes and its case are."""
    return os.path.normcase(str(path))


@unittest.skipUnless(READY, "set SXC_TEST_ADMIN_DSN and install Java, Node.js and the Cube adapter to run this test")
class UsedFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(mock.patch.dict(os.environ))       # the fixture sets the two DSN variables
        folder = tempfile.TemporaryDirectory(prefix="sxc_engine_files_")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name).resolve()
        fx = pgfixture.PgFixture("sxc_engine_files", owner="xc_engine_owner", check="xc_engine_check")
        cls.addClassCleanup(fx.teardown)
        fx.setup()
        shutil.copytree(pgfixture.DEMO_CONFIG.parent, cls.root / "demo")
        cls.config = cls.root / "demo" / "crosscheck.toml"
        text = cls.config.read_text(encoding="utf-8")
        if text.count('mutation_operators = "default"\n') != 1:
            raise AssertionError("the demo must set verify.mutation_operators once")
        cls.config.write_text(text.replace('mutation_operators = "default"\n', 'mutation_operators = ["measure_filter_drop"]\n'),
                              encoding="utf-8", newline="\n")

    def used(self, argv) -> tuple[set, set]:
        """({modules}, {files of the skill}) that one run uses."""
        log, out = self.root / "used.json", self.root / "out"
        done = subprocess.run([sys.executable, "-c", DRIVER, str(pgfixture.SCRIPTS), str(log), *argv, "--config", str(self.config),
                               "--out", str(out)], capture_output=True, text=True, encoding="utf-8", timeout=pgfixture.limit(600),
                              check=False)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-4000:])
        noted = json.loads(log.read_text(encoding="utf-8"))
        result = json.loads((out / argv[0].replace("-", "_") / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(result["checks"])
        self.assertNotIn("stage", [check["id"] for check in result["checks"]], done.stdout[-2000:])   # it ran to its end
        texts = "\n".join(same(path) for path in noted["paths"])
        files = {path for folder in ("scripts", "adapters") for path in (SKILL / folder).rglob("*")
                 if path.is_file() and path.suffix != ".pyc" and same(path) in texts}
        return set(noted["modules"]), files

    def test_every_file_that_the_pipeline_uses_counts(self):
        self.assertEqual({argv[0] for argv in RUNS}, set(sxc.PIPELINE))
        counted = set(engine_files.files(SKILL).values())
        modules, files = set(), set()
        for argv in RUNS:
            with self.subTest(stage=argv[0]):
                loaded, opened = self.used(argv)
                self.assertNotIn("semantic_crosscheck.optional_stages", loaded)
                known = {SKILL / "scripts" / Path(*name.split(".")).with_suffix(".py") for name in loaded - {"semantic_crosscheck"}}
                self.assertEqual(sorted(path.name for path in (known | opened) - counted), [])
                modules |= known
                files |= opened
        self.assertGreater(len(modules), 60)                     # or this comparison would say little
        self.assertLessEqual({"server.js", "native-sha256.json"}, {path.name for path in files})


if __name__ == "__main__":
    unittest.main()
