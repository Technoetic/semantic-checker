"""A rule with severity = "warning" that rows violate is visible: a WARN line on the console and a line in the report.

Why: such a rule passes, so build printed "7 pass, 0 fail" and report "PASS" while a row broke the rule; only result.json
held the count (violations=1). The status and the exit code stay as they are: severity = "warning" means exactly that.

The offline tests run build and report through the command line with the recording stand-in for the database that the
compatibility goldens use. WarningOnTheDemoTest runs build on the demo database with one negative stock row.
"""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import db, report
from semantic_crosscheck.result import Result
from test_data_rules_compat import load_capture
from test_report_evidence import STAGE_CHECKS, recorded, run_report, write_pipeline, write_stage

CLEAN = {"child_exists": 0, "qty_positive": 0, "stock_nonnegative": 0, "open_le_total": 0}
LINE = "  WARN    shape:stock_nonnegative  [shapes[2] stock_nonnegative]  violations=1"
WARNED = ("shape:stock_nonnegative", "pass", "shapes[2] stock_nonnegative", {"violations": 1, "severity": "warning"})


def warn_lines(console: str) -> list[str]:
    return [line for line in console.split("\n") if line.startswith("  WARN ")]


def forget_origin(out: Path):
    """Takes the record of the source rows out of build's result. The stand-in cannot answer the queries behind it, and
    report repeats no warning of a stage whose rows it could not compare."""
    path = out / "build" / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    result.pop("origin", None)
    path.write_text(json.dumps(result), encoding="utf-8")


def audit(out: Path) -> int:
    with contextlib.redirect_stdout(io.StringIO()):
        return sxc.main(["report-audit", "--config", str(pgfixture.DEMO_CONFIG), "--out", str(out)])


class ConsoleLineTest(unittest.TestCase):
    def lines(self, *checks, quiet=False) -> list[str]:
        res = Result("build")
        for cid, status, detail in checks:
            res.add(cid, status, "shapes[2] s", **detail)
        self.exit_code = res.exit_code()
        return sxc._summary(res, None, quiet).split("\n")[1:]

    def test_a_warning_with_violations_gets_a_line_and_no_other_pass_does(self):
        found = {"severity": "warning", "violations": 4}
        for cid in ("shape:s", "shacl:s", "rule:s"):
            self.assertEqual(self.lines((cid, "pass", found)), [f"  WARN    {cid}  [shapes[2] s]  severity=warning violations=4"])
            self.assertEqual(self.exit_code, 0)
        for quiet_one in ({"severity": "warning", "violations": 0}, {"severity": "violation", "violations": 0},
                          {"severity": "warning"}, {"severity": "warning", "violations": None}, {"violations": 4}, {}):
            self.assertEqual(self.lines(("shape:s", "pass", quiet_one)), [], quiet_one)

    def test_a_check_that_did_not_pass_keeps_its_own_line(self):
        for status in ("fail", "error", "not_run"):
            self.assertEqual(self.lines(("shape:s", status, {"severity": "warning", "violations": 4})),
                             [f"  {status.upper():7} shape:s  [shapes[2] s]  severity=warning violations=4"])

    def test_quiet_prints_the_summary_line_only(self):
        self.assertEqual(self.lines(("shape:s", "pass", {"severity": "warning", "violations": 4}), quiet=True), [])


class OfflineRunTest(unittest.TestCase):
    """build and report on the demo configuration; the stand-in answers the shape views with the given counts."""

    @classmethod
    def setUpClass(cls):
        cls.capture = load_capture()

    def runs(self, **violations) -> tuple[dict, dict, Path]:
        out = Path(tempfile.mkdtemp(prefix="sxc_t_warning_"))
        self.addCleanup(shutil.rmtree, out, True)
        conn = self.capture.RecordingConnection({**CLEAN, **violations})
        said, codes = {}, {}
        with mock.patch.object(db, "connect", return_value=conn):
            for stage in ("build", "report"):
                with contextlib.redirect_stdout(io.StringIO()) as text:
                    codes[stage] = sxc.main([stage, "--config", str(pgfixture.DEMO_CONFIG), "--out", str(out)])
                said[stage] = text.getvalue()
                if stage == "build":
                    forget_origin(out)
        return said, codes, out

    def test_one_violating_row_is_one_line_in_build_and_in_report(self):
        said, codes, out = self.runs(stock_nonnegative=1)
        self.assertEqual(codes["build"], 0, said["build"])
        self.assertEqual(warn_lines(said["build"]), [LINE + " severity=warning kind=bound view=sxc_out.v_shape_stock_nonnegative"])
        self.assertEqual(warn_lines(said["report"]), [LINE + " stage=build"])
        self.assertEqual(json.loads((out / "report.json").read_text(encoding="utf-8"))["warnings"],
                         [{"stage": "build", "id": "shape:stock_nonnegative", "config_ref": "shapes[2] stock_nonnegative",
                           "violations": 1}])
        lines = (out / "report.md").read_text(encoding="utf-8").split("\n")
        self.assertIn("- build: `shape:stock_nonnegative`, see `shapes[2] stock_nonnegative`: violations=1", lines)
        self.assertLess(lines.index("## Checks that did not pass"), lines.index("## Warnings"))
        self.assertLess(lines.index("## Warnings"), lines.index("## Not proven"))

    def test_without_a_violation_nothing_is_said(self):
        said, codes, out = self.runs()
        self.assertEqual((codes["build"], warn_lines(said["build"]), warn_lines(said["report"])), (0, [], []))
        self.assertNotIn("warnings", json.loads((out / "report.json").read_text(encoding="utf-8")))
        self.assertNotIn("## Warnings", (out / "report.md").read_text(encoding="utf-8"))

    def test_a_rule_with_severity_violation_still_fails(self):
        said, codes, _out = self.runs(qty_positive=1)
        self.assertEqual((codes["build"], warn_lines(said["build"])), (1, []))
        self.assertIn("  FAIL    shape:qty_positive", said["build"])


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="sxc_t_warning_report_"))
        self.addCleanup(shutil.rmtree, self.out, True)
        write_pipeline(self.out, recorded())
        write_stage(self.out, "build", [*STAGE_CHECKS["build"], WARNED], 4)
        write_stage(self.out, "reason", [*STAGE_CHECKS["reason"], ("shacl:" + WARNED[0].split(":")[1], *WARNED[1:])], 6)

    def test_a_rule_that_build_and_reason_record_is_said_once_and_the_verdict_stays(self):
        code, console = run_report(self.out)
        self.assertEqual((code, warn_lines(console)), (0, [LINE + " stage=build"]))
        self.assertEqual((self.out / "report.md").read_text(encoding="utf-8").count("stock_nonnegative`, see"), 1)
        self.assertEqual(audit(self.out), 0)

    def test_the_count_of_a_stale_stage_is_not_repeated(self):
        write_stage(self.out, "demo", STAGE_CHECKS["demo"], 30)
        code, console = run_report(self.out)
        self.assertEqual((code, warn_lines(console)), (1, []))
        self.assertEqual(audit(self.out), 0)

    def test_report_audit_notices_a_warning_that_was_taken_out(self):
        run_report(self.out)
        for name, change in (("report.json", lambda text: json.dumps({k: v for k, v in json.loads(text).items()
                                                                       if k != "warnings"})),
                             ("report.md", lambda text: text.replace("violations=1", "violations=0"))):
            with self.subTest(view=name):
                before = (self.out / name).read_text(encoding="utf-8")
                (self.out / name).write_text(change(before), encoding="utf-8", newline="\n")
                self.assertEqual(audit(self.out), 1)
                (self.out / name).write_text(before, encoding="utf-8", newline="\n")
                self.assertEqual(audit(self.out), 0)

    def test_the_section_is_rendered_from_the_summary(self):
        run_report(self.out)
        summary = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertIn("\n## Warnings\n", report.render_md(summary))
        del summary["warnings"]
        self.assertNotIn("## Warnings", report.render_md(summary))


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class WarningOnTheDemoTest(unittest.TestCase):
    def test_one_negative_stock_row(self):
        fx = pgfixture.PgFixture("sxc_t_warning", "clean").setup()
        self.addCleanup(fx.teardown)
        out = Path(tempfile.mkdtemp(prefix="sxc_t_warning_pg_"))
        self.addCleanup(shutil.rmtree, out, True)

        def build() -> tuple[int, str]:
            with contextlib.redirect_stdout(io.StringIO()) as said:
                return sxc.main(["build", "--config", str(pgfixture.DEMO_CONFIG), "--out", str(out)]), said.getvalue()
        code, said = build()
        self.assertEqual((code, warn_lines(said)), (0, []), said)
        owner = db.connect("SXC_PG_OWNER_DSN")
        try:
            with db.write_tx(owner):
                owner.run("UPDATE sxc_demo.stock SET qty = -1 WHERE ctid = (SELECT min(ctid) FROM sxc_demo.stock)")
        finally:
            owner.close()
        code, said = build()
        self.assertEqual(code, 0, said)
        self.assertEqual([line.split(" severity=")[0] for line in warn_lines(said)], [LINE])


if __name__ == "__main__":
    unittest.main()
