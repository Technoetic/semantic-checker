"""check-model: the values that the parameter of a gold file gets when the mapping gives no `cases`.

The model alone cannot give them. A model that lost all rows of a class does not know the class any more, so nobody would
ask for it, and the loss would pass. The table behind the model cannot give them either, because it may be the wrong one.
The gold SQL itself says what it can be asked for: the plan that PostgreSQL makes for it shows every expression that it
compares with the parameter. For a value that none of them has, every such comparison is false. So their values are
complete, and those that the model lacks are asked as well. What the plan does not show like this counts as not known.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from . import db
from .compare import expected_errors
from .model_compare import array_literal, as_text, sample

MAX_SOURCES = 50
_HIDING = {"Values Scan", "Foreign Scan", "Custom Scan"}      # nodes of a plan that do not show all their expressions
_SAME_NAMES = {None, "Outer", "Inner", "Member"}
_KEYS = {"Group Key", "Sort Key", "Presorted Key"}
_NO_EXPRESSIONS = {"Plans", "Schema", "Relation Name", "Alias", "Index Name", "CTE Name", "Function Name"}
_PARAMETER = re.compile(r"\$1(?!\d)")
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_CAST = re.compile(r'::(?:[\w.]|"x*")+(?: varying| precision| with(?:out)? time zone)?(?:\(\d+(?:,\d+)?\))?(?:\[\])*')
_NAME = r'(?:[\w$]+|"(?:[^"]|"")*")'
_ROW_NAME = re.compile(rf'(?<![\w$".])({_NAME})\.(?=[\w"])')
_COLUMN = re.compile(rf'(?<![\w$".])sxc_row\.({_NAME})')
# A partition stands for the table that it belongs to, when the role can read that one. Row security can hide rows from
# this role that a view shows it.
_TABLES = """SELECT m.nspname, r.relname, quote_ident(n.nspname) || '.' || quote_ident(c.relname),
    row_security_active(r.oid) OR row_security_active(c.oid)
FROM unnest(CAST(:schemas AS text[]), CAST(:names AS text[])) AS t (nspname, relname)
JOIN pg_namespace m ON m.nspname = t.nspname JOIN pg_class r ON r.relname = t.relname AND r.relnamespace = m.oid
CROSS JOIN LATERAL (SELECT CAST(pg_partition_root(r.oid) AS oid) AS root) AS p
JOIN pg_class c ON c.oid = CASE WHEN has_any_column_privilege(p.root, 'SELECT') THEN p.root ELSE r.oid END
JOIN pg_namespace n ON n.oid = c.relnamespace"""
# The values of an expression that are not among the known ones, compared by PostgreSQL in their own type and collation,
# and first a NULL when a row has it. The second SELECT is the row of NULLs that an outer join gives. An aggregate or a
# window function is an error inside VALUES.
_OTHERS = """SELECT CAST(sxc_value AS text) FROM (
    SELECT sxc_one.sxc_value FROM {table} AS sxc_row CROSS JOIN LATERAL (VALUES ({expression})) AS sxc_one (sxc_value)
    UNION
    SELECT sxc_one.sxc_value FROM (SELECT 1) AS sxc_none LEFT JOIN {table} AS sxc_row ON false
    CROSS JOIN LATERAL (VALUES ({expression})) AS sxc_one (sxc_value) WHERE sxc_one.sxc_value IS NOT NULL
    OFFSET 0) AS sxc_values
WHERE sxc_value IS NULL OR sxc_value <> ALL (:known) ORDER BY 1 NULLS FIRST LIMIT {limit}"""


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

    def places(self) -> str:
        return places(self.sources)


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


def compared(text: str) -> set[str] | None:
    """What an expression of a plan compares with $1 by =; None when it uses $1 in another way. PostgreSQL writes every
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
        if _PARAMETER.search(shown[other]) or shown[other].startswith(("ANY (", "ALL (")):
            return None
        found.add(text[other])
    return found


def _over_one_table(expression: str, tables: dict[str, tuple[str, str]]) -> tuple[tuple[str, str], str] | None:
    """The table that the expression reads, and the expression with sxc_row as the name of its row. None when it reads
    no table or several."""
    parts, last, used = [], 0, set()
    for found in _ROW_NAME.finditer(_masked(expression, "'")):
        name = found[1][1:-1].replace('""', '"') if found[1][0] == '"' else found[1]
        if name in tables:
            used.add(name)
            parts += [expression[last:found.start()], "sxc_row."]
            last = found.end()
    return (tables[used.pop()], "".join(parts) + expression[last:]) if len(used) == 1 else None


def _nodes(plan: dict, renamed: bool = False):
    """Every node, and whether its columns get other names above it: a subquery, a CTE. The gold file itself is the
    subquery sxc_gold of its statement."""
    yield plan, renamed
    below = renamed or plan["Node Type"] == "Subquery Scan" and plan["Alias"] != "sxc_gold"
    for child in plan.get("Plans", []):
        yield from _nodes(child, below or child.get("Parent Relationship") not in _SAME_NAMES)


def _texts(value, key: str = ""):
    """(property, text) for all expressions of a node that name the parameter, without those of the nodes below it."""
    if isinstance(value, dict):
        for name, item in value.items():
            if name not in _NO_EXPRESSIONS:
                yield from _texts(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item, key)
    elif isinstance(value, str) and _PARAMETER.search(_masked(value)):
        yield key, value


def plan_sources(plan: dict) -> set[tuple[tuple[str, str], str]]:
    """((schema, table), expression) for all that a plan compares with $1. Empty when it may use $1 in another way."""
    nodes = list(_nodes(plan))
    tables = {node["Alias"]: (node["Schema"], node["Relation Name"]) for node, _ in nodes if "Relation Name" in node}
    if any(node["Node Type"] in _HIDING for node, _ in nodes):
        return set()
    found = set()
    for node, renamed in nodes:
        for key, text in _texts(node):
            shown = _masked(text)
            if _operand(shown, *_PARAMETER.search(shown).span()) == (0, len(shown)):      # nothing but the parameter
                if key in _KEYS or key == "Output" and not renamed:
                    continue
                return set()
            expressions = compared(text)
            sources = [_over_one_table(expression, tables) for expression in expressions or []]
            if expressions is None or None in sources:
                return set()
            found.update(sources)
    return found


# ---- PostgreSQL ---------------------------------------------------------------------------------------------------
def sources_of(conn, statement: str) -> list[Source]:
    """What a statement with one parameter compares it with; empty when that is not known. Needs a transaction."""
    conn.run("SET LOCAL plan_cache_mode = force_generic_plan")               # so that the plan shows $1 and no value
    conn.run("SET LOCAL enable_partition_pruning = off")
    name, _, _ = conn.prepare_statement(statement, ())
    try:
        plan = conn.run("EXPLAIN (VERBOSE, COSTS OFF, FORMAT JSON) "
                        f"EXECUTE {name.rstrip(bytes(1)).decode('ascii')} (NULL)")[0][0]
    finally:
        conn.close_prepared_statement(name)
    plan = json.loads(plan) if isinstance(plan, str) else plan
    found = plan_sources(plan[0]["Plan"])
    names = sorted({table for table, _ in found})
    tables = conn.run(_TABLES, schemas=array_literal([schema for schema, _ in names]),
                      names=array_literal([table for _, table in names]))
    if any(row_security for *_, row_security in tables):
        return []
    whole = {(schema, table): name for schema, table, name, _ in tables}
    sources = sorted({Source(whole[table], expression) for table, expression in found})
    return sources if len(sources) <= MAX_SOURCES else []


def choose(conn, cfg, statement: str, parameter: str, member: str, given: list) -> Values:
    """given: the values that the model has for the member of the parameter."""
    known = sorted({as_text(value) for value in given if value is not None})
    values = Values(parameter, member, sample(known, cfg.max_cases), len(known), member if None in given else "")
    try:
        with db.read_only(conn, cfg.statement_timeout_ms):
            sources = sources_of(conn, statement)
            found = [[value for value, in conn.run(
                _OTHERS.format(table=source.table, expression=source.expression, limit=int(cfg.max_rows)),
                known=array_literal(known))] for source in sources]
    except expected_errors():
        return values
    times = Counter(value for others in found for value in others if value is not None)
    # First those that all sources have: a join of two tables gives rows for no others.
    common = sample([value for value, count in times.items() if count == len(sources)], cfg.max_cases)
    values.missing = common + sample([value for value, count in times.items() if count < len(sources)], cfg.max_cases - len(common))
    values.sources, values.lost = sources, len(times)
    values.more = any(len(others) >= cfg.max_rows for others in found)
    values.null = values.null or places(source for source, others in zip(sources, found) if None in others)
    return values
