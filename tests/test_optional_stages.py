"""Optional stages that gave a wrong answer or could never pass: challenge, impact, census, constant-sensitivity.

Why: on 27 December 2026 the optional stages were run on ordinary projects. `challenge verify` asked for a SHACL check
of a rule that has no SHACL form, so it could not pass for the demo. `impact` called stages reusable that `report` then
refused. `census` failed because of a second configuration file in a folder `tests`. `constant-sensitivity` failed for a
gold query that states a limit itself, and passed when it had looked at nothing. Each class below holds both sides: the
ordinary case that has to pass, and the planted mistake or gap that still has to be named.

Pure Python over the demo configuration with synthetic stage results; no server is needed.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import challenge_contract, config, report, stage_reason
from semantic_crosscheck.result import Result, inputs_fingerprint

DEMO = pgfixture.ROOT / "demo"
STAGES = ("build", "reason", "cube", "verify")


class DemoCase(unittest.TestCase):
    """A copy of the demo configuration in a temporary folder, and the stages started like a user starts them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.project = self.tmp / "project"
        shutil.copytree(DEMO, self.project)
        self.cfg_path = self.project / "crosscheck.toml"
        self.out = self.project / ".sxc"

    @property
    def cfg(self):
        return config.load(self.cfg_path)

    def edit(self, *pairs, append="", path=None):
        """Replace texts of the configuration, each of which has to be there exactly once."""
        path = path or self.cfg_path
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        path.write_text(text + append, encoding="utf-8", newline="\n")

    def file(self, name: str, text: str) -> Path:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def stage(self, *argv):
        """(exit code, console text) of a stage that uses the configuration of the project."""
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sxc.main([argv[0], *map(str, argv[1:]), "--config", str(self.cfg_path)])
        return code, text.getvalue()

    def result(self, stage: str) -> dict:
        """The result.json of a stage, with its checks by id under `by_id`."""
        doc = json.loads((self.out / stage.replace("-", "_") / "result.json").read_text(encoding="utf-8"))
        return {**doc, "by_id": {c["id"]: c for c in doc["checks"]}}

    def pipeline(self, leave_out=()):
        """Results of the four pipeline stages as they are after a complete run in which everything passed."""
        cfg = self.cfg
        checks = {"build": [f"closure:{h}" for h in cfg.hierarchies] + [f"shape:{s.id}" for s in cfg.shapes],
                  "reason": list(stage_reason.expected_checks(cfg, stage_reason.PARTS)),
                  "cube": ["cube:model"], "verify": [f"v1:{g.id}" for g in cfg.gold]}
        for stage in STAGES:
            res = Result(stage, inputs=inputs_fingerprint(cfg))
            for check_id in checks[stage]:
                if f"{stage}/{check_id}" not in leave_out:
                    res.add(check_id, "pass")
            res.write(self.out)


class ChallengeTest(DemoCase):
    """`challenge verify` asks for the checks that the stages really make for a configuration."""

    def pinned(self):
        """[challenge] with a file that allows every assumption and every dependency that is there."""
        cfg = self.cfg
        text = "schema_version = 1\nallowed_assumptions = " + json.dumps(sorted(report.ASSUMPTION_CODES)) + "\n"
        for row in challenge_contract.observed_dependencies(cfg, self.out):
            text += f'\n[[dependencies]]\nname = "{row["name"]}"\nversion = "{row["version"]}"\n'
        spec = self.file("challenge.toml", text)
        digest = hashlib.sha256(spec.read_bytes()).hexdigest()
        self.edit(append=f'\n[challenge]\nspec = "challenge.toml"\nsha256 = "{digest}"\n')

    def verified(self, leave_out=()):
        """challenge verify after a complete run; returns (exit code, console text, result)."""
        self.pipeline(leave_out)
        self.stage("report", "--permitted-assumptions", ",".join(sorted(report.ASSUMPTION_CODES)))
        self.assertEqual(self.stage("challenge", "build")[0], 0)
        code, text = self.stage("challenge", "verify")
        return code, text, self.result("challenge")

    def test_the_demo_with_its_sql_rule_passes_all_five_checks(self):
        self.assertTrue(any(s.sql_violation for s in self.cfg.shapes))
        self.pinned()
        code, text, res = self.verified()
        self.assertEqual({c["id"]: c["status"] for c in res["checks"]},
                         {f"challenge:{n}": "pass" for n in ("sources", "statement", "assumptions", "dependencies", "manifest")}, text)
        self.assertEqual(code, 0)
        self.assertIn("NOT PROVEN  challenge:statement: looks whether every expected check is in the stage results, not "
                      "whether it passed", text)

    def test_a_check_that_is_not_there_is_named(self):
        self.pinned()
        # the rule in SQL is still covered: by the check of `build`, the only stage that evaluates it
        for missing in ("build/shape:open_le_total", "reason/shacl:qty_positive", "verify/v1:q01_explosion",
                        "build/closure:has_component"):
            with self.subTest(missing=missing):
                code, text, res = self.verified(leave_out=(missing,))
                statement = res["by_id"]["challenge:statement"]
                self.assertEqual((code, statement["status"], statement["detail"]["missing_ids"]), (1, "fail", [missing]))
                self.assertIn(f"next: these checks are not in the stage results: {missing}", text)

    def test_property_pairs_are_expected_only_where_reason_compares_them(self):
        want = lambda: challenge_contract.expected_statement(self.cfg)["required"]["reason"]   # noqa: E731
        plain = ["shacl:child_exists", "shacl:qty_positive", "shacl:stock_nonnegative"]
        self.assertEqual(want(), plain)
        self.edit(("[verify]\n", "[verify]\nshacl_pairs = true\n"))
        self.assertEqual(want(), sorted([*plain, "shacl:pair:open_le_total"]))
        self.edit(('sql_violation = "t.qty_open > t.qty_total"', 'sql_violation = "t.qty_open > t.qty_total + 1"'))
        self.assertEqual(want(), plain)

    def test_every_shape_is_expected_exactly_where_the_stages_check_it(self):
        reason = set(stage_reason.expected_checks(self.cfg, ["shacl"]))
        required = challenge_contract.expected_statement(self.cfg)["required"]
        for shape in self.cfg.shapes:
            self.assertIn(f"shape:{shape.id}", required["build"])
            self.assertEqual(f"shacl:{shape.id}" in required["reason"], f"shacl:{shape.id}" in reason, shape.id)

    def test_the_expected_checks_come_from_the_configuration_and_not_from_the_stored_document(self):
        self.pinned()
        code, text, _res = self.verified()
        self.assertEqual(code, 0, text)
        path = self.out / "challenge" / "challenge.json"
        good = json.loads(path.read_text(encoding="utf-8"))

        def store(reason_checks):
            doc = json.loads(json.dumps(good))
            doc["expected"]["required"]["reason"] = reason_checks
            doc["statement_sha256"] = challenge_contract._sha({k: v for k, v in doc.items() if k != "statement_sha256"})
            path.write_text(json.dumps(doc), encoding="utf-8")
            return self.stage("challenge", "verify"), self.result("challenge")["by_id"]

        # a document of v0.67.0, which asked for the check that cannot exist: outdated, not a missing check
        (code, text), by_id = store(["shacl:child_exists", "shacl:open_le_total", "shacl:qty_positive", "shacl:stock_nonnegative"])
        self.assertEqual((code, by_id["challenge:sources"]["status"], by_id["challenge:statement"]["status"]), (1, "fail", "pass"))
        self.assertIn("run `sxc.py challenge build`", text)
        # a document that asks for nothing does not make a missing check good
        self.pipeline(leave_out=("reason/shacl:qty_positive",))
        (code, text), by_id = store([])
        self.assertEqual((code, by_id["challenge:sources"]["status"], by_id["challenge:statement"]["status"]), (1, "fail", "fail"))

    def test_without_the_list_of_assumptions_the_next_step_says_how_to_get_it(self):
        self.pinned()
        self.pipeline()
        self.stage("report")
        self.stage("challenge", "build")
        code, text = self.stage("challenge", "verify")
        self.assertEqual((code, self.result("challenge")["by_id"]["challenge:assumptions"]["status"]), (1, "not_run"))
        self.assertIn("next: run `sxc.py report --permitted-assumptions LIST`", text)


if __name__ == "__main__":
    unittest.main()
