"""v0.67.0 without a database: the marks on generated tables and views, how build reports objects it did not make, which
files the stages replace, what doctor makes of the ways to a source table, what a DSN may ask for, and which filter values
a measure may have.

The same behaviour against PostgreSQL 17 is in test_v0670_protect_pg.py.
"""

import contextlib
import copy
import dataclasses
import io
import json
import os
import re
import shutil
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import (closure, config, cube_gen, cube_run, data_rules_sql, db, doctor, evidence, marks,
                                 runtime_provenance, shapes, stage_build, stage_cube, write_access)
from semantic_crosscheck.marks import Existing
from semantic_crosscheck.result import EXIT_CONFIG, EXIT_ENV, EXIT_PASS, Result, StageError
from test_compare_unit import demo_model

HEX = "0" * 64
DEMO = pgfixture.DEMO_CONFIG


def console_of(argv: list) -> tuple:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = sxc.main(argv)
    return code, buf.getvalue()


class CatalogConn:
    """pg8000 stand-in for the statements build sends before its first change: the source tables are complete and the
    output schema holds the given relations. Any other statement is a failure of the test."""

    def __init__(self, relations):
        self.relations, self.columns, self.sent = relations, None, []

    def run(self, sql: str, **params):
        self.sent.append(sql)
        if sql == stage_build.SOURCE_SQL:
            self.columns = [{"name": n} for n in ("found", "usage", "readable", "columns")]
            return [[True, True, True, ["parent_id", "child_id", "line_no", "qty_per", "part_id", "location_id", "qty",
                                        "order_id", "qty_open", "status", "due_date"]]]
        if sql == marks.NAMED_SQL:
            return [list(r) for r in self.relations if r[0] in params["names"]]
        raise AssertionError("build went on: " + sql[:80])

    def close(self):
        pass


class MarkTextTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load(DEMO)
        self.h = self.cfg.hierarchies["has_component"]

    def closure_text(self, **changes) -> str:
        cfg = copy.deepcopy(self.cfg)
        for name, value in changes.items():
            setattr(cfg.hierarchies["has_component"], name, value)
        return closure.planned(cfg, cfg.hierarchies["has_component"])[0].text

    def test_a_mark_names_tool_kind_entry_and_definition_only(self):
        table, cycles = closure.planned(self.cfg, self.h)
        self.assertRegex(table.text, r"^semantic-crosscheck closure table: hierarchy has_component, definition [0-9a-f]{64}$")
        self.assertRegex(cycles.text, r"^semantic-crosscheck cycle table: hierarchy has_component, definition [0-9a-f]{64}$")
        view = shapes.planned(self.cfg)[0]
        self.assertRegex(view.text, r"^semantic-crosscheck shape view: shape child_exists, definition [0-9a-f]{64}$")
        self.assertEqual((table.relation, table.relkind, view.relation, view.relkind),
                         ("sxc_out.has_component_closure", "r", "sxc_out.v_shape_child_exists", "v"))
        for text in (table.text, cycles.text, view.text):
            self.assertNotIn(sxc.VERSION, text)
            self.assertNotRegex(text, r"[\\/]|\d{4}-\d{2}-\d{2}")

    def test_the_same_configuration_gives_the_same_marks(self):
        again = config.load(DEMO)
        self.assertEqual(closure.planned(self.cfg, self.h), closure.planned(again, again.hierarchies["has_component"]))
        self.assertEqual(shapes.planned(self.cfg), shapes.planned(again))

    def test_what_decides_the_rows_changes_the_definition(self):
        plain = self.closure_text()
        texts = {self.closure_text(parent="child_id", child="parent_id"), self.closure_text(quantity="line_no"),
                 self.closure_text(on_cycle="report"), self.closure_text(edge="stock")}
        self.assertEqual(len(texts | {plain}), 5)
        self.assertEqual(self.closure_text(max_depth=9), plain)      # a closure cut short by max_depth is never written
        cfg = copy.deepcopy(self.cfg)
        cfg.shapes[1].min_exclusive = 1
        old, new = shapes.planned(self.cfg), shapes.planned(cfg)
        self.assertEqual([a == b for a, b in zip(old, new)], [True, False, True, True])

    def test_only_a_mark_can_become_a_comment(self):
        table = closure.planned(self.cfg, self.h)[0]
        self.assertEqual(marks.comment_statement(table),
                         f'COMMENT ON TABLE "sxc_out"."has_component_closure" IS \'{table.text}\'')
        for text in ("x' ; DROP TABLE t; --", table.text + "\n", table.text.upper(), ""):
            with self.assertRaises(ValueError):
                marks.comment_statement(marks.Planned(table.relation, "r", text))


class KindTest(unittest.TestCase):
    """Which existing relations count as build's own."""

    def setUp(self):
        self.cfg = config.load(DEMO)

    def kind(self, name, relkind, comment):
        return marks.kind_of(self.cfg, Existing(name, relkind, f"sxc_out.{name}", comment))

    def test_the_mark_counts_only_under_its_own_name_and_kind(self):
        table = f"semantic-crosscheck closure table: hierarchy h, definition {HEX}"
        view = f"semantic-crosscheck shape view: shape s, definition {HEX}"
        self.assertEqual(self.kind("h_closure", "r", table), marks.CLOSURE)
        self.assertEqual(self.kind("v_shape_s", "v", view), marks.SHAPE)
        self.assertEqual(self.kind("h_cycles", "r", table.replace("closure table", "cycle table")), marks.CYCLES)
        for name, relkind, comment in (("h_cycles", "r", table), ("my_copy", "r", table), ("h_closure", "v", table),
                                       ("h_closure", "p", table), ("h_closure", "r", ""), ("h_closure", "r", "my table"),
                                       ("h_closure", "r", table + " "), ("h_closure", "r", "x " + table),
                                       ("v_shape_s", "v", table), ("v_shape_t", "v", view),
                                       ("h_closure", "r", table.replace("hierarchy h", "shape h")),
                                       ("h_closure", "r", table.replace(HEX, "00"))):
            self.assertEqual(self.kind(name, relkind, comment), "", (name, relkind, comment))
        self.assertEqual(self.kind("x_closure", "r", table.replace("hierarchy h", "hierarchy " + "a" * 60)), "")

    def test_the_views_of_data_rules_name_their_rule(self):
        mark = data_rules_sql.view_marker
        self.assertEqual(mark("v_rule_x"), "semantic-crosscheck data rule view: rule x, rows are cross-checked only by "
                                           "sxc.py data-rules")
        self.assertEqual(marks.planned_rule_views(self.cfg, ["x"]),
                         [marks.Planned("sxc_out.v_rule_x", "v", mark("v_rule_x")),
                          marks.Planned("sxc_out.v_rules_subjects", "v", mark("v_rules_subjects"))])
        self.assertEqual(self.kind("v_rule_x", "v", mark("v_rule_x")), marks.RULE)
        self.assertEqual(self.kind("v_rules_subjects", "v", mark("v_rules_subjects")), marks.RULE)
        for name, relkind, comment in (("v_rule_y", "v", mark("v_rule_x")), ("my_rows", "v", mark("v_rule_x")),
                                       ("v_rules_subjects", "v", mark("v_rule_x")), ("v_rule_x", "v", mark("v_rules_subjects")),
                                       ("my_rows", "v", mark("v_rules_subjects")), ("v_rule_x", "r", mark("v_rule_x")),
                                       ("v_rule_x", "v", mark("v_rule_x") + " "), ("v_rule_x", "v", "")):
            self.assertEqual(self.kind(name, relkind, comment), "", (name, relkind, comment))

    def test_the_fixed_text_of_v066_still_counts_for_every_rule_view(self):
        marker = data_rules_sql.VIEW_MARKER
        self.assertEqual(self.kind("v_rule_x", "v", marker), marks.RULE)
        self.assertEqual(self.kind("v_rules_subjects", "v", marker), marks.RULE)
        for name, relkind in (("v_rule_x", "r"), ("v_shape_x", "v"), ("rule_x", "v")):
            self.assertEqual(self.kind(name, relkind, marker), "")


class ForeignObjectReportTest(unittest.TestCase):
    """The run stops before its first change and prints one statement per object."""

    RELATIONS = [("has_component_closure", "r", "sxc_out.has_component_closure", ""),
                 ("has_component_cycles", "m", "sxc_out.has_component_cycles", "notes"),
                 ("v_shape_qty_positive", "v", "sxc_out.v_shape_qty_positive", "")]

    def build(self, relations, *extra):
        conn = CatalogConn(relations)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "connect", return_value=conn):
            code, console = console_of(["build", "--config", str(DEMO), "--out", str(Path(tmp) / "out"), *extra])
            result = json.loads((Path(tmp) / "out" / "build" / "result.json").read_text(encoding="utf-8"))
        return code, console, result, conn

    def test_every_object_is_listed_with_its_statement(self):
        code, console, result, conn = self.build(self.RELATIONS)
        self.assertEqual(code, 2, console)
        self.assertEqual(conn.sent[-1], marks.NAMED_SQL)               # nothing was sent after the look at the names
        statements = ["DROP MATERIALIZED VIEW sxc_out.has_component_cycles;", "DROP VIEW sxc_out.v_shape_qty_positive;",
                      "DROP TABLE sxc_out.has_component_closure;"]
        detail = result["checks"][0]["detail"]
        self.assertEqual((result["checks"][0]["status"], detail["reason"], detail["statements"]),
                         ("error", "unmarked_objects", statements))
        self.assertEqual([line.strip() for line in console.splitlines() if line.strip().startswith("DROP")], statements)
        self.assertLessEqual(len(re.findall(r"\.(?= |$)", detail["message"])), 2)       # at most two sentences
        self.assertTrue(detail["message"].startswith("source.output_schema: "))
        self.assertIn("v0.66 or earlier", result["next_safe_action"])
        self.assertIn("in the database of SXC_PG_DSN and rerun this stage", result["next_safe_action"])
        self.assertIn(result["next_safe_action"], console)

    def test_one_object_is_spoken_of_in_the_singular(self):
        _code, _console, result, _conn = self.build(self.RELATIONS[:1])
        self.assertIn("already holds 1 table or view under a name", result["checks"][0]["detail"]["message"])

    def test_quiet_keeps_the_exit_code_and_the_result(self):
        code, console, result, _conn = self.build(self.RELATIONS, "--quiet")
        self.assertEqual((code, len(console.strip().splitlines())), (2, 1))
        self.assertEqual(result["checks"][0]["detail"]["objects"], 3)

    def test_only_the_names_of_this_run_are_asked_for(self):
        cfg = config.load(DEMO)
        names = {o.relation for o in stage_build.planned_objects(cfg, list(cfg.hierarchies.values()))}
        self.assertEqual(names, {"sxc_out.has_component_closure", "sxc_out.has_component_cycles",
                                 *(f"sxc_out.v_shape_{s.id}" for s in cfg.shapes)})
        self.assertEqual({o.relation for o in stage_build.planned_objects(cfg, [])},
                         {f"sxc_out.v_shape_{s.id}" for s in cfg.shapes})


class WriteAccessTest(unittest.TestCase):
    """What doctor makes of the answers; the queries themselves are tested against PostgreSQL."""

    def test_only_findings_are_in_the_detail(self):
        clean = write_access.Access(tables=1, own=("INSERT",), undecided_functions=3, covered=frozenset({1}))
        self.assertEqual(write_access.findings((), clean), {})
        found = write_access.findings(("CREATEROLE", "database_owner"),
                                      write_access.Access(by_set_role=("UPDATE", "owner"), related=2, functions=1))
        self.assertEqual(found, {"role_attributes": "CREATEROLE,database_owner", "by_set_role": "UPDATE,owner",
                                 "related_tables": 2, "definer_functions": 1})

    def test_every_finding_has_a_remedy_of_at_most_two_sentences(self):
        found = {"role_attributes": "SUPERUSER", "by_set_role": "DELETE", "related_tables": 2, "definer_functions": 4}
        for key, value in found.items():
            with self.subTest(key):
                text = write_access.hint("src.stock", {key: value})
                self.assertIn(str(value) if key != "by_set_role" else "src.stock", text)
                self.assertLessEqual(len(re.findall(r"\.\s", text)), 1, text)
        self.assertEqual(write_access.hint("src.stock", {}), "")

    def test_older_servers_are_asked_without_the_columns_they_lack(self):
        """doctor reports a server before PostgreSQL 17 as a failed check and must not break on its catalogs."""
        old = write_access.attributes_sql(150000) + write_access.tables_sql(130000)
        for name in ("inherit_option", "set_option", "pg_get_function_sqlbody"):
            with self.subTest(name):
                self.assertNotIn(name, old)
                self.assertIn(name, write_access.attributes_sql(170000) + write_access.tables_sql(170000)
                              + write_access.bodies_sql(170000))
        self.assertNotIn("pg_get_function_sqlbody", write_access.bodies_sql(130000))
        for sql in (write_access.tables_sql, doctor._privileges_sql):       # a privilege that PostgreSQL 16 does not know
            self.assertEqual(["oid, 'MAINTAIN')" in sql(version) for version in (160000, 170000)], [False, True], sql)
        self.assertIn("coalesce(c.oid, 0)::bigint AS relation_oid", doctor._privileges_sql(130000))


SECRET = "Sekret77"                                           # synthetic; no output may hold it
# every connection parameter in the documentation of libpq 17 and 18
LIBPQ = """host hostaddr port dbname user password passfile require_auth channel_binding connect_timeout client_encoding
options application_name fallback_application_name keepalives keepalives_idle keepalives_interval keepalives_count
tcp_user_timeout replication gssencmode sslmode requiressl sslnegotiation sslcompression sslcert sslkey sslpassword
sslcertmode sslrootcert sslcrl sslcrldir sslsni requirepeer ssl_min_protocol_version ssl_max_protocol_version
min_protocol_version max_protocol_version krbsrvname gsslib gssdelegation scram_client_key scram_server_key service
servicefile target_session_attrs load_balance_hosts sslkeylogfile oauth_issuer oauth_client_id oauth_client_secret
oauth_scope""".split()


class RecordingConnection:
    """Takes pg8000's place and keeps the arguments."""

    def __init__(self, **kwargs):
        self.kwargs, self.sent = kwargs, []

    def run(self, sql: str, **_params):
        self.sent.append(sql)
        return [["170004"]] if sql == "SHOW server_version_num" else []

    def close(self):
        pass


class AskingServer:
    """The front door of a PostgreSQL server: no TLS, asks for a password in one of three ways, refuses every answer."""

    REQUESTS = {"scram": struct.pack("!I", 10) + b"SCRAM-SHA-256\0\0", "md5": struct.pack("!I", 5) + b"salt",
                "clear": struct.pack("!I", 3)}

    def __init__(self, kind: str):
        self.kind = kind
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.socket.accept()
            except OSError:                                    # closed
                return
            with conn, contextlib.suppress(OSError, struct.error):
                conn.settimeout(20)
                if struct.unpack("!I", self.message(conn)[:4])[0] == 80877103:         # SSLRequest
                    conn.sendall(b"N")
                    self.message(conn)
                body = self.REQUESTS[self.kind]
                conn.sendall(b"R" + struct.pack("!I", len(body) + 4) + body)
                if conn.recv(4096):
                    error = b"SFATAL\0VFATAL\0C28P01\0Mpassword authentication failed\0\0"
                    conn.sendall(b"E" + struct.pack("!I", len(error) + 4) + error)

    @staticmethod
    def message(conn) -> bytes:
        return conn.recv(struct.unpack("!I", conn.recv(4))[0] - 4)

    def close(self):
        self.socket.close()
        self.thread.join(5)


class DsnCase(unittest.TestCase):
    ENV = "SXC_PG_DSN"

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {})
        patcher.start()
        self.addCleanup(patcher.stop)
        for var in ("PGPASSWORD", "PGSSLMODE", "PGSSLROOTCERT", *db.UNSUPPORTED_PG_ENV):
            os.environ.pop(var, None)

    def connect(self, query: str = "", start: str = f"postgresql://u:{SECRET}@h/db"):
        os.environ[self.ENV] = start + (f"?{query}" if query else "")
        with mock.patch("pg8000.native.Connection", RecordingConnection):
            return db.connect(self.ENV)

    def refused(self, query: str) -> StageError:
        with self.assertRaises(StageError) as caught:
            self.connect(query)
        self.assertEqual(caught.exception.exit_code, EXIT_ENV)
        self.assertIsInstance(caught.exception.__cause__, db.DsnError)
        self.assertNotIn(SECRET, str(caught.exception) + str(caught.exception.__cause__.parameter))
        self.assertTrue(str(caught.exception).startswith(f"{self.ENV}: "))
        return caught.exception


class DsnParameterTest(DsnCase):
    """P6: what a DSN asks for is done, accepted because it changes nothing, or refused by name; never dropped silently."""

    def test_every_name_of_libpq_has_exactly_one_group(self):
        refused = [name for names, _why in db.REFUSED for name in names]
        groups = [*db.HONOURED, *db.WITHOUT_EFFECT, *refused]
        self.assertEqual(sorted(groups), sorted({*LIBPQ, "ssl"}))              # ?ssl=true is JDBC's spelling
        self.assertEqual(len(groups), len(set(groups)))

    def test_refused_names_are_named_and_say_what_to_do(self):
        for names, why in db.REFUSED:
            for name in names:
                with self.subTest(name):
                    e = self.refused(f"{name}={SECRET}")
                    self.assertEqual((str(e), e.__cause__.parameter), (f"{self.ENV}: DSN parameter {name} {why}", name))
        self.assertIn("PGPASSWORD", str(self.refused("password=x")))
        self.assertIn("use sslmode=require", str(self.refused("ssl=true")))

    def test_an_unknown_name_is_refused_by_name(self):
        e = self.refused(f"foo={SECRET}")
        self.assertIn("unknown DSN parameter foo;", str(e))
        self.assertEqual(e.__cause__.parameter, "foo")

    def test_the_rest_of_a_password_is_not_taken_for_a_name(self):
        """?password=ab&cd=ef: the password was meant to be ab&cd=ef."""
        for query in (f"password=ab&{SECRET}=1", f"sslpassword=ab&{SECRET}=1", f"foo%20{SECRET}=1", f"foo=1&%2B{SECRET}=1"):
            with self.subTest(query.replace(SECRET, "<secret>")):
                self.assertNotIn(SECRET.lower(), str(self.refused(query)).lower())

    def test_honoured_parameters_reach_the_driver(self):
        plain = self.connect()
        self.assertEqual((plain.kwargs["timeout"], plain.sent[0]),
                         (db.CONNECT_TIMEOUT_S, "SET application_name = 'semantic-crosscheck'"))
        self.assertEqual(plain.kwargs.keys() & {"application_name", "startup_params"}, set())
        conn = self.connect("application_name=nightly&connect_timeout=5&options=-c%20work_mem%3D8MB")
        self.assertEqual((conn.kwargs["application_name"], conn.kwargs["timeout"], conn.kwargs["startup_params"]),
                         ("nightly", 5, {"options": "-c work_mem=8MB"}))
        self.assertEqual([sql for sql in conn.sent if "application_name" in sql], [])
        for value, seconds in (("0", None), ("-1", None), ("", db.CONNECT_TIMEOUT_S)):
            with self.subTest(connect_timeout=value):
                self.assertEqual(self.connect(f"connect_timeout={value}").kwargs["timeout"], seconds)
        for value in (SECRET, "5s", "1.5"):
            with self.subTest(bad=value):
                self.assertIn("connect_timeout must be a whole number of seconds", str(self.refused(f"connect_timeout={value}")))

    def test_the_runtime_probe_keeps_its_own_deadline(self):
        """It takes the arguments of the DSN and adds its time limit itself."""
        os.environ[self.ENV] = f"postgresql://u:{SECRET}@h/db?connect_timeout=60&options=-c%20work_mem%3D8MB"
        with mock.patch("pg8000.native.Connection", RecordingConnection):
            conn = runtime_provenance._connect(self.ENV)
        self.assertEqual((conn.kwargs["timeout"], conn.kwargs["startup_params"]),
                         (runtime_provenance.PROBE_TIMEOUT_S, {"options": "-c work_mem=8MB"}))

    def test_a_honoured_parameter_may_stand_there_once(self):
        for name in db.HONOURED:
            with self.subTest(name):
                e = self.refused(f"{name}=1&{name.upper()}=1")
                self.assertIn(f"duplicate DSN parameter {name} is not allowed", str(e))
                self.assertEqual(e.__cause__.parameter, name)

    def test_names_without_an_effect_change_nothing(self):
        plain = self.connect().kwargs
        for name in db.WITHOUT_EFFECT:
            with self.subTest(name):
                self.assertEqual(self.connect(f"{name}=1").kwargs, plain)

    def test_the_cube_child_gets_the_same_options_and_name(self):
        cfg = config.load(DEMO)
        own = f"-c default_transaction_read_only=on -c statement_timeout={cfg.cube.query_timeout_s * 1000}"
        os.environ[self.ENV] = "postgresql://u@h/db"
        env = cube_run.child_env(cfg, 1, "s")
        self.assertEqual((env["PGOPTIONS"], env.get("PGAPPNAME")), (own, None))
        os.environ[self.ENV] += "?application_name=nightly&options=-c%20default_transaction_read_only%3Doff"
        env = cube_run.child_env(cfg, 1, "s")
        self.assertEqual((env["PGOPTIONS"], env["PGAPPNAME"]), (f"-c default_transaction_read_only=off {own}", "nightly"))


class RedactTest(unittest.TestCase):
    def test_a_password_behind_an_encoded_separator_is_not_shown(self):
        for dsn, shown in ((f"postgresql://sxc_check%3A{SECRET}@h:5432/db", "postgresql://sxc_check...@h:5432/db"),
                           (f"postgresql://sxc_check%20{SECRET}@h/db", "postgresql://sxc_check...@h/db"),
                           (f"postgresql://%3A{SECRET}@h/db", "postgresql://...@h/db"),
                           (f"postgresql://u@h/db%3Fpassword%3D{SECRET}", "postgresql://u@h/db..."),
                           (f"postgresql://u:{SECRET}@h/db?options={SECRET}", "postgresql://u@h/db")):
            with self.subTest(shown):
                self.assertEqual(db.redact(dsn), shown)

    def test_ordinary_names_are_shown_whole(self):
        for dsn in ("postgresql://us%40er@h/my%20db", "postgresql://sxc-check.2@[::1]:5433/db_1", "postgres://h/", "postgres://u@h",
                    "postgresql://%EA%B2%80%EC%82%AC@h/%EC%9E%90%EC%9E%AC", "postgresql://u@db-1.my_net.example:5432/db",
                    "postgresql://u@[fe80::1%eth0]/db", "postgresql://u@\uc790\uc7ac.example/db",
                    "postgresql://u@\u0939\u093f\u0928\u094d\u0926\u0940.example/db"):       # with combining marks
            with self.subTest(dsn):
                self.assertEqual(db.redact(dsn), dsn)

    def test_a_password_in_the_place_of_the_host_is_neither_shown_nor_looked_up(self):
        """user%3Apassword%40host: with an encoded @ all of it is the host, and a lookup would send it to the name servers."""
        for start in (f"sxc_check%3A{SECRET}%40h", f"sxc_check%3A{SECRET}%40h:5432", f"h;password={SECRET}", f"h password={SECRET}",
                      f"h,{SECRET}", "u@%2Ftmp"):
            dsn = f"postgresql://{start}/db"
            with self.subTest(start.replace(SECRET, "<secret>")):
                with mock.patch.dict(os.environ, {"SXC_PG_DSN": dsn}), mock.patch("pg8000.native.Connection") as driver:
                    with self.assertRaises(StageError) as caught:
                        db.connect("SXC_PG_DSN")
                driver.assert_not_called()
                self.assertTrue(str(caught.exception).startswith("SXC_PG_DSN holds a malformed DSN: use postgresql://user"))
                self.assertIsInstance(caught.exception.__cause__, db.DsnError)
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertEqual(db.redact(dsn), "postgresql://<malformed>")


class DoctorConnectTest(DsnCase):
    """D15 and P6 as the user meets them: one line of doctor or build has to say what is wrong with the connection."""

    def stage(self, name: str, dsn: str) -> tuple:
        os.environ[self.ENV] = dsn
        with tempfile.TemporaryDirectory() as d:
            code, console = console_of([name, "--config", str(DEMO), "--out", d])
            files = "".join(p.read_text(encoding="utf-8") for p in Path(d).rglob("*") if p.is_file())
            result = json.loads((Path(d) / name / "result.json").read_text(encoding="utf-8"))
        self.assertNotIn(SECRET, console + files)
        return code, console, result

    def test_doctor_names_a_refused_parameter(self):
        dsn = "postgresql://u@127.0.0.1:1/db?"
        for query, parameter, words in (("sslmode=disable&sslmode=disable", "sslmode", "duplicate DSN parameter sslmode"),
                                        ("sslcert=x.pem", "sslcert", "DSN parameter sslcert is not supported"),
                                        ("sslmode=foo", "sslmode", "sslmode must be one of disable"),
                                        (f"password={SECRET}", "password", "DSN parameter password is not read"),
                                        ("foo=bar", "foo", "unknown DSN parameter foo")):
            with self.subTest(query.split("=")[0]):
                code, console, result = self.stage("doctor", dsn + query)
                check = next(c for c in result["checks"] if c["id"] == "connect")
                self.assertEqual((code, check["status"], check["detail"]["reason"], check["detail"]["parameter"]),
                                 (1, "fail", "bad_dsn", parameter))
                self.assertIn(f"parameter={parameter}", console)
                self.assertIn(words, result["next_safe_action"])
                self.assertIn(result["next_safe_action"], console)
                self.assertNotIn("start PostgreSQL", result["next_safe_action"])

    def test_a_missing_password_is_called_that(self):
        for kind in AskingServer.REQUESTS:
            with self.subTest(kind):
                server = AskingServer(kind)
                self.addCleanup(server.close)
                dsn = f"postgresql://sxc_check@127.0.0.1:{server.port}/db"
                code, _console, result = self.stage("doctor", dsn)
                check = next(c for c in result["checks"] if c["id"] == "connect")
                self.assertEqual((code, check["detail"]), (1, {"reason": "no_password", "exception": "NoPassword", "sqlstate": ""}))
                self.assertIn("set PGPASSWORD", result["next_safe_action"])
                code, console, _result = self.stage("build", dsn)
                self.assertEqual(code, EXIT_ENV)
                self.assertIn("the server asks for a password, and there is none in the DSN or in PGPASSWORD", console)

    def test_a_password_behind_an_encoded_colon_is_never_shown(self):
        server = AskingServer("scram")
        self.addCleanup(server.close)
        for name in ("doctor", "build"):
            with self.subTest(name):
                _code, console, _result = self.stage(name, f"postgresql://sxc_check%3A{SECRET}@127.0.0.1:{server.port}/db")
                if name == "build":
                    self.assertIn(f"postgresql://sxc_check...@127.0.0.1:{server.port}/db", console)
                _code, console, _result = self.stage(name, f"postgresql://sxc_check%3A{SECRET}%40127.0.0.1:{server.port}/db")
                self.assertIn("SXC_PG_DSN holds a malformed DSN", console)          # stage() looks for the password

    def test_a_wrong_password_is_a_refusal_by_the_server(self):
        server = AskingServer("clear")
        self.addCleanup(server.close)
        dsn = f"postgresql://sxc_check:{SECRET}@127.0.0.1:{server.port}/db"
        _code, _console, result = self.stage("doctor", dsn)
        check = next(c for c in result["checks"] if c["id"] == "connect")
        self.assertEqual((check["detail"]["reason"], check["detail"]["sqlstate"]), ("rejected", "28P01"))
        self.assertIn("the server refused the connection (SQLSTATE 28P01: the role or its password was refused)", result["next_safe_action"])
        self.assertIn("DatabaseError, SQLSTATE 28P01", self.stage("build", dsn)[1])

    def test_a_refusal_says_what_a_common_code_means(self):
        for code, said in (("3D000", "3D000: the database does not exist"), ("53300", "53300"),
                           ("28000", "28000: the role does not exist or may not connect this way")):
            with self.subTest(code):
                self.assertIn(f"the server refused the connection (SQLSTATE {said}): correct the role, ",
                              doctor.connect_hint("SXC_PG_DSN", "rejected", {"sqlstate": code}, None))


class FilterValueTest(unittest.TestCase):
    """P4: in the generated model Cube reads a backslash as an escape and braces as a template, and it changes line breaks
    (CubeTextTest). A filter with such a value selected other rows, or Cube answered with HTTP 500, while the cube stage
    passed."""

    REFUSED = ("back\\slash", "\\", "C:\\TEMP\\NEW", "{CUBE}", "{{ X }}", "${X}", "{X}", "A{B", "A}B", "A\nB", "A\r\nB", "A\rB",
               "A\n", "\0", "A\0B")
    KEPT = ("O'BRIEN", "50%", "%S", 'SAY "HI"', "\ud655\uc815", "", "$1", "A;B", "A--B", "A:B", "A/*X*/B", "- A: [B", "A`B")
    # (key of the measure, column, measure in the demo, the line that is replaced)
    FILTERS = (("filter", "status", "firm_open", 'filter = { status = ["FIRM"] }'),
               ("filter_normalized", "location_id", "on_hand", 'filter_normalized = { location_id = ["MAIN", "SUB"] }'))

    @staticmethod
    def demo(key: str, column: str, line: str, values: list) -> bytes:
        text = DEMO.read_text(encoding="utf-8")
        new = f"{key} = {{ {column} = {json.dumps(values, ensure_ascii=False)} }}"
        assert line in text
        return text.replace(line, new, 1).encode("utf-8")

    def test_a_value_that_cube_would_change_is_refused(self):
        for key, column, measure, line in self.FILTERS:
            for value in self.REFUSED:
                value = value if key == "filter" else value.upper()
                with self.subTest(key=key, value=value):
                    with self.assertRaises(StageError) as caught:
                        config.loads(self.demo(key, column, line, ["FIRM", value]), DEMO)
                    self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
                    self.assertTrue(str(caught.exception).startswith(
                        f"crosscheck.toml [measures.{measure}]: {key} '{column}': value 2 holds a backslash, {{, }}, a line break or U+0000, "))

    def test_ordinary_punctuation_and_other_scripts_are_kept(self):
        for key, column, measure, line in self.FILTERS:
            with self.subTest(key):
                cfg = config.loads(self.demo(key, column, line, list(self.KEPT)), DEMO)
                self.assertEqual(getattr(cfg.measures[measure], key), {column: list(self.KEPT)})
                clause = cube_gen.where_clauses(cfg.measures[measure])[1]
                self.assertIn("'O''BRIEN', '50%', '%S', 'SAY \"HI\"', '\ud655\uc815', '', '$1',", clause)

    def test_the_stage_stops_before_it_reads_anything(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "crosscheck.toml"
            key, column, _measure, line = self.FILTERS[0]
            path.write_bytes(self.demo(key, column, line, [f"{SECRET}\\1"]))
            for stage in ("build", "cube", "verify"):
                with self.subTest(stage):
                    code, console = console_of([stage, "--config", str(path), "--out", str(Path(d) / "out")])
                    self.assertEqual(code, EXIT_CONFIG)
                    self.assertIn("[measures.firm_open]: filter 'status': value 1 holds a backslash", console)
                    self.assertNotIn(SECRET, console)

    def test_the_generator_does_not_write_such_a_value_either(self):
        for value in self.REFUSED:
            with self.subTest(value), self.assertRaises(ValueError):
                cube_gen._lit(value)
        self.assertEqual([cube_gen._lit(v) for v in ("O'Brien", "", 7)], ["'O''Brien'", "''", "7"])

    def test_a_line_separator_does_not_break_the_line_in_the_model(self):
        """str.splitlines() and some YAML readers break at three characters that JSON leaves as they are. The writer cut the
        text there, and Cube read a space in their place."""
        for char in ("\x85", "\u2028", "\u2029"):
            with self.subTest(char=ascii(char)):
                lines = cube_gen.to_yaml({"cubes": [{"name": "m", "sql": f"SELECT 'a{char}b'"}]}).splitlines()
                self.assertEqual(lines[:2], ["cubes:", "  - name: \"m\""])
                self.assertEqual([json.loads(line.partition("sql: ")[2]) for line in lines[2:]], [f"SELECT 'a{char}b'"])


class SchemaConn:
    """pg8000 stand-in for `build --clean`: an output schema that holds the given relations. refuse maps the name of a
    relation to the SQLSTATE of its DROP, or to the name of a view that must be dropped before it."""

    def __init__(self, relations, refuse=None):
        self.relations, self.refuse, self.columns, self.sent = list(relations), dict(refuse or {}), None, []

    def run(self, sql: str, **params):
        self.sent.append(sql)
        if sql == marks.SCHEMA_SQL:
            return [list(r) for r in self.relations]
        if sql.startswith("DROP "):
            name = sql.rpartition(".")[2]
            why = self.refuse.get(name, "")
            if why in [r[0] for r in self.relations]:
                why = "2BP01"
            if len(why) == 5:
                raise RuntimeError({"C": why, "M": "message with row values"})
            self.relations = [r for r in self.relations if r[0] != name]
        elif not sql.startswith(("BEGIN", "COMMIT", "ROLLBACK", "SET LOCAL ", "SAVEPOINT ", "RELEASE ", "SELECT pg_advisory")):
            raise AssertionError("clean sent: " + sql[:80])
        return []

    def close(self):
        pass


class CleanTest(unittest.TestCase):
    """detect-4: `build --clean` drops what carries the mark, in one transaction, and leaves a result nothing can pass on."""

    CLOSURE = ("h_closure", "r", "sxc_out.h_closure", f"semantic-crosscheck closure table: hierarchy h, definition {HEX}")
    A, B = ((f"v_shape_{s}", "v", f"sxc_out.v_shape_{s}", f"semantic-crosscheck shape view: shape {s}, definition {HEX}")
            for s in "ab")
    MINE = ("notes", "r", "sxc_out.notes", "")

    REVIEW = shapes.fk_review_sql(config.load(DEMO))

    def clean(self, relations, *options, refuse=None, before=None):
        conn = SchemaConn(relations, refuse)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "connect", return_value=conn):
            out = Path(tmp) / "out"
            for name, text in (before or {}).items():
                (out / "build").mkdir(parents=True, exist_ok=True)
                (out / "build" / name).write_text(text, encoding="utf-8", newline="")
            code, console = console_of(["build", "--config", str(DEMO), "--out", str(out), *(options or ("--clean",))])
            files = {p.name: p.read_text(encoding="utf-8") for p in (out / "build").iterdir()} if (out / "build").is_dir() else {}
        return code, console, json.loads(files["result.json"]) if "result.json" in files else {}, conn, files

    def test_marked_objects_go_and_the_result_is_no_pass(self):
        code, console, result, conn, files = self.clean([self.CLOSURE, self.MINE, self.A, self.B],
                                                        before={"shapes.ttl": "old", "fk_review.sql": self.REVIEW, "build.sql": "old"})
        self.assertEqual(code, 1, console)
        self.assertEqual([r[0] for r in conn.relations], ["notes"])
        drops = [s for s in conn.sent if s.startswith("DROP ")]
        self.assertEqual(drops, ["DROP VIEW sxc_out.v_shape_a", "DROP VIEW sxc_out.v_shape_b", "DROP TABLE sxc_out.h_closure"])
        self.assertEqual((conn.sent[0], conn.sent[-1], conn.sent.count("BEGIN")), ("BEGIN", "COMMIT", 1))
        self.assertEqual([(c["id"], c["status"], c["config_ref"], c["detail"]) for c in result["checks"]],
                         [("build:clean", "not_run", "source.output_schema",
                           {"reason": "cleaned", "scope": "all", "views": 2, "tables": 1, "unmarked_left": 1,
                            "objects": ["v_shape_a", "v_shape_b", "h_closure"]})])
        self.assertEqual(result["status"], "not_run")
        self.assertIn("NOTE  sxc_out: dropped 2 view(s) and 1 table(s) of build: v_shape_a, v_shape_b, h_closure", console)
        self.assertIn("NOTE  sxc_out: 1 table(s) or view(s) without the mark of build stay as they are", console)
        self.assertNotIn("notes", console)                         # the name of an object that is not in the configuration
        self.assertEqual(sorted(files), ["build.sql", "result.json"])      # nothing left that a later stage could read
        for statement in drops:
            self.assertIn(statement + ";", files["build.sql"])

    def test_only_a_review_file_as_build_writes_it_is_removed(self):
        """A person works on build/fk_review.sql before it is applied."""
        cfg = config.load(DEMO)
        cfg.shapes += [dataclasses.replace(s, id=s.id + "_too") for s in cfg.shapes]
        two = shapes.fk_review_sql(cfg)
        self.assertEqual([text.count("NOT VALID;") for text in (self.REVIEW, two)], [1, 2])
        for name, text, own in (("as written", self.REVIEW, True), ("of another configuration", two, True),
                                ("with other line ends", self.REVIEW.replace("\n", "\r\n"), True),
                                ("a file of the user", "-- written by me\n", False), ("an empty file", "", False),
                                ("with a remark", self.REVIEW + "-- agreed\n", False),
                                ("with another constraint name", self.REVIEW.replace("sxc_fk_child_exists", "fk_line_part"), False),
                                ("with another column", self.REVIEW.replace('("child_id")', '("component_id")'), False),
                                ("with a remark in between", two.replace("\n\n-- shapes", "\n-- agreed\n\n-- shapes", 1), False),
                                ("ready to run", self.REVIEW.replace("\n-- ALTER TABLE", "\nALTER TABLE"), False),
                                ("without NOT VALID", self.REVIEW.replace(") NOT VALID;", ");"), False)):
            with self.subTest(name):
                code, console, _result, _conn, files = self.clean([], before={"fk_review.sql": text})
                self.assertEqual((code, files.get("fk_review.sql")), (1, None if own else text), console)
                self.assertEqual("NOTE  build/fk_review.sql was not written by build, was changed since, or comes from v0.66.0 or before "
                                 "and proposes other keys than this configuration, so it stays as it is"
                                 in console, not own)

    def test_views_only(self):
        for option in (("--clean=views",), ("--clean", "views")):
            code, console, result, conn, _files = self.clean([self.CLOSURE, self.A], *option)
            self.assertEqual((code, [r[0] for r in conn.relations]), (1, ["h_closure"]), console)
            self.assertEqual(result["checks"][0]["detail"]["scope"], "views")
            self.assertIn("1 table(s) of build stay", console)

    def test_a_view_that_reads_another_one_is_no_obstacle(self):
        code, console, result, conn, _files = self.clean([self.CLOSURE, self.A, self.B],
                                                         refuse={"h_closure": "v_shape_a", "v_shape_a": "v_shape_b"})
        self.assertEqual((code, conn.relations, result["status"]), (1, [], "not_run"), console)

    def test_what_cannot_be_dropped_rolls_everything_back(self):
        for code_, reason, words in (("2BP01", "dependent_objects", "another view or table in the database reads h_closure"),
                                     ("42501", "not_owner", "does not own h_closure"),
                                     ("57014", "database_error", "source.statement_timeout_ms")):
            code, console, result, conn, files = self.clean([self.CLOSURE, self.A], refuse={"h_closure": code_})
            detail = result["checks"][0]["detail"]
            self.assertEqual((code, result["status"], detail["reason"], detail["sqlstate"], detail["objects"]),
                             (1, "error", reason, code_, ["h_closure"]), console)
            self.assertEqual((conn.sent[-1], conn.sent.count("COMMIT")), ("ROLLBACK", 0))
            self.assertIn("DROP TABLE sxc_out.h_closure;", console)
            self.assertIn(words, result["next_safe_action"])
            self.assertIn("nothing was dropped", result["next_safe_action"])
            self.assertNotIn("dropped 1", console)
            self.assertNotIn("row values", console + files["build.sql"])

    def test_the_next_step_repeats_the_option_that_was_used(self):
        """After a refused --clean=views, a plain --clean would also drop the closure tables that the user wanted to keep."""
        for code_, words in (("2BP01", "drop that one and repeat"), ("42501", "as the owner, then repeat"),
                             ("57014", "raise the timeout, then repeat"), ("55P03", "(SQLSTATE 55P03): repeat")):
            for options, option in ((("--clean=views",), "--clean=views"), (("--clean", "views"), "--clean=views"),
                                    (("--clean",), "--clean")):
                with self.subTest(code=code_, options=options):
                    _code, _console, result, _conn, _files = self.clean([self.CLOSURE, self.A], *options,
                                                                        refuse={"v_shape_a": code_})
                    self.assertIn(words, result["next_safe_action"])
                    self.assertEqual(re.findall(r"`sxc\.py build ([^`]*)`", result["next_safe_action"]), [option])

    def test_the_first_obstacle_is_named(self):
        """A view of another role holds the table in place: the view is the one to deal with. After a timeout the other
        objects are not tried, because each of them would wait as long again."""
        _code, _console, result, _conn, _files = self.clean([self.CLOSURE, self.A],
                                                            refuse={"h_closure": "v_shape_a", "v_shape_a": "42501"})
        self.assertEqual(result["checks"][0]["detail"]["objects"], ["v_shape_a"])
        _code, _console, _result, conn, _files = self.clean([self.CLOSURE, self.A, self.B], refuse={"v_shape_a": "57014"})
        self.assertEqual(sum(s.startswith("DROP ") for s in conn.sent), 1)

    def test_an_empty_schema_is_no_error(self):
        code, console, result, _conn, _files = self.clean([])
        self.assertEqual((code, result["checks"][0]["detail"]["reason"]), (1, "cleaned"), console)
        self.assertIn("dropped 0 view(s) and 0 table(s) of build", console)

    def test_wrong_options_stop_before_the_database(self):
        code, console, _result, conn, _files = self.clean([self.A], "--clean", "--hierarchy", "has_component")
        self.assertEqual((code, conn.sent), (2, []), console)
        self.assertIn("--hierarchy", console)
        with self.assertRaises(SystemExit) as e:
            self.clean([self.A], "--clean=everything")
        self.assertEqual(e.exception.code, 2)

    def test_the_check_has_an_evidence_rule(self):
        self.assertEqual(evidence.kind_of("build", "build:clean"), "structural")

    def test_no_line_without_a_dependent_view(self):
        res = Result("build")
        stage_build.note_dependencies(config.load(DEMO), res, 0, 0)
        self.assertEqual(getattr(res, "_note_lines", []), [])
        stage_build.note_dependencies(config.load(DEMO), res, 3, 2)
        self.assertEqual(len(res._note_lines), 1)
        self.assertIn("sxc_out: 3 view(s) now depend on 2 source table(s)", res._note_lines[0])
        for words in ("ALTER COLUMN TYPE", "DROP COLUMN", "build --clean"):
            self.assertIn(words, res._note_lines[0])

    def test_views_that_no_entry_makes_are_not_promised_again(self):
        """The views of a configuration that had shapes still hold the tables. The line said that the next build creates them
        again, which no build without shapes and rule views does; a hierarchy makes tables only."""
        cfg, said = config.load(DEMO), []
        for change in (lambda: None, cfg.shapes.clear, cfg.hierarchies.clear,
                       lambda: setattr(cfg, "data_rules", SimpleNamespace(views=False)),
                       lambda: setattr(cfg, "data_rules", SimpleNamespace(views=True))):
            change()
            res = Result("build")
            stage_build.note_dependencies(cfg, res, 3, 2)
            said += res._note_lines
        own, *others, rules = said
        self.assertEqual(own, "NOTE  sxc_out: 3 view(s) now depend on 2 source table(s), so PostgreSQL refuses ALTER COLUMN TYPE, "
                              "DROP COLUMN and DROP TABLE on what they read. Run `sxc.py build --clean=views` before such a "
                              "change; the next build creates the views again")
        self.assertEqual(rules, own)
        self.assertEqual(others, ["NOTE  sxc_out: 3 view(s) of an earlier or another configuration depend on 2 source table(s), so "
                                  "PostgreSQL refuses ALTER COLUMN TYPE, DROP COLUMN and DROP TABLE on what they read. No entry of "
                                  "this configuration makes them again: when nobody needs them, run `sxc.py build --clean=views` as "
                                  "the role that owns them"] * 3)


class ModelFolderTest(unittest.TestCase):
    """The cube stage replaces the files in cube/model that an earlier run wrote, and stops before it changes anything when
    the folder holds another .yml or .yaml file: with --out in a project of the user it may be a model of the user."""

    @classmethod
    def setUpClass(cls):
        cls.model = demo_model(config.load(DEMO))
        cls.first = cls.model["cubes"][0]["name"]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "out"
        self.folder = self.out / "cube" / "model"

    def cube(self, model=None) -> tuple:
        """The stage from the command line, with a Cube that serves exactly the model; exit code, console, result."""
        model = model or self.model
        listed = [{"name": name} for name in stage_cube.public_members(model)]
        client = SimpleNamespace(meta=lambda: {"cubes": [{"dimensions": listed}]}, runtime={})
        with (mock.patch.object(stage_cube, "generate", return_value=(model, [])), mock.patch.dict(os.environ),
              mock.patch.object(stage_cube.measure_checks, "run"),          # reads the database, like generate
              mock.patch.object(cube_run, "serve", return_value=contextlib.nullcontext(client))):
            os.environ.pop("SXC_PG_DSN", None)
            code, console = console_of(["cube", "--config", str(DEMO), "--out", str(self.out)])
        return code, console, json.loads((self.out / "cube" / "result.json").read_text(encoding="utf-8"))

    def put(self, name: str, text: str = "# written by me\n") -> Path:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def files(self) -> dict:
        return {p.relative_to(self.out).as_posix(): p.read_bytes() for p in self.out.rglob("*")
                if p.is_file() and p.name not in ("result.json", ".gitignore")}

    def assert_stopped(self, *names: str, model=None) -> tuple:
        before = self.files()
        code, console, result = self.cube(model)
        self.assertEqual((code, self.files()), (EXIT_CONFIG, before), console)
        detail = result["checks"][0]["detail"]
        self.assertEqual((detail["reason"], detail["files"]), ("other_files", len(names)))
        self.assertIn(f"cube/model in the output folder of this stage holds {len(names)} .yml or .yaml file(s)", detail["message"])
        for name in names:
            self.assertIn(name, detail["message"])
        for text in (detail["message"], result["next_safe_action"]):
            self.assertIn(text, console)
            self.assertLessEqual(text.count(". "), 1)
        for words in ("--out", "move these files"):
            self.assertIn(words, result["next_safe_action"])
        return console, result

    def assert_written(self, model=None) -> None:
        model = model or self.model
        code, console, result = self.cube(model)
        self.assertEqual((code, result["status"]), (EXIT_PASS, "pass"), console)
        self.assertEqual({p.relative_to(self.folder).as_posix(): p.read_bytes() for p in self.folder.rglob("*") if p.is_file()},
                         {f"{c['name']}.yml": (cube_gen.to_yaml({"cubes": [c]}) + "\n").encode() for c in model["cubes"]})
        self.assertEqual(cube_gen.load_model(self.out), model)

    def test_a_file_of_the_user_stops_the_stage(self):
        for name in ("orders.yml", "orders.yaml", "ORDERS.YML", "cubes/orders.yml", f"{self.first}.yml", f"{self.first}.yaml"):
            for earlier in (False, True):
                with self.subTest(name, earlier=earlier):
                    shutil.rmtree(self.out, ignore_errors=True)
                    if earlier:
                        self.assert_written()
                    self.put(name)
                    self.assert_stopped(name)

    def test_a_model_json_of_the_user_makes_no_file_the_tools_own(self):
        for text in ("[]", "{", "null", '{"cubes": [1]}', '{"cubes": {"orders": 1}}', '{"cubes": [{"name": "orders"}]}'):
            with self.subTest(text):
                shutil.rmtree(self.out, ignore_errors=True)
                self.put("orders.yml")
                (self.out / "cube" / "model.json").write_text(text, encoding="utf-8")
                self.assert_stopped("orders.yml")

    def test_a_result_of_another_folder_makes_no_file_the_tools_own(self):
        """The result names the files and says what was in them: a file of the same name with another text is not meant."""
        self.assert_written()
        result = (self.out / "cube" / "result.json").read_bytes()
        shutil.rmtree(self.out)
        self.put(f"{self.first}.yml")
        (self.out / "cube" / "result.json").write_bytes(result)
        self.assert_stopped(f"{self.first}.yml")

    def test_an_edited_file_is_not_lost(self):
        self.assert_written()
        path = self.folder / f"{self.first}.yml"
        path.write_text(path.read_text(encoding="utf-8").replace("name:", "title: \"Mine\"\n    name:", 1), encoding="utf-8")
        self.assert_stopped(path.name)
        self.assert_stopped(path.name)                             # and not at the second try either
        path.rename(self.out / "mine.yml")
        self.assert_written()
        self.assertIn("Mine", (self.out / "mine.yml").read_text(encoding="utf-8"))

    def test_only_plain_names_are_shown(self):
        for name in ("a.yml", "b.yml", "c.yml", "d.yml", "e.yml", "f.yml", "someone's secret.yml"):
            self.put(name)
        code, console, result = self.cube()
        self.assertEqual(code, EXIT_CONFIG)
        self.assertIn("holds 7 .yml or .yaml file(s)", console)
        self.assertIn(": a.yml, b.yml, c.yml, d.yml, e.yml and 2 more. ", console)
        self.assertNotIn("secret", console + json.dumps(result))
        shutil.rmtree(self.folder)
        self.put("someone's secret.yml")
        code, console, result = self.cube()
        self.assertIn("were changed since. cube stopped", console)
        self.assertNotIn("secret", console + json.dumps(result))

    def test_the_files_of_an_earlier_run_are_replaced(self):
        """Between two runs an entity left the configuration and another one changed. The folder may come from v0.66, whose
        result does not name the files and which broke the line at a line separator, its model.json may be gone, and a
        run may have been interrupted."""
        spare = {"name": "spare", "sql": "SELECT 'a\u2028b' AS id",
                 "dimensions": [{"name": "id", "sql": "{CUBE}.id", "type": "string", "primary_key": True, "public": True}]}
        before = {"cubes": [*self.model["cubes"], spare]}
        after = {"cubes": [{**self.model["cubes"][0], "title": "changed"}, *self.model["cubes"][1:]]}
        result, old = self.out / "cube" / "result.json", self.folder / "spare.yml"

        def from_v066():
            result.unlink()
            text = old.read_text(encoding="utf-8")
            self.assertIn("\\u2028", text)
            old.write_text(text.replace("\\u2028", "\n"), encoding="utf-8", newline="\n")

        def interrupted():
            result.write_text("{}", encoding="utf-8")
            old.write_bytes(old.read_bytes()[:40])

        for name, change in (("nothing happened", lambda: None), ("v0.66", from_v066), ("no result", result.unlink),
                             ("no model.json", lambda: (self.out / "cube" / "model.json").unlink()),
                             ("other line ends", lambda: old.write_bytes(old.read_bytes().replace(b"\n", b"\r\n"))),
                             ("interrupted", interrupted), ("a file is missing", old.unlink)):
            with self.subTest(name):
                shutil.rmtree(self.out, ignore_errors=True)
                self.assert_written(before)
                change()
                self.assert_written(after)

    def test_a_run_that_was_interrupted_does_not_stop_the_next_one(self):
        """model.json is written first: the new files are known then, although the last result does not name them."""
        after, written = {"cubes": [{**self.model["cubes"][0], "title": "changed"}, *self.model["cubes"][1:]]}, []
        write = Path.write_text

        def write_one_model_file(path, *args, **kwargs):
            if written:
                raise OSError(28, "No space left on device")
            write(path, *args, **kwargs)
            written.extend([path.name] if path.suffix == ".yml" else [])

        self.assert_written()
        with mock.patch.object(Path, "write_text", write_one_model_file), self.assertRaises(OSError):
            cube_gen.write_model(after, self.folder)
        self.assertEqual([p.name for p in self.folder.iterdir()], [f"{self.first}.yml"])
        self.assertEqual(cube_gen.other_files(self.folder, stage_cube.recorded_files(self.out)), [])
        mine = self.put("mine.yml")
        self.assert_stopped("mine.yml", model=after)
        mine.unlink()
        self.assert_written(after)

    def test_other_files_beside_the_model_stay(self):
        """As before: only .yml and .yaml files are a model of their own for Cube beside the generated one."""
        self.put("README.md")
        (self.out / "cube" / "cube.js").write_text("module.exports = {}", encoding="utf-8")
        code, console, _result = self.cube()
        self.assertEqual(code, EXIT_PASS, console)
        self.assertLessEqual({"cube/model/README.md", "cube/cube.js"}, set(self.files()))

    def test_a_folder_of_the_tool_alone_is_written_without_a_question(self):
        """verify/mutants/<operator>__<target>, also of an earlier version, and the folders of cube-replay."""
        self.put("left_from_an_older_version.yml")
        cube_gen.write_model(self.model, self.folder)
        self.assertEqual({p.stem for p in self.folder.iterdir()}, {c["name"] for c in self.model["cubes"]})


if __name__ == "__main__":
    unittest.main()
