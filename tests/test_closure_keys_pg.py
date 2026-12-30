"""Which key columns verify re-calculates a closure for, and what doctor and build say where it cannot.

PostgreSQL does not compare the trailing blanks of character(n), and a domain compares like the type under it. The
re-calculation compares in Python, so it has to take both the way PostgreSQL does, and it has to refuse what Python cannot
compare alike. Every case has its counterpart: a key type that is taken judges a wrong closure, and one that is refused
never passes and is announced before verify runs.
"""

import copy
import unittest

import pgfixture
from semantic_crosscheck import closure, closure_limits, closure_oracle, compare, config, db, shacl_check, shapes
from semantic_crosscheck.config import Entity, Gold, Hierarchy, Shape

LINES = [("A", "B", 2), ("B ", "C", 3), ("B", "C", 1)]      # 'B ' and 'B' are one key only where blanks do not count
ONE_KEY = {("A", "B"): 2, ("B", "C"): 4, ("A", "C"): 8}
TWO_KEYS = {("A", "B"): 2, ("B ", "C"): 3, ("B", "C"): 1, ("A", "C"): 2}


@unittest.skipUnless(pgfixture.available(), "set SXC_TEST_ADMIN_DSN to run integration tests")
class KeyTypesPgTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_closure_keys", "clean", owner="xc_keys_owner", check="xc_keys_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        cls.conn = cls.fx.check_conn()
        cls.addClassCleanup(cls.conn.close)
        cls.admin = pgfixture._admin(cls.fx.name)
        cls.addClassCleanup(cls.admin.close)
        for statement in ("CREATE DOMAIN sxc_demo.item_no AS text CHECK (VALUE ~ '^[A-Z]+ ?$')",
                          "CREATE DOMAIN sxc_demo.item_code AS character(4) NOT NULL",
                          "CREATE DOMAIN sxc_demo.spare_no AS sxc_demo.item_no CHECK (length(VALUE) < 9)",
                          "CREATE DOMAIN sxc_demo.item_id AS integer CHECK (VALUE > 0)",
                          "CREATE DOMAIN sxc_demo.weight AS double precision", "CREATE DOMAIN sxc_demo.amount AS numeric(9, 3)",
                          "CREATE TYPE sxc_demo.kind AS ENUM ('A', 'B', 'B ', 'C')",
                          "CREATE COLLATION sxc_demo.any_case (provider = icu, locale = 'und-u-ks-level2', deterministic = false)"):
            cls.admin.run(statement)

    def hierarchy(self, parent: str, child: str, lines=LINES, qty: str = "numeric"):
        """(configuration, hierarchy) of a table with these column types; its closure is built."""
        self.admin.run("DROP TABLE IF EXISTS sxc_demo.line CASCADE")
        self.admin.run(f"CREATE TABLE sxc_demo.line (parent {parent}, child {child}, qty {qty})")
        for p, c, q in lines:
            self.admin.run("INSERT INTO sxc_demo.line VALUES (:p, :c, :q)", p=p, c=c, q=q)
        self.admin.run(f'GRANT SELECT ON sxc_demo.line TO "{self.fx.check}"')
        return self.built("sxc_demo.line")

    def built(self, table: str):
        cfg = copy.deepcopy(config.load(pgfixture.DEMO_CONFIG))
        h = Hierarchy("tree", "line", "part", "parent", "child", "qty")
        cfg.entities["line"], cfg.hierarchies = Entity("line", table, ["parent", "child"]), {"tree": h}
        with db.write_tx(self.conn):
            checks, _statements = closure.build(self.conn, cfg, h)
        self.assertEqual([c[1] for c in checks], ["pass"] * len(checks))
        return cfg, h

    def nodes(self, cfg, kind: str, *keys: str) -> None:
        """The node entity gets a key of this type."""
        self.admin.run("DROP TABLE IF EXISTS sxc_demo.item CASCADE")
        self.admin.run(f"CREATE TABLE sxc_demo.item (nr {kind})")
        for key in keys:
            self.admin.run("INSERT INTO sxc_demo.item VALUES (:k)", k=key)
        self.admin.run(f'GRANT SELECT ON sxc_demo.item TO "{self.fx.check}"')
        cfg.entities["part"] = Entity("part", "sxc_demo.item", ["nr"])

    def lines_without_node(self, cfg) -> int:
        """Lines whose parent is no key of the node entity for PostgreSQL."""
        cfg.shapes = [Shape("parent_known", "line", "parent", "part")]
        return len(self.conn.run(shapes.violation_sql(cfg, cfg.shapes[0])))

    def closure(self) -> dict:
        rows = self.conn.run("SELECT CAST(ancestor AS text), CAST(descendant AS text), qty FROM sxc_out.tree_closure")
        return {(a, d): q for a, d, q in rows}

    def test_blanks_at_the_end_count_in_text_and_not_in_char(self):
        cases = {("character(3)", "character(3)"): ONE_KEY, ("character(3)", "character(5)"): ONE_KEY,
                 ("character(5)", "character(2)"): ONE_KEY, ("sxc_demo.item_code", "sxc_demo.item_code"): ONE_KEY,
                 ("sxc_demo.item_code", "character(3)"): ONE_KEY,
                 ("text", "text"): TWO_KEYS, ("character varying(3)", "character varying(9)"): TWO_KEYS,
                 ("sxc_demo.item_no", "sxc_demo.item_no"): TWO_KEYS, ("sxc_demo.item_no", "text"): TWO_KEYS,
                 ("sxc_demo.spare_no", "sxc_demo.item_no"): TWO_KEYS}
        for (parent, child), expected in cases.items():
            with self.subTest(parent=parent, child=child):
                cfg, h = self.hierarchy(parent, child)
                self.assertEqual(self.closure(), expected)
                status, detail = closure_oracle.run(self.conn, cfg, h)
                self.assertEqual((status, detail["expected_pairs"], detail.get("extra_pairs")), ("pass", len(expected), 0), detail)
                self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=True), ([], ""))

    def test_a_wrong_closure_over_such_keys_fails(self):
        for kind in ("character(3)", "sxc_demo.item_no", "sxc_demo.item_code"):
            damage = {"UPDATE sxc_out.tree_closure SET qty = qty + 1 WHERE ancestor = 'A' AND descendant = 'B'":
                      ("mismatched_columns", {"qty": 1}),
                      "DELETE FROM sxc_out.tree_closure WHERE ancestor = 'B' AND descendant = 'C'": ("missing_pairs", 1),
                      "INSERT INTO sxc_out.tree_closure SELECT 'B', 'A', 1, 1, 1, 1": ("extra_pairs", 1)}
            for statement, (name, wanted) in damage.items():
                with self.subTest(kind=kind, name=name):
                    cfg, h = self.hierarchy(kind, kind)
                    with db.write_tx(self.conn):
                        self.conn.run(statement)
                    status, detail = closure_oracle.run(self.conn, cfg, h)
                    self.assertEqual((status, detail[name]), ("fail", wanted), detail)

    def test_a_domain_over_a_number_is_a_number(self):
        cfg, h = self.hierarchy("sxc_demo.item_id", "sxc_demo.item_id", [(1, 2, 3), (2, 3, 5)])
        status, detail = closure_oracle.run(self.conn, cfg, h)
        self.assertEqual((status, detail["matched_pairs"]), ("pass", 3), detail)

    def refused(self, cfg, h) -> str:
        """The warning about a hierarchy that verify does not judge."""
        status, detail = closure_oracle.run(self.conn, cfg, h)
        self.assertEqual((status, detail), ("not_run", {"reason": "unsupported_key_type_or_collation"}))
        for built in (False, True):                                          # doctor and build say the same
            texts, step = closure_limits.ahead(self.conn, cfg, [h], built)
            self.assertEqual(len(texts), 1, texts)
            why, what = texts[0].removeprefix("hierarchies.tree: verify will end as NOT_RUN, because ").split(". ", 1)
            what = f"{what[0].lower()}{what[1:-1]}"
            self.assertEqual(step, f"for hierarchies.tree {what}")
        self.assertEqual(closure_limits.next_steps(self.conn, cfg, {"v3": (h, detail)}), {"v3": f"because {why}: {what}"})
        return texts[0]

    JOINED = (", do the same with the columns compared with them (the key of entities.part, by of its measures), and read the views "
              "in the gold SQL too.")

    def test_other_types_are_refused_and_named_before_verify(self):
        cases = {("text", "character varying(9)"):
                 "hierarchies.tree: verify will end as NOT_RUN, because parent of sxc_demo.line has the type text and child the type "
                 "character varying(9). Point [entities.line] to a view that casts both to the type of sxc_demo.part.part_id.",
                 ("sxc_demo.item_code", "sxc_demo.item_no"):
                 "hierarchies.tree: verify will end as NOT_RUN, because parent of sxc_demo.line has the type sxc_demo.item_code over "
                 "character(4) and child the type sxc_demo.item_no over text. Point [entities.line] to a view that casts both to "
                 "the type of sxc_demo.part.part_id.",
                 ("sxc_demo.kind", "sxc_demo.kind"):
                 "hierarchies.tree: verify will end as NOT_RUN, because parent and child of sxc_demo.line have the type sxc_demo.kind, "
                 f"which Python cannot compare as PostgreSQL does. Point [entities.line] to a view that casts both to text{self.JOINED}"}
        for (parent, child), said in cases.items():
            with self.subTest(parent=parent, child=child):
                self.assertEqual(self.refused(*self.hierarchy(parent, child)), said)

    def test_a_collation_that_takes_different_texts_for_equal_is_refused(self):
        kind = "text COLLATE sxc_demo.any_case"
        said = self.refused(*self.hierarchy(kind, kind))
        self.assertIn("because parent and child of sxc_demo.line have the type text with a collation that takes different texts "
                      'for equal. Point [entities.line] to a view that casts both to text in one spelling, for example '
                      f'lower(parent::text) COLLATE "C"{self.JOINED}', said)

    def test_citext_is_refused(self):
        if not self.admin.run("SELECT 1 FROM pg_available_extensions WHERE name = 'citext'"):
            self.skipTest("this server has no citext")
        self.admin.run("CREATE EXTENSION IF NOT EXISTS citext SCHEMA sxc_demo")
        said = self.refused(*self.hierarchy("sxc_demo.citext", "sxc_demo.citext"))
        self.assertIn(f"a view that casts both to text in one spelling, for example lower(parent::text){self.JOINED}", said)

    def test_a_node_key_of_a_refused_type_is_no_type_to_cast_to(self):
        """Both columns with the type of such a key are the next refusal, so the warning asks for text on every side at once."""
        plain, one_spelling = "", " in one spelling, for example lower(parent::text)"
        cases = {"sxc_demo.kind": plain, "double precision": plain, "text COLLATE sxc_demo.any_case": f'{one_spelling} COLLATE "C"'}
        if self.admin.run("SELECT 1 FROM pg_available_extensions WHERE name = 'citext'"):
            self.admin.run("CREATE EXTENSION IF NOT EXISTS citext SCHEMA sxc_demo")
            cases["sxc_demo.citext"] = one_spelling
        for kind, spelling in cases.items():
            with self.subTest(kind=kind):
                cfg, h = self.hierarchy("text", "character varying(9)")
                self.nodes(cfg, kind)
                reason = (" with a collation that takes different texts for equal" if "any_case" in kind
                          else ", which Python cannot compare as PostgreSQL does")
                self.assertEqual(self.refused(cfg, h),
                                 "hierarchies.tree: verify will end as NOT_RUN, because parent of sxc_demo.line has the type text, child "
                                 f"the type character varying(9) and sxc_demo.item.nr the type {kind.split(' COLLATE')[0]}{reason}. Point "
                                 f"[entities.line] to a view that casts both to text{spelling}{self.JOINED}")

    def test_the_view_that_the_warning_asks_for_is_judged(self):
        self.hierarchy("text", "character varying(9)")
        self.admin.run("CREATE VIEW sxc_demo.line_text AS SELECT CAST(parent AS text) AS parent, CAST(child AS text) AS child, qty "
                       "FROM sxc_demo.line")
        self.admin.run(f'GRANT SELECT ON sxc_demo.line_text TO "{self.fx.check}"')
        cfg, h = self.built("sxc_demo.line_text")
        status, detail = closure_oracle.run(self.conn, cfg, h)
        self.assertEqual((status, detail["matched_pairs"]), ("pass", len(TWO_KEYS)), detail)
        self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=True), ([], ""))

    def test_the_key_of_the_nodes_follows_a_cast_that_keeps_every_value(self):
        """An enum reads the same as text, and PostgreSQL still has no comparison for the two types."""
        self.hierarchy("sxc_demo.kind", "sxc_demo.kind")
        self.admin.run("CREATE VIEW sxc_demo.line_text AS SELECT CAST(parent AS text) AS parent, CAST(child AS text) AS child, qty "
                       "FROM sxc_demo.line")
        self.admin.run(f'GRANT SELECT ON sxc_demo.line_text TO "{self.fx.check}"')
        cfg, h = self.built("sxc_demo.line_text")
        self.nodes(cfg, "sxc_demo.kind", "A", "B", "B ", "C")
        with self.assertRaises(compare.expected_errors()) as e:
            self.lines_without_node(cfg)
        self.assertEqual(shapes.sqlstate(e.exception), "42883")
        self.admin.run("CREATE VIEW sxc_demo.item_text AS SELECT CAST(nr AS text) AS nr FROM sxc_demo.item")
        self.admin.run(f'GRANT SELECT ON sxc_demo.item_text TO "{self.fx.check}"')
        cfg.entities["part"].table = "sxc_demo.item_text"
        self.assertEqual(self.lines_without_node(cfg), 0)
        self.assertEqual(closure_oracle.run(self.conn, cfg, h)[0], "pass")

    def test_reason_reads_the_blanks_that_postgresql_does_not_compare(self):
        """The key 'A' is found for the line 'A  ' in SQL and not in RDF, unless both columns have one type and length."""
        cases = {("character(3)", "character(3)"): 0, ("sxc_demo.item_code", "character(4)"): 0, ("character varying(3)", "text"): 0,
                 ("character(3)", "character(5)"): 3, ("character(3)", "character varying(3)"): 3, ("text", "character(3)"): 3}
        for (line, node), apart in cases.items():
            with self.subTest(line=line, node=node):
                cfg, _h = self.hierarchy(line, line, [("A", "B", 2), ("B", "C", 1), ("A", "C", 1)])
                self.nodes(cfg, node, "A", "B", "C")
                self.assertEqual(self.lines_without_node(cfg), 0)
                found = shacl_check.run(self.conn, cfg, shapes.shapes_ttl(cfg)[0])["parent_known"]["shacl_keys"]
                self.assertEqual(len(found), apart)

    def test_a_cast_to_text_in_gold_sql_drops_the_blanks_that_cube_returns(self):
        self.hierarchy("character(3)", "character(3)", [("A", "B", 2), ("B", "C", 1), ("CCC", "DDD", 1)])
        gold = Gold("lines", "", ["parent", "child"])
        plain, cast = ([{"parent": p, "child": c} for p, c in self.conn.run(f"SELECT parent{to}, child{to} FROM sxc_demo.line")]
                       for to in ("", "::text"))
        self.assertTrue(compare.compare_rows(gold, plain, plain)["pass"])
        got = compare.compare_rows(gold, cast, plain)
        self.assertEqual((got["matched_rows"], got["missing_in_cube"], got["extra_in_cube"]), (1, 2, 2))

    def test_a_quantity_in_floating_point_is_named_before_verify(self):
        cases = {"real": "real", "double precision": "double precision", "sxc_demo.weight": "sxc_demo.weight over double precision"}
        for qty, named in cases.items():
            cfg, h = self.hierarchy("text", "text", qty=qty)
            what = "point [entities.line] to a view that casts qty to numeric, and read the view in the gold SQL too"
            for built in (False, True):                                      # doctor and build say the same
                with self.subTest(qty=qty, built=built):
                    self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built), ([
                        "hierarchies.tree: verify will end as NOT_RUN, because qty of sxc_demo.line has the type "
                        f"{named}, whose sums have no exact value. P{what[1:]}."], f"for hierarchies.tree {what}"))
            self.assertEqual(closure_oracle.run(self.conn, cfg, h)[1]["reason"], "unsupported_quantity")
            self.admin.run("CREATE VIEW sxc_demo.line_exact AS SELECT parent, child, CAST(qty AS numeric) AS qty FROM sxc_demo.line")
            self.admin.run(f'GRANT SELECT ON sxc_demo.line_exact TO "{self.fx.check}"')
            cfg, h = self.built("sxc_demo.line_exact")
            self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=True), ([], ""), qty)
            self.assertEqual(closure_oracle.run(self.conn, cfg, h)[0], "pass", qty)

    def test_a_quantity_with_exact_sums_is_not_named(self):
        for qty in ("numeric", "numeric(9, 3)", "smallint", "integer", "bigint", "sxc_demo.amount", "sxc_demo.item_id"):
            with self.subTest(qty=qty):
                cfg, h = self.hierarchy("text", "text", qty=qty)
                self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=True), ([], ""))
                self.assertEqual(closure_oracle.run(self.conn, cfg, h)[0], "pass")
        h.quantity = ""                                                       # every line counts as 1
        self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=True), ([], ""))
        cfg, h = self.hierarchy("text", "text", [("A", "B", "NaN")])          # a value, which only verify sees
        self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=True), ([], ""))
        self.assertEqual(closure_oracle.run(self.conn, cfg, h)[1]["reason"], "unsupported_quantity")

    def test_a_missing_column_is_left_to_build(self):
        cfg, h = self.hierarchy("text", "text")
        h.child = "no_such_column"
        self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=False), ([], ""))
        self.assertEqual(closure_oracle.run(self.conn, cfg, h)[1], {"reason": "unsupported_key_type_or_collation"})
        h.child, h.quantity = "child", "no_such_column"
        self.assertEqual(closure_limits.ahead(self.conn, cfg, [h], built=False), ([], ""))


if __name__ == "__main__":
    unittest.main()
