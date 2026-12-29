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
check_filters()    PostgreSQL is asked whether the type of each filtered column takes the values of the filter: ">= 5" for an
                   integer column is exit 2 in build instead of HTTP 400 in verify
"""

import dataclasses
import functools

from . import cube_gen, db, ident, shapes
from .result import EXIT_CONFIG, StageError

PREFIX = "node_key:"
FILTERS = ("filter", "filter_normalized", "filter_not", "filter_range")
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
                    **{key: list(getattr(m, key)) for key in FILTERS}}
        needed += [(f"measures.{m.name}.{setting}", cfg.entities[m.entity].table, columns)
                   for setting, columns in settings.items() if columns]
    return needed


def check_types(conn, cfg) -> None:
    """Stops with exit 2 at a measure whose aggregate over `column`, or whose join of `by` to the key of its node, does
    not exist for the types of the columns. EXPLAIN plans the expressions of the generated Cube model without running
    them, and only SQLSTATE 42883 counts: every other error is left to the checks that read the rows.

    Either side of such a join can be the wrong one. The key of the node is named when it is no key (NULL or repeated
    values), or when nothing that looks it up can be compared with it: the parent of its hierarchy and `by` of every
    measure joined to it, or without a hierarchy `by` of two measures with different columns. When the file leaves `node`
    out, the user never wrote the entity that `by` is compared with, and the types do not say whether `node` is missing or
    `by` is wrong: the message and the next step name both. Otherwise they are `by` and the key; the next step leaves the
    key out when something else fits it."""
    quote = ident.quote

    @functools.cache
    def undefined(select: str, column: str = "") -> bool:
        """No such function or operator for the types; a relation whose column alone cannot be planned says nothing."""
        return shapes.attempt(conn, [f"EXPLAIN SELECT {select}"])[0] == UNDEFINED and not (column and undefined(column))

    def typed(entity, column: str) -> str:
        return db.scalar(conn, TYPE_SQL, t=ident.qualified(entity.table), c=column)

    def apart(node, entity, column: str) -> bool:
        """Whether PostgreSQL has no = for the key of a node and a column of another entity."""
        value, rows = f"t.{quote(column)}", f"{ident.qualified(entity.table)} t"
        return undefined(f"1 FROM {ident.qualified(node.table)} n, {rows} WHERE n.{quote(node.key[0])} = {value}",
                         f"{value} FROM {rows}")

    def stop(ref: str, text: str, other: str = ""):
        """`other` is an entry that can be the wrong one instead of `ref`: then the next step names both."""
        error = StageError(f"crosscheck.toml [{ref}]: {text}", EXIT_CONFIG)
        if other:
            error.next_action = f"correct [{ref}] or [{other}] in crosscheck.toml, then rerun build"
        raise error

    joined: dict[str, list] = {}   # node entity -> (measure, its entity, whether PostgreSQL has no = for by and key)
    with db.read_only(conn, cfg.source.statement_timeout_ms):
        for m in cfg.measures.values():
            if m.parts:                          # its parts are measures of their own
                continue
            entity, node = cfg.entities[m.entity], cfg.entities.get(m.node)
            column, rows = f"t.{quote(m.column)}", f"{ident.qualified(entity.table)} t"
            call = f"count(DISTINCT {column})" if m.agg == "count_distinct" else f"{m.agg}({column})"
            if undefined(f"{call} FROM {rows}", f"{column} FROM {rows}"):
                stop(f"measures.{m.name}.column", f"PostgreSQL has no {m.agg} for {m.column}, whose type is "
                     f"{typed(entity, m.column)}. Name the column that holds the values, or choose another agg")
            if node and len(node.key) == 1 and not m.date_column:
                joined.setdefault(m.node, []).append((m, entity, apart(node, entity, m.by)))
        for name, found in joined.items():
            node, wrong = cfg.entities[name], [(m, entity) for m, entity, unlike in found if unlike]
            key, table = node.key[0], ident.qualified(node.table)
            if not wrong or undefined(f"1 FROM {table} a, {table} b WHERE a.{quote(key)} = b.{quote(key)}"):
                continue   # a key without = is an error of node_key:<entity>
            m, entity = wrong[0]
            by, its = f"{m.by} ({typed(entity, m.by)})", f"{key} ({typed(node, key)})"
            counted = shapes.attempt(conn, [statement(node)])[1]   # nothing after a timeout: then the types alone decide
            if counted and any(counted[0]):
                stop(f"entities.{name}.key", f"{_problems(node, *counted[0])}, and PostgreSQL cannot compare {its} with {by}, the "
                     f"by of measures.{m.name}. Name the column that identifies one row, or make table a view with one row per {key}",
                     f"entities.{name}.table")
            parents = [h for h in cfg.hierarchies.values() if h.node == name]
            seekers = {(m.entity, m.by) for m, _entity in wrong} | {h.name for h in parents}
            lost = len(wrong) == len(found) and all(apart(node, cfg.entities[h.edge], h.parent) for h in parents)
            if lost and len(seekers) > 1:
                stop(f"entities.{name}.key", f"PostgreSQL cannot compare {its} with by of any measure joined to this entity, such as "
                     f"{by} in measures.{m.name}. Name the column of {node.table} that holds the values of these columns")
            ref = f"measures.{m.name}"
            if m.node_defaulted and not m.closure_join:
                said = f"node is not set, so entities.{name} is used, and PostgreSQL cannot compare {by} with its key {its}. "
                fits = [e for e, other in cfg.entities.items()
                        if e != m.entity and len(other.key) == 1 and not apart(other, entity, m.by)]
                named = [e for e in fits if cfg.entities[e].key == [m.by]]
                if entity.key == [m.by] and not named:   # rather a wrong column than a missing node
                    stop(f"{ref}.by", f"{said}Name the column of {entity.table} that holds this key ({m.by} is the key of the measure's "
                         f"own rows), or set node to the entity whose key {m.by} holds", f"{ref}.node")
                fits = [f"entities.{e}" for e in named or fits]
                more = f" and {len(fits) - 3} more" if len(fits) > 3 else ""
                stop(f"{ref}.node", f"{said}Set node to the entity whose key {m.by} holds"
                     + (f" (its type fits {', '.join(fits[:3])}{more})" if fits else "") + f", or correct {ref}.by", f"{ref}.by")
            stop(f"{ref}.by", f"PostgreSQL cannot compare {by} with {its}, the key of entities.{name}. Name the column of {entity.table} "
                 f"that holds this key, or correct entities.{name}.key", f"entities.{name}.key" if lost else "")


def check_filters(conn, cfg) -> None:
    """Stops with exit 2 at a filter value that the type of its column does not take. EXPLAIN plans the conditions as the
    Cube model writes them, one statement per setting, without running them (in UTC: cube checks `timezone`). Only
    SQLSTATE class 22 counts, and only when the columns can be planned without the conditions: every other error is left
    to the checks that read the rows. The message holds the column and its type, never the value."""
    asked = [(m, setting) for m in cfg.measures.values() if not m.parts for setting in FILTERS if getattr(m, setting)]
    if not asked:
        return

    @functools.cache
    def state(sql: str) -> str:
        return shapes.attempt(conn, [sql])[0]

    def refused(m, setting: str, columns: dict) -> bool:
        only = dataclasses.replace(m, **{**dict.fromkeys(FILTERS, {}), "timezone": "", setting: columns})
        plain = (f"EXPLAIN SELECT {', '.join(f't.{ident.quote(c)}' for c in columns)} "
                 f"FROM {ident.qualified(cfg.entities[m.entity].table)} t")
        return state(f"{plain} WHERE {cube_gen.where_sql(only)}").startswith("22") and not state(plain)

    with db.read_only(conn, cfg.source.statement_timeout_ms):
        for m, setting in asked:
            columns, table = getattr(m, setting), cfg.entities[m.entity].table
            wrong = [c for c in columns if refused(m, setting, {c: columns[c]})] if refused(m, setting, columns) else []
            if wrong:
                raise StageError(f"crosscheck.toml [measures.{m.name}.{setting}]: {wrong[0]} of {table} has the type "
                                 f"{db.scalar(conn, TYPE_SQL, t=ident.qualified(table), c=wrong[0])}, which does not take a value "
                                 "given here. Write values of that type", EXIT_CONFIG)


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


def _problems(entity, nulls: int, repeated: int) -> str:
    """Why the key columns of an entity are no key, with the counts of statement()."""
    key, said = ", ".join(entity.key), []
    if repeated:
        said.append(f"{repeated} value(s) of {key} are in more than one row of {entity.table}")
    if nulls:
        said.append(f"{key} is NULL in {nulls} row(s) of {entity.table}")
    return " and ".join(said)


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
        found.append(f"{c.config_ref}: {_problems(entity, c.detail['null_keys'], c.detail['duplicate_keys'])}: name the "
                     f"column(s) that identify one row, or make table a view with one row per {', '.join(entity.key)}")
    return found
