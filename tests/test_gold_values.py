"""verify: a gold comparison without a single value is not a pass (gold_values).

Why: with an empty stock table, or with a filter that selects no row today, Cube answered NULL for every key, the gold SQL
coalesced to 0, zero_if_null called that equal, and verify passed: nothing about the measure had been compared. On a
full-scope run verify now adds one check, gold_values. It is not_run (no_values_compared) and names every measure whose
gold comparisons held no value on either side. A 0 that Cube returns is a value (the rows are there and add up to 0); a
NULL that zero_if_null turned into 0 is not. A run whose every gold comparison had zero rows is not_run as well
(no_rows_compared), also when no measure is involved. verify.accepted_gaps accepts a measure like any other gap and
leaves a not_proven line. A measure no gold query reads, and a run narrowed by --only or --gold, stay as they were.
A configuration with measures and nothing else (no gold query, shape, hierarchy or rule view) is not_run as well
(no_gold_queries): Cube was compared only with SQL made from the same entries, and a wrong column passed every stage.

These tests run verify without a database or Cube (see test_verify_evidence.VerifyRun). test_evidence_pg runs the same
situations against Cube, because the difference between NULL and 0 is Cube's answer.
"""

import json
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
import test_verify_evidence as unit
from semantic_crosscheck import challenge_contract, compare, config, evidence, report, stage_cube, stage_verify
from semantic_crosscheck.result import EXIT_FAIL, Result
from test_report_evidence import ORDER, STAGE_CHECKS, recorded, write_stage

CLEAN = {"measures": 4, "gold_queries": 5}
NEXT = ("{refs} held no value in any gold comparison (NULL, nothing counted, or no row at all): check {its} filter and load "
        "rows it selects, add a parameter set that reaches some, or list {it} in verify.accepted_gaps; then rerun verify")
ACCEPTED = "gold_values: {refs} held no value in any gold comparison; accepted by verify.accepted_gaps, so this is not proven"


def stock(on_hand, consigned) -> list:
    return [{"part_id": "p-1", "part_class": "raw", "on_hand": on_hand, "consigned": consigned}]


class FilledRowsTest(unittest.TestCase):
    """compare_rows counts, per gold column, the rows of either side that hold a value."""

    GOLD = SimpleNamespace(map={"k": "c.k", "v": "c.v"}, key=["k"], zero_if_null=["v"])

    def filled(self, gold, cube) -> int:
        return compare.compare_rows(self.GOLD, [{"k": 1, "v": gold}], [{"k": 1, "v": cube}])["filled_rows"]["v"]

    def test_a_cube_zero_is_a_value_and_a_cube_null_is_not(self):
        for gold, cube, holds in ((0, None, False), (None, None, False), (0, 0, True), (0, "0", True), (7, "7", True),
                                  (0, "0.00", True)):
            with self.subTest(gold=gold, cube=cube):
                self.assertEqual(self.filled(gold, cube) > 0, holds)

    def test_a_value_on_the_gold_side_alone_counts(self):
        """The comparison fails then; it did hold a value."""
        self.assertGreater(self.filled(7, None), 0)

    def test_rows_without_a_partner_count(self):
        gold, cube = [{"k": 1, "v": 0}], [{"k": 2, "v": "3"}]
        self.assertEqual(compare.compare_rows(self.GOLD, gold, cube)["filled_rows"], {"k": 2, "v": 1})
        self.assertEqual(compare.compare_rows(self.GOLD, [], [])["filled_rows"], {"k": 0, "v": 0})

    def test_check_details_leave_it_out(self):
        r = compare.compare_rows(self.GOLD, [{"k": 1, "v": 2}], [{"k": 1, "v": 2}])
        self.assertNotIn("filled_rows", stage_verify._detail(r))
        agg = stage_verify._Sweep()
        agg.add(0, r)
        agg.add(1, r)
        self.assertNotIn("filled_rows", agg.detail())
        self.assertEqual(agg.filled_rows, {"k": 4, "v": 4})


class GoldValuesRun(unit.VerifyRun):
    """cube[gold id] gives the Cube rows of every binding of that gold query; without it Cube answers the gold rows."""

    def setUp(self):
        super().setUp()
        self.cube: dict = {}

    def _run_binding(self, conn, client, cfg, g, params, cache=None, types=None):
        if g.id not in self.cube:
            return super()._run_binding(conn, client, cfg, g, params, cache, types)
        rows = self.rows[g.id]
        rows = rows(params) if callable(rows) else rows
        cube = self.cube[g.id]
        cube = cube(params) if callable(cube) else cube
        return compare.compare_rows(g, rows, [dict(r) for r in cube], types)

    def without_values(self, on_hand=(5, "5")):
        """q03_stock with a value for on_hand and none for consigned: 0 from the gold SQL, NULL from Cube."""
        self.rows["q03_stock"], self.cube["q03_stock"] = stock(on_hand[0], 0), stock(on_hand[1], None)

    def check(self, res):
        return next((c for c in res.checks if c.id == "gold_values"), None)

    def outcome(self, res) -> tuple:
        c = self.check(res)
        return c.status, c.config_ref, c.detail


class GoldValuesTest(GoldValuesRun):
    def test_measures_with_values_pass(self):
        res = self.verify()
        self.assertEqual(self.outcome(res), ("pass", "", CLEAN))
        self.assertEqual(res.status, "pass")
        self.assertEqual(self.lines(res, "gold_values"), [])
        self.assertEqual(res.checks[-1].id, "gold_values", "after every other check of the default mode")

    def test_a_measure_without_a_value_is_not_run_and_named(self):
        self.without_values()
        res = self.verify()
        self.assertEqual(self.outcome(res), ("not_run", "measures.consigned",
                                             {"reason": "no_values_compared", "empty": "measures.consigned", **CLEAN}))
        self.assertEqual({c.status for c in res.checks if c.id != "gold_values"}, {"pass"}, "every comparison still passes")
        self.assertEqual((res.status, res.exit_code()), ("not_run", EXIT_FAIL))
        self.assertIn("NOT_RUN gold_values  [measures.consigned]  reason=no_values_compared empty=measures.consigned",
                      sxc._summary(res, None, False))
        self.assertEqual(res.next_safe_action, NEXT.format(refs="measures.consigned", its="its", it="it"))
        self.assertEqual(self.status(res, "m_consigned.value"), ("gap", "no_values"), "the facet reason stays")

    def test_two_measures_are_named_in_configuration_order(self):
        self.rows["q03_stock"], self.cube["q03_stock"] = stock(0, 0), stock(None, None)
        res = self.verify()
        self.assertEqual(self.outcome(res), ("not_run", "measures.on_hand",
                                             {"reason": "no_values_compared", "empty": "measures.on_hand, measures.consigned",
                                              **CLEAN}))
        self.assertEqual(res.next_safe_action,
                         NEXT.format(refs="measures.on_hand, measures.consigned", its="their", it="them"))

    def test_zero_is_a_value(self):
        """Stock rows with quantity 0: both sides say 0, and Cube's 0 comes from rows."""
        self.rows["q03_stock"], self.cube["q03_stock"] = stock(0, 0), stock("0", "0")
        res = self.verify()
        self.assertEqual((self.outcome(res), res.status), (("pass", "", CLEAN), "pass"))

    def test_a_count_of_zero_counted_nothing(self):
        """A total over a count measure without a row is 0 in Cube, not NULL, so a 0 of a count is no value."""
        self.cfg.measures["consigned"].agg = "count"
        self.rows["q03_stock"], self.cube["q03_stock"] = stock(5, 0), stock("5", "0")
        res = self.verify()
        self.assertEqual((self.outcome(res)[0], self.outcome(res)[2]["empty"]), ("not_run", "measures.consigned"))
        shutil.rmtree(self.out)
        self.rows["q03_stock"], self.cube["q03_stock"] = stock(5, 2), stock("5", "2")
        self.assertEqual(self.outcome(self.verify()), ("pass", "", CLEAN))

    def test_one_comparison_with_a_value_is_enough(self):
        self.bindings["q03_stock"] = [("values", {"part_class": c}) for c in ("raw", "product")]
        self.rows["q03_stock"] = lambda p: stock(5, 3 if p["part_class"] == "product" else 0)
        self.cube["q03_stock"] = lambda p: stock("5", "3" if p["part_class"] == "product" else None)
        self.assertEqual(self.outcome(self.verify()), ("pass", "", CLEAN))

    def test_a_reader_whose_comparisons_had_no_row(self):
        self.rows["q05_firm_window"] = []
        res = self.verify()
        self.assertEqual(self.outcome(res), ("not_run", "measures.firm_open_dated",
                                             {"reason": "no_values_compared", "empty": "measures.firm_open_dated", **CLEAN}))
        self.assertEqual(self.status(res, "m_firm_open_dated.value"), ("gap", "no_rows_compared"))

    def test_a_mutant_kill_does_not_replace_the_comparison(self):
        """Without a FIRM order the facet m_firm_open_dated.ts of q05 can still be `detected` by an authored kill of a
        mutant; the measure had no value all the same."""
        self.mutants = ([("v4:measure_filter_drop:firm_open_dated", "pass", "measures.firm_open_dated",
                          {"witness": 3, "killed_by": "v1:q05_firm_window", "detection": "authored"})], [])
        self.rows["q05_firm_window"] = []
        res = self.verify()
        self.assertEqual(self.status(res, "m_firm_open_dated.value"), ("detected", ""))
        self.assertEqual((self.outcome(res)[0], self.outcome(res)[2]["empty"]), ("not_run", "measures.firm_open_dated"))

    def test_a_generated_gold_query_counts_like_an_authored_one(self):
        self.without_values()
        self.gold_file("q03_stock", "SELECT t.part_id FROM sxc_demo.stock t WHERE " + unit.ON_HAND)
        res = self.verify()
        self.assertEqual(self.gold(res, "q03_stock")["kind"], "generated")
        self.assertEqual(self.outcome(res)[2]["empty"], "measures.consigned")


class AcceptedTest(GoldValuesRun):
    def test_the_element_or_its_value_facet_accepts_the_measure(self):
        for entry in ("measures.consigned", "m_consigned.value"):
            with self.subTest(entry=entry):
                shutil.rmtree(self.out, ignore_errors=True)
                self.cfg.verify.accepted_gaps = [entry]
                self.without_values()
                res = self.verify()
                self.assertEqual(self.outcome(res), ("pass", "", {**CLEAN, "accepted_empty": "measures.consigned"}))
                self.assertEqual(self.lines(res, "gold_values"), [ACCEPTED.format(refs="measures.consigned")])
                self.assertEqual(res.status, "pass")

    def test_another_facet_of_the_measure_does_not_accept_it(self):
        self.cfg.verify.accepted_gaps = ["part+m_consigned", "measures.on_hand"]
        self.without_values()
        self.assertEqual(self.outcome(self.verify())[2]["empty"], "measures.consigned")

    def test_only_the_listed_measure_is_accepted(self):
        self.cfg.verify.accepted_gaps = ["measures.consigned"]
        self.rows["q03_stock"], self.cube["q03_stock"] = stock(0, 0), stock(None, None)
        res = self.verify()
        self.assertEqual(self.outcome(res), ("not_run", "measures.on_hand",
                                             {"reason": "no_values_compared", "empty": "measures.on_hand", **CLEAN,
                                              "accepted_empty": "measures.consigned"}))
        self.assertEqual(self.lines(res, "gold_values"), [ACCEPTED.format(refs="measures.consigned")])

    def test_an_accepted_measure_with_values_says_nothing(self):
        self.cfg.verify.accepted_gaps = ["measures.consigned"]
        res = self.verify()
        self.assertEqual((self.outcome(res), self.lines(res, "gold_values")), (("pass", "", CLEAN), []))


class NotJudgedTest(GoldValuesRun):
    def test_a_measure_no_gold_query_reads_stays_disclosed(self):
        q03 = next(g for g in self.cfg.gold if g.id == "q03_stock")
        del q03.map["consigned"]
        q03.zero_if_null.remove("consigned")
        q03.cube_query["measures"] = ["m_on_hand.value"]
        res = self.verify()
        self.assertEqual(self.outcome(res), ("pass", "", {"measures": 3, "gold_queries": 5}))
        self.assertEqual(self.status(res, "m_consigned.value"), ("gap", "no_gold_reads"))
        self.assertEqual(len(self.lines(res, "measures.consigned: no authored evidence for")), 1)

    def test_a_reader_that_did_not_run_is_judged_by_its_own_check(self):
        self.rows["q05_firm_window"] = "error"
        res = self.verify()
        self.assertEqual(self.outcome(res), ("pass", "", {"measures": 3, "gold_queries": 4}))
        self.assertEqual(res.status, "error")
        shutil.rmtree(self.out)
        del self.rows["q05_firm_window"]
        self.assertEqual(self.outcome(self.verify(closure_status="fail"))[2], {"measures": 3, "gold_queries": 2},
                         "firm_open is read by a gold query over the closure that did not build")

    def test_a_narrowed_run_has_no_such_check_and_stays_not_run(self):
        self.without_values()
        for only, gold in ((["v1", "v2"], None), (["v1", "v2", "v3"], None), (None, ["q03_stock"])):
            with self.subTest(only=only, gold=gold):
                shutil.rmtree(self.out, ignore_errors=True)
                res = self.verify(only=only, gold=gold)
                self.assertIsNone(self.check(res))
                self.assertEqual(res.status, "not_run")

    def test_without_a_gold_query_that_ran_there_is_no_such_check(self):
        self.cfg.gold = []
        self.assertIsNone(self.check(self.verify()))


class MeasuresAloneTest(GoldValuesRun):
    """Since 0.68.0 build passes a configuration with measures alone, so without a gold query a wrong column passed `report`."""

    NEXT = ("crosscheck.toml has no [[gold]] entry, so Cube was compared only with SQL made from the same file, which does not "
            "show a wrong column or filter of {refs}: add a [[gold]] query that reads {it} (references/config.md), or list {it} in "
            "verify.accepted_gaps; then rerun build, cube and verify")

    def setUp(self):
        super().setUp()
        self.had = {name: getattr(self.cfg, name) for name in ("gold", "shapes")} | {"hierarchies": dict(self.cfg.hierarchies)}
        self.cfg.gold, self.cfg.shapes, self.cfg.ontology = [], [], type(self.cfg.ontology)()
        self.cfg.hierarchies.clear()
        for m in self.cfg.measures.values():
            m.closure_join = ""

    def verify(self, **options):
        shutil.rmtree(self.out, ignore_errors=True)
        return super().verify(**options)

    def test_the_run_does_not_pass_and_names_the_measures(self):
        res, names = self.verify(), ", ".join(f"measures.{m}" for m in self.cfg.measures)
        self.assertEqual(self.outcome(res), ("not_run", "measures.firm_open",
                                             {"reason": "no_gold_queries", "empty": names, "measures": 0, "gold_queries": 0}))
        self.assertEqual({c.status for c in res.checks if c.id != "gold_values"}, {"pass"}, "every comparison still passes")
        self.assertEqual((res.status, res.exit_code()), ("not_run", EXIT_FAIL))
        self.assertEqual(res.next_safe_action, self.NEXT.format(refs=names, it="them"))

    def test_measures_that_are_accepted_are_left_out(self):
        self.cfg.verify.accepted_gaps = ["measures.firm_open", "m_firm_open_dated.value", "measures.on_hand"]
        res = self.verify()
        self.assertEqual((self.outcome(res)[1], self.outcome(res)[2]["empty"]), ("measures.consigned", "measures.consigned"))
        self.assertEqual(res.next_safe_action, self.NEXT.format(refs="measures.consigned", it="it"))
        self.cfg.verify.accepted_gaps = [f"measures.{m}" for m in self.cfg.measures]
        res = self.verify()
        self.assertEqual((self.check(res), res.status), (None, "pass"))
        self.assertEqual(len([n for n in res.not_proven if "accepted by verify.accepted_gaps, so this is not proven" in n]), 4)

    def test_a_configuration_that_build_makes_something_for_passes_as_before(self):
        for change in ({"shapes": self.had["shapes"]}, {"hierarchies": self.had["hierarchies"]},
                       {"data_rules": SimpleNamespace(views=True)}):
            with self.subTest(list(change)):
                with mock.patch.multiple(self.cfg, **change):
                    res = self.verify()
                self.assertEqual((self.check(res), res.status), (None, "pass"))

    def test_a_narrowed_run_and_one_with_a_gold_query_are_as_before(self):
        self.assertIsNone(self.check(self.verify(only=["v1", "v2", "v3"])))
        self.cfg.gold = [g for g in self.had["gold"] if g.id == "q05_firm_window"]
        res = self.verify()
        self.assertEqual((self.outcome(res), res.status), (("pass", "", {"measures": 1, "gold_queries": 1}), "pass"))

    def test_the_cube_stage_says_what_is_missing(self):
        """It said "run `sxc.py verify` to compare the gold queries with Cube", also where there are none."""
        res = Result("cube")
        res.add("cube:meta", "pass", "")
        self.assertEqual(stage_cube._next_action(res, self.cfg, set(), self.out),
                         "add a [[gold]] query (references/config.md) and rerun build and cube, or run `sxc.py verify` without one: "
                         "it then compares Cube only with SQL made from the same crosscheck.toml, which does not show a wrong column "
                         "or filter")
        self.cfg.gold = self.had["gold"]
        self.assertEqual(stage_cube._next_action(res, self.cfg, set(), self.out),
                         "run `sxc.py verify` to compare the gold queries with Cube")


class NoRowsTest(GoldValuesRun):
    """Every gold comparison of the run had zero rows on both sides."""

    def hierarchy_only(self, *accepted: str):
        self.cfg.gold = [g for g in self.cfg.gold if g.id in ("q01_explosion", "q04_depth_histogram")]
        self.rows["q01_explosion"] = self.rows["q04_depth_histogram"] = []
        self.cfg.verify.accepted_gaps = list(accepted)
        return self.verify()

    def test_nothing_was_compared(self):
        res = self.hierarchy_only()
        self.assertEqual(self.outcome(res), ("not_run", "gold[0] q01_explosion",
                                             {"reason": "no_rows_compared", "empty_gold": "q01_explosion, q04_depth_histogram",
                                              "measures": 0, "gold_queries": 2}))
        self.assertEqual(res.status, "not_run")
        self.assertEqual(res.next_safe_action,
                         "every gold comparison had zero rows on both sides (q01_explosion, q04_depth_histogram), so nothing "
                         "was compared: check the data and the parameters and strata of these gold queries, then rerun verify")

    def test_one_comparison_with_a_row_is_enough(self):
        self.cfg.gold = [g for g in self.cfg.gold if g.id in ("q01_explosion", "q04_depth_histogram")]
        self.rows["q01_explosion"] = []
        res = self.verify()
        self.assertEqual(self.outcome(res), ("pass", "", {"measures": 0, "gold_queries": 2}))
        self.assertEqual(len(self.lines(res, "gold:q01_explosion: every comparison that ran")), 1, "disclosed as before")

    def test_accepted_only_when_everything_they_compare_is(self):
        res = self.hierarchy_only("has_component_closure.pairs", "has_component_closure.max_depth")
        self.assertEqual(self.outcome(res)[2]["empty_gold"], "q01_explosion", "q01 compares more facets than q04")
        shutil.rmtree(self.out)
        res = self.hierarchy_only("hierarchies.has_component")
        self.assertEqual(self.outcome(res), ("pass", "", {"measures": 0, "gold_queries": 2,
                                                          "accepted_empty_gold": "q01_explosion, q04_depth_histogram"}))
        self.assertEqual(self.lines(res, "gold_values"), [
            "gold_values: every gold comparison had zero rows on both sides (q01_explosion, q04_depth_histogram); accepted by "
            "verify.accepted_gaps, so nothing they compare is proven"])

    def test_measures_are_named_first(self):
        self.rows = {g.id: [] for g in self.cfg.gold}
        res = self.verify()
        self.assertEqual((self.outcome(res)[2]["reason"], self.outcome(res)[2]["empty"]),
                         ("no_values_compared", "measures.firm_open, measures.firm_open_dated, measures.on_hand, "
                                                "measures.consigned"))


class RequireModeTest(GoldValuesRun):
    def test_both_checks_speak_and_gold_evidence_stays_last(self):
        self.cfg.verify.gold_observation = "require"
        self.without_values()
        res = self.verify()
        ids = [c.id for c in res.checks]
        self.assertEqual(ids[ids.index("gold_values") + 1:], [f"gold_evidence:{e}" for e in (
            "measures.firm_open", "measures.firm_open_dated", "measures.on_hand", "measures.consigned",
            "hierarchies.has_component", "ontology.class_column")])
        by_id = {c.id: c for c in res.checks}
        self.assertEqual((by_id["gold_values"].status, by_id["gold_evidence:measures.consigned"].detail["reason"]),
                         ("not_run", "no_values"))


class CatalogueTest(unittest.TestCase):
    def test_the_check_has_an_evidence_rule_and_the_challenge_statement_knows_it(self):
        self.assertEqual(evidence.check_kind("verify", "gold_values", {}), "structural")
        cfg = config.load(pgfixture.DEMO_CONFIG)
        expected = challenge_contract.expected_statement(cfg)
        expected["required"] = {"verify": expected["required"]["verify"]}
        verify = {"checks": [{"id": "gold_values", "status": "pass"}]
                  + [{"id": f"v1:{g.id}", "status": "pass"} for g in cfg.gold]}
        got = challenge_contract.statement_check(cfg, {}, {"expected": expected}, Path("."), results_override={"verify": verify})
        self.assertEqual((got["status"], got["unknown_ids"], got["missing_ids"]), ("pass", [], []))

    def test_report_does_not_pass_over_it(self):
        with tempfile.TemporaryDirectory(prefix="sxc_t_values_") as tmp:
            out = Path(tmp)
            for minute, stage in enumerate(ORDER):
                checks = list(STAGE_CHECKS[stage])
                if stage == "verify":
                    checks.append(("gold_values", "not_run", "measures.consigned",
                                   {"reason": "no_values_compared", "empty": "measures.consigned", **CLEAN}))
                write_stage(out, stage, checks, minute, recorded() if stage == "verify" else None)
            res = report.run(config.load(pgfixture.DEMO_CONFIG), types.SimpleNamespace(), out)
            self.assertEqual((res.status, res.exit_code()), ("not_run", EXIT_FAIL))
            self.assertIn("reason=no_values_compared empty=measures.consigned", (out / "report.md").read_text(encoding="utf-8"))
            self.assertNotIn("p-1", json.dumps(res.to_dict()))


if __name__ == "__main__":
    unittest.main()
