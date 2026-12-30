"""What sxc.py prints can be printed everywhere, and a printed command runs when it is pasted; --out is one folder.

- a character that the encoding of a pipe lacks is printed as its code, and the exit code stays that of the stage;
- the command that installs missing packages runs in cmd and PowerShell (elsewhere in sh) as it stands on the console, or
  in the shell that the line below it names, and it names the requirements file that holds every missing package;
- --out ../x is the same folder as its absolute path in every stage, and a folder behind a link stops with the option's name;
- verify says on stderr which mutant of V4 comes next, unless --quiet, and never on stdout.
"""
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import (config, console, cube_run, doctor, mutate, owl_profile, owlrl, pyshacl_gold,
                                  stage_reason, witness)
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_ENV, Result, StageError
from test_verify_evidence import VerifyRun

RUN_MUTANTS = mutate.run_mutants
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "semantic-crosscheck" / "scripts" / "sxc.py"
EXAMPLES = ROOT / "examples"
BOUNDARY = ["boundary-schema", "--spec", str(EXAMPLES / "boundary-schema" / "integer.json")]
MAPPING = ["mapping-evidence", "--spec", str(EXAMPLES / "mapping-evidence" / "synthetic.json")]
CASES = EXAMPLES / "counterexamples"
SEARCH = ["counterexample", "--reference-sql", str(CASES / "witness-reference.sql"), "--candidate-sql",
          str(CASES / "witness-candidate.sql"), "--witness-schema", str(CASES / "witness-schema.json"), "--constraints",
          str(CASES / "witness-constraints.json")]
CONFIG = """version = 1
[source]
dsn_env = "SXC_PG_DSN"
schemas = ["sxc_demo"]
output_schema = "sxc_out"
[entities.part]
table = "sxc_demo.part"
key = ["part_id"]
[entities.stock]
table = "sxc_demo.stock"
key = ["part_id", "location_id"]
[[shapes]]
id = "stock_part"
target = "stock"
path = "part_id"
class = "part"
[measures.on_hand]
entity = "stock"
column = "qty"
agg = "sum"
by = "part_id"
[[gold]]
id = "stock"
sql = "stock.sql"
key = "part_id"
[gold.cube_query]
dimensions = ["m_on_hand.key"]
measures = ["m_on_hand.value"]
[gold.map]
part_id = "m_on_hand.key"
on_hand = "m_on_hand.value"
[verify]
mutation_operators = ["measure_agg_to_max"]
"""
STOCK_SQL = "SELECT part_id, sum(qty) AS on_hand FROM sxc_demo.stock GROUP BY part_id"


def installs(name: str) -> str:
    """The command on the console that installs requirements/<name>.txt."""
    return console.expand(f'<python> -m pip install -r "<plugin>/requirements/{name}.txt"')


def without(*packages):
    """A computer without these packages."""
    return mock.patch.dict(sys.modules, dict.fromkeys(packages))


class ConsoleCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.tmp = Path(folder.name).resolve()
        self.work = self.tmp / "work"
        self.work.mkdir()
        os.chdir(self.work)

    def sxc(self, *argv, **environment):
        """(exit code, console) of one call without the variables of this computer."""
        text = io.StringIO()
        plain = {k: v for k, v in os.environ.items() if not k.startswith("SXC_")}
        with mock.patch.dict(os.environ, {**plain, **environment}, clear=True), contextlib.redirect_stdout(text), \
                contextlib.redirect_stderr(text):
            try:
                code = sxc.main([*map(str, argv)])
            except SystemExit as error:
                code = error.code
        return code, text.getvalue()

    def next_step(self, text: str) -> str:
        return next(line for line in text.splitlines() if line.startswith("  next: ")).removeprefix("  next: ")

    def link(self, name: str) -> Path:
        """A second way to the folder self.tmp/real: a junction on Windows, which needs no privilege, else a symbolic link."""
        real, link = self.tmp / "real", self.tmp / name
        real.mkdir(exist_ok=True)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
        else:
            pgfixture.symlink(real, link, target_is_directory=True)
        self.addCleanup(lambda: os.rmdir(link) if os.name == "nt" else link.unlink())
        return link


class EveryPathIsPrintedTest(ConsoleCase):
    """In a real run: Python opens the pipe before sxc.py starts, with an encoding that raises for a missing character."""

    def child(self, encoding: str, *argv):
        env = {k: v for k, v in os.environ.items() if not k.startswith("SXC_") and k != "PYTHONUTF8"}
        return subprocess.run([sys.executable, str(SCRIPT), *argv], capture_output=True, cwd=self.work, timeout=300,
                              env={**env, "PYTHONIOENCODING": encoding})

    def test_the_exit_code_and_the_summary_do_not_depend_on_the_name_of_the_folder(self):
        for encoding, name, printed in (("cp1252", "Ren\u00e9 \u0141uk", b"Ren\xe9 \\u0141uk"), ("cp949", "\U0001f680", b"\\U0001f680"),
                                        ("utf-8", "Ren\u00e9 \u0141uk", "Ren\u00e9 \u0141uk".encode()), ("cp1252", "plain", b"plain")):
            with self.subTest(encoding=encoding, folder=ascii(name)):
                out = self.tmp / name
                run = self.child(encoding, *BOUNDARY, "--out", str(out))
                self.assertEqual(run.returncode, 0, run.stderr[-300:])
                self.assertIn(printed, run.stdout)
                self.assertTrue(run.stdout.startswith(b"[sxc boundary_schema] PASS"), run.stdout[:200])
                self.assertEqual(json.loads((out / "boundary_schema" / "result.json").read_bytes())["status"], "pass")

    def test_doctor_prints_its_checks_in_such_a_folder(self):
        plain = self.child("cp949", "doctor", "--out", str(self.tmp / "plain"))
        odd = self.child("cp949", "doctor", "--out", str(self.tmp / "Ren\u00e9 \u0141uk"))
        self.assertIn(b"  next: ", plain.stdout)
        self.assertEqual((odd.returncode, odd.stdout.split(b"  -> ")[0], odd.stdout.split(b"\n")[1:]),
                         (plain.returncode, plain.stdout.split(b"  -> ")[0], plain.stdout.split(b"\n")[1:]))
        self.assertEqual(odd.stderr, b"")


class PrintedCommandTest(ConsoleCase):
    def python(self, system: str, path: str) -> str:
        with mock.patch.object(console.os, "name", system), mock.patch.object(console.sys, "executable", path):
            return console._python()

    def test_the_interpreter_is_written_without_quotes_or_goes_through_cmd(self):
        for path, printed in ((r"C:\Python313\python.exe", "C:/Python313/python.exe"),
                              ("D:\\\ubd80\ud488\\RUNNER~1\\a_b-c.d@x+y\\python.exe", "D:/\ubd80\ud488/RUNNER~1/a_b-c.d@x+y/python.exe"),
                              (r"C:\Program Files\Python\python.exe", r'cmd /c call "C:\Program Files\Python\python.exe"'),
                              (r"C:\R&D (x86)\python.exe", r'cmd /c call "C:\R&D (x86)\python.exe"'),
                              (r"C:\50%\python.exe", r'cmd /c call "C:\50%\python.exe"'),
                              (r"C:\it's\python.exe", r'cmd /c call "C:\it' + r"'s\python.exe" + '"'),
                              (r"\\server\tools\python.exe", r'cmd /c call "\\server\tools\python.exe"'), ("", "python")):
            with self.subTest(path=ascii(path)):
                self.assertEqual(self.python("nt", path), printed)
        for path, printed in (("/usr/bin/python3", "/usr/bin/python3"), ("/opt/my python/python3", "'/opt/my python/python3'"),
                              ("", "python")):
            with self.subTest(path=path):
                self.assertEqual(self.python("posix", path), printed)

    def test_a_path_that_would_lose_its_quotes_gets_the_command_of_powershell(self):
        """PowerShell hands a path without a blank on without its quotes; `call` changes ^ and %NAME% inside quotes."""
        for folder in ("R&D", "a(b", "a)b", "x;y", "a,b", "a=b", "a^b", "b c^d", "%PATH%", "b c%PATH%"):
            with self.subTest(python=folder):
                self.assertEqual(self.python("nt", rf"C:\{folder}\python.exe"), rf'& "C:\{folder}\python.exe"')
        for folder, path, printed in (("R&D", r"C:\b c\python.exe", r'& "C:\b c\python.exe"'),
                                      ("R&D", r"C:\Python313\python.exe", "C:/Python313/python.exe"),
                                      ("R&D (1)", r"C:\b c\python.exe", r'cmd /c call "C:\b c\python.exe"')):
            with self.subTest(plugin=folder, python=path), mock.patch.object(console, "PLUGIN_ROOT", rf"D:\{folder}\plugin"):
                self.assertEqual(self.python("nt", path), printed)

    def test_one_line_below_the_commands_names_their_shell(self):
        def printed(path, text):
            with mock.patch.object(console.os, "name", "nt"), mock.patch.object(console.sys, "executable", path):
                return console.expand(text)
        hint, below = doctor.pip_hint("core"), "\n        A command that starts with & is for PowerShell. In cmd, leave out this &."
        for text in (hint, f"{hint} first\n  next: {hint}"):
            with self.subTest(commands=text.count("<python>")):
                self.assertTrue(printed(r"C:\R&D\python.exe", text).endswith('/requirements/core.txt"' + below))
                self.assertEqual(printed(r"C:\R&D\python.exe", text).count(below), 1)
                self.assertNotIn("PowerShell", printed(r"C:\b c\python.exe", text))
        self.assertEqual(printed(r"C:\R&D\python.exe", "no command"), "no command")

    def environment(self, folder: Path) -> Path:
        """The interpreter of a new virtual environment whose pip only prints how it was called."""
        venv.create(folder, with_pip=False)
        pip = next(folder.rglob("site-packages")) / "pip"
        pip.mkdir()
        (pip / "__init__.py").write_text("", encoding="utf-8")
        (pip / "__main__.py").write_text("import json, sys\nprint(json.dumps([sys.prefix, *sys.argv[1:]]))\n", encoding="utf-8")
        return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    @staticmethod
    def shells(line: str) -> dict:
        """The line as a user of each shell of this computer pastes it, in cmd without the & of a command for PowerShell."""
        if os.name != "nt":
            return {"sh": ["sh", "-c", line]}
        encoded = base64.b64encode(line.encode("utf-16-le")).decode("ascii")
        return {"cmd": f'cmd /d /s /c "{line.removeprefix("& ")}"',
                **{name: [name, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
                   for name in ("powershell", "pwsh") if shutil.which(name)}}

    def test_the_command_of_doctor_runs_as_it_is_printed(self):
        odd = self.tmp / "p&q"
        (odd / "requirements").mkdir(parents=True)
        (odd / "requirements" / "reason.txt").write_text("", encoding="utf-8")
        for name, plugin in (("plain", ROOT), ("plain", odd), ("b c (x86) & d's", ROOT), ("b c (x86) & d's", odd), ("R&D(x),y=z^1", ROOT)):
            python = self.tmp / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not python.exists():
                self.environment(self.tmp / name)
            with mock.patch.object(sys, "executable", str(python)), mock.patch.object(doctor, "_have_pg8000", return_value=False), \
                    mock.patch.object(console, "PLUGIN_ROOT", plugin), \
                    mock.patch.object(doctor, "probe_module", lambda *_a, **_k: (False, {}, doctor.pip_hint("reason"))):
                _code, text = self.sxc("doctor", "--require", "core,reason", "--out", self.tmp / "out")
            shells = self.shells(self.next_step(text) + " --dry-run")
            self.assertGreaterEqual(len(shells), 2 if os.name == "nt" else 1)
            self.assertEqual("is for PowerShell" in text, self.next_step(text).startswith("& "), text)
            for shell, command in shells.items():
                with self.subTest(folder=name, plugin=plugin.name, shell=shell):
                    run = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
                    self.assertEqual(run.returncode, 0, run.stderr[-400:])
                    prefix, *arguments = json.loads(run.stdout)
                    self.assertEqual(Path(prefix).resolve(), (self.tmp / name).resolve())
                    self.assertEqual(arguments[:2] + arguments[3:], ["install", "-r", "--dry-run"])
                    self.assertEqual(Path(arguments[2]).resolve(), plugin / "requirements" / "reason.txt")

    def test_doctor_names_the_file_that_holds_every_missing_package(self):
        def step(require, *missing):
            def probe(name, *_a, **_k):
                return name not in missing, {}, doctor.pip_hint("reason") if name in missing else ""
            ready = mock.Mock(return_value=(True, {}, ""))
            with mock.patch.object(doctor, "_have_pg8000", return_value="pg8000" not in missing), \
                    mock.patch.multiple(doctor, probe_module=probe, probe_java=ready):
                return doctor.run(None, mock.Mock(require=require, maturity=False, coverage=False), self.tmp).next_safe_action

        core, reason = doctor.pip_hint("core"), doctor.pip_hint("reason")
        self.assertEqual(step(["core", "reason"], "pg8000", "owlready2", "pyshacl"), reason)
        self.assertEqual(step(["core", "reason"], "pg8000", "pyshacl"), reason)
        self.assertEqual(step(["core", "reason"], "pg8000"), core)
        self.assertEqual(step(["core"], "pg8000", "owlready2", "pyshacl"), core, "nobody asked for the reason stage")
        self.assertIn("-r core.txt", (ROOT / "requirements" / "reason.txt").read_text(encoding="utf-8").splitlines())

    def test_a_stage_without_its_package_ends_with_the_command_that_installs_it(self):
        grain, plan = EXAMPLES / "grain", EXAMPLES / "plan-compare" / "integer-index.json"
        structure = EXAMPLES / "sql-structure"
        dsn = "postgresql://nobody@127.0.0.1:1/none?connect_timeout=1"
        out = self.tmp / "out"
        for argv, packages, name, exit_code in (
                (["grain", "--config", grain / "crosscheck.toml", "--spec", grain / "contract.json"], ("pg8000", "pg8000.native"), "core",
                 EXIT_ENV),
                (["plan-compare", "--spec", plan], ("pg8000", "pg8000.native"), "core", 1),
                (["sql-structure", "--sql", structure / "half-open.sql", "--expect", structure / "half-open.expect.json"], ("pglast",),
                 "sql-structure", EXIT_ENV),
                (SEARCH, ("z3",), "witness", 1), ([*SEARCH, *self.audit()], ("z3",), "witness", 1)):
            with self.subTest(stage=argv[0], argv=len(argv)), without(*packages):
                code, text = self.sxc(*argv, "--out", out, SXC_PG_DSN=dsn, SXC_TEST_ADMIN_DSN=dsn)
                self.assertEqual(code, exit_code, text)
                self.assertTrue(self.next_step(text).endswith(f"then rerun {argv[0]}: {installs(name)}"), text)
                self.assertNotRegex(text, "<python>|<plugin>")
                self.assertTrue((ROOT / "requirements" / f"{name}.txt").is_file())
                result = out / argv[0].replace("-", "_") / "result.json"
                stored = json.loads(result.read_text(encoding="utf-8"))["next_safe_action"]
                self.assertTrue(stored.endswith(f'<python> -m pip install -r "<plugin>/requirements/{name}.txt"'), stored)

    def audit(self) -> list[str]:
        """The options of a constraint audit that relaxes one rule of the example's profile."""
        profile = (CASES / "witness-constraints.json").read_bytes()
        manifest = {"version": 1, "constraints_sha256": hashlib.sha256(profile).hexdigest(), "relax": ["/checks/0"],
                    "provenance": [{"rule": rule, "source": "observed"} for rule in ("/tables/items/primary_key", "/checks/0")]}
        (self.tmp / "audit.json").write_text(json.dumps(manifest), encoding="utf-8")
        return ["--constraint-audit", str(self.tmp / "audit.json")]

    def test_other_ends_of_these_stages_keep_their_next_step(self):
        """A search that ran, or that stopped for another reason than the missing solver, does not ask for a package."""
        for reason in ("solver_timeout", "space_exhausted", "unsatisfiable"):
            for argv in (SEARCH, [*SEARCH, *self.audit()]):
                with self.subTest(reason=reason, argv=len(argv)), \
                        mock.patch.object(witness, "generate", return_value=witness.Generation((), reason, 1)):
                    code, text = self.sxc(*argv, "--out", self.tmp / "out")
                    self.assertEqual(code, 1, text)
                    self.assertNotIn("pip install", text)

    def test_the_optional_engines_of_reason_name_the_requirements_file(self):
        cfg = config.load(pgfixture.DEMO_CONFIG)
        res = Result("reason")
        with mock.patch.object(pyshacl_gold, "available", return_value=False):
            stage_reason._shacl_gold(None, cfg, "", [], res)
        with mock.patch.object(stage_reason.importlib.util, "find_spec", return_value=None):
            stage_reason._astrea(cfg, None, {}, res)
        with mock.patch.object(owlrl, "available", return_value=False), \
                mock.patch.object(owl_profile, "route", return_value={"owlrl_applicable": True}):
            stage_reason._owlrl_check(cfg, None, res)
        lines = [line for line in res.not_proven if "not installed here" in line]
        self.assertEqual([line.split(" did not run")[0] for line in lines], ["shacl:gold", "shacl:astrea", "owl:owlrl"])
        for line in lines:
            self.assertTrue(line.endswith(": requirements/reason.txt)"), line)


class Seen(Exception):
    """The command line as the parser of a stage got it."""


class OneFolderTest(ConsoleCase):
    def test_every_stage_gets_the_absolute_folder(self):
        target = str(self.tmp / "x")

        def parse(_parser, argv=None, *_a):
            raise Seen(argv)

        for stage in sxc.STAGES:
            for given, wanted in ((["--out", "../x"], ["--out", target]), (["--out=../x"], [f"--out={target}"]),
                                  (["--out", target], ["--out", target])):
                with self.subTest(stage=stage, given=given), mock.patch("argparse.ArgumentParser.parse_args", parse), \
                        mock.patch("semantic_crosscheck.bounded_diagnostics.cli", lambda argv, *_a: parse(None, argv)), \
                        mock.patch("semantic_crosscheck.sql_structure.cli", lambda argv, *_a: parse(None, argv)), \
                        mock.patch("semantic_crosscheck.semantic_preflight.cli", lambda argv, *_a: parse(None, argv)), \
                        mock.patch("semantic_crosscheck.okf.cli", lambda argv, *_a: parse(None, argv)):
                    with self.assertRaises(Seen) as seen:
                        sxc.main([stage, *given, "--quiet"])
                    self.assertEqual(seen.exception.args[0], [stage, *wanted, "--quiet"])

    def test_only_the_value_of_out_changes(self):
        here = str(self.work)
        for argv, wanted in ((["build", "--ou", "."], ["build", "--ou", here]), (["build", "--o=."], ["build", f"--o={here}"]),
                             (["build", "--out", "--quiet"], ["build", "--out", "--quiet"]), (["build", "--out"], ["build", "--out"]),
                             (["build", "--out", ""], ["build", "--out", ""]), (["build", "--out="], ["build", "--out="]),
                             (["universes", "--out-root", "../x"], ["universes", "--out-root", "../x"]),
                             (["build", "--config", "../c.toml"], ["build", "--config", "../c.toml"]),
                             (["build", "--", "--out", "../x"], ["build", "--", "--out", "../x"])):
            with self.subTest(argv=argv):
                self.assertEqual(sxc._absolute_out(argv), wanted)

    def test_stages_that_refuse_a_path_with_dots_take_it_like_the_absolute_path(self):
        (self.work / "pairs.tsv").write_text(
            "subject_id\tpredicate_id\tobject_id\tmapping_justification\n"
            "a:1\tskos:exactMatch\tb:1\tsemapv:ManualMappingCuration\n", encoding="utf-8", newline="\n")
        for argv in (MAPPING, ["sssom", "--mappings", str(self.work / "pairs.tsv")], BOUNDARY):
            stage = argv[0].replace("-", "_")
            seen = {}
            for name, out in (("absolute", ["--out", str(self.tmp / "absolute")]), ("dots", ["--out", "../dots"]),
                              ("equals", ["--out=../equals"])):
                code, text = self.sxc(*argv, *out)
                result = self.tmp / name / stage / "result.json"
                self.assertIn(f"  -> {result}\n", text)
                stored = json.loads(result.read_text(encoding="utf-8"))
                seen[name] = (code, text.replace(str(self.tmp / name), "OUT"), stored["status"], stored["checks"])
            with self.subTest(stage=stage):
                self.assertEqual(seen["absolute"][0], 0, seen["absolute"])
                self.assertEqual(seen["dots"], seen["absolute"])
                self.assertEqual(seen["equals"], seen["absolute"])

    def test_a_log_behind_a_link_is_a_configuration_error_that_names_the_option(self):
        link = self.link("link")
        (self.tmp / "real" / "cube").mkdir()
        cube_run.start_log(self.tmp / "real" / "cube" / "server.log")
        self.assertEqual((self.tmp / "real" / "cube" / "server.log").read_bytes(), b"")
        with self.assertRaises(StageError) as refused:
            cube_run.start_log(link / "cube" / "server.log")
        self.assertEqual(refused.exception.exit_code, EXIT_CONFIG)
        self.assertRegex(str(refused.exception), "^--out: ")

    def test_a_report_behind_a_link_names_the_option_and_an_input_behind_one_does_not(self):
        real, link, out, own = self.tmp / "real", self.link("link"), self.tmp / "out", self.tmp / "own"
        own.mkdir()
        report = self.link("own/report")
        for name, text in (("crosscheck.toml", CONFIG), ("stock.sql", STOCK_SQL), ("lock.json", "{}")):
            (real / name).write_text(text, encoding="utf-8", newline="\n")
        written = sorted(real.rglob("*"))
        output = "message=--out: report writes nothing through a symbolic link or a junction; give the real path of the folder\n"
        inside = "message=--out: its folder report is a symbolic link or a junction; remove that link or give another folder\n"
        inputs = "message=report: crosscheck.toml, the lock of --spec-lock or a file of [semantic_preflight] is missing or a link, "
        for name, config_file, folder, more, message in (
                ("the folder", real, link, (), output), ("a new folder", real, link / "x", (), output),
                ("only its folder report", real, own, (), inside),
                ("the lock", real, out, ("--spec-lock", link / "lock.json"), inputs), ("the configuration", link, out, (), inputs)):
            with self.subTest(link=name):
                code, text = self.sxc("report", "--config", config_file / "crosscheck.toml", "--out", folder, *more)
                self.assertEqual(code, EXIT_CONFIG, text)
                self.assertIn(message, text)
                self.assertEqual((sorted(real.rglob("*")), out.exists(), [*own.iterdir()]), (written, False, [report]))


class ProgressTest(VerifyRun):
    """V4 starts Cube once per mutant and is the slowest part of verify."""

    def _run_mutants(self, *args, **kwargs):
        with mock.patch.object(mutate, "witness", return_value=1):
            return RUN_MUTANTS(*args, **kwargs)

    def run_verify(self, stderr=None, **options):
        """(stdout, stderr, the ids of the V4 checks) of one run."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stderr", stderr or err):
            result = self.verify(**options)
        return out.getvalue(), err.getvalue(), [c.id for c in result.checks if c.id.startswith("v4:")]

    def test_every_mutant_has_a_line_on_stderr_and_none_with_quiet(self):
        stdout, stderr, checks = self.run_verify(quiet=False)
        self.assertEqual(len(checks), 14)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr.splitlines(), [f"V4 {i}/14 {cid.removeprefix('v4:')}" for i, cid in enumerate(checks, 1)])
        self.assertEqual(stderr.splitlines()[9], "V4 10/14 measure_agg_to_max:on_hand")
        for options in ({"quiet": True}, {}, {"quiet": False, "only": ["v1", "v2", "v3"]}):
            with self.subTest(options=options):
                self.assertEqual(self.run_verify(**options)[:2], ("", ""))

    def test_a_run_whose_stderr_nobody_reads_judges_the_same_mutants(self):
        checks = self.run_verify(quiet=False)[2]
        closed = io.StringIO()
        closed.close()
        for name, stderr in (("the reader is gone", mock.Mock(write=mock.Mock(side_effect=BrokenPipeError))), ("closed", closed),
                             ("none", mock.Mock(spec=[]))):
            with self.subTest(stderr=name):
                self.assertEqual(self.run_verify(stderr, quiet=False), ("", "", checks))


@unittest.skipUnless(pgfixture.available() and shutil.which("node") and cube_run.installed(cube_run.cube_home()),
                     "needs SXC_TEST_ADMIN_DSN, node on PATH and an installed Cube adapter (SXC_CUBE_HOME)")
class RealStagesPgTest(ConsoleCase):
    """The stages that start Cube."""

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_console_output", "clean").setup()
        cls.addClassCleanup(cls.fx.teardown)
        cls.environment = {name: os.environ[name] for name in ("SXC_PG_DSN", "SXC_CUBE_HOME") if name in os.environ}

    def test_cube_and_verify_take_a_path_with_dots_like_the_absolute_path(self):
        (self.work / "crosscheck.toml").write_text(CONFIG, encoding="utf-8", newline="\n")
        (self.work / "stock.sql").write_text(STOCK_SQL, encoding="utf-8", newline="\n")
        seen = {}
        for name, out in (("dots", "../dots"), ("absolute", str(self.tmp / "absolute"))):
            for argv in (["build"], ["cube"], ["verify", "--only", "v1"]):
                code, text = self.sxc(*argv, "--out", out, **self.environment)
                self.assertIn(f"  -> {self.tmp / name / argv[0] / 'result.json'}\n", text)
                checks = json.loads((self.tmp / name / argv[0] / "result.json").read_text(encoding="utf-8"))["checks"]
                seen[name, argv[0]] = code, re.sub(r"\S*result\.json", "", text), [(c["id"], c["status"]) for c in checks]
        for stage in ("build", "cube", "verify"):
            with self.subTest(stage=stage):
                self.assertEqual(seen["dots", stage], seen["absolute", stage])
        self.assertEqual((seen["dots", "build"][0], seen["dots", "cube"][0]), (0, 0), seen)
        self.assertIn(("v1:stock", "pass"), seen["dots", "verify"][2])
        with self.subTest(stage="cube behind a link"):
            code, text = self.sxc("cube", "--out", self.link("link") / "x", **self.environment)
            self.assertEqual(code, EXIT_CONFIG, text)
            self.assertIn("message=--out: server.log is not written through", text)
            self.assertNotIn("unexpected", text)

    def test_verify_writes_its_progress_line_while_the_mutant_is_judged(self):
        (self.work / "crosscheck.toml").write_text(CONFIG, encoding="utf-8", newline="\n")
        (self.work / "stock.sql").write_text(STOCK_SQL, encoding="utf-8", newline="\n")
        for argv in (["build"], ["cube"]):
            code, text = self.sxc(*argv, "--out", "out", **self.environment)
            self.assertEqual(code, 0, text)
        result = self.work / "out" / "verify" / "result.json"
        with subprocess.Popen([sys.executable, str(SCRIPT), "verify", "--only", "v4", "--out", "out"], cwd=self.work, text=True,
                              encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.PIPE) as run:
            self.addCleanup(run.kill)
            line = run.stderr.readline()
            finished = run.poll(), result.exists()
            stdout, _stderr = run.communicate(timeout=300)
        self.assertEqual((line, finished), ("V4 1/1 measure_agg_to_max:on_hand\n", (None, False)), stdout)
        self.assertTrue(result.is_file())
        self.assertNotIn("V4 1/1", stdout)
        code, text = self.sxc("verify", "--only", "v4", "--out", "out", "--quiet", **self.environment)
        self.assertEqual((code, text.count("\n")), (run.returncode, 1), text)


if __name__ == "__main__":
    unittest.main()
