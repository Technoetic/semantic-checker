"""The stage `ontop`: how it starts Ontop, what it shows of an error, and what a pass does not say.

Why: on 27 December 2026 the stage ended with `Ontop exited with status 1` for every entity on Windows. Ontop reads the
mapping and the properties file as a URI, and `D:\\x` as one with the scheme D. The status alone did not say what was
wrong, and a pass did not say that a wrong table in the configuration is on both sides of the comparison.

No Java and no database: a small program stands in for Ontop. It reads its arguments like Ontop 5.5.0 does (tried with
the real program on Windows) and answers with the keys, or the error text, that the properties file names. The real
program runs in tests/test_v0530_real_oracles.py.
"""

from __future__ import annotations

import contextlib
import datetime
import functools
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
from consoletext import without_result_path
from semantic_crosscheck import ontop, stage_ontop

STAND_IN = r"""
import pathlib, re, sys, time, urllib.parse, urllib.request

arguments = dict(zip(sys.argv[2::2], sys.argv[3::2]))
folder = pathlib.Path(__file__).parent


def local(option):
    given = urllib.parse.urlsplit(arguments[option])
    if given.scheme not in ("", "file"):
        sys.exit("it.unibz.inf.ontop.exception.InvalidOntopConfigurationException: Currently only local files are supported")
    path = pathlib.Path(urllib.request.url2pathname(given.path) if given.scheme else arguments[option])
    if not path.is_file():
        sys.exit("java.lang.IllegalArgumentException: Cannot reach the file: " + arguments[option])
    return path.read_text(encoding="utf-8")


properties = dict(line.split("=", 1) for line in local("-p").splitlines())
if "wait" in properties:
    for _ in range(600):
        with open(folder / "beats.txt", "a") as beats:
            beats.write(".")
        time.sleep(0.1)
if "error" in properties:
    print(properties["error"].replace("|", chr(10)), file=sys.stderr)
    sys.exit(int(properties.get("exit", "0")))
assert "[MappingDeclaration]" in local("-m") and "owl:Class" in pathlib.Path(arguments["-t"]).read_text(encoding="utf-8")
member_of = re.search("a <(.*?)>", pathlib.Path(arguments["-q"]).read_text(encoding="utf-8")).group(1)
rows = ["x", *(member_of + "/" + urllib.parse.quote(key) for key in properties["keys"].split(","))]
pathlib.Path(arguments["-o"]).write_text(chr(10).join(rows) + chr(10), encoding="utf-8")
"""


class Orders:
    """A database whose table sales_order has these keys."""

    def __init__(self, keys):
        self.keys = keys

    def run(self, _sql, **_parameters):
        return [(key,) for key in self.keys]

    def close(self):
        pass


class OntopCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        program = self.tmp / "stand_in.py"
        program.write_text(STAND_IN, encoding="utf-8", newline="\n")
        self.exe = self.tmp / ("ontop.bat" if os.name == "nt" else "ontop")
        self.exe.write_text(f'@"{sys.executable}" "{program}" %*\n' if os.name == "nt"
                            else f'#!/bin/sh\nexec "{sys.executable}" "{program}" "$@"\n', encoding="utf-8")
        self.exe.chmod(0o755)

    def properties(self, name="ontop.properties", **entries) -> Path:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{key}={value}\n" for key, value in entries.items()), encoding="utf-8", newline="\n")
        return path

    def stage(self, properties, table=("SO-1", "SO 2"), entities=("sales_order",)):
        """(exit code, console text without the path of result.json) for entities of the demo."""
        out, text = self.tmp / "out", io.StringIO()
        with (mock.patch.dict(os.environ, {"SXC_ONTOP": str(self.exe)}), contextlib.redirect_stdout(text),
              contextlib.redirect_stderr(text), mock.patch.object(stage_ontop.db, "connect", return_value=Orders(table))):
            code = sxc.main(["ontop", "--config", str(pgfixture.DEMO_CONFIG), "--properties", str(properties), "--out",
                             str(out), *(word for entity in entities for word in ("--entity", entity))])
        self.document = (out / "ontop" / "result.json").read_text(encoding="utf-8")
        return code, without_result_path(text.getvalue(), out, "ontop")


class StageTest(OntopCase):
    def test_equal_answers_pass_and_say_what_that_does_not_show(self):
        code, text = self.stage(self.properties(keys="SO-1,SO 2"))
        self.assertEqual(code, 0, text)
        self.assertIn("a wrong table or key in the configuration is not found", text)

    def test_a_row_that_only_one_side_has_still_fails(self):
        for keys, detail in (("SO-1", "sxc_only=1"), ("SO-1,SO 2,SO-3", "ontop_only=1")):
            with self.subTest(keys=keys):
                code, text = self.stage(self.properties(keys=keys))
                self.assertEqual(code, 1, text)
                self.assertRegex(text, rf"FAIL +ontop:sales_order.*{detail}")

    def test_an_empty_key_is_found(self):
        code, text = self.stage(self.properties(keys="SO-1"), table=("SO-1", None))
        self.assertEqual(code, 1, text)
        self.assertRegex(text, r"FAIL +ontop:sales_order.*sxc_only=1")

    def test_the_same_number_or_time_in_another_form_is_no_difference(self):
        utc, day = datetime.timezone.utc, datetime.datetime(2026, 1, 2, 3, 4, 5, 120000)
        for table, keys, code in (((Decimal("1.50"), Decimal("2.00")), "1.50,2.00", 0),
                                  ((1.5, 1e20), "1.5E0,1.0E20", 0), ((7, 8), "7,8", 0),
                                  ((day,), "2026-01-02T03:04:05.12", 0),
                                  ((day.replace(tzinfo=utc),), "2026-01-02T12:04:05.12+09:00", 0),
                                  ((Decimal("1.50"), Decimal("2.00")), "1.51,2.00", 1),
                                  ((day,), "2026-01-02T03:04:05.13", 1),
                                  (("1.50",), "1.5", 1), (("01",), "1", 1)):   # a text key is exact
            with self.subTest(table=table, keys=keys):
                got, text = self.stage(self.properties(keys=keys), table=table)
                self.assertEqual(got, code, text)

    def test_entities_with_several_key_columns_get_a_next_step(self):
        code, text = self.stage(self.properties(keys="SO-1,SO 2"), entities=("sales_order", "stock"))
        self.assertEqual(code, 1, text)
        self.assertRegex(text, r"NOT_RUN +ontop:stock.*multi_column_key")
        self.assertIn("next: to compare only the entities with one key column, rerun ontop with --entity sales_order", text)

    def test_the_files_are_found_in_every_folder(self):
        for folder in ("plain", "two words", "품번", "100%25 a&b #1"):
            with self.subTest(folder=folder):
                code, text = self.stage(self.properties(f"{folder}/ontop.properties", keys="SO-1,SO 2"))
                self.assertEqual(code, 0, text)

    def test_a_relative_properties_file_is_the_one_of_the_working_folder(self):
        self.properties("here/ontop.properties", keys="SO-1,SO 2")
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.tmp / "here")
        code, text = self.stage("ontop.properties")
        self.assertEqual(code, 0, text)

    def test_an_error_names_the_exit_code_the_reason_and_the_next_step(self):
        refused = 'org.postgresql.util.PSQLException: FATAL: database "prod_17" does not exist|\tat org.postgresql.Driver'
        for ended in ("0", "1"):
            with self.subTest(ended=ended):
                code, text = self.stage(self.properties(error=refused, exit=ended))
                self.assertEqual(code, 1, text)
                self.assertRegex(text, r"ERROR +ontop:sales_order")
                self.assertIn(f"Ontop ended with exit code {ended}: PSQLException: FATAL: database ... does not exist", text)
                self.assertIn("next: compare jdbc.url, jdbc.user and jdbc.driver", text)
                for hidden in ("prod_17", str(self.tmp), self.tmp.as_posix(), "org.postgresql"):
                    self.assertNotIn(hidden, text)
                    self.assertNotIn(hidden, self.document)

    def test_a_run_without_an_answer_and_without_a_text_is_an_error(self):
        code, text = self.stage(self.properties(error=""))
        self.assertEqual(code, 1, text)
        self.assertIn("Ontop ended with exit code 0: no error text and no answer", text)

    def test_what_is_missing_is_still_named(self):
        with mock.patch.object(ontop, "executable", return_value=None):
            code, text = self.stage(self.properties(keys="SO-1"))
        self.assertEqual(code, 1, text)
        self.assertIn("reason=ontop_unavailable", text)
        self.assertIn("a wrong table or key in the configuration is not found", text)

    def test_an_unknown_entity_names_its_option_and_the_names_to_choose_from(self):
        """The refusal named --properties, the only file on the command line, and the name that was typed stays out of it."""
        for wanted in (("typed_name",), ("part", "typed_name")):
            with self.subTest(wanted=wanted):
                code, text = self.stage(self.properties(keys="SO-1"), entities=wanted)
                self.assertEqual(code, 2, text)
                self.assertIn("ERROR   stage  reason=invalid_diagnostic_inputs option=--entity\n", text)
                self.assertIn("next: --entity: crosscheck.toml has no [entities.<name>] table for this name, only for part, "
                              "bom_line, sales_order, stock. Correct the name, then rerun ontop\n", text)
                self.assertNotIn("typed_name", text + self.document)

    def test_the_time_limit_ends_the_program_that_the_script_started(self):
        beats, limited = self.tmp / "beats.txt", functools.partial(ontop.run_query, timeout=5)
        started = time.monotonic()
        with mock.patch.object(ontop, "run_query", limited):
            code, text = self.stage(self.properties(wait="1", keys="SO-1"))
        self.assertLess(time.monotonic() - started, 40, "the stage waited for the program")
        self.assertEqual(code, 1, text)
        self.assertIn("Ontop timed out after 5s", text)
        seen = beats.stat().st_size if beats.is_file() else 0
        time.sleep(1)
        self.assertEqual(beats.stat().st_size if beats.is_file() else 0, seen, "the program still runs")


class CallTest(OntopCase):
    """The command and the environment that Ontop gets."""

    def called(self, properties, **environment):
        seen = {}

        def runner(command, **options):
            seen.update(options, command=command)
            Path(command[command.index("-o") + 1]).write_text("x\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, environment):
            self.assertEqual(ontop.run_query("q", "m", "t", exe="ontop", properties=properties, runner=runner)["status"], "pass")
        return seen

    def test_the_two_files_that_ontop_reads_as_a_uri_are_given_as_one(self):
        command = self.called(str(self.properties("a b/품번.properties")))["command"]
        given = dict(zip(command[2::2], command[3::2]))
        self.assertTrue(given["-p"].startswith("file:///") and given["-p"].endswith("/a%20b/%ED%92%88%EB%B2%88.properties"))
        self.assertTrue(given["-m"].startswith("file:///") and given["-m"].endswith("/mapping.obda"))
        for option in ("-t", "-q", "-o"):   # Ontop takes no URI for -q and -o and does not decode the one of -t
            self.assertTrue(os.path.isabs(given[option]), option)

    def test_the_working_folder_stays_the_one_of_the_user(self):
        # A properties file may name a certificate relative to it (sslrootcert=certs/root.crt).
        self.assertNotIn("cwd", self.called(str(self.properties())))

    def test_the_messages_are_asked_for_in_english_and_own_options_stay(self):
        options = self.called(None, ONTOP_JAVA_ARGS="-Xmx2g")["env"]["ONTOP_JAVA_ARGS"].split()
        self.assertEqual(options, ["-Xmx2g", "-Duser.language=en"])

    if os.name == "nt":   # Platform-specific coverage is registered only where executable.
        def test_a_file_on_a_share(self):
            command = self.called(r"\\server\share\a b.properties")["command"]
            self.assertEqual(command[-1], "file:////server/share/a%20b.properties")


class ErrorLineTest(unittest.TestCase):
    """The first line of an error text without names, addresses, paths and values. The texts are those of Ontop 5.5.0."""

    TEXTS = (
        ("org.postgresql.util.PSQLException: Connection to db7.plant.example:5432 refused. Check that the hostname and port "
         "are correct and that the postmaster is accepting TCP/IP connections.",
         "PSQLException: Connection to ... refused. Check that the hostname and port are correct and that the postmaster is "
         "accepting TCP/IP connections."),
        ('org.postgresql.util.PSQLException: FATAL: role "kim" does not exist', "PSQLException: FATAL: role ... does not exist"),
        ('org.postgresql.util.PSQLException: FATAL: password authentication failed for user "kim"',
         "PSQLException: FATAL: password authentication failed for user ..."),
        ("org.postgresql.util.PSQLException: ERROR: permission denied for table wages",
         "PSQLException: ERROR: permission denied for table ..."),
        ("org.postgresql.util.PSQLException: ERROR: permission denied for materialized view the wages",
         "PSQLException: ERROR: permission denied for materialized view ..."),
        ("java.lang.RuntimeException: java.net.UnknownHostException: plantdb", "UnknownHostException: ..."),
        ("java.sql.SQLException: No suitable driver found for postgresql://kim:secret@db7/prod",
         "SQLException: No suitable driver found for ..."),
        ("it.unibz.inf.ontop.exception.InvalidOntopConfigurationException: jdbc.url is required but missing",
         "InvalidOntopConfigurationException: jdbc.url is required but missing"),
        ("java.lang.IllegalArgumentException: Cannot reach the property file: C:\\Users\\kim\\a.properties",
         "IllegalArgumentException: Cannot reach the property file: ..."),
        ("WARNING: Ignoring -Dfile.encoding in ONTOP_JAVA_ARGS.\njava.io.IOException: ERROR reading .obda file at line: 12",
         "IOException: ERROR reading .obda file at line: ..."),
        ("\n\nThe system cannot find the path specified.\n", "The system cannot find the path specified."),
        ("", ""),
    )

    def test_every_text(self):
        for text, shown in self.TEXTS:
            with self.subTest(text=text):
                self.assertEqual(ontop.error_line(text), shown)

    def test_a_long_line_is_cut(self):
        self.assertEqual(len(ontop.error_line("Exception: " + "word " * 100)), 200)


class DefaultFolderTest(unittest.TestCase):
    def test_a_stage_with_a_configuration_writes_next_to_it(self):
        """ontop, robot and rdfunit wrote into the folder from which they were started, against their own pages."""
        for stage in sorted(sxc.DIAGNOSTIC_STAGES):
            with self.subTest(stage=stage):
                folder = sxc._diagnostic_output(SimpleNamespace(stage=stage, out=None, config="project/crosscheck.toml"))
                expected = Path.cwd() if stage in sxc._STANDALONE_NO_CFG else Path("project")
                self.assertEqual(folder, expected / ".sxc")

    def test_a_given_folder_counts(self):
        self.assertEqual(sxc._diagnostic_output(SimpleNamespace(stage="ontop", out="results", config="a/b.toml")), Path("results"))


if __name__ == "__main__":
    unittest.main()
