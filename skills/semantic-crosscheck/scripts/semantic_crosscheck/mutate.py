"""V4 mutation tests: deliberately broken copies of the generated Cube model.

A suite that passes shows little until it is shown to fail on a wrong model. Each operator patches
one element of a deep copy of the model (a closure-cube member, the WHERE clause of a measure cube, a
measure type, a join); a fresh Cube process serves the copy and the suite has to notice. The suite verify hands
over replays gold items (V1, V2) and V3 items; any failing item kills the mutant, so a kill is not by itself a gold
detection: verify records which kind of item killed it (detection). Before Cube starts,
a witness query counts what the mutation changes on the current data, whatever the suite happens to query.
Witness 0 means the mutant is equivalent on this data: no suite could kill it (with a factor or a divisor there are two
rare exceptions, named in docs/design.md), so it goes to not_proven instead of being run. A mutant with a positive witness that survives fails its check: no replayed suite item detects that
change, and the check names the configuration entry the element comes from.

  operator                    patched element                                  witness (current data)
  closure_depth_shift         <h>_closure.min_depth -> (min_depth) + 1          closure rows
  closure_path_count_one      <h>_closure.path_count -> 1                       pairs with path_count > 1
  closure_qty_single_path     <h>_closure.qty -> (qty) / (path_count)           pairs with path_count > 1 and qty <> 0
  measure_filter_drop         m_<m> SQL without the exact filter                exposed row differences
  measure_normalization_drop  m_<m> SQL comparing raw values                    exposed row differences
  measure_agg_to_max          m_<m>.value type -> max (sum and count only; a    groups of the cube's rows whose sum (or
                              dated count: the maximum of the values as text)   count) differs from their max: each key,
                                                                                the total, and two keys queried together
  dated_shift_one_day         m_<m>.ts -> (ts) + interval '1 day'               rows with a ts (each moves to another day)
  closure_join_swap           <h>_closure join to m_<m> on the other pair end   pairs whose ends join different m_<m>
                                                                                rows, whatever their values
  closure_end_swap            <h>_closure join to <h>_descendant on ancestor    pairs whose ends are different node rows

Measures of the kinds avg, count_distinct, combine and ratio and the settings filter_not, filter_range, timezone, factor and
divisor have operators of their own (evidence.KIND_OPERATORS; evidence.kind_targets says which measure has which). Their
witness is one query (_differing): it computes the value of the measure from the rows of the model and of the mutant, per key, per day of a
key when the rows are dated, and in total, and counts the values that differ.

  measure_average_of_averages    the mean of the quotients of the keys (or days) instead of the quotient of the sums
  measure_average_counts_nulls   rows without a value count in the denominator of an average
  measure_distinct_to_count      count instead of count_distinct
  measure_parts_swap             numerator and denominator exchanged
  measure_scale_drop             the ratio without its scale
  measure_part_filter_drop       one part of a combine or ratio without its filters: <m>.<term>, <m>.numerator, ...
  measure_term_drop / _sign      one term of a combine left out, or with the other sign: <m>.<term>
  measure_filter_not_drop        filter_not without one column: <m>.<column>
  measure_range_drop / _edge     filter_range without one column, or one bound that includes its limit instead of
                                 excluding it or the other way round: <m>.<column>, <m>.<column>.<bound>
  measure_factor_drop            the value of a row without its factor
  measure_divisor_drop           the value of a row without its divisor
  dated_days_in_utc              the days of a measure with a timezone are days in UTC

A row that only the mutant of a filter reads can have the divisor 0. It has no value there, in the witness and in Cube: a filter that keeps
nothing but such rows out is equivalent on this data (without it Cube refuses the query, so nobody overlooks that it is missing), also when
such a row is the only one of its day. An average is the exception: it still counts the row.

No operator exchanges a column for another one: which one could be meant is not known here (column_note).

For undated measures, filter witnesses count the bidirectional bag difference of generated key/value rows.
Dated witnesses count rows that can move the measure plus key/day pairs present in only one row set.
Filter mutants replace cube_gen.where_sql(measure) inside the measure cube's SQL with where_sql of a copy
changed by dataclasses.replace. That is the SQL cube_gen.measure_cube generates for the copy, without needing column
types; only a lookup that nothing but the filter reads stays joined. When the model's SQL does not contain the configured clause, the model came from
another configuration and the mutant becomes an error check, never a silently different test. The
measure_agg_to_max and dated_shift_one_day witnesses read the measure cube's own row SQL from the model.

The closure_join_swap witness counts the pairs whose two ends join different m_<m> rows (a key at one end only, or
two different keys), not the pairs whose ends hold different values. A query that reaches m_<m> through the
closure's many_to_one join gets the measure aggregated over the distinct primary keys of m_<m> in each group (a
multiplied measure in Cube 1.8.47 with the Tesseract planner), so a fork A->B, A->C with 5 at all three parts still
changes the sum grouped by A (from 5 to 10 when the model joins the ancestor, closure_join = "ancestor"; the
other way round for "descendant"); the measure's key is a public dimension; and a NULL at one end against 0 at
the other differs for V1 unless zero_if_null. A pair whose ends join the same row, or none, gives the model and
the mutant the same joined row, so witness 0 is exact.

The closure operators (and closure_join_swap, through the closure its measure joins) are gated like the V1-V3
checks: when build's closure:<h> did not pass, the closure table describes another graph than the source, so their
checks are not_run and listed in not_proven instead of judged.

The suite reports the first item that did not pass. Only a failing item kills the mutant; an item that errors
leaves the mutant unjudged (an error check with reason suite_error naming the item), because a query that could
not run proves nothing about the mutant.

Witness SQL is read-only, takes identifiers from ident/naming or the generated model, and repeats filter values
only as the config-trusted literals of cube_gen.where_sql. Checks and notes carry counts and ids only: the
suite's items must be check ids, and errors keep an exception type or SQLSTATE. A survivor of a suite whose V3 pair
items compare only a sample of their keys is marked sample_blind_possible (it may change only unsampled keys); the
marker never changes a status.

The witness is one statement, so it reads one snapshot in the default READ COMMITTED transaction.
"""

import copy
import dataclasses
import re
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Callable

from . import cube_gen, cube_run, db, evidence, ident, naming
from .result import EXIT_CONFIG, StageError, check_status, reset_append_log

OPERATORS = (
    "closure_depth_shift",
    "closure_path_count_one",
    "closure_qty_single_path",
    "measure_filter_drop",
    "measure_normalization_drop",
    "measure_agg_to_max",
    "dated_shift_one_day",
    "closure_join_swap",
    "closure_end_swap",
)
KIND_OPERATORS = evidence.KIND_OPERATORS
CLOSURE_OPERATORS = frozenset({"closure_depth_shift", "closure_path_count_one", "closure_qty_single_path",
                               "closure_join_swap", "closure_end_swap"})
OUTCOMES = ("killed", "survived", "equivalent", "error", "not_applicable", "not_run")
_CUBE_COLUMN = re.compile(r"^\{CUBE\}\.([a-z_][a-z0-9_]*)$")


@dataclass
class Mutant:
    operator: str
    target: str            # hierarchy or measure name
    model: dict            # mutated deep copy of the generated model
    witness_sql: str       # read-only SQL returning one count
    witness_params: dict   # bound parameters of witness_sql
    config_ref: str        # crosscheck.toml entry the mutated element comes from

    @property
    def check_id(self) -> str:
        return f"v4:{self.operator}:{self.target}"


class MutationError(ValueError):
    """The model lacks the element an operator patches (it was generated from another configuration)."""


class NotApplicable(Exception):
    """The target is configured but absent from this model (a closure cube that was not generated)."""


@dataclass
class _Target:
    operator: str
    target: str
    config_ref: str
    subject: object        # the Hierarchy or Measure being mutated
    make: Callable         # (cfg, model, subject) -> Mutant
    hierarchy: str = ""    # the hierarchy whose closure the mutant reads ("" for none)

    def build(self, cfg, model: dict) -> Mutant:
        return self.make(cfg, model, self.subject)


# ---- model navigation ----------------------------------------------------------------------------
def _named(items: list, name: str, where: str) -> dict:
    for it in items:
        if it.get("name") == name:
            return it
    raise MutationError(f"{where}.{name}")


def _cube(model: dict, name: str) -> dict:
    return _named(model.get("cubes", []), name, "cubes")


def _element(model: dict, cube: str, section: str, name: str) -> dict:
    return _named(_cube(model, cube).get(section, []), name, f"{cube}.{section}")


def _mutated(model: dict, patch: Callable[[dict], None]) -> dict:
    m = copy.deepcopy(model)
    patch(m)
    return m


def _closure_cube(model: dict, h) -> str:
    name = naming.cube_closure(h.name)
    if not any(c.get("name") == name for c in model.get("cubes", [])):
        raise NotApplicable("no closure cube in the model (build the closure, then rerun cube)")
    return name


def _swap_end(join: dict, end: str, other: str, where: str) -> None:
    """Point a closure join at the other end of the pair: '{CUBE}.<end>' must occur exactly once."""
    pattern = re.compile(re.escape("{CUBE}." + end) + r"(?![a-z0-9_])")
    sql = join.get("sql", "")
    if len(pattern.findall(sql)) != 1:
        raise MutationError(where)
    join["sql"] = pattern.sub(lambda _m: "{CUBE}." + other, sql)


def _row_sql(model: dict, cube: str) -> str:
    """The row SQL of a measure cube in the model (what Cube aggregates)."""
    sql = _cube(model, cube).get("sql")
    if not sql:
        raise MutationError(f"{cube}.sql")
    return sql


# ---- witness SQL helpers -------------------------------------------------------------------------
def _closure_sql(cfg, h) -> str:
    return ident.qualified(naming.closure_table(cfg, h.name))


def _counted(m, alias: str = "t") -> str:
    """Rows whose value can move the measure: non-null, and non-zero for sums."""
    col = cube_gen.ref(m.column, alias)
    return f"{col} IS NOT NULL" + (f" AND {col} <> 0" if m.agg == "sum" else "")


def _per_key(cfg, m) -> str:
    """The keys of the configured measure, as SQL with columns k and v (m.agg is validated by config). Its reader compares keys,
    so v leaves out a factor and a divisor."""
    by = cube_gen.ref(m.by)
    return (f"SELECT {by} AS k, {m.agg}({cube_gen.ref(m.column)}) AS v FROM {cube_gen.source(cfg, m)} "
            f"WHERE {cube_gen.where_sql(m)} GROUP BY {by}")


# ---- closure operators ---------------------------------------------------------------------------
def _depth_shift(cfg, model: dict, h) -> Mutant:
    cube = _closure_cube(model, h)

    def patch(mm):
        d = _element(mm, cube, "dimensions", "min_depth")
        d["sql"] = f"({d['sql']}) + 1"
    return Mutant("closure_depth_shift", h.name, _mutated(model, patch),
                  f"SELECT count(*) FROM {_closure_sql(cfg, h)}", {}, f"hierarchies.{h.name}")


def _path_count_one(cfg, model: dict, h) -> Mutant:
    cube = _closure_cube(model, h)

    def patch(mm):
        _element(mm, cube, "dimensions", "path_count")["sql"] = "1"
    return Mutant("closure_path_count_one", h.name, _mutated(model, patch),
                  f"SELECT count(*) FROM {_closure_sql(cfg, h)} WHERE path_count > 1", {}, f"hierarchies.{h.name}")


def _qty_single_path(cfg, model: dict, h) -> Mutant:
    cube = _closure_cube(model, h)

    def patch(mm):
        qty = _element(mm, cube, "measures", "qty")
        paths = _element(mm, cube, "dimensions", "path_count")
        qty["sql"] = f"({qty['sql']}) / ({paths['sql']})"
    return Mutant("closure_qty_single_path", h.name, _mutated(model, patch),
                  f"SELECT count(*) FROM {_closure_sql(cfg, h)} WHERE path_count > 1 AND qty <> 0", {},
                  f"hierarchies.{h.name}")


def _end_swap(cfg, model: dict, h) -> Mutant:
    """Every column of the descendant copy, its key included, then shows the ancestor's node row: each pair whose two
    ends are different node rows (one of them may be missing from the node table) changes."""
    cube = _closure_cube(model, h)
    desc = naming.cube_descendant(h.name)

    def patch(mm):
        _swap_end(_element(mm, cube, "joins", desc), "descendant", "ancestor", f"{cube}.joins.{desc}")
    node = cfg.entity(h.node, f"hierarchies.{h.name}")
    table, key = ident.qualified(node.table), ident.quote(node.key[0])
    sql = (f"SELECT count(*) FROM {_closure_sql(cfg, h)} p LEFT JOIN {table} a ON a.{key} = p.ancestor "
           f"LEFT JOIN {table} d ON d.{key} = p.descendant WHERE a.{key} IS DISTINCT FROM d.{key}")
    return Mutant("closure_end_swap", h.name, _mutated(model, patch), sql, {}, f"hierarchies.{h.name}")


# ---- measure operators ---------------------------------------------------------------------------
def _divisor_or_null(mutated: dict, m) -> dict:
    """The mutated model, in which a row of m with the divisor 0 has no value. The filter that the mutant lacks can be there to
    leave such rows out, as build asks for: neither its witness nor Cube may stop at a division by zero then."""
    cube, types = _cube(mutated, naming.cube_measure(m.name)), mutated.get("types", {})
    for t in m.sources:
        if t.divisor in types.get(t.entity, {}):
            divisor = cube_gen.exact(cube_gen.ref(t.divisor), types[t.entity][t.divisor])
            cube["sql"] = cube["sql"].replace(f" / {divisor}", f" / NULLIF({divisor}, 0)")
    return mutated


def _rewrite_where(model: dict, m, m2) -> dict:
    """Replace the WHERE clause of m's cube SQL by the one generated for m2 (exactly one occurrence)."""
    cube = naming.cube_measure(m.name)
    old, new = " WHERE " + cube_gen.where_sql(m), " WHERE " + cube_gen.where_sql(m2)
    pattern = re.compile(re.escape(old) + r"(?= GROUP BY |$)")

    def patch(mm):
        c = _cube(mm, cube)
        sql = c.get("sql", "")
        if len(pattern.findall(sql)) != 1:
            raise MutationError(f"{cube}.sql (WHERE clause of measures.{m.name})")
        c["sql"] = pattern.sub(lambda _m: new, sql)
    return _divisor_or_null(_mutated(model, patch), m)


def _filter_witness(cfg, m, m2, original: dict, changed: dict) -> str:
    """Compare generated undated key/value bags; preserve the dated row and key/day witness."""
    if m.agg not in cube_gen.TABLE_KINDS or m.factor or m.divisor:
        return _differing(m, original, changed)
    if not m.date_column:
        # Compare the generated pre-aggregated key/value rows, including NULL and missing keys.
        # EXCEPT ALL is NULL-aware and preserves bag multiplicity in both directions.
        cube = naming.cube_measure(m.name)
        before, after = _row_sql(original, cube), _row_sql(changed, cube)
        return (f"WITH original AS ({before}), mutant AS ({after}) "
                "SELECT (SELECT count(*) FROM (TABLE original EXCEPT ALL TABLE mutant) a)"
                " + (SELECT count(*) FROM (TABLE mutant EXCEPT ALL TABLE original) b)")
    rows, w1, w2 = cube_gen.source(cfg, m), cube_gen.where_sql(m), cube_gen.where_sql(m2)
    grain = [cube_gen.ref(m.by)] + ([f"({cube_gen.ref(m.date_column)})::date"] if m.date_column else [])
    cols = ", ".join(grain)
    only = ("(SELECT count(*) FROM (SELECT {c} FROM {t} WHERE ({a}) IS TRUE "
            "EXCEPT SELECT {c} FROM {t} WHERE ({b}) IS TRUE) x)")
    return (f"SELECT (SELECT count(*) FROM {rows} WHERE ((({w1}) IS TRUE) <> (({w2}) IS TRUE)) AND {_counted(m)})"
            f" + {only.format(c=cols, t=rows, a=w1, b=w2)} + {only.format(c=cols, t=rows, a=w2, b=w1)}")


def _filter_drop(cfg, model: dict, m) -> Mutant:
    m2 = dataclasses.replace(m, filter={})
    changed = _rewrite_where(model, m, m2)
    return Mutant("measure_filter_drop", m.name, changed, _filter_witness(cfg, m, m2, model, changed), {},
                  f"measures.{m.name}")


def _normalization_drop(cfg, model: dict, m) -> Mutant:
    m2 = dataclasses.replace(m, filter={**m.filter, **m.filter_normalized}, filter_normalized={})
    changed = _rewrite_where(model, m, m2)
    return Mutant("measure_normalization_drop", m.name, changed, _filter_witness(cfg, m, m2, model, changed), {},
                  f"measures.{m.name}")


def _agg_to_max(cfg, model: dict, m) -> Mutant:
    """The cube's value measure aggregates the rows of its SQL (pre-aggregated: one row per key; dated: the source
    rows). A query sees the mutation wherever the rows it aggregates give sum (count) != max: within one key, over
    all rows, or over two keys queried together, which happens for two non-zero values or a negative value next to
    another one. The witness counts such keys, plus one for the total and one for such a pair."""
    cube = naming.cube_measure(m.name)
    value = _element(model, cube, "measures", naming.MEASURE_VALUE)
    agg, column = value.get("type"), _CUBE_COLUMN.match(str(value.get("sql", "")))
    if agg not in ("sum", "count") or not column:
        raise MutationError(f"{cube}.measures.{naming.MEASURE_VALUE}")
    rows = _row_sql(model, cube)
    # The rows of a dated count hold the counted column itself. uuid and boolean have no max, and no number is compared with
    # the max of a text or a date, but every type can be written as text.
    as_text = m.dated and agg == "count"

    def patch(mm):
        element = _element(mm, cube, "measures", naming.MEASURE_VALUE)
        element["type"] = "max"
        if as_text:
            element["sql"] = f"({element['sql']})::text"
    differs = f"{agg}(v)::text IS DISTINCT FROM max(v::text)" if as_text else f"{agg}(v) IS DISTINCT FROM max(v)"
    # A dated cube is queried through date windows, which aggregate any run of a key's rows: rows that cancel out
    # over the whole range (5 and -5) still differ inside a window, so there every key with two rows that can move
    # the value counts, not only keys whose rows differ in total.
    window = ""
    if m.dated:
        moving = "v IS NOT NULL" if agg == "count" else "v IS NOT NULL AND v <> 0"
        window = f" OR count(*) FILTER (WHERE {moving}) >= 2" + (" OR count(v) >= 1" if agg == "count" else "")
    sql = (f"WITH r AS (SELECT c.{ident.quote(naming.MEASURE_KEY)} AS k, c.{ident.quote(column.group(1))} AS v "
           f"FROM ({rows}) c), g AS (SELECT {agg}(v) AS w, ({differs}{window}) AS differs FROM r GROUP BY k) "
           f"SELECT count(*) FILTER (WHERE differs)"
           f" + (SELECT CASE WHEN count(*) > 0 AND {differs} THEN 1 ELSE 0 END FROM r)"
           f" + CASE WHEN count(*) FILTER (WHERE w <> 0) >= 2"
           f" OR (count(*) FILTER (WHERE w < 0) >= 1 AND count(w) >= 2) THEN 1 ELSE 0 END FROM g")
    return Mutant("measure_agg_to_max", m.name, _mutated(model, patch), sql, {}, f"measures.{m.name}")


def _join_swap(cfg, model: dict, m) -> Mutant:
    """Each closure row joins the m_<m> row of its configured end; the mutant joins the row of the other end. A pair
    whose ends join different rows (a key at one end only, or two different keys) changes what queries over the closure
    and the measure read, whatever the two values; a pair whose ends join the same row, or none, changes nothing (see
    the module docstring)."""
    h = cfg.hierarchy("", f"measures.{m.name}")
    cube = _closure_cube(model, h)
    mc = naming.cube_measure(m.name)
    other = "descendant" if m.closure_join == "ancestor" else "ancestor"

    def patch(mm):
        _swap_end(_element(mm, cube, "joins", mc), m.closure_join, other, f"{cube}.joins.{mc}")
    keys = f"SELECT c.{ident.quote(naming.MEASURE_KEY)} AS k FROM ({_row_sql(model, mc)}) c" if m.parts else _per_key(cfg, m)
    sql = (f"WITH v AS ({keys}) SELECT count(*) FROM {_closure_sql(cfg, h)} p "
           f"LEFT JOIN v a ON a.k = p.ancestor LEFT JOIN v d ON d.k = p.descendant WHERE a.k IS DISTINCT FROM d.k")
    return Mutant("closure_join_swap", m.name, _mutated(model, patch), sql, {}, f"measures.{m.name}")


def _dated_shift(cfg, model: dict, m) -> Mutant:
    """Every row with a ts lands on another day, which a date window ending on that day (or a day grouping) sees."""
    cube = naming.cube_measure(m.name)

    def patch(mm):
        d = _element(mm, cube, "dimensions", naming.MEASURE_TS)
        d["sql"] = f"({d['sql']}) + interval '1 day'"
    sql = f"SELECT count(*) FROM ({_row_sql(model, cube)}) c WHERE c.{ident.quote(naming.MEASURE_TS)} IS NOT NULL"
    return Mutant("dated_shift_one_day", m.name, _mutated(model, patch), sql, {}, f"measures.{m.name}")


# ---- operators of the new kinds and settings -----------------------------------------------------
def _shown(cube: dict) -> tuple[str, str]:
    """The value of a measure cube as an SQL aggregate over its rows r, and its type in Cube."""
    measures = {m["name"]: m for m in cube.get("measures", [])}

    def aggregate(m: dict) -> str:
        sql = m["sql"].replace("{CUBE}.", "r.")
        if m["type"] == "number":                        # made of other measures of the cube
            return re.sub(r"\{([a-z]+)\}", lambda found: aggregate(measures[found.group(1)]), sql)
        return f"count(DISTINCT {sql})" if m["type"] == "count_distinct" else f"{m['type']}({sql})"
    value = _named(cube.get("measures", []), naming.MEASURE_VALUE, f"{cube['name']}.measures")
    return aggregate(value), value["type"]


def _differing(m, model: dict, changed: dict) -> str:
    """Counts the values of a measure that differ between two models: per key, per key and day when the rows are dated, and
    in total. Sums and quotients differ from one part in 10^9 on, so that the order of floating point numbers and the digits
    of a division are no difference."""
    name, key = naming.cube_measure(m.name), f"r.{ident.quote(naming.MEASURE_KEY)}"
    grouped = [key, "r.sxc_day"] if m.dated else [key]
    sets = f"GROUPING SETS (({', '.join(grouped)}), {f'({key}), ' if m.dated else ''}())"
    label = f"concat_ws('|', grouping({', '.join(grouped)}), {', '.join(f'{g}::text' for g in grouped)})"
    sides = []
    for side in (model, changed):
        value, kind = _shown(_cube(side, name))
        rows = _row_sql(side, name)
        if m.dated:
            rows = f"SELECT q.*, (q.{ident.quote(naming.MEASURE_TS)} AT TIME ZONE 'UTC')::date AS sxc_day FROM ({rows}) q"
        sides.append(f"SELECT {label} AS g, {value} AS v FROM ({rows}) r GROUP BY {sets}")
    differs = "a.v IS DISTINCT FROM b.v"
    if m.agg == "count_distinct":                        # a key without rows has the distinct count 0
        differs = "COALESCE(a.v, 0) <> COALESCE(b.v, 0)"
    elif kind in ("sum", "avg", "number"):
        differs += " AND (abs(a.v - b.v) <= 1e-9 * greatest(abs(a.v), abs(b.v))) IS NOT TRUE"
    # No other cube shows a key or day that these rows lack. With a factor or a divisor a key or day without any value does not count:
    # the filter can be there to keep out the rows that have none, and a gold query by month shows no such day unless its month has
    # no other row.
    if m.dated and not any(t.factor or t.divisor for t in m.sources):
        differs = f"({differs}) OR a.g IS NULL OR b.g IS NULL"
    return f"WITH a AS ({sides[0]}), b AS ({sides[1]}) SELECT count(*) FROM a FULL JOIN b ON a.g = b.g WHERE {differs}"


def _again(cfg, model: dict, m, changed) -> dict:
    """The model with the cube that cube_gen writes for a changed copy of a measure. When the cube of the measure itself is
    not the one in the model, the model came from another configuration."""
    name, types = naming.cube_measure(m.name), model.get("types", {})

    def generated(measure) -> dict:
        cube = cube_gen.composed_cube(cfg, measure, types) if m.parts else cube_gen.measure_cube(cfg, measure, types[m.entity])
        return {k: v for k, v in cube.items() if k != "joins"}
    try:
        old, new = generated(m), generated(changed)
    except KeyError:
        raise MutationError(f"types of the columns of measures.{m.name}") from None
    if old != {k: v for k, v in _cube(model, name).items() if k != "joins"}:
        raise MutationError(f"{name} (measures.{m.name})")

    def patch(mm):
        _cube(mm, name).update(new)
        for join in [j for c in mm["cubes"] for j in c.get("joins", []) if j["name"] == name]:
            if join["relationship"] == cube_gen.node_relationship(m):
                join["relationship"] = cube_gen.node_relationship(changed)
    return _mutated(model, patch)


def _with_parts(m, change: Callable):
    """A copy of a combine or ratio measure whose parts are change(part); a part that becomes None is left out."""
    return dataclasses.replace(m, parts=[p for p in map(change, m.parts) if p is not None])


def _is_part(part, name: str) -> bool:
    return name == (part.measure.name if part.role == "term" else part.role)


def _bare(t):
    """A measure over a table without its filters."""
    return dataclasses.replace(t, filter={}, filter_normalized={}, filter_not={}, filter_range={})


def _average_of_averages(cfg, model: dict, m, _name: str) -> dict:
    """The rows of the cube are its keys, or its days of a key when they are dated; the mutant takes the mean of their
    quotients, in which every key or day counts the same."""
    cube, (numerator, denominator) = naming.cube_measure(m.name), naming.MEASURE_PARTS
    rows = _row_sql(model, cube)
    if m.dated:
        key, ts = naming.MEASURE_KEY, naming.MEASURE_TS
        rows = (f"SELECT json_build_array(d.{key}, d.{ts})::text AS {naming.PK}, d.{key}, d.{ts}, sum(d.{numerator}) AS {numerator}, "
                f"sum(d.{denominator}) AS {denominator} FROM (SELECT q.{key}, date_trunc('day', q.{ts} AT TIME ZONE 'UTC') "
                f"AT TIME ZONE 'UTC' AS {ts}, q.{numerator}, q.{denominator} FROM ({rows}) q) d GROUP BY d.{key}, d.{ts}")

    def patch(mm):
        value = _element(mm, cube, "measures", naming.MEASURE_VALUE)
        value.update(type="avg", sql=value["sql"].replace("{" + numerator + "}", "{CUBE}." + numerator)
                     .replace("{" + denominator + "}", "{CUBE}." + denominator))
        _cube(mm, cube)["sql"] = rows
    return _mutated(model, patch)


def _average_counts_nulls(cfg, model: dict, m, _name: str) -> dict:
    cube, end = naming.cube_measure(m.name), f" AS {naming.MEASURE_PARTS[1]}"
    counted = cube_gen.amount(m, "count", {}, True, m.dated) + end
    if _row_sql(model, cube).count(counted) != 1:
        raise MutationError(f"{cube}.sql (the rows that measures.{m.name} counts)")

    def patch(mm):
        c = _cube(mm, cube)
        c["sql"] = c["sql"].replace(counted, ("1" if m.dated else "count(*)") + end)
    return _mutated(model, patch)


def _parts_swap(cfg, model: dict, m, _name: str) -> dict:
    cube = naming.cube_measure(m.name)

    def patch(mm):
        numerator, denominator = (_element(mm, cube, "measures", part) for part in naming.MEASURE_PARTS)
        numerator["sql"], denominator["sql"] = denominator["sql"], numerator["sql"]
    return _mutated(model, patch)


def _range_edge(m, name: str):
    """A copy of a measure whose bound <column>.<bound> includes its limit instead of excluding it, or the other way round."""
    column, _, bound = name.rpartition(".")              # the column can be <lookup>.<column>
    side, _, kind = bound.partition("_")
    other = f"{side}_{'exclusive' if kind == 'inclusive' else 'inclusive'}"
    bounds = {other if b == bound else b: v for b, v in m.filter_range[column].items()}
    return dataclasses.replace(m, filter_range={**m.filter_range, column: bounds})


def _without(values: dict, column: str) -> dict:
    return {c: v for c, v in values.items() if c != column}


def _utc(m):
    if m.parts:
        return _with_parts(m, lambda p: dataclasses.replace(p, measure=dataclasses.replace(p.measure, timezone="")))
    return dataclasses.replace(m, timezone="")


def _flipped(m, name: str):
    return _with_parts(m, lambda p: dataclasses.replace(p, factor=-p.factor) if _is_part(p, name) else p)


# operator -> (cfg, model, measure, name of the part) -> the mutated model
_KIND_OPS = {
    "measure_average_of_averages": _average_of_averages,
    "measure_average_counts_nulls": _average_counts_nulls,
    "measure_distinct_to_count": lambda cfg, model, m, _name: _again(cfg, model, m, dataclasses.replace(m, agg="count")),
    "measure_parts_swap": _parts_swap,
    "measure_scale_drop": lambda cfg, model, m, _name: _again(cfg, model, m, dataclasses.replace(m, scale=Decimal(1))),
    "measure_part_filter_drop": lambda cfg, model, m, name: _divisor_or_null(_again(cfg, model, m, _with_parts(
        m, lambda p: dataclasses.replace(p, measure=_bare(p.measure)) if _is_part(p, name) else p)), m),
    "measure_term_drop": lambda cfg, model, m, name: _again(cfg, model, m, _with_parts(
        m, lambda p: None if _is_part(p, name) else p)),
    "measure_term_sign": lambda cfg, model, m, name: _again(cfg, model, m, _flipped(m, name)),
    "measure_filter_not_drop": lambda cfg, model, m, name: _rewrite_where(
        model, m, dataclasses.replace(m, filter_not=_without(m.filter_not, name))),
    "measure_range_drop": lambda cfg, model, m, name: _rewrite_where(
        model, m, dataclasses.replace(m, filter_range=_without(m.filter_range, name))),
    "measure_range_edge": lambda cfg, model, m, name: _rewrite_where(model, m, _range_edge(m, name)),
    "measure_factor_drop": lambda cfg, model, m, _name: _again(cfg, model, m, dataclasses.replace(m, factor="")),
    "measure_divisor_drop": lambda cfg, model, m, _name: _again(cfg, model, m, dataclasses.replace(m, divisor="")),
    "dated_days_in_utc": lambda cfg, model, m, _name: _divisor_or_null(_again(cfg, model, m, _utc(m)), m),   # filter_range has other bounds
}


def _kind_mutant(operator: str, target: str, cfg, model: dict, m) -> Mutant:
    changed = _KIND_OPS[operator](cfg, model, m, target.partition(".")[2])
    return Mutant(operator, target, changed, _differing(m, model, changed), {}, f"measures.{m.name}")


def column_note(cfg) -> str:
    """The not_proven line for what no operator changes, or "" when no measure is of a kind that it is about."""
    named = [f"measures.{m.name}" for m in cfg.measures.values() if m.agg in ("avg", "count_distinct")]
    return (f"v4: no mutant reads another column, because which one could be meant is not known: only a gold query that compares "
            f"{evidence._cut(named)} shows a wrong one") if named else ""


# ---- selection -----------------------------------------------------------------------------------
_OPS = {
    "closure_depth_shift": (None, _depth_shift),
    "closure_path_count_one": (None, _path_count_one),
    "closure_qty_single_path": (None, _qty_single_path),
    "measure_filter_drop": (lambda m: bool(m.filter), _filter_drop),
    "measure_normalization_drop": (lambda m: bool(m.filter_normalized), _normalization_drop),
    "measure_agg_to_max": (lambda m: m.agg in ("sum", "count", "combine"), _agg_to_max),
    "dated_shift_one_day": (lambda m: m.dated, _dated_shift),
    "closure_join_swap": (lambda m: bool(m.closure_join), _join_swap),
    "closure_end_swap": (None, _end_swap),
}


def selected(cfg) -> tuple[str, ...]:
    """Operators named by verify.mutation_operators ("default" = all that the configuration has, evidence.catalogue), in
    catalogue order; StageError (exit 2) for anything else. The verify stage calls it before any check runs."""
    sel, known = cfg.verify.mutation_operators, evidence.catalogue(cfg)
    if sel == "default":
        return known
    ref = "crosscheck.toml [verify.mutation_operators]"
    if not isinstance(sel, list) or not all(isinstance(s, str) for s in sel):
        raise StageError(f'{ref}: use "default" or a list of operator names', EXIT_CONFIG)
    if not sel:
        raise StageError(f"{ref}: {evidence.NO_OPERATORS}", EXIT_CONFIG)
    unknown = sorted(set(sel) - set(known))
    if unknown and set(unknown) <= set(KIND_OPERATORS):
        raise StageError(f"{ref}: no measure of this configuration has what {', '.join(unknown)} changes; leave it out",
                         EXIT_CONFIG)
    if unknown:
        raise StageError(f"{ref}: unknown operator(s) {unknown} (one of {list(known)})", EXIT_CONFIG)
    return tuple(op for op in known if op in sel)


def left_out(cfg) -> list[str]:
    """The operators of the configuration that verify.mutation_operators does not name."""
    chosen = selected(cfg)
    return [op for op in evidence.catalogue(cfg) if op not in chosen]


def _plan(cfg) -> list[_Target]:
    plan = []
    for op in selected(cfg):
        if op in _KIND_OPS:
            plan.extend(_Target(op, target, f"measures.{m.name}", m, partial(_kind_mutant, op, target))
                        for m in cfg.measures.values() for name, target, _facet in evidence.kind_targets(m) if name == op)
            continue
        applies, make = _OPS[op]
        if applies is None:
            plan.extend(_Target(op, h.name, f"hierarchies.{h.name}", h, make, h.name) for h in cfg.hierarchies.values())
            continue
        for m in cfg.measures.values():
            if applies(m):
                gate = cfg.hierarchy("", f"measures.{m.name}").name if op in CLOSURE_OPERATORS else ""
                plan.append(_Target(op, m.name, f"measures.{m.name}", m, make, gate))
    return plan


def operators(cfg, model: dict) -> list[Mutant]:
    """One mutant per applicable target of every selected operator; the model itself is never modified.

    Targets missing from the model (a closure cube that was not generated) are left out; run_mutants
    reports them in not_proven. A model inconsistent with the configuration raises MutationError.
    """
    out = []
    for t in _plan(cfg):
        try:
            out.append(t.build(cfg, model))
        except NotApplicable:
            continue
    return out


# ---- running -------------------------------------------------------------------------------------
def witness(conn, cfg, mutant: Mutant) -> int:
    """Rows of the current data on which the mutant changes a result (READ ONLY transaction, no open transaction)."""
    with db.read_only(conn, cfg.source.statement_timeout_ms):
        return int(db.scalar(conn, mutant.witness_sql, **mutant.witness_params) or 0)


def closure_status(cfg, out: Path) -> dict[str, str | None]:
    """Status of build's closure:<h> for every hierarchy (None when build did not record it)."""
    return {h: check_status(out, "build", f"closure:{h}") for h in cfg.hierarchies}


def _sqlstate(e: BaseException) -> str:
    arg = e.args[0] if e.args else None
    return arg.get("C", "") if isinstance(arg, dict) else ""


def _rel(path: Path, out: Path) -> str:
    try:
        return path.relative_to(out).as_posix()
    except ValueError:
        return path.name


def verdict(status: str, item: str) -> tuple[str, dict]:
    """Check status and detail of a suite outcome: a failing item kills the mutant (pass), a suite that passes lets it
    survive (fail), and anything else (an item that errored) leaves it unjudged (error)."""
    item = str(item or "")[:200]
    if status == "fail":
        return "pass", {"killed_by": item}
    if status == "pass":
        return "fail", {"killed_by": ""}
    if status == "budget_exceeded":
        return "not_run", {"reason": "suite_budget", "item": item}
    return "error", {"reason": "suite_error", "item": item}


def _judge_raw(cfg, out: Path, mutant: Mutant, n: int, suite) -> tuple[str, dict]:
    """Serve the mutant with a fresh Cube and run the suite: pass when killed, fail when it survives."""
    run_dir = out / "verify" / "mutants" / f"{mutant.operator}__{mutant.target}"
    log = run_dir / "server.log"
    try:
        cube_gen.write_model(mutant.model, run_dir / "model")
        reset_append_log(log)
    except (OSError, ValueError) as e:
        return "error", {"witness": n, "reason": "write", "exception": type(e).__name__}
    try:
        with cube_run.serve(cfg, run_dir, log) as client:
            try:
                status, item = suite(client)
            except Exception as e:  # noqa: BLE001 - the suite failed to run, which is not a kill
                return "error", {"witness": n, "reason": "suite_error", "exception": type(e).__name__}
    except StageError as e:
        return "error", {"witness": n, "reason": "startup", "exit_code": e.exit_code, "log": _rel(log, out)}
    except Exception as e:  # noqa: BLE001 - one broken Cube process must not stop the other mutants
        return "error", {"witness": n, "reason": "cube", "exception": type(e).__name__, "log": _rel(log, out)}
    check, detail = verdict(status, item)
    return check, {"witness": n, **detail}


def _judge(cfg, out: Path, mutant: Mutant, n: int, suite) -> tuple[str, dict]:
    tracked = callable(getattr(suite, "receipt", None))
    if tracked:
        suite.reset()
    status, detail = _judge_raw(cfg, out, mutant, n, suite)
    if tracked:
        receipt = suite.receipt()
        if receipt["executed_items"] == 0:
            receipt = suite.skipped(detail.get("reason", "not_started"))
        detail = {**detail, "coverage": receipt}
    return status, detail


def unrun_coverage(cfg, suite, reason):
    """Describe selected instances without touching their witness SQL or starting Cube."""
    return [{"id": f"v4:{target.operator}:{target.target}", "outcome": "not_run", "reason": reason,
             "coverage": suite.skipped(reason)} for target in _plan(cfg)]


def run_mutants(cfg, out: Path, conn, model: dict, suite, closure: dict | None = None,
                sampled_items=(), coverage: list | None = None, progress=None) -> tuple[list[tuple], list[str]]:
    """Witness, serve and judge every selected mutant.

    suite(client) -> (status, item) runs the gold suite against one CubeClient and returns the first item that does
    not pass: ("fail", item) kills the mutant, ("error", item) leaves it unjudged, ("pass", "") means it survived.
    item must be a check id because it is stored in the result. closure maps each hierarchy to the status of build's
    closure:<h> (default: read from out/build/result.json); the operators on a hierarchy whose closure did not pass
    are not_run. Each observable mutant is served from out/verify/mutants/<operator>__<target>/ (model/*.yml,
    model.json, server.log). Returns (checks, not_proven); checks are (check_id, status, config_ref, detail) tuples as
    in closure.build, and every detail carries the run's summary counts (OUTCOMES).

    sampled_items names the suite's V3 pair items that compare a sample of their keys (fewer than all): the detail of
    a mutant that survives such a suite gets sample_blind_possible = True and sampled_items, because the mutant may
    change only keys outside the samples. It is a marker only and never changes a status.

    progress(number, count, check_id) is called before each selected mutant, also before one that needs no Cube.
    """
    out = Path(out)
    closure = closure_status(cfg, out) if closure is None else closure
    sampled = sorted(str(i) for i in sampled_items or ())
    rows: list[tuple] = []
    not_proven: list[str] = []
    tally = dict.fromkeys(OUTCOMES, 0)

    def record(cid, outcome, detail=None):
        if coverage is None:
            return
        row = {"id": cid, "outcome": outcome}
        detail = detail or {}
        if "coverage" in detail:
            row["coverage"] = detail["coverage"]
        elif callable(getattr(suite, "skipped", None)):
            row["coverage"] = suite.skipped(detail.get("reason", outcome))
        for name in ("reason", "witness", "killed_by", "item"):
            if name in detail:
                row[name] = detail[name]
        coverage.append(row)

    plan = _plan(cfg)
    for number, t in enumerate(plan, 1):
        cid = f"v4:{t.operator}:{t.target}"
        if progress is not None:
            progress(number, len(plan), cid)
        built = closure.get(t.hierarchy) if t.hierarchy else "pass"
        if built != "pass":
            built = built or "missing"
            rows.append((cid, "not_run", f"hierarchies.{t.hierarchy}",
                         {"reason": "closure_not_passed", "hierarchy": t.hierarchy, "build_check": built}))
            not_proven.append(f"{cid}: closure:{t.hierarchy} did not pass in build ({built})")
            tally["not_run"] += 1
            record(cid, "not_run", {"reason": "closure_not_passed"})
            continue
        try:
            mutant = t.build(cfg, model)
        except NotApplicable as e:
            not_proven.append(f"{cid} not run: {e}")
            tally["not_applicable"] += 1
            record(cid, "not_applicable")
            continue
        except MutationError as e:
            rows.append((cid, "error", t.config_ref, {"reason": "model_mismatch", "element": str(e)}))
            tally["error"] += 1
            record(cid, "error", {"reason": "model_mismatch"})
            continue
        try:
            n = witness(conn, cfg, mutant)
        except Exception as e:  # noqa: BLE001 - keep the type and SQLSTATE only (messages can quote values)
            rows.append((cid, "error", t.config_ref, {"reason": "witness", "exception": type(e).__name__,
                                                       "sqlstate": _sqlstate(e)}))
            tally["error"] += 1
            record(cid, "error", {"reason": "witness"})
            continue
        if n == 0:
            not_proven.append(f"{cid} equivalent on this data")
            tally["equivalent"] += 1
            record(cid, "equivalent", {"reason": "data_equivalent", "witness": 0})
            continue
        status, detail = _judge(cfg, out, mutant, n, suite)
        if status == "fail" and sampled:
            detail = {**detail, "sample_blind_possible": True, "sampled_items": sampled}
        outcome = {"pass": "killed", "fail": "survived", "not_run": "not_run"}.get(status, "error")
        tally[outcome] += 1
        rows.append((cid, status, mutant.config_ref, detail))
        record(cid, outcome, detail)
    return [(cid, st, ref, {**detail, "summary": dict(tally)}) for cid, st, ref, detail in rows], not_proven
