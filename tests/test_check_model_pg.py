"""Stage check-model with PostgreSQL and Cube: examples/check-model passes, planted mistakes are named, nothing passes that
was not compared. Skipped without SXC_TEST_ADMIN_DSN, node or the installed Cube adapter."""
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import tempfile
import unittest

import pgfixture
import sxc
from semantic_crosscheck import cube_run, model_config
from semantic_crosscheck.result import load_result

EXAMPLE = pgfixture.ROOT / "examples" / "check-model"
ENABLED = pgfixture.available() and shutil.which("node") and cube_run.installed(cube_run.cube_home())


@unittest.skipUnless(ENABLED, "needs SXC_TEST_ADMIN_DSN, node and the installed Cube adapter")
class CheckModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        saved = {name: os.environ.get(name) for name in ("SXC_PG_DSN", "SXC_PG_OWNER_DSN")}

        def restore():
            for name, value in saved.items():
                os.environ.pop(name, None) if value is None else os.environ.__setitem__(name, value)

        cls.addClassCleanup(restore)
        cls.fixture = pgfixture.PgFixture("sxc_check_model_test").setup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve() / "example"
        shutil.copytree(EXAMPLE, self.root, ignore=shutil.ignore_patterns(".sxc"))
        self.config = self.root / "cube-check.toml"
        self.out = self.root / ".sxc"

    def change(self, name, old, new):
        path = self.root / name
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, old)
        path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")

    def run_stage(self, *args):
        """(exit code, {check id: (status, detail)}, console text)"""
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sxc.main(["check-model", *args])
        self.result = load_result(self.out, "check-model")
        checks = {c["id"]: (c["status"], c["detail"]) for c in self.result["checks"]} if self.result else {}
        return code, checks, text.getvalue()

    def test_fixture_loads_all_valid_orders_on_this_server(self):
        self.assertEqual(self.fixture.loaded["sales_order"], len(self.fixture.data["orders"]))
        self.assertEqual(self.fixture.loaded["sales_order_skipped"], len(self.fixture.data["malformed"]))

    def test_the_example_passes_and_says_what_it_leaves_open(self):
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 0, text)
        self.assertEqual({status for status, _ in checks.values()}, {"pass"})
        self.assertLessEqual({"model:compile", "model:members", "model:key:stock", "model:join:parts.stock", "model:values",
                              "gold:01_on_hand_by_part", "gold:02_firm_open_by_month", "model:coverage",
                              "model:unchanged"}, set(checks))
        self.assertGreater(checks["gold:01_on_hand_by_part"][1]["cases"], 1)
        open_points = "\n".join(self.result["not_proven"])
        self.assertIn("measures were never compared: parts.part_count", open_points)
        self.assertNotIn("not every value", open_points)            # all of them were asked, and the table has no other
        self.assertIn("security context", open_points)
        self.assertEqual(sorted(path.name for path in (self.out / "check-model").iterdir()),
                         [".sxc-check-model", "result.json", "server.log", "summary.md"])
        summary = (self.out / "check-model" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("| 01_on_hand_by_part | pass |", summary)
        self.assertNotIn(str(self.root), summary + json.dumps(self.result))

    def test_strict_example_names_the_uncovered_measure(self):
        code, checks, text = self.run_stage("--config", str(self.config), "--fail-on-uncovered")
        self.assertEqual(code, 1, text)
        status, detail = checks["model:uncovered"]
        self.assertEqual((status, detail["measures"], detail["files"]), ("fail", ["parts.part_count"], []))
        self.assertIn("parts.part_count", text)
        summary = (self.out / "check-model" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("FAIL model:uncovered", summary)
        self.assertIn("parts.part_count", summary)

    def test_the_front_page_shows_what_a_wrong_filter_prints(self):
        """The failing run in README.md: the mistake it describes, made in a copy of the example, prints the shown block. The
        lines about what is not proven are left out there, and paths are written with `...` and `/`."""
        readme = (pgfixture.ROOT / "README.md").read_text(encoding="utf-8")
        self.change("model/parts.yml", *re.search(r"필터 `([^`]+)`를 `([^`]+)`으로 잘못 고치면", readme).groups())
        code, _, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 1, text)
        first, *rest = text.rstrip("\n").split("\n")
        head, path = first.split("  -> ", 1)
        path = path.replace(str(self.root), ".../examples/check-model").replace("\\", "/")
        printed = [f"{head}  -> {path}", *(line for line in rest if not line.startswith("NOT PROVEN"))]
        self.assertEqual(readme.split("```text\n[sxc check-model] ", 1)[1].split("\n```", 1)[0],
                         "\n".join(printed).removeprefix("[sxc check-model] "))

    def test_every_planted_mistake_is_named(self):
        self.change("model/parts.yml", "IN ('MAIN', 'SUB')", "IN ('MAIN')")
        self.change("model/parts.yml", "\"{CUBE}.part_id || '|' || {CUBE}.location_id\"", "part_id")
        self.change("model/parts.yml", "relationship: one_to_many\n        sql: \"{CUBE.part_id} = {orders.part_id}\"",
                    "relationship: one_to_one\n        sql: \"{CUBE.part_id} = {orders.part_id}\"")
        self.change("model/orders.js", "type: `count_distinct`", "type: `count`")
        self.change("model/orders.js", "    ordered_parts:", "    gone: { sql: `no_such_column`, type: `sum` },\n    ordered_parts:")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 1, text)
        failed = {name for name, (status, _) in checks.items() if status != "pass"}
        self.assertEqual(failed, {"model:members", "model:key:stock", "model:join:parts.orders", "gold:01_on_hand_by_part",
                                  "gold:02_firm_open_by_month"}, text)
        self.assertGreater(checks["model:key:stock"][1]["repeated_keys"], 0)
        self.assertEqual(checks["model:join:parts.orders"][1]["relationship"], "one_to_one")
        self.assertIn("orders.gone (orders.js:17) [42703]", text)
        self.assertIn("on_hand <- part_overview.on_hand -> stock.on_hand (parts.yml:45)", text)
        self.assertIn("Cube is lower in all of them", text)
        self.assertIn("parts <- orders.ordered_parts (orders.js:18)", text)
        self.assertNotIn("firm_open <-", text)              # the right measure beside the wrong one is not accused
        for value in ("PNL-", "RAW-", "SO-0"):
            self.assertNotIn(value, text + json.dumps(self.result))

    def test_a_time_dimension_is_checked_as_a_period_too(self):
        """Cube writes ::timestamptz behind the expression when a query asks for months, which breaks one without brackets."""
        before = "`${CUBE}.due_date::timestamp`"
        for sql, state in (("`${CUBE}.due_date::timestamp AT TIME ZONE 'UTC'`", "22007"), ("`${CUBE}.due`", "42703")):
            self.change("model/orders.js", before, sql)
            before = sql
            code, checks, text = self.run_stage("--config", str(self.config))
            self.assertEqual((code, checks["model:members"][0], checks["gold:02_firm_open_by_month"][0]), (1, "fail", "error"), text)
            self.assertIn(f"orders.due_date (orders.js:8) [{state}]", text)
            for words in ("(only when it is asked by month; its SQL alone is accepted)",
                          "next: model:members: put the SQL of orders.due_date into brackets when it ends in AT TIME ZONE"):
                self.assertEqual(words in text, state == "22007", text)
            self.assertEqual("next: model:members: compare the SQL of these members" in text, state == "42703", text)
            self.assertIn("next: gold:02_firm_open_by_month: Cube could not answer; look first at the members that", text)
        for sql in ("`(${CUBE}.due_date::timestamp AT TIME ZONE 'UTC')`", "`due_date`"):
            self.change("model/orders.js", before, sql)
            before = sql
            code, checks, text = self.run_stage("--config", str(self.config), "--structure-only")
            self.assertEqual((code, checks["model:members"][0]), (0, "pass"), text)

    def test_an_error_of_cube_does_not_send_to_members_that_are_right(self):
        """The column stands alone in every member and is ambiguous in the join of the query."""
        (self.root / "model" / "views.yml").unlink()
        self.change("model/parts.yml", "THEN {CUBE}.qty END", "AND part_id > '' THEN {CUBE}.qty END")
        text = self.config.read_text(encoding="utf-8")
        text = text.replace("part_overview.on_hand", "stock.on_hand").replace("part_overview.", "parts.")
        self.config.write_text(text, encoding="utf-8", newline="\n")
        _, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((checks["model:members"][0], checks["gold:01_on_hand_by_part"][0]), ("pass", "error"), text)
        self.assertIn("next: gold:01_on_hand_by_part: Cube could not answer; rerun with SXC_CUBE_DEBUG=1", text)

    def test_null_keys_are_counted_and_a_rollup_does_not_get_in_the_way(self):
        self.change("model/parts.yml", "    sql_table: sxc_demo.stock\n", "    sql: SELECT NULLIF(part_id, (SELECT min(part_id) "
                    "FROM sxc_demo.stock)) AS part_id, location_id, qty FROM sxc_demo.stock\n")
        self.change("model/orders.js", "  measures: {", "  pre_aggregations: { main: { measures: [CUBE.firm_open], "
                    "time_dimension: CUBE.due_date, granularity: `month` } },\n\n  measures: {")
        _, checks, text = self.run_stage("--config", str(self.config))
        self.assertGreater(checks["model:key:stock"][1]["null_key_rows"], 0)
        self.assertEqual(checks["gold:02_firm_open_by_month"][0], "pass", text)
        self.assertIn("1 pre-aggregations are not checked", text)

    def test_structure_only_needs_no_mapping_and_says_that_no_number_was_compared(self):
        code, checks, text = self.run_stage("--model", str(self.root / "model"), "--out", str(self.out), "--structure-only")
        self.assertEqual(code, 0, text)
        self.assertNotIn("model:coverage", checks)
        self.assertIn("no number was compared", text)

    def test_structure_only_does_not_read_the_entries_of_a_mapping(self):
        self.change("cube-check.toml", "part_overview.on_hand", "part_overview.onhand")
        self.change("cube-check.toml", "[gold.02_firm_open_by_month]", "[gold.02_gone]")
        self.assertEqual(self.run_stage("--config", str(self.config))[0], 2)
        code, checks, text = self.run_stage("--config", str(self.config), "--structure-only")
        self.assertEqual((code, checks["model:join:parts.stock"][0]), (0, "pass"), text)

    def test_an_empty_table_does_not_make_a_join_wrong(self):
        self.change("model/orders.js", "sql_table: `sxc_demo.sales_order`", "sql: `SELECT * FROM sxc_demo.sales_order WHERE false`")
        self.change("model/parts.yml", "\"{CUBE.part_id} = {stock.part_id}\"", "\"{CUBE.part_id} = {stock.location}\"")
        self.change("cube-check.toml", "{ part_id = \"part_overview.part_id\", on_hand = \"part_overview.on_hand\" }",
                    "{ part_id = \"parts.part_id\", on_hand = \"orders.firm_open\" }")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 1, text)
        self.assertIn("joins that connect no rows, so their relationship was not tested: parts.stock, parts.orders", text)
        self.assertEqual(checks["gold:01_on_hand_by_part"][1]["joins"], ["parts.orders"])
        self.assertNotIn("connects no rows at all", text)
        self.change("cube-check.toml", "orders.firm_open\" }\nfilter", "stock.on_hand\" }\nfilter")
        self.assertIn("correct the condition of the join parts.stock, which connects no rows at all",
                      self.run_stage("--config", str(self.config))[2])

    def test_the_joins_of_a_view_are_those_of_its_join_path(self):
        """Two ways lead from parts to stock. The view goes the longer one, so the direct join is in no query."""
        first = "gold:01_on_hand_by_part"
        self.change("model/parts.yml", "    joins:\n", "    joins:\n      - name: links\n        relationship: one_to_one\n"
                    "        sql: \"{CUBE.part_id} = {links.part_id}\"\n")
        (self.root / "model" / "links.yml").write_text("""cubes:
  - name: links
    sql: SELECT part_id FROM sxc_demo.part
    joins:
      - name: stock
        relationship: one_to_many
        sql: "{CUBE}.part_id = {stock.part_id}"
    dimensions:
      - {name: part_id, sql: part_id, type: string, primary_key: true, public: true}
""", encoding="utf-8")
        self.change("model/parts.yml", "\"{CUBE.part_id} = {stock.part_id}\"", "\"{CUBE.part_id} = {stock.location}\"")
        self.change("model/parts.yml", "IN ('MAIN', 'SUB')", "IN ('MAIN')")
        self.change("model/views.yml", "join_path: parts.stock", "join_path: parts.links.stock")
        _, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual(checks[first][1]["joins"], ["links.stock", "parts.links"], text)
        self.assertIn("joins in this query: links.stock, parts.links (join_path in views.yml)\n", text)
        self.assertNotIn("connects no rows at all", text)              # parts.stock connects none and is not in the query
        self.change("model/links.yml", "{stock.part_id}", "{stock.location}")
        self.assertIn("correct the condition of the join links.stock, which connects no rows at all",
                      self.run_stage("--config", str(self.config))[2])
        self.change("model/views.yml", "join_path: parts.links.stock", "join_path: parts.stock")
        _, checks, text = self.run_stage("--config", str(self.config))
        self.assertIn("joins in this query: parts.stock\n", text)
        self.assertEqual(checks[first][1]["joins_without_rows"], ["parts.stock"])

    def map_a_measure_that_reads_another_cube(self, cube):
        """Gold file 1 against a measure of parts whose filter brings the join to stock, asked through `cube`."""
        self.change("model/parts.yml", "        type: count\n\n  - name: stock", "        type: count\n      - name: main_parts\n"
                    "        sql: part_id\n        type: count_distinct\n        filters:\n"
                    "          - sql: \"{stock.location} = 'MAIN'\"\n\n  - name: stock")
        self.change("model/views.yml", "[part_id, part_class]", "[part_id, part_class, main_parts]")
        self.change("cube-check.toml", 'part_id = "part_overview.part_id", on_hand = "part_overview.on_hand"',
                    f'part_id = "{cube}.part_id", on_hand = "{cube}.main_parts"')
        self.change("cube-check.toml", "part_overview.part_class", f"{cube}.part_class")

    def test_a_join_that_only_the_sql_of_a_member_brings_is_not_named(self):
        """The guide says so; without that sentence the missing line reads as "no join"."""
        self.map_a_measure_that_reads_another_cube("parts")
        _, checks, text = self.run_stage("--config", str(self.config))
        status, detail = checks["gold:01_on_hand_by_part"]
        self.assertEqual((status, detail["joins"]), ("fail", []), text)
        self.assertNotIn("joins in this query", text)
        self.assertIn("that only the SQL of a cube's member brings", (pgfixture.ROOT / "docs" / "check-model.md").read_text(encoding="utf-8"))

    def test_a_join_of_the_sql_of_a_view_member_is_not_told_as_its_join_path(self):
        self.map_a_measure_that_reads_another_cube("part_overview")
        _, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual(checks["gold:01_on_hand_by_part"][1]["joins"], ["parts.stock"], text)
        self.assertIn("joins in this query: parts.stock\n", text)

    def test_without_a_mapping_there_is_no_pass(self):
        code, checks, _ = self.run_stage("--model", str(self.root / "model"), "--gold", str(self.root / "reports"),
                                         "--out", str(self.out))
        self.assertEqual(code, 1)
        self.assertEqual(checks["model:coverage"], ("not_run", {"reason": "nothing_compared"}))
        self.assertEqual(self.result["status"], "not_run")

    def test_agreement_on_nothing_is_no_pass(self):
        self.change("cube-check.toml", "cases = [{ year = 2026 }]", "cases = [{ year = 1901 }]")
        code, checks, _ = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:02_firm_open_by_month"][0], checks["model:values"][0]), (1, "pass", "not_run"))
        self.assertEqual(checks["model:values"][1]["columns"], ["02_firm_open_by_month.firm_open", "02_firm_open_by_month.parts"])

    def server_zone(self, name):
        """New sessions of the test database work in this time zone, as on a server that does not run in UTC."""
        def run(sql):
            admin = pgfixture._admin()
            try:
                admin.run(sql)
            finally:
                admin.close()
        run(f"ALTER DATABASE {self.fixture.name} SET timezone TO '{name}'")
        self.addCleanup(run, f"ALTER DATABASE {self.fixture.name} RESET timezone")

    def test_date_trunc_of_a_date_column_on_a_server_with_its_own_time_zone(self):
        self.change("reports/02_firm_open_by_month.sql", "to_char(due_date, 'YYYY-MM')", "date_trunc('month', due_date)")
        self.change("model/orders.js", "`${CUBE}.due_date::timestamp`", "`due_date`")
        self.change("cube-check.toml", "null_is_zero = true ", "timezone = \"UTC\"\nnull_is_zero = true ")
        for zone in ("Asia/Seoul", "Europe/London", "America/New_York"):    # London differs from UTC in summer only
            with self.subTest(zone=zone):
                self.server_zone(zone)
                code, checks, text = self.run_stage("--config", str(self.config))
                self.assertEqual((code, checks["gold:02_firm_open_by_month"][0]), (0, "pass"), text)
                self.assertGreater(checks["gold:02_firm_open_by_month"][1]["rows"], 1)
        # A model that shifts the day still fails.
        self.change("model/orders.js", "`due_date`", "`due_date - 20`")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:02_firm_open_by_month"][0]), (1, "fail"), text)

    def test_where_leaves_rows_out_on_both_sides(self):
        self.change("cube-check.toml", "cases = [{ year = 2026 }]", "cases = [{ year = 2026 }]\nwhere = \"month >= :least\"")
        self.change("cube-check.toml", "{ year = 2026 }", "{ year = 2026, least = \"2026-10\" }")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:02_firm_open_by_month"][0]), (0, "pass"), text)
        self.assertGreater(checks["gold:02_firm_open_by_month"][1]["gold_rows_left_out_by_where"], 0)
        self.assertIn("02_firm_open_by_month (", "".join(p for p in self.result["not_proven"] if p.startswith("where left")))

    def test_a_case_that_compares_nothing_is_disclosed(self):
        self.change("cube-check.toml", "cases = [{ year = 2026 }]", "cases = [{ year = 2026 }, { year = 2062 }]")
        code, _, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 0, text)
        line = next(p for p in self.result["not_proven"] if "nothing was compared" in p)
        self.assertIn("02_firm_open_by_month: in 1 of 2 cases", line)
        self.assertIn("(case 2: check the spelling", line)
        summary = (self.out / "check-model" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("| 02_firm_open_by_month | pass | 2 | 0 | 1 |", summary)

    def lose(self, condition):
        self.change("model/parts.yml", "    sql_table: sxc_demo.part\n", f"    sql: \"SELECT * FROM sxc_demo.part WHERE {condition}\"\n")

    def test_a_model_that_lost_a_whole_class_fails(self):
        """The model does not know the class any more, so its value has to come from the gold SQL."""
        for condition, lost in (("part_class <> 'raw'", 1), ("part_class IN ('product')", 3), ("false", 4)):
            with self.subTest(condition=condition):
                self.setUp()
                self.lose(condition)
                code, checks, text = self.run_stage("--config", str(self.config))
                status, detail = checks["gold:01_on_hand_by_part"]
                self.assertEqual((code, status, detail["cases"], detail["failed"], detail["values_that_the_model_lost"]), (1, "fail", 4, lost, lost), text)
                self.assertEqual(self.result["next_safe_action"],
                                 "gold:01_on_hand_by_part: the model leaves rows out or gives these values another form, or 01_on_hand_by_part.sql or its "
                                 "filter in the mapping is wrong; compare the sql or sql_table of the cube parts (parts.yml), the join parts.stock and the "
                                 "dimension part_overview.part_class with 01_on_hand_by_part.sql")
                self.assertIn(f"the model has no row for {lost} of the values in sxc_demo.part.part_class, with which "
                              "01_on_hand_by_part.sql compares :part_class, and the file returns rows for them", text)
                self.assertNotIn("raw", text + json.dumps(self.result))              # a value of a row
        # A condition that leaves no row out changes nothing, and a second mistake keeps its own advice.
        self.setUp()
        self.lose("part_class IS NOT NULL")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, len(checks), {status for status, _ in checks.values()}), (0, 12, {"pass"}), text)
        self.setUp()
        self.lose("part_class <> 'raw'")
        self.change("model/parts.yml", "IN ('MAIN', 'SUB')", "IN ('MAIN')")
        self.run_stage("--config", str(self.config))
        self.assertIn("with 01_on_hand_by_part.sql; then compare the definition of part_overview.part_id, part_overview.on_hand",
                      self.result["next_safe_action"])

    def test_a_model_that_reads_something_else_than_the_gold_sql_fails(self):
        """What such a model reads lacks the class as well: a copy that was made too early, a class table, one partition."""
        admin = pgfixture._admin(self.fixture.name)
        self.addCleanup(admin.close)
        self.addCleanup(admin.run, "DROP SCHEMA IF EXISTS other CASCADE")
        admin.run(f"""CREATE SCHEMA other; CREATE TABLE other.early AS SELECT * FROM sxc_demo.part WHERE part_class <> 'raw';
            CREATE TABLE other.class AS SELECT DISTINCT part_class FROM other.early;
            CREATE TABLE other.part (LIKE sxc_demo.part) PARTITION BY LIST (part_class);
            CREATE TABLE other.part_made PARTITION OF other.part DEFAULT; CREATE TABLE other.part_raw PARTITION OF other.part FOR VALUES IN ('raw');
            INSERT INTO other.part SELECT * FROM sxc_demo.part;
            GRANT USAGE ON SCHEMA other TO "{self.fixture.check}"; GRANT SELECT ON ALL TABLES IN SCHEMA other TO "{self.fixture.check}" """)
        joined = "SELECT p.part_id, c.part_class FROM sxc_demo.part AS p JOIN other.class AS c ON c.part_class = p.part_class"
        for source, table in (("sql_table: other.early", "sxc_demo.part"), ("sql_table: other.part_made", "other.part"),
                              (f'sql: "{joined}"', "sxc_demo.part"),
                              ("sql: \"SELECT part_id, nullif(part_class, 'raw') AS part_class FROM sxc_demo.part\"", "sxc_demo.part")):
            with self.subTest(source=source):
                self.setUp()
                self.change("model/parts.yml", "    sql_table: sxc_demo.part\n", f"    {source}\n")
                self.change("reports/01_on_hand_by_part.sql", "FROM sxc_demo.part AS p", f"FROM {table} AS p")
                code, checks, text = self.run_stage("--config", str(self.config))
                status, detail = checks["gold:01_on_hand_by_part"]
                self.assertEqual((code, status, detail["failed"], detail["values_that_the_model_lost"]), (1, "fail", 1, 1), text)
                self.assertIn(f"the model has no row for 1 of the values in {table}.part_class, with which", text)

    def test_a_value_that_the_gold_sql_cannot_take_is_told_as_such(self):
        self.lose("part_class <> 'raw'")
        self.change("reports/01_on_hand_by_part.sql", "= :part_class", "= :part_class AND 1 / CASE p.part_class WHEN 'raw' THEN 0 ELSE 1 END = 1")
        code, checks, text = self.run_stage("--config", str(self.config))
        status, detail = checks["gold:01_on_hand_by_part"]
        self.assertEqual((code, status, detail["sqlstate"], detail["value_from"]), (1, "error", "22012", "sxc_demo.part.part_class"), text)
        self.assertTrue(self.result["next_safe_action"].startswith("gold:01_on_hand_by_part: write the values into cases"), text)

    def test_values_that_only_the_model_could_give_are_no_pass(self):
        self.change("reports/01_on_hand_by_part.sql", "= :part_class", "LIKE :part_class")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, self.result["status"], checks["gold:01_on_hand_by_part"][0], checks["model:cases"]),
                         (1, "not_run", "pass", ("not_run", {"reason": "values_not_known", "message":
                          "only the model could give the values of 01_on_hand_by_part (:part_class, 4 of 4 values of part_overview.part_class)"})), text)
        self.assertTrue(self.result["next_safe_action"].startswith("model:cases: write the values into cases"), text)
        self.change("cube-check.toml", "= \":part_class\" }\n", "= \":part_class\" }\ncases = [{ part_class = \"raw\" }]\n")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, "model:cases" in checks), (0, False), text)
        # The parameter as a part of a union: the plan names the first part, so the class that the model lost is not told.
        self.setUp()
        self.lose("part_class <> 'raw'")
        self.change("reports/01_on_hand_by_part.sql", "= :part_class",
                    "IN (SELECT part_class FROM sxc_demo.part WHERE part_id = :part_class UNION ALL SELECT :part_class)")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:01_on_hand_by_part"][0], checks["model:cases"][0]), (1, "pass", "not_run"), text)
        self.assertIn("could not be read", self.result["next_safe_action"])

    def add_a_price_list(self, gold, lost="", cases="", code="code"):
        """A third gold file and its cube: what each customer pays. Only one of them has a price of its own."""
        self.setUp()
        (self.root / "reports" / "03_prices.sql").write_text(gold, encoding="utf-8")
        (self.root / "model" / "prices.yml").write_text(f"""cubes:
  - name: prices
    sql: >
      SELECT c.id AS customer, l.part, coalesce(a.price, l.price) AS price, a.price AS agreed, CASE WHEN a.price IS NULL THEN '00' ELSE '14' END AS code
      FROM price.customer AS c CROSS JOIN price.list AS l
      LEFT JOIN price.agreed AS a ON a.customer = c.id AND a.part = l.part {lost}
    dimensions:
      - {{name: id, sql: "customer || part", type: string, primary_key: true}}
      - {{name: customer, sql: customer, type: string}}
      - {{name: part, sql: part, type: string}}
    measures:
      - {{name: price, sql: price, type: sum}}
      - {{name: agreed, sql: agreed, type: count}}
      - {{name: code, sql: "max({{CUBE}}.code)", type: string}}
      - {{name: top, sql: code, type: max}}
""", encoding="utf-8")
        columns = ('part = "prices.part", ' if ".part, " in gold else "") + (
            'n = "prices.agreed"' if "AS n" in gold else f'code = "prices.{code}"' if "AS code" in gold else 'price = "prices.price"')
        with self.config.open("a", encoding="utf-8") as file:
            file.write(f'\n[gold.03_prices]\nmap = {{ {columns} }}\nfilter = {{ "prices.customer" = ":customer" }}\n{cases}\n')
        code, checks, text = self.run_stage("--config", str(self.config))
        return code, checks["gold:03_prices"][0], checks.get("model:cases", ("",))[0], text

    def test_a_gold_file_with_an_answer_for_everybody_needs_cases(self):
        """The table that it compares with the parameter knows only the customer with a price of its own, so nobody would ask for
        another one that the model lost."""
        admin = pgfixture._admin(self.fixture.name)
        self.addCleanup(admin.close)
        self.addCleanup(admin.run, "DROP SCHEMA IF EXISTS price CASCADE")
        admin.run(f"""CREATE SCHEMA price; CREATE TABLE price.customer AS SELECT * FROM (VALUES ('own'), ('usual'), ('new')) AS v (id);
            CREATE TABLE price.list AS SELECT * FROM (VALUES ('p1', 5.0), ('p2', 7.0)) AS v (part, price);
            CREATE TABLE price.agreed AS SELECT 'own' AS customer, 'p1' AS part, 3.0 AS price;
            GRANT USAGE ON SCHEMA price TO "{self.fixture.check}"; GRANT SELECT ON ALL TABLES IN SCHEMA price TO "{self.fixture.check}" """)
        prices = ("SELECT l.part, coalesce(a.price, l.price) AS price FROM price.list AS l "
                  "LEFT JOIN price.agreed AS a ON a.part = l.part AND a.customer = :customer")
        usual = ("SELECT l.part, l.price FROM price.list AS l WHERE NOT EXISTS "
                 "(SELECT 1 FROM price.agreed AS a WHERE a.part = l.part AND a.customer = :customer)")
        lost, cases = "WHERE c.id <> 'usual'", 'cases = [{ customer = "own" }, { customer = "usual" }, { customer = "new" }]'
        for gold, condition in ((prices, lost), (prices, "WHERE c.id = 'own'"), (prices, ""), (usual, "WHERE a.price IS NULL AND c.id <> 'usual'")):
            with self.subTest(gold=gold, condition=condition):
                code, prices_, known, text = self.add_a_price_list(gold, condition)
                self.assertEqual((code, self.result["status"], prices_, known), (1, "not_run", "pass", "not_run"), text)
                self.assertIn("the gold SQL returns rows or an error for a value that these columns do not have: 03_prices (:customer, compared with "
                              "price.agreed.customer)", text)
                self.assertIn("like a price list with a price for everybody else", self.result["next_safe_action"])
        self.assertEqual(self.add_a_price_list(prices, "", cases)[:3], (0, "pass", ""))
        self.assertEqual(self.add_a_price_list(prices, lost, cases)[:3], (1, "fail", ""))
        # The general code 00 is a value and no zero: the model that lost it has fewer rows, and one that has it was compared.
        codes = prices.replace("coalesce(a.price, l.price) AS price", "CASE WHEN a.price IS NULL THEN '00' ELSE '14' END AS code")
        self.assertEqual(self.add_a_price_list(codes, lost)[:3], (1, "pass", "not_run"))
        self.assertEqual(self.add_a_price_list(codes, "", 'cases = [{ customer = "usual" }]')[:3], (0, "pass", ""))
        code, codes_, _, text = self.add_a_price_list(codes, lost, 'cases = [{ customer = "usual" }]\nignore_zero_rows = true')
        self.assertEqual((code, codes_, "only_zero_rows" in text), (1, "fail", False), text)
        # Cube calls a measure of type max a number. The code is one all the same, and NULL is none, whatever null_is_zero says.
        self.assertEqual(self.add_a_price_list(codes, lost, code="top")[:3], (1, "pass", "not_run"))
        self.assertEqual(self.add_a_price_list(codes, "", 'cases = [{ customer = "usual" }]', "top")[:3], (0, "pass", ""))
        one = "SELECT max(CASE WHEN a.price IS NULL THEN '00' ELSE '14' END) AS code FROM price.customer AS c LEFT JOIN price.agreed AS a ON a.customer = c.id WHERE c.id = :customer"
        self.assertEqual(self.add_a_price_list(one, lost, "null_is_zero = true", "top")[:3], (1, "fail", ""))
        # ignore_zero_rows leaves out a part without a note, for which the model has no row. For everybody else an empty text is an answer.
        notes = codes.replace("'00'", "''") + " ORDER BY l.part"
        self.assertEqual(self.add_a_price_list(notes, "WHERE a.price IS NOT NULL", 'cases = [{ customer = "own" }]\nignore_zero_rows = true')[:3], (0, "pass", ""))
        self.assertEqual(self.add_a_price_list(notes, "WHERE a.price IS NOT NULL", "ignore_zero_rows = true")[:3], (1, "pass", "not_run"))
        # Nothing, 0 and a division by zero for everybody else are no answer.
        for column in ("count(a.price) AS n", "count(*) / count(*) AS n"):
            with self.subTest(column=column):
                self.assertEqual(self.add_a_price_list(f"SELECT {column} FROM price.agreed AS a WHERE a.customer = :customer", "WHERE c.id = 'own'")[:3],
                                 (0, "pass", ""))
        # Customer own-2 pays what the group own pays. The model that knows the group alone does not say so.
        cut = "SELECT a.part, a.price FROM price.agreed AS a WHERE a.customer = CAST(:customer AS varchar(3))"
        self.assertEqual(self.add_a_price_list(cut, "WHERE a.price IS NOT NULL")[:3], (1, "pass", "not_run"))
        # A general price that `decimals` cannot tell from 0 is a price.
        admin.run("UPDATE price.list SET price = price / 10000")
        self.assertEqual(self.add_a_price_list(prices, lost, "decimals = { price = 2 }")[:3], (1, "pass", "not_run"))

    def test_both_sides_may_leave_a_value_out(self):
        self.lose("part_class <> 'raw'")
        self.change("reports/01_on_hand_by_part.sql", "= :part_class", "= :part_class AND p.part_class <> 'raw'")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:01_on_hand_by_part"][1]["cases"]), (0, 4), text)
        self.assertNotIn("values_that_the_model_lost", checks["gold:01_on_hand_by_part"][1])
        self.assertIn("01_on_hand_by_part: in 1 of 4 cases neither side returned a value", text)
        self.change("cube-check.toml", "null_is_zero = true", "max_cases = 2\nnull_is_zero = true")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:01_on_hand_by_part"][1]["cases"]), (0, 3), text)
        self.assertIn("not every value of these parameters was asked: 01_on_hand_by_part (:part_class: 2 of 3 values of "
                      "part_overview.part_class)", text)

    def test_decimals_that_hide_a_wrong_measure_give_no_pass(self):
        self.change("reports/02_firm_open_by_month.sql", "       count(DISTINCT part_id) AS parts",
                    "       round(1.0 / (1 + count(DISTINCT part_id)), 3) AS parts")
        self.change("model/orders.js", "type: `count_distinct` }", "type: `count_distinct` },\n    share: { sql: `1 / (1 + ${ordered_parts})`, type: `number` }")
        self.change("cube-check.toml", "parts = \"orders.ordered_parts\" }", "parts = \"orders.share\" }\ndecimals = { parts = 0 }")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["model:values"]),
                         (1, ("not_run", {"reason": "no_values_compared", "columns": ["02_firm_open_by_month.parts"]})), text)
        self.assertRegex(text, r"a difference can hide there: 02_firm_open_by_month.parts \(12 of 12 with decimals = 0\)")

    def test_a_result_at_the_row_limit_is_no_answer(self):
        self.change("cube-check.toml", "null_is_zero = true", "max_rows = 5\nnull_is_zero = true")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:01_on_hand_by_part"][0]), (1, "error"), text)
        self.assertIn("raise max_rows", text)
        self.change("cube-check.toml", "max_rows = 5", "max_rows = 4")                       # as many as there are classes
        code, _, text = self.run_stage("--config", str(self.config))
        self.assertIn("the parameter has max_rows values or more; raise max_rows under [model] or write the values into cases", text)

    def test_a_model_that_does_not_compile(self):
        self.change("model/views.yml", "join_path: parts.stock", "join_path: parts.stck")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["model:compile"][0]), (1, "fail"), text)
        self.assertIn("stck", text)
        self.assertNotIn(str(self.root), text.split("\n", 1)[1])

    def test_a_javascript_model_may_use_the_modules_of_node(self):
        self.change("model/orders.js", "cube(`orders`, {", """const path = require('path');
const table = path.basename('x/sales_order');

asyncModule(async () => {
  const { readFile } = require('fs/promises');
  cube(typeof readFile === 'function' ? 'extra' : 'none', { sql: `SELECT 1 AS x`, dimensions: { x: { sql: `x`, type: `number`, primary_key: true } } });
});

cube(`orders`, {""")
        self.change("model/orders.js", "`sxc_demo.sales_order`", "`sxc_demo.${table}`")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["model:key:extra"][0], checks["gold:02_firm_open_by_month"][0]), (0, "pass", "pass"), text)

    def test_a_model_that_needs_a_package_is_not_called_wrong(self):
        self.change("model/orders.js", "cube(`orders`, {", "const pad = require('left-pad-of-nobody');\n\ncube(`orders`, {")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["model:compile"][0]), (1, "error"), text)
        self.assertIn("left-pad-of-nobody", text)
        self.assertIn("no mistake of the model", text)
        self.assertNotIn("Require stack", text)
        self.assertNotIn(str(cube_run.cube_home()), text)

    def test_a_refused_mapping_leaves_no_earlier_verdict(self):
        self.assertEqual(self.run_stage("--config", str(self.config))[0], 0)
        self.change("cube-check.toml", '"part_overview.on_hand"', '"part_overview.onhand"')
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, list(checks)), (2, ["stage"]))
        self.assertIn("near: part_overview.on_hand", text)
        self.config.write_text("version = 2\n", encoding="utf-8")
        code, checks, _ = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks), (2, {}))
        self.assertFalse((self.out / "check-model" / "summary.md").exists())

    def test_a_mapped_column_that_the_sql_does_not_return(self):
        self.change("cube-check.toml", "on_hand = \"part_overview", "stock = \"part_overview")
        code, _, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 2)
        self.assertIn("returns no column 'stock'; it returns part_id, on_hand", text)

    def test_a_refused_gold_statement_is_an_error(self):
        self.change("reports/01_on_hand_by_part.sql", "s.qty", "s.quantity")
        code, checks, text = self.run_stage("--config", str(self.config))
        status, detail = checks["gold:01_on_hand_by_part"]
        self.assertEqual((code, status, detail["side"], detail["sqlstate"]), (1, "error", "gold", "42703"), text)

    def test_a_session_that_writes_numbers_without_their_last_digits(self):
        plain = os.environ["SXC_PG_DSN"]
        self.addCleanup(os.environ.__setitem__, "SXC_PG_DSN", plain)
        os.environ["SXC_PG_DSN"] = f"{plain}?options=-c%20extra_float_digits%3D0"
        for more, expected in ((), 3), (("--structure-only",), 0):
            code, checks, text = self.run_stage("--config", str(self.config), *more)
            self.assertEqual((code, "extra_float_digits = 0" in text, "gold:01_on_hand_by_part" in checks), (expected, expected == 3, False), text)

    def test_the_stage_does_not_write_to_the_database(self):
        self.change("reports/02_firm_open_by_month.sql", "count(DISTINCT part_id)",
                    "(SELECT count(*) FROM pg_catalog.set_config('transaction_read_only', 'off', true)) + count(DISTINCT part_id)")
        _, checks, _ = self.run_stage("--config", str(self.config))
        self.assertEqual(checks["gold:02_firm_open_by_month"][1].get("sqlstate"), "25001")

    def test_a_query_that_cube_does_not_answer_in_time(self):
        self.change("model/orders.js", "    ordered_parts:", "    slow: { sql: `sum(${CUBE}.qty_open) + 0 * length(pg_sleep(20)::text)`, "
                    "type: `number` },\n    ordered_parts:")
        self.change("cube-check.toml", "null_is_zero = true ", "statement_timeout_ms = 5000\nnull_is_zero = true ")
        self.change("cube-check.toml", "orders.firm_open", "orders.slow")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:02_firm_open_by_month"][0]), (1, "error"), text)
        self.assertRegex(text, "ERROR gold:02_firm_open_by_month .*(cube=timeout|sqlstate=57014)")
        self.assertRegex(text, "next: gold:02_firm_open_by_month: .*raise it under .model.")

    def test_a_parameter_that_the_mapping_forgets_is_named_first(self):
        dates = 'dates = { "orders.due_date" = [":year-07-01", ":year-12-31"] }\n'
        self.change("reports/02_firm_open_by_month.sql", "make_date(CAST(:year AS integer), 1, 1)", "make_date(CAST(:year AS integer), 7, 1)")
        self.change("cube-check.toml", ":year-01-01", ":year-07-01")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:02_firm_open_by_month"][0]), (0, "pass"), text)
        self.change("cube-check.toml", dates, "")
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["gold:02_firm_open_by_month"][0], checks["gold:01_on_hand_by_part"][0]), (1, "fail", "pass"), text)
        self.assertEqual(checks["gold:02_firm_open_by_month"][1]["only_in_sql"], ["year"])
        self.assertIn("used by the gold SQL only, in no filter and no dates entry of the mapping: :year\n", text)
        self.assertTrue(self.result["next_safe_action"].startswith("gold:02_firm_open_by_month: Cube was asked without :year; "), text)

    def test_a_model_that_reads_compile_context_is_not_called_wrong(self):
        self.change("model/parts.yml", "sql_table: sxc_demo.stock", "sql: \"SELECT * FROM sxc_demo.stock WHERE location_id <> "
                    "'{COMPILE_CONTEXT.securityContext.site}'\"")
        code, checks, text = self.run_stage("--config", str(self.config), "--structure-only")
        self.assertEqual((code, self.result["status"]), (1, "error"), text)
        self.assertEqual({name for name, (status, _) in checks.items() if status != "pass"},
                         {"model:members", "model:key:stock", "model:join:parts.stock"}, text)
        self.assertIn("no mistake of the model", self.result["next_safe_action"])
        self.assertNotIn("compare the SQL of these members", text)
        # A real mistake in another cube stays one.
        self.change("model/orders.js", "    ordered_parts:", "    gone: { sql: `no_such_column`, type: `sum` },\n    ordered_parts:")
        code, checks, text = self.run_stage("--config", str(self.config), "--structure-only")
        self.assertEqual((code, checks["model:members"][0]), (1, "fail"), text)
        self.assertIn("orders.gone (orders.js:17) [42703]", text)
        self.assertIn("model:members: compare the SQL of these members", text)

    def test_jinja_that_reads_compile_context_is_not_called_wrong(self):
        """Cube renders a YAML file as a whole, so nothing of the model can be checked; another undefined name stays a mistake."""
        before = "sql_table: sxc_demo.stock"
        for name, status, words in (("COMPILE_CONTEXT.securityContext.site", "error", "no mistake of the model"),
                                    ("nobody.site", "fail", "repair the place that Cube names")):
            after = f"sql: \"SELECT * FROM sxc_demo.stock WHERE location_id <> '{{{{ {name} }}}}'\""
            self.change("model/parts.yml", before, after)
            before = after
            code, checks, text = self.run_stage("--config", str(self.config))
            self.assertEqual((code, self.result["status"], checks["model:compile"][0]), (1, status, status), text)
            self.assertIn("undefined value in parts.yml:30", text)
            self.assertIn(words, self.result["next_safe_action"])

    def test_a_role_without_rights_is_sent_to_the_grant(self):
        def run(sql):
            admin = pgfixture._admin(self.fixture.name)
            try:
                admin.run(sql)
            finally:
                admin.close()
        run(f'REVOKE USAGE ON SCHEMA sxc_demo FROM "{self.fixture.check}"')
        self.addCleanup(run, f'GRANT USAGE ON SCHEMA sxc_demo TO "{self.fixture.check}"')
        code, checks, text = self.run_stage("--config", str(self.config))
        self.assertEqual((code, checks["model:members"][0]), (1, "fail"), text)
        self.assertIn("GRANT USAGE", self.result["next_safe_action"])
        self.assertNotIn("compare the SQL of these members", text)
        self.assertEqual(checks["model:coverage"], ("not_run", {"reason": "nothing_compared", "mapped_files": 2}))
        self.assertIn("next: model:coverage: correct first what the gold files above name", text)
        # With the right on the schema and not on one table, model:members passes: nothing is executed there.
        run(f'GRANT USAGE ON SCHEMA sxc_demo TO "{self.fixture.check}"')
        run(f'REVOKE SELECT ON sxc_demo.stock FROM "{self.fixture.check}"')
        self.addCleanup(run, f'GRANT SELECT ON sxc_demo.stock TO "{self.fixture.check}"')
        code, checks, text = self.run_stage("--config", str(self.config), "--structure-only")
        self.assertEqual((code, checks["model:members"][0], checks["model:key:stock"][0], checks["model:join:parts.stock"][0],
                          checks["model:key:parts"][0]), (1, "pass", "error", "error", "pass"), text)
        self.assertTrue(self.result["next_safe_action"].startswith("model:key:stock: the database role of this run lacks a right that the messages name"), text)

    def test_the_draft_loads_and_is_no_pass(self):
        draft = self.root / "draft.toml"
        arguments = ["--model", str(self.root / "model"), "--gold", str(self.root / "reports"), "--config", str(draft)]
        code, checks, text = self.run_stage(*arguments, "--init")
        self.assertEqual((code, checks["model:coverage"][0]), (1, "not_run"), text)
        readme = (pgfixture.ROOT / "README.md").read_text(encoding="utf-8")
        verdict = re.search(r"아직 비교한 것이 없으므로 `(\w+)`으로 끝납니다", readme).group(1)
        self.assertTrue(text.startswith(f"[sxc check-model] {verdict} "), text)
        written = draft.read_text(encoding="utf-8")
        cfg = model_config.load(draft)
        self.assertEqual(set(cfg.files), {"01_on_hand_by_part", "02_firm_open_by_month"})
        self.assertIn("cases for :year, and a filter or dates entry", cfg.files["02_firm_open_by_month"].skip)
        self.assertIn('# dates = { "cube.time_dimension" = [":year-01-01", ":year-12-31"] }', written)
        self.assertEqual(cfg.files["01_on_hand_by_part"].skip, "several members have the same name; choose one for each column")
        self.assertIn('# column "month": no member with this name', written)
        self.assertNotIn(str(self.root), written)
        code, checks, text = self.run_stage(*arguments, "--init")
        self.assertEqual(code, 2)
        self.assertIn("exists already", text)
        self.assertEqual(draft.read_text(encoding="utf-8"), written)

    def test_a_connection_string_is_not_given_to_the_model(self):
        os.environ["PLANT_LINK"] = os.environ["SXC_PG_DSN"]
        self.addCleanup(os.environ.pop, "PLANT_LINK", None)
        self.change("cube-check.toml", "null_is_zero = true", "env = [\"PLANT_LINK\"]\nnull_is_zero = true")
        code, _, text = self.run_stage("--config", str(self.config))
        self.assertEqual(code, 2)
        self.assertIn("PLANT_LINK holds a connection string", text)
        self.assertNotIn(os.environ["SXC_PG_DSN"], text)


if __name__ == "__main__":
    unittest.main()
