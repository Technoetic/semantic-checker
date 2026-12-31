"""model_values with PostgreSQL alone: what a gold statement compares its parameter with, read from the plan, and which of
these values the model lacks. Skipped without SXC_TEST_ADMIN_DSN."""
import types
import unittest
from unittest import mock

import pgfixture
from semantic_crosscheck import db, model_compare, model_values

SETUP = '''
CREATE SCHEMA shop; CREATE SCHEMA closed; CREATE TYPE shop.mood AS ENUM ('ok', 'bad', 'odd'); CREATE DOMAIN shop.code AS text;
CREATE DOMAIN shop.amount AS numeric(8,2);
CREATE TABLE shop."Item list" (id int, class text, "The ""class""" text, letters char(4), price numeric(8,2), open boolean, mood shop.mood,
                               code shop.code, day date, note json, tags text[]);
INSERT INTO shop."Item list" VALUES (1, 'raw', 'r"\\s', 'A', 1.50, true, 'ok', 'a', '2026-01-01', '{}', '{x}'),
                                    (2, 'fine', 'NULL', 'B', 2.00, false, 'bad', 'b', '2026-01-02', '{}', '{y}');
INSERT INTO shop."Item list" (id) VALUES (3);
CREATE FUNCTION shop.of_day(d date) RETURNS TABLE (id int) LANGUAGE sql STABLE AS 'SELECT i.id FROM shop."Item list" AS i WHERE i.day = d';
CREATE TABLE shop.class (code text, label text); INSERT INTO shop.class VALUES ('raw', 'Raw'), ('fine', 'Fine'), ('never', 'Never');
CREATE VIEW shop.fine AS SELECT class AS kind, id FROM shop."Item list" WHERE class <> 'raw';
CREATE VIEW shop.both AS SELECT class AS k FROM shop."Item list" UNION ALL SELECT code FROM shop.class;
CREATE VIEW shop.flagged AS SELECT class AS k, id FROM shop."Item list" UNION ALL SELECT code, 0 FROM shop.class;
CREATE TABLE shop.moved (id int, class text, was text) PARTITION BY RANGE (id);
CREATE TABLE shop.moved_1 PARTITION OF shop.moved FOR VALUES FROM (0) TO (9); INSERT INTO shop.moved VALUES (1, 'raw', 'r'), (2, 'fine', 'f');
CREATE VIEW shop.stale AS SELECT id, class FROM shop.moved;
ALTER TABLE shop.moved RENAME class TO old_class; ALTER TABLE shop.moved RENAME was TO class;
CREATE TABLE shop.more (id uuid, at interval, ip inet, n smallint, one boolean, clock time, zoned timetz, share real, seen timestamp, noon timestamp, said text);
INSERT INTO shop.more VALUES ('5c0de000-0000-4000-8000-000000000010', '1 day', '10.0.0.1', 7, true, '10:00', '10:00+09', 0.5, '2026-01-01', '2026-01-01 12:00', '2026-01-01 12:00');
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

    def choose(self, sql, given=(), max_cases=20, max_rows=50000, timeout_ms=60000, where=""):
        path = types.SimpleNamespace(name="a.sql", read_bytes=lambda: sql.replace("ITEMS", ITEMS).encode())
        cfg = types.SimpleNamespace(max_cases=max_cases, max_rows=max_rows, statement_timeout_ms=timeout_ms)
        gold = model_compare.GoldSql(path, types.SimpleNamespace(name="a", where=where), 1000)
        return model_values.choose(self.conn, cfg, gold.statement, "x", "items.x", list(given))

    def sources(self, sql):
        return [(source.table, source.expression) for source in self.choose(sql).sources]

    def test_extract_year_keeps_the_expression_and_the_observed_year(self):
        # PostgreSQL 13 prints EXTRACT as date_part with a cast. Check a single exact expression per server.
        sql = "SELECT id FROM ITEMS WHERE extract(year FROM day) = CAST(:x AS integer)"
        expression = ("date_part('year'::text, (sxc_row.day)::timestamp without time zone)"
                      if db.server_version_num(self.conn) // 10000 == 13 else "EXTRACT(year FROM sxc_row.day)")
        values = self.choose(sql)
        self.assertEqual([(s.table, s.expression) for s in values.sources], [(ITEMS, expression)])
        self.assertEqual((values.missing, values.lost, values.more), (["2026"], 1, False))
        self.assertEqual(self.choose(sql, ["2026"]).missing, [])

    def test_the_columns_that_a_statement_compares(self):
        for sql, found in (
                ("SELECT id FROM ITEMS WHERE class = :x", [CLASS]), ("SELECT id FROM ITEMS WHERE class = CAST(:x AS varchar)", [CLASS]),
                ("SELECT id FROM ITEMS WHERE date_part('year', day) = CAST(:x AS integer)",
                 [(ITEMS, "date_part('year'::text, (sxc_row.day)::timestamp without time zone)")]),
                ("SELECT id FROM ITEMS WHERE letters = CAST(:x AS varchar)", [(ITEMS, "sxc_row.letters")]),
                ("SELECT id FROM ITEMS AS a WHERE a.id > 0 AND (CAST(:x AS text) IS NULL OR a.class = :x) ORDER BY id LIMIT 5", [CLASS]),
                ("SELECT CAST(:x AS text) AS class, count(*) FROM ITEMS WHERE class = :x", [CLASS]),
                ("WITH q AS (SELECT id, class FROM ITEMS), p AS (SELECT CAST(:x AS text) AS c) SELECT q.id FROM q JOIN p ON p.c = q.class", [CLASS]),
                ("SELECT kind, count(*) FROM shop.fine GROUP BY kind HAVING kind = :x", [CLASS]),
                ("SELECT count(*) FILTER (WHERE class = :x) AS n FROM ITEMS", [CLASS]),
                ("SELECT i.id FROM ITEMS i JOIN shop.class c ON c.code = i.class WHERE i.class = :x", [CLASS, CODE]),
                ("SELECT id FROM ITEMS WHERE (:x, id) IN (SELECT code, 1 FROM shop.class)", [CODE]),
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
                          ":x IN (SELECT code FROM shop.class)", "((:x, id) IN (SELECT code, 1 FROM shop.class) OR open)",
                          # Casts after which two values are the same: no row has 'raw-2' or 1.4, and the statement returns rows for them.
                          "class = CAST(:x AS varchar(3))", "class = CAST(:x AS name)", "letters = CAST(:x AS char(1))", "price = CAST(CAST(:x AS numeric) AS numeric(8,0))",
                          "id = CAST(CAST(:x AS numeric) AS integer)", "day = CAST(CAST(:x AS timestamp) AS date)", "date_part('year', day) = CAST(:x AS bigint)",
                          # Here the type of the parameter does it, and the plan shows no cast.
                          "price = CAST(:x AS shop.amount)", "CAST(price AS money) = :x", "code = CAST(:x AS shop.code)"):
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

    def test_subplan_expressions_need_postgresql_17(self):
        """Earlier EXPLAIN output has no input expression for a SubPlan. Never infer a source from it."""
        visible = db.server_version_num(self.conn) >= 170000
        for sql, found in (
                ("SELECT :x AS k, id, class IN (SELECT code FROM shop.class) AS listed FROM ITEMS WHERE class = :x", [CLASS]),
                ("SELECT i.id, (SELECT sum(CASE WHEN i.open THEN s.day - i.day ELSE 0 END) FROM shop.orders s) AS n FROM ITEMS i WHERE i.class = :x", [CLASS]),
                ("SELECT i.id FROM ITEMS i WHERE (SELECT count(*) FROM shop.orders s WHERE s.state <> i.letters AND i.class = :x) > 0", [CLASS]),
                ("SELECT f.id FROM shop.flagged f WHERE (SELECT count(*) FROM shop.class s WHERE s.label <> f.k AND s.code = :x) > 0", [CODE]),
        ):
            with self.subTest(sql=sql):
                self.assertEqual(self.sources(sql), found if visible else [])

    def test_what_an_older_server_does_not_show(self):
        """Before version 17 the plan names a subquery in an expression, but not what is looked up in it: here it is the parameter."""
        hidden = ("SELECT count(*) FILTER (WHERE q.k IN (SELECT code FROM shop.class)) AS n FROM (SELECT CAST(:x AS text) AS k) AS q "
                  "LEFT JOIN ITEMS i ON i.class = q.k")
        flag = "SELECT :x AS k, id, class IN (SELECT code FROM shop.class) AS listed FROM ITEMS WHERE class = :x"
        joined = "SELECT id FROM ITEMS WHERE class = :x AND id IN (SELECT id FROM shop.moved)"
        actual = db.server_version_num(self.conn)
        visible = [CLASS] if actual >= 170000 else []
        for version, found in ((actual, ([], visible, [CLASS])), (160010, ([], [], [CLASS]))):
            with self.subTest(version=version), mock.patch.object(db, "server_version_num", return_value=version):
                self.assertEqual(tuple(map(self.sources, (hidden, flag, joined))), found)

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

    def test_a_type_that_drops_a_part_of_a_value(self):
        """PostgreSQL reads 2026-01-01 09:10 as the date 2026-01-01 and finds its rows. A model with such values can have lost
        another one of the same day, and no row of the database shows it."""
        days, moments = ["2026-01-01", "2026-01-02T00:00:00.000", "20260103"], ["2026-01-01 09:10", "2026-01-02"]
        for sql, whole, cut in (
                ("SELECT id FROM ITEMS WHERE day = CAST(:x AS date)", days, moments), ("SELECT id FROM ITEMS WHERE day = :x", days, moments),
                ("WITH q AS (SELECT CAST(:x AS date) AS d) SELECT i.id FROM ITEMS i JOIN q ON q.d = i.day", days, moments),
                ("SELECT id FROM shop.of_day(:x)", days, moments), ("SELECT id FROM shop.more WHERE seen = CAST(:x AS timestamptz)", moments, []),
                ("SELECT id FROM shop.more WHERE seen = CAST(:x AS timestamp)", moments, ["2026-01-01", "2026-01-01 00:00-11"]),
                ("SELECT id FROM shop.more WHERE clock = :x", ["10:00", "9:05:01.5"], ["10:00", "2026-01-01 10:00"]),
                ("SELECT id FROM shop.more WHERE clock = :x", ["10:00:00.000"], ["10:00+05"]),
                ("SELECT id FROM shop.more WHERE share = CAST(:x AS real)", ["1", "0.10", "1e3"], ["1", "1.00000001"]),
                ("SELECT id FROM ITEMS WHERE id = CAST(:x AS double precision)", ["1.00000001"], ["1.00000000000000000001"])):
            with self.subTest(sql=sql):
                self.assertEqual((len(self.choose(sql, whole).sources), self.choose(sql, cut).sources if cut else []), (1, []))
        # What PostgreSQL drops behind a day or rounds. The model that lost the afternoons knows 2026-01-01 AM alone.
        for kind, table, column, texts in (("date", "ITEMS", "day", ("AM", "Thu", "(AM)", "*", "+0")), ("timestamp", "shop.more", "seen", ("AM", "10:00:60", "24:00")),
                                           ("timestamptz", "shop.more", "seen", ("AM", "Thu", "10:00:00.1234567")), ("time", "shop.more", "clock", ("10:00:60",))):
            sql = f"SELECT id FROM {table} WHERE {column} = CAST(:x AS {kind})"
            for text in (text if kind == "time" else f"2026-01-01 {text}" for text in texts):
                with self.subTest(kind=kind, text=text):
                    self.assertEqual(self.conn.run(f"SELECT CAST('{text}' AS {kind}) IS NULL"), [[False]])          # PostgreSQL takes it
                    self.assertEqual(self.choose(sql, [text]).sources, [])

    def test_a_number_with_all_its_digits(self):
        """0.1 + 0.2 is 0.30000000000000004 as a text, and the gold SQL finds its row for this text only. The constant 1.0 / 12 needs
        all of its digits too, or 12 inches are less than a foot. The stage refuses a session that shows fewer digits."""
        number, feet = "id * CAST(0.1 AS double precision) + CAST(0.2 AS double precision)", "floor(id * 12 * CAST(1.0 / 12 AS double precision))"
        for left, kind, given, missing in (
                (number, "double precision", ["0.4", "0.5"], "0.30000000000000004"),
                (f"CAST({number} AS text) || ' mm'", "text", ["0.4 mm", "0.5 mm"], "0.30000000000000004 mm"),
                (f"CAST(CAST({number} AS text) AS double precision)", "double precision", ["0.4", "0.5"], "0.30000000000000004"),
                (f"CAST({number} AS numeric)", "numeric", ["0.4", "0.5"], "0.3"), (f"CAST({feet} AS integer)", "integer", ["2", "3"], "1")):
            sql = f"SELECT id FROM ITEMS WHERE {left} = CAST(:x AS {kind})"
            for digits in (1, 3):
                with self.subTest(sql=sql, digits=digits):
                    self.conn.run(f"SET extra_float_digits = {digits}")
                    values = self.choose(sql, given)
                    self.assertEqual((values.missing, len(values.sources)), ([missing], 1))
                    self.assertEqual(self.conn.run(sql.replace("ITEMS", ITEMS).replace(":x", f"'{missing}'")), [[1]])

    def test_the_zone_that_the_server_writes_behind_a_clock(self):
        """date_trunc makes a moment of a day. Its text ends with the zone of the server, which a date drops, and that loses nothing.
        Another zone does: 2026-01-02 00:00+00 is 09:00 in Seoul."""
        month, day = "SELECT id FROM ITEMS WHERE date_trunc('month', day) = CAST(:x AS date)", "SELECT id FROM ITEMS WHERE day = CAST(:x AS {})"
        for zone, own, other in (("UTC", "+00", "+09"), ("Asia/Seoul", "+09", "+00")):
            self.conn.run(f"SET TimeZone = '{zone}'")
            with self.subTest(zone=zone):
                self.assertEqual(self.choose(month, ["2026-02-01"]).missing, ["2026-01-01 00:00:00" + own])
                for kind in ("date", "timestamp"):
                    self.assertEqual(self.choose(day.format(kind), ["2026-01-02 00:00:00" + own]).missing, ["2026-01-01"])
                    self.assertEqual(self.choose(day.format(kind), ["2026-01-02 00:00:00" + other]).sources, [])
        self.assertEqual(len(self.choose(day.format("date"), ["1900-01-01 00:00:00+08:27:52"]).sources), 1)       # the time of Seoul before 1908

    def test_a_column_of_another_type_than_the_parameter(self):
        """The values of the model and those of the column are compared in the type of the column. As a date, the model's
        2026-01-01 09:10 is the day of the column, and this day would not be asked although the model does not have it."""
        days, moments = ["2026-01-01", "2026-01-02T00:00:00.000"], ["2026-01-01 09:10"]
        month = "SELECT id FROM ITEMS WHERE date_trunc('month', day) = CAST(:x AS date)"
        for sql, given, known in (
                ("SELECT id FROM ITEMS WHERE day = CAST(:x AS timestamp)", days, True), ("SELECT id FROM ITEMS WHERE day = CAST(:x AS timestamp)", moments, False),
                ("SELECT id FROM ITEMS WHERE day = CAST(:x AS timestamptz)", days, True), ("SELECT id FROM ITEMS WHERE day = CAST(:x AS timestamptz)", moments, False),
                (month, days, True), (month, moments, False), ("SELECT id FROM shop.more WHERE seen = CAST(:x AS date)", days, True),
                ("SELECT id FROM shop.more WHERE noon = CAST(:x AS date)", days, False),                 # the table has a time that the date drops
                ("SELECT id FROM shop.more WHERE said = CAST(CAST(:x AS date) AS text)", days, False),
                ("SELECT id FROM shop.more WHERE share = CAST(:x AS double precision)", ["0.5"], False), ("SELECT id FROM ITEMS WHERE price = CAST(:x AS real)", ["2"], False),
                ("SELECT id FROM shop.more WHERE n = CAST(:x AS bigint)", ["7"], True), ("SELECT id FROM ITEMS WHERE price = CAST(:x AS integer)", ["2"], True)):
            with self.subTest(sql=sql, given=given):
                self.assertEqual(bool(self.choose(sql, given).sources), known)
        self.assertEqual(self.choose("SELECT id FROM ITEMS WHERE day = CAST(:x AS timestamp)", days).missing, [])          # both days are known

    def test_a_condition_of_the_mapping_on_the_parameter(self):
        """`where` can leave the rows for a made-up value out because of this value, although the gold SQL has an answer for it."""
        prices = "SELECT CAST(:x AS text) AS k, c.label, coalesce(i.price, 1) AS n FROM shop.class c LEFT JOIN ITEMS i ON i.class = :x"
        self.assertEqual(self.choose(prices, ["fine"], where="label <> 'Raw'").nobody, ["sxc-nobody-10"])
        for sql in (prices, prices + " ORDER BY 2", prices.replace("coalesce(i.price, 1)", "max(i.price)") + " GROUP BY c.label"):
            for where in ("k IN (SELECT code FROM shop.class)", "k IN ('fine', 'raw')", "k = 'fine'", "k NOT LIKE 'sxc%'"):
                with self.subTest(sql=sql, where=where):
                    self.assertEqual(self.choose(sql, ["fine"], where=where).sources, [])

    def test_a_value_that_nobody_has(self):
        """The gold SQL is asked for it, so PostgreSQL has to take it, and no row may have it."""
        for table, column, given, value in (
                (ITEMS, "class", ["fine"], "sxc-nobody-10"), (ITEMS, "class", ["sxc-nobody-10"], "sxc-nobody-11"), (ITEMS, "letters", ["A"], "sxc-nobody-10"),
                (ITEMS, "price", ["1.5"], "-20010"), (ITEMS, "code", ["a"], "sxc-nobody-10"), (ITEMS, "day", [], "1000-01-10"), (ITEMS, "mood", ["ok"], "odd"),
                (ITEMS, "mood", ["ok", "odd"], None), (ITEMS, "open", [], None), ("shop.more", "one", [], "false"), ("shop.more", "n", [], "-20010"),
                ("shop.more", "ip", [], "203.0.113.10"), ("shop.more", "clock", [], "23:59:58.765410"),
                ("shop.more", "id", [], "5c0de000-0000-4000-8000-000000000011")):
            with self.subTest(column=column, given=given):
                values = self.choose(f"SELECT count(*) FROM {table} WHERE {column} = :x", given)
                self.assertEqual((len(values.sources), values.nobody), (1, [value] if value else []))
                if value:
                    self.assertEqual(self.conn.run(f"SELECT count(*) FROM {table} WHERE {column} = '{value}'"), [[0]])
        self.assertEqual(self.choose("SELECT 1 WHERE CAST(:x AS json) IS NULL").sources, [])
        for column in ("at", "zoned"):                         # 30 days are 1 month for =, and a time with a zone drops the day
            self.assertEqual(self.choose(f"SELECT id FROM shop.more WHERE {column} = :x").sources, [])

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
        statement = "SELECT id FROM shop.\"Item list\" WHERE class = $1"
        with db.read_only(self.conn, 60000), model_values._prepared(self.conn, statement) as name:
            sources = model_values.sources_of(self.conn, statement, name, "text")
            self.assertEqual((len(sources), self.conn.run("SHOW plan_cache_mode")), (1, [["auto"]]))

    def test_the_time_limit(self):
        slow = "SELECT id FROM ITEMS WHERE CASE WHEN pg_sleep(0.4) IS NULL THEN '' ELSE class END = :x"
        self.assertEqual(self.choose(slow, timeout_ms=200).sources, [])
        self.assertEqual(sorted(self.choose(slow).missing), ["fine", "raw"])


if __name__ == "__main__":
    unittest.main()
