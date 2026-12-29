"""Cube Core data model generated from crosscheck.toml (never edited by hand).

Cubes (names from naming.py):
  <entity>            one per entity: every column with a supported type as a dimension, `count` measure.
                      A single-column key is the primary key (public); a composite key gets a hidden
                      synthetic `sxc_pk` (json_build_array of the key columns, collision free).
                      The node entity of a measure joins one_to_one to that measure's cube.
  <h>_closure         the closure table: ancestor, descendant, min_depth, max_depth, path_count dimensions,
                      `qty` (sum) and `pairs` (count); joins many_to_one to <h>_ancestor / <h>_descendant and to
                      measure cubes declared with closure_join.
  <h>_ancestor / <h>_descendant   copies of the node entity cube (no joins), so both ends can be described.
  m_<measure>         pre-aggregated per grain key: `key` (primary key, public) and `value`
                      (sum -> sum, count -> sum of counts, min -> min, max -> max).
  m_<measure> with date_column   row level: hidden `sxc_pk`, `key`, `ts` (time) and `value`.
      avg, ratio      the same rows with `numerator` and `denominator`, two sums that add up over keys and days; `value` is
                      their quotient, so it is the average of the rows and the ratio of the sums in every group
      combine         like a sum: its rows are those of its terms, each times its factor (undated: added up per key)
      count_distinct  one row per different (key, value) pair (hidden `sxc_pk`, `key`), joined one_to_many; a dated one is
                      row level like any other

Date and timestamp-without-time-zone columns are exposed as `(col::timestamp AT TIME ZONE 'UTC')` so Cube's
UTC date ranges select whole calendar days whatever the session time zone is. A timestamp with time zone gives days in UTC,
unless the measure names a timezone: then `ts` is the clock of that zone.
Rows whose grain column is NULL are not part of a measure (they cannot join to a node).

A measure can name a column of another table as <lookup>.<column> (entities.<name>.lookup). Then its rows come from a derived
table that joins the row of that table by its key (source), under the name <lookup>__<column> (ref). With factor or divisor
the value of a row is a product or a quotient in numeric (row_value).

The model also keeps the column types that the cubes of the kinds avg, count_distinct, combine and ratio and of a measure
with a timezone, a factor or a divisor were built from (`types`, only when there is one), so that a mutation test can
generate such a cube again without a catalog.

The model is a plain dict ({"cubes": [...]}) so mutation tests can patch it; write_model() emits one YAML file
per cube (block style, JSON-quoted scalars) and the dict as model.json next to the model directory.
"""

import datetime
import hashlib
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from . import db, ident, naming, periods

STRING_TYPES = {"text", "character varying", "character", "uuid", "name", "citext"}
FLOAT_TYPES = {"real", "double precision"}   # binary: the last digits depend on who reads them and on the order of addition
WHOLE_TYPES = {"smallint", "integer", "bigint"}     # their products can leave the range that the type holds
NUMBER_TYPES = {"numeric", *WHOLE_TYPES, *FLOAT_TYPES}
DATE_TYPES = {"date", "timestamp without time zone"}
TIMESTAMPTZ = "timestamp with time zone"
TABLE_KINDS = ("sum", "count", "min", "max")     # one value per key; the other kinds need more columns or rows
_BOUNDS = {"min_inclusive": ">=", "min_exclusive": ">", "max_inclusive": "<=", "max_exclusive": "<"}


def _lit(v) -> str:
    """SQL literal for a filter value from the config (text, whole numbers, true or false, validated by config)."""
    if isinstance(v, int):                       # true and false are numbers to Python
        return str(v).lower()
    if any(c in str(v) for c in ident.CUBE_SPECIAL):
        raise ValueError("a filter value with a backslash, {, }, a line break or U+0000 does not reach PostgreSQL unchanged")
    return "'" + str(v).replace("'", "''") + "'"


def cube_type(data_type: str) -> str | None:
    if data_type in STRING_TYPES:
        return "string"
    if data_type in NUMBER_TYPES:
        return "number"
    if data_type in DATE_TYPES or data_type == TIMESTAMPTZ:
        return "time"
    if data_type == "boolean":
        return "boolean"
    return None


def time_sql(expr: str, data_type: str, zone: str = "") -> str:
    """A column as Cube's time dimension, whose days are days in UTC. With a zone it is the clock of that zone, cut to
    milliseconds because Cube ends the last day of a dateRange at 23:59:59.999."""
    if zone:
        return f"(date_trunc('milliseconds', {expr} AT TIME ZONE '{zone}') AT TIME ZONE 'UTC')"
    return expr if data_type == TIMESTAMPTZ else f"({expr}::timestamp AT TIME ZONE 'UTC')"


# information_schema.columns leaves out materialized views. The types are named here as it names those of a table (a
# domain by its base type), and a column counts only when the role may read it.
_MATERIALIZED_COLUMNS = """SELECT a.attname::text, CASE WHEN t.typelem <> 0 AND t.typlen = -1 THEN 'ARRAY'
         WHEN n.nspname = 'pg_catalog' THEN pg_catalog.format_type(t.oid, NULL) ELSE 'USER-DEFINED' END
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace s ON s.oid = c.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
JOIN pg_catalog.pg_type d ON d.oid = a.atttypid
JOIN pg_catalog.pg_type t ON t.oid = CASE WHEN d.typtype = 'd' THEN d.typbasetype ELSE d.oid END
JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
WHERE s.nspname = :s AND c.relname = :t AND c.relkind = 'm'
  AND pg_catalog.has_column_privilege(c.oid, a.attnum, 'SELECT')
ORDER BY a.attnum"""


def columns(conn, table: str) -> list[tuple[str, str]]:
    """[(column, data_type)] in ordinal order, for a table, a view or a materialized view."""
    schema, name = ident.split(table)
    rows = conn.run("""SELECT column_name, data_type FROM information_schema.columns
                       WHERE table_schema = :s AND table_name = :t ORDER BY ordinal_position""", s=schema, t=name)
    return [(r[0], r[1]) for r in rows or conn.run(_MATERIALIZED_COLUMNS, s=schema, t=name)]


def _bound_sql(bound: str, value: Decimal | datetime.date, zone: str) -> str:
    """The comparison of a bound of filter_range. A day is all of its moments: on a timestamp, max_inclusive = a day ends
    where the next day starts. PostgreSQL ignores the zone of the literal unless the column has a time zone."""
    if isinstance(value, Decimal):
        return f"{_BOUNDS[bound]} {value:f}"
    day = periods.later_day(value, 1 if bound in ("min_exclusive", "max_inclusive") else 0)
    return f"{'>=' if bound.startswith('min') else '<'} '{day} 00:00:00 {zone or 'UTC'}'"


# ---- the rows of a measure over a table ------------------------------------------------------------
def ref(column: str, alias: str = "t") -> str:
    """A column that a setting of a measure names, in the rows of source(): t."amount", or t."unit__minutes" for unit.minutes."""
    return f"{alias}.{ident.quote(column.replace('.', '__'))}"


def joins(cfg, entity, columns) -> tuple[str, Callable[[str], str]]:
    """The table of an entity as t with a LEFT JOIN for every lookup that these columns need, and what finds a column in it. A
    row whose lookup finds nothing stays, and the columns of the lookup are NULL for it."""
    aliases, sql = {"": "t"}, f"{ident.qualified(entity.table)} t"

    def at(column: str) -> str:
        lookup, _, inner = column.rpartition(".")
        return f"{aliases[lookup]}.{ident.quote(inner)}"
    for n, lookup in enumerate(entity.joined(columns), 1):
        found = cfg.entities[lookup.entity]
        on = " AND ".join(f"l{n}.{ident.quote(key)} = {at(held)}" for key, held in zip(found.key, lookup.by))
        sql += f" LEFT JOIN {ident.qualified(found.table)} l{n} ON {on or 'true'}"
        aliases[lookup.name] = f"l{n}"
    return sql, at


def source(cfg, m, more: dict | None = None) -> str:
    """The rows of a measure over a table as a FROM item with the alias t: the table, or for a measure that reads a lookup a
    derived table with the own columns that the measure and its key need and the looked-up ones, named as ref() names them.
    more: name -> <lookup>.<column>, further columns of the lookups that the measure reads."""
    entity = cfg.entity(m.entity, f"measures.{m.name}")
    if not m.joined:
        return f"{ident.qualified(entity.table)} t"
    sql, at = joins(cfg, entity, m.columns)
    own = [at(column) for column in dict.fromkeys([*m.columns, *entity.key]) if "." not in column]
    looked_up = [f"{at(column)} AS {ident.quote(column.replace('.', '__'))}" for column in m.columns if "." in column]
    looked_up += [f"{at(column)} AS {ident.quote(name)}" for name, column in (more or {}).items()]
    return f"(SELECT {', '.join([*own, *looked_up])} FROM {sql}) t"


def with_lookups(cfg, types: dict) -> dict:
    """types (entity -> column -> type) with the columns that the lookups of an entity add: <lookup>.<column> -> type."""
    return {name: {**own, **{f"{lookup.name}.{column}": kind for lookup in cfg.entities[name].lookup.values()
                             for column, kind in types.get(lookup.entity, {}).items()}} for name, own in types.items()}


def where_clauses(m, alias: str = "t") -> list[str]:
    """The clauses of the WHERE clause of a measure over a table, in order: non-null grain, filter, filter_normalized,
    filter_not, filter_range. A filter value may itself contain ' AND ', so callers that need single clauses use this
    list, never a split of where_sql."""
    parts = [f"{ref(m.by, alias)} IS NOT NULL"]
    for col, vals in m.filter.items():
        parts.append(f"{ref(col, alias)} IN ({', '.join(_lit(v) for v in vals)})")
    for col, vals in m.filter_normalized.items():
        parts.append(f"upper(btrim({ref(col, alias)})) IN ({', '.join(_lit(v) for v in vals)})")
    for col, vals in m.filter_not.items():
        parts.append(f"{ref(col, alias)} NOT IN ({', '.join(_lit(v) for v in vals)})")
    for col, bounds in m.filter_range.items():
        parts += [f"{ref(col, alias)} {_bound_sql(bound, v, m.timezone)}" for bound, v in bounds.items()]
    return parts


def where_sql(m, alias: str = "t") -> str:
    """WHERE clause of a measure over a table (where_clauses)."""
    return " AND ".join(where_clauses(m, alias))


def _pk_dims(key: list, coltypes: dict) -> tuple[list, set]:
    """Primary-key dimension(s) and the set of columns already covered."""
    if len(key) == 1:
        k = key[0]
        return [{"name": k, "sql": f'{{CUBE}}.{ident.quote(k)}', "type": cube_type(coltypes[k]) or "string",
                 "primary_key": True, "public": True}], {k}
    expr = "json_build_array(" + ", ".join(f"{{CUBE}}.{ident.quote(k)}" for k in key) + ")::text"
    return [{"name": naming.PK, "sql": expr, "type": "string", "primary_key": True}], set()


def entity_cube(name: str, ent, cols: list, notes: list) -> dict:
    coltypes = dict(cols)
    for k in ent.key:
        if k not in coltypes:
            raise ValueError(f"entities.{ent.name}: key column {k!r} not found in {ent.table}")
    dims, covered = _pk_dims(ent.key, coltypes)
    for col, dt in cols:
        if col in covered:
            continue
        try:
            ident.check(col)
        except ident.IdentError:
            notes.append(f"{ent.table}: column skipped (not a plain lower-case identifier)")
            continue
        if col == naming.PK:
            notes.append(f"{ent.table}: column {naming.PK} skipped (reserved name)")
            continue
        t = cube_type(dt)
        if t is None:
            notes.append(f"{ent.table}.{col}: type {dt} not exposed")
            continue
        sql = f"{{CUBE}}.{ident.quote(col)}"
        dims.append({"name": col, "sql": time_sql(sql, dt) if t == "time" else sql, "type": t})
    return {"name": name, "sql_table": ent.table, "dimensions": dims, "measures": [{"name": "count", "type": "count"}], "joins": []}


def value_kind(m, cols: dict) -> str:
    """Comparison kind of a measure value (canon.KINDS): min and max keep the kind of their column, so a min over text
    codes is compared as text ('007' != '7') and over dates as time; every other kind of measure is a number."""
    if m.agg not in ("min", "max"):
        return "number"
    return cube_type(cols.get(m.column, "")) or "string"


def value_meta(m, cols: dict) -> dict:
    """What verify reads about a measure value: its comparison kind and, only for a value that comes from a real or double
    precision column, that type (for the next step after a difference), with the column when it is the factor. A value with a
    divisor is compared to a number of decimals."""
    read = [c for c in (m.column, m.factor) if cols.get(c) in FLOAT_TYPES] if m.agg not in ("count", "count_distinct") and not m.divisor else []
    source = {"sxc_type": cols[read[0]], **({"sxc_column": read[0]} if read[0] != m.column else {})} if read else {}
    return {"sxc_kind": value_kind(m, cols), **source}


# ---- measure cubes -------------------------------------------------------------------------------
def exact(sql: str, data_type: str) -> str:
    """A number as numeric, so that a quotient keeps its decimals and does not depend on the order of the rows."""
    return sql + {"numeric": "", "real": "::double precision::numeric"}.get(data_type, "::numeric")


def row_value(m, cols: dict, divided: bool = False) -> str:
    """The value of one row of a measure: its column, times its factor and divided by its divisor. Those are computed as numeric,
    so that 90 / 60 is 1.5 and no product is too large for integer. divided: the value is a part of a quotient."""
    value = ref(m.column)
    if divided or m.factor or m.divisor:
        value = exact(value, cols[m.column])
    return value + "".join(f" {sign} {exact(ref(column), cols[column])}" for sign, column in (("*", m.factor), ("/", m.divisor)) if column)


def widened(m, agg: str, cols: dict, factor: Decimal) -> str:
    """The cast that a sum or count of a measure needs before the factor of a term: 1000 times an integer can be more than an
    integer holds. A factor of 1 or -1 needs none, and neither does a row value that is numeric already (row_value)."""
    whole = agg == "count" or cols[m.column] in WHOLE_TYPES and not (m.factor or m.divisor)
    return "::numeric" if factor not in (1, -1) and whole else ""


def amount(m, agg: str, cols: dict, divided: bool, per_row: bool, factor: Decimal = Decimal(1)) -> str:
    """What one row or one key of a measure adds to a sum, or to a count with agg = count, times the factor of a term.
    divided: the sum is a part of a quotient."""
    if agg == "count":
        col, cast = ref(m.column), widened(m, agg, cols, factor)
        value = f"CASE WHEN {col} IS NULL THEN 0 ELSE 1 END" if per_row else f"count({col})"
    else:
        value, cast = row_value(m, cols, divided), "" if divided else widened(m, agg, cols, factor)
        value = value if per_row else f"sum({value})"
    return value if factor == 1 else f"-{value}" if factor == -1 else f"{value}{cast} * {factor:f}"


def _rows_sql(cfg, m, cols: dict, values: dict, label: str = "") -> str:
    """The rows of a measure over a table: one per key, or one per source row with its id and ts when it is dated.
    values: column -> SQL; label keeps the ids of the rows of several measures apart."""
    ent = cfg.entity(m.entity, f"measures.{m.name}")
    by = ref(m.by)
    select, group = [f"{by} AS {naming.MEASURE_KEY}"], f" GROUP BY {by}"
    if m.date_column:
        row_id = ([_lit(label)] if label else []) + [f"t.{ident.quote(k)}" for k in ent.key]
        ts = time_sql(ref(m.date_column), cols[m.date_column], m.timezone)
        select = [f"json_build_array({', '.join(row_id)})::text AS {naming.PK}", *select, f"{ts} AS {naming.MEASURE_TS}"]
        group = ""
    select += [f"{sql} AS {name}" for name, sql in values.items()]
    return f"SELECT {', '.join(select)} FROM {source(cfg, m)} WHERE {where_sql(m)}{group}"


def _dimension(name: str, kind: str, sql: str = "", **more) -> dict:
    return {"name": name, "sql": sql or f"{{CUBE}}.{name}", "type": kind, **more}


def _cube(m, sql: str, key_type: str, measures: list) -> dict:
    key = _dimension(naming.MEASURE_KEY, key_type)
    if m.dated:
        dims = [_dimension(naming.PK, "string", primary_key=True), key, _dimension(naming.MEASURE_TS, "time")]
    elif m.agg == "count_distinct":
        dims = [_dimension(naming.PK, "string", "json_build_array({CUBE}.key, {CUBE}.v)::text", primary_key=True), key]
    else:
        dims = [{**key, "primary_key": True, "public": True}]
    return {"name": naming.cube_measure(m.name), "sql": sql, "dimensions": dims, "measures": measures, "joins": []}


def _member(name: str, column: str, cube_agg: str, meta: dict | None = None) -> dict:
    return {"name": name, "sql": f"{{CUBE}}.{column}", "type": cube_agg, "meta": meta or {"sxc_kind": "number"}}


def _quotient(scale: Decimal) -> list[dict]:
    """The members of an average or a ratio: a missing numerator is 0, a denominator that is 0 or missing gives NULL."""
    numerator, denominator = naming.MEASURE_PARTS
    value = f"COALESCE({{{numerator}}}, 0){'' if scale == 1 else f' * {scale:f}'} / NULLIF({{{denominator}}}, 0)"
    return [{"name": naming.MEASURE_VALUE, "sql": value, "type": "number", "meta": {"sxc_kind": "number"}},
            *(_member(part, part, "sum") for part in naming.MEASURE_PARTS)]


def measure_cube(cfg, m, cols: dict) -> dict:
    """The cube of a measure over one table. cols: the types of the columns of that table and of its lookups (with_lookups)."""
    key_type = cube_type(cols[m.by]) or "string"
    value, column = naming.MEASURE_VALUE, row_value(m, cols)
    if m.agg == "avg":
        parts = {part: amount(m, agg, cols, True, m.dated) for part, agg in zip(naming.MEASURE_PARTS, ("sum", "count"))}
        return _cube(m, _rows_sql(cfg, m, cols, parts), key_type, _quotient(Decimal(1)))
    if m.date_column:
        return _cube(m, _rows_sql(cfg, m, cols, {"v": column}), key_type, [_member(value, "v", m.agg, value_meta(m, cols))])
    if m.agg == "count_distinct":
        sql = f"SELECT DISTINCT {ref(m.by)} AS {naming.MEASURE_KEY}, {column} AS v FROM {source(cfg, m)} WHERE {where_sql(m)}"
        return _cube(m, sql, key_type, [_member(value, "v", m.agg)])
    reagg = {"sum": "sum", "count": "sum", "min": "min", "max": "max"}[m.agg]
    return _cube(m, _rows_sql(cfg, m, cols, {value: f"{m.agg}({column})"}), key_type,
                 [_member(value, value, reagg, value_meta(m, cols))])


def composed_cube(cfg, m, types: dict) -> dict:
    """The cube of a combine or ratio measure: the rows of its parts below each other. types: entity -> column -> type."""
    column = "v" if m.dated else naming.MEASURE_VALUE
    names = naming.MEASURE_PARTS if m.agg == "ratio" else (column,)
    rows = []
    for part in m.parts:
        t, cols = part.measure, types[part.measure.entity]
        value = amount(t, t.agg, cols, m.agg == "ratio", m.dated, part.factor)
        values = {name: value if name in (part.role, column) else "NULL::numeric" for name in names}
        rows.append(_rows_sql(cfg, t, cols, values, f"{part.role}.{t.name}"))
    sql = " UNION ALL ".join(rows)
    if not m.dated:
        sums = ", ".join(f"sum({name}) AS {name}" for name in names)
        sql = f"SELECT {naming.MEASURE_KEY}, {sums} FROM ({sql}) p GROUP BY {naming.MEASURE_KEY}"
    first = m.parts[0].measure
    return _cube(m, sql, cube_type(types[first.entity][first.by]) or "string",
                 _quotient(m.scale) if m.agg == "ratio" else [_member(naming.MEASURE_VALUE, column, "sum")])


def _type_name(conn, table: str, column: str, data_type: str) -> str:
    """The type of a column as PostgreSQL writes it: information_schema has one word for all enums and the types of extensions, and
    one for all arrays."""
    rows = conn.run("""SELECT pg_catalog.format_type(a.atttypid, a.atttypmod) FROM pg_catalog.pg_attribute a
                       WHERE a.attrelid = to_regclass(:t) AND a.attname = :c AND NOT a.attisdropped""", t=ident.qualified(table),
                    c=column) if data_type in ("USER-DEFINED", "ARRAY") else ()
    return rows[0][0] if rows else data_type


def _check_types(cfg, conn, m, types: dict) -> None:
    """ValueError for a column that the table lacks, and for a setting that the type of its column cannot hold. What a
    v0.67.0 configuration can say is left to PostgreSQL as before."""
    place = f"measures.{m.name}"
    if m.parts:
        keys = {t.name: cube_type(types[t.entity][t.by]) for t in m.sources}
        if len(set(keys.values())) > 1:
            raise ValueError(f"{place}: the keys of its measures have different types ({', '.join(f'{n}: {k}' for n, k in keys.items())}): "
                             "cast one of the columns in a view")
        text = [t.name for t in m.sources if t.agg == "sum" and types[t.entity][t.column] not in NUMBER_TYPES]
        if text:
            raise ValueError(f"{place}: measures.{text[0]} sums a column that is not numeric, so it cannot be a part of another measure")
        return
    cols = types[m.entity]
    for lookup in m.joined:
        for c in lookup.by:
            if c not in cols:
                raise ValueError(f"entities.{m.entity}.lookup.{lookup.name}: {_absent(cfg, m.entity, c)}")
    for c in m.columns:
        if c not in cols:
            raise ValueError(f"{place}: {_absent(cfg, m.entity, c)}")
    needs = [(key, c, {"boolean"}, "a boolean column for true and false") for key in ("filter", "filter_not")
             for c, values in getattr(m, key).items() if isinstance(values[0], bool)]
    for c, bounds in m.filter_range.items():
        number = isinstance(next(iter(bounds.values())), Decimal)
        needs.append((f"filter_range.{c}", c, NUMBER_TYPES if number else DATE_TYPES | {TIMESTAMPTZ},
                      "a numeric column for a number" if number else "a date or timestamp column for a day"))
    if m.agg == "avg":
        needs.append(('agg = "avg"', m.column, NUMBER_TYPES, "a numeric column"))
    for setting in (s for s in ("factor", "divisor") if getattr(m, s)):
        needs += [(setting, getattr(m, setting), NUMBER_TYPES, "a numeric column"), (setting, m.column, NUMBER_TYPES, "a numeric column")]
    if m.agg == "count_distinct":
        needs.append(('agg = "count_distinct"', m.column, STRING_TYPES | NUMBER_TYPES | DATE_TYPES | {TIMESTAMPTZ, "boolean"},
                      "a column with text, numbers, dates, timestamps or booleans"))
    if m.timezone:
        needs.append(("timezone", m.date_column, {TIMESTAMPTZ}, "a date_column of type timestamp with time zone (the days of any "
                                                                "other date_column are those that the table holds: remove timezone)"))
    for setting, c, wanted, what in needs:
        if cols[c] not in wanted:
            held, name = cfg.held(m.entity, c)
            kind, way_out = _type_name(conn, held.table, name, cols[c]), ""
            if setting.endswith('"count_distinct"'):                       # citext takes Yes and YES for one value, text for two
                text = f"text in one spelling, for example lower({name}::text)," if kind.endswith("citext") else "text"
                way_out = f". Cast it to {text} in a view and name the view as the table of the entity"
            raise ValueError(f"{place}: {setting} needs {what}, and {c} has the type {kind}{way_out}")


def _absent(cfg, entity: str, column: str) -> str:
    held, name = cfg.held(entity, column)
    return f"column {name!r} not found in {held.table}"


def _check_zones(cfg, conn) -> None:
    zones = {m.timezone: m.name for m in cfg.measures.values() if m.timezone}
    if zones:
        known = conn.run("SELECT name FROM pg_timezone_names WHERE name = ANY(CAST(:names AS text[]))", names=sorted(zones))
        for zone in sorted(set(zones) - {row[0] for row in known}):
            raise ValueError(f"measures.{zones[zone]}: PostgreSQL knows no timezone {zone}: SELECT name FROM pg_timezone_names "
                             "lists the names that it knows")


def node_relationship(m) -> str:
    """The join of the node cube to the cube of a measure: that of a distinct count has one row per value of a key."""
    return "one_to_many" if m.agg == "count_distinct" else "one_to_one"


def closure_cubes(cfg, h, node_cube: dict, key_type: str) -> list[dict]:
    c = naming.cube_closure(h.name)
    anc, desc = naming.cube_ancestor(h.name), naming.cube_descendant(h.name)
    node_key = cfg.entity(h.node, f"hierarchies.{h.name}").key[0]
    dims = [{"name": "pk", "sql": "json_build_array({CUBE}.ancestor, {CUBE}.descendant)::text", "type": "string", "primary_key": True},
            {"name": "ancestor", "sql": "{CUBE}.ancestor", "type": key_type},
            {"name": "descendant", "sql": "{CUBE}.descendant", "type": key_type},
            {"name": "min_depth", "sql": "{CUBE}.min_depth", "type": "number"},
            {"name": "max_depth", "sql": "{CUBE}.max_depth", "type": "number"},
            {"name": "path_count", "sql": "{CUBE}.path_count", "type": "number"}]
    joins = [{"name": anc, "relationship": "many_to_one", "sql": f"{{CUBE}}.ancestor = {{{anc}}}.{ident.quote(node_key)}"},
             {"name": desc, "relationship": "many_to_one", "sql": f"{{CUBE}}.descendant = {{{desc}}}.{ident.quote(node_key)}"}]
    for m in cfg.measures.values():
        if m.closure_join:
            mc = naming.cube_measure(m.name)
            joins.append({"name": mc, "relationship": "many_to_one", "sql": f"{{CUBE}}.{m.closure_join} = {{{mc}}}.{naming.MEASURE_KEY}"})
    closure = {"name": c, "sql_table": naming.closure_table(cfg, h.name), "dimensions": dims,
               "measures": [{"name": "qty", "sql": "{CUBE}.qty", "type": "sum"}, {"name": "pairs", "type": "count"}],
               "joins": joins}
    copies = []
    for nm in (anc, desc):
        cp = json.loads(json.dumps(node_cube))
        cp["name"], cp["joins"] = nm, []
        copies.append(cp)
    return [closure] + copies


def generate(cfg, conn) -> tuple[dict, list[str]]:
    """Build the model dict from the config and the live catalog. Returns (model, notes)."""
    notes: list[str] = []
    cols = {name: columns(conn, e.table) for name, e in cfg.entities.items()}
    for name, c in cols.items():
        if not c:
            raise ValueError(f"entities.{name}: table {cfg.entities[name].table} not found or not readable")
    cubes = {}
    for name, ent in cfg.entities.items():
        cubes[name] = entity_cube(naming.cube_entity(name), ent, cols[name], notes)
    measure_cubes = []
    types, kept = with_lookups(cfg, {name: dict(c) for name, c in cols.items()}), {}
    _check_zones(cfg, conn)
    for m in sorted(cfg.measures.values(), key=lambda m: bool(m.parts)):       # the parts of a measure before the measure
        _check_types(cfg, conn, m, types)
    for m in cfg.measures.values():
        measure_cubes.append(composed_cube(cfg, m, types) if m.parts else measure_cube(cfg, m, types[m.entity]))
        if m.node and not m.dated:
            mc = naming.cube_measure(m.name)
            node_key = cfg.entities[m.node].key[0]
            if len(cfg.entities[m.node].key) == 1:
                cubes[m.node]["joins"].append({"name": mc, "relationship": node_relationship(m),
                                               "sql": f"{{CUBE}}.{ident.quote(node_key)} = {{{mc}}}.{naming.MEASURE_KEY}"})
        for t in m.sources if m.agg not in TABLE_KINDS or m.timezone or m.factor or m.divisor else ():
            kept.setdefault(t.entity, {}).update({c: types[t.entity][c] for c in (t.column, t.by, t.date_column, t.factor, t.divisor) if c})
    hier = []
    for h in cfg.hierarchies.values():
        exists = db.scalar(conn, "SELECT to_regclass(:t) IS NOT NULL", t=naming.closure_table(cfg, h.name))
        if not exists:
            notes.append(f"hierarchies.{h.name}: closure table missing (run build); closure cubes not generated")
            continue
        edge_cols = dict(cols[h.edge])
        key_type = cube_type(edge_cols.get(h.parent, "text")) or "string"
        hier.extend(closure_cubes(cfg, h, cubes[h.node], key_type))
    model = {"cubes": list(cubes.values()) + measure_cubes + hier}
    for cube in model["cubes"]:
        if not cube["joins"]:
            del cube["joins"]
    if kept:
        model["types"] = kept
    return model, notes


def members(model: dict) -> set[str]:
    """Every queryable 'cube.member' (dimensions and measures)."""
    out = set()
    for c in model["cubes"]:
        for d in c.get("dimensions", []):
            out.add(naming.member(c["name"], d["name"]))
        for m in c.get("measures", []):
            out.add(naming.member(c["name"], m["name"]))
    return out


# JSON leaves these characters as they are, but str.splitlines() in to_yaml and YAML 1.1 readers break the line there
_LINE_BREAKS = {ord(c): json.dumps(c)[1:-1] for c in "\x85\u2028\u2029"}


def _scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if v is None:
        return "null"
    return json.dumps(str(v), ensure_ascii=False).translate(_LINE_BREAKS)


def to_yaml(obj, indent: int = 0) -> str:
    """Block-style YAML for dicts/lists of scalars; strings are JSON-quoted (valid YAML double-quoted scalars)."""
    pad = " " * indent
    lines = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{k}:")
                lines.append(to_yaml(v, indent + 2))
            elif isinstance(v, (dict, list)):
                lines.append(f"{pad}{k}: {'{}' if isinstance(v, dict) else '[]'}")
            else:
                lines.append(f"{pad}{k}: {_scalar(v)}")
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                body = to_yaml(item, indent + 2).splitlines()
                lines.append(f"{pad}- {body[0].lstrip()}")
                lines.extend(body[1:])
            else:
                lines.append(f"{pad}- {_scalar(item)}")
    return "\n".join(lines)


def _file_text(cube: dict) -> str:
    return to_yaml({"cubes": [cube]}) + "\n"


def _comparable(text: str) -> str:
    """The text with a line end for each character of _LINE_BREAKS: v0.66 broke the line there."""
    for escape in _LINE_BREAKS.values():
        text = text.replace(escape, "\n")
    return text


def other_files(model_dir: Path, recorded: dict | None = None) -> list[str]:
    """The .yml and .yaml files below model_dir that no earlier run wrote, or that were changed since, as paths relative
    to it. What a run wrote is known from ../model.json and from recorded (file name -> sha256). The start of such a text
    counts as well, because a run can be interrupted while it writes."""
    model_dir, recorded, texts, others = Path(model_dir), recorded or {}, {}, []
    try:
        for cube in json.loads((model_dir.parent / "model.json").read_text(encoding="utf-8"))["cubes"]:
            texts[f"{cube['name']}.yml"] = _comparable(_file_text(cube))
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        pass                                     # no model.json, or not one of this tool
    for path in sorted(model_dir.rglob("*")):
        if path.suffix.lower() not in (".yml", ".yaml"):
            continue
        name, own = path.relative_to(model_dir).as_posix(), False
        try:
            if path.is_file() and not path.is_symlink():
                own = (hashlib.sha256(path.read_bytes()).hexdigest() == recorded.get(name)
                       or name in texts and texts[name].startswith(_comparable(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):            # unreadable, or no UTF-8
            pass
        if not own:
            others.append(name)
    return others


def write_model(model: dict, model_dir: Path) -> list[Path]:
    """Replace the YAML files in model_dir with one file per cube; also write ../model.json, first, so that other_files
    knows the new files even when the run is interrupted. A folder that is not the tool's alone needs other_files before."""
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    for old in model_dir.glob("*.yml"):
        old.unlink()
    (model_dir.parent / "model.json").write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    written = []
    for c in model["cubes"]:
        f = model_dir / f"{c['name']}.yml"
        f.write_text(_file_text(c), encoding="utf-8", newline="\n")
        written.append(f)
    return written


def load_model(out_dir: Path) -> dict:
    return json.loads((Path(out_dir) / "cube" / "model.json").read_text(encoding="utf-8"))
