"""What a stage says when it stops before its checks: the option, table, file argument or variable to look at, by name.

Both sides: a call that a stage cannot use stops with exit 2 (3 for a missing database) and names the place; the same call
without the mistake runs as before. What was typed and what a file holds never comes back, and the result file is named on
the console exactly when it was written.
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pgfixture
import sxc
from semantic_crosscheck import astra_spec, okf, stops
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_ENV, Result, StageError

ROOT = Path(__file__).resolve().parents[1]
DEMO = str(pgfixture.DEMO_CONFIG)
EXAMPLES = ROOT / "examples"
CANARY = "private-canary-2718"
NO_SERVER = f"postgresql://nobody:{CANARY}@127.0.0.1:1/none?connect_timeout=1"
REFUSE_CONFIG = sorted({*sxc._STANDALONE_NO_CFG, "sql-structure"})
OPTIONAL_CONFIG = ("doctor", "self-audit", "cube-install")
SPARE = """
[decisions.unit]
label = "unit of the quantity"
rationale = "both options are used in the plant"
[decisions.unit.options.piece]
[decisions.unit.options.box]
[universes.base]
decisions = { unit = "piece" }
"""


def command(stage):
    return stops.command(sxc.parser(), stage)


def needed(stage, option=None):
    """Arguments for everything that the stage's parser demands, with `option` where it has the choice; the files do not
    exist."""
    argv, options = [], command(stage)
    if stage in sxc.NEEDS_CONFIG:
        argv += ["--config", DEMO]
    for action in options._actions:
        if not action.option_strings and action.nargs is None:
            argv.append(action.choices[0])
        elif action.required:
            argv += [action.option_strings[0], action.choices[0] if action.choices else "input.json"]
    for group in options._mutually_exclusive_groups:
        if group.required:
            names = [action.option_strings[0] for action in group._group_actions]
            argv += [option if option in names else names[0], "input.json"]
    if stage == "sql-structure":
        if option == "--schema":
            argv += ["--audit"]
        elif option != "--expect":
            argv += ["--expect", "input.json"]
    return argv


class StopCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.cwd = Path(folder.name).resolve()                 # on macOS the folder is reached through a link
        self.out = self.cwd / "out"
        os.chdir(self.cwd)
        plain = {k: v for k, v in os.environ.items() if not k.startswith("SXC_")}
        environment = patch.dict(os.environ, plain, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def file(self, name, text):
        (self.cwd / name).write_text(text, encoding="utf-8", newline="\n")
        return str(self.cwd / name)

    def demo(self, more=""):
        """The path of a copy of the demo's configuration with its gold files, and with `more` at the end."""
        (self.cwd / "gold").mkdir(exist_ok=True)
        for sql in (Path(DEMO).parent / "gold").glob("*.sql"):
            (self.cwd / "gold" / sql.name).write_bytes(sql.read_bytes())
        return self.file("crosscheck.toml", Path(DEMO).read_text(encoding="utf-8") + more)

    def stage(self, *argv, **environment):
        """(exit code, console, the next step) of one call, after the rules that hold for every call."""
        stage, console = argv[0], io.StringIO()
        with patch.dict(os.environ, environment), contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
            try:
                code = sxc.main([*map(str, argv), "--out", str(self.out)])
            except SystemExit as error:
                code = error.code
        text = console.getvalue()
        result = self.out / stage.replace("-", "_") / "result.json"
        self.assertEqual(text.count(f"  -> {result}\n"), int(result.is_file()), text)
        if "the message names" in text or "named in the message" in text:
            self.assertIn("  message=", text)
        step = next((line for line in reversed(text.splitlines()) if line.startswith("  next: ")), "")
        self.assertLessEqual(set(stops._OPTION.findall(step)), {*stops._own(command(stage)), *stops.FROM_CONFIG}, step)
        if result.is_file():
            result.unlink()   # the next call of the same test starts without it
        return code, text, step


class RefusedOptionTest(StopCase):
    def test_every_stage_without_a_configuration_refuses_config_and_universe_by_name(self):
        self.assertEqual(len(REFUSE_CONFIG), 16)
        for stage in REFUSE_CONFIG:
            for option, value in (("--config", DEMO), ("--universe", "base")):
                for argv in ([], needed(stage)):   # also when argparse would stop at a missing argument first
                    with self.subTest(stage=stage, option=option, argv=argv):
                        code, _text, step = self.stage(stage, *argv, option, value)
                        self.assertEqual(code, 2)
                        self.assertEqual(step, f"  next: {option}: {stage} reads no crosscheck.toml. Leave it out, then "
                                               f"rerun {stage}")

    def test_help_offers_universe_only_where_a_configuration_is_loaded(self):
        without = {*REFUSE_CONFIG, "okf", "measure-oracle", "semantic-preflight", "check-model", "change-audit"}
        for stage in sxc.STAGES:
            with self.subTest(stage=stage):
                self.assertEqual("--universe" in stops._own(command(stage)), stage not in without)

    def test_the_same_calls_without_these_options_do_not_mention_them(self):
        for stage in REFUSE_CONFIG:
            with self.subTest(stage=stage):
                _code, text, step = self.stage(stage, *needed(stage))
                self.assertNotIn("--config", text)
                self.assertNotIn("--universe", text)
                self.assertNotIn("reads no crosscheck.toml", step)

    def test_a_valid_call_that_ignored_universe_now_stops(self):
        for argv in (["boundary-schema", "--spec", EXAMPLES / "boundary-schema" / "integer.json"], ["knowledge-evolution"]):
            with self.subTest(stage=argv[0]):
                self.assertEqual(self.stage(*argv)[0], 0)
                code, text, _step = self.stage(*argv, "--universe", "nosuch")
                self.assertEqual(code, 2)
                self.assertIn("option=--universe", text)
                self.assertNotIn("nosuch", text)

    def test_universe_without_a_configuration_stops_where_a_configuration_is_optional(self):
        for stage in OPTIONAL_CONFIG:
            with self.subTest(stage=stage):
                code, text, _step = self.stage(stage, "--universe", "base")
                self.assertEqual(code, 2)
                self.assertIn("--universe selects a [universes.<id>] table of crosscheck.toml", text)
                self.assertIn("pass --config PATH or leave --universe out", text)

    def test_universe_with_a_configuration_selects_as_before_and_names_an_unknown_id(self):
        path = self.demo(SPARE)
        for argv in (["census", "--config", path, "--root", self.cwd], ["self-audit", "--config", path, "--shacl-preflight"]):
            with self.subTest(stage=argv[0]):
                code, text, _step = self.stage(*argv, "--universe", "base")
                self.assertNotEqual(code, 2, text)
                code, text, step = self.stage(*argv, "--universe", CANARY)
                self.assertEqual(code, 2)
                self.assertTrue(step.startswith("  next: --universe: crosscheck.toml has no [universes.<id>] table for this "
                                                "id."), text)
                self.assertNotIn(CANARY, text)
        # a stage that prints its message names the id there, and the next step still points at the option
        code, text, step = self.stage("build", "--config", path, "--universe", "nosuch")
        self.assertEqual(code, 2)
        self.assertIn("unknown universe 'nosuch'", text)
        self.assertTrue(step.startswith("  next: --universe: "), text)

    def test_stages_with_a_configuration_but_without_universe_say_so(self):
        for stage in ("okf", "measure-oracle", "semantic-preflight"):
            with self.subTest(stage=stage):
                code, _text, step = self.stage(stage, *needed(stage), "--universe", "base")
                self.assertEqual((code, step), (2, f"  next: --universe: {stage} does not take this option. Leave it out, "
                                                   f"then rerun {stage}"))


class NamedInputTest(StopCase):
    # Options whose missing file does not end the call, or ends it later than something else that the call lacks.
    REPORTED_ELSEWHERE = {
        ("claims", "--lock"),               # the demo configures no claims, so nothing reads the lock
        ("contracts", "--check"), ("contracts", "--move"),   # a failing check says that the lock file is missing
        ("guardrail", "--commit"),          # only `guardrail receipt` reads it
        ("report", "--spec-lock"), ("report", "--guardrail-check"), ("report", "--challenge-check"),   # failing checks
        ("universes", "--out-root"),        # the demo configures no universes
        ("verify", "--challenge"),          # stops with its message, see test_verify_overrides
        ("reason", "--jena-home"),          # read with --jena only, after the tables
    }

    def test_a_missing_input_file_is_named_by_its_option(self):
        seen = set()
        for stage in sorted(set(sxc.STAGES) - {"cube-replay", "tlp"}):
            for option, action in stops._own(command(stage)).items():
                if action.metavar not in stops.PATHS or option in stops.NOT_READ or option == "--config":
                    continue
                if (stage, option) in self.REPORTED_ELSEWHERE:
                    seen.add((stage, option))
                    continue
                argv = needed(stage, option)
                if option not in argv:
                    argv += [option, f"{CANARY}.json"]
                with self.subTest(stage=stage, option=option):
                    code, text, step = self.stage(stage, *argv)
                    self.assertIn(code, (1, 2, 3), text)
                    self.assertIn(option, step, text)
                    self.assertIn("there is no such file or directory", step)
                    self.assertNotIn(CANARY, step)
                    if stage in sxc.DIAGNOSTIC_STAGES:
                        self.assertNotIn(CANARY, text)
        self.assertEqual(seen, self.REPORTED_ELSEWHERE, "an exception that no option needs")

    def test_the_official_suite_says_whether_its_folder_or_its_package_is_missing(self):
        suite = self.cwd / "data-shapes"
        (suite / "shacl12-test-suite" / "tests").mkdir(parents=True)
        (suite / "shacl12-test-suite" / "tests" / "manifest.ttl").write_text("", encoding="utf-8")
        with patch.dict(sys.modules, {"pyoxigraph": None}):
            code, text, step = self.stage("shacl-corpus", "--shacl12-suite", "gone")
            self.assertEqual(code, 3, text)
            self.assertIn("--shacl12-suite", step)
            self.assertIn("there is no such file or directory", step)
            code, text, step = self.stage("shacl-corpus", "--shacl12-suite", suite)
            self.assertEqual(code, 3, text)
            self.assertIn("requires pyoxigraph (requirements/reason.txt)", text)
            self.assertNotIn("ModuleNotFoundError", text)

    def test_replay_files_are_named_too(self):
        operator = command("cube-replay")._option_string_actions["--mutation-operator"].choices[0]
        for argv in (["tlp", "--spec", EXAMPLES / "tlp" / "count-nullable.json", "--replay", "gone.json"],
                     ["cube-replay", "--mutation-operator", operator, "--allow-scratch-schema", "--replay", "gone.json"]):
            with self.subTest(stage=argv[0]):
                code, text, step = self.stage(*argv)
                self.assertEqual(code, 2)
                self.assertTrue(step.startswith("  next: --replay: there is no such file or directory."), text)

    def test_a_missing_required_option_is_named_and_a_present_one_is_not(self):
        for argv, missing in ((["grain", "--config", DEMO], "--spec"), (["impact", "--config", DEMO], "--config-new"),
                              (["sql-structure", "--sql", "a.sql"], "--expect"), (["sql-structure"], "--sql, --expect"),
                              (["semantic-preflight", "--config", DEMO, "--plan", "p.json"], "--contract"),
                              (["guardrail", "receipt", "--config", DEMO], "--commit"),
                              (["okf", "--config", DEMO], "--export, --import-preview"),
                              (["okf", "--config", DEMO, "--export", "bundle"], "--export")):
            with self.subTest(argv=argv):
                code, text, step = self.stage(*argv)
                self.assertEqual(code, 2)
                self.assertTrue(step.startswith(f"  next: {missing}"), text)
                self.assertIn(f"option={missing}", text)

    def test_a_configuration_that_is_missing_or_refused_is_named(self):
        broken = self.file("broken.toml", Path(DEMO).read_text(encoding="utf-8").replace('agg = "sum"', 'agg = "avg"'))
        no_toml = self.file("no.toml", f"{CANARY} = [")
        spec = self.file("spec.json", "{}")
        for stage, *argv in (["grain", "--spec", spec], ["census", "--root", self.cwd]):
            with self.subTest(stage=stage):
                code, _text, step = self.stage(stage, *argv)
                self.assertEqual((code, step), (2, "  next: --config: there is no crosscheck.toml in this directory. Pass "
                                                   f"--config PATH, then rerun {stage}"))
                _code, _text, step = self.stage(stage, *argv, "--config", f"{CANARY}.toml")
                self.assertTrue(step.startswith("  next: --config: there is no such file or directory."), step)
                self.assertNotIn(CANARY, _text)
                _code, text, step = self.stage(stage, *argv, "--config", broken)
                self.assertIn("ERROR   stage  [measures.firm_open]  reason=invalid_diagnostic_inputs", text)
                self.assertTrue(step.startswith("  next: [measures.firm_open] in crosscheck.toml is refused: doctor with the "
                                                "same --config prints why."), step)
                _code, text, step = self.stage(stage, *argv, "--config", no_toml)
                self.assertTrue(step.startswith("  next: --config: crosscheck.toml cannot be read;"), step)
                self.assertNotIn(CANARY, text)

    def test_the_challenge_table_is_named_when_it_is_missing_and_its_file_when_that_is_missing(self):
        code, text, step = self.stage("challenge", "verify", "--config", DEMO)
        self.assertEqual(code, 2)
        self.assertIn("reason=invalid_diagnostic_inputs table=[challenge]", text)
        self.assertIn("[challenge] (spec and sha256) is not configured in crosscheck.toml", step)
        configured = self.demo(f'\n[challenge]\nspec = "{CANARY}.toml"\nsha256 = "{"0" * 64}"\n')
        code, text, step = self.stage("challenge", "verify", "--config", configured)
        self.assertEqual(code, 2)
        self.assertIn("  next: [challenge] in crosscheck.toml is refused: spec names a file that does not exist.", step)
        self.assertNotIn(CANARY, text)

    def test_a_file_in_place_of_the_output_directory_is_named(self):
        self.file("taken", "x")
        self.out = self.cwd / "taken"
        code, text, step = self.stage("grain", "--config", DEMO, "--spec", self.file("spec.json", "{}"))
        self.assertEqual(code, 2)
        self.assertIn("option=--out", text)
        self.assertIn("--out: a file stands where the output directory belongs", step)

    def test_a_result_without_a_verdict_keeps_the_next_step_of_a_stage_that_was_not_configured(self):
        for argv, reason in ((["claims", "--config", DEMO, "--lock", "gone.json"], "no_claims"),
                             (["universes", "--config", DEMO, "--out-root", "gone"], "no_universes"),
                             (["expect", "--config", DEMO], "no_cases")):
            with self.subTest(stage=argv[0]):
                code, text, step = self.stage(*argv)
                self.assertEqual(code, 1)
                self.assertIn(f"reason={reason}", text)
                self.assertNotIn("no such file", text)
                self.assertNotIn("is not set", text)
        self.assertTrue(step.startswith("  next: add [[gold.expect]] cases"), step)


class NamedDatabaseTest(StopCase):
    def test_a_variable_that_is_not_set_is_named(self):
        example = EXAMPLES / "grain"
        operator = command("cube-replay")._option_string_actions["--mutation-operator"].choices[0]
        plan = next((EXAMPLES / "plan-compare").glob("*.json"))
        for variable, *argv in (
                ("SXC_PG_DSN", "grain", "--config", example / "crosscheck.toml", "--spec", example / "contract.json"),
                ("SXC_CUBE_REPLAY_DSN", "cube-replay", "--mutation-operator", operator, "--allow-scratch-schema"),
                ("SXC_TLP_DSN", "tlp", "--spec", EXAMPLES / "tlp" / "count-nullable.json"),
                ("SXC_TEST_ADMIN_DSN", "plan-compare", "--spec", plan)):
            stage = argv[0]
            with self.subTest(stage=stage):
                code, text, step = self.stage(*argv)
                self.assertIn(code, (1, 3))
                self.assertEqual(step, f"  next: {variable} is not set. Set it to the connection string of the database for "
                                       f"{stage}, then rerun {stage}", text)
                if stage != "grain":   # a name of the user's own is not repeated, and no connection string either
                    _code, text, step = self.stage(*argv, "--dsn-env", CANARY.replace("-", "_"))
                    self.assertTrue(step.startswith("  next: the variable of --dsn-env is not set."), text)
                    self.assertNotIn(CANARY.replace("-", "_"), text)
                    code, text, _step = self.stage(*argv, "--dsn-env", NO_SERVER)
                    self.assertEqual(code, 2)
                    self.assertNotIn(CANARY, text)
                    if stage != "cube-replay":
                        self.assertIn("--dsn-env takes the name of an environment variable", text)
                # a variable that is set is never called unset
                _code, text, step = self.stage(*argv, **{variable: NO_SERVER})
                self.assertNotIn("is not set", text)
                self.assertNotIn(CANARY, text)
                if stage != "cube-replay":   # its reason also stands for a missing Cube or Node.js
                    self.assertTrue(step.startswith(f"  next: {variable}: its database could not be used."), text)

    def test_a_stage_that_prints_its_own_error_text_names_the_variable_too(self):
        self.demo()
        for stage in ("build", "cube"):
            with self.subTest(stage=stage):
                code, text, step = self.stage(stage, "--config", "crosscheck.toml")
                self.assertEqual(code, 3)
                self.assertEqual(step, "  next: SXC_PG_DSN is not set. Set it to the connection string of the database for "
                                       f"{stage}, then rerun {stage}", text)
                _code, text, step = self.stage(stage, "--config", "crosscheck.toml", SXC_PG_DSN=NO_SERVER)
                self.assertNotIn("is not set", text)
                self.assertNotIn(CANARY, text)

    def test_a_missing_driver_is_not_reported_as_a_server_that_does_not_answer(self):
        example = EXAMPLES / "grain"
        argv = ["grain", "--config", example / "crosscheck.toml", "--spec", example / "contract.json"]
        with patch.dict("sys.modules", {"pg8000": None, "pg8000.native": None}):
            code, text, step = self.stage(*argv, SXC_PG_DSN=NO_SERVER)
        self.assertEqual(code, 3)
        self.assertIn("python package pg8000 is missing", step)
        self.assertNotIn("its database could not be used", text)


class NothingTypedComesBackTest(StopCase):
    def test_an_option_that_the_stage_does_not_have_lists_the_options_it_has(self):
        for stage in sorted({*sxc.DIAGNOSTIC_STAGES, "sql-structure"}):
            with self.subTest(stage=stage):
                code, text, step = self.stage(stage, *needed(stage), f"--nonsense={CANARY}")
                self.assertEqual(code, 2)
                self.assertNotIn(CANARY, text)
                self.assertNotIn("nonsense", text)
                self.assertTrue(step.startswith(f"  next: {stage} has these options: "), text)
                for name in stops._own(command(stage)):
                    if name not in stops.FROM_CONFIG:
                        self.assertIn(name, step)

    def test_a_value_of_the_wrong_kind_names_the_option_and_what_it_takes(self):
        for argv, says in ((["grain", "--config", DEMO, "--spec", "s.json", "--max-rows", CANARY], "--max-rows: takes a whole number"),
                           (["robot", "--config", DEMO, "--other-config", DEMO, "--profile", CANARY],
                            "--profile: takes one of auto, EL, QL, RL, DL"),
                           (["guardrail", CANARY, "--config", DEMO], "commit|receipt: takes one of commit, receipt"),
                           (["pgvector-defaults", "--show", "s.json", "--min-mean-recall", CANARY], "--min-mean-recall: takes a number"),
                           (["sql-structure", "--sql", "a.sql", "--sql", CANARY, "--expect", "e.json"], "--sql: given more than once"),
                           (["sssom", "--mappings", "a.tsv", "--mappings", CANARY], "--mappings: given more than once"),
                           (["okf", "--config", DEMO, "--export", CANARY, "--import-preview", CANARY],
                            "--import-preview, --export: only one of them at a time")):
            with self.subTest(argv=argv[0]):
                code, text, step = self.stage(*argv)
                self.assertEqual(code, 2)
                self.assertTrue(step.startswith(f"  next: {says}"), text)
                self.assertNotIn(CANARY, text)

    def test_quiet_prints_one_line(self):
        for argv in (["grain", "--config", DEMO, "--spec", "gone.json"], ["sql-structure", "--sql", "a.sql"],
                     ["semantic-preflight", "--config", DEMO, "--contract", "c", "--plan", "p"], ["plan-compare", "--spec", "gone"],
                     ["okf", "--config", DEMO, "--export", "bundle"], ["build", "--config", "gone.toml"]):
            with self.subTest(stage=argv[0]):
                code, text, step = self.stage(*argv, "--quiet")
                self.assertEqual((code, step, text.count("\n")), (2, "", 1), text)


class OkfPlaceTest(StopCase):
    def test_a_selection_that_does_not_fit_is_named(self):
        (self.cwd / "taken").mkdir()
        for argv, option in ((["--export", "bundle", "--select", CANARY], "--select"),
                             (["--export", "taken", "--select", "q01_explosion"], "--export"),
                             (["--import-preview", "taken"], "--import-preview")):
            with self.subTest(argv=argv):
                code, text, step = self.stage("okf", "--config", DEMO, *argv)
                self.assertIn(code, (1, 2))
                self.assertTrue(step.startswith(f"  next: {option}: "), text)
                self.assertNotIn(CANARY, text)

    def test_the_places_are_reason_codes_and_options_of_the_stage(self):
        source = Path(okf.__file__).read_text(encoding="utf-8")
        for reason, (option, why) in okf._PLACES.items():
            self.assertIn(f"_Issue('{reason}'", source)
            self.assertIn(option, stops._own(command("okf")))
            self.assertNotRegex(why, r"[A-Z<{]")


class LiteralTextTest(unittest.TestCase):
    """A text of the engine is repeated only when it stands in the engine's code word for word."""

    @staticmethod
    def raised(function, *args):
        try:
            function(*args)
        except StageError as error:
            return error
        raise AssertionError("nothing was raised")

    def test_a_literal_of_the_engine_is_repeated(self):
        from types import SimpleNamespace

        from semantic_crosscheck import stage_contracts
        cause = self.raised(stage_contracts.prepare_run, SimpleNamespace(snapshot=None, check=None, move=None), None)
        self.assertEqual(stops._own_words(cause), "pass exactly one of --snapshot, --check, or --move")

    def test_a_text_with_a_value_a_reason_code_and_a_foreign_text_are_not(self):
        cause = self.raised(astra_spec._err, "decisions.unit", f"unknown option {CANARY}")   # not a literal of the engine
        self.assertEqual(stops._own_words(cause), "")

        def foreign():
            raise StageError("grain: a sentence that only this test knows", EXIT_CONFIG)
        self.assertEqual(stops._own_words(self.raised(foreign)), "")
        self.assertEqual(stops._own_words(StageError("grain: database_unavailable", EXIT_ENV)), "")
        self.assertEqual(stops._own_words(ValueError("contracts: pass exactly one of --snapshot, --check, or --move")), "")


class EveryStageFitsTest(unittest.TestCase):
    def test_every_stage_has_a_parser_and_a_document(self):
        for stage in sxc.STAGES:
            with self.subTest(stage=stage):
                self.assertIn("--out", stops._own(command(stage)))
                self.assertTrue((ROOT / stops.document(stage)).is_file())

    def test_every_option_with_a_file_or_a_directory_says_so_in_its_metavar(self):
        words = re.compile(r"\b(file|directory|tarball|FILE|DIR)\b")
        not_a_path = {"--dsn-env", "--hierarchy", "--allowlist-sha256", "--gold-id", "--force", "--artifacts", "--gold",
                      "--config", "--out"}
        for stage in sxc.STAGES:
            for name, action in stops._own(command(stage)).items():
                if action.nargs == 0 or action.choices or action.type is not None or name in not_a_path:
                    continue
                if action.help and words.search(action.help):
                    with self.subTest(stage=stage, option=name):
                        self.assertIn(action.metavar, stops.PATHS)

    def test_the_options_that_are_only_written_exist(self):
        known = {name for stage in sxc.STAGES for name in stops._own(command(stage))}
        self.assertLessEqual(stops.NOT_READ, known)


class AfterRunTest(unittest.TestCase):
    def test_a_result_with_a_verdict_is_left_alone(self):
        for status in ("pass", "fail"):
            result = Result("self_audit")
            result.add("self_audit:x", status, reason="postgresql_unavailable")
            result._stopped_by = StageError("tlp: x", EXIT_ENV)
            args = sxc.parser().parse_args(["self-audit", "--allowlist", "gone.txt"])
            self.assertIsNone(stops.after_run("self-audit", args, result, command("self-audit")))

    def test_the_names_are_in_the_result_file_too_and_typed_values_are_not(self):
        with tempfile.TemporaryDirectory() as folder:
            console, spec = io.StringIO(), Path(folder) / f"{CANARY}.json"
            spec.write_text("{}", encoding="utf-8")
            with contextlib.redirect_stdout(console), contextlib.redirect_stderr(console):
                sxc.main(["grain", "--config", DEMO, "--spec", str(spec), "--out", folder])
            raw = (Path(folder) / "grain" / "result.json").read_text(encoding="utf-8")
        saved = json.loads(raw)
        self.assertEqual(saved["checks"][0]["detail"], {"reason": "invalid_diagnostic_inputs", "option": "--spec"})
        self.assertTrue(saved["next_safe_action"].startswith("--spec: "), raw)
        self.assertNotIn(CANARY, raw)


if __name__ == "__main__":
    unittest.main()
