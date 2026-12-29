"""A made-up shop with a workshop for the tests of lookups (test_v0680_lookup*.py). Every value is computed from the number of
its row, so the data is synthetic and the same in every run.

What the rows are made for: orders with two customer columns that are easy to mix up, an order without a customer (7), one
whose customer is missing (8) and one without a date (30), customers without a country and with an unknown one, countries two
lookups away from an order, order lines whose shop, date and buyer stand on the order, a product that is the parent of
another one, clock entries in three units, entries of the kind NOTE that have a time and no unit, a table of time factors
with integer minutes, a setup table with one row, a routing line with a key of two columns, times whose product with the
minutes does not fit into integer (89).

What each measure has to return was written down twice before the code existed: GOLD holds SQL written by hand (joins,
subqueries, FILTER) and expected() the same numbers from the rows in Python. test_v0680_lookup_pg.py compares the two with
each other and with Cube.
"""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pgfixture
from bakeryworld import _toml
from pgfixture import _admin

D = Decimal

COUNTRY = [("DE", "EU", D("19")), ("FR", "EU", D("20")), ("CH", "EFTA", D("8.1")), ("KR", "ASIA", D("10")), ("XX", None, D("0"))]
CUSTOMER = [(i, ("staff", "new", "loyal", " New")[i % 4], ("DE", "FR", "CH", "KR", "XX", None, "ZZ")[i % 7],
             date(2025, 10, 1) + timedelta(17 * i)) for i in range(1, 13)]
SHOP = [("S1", "north"), ("S2", "north"), ("S3", "south"), ("S4", "south"), ("S5", "south")]
ORDERS = [(i, None if i == 7 else 99 if i == 8 else 1 + i * 5 % 12, 1 + (i * 7 + 4) % 12, None if i % 24 == 0 else f"S{1 + i % 4}",
           None if i == 30 else date(2026, 1, 1) + timedelta(i * 5 % 90)) for i in range(1, 73)]
PRODUCT = [("P1", None, "set", 1200), ("P2", "P1", "set", 350), ("P3", "P1", "part", 75), ("P4", "P2", "part", 20), ("P5", "P2", "part", 5),
           ("P6", "P3", "raw", 1), ("P7", "P4", "raw", 90), ("P8", None, "set", 640), ("P9", "P8", "part", 33), ("P10", "P8", "raw", 8)]
PART_OF = [("P1", "P2", 2), ("P1", "P3", 1), ("P2", "P4", 3), ("P2", "P5", 1), ("P3", "P6", 2), ("P3", "P4", 1), ("P4", "P7", 4),
           ("P8", "P9", 1), ("P8", "P10", 5)]
LINE = [(i, None if i % 40 == 0 else 1 + i * 13 % 72, None if i % 53 == 0 else f"P{1 + i * 7 % 9}", None if i % 29 == 0 else 1 + i * 3 % 7,
         D(i * 37 % 900 + 1) / 10) for i in range(1, 161)]
CENTER = [("W1", False, "mill"), ("W2", False, "mill"), ("W3", True, "lathe"), ("W4", False, "lathe"), ("W5", False, "lathe")]
TIME_FACTOR = [("MIN", 1, 60), ("HOUR", 60, 3600), ("DAY", 1440, 86400)]
SETUP = [(1, "HOUR")]
ROUTING = [(order, line, D((n + 1) * line) / 8) for n, order in enumerate("ABCD") for line in (10, 20, 30)]
ENTRY = [(i, None if i % 60 == 0 else f"W{1 + i * 3 % 4}", "NOTE" if i % 10 == 0 else "RUN", None if i % 10 == 0 else ("MIN", "HOUR", "DAY")[i % 3],
          None if i % 13 == 0 else 1_600_000 if i == 89 else 15 * (1 + i * 5 % 11), None if i % 11 == 0 else 5 * (i % 9),
          date(2026, 1, 3) + timedelta(i * 7 % 80), "ABCD"[i % 4], None if i % 17 == 0 else 40 if i == 33 else 10 * (1 + i % 3),
          None if i % 17 == 0 or i == 33 else 1 + i * 5 % 6) for i in range(1, 121)]

# name: (columns with types, rows). No table has a key constraint, so that a test can repeat a key.
TABLES = {
    "country": ("country_code text, region text, vat numeric(5,2)", COUNTRY),
    "customer": ("customer_id integer, customer_type text, country_code text, joined_on date", CUSTOMER),
    "shops": ("shop_id text, section text", SHOP),
    "orders": ("order_id integer, bill_to_id integer, ship_to_id integer, shop_id text, ordered_on date", ORDERS),
    "product": ("product_id text, parent_id text, section text, weight_g integer", PRODUCT),
    "part_of": ("parent_id text, child_id text, qty integer", PART_OF),
    "order_line": ("line_id integer, order_id integer, product_id text, pieces integer, amount numeric(10,2)", LINE),
    "work_center": ("work_center_no text, blocked boolean, section text", CENTER),
    "time_factor": ("unit_code text, minutes integer, seconds integer", TIME_FACTOR),
    "setup": ("setup_id integer, show_capacity_in text", SETUP),
    "routing_line": ("order_no text, line_no integer, unit_cost numeric(10,3)", ROUTING),
    "capacity_entry": ("entry_no integer, work_center_no text, kind text, cap_unit_code text, run_time integer, setup_minutes integer, "
                       "posted_on date, order_no text, line_no integer, quantity integer", ENTRY),
}


def _sql(value) -> str:
    return "NULL" if value is None else str(value).lower() if isinstance(value, (bool, int, Decimal)) else f"'{value}'"


def statements() -> list[str]:
    """CREATE TABLE and INSERT for every table of the world."""
    out = []
    for name, (columns, rows) in TABLES.items():
        out += [f"CREATE TABLE shop.{name} ({columns})",
                f"INSERT INTO shop.{name} VALUES " + ", ".join(f"({', '.join(map(_sql, row))})" for row in rows)]
    return out


# ---- the configuration ----------------------------------------------------------------------------------------------
SOURCE = """version = 1
[source]
dsn_env = "SXC_PG_DSN"
schemas = ["shop"]
output_schema = "shop_out"
"""
ENTITIES = {   # entity: (table, key)
    "country": ("shop.country", ["country_code"]), "customer": ("shop.customer", ["customer_id"]), "shop": ("shop.shops", ["shop_id"]),
    "order": ("shop.orders", ["order_id"]), "product": ("shop.product", ["product_id"]),
    "part_of": ("shop.part_of", ["parent_id", "child_id"]), "order_line": ("shop.order_line", ["line_id"]),
    "work_center": ("shop.work_center", ["work_center_no"]), "time_factor": ("shop.time_factor", ["unit_code"]),
    "manufacturing_setup": ("shop.setup", ["setup_id"]), "routing_line": ("shop.routing_line", ["order_no", "line_no"]),
    "capacity_entry": ("shop.capacity_entry", ["entry_no"]),
}
LOOKUPS = {    # entity: lookup -> its value in TOML, in both forms
    "order": {"customer": '{ entity = "customer", by = "bill_to_id" }', "country": '{ entity = "country", by = "customer.country_code" }'},
    "order_line": {"buyer": '{ entity = "customer", by = "order.bill_to_id" }', "order": '"order_id"', "product": '"product_id"'},
    "product": {"parent": '{ entity = "product", by = "parent_id" }'},
    "capacity_entry": {"target": '{ entity = "time_factor", by = "setup.show_capacity_in" }',
                       "center": '{ entity = "work_center", by = "work_center_no" }',
                       "unit": '{ entity = "time_factor", by = "cap_unit_code" }', "setup": '{ entity = "manufacturing_setup", only_row = true }',
                       "line": '{ entity = "routing_line", by = ["order_no", "line_no"] }'},
}
REST = """[hierarchies.parts]
edge = "part_of"
node = "product"
parent = "parent_id"
child = "child_id"
quantity = "qty"

[cube]
version = "1.8.47"
port = 0
"""

_ORDER = 'entity = "order"\nby = "shop_id"\nnode = "shop"\n'
_COUNT = _ORDER + 'column = "order_id"\nagg = "count"\n'
_LINE = 'entity = "order_line"\nby = "product_id"\n'
_ENTRY = 'entity = "capacity_entry"\nby = "work_center_no"\nnode = "work_center"\n'
_RUN = _ENTRY + 'column = "run_time"\nfactor = "unit.minutes"\n'
_HOURS = 'divisor = "target.minutes"\n'
_OPEN = 'filter = { kind = ["RUN"], "center.blocked" = [false] }\n'
_DAY = 'date_column = "posted_on"\n'

MEASURES = {
    "new_orders": _COUNT + 'filter = { "customer.customer_type" = ["new"] }\n',
    "new_orders_any": _COUNT + 'filter_normalized = { "customer.customer_type" = ["NEW"] }\n',
    "orders_outside_eu": _COUNT + 'filter_not = { "country.region" = ["EU"] }\n',
    "late_orders": _COUNT + 'filter_range = { "customer.joined_on" = { min_exclusive = 2025-12-25, max_inclusive = 2026-03-20 } }\n',
    "mid_vat_orders": _COUNT + 'filter_range = { "country.vat" = { min_exclusive = 8.1, max_inclusive = 19 } }\n',
    "customer_types": _ORDER + 'column = "customer.customer_type"\nagg = "count_distinct"\n',
    "newest_customer": _ORDER + 'column = "customer.joined_on"\nagg = "max"\n',
    "avg_vat": _ORDER + 'column = "country.vat"\nagg = "avg"\n',
    "shop_pieces": 'entity = "order_line"\nby = "order.shop_id"\nnode = "shop"\ncolumn = "pieces"\nagg = "sum"\n',
    "shop_weight": 'entity = "order_line"\nby = "order.shop_id"\nnode = "shop"\ncolumn = "product.weight_g"\nagg = "sum"\n',
    "line_g": _LINE + 'column = "pieces"\nagg = "sum"\nfactor = "product.weight_g"\nclosure_join = "descendant"\n',
    "line_kg": 'agg = "combine"\nterms = { line_g = 0.001 }\n',
    "grandchildren": 'entity = "product"\nby = "parent.parent_id"\ncolumn = "product_id"\nagg = "count"\n',
    "sales_by_day": _LINE + 'column = "amount"\nagg = "sum"\ndate_column = "order.ordered_on"\n',
    "new_sales_by_day": _LINE + 'column = "amount"\nagg = "sum"\ndate_column = "order.ordered_on"\n'
                                'filter = { "buyer.customer_type" = ["new", "loyal"] }\n',
    "run_minutes": _RUN + 'agg = "sum"\nfilter = { kind = ["RUN"] }\n',
    "setup_hours": _ENTRY + 'column = "setup_minutes"\nagg = "sum"\n' + _HOURS,
    "run_time": _RUN + 'agg = "sum"\n' + _HOURS + _OPEN,
    "avg_run_minutes": _RUN + 'agg = "avg"\nfilter = { kind = ["RUN"] }\n',
    "avg_setup_hours": _ENTRY + 'column = "setup_minutes"\nagg = "avg"\n' + _HOURS,
    "avg_run_time": _RUN + 'agg = "avg"\n' + _HOURS + _OPEN,
    "all_hours": 'agg = "combine"\nterms = { run_time = 1, setup_hours = 1 }\n',
    "used_hours": 'agg = "combine"\nterms = { run_time = -1 }\n',
    "setup_share": 'agg = "ratio"\nnumerator = "setup_hours"\ndenominator = "all_hours"\nscale = 100\n',
    "cost": _ENTRY + 'column = "quantity"\nagg = "sum"\nfactor = "line.unit_cost"\n',
    "run_by_day": _RUN + 'agg = "sum"\n' + _HOURS + _OPEN + _DAY,
    "setup_by_day": _ENTRY + 'column = "setup_minutes"\nagg = "sum"\n' + _HOURS + _DAY,
    "avg_run_by_day": _RUN + 'agg = "avg"\n' + _HOURS + _OPEN + _DAY,
    "all_hours_by_day": 'agg = "combine"\nterms = { run_by_day = 1, setup_by_day = 1 }\n',
    "share_by_day": 'agg = "ratio"\nnumerator = "setup_by_day"\ndenominator = "all_hours_by_day"\nscale = 100\n',
}

# ---- gold SQL, written by hand --------------------------------------------------------------------------------------
_ORDERS = """,
       count(*) FILTER (WHERE c.customer_type = 'new') AS new_orders,
       count(*) FILTER (WHERE upper(btrim(c.customer_type)) = 'NEW') AS new_orders_any,
       count(*) FILTER (WHERE r.region <> 'EU') AS orders_outside_eu,
       count(*) FILTER (WHERE c.joined_on > DATE '2025-12-25' AND c.joined_on < DATE '2026-03-21') AS late_orders,
       count(*) FILTER (WHERE r.vat > 8.1 AND r.vat <= 19) AS mid_vat_orders,
       count(DISTINCT c.customer_type) AS customer_types, max(c.joined_on) AS newest_customer, round(avg(r.vat), 3) AS avg_vat
FROM shop.shops s LEFT JOIN shop.orders o ON o.shop_id = s.shop_id LEFT JOIN shop.customer c ON c.customer_id = o.bill_to_id
LEFT JOIN shop.country r ON r.country_code = c.country_code
"""
_CAPACITY = """,
       sum(e.run_time::bigint * f.minutes) FILTER (WHERE e.kind = 'RUN') AS run_minutes,
       round(sum(e.setup_minutes) / 60.0, 4) AS setup_hours,
       round(sum(e.run_time::numeric * f.minutes / 60) FILTER (WHERE e.kind = 'RUN' AND NOT w.blocked), 4) AS run_time,
       round(avg(e.run_time::numeric * f.minutes) FILTER (WHERE e.kind = 'RUN'), 4) AS avg_run_minutes,
       round(avg(e.setup_minutes) / 60, 4) AS avg_setup_hours,
       round(avg(e.run_time::numeric * f.minutes / 60) FILTER (WHERE e.kind = 'RUN' AND NOT w.blocked), 4) AS avg_run_time,
       round((coalesce(sum(e.run_time::numeric * f.minutes) FILTER (WHERE e.kind = 'RUN' AND NOT w.blocked), 0)
              + sum(e.setup_minutes)) / 60, 4) AS all_hours,
       round(-sum(e.run_time::numeric * f.minutes / 60) FILTER (WHERE e.kind = 'RUN' AND NOT w.blocked), 4) AS used_hours,
       round(100.0 * sum(e.setup_minutes) / nullif(sum(e.setup_minutes) + coalesce(sum(e.run_time::numeric * f.minutes)
             FILTER (WHERE e.kind = 'RUN' AND NOT w.blocked), 0), 0), 3) AS setup_share,
       sum(e.quantity * r.unit_cost) AS cost
FROM shop.work_center w LEFT JOIN shop.capacity_entry e ON e.work_center_no = w.work_center_no
LEFT JOIN shop.time_factor f ON f.unit_code = e.cap_unit_code
LEFT JOIN shop.routing_line r ON r.order_no = e.order_no AND r.line_no = e.line_no
"""
_MONTH = """SELECT e.work_center_no, date_trunc('month', e.posted_on)::date AS month, {} AS shown
FROM shop.capacity_entry e LEFT JOIN shop.time_factor f ON f.unit_code = e.cap_unit_code
JOIN shop.work_center w ON w.work_center_no = e.work_center_no
WHERE e.posted_on BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date){} GROUP BY 1, 2
"""
_RUNS = " AND e.kind = 'RUN' AND NOT w.blocked"
_RUN_HOURS = "coalesce(sum(e.run_time::numeric * f.minutes) FILTER (WHERE e.kind = 'RUN' AND NOT w.blocked), 0)"
_SALES = """SELECT l.product_id, date_trunc('month', o.ordered_on)::date AS month, sum(l.amount) AS shown
FROM shop.order_line l JOIN shop.orders o ON o.order_id = l.order_id
WHERE l.product_id IS NOT NULL AND o.ordered_on BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date){} GROUP BY 1, 2
"""
SQL = {
    "orders": "SELECT s.shop_id" + _ORDERS + "GROUP BY s.shop_id\n",
    "orders_section": "SELECT s.section" + _ORDERS + "GROUP BY s.section\n",
    "shop_lines": """SELECT s.shop_id,
       (SELECT sum(l.pieces) FROM shop.order_line l WHERE l.order_id IN (SELECT o.order_id FROM shop.orders o WHERE o.shop_id = s.shop_id)) AS pieces,
       (SELECT sum(p.weight_g) FROM shop.orders o JOIN shop.order_line l USING (order_id) JOIN shop.product p USING (product_id)
        WHERE o.shop_id = s.shop_id) AS weight
FROM shop.shops s
""",
    "section_lines": """SELECT s.section, sum(l.pieces) AS pieces, sum(p.weight_g) AS weight
FROM shop.shops s LEFT JOIN shop.orders o USING (shop_id) LEFT JOIN shop.order_line l USING (order_id) LEFT JOIN shop.product p USING (product_id)
GROUP BY s.section
""",
    "products": """SELECT p.product_id, sum(l.pieces) * p.weight_g AS grams, sum(l.pieces) * p.weight_g / 1000.0 AS kg,
       (SELECT count(*) FROM shop.product c JOIN shop.product g ON g.parent_id = c.product_id WHERE c.parent_id = p.product_id) AS grandchildren
FROM shop.product p LEFT JOIN shop.order_line l ON l.product_id = p.product_id GROUP BY p.product_id, p.weight_g
""",
    "product_sections": """SELECT p.section, sum(s.grams) AS grams, sum(s.grams) / 1000.0 AS kg, sum(s.grandchildren) AS grandchildren
FROM shop.product p JOIN (SELECT q.product_id,
       (SELECT sum(l.pieces) * q.weight_g FROM shop.order_line l WHERE l.product_id = q.product_id) AS grams,
       (SELECT count(*) FROM shop.product c JOIN shop.product g ON g.parent_id = c.product_id WHERE c.parent_id = q.product_id) AS grandchildren
       FROM shop.product q) s ON s.product_id = p.product_id GROUP BY p.section
""",
    "contents": """WITH RECURSIVE part (whole_id, part_id) AS (
  SELECT parent_id, child_id FROM shop.part_of UNION SELECT part.whole_id, n.child_id FROM part JOIN shop.part_of n ON n.parent_id = part.part_id)
SELECT part.whole_id AS product_id, sum(l.pieces * p.weight_g) AS grams
FROM part JOIN shop.product p ON p.product_id = part.part_id LEFT JOIN shop.order_line l ON l.product_id = p.product_id GROUP BY 1
""",
    "capacity": "SELECT w.work_center_no" + _CAPACITY + "GROUP BY w.work_center_no\n",
    "capacity_section": "SELECT w.section" + _CAPACITY + "GROUP BY w.section\n",
    "month_sales": _SALES.format(""),
    "month_new_sales": _SALES.format(
        " AND EXISTS (SELECT 1 FROM shop.customer c WHERE c.customer_id = o.bill_to_id AND c.customer_type IN ('new', 'loyal'))"),
    "month_run": _MONTH.format("round(sum(e.run_time::numeric * f.minutes / 60), 4)", _RUNS),
    "month_avg_run": _MONTH.format("round(avg(e.run_time::numeric * f.minutes) / 60, 4)", _RUNS),
    "month_setup": _MONTH.format("round(sum(e.setup_minutes) / 60.0, 4)", ""),
    "month_all": _MONTH.format(f"round((coalesce(sum(e.setup_minutes), 0) + {_RUN_HOURS}) / 60, 4)", ""),
    "month_share": _MONTH.format(f"round(100.0 * coalesce(sum(e.setup_minutes), 0) / nullif(coalesce(sum(e.setup_minutes), 0) + {_RUN_HOURS}, 0), 3)", ""),
}

ORDER_COUNTS = ["new_orders", "new_orders_any", "orders_outside_eu", "late_orders", "mid_vat_orders"]
_ORDER_COLUMNS = {name: name for name in [*ORDER_COUNTS, "customer_types", "newest_customer", "avg_vat"]}
_HOUR_COLUMNS = {"run_minutes": None, "setup_hours": 4, "run_time": 4, "avg_run_minutes": 4, "avg_setup_hours": 4, "avg_run_time": 4,
                 "all_hours": 4, "used_hours": 4, "setup_share": 3, "cost": None}


def _shown(sql: str, dimension: str, shown: dict, **more) -> dict:
    """A gold query with one row per value of a dimension. shown: gold column -> measure."""
    key = {"key": "product_id"}.get(dimension.split(".")[1], dimension.split(".")[1])
    key = "product_id" if dimension == "parts_closure.ancestor" else key
    return {"sql": sql, "key": [key], "cube_query": {"dimensions": [dimension], "measures": [f"m_{m}.value" for m in shown.values()]},
            "map": {key: dimension, **{column: f"m_{m}.value" for column, m in shown.items()}}, **more}


def _monthly(sql: str, measure: str, key: str, **more) -> dict:
    cube = f"m_{measure}"
    return {"sql": sql, "key": [key, "month"], "map": {key: f"{cube}.key", "month": f"{cube}.ts.month", "shown": f"{cube}.value"},
            "cube_query": {"dimensions": [f"{cube}.key"], "measures": [f"{cube}.value"], "timeDimensions": [
                {"dimension": f"{cube}.ts", "granularity": "month", "dateRange": [":date_from", ":date_to"]}]},
            "param_sets": [{"date_from": "2026-01-01", "date_to": "2026-04-30"}, {"date_from": "2026-01-10", "date_to": "2026-02-14"}], **more}


_HOURS_SHOWN = {"decimals": {name: places for name, places in _HOUR_COLUMNS.items() if places}}
_LINES_SHOWN = {"grams": "line_g", "kg": "line_kg", "grandchildren": "grandchildren"}
GOLD = {
    "orders": _shown("orders", "shop.shop_id", _ORDER_COLUMNS, zero_if_null=ORDER_COUNTS, decimals={"avg_vat": 3}),
    "orders_section": _shown("orders_section", "shop.section", _ORDER_COLUMNS, zero_if_null=ORDER_COUNTS, decimals={"avg_vat": 3}),
    "shop_lines": _shown("shop_lines", "shop.shop_id", {"pieces": "shop_pieces", "weight": "shop_weight"}),
    "section_lines": _shown("section_lines", "shop.section", {"pieces": "shop_pieces", "weight": "shop_weight"}),
    "products": _shown("products", "product.product_id", _LINES_SHOWN, zero_if_null=["grandchildren"]),
    "product_sections": _shown("product_sections", "product.section", _LINES_SHOWN, zero_if_null=["grandchildren"]),
    "contents": _shown("contents", "parts_closure.ancestor", {"grams": "line_g"}),
    "capacity": _shown("capacity", "work_center.work_center_no", {name: name for name in _HOUR_COLUMNS}, **_HOURS_SHOWN),
    "capacity_section": _shown("capacity_section", "work_center.section", {name: name for name in _HOUR_COLUMNS}, **_HOURS_SHOWN),
    "month_sales": _monthly("month_sales", "sales_by_day", "product_id"),
    "month_new_sales": _monthly("month_new_sales", "new_sales_by_day", "product_id"),
    "month_run": _monthly("month_run", "run_by_day", "work_center_no", decimals={"shown": 4}),
    "month_avg_run": _monthly("month_avg_run", "avg_run_by_day", "work_center_no", decimals={"shown": 4}),
    "month_setup": _monthly("month_setup", "setup_by_day", "work_center_no", decimals={"shown": 4}),
    "month_all": _monthly("month_all", "all_hours_by_day", "work_center_no", decimals={"shown": 4}, zero_if_null=["shown"]),
    "month_share": _monthly("month_share", "share_by_day", "work_center_no", decimals={"shown": 3}),
}


# ---- the same numbers in Python -------------------------------------------------------------------------------------
_CUSTOMERS, _COUNTRIES = {c[0]: c for c in CUSTOMER}, {c[0]: c for c in COUNTRY}
_ORDER_OF, _MINUTES = {o[0]: o for o in ORDERS}, {f[0]: f[1] for f in TIME_FACTOR}
_GRAMS, _COST = {p[0]: p[3] for p in PRODUCT}, {(r[0], r[1]): r[2] for r in ROUTING}
_BLOCKED, _PARENT = {c[0]: c[1] for c in CENTER}, {p[0]: p[1] for p in PRODUCT}


def _round(value, places: int):
    """Half away from zero, as PostgreSQL rounds numeric."""
    step = D(1).scaleb(-places)
    return None if value is None else (abs(value) + step / 2).quantize(step, "ROUND_DOWN").copy_sign(value) if value else D(0)


def _add(values, places: int | None = None):
    found = [D(v) for v in values if v is not None]
    total = sum(found) if found else None
    return total if places is None else _round(total, places)


def _mean(values, places: int):
    found = [D(v) for v in values if v is not None]
    return _round(sum(found) / len(found), places) if found else None


def orders_of(shops) -> tuple:
    """The columns of `orders` for a set of shops."""
    billed = [(_CUSTOMERS.get(o[1]) or (None,) * 4) for o in ORDERS if o[3] in shops]
    countries = [(_COUNTRIES.get(c[2]) or (None,) * 3) for c in billed]
    late = [c[3] for c in billed if c[3] is not None and date(2025, 12, 25) < c[3] <= date(2026, 3, 20)]
    types = [c[1] for c in billed if c[1] is not None]
    return (types.count("new"), sum(t.strip().upper() == "NEW" for t in types), sum(r[1] not in (None, "EU") for r in countries), len(late),
            sum(r[2] is not None and D("8.1") < r[2] <= 19 for r in countries), len(set(types)),
            max((c[3] for c in billed if c[3]), default=None), _mean((r[2] for r in countries), 3))


def lines_of(shops) -> tuple:
    mine = [line for line in LINE if line[1] is not None and _ORDER_OF[line[1]][3] in shops]
    return _add(line[3] for line in mine), _add(_GRAMS.get(line[2]) for line in mine)


def grams(product: str):
    return _add(line[3] * _GRAMS[product] for line in LINE if line[2] == product and line[3] is not None)


def products_of(products) -> tuple:
    total = _add(grams(p) for p in products)
    return total, None if total is None else total / 1000, sum(_PARENT.get(p[1]) in products for p in PRODUCT if p[1])


def contents(whole: str) -> set:
    below = {child for parent, child, _qty in PART_OF if parent == whole}
    return below | {part for child in below for part in contents(child)}


def run(entry, open_only: bool = True):
    """The minutes of a clock entry, None when it is no part of the measure or has no time."""
    left_out = entry[2] != "RUN" or (open_only and _BLOCKED[entry[1]])
    return None if left_out or entry[4] is None else D(entry[4]) * _MINUTES[entry[3]]


def capacity_of(entries) -> tuple:
    """The columns of `capacity` for a list of clock entries that all have a work center."""
    runs, every, setups = [run(e) for e in entries], [run(e, False) for e in entries], [e[5] for e in entries]
    hours, setup = _add(runs), _add(setups)
    both = None if hours is None and setup is None else (hours or 0) + (setup or 0)
    share = _round(100 * (setup or 0) / both, 3) if both else None
    in_hours = [None if v is None else D(v) / 60 for v in (setup, hours, both)]
    return (_add(every), _round(in_hours[0], 4), _round(in_hours[1], 4), _mean(every, 4), _mean((None if s is None else D(s) / 60 for s in setups), 4),
            _mean((None if r is None else r / 60 for r in runs), 4), _round(in_hours[2], 4), None if hours is None else _round(-hours / 60, 4), share,
            _add(e[9] * _COST[e[7], e[8]] for e in entries if e[9] is not None))


def expected(name: str, params: dict | None = None) -> dict:
    """{key: the other columns} of a gold query, from the rows of this file."""
    first, last = (date.fromisoformat(params[side]) for side in ("date_from", "date_to")) if params else (None, None)
    of_shop, sections = ({row[0]: row[column] for row in rows} for rows, column in ((SHOP, 1), (CENTER, 2)))
    if name in ("orders", "orders_section", "shop_lines", "section_lines"):
        groups = {s: {s} for s in of_shop} if name in ("orders", "shop_lines") else {c: {s for s in of_shop if of_shop[s] == c} for c in of_shop.values()}
        return {(key,): (orders_of if name.startswith("orders") else lines_of)(shops) for key, shops in groups.items()}
    if name in ("products", "product_sections"):
        groups = {}
        for p in PRODUCT:
            groups.setdefault(p[0] if name == "products" else p[2], set()).add(p[0])
        return {(key,): products_of(found) for key, found in groups.items()}
    if name == "contents":
        return {(whole,): (_add(map(grams, contents(whole))),) for whole in {parent for parent, _child, _qty in PART_OF}}
    if name in ("capacity", "capacity_section"):
        keys = {c: c for c in sections} if name == "capacity" else sections
        return {(key,): capacity_of([e for e in ENTRY if keys.get(e[1]) == key]) for key in set(keys.values())}
    found: dict[tuple, list] = {}
    if name in ("month_sales", "month_new_sales"):
        for line in LINE:
            order = _ORDER_OF.get(line[1])
            if line[2] and order and order[4] and first <= order[4] <= last:
                buyer = _CUSTOMERS.get(order[1])
                if name == "month_sales" or (buyer and buyer[1] in ("new", "loyal")):
                    found.setdefault((line[2], order[4].replace(day=1)), []).append(line[4])
        return {key: (_add(amounts),) for key, amounts in found.items()}
    for e in ENTRY:
        if e[1] and first <= e[6] <= last and (name not in ("month_run", "month_avg_run") or (e[2] == "RUN" and not _BLOCKED[e[1]])):
            found.setdefault((e[1], e[6].replace(day=1)), []).append(e)
    column = {"month_run": 2, "month_avg_run": 5, "month_setup": 1, "month_all": 6, "month_share": 8}[name]
    out = {key: (capacity_of(entries)[column],) for key, entries in found.items()}
    return {key: (D(0) if name == "month_all" and value is None else value,) for key, (value,) in out.items()}


# ---- the files ------------------------------------------------------------------------------------------------------
def text(measures: dict | None = None, gold: dict | None = None, lookups: dict | None = None, verify: str = "", rest: str = REST) -> str:
    """crosscheck.toml of the world. Without arguments it is the right configuration."""
    found = [SOURCE + (f"\n[verify]\n{verify}" if verify else "")]
    for name, (table, key) in ENTITIES.items():
        entry = f'[entities.{name}]\ntable = "{table}"\nkey = {json.dumps(key)}\n'
        own = (LOOKUPS if lookups is None else lookups).get(name, {})
        found.append(entry + ("[entities.{}.lookup]\n{}".format(name, "".join(f"{key} = {value}\n" for key, value in own.items())) if own else ""))
    found.append(rest)
    found += [f"[measures.{name}]\n{body}" for name, body in (MEASURES if measures is None else measures).items()]
    for name, g in (GOLD if gold is None else gold).items():
        found.append(f'[[gold]]\nid = "{name}"\n' + "".join(
            f"{key} = {_toml('gold/' + value + '.sql' if key == 'sql' else value)}\n" for key, value in g.items()))
    return "\n".join(found)


def write(folder: Path, config_text: str, sql: dict | None = None) -> Path:
    """Write the configuration and its gold SQL into a folder and return the path of the configuration."""
    (folder / "gold").mkdir(parents=True, exist_ok=True)
    for name, body in {**SQL, **(sql or {})}.items():
        (folder / "gold" / f"{name}.sql").write_text(body, encoding="utf-8", newline="\n")
    path = folder / "crosscheck.toml"
    path.write_text(config_text, encoding="utf-8", newline="\n")
    return path


class Shop(pgfixture.PgFixture):
    """The database of PgFixture with the shop next to the demo data."""

    def setup(self) -> "Shop":
        super().setup()
        self.as_owner("CREATE SCHEMA shop", *statements(), f'GRANT USAGE ON SCHEMA shop TO "{self.check}"',
                      f'GRANT SELECT ON ALL TABLES IN SCHEMA shop TO "{self.check}"', f'CREATE SCHEMA shop_out AUTHORIZATION "{self.check}"', "ANALYZE")
        return self

    def as_owner(self, *sql: str) -> None:
        admin = _admin(self.name)
        try:
            for statement in sql:
                admin.run(statement)
        finally:
            admin.close()
