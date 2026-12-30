"""report: the overall verdict passes only for a complete, current pipeline (no database needed).

Regression tests for reports that passed while a required stage had never run (doctor alone), while results were
older than the data or model they checked (a later demo or cube run), and while a stage's own result was not_run
(a narrowed verify). Stage results are written by hand with explicit start and finish times.
"""

import argparse
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture

import sxc
from semantic_crosscheck import config, doctor, report, seam_assembly, stage_build, stage_reason
from semantic_crosscheck.result import Result, inputs_fingerprint

DEMO_INPUTS = inputs_fingerprint(config.load(pgfixture.DEMO_CONFIG))

DEMO_CONFIG = pgfixture.DEMO_CONFIG
ORDER = ("doctor", "demo", "build", "reason", "cube", "verify")


def at(minute: int) -> str:
    return f"2026-10-13T10:{minute:02d}:00+0000"


def write_result(out: Path, stage: str, checks=(("x", "pass"),), start: int = 0, finish: int | None = None,
                 not_proven=(), action="", inputs=None) -> None:
    res = Result(stage)
    for cid, status in checks:
        res.add(cid, status, "")
    res.not_proven, res.next_safe_action = list(not_proven), action
    data = res.to_dict()
    data["started_at"], data["finished_at"] = at(start), at(start if finish is None else finish)
    data["inputs"] = DEMO_INPUTS if inputs is None else inputs
    (out / stage).mkdir(parents=True, exist_ok=True)
    (out / stage / "result.json").write_text(json.dumps(data), encoding="utf-8")


def pipeline(out: Path, stages=ORDER, inputs=None) -> None:
    """Every stage passing, each started after the previous one finished."""
    for i, stage in enumerate(stages):
        write_result(out, stage, start=2 * i, finish=2 * i + 1, inputs=inputs)


def statuses(res: Result) -> dict:
    return {c.id: c.status for c in res.checks}


class ReportVerdict(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sxc_firstrun_report_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = config.load(DEMO_CONFIG)

    def run_report(self, cfg="demo") -> Result:
        return report.run(self.cfg if cfg == "demo" else cfg, argparse.Namespace(), self.tmp)

    def cli(self) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return sxc.main(["report", "--config", str(DEMO_CONFIG), "--out", str(self.tmp)])

    def test_complete_current_pipeline_passes(self):
        pipeline(self.tmp)
        res = self.run_report()
        self.assertEqual((res.status, res.exit_code()), ("pass", 0))
        self.assertEqual(set(statuses(res)), {f"stage:{s}" for s in ORDER})
        self.assertTrue(res.next_safe_action.startswith("every required stage ran after the stages it depends on"))
        self.assertIn("Overall: **PASS**", (self.tmp / "report.md").read_text(encoding="utf-8"))
        self.assertEqual(self.cli(), 0)

    def test_doctor_alone_is_not_a_pass(self):
        write_result(self.tmp, "doctor")
        res = self.run_report()
        self.assertEqual((res.status, res.exit_code()), ("not_run", 1))
        for stage in ("build", "reason", "cube", "verify"):
            check = next(c for c in res.checks if c.id == f"stage:{stage}")
            self.assertEqual((check.status, check.detail), ("not_run", {"reason": "missing", "required": True}))
        self.assertIn("Overall: **NOT_RUN**", (self.tmp / "report.md").read_text(encoding="utf-8"))
        self.assertEqual(self.cli(), 1)

    def test_demo_and_doctor_are_optional(self):
        pipeline(self.tmp, ("build", "reason", "cube", "verify"))
        res = self.run_report()
        self.assertEqual((res.status, res.exit_code()), ("pass", 0))
        self.assertEqual(set(statuses(res)), {"stage:build", "stage:reason", "stage:cube", "stage:verify"})
        self.assertTrue(any(n.startswith("stage doctor was not run") for n in res.not_proven))

    def test_a_present_optional_stage_that_failed_still_fails(self):
        pipeline(self.tmp)
        write_result(self.tmp, "doctor", checks=(("python", "pass"), ("privileges:no_write:part", "fail")), start=0, finish=1)
        res = self.run_report()
        self.assertEqual((statuses(res)["stage:doctor"], res.status), ("fail", "fail"))
        self.assertTrue(res.next_safe_action.startswith("fix doctor first (fail)"))

    DOCTOR_SAID = "table sxc_demo.part does not exist yet: for the demo, run `sxc.py demo` first"

    def with_doctor(self, minute: int, status: str = "fail") -> tuple[dict, str]:
        """report.json and report.md when doctor finished at this minute, and its advice was to run the demo."""
        pipeline(self.tmp)
        write_result(self.tmp, "doctor", (("privileges:select:part", status),), minute, minute, action=self.DOCTOR_SAID)
        code, js, md, found = self.report_and_audit()
        self.assertEqual((code, js["status"], found), ((0, "pass", []) if status == "pass" else (1, status, [])))
        return js, md

    def test_an_old_doctor_result_is_repeated_and_its_advice_is_not(self):
        """The first doctor said to run the demo, and after a complete pipeline the next step of report still said so."""
        for status in ("fail", "error"):
            with self.subTest(status):
                js, md = self.with_doctor(1, status)
                self.assertEqual(js["next_safe_action"],
                                 f"fix doctor first ({status}): its result is older than the result of verify, so rerun `sxc.py "
                                 "doctor` with the same --config, --out and --require, then rerun report",
                                 "without --require a component that failed becomes a NOT PROVEN line, and doctor passes")
                self.assertNotIn("run `sxc.py demo` first", md)
                self.assertEqual(js["stages"]["doctor"]["next_safe_action"], self.DOCTOR_SAID, "the record keeps what doctor said")

    def test_a_doctor_result_that_is_not_older_keeps_its_advice(self):
        for minute in (11, 12):                                    # as new as the result of verify, and newer
            with self.subTest(minute=minute):
                js, md = self.with_doctor(minute)
                self.assertEqual(js["next_safe_action"], "fix doctor first (fail): " + self.DOCTOR_SAID)
                self.assertIn("- doctor: " + self.DOCTOR_SAID, md)
        js, md = self.with_doctor(1, "pass")
        self.assertTrue(js["next_safe_action"].startswith("every required stage ran"))
        self.assertIn("- doctor: " + self.DOCTOR_SAID, md, "a doctor that passed keeps its line")

    def test_a_new_demo_load_makes_every_later_result_stale(self):
        pipeline(self.tmp)
        write_result(self.tmp, "demo", start=20, finish=21)           # README step 6: the dirty variant loaded last
        res = self.run_report()
        st = statuses(res)
        self.assertEqual({s: st[f"stage:{s}"] for s in ("build", "reason", "cube", "verify")},
                         dict.fromkeys(("build", "reason", "cube", "verify"), "not_run"))
        self.assertEqual(st["stage:demo"], "pass")
        self.assertEqual((res.status, res.exit_code()), ("not_run", 1))
        self.assertEqual(res.next_safe_action,
                         "rerun the stale stages (build, reason, cube, verify), in this order, then rerun report")
        self.assertEqual(self.cli(), 1)

    def test_verify_older_than_the_latest_cube_run_is_stale(self):
        pipeline(self.tmp)
        write_result(self.tmp, "cube", start=20, finish=21)           # the model was regenerated after verify
        res = self.run_report()
        verify = next(c for c in res.checks if c.id == "stage:verify")
        self.assertEqual((verify.status, verify.detail["reason"], verify.detail["after"], verify.detail["why"]),
                         ("not_run", "stale", "cube", "newer"))
        self.assertEqual(statuses(res)["stage:cube"], "pass")
        self.assertEqual(statuses(res)["stage:reason"], "pass")    # reason depends on build only
        self.assertEqual(res.next_safe_action, "rerun the stale stages (verify), in this order, then rerun report")

    def test_a_stale_failure_keeps_its_own_worse_status(self):
        pipeline(self.tmp)
        write_result(self.tmp, "build", checks=(("closure:has_component", "fail"),), start=4, finish=5)
        write_result(self.tmp, "demo", start=20, finish=21)
        build = next(c for c in self.run_report().checks if c.id == "stage:build")
        self.assertEqual((build.status, build.detail["reason"], build.detail["last_status"]), ("fail", "stale", "fail"))

    def test_a_result_without_readable_times_cannot_be_current(self):
        pipeline(self.tmp)
        data = json.loads((self.tmp / "verify" / "result.json").read_text(encoding="utf-8"))
        del data["started_at"]
        (self.tmp / "verify" / "result.json").write_text(json.dumps(data), encoding="utf-8")
        verify = next(c for c in self.run_report().checks if c.id == "stage:verify")
        self.assertEqual((verify.status, verify.detail["why"]), ("not_run", "no_timestamp"))

    def test_a_narrowed_verify_is_not_a_pass(self):
        pipeline(self.tmp)
        write_result(self.tmp, "verify", checks=(("v1:q04_depth_histogram", "pass"), ("scope:gold", "not_run")),
                     start=10, finish=11, action="rerun verify without --gold to check every gold query")
        res = self.run_report()
        self.assertEqual((statuses(res)["stage:verify"], res.status, res.exit_code()), ("not_run", "not_run", 1))
        self.assertEqual(res.next_safe_action,
                         "fix verify first (not_run): rerun verify without --gold to check every gold query")

    def test_reason_is_required_only_with_shapes_or_an_ontology(self):
        plain = self.tmp / "plain.toml"
        plain.write_text('version = 1\n[source]\nschemas = ["src"]\n[entities.item]\ntable = "src.item"\nkey = ["item_id"]\n',
                         encoding="utf-8")
        cfg = config.load(plain)
        self.assertEqual(report.required_stages(cfg), ["build", "cube", "verify"])
        self.assertEqual(report.required_stages(self.cfg), ["build", "reason", "cube", "verify"])
        self.assertEqual(report.required_stages(None), ["build", "reason", "cube", "verify"])
        # Each of the two alone is enough: a configuration with both (the demo) does not show that.
        base = plain.read_text(encoding="utf-8")
        alone = {
            "shapes": '[[shapes]]\nid = "item_checked"\ntarget = "item"\npath = "weight"\nmin_inclusive = 0\n',
            "ontology": '[entities.part]\ntable = "src.part"\nkey = ["part_id"]\n[hierarchies.has_part]\nedge = "part"\n'
                        'node = "item"\nparent = "parent_id"\nchild = "child_id"\nquantity = "qty"\n'
                        '[ontology]\nhierarchy = "has_part"\n'}
        for name, tables in alone.items():
            with self.subTest(only=name):
                only = config.loads((base + tables).encode("utf-8"), self.tmp / f"{name}.toml")
                self.assertEqual((bool(only.shapes), bool(only.ontology.hierarchy)), (name == "shapes", name == "ontology"))
                self.assertEqual(report.required_stages(only), ["build", "reason", "cube", "verify"])
        pipeline(self.tmp, ("build", "cube", "verify"), inputs=inputs_fingerprint(cfg))
        self.assertEqual(self.run_report(cfg).status, "pass")
        write_result(self.tmp, "reason", checks=(), start=3, finish=3, inputs=inputs_fingerprint(cfg))   # nothing to check
        res = self.run_report(cfg)
        self.assertEqual(res.status, "pass")
        self.assertNotIn("stage:reason", statuses(res))
        self.assertTrue(any(n.startswith("stage reason is optional for this configuration") for n in res.not_proven))
        js = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))
        self.assertEqual((js["stages"]["reason"]["required"], js["stages"]["reason"]["counted_as"]), (False, None))

    ITEMS = ('version = 1\n[source]\nschemas = ["src"]\n[entities.item]\ntable = "src.item"\nkey = ["item_id"]\n'
             '[entities.kind]\ntable = "src.kind"\nkey = ["kind_id"]\n')
    DATES = '[[shapes]]\nid = "dates"\ntarget = "item"\nsql_violation = "t.sent_on < t.made_on"\n'

    BOUND = '[[shapes]]\nid = "weight"\ntarget = "item"\npath = "weight"\nmin_inclusive = 0\n'

    def test_reason_is_required_only_when_it_can_compare_a_shape(self):
        """A configuration whose only rule is an sql_violation could never pass: reason has nothing to compare then. build
        and reason name the next stage by the same condition, so nobody is sent to a stage that report does not want, or
        told to add a rule to a configuration that needs none."""
        pairs, no_pair = "[verify]\nshacl_pairs = true\n", self.DATES.replace("t.made_on", "t.made_on - 1")
        bound = self.BOUND
        hierarchy = ('[hierarchies.within]\nedge = "item"\nnode = "kind"\nparent = "parent_id"\nchild = "child_id"\n'
                     'quantity = "qty"\n')
        ontology = hierarchy + '[ontology]\nhierarchy = "within"\n'
        without, asked = ["build", "cube", "verify"], ["build", "reason", "cube", "verify"]
        built, narrowed = Result("build"), Result("reason")
        built.add("closure:within", "pass", "")
        narrowed.add("scope:owl", "not_run", "", reason="excluded_by_only")
        for name, tables, required in (
                ("no shape and no ontology", hierarchy, without),
                ("an ontology and no shape", ontology, asked),
                ("one sql_violation", self.DATES, without),
                ("a class beside the predicate in one entry", self.DATES + 'path = "kind_id"\nclass = "kind"\n', without),
                ("shacl_pairs and a predicate that is no pair", no_pair + pairs, without),
                ("shacl_pairs and a pair", self.DATES + pairs, asked),
                ("another shape with a bound", self.DATES + bound, asked),
                ("an ontology", self.DATES + ontology, asked)):
            with self.subTest(name):
                cfg = config.loads((self.ITEMS + tables).encode("utf-8"), self.tmp / "crosscheck.toml")
                self.assertEqual(report.required_stages(cfg), required)
                self.assertEqual(list(seam_assembly._required_pipeline_stages(cfg)), required)
                step = stage_build.next_action(cfg, built)
                self.assertTrue(step.startswith(f"run `sxc.py {required[1]}`"), step)
                self.assertIn("run `sxc.py cube`" if required == without else ", then `sxc.py cube`", step)
                for res in (Result("reason"), narrowed):
                    step = stage_reason.next_action(cfg, res)
                    self.assertIn("nothing was compared", step)
                    self.assertEqual(step.endswith("report does not ask for reason then: run `sxc.py cube`"), required == without, step)
                    self.assertEqual("add [[shapes]]" in step, required == asked, step)

    def test_a_rule_that_only_sql_checks_can_pass_and_is_named(self):
        path = self.tmp / "crosscheck.toml"
        path.write_text(self.ITEMS + self.DATES, encoding="utf-8", newline="\n")
        cfg = config.load(path)
        inputs = inputs_fingerprint(cfg)
        line = "shacl:dates: no SHACL form (sql_violation); checked only in SQL (shape:dates in build)"

        def report_and_audit() -> tuple:
            res = self.run_report(cfg)
            with contextlib.redirect_stdout(io.StringIO()) as said:
                audit = sxc.main(["report-audit", "--config", str(path), "--out", str(self.tmp)])
            self.assertEqual(audit, 0, said.getvalue())
            return res.status, (self.tmp / "report.md").read_text(encoding="utf-8").count(line), res.not_proven.count(line)

        pipeline(self.tmp, ("build", "cube", "verify"), inputs=inputs)
        self.assertEqual(report_and_audit(), ("pass", 1, 1))
        write_result(self.tmp, "reason", checks=(), start=3, finish=3, not_proven=[line], inputs=inputs)
        self.assertEqual(report_and_audit(), ("pass", 1, 1), "reason ran and compared nothing: the line stays on the console")
        shutil.rmtree(self.tmp / "reason")
        write_result(self.tmp, "build", checks=(("shape:dates", "fail"),), start=0, finish=1, inputs=inputs)
        self.assertEqual(report_and_audit(), ("fail", 1, 1), "rows that violate the rule still fail")

    def test_a_result_of_reason_from_before_a_new_rule(self):
        """build names cube when report does not ask for reason, so the result of reason stays as old as it is. It does not
        count, whatever it says, and report-audit has no finding. It has one when the verdict needs reason, and when
        somebody writes into report.json that the old result counts."""
        path = self.tmp / "crosscheck.toml"

        def judged(tables: str, reason: str) -> tuple:
            """Overall status and findings of report-audit: reason ran before `tables` came into crosscheck.toml."""
            path.write_text(self.ITEMS + self.DATES, encoding="utf-8", newline="\n")
            write_result(self.tmp, "reason", checks=(("shacl:x", reason),), start=2, finish=3,
                         inputs=inputs_fingerprint(config.load(path)))
            path.write_text(self.ITEMS + self.DATES + tables, encoding="utf-8", newline="\n")
            cfg = config.load(path)
            for minute, stage in ((0, "build"), (4, "cube"), (6, "verify")):
                write_result(self.tmp, stage, start=minute, finish=minute + 1, inputs=inputs_fingerprint(cfg))
            return self.run_report(cfg).status, self.findings(path)

        second = self.DATES.replace('"dates"', '"late"').replace("t.made_on", "t.made_on - 1")
        for reason in ("pass", "fail", "not_run"):
            with self.subTest(reason=reason):
                self.assertEqual(judged(second, reason), ("pass", []))
        self.assertEqual(judged(second + self.BOUND, "pass"), ("not_run", ["source_text:reason.config"]))
        self.assertEqual(judged(second, "pass"), ("pass", []))
        view = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))
        view["stages"]["reason"]["counted_as"] = "pass"
        (self.tmp / "report.json").write_text(json.dumps(view), encoding="utf-8")
        self.assertEqual(self.findings(path), ["flag_mismatch:reason.counted_as"])

    def test_a_rule_that_is_newer_than_the_result_of_reason_is_named(self):
        """The old result of reason names the rules of then, so report.md had no line for a rule that came later."""
        def line(rule: str) -> str:
            return f"shacl:{rule}: no SHACL form (sql_violation); checked only in SQL (shape:{rule} in build)"

        path = self.tmp / "crosscheck.toml"
        late = self.DATES.replace('"dates"', '"late"').replace("t.made_on", "t.made_on - 1")
        for name, tables, named in (("one more rule", self.DATES + late, ("dates", "late")), ("renamed", late, ("late",)),
                                    ("the same rules", self.DATES, ("dates",))):
            with self.subTest(name):
                path.write_text(self.ITEMS + tables, encoding="utf-8", newline="\n")
                cfg = config.load(path)
                pipeline(self.tmp, ("build", "cube", "verify"), inputs=inputs_fingerprint(cfg))
                write_result(self.tmp, "reason", checks=(), start=2, finish=3, not_proven=[line("dates")],
                             inputs=dict(inputs_fingerprint(cfg), config_sha256="0" * 64))
                res = self.run_report(cfg)
                text = (self.tmp / "report.md").read_text(encoding="utf-8")
                self.assertEqual((res.status, self.findings(path)), ("pass", []))
                for rule in named:
                    self.assertEqual((rule, text.count(line(rule)), res.not_proven.count(line(rule))), (rule, 1, 1))

    def findings(self, path: Path) -> list[str]:
        """What report-audit finds in the report of this configuration."""
        with contextlib.redirect_stdout(io.StringIO()):
            sxc.main(["report-audit", "--config", str(path), "--out", str(self.tmp)])
        audit = json.loads((self.tmp / "report_audit" / "result.json").read_text(encoding="utf-8"))
        return [found for check in audit["checks"] for found in check["detail"]["finding_ids"]]

    def test_a_required_reason_names_these_rules_itself(self):
        """Then the line stands in the result of reason, and in report.md under `reason:`, and report does not repeat it."""
        line = "shacl:dates: no SHACL form (sql_violation); checked only in SQL (shape:dates in build)"
        for name, tables, listed in (("another shape has a SHACL form", self.DATES + self.BOUND, 1),
                                     ("the predicate is a property pair", self.DATES + "[verify]\nshacl_pairs = true\n", 0)):
            with self.subTest(name):
                path = self.tmp / "crosscheck.toml"
                path.write_text(self.ITEMS + tables, encoding="utf-8", newline="\n")
                cfg = config.load(path)
                pipeline(self.tmp, ("build", "reason", "cube", "verify"), inputs=inputs_fingerprint(cfg))
                write_result(self.tmp, "reason", start=2, finish=3, not_proven=[line] * listed, inputs=inputs_fingerprint(cfg))
                res = self.run_report(cfg)
                self.assertEqual((res.status, res.not_proven.count(line)), ("pass", 0))
                self.assertEqual((self.tmp / "report.md").read_text(encoding="utf-8").count(line), listed)

    def test_results_recorded_with_other_inputs_are_stale(self):
        """Editing crosscheck.toml or a gold query after a passing run, without rerunning, must not pass."""
        pipeline(self.tmp)
        self.assertEqual(self.run_report().status, "pass")
        other = dict(DEMO_INPUTS, config_sha256="0" * 64)
        pipeline(self.tmp, inputs=other)
        res = self.run_report()
        self.assertNotEqual(res.status, "pass")
        build = next(c for c in res.checks if c.id == "stage:build")
        self.assertEqual((build.status, build.detail["reason"], build.detail["why"]), ("not_run", "stale", "inputs_changed"))
        gold_only = dict(DEMO_INPUTS, gold_sha256="0" * 64)
        pipeline(self.tmp, inputs=gold_only)
        st = statuses(self.run_report())
        self.assertEqual((st["stage:build"], st["stage:cube"], st["stage:verify"]), ("pass", "pass", "not_run"))
        pipeline(self.tmp, inputs={})
        self.assertNotEqual(self.run_report().status, "pass")

    def report_and_audit(self) -> tuple[int, dict, str, list]:
        """Exit code, report.json, report.md and what report-audit finds, which derives the report a second time."""
        code = self.cli()
        with contextlib.redirect_stdout(io.StringIO()):
            sxc.main(["report-audit", "--config", str(DEMO_CONFIG), "--out", str(self.tmp)])
        audit = json.loads((self.tmp / "report_audit" / "result.json").read_text(encoding="utf-8"))
        return (code, json.loads((self.tmp / "report.json").read_text(encoding="utf-8")),
                (self.tmp / "report.md").read_text(encoding="utf-8"),
                [found for c in audit["checks"] for found in c["detail"].get("finding_ids", ["no audit"])])

    def test_a_stage_that_stopped_is_told_as_stopped_and_not_as_changed(self):
        """A stage that stops records no inputs. report took that for another crosscheck.toml, which nobody had changed."""
        own = "SXC_PG_DSN is not set. Set it, then rerun the stage"
        for stage, action in (("build", own), ("cube", ""), ("verify", own)):
            with self.subTest(stage):
                pipeline(self.tmp)
                start = 2 * ORDER.index(stage)
                write_result(self.tmp, stage, (("stage", "error"),), start, start + 1, action=action, inputs={})
                code, js, md, found = self.report_and_audit()
                self.assertEqual((code, js["status"], js["stages"][stage]["counted_as"], found), (1, "error", "error", []))
                self.assertEqual(js["stages"][stage]["stale"], {"after": "its own stop", "why": "stopped"})
                self.assertEqual(js["next_safe_action"], f"{stage} stopped, and {stage}/result.json says why: "
                                 + (action or f"correct that, then rerun {stage}"))
                self.assertIn(f"- {stage}: stale ({stage} stopped before it finished, see {stage}/result.json); rerun it", md)
                self.assertNotIn("different crosscheck.toml", md)

    def real_stop(self, exit_code: int, stage: str = "build") -> tuple[int, dict, str, list]:
        """report after a run of the stage, without a database."""
        with mock.patch.dict(os.environ), contextlib.redirect_stderr(io.StringIO()):
            for name in [n for n in os.environ if n.startswith(("SXC_", "PG"))]:
                del os.environ[name]
            self.assertEqual(sxc.main([stage, "--config", str(DEMO_CONFIG), "--out", str(self.tmp)]), exit_code)
            return self.report_and_audit()

    def test_an_interrupted_stage_and_an_unexpected_error_are_told_with_the_name_of_the_stage(self):
        """Their results hold no message that says what to do, and "rerun this stage" means report in the text of report."""
        for problem, told in (
                (KeyboardInterrupt(), "build was interrupted before it finished: rerun build"),
                (ValueError("SECRET"), "build ended with an unexpected error (ValueError): rerun build with SXC_DEBUG=1 to see where")):
            with self.subTest(told), mock.patch.object(stage_build, "run", side_effect=problem):
                code, js, md, found = self.real_stop(1)
                self.assertEqual((code, js["status"], js["stages"]["build"]["stale"]["why"], found), (1, "error", "stopped", []))
                self.assertEqual(js["next_safe_action"], told)
                self.assertIn("- build: stale (build stopped before it finished, see build/result.json); rerun it", md)
                self.assertNotIn("SECRET", md + json.dumps(js))
        with mock.patch.object(doctor, "run", side_effect=KeyboardInterrupt()):      # doctor is never stale
            self.assertEqual(self.real_stop(1, "doctor")[1]["next_safe_action"],
                             "fix doctor first (error): the run was interrupted before it finished: rerun doctor")
        pipeline(self.tmp)
        write_result(self.tmp, "cube", (("stage", "error"),), 8, 9, action="move these files and rerun this stage", inputs={})
        self.assertEqual(self.report_and_audit()[1]["next_safe_action"],
                         "cube stopped, and cube/result.json says why: move these files and rerun cube")

    def test_a_real_stop_of_a_stage_is_recognised(self):
        code, js, _md, found = self.real_stop(3)
        self.assertEqual((code, js["status"], js["stages"]["build"]["stale"]["why"], found), (1, "error", "stopped", []))
        own = json.loads((self.tmp / "build" / "result.json").read_text(encoding="utf-8"))["next_safe_action"]
        self.assertEqual(js["next_safe_action"], "build stopped, and build/result.json says why: " + own)

    def test_only_a_stop_is_told_as_a_stop(self):
        """What is told as another crosscheck.toml: other recorded inputs, also with an error among the checks, a result
        that recorded none, and one that cannot be read."""
        other = dict(DEMO_INPUTS, config_sha256="0" * 64)
        for name, check, inputs, code in (("passed", ("x", "pass"), other, "not_run"), ("an error", ("x", "error"), other, "error"),
                                          ("no inputs", ("x", "pass"), {}, "not_run"), ("neither", ("x", "error"), {}, "error"),
                                          ("unreadable", None, None, "error")):
            with self.subTest(name):
                pipeline(self.tmp)
                if check is None:
                    (self.tmp / "build" / "result.json").write_text("{", encoding="utf-8")
                else:
                    write_result(self.tmp, "build", (check,), 4, 5, inputs=inputs)
                exit_code, js, md, found = self.report_and_audit()
                self.assertEqual((exit_code, js["status"], js["stages"]["build"]["stale"], found),
                                 (1, code, {"after": "crosscheck.toml", "why": "inputs_changed"},
                                  ["source_text:build.config"] if inputs is other else []))
                self.assertIn("- build: stale (build ran with a different crosscheck.toml than the current files); rerun it", md)
                self.assertEqual(js["next_safe_action"],
                                 "rerun the stale stages (build, reason, cube, verify), in this order, then rerun report")

    def test_an_optional_stage_that_stopped_still_does_not_count(self):
        plain = self.tmp / "plain.toml"
        plain.write_text(self.ITEMS, encoding="utf-8", newline="\n")
        cfg = config.load(plain)
        pipeline(self.tmp, ("build", "cube", "verify"), inputs=inputs_fingerprint(cfg))
        write_result(self.tmp, "reason", (("stage", "error"),), 3, 3, action="install Java", inputs={})
        res = self.run_report(cfg)
        self.assertEqual((res.status, res.exit_code()), ("pass", 0))
        self.assertIn("stage reason is optional for this configuration and has no decisive result (reason stopped before it "
                      "finished, see reason/result.json); it does not count towards the overall status", res.not_proven)

    def test_staleness_follows_the_dependencies(self):
        self.assertEqual(report.DEPENDS, {"build": ("demo",), "reason": ("build",), "cube": ("build",),
                                          "verify": ("build", "cube")})
        pipeline(self.tmp)
        write_result(self.tmp, "build", start=20, finish=21)
        stale = report.staleness(report.read_results(self.tmp))
        self.assertEqual(stale, {"reason": {"after": "build", "why": "newer"}, "cube": {"after": "build", "why": "newer"},
                                 "verify": {"after": "build", "why": "newer"}})


if __name__ == "__main__":
    unittest.main()
