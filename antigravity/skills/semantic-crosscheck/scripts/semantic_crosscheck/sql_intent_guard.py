"""Offline pre-execution SQL structural, temporal and 3VL soundness audit (v0.69.0).

Implements two pure-stdlib offline SQL screening mechanisms wired into ``sql-structure``
and ``check-model`` without adding runtime dependencies or executing queries:

1. IntentGuard structural & temporal pre-execution screening (Huang et al.,
   arXiv:2612.38209 / NextRxiv NR-2026.2733, CC0-1.0): bottom-up superkey and
   multiplicity propagation across non-recursive CTEs, subqueries and outer joins,
   plus precision-aware temporal boundary checks (date vs timestamp/timestamptz).
2. SQL 3VL / NULL rewrite soundness gate (inspired by the Lean-4-formalized rules of
   sql-rewrite-scorecard, Apache-2.0): flags nullable NOT IN, COUNT(nullable),
   outer-join nullable flips, <> dropping NULL, ROLLUP/CUBE HAVING NULL traps,
   AVG(nullable) exclusion, and nullable equi-join keys.

Also emits deterministic, leak-free SARIF 2.1.0 documents (relative labels, line
numbers, closed rule IDs and counts only; never row values or raw SQL literals).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Sequence

from .result import (
    EXIT_CONFIG,
    StageError,
    _fsync_dir,
    _is_darwin_system_root_alias,
    _is_reparse_or_symlink,
)
from .sql_anti_cheat import AntiCheatError, _consume_block_comment

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
MAX_SQL_BYTES = 256 * 1024
MAX_FINDINGS = 200

TEMPORAL_DATE_TYPES = frozenset({"date"})
TEMPORAL_TS_TYPES = frozenset({
    "timestamp", "timestamp without time zone",
    "timestamptz", "timestamp with time zone",
})
TEMPORAL_TZ_TYPES = frozenset({"timestamptz", "timestamp with time zone"})

RULE_CATALOG: dict[str, dict[str, str]] = {
    "intent_join_fanout": {
        "category": "intent_guard",
        "severity": "error",
        "short": "Aggregation over a non-unique join can multiply rows (join fan-out).",
    },
    "intent_outer_join_collapse": {
        "category": "intent_guard",
        "severity": "error",
        "short": "WHERE predicate on the nullable side of an outer join collapses it to an inner join.",
    },
    "temporal_between_timestamp": {
        "category": "intent_guard",
        "severity": "warning",
        "short": "BETWEEN with date-only bounds on a timestamp column omits non-midnight rows on the last day.",
    },
    "temporal_tz_trunc_drift": {
        "category": "intent_guard",
        "severity": "warning",
        "short": "Temporal truncation or date cast on timestamptz without AT TIME ZONE depends on session TimeZone.",
    },
    "temporal_mixed_precision": {
        "category": "intent_guard",
        "severity": "warning",
        "short": "Inclusive <= comparison between a timestamp column and a date literal drops sub-day tail values.",
    },
    "rule01_not_in_nullable": {
        "category": "rewrite_3vl",
        "severity": "error",
        "short": "NOT IN over a nullable or unguarded subquery can return zero rows under SQL three-valued logic.",
    },
    "rule02_count_nullable": {
        "category": "rewrite_3vl",
        "severity": "warning",
        "short": "COUNT(col) on a nullable column differs from COUNT(*) whenever NULL values appear.",
    },
    "rule03_outer_join_nullable_flip": {
        "category": "rewrite_3vl",
        "severity": "warning",
        "short": "A NOT NULL column on the nullable side of an outer join becomes nullable after the join.",
    },
    "rule04_neq_drops_null": {
        "category": "rewrite_3vl",
        "severity": "warning",
        "short": "<> / != on a nullable column silently drops NULL rows; use IS DISTINCT FROM when NULLs belong.",
    },
    "rule05_rollup_having_null": {
        "category": "rewrite_3vl",
        "severity": "error",
        "short": "ROLLUP/CUBE/GROUPING SETS with HAVING or IS NULL without GROUPING() conflates subtotals with NULL keys.",
    },
    "rule06_avg_nullable_semantics": {
        "category": "rewrite_3vl",
        "severity": "note",
        "short": "AVG(col) excludes NULL rows from its denominator instead of counting them as zero.",
    },
    "rule07_nullable_join_key": {
        "category": "rewrite_3vl",
        "severity": "warning",
        "short": "Equi-join on a nullable column drops rows where both sides are NULL.",
    },
}

_TOKEN_RE = re.compile(
    r"""(?P<line>--[^\n]*)|(?P<block>/\*)|(?P<quote>(?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*')"""
    r"""|(?P<dquote>"(?:[^"]|"")*")|(?P<dollar>(?<![\w$])\$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$)""",
    re.DOTALL,
)
_IDENT = r'(?:"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
_QUAL = rf"(?:{_IDENT}\s*\.\s*)?{_IDENT}"
_CREATE_TABLE_RE = re.compile(
    rf"\bCREATE\s+(?:UNLOGGED\s+|TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{_QUAL})\s*\(",
    re.IGNORECASE,
)
_ALTER_TABLE_RE = re.compile(
    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?P<name>{_QUAL})\b",
    re.IGNORECASE,
)
_DATE_LIT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SQL_KEYWORDS = frozenset({
    "as", "on", "using", "where", "group", "order", "having", "limit", "offset",
    "join", "inner", "left", "right", "full", "outer", "cross", "natural", "union",
    "intersect", "except", "lateral", "fetch", "for", "window", "qualify", "set",
})


@dataclass(frozen=True)
class ColumnSchema:
    """Offline column metadata for nullability and temporal precision checks."""

    name: str
    sql_type: str = ""
    not_null: bool | None = None


@dataclass
class TableSchema:
    """Offline table or CTE schema carrying columns and known superkeys."""

    name: str
    columns: dict[str, ColumnSchema] = field(default_factory=dict)
    unique_keys: list[frozenset[str]] = field(default_factory=list)
    uninterpreted_alter: bool = False

    def is_nullable(self, column: str) -> bool | None:
        """True if nullable, False if NOT NULL, None if unknown (fail-closed as possibly nullable)."""
        if self.uninterpreted_alter:
            return None
        col = self.columns.get(column.lower())
        if col is None or col.not_null is None:
            return None
        return not col.not_null

    def temporal_kind(self, column: str) -> str:
        """'date', 'timestamptz', 'timestamp', or ''."""
        col = self.columns.get(column.lower())
        if col is None:
            return ""
        kind = _normalize_sql_type(col.sql_type)
        if kind in TEMPORAL_TZ_TYPES:
            return "timestamptz"
        if kind in TEMPORAL_TS_TYPES:
            return "timestamp"
        if kind in TEMPORAL_DATE_TYPES:
            return "date"
        return ""

    def is_superkey(self, cols: set[str]) -> bool:
        if self.uninterpreted_alter:
            return False
        lowered = frozenset(c.lower() for c in cols)
        return any(key and key <= lowered for key in self.unique_keys)


def _unquote(ident: str) -> str:
    text = ident.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1].replace('""', '"').lower()
    return text.lower()


def _base_name(qual: str) -> str:
    parts = [p.strip() for p in qual.split(".") if p.strip()]
    return _unquote(parts[-1]) if parts else ""


def _normalize_sql_type(raw: str) -> str:
    cleaned = re.sub(r"\([^)]*\)", "", raw).strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


_UNTERMINATED_DOLLAR_RE = re.compile(r"(?<![\w$])\$(?:[^\W\d]\w*)?\$")
_DATE_EXPR = r"(?:DATE\s+)?'__SXC_DATE__'(?:\s*::\s*date\b)?"
_MALFORMED_DDL_SENTINEL = "<malformed_ddl>"


def _check_unterminated_gap(gap: str) -> None:
    if "'" in gap or '"' in gap or _UNTERMINATED_DOLLAR_RE.search(gap):
        raise AntiCheatError("unterminated SQL string, identifier, or dollar-quoted literal")


def _strip_comments_keep_lines(sql: str) -> str:
    """Replace comments with spaces preserving newlines; string literals become placeholder tokens."""
    out: list[str] = []
    pos = 0
    while match := _TOKEN_RE.search(sql, pos):
        gap = sql[pos:match.start()]
        _check_unterminated_gap(gap)
        out.append(gap)
        pos = match.end()
        if match["block"]:
            _, pos = _consume_block_comment(sql, match.start())
            raw = sql[match.start():pos]
            out.append("\n" * raw.count("\n") + " ")
        elif match["line"]:
            out.append(" ")
        elif match["quote"]:
            lit = match["quote"]
            inner = lit[lit.find("'") + 1:-1]
            if _DATE_LIT_RE.fullmatch(inner):
                out.append("'__SXC_DATE__'")
            else:
                out.append("\n" * lit.count("\n") + "'__SXC_STR__'")
        elif match["dollar"]:
            raw = match["dollar"]
            out.append("\n" * raw.count("\n") + "'__SXC_STR__'")
        else:
            out.append(match["dquote"])
    tail = sql[pos:]
    _check_unterminated_gap(tail)
    out.append(tail)
    return "".join(out)


def _matching_paren(text: str, open_index: int) -> int:
    depth = 0
    for index in range(open_index, len(text)):
        ch = text[index]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _strip_parenthesized(text: str) -> str:
    """Remove top-level parenthesized subexpressions (e.g. CHECK (...) / DEFAULT (...))."""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for index, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts


def parse_schema_ddl(ddl_text: str) -> tuple[dict[str, TableSchema], list[str]]:
    """Parse PostgreSQL CREATE TABLE definitions into offline TableSchema metadata.

    Any ALTER TABLE statement that cannot be interpreted safely marks its table
    ``uninterpreted_alter = True`` (fail-closed: never assumes stale NOT NULL or keys).
    Malformed DDL returns ``({}, ["<malformed_ddl>"])`` so callers fail closed as undecided.
    """
    try:
        clean = _strip_comments_keep_lines(ddl_text)
    except AntiCheatError:
        return {}, [_MALFORMED_DDL_SENTINEL]
    tables: dict[str, TableSchema] = {}
    for match in _CREATE_TABLE_RE.finditer(clean):
        table_name = _base_name(match.group("name"))
        open_idx = match.end() - 1
        close_idx = _matching_paren(clean, open_idx)
        if not table_name or close_idx < 0:
            return {}, [_MALFORMED_DDL_SENTINEL]
        body = clean[open_idx + 1:close_idx]
        schema = TableSchema(name=table_name)
        for item in _split_top_level(body):
            entry = item.strip()
            if not entry:
                continue
            pk_m = re.match(
                r"(?:CONSTRAINT\s+\S+\s+)?(?:PRIMARY\s+KEY|UNIQUE)\s*\(([^)]+)\)",
                entry,
                re.IGNORECASE,
            )
            if pk_m:
                cols = frozenset(_base_name(c) for c in pk_m.group(1).split(",") if _base_name(c))
                if cols:
                    schema.unique_keys.append(cols)
                    if re.search(r"\bPRIMARY\s+KEY\b", entry, re.IGNORECASE):
                        for col_name in cols:
                            existing = schema.columns.get(col_name)
                            if existing is not None:
                                schema.columns[col_name] = ColumnSchema(col_name, existing.sql_type, True)
                continue
            if re.match(r"(?:CONSTRAINT|FOREIGN\s+KEY|CHECK|EXCLUDE|LIKE)\b", entry, re.IGNORECASE):
                continue
            col_m = re.match(rf"(?P<col>{_IDENT})\s+(?P<rest>.+)", entry, re.DOTALL)
            if not col_m:
                continue
            col_name = _unquote(col_m.group("col"))
            rest = col_m.group("rest")
            type_m = re.match(
                r"(timestamp(?:\s*\([^)]*\))?\s+with(?:out)?\s+time\s+zone"
                r"|time(?:\s*\([^)]*\))?\s+with(?:out)?\s+time\s+zone"
                r"|double\s+precision|character\s+varying|[\w]+(?:\s*\([^)]*\))?)",
                rest.strip(),
                re.IGNORECASE,
            )
            sql_type = type_m.group(1) if type_m else ""
            # Strip parenthesized CHECK (...)/DEFAULT (...) so CHECK (x IS NOT NULL OR ...) does not set NOT NULL.
            constraints_flat = _strip_parenthesized(rest[type_m.end():] if type_m else rest)
            has_pk = bool(re.search(r"\bPRIMARY\s+KEY\b", constraints_flat, re.IGNORECASE))
            has_unique = bool(re.search(r"\bUNIQUE\b", constraints_flat, re.IGNORECASE))
            has_not_null = has_pk or bool(re.search(r"\bNOT\s+NULL\b", constraints_flat, re.IGNORECASE))
            schema.columns[col_name] = ColumnSchema(col_name, sql_type, has_not_null)
            if has_pk or has_unique:
                schema.unique_keys.append(frozenset({col_name}))
        tables[table_name] = schema

    uninterpreted: list[str] = []
    for match in _ALTER_TABLE_RE.finditer(clean):
        tname = _base_name(match.group("name"))
        if not tname:
            continue
        if tname in tables:
            tables[tname].uninterpreted_alter = True
        else:
            tables[tname] = TableSchema(name=tname, uninterpreted_alter=True)
        if tname not in uninterpreted:
            uninterpreted.append(tname)
    return tables, sorted(uninterpreted)


def schema_from_cube_facts(facts: dict) -> dict[str, TableSchema]:
    """Derive offline TableSchema entries (keys and join relations) from compiled Cube facts."""
    tables: dict[str, TableSchema] = {}
    for cube in facts.get("cubes", ()):
        name = str(cube.get("name", "")).lower()
        if not name or cube.get("view"):
            continue
        table_ref = str(cube.get("rows", {}).get("table", "")).strip()
        raw_name = _base_name(table_ref) if table_ref and "(" not in table_ref else name
        schema = TableSchema(name=raw_name)
        key_names = [str(k).split(".")[-1].lower() for k in cube.get("key_names", ()) if k]
        if key_names:
            schema.unique_keys.append(frozenset(key_names))
            for kn in key_names:
                schema.columns[kn] = ColumnSchema(kn, "", True)
        for member in facts.get("members", ()):
            mname = str(member.get("name", ""))
            if not mname.startswith(f"{cube.get('name', '')}."):
                continue
            col = mname.split(".", 1)[1].lower()
            mtype = str(member.get("type", "")).lower()
            sql_t = "timestamptz" if mtype == "time" else mtype
            if col not in schema.columns:
                schema.columns[col] = ColumnSchema(col, sql_t, None)
        tables[raw_name] = schema
        if name != raw_name:
            tables[name] = schema
    return tables


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _has_top_level_union_all(body: str) -> bool:
    depth = 0
    top: list[str] = []
    for ch in body:
        if ch == "(":
            depth += 1
            top.append(" ")
        elif ch == ")" and depth > 0:
            depth -= 1
            top.append(" ")
        elif depth == 0:
            top.append(ch)
        else:
            top.append(" ")
    return bool(re.search(r"\bUNION\s+ALL\b", "".join(top), re.IGNORECASE))


def _extract_ctes(clean: str, base_schemas: dict[str, TableSchema]) -> tuple[
    dict[str, TableSchema], list[tuple[str, str, int]], str, int, bool, bool
]:
    """Extract top-level WITH CTEs: (cte_schemas, cte_bodies, body_sql, body_offset, is_recursive, malformed)."""
    m = re.match(r"\s*WITH\s+(RECURSIVE\s+)?", clean, re.IGNORECASE)
    if not m:
        return {}, [], clean, 0, False, False
    is_recursive = bool(m.group(1))
    pos = m.end()
    ctes: dict[str, TableSchema] = {}
    cte_bodies: list[tuple[str, str, int]] = []
    while pos < len(clean):
        name_m = re.match(rf"\s*(?P<name>{_IDENT})\s*(?:\([^)]*\)\s*)?AS\s*(?:(?:NOT\s+)?MATERIALIZED\s*)?\(",
                          clean[pos:], re.IGNORECASE)
        if not name_m:
            return ctes, cte_bodies, clean[pos:], pos, is_recursive, True
        cte_name = _unquote(name_m.group("name"))
        open_idx = pos + name_m.end() - 1
        close_idx = _matching_paren(clean, open_idx)
        if close_idx < 0:
            return ctes, cte_bodies, clean[pos:], pos, is_recursive, True
        cte_body = clean[open_idx + 1:close_idx]
        cte_bodies.append((cte_name, cte_body, open_idx + 1))
        ctes[cte_name] = _infer_cte_schema(cte_name, cte_body, {**base_schemas, **ctes})
        pos = close_idx + 1
        comma_m = re.match(r"\s*,", clean[pos:])
        if comma_m:
            pos += comma_m.end()
        else:
            break
    return ctes, cte_bodies, clean[pos:], pos, is_recursive, False


def _infer_cte_schema(name: str, body: str, known_schemas: dict[str, TableSchema]) -> TableSchema:
    """Bottom-up superkey and column propagation for a CTE (never assumes uniqueness across UNION ALL)."""
    schema = TableSchema(name=name)
    union_all = _has_top_level_union_all(body)
    if not union_all:
        group_m = re.search(r"\bGROUP\s+BY\s+(.+?)(?:\bHAVING\b|\bORDER\b|\bLIMIT\b|\bWINDOW\b|$)",
                            body, re.IGNORECASE | re.DOTALL)
        if group_m:
            cols: set[str] = set()
            for piece in _split_top_level(group_m.group(1)):
                col_m = re.search(rf"(?:{_IDENT}\s*\.\s*)?(?P<col>{_IDENT})\s*$", piece.strip())
                if col_m:
                    cols.add(_unquote(col_m.group("col")))
            if cols:
                schema.unique_keys.append(frozenset(cols))
        elif re.search(r"\bSELECT\s+DISTINCT\b", body, re.IGNORECASE):
            sel_m = re.search(r"\bSELECT\s+DISTINCT\s+(.+?)\bFROM\b", body, re.IGNORECASE | re.DOTALL)
            if sel_m:
                cols = set()
                for piece in _split_top_level(sel_m.group(1)):
                    as_m = re.search(rf"\bAS\s+(?P<col>{_IDENT})\s*$", piece.strip(), re.IGNORECASE)
                    col_m = as_m or re.search(rf"(?:{_IDENT}\s*\.\s*)?(?P<col>{_IDENT})\s*$", piece.strip())
                    if col_m:
                        cols.add(_unquote(col_m.group("col")))
                if cols:
                    schema.unique_keys.append(frozenset(cols))
        # Propagate column metadata and base unique keys from a plain single-table SELECT CTE.
        cte_aliases, cte_joins = _find_relations_and_joins(body)
        if len(cte_aliases) == 1 and not cte_joins:
            base_tname = next(iter(cte_aliases.values()))
            base_sch = known_schemas.get(base_tname)
            if base_sch is not None and not base_sch.uninterpreted_alter:
                sel_m = re.search(r"\bSELECT\s+(?:DISTINCT\s+)?(.+?)\bFROM\b", body, re.IGNORECASE | re.DOTALL)
                if sel_m:
                    projected: set[str] = set()
                    for piece in _split_top_level(sel_m.group(1)):
                        item = piece.strip()
                        if item == "*" or item.endswith(".*"):
                            for cname, cinfo in base_sch.columns.items():
                                schema.columns.setdefault(cname, cinfo)
                                projected.add(cname)
                            continue
                        as_m = re.search(rf"\bAS\s+(?P<out>{_IDENT})\s*$", item, re.IGNORECASE)
                        src_part = item[:as_m.start()].strip() if as_m else item
                        src_m = re.fullmatch(rf"(?:{_IDENT}\s*\.\s*)?(?P<col>{_IDENT})", src_part)
                        if src_m:
                            src_col = _unquote(src_m.group("col"))
                            out_col = _unquote(as_m.group("out")) if as_m else src_col
                            if src_col in base_sch.columns:
                                base_c = base_sch.columns[src_col]
                                schema.columns.setdefault(out_col, ColumnSchema(out_col, base_c.sql_type, base_c.not_null))
                            projected.add(out_col)
                    if not schema.unique_keys:
                        for uk in base_sch.unique_keys:
                            if uk <= projected:
                                schema.unique_keys.append(uk)
    return schema


def _find_relations_and_joins(body: str) -> tuple[dict[str, str], list[dict]]:
    """Extract alias -> table_name map and ordered join descriptors from a SELECT block."""
    aliases: dict[str, str] = {}
    joins: list[dict] = []
    from_re = re.compile(
        rf"\b(?P<kw>FROM|(?:LEFT|RIGHT|FULL)(?:\s+OUTER)?\s+JOIN|INNER\s+JOIN|CROSS\s+JOIN|JOIN)\s+"
        rf"(?P<table>{_QUAL})(?:\s+(?:AS\s+)?(?P<alias>{_IDENT}))?",
        re.IGNORECASE,
    )
    matches = list(from_re.finditer(body))
    for idx, match in enumerate(matches):
        kw = re.sub(r"\s+", " ", match.group("kw").upper())
        tname = _base_name(match.group("table"))
        raw_alias = match.group("alias")
        alias = _unquote(raw_alias) if raw_alias and _unquote(raw_alias) not in _SQL_KEYWORDS else tname
        aliases[alias] = tname
        if "JOIN" not in kw:
            continue
        next_start = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        tail = body[match.end():next_start]
        cond_m = re.search(
            r"\bON\s+(.+?)(?:\bWHERE\b|\bGROUP\b|\bHAVING\b|\bORDER\b|\bLIMIT\b|\bUNION\b|\bEXCEPT\b|\bINTERSECT\b|$)",
            tail,
            re.IGNORECASE | re.DOTALL,
        )
        using_m = re.search(r"\bUSING\s*\(([^)]+)\)", tail, re.IGNORECASE)
        using_cols = [_unquote(c) for c in using_m.group(1).split(",") if c.strip()] if using_m else []
        kind = "inner"
        if kw.startswith("LEFT"):
            kind = "left"
        elif kw.startswith("RIGHT"):
            kind = "right"
        elif kw.startswith("FULL"):
            kind = "full"
        elif kw.startswith("CROSS"):
            kind = "cross"
        joins.append({
            "kind": kind,
            "table": tname,
            "alias": alias,
            "offset": match.start(),
            "on": cond_m.group(1) if cond_m else "",
            "on_offset": match.end() + cond_m.start(1) if cond_m else match.start(),
            "using": using_cols,
            "using_offset": match.end() + using_m.start(1) if using_m else match.start(),
        })
    return aliases, joins


def _resolve_col(ref: str, aliases: dict[str, str], schemas: dict[str, TableSchema]) -> tuple[str, str, TableSchema | None]:
    parts = [p.strip() for p in ref.split(".") if p.strip()]
    if len(parts) == 2:
        al = _unquote(parts[0])
        col = _unquote(parts[1])
        tname = aliases.get(al, al)
        return al, col, schemas.get(tname)
    col = _unquote(parts[0]) if parts else ""
    matches = [(al, schemas[tname]) for al, tname in aliases.items() if tname in schemas and col in schemas[tname].columns]
    if len(matches) == 1:
        return matches[0][0], col, matches[0][1]
    return "", col, None


def _add_finding(findings: list[dict], seen: set[tuple[str, int, str]], rule_id: str, line: int,
                 detail: str, subject: str = "", *, redact_names: bool = False) -> None:
    if len(findings) >= MAX_FINDINGS:
        return
    meta = RULE_CATALOG[rule_id]
    safe_subject = rule_id if redact_names else subject
    safe_msg = meta["short"] if redact_names else (detail or meta["short"])
    key = (rule_id, line, safe_subject)
    if key in seen:
        return
    seen.add(key)
    entry: dict = {
        "rule_id": rule_id,
        "category": meta["category"],
        "severity": meta["severity"],
        "line": line,
        "message": safe_msg,
    }
    if safe_subject:
        entry["subject"] = safe_subject
    findings.append(entry)


def _check_joins_and_outer(clean: str, body: str, base_offset: int, aliases: dict[str, str], joins: list[dict],
                           schemas: dict[str, TableSchema], findings: list[dict], seen: set,
                           *, redact_names: bool = False) -> set[str]:
    """Propagate superkeys across joins, detect fan-out and outer-join collapse, return nullable aliases."""
    has_agg = bool(re.search(r"\b(?:SUM|AVG|COUNT)\s*\(", body, re.IGNORECASE))
    nullable_aliases: set[str] = set()
    ordered_aliases = list(aliases.keys())
    preceding_aliases: list[str] = ordered_aliases[:1]
    non_unique_joins = 0

    for join in joins:
        kind, alias, tname = join["kind"], join["alias"], join["table"]
        if kind == "left":
            nullable_aliases.add(alias)
        elif kind == "right":
            nullable_aliases.update(preceding_aliases)
        elif kind == "full":
            nullable_aliases.add(alias)
            nullable_aliases.update(preceding_aliases)
        if alias not in preceding_aliases:
            preceding_aliases.append(alias)
        if kind == "cross":
            non_unique_joins += 1
            if has_agg:
                _add_finding(findings, seen, "intent_join_fanout", _line_of(clean, base_offset + join["offset"]),
                             f"CROSS JOIN on {tname} feeds an aggregation and can multiply rows", f"join:{alias}",
                             redact_names=redact_names)
            continue
        on_clause = join["on"]
        has_or = bool(re.search(r"\bOR\b", on_clause, re.IGNORECASE))
        eq_pairs = re.findall(rf"({_QUAL})\s*=\s*({_QUAL})", on_clause)
        right_cols: set[str] = set()
        for left_ref, right_ref in eq_pairs:
            l_al, l_col, l_sch = _resolve_col(left_ref, aliases, schemas)
            r_al, r_col, r_sch = _resolve_col(right_ref, aliases, schemas)
            if not has_or and l_al != r_al:
                if r_al == alias:
                    right_cols.add(r_col)
                elif l_al == alias:
                    right_cols.add(l_col)
            # Rule 07: nullable equi-join key
            for ref_al, ref_col, ref_sch in ((l_al, l_col, l_sch), (r_al, r_col, r_sch)):
                if ref_sch is not None and ref_sch.is_nullable(ref_col) is True:
                    _add_finding(findings, seen, "rule07_nullable_join_key",
                                 _line_of(clean, base_offset + join["on_offset"]),
                                 f"Equi-join key {ref_al or ref_sch.name}.{ref_col} is nullable and drops NULL=NULL pairs",
                                 f"join_key:{ref_al or ref_sch.name}.{ref_col}",
                                 redact_names=redact_names)
        for ucol in join.get("using", ()):
            right_cols.add(ucol)
            for ref_al in preceding_aliases:
                ref_sch = schemas.get(aliases.get(ref_al, ""))
                if ref_sch is not None and ref_sch.is_nullable(ucol) is True:
                    _add_finding(findings, seen, "rule07_nullable_join_key",
                                 _line_of(clean, base_offset + join["using_offset"]),
                                 f"USING join key {ref_al}.{ucol} is nullable and drops NULL=NULL pairs",
                                 f"join_key:{ref_al}.{ucol}",
                                 redact_names=redact_names)
        right_schema = schemas.get(tname)
        if right_schema is not None:
            if not right_schema.is_superkey(right_cols):
                non_unique_joins += 1
                if has_agg:
                    _add_finding(findings, seen, "intent_join_fanout", _line_of(clean, base_offset + join["offset"]),
                                 f"Join to {tname} is not keyed by a declared unique key while aggregating",
                                 f"fanout:{alias}",
                                 redact_names=redact_names)
        elif has_agg and len(joins) >= 2 and not re.search(r"\bCOUNT\s*\(\s*DISTINCT\b", body, re.IGNORECASE):
            non_unique_joins += 1

    if has_agg and non_unique_joins >= 2 and not any(f["rule_id"] == "intent_join_fanout" for f in findings):
        _add_finding(findings, seen, "intent_join_fanout", _line_of(clean, base_offset + joins[0]["offset"]),
                     "Multiple joins without verified superkeys feed an aggregation (chasm/fan-out risk)",
                     "fanout:multi_join",
                     redact_names=redact_names)

    if nullable_aliases:
        pred_re = re.compile(
            rf"(?:(?P<al>{_IDENT})\s*\.\s*)?(?P<col>{_IDENT})\s*"
            r"(?P<op>=|<>|!=|>=|<=|>|<|\bIN\b|\bLIKE\b|\bBETWEEN\b|\bIS\s+NOT\s+NULL\b)",
            re.IGNORECASE,
        )
        for w_start, where_txt in _extract_where_clauses(body):
            w_off = base_offset + w_start
            for pm in pred_re.finditer(where_txt):
                raw_al = pm.group("al")
                raw_col = pm.group("col")
                col_unq = _unquote(raw_col)
                if col_unq in _SQL_KEYWORDS:
                    continue
                if raw_al is not None:
                    al_unq = _unquote(raw_al)
                    if al_unq not in nullable_aliases:
                        continue
                    alias = al_unq
                else:
                    res_al, _, _ = _resolve_col(raw_col, aliases, schemas)
                    if res_al not in nullable_aliases:
                        continue
                    alias = res_al
                # Preserving NULL rows with OR <alias>.<col> IS NULL does not collapse the outer join.
                ref_pat = _col_ref_pattern(alias, col_unq)
                null_guard_pat = (
                    rf"(?:\bOR\b[^;]*?{ref_pat}\s+IS\s+NULL\b"
                    rf"|{ref_pat}\s+IS\s+NULL\s+OR\b)"
                )
                if re.search(null_guard_pat, where_txt, re.IGNORECASE):
                    continue
                line = _line_of(clean, w_off + pm.start())
                _add_finding(findings, seen, "intent_outer_join_collapse", line,
                             f"WHERE filters nullable outer-join alias {alias}.{col_unq} with a null-rejecting operator",
                             f"outer_collapse:{alias}.{col_unq}",
                             redact_names=redact_names)
                tname = aliases.get(alias, alias)
                tsch = schemas.get(tname)
                if tsch is not None and tsch.is_nullable(col_unq) is False:
                    _add_finding(findings, seen, "rule03_outer_join_nullable_flip", line,
                                 f"{tname}.{col_unq} is NOT NULL in base DDL but nullable after outer join as {alias}.{col_unq}",
                                 f"outer_flip:{alias}.{col_unq}",
                                 redact_names=redact_names)
    return nullable_aliases


_WHERE_END_RE = re.compile(
    r"\b(?:GROUP|HAVING|ORDER|LIMIT|WINDOW|UNION|EXCEPT|INTERSECT)\b",
    re.IGNORECASE,
)


def _col_ref_pattern(alias: str, col: str) -> str:
    """Regex matching an exact column reference (with optional matching alias), never a suffix of another name."""
    col_pat = rf'(?:(?<![A-Za-z0-9_$]){re.escape(col)}(?![A-Za-z0-9_$])|"{re.escape(col)}")'
    if not alias:
        return rf"(?<!\.){col_pat}"
    al_pat = rf'(?:(?<![A-Za-z0-9_$]){re.escape(alias)}(?![A-Za-z0-9_$])|"{re.escape(alias)}")'
    return rf"(?:{al_pat}\s*\.\s*{col_pat}|(?<!\.){col_pat})"


def _extract_where_clauses(body: str) -> list[tuple[int, str]]:
    """Extract (start_offset, clause_text) for every WHERE clause respecting balanced parentheses."""
    clauses: list[tuple[int, str]] = []
    for wm in re.finditer(r"\bWHERE\b", body, re.IGNORECASE):
        start = wm.end()
        depth = 0
        end = len(body)
        idx = start
        while idx < len(body):
            ch = body[idx]
            if ch == "(":
                depth += 1
                idx += 1
                continue
            if ch == ")":
                if depth == 0:
                    end = idx
                    break
                depth -= 1
                idx += 1
                continue
            if depth == 0 and ch.isalpha() and (idx == start or not (body[idx - 1].isalnum() or body[idx - 1] in "_$")):
                if _WHERE_END_RE.match(body, idx) is not None:
                    end = idx
                    break
            idx += 1
        clauses.append((start, body[start:end]))
    return clauses


def _check_temporal_and_3vl(clean: str, body: str, base_offset: int, aliases: dict[str, str],
                            nullable_aliases: set[str], schemas: dict[str, TableSchema],
                            findings: list[dict], seen: set, *, redact_names: bool = False) -> None:
    """Run IntentGuard temporal precision checks and SQL 3VL Rewrite Scorecard checks."""
    # Temporal 1: BETWEEN with date-only literals on timestamp/timestamptz column
    for bm in re.finditer(rf"({_QUAL})\s+BETWEEN\s+{_DATE_EXPR}\s+AND\s+{_DATE_EXPR}", body, re.IGNORECASE):
        al, col, sch = _resolve_col(bm.group(1), aliases, schemas)
        tkind = sch.temporal_kind(col) if sch else ""
        if tkind in ("timestamp", "timestamptz") or (not tkind and re.search(r"(?:_at|_ts|timestamp)$", col)):
            _add_finding(findings, seen, "temporal_between_timestamp", _line_of(clean, base_offset + bm.start()),
                         f"BETWEEN date literals on timestamp column {al or ''}{'.' if al else ''}{col} omits final-day sub-day rows",
                         f"temporal_between:{col}",
                         redact_names=redact_names)

    # Temporal 2: date_trunc / ::date on timestamptz without AT TIME ZONE
    for tm in re.finditer(rf"\bdate_trunc\s*\(\s*'__SXC_STR__'\s*,\s*({_QUAL})\s*\)|({_QUAL})\s*::\s*date\b",
                          body, re.IGNORECASE):
        ref = tm.group(1) or tm.group(2)
        al, col, sch = _resolve_col(ref, aliases, schemas)
        window = body[max(0, tm.start() - 20):min(len(body), tm.end() + 25)]
        if re.search(r"\bAT\s+TIME\s+ZONE\b", window, re.IGNORECASE):
            continue
        tkind = sch.temporal_kind(col) if sch else ""
        if tkind == "timestamptz" or (not tkind and re.search(r"(?:_at|_ts|timestamptz)$", col)):
            _add_finding(findings, seen, "temporal_tz_trunc_drift", _line_of(clean, base_offset + tm.start()),
                         f"Temporal truncation/cast on {al or ''}{'.' if al else ''}{col} lacks AT TIME ZONE",
                         f"temporal_tz:{col}",
                         redact_names=redact_names)

    # Temporal 3: inclusive <= against date literal on timestamp column
    for lm in re.finditer(rf"({_QUAL})\s*<=\s*{_DATE_EXPR}", body, re.IGNORECASE):
        al, col, sch = _resolve_col(lm.group(1), aliases, schemas)
        tkind = sch.temporal_kind(col) if sch else ""
        if tkind in ("timestamp", "timestamptz"):
            _add_finding(findings, seen, "temporal_mixed_precision", _line_of(clean, base_offset + lm.start()),
                         f"Inclusive <= date literal against {tkind} column {al or ''}{'.' if al else ''}{col}",
                         f"temporal_le:{col}",
                         redact_names=redact_names)

    # Rule 01: NOT IN (SELECT ...) without IS NOT NULL guard on nullable/unknown projected column
    for nm in re.finditer(r"\bNOT\s+IN\s*\(\s*SELECT\b", body, re.IGNORECASE):
        open_idx = body.find("(", nm.start())
        close_idx = _matching_paren(body, open_idx)
        sub = body[open_idx + 1:close_idx] if close_idx > open_idx else body[nm.start():nm.start() + 200]
        # Require a bare projected column before FROM so expressions like (col + nullable) never skip Rule 01.
        sel_m = re.match(r"\s*SELECT\s+(?:DISTINCT\s+)?(?P<col>" + _QUAL + r")\s+FROM\b", sub, re.IGNORECASE)
        sub_aliases, sub_joins = _find_relations_and_joins(sub)
        guaranteed_not_null = False
        if sel_m:
            raw_proj = sel_m.group("col")
            sal, scol, ssch = _resolve_col(raw_proj, {**aliases, **sub_aliases}, schemas)
            # Track outer-join nullable aliases inside the subquery itself.
            sub_nullable: set[str] = set()
            sub_prev: list[str] = list(sub_aliases.keys())[:1]
            for sj in sub_joins:
                if sj["kind"] == "left":
                    sub_nullable.add(sj["alias"])
                elif sj["kind"] == "right":
                    sub_nullable.update(sub_prev)
                elif sj["kind"] == "full":
                    sub_nullable.add(sj["alias"])
                    sub_nullable.update(sub_prev)
                if sj["alias"] not in sub_prev:
                    sub_prev.append(sj["alias"])
            # Explicit IS NOT NULL guard must reference the exact projected column (never suffix-matching another column).
            col_guard = rf"{_col_ref_pattern(sal, scol)}\s+IS\s+NOT\s+NULL\b"
            if scol and re.search(col_guard, sub[sel_m.end():], re.IGNORECASE):
                guaranteed_not_null = True
            elif sal not in sub_nullable and ssch is not None and ssch.is_nullable(scol) is False:
                guaranteed_not_null = True
        if not guaranteed_not_null:
            _add_finding(findings, seen, "rule01_not_in_nullable", _line_of(clean, base_offset + nm.start()),
                         "NOT IN (SELECT ...) over nullable/unknown column without IS NOT NULL guard",
                         "rule01:not_in",
                         redact_names=redact_names)

    # Rule 02 & Rule 06: COUNT(col) and AVG(col) on nullable/unknown column
    for am in re.finditer(rf"\b(?P<fn>COUNT|AVG)\s*\(\s*(?:DISTINCT\s+)?(?P<ref>{_QUAL})\s*\)", body, re.IGNORECASE):
        fn = am.group("fn").upper()
        ref = am.group("ref")
        if ref == "*":
            continue
        al, col, sch = _resolve_col(ref, aliases, schemas)
        is_null = True if al in nullable_aliases else (sch.is_nullable(col) if sch is not None else None)
        if is_null is False:
            continue
        rule_id = "rule02_count_nullable" if fn == "COUNT" else "rule06_avg_nullable_semantics"
        _add_finding(findings, seen, rule_id, _line_of(clean, base_offset + am.start()),
                     f"{fn}({ref}) operates on a {'nullable' if is_null is True else 'possibly nullable'} column",
                     f"{fn.lower()}:{col}",
                     redact_names=redact_names)

    # Rule 04: <> / != dropping NULL rows on nullable column
    for neqm in re.finditer(rf"({_QUAL})\s*(?:<>|!=)\s*(?:'__SXC_(?:STR|DATE)__'|\d+|:[A-Za-z_]\w*|\$\d+)",
                            body, re.IGNORECASE):
        al, col, sch = _resolve_col(neqm.group(1), aliases, schemas)
        is_null = True if al in nullable_aliases else (sch.is_nullable(col) if sch is not None else None)
        if is_null is False:
            continue
        window = body[max(0, neqm.start() - 40):min(len(body), neqm.end() + 60)]
        if re.search(rf"\b{re.escape(col)}\s+IS\s+(?:NOT\s+)?NULL\b", window, re.IGNORECASE):
            continue
        _add_finding(findings, seen, "rule04_neq_drops_null", _line_of(clean, base_offset + neqm.start()),
                     f"Inequality on {'nullable' if is_null is True else 'possibly nullable'} column {neqm.group(1)} drops NULL rows",
                     f"neq:{col}",
                     redact_names=redact_names)

    # Rule 05: GROUP BY ROLLUP / CUBE / GROUPING SETS with HAVING or IS NULL without GROUPING()
    rm = re.search(r"\bGROUP\s+BY\b[^;]*\b(?:ROLLUP|CUBE|GROUPING\s+SETS)\s*\(", body, re.IGNORECASE)
    if rm and not re.search(r"\bGROUPING\s*\(", body, re.IGNORECASE):
        if re.search(r"\bHAVING\b|\bIS\s+(?:NOT\s+)?NULL\b", body[rm.start():], re.IGNORECASE):
            _add_finding(findings, seen, "rule05_rollup_having_null", _line_of(clean, base_offset + rm.start()),
                         "ROLLUP/CUBE/GROUPING SETS paired with HAVING or IS NULL without GROUPING() guard",
                         "rollup:having_null",
                         redact_names=redact_names)


def _undecided_result(label: str, fragment_status: str, note: str) -> dict:
    return {
        "label": label,
        "fragment_status": fragment_status,
        "undecided": True,
        "findings": [],
        "counts": {"total": 0, "error": 0, "warning": 0, "note": 0, "intent_guard": 0, "rewrite_3vl": 0},
        "not_proven": [note],
    }


def audit_sql(sql_text: str, schema: dict[str, TableSchema] | None = None, *,
              label: str = "query.sql", uninterpreted_tables: Sequence[str] = (),
              redact_names: bool = False) -> dict:
    """Audit one SQL statement offline for IntentGuard structural/temporal and 3VL hazards.

    Returns counts, closed rule IDs, line numbers and not_proven notes; never row values.
    """
    note_label = "sql" if redact_names else label
    if _MALFORMED_DDL_SENTINEL in uninterpreted_tables or "<unterminated_comment>" in uninterpreted_tables:
        return _undecided_result(
            label,
            "unparseable_schema",
            f"{note_label}: schema DDL could not be parsed cleanly and was not audited (undecided)",
        )
    if len(sql_text.encode("utf-8")) > MAX_SQL_BYTES:
        return _undecided_result(
            label,
            "too_large",
            f"{note_label}: SQL exceeds {MAX_SQL_BYTES} bytes and was not audited (undecided)",
        )
    try:
        clean = _strip_comments_keep_lines(sql_text)
    except AntiCheatError:
        return _undecided_result(
            label,
            "unparseable_sql",
            f"{note_label}: unterminated comment or literal kept SQL from being audited (undecided)",
        )

    stripped_semi = clean.rstrip()
    if stripped_semi.endswith(";"):
        stripped_semi = stripped_semi[:-1]
    if ";" in stripped_semi:
        return _undecided_result(
            label,
            "multi_statement",
            f"{note_label}: multi-statement SQL is outside the single-SELECT static fragment (undecided)",
        )

    base_schemas = dict(schema or {})
    ctes, cte_bodies, body, base_offset, is_recursive, malformed_cte = _extract_ctes(clean, base_schemas)
    if malformed_cte:
        return _undecided_result(
            label,
            "unparseable_cte",
            f"{note_label}: malformed WITH/CTE syntax kept SQL from being audited (undecided)",
        )
    if not re.match(r"^\s*\(*\s*SELECT\b", body, re.IGNORECASE):
        return _undecided_result(
            label,
            "non_select_or_empty",
            f"{note_label}: SQL is empty or not a SELECT query and was not audited (undecided)",
        )
    for _cte_name, cte_body, _cte_off in cte_bodies:
        if not re.match(r"^\s*\(*\s*SELECT\b", cte_body, re.IGNORECASE):
            return _undecided_result(
                label,
                "non_select_or_empty",
                f"{note_label}: data-modifying or non-SELECT CTE is outside the checked fragment (undecided)",
            )

    findings: list[dict] = []
    seen: set[tuple[str, int, str]] = set()
    # Audit each CTE body in topological order before auditing the main SELECT body.
    seen_ctes: dict[str, TableSchema] = {}
    for cte_name, cte_body, cte_off in cte_bodies:
        cte_schemas = {**base_schemas, **seen_ctes}
        cte_aliases, cte_joins = _find_relations_and_joins(cte_body)
        cte_nullable = _check_joins_and_outer(
            clean, cte_body, cte_off, cte_aliases, cte_joins, cte_schemas, findings, seen,
            redact_names=redact_names,
        )
        _check_temporal_and_3vl(
            clean, cte_body, cte_off, cte_aliases, cte_nullable, cte_schemas, findings, seen,
            redact_names=redact_names,
        )
        seen_ctes[cte_name] = ctes[cte_name]

    all_schemas = {**base_schemas, **ctes}
    aliases, joins = _find_relations_and_joins(body)
    nullable_aliases = _check_joins_and_outer(
        clean, body, base_offset, aliases, joins, all_schemas, findings, seen,
        redact_names=redact_names,
    )
    _check_temporal_and_3vl(
        clean, body, base_offset, aliases, nullable_aliases, all_schemas, findings, seen,
        redact_names=redact_names,
    )
    findings.sort(key=lambda item: (item["line"], item["rule_id"], item.get("subject", "")))

    counts = {
        "total": len(findings),
        "error": sum(f["severity"] == "error" for f in findings),
        "warning": sum(f["severity"] == "warning" for f in findings),
        "note": sum(f["severity"] == "note" for f in findings),
        "intent_guard": sum(f["category"] == "intent_guard" for f in findings),
        "rewrite_3vl": sum(f["category"] == "rewrite_3vl" for f in findings),
    }
    fragment_status = "partial_recursive_cte" if is_recursive else ("checked_with_schema" if base_schemas else "checked_without_schema")
    not_proven: list[str] = [
        "sql-audit screens a static relational/temporal/3VL fragment offline without running PostgreSQL; "
        "clean output does not establish semantic equivalence or data correctness",
    ]
    if is_recursive:
        not_proven.append(f"{note_label}: WITH RECURSIVE is outside the checked non-recursive CTE fragment")
    if not base_schemas:
        not_proven.append(f"{note_label}: no schema DDL was supplied, so column nullability and unique keys were treated conservatively")
    if uninterpreted_tables:
        if redact_names:
            not_proven.append(f"uninterpreted ALTER TABLE on {len(uninterpreted_tables)} table(s): columns treated as nullable")
        else:
            not_proven.append(f"uninterpreted ALTER TABLE on {', '.join(uninterpreted_tables)}: columns treated as nullable")

    return {
        "label": label,
        "fragment_status": fragment_status,
        "undecided": False,
        "cte_count": len(ctes),
        "join_count": len(joins),
        "findings": findings,
        "counts": counts,
        "not_proven": not_proven,
    }


def to_sarif(findings: list[dict], *, tool_version: str) -> dict:
    """Convert closed-enum audit findings into a deterministic SARIF 2.1.0 document."""
    used_rules = sorted({f["rule_id"] for f in findings if f.get("rule_id") in RULE_CATALOG})
    rules = [
        {
            "id": rid,
            "shortDescription": {"text": RULE_CATALOG[rid]["short"]},
            "defaultConfiguration": {"level": RULE_CATALOG[rid]["severity"]},
            "properties": {"category": RULE_CATALOG[rid]["category"]},
        }
        for rid in used_rules
    ]
    results = [
        {
            "ruleId": f["rule_id"],
            "level": f.get("severity", "warning"),
            "message": {"text": f["message"]},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": str(f.get("label", "query.sql"))},
                    "region": {"startLine": max(1, int(f.get("line", 1)))},
                },
            }],
        }
        for f in findings
    ]
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [{
            "tool": {
                "driver": {
                    "name": "Semantic Checker",
                    "version": tool_version,
                    "rules": rules,
                },
            },
            "results": results,
        }],
    }


def validate_sarif_target(
    target: Path,
    forbidden: Sequence[Path] = (),
    forbidden_dirs: Sequence[Path] = (),
) -> Path:
    """Refuse symlinks, junctions/reparse points, parent links, hard links, folders and protected aliases."""
    if ".." in target.parts:
        raise StageError("--sarif: path must not contain '..' traversal segments", EXIT_CONFIG)
    abs_target = Path(os.path.abspath(os.fspath(target)))
    parent = abs_target.parent
    current = Path(parent.anchor)
    for part in parent.parts[1:]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break
        except OSError as exc:
            raise StageError("--sarif: parent path cannot be inspected safely", EXIT_CONFIG) from exc
        if _is_reparse_or_symlink(st):
            if _is_darwin_system_root_alias(current):
                continue
            raise StageError("--sarif: parent path contains a symlink or reparse point", EXIT_CONFIG)
        if not stat.S_ISDIR(st.st_mode):
            raise StageError("--sarif: parent path is not a directory", EXIT_CONFIG)

    try:
        target_st = os.lstat(abs_target)
    except FileNotFoundError:
        target_st = None
    except OSError as exc:
        raise StageError("--sarif: target path cannot be inspected safely", EXIT_CONFIG) from exc
    if target_st is not None:
        if _is_reparse_or_symlink(target_st) or not stat.S_ISREG(target_st.st_mode) or target_st.st_nlink > 1:
            raise StageError("--sarif: must be a regular non-linked file path, not a symlink, hard link or folder", EXIT_CONFIG)

    resolved = abs_target.resolve()
    for blocked in forbidden:
        try:
            blocked_res = blocked.resolve()
            if resolved == blocked_res or blocked_res in resolved.parents:
                raise StageError("--sarif: cannot overwrite an input or stage output file", EXIT_CONFIG)
            if blocked.exists() and target_st is not None and os.path.samefile(abs_target, blocked):
                raise StageError("--sarif: cannot overwrite an input or stage output file", EXIT_CONFIG)
        except OSError:
            pass
    for blocked_dir in forbidden_dirs:
        try:
            dir_res = blocked_dir.resolve()
            if resolved == dir_res or dir_res in resolved.parents:
                raise StageError("--sarif: cannot write inside a protected input or stage output directory", EXIT_CONFIG)
        except OSError:
            pass
    return abs_target


def write_sarif(
    target: Path,
    findings: list[dict],
    *,
    tool_version: str,
    forbidden: Sequence[Path] = (),
    forbidden_dirs: Sequence[Path] = (),
) -> Path:
    """Atomically write SARIF 2.1.0 JSON via unique mkstemp + fsync + replace; refuses links and aliases."""
    abs_target = validate_sarif_target(target, forbidden=forbidden, forbidden_dirs=forbidden_dirs)
    try:
        abs_target.parent.mkdir(parents=True, exist_ok=True)
        abs_target = validate_sarif_target(abs_target, forbidden=forbidden, forbidden_dirs=forbidden_dirs)
        payload = json.dumps(to_sarif(findings, tool_version=tool_version), indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{abs_target.name}.", suffix=".part", dir=abs_target.parent)
        replaced = False
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, abs_target)
            replaced = True
            _fsync_dir(abs_target.parent)
        finally:
            if not replaced:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    except StageError:
        raise
    except OSError as exc:
        raise StageError("--sarif: could not write SARIF output file", EXIT_CONFIG) from exc
    return abs_target
