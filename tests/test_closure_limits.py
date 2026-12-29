"""The limits of the closure re-calculation: what crosscheck.toml can set, and what is said when a hierarchy is above one.

Why: the limits were fixed numbers in the code, a hierarchy of a company's size was above them, and that showed only in the
last stage, whose next step told the reader to edit the program. test_closure_limits_pg.py has the part with a database.
"""

import dataclasses
import random
import re
import unittest
from decimal import Decimal
from fractions import Fraction
from unittest import mock

import pgfixture
import test_closure_oracle
from semantic_crosscheck import (closure_limits, closure_oracle, config, contracts, owl, spanner_cg, stage_reason,
                                 stage_verify)
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError

DEMO = pgfixture.DEMO_CONFIG.read_bytes()
FIELDS = {key: [field for field, name in closure_oracle.KEYS.items() if name == key] for key in config.CLOSURE_LIMITS}


def demo_with(*lines: str) -> config.Config:
    raw = DEMO.replace(b"mutant_bindings = 3\n", b"mutant_bindings = 3\n" + "\n".join(lines).encode("utf-8") + b"\n", 1)
    assert raw != DEMO or not lines
    return config.loads(raw, pgfixture.DEMO_CONFIG)


class SettingsTest(unittest.TestCase):
    def test_the_defaults_are_the_limits_of_the_re_calculation(self):
        self.assertEqual(closure_oracle.limits_of(demo_with()), closure_oracle.Limits())
        self.assertEqual(set(FIELDS), set(closure_limits.COUNTED))
        for key, fields in FIELDS.items():
            self.assertTrue(fields, key)
            self.assertEqual({getattr(closure_oracle.Limits(), f) for f in fields}, {config.CLOSURE_LIMITS[key]}, key)

    def test_each_key_sets_its_limit_and_no_other(self):
        for key, fields in FIELDS.items():
            with self.subTest(key=key):
                self.assertEqual(closure_oracle.limits_of(demo_with(f"{key} = 7")),
                                 dataclasses.replace(closure_oracle.Limits(), **dict.fromkeys(fields, 7)))

    def test_what_is_accepted_and_what_is_refused(self):
        for key, default in config.CLOSURE_LIMITS.items():
            for value in (1, default - 1, 10 * default):
                with self.subTest(key=key, value=value):
                    self.assertEqual(getattr(demo_with(f"{key} = {value}").verify, key), value)
            for text in ("0", "-1", "true", '"5"', "1.5", f"{default}.0", str(10 * default + 1)):
                with self.subTest(key=key, text=text):
                    with self.assertRaises(StageError) as e:
                        demo_with(f"{key} = {text}")
                    self.assertEqual(e.exception.exit_code, EXIT_CONFIG)
                    self.assertIn(f"verify.{key}", str(e.exception))
                    self.assertIn(str(10 * default), str(e.exception))


class RecalculationTest(unittest.TestCase):
    """The fold merges the descendants of a child in one go where no limit can be reached and asks after each one
    otherwise. Which of the two ways it takes must not show: not in the verdict, not in the counted operations and not in
    the limit that is named."""

    def graphs(self, seeds):
        """(lines, max_depth, rows of the right closure) of random graphs that keep to their depth."""
        reference = test_closure_oracle.ReportModePropertyTest
        for seed in seeds:
            lines, max_depth = reference.graph(random.Random(seed))
            closure, _dropped = reference.emulate(lines, max_depth)
            if closure:
                yield seed, lines, max_depth, [(*pair, *metrics[:3], reference.decimal(metrics[3]))
                                               for pair, metrics in closure.items()]

    def both(self, lines, rows, max_depth, **limits):
        """The answer of either way (they are equal)."""
        limits = dataclasses.replace(closure_oracle.Limits(), **limits)
        quick = closure_oracle.compare_rows(lines, rows, max_depth=max_depth, on_cycle="report", limits=limits)
        with mock.patch.object(closure_oracle, "_common_denominator", return_value=0):
            careful = closure_oracle.compare_rows(lines, rows, max_depth=max_depth, on_cycle="report", limits=limits)
        self.assertEqual(quick, careful)
        return quick

    def test_a_right_closure_passes_at_the_limits_and_not_below_them(self):
        seen = 0
        for seed, lines, max_depth, rows in self.graphs(range(1000, 1300)):
            with self.subTest(seed=seed):
                status, detail = self.both(lines, rows, max_depth)
                self.assertEqual((status, detail["matched_pairs"]), ("pass", len(rows)))
                counted = {"max_raw_rows": len(lines), "max_nodes": detail["nodes"], "max_closure_rows": len(rows),
                           "max_pairs": len(rows), "max_operations": detail["operations"]}
                self.assertEqual(self.both(lines, rows, max_depth, **counted), (status, detail))
                for field, n in counted.items():
                    status, detail = self.both(lines, rows, max_depth, **{field: n - 1})
                    self.assertEqual((status, detail["reason"], detail["limit"]), ("not_run", "budget_exceeded", field))
                seen += 1
        self.assertGreater(seen, 100)

    def test_a_wrong_closure_is_judged_the_same_on_both_ways(self):
        found = dict.fromkeys(("missing_pairs", "extra_pairs", "duplicate_pairs", "min_depth", "max_depth", "path_count", "qty"), 0)
        for seed, lines, max_depth, rows in self.graphs(range(2000, 2200)):
            rng = random.Random(seed)
            at = rng.randrange(len(rows))
            column = rng.randrange(2, 6)
            changed = list(rows[at])
            changed[column] = 5 if changed[column] is None else changed[column] + (Decimal("0.001") if column == 5 else 1)
            for name, given, wanted in (
                    ("missing_pairs", rows[:at] + rows[at + 1:], 1), ("extra_pairs", [*rows, ("n0", "none", 1, 1, 1, 1)], 1),
                    ("duplicate_pairs", [*rows, rows[at]], 1),
                    ("mismatched_columns", [*rows[:at], tuple(changed), *rows[at + 1:]],
                     {("min_depth", "max_depth", "path_count", "qty")[column - 2]: 1})):
                with self.subTest(seed=seed, name=name):
                    status, detail = self.both(lines, given, max_depth)
                    self.assertEqual((status, detail[name]), ("fail", wanted))
                    for key in (wanted if isinstance(wanted, dict) else [name]):
                        found[key] += 1
        self.assertTrue(all(found.values()), found)

    def test_a_fraction_without_an_end_and_a_number_too_long_for_the_quick_way(self):
        third = Fraction(1, 3)
        budget = closure_oracle._Budget(closure_oracle.Limits())
        chain = {f"n{i}": [(f"n{i + 1}", third)] for i in range(4)}
        order = [f"n{i}" for i in range(5)]
        got = {}
        closure_oracle._fold(chain, order, 4, budget, lambda a, below, unit: got.update(
            {(a, d): Fraction(q, unit) for d, (_lo, _hi, _paths, q) in below.items()}))
        self.assertEqual(got[("n0", "n4")], third ** 4)
        long = Decimal("0." + "0" * 99 + "7")                    # 10^100 needs more than the 256 bits of the quick way
        lines = [("a", "b", long), ("b", "c", long), ("a", "c", Decimal(2))]
        self.assertEqual(closure_oracle._common_denominator({"a": [("b", Fraction(long))]}, 32, budget), 0)
        exact = Fraction(long) ** 2 + 2
        self.assertEqual(closure_oracle.expected_quantities(lines)[("a", "c")], exact)

    def test_quantities_that_are_missing_or_zero_stay_apart(self):
        lines = [("a", "b", None), ("b", "c", 5), ("a", "c", 0), ("c", "d", Decimal("0.25"))]
        rows = [("a", "b", 1, 1, 1, None), ("b", "c", 1, 1, 1, 5), ("a", "c", 1, 2, 2, 0), ("c", "d", 1, 1, 1, Decimal("0.25")),
                ("b", "d", 2, 2, 1, Decimal("1.25")), ("a", "d", 2, 3, 2, 0)]
        self.assertEqual(self.both(lines, rows, 5)[0], "pass")
        for row, wrong in ((0, 0), (2, None), (5, None)):
            with self.subTest(row=row):
                changed = [*rows[:row], (*rows[row][:5], wrong), *rows[row + 1:]]
                status, detail = self.both(lines, changed, 5)
                self.assertEqual((status, detail["mismatched_columns"]), ("fail", {"qty": 1}))


class AdviceTest(unittest.TestCase):
    def setUp(self):
        self.cfg = demo_with()
        self.h = self.cfg.hierarchies["has_component"]

    def test_the_suggested_value_is_enough_round_and_allowed(self):
        self.assertEqual([closure_limits.enough("closure_max_lines", n) for n in (3, 10, 99, 101, 105_000, 1_000_001, 9_950_001)],
                         [3, 10, 99, 110, 110_000, 1_100_000, 10_000_000])
        rng = random.Random(1)
        for key in config.CLOSURE_LIMITS:
            for _ in range(200):
                n = rng.randint(1, closure_limits.highest(key))
                value = closure_limits.enough(key, n)
                self.assertTrue(n <= value <= min(1.1 * n + 1, closure_limits.highest(key)), (key, n, value))
                self.assertEqual(getattr(demo_with(f"{key} = {value}").verify, key), value)

    def test_nothing_is_said_at_the_limit(self):
        self.assertIsNone(closure_limits.too_large(self.cfg, self.h, dict(config.CLOSURE_LIMITS)))

    def test_every_limit_is_named_with_the_count_and_a_value(self):
        counted = {"closure_max_lines": 1_000_001, "closure_max_nodes": 200_000, "closure_max_pairs": 2_345_678}
        self.assertEqual(closure_limits.too_large(self.cfg, self.h, counted).warning(self.h),
                         "hierarchies.has_component: verify will end as NOT_RUN, because the hierarchy has 1000001 lines (limit "
                         "1000000) and 2345678 pairs (limit 2000000). Set verify.closure_max_lines = 1100000 and "
                         "verify.closure_max_pairs = 2400000 in crosscheck.toml.")

    def test_a_hierarchy_above_the_highest_value_needs_a_view(self):
        said = closure_limits.too_large(self.cfg, self.h, {"closure_max_lines": 10_000_001, "closure_max_nodes": 200_001})
        self.assertEqual(said.step, "point [entities.bom_line] to a view with fewer lines, for example of one plant "
                                    "(verify.closure_max_lines can be at most 10000000)")

    def test_the_step_says_what_to_do_about_every_hierarchy_that_needs_it(self):
        """The next step is all that result.json keeps of the WARN lines."""
        obstacles = {"has_component": closure_limits.Obstacle("the hierarchy has 9 lines (limit 8)",
                                                              "set verify.closure_max_lines = 9 in crosscheck.toml"),
                     "contains": closure_limits.Obstacle("parent_id and child_id of erp.bom have the type erp.kind",
                                                         "point [entities.bom_line] to a view that casts both to text")}
        tree = [dataclasses.replace(self.h, name=name) for name in ("has_component", "belongs_to", "contains")]
        conn = mock.Mock(autocommit=False)
        with mock.patch.object(closure_limits, "_obstacle", lambda _conn, _cfg, h, _built: obstacles.get(h.name)):
            texts, step = closure_limits.ahead(conn, self.cfg, tree, built=False)
            self.assertEqual(closure_limits.ahead(conn, self.cfg, tree[1:2], built=False), ([], ""))
        self.assertEqual([text.split(":")[0] for text in texts], ["hierarchies.has_component", "hierarchies.contains"])
        self.assertEqual(step, "for hierarchies.has_component set verify.closure_max_lines = 9 in crosscheck.toml; for "
                               "hierarchies.contains point [entities.bom_line] to a view that casts both to text")

    def test_two_hierarchies_above_one_limit_ask_for_one_value(self):
        """A key of [verify] holds for every hierarchy, so of two values for it the smaller one is not enough."""
        counted = {"has_component": {"closure_max_lines": 1_000_001, "closure_max_nodes": 200_001},
                   "belongs_to": {"closure_max_lines": 3_000_000}, "contains": {"closure_max_pairs": 2_000_001},
                   "part_of": {"closure_max_lines": 10_000_001}, "owns": {"closure_max_lines": 1_000_000}}
        lines, nodes, pairs = ("verify.closure_max_lines = 3000000", "verify.closure_max_nodes = 210000",
                               "verify.closure_max_pairs = 2100000")
        wanted = {"has_component": f"set {lines} and {nodes} in crosscheck.toml", "belongs_to": f"set {lines} in crosscheck.toml",
                  "contains": f"set {pairs} in crosscheck.toml", "part_of": "point [entities.bom_line] to a view with fewer lines, for "
                  "example of one plant (verify.closure_max_lines can be at most 10000000)"}
        tree = {name: dataclasses.replace(self.h, name=name) for name in counted}
        conn = mock.Mock(autocommit=False)
        with mock.patch.object(closure_limits, "_obstacle", lambda _conn, cfg, h, built: closure_limits.too_large(cfg, h, counted[h.name])):
            texts, step = closure_limits.ahead(conn, self.cfg, tree.values(), built=True)
            self.assertEqual([text.split(". ", 1)[1] for text in texts], [f"{said[0].upper()}{said[1:]}." for said in wanted.values()])
            self.assertIn("the hierarchy has 1000001 lines (limit 1000000) and 200001 nodes (limit 200000). ", texts[0])
            self.assertEqual(step, "; ".join(f"for hierarchies.{name} {said}" for name, said in wanted.items()))
            refused = {name: (h, {"reason": "budget_exceeded", "limit": "max_raw_rows"}) for name, h in tree.items()}
            refused["contains"] = tree["contains"], {"reason": "budget_exceeded", "limit": "max_numeric_bits"}
            steps = closure_limits.next_steps(conn, self.cfg, refused)
            self.assertEqual({name: said.split(": ", 1)[-1] for name, said in steps.items()}, {**wanted, "contains": "", "owns": ""})
            _texts, step = closure_limits.ahead(conn, self.cfg, [tree["has_component"]], built=True)
            self.assertEqual(step, "for hierarchies.has_component " + wanted["has_component"].replace("3000000", "1100000"))

    def test_a_count_that_fails_is_said_and_changes_nothing_else(self):
        class Refusing:
            autocommit = False

            def run(self, sql, **_params):
                if "count(*)" in sql:
                    from pg8000.exceptions import DatabaseError
                    raise DatabaseError({"C": code})
                return [["parent_id", "text", True], ["child_id", "text", True]] if sql == closure_oracle.KEY_SQL else []

        for code, more in (("57014", ". Raise source.statement_timeout_ms in crosscheck.toml."), ("42501", ".")):
            with self.subTest(code=code):
                texts, step = closure_limits.ahead(Refusing(), self.cfg, [self.h], built=False)
                self.assertEqual((texts, step), ([
                    f"hierarchies.has_component: its lines could not be counted (SQLSTATE {code}), so it is open whether verify can "
                    f"re-calculate this closure{more}"], ""))
                self.assertEqual(closure_limits.next_steps(Refusing(), self.cfg, {"v3": (self.h, {
                    "reason": "budget_exceeded", "limit": "max_raw_rows"})}), {"v3": ""})


class DocumentsTest(unittest.TestCase):
    """The documents state the numbers of the code."""

    @staticmethod
    def text(path: str) -> str:
        return " ".join((pgfixture.ROOT / path).read_text(encoding="utf-8").split())

    def test_the_reference_has_the_default_and_the_highest_value(self):
        reference = self.text("skills/semantic-crosscheck/references/config.md")
        for key, default in {**config.CLOSURE_LIMITS, "hermit_timeout_s": config.Verify().hermit_timeout_s}.items():
            with self.subTest(key=key):
                row = re.search(rf"\| `{key}` \| integer \| `(\d+)` \| ([^|]*)\|", reference)
                self.assertEqual(int(row[1]), default)
                highest = max(int(n) for n in re.findall(r"\b1 to (\d+)", row[2]))
                self.assertEqual(getattr(demo_with(f"{key} = {highest}").verify, key), highest)
                with self.assertRaises(StageError):
                    demo_with(f"{key} = {highest + 1}")

    def test_every_page_about_the_warning_names_its_causes(self):
        """doctor and build look at the size, the types of the keys and the type of the quantity."""
        for path, start, causes in (
                ("commands/xc-doctor.md", "Since v0.68.0 doctor also counts", ("lines and nodes", "types of its key and quantity")),
                ("commands/xc-build.md", "- A `WARN` line that starts with `hierarchies.<h>", ("operations", "key columns", "a quantity in")),
                ("docs/design.md", "Only endpoint types whose equality", ("key", "a quantity in `real` or `double precision`")),
                ("docs/reference/results.md", "`doctor`와 `build`도 0.68.0부터", ("크기", "키 자료형", "부동소수점 수량")),
                ("docs/reference/check-ids.md", "| verify | `v3:closure_oracle:<h>`", ("budget_exceeded", "unsupported_key_type", "unsupported_quantity")),
                ("skills/semantic-crosscheck/references/config.md", "Quantity column of the edge entity.", ("(`doctor` and `build` warn about them)",))):
            passage = self.text(path).split(start, 1)[1][:1200]
            for cause in causes:
                with self.subTest(path=path, cause=cause):
                    self.assertIn(cause, passage)

    def test_every_page_says_which_limits_doctor_and_build_look_at(self):
        """doctor runs before the closure exists, so it knows the lines and the nodes only."""
        conn = mock.Mock()
        conn.run.side_effect = lambda sql, **_: [[1] * (4 if "below" in sql else 2)]
        cfg = config.load(pgfixture.DEMO_CONFIG)
        counted = [list(closure_limits.count(conn, cfg, cfg.hierarchies["has_component"], built)) for built in (False, True)]
        self.assertEqual(counted, [["closure_max_lines", "closure_max_nodes"], list(config.CLOSURE_LIMITS)])
        for path, sentence in (
                ("CHANGELOG.md", "`doctor` (lines and nodes) and `build` (all four) print a `WARN` line when a hierarchy is above a limit"),
                ("docs/releases/v0.68.0.md", "`doctor` (lines and nodes) and `build` (pairs and operations too) say so before `verify`"),
                ("skills/semantic-crosscheck/references/config.md", "`doctor` for lines and nodes, `build` for all four."),
                ("docs/design.md", "`doctor` counts lines and nodes, `build` knows pairs and operations as well"),
                ("docs/limits.md", "`doctor`는 줄과 노드의 수만 보고, `build`는 폐포의 쌍과 계산 횟수까지 네 가지를 모두 봅니다."),
                ("docs/reference/results.md", "크기는 `doctor`가 줄과 노드만, `build`가 쌍과 계산 횟수까지 봄."),
                ("README.md", "`doctor`(줄·항목)와 `build`(전부)가 먼저 알려 줍니다."),
                ("README.en.md", "`doctor` (relations and items) and `build` (all of them) say in advance")):
            with self.subTest(path=path):
                self.assertIn(sentence, " ".join(self.text(path).split()))

    def test_the_way_out_of_a_refused_key_type_includes_the_key_of_the_nodes(self):
        """An enum cast to text keeps every value and still fits no enum, so it is not only for changed values."""
        row = self.text("skills/semantic-crosscheck/references/config.md").split("Parent column of the edge entity.", 1)[1]
        self.assertIn("cast both in a view and use it as the table of `edge`. Unless the key of `node` already has that type and those "
                      "values, do the same with it and with `by` of its measures, and read the views in the gold SQL too.",
                      row.split("| `child` |")[0])

    def test_the_page_about_blanks_names_what_fails_beside_them(self):
        """Both end in FAIL over right data; tests/test_closure_keys_pg.py has the cases."""
        page = self.text("skills/semantic-crosscheck/references/pitfalls.md")
        passage = page.split("**`char(n)` keys compare without their trailing blanks.**", 1)[1].split(" - **")[0]
        for said in ("Give the node key the type of `parent` and `child` too, for `char(n)` with the same `n`", "`shacl_only`",
                     "Let the gold SQL return a `char(n)` key as it is", "`v1` fails"):
            with self.subTest(said=said):
                self.assertIn(said, passage)

    def test_the_design_and_the_command_page_state_the_defaults(self):
        design = self.text("docs/design.md")
        stated = design[design.index("This check is bounded, not sampled."):design.index("No matching prefix can pass")]
        for key, default in config.CLOSURE_LIMITS.items():
            self.assertIn(f"`{key}`", stated)
            self.assertIn(f"{default:,}", stated)
        seconds = config.Verify().hermit_timeout_s
        self.assertIn(f"`verify.hermit_timeout_s`, {seconds} by default", design)
        self.assertIn(f"within `verify.hermit_timeout_s` seconds ({seconds} since v0.68.0", self.text("commands/xc-reason.md"))


class NextStepTest(unittest.TestCase):
    CID = "v3:closure_oracle:has_component"
    OBSTACLE = ("because the hierarchy has 105000 lines (limit 50000): set verify.closure_max_lines = 110000 in crosscheck.toml")
    AGAIN = "; then rerun build, reason, cube and verify"

    def step(self, *checks, obstacles=None) -> str:
        res = Result("verify")
        for cid, status, detail in checks:
            res.add(cid, status, "hierarchies.has_component", **detail)
        return stage_verify._next_action(res, demo_with(), {},
                                         obstacles={self.CID: self.OBSTACLE} if obstacles is None else obstacles)

    def test_it_names_the_key_and_a_value(self):
        self.assertEqual(self.step((self.CID, "not_run", {"reason": "budget_exceeded", "limit": "max_raw_rows"})),
                         f"{self.CID} compared nothing, {self.OBSTACLE}{self.AGAIN}")

    def test_it_is_said_beside_another_failure(self):
        limit = (self.CID, "not_run", {"reason": "budget_exceeded", "limit": "max_raw_rows"})
        total = ("v3:total:m_on_hand.value", "fail", {"equal": False})
        for checks in ((limit, total), (total, limit)):
            said = self.step(*checks)
            self.assertTrue(said.endswith(f"; also, {self.CID} compared nothing, {self.OBSTACLE}{self.AGAIN}"), said)
            self.assertIn("v3:total:m_on_hand.value", said.split("; also, ")[0])
        self.assertNotIn("also", self.step(total))

    def test_without_a_count_the_key_is_still_named(self):
        for field, key in closure_oracle.KEYS.items():
            said = self.step((self.CID, "not_run", {"reason": "budget_exceeded", "limit": field}), obstacles={})
            self.assertIn(f"raise verify.{key} in crosscheck.toml", said)
            self.assertIn(field, said)

    def test_a_limit_on_one_number_asks_for_another_way(self):
        for field in ("max_numeric_bits", "max_decimal_digits"):
            self.assertNotIn(field, closure_oracle.KEYS)
            said = self.step((self.CID, "not_run", {"reason": "budget_exceeded", "limit": field}), obstacles={})
            self.assertIn("too many digits", said)
            self.assertNotIn("closure_max", said)

    def test_no_step_repeats_that_a_number_in_the_program_has_to_be_changed(self):
        for reason in stage_verify.ORACLE_REASONS:
            said = self.step((self.CID, "not_run", {"reason": reason, "limit": "max_nodes"}), obstacles={})
            self.assertNotRegex(said, r"closure_oracle\.Limits|None")


class OtherReadersOfTheSettingsTest(unittest.TestCase):
    LIMITS = {**config.CLOSURE_LIMITS, "hermit_timeout_s": config.Verify.hermit_timeout_s}

    def test_only_a_limit_that_differs_from_its_default_is_part_of_a_contract_lock(self):
        # so that the lock of an older version stays valid
        def policy(cfg):
            out = {}
            contracts._collect_source_and_verify_policies(cfg, out)
            return out["policy:verify"]

        base = policy(demo_with())
        for key, default in self.LIMITS.items():
            self.assertEqual(policy(demo_with(f"{key} = {default}")), base, key)
            self.assertNotEqual(policy(demo_with(f"{key} = {default - 1}")), base, key)

    def test_impact_names_the_checks_that_a_changed_limit_concerns(self):
        """Which stages have to run again is report's rule (tests/test_optional_stages.py); the check ids are impact's."""
        for key, default in {**self.LIMITS, "shacl_max_rows": 200_000, "owl_max_individuals": 50_000}.items():
            with self.subTest(key=key):
                report = spanner_cg.impact_report(demo_with(), demo_with(f"{key} = {default - 1}"))
                self.assertEqual([e["path"] for e in report["changed_entries"]], [f"verify.{key}"])
                self.assertEqual(report["check_id_prefixes"],
                                 ["v3:closure_oracle:", "v4:"] if key in config.CLOSURE_LIMITS else ["owl:", "shacl:", "v5:"])
        self.assertEqual(spanner_cg.impact_report(demo_with(), demo_with(
            *(f"{key} = {default}" for key, default in self.LIMITS.items())))["changed_count"], 0)


class HermitTimeTest(unittest.TestCase):
    """HermiT needs about a minute for 15,600 items, and it was stopped after 60 seconds with the advice to check Java."""

    def test_the_setting_reaches_the_reasoner(self):
        self.assertEqual(owl.HERMIT_TIMEOUT_S, demo_with().verify.hermit_timeout_s)
        for line, seconds in (("", owl.HERMIT_TIMEOUT_S), ("hermit_timeout_s = 7", 7)):
            with self.subTest(seconds=seconds), mock.patch.object(owl, "hermit", return_value=(False, 1)) as hermit, \
                    mock.patch.object(owl, "build"), mock.patch.object(owl, "missing_axioms", return_value=[]):
                owl.reason(demo_with(line), owl.Graph({}, []), "java")
                self.assertEqual(hermit.call_args.args[1:], ("java", seconds))

    def test_what_is_accepted_and_what_is_refused(self):
        self.assertEqual([demo_with(f"hermit_timeout_s = {n}").verify.hermit_timeout_s for n in (1, 6000)], [1, 6000])
        for text in ("0", "-1", "6001", "true", '"60"', "0.5"):
            with self.subTest(text=text), self.assertRaises(StageError) as e:
                demo_with(f"hermit_timeout_s = {text}")
            self.assertIn("verify.hermit_timeout_s", str(e.exception))

    def test_a_reasoner_that_was_stopped_is_not_a_missing_java(self):
        for exception, wanted, other in (("TimeoutExpired", "verify.hermit_timeout_s = 600 seconds: raise it", "check Java"),
                                         ("FileNotFoundError", "check Java", "hermit_timeout_s")):
            res = Result("reason")
            res.add("owl:consistency", "error", "ontology", reason="reasoner_error", exception=exception)
            said = stage_reason.next_action(demo_with(), res)
            self.assertIn(wanted, said)
            self.assertNotIn(other, said)


class NamesTest(unittest.TestCase):
    def test_no_message_names_a_key_that_does_not_exist(self):
        source = "\n".join((config.Path(config.__file__).parent / name).read_text(encoding="utf-8")
                           for name in ("closure_limits.py", "closure_oracle.py", "stage_verify.py", "doctor.py", "stage_build.py"))
        self.assertLessEqual(set(re.findall(r"closure_max_[a-z]+", source)), set(config.CLOSURE_LIMITS))


if __name__ == "__main__":
    unittest.main()
