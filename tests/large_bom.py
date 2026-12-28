"""A made-up bill of materials of the size of a company's, the same on every run and every Python version.

Why: a hierarchy with a few hundred lines does not show a limit, a slow statement or a memory that grows with the square
of the rows. The generator takes the size as parameters (Shape) and uses no real data: the keys are numbers (P000123).

The items stand on levels. Finished goods (FG) are on level 0, subassemblies (SUB) on the levels 1 to depth - 1 and raw
material (RAW) below them, so the longest path has `depth` steps. Every item that has a list gets one line to a subassembly
of the next level, `second_sub_percent` of them get a second one, and the rest of its lines are raw material. Neighbours
choose from the same few subassemblies, so many of them are used in several places. `repeated` lines name a pair of items
that has a line already.

Only three quarters of the finished goods have a firm order, as in a company, and the view open_order adds one empty line
for every item. Without it no run could pass: above 2,000 items verify asks a pair test for every key, and an item without
a row in one of its measures leaves the test undecided (references/config.md, "Items without a row in a measure").

write_project() writes a configuration and gold SQL for these tables; load() creates and fills them.
"""

import io
from dataclasses import dataclass
from pathlib import Path

QUANTITIES = ("1", "2", "4", "0.5", "1.25", "3", "12", "0.125")
DAYS = 180                              # the due dates of the orders lie in the first half of 2026


@dataclass(frozen=True)
class Shape:
    finished: int
    subassemblies: int
    raw: int
    lines: int
    depth: int = 12
    second_sub_percent: int = 20
    repeated: int = 0
    seed: int = 68

    @property
    def items(self) -> int:
        return self.finished + self.subassemblies + self.raw


# Their lines, items, pairs and longest path are counted, and stated, in tests/test_large_hierarchy.py (NUMBERS).
COMPANY =Shape(finished=1_600, subassemblies=5_500, raw=8_500, lines=105_000, second_sub_percent=6, repeated=2_000)
CI = Shape(finished=1_500, subassemblies=2_500, raw=8_050, lines=55_000, depth=3, second_sub_percent=15, repeated=500)


class _Numbers:
    """A linear congruential generator: random.Random keeps only random() the same between Python versions."""

    def __init__(self, seed: int):
        self.state = seed

    def below(self, n: int) -> int:
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) % 2 ** 64
        return (self.state >> 33) % n


def key(number: int) -> str:
    return f"P{number:06d}"


def items(shape: Shape) -> list[tuple[str, str, str]]:
    """(key, class, name) of every item: finished goods first, then subassemblies, then raw material."""
    out = []
    for n in range(shape.items):
        kind = "FG" if n < shape.finished else "SUB" if n < shape.finished + shape.subassemblies else "RAW"
        out.append((key(n), kind, f"Item {n}"))
    return out


def lines(shape: Shape) -> list[tuple[int, str, str, str]]:
    """(line number, parent, child, quantity) in the order of the parents, the repeated lines at the end."""
    draw = _Numbers(shape.seed)
    levels = shape.depth - 1
    first_raw = shape.finished + shape.subassemblies
    by_level = [[shape.finished + i for i in range(level, shape.subassemblies, levels)] for level in range(levels)]
    parents = range(first_raw)
    chosen: list[list[int]] = []
    for n in parents:
        position, level = (n, 0) if n < shape.finished else divmod(n - shape.finished, levels)
        below = by_level[level if n < shape.finished else level + 1] if n < shape.finished or level + 1 < levels else []
        found: list[int] = []
        if below:
            for _ in range(2 if draw.below(100) < shape.second_sub_percent else 1):
                child = below[(position * len(below) // max(1, _width(shape, n, by_level, levels)) + draw.below(12)) % len(below)]
                if child not in found:
                    found.append(child)
        chosen.append(found)
    wanted = shape.lines - shape.repeated - sum(map(len, chosen))
    share, extra = divmod(wanted, len(chosen))
    for n, found in enumerate(chosen):
        want = len(found) + share + (n < extra)
        while len(found) < want:
            child = first_raw + (n * 7 + draw.below(400)) % shape.raw
            if child not in found:
                found.append(child)
    out = [(parent, child) for parent, found in enumerate(chosen) for child in found]
    out += [out[draw.below(len(out))] for _ in range(shape.repeated)]
    return [(i + 1, key(p), key(c), QUANTITIES[draw.below(len(QUANTITIES))]) for i, (p, c) in enumerate(out)]


def _width(shape: Shape, n: int, by_level: list, levels: int) -> int:
    """How many items stand on the level of item n."""
    return shape.finished if n < shape.finished else len(by_level[(n - shape.finished) % levels])


def _copy(conn, statement: str, rows) -> None:
    conn.run(statement, stream=io.BytesIO("".join("\t".join(map(str, r)) + "\n" for r in rows).encode("ascii")))


def load(conn, shape: Shape, schema: str) -> None:
    """Create item, bom_line, stock, sales_order and the view open_order in `schema` and fill them (as its owner)."""
    conn.run(f"CREATE TABLE {schema}.item (item_no text PRIMARY KEY, item_class text NOT NULL, name text NOT NULL)")
    conn.run(f"CREATE TABLE {schema}.bom_line (line_no integer PRIMARY KEY, parent_no text NOT NULL REFERENCES {schema}.item, "
             f"child_no text NOT NULL REFERENCES {schema}.item, qty numeric(18,6) NOT NULL)")
    conn.run(f"CREATE TABLE {schema}.stock (item_no text NOT NULL REFERENCES {schema}.item, place text NOT NULL, "
             "qty numeric(18,6) NOT NULL, PRIMARY KEY (item_no, place))")
    conn.run(f"CREATE TABLE {schema}.sales_order (order_no integer PRIMARY KEY, item_no text NOT NULL "
             f"REFERENCES {schema}.item, status text NOT NULL, qty_open numeric(18,6) NOT NULL, due_date date NOT NULL)")
    conn.run(f"CREATE VIEW {schema}.open_order WITH (security_invoker = true) AS "
             f"SELECT order_no, item_no, status, qty_open FROM {schema}.sales_order "
             f"UNION ALL SELECT NULL, item_no, 'FIRM', NULL FROM {schema}.item")
    all_items = items(shape)
    _copy(conn, f"COPY {schema}.item FROM STDIN", all_items)
    _copy(conn, f"COPY {schema}.bom_line FROM STDIN", lines(shape))
    _copy(conn, f"COPY {schema}.stock FROM STDIN",
          ((k, place, n % 97) for n, (k, _c, _n) in enumerate(all_items) for place in ("MAIN", "SUB") if (n + len(place)) % 3))
    _copy(conn, f"COPY {schema}.sales_order FROM STDIN",
          ((n + 1, key(n * 13 % shape.finished), ("FIRM", "PLANNED")[n % 4 == 0], 1 + n % 50,
            f"2026-{1 + n % DAYS // 30:02d}-{1 + n % 28:02d}") for n in range(shape.finished * 5)))
    conn.run(f"CREATE INDEX ON {schema}.bom_line (parent_no)")
    conn.run(f"CREATE INDEX ON {schema}.bom_line (child_no)")
    for table in ("item", "bom_line", "stock", "sales_order"):
        conn.run(f"ANALYZE {schema}.{table}")


CONFIG = """\
version = 1

[source]
dsn_env = "SXC_PG_DSN"
owner_dsn_env = "SXC_PG_OWNER_DSN"
schemas = ["{schema}"]
output_schema = "{out}"
statement_timeout_ms = 600000

[entities.item]
table = "{schema}.item"
key = ["item_no"]

[entities.bom_line]
table = "{schema}.bom_line"
key = ["line_no"]

[entities.stock]
table = "{schema}.stock"
key = ["item_no", "place"]

[entities.open_order]
table = "{schema}.open_order"
key = ["order_no"]

[hierarchies.has_component]
edge = "bom_line"
node = "item"
parent = "parent_no"
child = "child_no"
quantity = "qty"

[[shapes]]
id = "child_exists"
target = "bom_line"
path = "child_no"
class = "item"

[[shapes]]
id = "qty_positive"
target = "bom_line"
path = "qty"
min_exclusive = 0

[measures.on_hand]
entity = "stock"
column = "qty"
agg = "sum"
by = "item_no"

[measures.firm_open]
entity = "open_order"
column = "qty_open"
agg = "sum"
by = "item_no"
filter = {{ status = ["FIRM"] }}
closure_join = "ancestor"

{ontology}[verify]
sweep_k = 20
seed = 7
mutant_bindings = 3
pair_key_budget = 20000
{verify}
[[gold]]
id = "explosion"
sql = "gold/explosion.sql"
key = "item_no"
[gold.cube_query]
dimensions = ["has_component_closure.descendant", "has_component_closure.max_depth", "has_component_closure.path_count", "has_component_descendant.item_class"]
measures = ["has_component_closure.qty"]
filters = [{{ member = "has_component_closure.ancestor", operator = "equals", values = [":root"] }}]
[gold.map]
item_no = "has_component_closure.descendant"
item_class = "has_component_descendant.item_class"
max_depth = "has_component_closure.max_depth"
path_count = "has_component_closure.path_count"
qty = "has_component_closure.qty"
[gold.params.root]
strata = ["top", "mid", "deep"]

[[gold]]
id = "where_used"
sql = "gold/where_used.sql"
key = "item_no"
zero_if_null = ["firm_open"]
[gold.cube_query]
dimensions = ["has_component_closure.ancestor", "has_component_closure.min_depth"]
measures = ["has_component_closure.qty", "m_firm_open.value"]
filters = [{{ member = "has_component_closure.descendant", operator = "equals", values = [":part"] }}]
[gold.map]
item_no = "has_component_closure.ancestor"
min_depth = "has_component_closure.min_depth"
qty = "has_component_closure.qty"
firm_open = "m_firm_open.value"
[gold.params.part]
strata = ["shared", "leaf"]

[[gold]]
id = "stock_by_class"
sql = "gold/stock_by_class.sql"
key = "item_no"
zero_if_null = ["on_hand"]
[gold.cube_query]
dimensions = ["item.item_no"]
measures = ["m_on_hand.value"]
filters = [{{ member = "item.item_class", operator = "equals", values = [":item_class"] }}]
[gold.map]
item_no = "item.item_no"
on_hand = "m_on_hand.value"
[gold.params.item_class]
values_of = "item.item_class"
"""

ONTOLOGY = """\
[ontology]
hierarchy = "has_component"
class_column = "item_class"
classes = { FG = "FinishedGood", SUB = "Subassembly", RAW = "RawMaterial" }
no_children = ["RAW"]

[[ontology.defined]]
name = "ContainsRaw"
kind = "contains_class"
class = "RAW"

"""

GOLD = {"explosion.sql": """\
WITH RECURSIVE edge AS (
  SELECT parent_no, child_no, sum(qty) AS q FROM {schema}.bom_line GROUP BY parent_no, child_no
), walk(node, depth, qty) AS (
  SELECT e.child_no, 1, e.q FROM edge e WHERE e.parent_no = :root
  UNION ALL
  SELECT e.child_no, w.depth + 1, w.qty * e.q FROM walk w JOIN edge e ON e.parent_no = w.node
)
SELECT w.node AS item_no, i.item_class, max(w.depth) AS max_depth, count(*) AS path_count, sum(w.qty) AS qty
FROM walk w LEFT JOIN {schema}.item i ON i.item_no = w.node
GROUP BY w.node, i.item_class
""", "where_used.sql": """\
WITH RECURSIVE edge AS (
  SELECT parent_no, child_no, sum(qty) AS q FROM {schema}.bom_line GROUP BY parent_no, child_no
), up(node, depth, qty) AS (
  SELECT e.parent_no, 1, e.q FROM edge e WHERE e.child_no = :part
  UNION ALL
  SELECT e.parent_no, u.depth + 1, e.q * u.qty FROM up u JOIN edge e ON e.child_no = u.node
), firm AS (
  SELECT item_no, sum(qty_open) AS qty FROM {schema}.sales_order WHERE status = 'FIRM' GROUP BY item_no
)
SELECT u.node AS item_no, min(u.depth) AS min_depth, sum(u.qty) AS qty, coalesce(max(f.qty), 0) AS firm_open
FROM up u LEFT JOIN firm f ON f.item_no = u.node
GROUP BY u.node
""", "stock_by_class.sql": """\
SELECT i.item_no, coalesce(sum(s.qty), 0) AS on_hand
FROM {schema}.item i LEFT JOIN {schema}.stock s ON s.item_no = i.item_no
WHERE i.item_class = :item_class
GROUP BY i.item_no
"""}


def write_project(folder: Path, schema: str, out: str, *, ontology: bool = True, verify: str = "") -> Path:
    """crosscheck.toml and gold/ in `folder`. `verify` holds more lines for [verify], for example a raised limit."""
    (folder / "gold").mkdir(parents=True, exist_ok=True)
    for name, text in GOLD.items():
        (folder / "gold" / name).write_text(text.format(schema=schema), encoding="utf-8", newline="\n")
    path = folder / "crosscheck.toml"
    path.write_text(CONFIG.format(schema=schema, out=out, ontology=ONTOLOGY if ontology else "", verify=verify),
                    encoding="utf-8", newline="\n")
    return path
