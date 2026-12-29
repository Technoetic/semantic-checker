"""doctor, build and verify on a hierarchy that is above a limit of the closure re-calculation (demo database).

Why: verify ended as NOT_RUN after three stages that had said nothing. Now doctor (lines and nodes) and build (pairs and
operations as well) print one WARN line, keep their status, and the step it asks for is enough. test_closure_limits.py has
the part without a database.
"""

import contextlib
import dataclasses
import io
import json
import random
import re
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pgfixture
import sxc
import test_closure_oracle
from semantic_crosscheck import closure, closure_limits, closure_oracle, config, db, stage_verify
from semantic_crosscheck.config import Entity, Hierarchy

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")


@unittest.skipUnless(pgfixture.available(), "set SXC_TEST_ADMIN_DSN to run integration tests")
class LimitsPgTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_closure_limits", "clean", owner="xc_limits_owner", check="xc_limits_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        cls.conn = cls.fx.check_conn()
        cls.addClassCleanup(cls.conn.close)
        cls.tmp = Path(tempfile.mkdtemp(prefix="sxc_t_limits_"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)

    def config(self, limits: dict) -> Path:
        path = self.tmp / "crosscheck.toml"
        text = DEMO.replace("mutant_bindings = 3\n", "mutant_bindings = 3\n"
                            + "".join(f"{key} = {value}\n" for key, value in limits.items()), 1)
        path.write_text(text, encoding="utf-8", newline="\n")
        if not (self.tmp / "gold").exists():
            shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", self.tmp / "gold")
        return path

    def stage(self, name: str, limits: dict) -> tuple[int, list, str, dict]:
        """(exit code, WARN lines, next step, result) of one stage as a user runs it."""
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = sxc.main([name, "--config", str(self.config(limits)), "--out", str(self.tmp / "out")])
        text = said.getvalue()
        warned = [line for line in text.split("\n") if line.startswith("  WARN ")]
        result = json.loads((self.tmp / "out" / name / "result.json").read_text(encoding="utf-8"))
        return code, warned, text.rsplit("  next: ", 1)[-1].strip(), result

    def counted(self) -> dict:
        cfg = config.load(self.config({}))
        with db.read_only(self.conn, 60_000):
            return closure_limits.count(self.conn, cfg, cfg.hierarchies["has_component"], built=True)

    def test_a_limit_below_the_count_is_said_and_one_at_the_count_is_not(self):
        code, warned, plain_next, plain = self.stage("build", {})
        self.assertEqual((code, warned), (0, []))
        counted = self.counted()
        self.assertEqual(set(counted), set(config.CLOSURE_LIMITS))
        for stage, keys in (("doctor", ["closure_max_lines", "closure_max_nodes"]), ("build", list(counted))):
            code, warned, step, result = self.stage(stage, {key: counted[key] for key in keys})
            self.assertEqual((code, warned), (0, []), stage)                                  # exactly at the limits
            self.assertNotIn("verify cannot pass", step)
            quiet = [(c["id"], c["status"]) for c in result["checks"]]
            for key in keys:
                with self.subTest(stage=stage, key=key):
                    code, warned, step, result = self.stage(stage, {key: counted[key] - 1})
                    self.assertEqual(code, 0)
                    self.assertEqual([(c["id"], c["status"]) for c in result["checks"]], quiet)
                    wanted = closure_limits.enough(key, counted[key])
                    self.assertEqual(warned, [
                        f"  WARN    hierarchies.has_component: verify will end as NOT_RUN, because the hierarchy has {counted[key]} "
                        f"{closure_limits.COUNTED[key]} (limit {counted[key] - 1}). Set verify.{key} = {wanted} in crosscheck.toml."])
                    self.assertIn(f"for hierarchies.has_component set verify.{key} = {wanted} in crosscheck.toml", step)
                    self.assertEqual(result["next_safe_action"], step)          # result.json does not have the WARN line
                    self.assertGreaterEqual(wanted, counted[key])

    def test_doctor_knows_nothing_of_the_pairs(self):
        self.stage("build", {})
        code, warned, step, _result = self.stage("doctor", {"closure_max_pairs": 1, "closure_max_operations": 1})
        self.assertEqual((code, warned, step), (0, [], "ready: run `sxc.py build`"))

    def test_the_next_step_of_verify_names_a_value_that_is_enough(self):
        self.stage("build", {})
        counted = self.counted()
        for key, n in counted.items():
            with self.subTest(key=key):
                cfg = config.load(self.config({key: n - 1}))
                verifier = stage_verify._Verify(cfg, self.tmp / "out", {"cubes": []}, ["v3"])
                verifier.closure = {"has_component": "pass"}
                verifier.closure_oracles(self.conn)
                check, = verifier.res.checks
                self.assertEqual((check.status, check.detail["reason"]), ("not_run", "budget_exceeded"))
                step = stage_verify._next_action(verifier.res, cfg, {}, obstacles=verifier.obstacles)
                named = dict(re.findall(r"verify\.(closure_max_[a-z]+) = (\d+)", step))
                self.assertEqual(list(named), [key], step)
                self.assertIn(f"because the hierarchy has {n} {closure_limits.COUNTED[key]} (limit {n - 1})", step)
                cfg = config.load(self.config(named))
                self.assertEqual(closure_oracle.run(self.conn, cfg, cfg.hierarchies["has_component"])[0], "pass")

    def test_the_value_for_two_hierarchies_is_enough_for_both(self):
        """The lines of half of the parents are a second, smaller hierarchy."""
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        admin.run("CREATE VIEW sxc_demo.few_lines AS SELECT * FROM sxc_demo.bom_line WHERE parent_id < (SELECT percentile_disc(0.5) "
                  "WITHIN GROUP (ORDER BY parent_id) FROM sxc_demo.bom_line)")
        self.addCleanup(admin.run, "DROP VIEW sxc_demo.few_lines CASCADE")
        admin.run(f'GRANT SELECT ON sxc_demo.few_lines TO "{self.fx.check}"')

        def load(limits):
            cfg = config.load(self.config(limits))
            whole = cfg.hierarchies["has_component"]
            cfg.entities["few_lines"] = Entity("few_lines", "sxc_demo.few_lines", cfg.entities[whole.edge].key)
            cfg.hierarchies = {"few": dataclasses.replace(whole, name="few", edge="few_lines"), "has_component": whole}
            return cfg

        cfg = load(dict.fromkeys(config.CLOSURE_LIMITS, 1))
        for h in cfg.hierarchies.values():
            with db.write_tx(self.conn):
                closure.build(self.conn, cfg, h)
        verifier = stage_verify._Verify(cfg, self.tmp / "out", {"cubes": []}, ["v3"])
        verifier.closure = dict.fromkeys(cfg.hierarchies, "pass")
        verifier.closure_oracles(self.conn)
        texts, step = closure_limits.ahead(self.conn, cfg, cfg.hierarchies.values(), built=True)
        for said in (step, stage_verify._next_action(verifier.res, cfg, {}, obstacles=verifier.obstacles), " ".join(texts)):
            named = {}
            for key, value in re.findall(r"verify\.(closure_max_[a-z]+) = (\d+)", said):
                named.setdefault(key, []).append(value)
            self.assertEqual({key: (len(values), len(set(values))) for key, values in named.items()},
                             dict.fromkeys(config.CLOSURE_LIMITS, (2, 1)), said)
            enough = load({key: values[0] for key, values in named.items()})
            self.assertEqual([closure_oracle.run(self.conn, enough, h)[0] for h in enough.hierarchies.values()], ["pass"] * 2)

    def test_the_counts_are_those_of_the_re_calculation(self):
        """Random graphs: with an exact count of every operation unless edges inside cycles were left out."""
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        admin.run("CREATE TABLE sxc_demo.random_line (parent text, child text, qty numeric)")
        self.addCleanup(admin.run, "DROP TABLE sxc_demo.random_line CASCADE")
        admin.run(f'GRANT SELECT ON sxc_demo.random_line TO "{self.fx.check}"')
        cfg = config.load(self.config({}))
        h = Hierarchy("random", "random_line", "part", "parent", "child", "qty", on_cycle="report")
        cfg.entities["random_line"], cfg.hierarchies = Entity("random_line", "sxc_demo.random_line", ["parent", "child"]), {"random": h}
        seen = {"exact": 0, "enough": 0}
        for seed in range(3000, 3030):
            rng = random.Random(seed)
            lines, _depth = test_closure_oracle.ReportModePropertyTest.graph(rng)
            if seed % 3 == 0:                      # few of the small random graphs have no cycle, so every third gets none
                lines = [(p, c, q) for p, c, q in lines if p is not None and c is not None and p < c]
            with db.write_tx(admin):
                admin.run("TRUNCATE sxc_demo.random_line")
                for p, c, q in lines:
                    admin.run("INSERT INTO sxc_demo.random_line VALUES (:p, :c, CAST(:q AS numeric))", p=p, c=c,
                              q=None if q is None else str(Decimal(q)))
            with db.write_tx(self.conn):
                closure.build(self.conn, cfg, h)
            with db.read_only(self.conn, 60_000):
                counted = closure_limits.count(self.conn, cfg, h, built=True)
            status, detail = closure_oracle.run(self.conn, cfg, h)
            with self.subTest(seed=seed):
                self.assertEqual(status, "pass", detail)
                self.assertEqual((counted["closure_max_lines"], counted["closure_max_nodes"], counted["closure_max_pairs"]),
                                 (detail["raw_edge_rows"], detail["nodes"], detail["expected_pairs"]))
                if detail.get("dropped_cycle_edges"):
                    self.assertGreaterEqual(counted["closure_max_operations"], detail["operations"])
                    seen["enough"] += 1
                else:
                    self.assertEqual(counted["closure_max_operations"], detail["operations"])
                    seen["exact"] += 1
        self.assertGreater(min(seen.values()), 5, seen)


if __name__ == "__main__":
    unittest.main()
