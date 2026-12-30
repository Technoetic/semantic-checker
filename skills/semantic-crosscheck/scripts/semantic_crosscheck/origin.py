"""What a stage result belongs to: one database, one state of the source data, and the generated tables and files.

A saved PASS says that the checks held, not where and when. begin() and finish() run around build, reason, cube and
verify and store that as the result's `origin`; report reads the same values again (current) and does not count a stage
whose origin differs (staleness). All values are counts, names of configuration entries, names of generated objects and
files, and SHA-256 digests:

  database_sha256  system identifier of the server (pg_control_system()), oid of the database and output schema. Where
                   the role may not execute that function or the service does not offer it: name and oid of the database
                   and the output schema (database_form says which). The identifiers themselves are never written.
  source           one digest per relation the stage relies on (relations), read when the stage starts and again when
                   it ends: status stable, changed (with the names) or unavailable (with a reason).
  generated        digests of the closure tables and of the definitions of the generated views: after build, and as
                   reason and verify found them when they started.
  files            digests of the files in build/ (build) and of the Cube model (cube, and as verify served it).
                   build/fk_review.sql is left out: no stage reads it, and a person edits it before applying it.

A relation's digest covers its name, the names and types of the columns that count, the number of rows, and
sum(hashtextextended(ROW(columns)::text, 0)): the order of the rows does not matter, repeated rows do. It is salted with
the identifiers of the database, so that a guess about a small table cannot be confirmed from a result file.

Which relations: the table or view of every entity; relations that only a sql_violation predicate reads (shapes.<n>);
for verify also relations that only gold SQL reads (gold.<n>). The last two come from EXPLAIN, which shows tables, and
from the names in the text, which show views: a view is read as a view, so that a definition with other rows is seen.
System catalogues are left out, and so is what build writes: that is compared as `generated`.
Which columns: of an entity those that the configuration names or that occur as a word in a sql_violation predicate, for
verify also those that occur in gold SQL (another gold.<n>, because the other stages do not read them); every readable
column where such a text reads columns it does not name (names_no_column), and of relations that only SQL texts read. A
new or renamed column that nothing uses therefore changes no digest.

Not seen: a change that was undone between two readings, tables that are read only inside functions, and a rewritten
result folder, which anybody can write by hand. A view with now() or random() in a column that counts always differs.
Each stage opens one short connection before it starts and one after it ends, never beside its own.
"""

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

from . import db, ident, marks, naming, periods
from .result import Result, StageError

DATA_STAGES = ("build", "reason", "cube", "verify")
SCHEMA_VERSION = 1
MAX_NAMED = 5
SETTINGS = ("TimeZone = 'UTC'", "DateStyle = 'ISO, YMD'", "IntervalStyle = 'postgres'", "extra_float_digits = 1",
            "bytea_output = 'hex'", "lc_monetary = 'C'")
NOT_WRITTEN_BY_BUILD = ("result.json", "source.json")   # beside build's files: the result itself and [pairs] binding
FOR_REVIEW = "build/fk_review.sql"       # no stage reads this file, and a person edits it before applying it
OTHER_FILES = "cube/model/(files with other names)"
OTHER_YAML = "cube/model/(.yml or .yaml files with other names)"
FROM_DATABASE = ("database_changed", "database_unreachable", "generated_tables_changed", "data_changed", "data_unverified")
NOT_RECORDED = "no stage result records its database or its source data, so nothing was compared with the database"
REASONS = {
    "not_set": "{names} was not set",
    "statement_timeout": "reading {names} took longer than source.statement_timeout_ms",
    "no_privilege": "the check role may not read {names}",
    "missing_relation": "{names} is not in the database",
    "connection_lost": "the connection was lost at {names}",
    "database_unreachable": "the database could not be reached",
    "sql_error": "PostgreSQL could not read {names}",
    "not_recorded": "the result does not record it",
}
_IDENTITY_SQL = """SELECT d.oid::int8, d.datname::text,
       pg_catalog.has_function_privilege('pg_catalog.pg_control_system()', 'EXECUTE')
FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database()"""
# exact names only; a partition is read through its root, so that rows moving between partitions change nothing
_RELATIONS_SQL = """SELECT c.oid::int8, n.nspname::text, c.relname::text, c.relkind::text, pg_catalog.pg_table_is_visible(c.oid),
       pg_catalog.has_schema_privilege(n.oid, 'USAGE'), r.oid::int8, rn.nspname::text, r.relname::text, r.relkind::text,
       pg_catalog.has_schema_privilege(rn.oid, 'USAGE')
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_class r ON r.oid = coalesce(pg_catalog.pg_partition_root(c.oid), c.oid)
JOIN pg_catalog.pg_namespace rn ON rn.oid = r.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND c.relname = ANY(CAST(:names AS text[]))"""
_COLUMNS_SQL = """SELECT a.attrelid::int8, a.attname::text, pg_catalog.format('%s:%s', a.atttypid::int8, a.atttypmod),
       pg_catalog.has_column_privilege(a.attrelid, a.attnum, 'SELECT')
FROM pg_catalog.pg_attribute a
WHERE a.attrelid = ANY(CAST(pg_catalog.string_to_array(:oids, ',') AS oid[])) AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attrelid, a.attnum"""
_BELOW_SQL = """WITH RECURSIVE below(top, oid) AS (
    SELECT c.oid, c.oid FROM pg_catalog.pg_class c
    WHERE c.oid = ANY(CAST(pg_catalog.string_to_array(:oids, ',') AS oid[]))
  UNION
    SELECT b.top, d.refobjid FROM below b
    JOIN pg_catalog.pg_class v ON v.oid = b.oid AND v.relkind = 'v'
    JOIN pg_catalog.pg_rewrite r ON r.ev_class = v.oid
    JOIN pg_catalog.pg_depend d ON d.classid = CAST('pg_catalog.pg_rewrite' AS regclass) AND d.objid = r.oid
      AND d.refclassid = CAST('pg_catalog.pg_class' AS regclass)
)
SELECT DISTINCT top::int8, coalesce(pg_catalog.pg_partition_root(oid)::oid, oid)::int8 FROM below WHERE oid <> top"""
_VIEWS_SQL = """SELECT c.relname::text, pg_catalog.pg_get_viewdef(c.oid),
       coalesce(pg_catalog.obj_description(c.oid, 'pg_class'), '') FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :schema AND c.relkind = 'v'
  AND (c.relname = ANY(CAST(:names AS text[])) OR (:rules = 'yes' AND c.relname ~ '^(v_rule_|v_rules_subjects$)'))"""
_TOKEN = re.compile(r"""--[^\n]*
    | (?P<string>[eE]'(?:[^'\\]|\\.|'')*' | '(?:[^']|'')*' | \$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$)
    | (?P<unicode>[uU]&"(?:[^"]|"")*")
    | "(?P<quoted>(?:[^"]|"")*)"
    | (?P<param>:[^\W\d]\w* | \$\d+)
    | (?P<word>[^\W\d][\w$]*)
    | (?P<number>\.?\d[\w.]*)
    | (?P<operator>(?:(?!/\*|--)[-+*/<>=~!@\#%^&|`?])+)
    | (?P<symbol>\S)""", re.VERBOSE | re.DOTALL)
_FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")   # as PostgreSQL folds names
_BEFORE_STAR = ("select", "all", "distinct")
_AFTER_STAR = ("from", "into", "where", "group", "having", "window", "order", "limit", "offset", "fetch", "for", "union",
               "intersect", "except")
_NO_ALIAS = (*_AFTER_STAR, "join", "on", "using")      # what may stand between an item of a FROM clause and a parenthesis
_OPEN, _CLOSE = ("symbol", "("), ("symbol", ")")
_LITERAL = re.compile(r"'(?:[^']|'')*'")
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")


# ---- SQL texts ------------------------------------------------------------------------------------
def tokens(sql: str) -> list[tuple[str, str]]:
    """(kind, text) of an SQL text without comments: word (folded), quoted, unicode (U&"..."), string, param, number,
    operator or symbol."""
    out, i, n = [], 0, len(sql)
    while i < n:
        if sql.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                step = {"/*": 1, "*/": -1}.get(sql[i:i + 2], 0)
                depth, i = depth + step, i + (2 if step else 1)
            continue
        m = _TOKEN.match(sql, i)
        i = m.end() if m else i + 1
        kind = m.lastgroup if m else None
        if kind == "word":
            out.append((kind, m[kind].translate(_FOLD)))
        elif kind == "quoted":
            out.append((kind, m[kind].replace('""', '"')))
        elif kind:
            out.append((kind, m[kind]))
    return out


def names_no_column(toks: list) -> bool:
    """Whether a text reads columns it does not name: a `*` that is neither count(*) nor a multiplication, NATURAL JOIN,
    the command TABLE, or columns under other names (_renames_columns). A name with escapes counts as well."""
    if _renames_columns(toks):
        return True
    for i, (kind, text) in enumerate(toks):
        if kind == "unicode" or kind == "word" and text in ("natural", "table"):
            return True
        if (kind, text) != ("operator", "*"):                # `~*` is one operator
            continue
        (before, left), (after, right) = toks[i - 1] if i else ("", ""), toks[i + 1] if i + 1 < len(toks) else ("", "")
        if (left, right) == ("(", ")"):
            continue
        value_before = left in (")", "]") if before == "symbol" else before not in ("", "operator") and left not in _BEFORE_STAR
        value_after = right == "(" if after == "symbol" else after != "" and right not in _AFTER_STAR
        if not (value_before and value_after):
            return True
    return False


def _renames_columns(toks: list) -> bool:
    """Whether a FROM clause gives the columns of a relation or a join names of its own, as `stock AS s(item, place)` does:
    PostgreSQL then takes them by position. Not so for a function, for a subquery, which names what it reads itself, and
    in the header of a CTE. What cannot be told apart counts, as in ROWS FROM (...) AS f(a, b)."""
    begins, clause = False, [False]        # an item begins here; per open parenthesis: inside a FROM clause
    for i, tok in enumerate(toks):
        word = tok[1] if tok[0] == "word" and toks[i - 1:i] != [("symbol", ".")] else ""
        if word in ("only", "lateral"):
            continue
        if begins and word not in ("select", "with", "values", "case") and _renamed(toks, i):
            return True
        if tok == _OPEN:
            clause.append(begins)          # a join in parentheses: its first item begins at once
        elif word in ("from", "join") and toks[i - 1:i] != [("word", "distinct")]:       # not IS DISTINCT FROM
            begins = clause[-1] = True
        else:
            begins = tok == ("symbol", ",") and clause[-1]
            if tok == _CLOSE and len(clause) > 1:
                clause.pop()
            elif word == "select" or word in _AFTER_STAR and word != "from":
                clause[-1] = False
    return False


def _renamed(toks: list, i: int) -> bool:
    """Whether the item of a FROM clause that begins at i is a relation or a join whose alias has a list of names."""
    if toks[i] == _OPEN:
        if toks[i + 1:i + 2] in ([("word", w)] for w in ("select", "with", "values")):
            return False                   # a subquery
        depth = 1
        while depth and i + 1 < len(toks):
            i += 1
            depth += (toks[i] == _OPEN) - (toks[i] == _CLOSE)
    else:
        while toks[i + 1:i + 2] == [("symbol", ".")]:
            i += 2
        if toks[i + 1:i + 2] == [_OPEN]:
            return False                   # a function
    alias = [t for t in toks[i + 1:i + 5] if t not in (("word", "as"), ("operator", "*"))]
    return (len(alias) > 1 and alias[1] == _OPEN and alias[0][0] in ("word", "quoted")
            and (alias[0][0] == "quoted" or alias[0][1] not in _NO_ALIAS))


class _Text:
    """One SQL text of the configuration: a gold query or a sql_violation predicate. A predicate has no parameters: the `:2`
    and the `:n` of `t.codes[1:2]` and `t.codes[1:n]` are ends of an array slice."""

    def __init__(self, label: str, sql: str, statement: str, predicate: bool = False):
        toks = tokens(sql)
        self.label, self.predicate = label, predicate
        self.statement = statement if predicate else db.without_comments(statement)
        self.words = {text for kind, text in toks if kind in ("word", "quoted")}
        if predicate:                                  # `:n` is a name then, except behind another colon: `::n` is a cast
            self.words |= {text[1:].translate(_FOLD) for i, (kind, text) in enumerate(toks)
                           if kind == "param" and text[0] == ":" and toks[i - 1:i] != [("symbol", ":")]}
        self.pairs = {(toks[i][1], toks[i + 2][1]) for i in range(len(toks) - 2) if toks[i + 1] == ("symbol", ".")
                      and toks[i][0] in ("word", "quoted") and toks[i + 2][0] in ("word", "quoted")}
        self.star = names_no_column(toks)
        self.scanned, self.complete = set(), False     # what EXPLAIN shows; complete when it shows everything
        self.rows = set()                              # how many values the ROW(...) of the plan hold

    def explain(self, conn) -> None:
        """Relations in the plan of the statement. A text of several statements is refused when it is prepared, as verify
        refuses it; one that PostgreSQL cannot explain is left to the names in it. A predicate is sent as it stands, as
        build sends it: conn.prepare() would look for parameters in it."""
        from pg8000.native import to_statement

        def ask():
            sql = self.statement if self.predicate else to_statement(self.statement)[0]
            conn.close_prepared_statement(conn.prepare_statement(sql, ())[0])
            return conn.run("EXPLAIN (GENERIC_PLAN, VERBOSE, FORMAT JSON) " + sql)
        answer = _attempt(conn, ask)
        if answer is None:
            return
        self.complete, plan = True, answer[0][0]
        stack = [json.loads(plan) if isinstance(plan, str) else plan]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if "Relation Name" in node:
                    self.scanned.add((node.get("Schema"), node["Relation Name"]))
                elif "Relations" in node:              # a join that a foreign server runs: named only in prose
                    self.complete = False
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, str):                # a whole row used as one value: t.*, of a view ROW(all its columns)
                shown = _LITERAL.sub("", node)
                self.star = self.star or ".*" in shown
                self.rows |= {_arguments(shown, m.end()) for m in re.finditer(r"\bROW\(", shown)}

    def whole(self, view_columns: int) -> bool:
        """Whether the text may read every column of a relation; view_columns is 0 for a table."""
        return self.star or view_columns in self.rows


def _arguments(shown: str, start: int) -> int:
    """The number of arguments of the call whose opening parenthesis ends at start."""
    depth, count = 1, 1
    for c in shown[start:]:
        depth += (c in "([") - (c in ")]")
        if not depth:
            break
        count += c == "," and depth == 1
    return count


def _texts(cfg, gold: bool) -> list[_Text]:
    out = []
    for shape in cfg.shapes:
        if shape.sql_violation:
            target = ident.qualified(cfg.entities[shape.target].table)
            out.append(_Text(f"shapes.{shape.id}", shape.sql_violation,
                             f"SELECT 1 FROM {target} AS t WHERE (\n{shape.sql_violation}\n)", predicate=True))
    for g in cfg.gold if gold else ():
        sql = g.sql_path(cfg).read_text(encoding="utf-8-sig")
        out.append(_Text(f"gold.{g.id}", sql, sql))
    return out


# ---- what the configuration names -------------------------------------------------------------------
def configured_columns(cfg) -> dict[str, set]:
    """{entity: columns} that the configuration itself names. A column that is looked up counts where it stands: a factor that
    changes in another table changes the values of the measure."""
    used = {name: set(entity.key) for name, entity in cfg.entities.items()}

    def add(entity: str, columns):
        for held, column in (cfg.held(entity, c) for c in columns):
            used[held.name].add(column)
    cubes = {naming.cube_entity(name): name for name in cfg.entities}
    for h in cfg.hierarchies.values():
        used[h.edge] |= {h.parent, h.child, h.quantity} - {""}
        cubes.update({naming.cube_ancestor(h.name): h.node, naming.cube_descendant(h.name): h.node})
        if h.name == cfg.ontology.hierarchy and cfg.ontology.class_column:
            used[h.node].add(cfg.ontology.class_column)
    for shape in cfg.shapes:
        used[shape.target] |= {shape.path} - {""}
    for m in cfg.measures.values():
        for table_measure in m.sources:
            add(table_measure.entity, table_measure.columns)
    for name, entity in cfg.entities.items():             # build counts what each lookup finds, also one that no measure reads
        for lookup in entity.lookup.values():
            add(name, lookup.by)
    members = [m for g in cfg.gold for m in [*periods.members(g.map).values(), *_strings(g.cube_query)]]
    members += [p.values_of for g in cfg.gold for p in g.params.values()]
    for cube, _, column in (m.partition(".") for m in members):
        if cube in cubes and column:
            used[cubes[cube]].add(column)
    return used


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        value = [*value, *value.values()]
    return [value] if isinstance(value, str) else [s for v in value for s in _strings(v)] if isinstance(value, list) else []


# ---- reading the database ---------------------------------------------------------------------------
def connect(env_name: str, timeout_ms: int):
    """db.connect(), with a socket that waits longer than the statement timeout: the driver otherwise keeps the time
    limit of the connection attempt for every answer and drops a connection whose statement takes longer."""
    conn = db.connect(env_name)
    sock = getattr(conn, "_usock", None)
    if sock is not None:
        sock.settimeout(timeout_ms / 1000 + 10)
    return conn


def _sqlstate(e: BaseException) -> str:
    arg = e.args[0] if e.args else None
    return str(arg.get("C", "")) if isinstance(arg, dict) else ""


def _reason(e: BaseException) -> str:
    code = _sqlstate(e)
    if code:
        return {"57014": "statement_timeout", "42501": "no_privilege"}.get(code, "sql_error")
    if isinstance(e, TimeoutError):
        return "statement_timeout"
    return "connection_lost" if isinstance(e, OSError) or type(e).__name__ == "InterfaceError" else "sql_error"


def _digest(*parts) -> str:
    return hashlib.sha256(json.dumps(["sxc-origin-v1", *parts], ensure_ascii=True).encode("ascii")).hexdigest()


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _contents(conn, salt: list, schema: str, name: str, lists: list) -> list[dict]:
    """{rows, sha256} of one relation for each list of (column, type) pairs, in one pass over its rows."""
    sums = "".join(', sum(hashtextextended((ROW(' + ", ".join("t." + _quote(c) for c, _type in columns)
                   + ')::text COLLATE "C"), 0)::numeric)' for columns in lists)
    row = conn.run(f"SELECT count(*){sums} FROM {_quote(schema)}.{_quote(name)} AS t")[0]
    return [{"rows": int(row[0]), "sha256": _digest(salt, schema, name, columns, int(row[0]), str(total or 0))}
            for columns, total in zip(lists, row[1:])]


def _attempt(conn, action):
    """action() behind a savepoint; None when PostgreSQL refuses it. A statement that was cancelled (class 57) says nothing
    about what the server allows: that ends the reading."""
    conn.run("SAVEPOINT sxc_origin")
    try:
        found = action()
    except Exception as e:
        if _sqlstate(e)[:2] in ("", "57"):
            raise
        conn.run("ROLLBACK TO SAVEPOINT sxc_origin")
        return None
    conn.run("RELEASE SAVEPOINT sxc_origin")
    return found


def _identity(conn, cfg) -> tuple[list, str]:
    oid, name, control = conn.run(_IDENTITY_SQL)[0]
    number = _attempt(conn, lambda: conn.run("SELECT system_identifier::text FROM pg_catalog.pg_control_system()")) if control else None
    if number:
        return [number[0][0], oid, cfg.source.output_schema], "control"
    return ["catalog", name, oid, cfg.source.output_schema], "catalog"


def _columns(conn, oids) -> dict[int, list]:
    """{oid: [(column, type, readable)]} in column order."""
    out = {oid: [] for oid in oids}
    for oid, name, kind, readable in conn.run(_COLUMNS_SQL, oids=",".join(map(str, sorted(out)))) if out else ():
        out[oid].append((name, kind, readable))
    return out


def _has_rule_views(cfg) -> bool:
    return cfg.data_rules is not None and cfg.data_rules.views


def _generated(conn, cfg, salt: list) -> dict:
    """Digests of the closure tables and generated view definitions that exist. The cycles tables are left out: they
    hold examples for people and no stage reads them. A view whose name starts like that of a data rule view counts only
    with the comment of build (marks.kind_of): somebody else's view in the output schema makes no result stale."""
    schema, found = cfg.source.output_schema, {}
    tables = {ident.split(naming.closure_table(cfg, h))[1]: h for h in cfg.hierarchies}
    present = {r[2]: r[0] for r in conn.run(_RELATIONS_SQL, names=list(tables)) if r[1] == schema} if tables else {}
    columns = _columns(conn, present.values())
    for table, oid in sorted(present.items()):
        kinds = {name: kind for name, kind, _readable in columns[oid]}
        if set(naming.CLOSURE_COLUMNS) <= set(kinds):       # otherwise not a closure table any more: absent
            wanted = [(c, kinds[c]) for c in naming.CLOSURE_COLUMNS]
            found[f"closure:{tables[table]}"] = _contents(conn, salt, schema, table, [wanted])[0]
    views = {ident.split(naming.shape_view(cfg, s.id))[1]: f"view:shape:{s.id}" for s in cfg.shapes}
    rules = "yes" if _has_rule_views(cfg) else "no"
    conn.run("SET LOCAL search_path = pg_catalog")          # definitions are written with full names, whoever asks
    for view, definition, comment in sorted(conn.run(_VIEWS_SQL, schema=schema, names=list(views), rules=rules)):
        if view not in views and marks.kind_of(cfg, marks.Existing(view, marks.VIEW, view, comment)) != marks.RULE:
            continue
        label = views.get(view) or ("view:rules_subjects" if view == "v_rules_subjects" else f"view:rule:{view[7:]}")
        found[label] = {"sha256": _digest(salt, view, definition)}
    conn.run("SET LOCAL search_path TO DEFAULT")
    return found


class _Reads:
    """Which relations and columns count, and their digests."""

    def __init__(self, conn, cfg, salt: list, gold: bool):
        self.conn, self.cfg, self.salt = conn, cfg, salt
        self.at = []                      # names being read, for the message when it fails
        self.unreadable = 0               # tables and columns that only SQL texts name and the role may not read
        self.configured = configured_columns(cfg)
        self.written = {ident.split(name)[1] for name in (       # by build, besides the views of the data rules
            *(table(cfg, h) for h in cfg.hierarchies for table in (naming.closure_table, naming.cycles_table)),
            *(naming.shape_view(cfg, s.id) for s in cfg.shapes))}
        self.texts = _texts(cfg, gold)
        for text in self.texts:
            text.explain(conn)
        self.unexplained = sum(1 for t in self.texts if not t.complete)
        tables = {name: ident.split(e.table) for name, e in cfg.entities.items()}
        wanted = {table for _schema, table in tables.values()}
        for text in self.texts:
            wanted |= text.words | {name for _schema, name in text.scanned}
        self.found = {(r[1], r[2]): r for r in conn.run(_RELATIONS_SQL, names=sorted(wanted))}
        self.entities = {name: self.found.get(table) for name, table in tables.items()}
        self.relation = {}                # oid -> (schema, name, kind, may use the schema)
        for r in self.found.values():
            self.relation[r[0]] = (r[1], r[2], r[3], r[5])
            self.relation.setdefault(r[6], (r[7], r[8], r[9], r[10]))
        self.columns = _columns(conn, self.relation)
        views = {r[0] for r in self.found.values() if r[3] == "v"}
        self.below = {oid: set() for oid in views}
        for top, oid in conn.run(_BELOW_SQL, oids=",".join(map(str, sorted(views)))) if views else ():
            self.below[top].add(oid)

    def _read_by(self, text: _Text) -> set:
        """oids of the relations a text reads, a view instead of the tables below it."""
        named, sure = set(), set()
        for (schema, name), r in self.found.items():
            if (schema, name) in text.pairs:
                sure.add(r[0])
            elif r[4] and name in text.words:
                named.add(r[0])
        scanned = set()
        for key in text.scanned & set(self.found):
            r = self.found[key]
            scanned.add(r[0] if r[0] in named | sure else r[6])
        read, below = set(), set()
        for oid in (named | sure) & set(self.below):
            if oid in sure or not text.complete or self.below[oid] & scanned:
                read.add(oid)
                below |= self.below[oid]
        read |= {oid for oid in scanned if oid in named | sure or oid not in below}
        read |= {oid for oid in named | sure if oid not in self.below and (oid in sure or not text.complete)}
        return read

    def _skipped(self, oid: int) -> bool:
        """System catalogues, and what build writes. Other objects in the output schema count: the check role can create
        views of its own for gold SQL nowhere else."""
        schema, name = self.relation[oid][:2]
        if schema == self.cfg.source.output_schema:
            return name in self.written or _has_rule_views(self.cfg) and (name.startswith("v_rule_") or name == "v_rules_subjects")
        return schema == "information_schema" or schema.startswith("pg_")

    def _lists(self) -> dict[int, list]:
        """{oid: [(label or prefix, names, column list or None for every readable column)]}"""
        reads = {text.label: self._read_by(text) for text in self.texts}
        by_oid, only = {}, {"shapes": {}, "gold": {}}
        ours = {r[0] for r in self.entities.values() if r}
        for text in self.texts:
            for oid in reads[text.label] - ours:
                if not self._skipped(oid):
                    only[text.label.partition(".")[0]].setdefault(oid, []).append(text.label)
        words = {kind: set().union(*(t.words for t in self.texts if t.label.startswith(kind + "."))) for kind in only}
        stars = {kind: {oid for t in self.texts if t.label.startswith(kind + ".") for oid in reads[t.label]
                        if t.whole(len(self.columns[oid]) if oid in self.below else 0)} for kind in only}
        for name, r in self.entities.items():
            self.at = [f"entities.{name}"]
            if r is None:
                raise _Unreadable("missing_relation")
            base = None if r[0] in stars["shapes"] else self.configured[name] | words["shapes"]
            more = None if base is None or r[0] in stars["gold"] else base | words["gold"]
            by_oid.setdefault(r[0], []).extend([(f"entities.{name}", None, base), ("gold", [f"entities.{name}"], more)])
        for kind, relations in only.items():
            for oid, labels in relations.items():
                by_oid.setdefault(oid, []).append((kind, sorted(labels), None))
        return by_oid

    def relations(self) -> dict:
        lists = self._lists()
        found, numbered = {}, {"shapes": [], "gold": []}
        for oid, wanted in sorted(lists.items(), key=lambda item: self.relation[item[0]][:2]):
            schema, name, _kind, usage = self.relation[oid]
            readable = [(c, kind) for c, kind, may in self.columns[oid] if may and usage]
            closed = {c for c, _kind, may in self.columns[oid] if not (may and usage)}
            self.at = wanted[0][1] or [wanted[0][0]]
            entity = wanted[0][0].startswith("entities.")
            if entity and any(closed & self.configured[label.partition(".")[2]] for label, names, _c in wanted if names is None):
                raise _Unreadable("no_privilege")
            if closed and any(wants is None or closed & wants for _label, _names, wants in wanted):
                self.unreadable += 1
                if not entity and not readable:
                    continue
            entries = []
            for label, names, wants in wanted:
                chosen = [(c, kind) for c, kind in readable if wants is None or c in wants]
                if label != "gold" or not entity or chosen != entries[-1][2]:       # gold SQL adds nothing: no entry
                    entries.append((label, names, chosen))
            for (label, names, _chosen), state in zip(entries, _contents(self.conn, self.salt, schema, name,
                                                                         [chosen for _l, _n, chosen in entries])):
                if names is None:
                    found[label] = state
                else:
                    numbered[label].append({**state, "names": names})
        for kind, states in numbered.items():
            found.update({f"{kind}.{i}": state for i, state in enumerate(states, 1)})
        return found


class _Unreadable(Exception):
    """A reason of REASONS that is no database error."""


def _observe(cfg, *, source: bool, generated: bool, gold: bool, known=()) -> dict:
    """One reading of the database, in one snapshot. Never raises: `reason` and `names` say what could not be read of
    the source data, `generated_reason` whether the identity or the generated objects could not be read. With known
    (recorded database digests) nothing more is read when the database is none of them."""
    state = {"database_sha256": "", "database_form": "", "relations": {}, "generated": {}, "reason": "", "names": [],
             "generated_reason": "", "unreadable": 0, "unexplained": 0}
    conn = reads = None
    timeout = cfg.source.statement_timeout_ms
    if not os.environ.get(cfg.source.dsn_env):
        return {**state, "reason": "not_set", "generated_reason": "not_set", "names": [cfg.source.dsn_env]}
    try:
        conn = connect(cfg.source.dsn_env, timeout)
        with db.read_only(conn, timeout, isolation="repeatable read"):
            for setting in SETTINGS:
                conn.run("SET LOCAL " + setting)
            salt, state["database_form"] = _identity(conn, cfg)
            state["database_sha256"] = _digest(salt)
            if known and state["database_sha256"] not in known:
                return state
            if generated:
                state["generated_reason"] = "sql_error"
                state["generated"] = _generated(conn, cfg, salt)
                state["generated_reason"] = ""
            if source:
                reads = _Reads(conn, cfg, salt, gold)
                state["relations"] = reads.relations()
                state.update(unreadable=reads.unreadable, unexplained=reads.unexplained)
    except Exception as e:  # noqa: BLE001 - a driver message can quote values: only the fixed reason is kept
        reason = ("database_unreachable" if isinstance(e, StageError) else
                  str(e) if isinstance(e, _Unreadable) else _reason(e))
        if not state["database_sha256"] or state["generated_reason"]:
            state["generated_reason"] = reason
        state.update(reason=reason, names=reads.at if reads else [], relations={})
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:  # noqa: BLE001 - the connection is gone already
            pass
    return state


# ---- files ------------------------------------------------------------------------------------------
def _sha256(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return "unreadable"


def build_files(out: Path) -> dict[str, str]:
    folder = Path(out) / "build"
    return {f"build/{p.name}": _sha256(p) for p in sorted(folder.glob("*"))
            if p.is_file() and p.name not in NOT_WRITTEN_BY_BUILD and _PLAIN_NAME.fullmatch(p.name)
            and not p.name.startswith(".") and f"build/{p.name}" != FOR_REVIEW}


def model_files(out: Path) -> dict[str, str]:
    """cube/model.json and everything below cube/model, which is what Cube is served. Files whose names the generator
    would not write are taken together under two labels."""
    folder = Path(out) / "cube"
    found, others = {}, {}
    for path in sorted([folder / "model.json", *(folder / "model").rglob("*")]):
        if path.is_file():
            parts = path.relative_to(folder).parts
            if all(_PLAIN_NAME.fullmatch(p) for p in parts):
                found["/".join(("cube", *parts))] = _sha256(path)
            else:
                others.setdefault(OTHER_YAML if _is_yaml(path.name) else OTHER_FILES, []).append([list(parts), _sha256(path)])
    return {**found, **{label: _digest(files) for label, files in others.items()}}


def _is_yaml(name: str) -> bool:
    return name == OTHER_YAML or name.lower().endswith((".yml", ".yaml"))


# ---- around a stage -----------------------------------------------------------------------------------
def listed(names: list) -> str:
    return ", ".join(names[:MAX_NAMED]) + (f" and {len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else "")


def cause(reason: str, names: list) -> str:
    return REASONS.get(reason, REASONS["sql_error"]).format(names=listed(names) or "the source data")


def _differences(before: dict, after: dict, gold: bool) -> list[str]:
    """Names of the configuration entries whose data differs between two `relations`. Numbered entries are matched by
    their digest, which covers the relation's name: a new relation may have shifted the numbers."""
    names = [k for k in sorted(set(before) | set(after)) if k.startswith("entities.")
             and _table(before.get(k)).get("sha256") != _table(after.get(k)).get("sha256")]
    for kind in ("shapes.", "gold.") if gold else ("shapes.",):
        a, b = ({_table(v).get("sha256"): _names(v) for k, v in state.items() if k.startswith(kind)}
                for state in (before, after))
        for digest in set(a) ^ set(b):
            names += a.get(digest) or b.get(digest) or [kind.rstrip(".")]
    return sorted(set(names))


def _table(value) -> dict:
    return value if isinstance(value, dict) else {}


def _names(value) -> list[str]:
    names = _table(value).get("names")
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def begin(cfg, stage: str, out: Path) -> dict:
    """The state when a data stage starts. Never raises and adds no check: a stage that cannot reach its database says
    so itself."""
    if cfg is None or stage not in DATA_STAGES:
        return {}
    start = _observe(cfg, source=cfg.source.data_fingerprint != "off", generated=stage in ("reason", "verify"),
                     gold=stage == "verify")
    start["files"] = model_files(out) if stage == "verify" else {}
    return start


def finish(cfg, res: Result, start: dict, out: Path) -> Result:
    """Store `origin` in the result of a data stage and say what it cannot show. The status stays as the stage set it."""
    if cfg is None or res.stage not in DATA_STAGES or not start:
        return res
    stage, mode = res.stage, cfg.source.data_fingerprint
    again = mode != "off" and not start["reason"]
    end = start
    if again or stage == "build":
        end = _observe(cfg, source=again, generated=stage == "build", gold=stage == "verify")
    source = {"mode": mode, "status": "stable", "reason": "", "relations": start["relations"], "changed": []}
    if mode == "off":
        source.update(status="unavailable", reason="off")
    elif start["reason"] or end["reason"]:
        failed = start if start["reason"] else end
        source.update(status="unavailable", reason=failed["reason"], names=failed["names"])
    else:
        source["changed"] = _differences(start["relations"], end["relations"], stage == "verify")
        source["status"] = "changed" if source["changed"] else "stable"
    source.update({k: start[k] for k in ("unreadable", "unexplained") if start[k]})
    res.origin = {"schema_version": SCHEMA_VERSION, "database_sha256": start["database_sha256"] or end["database_sha256"],
                  "database_form": start["database_form"] or end["database_form"], "source": source}
    seen = end if stage == "build" else start
    if stage != "cube":
        res.origin["generated"] = seen["generated"]
    if seen["generated_reason"]:                     # cube reads no generated tables: then the identity is what is missing
        res.origin["generated_reason"] = seen["generated_reason"]
    if stage != "reason":
        res.origin["files"] = {"build": build_files, "cube": model_files}[stage](out) if stage != "verify" else start["files"]
    res.not_proven.extend(_source_notes(source, f"while {stage} ran"))
    if source["status"] == "changed" and res.status in ("fail", "error"):
        res.next_safe_action = (f"{listed(source['changed'])} changed while {stage} ran: repeat the stages on a quiet copy of the "
                                "database before you change the configuration or gold SQL. If it still does not pass there: "
                                + (res.next_safe_action or "fix the checks that failed"))
    return res


def _source_notes(source: dict, when: str) -> list[str]:
    """NOT PROVEN lines about the source data of one reading or of one stage."""
    lines = []
    if source["status"] == "changed":
        lines.append(f"source data changed {when}: {listed(source['changed'])}. The checks may have read different rows")
    elif source["reason"] == "off":
        lines.append('source data is not compared (source.data_fingerprint = "off"), so a later change of it is not seen')
    elif source["reason"]:
        lines.append(f"source data was not compared: {cause(source['reason'], _names(source))}. A later change of it is not seen")
    if source.get("unreadable"):
        lines.append(f"the check role may not read {source['unreadable']} table(s) or view(s), or columns of them, that gold SQL or "
                     "sql_violation names, so a change there is not seen")
    if source.get("unexplained"):
        lines.append(f"{source['unexplained']} gold or sql_violation text(s) could not be explained by PostgreSQL, so tables that "
                     "only they read may be missing from the comparison")
    return lines


# ---- report -------------------------------------------------------------------------------------------
def _recorded(results: dict) -> dict[str, dict]:
    return {s: results[s]["origin"] for s in DATA_STAGES if s in results and _table(results[s].get("origin"))}


def current(cfg, out: Path, results: dict, contact: bool = True) -> dict:
    """What report compares the recorded origins with: the files now, and the database now when a result records one and
    the variable with the DSN is set. contact says which: ok, unreachable, not_contacted or not_recorded."""
    recorded = _recorded(results)
    state = {"mode": cfg.source.data_fingerprint if cfg is not None else "require",
             "env": cfg.source.dsn_env if cfg is not None else "", "contact": "ok"}
    if not recorded:
        return {**state, "contact": "not_recorded"}
    state["files"] = {**build_files(out), **model_files(out)}
    if cfg is None or not contact or not os.environ.get(cfg.source.dsn_env):
        return {**state, "contact": "not_contacted"}
    state.update(_observe(cfg, source=state["mode"] != "off", generated=True, gold="verify" in recorded,
                          known={r.get("database_sha256") for r in recorded.values()}))
    if not state["database_sha256"]:
        state["contact"] = "unreachable"
    return state


def _latest(results: dict, stages) -> str:
    """The stage whose record stands for the current state when the database is not contacted: the last one to finish."""
    def when(stage):
        try:
            return datetime.strptime(str(results[stage].get("finished_at")), "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except ValueError:
            return 0.0
    return max(stages, key=lambda stage: (when(stage), DATA_STAGES.index(stage)))


def _passed(result: dict) -> bool:
    checks = result.get("checks")
    return isinstance(checks, list) and bool(checks) and all(_table(c).get("status") == "pass" for c in checks)


def _judge(results: dict, now: dict) -> tuple[dict, list]:
    """(stale, disclosed): for each data stage the first thing that differs, as {"after", "why", "names"[, "reason"]};
    differences of the source data that source.data_fingerprint = "disclose" only reports, as (stage, info)."""
    stale, disclosed = {}, []
    recorded = _recorded(results)
    if not recorded or now.get("contact") == "not_recorded":
        return stale, disclosed
    last = _latest(results, recorded) if now["contact"] == "not_contacted" else ""
    for stage in DATA_STAGES:
        if stage not in recorded:
            if stage in results and _passed(results[stage]):
                stale[stage] = {"after": "source data", "why": "data_unverified", "names": [], "reason": "not_recorded"}
            continue
        mine = recorded[stage]
        info = _objects(stage, mine, recorded, results, last, now)
        if info:
            stale[stage] = info
            continue
        info = _source(stage, mine, recorded, last, now)
        if info and now["mode"] == "disclose":
            disclosed.append((stage, info))
        elif info:
            stale[stage] = info
    return stale, disclosed


def _objects(stage: str, mine: dict, recorded: dict, results: dict, last: str, now: dict) -> dict | None:
    """The first difference of the database, the generated files or the generated tables."""
    if now["contact"] == "unreachable":
        return {"after": "database", "why": "database_unreachable", "names": [now["env"]]}
    ours, theirs = ((r.get("database_sha256"), r.get("database_form")) for r in (mine, recorded[last] if last else now))
    if not ours[0]:
        reason = str(mine.get("generated_reason") or "not_recorded")
        return {"after": "database", "why": "data_unverified", "names": [now["env"]] if reason == "not_set" else [], "reason": reason}
    if ours != theirs:
        return {"after": "database", "why": "database_changed", "names": [last or now["env"]]}
    files, present = {f: digest for f, digest in _table(mine.get("files")).items() if f != FOR_REVIEW}, now["files"]
    if not files and stage != "reason" and _passed(results[stage]):
        return {"after": "generated files", "why": "data_unverified", "names": [], "reason": "not_recorded"}
    names = set(files) if stage == "build" or not files else {f for f in {*files, *present} if f.startswith("cube/")}
    changed = sorted(f for f in names if files.get(f) != present.get(f))
    if changed:
        in_the_way = [f for f in changed if stage == "cube" and f in present and _is_yaml(f)]   # cube stops at these
        return {"after": "generated files", "why": "generated_files_changed", "names": changed,
                **({"move_out": in_the_way} if in_the_way else {})}
    if stage == "cube":
        return None
    if mine.get("generated_reason") or now.get("generated_reason"):
        reason = mine.get("generated_reason") or now["generated_reason"]
        return {"after": "generated tables", "why": "data_unverified", "names": ["the generated tables"], "reason": str(reason)}
    against = recorded[_latest(results, [s for s in recorded if s != "cube"])] if last else now
    before, after = _table(mine.get("generated")), _table(against.get("generated"))
    changed = sorted(k for k in {*before, *after} if before.get(k) != after.get(k))
    if changed:
        return {"after": "generated tables", "why": "generated_tables_changed", "names": changed}
    return None


def _source(stage: str, mine: dict, recorded: dict, last: str, now: dict) -> dict | None:
    """The difference of the source data."""
    source = _table(mine.get("source"))
    if now["mode"] == "off":
        return None
    info = {"after": "source data", "why": "data_changed"}
    if source.get("status") == "changed":
        return {**info, "names": _names({"names": source.get("changed")}), "reason": "while_running"}
    against = _table(recorded[last].get("source")) if last else now
    for state in (source, against):
        if state.get("reason") or (state is source and state.get("status") != "stable"):
            return {**info, "why": "data_unverified", "names": _names(state), "reason": str(state.get("reason") or "not_recorded")}
    # the other stages do not record what only gold SQL reads
    gold = stage == "verify" and last in ("", "verify")
    names = _differences(_table(source.get("relations")), _table(against.get("relations")), gold)
    return {**info, "names": names} if names else None


def staleness(results: dict, now: dict) -> dict:
    return _judge(results, now)[0]


def notes(results: dict, now: dict, stale: dict, say_not_contacted: bool = True) -> list[str]:
    """NOT PROVEN lines of report: what it could not compare, or found and was told only to disclose."""
    if now["contact"] == "not_recorded":
        return [NOT_RECORDED] if any(stage in results and stage not in stale for stage in DATA_STAGES) else []
    lines = []
    if now["contact"] == "not_contacted" and say_not_contacted:
        lines.append((f"{now['env']} is not set" if now["env"] else "there is no configuration")
                     + ", so the database was not contacted: changes of the source data or the generated tables after the last "
                       "stage are not seen")
    if now["mode"] == "off":
        lines += _source_notes({"status": "unavailable", "reason": "off"}, "")
    found = {}
    for stage, info in _judge(results, now)[1]:
        text = ("source data was not compared: " + cause(info["reason"], info["names"]) if info["why"] == "data_unverified"
                else f"source data changed {'while the checks ran' if info.get('reason') else 'after the checks'}: "
                     + listed(info["names"]))
        found.setdefault(text, []).append(stage)
    return lines + [f'{text} ({", ".join(stages)}; source.data_fingerprint = "disclose")' for text, stages in found.items()]


def next_action(stale: dict, then: str) -> str:
    """The next step of report: `then` (which stages to run again), with what has to be done before it."""
    checked = [stale.get(stage, {"why": ""}) for stage in ("build", "verify")]
    if all(info["why"] == "database_changed" and info["names"][0] not in DATA_STAGES for info in checked):
        return (f"{checked[0]['names'][0]} names another database than the one that was checked: correct the variable and rerun "
                f"report. If you mean this database, {then}")
    for info in stale.values():
        names, reason = listed(info.get("names", [])), info.get("reason", "")
        if info["why"] == "database_unreachable":
            return (f"{names} names a database that cannot be reached: start the server or correct the variable, then rerun "
                    "report. Without the variable, report judges the saved results alone and says so")
        if info["why"] == "data_unverified" and reason in ("statement_timeout", "no_privilege"):
            remedy = "raise source.statement_timeout_ms" if reason == "statement_timeout" else "grant the check role SELECT on it"
            other = ', or set source.data_fingerprint = "disclose"' if info["after"] == "source data" else ""
            return f"{cause(reason, info['names'])}: {remedy}{other}. Then run every stage from build on again and rerun report"
        if info["why"] == "data_changed" and reason == "while_running":
            return (f"{names} changed while the checks ran: use a quiet copy of the database, or set source.data_fingerprint = "
                    f'"disclose" where the data never rests. Then {then}')
        if info.get("move_out"):
            return (f"move {listed(info['move_out'])} out of cube/model/, because cube stops at a .yml or .yaml file there that it "
                    f"did not write or that was changed since. Then {then}")
    return then


def summary(results: dict, now: dict) -> dict:
    """The `origin` key of report.json: how the saved results were compared, in counts."""
    out = {"schema_version": SCHEMA_VERSION, "mode": now["mode"], "database": now["contact"], "files": len(now["files"])}
    if now["contact"] == "ok":
        out.update(relations=len(now["relations"]), generated=len(now["generated"]))
    out["disclosed"] = sorted({stage for stage, _info in _judge(results, now)[1]})
    return out


def markdown(recorded) -> str:
    """The line of report.md about report.json's `origin`."""
    recorded = _table(recorded)
    if recorded.get("database") == "ok":
        return (f"Compared with the database now: {recorded.get('relations')} source tables or views, {recorded.get('generated')} "
                f"generated tables or views, {recorded.get('files')} generated files.")
    return f"Compared now: {recorded.get('files')} generated files. The database was not read."


def assumptions(recorded) -> set[str]:
    """The codes of report.ASSUMPTION_CODES that report.json's `origin` stands for."""
    recorded = _table(recorded)
    return ({"database_not_contacted"} if recorded.get("database") == "not_contacted" else set()) | (
        {"source_data_not_compared"} if recorded.get("mode") == "off" or recorded.get("disclosed") else set())
