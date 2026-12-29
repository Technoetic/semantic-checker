"""Results count only for the `--universe` they were made with.

Why: an option of a universe gives other values under the same crosscheck.toml, so the SHA-256 of the file does not tell
its results from others. Until v0.67.0 `report` passed a project whose own values were wrong, because the results in the
folder came from a run with `--universe`, and `report-audit` agreed. Each test holds both sides: results of another
selection are refused by name, and results of the same one, or of none, count as before.

Pure Python over the demo configuration with synthetic stage results; no server is needed.
"""

from __future__ import annotations

import json
import shutil

from test_optional_stages import STAGES, ChallengeTest, DemoCase
from semantic_crosscheck import config, report

UNIVERSES = """
[decisions.firm]
[decisions.firm.options.total]
[decisions.firm.options.peak]
overrides = { "measures.firm_open_dated.agg" = "max" }

[universes.base]
decisions = { firm = "total" }
[universes.peak]
derived_from = "base"
decisions = { firm = "peak" }
"""
CHOICES = (None, "base", "peak")
AUDIT = ("T1_names", "T2_dependencies", "T3_source", "T4_numbers")


def words(universe) -> str:
    return f"with --universe {universe}" if universe else "without --universe"


def option(universe) -> list:
    return ["--universe", universe] if universe else []


class UniverseCase(DemoCase):
    def setUp(self):
        super().setUp()
        self.edit(append=UNIVERSES)

    def ran(self, universe=None, **other):
        """Results of a complete run in which everything passed: with this universe (None: without one), and the stages of
        `other` with another one."""
        self.pipeline()
        for stage in STAGES:
            chosen = other.get(stage, universe)
            if chosen:
                path = self.out / stage / "result.json"
                doc = json.loads(path.read_text(encoding="utf-8"))
                doc["inputs"]["universe"] = config.with_universe(self.cfg, chosen)[1]
                path.write_text(json.dumps(doc), encoding="utf-8", newline="\n")

    def report(self, universe=None, *more) -> tuple:
        """(exit code, console text, {stage: why it is stale})"""
        code, text = self.stage("report", *option(universe), *more)
        doc = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        return code, text, {entry["stage"]: entry["why"] for entry in doc["stale"]}


class ReportTest(UniverseCase):
    def test_only_results_of_the_same_selection_count(self):
        for made in CHOICES:
            for asked in CHOICES:
                with self.subTest(made=made, asked=asked):
                    self.ran(made)
                    code, text, stale = self.report(asked)
                    if made == asked:
                        self.assertEqual((code, stale), (0, {}), text)
                    else:
                        self.assertEqual((code, stale), (1, dict.fromkeys(STAGES, "universe_changed")), text)
                        self.assertIn(f"next: the stages ran {words(made)}: rerun report {words(made)} too. To judge the "
                                      f"configuration {words(asked)}, run build, reason, cube, verify {words(asked)} first\n", text)
                        self.assertIn(f"build ran {words(made)}, and this report did not",
                                      (self.out / "report.md").read_text(encoding="utf-8"))
                    self.assertEqual(self.stage("report-audit", *option(asked))[0], 0)

    def test_the_verdict_says_which_selection_it_is_about(self):
        for asked in CHOICES:
            with self.subTest(asked=asked):
                self.ran(asked)
                _code, text, _stale = self.report(asked)
                self.assertEqual(f"NOT PROVEN  this verdict is about --universe {asked}. crosscheck.toml without the overrides of "
                                 "its options was not judged\n" in text, bool(asked), text)

    def test_one_stage_of_another_selection_is_named(self):
        for made, other in (("peak", None), (None, "peak")):
            with self.subTest(verify=other):
                self.ran(made, verify=other)
                code, text, stale = self.report(made)
                self.assertEqual((code, stale), (1, {"verify": "universe_changed"}), text)
                self.assertIn("next: rerun the stale stages (verify), in this order, then rerun report. "
                              f"Run verify {words(made)}\n", text)
        self.ran(None, build="peak")
        code, text, stale = self.report()
        self.assertEqual((code, stale["build"], stale["verify"]), (1, "universe_changed", "stale_dependency"), text)
        self.assertIn(". Run build without --universe\n", text)

    def test_a_changed_file_stays_the_first_reason(self):
        """Nothing changes for a result of another configuration, and a changed option is a change of that file."""
        self.ran("peak")
        self.edit(('"measures.firm_open_dated.agg" = "max"', '"measures.firm_open_dated.agg" = "min"'))
        for asked in CHOICES:
            with self.subTest(asked=asked):
                code, text, stale = self.report(asked)
                self.assertEqual((code, stale), (1, dict.fromkeys(STAGES, "inputs_changed")), text)
                self.assertNotIn("--universe peak", text.partition("next: ")[2])


class ReportAuditTest(UniverseCase):
    def test_a_report_of_another_selection_is_not_compared(self):
        self.ran("peak")
        self.assertEqual(self.report("peak")[0], 0)
        for asked in CHOICES:
            with self.subTest(asked=asked):
                code, text = self.stage("report-audit", *option(asked))
                checks = self.result("report-audit")["by_id"]
                got = {name: (c["status"], c["detail"].get("reason")) for name, c in checks.items()}
                if asked == "peak":
                    self.assertEqual((code, {status for status, _reason in got.values()}), (0, {"pass"}), text)
                else:
                    self.assertEqual((code, got), (1, {f"meta_audit:{t}": ("not_run", "other_universe") for t in AUDIT}), text)
                    self.assertIn("next: report ran with --universe peak: rerun report-audit with --universe peak too\n", text)

    def test_a_report_without_a_selection_is_audited_as_before(self):
        self.ran()
        self.assertEqual(self.report()[0], 0)
        self.assertEqual(self.stage("report-audit")[0], 0)
        shutil.rmtree(self.out / "report")                      # its own result is gone, report.json is still there
        self.assertNotIn("other_universe", self.stage("report-audit", "--universe", "peak")[1])


class ImpactTest(UniverseCase):
    def impact(self, new, *more) -> tuple:
        """(must run again, reusable, paths of the changed entries, console text) of the project against the file `new`"""
        _code, text = self.stage("impact", "--config-new", new, *more)
        doc = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
        return doc["must_rerun_stages"], doc["reusable_stages"], [e["path"] for e in doc["changed_entries"]], text

    def test_the_options_apply_to_both_configurations(self):
        """sxc.py applies them to the first file only, so the same file was once a change of the option's own entry."""
        same = self.file("same.toml", self.cfg_path.read_text(encoding="utf-8"))
        for asked in CHOICES:
            with self.subTest(asked=asked):
                again, usable, changed, text = self.impact(same, *option(asked))
                self.assertEqual((again, usable, changed), ([], list(STAGES), []), text)
                self.assertEqual("NOT PROVEN  impact: both configurations were compared with the options of --universe" in text,
                                 bool(asked), text)
                self.ran(asked)
                self.assertEqual(self.report(asked, "--blast-radius", same)[0], 0)
                doc = json.loads((self.out / "report.json").read_text(encoding="utf-8"))["blast_radius"]
                self.assertEqual((doc["changed_count"], doc["must_rerun_stages"]), (0, []))

    def test_the_next_step_names_the_selection_again(self):
        new = self.file("new.toml", self.cfg_path.read_text(encoding="utf-8").replace("seed = 7", "seed = 8"))
        for asked in CHOICES:
            with self.subTest(asked=asked):
                again, _usable, changed, text = self.impact(new, *option(asked))
                self.assertEqual((again, changed), (list(STAGES), ["verify.seed"]))
                end = f" and --universe {asked}" if asked else ""
                self.assertIn(f"and `sxc.py verify` with the new configuration{end}\n", text)

    def test_a_new_configuration_without_this_universe(self):
        text = self.cfg_path.read_text(encoding="utf-8")
        plain = self.file("plain.toml", text[:text.index("\n[decisions.firm]")])
        again, usable, changed, text = self.impact(plain, "--universe", "peak")
        self.assertEqual((again, usable, changed), (list(STAGES), [], ["measures.firm_open_dated.agg"]), text)
        self.assertIn("NOT PROVEN  impact: the new configuration has no universe peak, so its entries were compared as the file has "
                      "them, and no result of a run with --universe peak counts for it\n", text)
        self.assertIn("and `sxc.py verify` with the new configuration\n", text)


class ChallengeResultsTest(UniverseCase):
    def test_challenge_verify_reads_only_results_of_the_same_selection(self):
        """`challenge build` reads the configuration alone, so building the statement again does not make them fit."""
        ChallengeTest.pinned(self)
        assumptions = ",".join(sorted(report.ASSUMPTION_CODES))
        for made in CHOICES:
            self.ran(made)
            self.report(made, "--permitted-assumptions", assumptions)
            for asked in CHOICES:
                with self.subTest(made=made, asked=asked):
                    self.assertEqual(self.stage("challenge", "build", *option(asked))[0], 0)
                    code, text = self.stage("challenge", "verify", *option(asked))
                    sources = self.result("challenge")["by_id"]["challenge:sources"]
                    if made == asked:
                        self.assertEqual((code, sources["detail"]["problems"]), (0, []), text)
                    else:
                        self.assertEqual((code, sources["status"]), (1, "fail"), text)
                        self.assertEqual(sources["detail"]["problems"], ["stage_universe_mismatch"])
                        self.assertIn(f"next: the stages ran {words(made)}: rerun `sxc.py challenge verify` {words(made)} too. ", text)
        self.ran("peak", verify=None)
        text = self.stage("challenge", "verify", "--universe", "peak")[1]
        self.assertIn("next: some stage results were made with another --universe: rerun these stages, then rerun "
                      "`sxc.py challenge verify`. Run verify with --universe peak\n", text)


class SelectionTest(UniverseCase):
    def test_doctor_reads_nothing_that_an_option_can_change(self):
        """report does not compare the universe of doctor: its result is the same with every selection."""
        self.assertNotIn("doctor", report.INPUTS)
        plain = report.staleness({"doctor": {"inputs": {}}}, {"universe": {"id": "peak"}})
        self.assertEqual(plain, {})
