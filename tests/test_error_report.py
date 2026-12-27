"""error-report: a refused input names its place and the rule it breaks, and a small error is not rounded away.

Why: an input written from the help text ended in `error_report:verdict verdict=invalid_input reason=invalid_input`.
The help did not say that every pair needs a unique text `key`, and the reason was swallowed. The place (a field name
with its position, or the line of a syntax error) and the rule are printed now, never a value of the file; the help,
the command document and examples/error-report/errors.json show a complete input. The verdict compared numbers rounded
to six decimals, so an error of 4e-7 passed over a drift of 1e-9.

Pure Python; no server is needed.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import flashprove
from semantic_crosscheck.result import EXIT_FAIL, EXIT_PASS

ROOT = pgfixture.ROOT
EXAMPLE = ROOT / "examples" / "error-report" / "errors.json"
COMMAND = ROOT / "commands" / "xc-verify.md"
SECRET = "a value of the file"
NUMBER_OR_DEPTH = "is nested too deeply, or holds a number with too many digits or too large an exponent"


def pair(key="a", expected=1.0, actual=1.0, **over):
    return {"key": key, "expected": expected, "actual": actual, **over}


def without(name):
    return {k: v for k, v in pair("b").items() if k != name}


class ErrorReportCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def go(self, spec):
        """(exit code, console, the verdict check) of `error-report` for a file, a document or raw bytes."""
        if not isinstance(spec, Path):
            raw = spec if isinstance(spec, bytes) else json.dumps(spec).encode("utf-8")
            spec = self.tmp / "errors.json"
            spec.write_bytes(raw)
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sxc.main(["error-report", "--spec", str(spec), "--out", str(self.tmp / "out")])
        result = json.loads((self.tmp / "out" / "error_report" / "result.json").read_text(encoding="utf-8"))
        check, = [c for c in result["checks"] if c["id"] == "error_report:verdict"]
        return code, text.getvalue(), check


class RefusalTest(ErrorReportCase):
    CASES = [
        ([pair()], "the file", "must be one JSON object with version and pairs"),
        ({"pairs": [pair()]}, "version", "must be 1"),
        ({"version": True, "pairs": [pair()]}, "version", "must be 1"),
        ({"version": 1}, "pairs", "must be a list with at least one pair"),
        ({"version": 1, "pairs": []}, "pairs", "must be a list with at least one pair"),
        ({"version": 1, "pairs": [pair(), 3]}, "pairs[1]", "must be an object with key, expected and actual"),
        ({"version": 1, "pairs": [pair(), without("key")]}, "pairs[1].key",
         "is missing or not a text; every pair needs a key of its own"),
        ({"version": 1, "pairs": [pair(), pair(key=7)]}, "pairs[1].key",
         "is missing or not a text; every pair needs a key of its own"),
        ({"version": 1, "pairs": [pair(SECRET), pair("b"), pair(SECRET)]}, "pairs[2].key",
         "is the key of an earlier pair; every pair needs a key of its own"),
        ({"version": 1, "pairs": [pair(), without("actual")]}, "pairs[1].actual", "is missing or not a finite number"),
        ({"version": 1, "pairs": [pair(expected=SECRET)]}, "pairs[0].expected", "is missing or not a finite number"),
        ({"version": 1, "pairs": [pair(expected=True)]}, "pairs[0].expected", "is missing or not a finite number"),
        ({"version": 1, "pairs": [pair(actual=10 ** 400)]}, "pairs[0].actual", "is missing or not a finite number"),
        ({"version": 1, "pairs": [pair()], "self_drift": []}, "self_drift",
         "must be a list with at least one number; leave it out when there is no baseline"),
        ({"version": 1, "pairs": [pair()], "self_drift": {"value": [1]}}, "self_drift.values",
         "must be a list with at least one number; leave it out when there is no baseline"),
        ({"version": 1, "pairs": [pair()], "self_drift": [0.1, -0.1]}, "self_drift[1]",
         "must be a finite number of 0 or more"),
        (b'{"version": 1,\n "pairs": [' + SECRET.encode() + b"]}", "line 2, column 12", "is not valid JSON"),
        (b'{"version": 1, "pairs": [{"key": "a", "expected": 1, "actual": 1, "actual": 2}]}', "actual",
         "is given twice in one object"),
        (b'{"version": 1, "pairs": [{"key": "a", "' + SECRET.encode() + b'": 1, "' + SECRET.encode() + b'": 2}]}',
         "a field", "is given twice in one object"),
        (b'{"version": 1, "pairs": [{"key": "a", "expected": 1, "actual": NaN}]}', "a number",
         "is NaN or Infinity; only finite numbers can be compared"),
        (b'\xef\xbb\xbf{"version": 1}', "the file", "starts with a byte order mark; save it as UTF-8 without one"),
        ('{"version": 1, "pairs": "\u00e9"}'.encode("latin-1"), "the file", "is not UTF-8 text"),
        (b"[" * 100_000, "the file", NUMBER_OR_DEPTH),
        (b'{"version": 1, "pairs": [{"key": "a", "expected": 1, "actual": 1' + b"0" * 5000 + b"}]}", "the file",
         NUMBER_OR_DEPTH),
        (b'{"version": 1, "pairs": [{"key": "a", "expected": 1, "actual": 1e-99999999999999999999}]}', "the file",
         NUMBER_OR_DEPTH),
        (b'{"version": 1, "pairs": [{"key": "a", "expected": 1, "actual": 1e400}]}', "pairs[0].actual",
         "is missing or not a finite number"),
    ]

    def test_every_refusal_names_the_place_and_the_rule(self):
        for spec, place, problem in self.CASES:
            with self.subTest(place=place, problem=problem):
                code, console, check = self.go(spec)
                self.assertEqual(code, EXIT_FAIL)
                self.assertEqual((check["status"], check["config_ref"]), ("error", place))
                self.assertEqual(check["detail"], {"verdict": "invalid_input", "reason": "invalid_input",
                                                   "problem": problem})
                self.assertIn(f"  ERROR   error_report:verdict  [{place}]  verdict=invalid_input reason=invalid_input "
                              f"problem={problem}\n", console)
                self.assertIn("next: correct this place in the --spec file", console)
                self.assertNotIn(SECRET, console)
                self.assertNotIn(SECRET, (self.tmp / "out" / "error_report" / "result.json").read_text(encoding="utf-8"))

    def test_a_file_over_the_limit(self):
        code, console, check = self.go(b" " * (flashprove.FILE_LIMIT + 1))
        self.assertEqual((code, check["status"], check["config_ref"]), (EXIT_FAIL, "error", "--spec"))
        self.assertIn("problem=must be a regular file of at most 4 MiB", console)

    def test_the_function_raises_a_value_error_with_the_place(self):
        with self.assertRaisesRegex(ValueError, r"^pairs\[1\]\.key: is missing"):
            flashprove.numeric_error_report({"version": 1, "pairs": [pair(), without("key")]})


class ExampleTest(ErrorReportCase):
    def test_the_shipped_example_passes(self):
        code, console, check = self.go(EXAMPLE)
        self.assertEqual((code, check["detail"]["verdict"]), (EXIT_PASS, "within_self_drift"), console)

    def test_help_and_command_document_name_every_field(self):
        spec = next(a for a in sxc.parser()._actions if a.dest == "stage").choices["error-report"]
        text = next(a for a in spec._actions if a.dest == "spec").help
        for name in ("version", "pairs", "key", "expected", "actual", "self_drift"):
            self.assertRegex(text, rf"\b{name}\b")
        self.assertIn("examples/error-report/errors.json", text)
        section = COMMAND.read_text(encoding="utf-8").split("\n## A numeric error report (`error-report`)\n", 1)[1]
        section = section.split("\n## ", 1)[0]
        shown = re.search(r"```json\n(.*?)```", section, re.S).group(1)
        self.assertEqual(shown, EXAMPLE.read_text(encoding="utf-8"), "the document shows the shipped file")
        for name in ("key", "expected", "actual", "self_drift"):
            self.assertIn(f"`{name}`", section)


class PrecisionTest(ErrorReportCase):
    def test_a_small_error_is_not_rounded_away(self):
        code, _console, check = self.go({"version": 1, "pairs": [pair(expected=0.0, actual=4e-7)], "self_drift": [1e-9]})
        self.assertEqual((code, check["status"], check["detail"]["verdict"]), (EXIT_FAIL, "fail", "exceeds_self_drift"))
        self.assertEqual((check["detail"]["worst_case"]["p99_5"], check["detail"]["self_drift"]["p99_5"]), (4e-7, 1e-9))

    def test_the_numbers_of_the_file_are_compared_as_written(self):
        """0.9 - 0.7 is 0.2 in the file and 0.20000000000000007 in binary: that difference is not an error."""
        code, _console, check = self.go({"version": 1, "pairs": [pair(expected=0.7, actual=0.9)], "self_drift": [0.2]})
        self.assertEqual((code, check["detail"]["verdict"]), (EXIT_PASS, "within_self_drift"))
        self.assertEqual(check["detail"]["worst_case"]["max_abs_error"], 0.2)

    def test_every_digit_counts(self):
        """Numbers with more digits than a double holds: read as doubles, two amounts that differ by 0.01 were equal."""
        for expected, actual, drift, verdict in (
                ("12345678901234567.01", "12345678901234567.02", "0", "exceeds_self_drift"),
                ("12345678901234567.01", "12345678901234567.02", "0.01", "within_self_drift"),
                ("10000000000000000000", "10000000000000000000.5", "0.4", "exceeds_self_drift"),
                ("0.100000000000000000000000000001", "0", "0.100000000000000000000000000001", "within_self_drift"),
                ("0.100000000000000000000000000002", "0", "0.100000000000000000000000000001", "exceeds_self_drift"),
                ("1e308", "-1e-300", "1e308", "exceeds_self_drift")):
            with self.subTest(expected=expected, actual=actual, drift=drift):
                code, _console, check = self.go(('{"version": 1, "pairs": [{"key": "a", "expected": %s, "actual": %s}], '
                                                 '"self_drift": [%s]}' % (expected, actual, drift)).encode("ascii"))
                self.assertEqual(check["detail"]["verdict"], verdict)
                self.assertEqual(code, EXIT_PASS if verdict == "within_self_drift" else EXIT_FAIL)

    def test_whole_numbers_and_large_ones(self):
        worst = flashprove.numeric_error_report({"version": 1, "pairs": [
            pair("a", 9007199254740992, 9007199254740993), pair("b", 1234567.1234564, 1234567.0)]})["worst_case"]
        self.assertEqual((worst["max_abs_error"], worst["p50"]), (1.0, 0.123456))
        far = flashprove.numeric_error_report({"version": 1, "pairs": [pair("a", -1.7e308, 1.7e308)]})
        self.assertEqual(far["worst_case"]["max_abs_error"], sys.float_info.max, "a finite number, never Infinity")


if __name__ == "__main__":
    unittest.main()
