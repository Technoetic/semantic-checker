"""What build checks for [measures] and for the tables whose rows are nodes.

The generated Cube model joins every closure table, and every measure without a date column, to the node entity by its
key and declares that one row of the node table has one key. Two rows with the same key would count everything joined to
them twice, and a row without a key joins to nothing. No shape looks at that, and verify sees only a wrong total: build
counts both and names the key.

node_key:<entity>  for every entity that is the node of a hierarchy or of a measure: null_keys counts the rows whose key
                   has a NULL, duplicate_keys the keys that more than one row has; the check fails unless both are 0
measure_columns()  every column that a [measures.<name>] entry names, for build's look into the catalogs: a name that
                   does not exist is exit 2 in build instead of a stop in cube
check_types()      PostgreSQL is asked whether it has the aggregate and the join of every measure for the types of their
                   columns: one that does not exist is exit 2 in build instead of HTTP 400 in verify
"""

import functools

from . import db, ident, shapes
from .result import EXIT_CONFIG, StageError

PREFIX = "node_key:"
UNDEFINED = "42883"   # SQLSTATE: PostgreSQL has no function or operator for these types
TYPE_SQL = """SELECT pg_catalog.format_type(a.atttypid, a.atttypmod) FROM pg_catalog.pg_attribute a
WHERE a.attrelid = CAST(:t AS regclass) AND a.attname = :c"""


def node_entities(cfg) -> list[str]:
    """The entities whose rows are nodes, each once, in the order of the configuration."""
    nodes = [h.node for h in cfg.hierarchies.values()] + [m.node for m in cfg.measures.values() if m.node]
    return list(dict.fromkeys(nodes))


def measure_columns(cfg) -> list[tuple[str, str, list[str]]]:
    """(config_ref, table, columns) of every setting of [measures] that names columns, for stage_build.check_tables."""
    needed = []
    for m in cfg.measures.values():
        if m.parts:                              # its columns are those of the measures that it names
            continue
        settings = {"column": [m.column], "by": [m.by], "date_column": [m.date_column] if m.date_column else [],
                    **{key: list(getattr(m, key)) for key in ("filter", "filter_normalized", "filter_not", "filter_range")}}
        needed += [(f"measures.{m.name}.{setting}", cfg.entities[m.entity].table, columns)
                   for setting, columns in settings.items() if columns]
    return needed


def check_types(conn, cfg) -> None:
    """Stops with exit 2 at a measure whose aggregate over `column`, or whose join of `by` to the key of its node, does
    not exist for the types of the columns. EXPLAIN plans the expressions of the generated Cube model without running
    them, and only SQLSTATE 42883 counts: every other error is left to the checks that read the rows. A key that no joined
    measure can be compared with is the mistake itself when they join by two columns or more."""
    quote = ident.quote

    @functools.cache
    def undefined(select: str, column: str = "") -> bool:
        """No such function or operator for the types; a relation whose column alone cannot be planned says nothing."""
        return shapes.attempt(conn, [f"EXPLAIN SELECT {select}"])[0] == UNDEFINED and not (column and undefined(column))

    def typed(entity, column: str) -> str:
        return db.scalar(conn, TYPE_SQL, t=ident.qualified(entity.table), c=column)

    def stop(ref: str, text: str):
        raise StageError(f"crosscheck.toml [{ref}]: PostgreSQL {text}", EXIT_CONFIG)

    joined: dict[str, list] = {}   # node entity -> (measure, its entity, whether PostgreSQL has no = for by and key)
    with db.read_only(conn, cfg.source.statement_timeout_ms):
        for m in cfg.measures.values():
            if m.parts:                          # its parts are measures of their own
                continue
            entity, node = cfg.entities[m.entity], cfg.entities.get(m.node)
            column, by, rows = f"t.{quote(m.column)}", f"t.{quote(m.by)}", f"{ident.qualified(entity.table)} t"
            call = f"count(DISTINCT {column})" if m.agg == "count_distinct" else f"{m.agg}({column})"
            if undefined(f"{call} FROM {rows}", f"{column} FROM {rows}"):
                stop(f"measures.{m.name}.column", f"has no {m.agg} for {m.column}, whose type is {typed(entity, m.column)}. "
                     "Name the column that holds the values, or choose another agg")
            if node and len(node.key) == 1 and not m.date_column:
                join = f"1 FROM {ident.qualified(node.table)} n, {rows} WHERE n.{quote(node.key[0])} = {by}"
                joined.setdefault(m.node, []).append((m, entity, undefined(join, f"{by} FROM {rows}")))
        for name, found in joined.items():
            node, wrong = cfg.entities[name], [(m, entity) for m, entity, apart in found if apart]
            key, table = node.key[0], ident.qualified(node.table)
            if not wrong or undefined(f"1 FROM {table} a, {table} b WHERE a.{quote(key)} = b.{quote(key)}"):
                continue   # a key without = is an error of node_key:<entity>
            m, entity = wrong[0]
            if len(wrong) == len(found) and len({(m.entity, m.by) for m, _entity in wrong}) > 1:
                stop(f"entities.{name}.key", f"cannot compare {key} ({typed(node, key)}) with by of any measure joined to this "
                     f"entity, such as {m.by} ({typed(entity, m.by)}) in measures.{m.name}. Name the column of {node.table} that "
                     "holds the values of these columns")
            stop(f"measures.{m.name}.by", f"cannot compare {m.by} ({typed(entity, m.by)}) with {key} ({typed(node, key)}), the "
                 f"key of entities.{name}. Name the column of {entity.table} that holds this key, or correct the key")


def statement(entity) -> str:
    """One scan that counts the rows without a complete key and the keys of more than one row. PostgreSQL groups by the
    column's own =, which is also how the joins of the Cube model compare the keys."""
    numbers = range(len(entity.key))
    missing = " OR ".join(f"k{i} IS NULL" for i in numbers)
    columns = ", ".join(f"t.{ident.quote(c)} AS k{i}" for i, c in enumerate(entity.key))
    return (f"SELECT coalesce(sum(n) FILTER (WHERE {missing}), 0) AS null_keys, "
            f"count(*) FILTER (WHERE n > 1 AND NOT ({missing})) AS duplicate_keys "
            f"FROM (SELECT {columns}, count(*) AS n FROM {ident.qualified(entity.table)} t "
            f"GROUP BY {', '.join(str(i + 1) for i in numbers)}) k")


def add_checks(conn, cfg, res) -> None:
    """node_key:<entity> for every node entity, each in its own read-only transaction. A database error (a timeout, a
    key type without =) is an `error` check, as for the shapes; the other entities are still checked."""
    for name in node_entities(cfg):
        ref = f"entities.{name}.key"
        try:
            with db.read_only(conn, cfg.source.statement_timeout_ms):
                nulls, repeated = (int(count) for count in conn.run(statement(cfg.entities[name]))[0])
        except Exception as e:
            code = shapes.sqlstate(e)
            if not code:
                raise
            res.add(PREFIX + name, "error", ref, sqlstate=code)
            continue
        detail = {"null_keys": nulls, "duplicate_keys": repeated}
        if nulls or repeated:
            detail["reason"] = "null_keys" if nulls else "duplicate_keys"
        res.add(PREFIX + name, "fail" if nulls or repeated else "pass", ref, **detail)


def clauses(cfg, res) -> list[str]:
    """For the next step of build: the place, the count and what to do for every node_key check that failed."""
    found = []
    for c in res.checks:
        if c.status != "fail" or not c.id.startswith(PREFIX):
            continue
        entity = cfg.entities[c.id.removeprefix(PREFIX)]
        key, wrong = ", ".join(entity.key), []
        if c.detail["duplicate_keys"]:
            wrong.append(f"{c.detail['duplicate_keys']} value(s) of {key} are in more than one row of {entity.table}")
        if c.detail["null_keys"]:
            wrong.append(f"{key} is NULL in {c.detail['null_keys']} row(s) of {entity.table}")
        found.append(f"{c.config_ref}: {' and '.join(wrong)}: name the column(s) that identify one row, or make table a "
                     f"view with one row per {key}")
    return found
