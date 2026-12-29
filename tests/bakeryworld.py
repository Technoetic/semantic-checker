"""A made-up bakery for the tests of the kinds of measures. Every value is computed from the number of its row, so the data
is synthetic and the same in every run.

What the rows are made for: orders in local time (Asia/Seoul) with moments in the first and the last second of a month and
in hours in which the day in UTC is another one, NULL in every column that is measured, products without orders or without
waste, a class without either, a product whose revenue is 0 (P0011) and one whose amounts are all NULL (P0013), one with many
more orders than the others (P0007), one whose margin is exactly 12.345 % (P0017), and a recipe hierarchy of two levels.

MEASURES and GOLD are the right configuration; the gold SQL is written by hand in another way than the generator writes its
SQL (joins instead of subqueries, FILTER, comparisons with <>). WRONG holds one mistake per measure and WRONG_SQL one
mistake per gold query: each has to fail and to name its measure.
"""

import json
from pathlib import Path

import pgfixture
from pgfixture import _admin


def _p(number: str) -> str:
    return f"'P' || lpad(({number})::text, 4, '0')"


TABLES = f"""
CREATE TABLE bake.product (product_id text PRIMARY KEY, product_class text, kg_per_piece numeric(6,3));
INSERT INTO bake.product
SELECT {_p('p')}, CASE WHEN p % 97 = 0 THEN NULL WHEN p <= 100 THEN 'bread' WHEN p <= 200 THEN 'cake' WHEN p <= 296 THEN 'pastry'
                       WHEN p <= 300 THEN 'seasonal' WHEN p <= 420 THEN 'dough' ELSE 'flour' END, (p % 40 + 1) * 0.025
FROM generate_series(1, 520) p;

CREATE TABLE bake.recipe_line (parent_id text, child_id text, line_no int, qty numeric(8,3),
                               PRIMARY KEY (parent_id, child_id, line_no));
INSERT INTO bake.recipe_line
SELECT {_p('p')}, {_p('301 + (p * k * 7 + k) % 120')}, k, (p % 5 + k) * 0.25
FROM generate_series(1, 300) p, generate_series(1, 2) k
UNION ALL
SELECT {_p('p')}, {_p('421 + (p * 3 + k) % 100')}, k, (p % 4 + k) * 0.5
FROM generate_series(301, 420) p, generate_series(1, 2) k;

CREATE TABLE bake.customer (customer_id text PRIMARY KEY, city text, joined_on date);
INSERT INTO bake.customer
SELECT 'C' || lpad(c::text, 4, '0'), (ARRAY['north', 'south', 'west'])[c % 3 + 1], DATE '2025-01-01' + c
FROM generate_series(1, 500) c;

CREATE TABLE bake.order_line (line_id int PRIMARY KEY, order_no int, product_id text, customer_id text, entry_type text,
                              is_gift boolean, pieces int, amount numeric(12,2), cost numeric(12,2), unit_price numeric(8,2),
                              weight double precision, ordered_at timestamptz);
INSERT INTO bake.order_line
SELECT i, 1000 + i / 2, CASE WHEN i % 331 = 0 THEN NULL ELSE {_p('p')} END,
       CASE WHEN i % 19 = 0 THEN NULL ELSE 'C' || lpad(((p * 13 + g / 2) % 500 + 1)::text, 4, '0') END,
       CASE WHEN p = 17 THEN CASE WHEN g = 0 THEN 'SALE' ELSE 'TRANSFER' END
            WHEN (g + i) % 10 = 0 THEN 'TRANSFER' WHEN (g + i) % 10 = 1 THEN NULL WHEN (g + i) % 10 = 2 THEN 'STAFF' ELSE 'SALE' END,
       CASE (g * 3 + i) % 7 WHEN 0 THEN true WHEN 1 THEN NULL ELSE false END, i % 9 + 1,
       CASE WHEN p = 11 THEN 0 WHEN p = 13 OR i % 41 = 0 THEN NULL WHEN p = 17 THEN 2000 WHEN i % 43 = 0 THEN 0
            ELSE ((i * 37) % 4000 + 1) / 100.0 END,
       CASE WHEN p = 17 THEN 1753.10 WHEN i % 47 = 0 THEN NULL ELSE ((i * 53) % 2500 + 1) / 100.0 END,
       CASE WHEN (i + g) % 29 = 0 THEN NULL WHEN i % 31 = 0 THEN 0.50 WHEN i % 37 = 0 THEN 100 ELSE ((i * 17) % 9900 + 10) / 100.0 END,
       ((i * 11) % 97) / 8.0,
       (CASE i % 23 WHEN 0 THEN month_start WHEN 1 THEN month_start - interval '1 second'
                    WHEN 2 THEN month_start - interval '500 microseconds' WHEN 3 THEN month_start + interval '8 hours 59 minutes'
                    ELSE timestamp '2025-12-01 00:00:00' + (i * 5407 % 13046400) * interval '1 second' END) AT TIME ZONE 'Asia/Seoul'
FROM (SELECT i, i / 290 AS g, CASE WHEN i > 2400 THEN 7 ELSE i % 290 + 1 END AS p,
             timestamp '2026-01-01 00:00:00' + ((i / 290 + i) % 4) * interval '1 month' AS month_start
      FROM generate_series(1, 2600) i) line;

CREATE TABLE bake.waste (waste_id int PRIMARY KEY, product_id text, kind text, pieces int, loss numeric(10,2),
                         wasted_on date, logged_at timestamp);
INSERT INTO bake.waste
SELECT i, {_p('((i * 7) % 148) * 2 + 1')}, (ARRAY['burnt', 'stale', 'dropped'])[i % 3 + 1], i % 6 + 1,
       CASE WHEN i % 17 = 0 OR (i * 7) % 148 = 8 THEN NULL ELSE ((i * 29) % 700 + 1) / 100.0 END, DATE '2025-12-20' + i % 90,
       (DATE '2025-12-20' + i % 90) + (i % 24) * interval '1 hour' + interval '7 minutes'
FROM generate_series(1, 600) i;
"""

HEAD = """version = 1
[source]
dsn_env = "SXC_PG_DSN"
schemas = ["bake"]
output_schema = "bake_out"

[entities.product]
table = "bake.product"
key = ["product_id"]
[entities.recipe_line]
table = "bake.recipe_line"
key = ["parent_id", "child_id", "line_no"]
[entities.order_line]
table = "bake.order_line"
key = ["line_id"]
[entities.waste]
table = "bake.waste"
key = ["waste_id"]
[entities.customer]
table = "bake.customer"
key = ["customer_id"]

[hierarchies.made_from]
edge = "recipe_line"
node = "product"
parent = "parent_id"
child = "child_id"
quantity = "qty"

[[shapes]]
id = "ingredient_exists"
target = "recipe_line"
path = "child_id"
class = "product"

[ontology]
hierarchy = "made_from"
class_column = "product_class"
classes = { bread = "Bread", cake = "Cake", pastry = "Pastry", seasonal = "Seasonal", dough = "Dough", flour = "Flour" }

[cube]
version = "1.8.47"
port = 0
"""

_LINE = 'entity = "order_line"\nby = "product_id"\n'
_WASTE = 'entity = "waste"\nby = "product_id"\n'
_DATED = _LINE + 'date_column = "ordered_at"\n'
_SEOUL = _DATED + 'timezone = "Asia/Seoul"\n'
_NO_TRANSFER = 'filter_not = { entry_type = ["TRANSFER"] }\n'

MEASURES = {
    "revenue": _LINE + 'column = "amount"\nagg = "sum"\n' + _NO_TRANSFER,
    "cost": _LINE + 'column = "cost"\nagg = "sum"\n' + _NO_TRANSFER,
    "loss": _WASTE + 'column = "loss"\nagg = "sum"\n',
    "profit": 'agg = "combine"\nterms = { revenue = 1, cost = -1, loss = -1 }\nclosure_join = "ancestor"\n',
    "margin_pct": 'agg = "ratio"\nnumerator = "profit"\ndenominator = "revenue"\nscale = 100\n',
    "avg_price": _LINE + 'column = "unit_price"\nagg = "avg"\n',
    "customers": _LINE + 'column = "customer_id"\nagg = "count_distinct"\nfilter = { entry_type = ["SALE"] }\n',
    "paid_lines": _LINE + 'column = "line_id"\nagg = "count"\nfilter = { is_gift = [false] }\n'
                  'filter_not = { entry_type = ["TRANSFER", "STAFF"] }\nfilter_range = { amount = { min_exclusive = 0 } }\n',
    "mid_price_lines": _LINE + 'column = "line_id"\nagg = "count"\n'
                       'filter_range = { unit_price = { min_inclusive = "0.50", max_exclusive = 100 } }\n',
    "sales": _LINE + 'column = "line_id"\nagg = "count"\nfilter = { entry_type = ["SALE"] }\n',
    "gifts": _LINE + 'column = "line_id"\nagg = "count"\nfilter = { is_gift = [true], entry_type = ["SALE"] }\n',
    "gift_share": 'agg = "ratio"\nnumerator = "gifts"\ndenominator = "sales"\n',
    "january_waste": _WASTE + 'column = "pieces"\nagg = "sum"\n'
                     'filter_range = { wasted_on = { min_inclusive = "2026-01-01", max_inclusive = "2026-01-31" } }\n',
    "last_order": _LINE + 'column = "ordered_at"\nagg = "max"\n',
    "first_waste": _WASTE + 'column = "logged_at"\nagg = "min"\n',
    "weight": _LINE + 'column = "weight"\nagg = "sum"\n',
    "sales_by_day": _SEOUL + 'column = "amount"\nagg = "sum"\n' + _NO_TRANSFER,
    "cost_by_day": _SEOUL + 'column = "cost"\nagg = "sum"\n' + _NO_TRANSFER,
    "profit_by_day": 'agg = "combine"\nterms = { sales_by_day = 1, cost_by_day = -1 }\n',
    "margin_by_day": 'agg = "ratio"\nnumerator = "profit_by_day"\ndenominator = "sales_by_day"\nscale = 100\n',
    "price_by_day": _SEOUL + 'column = "unit_price"\nagg = "avg"\n',
    "customers_by_day": _SEOUL + 'column = "customer_id"\nagg = "count_distinct"\n',
    "january_sales": _SEOUL + 'column = "amount"\nagg = "sum"\n'
                     'filter_range = { ordered_at = { min_inclusive = "2026-01-01", max_inclusive = "2026-01-31" } }\n',
    "waste_by_day": _WASTE + 'column = "pieces"\nagg = "sum"\ndate_column = "wasted_on"\n',
}

# ---- the gold SQL of the right configuration ----------------------------------------------------------------------
_PER_PRODUCT = """FROM bake.product p
LEFT JOIN (SELECT product_id, sum(amount) AS revenue, sum(cost) AS cost
           FROM bake.order_line WHERE entry_type <> 'TRANSFER' GROUP BY product_id) o ON o.product_id = p.product_id
LEFT JOIN (SELECT product_id, sum(loss) AS loss FROM bake.waste GROUP BY product_id) w ON w.product_id = p.product_id
"""
_LINES = """       round(avg(o.unit_price), 2) AS avg_price,
       count(DISTINCT o.customer_id) FILTER (WHERE o.entry_type = 'SALE') AS customers,
       count(*) FILTER (WHERE NOT o.is_gift AND o.entry_type <> 'TRANSFER' AND o.entry_type <> 'STAFF' AND o.amount > 0) AS paid_lines,
       count(*) FILTER (WHERE o.unit_price >= 0.5 AND o.unit_price < 100) AS mid_price_lines,
       round(count(*) FILTER (WHERE o.is_gift AND o.entry_type = 'SALE')::numeric
             / nullif(count(*) FILTER (WHERE o.entry_type = 'SALE'), 0), 4) AS gift_share
FROM bake.product p LEFT JOIN bake.order_line o ON o.product_id = p.product_id
"""


def _by_period(value: str, period: str = "month") -> str:
    return f"""SELECT o.product_id, date_trunc('{period}', o.ordered_at AT TIME ZONE 'Asia/Seoul')::date AS period,
       {value} AS shown
FROM bake.order_line o
WHERE o.product_id IS NOT NULL AND o.entry_type <> 'TRANSFER'
  AND (o.ordered_at AT TIME ZONE 'Asia/Seoul')::date BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date)
GROUP BY 1, 2
"""


SQL = {
    "margin": """SELECT p.product_id, o.revenue, o.cost, w.loss,
       CASE WHEN coalesce(o.revenue, o.cost, w.loss) IS NOT NULL
            THEN coalesce(o.revenue, 0) - coalesce(o.cost, 0) - coalesce(w.loss, 0) END AS profit,
       round(100 * (coalesce(o.revenue, 0) - coalesce(o.cost, 0) - coalesce(w.loss, 0)) / nullif(o.revenue, 0), 2) AS margin_pct
""" + _PER_PRODUCT,
    "margin_class": """SELECT p.product_class,
       CASE WHEN count(coalesce(o.revenue, o.cost, w.loss)) > 0
            THEN coalesce(sum(o.revenue), 0) - coalesce(sum(o.cost), 0) - coalesce(sum(w.loss), 0) END AS profit,
       round(100 * (coalesce(sum(o.revenue), 0) - coalesce(sum(o.cost), 0) - coalesce(sum(w.loss), 0))
             / nullif(sum(o.revenue), 0), 2) AS margin_pct
""" + _PER_PRODUCT + "GROUP BY p.product_class\n",
    "lines": "SELECT p.product_id,\n" + _LINES + "GROUP BY p.product_id\n",
    "lines_class": "SELECT p.product_class,\n" + _LINES + "GROUP BY p.product_class\n",
    "january": """SELECT w.product_id, sum(w.pieces) AS pieces FROM bake.waste w
WHERE w.wasted_on >= DATE '2026-01-01' AND w.wasted_on < DATE '2026-02-01' GROUP BY w.product_id
""",
    "january_orders": """SELECT o.product_id, sum(o.amount) AS amount FROM bake.order_line o
WHERE o.product_id IS NOT NULL AND date_trunc('month', o.ordered_at AT TIME ZONE 'Asia/Seoul') = DATE '2026-01-01'
GROUP BY o.product_id
""",
    "times": """SELECT p.product_id, max(o.ordered_at) AS last_order,
       (SELECT min(w.logged_at) FROM bake.waste w WHERE w.product_id = p.product_id) AS first_waste
FROM bake.product p LEFT JOIN bake.order_line o ON o.product_id = p.product_id GROUP BY p.product_id
""",
    "weights": "SELECT o.product_id, sum(o.weight) AS weight FROM bake.order_line o WHERE o.product_id IS NOT NULL GROUP BY 1\n",
    "used": """WITH RECURSIVE up AS (
  SELECT child_id AS part_id, parent_id AS whole_id FROM bake.recipe_line
  UNION
  SELECT up.part_id, r.parent_id FROM up JOIN bake.recipe_line r ON r.child_id = up.whole_id)
SELECT up.part_id AS product_id, sum(coalesce(o.revenue, 0) - coalesce(o.cost, 0) - coalesce(w.loss, 0)) AS profit
FROM up JOIN bake.product p ON p.product_id = up.whole_id
""" + _PER_PRODUCT.split("\n", 1)[1] + "GROUP BY up.part_id\n",
    "recipe": """WITH RECURSIVE line AS (
  SELECT parent_id, child_id, sum(qty) AS qty FROM bake.recipe_line GROUP BY parent_id, child_id
), step (whole_id, part_id, depth, qty) AS (
  SELECT parent_id, child_id, 1, qty FROM line
  UNION ALL
  SELECT s.whole_id, l.child_id, s.depth + 1, s.qty * l.qty FROM step s JOIN line l ON l.parent_id = s.part_id)
SELECT whole_id, part_id, min(depth) AS min_depth, max(depth) AS max_depth, count(*) AS path_count, sum(qty) AS qty
FROM step GROUP BY whole_id, part_id
""",
    "month_sales": _by_period("sum(o.amount)"),
    "week_sales": _by_period("sum(o.amount)", "week"),
    "month_profit": _by_period("coalesce(sum(o.amount), 0) - coalesce(sum(o.cost), 0)"),
    "month_margin": _by_period("round(100 * (coalesce(sum(o.amount), 0) - coalesce(sum(o.cost), 0)) / nullif(sum(o.amount), 0), 2)"),
    "month_price": _by_period("round(avg(o.unit_price), 3)").replace(" AND o.entry_type <> 'TRANSFER'", ""),
    "month_customers": _by_period("count(DISTINCT o.customer_id)").replace(" AND o.entry_type <> 'TRANSFER'", ""),
    "month_waste": """SELECT w.product_id, date_trunc('month', w.wasted_on)::date AS period, sum(w.pieces) AS shown
FROM bake.waste w WHERE w.wasted_on BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date) GROUP BY 1, 2
""",
    "window_sales": """SELECT o.product_id, sum(o.amount) AS amount FROM bake.order_line o
WHERE o.product_id IS NOT NULL AND o.entry_type <> 'TRANSFER'
  AND (o.ordered_at AT TIME ZONE 'Asia/Seoul')::date BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date)
GROUP BY o.product_id
""",
    "running_sales": """SELECT o.product_id, sum(o.amount) AS amount FROM bake.order_line o
WHERE o.product_id IS NOT NULL AND o.entry_type <> 'TRANSFER'
  AND (o.ordered_at AT TIME ZONE 'Asia/Seoul')::date <= CAST(:until AS date)
GROUP BY o.product_id
""",
}

HALF_YEAR = [{"date_from": "2025-12-01", "date_to": "2026-04-30"}]
WINDOWS = [{"date_from": "2026-01-01", "date_to": "2026-01-31"}, {"date_from": "2026-01-31", "date_to": "2026-01-31"},
           {"date_from": "2026-02-01", "date_to": "2026-02-01"}, {"date_from": "2025-12-31", "date_to": "2026-02-28"}]


def _value(measure: str) -> str:
    return f"m_{measure}.value"


def _keyed(sql: str, dimension: str, shown: dict, **more) -> dict:
    """A gold query with one row per value of a dimension. shown: gold column -> measure."""
    key = {"product.product_class": "product_class"}.get(dimension, "product_id")
    return {"sql": sql, "key": [key], "cube_query": {"dimensions": [dimension], "measures": [_value(m) for m in shown.values()]},
            "map": {key: dimension, **{column: _value(m) for column, m in shown.items()}}, **more}


def _dated(sql: str, measure: str, granularity: str = "month", **more) -> dict:
    cube = f"m_{measure}"
    return {"sql": sql, "key": ["product_id", "period"],
            "cube_query": {"dimensions": [f"{cube}.key"], "measures": [f"{cube}.value"],
                           "timeDimensions": [{"dimension": f"{cube}.ts", "granularity": granularity,
                                               "dateRange": [":date_from", ":date_to"]}]},
            "map": {"product_id": f"{cube}.key", "period": f"{cube}.ts.{granularity}", "shown": f"{cube}.value"},
            "param_sets": HALF_YEAR, **more}


_WINDOW = _keyed("window_sales", "m_sales_by_day.key", {"amount": "sales_by_day"}, param_sets=WINDOWS)
_WINDOW["cube_query"]["timeDimensions"] = [{"dimension": "m_sales_by_day.ts", "dateRange": [":date_from", ":date_to"]}]
_RUNNING = _keyed("running_sales", "m_sales_by_day.key", {"amount": "sales_by_day"},
                  param_sets=[{"until": "2025-12-31"}, {"until": "2026-01-31"}, {"until": "2026-04-30"}])
_RUNNING["cube_query"]["filters"] = [{"member": "m_sales_by_day.ts", "operator": "beforeOrOnDate", "values": [":until"]}]
_COUNTS = ["paid_lines", "mid_price_lines"]
_RECIPE = {"whole_id": "ancestor", "part_id": "descendant", "min_depth": "min_depth", "max_depth": "max_depth",
           "path_count": "path_count", "qty": "qty"}

GOLD = {
    "margin": _keyed("margin", "product.product_id", {"revenue": "revenue", "cost": "cost", "loss": "loss", "profit": "profit",
                                                      "margin_pct": "margin_pct"}, decimals={"margin_pct": 2}),
    "margin_class": _keyed("margin_class", "product.product_class", {"profit": "profit", "margin_pct": "margin_pct"},
                           decimals={"margin_pct": 2}),
    "lines": _keyed("lines", "product.product_id", {c: c for c in ("avg_price", "customers", *_COUNTS, "gift_share")},
                    zero_if_null=_COUNTS, decimals={"avg_price": 2, "gift_share": 4}),
    "lines_class": _keyed("lines_class", "product.product_class", {c: c for c in ("avg_price", "customers", *_COUNTS, "gift_share")},
                          zero_if_null=_COUNTS, decimals={"avg_price": 2, "gift_share": 4}),
    "january": _keyed("january", "m_january_waste.key", {"pieces": "january_waste"}),
    "january_orders": _keyed("january_orders", "m_january_sales.key", {"amount": "january_sales"}),
    "times": _keyed("times", "product.product_id", {"last_order": "last_order", "first_waste": "first_waste"}),
    "weights": _keyed("weights", "m_weight.key", {"weight": "weight"}),
    "used": _keyed("used", "made_from_closure.descendant", {"profit": "profit"}, zero_if_null=["profit"]),
    "recipe": {"sql": "recipe", "key": ["whole_id", "part_id"], "map": {c: f"made_from_closure.{m}" for c, m in _RECIPE.items()},
               "cube_query": {"dimensions": [f"made_from_closure.{m}" for m in _RECIPE.values() if m != "qty"],
                              "measures": ["made_from_closure.qty"]}},
    "month_sales": _dated("month_sales", "sales_by_day"),
    "week_sales": _dated("week_sales", "sales_by_day", "week"),
    "month_profit": _dated("month_profit", "profit_by_day", zero_if_null=["shown"]),
    "month_margin": _dated("month_margin", "margin_by_day", decimals={"shown": 2}),
    "month_price": _dated("month_price", "price_by_day", decimals={"shown": 3}),
    "month_customers": _dated("month_customers", "customers_by_day"),
    "month_waste": _dated("month_waste", "waste_by_day"),
    "window_sales": _WINDOW,
    "running_sales": _RUNNING,
}

# ---- one mistake at a time -----------------------------------------------------------------------------------------
_HELPERS = {     # right on their own, and only the parts of wrong measures
    "all_lines": _LINE + 'column = "line_id"\nagg = "count"\n',
    "price_sum": _LINE + 'column = "unit_price"\nagg = "sum"\n',
}
WRONG = {        # wrong measure: (its entry, the gold query that shows it, the column of that query)
    "customers_counted": (MEASURES["customers"].replace('"count_distinct"', '"count"'), "lines", "customers"),
    "customers_by_order": (MEASURES["customers"].replace('"customer_id"', '"order_no"'), "lines", "customers"),
    "margin_swapped": ('agg = "ratio"\nnumerator = "revenue"\ndenominator = "profit"\nscale = 100\n', "margin", "margin_pct"),
    "margin_unscaled": (MEASURES["margin_pct"].replace("scale = 100\n", ""), "margin", "margin_pct"),
    "gift_share_of_all": (MEASURES["gift_share"].replace('"sales"', '"all_lines"'), "lines", "gift_share"),
    "profit_without_loss": ('agg = "combine"\nterms = { revenue = 1, cost = -1 }\n', "margin", "profit"),
    "profit_plus_cost": ('agg = "combine"\nterms = { revenue = 1, cost = 1, loss = -1 }\n', "margin", "profit"),
    "revenue_with_transfers": (MEASURES["revenue"].replace(_NO_TRANSFER, ""), "margin", "revenue"),
    "paid_lines_from_zero": (MEASURES["paid_lines"].replace("min_exclusive", "min_inclusive"), "lines", "paid_lines"),
    "paid_gifts": (MEASURES["paid_lines"].replace("[false]", "[true]"), "lines", "paid_lines"),
    "sales_by_utc_day": (MEASURES["sales_by_day"].replace('timezone = "Asia/Seoul"\n', ""), "month_sales", "shown"),
    "january_without_31": (MEASURES["january_waste"].replace("max_inclusive", "max_exclusive"), "january", "pieces"),
    "avg_price_with_nulls": ('agg = "ratio"\nnumerator = "price_sum"\ndenominator = "all_lines"\n', "lines", "avg_price"),
}
_CLASS_AVERAGE = """round(avg(100 * (coalesce(o.revenue, 0) - coalesce(o.cost, 0) - coalesce(w.loss, 0))
             / nullif(o.revenue, 0)), 2) AS margin_pct"""
WRONG_SQL = {    # mistake: (gold query, old text, new text, the measure to be named)
    "count_for_distinct": ("lines", "count(DISTINCT o.customer_id)", "count(o.customer_id)", "customers"),
    "distinct_orders": ("lines", "count(DISTINCT o.customer_id)", "count(DISTINCT o.order_no)", "customers"),
    "swapped": ("margin", "round(100 * (coalesce(o.revenue, 0) - coalesce(o.cost, 0) - coalesce(w.loss, 0)) / nullif(o.revenue, 0), 2)",
                "round(100 * o.revenue / nullif(coalesce(o.revenue, 0) - coalesce(o.cost, 0) - coalesce(w.loss, 0), 0), 2)", "margin_pct"),
    "scale": ("margin", "round(100 * ", "round(", "margin_pct"),
    "denominator_filter": ("lines", "nullif(count(*) FILTER (WHERE o.entry_type = 'SALE'), 0)", "nullif(count(o.line_id), 0)", "gift_share"),
    "average_of_ratios": ("margin_class", SQL["margin_class"].split("END AS profit,\n       ")[1].split("\nFROM")[0], _CLASS_AVERAGE,
                          "margin_pct"),
    "term_left_out": ("margin", " - coalesce(w.loss, 0) END", " END", "profit"),
    "sign": ("margin", "- coalesce(o.cost, 0) - coalesce(w.loss, 0) END", "+ coalesce(o.cost, 0) - coalesce(w.loss, 0) END", "profit"),
    "transfers": ("margin", "WHERE entry_type <> 'TRANSFER' ", "", "revenue"),
    "bound": ("lines", "o.amount > 0", "o.amount >= 0", "paid_lines"),
    "gifts": ("lines", "WHERE NOT o.is_gift", "WHERE o.is_gift", "paid_lines"),
    "utc_months": ("month_sales", "date_trunc('month', o.ordered_at AT TIME ZONE 'Asia/Seoul')",
                   "date_trunc('month', o.ordered_at AT TIME ZONE 'UTC')", "sales_by_day"),
    "last_day": ("january", "< DATE '2026-02-01'", "< DATE '2026-01-31'", "january_waste"),
    "six_thousandths": ("margin", ", 2) AS margin_pct", ", 2) + CASE p.product_id WHEN 'P0017' THEN 0.001 ELSE 0 END AS margin_pct",
                        "margin_pct"),
    "nulls_as_zero": ("lines", "avg(o.unit_price)", "avg(coalesce(o.unit_price, 0))", "avg_price"),
}


# ---- the files ------------------------------------------------------------------------------------------------------
def _toml(value) -> str:
    """A value of a gold entry as inline TOML. JSON writes text, numbers and lists the same way."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {_toml(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    return json.dumps(value)


def text(measures: dict | None = None, gold: dict | None = None, verify: str = "") -> str:
    """crosscheck.toml of the bakery. Without arguments it is the right configuration."""
    entries = [f"[measures.{name}]\n{body}" for name, body in (MEASURES if measures is None else measures).items()]
    for name, g in (GOLD if gold is None else gold).items():
        entries.append(f'[[gold]]\nid = "{name}"\n' + "".join(
            f"{key} = {_toml('gold/' + value + '.sql' if key == 'sql' else value)}\n" for key, value in g.items()))
    return "\n".join([HEAD + (f"\n[verify]\n{verify}" if verify else ""), *entries])


def write(folder: Path, config_text: str, sql: dict | None = None) -> Path:
    """Write the configuration and its gold SQL into a folder and return the path of the configuration."""
    (folder / "gold").mkdir(parents=True, exist_ok=True)
    for name, body in {**SQL, **(sql or {})}.items():
        (folder / "gold" / f"{name}.sql").write_text(body, encoding="utf-8", newline="\n")
    path = folder / "crosscheck.toml"
    path.write_text(config_text, encoding="utf-8", newline="\n")
    return path


def columns_of(gold: dict, columns) -> dict:
    """A gold entry that shows only some of its columns."""
    reduced = {**gold, "map": {c: m for c, m in gold["map"].items() if c in (*gold["key"], *columns)}}
    reduced["cube_query"] = {**gold["cube_query"], "measures": [m for c, m in reduced["map"].items() if c in columns]}
    for setting in ("zero_if_null", "decimals"):
        if setting in gold:
            kept = [c for c in gold[setting] if c in columns]
            reduced[setting] = {c: gold[setting][c] for c in kept} if setting == "decimals" else kept
    return reduced


def one_column(gold: dict, column: str, measure: str, right: str) -> dict:
    """A gold entry reduced to one column, which reads another measure than the right one."""
    return columns_of(json.loads(json.dumps(gold).replace(f"m_{right}.", f"m_{measure}.")), [column])


def local_days(measure: str, zone: str, granularities) -> tuple[dict, dict, dict]:
    """(measures, gold entries, SQL files): the sales by each period on the clock of a zone, between two days that cut a week, a
    month, a quarter and a year."""
    names = {f"{measure}_{period}": period for period in granularities}
    days = [{"date_from": "2026-01-14", "date_to": "2026-04-10"}]
    return ({measure: _DATED + f'timezone = "{zone}"\ncolumn = "amount"\nagg = "sum"\n' + _NO_TRANSFER},
            {name: _dated(name, measure, period, param_sets=days) for name, period in names.items()},
            {name: _by_period("sum(o.amount)", period).replace("Asia/Seoul", zone) for name, period in names.items()})


def wrong_measures() -> tuple[dict, dict]:
    """(measures, gold entries) of WRONG: every wrong measure in a gold query of its own, whose SQL is the right one."""
    gold = {}
    for name, (_body, query, column) in WRONG.items():
        right = GOLD[query]["map"][column].split(".")[0].removeprefix("m_")
        gold[f"w_{name}"] = one_column(GOLD[query], column, name, right)
    return {**_HELPERS, **{name: body for name, (body, _query, _column) in WRONG.items()}}, gold


def wrong_sql() -> tuple[dict, dict]:
    """(SQL files, gold entries) of WRONG_SQL: a right gold entry over a gold SQL file with one mistake."""
    files, gold = {}, {}
    for name, (query, old, new, _measure) in WRONG_SQL.items():
        if old not in SQL[query]:
            raise AssertionError(f"{name}: the text to change is not in {query}")
        files[f"s_{name}"] = SQL[query].replace(old, new)
        gold[f"s_{name}"] = {**GOLD[query], "sql": f"s_{name}"}
    return files, gold


class Bakery(pgfixture.PgFixture):
    """The database of PgFixture with the bakery next to the demo data."""

    def setup(self) -> "Bakery":
        super().setup()
        admin = _admin(self.name)
        try:
            admin.run("CREATE SCHEMA bake")
            for statement in TABLES.split(";\n"):
                if statement.strip():
                    admin.run(statement)
            admin.run(f'GRANT USAGE ON SCHEMA bake TO "{self.check}"')
            admin.run(f'GRANT SELECT ON ALL TABLES IN SCHEMA bake TO "{self.check}"')
            admin.run(f'CREATE SCHEMA bake_out AUTHORIZATION "{self.check}"')
            admin.run("ANALYZE")
        finally:
            admin.close()
        return self
