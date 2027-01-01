"""v0.69.0 offline tests: SQL intent/3VL audit + SARIF, float oracle, allocation swaps,
schema ambiguity/attribution, mapping identity integrity, report numeric grounding,
snapshot confirmation, reference discipline, and self-audit --integrity-audit.

Pure Python 3.11+ standard library only; zero DB, network, or external tools; never skipped.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import pgfixture  # noqa: F401 - puts scripts/ on sys.path
import sxc
from semantic_crosscheck import (
    config,
    mapping_evidence,
    model_compare,
    model_config,
    model_draft,
    model_report,
    numeric_oracle,
    pipeline_integrity,
    report_audit,
    sql_intent_guard,
    stage_check_model,
)
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError, load_result

ROOT = pgfixture.ROOT
MAPPING_EXAMPLE = ROOT / "examples" / "mapping-evidence" / "synthetic.json"

SCHEMA_DDL = """
CREATE TABLE s.orders (
    order_id integer PRIMARY KEY,
    customer_id integer NOT NULL,
    region text,
    amount numeric NOT NULL,
    ordered_at timestamptz NOT NULL
);
CREATE TABLE s.order_items (
    line_id integer PRIMARY KEY,
    order_id integer NOT NULL,
    sku text,
    qty integer
);
CREATE TABLE s.customers (
    customer_id integer PRIMARY KEY,
    tier text
);
"""


def _run_cli(argv: list[str]) -> tuple[int, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = sxc.main(argv)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 2
    return code, stdout.getvalue() + stderr.getvalue()


def _members_fixture(cubes: list[dict], members: list[dict]) -> model_config.Members:
    return model_config.Members({"cubes": cubes, "members": members})


class SqlIntentGuardAndSarifTest(unittest.TestCase):
    def test_ddl_parser_keys_nullability_and_uninterpreted_alter_fail_closed(self):
        ddl = SCHEMA_DDL + "\nALTER TABLE s.orders DROP CONSTRAINT orders_pkey;\n"
        schema, uninterpreted = sql_intent_guard.parse_schema_ddl(ddl)
        self.assertIn("orders", schema)
        self.assertIn("order_items", schema)
        self.assertEqual(uninterpreted, ["orders"])
        self.assertTrue(schema["orders"].uninterpreted_alter)
        # Fail-closed: uninterpreted ALTER drops NOT NULL guarantees -> None (possibly nullable).
        self.assertIsNone(schema["orders"].is_nullable("customer_id"))
        self.assertFalse(schema["order_items"].is_nullable("order_id"))
        self.assertTrue(schema["order_items"].is_nullable("qty"))
        self.assertTrue(schema["order_items"].is_superkey({"line_id"}))
        self.assertFalse(schema["order_items"].is_superkey({"order_id"}))

    def test_schema_from_cube_facts_extracts_primary_keys(self):
        facts = {
            "cubes": [
                {
                    "name": "orders",
                    "view": False,
                    "rows": {"table": "public.orders"},
                    "key_names": ["order_id"],
                },
            ],
            "members": [
                {"name": "orders.order_id", "kind": "dimension", "type": "number", "public": True},
                {"name": "orders.ordered_at", "kind": "dimension", "type": "time", "public": True},
            ],
        }
        schema = sql_intent_guard.schema_from_cube_facts(facts)
        self.assertIn("orders", schema)
        self.assertTrue(schema["orders"].is_superkey({"order_id"}))
        self.assertFalse(schema["orders"].is_nullable("order_id"))
        self.assertEqual(schema["orders"].temporal_kind("ordered_at"), "timestamptz")

    def test_intent_guard_rules_fanout_outer_join_collapse_temporal_and_recursive_cte(self):
        schema, _ = sql_intent_guard.parse_schema_ddl(SCHEMA_DDL)

        clean_sql = (
            "WITH base AS (SELECT order_id, customer_id, amount, ordered_at FROM s.orders "
            "WHERE ordered_at >= '2026-01-01' AND ordered_at < '2026-02-01') "
            "SELECT b.order_id, c.tier, SUM(b.amount) "
            "FROM base b INNER JOIN s.customers c ON b.customer_id = c.customer_id "
            "GROUP BY b.order_id, c.tier"
        )
        clean = sql_intent_guard.audit_sql(clean_sql, schema, label="clean.sql")
        self.assertFalse(clean["undecided"])
        self.assertEqual(clean["counts"]["error"], 0)
        self.assertEqual(clean["counts"]["total"], 0)

        fanout_sql = (
            "SELECT o.order_id, SUM(o.amount) "
            "FROM s.orders o INNER JOIN s.order_items oi ON o.order_id = oi.order_id "
            "GROUP BY o.order_id"
        )
        fanout = sql_intent_guard.audit_sql(fanout_sql, schema, label="fanout.sql")
        self.assertIn("intent_join_fanout", {f["rule_id"] for f in fanout["findings"]})

        collapse_sql = (
            "SELECT o.order_id, COUNT(oi.qty) "
            "FROM s.orders o LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE oi.qty > 0 GROUP BY o.order_id"
        )
        collapse = sql_intent_guard.audit_sql(collapse_sql, schema, label="collapse.sql")
        collapse_ids = {f["rule_id"] for f in collapse["findings"]}
        self.assertIn("intent_outer_join_collapse", collapse_ids)
        self.assertIn("rule02_count_nullable", collapse_ids)

        temporal_sql = (
            "SELECT date_trunc('day', o.ordered_at) AS d, SUM(o.amount) "
            "FROM s.orders o "
            "WHERE o.ordered_at BETWEEN '2026-01-01' AND '2026-01-31' "
            "AND o.ordered_at <= '2026-01-31' "
            "GROUP BY 1"
        )
        temporal = sql_intent_guard.audit_sql(temporal_sql, schema, label="temporal.sql")
        temp_ids = {f["rule_id"] for f in temporal["findings"]}
        self.assertIn("temporal_between_timestamp", temp_ids)
        self.assertIn("temporal_tz_trunc_drift", temp_ids)
        self.assertIn("temporal_mixed_precision", temp_ids)

        rec_sql = (
            "WITH RECURSIVE tree AS ("
            "SELECT order_id, customer_id FROM s.orders "
            "UNION ALL "
            "SELECT o.order_id, o.customer_id FROM s.orders o JOIN tree t ON o.customer_id = t.order_id"
            ") SELECT order_id FROM tree"
        )
        rec = sql_intent_guard.audit_sql(rec_sql, schema, label="rec.sql")
        self.assertEqual(rec["fragment_status"], "partial_recursive_cte")
        self.assertTrue(any("recursive" in note.lower() for note in rec["not_proven"]))

    def test_sql_3vl_scorecard_rules_01_through_07_and_undecided_fragment(self):
        schema, _ = sql_intent_guard.parse_schema_ddl(SCHEMA_DDL)
        sql_3vl = (
            "SELECT o.region, COUNT(o.region), AVG(oi.qty), o.customer_id "
            "FROM s.orders o LEFT JOIN s.order_items oi ON o.region = oi.sku "
            "WHERE o.region <> 'EU' "
            "AND o.order_id NOT IN (SELECT order_id FROM s.order_items) "
            "GROUP BY ROLLUP(o.region, o.customer_id) "
            "HAVING o.region IS NULL"
        )
        audited = sql_intent_guard.audit_sql(sql_3vl, schema, label="scorecard.sql")
        ids = {f["rule_id"] for f in audited["findings"]}
        for expected_rule in (
            "rule01_not_in_nullable",
            "rule02_count_nullable",
            "rule04_neq_drops_null",
            "rule05_rollup_having_null",
            "rule06_avg_nullable_semantics",
            "rule07_nullable_join_key",
        ):
            self.assertIn(expected_rule, ids)

        # Rule 03: NOT NULL column on nullable side of LEFT JOIN filtered in WHERE flips to nullable.
        outer_nn = (
            "SELECT o.order_id, COUNT(oi.order_id) "
            "FROM s.orders o LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE oi.order_id > 0 "
            "GROUP BY o.order_id"
        )
        outer_res = sql_intent_guard.audit_sql(outer_nn, schema, label="outer_nn.sql")
        self.assertIn("rule03_outer_join_nullable_flip", {f["rule_id"] for f in outer_res["findings"]})

        # Non-SELECT SQL fails closed as undecided.
        non_select = sql_intent_guard.audit_sql("DELETE FROM s.orders WHERE order_id = 1;", schema, label="del.sql")
        self.assertTrue(non_select["undecided"])

    def test_sarif_export_deterministic_sanitized_and_guards_aliases_and_symlinks(self):
        schema, _ = sql_intent_guard.parse_schema_ddl(SCHEMA_DDL)
        sql_text = (
            "SELECT o.order_id, SUM(o.amount) FROM s.orders o "
            "LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE oi.sku = 'SECRET-CANARY-VALUE' GROUP BY o.order_id"
        )
        audited = sql_intent_guard.audit_sql(sql_text, schema, label="report.sql")
        sarif_a = sql_intent_guard.to_sarif(audited["findings"], tool_version="0.69.0")
        sarif_b = sql_intent_guard.to_sarif(audited["findings"], tool_version="0.69.0")
        self.assertEqual(sarif_a, sarif_b)
        self.assertEqual(sarif_a["version"], "2.1.0")
        dumped = json.dumps(sarif_a)
        self.assertNotIn("SECRET-CANARY-VALUE", dumped)
        self.assertNotIn("github.com/technoetic", dumped.lower())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inp = root / "report.sql"
            inp.write_text(sql_text, encoding="utf-8")
            out_sarif = root / "findings.sarif"
            sql_intent_guard.write_sarif(out_sarif, audited["findings"], tool_version="0.69.0", forbidden=[inp])
            self.assertEqual(json.loads(out_sarif.read_text(encoding="utf-8")), sarif_a)
            with self.assertRaises(StageError) as alias_err:
                sql_intent_guard.write_sarif(inp, audited["findings"], tool_version="0.69.0", forbidden=[inp])
            self.assertEqual(alias_err.exception.exit_code, EXIT_CONFIG)
            link = root / "link.sarif"
            try:
                link.symlink_to(out_sarif)
            except OSError:
                return
            with self.assertRaises(StageError) as link_err:
                sql_intent_guard.write_sarif(link, audited["findings"], tool_version="0.69.0", forbidden=[inp])
            self.assertEqual(link_err.exception.exit_code, EXIT_CONFIG)

    def test_sql_structure_cli_audit_mode_without_expect_and_sarif_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            schema_file = root / "schema.sql"
            schema_file.write_text(SCHEMA_DDL, encoding="utf-8")
            clean_file = root / "clean.sql"
            clean_file.write_text(
                "SELECT o.order_id, SUM(o.amount) FROM s.orders o "
                "WHERE o.ordered_at >= '2026-01-01' AND o.ordered_at < '2026-02-01' GROUP BY o.order_id\n",
                encoding="utf-8",
            )
            bad_file = root / "bad.sql"
            bad_file.write_text(
                "SELECT o.order_id, SUM(o.amount) FROM s.orders o "
                "LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
                "WHERE oi.sku = 'CANARY-LITERAL' GROUP BY o.order_id\n",
                encoding="utf-8",
            )
            out = root / "out"
            sarif = root / "audit.sarif"

            code, text = _run_cli([
                "sql-structure", "--sql", str(clean_file), "--audit",
                "--schema", str(schema_file), "--sarif", str(sarif), "--out", str(out),
            ])
            self.assertEqual(code, 0, text)
            res = load_result(out, "sql_structure")
            self.assertEqual(res["status"], "pass")
            ids = {c["id"]: c["status"] for c in res["checks"]}
            self.assertEqual(ids["sql_structure:intent_guard"], "pass")
            self.assertEqual(ids["sql_structure:rewrite_3vl"], "pass")
            self.assertTrue(sarif.is_file())
            self.assertEqual(json.loads(sarif.read_text(encoding="utf-8"))["version"], "2.1.0")

            code, text = _run_cli([
                "sql-structure", "--sql", str(bad_file), "--audit",
                "--schema", str(schema_file), "--sarif", str(sarif), "--out", str(out),
            ])
            self.assertEqual(code, 1, text)
            res = load_result(out, "sql_structure")
            self.assertEqual(res["status"], "fail")
            combined = json.dumps(res) + sarif.read_text(encoding="utf-8") + text
            self.assertNotIn("CANARY-LITERAL", combined)

            # --schema or --sarif without --audit must fail with exit 2.
            code, _ = _run_cli(["sql-structure", "--sql", str(clean_file), "--schema", str(schema_file), "--out", str(out)])
            self.assertEqual(code, EXIT_CONFIG)

            # --sarif aliasing input --sql must fail with exit 2 and never overwrite input.
            before_bytes = bad_file.read_bytes()
            code, _ = _run_cli([
                "sql-structure", "--sql", str(bad_file), "--audit",
                "--sarif", str(bad_file), "--out", str(out),
            ])
            self.assertEqual(code, EXIT_CONFIG)
            self.assertEqual(bad_file.read_bytes(), before_bytes)

    def test_check_model_sql_audit_helper_and_report_next_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad.sql"
            bad.write_text(
                "SELECT o.order_id, SUM(o.amount) FROM orders o "
                "LEFT JOIN order_items oi ON o.order_id = oi.order_id "
                "WHERE oi.qty > 0 GROUP BY o.order_id\n",
                encoding="utf-8",
            )
            good = root / "good.sql"
            good.write_text("SELECT o.order_id, COUNT(*) FROM orders o GROUP BY o.order_id\n", encoding="utf-8")
            stub = SimpleNamespace(
                facts={
                    "cubes": [
                        {"name": "orders", "view": False, "rows": {"table": "orders"}, "key_names": ["order_id"]},
                        {"name": "order_items", "view": False, "rows": {"table": "order_items"}, "key_names": ["line_id"]},
                    ],
                    "members": [
                        {"name": "orders.order_id", "kind": "dimension", "type": "number", "public": True},
                        {"name": "order_items.line_id", "kind": "dimension", "type": "number", "public": True},
                        {"name": "order_items.qty", "kind": "dimension", "type": "number", "public": True},
                    ],
                },
                gold={"bad": bad, "good": good},
                gold_bytes={"bad.sql": bad.read_bytes(), "good.sql": good.read_bytes()},
                res=Result("check_model"),
                sarif_findings=[],
            )
            stage_check_model.Run._audit_gold_sql(stub)
            by_id = {c.id: c for c in stub.res.checks}
            self.assertEqual(by_id["model:sql_audit:good"].status, "pass")
            self.assertEqual(by_id["model:sql_audit:bad"].status, "fail")
            self.assertTrue(stub.sarif_findings)
            step = model_report.next_step(by_id["model:sql_audit:bad"])
            self.assertIn("intentguard", step.lower())


class NumericOracleAndModelCompareTest(unittest.TestCase):
    def test_condition_aware_float_oracle_verdicts_and_variance_exponent(self):
        exact = numeric_oracle.classify_aggregate_discrepancy("12.50", "12.5", precision="float8")
        self.assertEqual(exact["verdict"], "exact")
        self.assertFalse(exact["undecided"])

        bounded_f8 = numeric_oracle.classify_aggregate_discrepancy(
            100.0, 100.0 + 1e-14, precision="float8", agg="sum", n=16, condition_number=2.0,
        )
        self.assertEqual(bounded_f8["verdict"], "bounded")
        self.assertFalse(bounded_f8["undecided"])

        bounded_f4 = numeric_oracle.classify_aggregate_discrepancy(
            100.0, 100.0001, precision="float4", agg="sum", n=16, condition_number=2.0,
        )
        self.assertEqual(bounded_f4["verdict"], "bounded")

        bug_f8 = numeric_oracle.classify_aggregate_discrepancy(
            100.0, 100.5, precision="float8", agg="sum", n=16, condition_number=2.0,
        )
        self.assertEqual(bug_f8["verdict"], "bug")

        # Catastrophic cancellation exceeds kappa* -> indeterminate (fail closed).
        indet = numeric_oracle.classify_aggregate_discrepancy(
            0.0, 1e-3, precision="float8", agg="sum", values=[1e16, 1.0, -1e16, -1.0],
        )
        self.assertEqual(indet["verdict"], "indeterminate")
        self.assertTrue(indet["undecided"])

        # One-pass variance squares kappa (p=2) while Welford stays linear (p=1).
        one_pass = numeric_oracle.classify_aggregate_discrepancy(
            1.0, 1.0001, precision="float8", agg="var_pop", n=10, condition_number=1e8, algorithm="one_pass",
        )
        welford = numeric_oracle.classify_aggregate_discrepancy(
            1.0, 1.0001, precision="float8", agg="var_pop", n=10, condition_number=1e8, algorithm="welford",
        )
        self.assertEqual(one_pass["exponent_p"], 2)
        self.assertEqual(welford["exponent_p"], 1)
        self.assertEqual(one_pass["verdict"], "indeterminate")
        self.assertLess(one_pass["testability_boundary"], welford["testability_boundary"])

        with self.assertRaises(ValueError):
            numeric_oracle.classify_aggregate_discrepancy(1.0, 1.0, precision="float16")

    def test_model_config_float_precision_parsing_and_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "model").mkdir()
            (root / "gold").mkdir()
            (root / "gold" / "q1.sql").write_text("SELECT 1 AS id, 1.0 AS amt\n", encoding="utf-8")
            cfg_path = root / "cube-check.toml"
            cfg_path.write_text(
                'version = 1\n[model]\npath = "model"\ngold = "gold"\n'
                '[gold.q1]\nmap = { id = "orders.id", amt = "orders.amt" }\n'
                'float_precision = { amt = "float8" }\n',
                encoding="utf-8",
            )
            cfg = model_config.load(cfg_path)
            self.assertEqual(cfg.files["q1"].float_precision, {"amt": "float8"})

            # Invalid precision refused.
            cfg_path.write_text(
                'version = 1\n[model]\npath = "model"\ngold = "gold"\n'
                '[gold.q1]\nmap = { id = "orders.id", amt = "orders.amt" }\n'
                'float_precision = { amt = "float16" }\n',
                encoding="utf-8",
            )
            with self.assertRaises(StageError) as bad_prec:
                model_config.load(cfg_path)
            self.assertEqual(bad_prec.exception.exit_code, EXIT_CONFIG)

            # Unmapped column refused.
            cfg_path.write_text(
                'version = 1\n[model]\npath = "model"\ngold = "gold"\n'
                '[gold.q1]\nmap = { id = "orders.id", amt = "orders.amt" }\n'
                'float_precision = { unknown_col = "float4" }\n',
                encoding="utf-8",
            )
            with self.assertRaises(StageError) as bad_col:
                model_config.load(cfg_path)
            self.assertEqual(bad_col.exception.exit_code, EXIT_CONFIG)

    def test_tally_float_precision_bounded_vs_bug_and_reassociation_hint(self):
        entry = model_config.GoldFile(
            "q1",
            map={
                "id": model_config.Target("orders.id"),
                "amt": model_config.Target("orders.amt"),
            },
            key=["id"],
            measures={"amt"},
            float_precision={"amt": "float8"},
        )
        tally_ok = model_compare.Tally(entry)
        gold_rows = [{"id": "1", "amt": "100.0000000000000"}, {"id": "2", "amt": "200.0000000000000"}]
        cube_rows = [{"id": "1", "amt": "100.0000000000001"}, {"id": "2", "amt": "200.0000000000001"}]
        tally_ok.add({}, gold_rows, cube_rows)
        self.assertEqual(tally_ok.failed, 0)
        self.assertEqual(tally_ok.details()["values_bounded_by_float_condition"], 2)

        tally_bug = model_compare.Tally(entry)
        cube_bug = [{"id": "1", "amt": "101.0"}, {"id": "2", "amt": "200.0"}]
        tally_bug.add({}, gold_rows, cube_bug)
        self.assertEqual(tally_bug.failed, 1)

        # High-precision float reassociation hint without float_precision declared.
        entry_no_fp = model_config.GoldFile(
            "q2",
            map={
                "id": model_config.Target("orders.id"),
                "amt": model_config.Target("orders.amt"),
            },
            key=["id"],
            measures={"amt"},
        )
        tally_reassoc = model_compare.Tally(entry_no_fp)
        g_re = [{"id": str(i), "amt": f"{100 + i}.123456789012"} for i in range(4)]
        c_re = [{"id": str(i), "amt": f"{100 + i}.123456789013"} for i in range(4)]
        tally_reassoc.add({}, g_re, c_re)
        self.assertEqual(tally_reassoc.failed, 1)
        hint = model_compare.looks_like(tally_reassoc, "amt", "sum", False)
        self.assertIn("floating-point reassociation", hint)

        # Standard 2-decimal rounding must still report rounding (not float reassociation).
        tally_round = model_compare.Tally(entry_no_fp)
        g_rd = [{"id": str(i), "amt": f"{10 + i}.12"} for i in range(4)]
        c_rd = [{"id": str(i), "amt": f"{10 + i}.123"} for i in range(4)]
        tally_round.add({}, g_rd, c_rd)
        self.assertEqual(tally_round.failed, 1)
        self.assertIn("rounding", model_compare.looks_like(tally_round, "amt", "sum", False))

    def test_allocation_swap_detection_4key_8key_and_tally_hint_without_value_leak(self):
        gold_4 = [{"k": f"R{i}", "v": str(100 * (i + 1))} for i in range(4)]
        swap_4 = [{"k": "R0", "v": "200"}, {"k": "R1", "v": "100"}, {"k": "R2", "v": "400"}, {"k": "R3", "v": "300"}]
        res_4 = numeric_oracle.compare_allocation(gold_4, swap_4, ["k"], "v")
        self.assertEqual(res_4["verdict"], "allocation_swap")
        self.assertTrue(res_4["totals_equal"])
        self.assertNotIn("R0", json.dumps(res_4))

        gold_8 = [{"k": f"SEG_{i}", "v": str(50 * (i + 1))} for i in range(8)]
        swap_8 = [{"k": f"SEG_{i}", "v": str(50 * (8 - i))} for i in range(8)]
        res_8 = numeric_oracle.compare_allocation(gold_8, swap_8, ["k"], "v")
        self.assertEqual(res_8["verdict"], "allocation_swap")
        self.assertTrue(res_8["totals_equal"])
        self.assertEqual(numeric_oracle.compare_allocation(gold_8, list(gold_8), ["k"], "v")["verdict"], "match")
        self.assertEqual(
            numeric_oracle.compare_allocation(gold_4, [{**gold_4[0], "v": "999"}, *gold_4[1:]], ["k"], "v")["verdict"],
            "total_mismatch",
        )

        # Wired into Tally and looks_like on non-time dimension keys.
        entry = model_config.GoldFile(
            "q_swap",
            map={"region": model_config.Target("orders.region"), "amt": model_config.Target("orders.amt")},
            key=["region"],
            measures={"amt"},
        )
        tally = model_compare.Tally(entry)
        g_rows = [{"region": r["k"], "amt": r["v"]} for r in gold_4]
        c_rows = [{"region": r["k"], "amt": r["v"]} for r in swap_4]
        tally.add({}, g_rows, c_rows)
        self.assertEqual(tally.failed, 1)
        self.assertIn("amt", tally.allocation_swaps)
        self.assertEqual(tally.details()["allocation_swaps"], 1)
        hint = model_compare.looks_like(tally, "amt", "sum", False)
        self.assertIn("allocation swap", hint)

    def test_schema_ambiguity_draft_comments_and_three_way_attribution(self):
        members = _members_fixture(
            cubes=[
                {"name": "orders", "file": "orders.yml", "view": False, "key_names": []},
                {"name": "invoices", "file": "invoices.yml", "view": False, "key_names": []},
            ],
            members=[
                {"name": "orders.region", "kind": "dimension", "type": "string", "public": True, "line": 10},
                {"name": "orders.created_at", "kind": "dimension", "type": "time", "public": True, "line": 12},
                {"name": "orders.net_revenue", "kind": "measure", "agg": "sum", "public": True, "line": 20},
                {"name": "orders.gross_revenue", "kind": "measure", "agg": "sum", "public": True, "line": 24},
                {"name": "orders.unique_metric", "kind": "measure", "agg": "sum", "public": True, "line": 28},
                {"name": "invoices.net_revenue", "kind": "measure", "agg": "sum", "public": True, "line": 15},
            ],
        )
        amb = numeric_oracle.detect_schema_ambiguity(list(members.by_name))
        self.assertIn("orders.net_revenue", amb)
        self.assertIn("invoices.net_revenue", amb["orders.net_revenue"])
        self.assertIn("orders.gross_revenue", amb["orders.net_revenue"])
        self.assertNotIn("orders.unique_metric", amb)

        # 3-way column disagreement attribution.
        entry = model_config.GoldFile(
            "q_attr",
            map={
                "region": model_config.Target("orders.region"),
                "net_revenue": model_config.Target("orders.net_revenue"),
                "unique_metric": model_config.Target("orders.unique_metric"),
            },
            key=["region"],
            measures={"net_revenue", "unique_metric"},
        )
        tally = model_compare.Tally(entry)
        tally.add(
            {},
            [{"region": "EU", "net_revenue": "10", "unique_metric": "5"}],
            [{"region": "EU", "net_revenue": "20", "unique_metric": "9"}],
        )
        attr = model_compare.attribution(tally, members)
        self.assertEqual(attr["net_revenue"], "schema_ambiguity")
        self.assertEqual(attr["unique_metric"], "definition_mismatch")
        tally.moved = True
        self.assertEqual(model_compare.attribution(tally, members)["unique_metric"], "granularity_ambiguity")

        # model_draft emits # schema_ambiguity when mapped member overlaps same-stem/same-name member.
        single_cube_members = _members_fixture(
            cubes=[{"name": "orders", "file": "orders.yml", "view": False, "key_names": []}],
            members=[
                {"name": "orders.region", "kind": "dimension", "type": "string", "public": True, "line": 10},
                {"name": "orders.net_revenue", "kind": "measure", "agg": "sum", "public": True, "line": 20},
                {"name": "orders.gross_revenue", "kind": "measure", "agg": "sum", "public": True, "line": 24},
            ],
        )

        class _FakeConn:
            def prepare_statement(self, _sql, _types):
                return "stmt_1", [{"name": "region"}, {"name": "net_revenue"}], []

            def close_prepared_statement(self, _name):
                return None

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_dir = root / "model"
            gold_dir = root / "gold"
            model_dir.mkdir()
            gold_dir.mkdir()
            sql_file = gold_dir / "q_amb.sql"
            sql_file.write_text("SELECT region, net_revenue FROM orders\n", encoding="utf-8")
            draft_path = root / "cube-check.toml"
            ready = model_draft.write(
                draft_path, model_dir, gold_dir, {"q_amb": sql_file},
                _FakeConn(), single_cube_members, lambda _member: True,
            )
            self.assertEqual(ready, 1)
            draft_text = draft_path.read_text(encoding="utf-8")
            self.assertIn("# schema_ambiguity", draft_text)
            self.assertIn("orders.gross_revenue", draft_text)


class PipelineIntegrityAndStagesTest(unittest.TestCase):
    def test_finvault_identity_integrity_drift_collision_vacuous_and_convergence_cli(self):
        base = json.loads(MAPPING_EXAMPLE.read_text(encoding="utf-8"))
        summary = mapping_evidence.summarize(base)
        integ = summary["identity_integrity"]
        self.assertTrue(integ["passed"])
        self.assertEqual(integ["convergence"]["distinct_provenance_corroborated"], 3)
        self.assertEqual(integ["convergence"]["shared_source_cooccurrence"], 0)
        self.assertIn("not independent", integ["convergence"]["non_independence_note"])

        # Plant normalization drift (trailing slash + case) and verify CLI fails without leaking canary.
        drifted = copy.deepcopy(base)
        drifted["cases"] = [drifted["cases"][0]]
        drifted["cases"][0]["observations"][1]["candidates"][0]["namespace"] = "PRIVATE-CANARY-NS/"
        drifted["cases"][0]["observations"][0]["candidates"][0]["namespace"] = "private-canary-ns"
        drifted["cases"][0]["observations"][2]["candidates"][0]["namespace"] = "private-canary-ns"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = root / "drift.json"
            spec.write_text(json.dumps(drifted), encoding="utf-8")
            out = root / "out"
            code, text = _run_cli(["mapping-evidence", "--spec", str(spec), "--out", str(out)])
            self.assertEqual(code, 1)
            receipt = load_result(out, "mapping_evidence")
            id_check = next(c for c in receipt["checks"] if c["id"] == "mapping_evidence:identity_integrity")
            self.assertEqual(id_check["status"], "fail")
            self.assertIn("normalization_drift", id_check["detail"]["findings"])
            self.assertNotIn("PRIVATE-CANARY-NS", json.dumps(receipt) + text)

            # Plant local_id_collision across distinct namespaces.
            collided = copy.deepcopy(base)
            collided["cases"] = [collided["cases"][0]]
            collided["cases"][0]["observations"][1]["candidates"][0]["namespace"] = "other-namespace"
            spec.write_text(json.dumps(collided), encoding="utf-8")
            code, _ = _run_cli(["mapping-evidence", "--spec", str(spec), "--out", str(out)])
            self.assertEqual(code, 1)
            receipt = load_result(out, "mapping_evidence")
            id_check = next(c for c in receipt["checks"] if c["id"] == "mapping_evidence:identity_integrity")
            self.assertEqual(id_check["status"], "fail")
            self.assertIn("local_id_collision", id_check["detail"]["findings"])

            # Vacuous expected slot alone stays not_run (not fail).
            vacuous = copy.deepcopy(base)
            vacuous["cases"] = [vacuous["cases"][0]]
            vacuous["cases"][0]["observations"] = [vacuous["cases"][0]["observations"][0]]
            spec.write_text(json.dumps(vacuous), encoding="utf-8")
            code, _ = _run_cli(["mapping-evidence", "--spec", str(spec), "--out", str(out)])
            self.assertEqual(code, 1)
            receipt = load_result(out, "mapping_evidence")
            id_check = next(c for c in receipt["checks"] if c["id"] == "mapping_evidence:identity_integrity")
            self.assertEqual(id_check["status"], "not_run")
            self.assertIn("vacuous_expected_slot", id_check["detail"]["findings"])

    def test_report_audit_grounding_opt_in_default_unchanged_and_catches_ungrounded_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path, out = report_audit.build_baseline(root)
            cfg = config.load(cfg_path)

            # Default report-audit retains exact 4 checks T1-T4.
            res_default = report_audit.audit(cfg, out)
            self.assertEqual(res_default.status, "pass")
            self.assertEqual(len(res_default.checks), 4)

            # Opt-in --grounding passes on untouched baseline report.md.
            code, text = _run_cli([
                "report-audit", "--config", str(cfg_path), "--out", str(out), "--grounding",
            ])
            self.assertEqual(code, 0, text)
            receipt = load_result(out, "report_audit")
            self.assertEqual(len(receipt["checks"]), 5)
            t5 = next(c for c in receipt["checks"] if c["id"] == "meta_audit:T5_numeric_grounding")
            self.assertEqual(t5["status"], "pass")
            self.assertEqual(t5["detail"]["ungrounded_count"], 0)

            # Tamper report.md with an ungrounded number -> T5 fails without echoing prose.
            md_path = out / "report.md"
            md_path.write_text(
                md_path.read_text(encoding="utf-8") + "\nPrivate prose CANARY_TEXT claims 87654 extra rows.\n",
                encoding="utf-8",
            )
            code, text = _run_cli([
                "report-audit", "--config", str(cfg_path), "--out", str(out), "--grounding",
            ])
            self.assertEqual(code, 1)
            receipt = load_result(out, "report_audit")
            t5 = next(c for c in receipt["checks"] if c["id"] == "meta_audit:T5_numeric_grounding")
            self.assertEqual(t5["status"], "fail")
            self.assertEqual(t5["detail"]["ungrounded_count"], 1)
            self.assertIn("ungrounded_number", t5["detail"]["findings"])
            self.assertNotIn("CANARY_TEXT", json.dumps(receipt) + text)

    def test_snapshot_confirmation_and_reference_discipline(self):
        dig = pipeline_integrity.snapshot_digest(b"payload-v1")
        self.assertEqual(len(dig), 64)
        ok = pipeline_integrity.confirm_snapshot(dig, b"payload-v1")
        self.assertTrue(ok["confirmed"])
        self.assertFalse(ok["conflict"])
        changed = pipeline_integrity.confirm_snapshot(dig, b"payload-v2")
        self.assertFalse(changed["confirmed"])
        self.assertTrue(changed["conflict"])
        self.assertEqual(changed["status"], "external_changed")
        bad_dig = pipeline_integrity.confirm_snapshot("not-a-hex-digest", b"payload-v1")
        self.assertEqual(bad_dig["status"], "invalid_digest")

        refs = pipeline_integrity.audit_reference_records([
            {"verified_external": True, "author_kind": "human", "untrusted_text": True, "data_trust_notice": True},
            {"doi_entered_only": True, "author_kind": "agent", "untrusted_text": False},
        ])
        self.assertTrue(refs["passed"])
        self.assertEqual(refs["verified_external"], 1)
        self.assertEqual(refs["doi_entered_only"], 1)
        self.assertEqual(refs["by_author_kind"], {"human": 1, "agent": 1, "unknown": 0})

        bad_refs = pipeline_integrity.audit_reference_records([
            {"doi_entered_only": True, "author_kind": "agent", "untrusted_text": True},
        ])
        self.assertFalse(bad_refs["passed"])
        self.assertIn("missing_data_trust_notice", bad_refs["findings"])

    def test_self_audit_integrity_audit_cli_passes_all_planted_and_clean_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            code, text = _run_cli(["self-audit", "--integrity-audit", "--out", str(out)])
            self.assertEqual(code, 0, text)
            receipt = load_result(out, "self_audit")
            self.assertEqual(receipt["status"], "pass")
            check = next(c for c in receipt["checks"] if c["id"] == "self_audit:v069_integrity")
            self.assertEqual(check["status"], "pass")
            self.assertEqual(check["detail"]["planted_detected"], check["detail"]["planted_total"])
            self.assertGreaterEqual(check["detail"]["planted_total"], 8)
            self.assertEqual(check["detail"]["clean_fp"], 0)
            self.assertEqual(check["detail"]["failed_controls"], [])
            self.assertTrue(any("planted faults" in note for note in receipt["not_proven"]))


class AuditHardeningRegressionsTest(unittest.TestCase):
    def test_sarif_parent_symlink_hardlink_traversal_protected_dir_and_zero_leak(self):
        schema, _ = sql_intent_guard.parse_schema_ddl(SCHEMA_DDL)
        sql_text = (
            "SELECT o.order_id, SUM(o.amount) FROM s.orders o "
            "LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE oi.sku = 'SECRET-VAL' GROUP BY o.order_id\n"
        )
        audited = sql_intent_guard.audit_sql(sql_text, schema, label="sql", redact_names=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sql_file = root / "private-canary-query.sql"
            sql_file.write_text(sql_text, encoding="utf-8")
            schema_file = root / "private-schema.sql"
            schema_file.write_text(SCHEMA_DDL, encoding="utf-8")
            out = root / "out"
            sarif = root / "clean.sarif"

            # Zero-leak in sql-structure --audit --sarif: no input filename or table/column names.
            code, text = _run_cli([
                "sql-structure", "--sql", str(sql_file), "--audit",
                "--schema", str(schema_file), "--sarif", str(sarif), "--out", str(out),
            ])
            self.assertEqual(code, 1, text)
            sarif_text = sarif.read_text(encoding="utf-8")
            res_text = json.dumps(load_result(out, "sql_structure"))
            for forbidden_tok in ("private-canary-query", "private-schema", "SECRET-VAL", "oi.sku", "order_items"):
                self.assertNotIn(forbidden_tok, sarif_text)
                self.assertNotIn(forbidden_tok, res_text)

            # '..' traversal rejected.
            with self.assertRaises(StageError) as trav_err:
                sql_intent_guard.write_sarif(root / "sub" / ".." / "out.sarif", audited["findings"], tool_version="0.69.0")
            self.assertEqual(trav_err.exception.exit_code, EXIT_CONFIG)

            # Protected directory rejected (e.g. model folder).
            model_dir = root / "model"
            model_dir.mkdir()
            with self.assertRaises(StageError) as dir_err:
                sql_intent_guard.validate_sarif_target(model_dir / "orders.yml", forbidden_dirs=[model_dir])
            self.assertEqual(dir_err.exception.exit_code, EXIT_CONFIG)

            # Existing file as parent of --sarif must fail with exit 2 and leave NO stale result.json.
            out_fail = root / "out_fail"
            blocker = root / "regular_file"
            blocker.write_text("do not touch", encoding="utf-8")
            code, _ = _run_cli([
                "sql-structure", "--sql", str(sql_file), "--audit",
                "--sarif", str(blocker / "child.sarif"), "--out", str(out_fail),
            ])
            self.assertEqual(code, EXIT_CONFIG)
            self.assertFalse((out_fail / "sql_structure" / "result.json").exists())

            # Hard-linked target rejected (never clobbers linked victim).
            victim = root / "victim.txt"
            victim.write_text("VICTIM-CONTENT", encoding="utf-8")
            hardlink = root / "linked.sarif"
            try:
                os.link(victim, hardlink)
            except OSError:
                pass
            else:
                with self.assertRaises(StageError) as hl_err:
                    sql_intent_guard.write_sarif(hardlink, audited["findings"], tool_version="0.69.0")
                self.assertEqual(hl_err.exception.exit_code, EXIT_CONFIG)
                self.assertEqual(victim.read_text(encoding="utf-8"), "VICTIM-CONTENT")

            # Parent directory symlink rejected (never writes through symlinked parent).
            real_dir = root / "real_victim_dir"
            real_dir.mkdir()
            link_dir = root / "link_dir"
            try:
                link_dir.symlink_to(real_dir, target_is_directory=True)
            except OSError:
                pass
            else:
                with self.assertRaises(StageError) as pdir_err:
                    sql_intent_guard.write_sarif(link_dir / "escaped.sarif", audited["findings"], tool_version="0.69.0")
                self.assertEqual(pdir_err.exception.exit_code, EXIT_CONFIG)
                self.assertFalse((real_dir / "escaped.sarif").exists())

    def test_sql_intent_guard_ddl_superkey_cte_multistatement_and_rule01_hardening(self):
        # 1. uninterpreted_alter invalidates is_superkey() and flags fan-out on aggregating join.
        ddl_alter = SCHEMA_DDL + "\nALTER TABLE s.orders DROP CONSTRAINT orders_pkey;\n"
        sch_alter, unint = sql_intent_guard.parse_schema_ddl(ddl_alter)
        self.assertFalse(sch_alter["orders"].is_superkey({"order_id"}))
        res_alter = sql_intent_guard.audit_sql(
            "SELECT oi.line_id, SUM(oi.qty) FROM s.order_items oi "
            "INNER JOIN s.orders o ON oi.order_id = o.order_id GROUP BY oi.line_id",
            sch_alter, uninterpreted_tables=unint,
        )
        self.assertIn("intent_join_fanout", {f["rule_id"] for f in res_alter["findings"]})

        # 2. PK-less DDL table flags single-join fan-out; timestamp(6) with time zone + CHECK NOT NULL handled.
        ddl_pkless = (
            "CREATE TABLE s.events (order_id integer, note text CHECK (note IS NOT NULL OR order_id > 0), "
            "ts timestamp(6) with time zone);\n"
            "CREATE TABLE s.orders (order_id integer PRIMARY KEY, amount numeric NOT NULL);\n"
        )
        sch_pkless, _ = sql_intent_guard.parse_schema_ddl(ddl_pkless)
        self.assertEqual(sch_pkless["events"].temporal_kind("ts"), "timestamptz")
        self.assertTrue(sch_pkless["events"].is_nullable("note"))
        res_pkless = sql_intent_guard.audit_sql(
            "SELECT o.order_id, SUM(o.amount) FROM s.orders o JOIN s.events e ON o.order_id = e.order_id "
            "WHERE e.ts BETWEEN DATE '2026-01-01' AND '2026-01-31'::date GROUP BY o.order_id",
            sch_pkless,
        )
        ids_pkless = {f["rule_id"] for f in res_pkless["findings"]}
        self.assertIn("intent_join_fanout", ids_pkless)
        self.assertIn("temporal_between_timestamp", ids_pkless)

        # 3. Malformed DDL fails closed as undecided (unparseable_schema).
        for bad_ddl in ("CREATE TABLE t (id int /* unterminated", "CREATE TABLE broken (id int"):
            sch_bad, unint_bad = sql_intent_guard.parse_schema_ddl(bad_ddl)
            res_bad_ddl = sql_intent_guard.audit_sql("SELECT 1", sch_bad, uninterpreted_tables=unint_bad)
            self.assertTrue(res_bad_ddl["undecided"])
            self.assertEqual(res_bad_ddl["fragment_status"], "unparseable_schema")

        # 4. CTE body is audited; multi-statement SQL fails closed.
        schema, _ = sql_intent_guard.parse_schema_ddl(SCHEMA_DDL)
        cte_bad = (
            "WITH bad AS ("
            "SELECT o.order_id, SUM(o.amount) FROM s.orders o "
            "LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE oi.qty > 0 AND o.ordered_at BETWEEN '2026-01-01' AND '2026-01-31' "
            "AND o.order_id NOT IN (SELECT oi.order_id + oi.qty FROM s.order_items oi WHERE oi.order_id IS NOT NULL) "
            "GROUP BY o.order_id"
            ") SELECT order_id FROM bad"
        )
        res_cte = sql_intent_guard.audit_sql(cte_bad, schema)
        cte_ids = {f["rule_id"] for f in res_cte["findings"]}
        self.assertIn("intent_outer_join_collapse", cte_ids)
        self.assertIn("temporal_between_timestamp", cte_ids)
        self.assertIn("rule01_not_in_nullable", cte_ids)

        multi = sql_intent_guard.audit_sql("SELECT order_id FROM s.orders; DELETE FROM s.orders;", schema)
        self.assertTrue(multi["undecided"])
        self.assertEqual(multi["fragment_status"], "multi_statement")

        # 5. JOIN USING superkey does not false-flag fan-out; OR IS NULL preserves outer join.
        using_clean = sql_intent_guard.audit_sql(
            "SELECT o.order_id, SUM(o.amount) FROM s.orders o "
            "LEFT JOIN s.customers c USING (customer_id) "
            "WHERE c.tier = 'gold' OR c.tier IS NULL GROUP BY o.order_id",
            schema,
        )
        using_ids = {f["rule_id"] for f in using_clean["findings"]}
        self.assertNotIn("intent_join_fanout", using_ids)
        self.assertNotIn("intent_outer_join_collapse", using_ids)

    def test_numeric_oracle_and_check_model_edge_cases(self):
        # 1. NULL == NULL passes under float_precision; decimals + float_precision overlap refused.
        entry = model_config.GoldFile(
            "q_null",
            map={"id": model_config.Target("orders.id"), "amt": model_config.Target("orders.amt")},
            key=["id"],
            measures={"amt"},
            float_precision={"amt": "float8"},
        )
        tally = model_compare.Tally(entry)
        tally.add({}, [{"id": "1", "amt": None}], [{"id": "1", "amt": None}])
        self.assertEqual(tally.failed, 0)
        self.assertEqual(tally.differing["amt"], [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "model").mkdir()
            (root / "gold").mkdir()
            (root / "gold" / "q1.sql").write_text("SELECT 1 AS id, 1.0 AS amt\n", encoding="utf-8")
            cfg_path = root / "cube-check.toml"
            cfg_path.write_text(
                'version = 1\n[model]\npath = "model"\ngold = "gold"\n'
                '[gold.q1]\nmap = { id = "orders.id", amt = "orders.amt" }\n'
                'decimals = { amt = 2 }\nfloat_precision = { amt = "float8" }\n',
                encoding="utf-8",
            )
            with self.assertRaises(StageError) as overlap_err:
                model_config.load(cfg_path)
            self.assertEqual(overlap_err.exception.exit_code, EXIT_CONFIG)

        # 2. condition_number=inf/nan fails closed; extreme cancellation does not OverflowError; stddev_pop uses sqrt(var).
        for bad_k in (float("inf"), float("nan")):
            res_k = numeric_oracle.classify_aggregate_discrepancy(10.0, 10.0 + 1e-15, condition_number=bad_k)
            self.assertEqual(res_k["verdict"], "indeterminate")
            self.assertTrue(res_k["undecided"])
        res_huge = numeric_oracle.classify_aggregate_discrepancy(
            0.0, 1e-5, precision="float8", agg="sum", values=[1e200, 1e-200, -1e200],
        )
        self.assertEqual(res_huge["verdict"], "indeterminate")
        self.assertTrue(res_huge["undecided"])
        res_sd = numeric_oracle.classify_aggregate_discrepancy(
            1.0, 1.0 + 1e-15, precision="float8", agg="stddev_pop", values=[10.0, 12.0],
        )
        self.assertEqual(res_sd["verdict"], "bounded")

        # 3. Disjoint-key swap detected in Tally; NULL vs 0 is not an allocation_swap; model:sql_audit next_step non-empty.
        entry_dis = model_config.GoldFile(
            "q_dis",
            map={"k": model_config.Target("orders.k"), "amt": model_config.Target("orders.amt")},
            key=["k"],
            measures={"amt"},
        )
        t_dis = model_compare.Tally(entry_dis)
        t_dis.add({}, [{"k": "A", "amt": "100"}], [{"k": "B", "amt": "100"}])
        self.assertIn("amt", t_dis.allocation_swaps)
        null_zero = numeric_oracle.compare_allocation([{"k": "A", "v": None}], [{"k": "A", "v": "0"}], ["k"], "v")
        self.assertNotEqual(null_zero["verdict"], "allocation_swap")
        self.assertTrue(model_report.next_step(SimpleNamespace(id="model:sql_audit", status="not_run", detail={})))

    def test_grounding_hex_negatives_real_report_finvault_and_reference_conflicts(self):
        # 1. 7+ digit fabricated integer and negative integer are caught by T5 (never stripped as SHA).
        trusted = [{"counts": {"pass": 2, "fail": 0, "error": 0, "not_run": 0}, "not_proven": ["OWL 2 DL", "PostgreSQL 17"]}]
        big_int = pipeline_integrity.audit_report_numeric_grounding("Claims 1000000 extra rows.", trusted)
        self.assertFalse(big_int["passed"])
        self.assertEqual(big_int["ungrounded_count"], 1)
        neg_int = pipeline_integrity.audit_report_numeric_grounding("Delta is -9999 units.", trusted)
        self.assertFalse(neg_int["passed"])
        self.assertEqual(neg_int["ungrounded_count"], 1)
        legit = pipeline_integrity.audit_report_numeric_grounding(
            "Pass: 2, not proven count: 2 (OWL 2 DL, PostgreSQL 17, commit deadbeef).", trusted,
        )
        self.assertTrue(legit["passed"])

        # 2. Pure normalization drift does not double-fire local_id_collision.
        slot_a = ("src_a", "1", "http://www.w3.org/2004/02/skos/core#exactMatch")
        slot_b = ("src_b", "1", "http://www.w3.org/2004/02/skos/core#exactMatch")
        drift_only = {
            "c1": (("https://s.org", "1", "s1"), [slot_a, slot_b], {}, {
                slot_a: {"status": "hit", "provenance": ("p1", "1"), "targets": frozenset([("https://t.org/", "1", "T1")])},
                slot_b: {"status": "hit", "provenance": ("p2", "1"), "targets": frozenset([("https://t.org", "1", "t1")])},
            }),
        }
        fv = pipeline_integrity.audit_mapping_identity_integrity(drift_only)
        self.assertIn("normalization_drift", fv["findings"])
        self.assertNotIn("local_id_collision", fv["findings"])

        # 3. Conflicting doi_entered_only + verified_external flagged; early-return report-audit includes T5 not_run.
        conflict = pipeline_integrity.audit_reference_records([
            {"doi_entered_only": True, "verified_external": True, "author_kind": "agent"},
        ])
        self.assertFalse(conflict["passed"])
        self.assertIn("conflicting_verification_status", conflict["findings"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(ROOT / "demo" / "crosscheck.toml")
            early = report_audit.audit(cfg, Path(tmp) / "missing_out", grounding=True)
            t5_early = next(c for c in early.checks if c.id == "meta_audit:T5_numeric_grounding")
            self.assertEqual(t5_early.status, "not_run")

    def test_round2_where_parens_identifier_boundaries_sentence_numbers_and_mixed_null_zero(self):
        schema, _ = sql_intent_guard.parse_schema_ddl(SCHEMA_DDL)
        # 1. Parenthesized expression / IN (...) before nullable-side filter must still trigger outer-join collapse.
        paren_where = (
            "SELECT o.order_id FROM s.orders o LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE (o.amount > 10) AND o.region IN ('US', 'EU') AND oi.qty > 0"
        )
        self.assertIn(
            "intent_outer_join_collapse",
            {f["rule_id"] for f in sql_intent_guard.audit_sql(paren_where, schema)["findings"]},
        )

        # 2. Suffix-matching column names (id vs order_id) must not suppress Rule 01 or outer-join collapse.
        suffix_not_in = (
            "SELECT o.order_id FROM s.orders o "
            "WHERE o.order_id NOT IN (SELECT id FROM s.order_items WHERE order_id IS NOT NULL)"
        )
        self.assertIn(
            "rule01_not_in_nullable",
            {f["rule_id"] for f in sql_intent_guard.audit_sql(suffix_not_in, schema)["findings"]},
        )
        suffix_collapse = (
            "SELECT o.order_id FROM s.orders o LEFT JOIN s.order_items oi ON o.order_id = oi.order_id "
            "WHERE oi.id > 0 OR o.order_id IS NULL"
        )
        self.assertIn(
            "intent_outer_join_collapse",
            {f["rule_id"] for f in sql_intent_guard.audit_sql(suffix_collapse, schema)["findings"]},
        )

        # 3. Sentence-final numbers before '.' caught; hyphenated SHA-256 / UTF-8 / ISO-8601 ignored.
        trusted = [{"counts": {"pass": 2, "fail": 0, "error": 0, "not_run": 0}}]
        for prose in ("Total extra rows: 87654.", "Delta is -9999.", "Ratio is 3.14."):
            res = pipeline_integrity.audit_report_numeric_grounding(prose, trusted)
            self.assertFalse(res["passed"], prose)
            self.assertEqual(res["ungrounded_count"], 1, prose)
        clean_hyphen = pipeline_integrity.audit_report_numeric_grounding(
            "Verified with SHA-256, UTF-8, and ISO-8601 date 2026-01-01. Total: 2.", trusted,
        )
        self.assertTrue(clean_hyphen["passed"])

        # 4. Mixed non-zero + NULL/0 row difference is null_zero_difference, not allocation_swap.
        mixed = numeric_oracle.compare_allocation(
            [{"k": "A", "v": "100"}, {"k": "B", "v": None}],
            [{"k": "A", "v": "100"}, {"k": "B", "v": "0"}],
            ["k"], "v",
        )
        self.assertEqual(mixed["verdict"], "null_zero_difference")


if __name__ == "__main__":
    unittest.main()
