"""Comments between /* and */ in the SQL files of a user.

Why: pg8000 replaces :name parameters itself and does not know these comments. A report that began with
`/* Report: stock by part */` ended as an error about a missing parameter, and after `/* don't count holds */` no
parameter was found any more. An outside review of v0.67.0 with made-up material showed it. The text that goes to the
driver has blanks instead of the comments. What only looks like a comment, in a string, a quoted name or after --,
has to stay as it is.
"""

import hashlib
import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import pgfixture
from semantic_crosscheck import (compare, config, counterexample, db, gold_lineage, origin, provenance, sql_structure, sweep,
                                 write_access)

HAS_PG8000 = importlib.util.find_spec("pg8000") is not None
HEADER = "/* Report: demo, kept by planning.\n   It doesn't count holds /* since 10:30 */ and costs $5 for \"all\" */\n"

# text, what the driver gets (None: the text itself), the parameters that the driver has to find
CASES = (
    ("/* Report: stock by part */ SELECT :k", " " * 28 + "SELECT :k", ("k",)),
    ("/* don't count holds */ SELECT :k", " " * 24 + "SELECT :k", ("k",)),
    ("/* see \"x */ SELECT :k", " " * 13 + "SELECT :k", ("k",)),
    ("SELECT 1/* costs $5 */+:k", "SELECT 1" + " " * 14 + "+:k", ("k",)),
    ("/* a /* b:c */ d's */SELECT :k /* e:f */", " " * 21 + "SELECT :k" + " " * 10, ("k",)),
    ("SELECT :a, /* x:y\n z's */ :b", "SELECT :a, " + " " * 6 + "\n" + " " * 7 + " :b", ("a", "b")),
    ("SELECT '/* no: comment */', :k", None, ("k",)),
    ("SELECT 'it''s /* x', :k /* a:b */", "SELECT 'it''s /* x', :k " + " " * 9, ("k",)),
    ('SELECT "a/*b" FROM t WHERE x = :k /* a:b */', 'SELECT "a/*b" FROM t WHERE x = :k ' + " " * 9, ("k",)),
    ("SELECT 1 -- it's /* no beginning: here\n, :k", None, ("k",)),
    ("SELECT $$/* a:b */$$, :k", None, ("k",)),
    ("SELECT E'it\\'s /* x', :k /* a:b */", "SELECT E'it\\'s /* x', :k " + " " * 9, ("k",)),
    ("SELECT 4 / 2 * 3 - 1, :k", None, ("k",)),
)


class WithoutCommentsTest(unittest.TestCase):
    def test_only_comments_become_blanks(self):
        for text, expected, _ in CASES:
            with self.subTest(text=text):
                got = db.without_comments(text)
                self.assertEqual(got, text if expected is None else expected)
                self.assertEqual((len(got), got.count("\n")), (len(text), text.count("\n")))

    @unittest.skipUnless(HAS_PG8000, "pg8000 not installed")
    def test_the_driver_finds_the_parameters_and_nothing_else(self):
        from pg8000.native import to_statement
        for text, _, names in CASES:
            with self.subTest(text=text):
                statement, values = to_statement(db.without_comments(text))
                self.assertEqual(values({name: name.upper() for name in names}), tuple(n.upper() for n in names))
                self.assertEqual([f"${i + 1}" in statement for i in range(len(names) + 1)], [True] * len(names) + [False])

    def test_what_is_no_whole_comment_stays(self):
        """PostgreSQL then reports the comment without an end; a name that ends in e before a string is no E'' string."""
        for text in ("SELECT :k /* open: it's", "/* a /* b */ SELECT :k", "SELECT 1 */ 2"):
            with self.subTest(text=text):
                self.assertEqual(db.without_comments(text), text)
        self.assertEqual(db.without_comments("SELECT a LIKE'100\\'/* x:y */"), "SELECT a LIKE'100\\'" + " " * 9)
        self.assertEqual(db.without_comments("SELECT a$b/*$b$*/"), "SELECT a$b" + " " * 7)
        self.assertEqual(db.without_comments("SELECT $t$/* a */$t$/* b */"), "SELECT $t$/* a */$t$" + " " * 7)

    def test_the_files_of_counterexample_are_read_in_this_form(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.sql"
            path.write_text(HEADER + "SELECT 1", encoding="utf-8")
            text, digest = counterexample._read_sql(path)
            self.assertEqual(text.strip(), "SELECT 1")
            path.write_text("SELECT 1", encoding="utf-8")
            self.assertNotEqual(counterexample._read_sql(path)[1], digest)      # the digest is that of the file

    @unittest.skipUnless(HAS_PG8000 and sql_structure._parser(), "pg8000 or the optional PG17 parser is not installed")
    def test_the_lineage_of_a_gold_query_is_the_same(self):
        """The parser gets the query with $1 instead of :name, as the server does."""
        cfg = config.load(pgfixture.DEMO_CONFIG)
        cfg.verify.gold_lineage = {"ddl": "views.sql", "base_tables": ["sxc_demo.part"]}
        lineage = gold_lineage.Lineage(cfg, (b"CREATE VIEW audit.made AS SELECT * FROM sxc_out.has_component_closure;",))
        self.assertTrue(lineage.ready)
        for sql, found in (("SELECT * FROM sxc_demo.part WHERE part_id = :k", gold_lineage.CLEAR),
                           ("SELECT * FROM audit.made WHERE ancestor = :k", gold_lineage.GENERATED),
                           ("SELECT ':x /* y */' FROM sxc_demo.part WHERE part_id = :k -- don't: z", gold_lineage.CLEAR),
                           ("SELECT * FROM sxc_demo.part; SELECT * FROM sxc_demo.part", gold_lineage.UNKNOWN)):
            for comment in ("", "/* don't: x */ ", "/* a :load */ ", HEADER):
                with self.subTest(sql=sql, comment=comment):
                    self.assertEqual(lineage.classify(comment + sql), found)


class CommentsInGoldFilesTest(unittest.TestCase):
    """The gold queries of the demo and a revision query, with and without comments, against PostgreSQL."""

    @classmethod
    def setUpClass(cls):
        if not pgfixture.available():
            raise unittest.SkipTest("SXC_TEST_ADMIN_DSN is not set")
        cls.fx = pgfixture.PgFixture("sxc_t_comments")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        folder = Path(tmp.name) / "demo"
        shutil.copytree(pgfixture.DEMO_CONFIG.parent, folder)
        for path in (folder / "gold").glob("*.sql"):
            path.write_text(HEADER + path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        cls.plain, cls.commented = config.load(pgfixture.DEMO_CONFIG), config.load(folder / "crosscheck.toml")

    def setUp(self):
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)
        self.conn = db.connect("SXC_PG_DSN")
        self.addCleanup(self.conn.close)

    def test_the_rows_are_the_same(self):
        for gold, commented in zip(self.plain.gold, self.commented.gold, strict=True):
            first = dict(reversed([pair for pair in sweep.bindings(self.conn, self.plain, gold) if pair[1] is not None]))
            with self.subTest(gold=gold.id):
                rows = [compare.gold_rows(self.conn, self.plain, gold, values) for values in first.values()]
                self.assertTrue(any(rows))                              # some strata have none, such as the uses of a top part
                self.assertEqual([compare.gold_rows(self.conn, self.commented, commented, v) for v in first.values()], rows)

    def test_the_tables_of_every_query_are_found(self):
        """origin reads the plan of a query, doctor its locks: with a comment both would have given up on the query."""
        texts = origin._texts(self.commented, gold=True)
        with db.read_only(self.conn, 10000):
            for text in texts:
                text.explain(self.conn)
            found, failed = write_access.gold_tables(self.conn, self.commented)
            expected = write_access.gold_tables(self.conn, self.plain)
        self.assertEqual([t.label for t in texts if not t.complete], [])
        self.assertEqual((found, failed), expected)
        self.assertEqual(failed, {})

    def test_the_data_revision_is_the_same(self):
        """The query of source.data_revision_sql_file has no parameters: the driver missed one that stood in a comment."""
        def revision(sql):
            return provenance._read_revision("SXC_PG_DSN", sql, 10000)
        text = "SELECT 'load 7 :a /* :b */'::text -- it's :c"
        expected = hashlib.sha256(b"sxc-data-revision-v1\0load 7 :a /* :b */").hexdigest()
        for sql in (text, "/* a :load */ " + text, HEADER + text, text.replace("::text", " /* don't: x */ ::text")):
            with self.subTest(sql=sql):
                self.assertEqual(revision(sql), expected)
        for sql in ("SELECT 'a'::text; SELECT 'b'::text", "/* a :load */ SELECT 'a'::text; /* x */ SELECT 'b'::text"):
            with self.subTest(sql=sql), self.assertRaises(provenance.RevisionError):
                revision(sql)


if __name__ == "__main__":
    unittest.main()
