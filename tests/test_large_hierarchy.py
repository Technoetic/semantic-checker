"""A made-up bill of materials of the size of a company's (large_bom.py): what verify could not judge before 0.68.0.

Why: the re-calculation of a closure stopped at 10,000 nodes, 50,000 lines and 100,000 pairs, and nothing but the last stage
said so. The hierarchy that runs here is above all three. The one of a whole company (COMPANY) takes five to eight minutes
through all stages, so it is run by hand; references/config.md has its times.

The counterparts: the old limits refuse this hierarchy, and with the present ones a missing pair, a changed quantity and a
line that was left out are found among more than 100,000 pairs.
"""

import contextlib
import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

import large_bom
import pgfixture
import sxc
from semantic_crosscheck import closure_limits, closure_oracle, config, db, stage_verify
from semantic_crosscheck.result import Check

OLD_LIMITS = {"closure_max_lines": 50_000, "closure_max_nodes": 10_000, "closure_max_pairs": 100_000}
# lines, lines that repeat a pair, items, pairs, longest path, subassemblies used in several places, start of the SHA-256 of the lines
NUMBERS = {"COMPANY": (105_000, 2_000, 15_600, 901_322, 12, 1_852, "d2f8f64ec83dc1b4"),
           "CI": (55_000, 500, 12_035, 118_766, 3, 886, "86da9bd5217b118c")}


def counted(shape: large_bom.Shape) -> tuple:
    """The numbers of a shape, counted without the engine: the items below an item are the bits of a whole number."""
    rows = large_bom.lines(shape)
    edges = {(int(p[1:]), int(c[1:])) for _line, p, c, _q in rows}
    parts: dict = {}
    for p, c in edges:
        parts.setdefault(p, []).append(c)
    below, longest = {}, {}

    def visit(n):                              # the levels are few, so the recursion is short
        if n not in below:
            below[n], longest[n] = 0, 0
            for c in parts.get(n, ()):
                visit(c)
                below[n] |= below[c] | 1 << c
                longest[n] = max(longest[n], longest[c] + 1)

    for n in parts:
        visit(n)
    users: dict = {}
    for p, c in edges:
        users[c] = users.get(c, 0) + 1
    text = "\n".join(",".join(map(str, row)) for row in rows)
    return (len(rows), len(rows) - len(edges), len(below), sum(b.bit_count() for b in below.values()), max(longest.values()),
            sum(1 for c, n in users.items() if n > 1 and c in parts), hashlib.sha256(text.encode("ascii")).hexdigest()[:16])


class GeneratorTest(unittest.TestCase):
    def test_both_sizes_are_what_their_descriptions_say(self):
        for name, expected in NUMBERS.items():
            with self.subTest(shape=name):
                self.assertEqual(counted(getattr(large_bom, name)), expected)

    def test_the_smaller_one_is_above_every_old_limit(self):
        lines, _repeated, nodes, pairs, *_rest = NUMBERS["CI"]
        for value, limit in zip((lines, nodes, pairs), OLD_LIMITS.values(), strict=True):
            self.assertGreater(value, limit)


class UnansweredKeysTest(unittest.TestCase):
    """The next step of verify when a pair test of many items got no answer for some of them."""

    def step(self, witness: bool, **detail) -> str:
        check = Check("v3:pair:m_a.value+m_b.value", "not_run", {"reason": "keys_not_answered", **detail}, "measures.a, measures.b")
        cfg = config.load(pgfixture.DEMO_CONFIG)
        cfg.verify.existence_witness = witness
        return stage_verify._not_run_action(check, cfg=cfg)

    def test_a_setting_that_leaves_items_without_a_row_open_is_named(self):
        for asked in ({"compared_keys": 15_600, "mode": "chunked"}, {"sampled_keys": 2_000}):
            n = next(iter(asked.values()))
            with self.subTest(asked=asked):
                step = self.step(False, keys=n, answered_keys=1_200, **asked)
                self.assertIn(f"Cube answered 1200 of the {n} keys", step)
                self.assertIn("(measures.a, measures.b): take existence_witness = false out of [verify]", step)
                self.assertNotIn("v3w:", step)

    def test_otherwise_the_check_that_counts_the_reasons_is_named(self):
        for witness, keys in ((True, 2_000), (True, 1_990), (False, 1_990)):
            with self.subTest(witness=witness, keys=keys):
                step = self.step(witness, keys=keys, answered_keys=1_990, sampled_keys=2_000)
                self.assertIn("Cube answered 1990 of the 2000 keys", step)
                self.assertIn("rerun verify while the source data is not changing", step)
                self.assertNotIn("existence_witness = false", step)
                self.assertEqual("(v3w:pair_witness:m_a.value+m_b.value counts the reasons)" in step, witness)


@unittest.skipUnless(pgfixture.available(), "set SXC_TEST_ADMIN_DSN to run integration tests")
class LargeHierarchyPgTest(unittest.TestCase):
    SHAPE = large_bom.CI
    NAME = "CI"

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_large", "clean", owner="xc_large_owner", check="xc_large_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        cls.admin = pgfixture._admin(cls.fx.name)
        cls.addClassCleanup(cls.admin.close)
        cls.admin.run("CREATE SCHEMA erp")
        with db.write_tx(cls.admin):
            large_bom.load(cls.admin, cls.SHAPE, "erp")
        cls.admin.run(f'GRANT USAGE ON SCHEMA erp TO "{cls.fx.check}"')
        cls.admin.run(f'GRANT SELECT ON ALL TABLES IN SCHEMA erp TO "{cls.fx.check}"')
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.path = large_bom.write_project(cls.folder, "erp", "sxc_out")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            cls.code = sxc.main(["build", "--config", str(cls.path), "--out", str(cls.folder / "out")])
        cls.said = said.getvalue()
        cls.cfg = config.load(cls.path)
        cls.h = cls.cfg.hierarchies["has_component"]
        cls.conn = cls.fx.check_conn()
        cls.addClassCleanup(cls.conn.close)

    def judged(self) -> tuple[str, dict]:
        """(status, detail) of v3:closure_oracle as verify writes it."""
        verifier = stage_verify._Verify(self.cfg, self.folder / "out", {"cubes": []}, ["v3"])
        verifier.closure = {"has_component": "pass"}
        verifier.closure_oracles(self.conn)
        check, = verifier.res.checks
        return check.status, check.detail

    def value(self, sql: str, **params):
        return self.admin.run(sql, **params)[0][0]

    def test_a_hierarchy_above_the_old_limits_is_judged(self):
        lines, repeated, nodes, pairs, longest, _shared, _digest = NUMBERS[self.NAME]
        self.assertEqual(self.code, 0, self.said)
        self.assertNotIn("WARN", self.said)
        built = {c["id"]: c for c in json.loads((self.folder / "out" / "build" / "result.json").read_text(encoding="utf-8"))["checks"]}
        detail = built["closure:has_component"]["detail"]
        self.assertEqual((detail["edges"], detail["pairs"], detail["max_depth"]), (lines - repeated, pairs, longest))
        status, detail = self.judged()
        self.assertEqual((status, detail["raw_edge_rows"], detail["nodes"], detail["expected_pairs"]), ("pass", lines, nodes, pairs))
        with db.read_only(self.conn, 60_000):
            seen = closure_limits.count(self.conn, self.cfg, self.h, built=True)
        self.assertEqual(seen["closure_max_operations"], detail["operations"])
        # each of the limits that no one could change before stops it, and doctor or build says so
        for key, limit in OLD_LIMITS.items():
            with self.subTest(old_limit=key):
                old = large_bom.write_project(self.folder / "old", "erp", "sxc_out", verify=f"{key} = {limit}\n")
                cfg = config.load(old)
                self.assertEqual(closure_oracle.run(self.conn, cfg, cfg.hierarchies["has_component"])[1]["reason"], "budget_exceeded")
                self.assertRegex(closure_limits.too_large(cfg, self.h, seen).warning(self.h),
                                 rf"verify will end as NOT_RUN, .* \(limit {limit}\)\. Set verify\.{key} = \d+ in crosscheck\.toml\.")

    def test_one_missing_pair_is_found(self):
        closure = "sxc_out.has_component_closure"
        pair = self.admin.run(f"SELECT ancestor, descendant FROM {closure} ORDER BY max_depth DESC, ancestor, descendant LIMIT 1")[0]
        where = f"FROM {closure} WHERE ancestor = :a AND descendant = :d"
        self.admin.run(f"CREATE TEMP TABLE kept AS SELECT * {where}", a=pair[0], d=pair[1])
        self.addCleanup(self.admin.run, f"INSERT INTO {closure} SELECT * FROM kept")
        self.admin.run(f"DELETE {where}", a=pair[0], d=pair[1])
        status, detail = self.judged()
        self.assertEqual((status, detail["missing_pairs"], detail["extra_pairs"], detail["mismatched_columns"]), ("fail", 1, 0, {}))

    def test_one_changed_quantity_is_found_in_every_pair_that_uses_it(self):
        """A line between two subassemblies: it counts for everything above it and everything below it."""
        line, parent, child = self.admin.run("""SELECT l.line_no, l.parent_no, l.child_no
            FROM erp.bom_line l JOIN erp.item c ON c.item_no = l.child_no JOIN erp.item p ON p.item_no = l.parent_no
            WHERE c.item_class = 'SUB' AND p.item_class = 'SUB' ORDER BY l.line_no LIMIT 1""")[0]
        uses = self.value("""SELECT (SELECT 1 + count(*) FROM sxc_out.has_component_closure WHERE descendant = :p)
            * (SELECT 1 + count(*) FROM sxc_out.has_component_closure WHERE ancestor = :c)""", p=parent, c=child)
        self.assertGreater(uses, 10)
        self.admin.run("UPDATE erp.bom_line SET qty = qty + 1 WHERE line_no = :n", n=line)
        self.addCleanup(self.admin.run, "UPDATE erp.bom_line SET qty = qty - 1 WHERE line_no = :n", n=line)
        status, detail = self.judged()
        self.assertEqual((status, detail["missing_pairs"], detail["extra_pairs"], detail["mismatched_columns"]),
                         ("fail", 0, 0, {"qty": uses}))

    def test_one_line_that_was_left_out_is_found(self):
        line, parent = self.admin.run("""SELECT min(line_no), parent_no FROM erp.bom_line
            WHERE child_no IN (SELECT item_no FROM erp.item WHERE item_class = 'RAW')
              AND parent_no IN (SELECT child_no FROM erp.bom_line)
            GROUP BY parent_no, child_no HAVING count(*) = 1 ORDER BY 1 LIMIT 1""")[0]
        above = self.value("SELECT 1 + count(*) FROM sxc_out.has_component_closure WHERE descendant = :p", p=parent)
        self.admin.run("CREATE TEMP TABLE left_out AS SELECT * FROM erp.bom_line WHERE line_no = :n", n=line)
        self.addCleanup(self.admin.run, "INSERT INTO erp.bom_line SELECT * FROM left_out")
        self.admin.run("DELETE FROM erp.bom_line WHERE line_no = :n", n=line)
        status, detail = self.judged()
        # everything above the parent loses this way to the item: the pair is gone, or it has a smaller quantity
        self.assertEqual((status, detail["missing_pairs"], detail["extra_pairs"] + detail["mismatched_columns"].get("qty", 0)),
                         ("fail", 0, above))


if __name__ == "__main__":
    unittest.main()
