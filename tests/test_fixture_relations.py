"""counterexample runs on its generated tables only: a query that names a schema or another table is refused before it
runs, in every mode, and a query over the generated tables runs as before."""

import contextlib
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pgfixture  # adds the plugin scripts to sys.path
import sxc
from semantic_crosscheck import counterexample as ce
from semantic_crosscheck import db
from semantic_crosscheck import fixture_relations as fr

GOLD = pgfixture.ROOT / "demo/gold"
EXAMPLES = pgfixture.ROOT / "examples/counterexamples"

# (query, the relations that PostgreSQL looks for outside of the query's own WITH items)
READ = (
    # the generated tables, as people write them
    ("SELECT 1 AS n", ""),
    ("SELECT * FROM part", "part"),
    ("select PART.name from PART", "part"),
    ('SELECT * FROM "part"', "part"),
    ("SELECT p.part_id, b.child_id FROM part AS p LEFT JOIN bom_line b ON b.parent_id = p.part_id, stock", "part bom_line stock"),
    ("SELECT part_id FROM part UNION ALL SELECT part_id FROM stock ORDER BY 1 LIMIT 3;", "part stock"),
    ("TABLE part ORDER BY part_id, name", "part"),
    # a schema, however it is written
    ("SELECT * FROM sxc_demo.bom_line", "sxc_demo.bom_line"),
    ('SELECT * FROM "sxc_demo"."bom_line"', "sxc_demo.bom_line"),
    ("SELECT * FROM sxc_demo /* x */ . -- y\n bom_line", "sxc_demo.bom_line"),
    ("TABLE sxc_demo.part", "sxc_demo.part"),
    ("SELECT 1 UNION ALL TABLE sxc_demo.part", "sxc_demo.part"),
    ("SELECT * FROM db.sxc_demo.part", "db.sxc_demo.part"),
    ("SELECT * FROM ONLY sxc_demo.part, ONLY (sxc_demo.stock), sxc_demo.bom_line *", "sxc_demo.part sxc_demo.stock sxc_demo.bom_line"),
    # every place that can hold a table
    ("SELECT * FROM part, x.a", "part x.a"),
    ("SELECT * FROM part JOIN stock USING (part_id), x.a", "part stock x.a"),
    ("SELECT * FROM part CROSS JOIN x.a NATURAL LEFT JOIN x.b", "part x.a x.b"),
    ("SELECT * FROM (part JOIN x.a ON true) JOIN ((x.b JOIN x.c ON true) JOIN stock ON true) ON true", "part x.a x.b x.c stock"),
    ("SELECT * FROM part WHERE EXISTS (SELECT FROM x.a) AND part_id IN (SELECT k FROM x.b) AND unit = ANY (TABLE x.c)",
     "part x.a x.b x.c"),
    ("SELECT (SELECT max(k) FROM x.a), ARRAY(SELECT k FROM x.b), ((SELECT 1)), f((SELECT k FROM x.c)) FROM part",
     "x.a x.b x.c part"),
    ("SELECT * FROM ((SELECT 1) UNION SELECT k FROM x.a) q", "x.a"),
    ("SELECT * FROM ((SELECT 1) AS q JOIN x.a ON true)", "x.a"),
    ("SELECT * FROM part WHERE part_id IN ((SELECT '1') EXCEPT SELECT k FROM x.a)", "part x.a"),
    ("VALUES (1), ((SELECT max(k) FROM x.a))", "x.a"),
    ("SELECT * FROM part, LATERAL (SELECT * FROM x.a WHERE a.k = part.part_id) q", "part x.a"),
    ("SELECT * FROM f(1, (SELECT k FROM x.a)) WITH ORDINALITY AS t(a, b), x.b", "x.a x.b"),
    ("SELECT * FROM LATERAL ROWS FROM (f(1), g(2) AS (a int, b text)) AS t, x.a", "x.a"),
    ("SELECT * FROM part TABLESAMPLE system (10) REPEATABLE (1), x.a", "part x.a"),
    ("SELECT json_array(SELECT k FROM x.a) FROM part", "x.a part"),
    ("SELECT * FROM json_table('[1]', '$[*]' COLUMNS (a int PATH '$')) j, x.a", "x.a"),
    # a comma in ON, in brackets and after the list
    ("SELECT * FROM part p JOIN stock s ON p.unit = (ARRAY['a', 'b'])[1] AND ARRAY[1, 2] = ARRAY[3, 4], x.a", "part stock x.a"),
    ("SELECT * FROM part p JOIN stock s ON collation for (p.unit) = 'C', x.a", "part stock x.a"),
    ("SELECT * FROM part p JOIN stock s ON percentile_disc(0.5) WITHIN GROUP (ORDER BY 1) = 1, x.a", "part stock x.a"),
    ("SELECT part_id, unit FROM part GROUP BY part_id, unit ORDER BY part_id, unit", "part"),
    # FROM that names no table
    ("SELECT extract(year FROM due_date), substring(status FROM 1 FOR 2), trim(both ' ' FROM status), "
     "overlay(status PLACING 'x' FROM 1) FROM sales_order", "sales_order"),
    ("SELECT part_id IS DISTINCT FROM unit, part_id IS NOT DISTINCT FROM name FROM part", "part"),
    ("SELECT CASE WHEN unit IS DISTINCT FROM name THEN 1 END FROM part WHERE unit IS NOT DISTINCT FROM name", "part"),
    # key words that are names, because `.` or AS stands before them or because PostgreSQL lets them be a label
    ("SELECT 1 AS from FROM x.a", "x.a"),
    ("SELECT 1 AS as FROM x.a", "x.a"),
    ("SELECT t.from, t.join FROM x.a t", "x.a"),
    ("SELECT a.is distinct FROM x.a", "x.a"),
    ("SELECT 1 table, 2 join FROM x.a", "x.a"),
    ("SELECT values, substring(values FROM 1) FROM part", "part"),
    # comments and texts
    ("SELECT 'a FROM x.a', $$ FROM x.b $$, $t$ FROM x.c $t$, E'\\' FROM x.d', \"x.e\" FROM part -- FROM x.f", "part"),
    ("SELECT 1 /* FROM /* nested */ x.a */ FROM part", "part"),
    ("SELECT 1 -- a comment ends at a lone CR\r FROM x.a", "x.a"),
    # WITH: an item is known to the items after it, with RECURSIVE to all of them, and to the query behind them
    ("WITH q AS (SELECT * FROM part) SELECT * FROM q", "part"),
    ("WITH q(a) AS MATERIALIZED (SELECT 1), r AS NOT MATERIALIZED (TABLE q) SELECT * FROM r, q", ""),
    ("WITH q AS (SELECT * FROM q) SELECT * FROM q", "q"),
    ("WITH a AS (SELECT * FROM b), b AS (SELECT 1) SELECT * FROM a, b", "b"),
    ("WITH RECURSIVE a AS (SELECT * FROM b), b AS (SELECT 1) SELECT * FROM a, b", ""),
    ("WITH recursive AS (SELECT 1) SELECT * FROM recursive", ""),
    ("SELECT * FROM (WITH q AS (SELECT 1) SELECT * FROM q) x, q", "q"),
    ("(WITH q AS (SELECT 1) SELECT * FROM q) UNION SELECT * FROM q", "q"),
    ("WITH q AS (SELECT 1) SELECT * FROM q UNION SELECT * FROM q", ""),
    ("WITH q AS (SELECT 1) SELECT * FROM x.q", "x.q"),
    ("WITH part AS (SELECT * FROM stock) SELECT * FROM part", "stock"),
    ('WITH "Q" AS (SELECT 1) SELECT * FROM "Q", q', "q"),
    ("WITH RECURSIVE w(n, m) AS (VALUES (1, 2) UNION ALL SELECT n + 1, m FROM w WHERE n < 3) SEARCH DEPTH FIRST BY n, m SET o "
     "CYCLE n, m SET c TO true DEFAULT false USING p, u AS (TABLE w) SELECT * FROM u, x.a", "x.a"),
    # other tables without a schema
    ("SELECT datname FROM pg_database", "pg_database"),
    ('SELECT * FROM "Part"', "Part"),
    ("SELECT * FROM sxc_candidate", "sxc_candidate"),
)
# No SELECT, more than one, or a text whose tables cannot be told: refused, never run.
UNREADABLE = (
    "UPDATE stock SET qty = 1 RETURNING qty",
    "WITH d AS (DELETE FROM stock RETURNING qty) SELECT * FROM d",
    "EXPLAIN SELECT 1",
    "SELECT 1; SELECT * FROM x.a",
    "SELECT 1) , q AS (SELECT * FROM x.a",
    "SELECT (1 FROM part",
    "SELECT 'open FROM part",
    'SELECT * FROM U&"sxc_\\0064emo"',
    "SELECT * FROM part\u00a0p",
    "SELECT * FROM {{ part }}",
    "SELECT * FROM :table",
    "SELECT f(1 FROM x.a) FROM part",
    "SELECT * FROM part JOIN",
    ";",
)


class ReaderTest(unittest.TestCase):
    def test_every_place_that_can_hold_a_table_is_found(self):
        for sql, expected in READ:
            with self.subTest(sql=sql):
                found = fr.relations(sql)
                self.assertIsNotNone(found)
                self.assertEqual(sorted(".".join(name) for name in found), sorted(expected.split()))

    def test_a_text_that_does_not_fit_is_not_waved_through(self):
        for sql in UNREADABLE:
            with self.subTest(sql=sql):
                self.assertIsNone(fr.relations(sql))
        self.assertIsNone(fr.relations("SELECT " + "(" * 100000 + "1" + ")" * 100000))

    @unittest.skipUnless(importlib.util.find_spec("pglast"), "pglast (requirements/sql-structure.txt) is not installed")
    def test_the_expected_relations_are_those_of_the_postgresql_parser(self):
        for sql, expected in READ:
            with self.subTest(sql=sql):
                self.assertEqual(sorted(self.in_the_tree(sql)), sorted(expected.split()))

    def in_the_tree(self, sql):
        """The relations in PostgreSQL's own syntax tree that no WITH item covers."""
        from pglast import ast, parse_sql
        found = []

        def walk(node, known):
            if isinstance(node, tuple):
                for item in node:
                    walk(item, known)
            elif isinstance(node, ast.RangeVar):
                if node.schemaname or node.relname not in known:
                    found.append(".".join(filter(None, (node.catalogname, node.schemaname, node.relname))))
            elif isinstance(node, ast.Node):
                clause = getattr(node, "withClause", None)
                if clause is not None:
                    names = {item.ctename for item in clause.ctes}
                    inner = known | names if clause.recursive else known
                    for item in clause.ctes:
                        walk(item.ctequery, inner)
                        inner = inner | {item.ctename}
                    known = known | names
                for name in node:
                    if name != "withClause":
                        walk(getattr(node, name), known)
        walk(parse_sql(sql)[0].stmt, frozenset())
        return found


class StageTest(unittest.TestCase):
    """Through sxc.main: the refusal comes before a connection, with the option, the file and the names."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="sxc_fixture_relations_")
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.opened = []

    def file(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def stage(self, *argv):
        """(exit code, console text) with a database that cannot be reached: a query that is not refused gets that far."""
        def connect(env):
            self.opened.append(env)
            raise db.StageError("no database in this test", 3)
        out, err = io.StringIO(), io.StringIO()
        with patch.object(db, "connect", connect), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sxc.main(["counterexample", "--out", str(self.dir / "out"), *argv])
        return code, out.getvalue() + err.getvalue()

    def modes(self, good, bad):
        """Every mode and SQL option once with `bad`: (option, its file name, the arguments)."""
        good, bad = self.file("good.sql", good), self.file("bad.sql", bad)
        for reference, candidate, option in ((bad, good, "--reference-sql"), (good, bad, "--candidate-sql")):
            pair = ("--reference-sql", reference, "--candidate-sql", candidate)
            yield option, pair
            yield option, (*pair, "--shrink-strategy", "structured")
            yield option, (*pair, "--mutation-operator", "measure_agg_to_max")
        yield "--gold-sql", ("--reference-sql", good, "--candidate-sql", good, "--gold-sql", bad, "--mutation-operator", "measure_agg_to_max")
        yield "--metamorphic-sql", ("--metamorphic-sql", bad)
        yield "--metamorphic-sql", ("--metamorphic-sql", bad, "--scenario", "bom_exhaustive")

    def test_a_schema_is_refused_in_every_mode_and_named_with_its_file(self):
        for option, argv in self.modes("SELECT part_id FROM part", "SELECT part_id FROM sxc_demo.part"):
            with self.subTest(argv=[a for a in argv if a.startswith("--")]):
                code, text = self.stage(*argv)
                self.assertEqual((code, self.opened), (2, []), text)
                self.assertIn(f"{option} (bad.sql): the query reads sxc_demo.part, ", text)
                self.assertIn("remove the schema from the table names in bad.sql for this search", text)
                self.assertNotIn(str(self.dir), text.partition("\n")[2])   # the first line shows where the result stands
                self.assertNotIn(self.dir.name, (self.dir / "out/counterexample/result.json").read_text(encoding="utf-8"))
                self.assertFalse((self.dir / "out/counterexample/fixture.json").exists())

    def test_the_same_query_without_the_schema_goes_on_to_the_database(self):
        for _, argv in self.modes("SELECT part_id FROM part", "SELECT part_id FROM part WHERE unit = 'sxc_demo.part'"):
            with self.subTest(argv=[a for a in argv if a.startswith("--")]):
                self.opened.clear()
                code, text = self.stage(*argv)
                self.assertEqual((code, self.opened), (3, ["SXC_PG_DSN"]), text)

    def test_other_tables_and_unreadable_texts_are_refused_with_the_next_step(self):
        good = self.file("good.sql", "SELECT part_id FROM part")
        for sql, said, step in (
                ("SELECT datname FROM pg_database", "the query reads pg_database, ", "use only these tables in bad.sql, without a schema"),
                ("SELECT * FROM part, sxc_demo.stock, customer", "the query reads sxc_demo.stock, customer, ", "use only these tables in bad.sql"),
                ("SELECT * FROM a.b, a.c, a.d, a.e, a.f, a.g, a.b", "the query reads a.b, a.c, a.d, a.e, a.f, +1 more, ", "use only these tables"),
                ('SELECT * FROM "a\nb"', "the query reads (a name with other characters), ", "use only these tables"),
                ("DELETE FROM sxc_demo.part", "it cannot be told from the text which tables the query reads", "write one plain SELECT over part, "),
                ("SELECT :part_id::text FROM part", "the query has the parameter :part_id, and this search sets none",
                 "write a value in place of :part_id in bad.sql"),
                ("SELECT $1::text FROM part", "the query has the parameter $1, ", "write a value in place of $1 in bad.sql")):
            with self.subTest(sql=sql):
                code, text = self.stage("--reference-sql", good, "--candidate-sql", self.file("bad.sql", sql))
                self.assertEqual((code, self.opened), (2, []), text)
                self.assertIn(f"--candidate-sql (bad.sql): {said}", text)
                self.assertIn(f"  next: {step}", text)
                self.assertIn("then rerun counterexample", text)

    def test_the_audit_and_a_declared_schema_know_their_own_tables(self):
        audit = EXAMPLES.parent / "constraint-audit"
        declared = ("--witness-schema", str(EXAMPLES / "witness-schema.json"))
        audited = ("--witness-schema", str(audit / "schema.json"), "--constraints", str(audit / "constraints.json"),
                   "--constraint-audit", str(audit / "manifest.json"))
        good = self.file("good.sql", "SELECT count(*) AS n FROM items")
        for name, step in (("part", "se only these tables in bad.sql"), ("sxc_demo.items", "emove the schema from the table names")):
            bad = self.file("bad.sql", f"SELECT count(*) AS n FROM {name}")
            for mode in (declared, audited):
                with self.subTest(name=name, mode=mode[-2]):
                    code, text = self.stage("--reference-sql", good, "--candidate-sql", bad, *mode)
                    self.assertEqual((code, self.opened), (2, []), text)
                    self.assertIn(f"--candidate-sql (bad.sql): the query reads {name}, ", text)
                    self.assertIn(step, text)
        for mode in (declared, audited):   # the same call without a planted table gets past the refusal
            code, text = self.stage("--reference-sql", good, "--candidate-sql", good, *mode, "--max-examples", "1")
            self.assertNotEqual(code, 2, text)

    def test_the_shipped_examples_are_accepted(self):
        for path in sorted(EXAMPLES.glob("*.sql")):
            tables = ["items"] if path.name.startswith("witness") else list(ce.SCHEMA)
            with self.subTest(path=path.name):
                self.assertIsNone(fr.refuse("--reference-sql", path, path.read_text(encoding="utf-8"), tables))


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class DemoGoldTest(unittest.TestCase):
    """The gold files of the demo: as they are they name the schema, without it they run on generated rows."""

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_fixture_relations").setup()

    @classmethod
    def tearDownClass(cls):
        cls.fx.teardown()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="sxc_fixture_relations_pg_")
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def compare(self, reference, candidate, scenario):
        for name, text in (("reference.sql", reference), ("candidate.sql", candidate)):
            (self.dir / name).write_text(text, encoding="utf-8")
        shutil.rmtree(self.dir / "out", ignore_errors=True)
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sxc.main(["counterexample", "--reference-sql", str(self.dir / "reference.sql"), "--candidate-sql",
                             str(self.dir / "candidate.sql"), "--scenario", scenario, "--max-examples", "4", "--out",
                             str(self.dir / "out")])
        return code, json.loads((self.dir / "out/counterexample/result.json").read_text(encoding="utf-8"))["checks"][0]

    def test_gold_files_run_on_generated_rows_without_their_schema(self):
        gold = {path.stem[:3]: path.read_text(encoding="utf-8") for path in GOLD.glob("*.sql")}
        self.assertEqual(sorted(gold), ["q01", "q02", "q03", "q04", "q05"])
        values = {":root": "'A'", ":part_class": "'synthetic'", ":part": "'D'", ":date_from": "'2026-01-01'", ":date_to": "'2026-01-31'"}
        mistakes = {"q01": ("sum(w.qty) AS qty", "min(w.qty) AS qty", "bom_diamond"),
                    "q02": ("sum(qty) AS qty", "min(qty) AS qty", "bom_diamond"),
                    "q03": ("LEFT JOIN sxc_demo.stock", "JOIN sxc_demo.stock", "nulls"),
                    "q04": ("SELECT root, node, max(depth) AS max_depth FROM walk WHERE NOT is_cycle GROUP BY root, node",
                            "SELECT root, node, depth AS max_depth FROM walk WHERE NOT is_cycle", "bom_diamond"),
                    "q05": ("BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date)", "> CAST(:date_from AS date)", "date_boundary")}
        for name, text in gold.items():
            old, new, scenario = mistakes[name]
            with self.subTest(gold=name):
                self.assertIn(old, text)
                code, check = self.compare(text, text, scenario)
                self.assertEqual((code, check["status"], check["id"]), (2, "error", "stage"))
                self.assertIn("reads sxc_demo.", check["detail"]["message"])
                wrong = text.replace(old, new)
                for parameter, value in values.items():
                    text, wrong = text.replace(parameter, value), wrong.replace(parameter, value)
                text, wrong = text.replace("sxc_demo.", ""), wrong.replace("sxc_demo.", "")
                code, check = self.compare(text, text, scenario)
                self.assertEqual((code, check["status"], check["detail"]["examples"]), (1, "not_run", 4), check)
                code, check = self.compare(text, wrong, scenario)
                self.assertEqual((code, check["status"]), (1, "fail"), check)
                self.assertGreater(check["detail"]["minimized_rows"], 0)

    def test_every_mode_names_the_same_limit(self):
        """No mode says any longer that a query may name real tables: that is refused before it runs."""
        audit = EXAMPLES.parent / "constraint-audit"
        walk = self.dir / "walk.sql"
        walk.write_text("WITH RECURSIVE w AS (SELECT parent_id, child_id, 1 AS depth, qty_per::numeric AS qty FROM bom_line UNION ALL "
                        "SELECT w.parent_id, b.child_id, w.depth + 1, w.qty * b.qty_per FROM w JOIN bom_line b ON b.parent_id = w.child_id "
                        "WHERE w.depth < 8) SELECT parent_id AS ancestor, child_id AS descendant, min(depth) AS min_depth, "
                        "max(depth) AS max_depth, count(*) AS path_count, sum(qty) AS qty FROM w GROUP BY 1, 2", encoding="utf-8")
        def pair(folder, stem=""):
            return "--reference-sql", str(folder / f"{stem}reference.sql"), "--candidate-sql", str(folder / f"{stem}candidate.sql")
        for argv in (pair(EXAMPLES, "nulls-"), (*pair(EXAMPLES, "nulls-"), "--shrink-strategy", "structured"),
                     (*pair(EXAMPLES, "nulls-"), "--mutation-operator", "measure_agg_to_max"), ("--metamorphic-sql", str(walk)),
                     (*pair(audit), "--witness-schema", str(audit / "schema.json"), "--constraints", str(audit / "constraints.json"),
                      "--constraint-audit", str(audit / "manifest.json"))):
            with self.subTest(argv=[a for a in argv if a.startswith("--")]):
                out = self.dir / "modes"
                shutil.rmtree(out, ignore_errors=True)
                with contextlib.redirect_stdout(io.StringIO()):
                    sxc.main(["counterexample", *argv, "--max-examples", "1", "--out", str(out)])
                doc = json.loads((out / "counterexample/result.json").read_text(encoding="utf-8"))
                self.assertNotIn("stage", [check["id"] for check in doc["checks"]], "the stage stopped before the comparison")
                self.assertIn(ce.NO_SANDBOX, doc["not_proven"])
                self.assertFalse([line for line in doc["not_proven"] if "reference source relations" in line])

    def test_a_function_is_the_named_limit(self):
        """What a function reads cannot be told from the query; the result says so."""
        code, check = self.compare("SELECT 1::bigint AS n", "SELECT pg_total_relation_size('pg_class') * 0 + 1 AS n", "nulls")
        self.assertEqual((code, check["status"]), (1, "not_run"))
        noted = json.loads((self.dir / "out/counterexample/result.json").read_text(encoding="utf-8"))["not_proven"]
        self.assertTrue(any("a function that it calls can still read real data" in line for line in noted), noted)


if __name__ == "__main__":
    unittest.main()
