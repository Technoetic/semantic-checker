"""guardrail: a receipt passes only for the run its commitment describes.

Why: `guardrail receipt` passed without a single result under --out, with a commitment for `--only v1 --gold q01` over
the results of a full run, and over results that another configuration had produced. Each time it printed that the
committed safeguard rules "were executed on the recorded results", which was not true. A receipt now needs executed
checks in every required stage, the committed files in every recorded stage that depends on them (configuration,
verification engine and data revision query; verify also gold SQL, build also the data rules it evaluates), and the
committed scope; report --guardrail-check applies the same rules to the results it reads.

Pure Python over the demo configuration with synthetic stage results; no server is needed.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pgfixture
import sxc
from semantic_crosscheck import config, flashprove, mutate, report
from semantic_crosscheck.result import EXIT_FAIL, EXIT_PASS, Result, inputs_fingerprint

DEMO = pgfixture.ROOT / "demo"
NOTE = ("guardrail: this receipt proves that the committed safeguard rules were executed on the recorded results; it "
        "does not prove their effectiveness or the legitimacy of the safeguard policy")
RUN = {"build": [("shape:qty_positive", "pass"), ("closure:has_component", "pass")],
       "reason": [("shacl:meta:generated", "pass"), ("v5:closure:has_component", "pass")],
       "cube": [("cube:model", "pass")],
       "verify": [("v1:q01_explosion", "pass"), ("v3:total:m_on_hand.value", "pass"), ("v4:suite", "pass")]}
EXECUTED = sum(len(checks) for checks in RUN.values())
GOLD = ["q01_explosion", "q02_where_used", "q03_stock", "q04_depth_histogram", "q05_firm_window"]
DATA_RULES = """version = 1

[[rule]]
id = "qty_below_zero"
kind = "row"
entity = "stock"
severity = "violation"
where = [{ column = "qty", op = "lt", value = "0" }]
"""


def without_gold(*kept):
    return [(f"scope:gold:{g}", "not_run") for g in GOLD if g not in kept]


def report_args(**over):
    base = dict(permitted_assumptions=None, epistemic_audit=False, spec_lock=None, require_doctor=False,
                failure_attribution=False, blast_radius=None, guardrail_check=None)
    return SimpleNamespace(**{**base, **over})


class GuardrailCase(unittest.TestCase):
    """The demo configuration in a temporary folder and stage results that carry its fingerprint."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        shutil.copytree(DEMO, self.tmp / "demo")
        self.cfg_path = self.tmp / "demo" / "crosscheck.toml"
        self.out = self.tmp / "out"

    @property
    def cfg(self):
        return config.load(self.cfg_path)

    def write(self, checks=None, inputs=None, only=RUN):
        """One result per stage of `only`: RUN's checks unless `checks` has other ones for the stage, and the current
        fingerprint updated with `inputs[stage]`."""
        now = inputs_fingerprint(self.cfg)
        for stage in only:
            res = Result(stage, inputs={**now, **(inputs or {}).get(stage, {})})
            for check_id, status in (checks or {}).get(stage, RUN[stage]):
                res.add(check_id, status)
            res.write(self.out)

    def commit(self, name="commit.json", **scope):
        path = self.tmp / name
        args = SimpleNamespace(**{"receipt": str(path), "only": None, "gold": None, "operators": None, **scope})
        res = flashprove.run_guardrail_commit(self.cfg, args, self.out)
        return res.checks[0], path

    def committed(self, **scope):
        check, path = self.commit(**scope)
        self.assertEqual(check.status, "pass", check.detail)
        return path

    def receipt(self, commit, **args):
        return flashprove.run_guardrail_receipt(self.cfg, SimpleNamespace(commit=str(commit), receipt=None, **args),
                                                self.out)

    def assert_refused(self, res, reason, **detail):
        check = res.checks[0]
        self.assertEqual((res.status, check.id, check.detail.get("reason")), ("fail", "guardrail:receipt", reason),
                         check.detail)
        for key, value in detail.items():
            self.assertEqual(check.detail.get(key), value)
        self.assertEqual(res.not_proven, [], "a receipt that proves nothing claims nothing")
        self.assertTrue(res.next_safe_action)
        written = json.loads((self.out / "guardrail" / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual((written["status"], written["reason"]), ("fail", reason))


class ReceiptTest(GuardrailCase):
    def test_the_committed_run_passes(self):
        commit = self.committed()
        self.write()
        res = self.receipt(commit)
        self.assertEqual(res.status, "pass", res.checks[0].detail)
        self.assertEqual(res.not_proven, [NOTE])
        self.assertEqual(res.checks[0].detail["executed_checks"], EXECUTED)
        written = json.loads((self.out / "guardrail" / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual((written["status"], written["executed_check_count"]), ("pass", EXECUTED))

    def test_no_result_at_all(self):
        self.assert_refused(self.receipt(self.committed()), "no_check_executed", executed_checks=0)

    def test_checks_that_reached_no_verdict_are_not_executed(self):
        commit = self.committed()
        for status in ("not_run", "error"):
            with self.subTest(status=status):
                self.write({stage: [(check_id, status) for check_id, _status in checks]
                            for stage, checks in RUN.items()})
                self.assert_refused(self.receipt(commit), "no_check_executed", executed_checks=0)

    def test_a_missing_stage_is_named(self):
        commit = self.committed()
        for stage in RUN:
            with self.subTest(stage=stage):
                shutil.rmtree(self.out, ignore_errors=True)
                self.write(only=[s for s in RUN if s != stage])
                self.assert_refused(self.receipt(commit), "stage_not_executed", missing=stage)
        with self.subTest(stage="reason and verify without a verdict"):
            self.write({"reason": [("stage", "error")], "verify": [("stage", "error")]})
            self.assert_refused(self.receipt(commit), "stage_not_executed", missing="reason, verify")

    def test_results_of_another_configuration(self):
        self.write()
        self.cfg_path.write_text(self.cfg_path.read_text(encoding="utf-8") + "# another configuration\n",
                                 encoding="utf-8", newline="\n")
        self.assert_refused(self.receipt(self.committed()), "stage_inputs_differ", commitment_match=True,
                            differs="build: configuration; reason: configuration; cube: configuration; "
                                    "verify: configuration")

    def test_results_of_other_gold_sql(self):
        self.write()
        sql = self.cfg.gold[0].sql_path(self.cfg)
        sql.write_text(sql.read_text(encoding="utf-8") + "-- edited\n", encoding="utf-8", newline="\n")
        commit = self.committed()
        self.assert_refused(self.receipt(commit), "stage_inputs_differ", differs="verify: gold SQL")
        self.write(only=["verify"])
        self.assertEqual(self.receipt(commit).status, "pass", "no other stage reads gold SQL, so none has to run again")

    def configure(self, old, new):
        text = self.cfg_path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1)
        self.cfg_path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")

    def test_results_of_another_revision_query(self):
        """The commitment holds the query under its rules, so results from before an edit of it are another run."""
        self.configure("[source]\n", '[source]\ndata_revision_sql_file = "revision.sql"\n')
        query = self.cfg_path.with_name("revision.sql")
        query.write_text("SELECT max(order_id) FROM sxc_demo.sales_order\n", encoding="utf-8", newline="\n")
        self.write()
        self.assertEqual(self.receipt(self.committed()).status, "pass")
        query.write_text("SELECT 1\n", encoding="utf-8", newline="\n")
        self.assert_refused(self.receipt(self.committed()), "stage_inputs_differ",
                            differs="; ".join(f"{stage}: data revision query" for stage in RUN))

    def test_results_of_other_data_rules(self):
        """build evaluates the data-rules file with views = true and records its hash. Without views only the separate
        data-rules stage reads it, whose result a receipt does not bind."""
        rules = self.cfg_path.with_name("rules.toml")
        self.configure("[entities.part]\n", '[data_rules]\nfile = "rules.toml"\nviews = true\n\n[entities.part]\n')
        rules.write_text(DATA_RULES, encoding="utf-8", newline="\n")
        ran = {"build": {"data_rules_sha256": hashlib.sha256(rules.read_bytes()).hexdigest()}}
        self.write(inputs=ran)
        self.assertEqual(self.receipt(self.committed()).status, "pass")
        self.assertIn('value = "0"', DATA_RULES)
        rules.write_text(DATA_RULES.replace('value = "0"', 'value = "5"'), encoding="utf-8", newline="\n")
        commit = self.committed()
        self.assert_refused(self.receipt(commit), "stage_inputs_differ", differs="build: data rules")
        self.write()
        self.assert_refused(self.receipt(commit), "stage_inputs_differ", differs="build: data rules")
        self.configure("views = true\n", "views = false\n")
        self.write()
        self.assertEqual(self.receipt(self.committed()).status, "pass")

    def test_a_single_stage_of_another_run(self):
        commit = self.committed()
        for inputs, label in (({"engine_sha256": "0" * 64}, "verification engine"), ({"config_sha256": ""}, "configuration"),
                              ({"universe": {"id": "alternative"}}, "universe")):
            with self.subTest(label=label):
                self.write(inputs={"cube": inputs})
                self.assert_refused(self.receipt(commit), "stage_inputs_differ", differs=f"cube: {label}")

    def test_a_narrower_commitment_does_not_describe_a_full_run(self):
        self.write()
        self.assert_refused(self.receipt(self.committed(only="v1", gold=["q01_explosion"])), "scope_differs",
                            differs="verify parts: committed v1, ran v1, v2, v3, v4; gold queries: committed "
                                    f"q01_explosion, ran {', '.join(GOLD)}")

    def test_a_full_commitment_does_not_describe_a_narrowed_run(self):
        commit = self.committed()
        narrowed = {"verify": [*RUN["verify"], ("scope:v2", "not_run"), *without_gold("q01_explosion", "q03_stock")]}
        self.write(narrowed)
        self.assert_refused(self.receipt(commit), "scope_differs",
                            differs="verify parts: committed v1, v2, v3, v4, ran v1, v3, v4; gold queries: committed "
                                    f"{', '.join(GOLD)}, ran q01_explosion, q03_stock")
        self.write({"reason": [*RUN["reason"], ("scope:owl", "not_run")]})
        self.assert_refused(self.receipt(commit), "scope_differs",
                            differs="reason parts: committed shacl, owl, ran shacl")

    def test_a_narrowed_run_with_the_committed_scope_passes(self):
        self.write({"verify": [("v1:q01_explosion", "pass"), ("scope:v2", "not_run"), ("scope:v3", "not_run"),
                               ("scope:v4", "not_run"), *without_gold("q01_explosion", "q03_stock")]})
        commit = self.committed(only="v1, v1", gold=["q03_stock", "q01_explosion"])
        res = self.receipt(commit)
        self.assertEqual(res.status, "pass", res.checks[0].detail)
        self.assertEqual(res.not_proven, [NOTE], "the parts left out are the committed scope, not an open point")

    def test_naming_everything_is_the_full_scope(self):
        self.write()
        commit = self.committed(only="v4,v3,v2,v1", gold=GOLD, operators=",".join(mutate.OPERATORS))
        self.assertEqual(self.receipt(commit).status, "pass")

    def test_open_and_failed_checks_are_said(self):
        commit = self.committed()
        self.write({"verify": [*RUN["verify"], ("v3:rowset:m_on_hand", "not_run"), ("v1:q03_stock", "error")]})
        res = self.receipt(commit)
        self.assertEqual(res.status, "pass")
        self.assertEqual(res.not_proven, [
            f"guardrail: this receipt proves that {EXECUTED} of the {EXECUTED + 2} recorded checks were executed as "
            "committed; the other 2 did not run or stopped with an error. It does not prove the effectiveness of the "
            "committed safeguard rules or the legitimacy of the safeguard policy"])
        self.write({"verify": [*RUN["verify"], ("v1:q03_stock", "fail")]})
        res = self.receipt(commit)
        self.assertEqual((res.status, res.checks[0].detail["failed"]), ("pass", 1))
        self.assertEqual(res.not_proven, [NOTE, "guardrail: 1 of the executed checks failed; the receipt says that they "
                                                "were executed, not that they passed"])

    def test_the_commitment_is_compared_with_the_current_files(self):
        commit = self.committed()
        sql = self.cfg.gold[0].sql_path(self.cfg)
        sql.write_text(sql.read_text(encoding="utf-8") + "-- edited\n", encoding="utf-8", newline="\n")
        self.write()
        self.assert_refused(self.receipt(commit), "commitment_mismatch", differs="gold SQL", commitment_match=False,
                            mismatch_fields=["gold_sha256"])

    def test_an_edited_commitment(self):
        self.write()
        path = self.committed(only="v1")
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["scope"]["only"] = []
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assert_refused(self.receipt(path), "commitment_mismatch", differs="commitment")
        for change in ({"gold_sha256": None}, {"scope": {"only": []}}, {"scope": None}, {"note": "x"},
                       {"scope": {"only": ["a secret value"], "gold": [], "operators": []}}):
            with self.subTest(change=change):
                bad = {**doc, **change}
                path.write_text(json.dumps({k: v for k, v in bad.items() if v is not None}), encoding="utf-8")
                res = self.receipt(path)
                self.assertEqual((res.status, res.checks[0].detail), ("fail", {"reason": "commit_format_invalid"}))
                self.assertEqual(res.not_proven, [])
                self.assertTrue(res.next_safe_action)


class CommitTest(GuardrailCase):
    def test_a_scope_that_no_run_can_have_is_refused(self):
        every = ", ".join(mutate.OPERATORS)
        for scope, detail in (
                ({"only": "v1,v9"}, {"reason": "scope_unknown", "option": "--only", "allowed": "v1, v2, v3, v4"}),
                ({"gold": ["q99"]}, {"reason": "scope_unknown", "option": "--gold", "allowed": ", ".join(GOLD)}),
                ({"operators": "measure_filter_drop"},
                 {"reason": "operators_not_configured", "option": "--operators", "configured": every})):
            with self.subTest(scope=scope):
                check, path = self.commit(**scope)
                self.assertEqual((check.id, check.status, check.detail), ("guardrail:commit", "error", detail))
                self.assertFalse(path.exists(), "nothing is committed")

    def test_the_configured_operators_can_be_named(self):
        text = self.cfg_path.read_text(encoding="utf-8")
        self.assertEqual(text.count('mutation_operators = "default"'), 1)
        self.cfg_path.write_text(text.replace('mutation_operators = "default"',
                                              'mutation_operators = ["measure_filter_drop", "dated_shift_one_day"]'),
                                 encoding="utf-8", newline="\n")
        self.write()
        self.assertEqual(self.receipt(self.committed(operators="dated_shift_one_day,measure_filter_drop")).status, "pass")
        check, _path = self.commit(operators="measure_filter_drop")
        self.assertEqual(check.detail["reason"], "operators_not_configured")

    def test_a_file_of_another_kind_is_not_overwritten(self):
        """In `commit` --receipt names the commitment, in `receipt` the receipt: a mix-up must not cost a file."""
        before = self.cfg_path.read_bytes()
        check, _path = self.commit(name="demo/crosscheck.toml")
        self.assertEqual((check.status, check.detail["reason"]), ("error", "file_of_another_kind"))
        self.assertEqual(self.cfg_path.read_bytes(), before)
        self.write()
        commit = self.committed()
        before = commit.read_bytes()
        res = flashprove.run_guardrail_receipt(self.cfg, SimpleNamespace(commit=str(commit), receipt=str(commit)),
                                               self.out)
        self.assertEqual((res.status, res.checks[0].detail["reason"], res.checks[0].detail["receipt_written"]),
                         ("fail", "file_of_another_kind", False))
        self.assertEqual(commit.read_bytes(), before)
        self.committed()                                           # its own kind is written again
        self.assertEqual(self.receipt(commit).status, "pass")
        self.assertEqual(self.receipt(commit).status, "pass")


class ReportTest(GuardrailCase):
    def go(self, receipt=None):
        res = report.run(self.cfg, report_args(guardrail_check=str(receipt or self.out / "guardrail" / "receipt.json")),
                         self.out)
        check, = [c for c in res.checks if c.id == "guardrail:receipt"]
        summary = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([line for line in summary["not_proven"] if line.startswith("guardrail:")],
                         [NOTE] if check.status == "pass" else [], "the claim stands next to a pass only")
        return res, check, summary

    def test_a_passing_receipt_and_its_results(self):
        self.write()
        self.receipt(self.committed())
        res, check, _summary = self.go()
        self.assertEqual((check.status, res.status), ("pass", "pass"), check.detail)
        self.assertEqual(check.detail["executed_checks"], EXECUTED)

    def test_the_rules_of_the_receipt_hold_in_report_too(self):
        """A receipt file is only as good as the results next to it: report judges them again."""
        self.write()
        narrow = self.committed(only="v1", gold=["q01_explosion"])
        self.receipt(narrow)
        res, check, summary = self.go()
        self.assertEqual((check.status, check.detail["reason"]), ("fail", "scope_differs"))
        self.assertEqual(res.status, "fail")
        self.assertIn("guardrail", summary["next_safe_action"], "every stage passed, so the receipt is the next step")

        self.receipt(self.committed())
        self.write(inputs={"verify": {"config_sha256": "0" * 64}})
        _res, check, _summary = self.go()
        self.assertEqual((check.detail["reason"], check.detail["differs"]), ("stage_inputs_differ", "verify: configuration"))

        shutil.rmtree(self.out / "verify")
        _res, check, _summary = self.go()
        self.assertEqual((check.detail["reason"], check.detail["missing"]), ("stage_not_executed", "verify"))

    def test_results_that_changed_after_the_receipt(self):
        self.write()
        self.receipt(self.committed())
        self.write({"verify": [*RUN["verify"], ("v1:q03_stock", "pass")]})
        _res, check, summary = self.go()
        self.assertEqual((check.status, check.detail["reason"]), ("fail", "results_changed"))
        self.assertFalse(check.detail["executed_ids_match"])
        self.assertIn("guardrail receipt", summary["next_safe_action"])

    def test_a_receipt_that_failed_is_not_accepted_after_the_missing_run(self):
        commit = self.committed()
        self.assert_refused(self.receipt(commit), "no_check_executed")
        self.write()
        _res, check, _summary = self.go()
        self.assertEqual((check.status, check.detail["reason"]), ("fail", "results_changed"))
        self.receipt(commit)
        self.assertEqual(self.go()[1].status, "pass")

    def test_a_receipt_marked_as_failed(self):
        self.write()
        self.receipt(self.committed())
        path = self.out / "guardrail" / "receipt.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**doc, "status": "fail"}), encoding="utf-8")
        self.assertEqual(self.go()[1].detail["reason"], "receipt_not_passed")


class ConsoleTest(GuardrailCase):
    def run_cli(self, *argv):
        text = io.StringIO()
        with redirect_stdout(text), redirect_stderr(text):
            code = sxc.main(["guardrail", *map(str, argv), "--config", str(self.cfg_path), "--out", str(self.out)])
        return code, text.getvalue()

    def test_the_reason_and_the_next_step_are_printed(self):
        commit = self.tmp / "commit.json"
        self.assertEqual(self.run_cli("commit", "--receipt", commit)[0], EXIT_PASS)
        code, text = self.run_cli("receipt", "--commit", commit)
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("reason=no_check_executed", text)
        self.assertIn("next: run build, reason, cube, verify with the committed configuration and this --out, then "
                      "guardrail receipt", text)
        self.assertNotIn("NOT PROVEN", text)
        self.write()
        code, text = self.run_cli("receipt", "--commit", commit)
        self.assertEqual(code, EXIT_PASS, text)
        self.assertIn(f"NOT PROVEN  {NOTE}", text)

    def test_a_refused_scope_is_printed(self):
        code, text = self.run_cli("commit", "--receipt", self.tmp / "commit.json", "--only", "v-9")
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("reason=scope_unknown option=--only allowed=v1, v2, v3, v4", text)
        self.assertNotIn("v-9", text, "a typed value is not repeated")  # the name of a temporary folder has no hyphen



if __name__ == "__main__":
    unittest.main()
