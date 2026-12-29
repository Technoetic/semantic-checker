"""Measures over windows, running totals and earlier periods, as references/config.md describes them ("Moving windows and
earlier periods"): a view repeats a row for every period in which it counts. Also the two sentences about rows with a NULL and
about grouping by a column of the measured table. The bakery of the measure kinds with PostgreSQL and Cube; the gold SQL reads the
tables and says the same in another way.
"""
import unittest

import bakeryworld as bakery
import pgfixture
import test_docs_kinds as docs
import test_measure_kinds_pg as kinds

DAY = "(l.ordered_at AT TIME ZONE 'Asia/Seoul')::date"
MONTH = "date_trunc('month', l.ordered_at AT TIME ZONE 'Asia/Seoul')"
SO_FAR = f"""CREATE VIEW bake.order_line_so_far WITH (security_invoker = true) AS
SELECT l.line_id, l.product_id, l.amount, d.day::date AS day
FROM bake.order_line l
JOIN generate_series(DATE '2025-11-01', DATE '2026-05-31', interval '1 day') AS d(day) ON d.day >= {DAY}"""
TWO_MONTHS = f"""CREATE VIEW bake.order_line_months WITH (security_invoker = true) AS
SELECT l.line_id, l.product_id, l.amount, false AS is_earlier, {MONTH}::date AS month FROM bake.order_line l
UNION ALL
SELECT l.line_id, l.product_id, l.amount, true, ({MONTH} + interval '1 month')::date FROM bake.order_line l"""
CONFIG = """
[entities.order_line_so_far]
table = "bake.order_line_so_far"
key = ["line_id", "day"]

[measures.sales_so_far]
entity = "order_line_so_far"
column = "amount"
agg = "sum"
by = "product_id"
date_column = "day"

[[gold]]
id = "sales_so_far"
sql = "gold/sales_so_far.sql"
key = ["product_id", "day"]
map = { product_id = "m_sales_so_far.key", day = "m_sales_so_far.ts.day", amount = "m_sales_so_far.value" }
param_sets = [{ date_from = "2026-01-25", date_to = "2026-02-05" }]
[gold.cube_query]
dimensions = ["m_sales_so_far.key"]
measures = ["m_sales_so_far.value"]
timeDimensions = [{ dimension = "m_sales_so_far.ts", granularity = "day", dateRange = [":date_from", ":date_to"] }]

[entities.order_line_months]
table = "bake.order_line_months"
key = ["line_id", "month", "is_earlier"]

[measures.month_now]
entity = "order_line_months"
column = "amount"
agg = "sum"
by = "product_id"
date_column = "month"
filter = { is_earlier = [false] }

[measures.month_before]
entity = "order_line_months"
column = "amount"
agg = "sum"
by = "product_id"
date_column = "month"
filter = { is_earlier = [true] }

[measures.month_change]
agg = "combine"
terms = { month_now = 1, month_before = -1 }

[measures.month_growth]
agg = "ratio"
numerator = "month_change"
denominator = "month_before"
scale = 100

[measures.lines_all]
entity = "order_line"
column = "line_id"
agg = "count"
by = "line_id"
node = "order_line"

[measures.lines_typed]
entity = "order_line"
column = "line_id"
agg = "count"
by = "line_id"
node = "order_line"
filter_not = { entry_type = ["no such type"] }

[measures.lines_untyped]
agg = "combine"
terms = { lines_all = 1, lines_typed = -1 }

[[gold]]
id = "untyped"
sql = "gold/untyped.sql"
key = "customer_id"
cube_query = { dimensions = ["order_line.customer_id"], measures = ["m_lines_untyped.value"] }
map = { customer_id = "order_line.customer_id", lines = "m_lines_untyped.value" }
"""
BY_MONTH = """
[[gold]]
id = "{name}"
sql = "gold/{name}.sql"
key = ["product_id", "month"]
map = {{ product_id = "m_{name}.key", month = "m_{name}.ts.month", shown = "m_{name}.value" }}
{decimals}param_sets = [{{ date_from = "2026-01-01", date_to = "2026-04-01" }}]
[gold.cube_query]
dimensions = ["m_{name}.key"]
measures = ["m_{name}.value"]
timeDimensions = [{{ dimension = "m_{name}.ts", granularity = "month", dateRange = [":date_from", ":date_to"] }}]
"""
# One row for each product and month in which it or the month before has a sale. The gold query of each measure picks its column.
MONTHS = """WITH per_month AS (
  SELECT product_id, date_trunc('month', ordered_at AT TIME ZONE 'Asia/Seoul')::date AS month, sum(amount) AS amount
  FROM bake.order_line WHERE product_id IS NOT NULL GROUP BY 1, 2),
both_months AS (
  SELECT coalesce(n.product_id, b.product_id) AS product_id, coalesce(n.month, (b.month + interval '1 month')::date) AS month,
         n.amount AS now, b.amount AS before, n.product_id IS NOT NULL AS has_now, b.product_id IS NOT NULL AS has_before
  FROM per_month n FULL JOIN per_month b ON b.product_id = n.product_id AND b.month = (n.month - interval '1 month')::date)
SELECT product_id, month, {shown} AS shown FROM both_months
WHERE month BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date) AND {rows}
"""
SQL = {
    "sales_so_far": """SELECT DISTINCT p.product_id, d.day::date AS day,
       (SELECT sum(l.amount) FROM bake.order_line l WHERE l.product_id = p.product_id
          AND l.ordered_at < (d.day::date + 1)::timestamp AT TIME ZONE 'Asia/Seoul') AS amount
FROM bake.product p
CROSS JOIN generate_series(CAST(:date_from AS date), CAST(:date_to AS date), interval '1 day') AS d(day)
WHERE EXISTS (SELECT 1 FROM bake.order_line l WHERE l.product_id = p.product_id
          AND l.ordered_at < (d.day::date + 1)::timestamp AT TIME ZONE 'Asia/Seoul')
""",
    "month_now": MONTHS.format(shown="now", rows="has_now"),
    "month_before": MONTHS.format(shown="before", rows="has_before"),
    "month_change": MONTHS.format(shown="CASE WHEN now IS NOT NULL OR before IS NOT NULL THEN coalesce(now, 0) - coalesce(before, 0) END",
                                  rows="true"),
    "month_growth": MONTHS.format(shown="round(100 * (coalesce(now, 0) - before) / nullif(before, 0), 1)", rows="true"),
    "untyped": """SELECT o.customer_id, count(*) FILTER (WHERE o.entry_type IS NULL) AS lines
FROM bake.order_line o GROUP BY o.customer_id
""",
}
MONTHLY = [name for name in SQL if name.startswith("month_")]


class WindowTest(kinds.BakeryTest):
    fixture = "sxc_t_windows"

    @classmethod
    def set_up_database(cls):
        super().set_up_database()
        admin = pgfixture._admin(cls.fx.name)
        try:
            for view in (docs.examples()[1]["order_line_30_days"], SO_FAR, TWO_MONTHS):
                admin.run(view)
            admin.run(f'GRANT SELECT ON ALL TABLES IN SCHEMA bake TO "{cls.fx.check}"')
        finally:
            admin.close()

    def run_with(self, files: dict, *args, code: int) -> dict:
        toml, _views, printed = docs.examples("Moving windows and earlier periods")
        monthly = "".join(BY_MONTH.format(name=name, decimals="decimals = { shown = 1 }\n" if name == "month_growth" else "")
                          for name in MONTHLY)
        bakery.write(self.folder, bakery.text({}, {}) + CONFIG + monthly + toml, {**SQL, **printed, **files})
        self.stage("build")
        self.stage("cube")
        return self.stage("verify", *args, code=code)

    def test_right(self):
        result = self.run_with({}, code=1)
        left = {c["id"] for c in result["checks"] if c["status"] != "pass"}
        self.assertEqual(left, {f"v4:{operator}:made_from" for operator in ("closure_depth_shift", "closure_path_count_one")},
                         "no gold query of the bakery reads its hierarchy")
        compared = {c["id"]: c["detail"] for c in result["checks"] if c["id"].startswith("v1:")}
        self.assertEqual(set(compared), {f"v1:{name}" for name in ("customers_30_days", *SQL)})
        self.assertGreater(min(c["values_compared"] for c in compared.values()), 400)

    def test_wrong(self):
        """The window one day short, two months back instead of one, and another set of rows than those without a type."""
        printed = docs.examples("Moving windows and earlier periods")[2]["customers_30_days"]
        wrong = {"customers_30_days": printed.replace("- 30", "- 29"), "untyped": SQL["untyped"].replace("IS NULL", "= 'STAFF'"),
                 "month_growth": SQL["month_growth"].replace("n.month - interval '1 month'", "n.month - interval '2 month'")}
        result = self.run_with(wrong, "--only", "v1", code=1)
        self.assertEqual(set(self.with_status(result, "fail")), {f"v1:{name}" for name in wrong})


if __name__ == "__main__":
    unittest.main()
