"""check-model: the values that the parameter of a gold file gets when the mapping gives no `cases`.

The model alone cannot give them. A model that lost all rows of a class does not know the class any more, so nobody would
ask for it, and the loss would pass. The table behind the model cannot give them either, because it may be the wrong one.
The gold SQL itself says what it can be asked for: the plan that PostgreSQL makes for it shows every expression that it
compares with the parameter. Those of their values that the model lacks are asked as well. What the plan does not show like
this counts as not known, and so does an expression that may hold other values than the plan says: the name of a column is
certain only on a way from the table that hands its columns on as they are.

For all values that none of these expressions has, every comparison is false, and the gold SQL returns the same. So it is
run once for a value that nobody has (`nobody`). When it returns something for it, as a price list with a price for everybody
else does, the values of the expressions are not all that it answers for, and they count as not known. The same follows
when it returns something for a value of the model that they do not have (`strange`): then the plan was read wrongly.
"""

import json
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import db
from .compare import expected_errors
from .model_compare import array_literal, as_text, sample

MAX_SOURCES = 50
_HIDING = {"Values Scan", "Foreign Scan", "Custom Scan"}      # nodes of a plan that do not show all their expressions
_SAME_NAMES = {None, "Outer", "Inner", "Member"}
_UNIONS = {"Append", "Merge Append", "SetOp"}                 # above them a column bears the name that it has in the first part
# Nodes that hand the columns of their input on, so that each keeps its name and its values. And those that compare nothing.
_KEEPING = {"Nested Loop", "Hash Join", "Merge Join", "Hash", "Materialize", "Memoize", "Gather", "Gather Merge", "Sort",
            "Incremental Sort", "Aggregate", "Group", "Unique", "WindowAgg", "Limit", "Result", "ProjectSet"}
_ENDING = {"Limit", "Sort", "Incremental Sort", "Unique", "Gather", "Gather Merge", "Append", "Merge Append"}
# The sides of a join that can be a row of NULLs. Of every other kind, such as Full, both can.
_FILLED = {"Inner": (), "Semi": (), "Right Semi": (), "Left": ("Inner",), "Anti": ("Inner",), "Right": ("Outer",), "Right Anti": ("Outer",)}
_KEYS = {"Group Key", "Sort Key", "Presorted Key"}
_NO_EXPRESSIONS = {"Plans", "Schema", "Relation Name", "Alias", "Index Name", "CTE Name", "Function Name", "Subplan Name"}
_PARAMETER = re.compile(r"\$1(?!\d)")
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_CAST = re.compile(r'::(?:[\w.]|"x*")+(?: varying| precision| with(?:out)? time zone)?(?:\(\d+(?:,\d+)?\))?(?:\[\])*')
_NAME = r'(?:[\w$]+|"(?:[^"]|"")*")'
_ROW_NAME = re.compile(rf'(?<![\w$".])({_NAME})\.(?=[\w"])')
_COLUMN = re.compile(rf'(?<![\w$".])sxc_row\.({_NAME})')
_PLAIN = re.compile(rf"{_NAME}\.{_NAME}")
# FROM part AS p (id, class): the plan shows the new names, and they can be those of other columns of the table.
_TABLE = rf"(?:{_NAME}\s*\.\s*){{0,2}}({_NAME})"
_RENAMED = re.compile(rf"""(?i)(?:\bfrom\b|\bjoin\b|,)[\s(]*(?:only\s*\(\s*{_TABLE}\s*\)|(?:only\b\s*)?{_TABLE})(?:[\s*]+|(?<=[")]))(?:as\b\s*)?"""
                      r"(?!(?:as|on|using|where|having|limit|offset|join|union|except|intersect|in|and|or|then|else|when)\b)"
                      rf"{_NAME}\s*\(\s*{_NAME}(?:\s*,\s*{_NAME})*\s*\)")
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
# Before version 17 a plan only names a subquery that stands in an expression. What IN or ANY looks up in it can be the parameter.
_SUBQUERY = re.compile(r"SubPlan \d")
# A partition stands for the table that it belongs to, when the role can read that one. Row security can hide rows from
# this role that a view shows it.
_TABLES = """SELECT m.nspname, r.relname, quote_ident(n.nspname) || '.' || quote_ident(c.relname),
    row_security_active(r.oid) OR row_security_active(c.oid)
FROM unnest(CAST(:schemas AS text[]), CAST(:names AS text[])) AS t (nspname, relname)
JOIN pg_namespace m ON m.nspname = t.nspname JOIN pg_class r ON r.relname = t.relname AND r.relnamespace = m.oid
CROSS JOIN LATERAL (SELECT CAST(pg_partition_root(r.oid) AS oid) AS root) AS p
JOIN pg_class c ON c.oid = CASE WHEN has_any_column_privilege(p.root, 'SELECT') THEN p.root ELSE r.oid END
JOIN pg_namespace n ON n.oid = c.relnamespace"""
# The names of the tables and of those that they are parts of, and every text through which PostgreSQL can read them: the
# views on them, and the SQL functions that it puts into a statement as if they were views.
_READERS = """WITH RECURSIVE t (oid) AS (
    SELECT r.oid FROM unnest(CAST(:schemas AS text[]), CAST(:names AS text[])) AS u (nspname, relname)
    JOIN pg_namespace n ON n.nspname = u.nspname JOIN pg_class r ON r.relname = u.relname AND r.relnamespace = n.oid
    UNION SELECT i.inhparent FROM t JOIN pg_inherits i ON i.inhrelid = t.oid)
SELECT CAST(r.relname AS text), '' FROM t JOIN pg_class r ON r.oid = t.oid
UNION SELECT '', pg_get_viewdef(w.ev_class) FROM t JOIN pg_depend d ON d.refobjid = t.oid AND d.refclassid = CAST('pg_class' AS regclass)
    AND d.classid = CAST('pg_rewrite' AS regclass) JOIN pg_rewrite w ON w.oid = d.objid
UNION SELECT '', pg_get_functiondef(f.oid) FROM pg_proc f JOIN pg_language l ON l.oid = f.prolang
WHERE l.lanname = 'sql' AND f.proretset AND f.prokind = 'f' AND f.oid >= 16384"""
# The values of an expression that are not among the known ones, compared by PostgreSQL in their own type and collation,
# and first a NULL when a row has it. Below them the places of the `asked` values that the expression has. The second SELECT
# is the row of NULLs that an outer join gives. An aggregate or a window function is an error inside VALUES.
_OTHERS = """WITH sxc_values (sxc_value) AS MATERIALIZED (
    SELECT sxc_one.sxc_value FROM {table} AS sxc_row CROSS JOIN LATERAL (VALUES ({expression})) AS sxc_one (sxc_value)
    UNION
    SELECT sxc_one.sxc_value FROM (SELECT 1) AS sxc_none LEFT JOIN {table} AS sxc_row ON false
    CROSS JOIN LATERAL (VALUES ({expression})) AS sxc_one (sxc_value) WHERE sxc_one.sxc_value IS NOT NULL)
(SELECT CAST(sxc_value AS text), CAST(NULL AS integer) FROM sxc_values
 WHERE sxc_value IS NULL OR sxc_value <> ALL (:known) ORDER BY 1 NULLS FIRST LIMIT {limit})
UNION ALL SELECT NULL, unnest(array_positions(:asked, sxc_value)) FROM sxc_values"""
# The type of the parameter of a prepared statement with all of its values when it is an enumeration, and the type of an expression.
_KIND = "SELECT CASE t.typtype WHEN 'b' THEN CAST(t.typname AS text) WHEN 'e' THEN 'enum' ELSE '' END"
_TYPE = _KIND + """, ARRAY(SELECT CAST(e.enumlabel AS text) FROM pg_enum e WHERE e.enumtypid = t.oid ORDER BY e.enumsortorder)
FROM pg_prepared_statements s JOIN pg_type t ON t.oid = s.parameter_types[1] WHERE s.name = :name"""
_TYPE_OF = _KIND + " FROM pg_type t WHERE t.oid = pg_typeof((SELECT {expression} FROM {table} AS sxc_row LIMIT 0))"
_SHORTER = "SELECT 1 FROM unnest(CAST(:known AS text[])) AS sxc_given (sxc_text) WHERE ({keeps}) IS NOT TRUE LIMIT 1"


@dataclass(frozen=True)
class Kind:
    """What is known about a type of the parameter, or of an expression that is compared with it. PostgreSQL reads the text of a
    value in both, and it can lose a part of the text there without a word: 2026-03-02 14:30 becomes the date 2026-03-02 and
    finds its rows, although no row has that value."""
    nobody: str = ""                                    # how a value that nobody has is written
    casts: str = "text|character varying"               # the casts after which two different values are still different
    form: str = ""                                      # how a text looks that the type reads whole, when it reads others in part
    keeps: str = ""                                     # SQL: whether the type keeps all of sxc_text, when its form does not tell


_DIGITS = "CAST(sxc_text AS numeric) = CAST(CAST(CAST(sxc_text AS {}) AS text) AS numeric)"
_MOMENT = "CAST(sxc_text AS {}) = CAST(sxc_text AS timestamptz)"
# PostgreSQL drops more than a time behind a day without a word: 2026-03-02 AM, 2026-03-02 Mon and 2026-03-02 * are that day
# for it. It makes 14:31 of 14:30:60 and the next day of 24:00, and it rounds the seventh digit of a second.
_DAY = r"(?:\d{8}|\d{4}([-/.])\d\d?\1\d\d?|\d\d?([-/.])\d\d?\2\d{4})"
_CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6}0*)?)?"
_CLOCKS = {"date": r"00:00(?::00(?:\.0+)?)?", "timestamp": _CLOCK, "timestamptz": _CLOCK}
_ZONE = r"(?:Z|[+-]\d\d(?::?\d\d){0,2})?"               # a date and a timestamp drop it. `keeps` tells whether it is that of the server
# A type that is not named here counts as not known: money and a domain over numeric(8,2) round, and interval takes 30 days for
# one month.
_KINDS = {
    **dict.fromkeys(("text", "varchar", "bpchar", "citext"), Kind("sxc-nobody-{}", "text|character varying|bpchar")),
    **dict.fromkeys(("int2", "int4"), Kind("-200{}", "text|character varying|numeric|double precision")),
    **dict.fromkeys(("int8", "numeric"), Kind("-200{}", "text|character varying|numeric")),
    **{name: Kind("-200{}", keeps=_DIGITS.format(name)) for name in ("float4", "float8")},
    **{name: Kind("1000-01-{}", form=rf"{_DAY}(?:[T ]{clock}{_ZONE})?", keeps=_MOMENT.format(name)) for name, clock in _CLOCKS.items()},
    "time": Kind("23:59:58.7654{}", form=rf"{_CLOCK}|24:00(?::00)?"),
    "uuid": Kind("5c0de000-0000-4000-8000-0000000000{}"), "inet": Kind("203.0.113.{}"), "bool": Kind(), "enum": Kind()}


@dataclass(frozen=True, order=True)
class Source:
    """What a gold statement compares its parameter with: an expression over one row of a table, named sxc_row in it."""
    table: str
    expression: str

    def places(self) -> list[str]:
        """The columns that the expression reads."""
        return [f"{self.table}.{column}" for column in _COLUMN.findall(_masked(self.expression, "'"))]


@dataclass
class Values:
    """What one parameter is asked with. Without a source nothing but the model could give its values."""
    parameter: str
    member: str
    asked: list[str]                        # of the `known` values that the model has
    known: int
    null: str                               # what is NULL in some rows, which no parameter can ask for
    sources: list[Source] = field(default_factory=list)
    lost: int = 0                           # how many values the sources have and the model lacks
    more: bool = False                      # there are more of them than were read
    missing: list[str] = field(default_factory=list)      # those of them that are asked
    strange: list[str] = field(default_factory=list)      # those of `asked` that no source has
    nobody: list[str] = field(default_factory=list)       # one value that neither a source nor the model has
    answered: bool = False                  # the gold SQL returned something for one of these two

    def places(self) -> str:
        return places(self.sources)

    def complete(self) -> bool:
        """Whether the gold SQL returns nothing for every value that is neither asked nor named as left out."""
        return bool(self.sources) and not self.answered


def places(sources) -> str:
    return ", ".join(dict.fromkeys(place for source in sources for place in source.places()))


# ---- the expressions of a plan ------------------------------------------------------------------------------------
def _masked(text: str, quotes: str = "'\"") -> str:
    """The text with the inside of its quoted parts hidden and every character at its place."""
    return _QUOTED.sub(lambda m: m[0][0] + "x" * (len(m[0]) - 2) + m[0][0] if m[0][0] in quotes else m[0], text)


def _group(text: str, start: int, end: int) -> tuple[int, int] | None:
    """The inside of the innermost parentheses around text[start:end]."""
    left, depth = start, 0
    while depth >= 0:
        left -= 1
        if left < 0:
            return None
        depth += (text[left] == ")") - (text[left] == "(")
    right, depth = end - 1, 0
    while depth >= 0:
        right += 1
        if right == len(text):
            return None
        depth += (text[right] == "(") - (text[right] == ")")
    return left + 1, right


def _operand(text: str, start: int, end: int) -> tuple[int, int]:
    """The parameter with the parentheses and casts that belong to it: ($1), ($1)::text."""
    while _group(text, start, end) == (start, end):
        cast = _CAST.match(text, end + 1)
        if not cast and start > 1 and re.match(r'[\w"$]', text[start - 2]):               # a function: f($1)
            break
        start, end = start - 1, cast.end() if cast else end + 1
    return start, end


def compared(text: str, casts: str = _KINDS["text"].casts) -> set[str] | None:
    """What an expression of a plan compares with $1 by =; None when it uses $1 in another way, or after another cast than
    `casts`: with CAST(:part AS varchar(6)), P-1001-B, which no row has, finds the rows of P-1001. PostgreSQL writes every
    operator with its operands into parentheses of their own."""
    shown, found = _masked(text), set()
    for use in _PARAMETER.finditer(shown):
        start, end = _operand(shown, *use.span())
        left, right = _group(shown, start, end) or (0, len(shown))
        if end == right and shown[left:start].endswith(" = "):
            other = slice(left, start - 3)
        elif start == left and shown[end:right].startswith(" = "):
            other = slice(end + 3, right)
        elif start == left and shown[end:right] in (" IS NULL", " IS NOT NULL"):
            continue
        else:
            return None
        if ("::" in re.sub(rf"::(?:{casts})(?![\w$.(\[])", "", shown[start:end]) or _PARAMETER.search(shown[other])
                or shown[other].startswith(("ANY (", "ALL ("))):
            return None
        found.add(text[other])
    return found


def _plain_name(name: str) -> str:
    """A name of a statement as the catalog holds it."""
    return name[1:-1].replace('""', '"') if name[0] == '"' else name.lower()


def _is_parameter(text: str) -> bool:
    """Whether a text of the plan is nothing but the parameter, such as ($1)::text."""
    shown = _masked(text)
    use = _PARAMETER.search(shown)
    return bool(use) and _operand(shown, *use.span()) == (0, len(shown))


def _over_one_table(expression: str, tables: dict[str, tuple]) -> tuple[tuple, str] | None:
    """What `tables` has for the table that the expression reads, and the expression with sxc_row as the name of its row.
    None when it reads no table or several."""
    parts, last, used = [], 0, set()
    for found in _ROW_NAME.finditer(_masked(expression, "'")):
        name = _plain_name(found[1])
        if name in tables:
            used.add(name)
            parts += [expression[last:found.start()], "sxc_row."]
            last = found.end()
    return (tables[used.pop()], "".join(parts) + expression[last:]) if len(used) == 1 else None


def _nodes(plan: dict, renamed: bool = False, above: tuple = ()):
    """The path from the top to every node, and whether its columns get other names above it: a subquery, a CTE. The gold
    file itself is the subquery sxc_gold of its statement."""
    path = (*above, plan)
    yield path, renamed
    below = renamed or plan["Node Type"] == "Subquery Scan" and plan["Alias"] != "sxc_gold"
    for child in plan.get("Plans", []):
        yield from _nodes(child, below or child.get("Parent Relationship") not in _SAME_NAMES, path)


def _parts(union: dict) -> list[dict]:
    """The parts of a union, also when one of them is a union itself."""
    return [part for child in union.get("Plans", []) if child.get("Parent Relationship") in _SAME_NAMES
            for part in (_parts(child) if child["Node Type"] in _UNIONS else [child])]


def _hides_the_parameter(path: tuple) -> bool:
    """Whether a union hands the parameter on in a way that the nodes above it do not show. A comparison there names the
    column of the first part, and a GROUP BY puts the parameter of one part together with the values of another. At the end
    of the statement nothing compares any more."""
    *above, union = path
    if union["Node Type"] not in _UNIONS or all(
            step["Node Type"] in _ENDING or step.get("Alias") == "sxc_gold"
            or step["Node Type"] == "Aggregate" and step.get("Output") == step.get("Group Key") for step in path):
        return False
    places = [{place for place, text in enumerate(part.get("Output", [])) if _is_parameter(text)} for part in _parts(union)]
    grouped = any(step["Node Type"] == "WindowAgg" or any(map(_is_parameter, step.get("Group Key", [])))
                  and step["Group Key"] != step.get("Output") for step in above)
    return any(part - places[0] or grouped and places[0] - part for part in places)


def _can_be_empty(way: tuple) -> bool:
    """Whether a row from the end of this way can arrive at its start as a row of NULLs, or with NULL in some columns."""
    return any("Grouping Sets" in step or "Join Type" in step
               and below.get("Parent Relationship") in _FILLED.get(step["Join Type"], ("Outer", "Inner")) for step, below in zip(way, way[1:]))


def _certain(node: tuple, scan: tuple, expression: str, paths: list[tuple]) -> bool:
    """Whether an expression over one table, shown at the end of the path `node`, has no other values than those that it has
    over the rows of this table and over a row of NULLs. `scan` is the path to the table."""
    if node[-1] is scan[-1]:
        return True                                           # a scan compares the columns of its own row
    meet = sum(a is b for a, b in zip(scan, node)) - 1
    way = scan[meet:]                                         # from the last node that both paths share down to the table
    if any(step["Node Type"] not in _KEEPING for step in way[:-1]):
        return False
    for path in paths:
        if len(path) <= meet + 1 or path[meet] is not way[0]:
            continue
        beside, empty = all(path[-1] is not step for step in way), _can_be_empty(path[meet:])
        for text in path[-1].get("Output", []):
            own = _over_one_table(text, {scan[-1]["Alias"]: scan})
            # The columns of the table come on a second way as well: LATERAL (SELECT p.class UNION ALL SELECT p.old_class).
            # Or a part of the expression was computed where it is NULL as a whole later, whatever a row of NULLs gives.
            if own and beside or empty and not _PLAIN.fullmatch(text) and (own or f"({text})" in expression):
                return False
    grouped = any("Grouping Sets" in step for step in way[:-1])                          # each column can be NULL alone
    return not grouped or len(set(_COLUMN.findall(_masked(expression, "'")))) == 1


def _texts(value, key: str = "", wanted: re.Pattern = _PARAMETER):
    """(property, text) for all expressions of a node that name the parameter, without those of the nodes below it."""
    if isinstance(value, dict):
        for name, item in value.items():
            if name not in _NO_EXPRESSIONS:
                yield from _texts(item, name, wanted)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item, key, wanted)
    elif isinstance(value, str) and wanted.search(_masked(value)):
        yield key, value


def _run_elsewhere(node: tuple, scan: tuple, paths: list[tuple]) -> bool:
    """Whether another node runs the subquery in which `node` compares a column of the row outside. PostgreSQL prints such a
    subquery only below the first of these nodes and with the names of that one: the parts of a union, partitions."""
    for step in node[sum(a is b for a, b in zip(scan, node)):]:
        if step.get("Parent Relationship") == "SubPlan":
            name = re.compile(rf"\b{re.escape(step['Subplan Name'])}(?!\d)")
            if any(all(path[-1] is not above for above in node) and any(_texts(path[-1], wanted=name)) for path in paths):
                return True
    return False


def _maybe_computed_again(part: str, node: tuple, paths: list[tuple]) -> bool:
    """Whether a union below `node` hands on both this text and a column of it. A node above the union can then compute the
    same from the rows of all parts, and the plan shows it like the text that the first part has computed."""
    columns = {part[slice(*found.span())] for found in _PLAIN.finditer(_masked(part, "'"))}
    return any(columns.intersection(_parts(path[-1])[0].get("Output", [])) for path in paths
               if path[-1]["Node Type"] in _UNIONS and len(path) > len(node) and path[len(node) - 1] is node[-1])


def plan_sources(plan: dict, casts: str = _KINDS["text"].casts) -> set[tuple[tuple[str, str], str]]:
    """((schema, table), expression) for all that a plan compares with $1. Empty when it may use $1 in another way."""
    nodes = list(_nodes(plan))
    paths = [path for path, _ in nodes]
    if any(path[-1]["Node Type"] in _HIDING or _hides_the_parameter(path) for path in paths):
        return set()
    scans = {path[-1]["Alias"]: path for path in paths if "Relation Name" in path[-1]}
    # A node repeats in parentheses what a node below it has computed. That is looked at where it was computed.
    computed = sorted({text for path in paths for _, text in _texts({"Output": path[-1].get("Output")}) if not _is_parameter(text)},
                      key=len, reverse=True)
    found = set()
    for path, renamed in nodes:
        for key, text in _texts(path[-1]):
            if _is_parameter(text):
                if key in _KEYS or key == "Output" and not renamed:
                    continue
                return set()
            for part in computed:
                if f"({part})" in text and _maybe_computed_again(part, path, paths):
                    return set()
                text = text.replace(f"({part})", "NULL")
            expressions = compared(text, casts)
            sources = [_over_one_table(expression, scans) for expression in expressions or []]
            if expressions is None or None in sources or not all(
                    _certain(path, *source, paths) and not _run_elsewhere(path, source[0], paths) for source in sources):
                return set()
            found.update(((scan[-1]["Schema"], scan[-1]["Relation Name"]), expression) for scan, expression in sources)
    return found


# ---- PostgreSQL ---------------------------------------------------------------------------------------------------
@contextmanager
def _prepared(conn, statement: str):
    name, _, _ = conn.prepare_statement(statement, ())
    try:
        yield name.rstrip(bytes(1)).decode("ascii")
    finally:
        conn.close_prepared_statement(name)


def renamed(text: str) -> set[str]:
    """The tables to which a statement or the source of a view or function gives other column names."""
    return {_plain_name(found[1] or found[2]) for shown in (text, _COMMENT.sub(" ", text)) for found in _RENAMED.finditer(shown)}


def nobody(kind: str, labels: list[str], taken: set[str]) -> list[str] | None:
    """One value of a type that is none of the taken ones: empty when all of its values are taken, None when none was found."""
    if kind in ("bool", "enum"):
        return [label for label in labels or ("true", "false") if label not in taken][:1]
    return next(([value] for n in range(10, 29) if (value := _KINDS[kind].nobody.format(n)) not in taken), None)


def sources_of(conn, statement: str, name: str, kind: str) -> list[Source]:
    """What a statement, prepared under a name, compares its only parameter with; empty when that is not known. Needs a transaction."""
    conn.run("SET LOCAL plan_cache_mode = force_generic_plan")               # so that the plan shows $1 and no value
    conn.run("SET LOCAL enable_partition_pruning = off")
    plan = conn.run(f"EXPLAIN (VERBOSE, COSTS OFF, FORMAT JSON) EXECUTE {name} (NULL)")[0][0]
    conn.run("SET LOCAL plan_cache_mode = auto")                             # a plan for each list of values: it can hash them
    plan = (json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]
    if db.server_version_num(conn) < 170000 and any(any(_texts(path[-1], wanted=_SUBQUERY)) for path, _ in _nodes(plan)):
        return []
    found = plan_sources(plan, _KINDS[kind].casts)
    if not found:
        return []
    names = sorted({table for table, _ in found})
    names = {"schemas": array_literal([schema for schema, _ in names]), "names": array_literal([table for _, table in names])}
    tables, readers = conn.run(_TABLES, **names), conn.run(_READERS, **names)
    called = {name for name, _ in readers}
    if any(row_security for *_, row_security in tables) or any(called & renamed(text) for text in [statement, *(text for _, text in readers)]):
        return []
    whole = {(schema, table): name for schema, table, name, _ in tables}
    sources = sorted({Source(whole[table], expression) for table, expression in found})
    return sources if len(sources) <= MAX_SOURCES else []


def _shortened(conn, kinds: set[str], texts) -> bool:
    """Whether one of these types drops or rounds a part of one of the texts, or may do so."""
    forms = [re.compile(_KINDS[kind].form) for kind in kinds if _KINDS[kind].form]
    if not all(form.fullmatch(text) for form in forms for text in texts):
        return True
    keeps = " AND ".join(f"({_KINDS[kind].keeps})" for kind in sorted(kinds) if _KINDS[kind].keeps)
    return bool(keeps and texts and conn.run(_SHORTER.format(keeps=keeps), known=array_literal(list(texts))))


def choose(conn, cfg, statement: str, parameter: str, member: str, given: list) -> Values:
    """given: the values that the model has for the member of the parameter."""
    known = sorted({as_text(value) for value in given if value is not None})
    values = Values(parameter, member, sample(known, cfg.max_cases), len(known), member if None in given else "")
    try:
        with db.read_only(conn, cfg.statement_timeout_ms), _prepared(conn, statement) as name:
            [[kind, labels]] = conn.run(_TYPE, name=name) or [["", []]]             # no row: the statement does not use $1
            sources = sources_of(conn, statement, name, kind) if kind in _KINDS else []
            kinds = {kind, *(conn.run(_TYPE_OF.format(table=source.table, expression=source.expression))[0][0] for source in sources)}
            floats = kinds & {"float4", "float8"}
            # The text of a value would not find its own row: 0.1 as double precision is not equal to 0.1 as real, and with
            # extra_float_digits below 1 a server shows 0.1 + 0.2 as 0.3. It is no help to set that here, because the gold SQL
            # runs without it: where it compares the text of such a number, it knows 0.3.
            if (not sources or not kinds <= _KINDS.keys() or len(floats) > 1 or _shortened(conn, kinds, known)
                    or floats and int(conn.run("SHOW extra_float_digits")[0][0]) < 1):
                return values
            read = [conn.run(_OTHERS.format(table=source.table, expression=source.expression, limit=int(cfg.max_rows)),
                             known=array_literal(known), asked=array_literal(values.asked)) for source in sources]
            found = [[value for value, place in rows if place is None] for rows in read]
            times = Counter(value for others in found for value in others if value is not None)
            if len(kinds) > 1 and _shortened(conn, kinds, times):
                return values
    except expected_errors():
        return values
    unknown = nobody(kind, labels, {*known, *times})
    if unknown is None:
        return values
    had = {place for rows in read for _, place in rows}
    values.nobody, values.strange = unknown, [value for place, value in enumerate(values.asked, 1) if place not in had]
    # First those that all sources have: a join of two tables gives rows for no others.
    common = sample([value for value, count in times.items() if count == len(sources)], cfg.max_cases)
    values.missing = common + sample([value for value, count in times.items() if count < len(sources)], cfg.max_cases - len(common))
    values.sources, values.lost = sources, len(times)
    values.more = any(len(others) >= cfg.max_rows for others in found)
    values.null = values.null or places(source for source, others in zip(sources, found) if None in others)
    return values
