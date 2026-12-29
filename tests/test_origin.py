"""Unit tests of origin.py: what counts of an SQL text, how two records are compared, and what report says about it.
tests/test_origin_pg.py runs the same code against a database."""

import contextlib
import copy
import dataclasses
import hashlib
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, contracts, origin, report, report_audit, spanner_cg
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError, inputs_fingerprint
from semantic_crosscheck.result_contract import ResultContractError, validate_result

STAGES = origin.DATA_STAGES
ENV = "SXC_PG_DSN"
A, B, C = ("a" * 64, "b" * 64, "c" * 64)


def words(sql: str) -> list[str]:
    return [text for kind, text in origin.tokens(sql) if kind in ("word", "quoted")]


def record(stage: str, **source) -> dict:
    """The origin of one passing stage."""
    out = {"schema_version": 1, "database_sha256": A, "database_form": "control",
           "source": {"mode": "require", "status": "stable", "reason": "", "changed": [],
                      "relations": {"entities.part": {"rows": 3, "sha256": A}, "entities.stock": {"rows": 5, "sha256": B}}, **source}}
    if stage != "cube":
        out["generated"] = {"closure:h": {"rows": 7, "sha256": A}, "view:shape:s": {"sha256": B}}
    if stage != "reason":
        out["files"] = {"build/build.sql": A} if stage == "build" else {"cube/model.json": B, "cube/model/part.yml": C}
    return out


def results(**change) -> dict:
    """Four passing results, one second after the other; change replaces the origin of a stage."""
    return {stage: {"stage": stage, "status": "pass", "checks": [{"id": "x", "status": "pass"}],
                    "started_at": f"2026-12-01T00:00:0{2 * i}+0000", "finished_at": f"2026-12-01T00:00:0{2 * i + 1}+0000",
                    "origin": change.get(stage, record(stage))} for i, stage in enumerate(STAGES)}


def now(contact: str = "ok", **change) -> dict:
    """What report reads when nothing has changed."""
    state = {"mode": "require", "env": ENV, "contact": contact,
             "files": {"build/build.sql": A, "cube/model.json": B, "cube/model/part.yml": C}}
    if contact == "ok":
        seen = record("build")
        state.update(database_sha256=A, database_form="control", relations=seen["source"]["relations"], generated=seen["generated"],
                     reason="", names=[], generated_reason="", unreadable=0, unexplained=0)
    return {**state, **change}


def whys(stale: dict) -> dict:
    return {stage: (info["why"], info["names"]) for stage, info in stale.items()}


class SqlTexts(unittest.TestCase):
    def test_words_leave_out_comments_strings_parameters_and_casts(self):
        self.assertEqual(words("SELECT Qty, \"Qty\", \"a\"\"b\" -- stock\nFROM s /* unit /* nested */ price */ WHERE x = 'name' "
                               "AND y = :plant AND z = $1 AND w = $q$ note $q$ AND v = E'it\\'s col' AND u::numeric > 1e5"),
                         ["select", "qty", "Qty", 'a"b', "from", "s", "where", "x", "and", "y", "and", "z", "and", "w", "and", "v",
                          "and", "u"])
        self.assertEqual(words("SELECT ÄÖ, \u00e9t\u00e9 FROM \ud55c\uae00"), ["select", "ÄÖ", "\u00e9t\u00e9", "from", "\ud55c\uae00"])
        self.assertEqual(words("'unfinished /* text"), ["unfinished"])       # never raises: PostgreSQL refuses such a text itself
        self.assertEqual(words(""), [])

    def test_a_star_that_stands_for_columns(self):
        for sql in ("SELECT * FROM t", "select t.* from t", "SELECT ALL * FROM t", "SELECT DISTINCT * FROM t", "SELECT a, * FROM t",
                    "SELECT count(t.*) FROM t", "SELECT DISTINCT ON (a) * FROM t", "SELECT *, a * b FROM t", "SELECT a FROM t NATURAL JOIN u",
                    "TABLE t", "SELECT (t).* FROM t", "SELECT a FROM (SELECT * FROM t) x", "SELECT *", "SELECT * INTO x FROM t",
                    "SELECT * UNION SELECT a FROM t"):
            with self.subTest(sql):
                self.assertTrue(origin.names_no_column(origin.tokens(sql)))

    def test_a_star_that_does_not(self):
        for sql in ("SELECT count(*) FROM t", "SELECT count( * ) FILTER (WHERE a > 0) FROM t", "SELECT a * b, 2 * a, a * 2, (a) * (b) FROM t",
                    "SELECT a FROM t WHERE b ~* 'x' AND c !~* 'y'", "SELECT 'all * of it', a -- * \nFROM t /* * */",
                    "t.qty_open * 1.05 > t.qty_total", "SELECT a[1] * b FROM t", "SELECT :n * a, a * :n, $1 * a, a * -1 FROM t",
                    "SELECT \"from\" * \"select\" FROM t"):
            with self.subTest(sql):
                self.assertFalse(origin.names_no_column(origin.tokens(sql)))

    def test_columns_read_by_position_under_the_names_of_an_alias(self):
        for sql in ("SELECT s.reserve FROM erp.stock AS s(item, place, amount, reserve)", "SELECT d FROM a JOIN erp.v_stock s (a, b, c, d) ON s.a = a.x",
                    "SELECT d FROM a, ONLY stock AS \"where\"(a, b, c, d)", "SELECT d FROM ONLY (stock) s(a, b, c, d)",
                    "SELECT d FROM \"Erp\" . \"Stock\" * AS s(a, b, c, d)", "t.x IN (SELECT 1 FROM stock s(a, b) WHERE s.a = t.x AND s.b < 0)",
                    "SELECT d FROM (item i JOIN stock s ON (s.item_id = i.item_id)) AS j(a, b, c, d)",
                    "SELECT d FROM a, ((item i CROSS JOIN stock s)) j(a, b, c, d)", "SELECT d FROM (stock AS s(a, d) JOIN item i ON i.x = s.a)",
                    "SELECT d FROM ((SELECT item_id FROM item) i JOIN stock s USING (item_id)) x(a, b, c, d)",
                    "SELECT n FROM generate_series(1, 3) AS g(n) JOIN stock s(a, b) ON b = n", "SELECT count(*) AS rows FROM (a JOIN b ON true) j(x)",
                    "SELECT b FROM unnest(ARRAY[1]) WITH ORDINALITY AS u(v, i), stock s(a, b)",
                    "SELECT b FROM t JOIN u ON t.\"order\" IS DISTINCT FROM u.group AND (t.a = 1), stock s(a, b)",
                    "SELECT a FROM t UNION ALL (SELECT b FROM (VALUES (1, 2)) v(c, d), stock s(a, b))"):
            with self.subTest(sql):
                self.assertTrue(origin.names_no_column(origin.tokens(sql)))

    def test_a_name_written_with_escapes(self):
        for sql in ('SELECT U&"s\\0061fety" FROM stock', "SELECT s.u&\"s!0061fety\" UESCAPE '!' FROM stock s"):
            with self.subTest(sql):
                self.assertTrue(origin.names_no_column(origin.tokens(sql)))
        for sql in ("SELECT u & 3, U FROM t", "SELECT a FROM t WHERE b = U&'s\\0061fety'", 'SELECT u & "a" FROM t'):
            with self.subTest(sql):
                self.assertFalse(origin.names_no_column(origin.tokens(sql)))

    def test_a_list_in_parentheses_that_names_no_columns_of_a_table(self):
        for sql in ("SELECT s.qty FROM erp.stock AS s WHERE (s.qty > 0)", "SELECT qty FROM stock s JOIN item USING (item_id) WHERE (qty)",
                    "SELECT x FROM t JOIN (SELECT x FROM u) v ON (v.x = t.x) LEFT JOIN w ON (ok)", "SELECT x FROM t UNION (SELECT x FROM u)",
                    "WITH w(node, depth) AS (SELECT p, 1 FROM e) SELECT node FROM w", "SELECT a FROM (WITH w(a) AS (SELECT p FROM e), v(b) AS (SELECT c FROM e) SELECT a FROM w, v) x",
                    "WITH RECURSIVE w(node, depth) AS (SELECT p, 1 FROM e UNION ALL (SELECT e.c, w.depth + 1 FROM w JOIN e ON (e.p = w.node))) "
                    "SELECT node, max(depth) FROM w, e GROUP BY (node)",
                    "WITH w AS MATERIALIZED (SELECT a FROM t), v(b) AS NOT MATERIALIZED (SELECT a FROM t) SELECT a FROM w, v",
                    "SELECT CAST(a AS numeric(12,2)), a::numeric(12,2), CAST(a AS varchar(n)) FROM t",
                    "SELECT a FROM t WHERE b IN (c, d) AND (e) IS DISTINCT FROM f AND (g OR h)", "SELECT a FROM t WHERE (a IN (b, c)) OR (d)",
                    "SELECT n FROM generate_series(1, 3) AS g(n)", "SELECT v FROM t, unnest(t.vals) AS u(v)",
                    "SELECT v, i FROM t CROSS JOIN LATERAL unnest(vals) WITH ORDINALITY u(v, i)",
                    "SELECT extract(day FROM CASE WHEN (a) THEN b END) FROM t",
                    "SELECT a FROM (SELECT item_id, max(safety) FROM stock) x(a, d)", "SELECT a FROM (VALUES (1, 2), (3, 4)) AS v(a, b)",
                    "SELECT sum(a) OVER (w), rank() OVER (PARTITION BY (b, c) ORDER BY a) FROM t WINDOW w AS (PARTITION BY b)",
                    "SELECT a FROM t, u GROUP BY a, GROUPING SETS (b, c) ORDER BY a, lower(b) LIMIT (3)", "SELECT max(a) FROM t FOR UPDATE",
                    "SELECT extract(year FROM due), substring(a FROM 2 FOR (n)), trim(BOTH FROM (b)), count(DISTINCT lower(a)) FROM t",
                    "SELECT x FROM t TABLESAMPLE system (10) REPEATABLE (1)", "SELECT 1 FROM t) AND (a", "SELECT x FROM", "SELECT x FROM (", ")"):
            with self.subTest(sql):
                self.assertFalse(origin.names_no_column(origin.tokens(sql)))

    def test_values_of_a_row_in_a_plan(self):
        for shown, number in (("ROW(a)", 1), ("ROW(a, b)", 2), ("(ROW(t.a, coalesce(t.b, 0), t.c[1, 2]) = ROW(1))", 3), ("ROW(a, b", 2)):
            self.assertEqual(origin._arguments(shown, shown.index("ROW(") + 4), number)

    def test_columns_of_the_demo_configuration(self):
        cfg = config.load(pgfixture.DEMO_CONFIG)
        self.assertEqual(origin.configured_columns(cfg), {
            "part": {"part_id", "part_class"},
            "bom_line": {"parent_id", "child_id", "line_no", "qty_per"},
            "sales_order": {"order_id", "part_id", "status", "qty_open", "due_date"},
            "stock": {"part_id", "location_id", "qty"}})
        # columns that only a gold query's map, cube_query or values_of names
        gold = [dataclasses.replace(cfg.gold[2], map={"u": "part.unit"}, cube_query={"dimensions": ["part.name"], "order": {"part.procure": "asc"}})]
        gold[0].params["part_class"] = dataclasses.replace(cfg.gold[2].params["part_class"], values_of="has_component_ancestor.colour")
        self.assertEqual(origin.configured_columns(dataclasses.replace(cfg, gold=gold))["part"],
                         {"part_id", "part_class", "unit", "name", "procure", "colour"})


@unittest.skipUnless(importlib.util.find_spec("pg8000"), "pg8000 not installed")
class SentTexts(unittest.TestCase):
    """What PostgreSQL gets when it is asked for the plan of a text. The stand-in for the connection prepares as the driver does."""

    class Conn:
        def __init__(self):
            self.sent, self.open = [], 0

        def run(self, sql):
            if sql.startswith("EXPLAIN"):
                self.sent.append(sql.split(") ", 1)[1])
            return [["[]"]]

        def prepare(self, sql):
            from pg8000.native import PreparedStatement
            return PreparedStatement(self, sql)

        def prepare_statement(self, statement, oids=None):
            self.sent.append(statement)
            self.open += 1
            return b"one", [], []

        def close_prepared_statement(self, _name):
            self.open -= 1

    def predicate(self, sql: str):
        cfg = config.load(pgfixture.DEMO_CONFIG)
        cfg.shapes = [dataclasses.replace(next(s for s in cfg.shapes if s.sql_violation), sql_violation=sql)]
        return origin._texts(cfg, gold=False)[0]

    def gold(self, sql: str):
        return origin._Text("gold.g", sql, sql)

    def sent(self, text) -> list[str]:
        conn = self.Conn()
        text.explain(conn)
        self.assertEqual((text.complete, conn.open), (True, 0))
        return conn.sent

    def test_a_predicate_is_sent_as_it_stands(self):
        """It has no parameters: a colon with a number or a name behind it is the end of an array slice."""
        for predicate in ("t.codes[1:2] IS NULL", "t.codes[1:n] IS NULL AND t.codes[:2] <> '{}'", "t.note = 'a :b' /* don't: x */"):
            with self.subTest(predicate):
                self.assertEqual(self.sent(self.predicate(predicate)), [f'SELECT 1 FROM "sxc_demo"."sales_order" AS t WHERE (\n{predicate}\n)'] * 2)

    def test_the_parameters_of_gold_sql_are_still_converted(self):
        self.assertEqual(self.sent(self.gold("SELECT a FROM t WHERE b = :n AND c::text <> :m /* don't: x */ AND d <> :n")),
                         ["SELECT a FROM t WHERE b = $1 AND c::text <> $2" + " " * 16 + "AND d <> $1"] * 2)

    def test_a_column_behind_the_colon_of_a_slice_counts(self):
        for predicate, counts in (("t.codes[1:n] IS NULL", True), ("t.codes[:N] IS NULL", True), ("t.codes[a::int:n] IS NULL", True),
                                  ("t.codes[1:t.n] IS NULL", True), ("t.codes::n IS NULL", False), ("t.codes[1:2]::n IS NULL", False),
                                  ("t.code = ':n' /* [1:n] */", False)):
            with self.subTest(predicate):
                self.assertEqual("n" in self.predicate(predicate).words, counts)
        self.assertNotIn("n", self.gold("SELECT a FROM t WHERE b = :n").words)


class Differences(unittest.TestCase):
    def judge(self, saved: dict, state: dict) -> dict:
        return whys(origin.staleness(saved, state))

    def test_nothing_changed(self):
        for state in (now(), now("not_contacted")):
            self.assertEqual(origin.staleness(results(), state), {})
        self.assertEqual(origin.notes(results(), now(), {}), [])

    def test_source_data(self):
        relations = {**now()["relations"], "entities.stock": {"rows": 6, "sha256": C}}
        self.assertEqual(self.judge(results(), now(relations=relations)), {s: ("data_changed", ["entities.stock"]) for s in STAGES})
        self.assertEqual(self.judge(results(), now(relations={})), {s: ("data_changed", ["entities.part", "entities.stock"]) for s in STAGES})
        # the same digest with another number of rows cannot happen: the digest covers the number
        self.assertEqual(self.judge(results(), now(relations={**now()["relations"], "entities.new": {"rows": 1, "sha256": C}})),
                         {s: ("data_changed", ["entities.new"]) for s in STAGES})

    def test_relations_of_sql_texts_are_matched_by_digest_not_by_number(self):
        base = record("verify")["source"]["relations"]
        first, second = {"rows": 1, "sha256": "1" * 64, "names": ["gold.g1"]}, {"rows": 2, "sha256": "2" * 64, "names": ["gold.g1", "gold.g2"]}
        shape = {"rows": 4, "sha256": "4" * 64, "names": ["shapes.s"]}
        saved = results(verify=record("verify", relations={**base, "gold.1": first, "gold.2": second}))
        self.assertEqual(self.judge(saved, now(relations={**base, "gold.1": second, "gold.2": first})), {})
        # what only gold SQL reads counts for verify alone; what a sql_violation reads counts for every stage
        self.assertEqual(self.judge(saved, now(relations={**base, "gold.1": first})), {"verify": ("data_changed", ["gold.g1", "gold.g2"])})
        self.assertEqual(self.judge(saved, now(relations={**base, "gold.1": first, "gold.2": {**second, "sha256": "3" * 64}})),
                         {"verify": ("data_changed", ["gold.g1", "gold.g2"])})
        self.assertEqual(self.judge(results(), now(relations={**base, "shapes.1": shape})), {s: ("data_changed", ["shapes.s"]) for s in STAGES})

    def test_database(self):
        self.assertEqual(self.judge(results(), now(database_sha256=B)), {s: ("database_changed", [ENV]) for s in STAGES})
        self.assertEqual(self.judge(results(), now(database_form="catalog")), {s: ("database_changed", [ENV]) for s in STAGES})
        self.assertEqual(self.judge(results(), now("unreachable")), {s: ("database_unreachable", [ENV]) for s in STAGES})
        other = {**record("verify"), "database_sha256": B}
        self.assertEqual(self.judge(results(verify=other), now()), {"verify": ("database_changed", [ENV])})
        # without the database the stage that finished last stands for the current state
        self.assertEqual(self.judge(results(verify=other), now("not_contacted")),
                         {s: ("database_changed", ["verify"]) for s in ("build", "reason", "cube")})
        saved = results(cube={**record("cube"), "database_sha256": B})
        saved["cube"]["finished_at"] = "2026-12-01T00:00:09+0000"
        self.assertEqual(self.judge(saved, now("not_contacted")), {s: ("database_changed", ["cube"]) for s in ("build", "reason", "verify")})

    def test_generated_tables_and_views(self):
        for label, changed in (("closure:h", {"rows": 0, "sha256": C}), ("view:shape:s", {"sha256": C})):
            state = now(generated={**now()["generated"], label: changed})
            self.assertEqual(self.judge(results(), state), {s: ("generated_tables_changed", [label]) for s in ("build", "reason", "verify")})
        self.assertEqual(self.judge(results(), now(generated={})),
                         {s: ("generated_tables_changed", ["closure:h", "view:shape:s"]) for s in ("build", "reason", "verify")})
        # seen without the database too: verify found other tables than build left; cube does not record any
        changed = {**record("verify"), "generated": {**now()["generated"], "closure:h": {"rows": 0, "sha256": C}}}
        saved = results(verify=changed)
        self.assertEqual(self.judge(saved, now("not_contacted")), {s: ("generated_tables_changed", ["closure:h"]) for s in ("build", "reason")})
        saved["cube"]["finished_at"] = "2026-12-01T00:00:09+0000"
        self.assertEqual(self.judge(saved, now("not_contacted")), {s: ("generated_tables_changed", ["closure:h"]) for s in ("build", "reason")})

    def test_generated_files(self):
        files = now()["files"]
        for contact in ("ok", "not_contacted"):
            self.assertEqual(self.judge(results(), now(contact, files={**files, "cube/model/part.yml": A})),
                             {s: ("generated_files_changed", ["cube/model/part.yml"]) for s in ("cube", "verify")})
            self.assertEqual(self.judge(results(), now(contact, files={**files, "cube/model/new.js": A})),
                             {s: ("generated_files_changed", ["cube/model/new.js"]) for s in ("cube", "verify")})
            self.assertEqual(self.judge(results(), now(contact, files={k: v for k, v in files.items() if k != "cube/model.json"})),
                             {s: ("generated_files_changed", ["cube/model.json"]) for s in ("cube", "verify")})
            self.assertEqual(self.judge(results(), now(contact, files={**files, "build/build.sql": B, "build/notes.txt": A})),
                             {"build": ("generated_files_changed", ["build/build.sql"])})
        # verify was served another model than cube left
        served = {**record("verify"), "files": {"cube/model.json": A, "cube/model/part.yml": C}}
        self.assertEqual(self.judge(results(verify=served), now()), {"verify": ("generated_files_changed", ["cube/model.json"])})

    def test_the_review_file_does_not_count(self):
        """No stage reads build/fk_review.sql, and a person edits it before applying it. A result can still list it."""
        built = {"build/build.sql": A, "build/shapes.ttl": B}
        for listed in ({}, {origin.FOR_REVIEW: C}):
            saved = results(build={**record("build"), "files": {**built, **listed}})
            state = {**now()["files"], **built}
            for name, files in (("removed", state), ("edited", {**state, origin.FOR_REVIEW: A})):
                self.assertEqual(self.judge(saved, now(files=files)), {}, (name, listed))
            for name, files in (("build/build.sql", {**state, "build/build.sql": C}), ("build/shapes.ttl", {**state, "build/shapes.ttl": C}),
                                ("build/shapes.ttl", {k: v for k, v in state.items() if k != "build/shapes.ttl"})):
                self.assertEqual(self.judge(saved, now(files=files)), {"build": ("generated_files_changed", [name])}, listed)

    def test_a_reading_that_failed(self):
        for reason, names in (("statement_timeout", ["entities.stock"]), ("no_privilege", ["entities.part"]), ("connection_lost", [])):
            mine = record("verify", status="unavailable", reason=reason, names=names, relations={})
            stale = origin.staleness(results(verify=mine), now())
            self.assertEqual(whys(stale), {"verify": ("data_unverified", names)})
            self.assertEqual(stale["verify"]["reason"], reason)
            self.assertEqual(self.judge(results(), now(reason=reason, names=names, relations={})),
                             {s: ("data_unverified", names) for s in STAGES})
        self.assertEqual(self.judge(results(), now(generated_reason="sql_error", generated={}, reason="sql_error", relations={})),
                         {**{s: ("data_unverified", ["the generated tables"]) for s in ("build", "reason", "verify")},
                          "cube": ("data_unverified", [])})

    def test_rows_that_changed_while_a_stage_ran(self):
        mine = record("verify", status="changed", changed=["entities.stock"])
        stale = origin.staleness(results(verify=mine), now())
        self.assertEqual(whys(stale), {"verify": ("data_changed", ["entities.stock"])})
        self.assertEqual(origin.next_action(stale, "rerun it"), "entities.stock changed while the checks ran: use a quiet copy of the "
                         'database, or set source.data_fingerprint = "disclose" where the data never rests. Then rerun it')

    def test_disclose_and_off_leave_the_source_data_out_of_the_verdict(self):
        state = now(mode="disclose", relations={**now()["relations"], "entities.stock": {"rows": 6, "sha256": C}})
        self.assertEqual(origin.staleness(results(), state), {})
        self.assertEqual(origin.notes(results(), state, {}), ["source data changed after the checks: entities.stock (build, reason, cube, "
                                                              'verify; source.data_fingerprint = "disclose")'])
        mine = record("verify", status="changed", changed=["entities.part"])
        self.assertEqual(origin.notes(results(verify=mine), state, {}), [
            'source data changed after the checks: entities.stock (build, reason, cube; source.data_fingerprint = "disclose")',
            'source data changed while the checks ran: entities.part (verify; source.data_fingerprint = "disclose")'])
        off = now(mode="off", relations={})
        self.assertEqual(origin.staleness(results(), off), {})
        self.assertEqual(origin.notes(results(), off, {}),
                         ['source data is not compared (source.data_fingerprint = "off"), so a later change of it is not seen'])
        for mode in ("disclose", "off"):         # everything else counts as always
            for state, why in ((now(mode=mode, database_sha256=B), "database_changed"), (now("unreachable", mode=mode), "database_unreachable"),
                               (now(mode=mode, generated={}), "generated_tables_changed"), (now(mode=mode, files={}), "generated_files_changed")):
                self.assertIn(why, {info["why"] for info in origin.staleness(results(), state).values()})

    def test_a_stage_without_a_record(self):
        saved = results()
        del saved["cube"]["origin"]
        stale = origin.staleness(saved, now())
        self.assertEqual((whys(stale), stale["cube"]["reason"]), ({"cube": ("data_unverified", [])}, "not_recorded"))
        self.assertEqual(origin.cause("not_recorded", []), "the result does not record it")
        saved["cube"]["checks"] = [{"id": "x", "status": "fail"}]            # it fails anyway: nothing to add
        self.assertEqual(origin.staleness(saved, now()), {})
        for stage in STAGES:
            saved[stage].pop("origin", None)
        with mock.patch.object(origin, "_observe", side_effect=AssertionError("the database was contacted")), \
                mock.patch.dict(os.environ, {ENV: "postgresql://nobody@127.0.0.1:9/nowhere"}):
            state = origin.current(SimpleNamespace(source=config.Source(schemas=["s"])), Path("nowhere"), saved)
        self.assertEqual((state["contact"], origin.staleness(saved, state)), ("not_recorded", {}))
        self.assertEqual(origin.notes(saved, state, {}), [origin.NOT_RECORDED])
        self.assertEqual(origin.notes(saved, state, dict.fromkeys(STAGES)), [])    # older results are stale anyway
        self.assertEqual(origin.notes({}, state, {}), [])

    def test_a_damaged_record_never_passes_and_never_raises(self):
        weird = (None, 0, 1, "x", [], ["x"], {}, {"x": 1}, True)
        for key in ("database_sha256", "source", "generated", "files"):
            for value in weird:
                with self.subTest(key=key, value=value):
                    mine = {**record("verify"), key: value}
                    stale = origin.staleness(results(verify=mine), now())
                    self.assertIn("verify", stale)
                    self.assertIn(stale["verify"]["why"], report.STALE_WHY)
                    report.stale_text("verify", stale["verify"])
                    origin.next_action(stale, "rerun it")
                    origin.staleness(results(verify=mine), now("not_contacted"))
                    origin.notes(results(verify=mine), now("not_contacted"), {})
        for key in ("status", "reason", "relations", "changed", "names"):
            for value in weird:
                with self.subTest(source=key, value=value):
                    mine = record("verify", **{key: value})
                    stale = origin.staleness(results(verify=mine), now())
                    if key in ("status", "relations") or (key == "reason" and value):
                        self.assertIn("verify", stale)
                    for info in stale.values():
                        report.stale_text("verify", info)
        for value in weird:
            origin.staleness({**results(), "verify": {**results()["verify"], "finished_at": value, "checks": value}}, now("not_contacted"))
            origin.markdown(value)
            origin.assumptions(value)


class NextStepAndSummary(unittest.TestCase):
    def test_what_has_to_be_done_before_running_again(self):
        def step(why, reason="", after="source data", names=("entities.stock",)):
            return origin.next_action({"build": {"after": after, "why": why, "names": list(names), "reason": reason}}, "rerun it")
        self.assertEqual(step("data_changed"), "rerun it")
        self.assertEqual(step("database_changed"), "rerun it")
        self.assertEqual(step("data_unverified", "connection_lost"), "rerun it")
        self.assertEqual(origin.next_action({}, "rerun it"), "rerun it")
        self.assertEqual(origin.next_action({"build": {"after": "demo", "why": "newer"}}, "rerun it"), "rerun it")
        self.assertEqual(step("data_unverified", "statement_timeout"),
                         "reading entities.stock took longer than source.statement_timeout_ms: raise source.statement_timeout_ms, or set "
                         'source.data_fingerprint = "disclose". Then run every stage from build on again and rerun report')
        self.assertEqual(step("data_unverified", "no_privilege", "generated tables", ("the generated tables",)),
                         "the check role may not read the generated tables: grant the check role SELECT on it. Then run every stage from "
                         "build on again and rerun report")
        self.assertIn("start the server or correct the variable", step("database_unreachable", names=(ENV,)))
        other = {"after": "database", "why": "database_changed", "names": [ENV]}
        self.assertEqual(origin.next_action({s: other for s in STAGES}, "rerun it"),
                         f"{ENV} names another database than the one that was checked: correct the variable and rerun report. If you mean "
                         "this database, rerun it")
        for stale in ({"build": other, "verify": {"after": "build", "why": "stale_dependency"}}, {"verify": other},
                      {s: {**other, "names": ["cube"]} for s in ("build", "reason", "verify")}):      # two databases were checked
            self.assertEqual(origin.next_action(stale, "rerun it"), "rerun it")

    def test_a_model_file_that_cube_does_not_replace_is_moved_out_first(self):
        files, mine = now()["files"], "cube/model/part.yml"

        def step(changed: dict, **saved) -> str:
            state = now(files={name: digest for name, digest in {**files, **changed}.items() if digest})
            return origin.next_action(origin.staleness(results(**saved), state), "rerun it")
        for name, changed, moved in (
                ("edited", {mine: A}, mine), ("one more", {"cube/model/x.yml": A}, "cube/model/x.yml"),
                ("in a subfolder", {"cube/model/more/x.YAML": A}, "cube/model/more/x.YAML"),
                ("with another name", {origin.OTHER_YAML: A}, origin.OTHER_YAML),
                ("beside files that cube replaces", {mine: "", "cube/model.json": C, "cube/model/x.js": A, "cube/model/x.yml": A}, "cube/model/x.yml"),
                ("two", {mine: A, "cube/model/a.yaml": A}, f"cube/model/a.yaml, {mine}")):
            with self.subTest(name):
                self.assertEqual(step(changed), f"move {moved} out of cube/model/, because cube stops at a .yml or .yaml file there that it did "
                                                "not write or that was changed since. Then rerun it")
        # cube writes these again, or does not look at them
        for name, changed in (("removed", {mine: ""}), ("model.json", {"cube/model.json": C}), ("no YAML", {"cube/model/x.js": A}),
                              ("no YAML, with another name", {origin.OTHER_FILES: A}), ("of build", {"build/build.sql": C})):
            with self.subTest(name):
                self.assertEqual(step(changed), "rerun it")
        # verify was served another file than cube left and than there is now
        self.assertEqual(step({}, verify={**record("verify"), "files": {"cube/model.json": B, mine: A}}), "rerun it")

    def test_it_is_moved_out_first_also_when_crosscheck_toml_changed(self):
        """report then names the configuration as what changed, but cube stops at the file all the same."""
        inputs = dict.fromkeys(("config_sha256", "gold_sha256", "engine_sha256", "revision_query_sha256"), A)
        files, mine = now()["files"], "cube/model/part.yml"
        for name, changed, moved in (("edited", {mine: A}, True), ("removed", {mine: ""}, False), ("nothing", {}, False)):
            judged = origin.staleness(results(), now(files={f: digest for f, digest in {**files, **changed}.items() if digest}))
            for stale in (report.staleness(results(), inputs, origin_stale=judged),
                          report_audit._staleness(results(), inputs, None, None, {}, list(STAGES), judged)):
                with self.subTest(name):
                    self.assertEqual({stage: info["why"] for stage, info in stale.items()}, dict.fromkeys(stale, "inputs_changed"))
                    self.assertIn("cube", stale)
                    self.assertEqual(origin.next_action(stale, "rerun it").startswith(f"move {mine} out of cube/model/"), moved)

    def test_long_lists_are_cut(self):
        self.assertEqual(origin.listed(["a", "b"]), "a, b")
        self.assertEqual(origin.listed([f"n{i}" for i in range(8)]), "n0, n1, n2, n3, n4 and 3 more")

    def test_summary_assumptions_and_markdown(self):
        self.assertEqual(origin.summary(results(), now()), {"schema_version": 1, "mode": "require", "database": "ok", "files": 3, "relations": 2,
                                                            "generated": 2, "disclosed": []})
        alone = origin.summary(results(), now("not_contacted"))
        self.assertEqual(alone, {"schema_version": 1, "mode": "require", "database": "not_contacted", "files": 3, "disclosed": []})
        self.assertEqual(origin.assumptions(alone), {"database_not_contacted"})
        self.assertEqual(origin.assumptions(origin.summary(results(), now())), set())
        self.assertEqual(origin.assumptions(origin.summary(results(), now(mode="off"))), {"source_data_not_compared"})
        self.assertEqual(origin.assumptions(origin.summary(results(), now(mode="disclose"))), set())
        self.assertEqual(origin.assumptions(origin.summary(results(), now(mode="disclose", relations={}))), {"source_data_not_compared"})
        self.assertEqual(origin.assumptions(None), set())
        self.assertEqual(origin.markdown(alone), "Compared now: 3 generated files. The database was not read.")

    def test_report_and_audit_use_the_same_words(self):
        self.assertEqual(report.STALE_WHY, report_audit.STALE_WHY)
        self.assertEqual(sorted(report.ASSUMPTION_CODES), sorted(report_audit.ASSUMPTION_CODES))
        self.assertLessEqual({"database_not_contacted", "source_data_not_compared"}, set(report.ASSUMPTION_CODES))
        self.assertLessEqual(set(origin.FROM_DATABASE), set(report.STALE_WHY))


class AroundAStage(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="sxc_origin_unit_"))
        self.addCleanup(shutil.rmtree, self.out, True)
        self.cfg = config.load(pgfixture.DEMO_CONFIG)

    def test_files(self):
        for name, text in (("build/build.sql", "a"), ("build/result.json", "b"), ("build/source.json", "c"), ("build/.hidden", "d"),
                           (origin.FOR_REVIEW, "k"),
                           ("build/sub/x.sql", "e"), ("cube/model.json", "f"), ("cube/result.json", "g"), ("cube/server.log", "h"),
                           ("cube/model/part.yml", "i"), ("cube/model/deep/x.js", "j")):
            path = self.out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.assertEqual(origin.build_files(self.out), {"build/build.sql": hashlib.sha256(b"a").hexdigest()})
        files = origin.model_files(self.out)
        self.assertEqual(sorted(files), ["cube/model.json", "cube/model/deep/x.js", "cube/model/part.yml"])
        self.assertEqual(files["cube/model/part.yml"], hashlib.sha256(b"i").hexdigest())
        # a name that nobody chose for a result file is not written into one, and still counts
        for name, label in (("a person's file.yml", origin.OTHER_YAML), ("a person's file.YAML", origin.OTHER_YAML),
                            ("a person's file.js", origin.OTHER_FILES)):
            odd = self.out / "cube" / "model" / name
            odd.write_text("x", encoding="utf-8")
            before = origin.model_files(self.out)
            self.assertEqual(sorted(set(before) - set(files)), [label])
            odd.write_text("y", encoding="utf-8")
            self.assertNotEqual(origin.model_files(self.out)[label], before[label])
            odd.unlink()
        self.assertEqual((origin.build_files(self.out / "gone"), origin.model_files(self.out / "gone")), ({}, {}))

    def test_other_stages_and_diagnostics_get_no_record(self):
        with mock.patch.object(origin, "_observe", side_effect=AssertionError("the database was contacted")):
            for stage in ("doctor", "demo", "report", "data-rules", "expect"):
                self.assertEqual(origin.begin(self.cfg, stage, self.out), {})
                res = Result(stage)
                origin.finish(self.cfg, res, {}, self.out)
                self.assertNotIn("origin", res.to_dict())
            self.assertEqual(origin.begin(None, "build", self.out), {})

    def test_a_stage_without_the_variable(self):
        with mock.patch.dict(os.environ), mock.patch.object(origin, "connect", side_effect=AssertionError("connected")):
            os.environ.pop(ENV, None)
            for stage in STAGES:
                res = Result(stage)
                res.add("x", "pass")
                res = origin.finish(self.cfg, res, origin.begin(self.cfg, stage, self.out), self.out)
                self.assertEqual((res.status, res.origin["database_sha256"], res.origin["generated_reason"]), ("pass", "", "not_set"))
                self.assertEqual((res.origin["source"]["status"], res.origin["source"]["reason"]), ("unavailable", "not_set"))
                self.assertEqual(res.not_proven, [f"source data was not compared: {ENV} was not set. A later change of it is not seen"])
                self.assertEqual("generated" in res.origin, stage != "cube")
                validate_result(res.to_dict())

    def test_messages_of_the_driver_are_never_kept(self):
        class Driver(Exception):
            pass
        for error, reason in ((Driver({"C": "57014", "M": "secret row"}), "statement_timeout"), (Driver({"C": "42501"}), "no_privilege"),
                              (Driver({"C": "XX000", "M": "secret row"}), "sql_error"), (OSError("secret host"), "connection_lost"),
                              (TimeoutError("secret"), "statement_timeout"), (StageError("cannot connect to secret", 3), "database_unreachable")):
            with mock.patch.dict(os.environ, {ENV: "postgresql://secret"}), mock.patch.object(origin, "connect", side_effect=error):
                res = origin.finish(self.cfg, Result("verify"), origin.begin(self.cfg, "verify", self.out), self.out)
            self.assertEqual((res.origin["source"]["reason"], "secret" in json.dumps(res.to_dict())), (reason, False))

    def test_a_service_without_the_control_function(self):
        class Refused(Exception):
            pass

        class Conn:
            def __init__(self, error):
                self.error, self.sent = error, []

            def run(self, sql, **_params):
                self.sent.append(sql)
                if "datname" in sql:
                    return [[5, "db", True]]
                if "pg_control_system" in sql:
                    if self.error:
                        raise self.error
                    return [["7001"]]
        self.assertEqual(origin._identity(Conn(None), self.cfg), (["7001", 5, "sxc_out"], "control"))
        conn = Conn(Refused({"C": "0A000", "M": "not supported"}))
        self.assertEqual(origin._identity(conn, self.cfg), (["catalog", "db", 5, "sxc_out"], "catalog"))
        self.assertEqual(conn.sent[-1], "ROLLBACK TO SAVEPOINT sxc_origin")
        for error in (OSError("gone"), Refused({"C": "57014", "M": "canceling statement due to statement timeout"})):
            with self.assertRaises(type(error)):        # neither says that the service lacks the function
                origin._identity(Conn(error), self.cfg)

    def test_the_result_file_keeps_its_keys_without_a_record(self):
        res = Result("build")
        plain = list(res.to_dict())
        self.assertNotIn("origin", plain)
        res.origin = {"schema_version": 1}
        self.assertEqual(list(res.to_dict()), [*plain, "origin"])
        doc = {**copy.deepcopy(res.to_dict()), "checks": [{"id": "x", "status": "pass", "detail": {}, "config_ref": ""}], "status": "pass"}
        validate_result(doc)
        for bad in ([], "x", 1, None):
            with self.assertRaises(ResultContractError):
                validate_result({**doc, "origin": bad})


class ResultsOfAnEarlierVersion(unittest.TestCase):
    def test_they_are_stale_as_before_and_no_database_is_contacted(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / ".sxc"
            for stage in STAGES:
                res = Result(stage)
                res.add("x", "pass")
                res.inputs = {**inputs_fingerprint(config.load(pgfixture.DEMO_CONFIG)), "engine_sha256": A}     # v0.66: no `origin`
                res.write(out)
            argv = ["--config", str(pgfixture.DEMO_CONFIG), "--out", str(out)]
            console = io.StringIO()
            with (mock.patch.dict(os.environ, {ENV: "postgresql://nobody@127.0.0.1:1/none"}), mock.patch.object(origin, "connect") as connect,
                  contextlib.redirect_stdout(console), contextlib.redirect_stderr(console)):
                self.assertEqual((sxc.main(["report", *argv]), sxc.main(["report-audit", *argv])), (1, 0), console.getvalue())
            connect.assert_not_called()
            found = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual({(s["stage"], s["after"], s["why"]) for s in found["stale"]},
                         {(stage, "verification engine", "inputs_changed") for stage in STAGES})
        self.assertEqual((found["status"], "origin" in found, origin.NOT_RECORDED in console.getvalue()), ("not_run", False, False))
        self.assertIn("rerun the stale stages (build, reason, cube, verify)", found["next_safe_action"])


class Setting(unittest.TestCase):
    def load(self, line: str):
        text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8").replace("statement_timeout_ms = 120000", f"statement_timeout_ms = 120000\n{line}")
        return config.loads(text.encode("utf-8"), pgfixture.DEMO_CONFIG)

    def test_values(self):
        self.assertEqual(self.load("").source.data_fingerprint, "require")
        for value in config.DATA_FINGERPRINT:
            self.assertEqual(self.load(f'data_fingerprint = "{value}"').source.data_fingerprint, value)
        for bad in ('"Require"', '"on"', '""', "true", "1", '["off"]', "{ a = 1 }"):
            with self.subTest(bad), self.assertRaises(StageError) as refused:
                self.load(f"data_fingerprint = {bad}")
            self.assertEqual((str(refused.exception), refused.exception.exit_code),
                             ('crosscheck.toml [source.data_fingerprint]: use "require", "disclose" or "off"', EXIT_CONFIG))

    def test_a_lock_written_before_the_setting_existed_stays_valid(self):
        def policy(cfg):
            out = {}
            contracts._collect_source_and_verify_policies(cfg, out)
            return out["policy:source"]
        usual = self.load("")
        self.assertEqual(policy(usual), hashlib.sha256(json.dumps({
            "schemas": ["sxc_demo"], "output_schema": "sxc_out", "runtime_evidence": False, "data_revision_sql_sha256": ""},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest())
        self.assertEqual(policy(self.load('data_fingerprint = "require"')), policy(usual))
        self.assertEqual(len({policy(usual), policy(self.load('data_fingerprint = "disclose"')), policy(self.load('data_fingerprint = "off"'))}), 3)

    def test_impact_names_the_setting(self):
        changed = spanner_cg.impact_report(self.load(""), self.load('data_fingerprint = "off"'))
        self.assertEqual([entry["path"] for entry in changed["changed_entries"]], ["source.data_fingerprint"])


if __name__ == "__main__":
    unittest.main()
