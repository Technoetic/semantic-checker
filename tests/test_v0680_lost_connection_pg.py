"""v0.68.0 against PostgreSQL 17: a session that really ends while a stage uses it, by the server or by the network.

Skipped unless SXC_TEST_ADMIN_DSN is set; the class works in its own throw-away database (tests/pgfixture.py). The words
of all stages are tested without a server in test_v0680_lost_connection.py.
"""

import contextlib
import io
import json
import os
import socket
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import db
from semantic_crosscheck.result import EXIT_ENV, EXIT_FAIL, EXIT_PASS

try:
    import pg8000.native as driver
except ImportError:
    driver = None

DEMO = str(pgfixture.DEMO_CONFIG)
NOT_COMPARED = "source data was not compared: the connection was lost at "


def end(conn, how: str) -> None:
    """End the session of `conn` as a restart of the server does, or as a broken network does."""
    if how == "network":
        conn._usock.shutdown(socket.SHUT_RDWR)
        return
    pid = struct.unpack("!i", bytes(conn._backend_key_data)[:4])[0]
    admin = pgfixture._admin()
    try:
        admin.run("SELECT pg_terminate_backend(:pid)", pid=pid)
        deadline = time.monotonic() + pgfixture.limit(30)
        while admin.run("SELECT 1 FROM pg_stat_activity WHERE pid = :pid", pid=pid) and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        admin.close()


@unittest.skipUnless(pgfixture.available() and driver, "SXC_TEST_ADMIN_DSN is not set")
class LostSessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_v0680_lost", "clean", owner="xc_v0680_owner", check="xc_v0680_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def setUp(self):
        # another test class may have pointed the DSNs at its own database
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)
        os.environ["SXC_PG_OWNER_DSN"] = pgfixture.dsn_for(self.fx.owner, self.fx.name)
        tmp = tempfile.TemporaryDirectory(prefix="sxc_t_lost_")
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def stage(self, name: str, at: str = "", how: str = "server") -> tuple[int, dict, str]:
        """(exit code, result.json, console text) of a stage. The session ends before the first statement with `at`; with
        how="answer" it goes on, and the server answers this statement with an error."""
        real, cuts = driver.Connection, []

        class Cut(real):
            def run(self, sql, *args, **kwargs):
                if at and not cuts and at in sql:
                    cuts.append(sql)
                    if how == "answer":
                        return super().run("SELECT 1 / 0")
                    end(self, how)
                return super().run(sql, *args, **kwargs)

            def close(self):
                if at == "CLOSE" and not cuts:
                    cuts.append("")
                    end(self, how)
                return super().close()

        said = io.StringIO()
        with (mock.patch.object(driver, "Connection", Cut) if at else contextlib.nullcontext()), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = sxc.main([name, "--config", DEMO, "--out", str(self.out)])
        self.assertEqual(len(cuts), bool(at), f"{name}: no statement with {at}")
        return code, json.loads((self.out / name / "result.json").read_text(encoding="utf-8")), said.getvalue()

    def assert_lost(self, name: str, ran, variable: str = "SXC_PG_DSN") -> None:
        code, result, console = ran
        said = f"The connection to the database of {variable} was lost while the stage ran"
        self.assertEqual(code, EXIT_ENV, console)
        self.assertEqual([(c["id"], c["status"], c["detail"]) for c in result["checks"]],
                         [("stage", "error", {"message": said, "reason": "connection_lost"})])
        self.assertEqual(result["next_safe_action"], f"check the server, then rerun {name}")
        for word in ("InterfaceError", "network error", "Reset", "unexpected"):
            self.assertNotIn(word, console)

    def output(self) -> list:
        """The relations of the output schema with their OIDs and the rows of the hierarchy table."""
        conn = db.connect("SXC_PG_DSN")
        try:
            return [conn.run("SELECT c.relname::text, c.oid::int8 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                             "WHERE n.nspname = 'sxc_out' ORDER BY 1"),
                    conn.run("SELECT count(*) FROM sxc_out.has_component_closure")]
        finally:
            conn.close()

    def test_build_stops_with_the_variable_and_the_next_build_passes(self):
        self.assertEqual(self.stage("build")[0], EXIT_PASS)
        before = self.output()
        self.assertGreater(len(before[0]), 3)
        for how, at in (("network", "COMMENT ON VIEW"), ("server", "MERGE INTO")):      # both on the stage's own connection
            with self.subTest(how=how, at=at):
                self.assert_lost("build", self.stage("build", at, how))
                self.assertEqual(self.output(), before)
        code, result, console = self.stage("build")
        self.assertEqual((code, result["status"]), (EXIT_PASS, "pass"), console)

    def test_the_stages_that_caught_the_error_stop_too(self):
        """doctor and demo made a check of it (exit 1), report told the results of the other stages as stale."""
        self.assertEqual(self.stage("build")[0], EXIT_PASS)
        self.stage("report")
        self.assertTrue((self.out / "report.md").is_file())
        for how in ("server", "network"):
            with self.subTest(how=how):
                self.assert_lost("doctor", self.stage("doctor", "pg_catalog", how))
                self.assert_lost("demo", self.stage("demo", "COPY sxc_demo", how), "SXC_PG_OWNER_DSN")
                self.assert_lost("report", self.stage("report", "pg_catalog", how))
                self.assertFalse((self.out / "report.md").exists(), "an earlier report stays behind")

    def test_a_session_that_ends_when_the_stage_has_its_answers_changes_nothing(self):
        """Before the connection is closed, and in the readings of the source data before and after a stage."""
        answers = [[(c["id"], c["status"]) for c in ran[1]["checks"]] for ran in (self.stage("doctor"), self.stage("doctor", "CLOSE"))]
        self.assertEqual(answers[0], answers[1])
        code, result, console = self.stage("build", "SET LOCAL TimeZone")
        self.assertEqual((code, result["status"]), (EXIT_PASS, "pass"), console)
        self.assertTrue([text for text in result["not_proven"] if text.startswith(NOT_COMPARED)], result["not_proven"])

    def test_an_error_of_the_server_is_told_as_before(self):
        """The session goes on: the hierarchy has an error with the SQLSTATE, and the other checks stay."""
        code, result, console = self.stage("build", "MERGE INTO", "answer")
        self.assertEqual(code, EXIT_FAIL, console)
        self.assertEqual([(c["id"], c["status"]) for c in result["checks"] if c["detail"].get("sqlstate") == "22012"],
                         [("closure:has_component", "error")])
        self.assertIn("pass", [c["status"] for c in result["checks"]])
        self.assertNotIn("was lost", console)


if __name__ == "__main__":
    unittest.main()
