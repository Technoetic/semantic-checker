"""verify: a check that the run left out is an error, not a shorter list (expected_checks).

Why: the V3 tests are derived from the generated Cube model. When a defect in the generator declared the joins between
part and its measures one_to_many instead of one_to_one, the three pair tests of the demo vanished, verify passed with
44 instead of 47 checks, report said PASS, and no line told that anything was missing. verify now reads off the
configuration alone which V1, V2 and scope checks, closure comparisons, totals and pair tests a run must have, and adds
a missing one as an error (expected_check_missing). The list must never ask for a test that a sound model does not
have, so the last class holds it against the models that the real generator makes of other configurations.

These tests run verify without a database or Cube (see test_verify_evidence.VerifyRun).
"""

import copy
import unittest
from unittest import mock

import pgfixture
import sxc
import test_mutate
import test_verify
import test_verify_evidence as unit
from semantic_crosscheck import config, console, cube_gen, shape_q, stage_verify
from semantic_crosscheck.result import EXIT_FAIL

NODE_PAIRS = {"v3:pair:m_firm_open.value+m_on_hand.value": "measures.firm_open, measures.on_hand",
              "v3:pair:m_firm_open.value+m_consigned.value": "measures.firm_open, measures.consigned",
              "v3:pair:m_on_hand.value+m_consigned.value": "measures.on_hand, measures.consigned"}
CLOSURE_PAIR = {"v3:pair:has_component_closure.qty+m_firm_open.value": "measures.firm_open"}
NEXT = ("{ref}: the run left out the check {cid}. Rerun cube, then verify; if the check is still missing, that is a defect "
        "in semantic-crosscheck, not in your data: reinstall the plugin, and report it if it stays")


class ExpectedRun(unit.VerifyRun):
    def lost(self, res) -> dict:
        """{check id: configuration entry} of the checks that the run reported as left out."""
        found = [c for c in res.checks if c.detail.get("reason") == "expected_check_missing"]
        self.assertEqual({(c.status, tuple(c.detail)) for c in found} - {("error", ("reason",))}, set())
        return {c.id: c.config_ref for c in found}

    def change_model(self, change):
        """The stage results of a sound run with `change` applied to the cubes ({name: cube}) of the generated model."""
        model = self.write_stages()
        cubes = {c["name"]: c for c in model["cubes"]}
        change(cubes)
        cube_gen.write_model({"cubes": list(cubes.values())}, self.out / "cube" / "model")


class LostTestsTest(ExpectedRun):
    def test_a_sound_run_loses_nothing(self):
        res = self.verify()
        self.assertEqual((self.lost(res), res.status), ({}, "pass"))

    def test_joins_of_the_wrong_kind_cannot_drop_the_pair_tests(self):
        def one_to_many(cubes):
            for join in cubes["part"]["joins"]:
                self.assertEqual(join["relationship"], "one_to_one")
                join["relationship"] = "one_to_many"

        self.change_model(one_to_many)
        res = self.verify()
        self.assertEqual(self.lost(res), NODE_PAIRS)
        self.assertEqual({c.status for c in res.checks if c.id not in NODE_PAIRS}, {"pass"}, "nothing else notices it")
        self.assertEqual((res.status, res.exit_code()), ("error", EXIT_FAIL))
        first = next(iter(NODE_PAIRS))
        self.assertEqual(res.next_safe_action, NEXT.format(ref=NODE_PAIRS[first], cid=first))
        self.assertIn("reason=expected_check_missing",
                      console.brief(next(c for c in res.checks if c.id == first).detail, sxc.BRIEF))

    def test_a_missing_join_of_the_closure_cannot_drop_its_pair_test(self):
        def no_measure_join(cubes):
            joins = cubes["has_component_closure"]["joins"]
            joins[:] = [j for j in joins if j["name"] != "m_firm_open"]

        self.change_model(no_measure_join)
        self.assertEqual(self.lost(self.verify()), CLOSURE_PAIR)

    def test_missing_closure_cubes_cannot_drop_the_totals_of_a_closure_that_passed(self):
        self.change_model(lambda cubes: [cubes.pop(name) for name in list(cubes) if name.startswith("has_component")])
        lost = self.lost(self.verify())
        self.assertEqual(lost, {"v3:total:has_component_closure.qty": "hierarchies.has_component",
                                "v3:total:has_component_closure.pairs": "hierarchies.has_component", **CLOSURE_PAIR})

    def test_a_closure_that_did_not_pass_asks_for_no_test_of_its_cubes(self):
        """Then its table and its cubes may be missing; the comparison with the raw edges is not_run and says why."""
        res = self.verify(closure_status="fail", closure_cubes=False)
        self.assertEqual(self.lost(res), {})
        self.assertEqual(next(c for c in res.checks if c.id == "v3:closure_oracle:has_component").status, "not_run")

    def test_checks_of_gold_queries_and_of_the_scope_cannot_get_lost(self):
        """v1 without its checks, and a narrowed run that does not say what it left out: both would pass."""
        with mock.patch.object(stage_verify._Verify, "v1", lambda *a: None):
            res = self.verify()
        self.assertEqual(self.lost(res), {f"v1:{g.id}": f"gold[{i}] {g.id}" for i, g in enumerate(self.cfg.gold)})
        with mock.patch.object(stage_verify._Verify, "scope", lambda *a: None):
            res = self.verify(only=["v1"], gold=["q03_stock"])
        others = ["q01_explosion", "q02_where_used", "q04_depth_histogram", "q05_firm_window"]
        self.assertEqual(self.lost(res), {**{f"scope:{part}": "--only" for part in ("v2", "v3", "v4")},
                                          **{f"scope:gold:{gid}": "--gold" for gid in others}})
        self.assertEqual(res.status, "error")
        self.assertIn("rerun verify without them", res.next_safe_action)

    def test_a_narrowed_run_asks_only_for_its_own_parts(self):
        for only in (["v1"], ["v2"], ["v3"], ["v4"], ["v1", "v3"]):
            with self.subTest(only=only):
                self.assertEqual(self.lost(self.verify(only=only)), {})
        self.assertEqual(self.lost(self.verify(gold=["q03_stock"])), {})


class ExpectedChecksTest(unittest.TestCase):
    """The list itself: what it holds for the demo, and that a sound model always has it."""

    def expected(self, cfg, only=stage_verify.PARTS, closure=None) -> dict:
        closure = {h: "pass" for h in cfg.hierarchies} if closure is None else closure
        return stage_verify.expected_checks(cfg, list(only), list(enumerate(cfg.gold)), closure)

    def test_the_demo_list_is_the_list_that_test_verify_names_by_hand(self):
        cfg = config.load(pgfixture.DEMO_CONFIG)
        by_hand = {f"v1:{g}" for g in test_verify.V2_STRATA}
        by_hand |= {f"v2:{g}:{s}" for g, strata in test_verify.V2_STRATA.items() for s in strata}
        by_hand |= {f"v3:{t}" for t in test_verify.V3_TESTS if not t.startswith("additive:")} | {test_verify.CLOSURE_ORACLE}
        self.assertEqual(set(self.expected(cfg)), by_hand)
        self.assertEqual(set(self.expected(cfg, ["v4"])), {"scope:v1", "scope:v2", "scope:v3"})

    def configurations(self):
        """(name, configuration, whether its closures exist) of configurations that differ in what they join."""
        demo = config.load(pgfixture.DEMO_CONFIG)

        def changed(change):
            cfg = copy.deepcopy(demo)
            change(cfg)
            return cfg

        def no_node(cfg):
            cfg.measures["on_hand"].node = ""

        def node_with_two_key_columns(cfg):                   # Cube cannot join it: no pair test for its two measures
            cfg.measures["on_hand"].node = cfg.measures["consigned"].node = "stock"

        def two_nodes(cfg):
            cfg.measures["on_hand"].node = cfg.measures["consigned"].node = "sales_order"

        def ends(cfg):
            cfg.measures["on_hand"].closure_join = "descendant"
            cfg.measures["firm_open"].closure_join = ""

        def no_hierarchy(cfg):
            cfg.hierarchies.clear()
            cfg.measures["firm_open"].closure_join = ""

        def two_hierarchies(cfg):
            second = copy.deepcopy(cfg.hierarchies["has_component"])
            second.name = "uses"
            cfg.hierarchies["uses"] = second
            cfg.measures["firm_open"].closure_join = ""

        def other_aggregations(cfg):
            cfg.measures["on_hand"].agg, cfg.measures["consigned"].agg = "min", "count"

        def dated_only(cfg):
            for name in ("firm_open", "on_hand", "consigned"):
                del cfg.measures[name]

        def no_measures(cfg):
            cfg.measures.clear()

        def no_class_column(cfg):
            cfg.ontology.class_column = ""

        yield "demo", demo, True
        for change in (no_node, node_with_two_key_columns, two_nodes, ends, no_hierarchy, two_hierarchies,
                       other_aggregations, dated_only, no_measures, no_class_column):
            yield change.__name__, changed(change), True
        yield "closure without a table", demo, False

    def test_every_model_of_the_generator_has_what_the_list_asks_for(self):
        """And the other way round: apart from the additive tests, the list names every test the model has."""
        seen = set()
        for name, cfg, exists in self.configurations():
            with self.subTest(configuration=name):
                model, _notes = cube_gen.generate(cfg, test_mutate.CatalogConn(exists))
                made = {f"v3:{t['id']}" for t in shape_q.tests(cfg, model) if t["kind"] != "additive"}
                closure = {h: "pass" if exists else "missing" for h in cfg.hierarchies}
                listed = {cid for cid in self.expected(cfg, ["v3"], closure)
                          if not cid.startswith(("scope:", "v3:closure_oracle:"))}
                self.assertEqual(listed, made)
                seen.add(frozenset(made))
        self.assertGreater(len(seen), 7, "the configurations differ in their tests")


if __name__ == "__main__":
    unittest.main()
