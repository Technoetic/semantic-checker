"""report says which parts of the configuration nothing compares with a second source.

Why: a mistake that crosscheck.toml and the gold SQL share passes every stage, and so does a rule that is too weak or
missing, because its SQL view, SHACL and OWL checks read the same entry. README and design.md say so; the report of such a
run did not. It now counts the gold queries with authored expected rows (the expect stage compares them) and names the
rules, up to five. No status changes.

FingerprintTest holds the sentence that every byte of crosscheck.toml and the gold files counts.
"""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import config, evidence
from semantic_crosscheck.result import inputs_fingerprint
from test_report_evidence import ORDER, STAGE_CHECKS, recorded, run_report, write_stage

GOLD_LINE = "  EVIDENCE  gold queries with authored expected rows: "
RULE_LINE = "  EVIDENCE  rules without independent evidence: "
CASE = """
[[gold.expect]]
source = "{source}"
{spec}params = {{ part_class = "raw" }}
rows = [{{ part_id = "P-1", part_class = "raw", on_hand = 1, consigned = 0 }}]
"""
AUTHORED = CASE.format(source="authored", spec='spec = "order book, page 1"\n')
CAPTURED = CASE.format(source="captured", spec="")


class ProjectTest(unittest.TestCase):
    """The demo configuration in a folder of its own, with results of every stage that belong to it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sxc_t_scope_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", self.tmp / "gold")
        self.config, self.out = self.tmp / "crosscheck.toml", self.tmp / "out"
        self.text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")

    def write(self, text: str) -> None:
        self.config.write_text(text, encoding="utf-8", newline="\n")
        inputs = inputs_fingerprint(config.load(self.config))
        for i, stage in enumerate(ORDER):
            write_stage(self.out, stage, STAGE_CHECKS[stage], 2 * i, recorded() if stage == "verify" else None, inputs)

    def report(self) -> tuple[int, str]:
        return run_report(self.out, config_file=self.config)

    def line(self, start: str) -> str:
        code, console = self.report()
        self.assertEqual(code, 0, console)
        found = [line for line in console.split("\n") if line.startswith(start)]
        self.assertLessEqual(len(found), 1)
        return found[0][len(start):] if found else ""

    def after_gold(self, gold_id: str, case: str) -> str:
        """The demo configuration with a [[gold.expect]] case at the end of one gold query."""
        head, tail = self.text.split(f'id = "{gold_id}"', 1)
        mine, more, rest = tail.partition("\n[[gold]]")
        return head + f'id = "{gold_id}"' + mine.rstrip("\n") + "\n" + case + more + rest


class ExpectedRowsTest(ProjectTest):
    def test_the_demo_has_no_expected_rows(self):
        self.write(self.text)
        self.assertEqual(self.line(GOLD_LINE), "0 of 5 (separate stage: expect)")

    def test_one_authored_case_counts_and_a_captured_one_does_not(self):
        for case, count, ids in ((AUTHORED, 1, ["q03_stock"]), (AUTHORED + AUTHORED.replace("P-1", "P-2"), 1, ["q03_stock"]),
                                 (CAPTURED, 0, [])):
            with self.subTest(case=case):
                self.write(self.after_gold("q03_stock", case))
                self.assertEqual(self.line(GOLD_LINE), f"{count} of 5 (separate stage: expect)")
                self.assertEqual(json.loads((self.out / "report.json").read_text(encoding="utf-8"))["evidence"]["expected_rows"],
                                 {"gold": 5, "authored": ids})
                self.assertIn(f"\n- Gold queries with authored expected rows: {count} of 5 (separate stage: `expect`). ",
                              (self.out / "report.md").read_text(encoding="utf-8"))


class RulesTest(ProjectTest):
    def test_the_rules_of_the_demo_are_named(self):
        self.write(self.text)
        self.assertTrue(self.line(RULE_LINE).startswith(
            "5 (shapes[0] child_exists, shapes[1] qty_positive, shapes[2] stock_nonnegative, shapes[3] open_le_total, "
            "ontology.no_children[0]); every check of a rule reads the same entry"))

    def test_five_names_then_a_count(self):
        self.write(self.text.replace("[ontology]", '[[shapes]]\nid = "one_more"\ntarget = "stock"\npath = "qty"\n'
                                                   "min_inclusive = 0\n\n[ontology]"))
        self.assertIn("6 (shapes[0] child_exists, shapes[1] qty_positive, shapes[2] stock_nonnegative, shapes[3] "
                      "open_le_total, shapes[4] one_more, and 1 more);", self.line(RULE_LINE))

    def test_without_rules_or_gold_queries_there_is_no_line(self):
        cfg = config.load(pgfixture.DEMO_CONFIG)
        cfg.shapes, cfg.gold, cfg.ontology.no_children = [], [], []
        self.assertEqual(evidence.from_configuration(cfg), {"expected_rows": {"gold": 0, "authored": []},
                                                            "rules_without_independent_evidence": []})
        ev = {**evidence.summarise({"verify": []}, [], [], None), **evidence.from_configuration(cfg)}
        for text in evidence.console_lines(ev) + evidence.render_md(ev):
            self.assertNotIn("expected rows:", text)
            self.assertNotIn("independent evidence", text)

    def test_a_report_without_verify_says_neither(self):
        self.write(self.text)
        shutil.rmtree(self.out / "verify")
        code, console = self.report()
        self.assertEqual(code, 1)
        self.assertNotIn("EVIDENCE", console)

    def test_report_audit_notices_a_changed_count(self):
        self.write(self.text)
        self.report()

        def audit() -> int:
            with contextlib.redirect_stdout(io.StringIO()):
                return sxc.main(["report-audit", "--config", str(self.config), "--out", str(self.out)])
        self.assertEqual(audit(), 0)
        path = self.out / "report.json"
        right = path.read_text(encoding="utf-8")
        for key, value in (("expected_rows", {"gold": 5, "authored": ["q03_stock"]}), ("rules_without_independent_evidence", [])):
            with self.subTest(key=key):
                changed = json.loads(right)
                changed["evidence"][key] = value
                path.write_text(json.dumps(changed), encoding="utf-8")
                self.assertEqual(audit(), 1)


class FingerprintTest(ProjectTest):
    def test_a_comment_or_a_line_end_makes_results_stale_and_the_old_bytes_make_them_current(self):
        self.write(self.text)
        self.assertEqual(self.report()[0], 0)
        gold = self.tmp / "gold" / "q03_stock.sql"
        for path, wanted in ((self.config, {"build", "reason", "cube", "verify"}), (gold, {"verify"})):
            before = path.read_bytes()
            for change in (lambda raw: raw + (b"# note\n" if path == self.config else b"-- note\n"),
                           lambda raw: raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") if b"\r\n" not in raw
                           else raw.replace(b"\r\n", b"\n")):
                path.write_bytes(change(before))
                code, console = self.report()
                stale = {line.split("stage:")[1].split()[0] for line in console.split("\n") if "why=inputs_changed" in line}
                self.assertEqual((code, stale), (1, wanted), console)
                path.write_bytes(before)
                self.assertEqual(self.report()[0], 0)


if __name__ == "__main__":
    unittest.main()
