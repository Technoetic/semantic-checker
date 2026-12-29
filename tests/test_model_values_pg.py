"""model_values with PostgreSQL alone: which column stands behind the SQL of a dimension, and which of its values the model
lacks. Skipped without SXC_TEST_ADMIN_DSN."""
import types
import unittest

import pgfixture
from semantic_crosscheck import model_values

SETUP = '''
CREATE SCHEMA shop; CREATE SCHEMA closed; CREATE TYPE shop.mood AS ENUM ('ok', 'bad'); CREATE DOMAIN shop.code AS text;
CREATE TABLE shop."Item list" (id int, class text, "The ""class""" text, letters char(4), price numeric(8,2), open boolean, mood shop.mood,
                               code shop.code, day date, note json);
INSERT INTO shop."Item list" VALUES (1, 'raw', 'r"\\s', 'A', 1.50, true, 'ok', 'a', '2026-01-01', '{}'),
                                    (2, 'fine', 'NULL', 'B', 2.00, false, 'bad', 'b', '2026-01-02', '{}');
INSERT INTO shop."Item list" (id) VALUES (3);
CREATE VIEW shop.fine AS SELECT class AS kind, id FROM shop."Item list" WHERE class <> 'raw';
CREATE VIEW shop.fine_again AS SELECT kind FROM shop.fine;
CREATE VIEW shop.both AS SELECT class FROM shop."Item list" UNION ALL SELECT class FROM shop."Item list";
CREATE VIEW shop.upper_case AS SELECT upper(class) AS class FROM shop."Item list";
CREATE MATERIALIZED VIEW shop.stored AS SELECT class FROM shop."Item list";
CREATE TABLE closed.part (class text, secret text); CREATE VIEW shop.window AS SELECT class FROM closed.part;
CREATE TABLE shop.half_open (class text, secret text); CREATE VIEW shop.half AS SELECT class, secret FROM shop.half_open;
GRANT USAGE ON SCHEMA shop TO "{check}"; GRANT SELECT ON ALL TABLES IN SCHEMA shop TO "{check}";
REVOKE SELECT ON shop.half_open FROM "{check}"; GRANT SELECT (class) ON shop.half_open TO "{check}";
'''
ITEMS = 'shop."Item list"'


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class ValuesOfTheTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = pgfixture.PgFixture("sxc_model_values_test").setup()
        admin = pgfixture._admin(cls.fixture.name)
        try:
            admin.run(SETUP.replace("{check}", cls.fixture.check))
        finally:
            admin.close()

    def setUp(self):
        self.conn = self.fixture.check_conn()
        self.addCleanup(self.conn.close)

    def column(self, sql):
        found = model_values.column_of(self.conn, sql)
        return found and (found.table, found.name)

    def test_the_column_behind_a_dimension(self):
        for sql in (f'SELECT "p".class "p__class" FROM {ITEMS} AS "p" GROUP BY 1 ORDER BY 1 ASC LIMIT 10000',
                    f"SELECT p.class FROM (SELECT * FROM {ITEMS} WHERE class <> 'raw') AS p GROUP BY 1",
                    f"SELECT p.class FROM (SELECT a.*, b.id AS other FROM {ITEMS} a LEFT JOIN {ITEMS} b USING (id)) AS p",
                    f"WITH q AS (SELECT class FROM {ITEMS}) SELECT class FROM q",
                    f"SELECT class FROM (SELECT class, count(*) FROM {ITEMS} GROUP BY class) AS p",
                    "SELECT kind FROM shop.fine", "SELECT kind FROM shop.fine_again", "SELECT class FROM shop.stored"):
            with self.subTest(sql=sql):
                self.assertEqual(self.column(sql), (ITEMS, "class"))
        self.assertEqual(self.column("SELECT class FROM shop.half"), ("shop.half_open", "class"))

    def test_nothing_is_guessed(self):
        for sql in (f"SELECT upper(class) FROM {ITEMS}", f"SELECT class FROM (SELECT class FROM {ITEMS} UNION SELECT 'x') AS p",
                    "SELECT class FROM shop.both", "SELECT class FROM shop.upper_case", "SELECT 'x'",
                    "SELECT secret FROM shop.half"):                                # a table column that the role may not read
            with self.subTest(sql=sql):
                self.assertIsNone(self.column(sql))

    def choose(self, column, given, limits=(20, 50000), sql=None):
        cfg = types.SimpleNamespace(max_cases=limits[0], max_rows=limits[1], statement_timeout_ms=60000)
        member = {"name": "items.x", "sql": sql or f"SELECT {column} FROM {ITEMS}"}
        return model_values.choose(self.conn, cfg, "x", member, given)

    def test_the_values_that_only_the_table_has(self):
        """PostgreSQL compares them, so the form in which Cube writes a value does not matter."""
        for column, given, missing in (
                ("class", ["fine"], ["raw"]), ("class", ["fine", "raw", None], []), ("class", [], ["fine", "raw"]),
                ('"The ""class"""', ["NULL"], ['r"\\s']), ('"The ""class"""', ['r"\\s'], ["NULL"]),
                ("letters", ["A   "], ["B"]), ("price", ["1.5"], ["2.00"]), ("price", [1.5, 2], []), ("open", [True], ["false"]),
                ("mood", ["ok"], ["bad"]), ("code", ["a"], ["b"]), ("day", ["2026-01-01T00:00:00.000"], ["2026-01-02"])):
            with self.subTest(column=column, given=given):
                values = self.choose(column, given)
                self.assertEqual((sorted(values.missing), values.lost), (missing, len(missing)))
                self.assertEqual((values.known, values.null), (len([v for v in given if v is not None]), None in given))
                self.assertIsNotNone(values.column)

    def test_limits(self):
        values = self.choose("class", [], limits=(1, 50000))
        self.assertEqual((len(values.missing), values.lost), (1, 2))
        # At max_rows the list of the model may be cut off: a value that is not in it is not known to be lost.
        self.assertEqual((self.choose("class", ["fine"], limits=(20, 1)).column, self.choose("class", ["fine"], limits=(20, 2)).lost), (None, 1))

    def test_what_cannot_be_asked_is_not_known(self):
        for label, values in (("json has no equality", self.choose("note", ["{}"])), ("another type", self.choose("price", ["abc"])),
                              ("a schema without a right", self.choose("", ["a"], sql="SELECT class FROM shop.window")),
                              ("a statement that PostgreSQL refuses", self.choose("nowhere", ["a"]))):
            with self.subTest(label):
                self.assertEqual((values.column, values.missing, values.lost, values.known), (None, [], 0, 1))
        self.assertEqual(self.choose("class", ["fine"]).missing, ["raw"])          # the connection is still of use


if __name__ == "__main__":
    unittest.main()
