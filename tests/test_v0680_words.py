"""The next step names what is missing or wrong instead of leaving it to a code or a general sentence: the member of a hierarchy
that no gold query compares (surviving V4 mutants)."""

import unittest

import pgfixture  # noqa: F401 - puts the package on sys.path
from semantic_crosscheck import stage_verify
from semantic_crosscheck.result import Result

H = "hierarchies.contains"
GENERAL = "; add a gold query, a mapped column or a stratum that would, then rerun verify (do not drop the operator)"


class SurvivorTest(unittest.TestCase):
    """A first gold query of an own hierarchy without depth, path count and a column of the descendant: three mutants
    survived, and the step said only that some column was missing."""

    def step(self, *checks) -> str:
        res = Result("verify")
        for cid, ref, detail in checks:
            res.add(cid, detail.pop("status", "fail"), ref, witness=4, **{"killed_by": "", **detail})
        return stage_verify._next_action(res)

    def test_every_member_that_no_gold_query_compares_is_named_at_once(self):
        def survivor(operator, facet, **more):
            return f"v4:{operator}:contains", H, {"facet": facet, "gold_comparing": [], **more}

        depth = survivor("closure_depth_shift", "contains_closure.min_depth")
        self.assertEqual(self.step(depth), (
            "v4:closure_depth_shift:contains survived: no replayed suite item detects this kind of error in hierarchies.contains, and "
            "no authored gold query compares contains_closure.min_depth. Return what is named here in a gold query and add it to "
            "cube_query and map of that query, then rerun build, cube and verify (do not drop the operator)"))
        self.assertIn("compares contains_closure.min_depth, contains_closure.path_count, contains_descendant (any column). ", self.step(
            survivor("closure_depth_shift", "contains_closure.min_depth"), survivor("closure_path_count_one", "contains_closure.path_count"),
            survivor("closure_end_swap", "contains_descendant.*")))
        # detected, compared by a gold query, or of a measure: not among the missing ones
        self.assertIn("compares contains_closure.min_depth. ", self.step(
            survivor("closure_depth_shift", "contains_closure.min_depth"),
            survivor("closure_path_count_one", "contains_closure.path_count", status="pass", killed_by="v1:a"),
            survivor("closure_qty_single_path", "contains_closure.qty", killed_by="v3:total:m_x.value"),
            survivor("closure_end_swap", "contains_descendant.*", gold_comparing=["a"]),
            ("v4:dated_shift_one_day:late", "measures.late", {"facet": "m_late.ts", "gold_comparing": []})))

    def test_a_member_that_a_gold_query_compares_is_not_asked_for_again(self):
        said = self.step(("v4:closure_path_count_one:contains", H, {"facet": "contains_closure.path_count", "gold_comparing": ["a"]}))
        self.assertEqual(said, "v4:closure_path_count_one:contains survived: no replayed suite item detects this kind of error in "
                               "hierarchies.contains (gold queries that compare contains_closure.path_count: a)" + GENERAL)

    def test_other_survivors_keep_the_general_step(self):
        for cid, ref, detail in (("v4:closure_depth_shift:contains", H, {}), ("v4:closure_depth_shift:contains", H, {"facet": ""}),
                                 ("v4:dated_shift_one_day:late", "measures.late", {"facet": "m_late.ts", "gold_comparing": []}),
                                 ("v4:measure_agg_to_max:x", "measures.x", {"facet": "m_x.value", "gold_comparing": ["a"]})):
            with self.subTest(cid, **detail):
                self.assertEqual(self.step((cid, ref, dict(detail))),
                                 f"{cid} survived: no replayed suite item detects this kind of error in {ref}{GENERAL}")


if __name__ == "__main__":
    unittest.main()
