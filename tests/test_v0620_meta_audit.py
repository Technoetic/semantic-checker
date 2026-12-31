"""v0.62.0 tests: openai-bsd Meta-Audit (report-audit T1-T4) and the 19-fold mutation harness.

Pure Python, zero database/network/tool. Only the part with a symbolic link is skipped where links cannot be
created.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import pgfixture  # noqa: F401
import sxc
from semantic_crosscheck import config, evidence, report, report_audit
from semantic_crosscheck.result import EXIT_CONFIG, inputs_fingerprint
from test_docs_cli import stage_options
from test_report_evidence import ORDER, STAGE_CHECKS, recorded, run_report, write_pipeline, write_stage

ROOT = pgfixture.ROOT


def _tool():
    path = ROOT / "tools" / "report_mutation_check.py"
    spec = importlib.util.spec_from_file_location("report_mutation_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MetaAuditTest(unittest.TestCase):
    def test_baseline_audit_passes_all_four_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out = report_audit.build_baseline(Path(tmp))
            cfg = config.load(cfg_path)
            res = report_audit.audit(cfg, out)
            self.assertEqual(res.status, "pass")
            self.assertEqual([c.id for c in res.checks],
                             ["meta_audit:T1_names", "meta_audit:T2_dependencies",
                              "meta_audit:T3_source", "meta_audit:T4_numbers"])
            for check in res.checks:
                self.assertEqual(check.detail["finding_total"], 0)
            self.assertEqual(res.inputs["report_audit"]["view_sha256"]["report.md"],
                             __import__("hashlib").sha256((out / "report.md").read_bytes()).hexdigest())

    def test_exact_previous_report_heading_does_not_hide_other_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out = report_audit.build_baseline(Path(tmp))
            cfg = config.load(cfg_path)
            path = out / "report.md"
            heading, newline, body = path.read_bytes().partition(b"\n")
            self.assertEqual(heading, b"# Semantic Checker report")
            previous = b"# semantic-crosscheck report" + newline + body
            path.write_bytes(previous)
            self.assertEqual(report_audit.audit(cfg, out).status, "pass")
            for changed in (b"# semantic-crosscheck report!\n" + body, previous + b"\n"):
                with self.subTest(changed=changed[:32]):
                    path.write_bytes(changed)
                    checks = report_audit.audit(cfg, out).checks
                    source = next(c for c in checks if c.id == "meta_audit:T3_source")
                    self.assertEqual(source.status, "fail")
                    self.assertEqual(source.detail["finding_total"], 1)

    def test_cli_report_audit_writes_result_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out = report_audit.build_baseline(Path(tmp))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sxc.main(["report-audit", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, 0)
            doc = json.loads((out / "report_audit" / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "pass")
            self.assertEqual(len(doc["checks"]), 4)
            self.assertNotIn(str(tmp), json.dumps(doc))
            # tamper one number: exit 1 and cone finding
            summary = json.loads((out / "report.json").read_text(encoding="utf-8"))
            summary["stages"]["build"]["counts"]["pass"] += 1
            (out / "report.json").write_text(json.dumps(summary), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sxc.main(["report-audit", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, 1)
            doc = json.loads((out / "report_audit" / "result.json").read_text(encoding="utf-8"))
            t4 = next(c for c in doc["checks"] if c["id"] == "meta_audit:T4_numbers")
            self.assertEqual(t4["status"], "fail")
            self.assertEqual(t4["detail"]["finding_counts"].get("cone"), 1)

    def test_symlink_duplicate_key_and_nonfinite_view_are_refused_without_path_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out = report_audit.build_baseline(Path(tmp))
            report_path = out / "report.json"
            original = report_path.read_text(encoding="utf-8")
            report_path.write_text('{"status": "pass", "status": "fail"}', encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sxc.main(["report-audit", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, EXIT_CONFIG)
            report_path.write_text(original.replace('"status": "fail"', '"status": NaN', 1), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sxc.main(["report-audit", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, EXIT_CONFIG)
            # Last: where links cannot be created, only this part is skipped.
            target = Path(tmp) / "real.json"
            target.write_text(original, encoding="utf-8")
            report_path.unlink()
            pgfixture.symlink(target, report_path)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sxc.main(["report-audit", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, EXIT_CONFIG)
            doc = json.loads((out / "report_audit" / "result.json").read_text(encoding="utf-8"))
            self.assertNotIn(str(tmp), json.dumps(doc))

    def test_default_report_outputs_unchanged_and_no_audit_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out = report_audit.build_baseline(Path(tmp))
            md = (out / "report.md").read_text(encoding="utf-8")
            self.assertNotIn("meta_audit", md)
            summary = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertNotIn("report_audit", summary)
            self.assertNotIn("pair_check", summary)
            self.assertNotIn("challenge_check", summary)

    def test_mutation_harness_detects_all_nineteen_with_minimality(self):
        code, lines = _tool().run()
        self.assertEqual(code, 0, "\n".join(lines))
        self.assertEqual(lines[0], "BASELINE pass: 4 of 4 meta_audit checks pass")
        self.assertEqual(lines[-1], "19 of 19 mutations detected")
        detected = [line for line in lines if line.startswith("DETECTED ")]
        self.assertEqual(len(detected), 19)
        self.assertFalse([line for line in lines if line.startswith(("MISSED", "MINIMALITY-FAIL"))])

    def test_cli_mutation_tool_summary_line(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = _tool().main(["--quiet"])
        self.assertEqual(code, 0)
        self.assertEqual(buf.getvalue().strip(), "19 of 19 mutations detected")


class UntouchedReportTest(unittest.TestCase):
    """v0.67.0: nothing is found in a report that nobody touched, also with a shorter verify.mutation_operators and with
    doctor and demo results from before a change of crosscheck.toml. A changed line, and a stage of the verdict that ran
    with other files, are still found."""

    LEFT_OUT = ["closure_depth_shift", "dated_shift_one_day"]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sxc_t_meta_audit_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", self.tmp / "gold")
        self.config, self.out = self.tmp / "crosscheck.toml", self.tmp / "out"
        shutil.copyfile(pgfixture.DEMO_CONFIG, self.config)

    def report(self, *options) -> str:
        """Run report; the text of report.md."""
        self.code, _console = run_report(self.out, *options, config_file=self.config)
        return (self.out / "report.md").read_text(encoding="utf-8")

    def audit(self) -> tuple[int, list[str]]:
        """Exit code and findings of report-audit."""
        with contextlib.redirect_stdout(io.StringIO()):
            code = sxc.main(["report-audit", "--config", str(self.config), "--out", str(self.out)])
        doc = json.loads((self.out / "report_audit" / "result.json").read_text(encoding="utf-8"))
        return code, sorted(found for check in doc["checks"] for found in check["detail"]["finding_ids"])

    def edit(self, old: str, new: str) -> None:
        text = self.config.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1)
        self.config.write_text(text.replace(old, new), encoding="utf-8", newline="\n")

    def ran(self, stages, minute: int) -> None:
        """The results of stages that ran with crosscheck.toml as it is now, from this minute on."""
        inputs = inputs_fingerprint(config.load(self.config))
        for i, stage in enumerate(stages):
            write_stage(self.out, stage, STAGE_CHECKS[stage], minute + 2 * i, recorded() if stage == "verify" else None, inputs)

    def split(self, left_out) -> dict:
        return dict(recorded()["mutation"], operators_selected=len(evidence.MUTATION_OPERATORS) - len(left_out),
                    operators_not_selected=left_out)

    def test_a_shorter_operator_list(self):
        line = "- report: " + evidence.operators_note(self.LEFT_OUT) + "\n"
        for left_out in ([], self.LEFT_OUT):
            with self.subTest(left_out=left_out):
                write_pipeline(self.out, recorded(mutation=self.split(left_out)))
                text = self.report()
                self.assertEqual((self.code, text.count(line)), (0, 1 if left_out else 0))
                self.assertEqual(self.audit(), (0, []))
                changed = text.replace(line, "") if left_out else text.replace("## Not proven\n\n", "## Not proven\n\n" + line)
                self.assertNotEqual(changed, text)
                (self.out / "report.md").write_text(changed, encoding="utf-8", newline="\n")
                self.assertEqual(self.audit(), (1, ["source_text:report.md"]))

    def test_a_shorter_operator_list_without_a_current_verify(self):
        for state in ("missing", "stale"):
            with self.subTest(verify=state):
                stages = [s for s in ORDER if s != "verify" or state == "stale"]
                write_pipeline(self.out, recorded(mutation=self.split(self.LEFT_OUT)), stages=stages)
                if state == "stale":
                    write_stage(self.out, "build", STAGE_CHECKS["build"], 50)
                text = self.report()
                self.assertEqual((self.code, text.count("mutation_operators leaves out")), (1, 0))
                self.assertEqual(self.audit(), (0, []))

    def test_doctor_and_demo_results_from_before_a_change_of_the_configuration(self):
        write_pipeline(self.out, recorded())
        self.edit("[verify]\n", "# a remark\n[verify]\n")
        self.report()
        self.assertEqual((self.code, self.audit()), (1, (1, [f"source_text:{stage}.config" for stage in (
            "build", "cube", "reason", "verify")])), "the stages of the verdict ran with another file")
        self.ran(("build", "reason", "cube", "verify"), 20)
        text = self.report()
        self.assertEqual((self.code, self.audit()), (0, (0, [])))
        (self.out / "report.md").write_text(text.replace("**PASS**", "**PASSED**"), encoding="utf-8", newline="\n")
        self.assertEqual(self.audit(), (1, ["source_text:report.md"]))

    def test_a_changed_gold_file_concerns_verify_alone(self):
        """report judges only verify by the text of the gold SQL, so the audit names verify alone; when verify and report ran
        again, as the next step says, nothing is left to find."""
        self.ran(ORDER, 0)
        self.report()
        self.assertEqual((self.code, self.audit()), (0, (0, [])))
        gold = self.tmp / "gold" / "q01_explosion.sql"
        gold.write_text("-- a remark\n" + gold.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        self.report()
        self.assertEqual((self.code, self.audit()), (1, (1, ["source_text:verify.gold"])))
        self.ran(("verify",), 20)
        self.report()
        self.assertEqual((self.code, self.audit()), (0, (0, [])))

    def test_a_doctor_result_that_the_verdict_needs(self):
        """verify.doctor_observation = "require": report counts an older doctor result as stale, so the audit names it,
        and only it."""
        self.edit("[verify]\n", '[verify]\ndoctor_observation = "require"\n')
        self.ran(ORDER, 0)
        self.report()
        self.assertEqual((self.code, self.audit()), (0, (0, [])))
        self.edit("[verify]\n", "# a remark\n[verify]\n")
        self.ran(("build", "reason", "cube", "verify"), 20)
        self.report()
        self.assertEqual((self.code, self.audit()), (1, (1, ["source_text:doctor.config"])))
        self.ran(("doctor",), 40)
        self.report()
        self.assertEqual((self.code, self.audit()), (0, (0, [])))
        shutil.rmtree(self.out / "doctor")
        self.report()
        self.assertEqual((self.code, self.audit()), (1, (0, [])), "report asks for the missing result, and nobody touched it")

    def test_a_doctor_result_that_the_option_asks_for(self):
        """report --require-doctor: the result of the stage report says that the option was given. Nothing is found in an
        untouched folder, with and without a doctor result, and a changed list of required stages is found either way."""
        for stages in (ORDER, [stage for stage in ORDER if stage != "doctor"]):
            shutil.rmtree(self.out, True)
            self.ran(stages, 0)
            for options in (["--require-doctor"], []):
                with self.subTest(doctor="doctor" in stages, options=options):
                    self.report(*options)
                    self.assertEqual(self.code, 1 if options and "doctor" not in stages else 0)
                    self.assertEqual(self.audit(), (0, []))
                    path = self.out / "report.json"
                    view = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual("doctor" in view["required"], bool(options))
                    view["required"] = [s for s in view["required"] if s != "doctor"] if options else ["doctor", *view["required"]]
                    path.write_text(json.dumps(view), encoding="utf-8")
                    self.assertEqual(self.audit(), (1, ["root:required"]))
        self.ran(ORDER, 0)
        self.edit("[verify]\n", "# a remark\n[verify]\n")
        self.ran(("build", "reason", "cube", "verify"), 20)
        self.report()
        self.assertEqual((self.code, self.audit()), (0, (0, [])))
        self.report("--require-doctor")
        self.assertEqual((self.code, self.audit()), (1, (1, ["source_text:doctor.config"])))

    def test_the_page_names_the_options_after_which_an_untouched_report_has_findings(self):
        """The audit knows the lines of the default view, and most options of report add others. The page said that a report
        that nobody touched has no finding, and the next step did not name the options either."""
        page = (pgfixture.ROOT / "docs" / "report-meta-audit.md").read_text(encoding="utf-8")
        covered, outside = " ".join(page.split("\nLimits: ", 1)[1].split()).split("The lines and checks that other options add", 1)
        self.ran(ORDER, 0)
        lock, some_file = self.tmp / "lock.json", str(self.config)
        with contextlib.redirect_stdout(io.StringIO()):
            sxc.main(["contracts", "--config", str(self.config), "--out", str(self.tmp / "contracts"), "--snapshot", str(lock)])
        values = {"--permitted-assumptions": ["none"], "--spec-lock": [str(lock)], "--blast-radius": [some_file],
                  "--guardrail-check": [some_file], "--challenge-check": [some_file]}
        for option in sorted(stage_options("report") - stage_options("report-audit")):
            with self.subTest(option=option):
                self.report(option, *values.get(option, []))
                found = self.audit()[1]
                self.assertEqual((f"`{option}`" in outside, f"`{option}`" in covered), (bool(found), not found), found)
                step = json.loads((self.out / "report_audit" / "result.json").read_text(encoding="utf-8"))["next_safe_action"]
                self.assertEqual("with no other option than --require-doctor and --permitted-assumptions" in step, bool(found))

    def test_an_untouched_report_with_a_list_of_assumptions(self):
        """Without rules, hierarchy and ontology `reason` has nothing to compare and is not_run, which report does not count.
        The audit counted it, expected another next step and called the report changed."""
        text = self.config.read_text(encoding="utf-8")
        head, tail = text.split("[hierarchies.has_component]")[0], text.split("[cube]")[1]
        measure = text[text.index("[measures.on_hand]"):text.index("[measures.consigned]")]
        cube, rest = tail.split("[[gold]]")[0], tail.split("[[gold]]")[3]
        gold = "[[gold]]" + rest.replace(', "consigned"]', "]").replace(', "m_consigned.value"]', "]").replace(
            'consigned = "m_consigned.value"\n', "")
        self.config.write_text(head + measure + "[cube]" + cube + gold, encoding="utf-8", newline="\n")
        inputs = inputs_fingerprint(config.load(self.config))
        step = "resolve disallowed assumptions ("
        checks = {"build": [("source:rows", "pass", "", {})], "cube": STAGE_CHECKS["cube"], "verify": [("v1:q03_stock", "pass", "", {})]}
        for name, reason, broken, missing in (("no reason", None, "", ""), ("reason not_run", "not_run", "", ""),
                                              ("reason failed", "fail", "", ""), ("cube failed", None, "cube", ""),
                                              ("cube failed, reason not_run", "not_run", "cube", ""),
                                              ("no verify, reason not_run", "not_run", "", "verify")):
            shutil.rmtree(self.out, True)
            for minute, stage in enumerate(("build", "reason", "cube", "verify")):
                rows = [("shacl:meta:generated", reason, "", {})] if stage == "reason" else checks[stage]
                rows = [(cid, "fail", ref, detail) for cid, _status, ref, detail in rows] if stage == broken else rows
                if stage != missing and (stage != "reason" or reason):
                    write_stage(self.out, stage, rows, minute, recorded() if stage == "verify" else None, inputs)
            for options in ([], ["--permitted-assumptions", "none"], ["--require-doctor", "--permitted-assumptions", "none"],
                            ["--permitted-assumptions", ",".join(sorted(report.ASSUMPTION_CODES))]):
                with self.subTest(stages=name, options=options[:3]):
                    self.report(*options)
                    path = self.out / "report.json"
                    view = json.loads(path.read_text(encoding="utf-8"))
                    replaced = options == ["--permitted-assumptions", "none"] and not (broken or missing or reason == "fail")
                    self.assertEqual(view["next_safe_action"].startswith(step), replaced, "what report itself says")
                    self.assertEqual(self.audit(), (0, []))
                    view["next_safe_action"] = "run `sxc.py verify`" if replaced else step + ")"
                    path.write_text(json.dumps(view), encoding="utf-8")
                    self.assertEqual(self.audit(), (1, ["root:next_safe_action"]))

    def test_only_a_valid_result_of_report_says_that_the_option_was_given(self):
        self.ran(ORDER, 0)
        self.report("--require-doctor")
        result = self.out / "report" / "result.json"
        whole = result.read_text(encoding="utf-8")
        for text in (None, "{}", whole.replace('"report"', '"verify"', 1), whole.replace('"stage:doctor"', '"stage:other"')):
            with self.subTest(text=(text or "")[:20]):
                result.unlink(missing_ok=True)
                if text is not None:
                    self.assertNotEqual(text, whole)
                    result.write_text(text, encoding="utf-8", newline="\n")
                self.assertIn("root:required", self.audit()[1])
        result.write_text(whole, encoding="utf-8", newline="\n")
        self.assertEqual(self.audit(), (0, []))


if __name__ == "__main__":
    unittest.main()
