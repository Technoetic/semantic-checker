"""v0.68.0: a connection to the database that ends while a stage runs is a stop of its own, with exit 3 and a next step.

Before, a stage ended with the name of an exception of the driver and no next step, or it made a check of that name. The
driver is replaced here, so no server is needed; test_v0680_lost_connection_pg.py ends real sessions.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import db, stage_check_model, stops
from semantic_crosscheck.result import EXIT_ENV, Result, StageError

try:
    from pg8000.exceptions import DatabaseError, InterfaceError
except ImportError:
    DatabaseError = InterfaceError = None

EXAMPLES = pgfixture.ROOT / "examples"
DEMO = ["--config", str(pgfixture.DEMO_CONFIG)]
SECRET = "plant-secret"
VARIABLES = ("SXC_PG_DSN", "SXC_PG_OWNER_DSN", "SXC_EXPECT_DSN", "SXC_TLP_DSN", "SXC_TEST_ADMIN_DSN")
LOST = "The connection to the database of {} was lost while the stage ran"
# the command line, the variable of the connection, the fixed reason of the stages that print no error text
STAGES = (
    (["doctor", *DEMO], "SXC_PG_DSN", ""),
    (["demo", *DEMO], "SXC_PG_OWNER_DSN", ""),
    (["build", *DEMO], "SXC_PG_DSN", ""),
    (["build", *DEMO, "--clean"], "SXC_PG_DSN", ""),
    (["data-rules", "--config", str(EXAMPLES / "data-rules" / "crosscheck.toml")], "SXC_PG_DSN", ""),
    (["rdfunit", *DEMO], "SXC_PG_DSN", "diagnostic_environment_missing"),
    (["grain", "--config", str(EXAMPLES / "grain" / "crosscheck.toml"), "--spec", str(EXAMPLES / "grain" / "contract.json")],
     "SXC_PG_DSN", "diagnostic_environment_missing"),
    (["counterexample", "--reference-sql", str(EXAMPLES / "counterexamples" / "nulls-reference.sql"),
      "--candidate-sql", str(EXAMPLES / "counterexamples" / "nulls-candidate.sql")], "SXC_PG_DSN", ""),
    (["tlp", "--spec", str(EXAMPLES / "tlp" / "count-nullable.json")], "SXC_TLP_DSN", ""),
    (["plan-compare", "--spec", str(EXAMPLES / "plan-compare" / "integer-index.json")], "SXC_TEST_ADMIN_DSN",
     "invalid_or_unavailable_inputs"),
    (["expect", "--config", str(EXAMPLES / "expect" / "crosscheck.toml"), "--allow-fixture-database"], "SXC_EXPECT_DSN", ""),
    (["check-model", "--config", str(EXAMPLES / "check-model" / "cube-check.toml")], "SXC_PG_DSN", ""),
)
ARGUMENTS = {argv[0]: argv for argv, _variable, _reason in STAGES}


def lost_errors():
    """What pg8000 raises when the server or the network ended the connection, or when the server stays silent."""
    return (InterfaceError("network error"), ConnectionResetError(10054, SECRET), TimeoutError(SECRET))


class Driver:
    """pg8000.native.Connection stand-in: it answers what db.connect() asks, then every statement gets `error`."""
    error: BaseException
    cannot_close = False

    def __init__(self, **_given):
        self.columns: list = []

    def run(self, sql, **_given):
        if sql.startswith("SET application_name"):
            return None
        if sql == "SHOW server_version_num":
            return [["170004"]]
        raise self.error

    def close(self):
        if self.cannot_close:
            raise InterfaceError("network error")


@unittest.skipIf(InterfaceError is None, "pg8000 is not installed")
class LostConnectionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sxc_t_lost_")
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "out"
        patcher = mock.patch.dict(os.environ, {name: f"postgresql://sxc_t@127.0.0.1:1/{name.lower()}" for name in VARIABLES})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_stage(self, argv, error, cannot_close=False) -> tuple[int, dict, str]:
        """(exit code, result.json, console text) with an earlier passing result of the stage in the folder."""
        folder = self.out / (argv[0] if argv[0] == "check-model" else argv[0].replace("-", "_"))
        folder.mkdir(parents=True, exist_ok=True)
        if argv[0] == "check-model":
            (folder / ".sxc-check-model").write_text("", encoding="utf-8")      # the folder is one of this stage
        (folder / "result.json").write_text('{"stage": "earlier", "status": "pass", "checks": []}', encoding="utf-8")
        said = io.StringIO()
        driver = type("Lost", (Driver,), {"error": error, "cannot_close": cannot_close})
        with mock.patch("pg8000.native.Connection", driver), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = sxc.main([*argv, "--out", str(self.out)])
        return code, json.loads((folder / "result.json").read_text(encoding="utf-8")), said.getvalue()

    def test_a_lost_connection_stops_every_stage_with_the_variable_and_a_next_step(self):
        for argv, variable, reason in STAGES:
            for error in lost_errors():
                with self.subTest(stage=argv[0], clean="--clean" in argv, error=type(error).__name__):
                    code, result, console = self.run_stage(argv, error, cannot_close=True)
                    said = LOST.format(variable)
                    step = f"heck the server, then rerun {'build --clean' if '--clean' in argv else argv[0]}"
                    self.assertEqual(code, EXIT_ENV, console)
                    self.assertNotEqual(result["stage"], "earlier")
                    self.assertEqual([(c["id"], c["status"]) for c in result["checks"]],
                                     [("diagnostic" if argv[0] == "plan-compare" else "stage", "error")])
                    check = result["checks"][0]
                    if reason:
                        self.assertEqual(check["detail"], {"reason": reason, "variable": variable})
                        self.assertEqual(result["next_safe_action"], f"{said}. C{step}")
                    else:
                        self.assertEqual(check["detail"], {"message": said, "reason": "connection_lost"})
                        self.assertEqual(result["next_safe_action"], ("stage: c" if argv[0] == "check-model" else "c") + step)
                    self.assertIn(said, console)
                    self.assertIn("next: ", console)
                    for word in (SECRET, "network error", "InterfaceError", "ResetError", "TimeoutError", "unexpected", "127.0.0.1"):
                        self.assertNotIn(word, console + json.dumps(result))

    def test_other_errors_are_told_as_before(self):
        """An error of the server has a SQLSTATE; the driver has errors of its own about the call; and there are others."""
        for error, name, code in ((DatabaseError({"C": "53200", "M": SECRET}), "DatabaseError", "53200"),
                                  (InterfaceError("in failed transaction block"), "InterfaceError", ""),
                                  (InterfaceError("connection is closed"), "InterfaceError", ""),
                                  (ValueError(SECRET), "ValueError", "")):
            unexpected = ("stage", {"exception": name, "sqlstate": code})
            cleaning = ("build:clean", {"reason": "database_error", "sqlstate": code, "scope": "all", "refused": 0, "objects": []})
            for argv, expected in (
                    (["build", *DEMO], unexpected),
                    (["build", *DEMO, "--clean"], cleaning if code else unexpected),
                    (ARGUMENTS["data-rules"], unexpected),
                    (ARGUMENTS["counterexample"], ("counterexample:query", {"exception": name, "sqlstate": code, "examples": 0})),
                    (ARGUMENTS["plan-compare"], ("plan_compare.consistency", {"reason": "execution_error", "sqlstate": code}))):
                with self.subTest(stage=argv[0], clean="--clean" in argv, error=str(error)[:20]):
                    exit_code, result, console = self.run_stage(argv, error)
                    self.assertEqual(exit_code, 2 if argv[0] == "plan-compare" else 1, console)
                    self.assertEqual([(c["status"], c["id"], c["detail"]) for c in result["checks"]], [("error", *expected)])
                    self.assertNotIn("was lost", console)
                    self.assertNotIn(SECRET, console + json.dumps(result))
            if name != "ValueError":
                with self.subTest(stage="doctor", error=str(error)[:20]):
                    exit_code, result, console = self.run_stage(["doctor", *DEMO], error)
                    self.assertEqual(exit_code, 1, console)
                    self.assertEqual({c["id"]: c["detail"] for c in result["checks"]}["database"], unexpected[1])
                    self.assertEqual(result["next_safe_action"], "a catalog query failed; check the server log, then rerun doctor")

    def test_a_name_that_is_no_variable_of_the_engine_is_not_repeated(self):
        """It could be a piece of a connection string, as for a variable that is not set."""
        for argv in (ARGUMENTS["counterexample"], ARGUMENTS["plan-compare"]):
            with self.subTest(argv[0]), mock.patch.dict(os.environ, {"PLANT_DB": "postgresql://sxc_t@127.0.0.1:1/db"}):
                code, result, console = self.run_stage([*argv, "--dsn-env", "PLANT_DB"], InterfaceError("network error"))
                self.assertEqual(code, EXIT_ENV)
                self.assertIn(LOST.format("the variable of --dsn-env"), console)
                self.assertNotIn("PLANT_DB", console + json.dumps(result))

    def test_check_model_keeps_no_check_from_around_the_loss(self):
        """It goes on after an error, and a member that could not be read is no mistake of the model."""
        def check(run):
            run.res.add("model:members", "fail", "", problems=[])
            run.res.not_proven.append("the answer holds for the data of this moment")
            with contextlib.suppress(InterfaceError):
                db.connect("SXC_PG_DSN", require_pg17=False).run("SELECT 1")

        with mock.patch.object(stage_check_model.Run, "check", check):
            code, result, console = self.run_stage(ARGUMENTS["check-model"], InterfaceError("network error"))
        self.assertEqual((code, [c["id"] for c in result["checks"]], result["not_proven"]), (EXIT_ENV, ["stage"], []), console)

    def in_stage(self, work, **options):
        """work(conn) as the work of a stage, with a connection from db.connect() to a server that ends it."""
        driver = type("Lost", (Driver,), {"error": InterfaceError("network error"), "cannot_close": True})
        with mock.patch("pg8000.native.Connection", driver):
            return stops.run("build", SimpleNamespace(**options), lambda: work(db.connect("SXC_PG_DSN")))

    def test_a_connection_that_ends_after_the_last_answer_takes_no_answer_away(self):
        """doctor and demo close it and go on whatever happens; elsewhere the error of closing ended the stage, and still does."""
        def quiet(conn):
            with contextlib.suppress(Exception):
                conn.close()
            return "the result"

        self.assertEqual(self.in_stage(quiet), "the result")
        with self.assertRaises(StageError) as caught:
            self.in_stage(lambda conn: conn.close())
        self.assertEqual((str(caught.exception), caught.exception.exit_code), (LOST.format("SXC_PG_DSN"), EXIT_ENV))

    def test_a_loss_that_the_stage_caught_is_the_stop_and_the_next_stage_starts_afresh(self):
        def caught_it(conn):
            with contextlib.suppress(Exception):
                conn.run("SELECT 1")
            return "a result without the database"

        def wrapped_it(conn):
            try:
                conn.run("SELECT 1")
            except Exception:
                raise StageError("grain: database_unavailable", 2) from None

        for work in (caught_it, wrapped_it):
            with self.subTest(work.__name__), self.assertRaises(StageError) as caught:
                self.in_stage(work)
            self.assertEqual((str(caught.exception), caught.exception.exit_code), (LOST.format("SXC_PG_DSN"), EXIT_ENV))
            self.assertIsNone(caught.exception.__context__, "stopped() would tell the earlier error")
        self.assertEqual(stops.run("build", SimpleNamespace(), lambda: "the next result"), "the next result")
        with self.assertRaises(StageError) as caught:
            stops.run("build", SimpleNamespace(), mock.Mock(side_effect=StageError("another stop", 2)))
        self.assertEqual((str(caught.exception), caught.exception.exit_code), ("another stop", 2))

    def test_cube_replay_says_that_its_schemas_can_still_be_there(self):
        """Its result said so with the reason owned_schema_cleanup_failed, and that stays true without the connection."""
        def replay(conn):
            res = Result("cube_replay")
            with contextlib.suppress(InterfaceError):
                conn.run("SELECT 1")
            res.add("cube_replay:cleanup", "error", reason="owned_schema_cleanup_failed")
            return res

        with self.assertRaises(StageError) as caught:
            self.in_stage(replay)
        self.assertEqual(caught.exception.next_action, "check the server, then rerun build; the schemas sxc_replay_... of this run "
                                                       "can still be in that database")


if __name__ == "__main__":
    unittest.main()
