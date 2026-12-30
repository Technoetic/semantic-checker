"""model_values with PostgreSQL alone: what a gold statement compares its parameter with, read from the plan, and which of
these values the model lacks. Skipped without SXC_TEST_ADMIN_DSN."""
import types
import unittest

import pgfixture
from semantic_crosscheck import db, model_compare, model_values

SETUP = '''
CREATE SCHEMA shop; CREATE SCHEMA closed; CREATE TYPE shop.mood AS ENUM ('ok', 'bad', 'odd'); CREATE DOMAIN shop.code AS text;
CREATE TABLE shop."Item list" (id int, class text, "The ""class""" text, letters char(4), price numeric(8,2), open boolean, mood shop.mood,
                               code shop.code, day date, note json, tags text[]);
INSERT INTO shop."Item list" VALUES (1, 'raw', 'r"\\s', 'A', 1.50, true, 'ok', 'a', '2026-01-01', '{}', '{x}'),
                                    (2, 'fine', 'NULL', 'B', 2.00, false, 'bad', 'b', '2026-01-02', '{}', '{y}');
INSERT INTO shop."Item list" (id) VALUES (3);
CREATE TABLE shop.class (code text, label text); INSERT INTO shop.class VALUES ('raw', 'Raw'), ('fine', 'Fine'), ('never', 'Never');
CREATE VIEW shop.fine AS SELECT class AS kind, id FROM shop."Item list" WHERE class <> 'raw';
CREATE VIEW shop.both AS SELECT class AS k FROM shop."Item list" UNION ALL SELECT code FROM shop.class;
CREATE VIEW shop.flagged AS SELECT class AS k, id FROM shop."Item list" UNION ALL SELECT code, 0 FROM shop.class;
CREATE TABLE shop.moved (id int, class text, was text) PARTITION BY RANGE (id);
CREATE TABLE shop.moved_1 PARTITION OF shop.moved FOR VALUES FROM (0) TO (9); INSERT INTO shop.moved VALUES (1, 'raw', 'r'), (2, 'fine', 'f');
CREATE VIEW shop.stale AS SELECT id, class FROM shop.moved;
ALTER TABLE shop.moved RENAME class TO old_class; ALTER TABLE shop.moved RENAME was TO class;
CREATE TABLE shop.more (id uuid, at interval, ip inet, n smallint, one boolean, clock time, zoned timetz);
INSERT INTO shop.more VALUES ('5c0de000-0000-4000-8000-000000000010', '1 day', '10.0.0.1', 7, true, '10:00', '10:00+09');
CREATE TABLE shop.kind AS SELECT code, label FROM shop.class; CREATE TABLE shop.sort AS SELECT code, label FROM shop.class;
CREATE VIEW shop.turned AS SELECT k.label FROM shop.kind AS k (label, code);
CREATE FUNCTION shop.turned() RETURNS TABLE (label text) LANGUAGE sql STABLE AS 'SELECT s.label FROM shop.sort AS s (label, code)';
CREATE TABLE shop.orders (day date, state text) PARTITION BY RANGE (day);
CREATE TABLE shop.orders_25 PARTITION OF shop.orders FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
CREATE TABLE shop.orders_26 PARTITION OF shop.orders FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
INSERT INTO shop.orders VALUES ('2025-05-01', 'old'), ('2026-05-01', 'new');
CREATE TABLE closed.part (class text, secret text); CREATE VIEW shop.window AS SELECT class FROM closed.part;
CREATE TABLE closed.orders (state text) PARTITION BY LIST (state); CREATE TABLE closed.orders_new PARTITION OF closed.orders DEFAULT;
CREATE TABLE shop.half_open (class text, secret text); CREATE VIEW shop.half AS SELECT class, secret FROM shop.half_open;
CREATE TABLE shop.guarded AS SELECT class FROM shop."Item list"; ALTER TABLE shop.guarded ENABLE ROW LEVEL SECURITY;
CREATE VIEW shop.unguarded AS SELECT class FROM shop.guarded;
GRANT USAGE ON SCHEMA shop TO "{check}"; GRANT SELECT ON ALL TABLES IN SCHEMA shop TO "{check}";
REVOKE SELECT ON shop.half_open FROM "{check}"; GRANT SELECT (class) ON shop.half_open TO "{check}";
GRANT USAGE ON SCHEMA closed TO "{check}"; GRANT SELECT ON closed.orders_new TO "{check}";
'''
ITEMS = 'shop."Item list"'
CLASS, CODE = (ITEMS, "sxc_row.class"), ("shop.class", "sxc_row.code")


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class ValuesOfTheGoldSql(unittest.TestCase):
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

    def choose(self, sql, given=(), max_cases=20, max_rows=50000, timeout_ms=60000):
        path = types.SimpleNamespace(name="a.sql", read_bytes=lambda: sql.replace("ITEMS", ITEMS).encode())
        cfg = types.SimpleNamespace(max_cases=max_cases, max_rows=max_rows, statement_timeout_ms=timeout_ms)
        return model_values.choose(self.conn, cfg, model_compare.GoldSql(path, None, 1000).statement, "x", "items.x", list(given))

    def sources(self, sql):
        return [(source.table, source.expression) for source in self.choose(sql).sources]

    def test_the_columns_that_a_statement_compares(self):
        for sql, found in (
                ("SELECT id FROM ITEMS WHERE class = :x", [CLASS]), ("SELECT id FROM ITEMS WHERE class = CAST(:x AS varchar)", [CLASS]),
                ("SELECT id FROM ITEMS WHERE extract(year FROM day) = CAST(:x AS integer)", [(ITEMS, "EXTRACT(year FROM sxc_row.day)")]),
                ("SELECT id FROM ITEMS AS a WHERE a.id > 0 AND (CAST(:x AS text) IS NULL OR a.class = :x) ORDER BY id LIMIT 5", [CLASS]),
                ("SELECT CAST(:x AS text) AS class, count(*) FROM ITEMS WHERE class = :x", [CLASS]),
                ("WITH q AS (SELECT id, class FROM ITEMS), p AS (SELECT CAST(:x AS text) AS c) SELECT q.id FROM q JOIN p ON p.c = q.class", [CLASS]),
                ("SELECT kind, count(*) FROM shop.fine GROUP BY kind HAVING kind = :x", [CLASS]),
                ("SELECT count(*) FILTER (WHERE class = :x) AS n FROM ITEMS", [CLASS]),
                ("SELECT i.id FROM ITEMS i JOIN shop.class c ON c.code = i.class WHERE i.class = :x", [CLASS, CODE]),
                ("SELECT i.id FROM ITEMS i JOIN shop.class c ON c.code = i.class WHERE c.label = :x", [("shop.class", "sxc_row.label")]),
                ("SELECT id FROM ITEMS WHERE class = (SELECT code FROM shop.class WHERE label = :x)", [("shop.class", "sxc_row.label")]),
                ("SELECT k FROM shop.both WHERE k = :x", [CLASS, CODE]),
                ("SELECT sum(n) FROM (SELECT count(*) FILTER (WHERE class = :x) AS n FROM ITEMS UNION ALL "
                 "SELECT count(*) FILTER (WHERE code = :x) FROM shop.class) AS q", [CLASS, CODE]),
                ("SELECT k, sum(n) FROM (SELECT :x AS k, id AS n FROM ITEMS WHERE class = :x UNION ALL SELECT :x, 0 FROM shop.class "
                 "WHERE code = :x) AS q GROUP BY k", [CLASS, CODE]),
                ("SELECT 'all' AS k, count(*) AS n FROM ITEMS UNION ALL SELECT :x, count(*) FROM shop.class WHERE code = :x", [CODE]),
                ("SELECT id FROM ITEMS WHERE class IN (SELECT :x UNION ALL SELECT code FROM shop.class WHERE label = :x)",
                 [CLASS, ("shop.class", "sxc_row.label")]),
                ("SELECT i.id FROM ITEMS i LEFT JOIN shop.class c ON c.code = i.class WHERE coalesce(c.label, 'none') = :x",
                 [("shop.class", "COALESCE(sxc_row.label, 'none'::text)")]),
                ("SELECT i.id, (SELECT sum(CASE WHEN i.open THEN s.day - i.day ELSE 0 END) FROM shop.orders s) AS n FROM ITEMS i WHERE i.class = :x", [CLASS]),
                ("SELECT i.id FROM ITEMS i WHERE (SELECT count(*) FROM shop.orders s WHERE s.state <> i.letters AND i.class = :x) > 0", [CLASS]),
                ("SELECT f.id FROM shop.flagged f WHERE (SELECT count(*) FROM shop.class s WHERE s.label <> f.k AND s.code = :x) > 0", [CODE]),
                ("SELECT sum((class = :x)::int) AS n, bool_or(class = :x) AS b FROM ITEMS", [CLASS]),
                ("SELECT coalesce(class, 'all') FROM ITEMS GROUP BY ROLLUP (class) HAVING coalesce(class, 'all') = :x",
                 [(ITEMS, "COALESCE(sxc_row.class, 'all'::text)")]),
                ("SELECT id FROM ITEMS WHERE to_char(day, 'YYYY-MM') = :x",
                 [(ITEMS, "to_char((sxc_row.day)::timestamp with time zone, 'YYYY-MM'::text)")]),
                ("SELECT state FROM shop.orders WHERE state = :x", [("shop.orders", "sxc_row.state")]),
                ("SELECT state FROM shop.orders_26 WHERE state = :x", [("shop.orders", "sxc_row.state")]),
                ("SELECT state FROM closed.orders_new WHERE state = :x", [("closed.orders_new", "sxc_row.state")]),   # no right on closed.orders
                ("SELECT class FROM shop.half WHERE class = :x", [("shop.half_open", "sxc_row.class")])):
            with self.subTest(sql=sql):
                self.assertEqual(self.sources(sql), found)

    def test_nothing_is_guessed(self):
        for condition in ("class LIKE :x", "class > :x", "class = lower(:x)", "class = ANY (string_to_array(:x, ','))", "class <> :x",
                          "(class = :x OR :x = 'all')", "class IS NOT DISTINCT FROM :x", ":x = ANY (tags)", "class || (SELECT max(label) FROM shop.class) = :x",
                          "(:x, id) IN (SELECT code, 1 FROM shop.class)",
                          # Casts after which two values are the same: no row has 'raw-2' or 1.4, and the statement returns rows for them.
                          "class = CAST(:x AS varchar(3))", "class = CAST(:x AS name)", "letters = CAST(:x AS char(1))", "price = CAST(CAST(:x AS numeric) AS numeric(8,0))",
                          "id = CAST(CAST(:x AS numeric) AS integer)", "day = CAST(CAST(:x AS timestamp) AS date)"):
            with self.subTest(condition=condition):
                self.assertEqual(self.sources(f"SELECT id FROM ITEMS WHERE {condition}"), [])
        for sql in ("SELECT id FROM (SELECT id, class, CAST(:x AS text) AS c FROM ITEMS OFFSET 0) AS q WHERE class = c",
                    "SELECT i.id FROM ITEMS i JOIN (VALUES (:x), ('b')) AS v (c) ON i.class = v.c",
                    "SELECT class FROM ITEMS GROUP BY class HAVING max(code) = :x",
                    "SELECT id FROM (SELECT id, rank() OVER (ORDER BY id) AS r FROM ITEMS) AS q WHERE r = :x",
                    "SELECT t FROM ITEMS CROSS JOIN unnest(tags) AS t WHERE t = :x",
                    "SELECT count(*) FILTER (WHERE k = :x) FROM shop.both",                                  # the plan names one of two tables
                    "SELECT i.id FROM ITEMS i LEFT JOIN shop.both b ON b.k = i.class WHERE coalesce(b.k, 'none') = :x",
                    "SELECT count(*) FILTER (WHERE u.k = :x) FROM shop.class c CROSS JOIN LATERAL (SELECT c.code AS k UNION ALL SELECT c.label) AS u",
                    "SELECT id FROM ITEMS WHERE class IN (SELECT code FROM shop.class WHERE label = :x UNION ALL SELECT :x)",
                    "SELECT i.id FROM ITEMS i LEFT JOIN (SELECT code, CASE WHEN label > 'N' THEN 'late' ELSE 'early' END AS t FROM shop.class) AS c "
                    "ON c.code = i.class WHERE coalesce(c.t, 'none') = :x",
                    "SELECT c.code FROM shop.class c LEFT JOIN LATERAL (SELECT c.label AS l WHERE c.code <> 'raw') AS n ON true WHERE coalesce(n.l, c.code) = :x",
                    "SELECT coalesce(class, code) FROM ITEMS GROUP BY GROUPING SETS ((class), (code)) HAVING coalesce(class, code) = :x",
                    "SELECT f.id FROM shop.flagged f WHERE (SELECT count(*) FROM shop.class s WHERE s.label <> f.k AND f.k = :x) > 0",
                    "SELECT sum((u.k = :x)::int) AS n, bool_or(u.hit) AS h FROM (SELECT class AS k, class = :x AS hit FROM ITEMS "
                    "UNION ALL SELECT code, false FROM shop.class) AS u",
                    "SELECT c.label FROM shop.class AS c (label, code) WHERE c.label = :x",                  # the plan shows the new names
                    "SELECT c.label FROM ONLY (shop.class) AS c (label, code) WHERE c.label = :x",
                    "SELECT c.label FROM shop.class /* turned */ AS c (label, code) WHERE c.label = :x",
                    "SELECT label FROM shop.turned WHERE label = :x", "SELECT label FROM shop.turned() WHERE label = :x",
                    "SELECT class FROM shop.window WHERE class = :x", "SELECT class FROM shop.half WHERE secret = :x",      # no right
                    "SELECT class FROM shop.unguarded WHERE class = :x",               # the view shows rows that the table hides
                    "SELECT nowhere FROM ITEMS WHERE class = :x"):
            with self.subTest(sql=sql):
                values = self.choose(sql, ["fine"])
                self.assertEqual((values.sources, values.missing, values.lost, values.known), ([], [], 0, 1))
        self.assertEqual(self.choose("SELECT id FROM ITEMS WHERE class = :x", ["fine"]).missing, ["raw"])       # the connection is still of use

    def test_the_values_that_the_model_lacks(self):
        """PostgreSQL compares them, so the form in which Cube writes a value does not matter."""
        for column, given, missing in (
                ("class", ["fine"], ["raw"]), ("class", ["fine", "raw", None], []), ("class", [], ["fine", "raw"]),
                ('"The ""class"""', ["NULL"], ['r"\\s']), ('"The ""class"""', ['r"\\s'], ["NULL"]),
                ("letters", ["A   "], ["B"]), ("price", ["1.5"], ["2.00"]), ("price", [1.5, 2], []), ("open", [True], ["false"]),
                ("mood", ["ok"], ["bad"]), ("code", ["a"], ["b"]), ("day", ["2026-01-01T00:00:00.000"], ["2026-01-02"])):
            with self.subTest(column=column, given=given):
                values = self.choose(f"SELECT id FROM ITEMS WHERE {column} = :x", given)
                self.assertEqual((sorted(values.missing), values.lost, values.more), (missing, len(missing), False))
                self.assertEqual((values.known, values.places()), (len([v for v in given if v is not None]), f"{ITEMS}.{column}"))
                self.assertEqual(values.null, "items.x" if None in given else values.places())             # one row has no value
        self.assertEqual(self.choose("SELECT id FROM ITEMS WHERE id = :x", ["1", "2", "3"]).null, "")

    def test_a_value_that_nobody_has(self):
        """The gold SQL is asked for it, so PostgreSQL has to take it, and no row may have it."""
        for table, column, given, value in (
                (ITEMS, "class", ["fine"], "sxc-nobody-10"), (ITEMS, "class", ["sxc-nobody-10"], "sxc-nobody-11"), (ITEMS, "letters", ["A"], "sxc-nobody-10"),
                (ITEMS, "price", ["1.5"], "-20010"), (ITEMS, "code", ["a"], "sxc-nobody-10"), (ITEMS, "day", [], "1000-01-10"), (ITEMS, "mood", ["ok"], "odd"),
                (ITEMS, "mood", ["ok", "odd"], None), (ITEMS, "open", [], None), ("shop.more", "one", [], "false"), ("shop.more", "n", [], "-20010"),
                ("shop.more", "at", [], "-20010 days"), ("shop.more", "ip", [], "203.0.113.10"),
                ("shop.more", "clock", [], "23:59:58.765410"), ("shop.more", "zoned", [], "23:59:58.765410+00"), ("shop.more", "id", [], "5c0de000-0000-4000-8000-000000000011")):
            with self.subTest(column=column, given=given):
                values = self.choose(f"SELECT count(*) FROM {table} WHERE {column} = :x", given)
                self.assertEqual((len(values.sources), values.nobody), (1, [value] if value else []))
                if value:
                    self.assertEqual(self.conn.run(f"SELECT count(*) FROM {table} WHERE {column} = '{value}'"), [[0]])
        self.assertEqual(self.choose("SELECT 1 WHERE CAST(:x AS json) IS NULL").sources, [])

    def test_values_of_the_model_that_the_gold_sql_does_not_know(self):
        """When it returns rows for one, it was read wrongly: a partition below a view shows the names of the day it was made."""
        self.assertEqual(self.choose("SELECT id FROM ITEMS WHERE class = :x", ["fine", "gone", None]).strange, ["gone"])
        self.assertEqual(self.choose("SELECT id FROM ITEMS WHERE price = :x", ["1.5", "9"]).strange, ["9"])
        self.assertEqual(self.choose("SELECT i.id FROM ITEMS i JOIN shop.class c ON c.code = i.class WHERE i.class = :x", ["never", "gone"]).strange, ["gone"])
        stale = self.choose("SELECT id FROM shop.stale WHERE class = :x", ["fine", "raw"])
        self.assertEqual((stale.places(), sorted(stale.strange)), ("shop.moved.class", ["fine", "raw"]))

    def test_a_name_for_the_rows_without_a_value(self):
        """An outer join gives a row of NULLs that stands in no table."""
        named = self.choose("SELECT id FROM ITEMS WHERE coalesce(class, 'none') = :x", ["fine"])
        joined = self.choose("SELECT i.id FROM ITEMS i LEFT JOIN shop.class c ON c.code = i.class WHERE coalesce(c.label, 'none') = :x", ["Fine", "Never"])
        self.assertEqual((sorted(named.missing), sorted(joined.missing)), (["none", "raw"], ["Raw", "none"]))

    def test_limits(self):
        sql = "SELECT i.id FROM ITEMS i JOIN shop.class c ON c.code = i.class WHERE i.class = :x"
        everything, one = self.choose(sql), self.choose(sql, max_cases=1)
        self.assertEqual((sorted(everything.missing), everything.lost), (["fine", "never", "raw"], 3))
        # A class that no item has cannot show a loss, so it comes last.
        self.assertEqual((everything.missing[2], len(one.missing), one.lost), ("never", 1, 3))
        cut = self.choose("SELECT id FROM ITEMS WHERE class = :x", max_rows=1)
        self.assertEqual((cut.lost, cut.more), (0, True))                                              # its first row is the NULL

    def test_the_values_are_read_with_a_plan_of_their_own(self):
        """A generic plan compares each value with every known one: 120,000 of them reached the time limit."""
        with db.read_only(self.conn, 60000):
            sources = model_values.sources_of(self.conn, "SELECT id FROM shop.\"Item list\" WHERE class = $1")
            self.assertEqual((len(sources), self.conn.run("SHOW plan_cache_mode")), (1, [["auto"]]))

    def test_the_time_limit(self):
        slow = "SELECT id FROM ITEMS WHERE CASE WHEN pg_sleep(0.4) IS NULL THEN '' ELSE class END = :x"
        self.assertEqual(self.choose(slow, timeout_ms=200).sources, [])
        self.assertEqual(sorted(self.choose(slow).missing), ["fine", "raw"])


if __name__ == "__main__":
    unittest.main()
