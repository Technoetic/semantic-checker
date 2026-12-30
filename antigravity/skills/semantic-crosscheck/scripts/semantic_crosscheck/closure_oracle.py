"""Bounded, independent closure verification from raw edges using exact Python arithmetic.

The builder aggregates frontiers by depth in PostgreSQL. This oracle instead folds descendant summaries in reverse
topological order, using Fraction rather than Decimal's context-sensitive arithmetic. Duplicate source lines form
one summed logical edge; NULL quantities still contribute paths but only non-NULL products contribute to SUM. Without a
quantity column every line counts as 1.
No generated SQL, temporary builder table or recomputation helper participates in the expected result.
expected_quantities() exposes the quantities of the same fold to the counterexample stage (bom_exhaustive oracle).

The fold visits the nodes from the leaves up. The rows of one ancestor are compared as soon as its descendants are
complete, and the descendants of a node are dropped when its last parent has read them, so the memory holds what is still
needed and not every pair twice.

Resource limits and unsupported inputs produce not_run, never a partial PASS. The limits on size are keys of [verify]
(KEYS), and closure_limits.py says before verify runs which hierarchy is above them. Cycles fail error mode. Report mode
removes every logical edge whose parent and child lie in the same strongly connected component (self-loops
included), the builder's rule, found here independently by an iterative Tarjan search (Tarjan, "Depth-First Search
and Linear Graph Algorithms", SIAM J. Comput. 1(2), 1972) charged to the operation budget, and then folds what is
left. The removal counts are informational only: the verdict is the exact closure comparison, never agreement with
build's statistics. Results contain counts and fixed reasons only, never endpoint keys or quantities. run() reads
raw edges and the generated closure in one READ ONLY, REPEATABLE READ transaction, without waiting for Cube, and
calculates after it.
"""

from collections import deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from math import lcm
from uuid import UUID

from . import compare, db, ident, naming


@dataclass(frozen=True)
class Limits:
    max_raw_rows: int = 1_000_000
    max_closure_rows: int = 2_000_000
    max_nodes: int = 200_000
    max_pairs: int = 2_000_000
    max_operations: int = 30_000_000
    max_numeric_bits: int = 65_536
    max_decimal_digits: int = 4_096


# The limits a user can change, and the key of [verify] that sets each of them. The other two bound a single number.
KEYS = {"max_raw_rows": "closure_max_lines", "max_nodes": "closure_max_nodes", "max_closure_rows": "closure_max_pairs",
        "max_pairs": "closure_max_pairs", "max_operations": "closure_max_operations"}
CHUNK = 20_000                           # closure rows per FETCH


def limits_of(cfg) -> Limits:
    """The limits that [verify] sets."""
    return Limits(**{name: getattr(cfg.verify, key) for name, key in KEYS.items()})


class _NotProven(Exception):
    def __init__(self, reason, **detail):
        self.detail = {"reason": reason, **detail}


class _DepthLimit(Exception):
    pass


class _CycleError(Exception):
    pass


class _InternalError(Exception):
    """An invariant of the oracle itself broke; reported as error, never folded into a verdict."""

    def __init__(self, reason):
        self.reason = reason


class _Budget:
    def __init__(self, limits):
        self.limits, self.operations = limits, 0

    def check(self, field, amount):
        if amount > getattr(self.limits, field):
            raise _NotProven("budget_exceeded", limit=field)

    def step(self):
        self.operations += 1
        self.check("max_operations", self.operations)

    def number(self, value):
        """The exact value: an int when it is a whole number, else a Fraction (ints are several times faster)."""
        if value is None:
            return None
        if isinstance(value, Decimal):
            if not value.is_finite():
                raise _NotProven("unsupported_quantity")
            _sign, digits, exponent = value.as_tuple()
            # Check before the powers of ten are materialized (Decimal accepts enormous exponents).
            if len(digits) + abs(exponent) > self.limits.max_decimal_digits:
                self.check("max_decimal_digits", len(digits) + abs(exponent))
            numerator, denominator = value.as_integer_ratio()
        elif isinstance(value, int) and not isinstance(value, bool):
            numerator, denominator = value, 1
        else:
            raise _NotProven("unsupported_quantity")
        if max(numerator.bit_length(), denominator.bit_length()) > self.limits.max_numeric_bits:
            self.check("max_numeric_bits", max(numerator.bit_length(), denominator.bit_length()))
        return numerator if denominator == 1 else Fraction(numerator, denominator)

    def fraction(self, value):
        if value is not None:
            self.check("max_numeric_bits", max(value.numerator.bit_length(), value.denominator.bit_length()))

    def add(self, a, b):
        # SQL SUM ignores NULL, and an all-NULL group remains NULL.
        if a is None or b is None:
            return b if a is None else a
        result = a + b
        self.fraction(result)
        return result

    def multiply(self, a, b):
        if a is None or b is None:
            return None
        # Bounds temporary products too; a conservative refusal is preferable to unbounded allocation.
        self.check("max_numeric_bits", max(a.numerator.bit_length() + b.numerator.bit_length(),
                                           a.denominator.bit_length() + b.denominator.bit_length()))
        result = a * b
        self.fraction(result)
        return result


def _key(value):
    if not isinstance(value, (str, int, Decimal, UUID, date)):
        raise _NotProven("unsupported_key")
    if isinstance(value, Decimal) and not value.is_finite():
        raise _NotProven("unsupported_key")
    return value


def _topological(nodes, logical, budget):
    """(children, Kahn's order); the order is shorter than nodes when a cycle (a self-loop included) remains."""
    children, indegree = {}, dict.fromkeys(nodes, 0)
    for (parent, child), quantity in logical.items():
        budget.step()
        children.setdefault(parent, []).append((child, quantity))
        indegree[child] += 1
    ready, order = deque(n for n, degree in indegree.items() if not degree), []
    while ready:
        node = ready.popleft()
        order.append(node)
        for child, _quantity in children.get(node, ()):
            budget.step()
            indegree[child] -= 1
            if not indegree[child]:
                ready.append(child)
    return children, order


def _strong_components(nodes, children, budget):
    """Tarjan's strongly connected components with an explicit stack (no recursion): {node: component id}.

    Every node visit, edge inspection and stack pop is one budgeted step, so the search is O(V + E) and bounded.
    """
    index, low, component, stack, on_stack = {}, {}, {}, [], set()

    def visit(node):
        budget.step()
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        return node, iter(children.get(node, ()))

    for root in nodes:
        if root in index:
            continue
        work = [visit(root)]
        while work:
            node, pending = work[-1]
            for child, _quantity in pending:
                budget.step()
                if child not in index:
                    work.append(visit(child))
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    while True:
                        budget.step()
                        member = stack.pop()
                        on_stack.discard(member)
                        component[member] = index[node]
                        if member == node:
                            break
    return component


def _graph(edges, on_cycle, budget, detail):
    """(children, Kahn's order) of the logical edges: repeated lines summed, edges inside cycles left out in report mode."""
    if on_cycle not in ("error", "report"):
        raise _NotProven("unsupported_on_cycle")   # refused whatever the graph, not only when it has a cycle
    logical, nodes = {}, {}                        # nodes holds every key once, so that equal keys share one object
    nulls = 0
    for parent, child, quantity in edges:
        budget.step()
        if parent is None or child is None:
            nulls += 1
            continue
        pair = (_key(parent), _key(child))
        pair = tuple(nodes.setdefault(k, k) for k in pair)
        budget.check("max_nodes", len(nodes))
        logical[pair] = budget.add(logical.get(pair), budget.number(quantity))
    detail.update(logical_edges=len(logical), null_endpoint_lines=nulls,
                  null_quantity_edges=sum(q is None for q in logical.values()), nodes=len(nodes))
    children, order = _topological(nodes, logical, budget)
    if len(order) == len(nodes):
        return children, order
    if on_cycle == "error":
        raise _CycleError()
    component = _strong_components(nodes, children, budget)
    inside, looped, sizes = [], set(), {}
    for parent, child in logical:
        budget.step()
        if component[parent] == component[child]:
            inside.append((parent, child))
            if parent == child:
                looped.add(parent)
    for node in nodes:
        budget.step()
        sizes[component[node]] = sizes.get(component[node], 0) + 1
    for pair in inside:
        del logical[pair]
    # The builder's cycle_nodes: nodes that reach themselves (a component of two or more nodes, or a self-loop).
    detail.update(cycle_handling="scc_edge_removal", dropped_cycle_edges=len(inside),
                  cycle_nodes=sum(sizes[component[n]] > 1 or n in looped for n in nodes))
    children, order = _topological(nodes, logical, budget)
    if len(order) != len(nodes):
        raise _InternalError("scc_removal_left_cycle")
    return children, order


def _common_denominator(children, max_depth, budget) -> int:
    """D, a denominator that all quantities share, when no number of the fold can reach max_numeric_bits; else 0.

    With N the largest numerator, a path of k steps is at most (N * D)^k over D^k, and a node has at most
    (most children)^k such paths."""
    common, largest = 1, 1
    for found in children.values():
        for _child, quantity in found:
            if quantity is not None:
                common = lcm(common, quantity.denominator)
                largest = max(largest, abs(quantity.numerator))
                if common.bit_length() > 256:
                    return 0
    steps = max_depth + 1
    most = max(map(len, children.values()), default=0)
    bits = steps * (largest.bit_length() + 2 * common.bit_length() + most.bit_length() + 1)
    return common if bits <= budget.limits.max_numeric_bits else 0


def _fold(children, order, max_depth, budget, visit) -> None:
    """visit(ancestor, {descendant: (min_depth, max_depth, path_count, number)}, unit) for every node, descendants first;
    the quantity is number / unit.

    With a common denominator D the numbers of a node of height h are whole numbers over D^h (unit), which are as exact as
    fractions and several times faster; without one they are the quantities themselves and unit is 1.
    Where a child can break no limit, its descendants are merged without asking after each one; otherwise merge() asks
    after each, so that the counted operations and the limit that is named do not depend on the shortcut."""
    readers, height = dict.fromkeys(order, 0), {}
    for found in children.values():
        for child, _quantity in found:
            readers[child] += 1
    common = _common_denominator(children, max_depth, budget)
    limits, summaries, pairs = budget.limits, {}, 0

    def merge(below, child, minimum, maximum, paths, quantity):
        nonlocal pairs
        budget.step()
        if maximum > max_depth:
            raise _DepthLimit()
        previous = below.get(child)
        if previous is None:
            pairs += 1
            budget.check("max_pairs", pairs)
            below[child] = (minimum, maximum, paths, quantity)
        else:
            lo, hi, count, total = previous
            count += paths
            budget.check("max_numeric_bits", count.bit_length())
            below[child] = (min(lo, minimum), max(hi, maximum), count, budget.add(total, quantity))

    for parent in reversed(order):
        below, found = {}, children.get(parent, ())
        tall = height[parent] = max((height[child] + 1 for child, _quantity in found), default=0)
        for child, quantity in found:
            summary, size, known = summaries[child], len(summaries[child]) + 1, len(below)
            own = quantity                       # of the line itself; `quantity` is what the numbers of the child are times
            if common and quantity is not None:
                whole = quantity.numerator * (common // quantity.denominator)              # over D
                own, quantity = whole * common ** (tall - 1), whole * common ** (tall - 1 - height[child])
            if (common and height[child] < max_depth and pairs + size <= limits.max_pairs
                    and budget.operations + size <= limits.max_operations):
                budget.operations += size
                previous = below.get(child)
                if previous is None:
                    below[child] = (1, 1, 1, own)
                else:
                    _lo, hi, count, total = previous
                    below[child] = (1, hi, count + 1, _plus(total, own))
                for descendant, (minimum, maximum, paths, total) in summary.items():
                    product = None if quantity is None or total is None else quantity * total
                    previous = below.get(descendant)
                    if previous is None:
                        below[descendant] = (minimum + 1, maximum + 1, paths, product)
                    else:
                        lo, hi, count, summed = previous
                        below[descendant] = (lo if lo <= minimum else minimum + 1, hi if hi > maximum else maximum + 1,
                                             count + paths, _plus(summed, product))
                pairs += len(below) - known
            else:
                merge(below, child, 1, 1, 1, own)
                for descendant, (minimum, maximum, paths, total) in summary.items():
                    merge(below, descendant, minimum + 1, maximum + 1, paths, budget.multiply(quantity, total))
            readers[child] -= 1
            if not readers[child]:
                del summaries[child]
        visit(parent, below, common ** tall if common else 1)
        if readers[parent]:
            summaries[parent] = below


def _plus(a, b):
    """SQL's SUM of two numbers: NULL adds nothing."""
    return b if a is None else a if b is None else a + b


def _expected(edges, max_depth, on_cycle, budget, detail):
    """{(ancestor, descendant): (min_depth, max_depth, path_count, qty)} of the whole graph."""
    found = {}

    def keep(ancestor, below, unit):
        for descendant, (minimum, maximum, paths, number) in below.items():
            found[(ancestor, descendant)] = minimum, maximum, paths, None if number is None else Fraction(number, unit)

    _fold(*_graph(edges, on_cycle, budget, detail), max_depth, budget, keep)
    return found


class OracleUnavailable(ValueError):
    """The fold cannot give an exact expected answer; `reason` is a fixed word, never a key or a value."""

    def __init__(self, reason):
        super().__init__(f"closure oracle unavailable: {reason}")
        self.reason = reason


def expected_quantities(edges, *, limits=None):
    """{(ancestor, descendant): Fraction} of raw (parent, child, quantity) lines, from the same fold compare_rows uses.

    Duplicate lines are one summed logical edge; reflexive pairs are absent (an acyclic graph has none). A pair whose
    paths all carry a NULL quantity maps to None, as SQL SUM would. Raises OracleUnavailable with reason `cycle`,
    `budget_exceeded`, `unsupported_quantity` or `unsupported_key`; nothing partial is returned.
    """
    budget = _Budget(limits or Limits())
    try:
        budget.check("max_raw_rows", len(edges))
        # A path in a DAG uses each logical edge at most once, so this depth bound never truncates.
        expected = _expected(edges, len(edges), "error", budget, {})
    except _NotProven as e:
        raise OracleUnavailable(e.detail["reason"]) from None
    except _CycleError:
        raise OracleUnavailable("cycle") from None
    return {pair: metrics[3] for pair, metrics in expected.items()}


class _Given:
    """The rows of the generated closure, read once and kept by ancestor in flat lists with exact numbers.

    A row that cannot be compared ends the reading and is kept in `problem` with its number: whether the graph itself
    can be judged comes first."""
    WIDTH = 5                            # descendant, min_depth, max_depth, path_count, qty

    def __init__(self, limits):
        self.budget, self.count, self.problem = _Budget(limits), 0, None
        self.by_ancestor: dict = {}
        self.keys: dict = {}

    def add(self, rows) -> "_Given":
        number, share, by_ancestor = self.budget.number, self.keys.setdefault, self.by_ancestor
        done = self.count
        self.count += len(rows)
        if self.problem:
            return self
        try:
            for ancestor, descendant, minimum, maximum, paths, quantity in rows:
                done += 1
                # A NULL closure endpoint cannot match any valid edge path, but is still an extra actual pair.
                above = None if ancestor is None else _key(ancestor)
                below = None if descendant is None else share(_key(descendant), descendant)
                metrics = number(minimum), number(maximum), number(paths), number(quantity)
                if above in by_ancestor:
                    by_ancestor[above] += (below, *metrics)
                else:
                    by_ancestor[above] = [below, *metrics]
        except _NotProven as e:
            self.problem = done, e
        return self

    def rows(self, ancestor) -> tuple[dict, int]:
        """({descendant: metrics}, repeated rows) of one ancestor, which are then given up. The last of repeated rows
        counts, as in a dictionary of all rows."""
        cells = iter(self.by_ancestor.pop(ancestor, ()))
        found, rows = {}, 0
        for descendant, *metrics in zip(*[cells] * self.WIDTH):
            found[descendant] = tuple(metrics)
            rows += 1
        return found, rows - len(found)


class _Tally:
    """Counts of the comparison, one ancestor at a time."""
    COLUMNS = ("min_depth", "max_depth", "path_count", "qty")

    def __init__(self, given):
        self.given = given
        self.expected = self.matched = self.extra = self.duplicates = 0
        self.mismatches = dict.fromkeys(self.COLUMNS, 0)

    def visit(self, ancestor, below, unit) -> None:
        actual, repeated = self.given.rows(ancestor)
        self.duplicates += repeated
        self.expected += len(below)
        for descendant, metrics in actual.items():
            wanted = below.get(descendant)
            if wanted is None:
                self.extra += 1
                continue
            self.matched += 1
            quantity = metrics[3]
            if quantity is not None:                  # the same fraction over `unit`, the denominator of the expected one
                metrics = *metrics[:3], quantity * unit
            if wanted != metrics:
                for column, a, b in zip(self.COLUMNS, wanted, metrics):
                    self.mismatches[column] += a != b

    def rest(self) -> None:
        """The rows of ancestors that the graph does not have."""
        for ancestor in list(self.given.by_ancestor):
            self.visit(ancestor, {}, 1)


def compare_rows(edges, rows, *, max_depth=32, on_cycle="error", limits=None):
    """Compare raw (parent, child, quantity) lines and CLOSURE_COLUMNS tuples (or a _Given of them); counts only."""
    limits = limits or Limits()
    budget = _Budget(limits)
    given = rows if isinstance(rows, _Given) else _Given(limits).add(rows)
    detail = {"algorithm": "python_exact_reverse_topological", "raw_edge_rows": len(edges), "actual_rows": given.count}
    try:
        budget.check("max_raw_rows", len(edges))
        budget.check("max_closure_rows", given.count)
        tally = _Tally(given)
        _fold(*_graph(edges, on_cycle, budget, detail), max_depth, budget, tally.visit)
        readable, problem = given.problem or (given.count, None)
        room = limits.max_operations - budget.operations
        budget.operations += min(readable, room + 1)
        budget.check("max_operations", budget.operations)
        if problem:
            raise problem
        tally.rest()
        mismatches = {column: n for column, n in tally.mismatches.items() if n}
        detail.update(expected_pairs=tally.expected, matched_pairs=tally.matched, missing_pairs=tally.expected - tally.matched,
                      extra_pairs=tally.extra, duplicate_pairs=tally.duplicates, mismatched_columns=mismatches,
                      empty_graph=not tally.expected, operations=budget.operations)
        failed = detail["missing_pairs"] or detail["extra_pairs"] or tally.duplicates or mismatches
        return ("fail" if failed else "pass"), detail
    except _NotProven as e:
        return "not_run", {**detail, **e.detail, "operations": budget.operations}
    except _DepthLimit:
        return "fail", {**detail, "reason": "depth_limit", "max_depth": max_depth, "operations": budget.operations}
    except _CycleError:
        return "fail", {**detail, "reason": "cycle", "operations": budget.operations}
    except _InternalError as e:
        return "error", {**detail, "reason": e.reason, "operations": budget.operations}


# Two values of one of these types are equal in Python exactly when PostgreSQL calls them equal; character(n), here bpchar,
# after its trailing blanks are gone, which PostgreSQL does not compare and a cast to text removes.
KEY_TYPES = frozenset({"int2", "int4", "int8", "numeric", "text", "varchar", "bpchar", "uuid", "date", "timestamp",
                       "timestamptz", "bool"})
BLANK_PADDED = "bpchar"
# The type under a domain, whose check constraint changes no comparison. A type of the same name in another schema is not it.
KEY_SQL = """WITH RECURSIVE ends(name, type, coll) AS (
        SELECT a.attname, a.atttypid, a.attcollation FROM pg_catalog.pg_attribute a
        WHERE a.attrelid = to_regclass(:table) AND a.attnum > 0 AND NOT a.attisdropped AND a.attname IN (:parent, :child)
        UNION ALL
        SELECT e.name, t.typbasetype, e.coll FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type WHERE t.typtype = 'd'
    )
    SELECT e.name, CASE WHEN n.nspname = 'pg_catalog' THEN t.typname ELSE '' END, coalesce(c.collisdeterministic, true)
    FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type AND t.typtype <> 'd'
    JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
    LEFT JOIN pg_catalog.pg_collation c ON c.oid = e.coll"""


def key_types(conn, edge, h) -> list:
    """[(type under any domain, whether its collation is deterministic) or None] of the parent and the child column.
    Metadata reads classify supported input; they never derive reachability or expected metrics."""
    found = {name: (kind, deterministic) for name, kind, deterministic
             in conn.run(KEY_SQL, table=edge, parent=h.parent, child=h.child) or ()}
    return [found.get(h.parent), found.get(h.child)]


def common_type(ends) -> str:
    """The type of both ends when Python's equality is PostgreSQL's for it, else "": both ends need the same type, a type
    of KEY_TYPES and a deterministic collation (citext, for example, is refused)."""
    parent, child = ends
    return parent[0] if parent and parent == child and parent[0] in KEY_TYPES and parent[1] else ""


class _Once:
    """Rows that are read once: each is given up when it has been used."""

    def __init__(self, rows):
        self.rows = deque(rows)

    def __len__(self):
        return len(self.rows)

    def __iter__(self):
        while self.rows:
            yield self.rows.popleft()


def _comparable(column, kind) -> str:
    """The SQL that reads a key of this type so that Python compares it as PostgreSQL does."""
    return f"CAST({column} AS text)" if kind == BLANK_PADDED else column


def _closure_rows(conn, target, limits, kind):
    """The generated closure as a _Given, read in parts: at most one row more than max_closure_rows."""
    given, left = _Given(limits), limits.max_closure_rows + 1
    columns = [*(_comparable(c, kind) for c in naming.CLOSURE_COLUMNS[:2]), *naming.CLOSURE_COLUMNS[2:]]
    conn.run(f"DECLARE sxc_closure_rows NO SCROLL CURSOR FOR SELECT {', '.join(columns)} FROM {target}")
    while left:
        rows = conn.run(f"FETCH FORWARD {min(CHUNK, left)} FROM sxc_closure_rows") or []
        given.add(rows)
        left -= len(rows)
        if len(rows) < CHUNK:
            break
    conn.run("CLOSE sxc_closure_rows")
    return given


def run(conn, cfg, h, *, limits=None):
    """Read both inputs in one snapshot and compare them; safe sanitized errors use existing compare conventions."""
    limits = limits or limits_of(cfg)
    edge = cfg.entity(h.edge, f"hierarchies.{h.name}").table
    target = ident.qualified(naming.closure_table(cfg, h.name))
    try:
        with db.read_only(conn, timeout_ms=cfg.source.statement_timeout_ms, isolation="repeatable read"):
            kind = common_type(key_types(conn, edge, h))
            if not kind:
                return "not_run", {"reason": "unsupported_key_type_or_collation"}
            columns = [*(_comparable(ident.quote(c), kind) for c in (h.parent, h.child)),
                       ident.quote(h.quantity) if h.quantity else "1"]
            raw = _Once(conn.run(f"SELECT {', '.join(columns)} FROM {ident.qualified(edge)} LIMIT :row_limit",
                                 row_limit=limits.max_raw_rows + 1) or [])
            given = _closure_rows(conn, target, limits, kind)
    except compare.expected_errors() as e:
        return "error", {"reason": "closure_oracle_query_failed", **compare.error_detail(e)}
    return compare_rows(raw, given, max_depth=h.max_depth, on_cycle=h.on_cycle, limits=limits)
