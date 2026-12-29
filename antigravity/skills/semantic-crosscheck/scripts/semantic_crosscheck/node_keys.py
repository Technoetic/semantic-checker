"""What build checks for [measures] and for the tables whose rows are nodes.

The generated Cube model joins every closure table, and every measure without a date column, to the node entity by its
key and declares that one row of the node table has one key. Two rows with the same key would count everything joined to
them twice, and a row without a key joins to nothing. No shape looks at that, and verify sees only a wrong total: build
counts both and names the key.

A lookup joins the row of another entity to each row of a measure by the same kind of key, so its entity is counted as well.
A lookup that finds nothing leaves NULL, which a filter leaves out and a product turns into NULL, so that is counted too.

node_key:<entity>  for every entity that is the node of a hierarchy or of a measure, or that a lookup finds by its key:
                   null_keys counts the rows whose key has a NULL, duplicate_keys the keys that more than one row has; the
                   check fails unless both are 0
lookup:<entity>:<name>  every lookup, used or not. without_row counts the rows of the entity that hold a complete key which no
                   row of the looked-up table has: a warning, because such rows can be meant. With only_row the check
                   fails unless the looked-up table holds exactly one row
factor:<measure>   for every measure with a factor or divisor. no_factor and no_divisor count its rows that have a value and no
                   factor, or a divisor that is NULL or 0: the check fails unless both are 0, because such a row would
                   be missing in the sum without a word. no_factor_row and no_divisor_row count those of them for which
                   the lookup of the number finds no row, no_factor_key and no_divisor_key those of these by the key column
                   that is NULL: that one has to be completed, and not the looked-up table
measure_columns()  every column that a lookup or a [measures.<name>] entry names, for build's look into the catalogs: a name
                   that does not exist is exit 2 in build instead of a stop in cube
check_types()      PostgreSQL is asked whether it has the aggregate and the joins of every measure for the types of their
                   columns: one that does not exist is exit 2 in build instead of HTTP 400 in verify
check_filters()    PostgreSQL is asked whether the type of each filtered column takes the values of the filter: ">= 5" for an
                   integer column, or the number 5 for a text column, is exit 2 in build instead of HTTP 400 in verify
"""

import dataclasses
import functools

from . import cube_gen, db, ident, shapes
from .result import EXIT_CONFIG, StageError

PREFIX, LOOKUP, FACTOR = "node_key:", "lookup:", "factor:"
NOT_UNIQUE = "lookup_not_unique"     # reason of a lookup or factor check whose rows come through a lookup that finds two rows
FILTERS = ("filter", "filter_normalized", "filter_not", "filter_range")
UNDEFINED = "42883"   # SQLSTATE: PostgreSQL has no function or operator for these types
TYPE_SQL = """SELECT pg_catalog.format_type(a.atttypid, a.atttypmod) FROM pg_catalog.pg_attribute a
WHERE a.attrelid = CAST(:t AS regclass) AND a.attname = :c"""


def lookups(cfg) -> list[tuple]:
    """(config_ref, entity, lookup) of every lookup, one that another goes on from before it."""
    return [(f"entities.{e.name}.lookup.{found.name}", e, found) for e in cfg.entities.values()
            for found in e.joined([f"{name}." for name in e.lookup])]


def has_checks(cfg) -> bool:
    """Whether the lookups and factors of a configuration give build something to check."""
    return bool(lookups(cfg)) or any(m.factor or m.divisor for m in cfg.measures.values())


def node_entities(cfg) -> list[str]:
    """The entities whose key has to find one row, each once: the nodes, then those that a lookup finds by their key."""
    nodes = [h.node for h in cfg.hierarchies.values()] + [m.node for m in cfg.measures.values() if m.node]
    return list(dict.fromkeys(nodes + [found.entity for _ref, _entity, found in lookups(cfg) if found.by]))


def measure_columns(cfg) -> list[tuple[str, str, list[str]]]:
    """(config_ref, table, columns) of every lookup and of every setting of [measures] that names columns, for
    stage_build.check_tables. The lookups come first: a wrong one is named there and not at a measure that reads it."""
    needed = []

    def add(ref: str, entity: str, columns):
        own = [c for c in columns if "." not in c]
        needed.extend([(ref, cfg.entities[entity].table, own)] if own else [])
        for held, name in (cfg.held(entity, c) for c in columns if "." in c):
            needed.append((ref, held.table, [name]))
    for ref, entity, found in lookups(cfg):
        add(ref, entity.name, found.by)
    for m in cfg.measures.values():
        if m.parts:                              # its columns are those of the measures that it names
            continue
        settings = {"column": [m.column], "by": [m.by], "date_column": [m.date_column] if m.date_column else [],
                    **{key: list(getattr(m, key)) for key in FILTERS},
                    **{key: [getattr(m, key)] for key in ("factor", "divisor") if getattr(m, key)}}
        for setting, columns in settings.items():
            add(f"measures.{m.name}.{setting}", m.entity, columns)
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
    key out when something else fits it.

    The joins of the lookups are asked for first, because the rows of a measure hold them. A factor, a divisor and the
    column that they change must hold numbers."""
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

    joined: dict[str, list] = {}   # node entity -> (measure, the entity that holds its by, whether PostgreSQL has no = for by and key)
    with db.read_only(conn, cfg.source.statement_timeout_ms):
        for ref, entity, lookup in lookups(cfg):
            found = cfg.entities[lookup.entity]
            for held, key in ((cfg.held(entity.name, c), key) for c, key in zip(lookup.by, found.key)):
                if undefined(f"1 FROM {ident.qualified(found.table)} n, {ident.qualified(held[0].table)} t WHERE n.{quote(key)} = "
                             f"t.{quote(held[1])}"):
                    stop(ref, f"PostgreSQL cannot compare {held[1]} ({typed(*held)}) with {key} ({typed(found, key)}), the key of entities."
                         f"{found.name}. Name the column that holds this key, or cast one of the two columns in a view", f"entities.{found.name}.key")
        for m in cfg.measures.values():
            if m.parts:                          # its parts are measures of their own
                continue
            node = cfg.entities.get(m.node)
            column, rows = cube_gen.ref(m.column), cube_gen.source(cfg, m)
            call = f"count(DISTINCT {column})" if m.agg == "count_distinct" else f"{m.agg}({column})"
            if undefined(f"{call} FROM {rows}", f"{column} FROM {rows}"):
                stop(f"measures.{m.name}.column", f"PostgreSQL has no {m.agg} for {m.column}, whose type is "
                     f"{typed(*cfg.held(m.entity, m.column))}. Name the column that holds the values, or choose another agg")
            for setting in ("factor", "divisor", "column") if m.factor or m.divisor else ():
                held = cfg.held(m.entity, getattr(m, setting)) if getattr(m, setting) else None
                if held and dict(cube_gen.columns(conn, held[0].table))[held[1]] not in cube_gen.NUMBER_TYPES:
                    stop(f"measures.{m.name}.{setting}", f"the type of {getattr(m, setting)} is {typed(*held)}, and only numbers can be "
                         "multiplied or divided. Name the column that holds the numbers")
            entity, by = cfg.held(m.entity, m.by)
            if node and len(node.key) == 1 and not m.date_column:
                joined.setdefault(m.node, []).append((m, entity, apart(node, entity, by)))
        for name, found in joined.items():
            node, wrong = cfg.entities[name], [(m, entity) for m, entity, unlike in found if unlike]
            key, table = node.key[0], ident.qualified(node.table)
            if not wrong or undefined(f"1 FROM {table} a, {table} b WHERE a.{quote(key)} = b.{quote(key)}"):
                continue   # a key without = is an error of node_key:<entity>
            m, entity = wrong[0]
            column = m.by.rpartition(".")[2]             # its name in the table of entity
            by, its = f"{m.by} ({typed(entity, column)})", f"{key} ({typed(node, key)})"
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
                        if e != m.entity and len(other.key) == 1 and not apart(other, entity, column)]
                named = [e for e in fits if cfg.entities[e].key == [column]]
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
    SQLSTATE class 22 (a text that is no value of the type) and 42883 (no comparison of the two types, as for a number and a
    text column) count, and only when the columns can be planned without the conditions: every other error is left to the
    checks that read the rows. The message holds the column and its type, never the value."""
    asked = [(m, setting) for m in cfg.measures.values() if not m.parts for setting in FILTERS if getattr(m, setting)]
    if not asked:
        return

    @functools.cache
    def state(sql: str) -> str:
        return shapes.attempt(conn, [sql])[0]

    def refused(m, setting: str, columns: dict) -> str:
        only = dataclasses.replace(m, **{**dict.fromkeys(FILTERS, {}), "timezone": "", setting: columns})
        plain = f"EXPLAIN SELECT {', '.join(cube_gen.ref(c) for c in columns)} FROM {cube_gen.source(cfg, only)}"
        found = state(f"{plain} WHERE {cube_gen.where_sql(only)}")
        return found if found.startswith(("22", UNDEFINED)) and not state(plain) else ""

    with db.read_only(conn, cfg.source.statement_timeout_ms):
        for m, setting in asked:
            columns = getattr(m, setting)
            wrong = [c for c in columns if refused(m, setting, {c: columns[c]})] if refused(m, setting, columns) else []
            if wrong:
                held, name = cfg.held(m.entity, wrong[0])
                why = "which does not take a value given here. Write values of that type"
                if refused(m, setting, {wrong[0]: columns[wrong[0]]}) == UNDEFINED:
                    why = ("and only text has capital letters and blanks. Use filter for this column" if setting == "filter_normalized" else "which "
                           "PostgreSQL cannot compare with a value given here. Write values of that type (text in quotes), or cast the column in a view")
                raise StageError(f"crosscheck.toml [measures.{m.name}.{setting}]: {name} of {held.table} has the type "
                                 f"{db.scalar(conn, TYPE_SQL, t=ident.qualified(held.table), c=name)}, {why}", EXIT_CONFIG)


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


def lookup_statement(cfg, entity, lookup) -> str:
    """The rows of an entity and those of them whose lookup has a complete key and finds nothing; for only_row the rows of
    the looked-up table. NOT EXISTS stands in a WHERE clause, where PostgreSQL makes one join of it: in the FILTER of an aggregate it
    would search the looked-up table once per row, for minutes when its key has no index."""
    found = cfg.entities[lookup.entity]
    if lookup.only_row:
        return f"SELECT count(*) FROM {ident.qualified(found.table)}"
    rows, at = cube_gen.joins(cfg, entity, lookup.by)
    given = " AND ".join(f"{at(c)} IS NOT NULL" for c in lookup.by)
    same = " AND ".join(f"n.{ident.quote(key)} = {at(c)}" for key, c in zip(found.key, lookup.by))
    return (f"SELECT (SELECT count(*) FROM {ident.qualified(entity.table)}), (SELECT count(*) FROM {rows} WHERE {given} "
            f"AND NOT EXISTS (SELECT 1 FROM {ident.qualified(found.table)} n WHERE {same}))")


def _row_of(cfg, m, column: str) -> str:
    """The key column of the row that holds a factor or a divisor, as <lookup>.<column>: it is NULL when the lookup finds no row.
    '' when no key finds the row: a column of the own table, or of the only row of a table."""
    lookup = column.rpartition(".")[0]
    found = cfg.entities[m.entity].lookup[lookup] if lookup else None
    return f"{lookup}.{cfg.entities[found.entity].key[0]}" if found is not None and not found.only_row else ""


def _keys_of(cfg, m, column: str) -> list[str]:
    """The key columns that lead to the row of a factor or a divisor, in the order in which the lookups are made."""
    return [key for found in cfg.entities[m.entity].joined([column]) for key in found.by]


def factor_statement(cfg, m) -> str:
    """The rows of a measure that have a value, those of them without a factor or without a divisor, those for which the
    lookup of the factor or of the divisor finds no row, and for every key column of _keys_of those in which it is the first
    that is NULL in a row that is there."""
    lacks = [f"{cube_gen.ref(m.factor)} IS NULL" if m.factor else "false",
             f"{cube_gen.ref(m.divisor)} IS NULL OR {cube_gen.ref(m.divisor)} = 0" if m.divisor else "false"]
    rows = {"sxc_factor_row": _row_of(cfg, m, m.factor), "sxc_divisor_row": _row_of(cfg, m, m.divisor)}
    lacks += [f"t.{name} IS NULL" if key else "false" for name, key in rows.items()]
    for setting in ("factor", "divisor"):
        before = []
        for i, key in enumerate(_keys_of(cfg, m, getattr(m, setting))):
            name, holder = f"sxc_{setting}_key{i}", _row_of(cfg, m, key)
            rows |= {name: key, f"{name}_row": holder}
            empty = f"t.{name} IS NULL" + (f" AND t.{name}_row IS NOT NULL" if holder else "")
            lacks.append(" AND ".join([empty, *before]))
            before.append(f"NOT ({empty})")
    return (f"SELECT count(*), {', '.join(f'count(*) FILTER (WHERE {lack})' for lack in lacks)} "
            f"FROM {cube_gen.source(cfg, m, {name: key for name, key in rows.items() if key})} "
            f"WHERE {cube_gen.where_sql(m)} AND {cube_gen.ref(m.column)} IS NOT NULL")


def add_checks(conn, cfg, res) -> None:
    """node_key:<entity>, lookup:<entity>:<name> and factor:<measure>, each in its own read-only transaction. A database error
    (a timeout, a key type without =) is an `error` check, as for the shapes; the others are still made. A check that
    reads its rows through a lookup whose key is not unique would count them twice, so it is not_run."""
    def count(check_id: str, ref: str, sql: str) -> list[int] | None:
        try:
            with db.read_only(conn, cfg.source.statement_timeout_ms):
                return [int(n) for n in conn.run(sql)[0]]
        except Exception as e:
            code = shapes.sqlstate(e)
            if not code:
                raise
            res.add(check_id, "error", ref, sqlstate=code)
            return None

    unique = set()                                     # entities by name, and lookups with only_row by their config_ref
    for name in node_entities(cfg):
        found = count(PREFIX + name, f"entities.{name}.key", statement(cfg.entities[name]))
        if found is None:
            continue
        nulls, repeated = found
        detail = {"null_keys": nulls, "duplicate_keys": repeated}
        if nulls or repeated:
            detail["reason"] = "null_keys" if nulls else "duplicate_keys"
        if not repeated:
            unique.add(name)
        res.add(PREFIX + name, "fail" if nulls or repeated else "pass", f"entities.{name}.key", **detail)

    def through(check_id: str, ref: str, entity, before: list) -> bool:
        """Whether every lookup that the rows of a check come through finds one row; otherwise the check is not_run."""
        wrong = [found.name for found in before if (f"entities.{entity.name}.lookup.{found.name}" if found.only_row else found.entity) not in unique]
        if wrong:
            res.add(check_id, "not_run", ref, reason=NOT_UNIQUE, lookup=wrong[0])
        return not wrong
    for ref, entity, lookup in lookups(cfg):
        check_id = f"{LOOKUP}{entity.name}:{lookup.name}"
        counted = through(check_id, ref, entity, entity.joined(lookup.by)) and count(check_id, ref, lookup_statement(cfg, entity, lookup))
        if counted and lookup.only_row:
            unique.update([ref] if counted[0] == 1 else [])
            res.add(check_id, "pass" if counted[0] == 1 else "fail", ref, rows=counted[0], **({} if counted[0] == 1 else {"reason": "not_one_row"}))
        elif counted:
            rows, without = counted
            res.add(check_id, "pass", ref, rows=rows, without_row=without, **({"severity": "warning", "violations": without} if without else {}))
    for m in (m for m in cfg.measures.values() if m.factor or m.divisor):
        check_id, ref, entity = FACTOR + m.name, f"measures.{m.name}", cfg.entities[m.entity]
        counted = through(check_id, ref, entity, m.joined) and count(check_id, ref, factor_statement(cfg, m))
        if counted:
            rows, no_factor, no_divisor, *lost = counted[:5]
            empty = iter(counted[5:])                                     # per key column, first those of the factor
            keys = {f"no_{s}_key": {key: n for key in _keys_of(cfg, m, getattr(m, s)) if (n := next(empty))} for s in ("factor", "divisor")}
            reason = {"reason": "no_factor" if no_factor else "no_divisor"} if no_factor or no_divisor else {}
            res.add(check_id, "fail" if reason else "pass", ref, rows=rows, no_factor=no_factor, no_divisor=no_divisor, **reason,
                    **{name: n for name, n in zip(("no_factor_row", "no_divisor_row"), lost) if n}, **{name: found for name, found in keys.items() if found})


def _without(cfg, c, told: dict) -> str:
    """What to do about a failed factor check. The number is missing in its table, a key column is NULL, or a lookup finds no row
    or a wrong one: then its by comes first, that of the factor or divisor before those from which it goes on and before that
    of the column, which decides which rows have a value. A filter is for rows that have none on purpose. told: (lookups, tables) -> the measure whose clause named them."""
    m, said, behind = cfg.measures[c.id.removeprefix(FACTOR)], [], {}
    todo: dict[str, dict] = {"complete": {}, "add the missing rows to": {}}
    for setting, wrong in (("factor", "is NULL"), ("divisor", "is NULL or 0")):
        count, lost = c.detail[f"no_{setting}"], c.detail.get(f"no_{setting}_row", 0)
        if not count:
            continue
        column, empty = getattr(m, setting), c.detail.get(f"no_{setting}_key", {})
        finds = f"entities.{m.entity}.lookup.{column.rpartition('.')[0]} finds no row"
        said.append(f"{column} {wrong} for {count} row(s) that have a {m.column}"
                    + (f", for which {finds}" if lost == count else f", and for {lost} of them {finds}" if lost else "")
                    + (f" ({', '.join(f'{key} is NULL for {n}' for key, n in empty.items())})" if empty else ""))
        for key in [*empty, *([column] if count > lost else [])]:
            held, name = cfg.held(m.entity, key)
            todo["complete"][f"{name} in {held.table} (entities.{held.name})"] = None
        looked_up = [found for found in cfg.entities[m.entity].joined([column]) if not found.only_row]
        if lost > sum(empty.values()):                                    # any of the lookups on the way can be the one without a row
            todo["add the missing rows to"][" or ".join(dict.fromkeys(
                f"{cfg.entities[found.entity].table} (entities.{found.entity})" for found in looked_up))] = None
        behind.update({found.name: ", ".join(found.by) for found in reversed(looked_up)})
    places = [f"{what} {' and '.join(tables)}" for what, tables in todo.items() if tables]
    if behind:
        behind.update({found.name: ", ".join(found.by) for found in reversed(cfg.entities[m.entity].joined([m.column]))
                       if not found.only_row and found.name not in behind})
        first = told.setdefault((m.entity, *behind, *places), m.name)
        if first != m.name:
            return f"measures.{m.name}: {' and '.join(said)}: as for measures.{first}"
        *others, last = [f"entities.{m.entity}.lookup.{name} ({held})" for name, held in behind.items()]
        places = [f"correct by of {', '.join(others)}{' or ' if others else ''}{last} if it names the wrong column", *places]
    return (f"measures.{m.name}: {' and '.join(said)}: {', '.join(places)}, or leave out with a filter in {c.config_ref} the rows "
            "that have none on purpose")


def clauses(cfg, res) -> list[str]:
    """For the next step of build: the place, the count and what to do for every node_key, lookup and factor check that failed."""
    found, told = [], {}
    for c in res.checks:
        if c.status != "fail":
            continue
        if c.id.startswith(PREFIX):
            entity = cfg.entities[c.id.removeprefix(PREFIX)]
            found.append(f"{c.config_ref}: {_problems(entity, c.detail['null_keys'], c.detail['duplicate_keys'])}: name the "
                         f"column(s) that identify one row, or make table a view with one row per {', '.join(entity.key)}")
        elif c.id.startswith(LOOKUP):
            entity, name = c.id.removeprefix(LOOKUP).split(":")
            table = cfg.entities[cfg.entities[entity].lookup[name].entity].table
            found.append(f"{c.config_ref}: only_row needs exactly one row in {table}, which has {c.detail['rows']}: name by, the column that holds "
                         "the key of its row, or make table a view with the one row that counts")
        elif c.id.startswith(FACTOR):
            found.append(_without(cfg, c, told))
    return found
