"""Strict check-model coverage, database session advice and the names retained by verify."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture  # puts the command on the import path
import sxc
from semantic_crosscheck import compare, db, model_config, model_report, stage_check_model, stage_verify
from semantic_crosscheck.result import Result, StageError


class MinimumServer(unittest.TestCase):
    def test_reject_older_servers_before_reading_the_session(self):
        cfg = SimpleNamespace(dsn_env="SXC_PG_DSN", timezone="UTC")
        for version in (130000, 140012, 150000, 160099):
            for structure_only in (False, True):
                run = SimpleNamespace(cfg=cfg, conn=mock.Mock(), structure_only=structure_only)
                with (self.subTest(version=version, structure_only=structure_only),
                        mock.patch.object(db, "server_version_num", return_value=version),
                        mock.patch.object(db, "scalar", side_effect=["UTC", "ISO, MDY", "3"]) as scalar):
                    with self.assertRaises(StageError) as caught:
                        stage_check_model.Run._check_server(run)
                    self.assertEqual(caught.exception.exit_code, 3)
                    self.assertEqual(str(caught.exception),
                                     f"PostgreSQL 17 or later is required (server_version_num {version})")
                    scalar.assert_not_called()
                    run.conn.run.assert_not_called()

    def test_model_and_pipeline_require_the_same_minimum_and_accept_later_versions(self):
        self.assertEqual(stage_check_model.OLDEST_SERVER, db.MIN_SERVER_VERSION)
        self.assertEqual(db.MIN_SERVER_VERSION, 170000)
        cfg = SimpleNamespace(dsn_env="SXC_PG_DSN", timezone="UTC")
        for version in (170000, 170011, 180000):
            run = SimpleNamespace(cfg=cfg, conn=mock.Mock(), structure_only=False)
            with (self.subTest(version=version),
                    mock.patch.object(db, "server_version_num", return_value=version),
                    mock.patch.object(db, "scalar", side_effect=["UTC", "ISO, MDY", "3"])):
                stage_check_model.Run._check_server(run)
            self.assertEqual(run.server, version // 10000)


class Example(unittest.TestCase):
    def test_integration_runs_the_documented_commands_as_a_reader(self):
        demo = pgfixture.ROOT / "examples" / "check-model" / "ci"
        example = (demo / "check-model.yml").read_text(encoding="utf-8")
        ci = (pgfixture.ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
        commands = example.split("      - name: Compare all three reports as the reader\n", 1)[1]
        commands = commands.split("        run: |\n", 1)[1].split("      - name:", 1)[0]
        self.assertIn("--fail-on-uncovered", commands)
        self.assertIn("03_part_count.sql", commands)
        self.assertIn('test -s "$RUNNER_TEMP/ci-model/check-model/summary.md"', commands)
        self.assertIn("SXC_READONLY_DSN", example)
        self.assertIn("actions/upload-artifact@", example)
        self.assertIn("postgresql://sxc_reader@", ci)
        self.assertIn("        run: |\n" + commands, ci)


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("model", "gold"):
            (self.root / name).mkdir()
        (self.root / "model" / "a.yml").write_text("cubes: []\n", encoding="utf-8")
        (self.root / "gold" / "counted.sql").write_text("SELECT 1 AS n\n", encoding="utf-8")

    def command(self, *options, count=1, skip=False):
        def compare_one(run):
            run.members = mock.Mock()
            run.members.public.return_value = ["parts.total"]
            run.members.origin.side_effect = lambda name: name
            entry = model_config.GoldFile("counted", map={"n": model_config.Target("parts.total")})
            run.cfg.files["counted"] = entry
            if skip:
                run.cfg.files["extra"] = model_config.GoldFile("extra", skip="kept for the monthly audit")
            run.compared["counted"] = SimpleNamespace(entry=entry, with_value={"n": count}, without_values=lambda: [])
            run._check_coverage()

        out = io.StringIO()
        with mock.patch.object(stage_check_model.Run, "check", compare_one), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            try:
                code = sxc.main(["check-model", "--model", str(self.root / "model"), "--gold", str(self.root / "gold"),
                                 "--out", str(self.root / "out"), *options])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_unmapped_file_fails_only_on_request_and_a_reasoned_skip_is_explicit(self):
        (self.root / "gold" / "extra.sql").write_text("SELECT 2\n", encoding="utf-8")
        self.assertEqual(self.command()[0], 0)
        code, text = self.command("--fail-on-uncovered")
        self.assertEqual(code, 1, text)
        self.assertIn("extra", text)
        self.assertEqual(self.command("--fail-on-uncovered", skip=True)[0], 0)

    def test_every_name_survives_the_short_not_proven_list(self):
        for i in range(model_report.NAMES_SHOWN + 1):
            (self.root / "gold" / f"extra{i:02}.sql").write_text("SELECT 2\n", encoding="utf-8")
        code, text = self.command("--fail-on-uncovered", count=0)
        self.assertEqual(code, 1, text)
        for i in range(model_report.NAMES_SHOWN + 1):
            self.assertIn(f"extra{i:02}", text)
        self.assertIn("parts.total", text)

    def test_no_comparison_modes_conflict_with_strict_coverage(self):
        for mode in ("--structure-only", "--init"):
            with self.subTest(mode=mode):
                code, text = self.command("--fail-on-uncovered", mode)
                self.assertEqual(code, 2, text)
                self.assertIn(mode, text)
                self.assertIn("--fail-on-uncovered", text)

    def test_strict_coverage_combines_with_sql_audit(self):
        seen = {}

        def compare_and_audit(run):
            seen["sql_audit"] = run.sql_audit
            seen["fail_on_uncovered_input"] = run.res.inputs["check_model"].get("fail_on_uncovered")
            run.members = mock.Mock()
            run.members.public.return_value = ["parts.total"]
            run.members.origin.side_effect = lambda name: name
            entry = model_config.GoldFile("counted", map={"n": model_config.Target("parts.total")})
            run.cfg.files["counted"] = entry
            run.compared["counted"] = SimpleNamespace(entry=entry, with_value={"n": 1}, without_values=lambda: [])
            run._check_coverage()

        out = io.StringIO()
        with mock.patch.object(stage_check_model.Run, "check", compare_and_audit), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = sxc.main(["check-model", "--model", str(self.root / "model"), "--gold", str(self.root / "gold"),
                             "--out", str(self.root / "out"), "--fail-on-uncovered", "--sql-audit"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertTrue(seen["sql_audit"])
        self.assertTrue(seen["fail_on_uncovered_input"])


class VerifyNames(unittest.TestCase):
    def result(self, state, message):
        error = ValueError({"C": state, "M": message, "D": "private detail"})
        with mock.patch.object(compare, "gold_rows", side_effect=error):
            result = compare.run_binding(None, None, None, SimpleNamespace(id="total"), {})
        sweep = stage_verify._Sweep()
        sweep.add(0, result)
        return result, sweep.detail()

    def test_missing_column_reaches_the_next_step_for_single_and_swept_queries(self):
        for detail in self.result("42703", 'column "missing_quantity" does not exist'):
            check = Result("verify").add("V1:total", "error", "gold[0]", **stage_verify._detail(detail))
            self.assertIn("missing_quantity", stage_verify._error_action(check))
            self.assertNotIn("private detail", str(detail))

    def test_data_errors_do_not_copy_messages(self):
        for state in ("22P02", "23505", "22003", "P0001", "42P01", "42601"):
            for detail in self.result(state, "private value"):
                self.assertNotIn("private", str(detail))


class SessionAdvice(unittest.TestCase):
    def refusal(self, query):
        cfg = SimpleNamespace(dsn_env="SXC_PG_DSN", timezone="UTC")
        conn = mock.Mock()
        conn.run.return_value = [["datestyle", "database user"]]
        run = SimpleNamespace(cfg=cfg, conn=conn, structure_only=False)
        with mock.patch.dict(os.environ, {cfg.dsn_env: "postgresql://localhost/test" + query}), \
                mock.patch.object(db, "server_version_num", return_value=170000), \
                mock.patch.object(db, "scalar", side_effect=["UTC", "German, DMY", "3"]), \
                self.assertRaises(StageError) as caught:
            stage_check_model.Run._check_server(run)
        self.assertEqual(caught.exception.exit_code, 3)
        return str(caught.exception)

    def test_database_specific_setting(self):
        text = self.refusal("")
        self.assertIn("ALTER ROLE ... IN DATABASE ... SET DateStyle", text)
        self.assertNotIn("ALTER ROLE ... SET", text)

    def test_extend_existing_options_even_if_empty(self):
        for query in ("?options=-c%20private%3D1", "?OPTIONS=", "?application_name=test&op%74ions="):
            with self.subTest(query=query):
                text = self.refusal(query)
                self.assertIn("existing options", text)
                self.assertIn("-c%20DateStyle%3DISO%2CDMY", text)
                self.assertNotIn("add options=", text)
                self.assertNotIn("private", text)
