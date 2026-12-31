"""V1/V2 strict comparison of one gold-query binding: gold SQL rows against Cube rows (design section 7).

Gold rows come from the gold SQL file (trusted code from the configuration, read as UTF-8 with or without a BOM),
executed as one prepared statement with bound parameters inside db.read_only. The extended protocol accepts a single
statement only, so a gold file cannot end the read-only transaction. Cube rows come from gold.cube_query after every
string equal to ":<param>" (also inside lists and dicts) is replaced by the bound value; gold.map renames them to
gold columns. A 2xx answer must be Cube's load envelope (cube_client.CubeResponseError otherwise) and every row must
hold every mapped member: Cube answers each requested dimension and measure, NULL included, so a row without one
raises MissingMember instead of being read as NULL (or as 0 under zero_if_null).

Rows are matched on the canonical key and a duplicate key on either side fails. Matched rows must be canonically
identical in every mapped column. Canonical forms follow the type of each column's Cube member (gold_kinds of
member_kinds of the model; canon.canon(v, kind)): text is compared exactly, numbers as exact decimals, dates and
timestamps in one UTC form, booleans as booleans. A caller without a model compares untyped (canon.canon(v)). Two
equivalences can be declared: zero_if_null (a Cube NULL counts as 0 in the listed columns, because the gold SQL
coalesces them) and decimals (two numbers of a column that differ by at most half a unit of that decimal are the same,
because the gold SQL rounds them; canon.half_unit). Both sides empty is a pass flagged `empty`.

A column whose member names a granularity, or is the ts of a measure with a timezone, is read as Cube shows it: the
start of the period, or the clock of that zone, whether the gold SQL returns a date, a timestamp or a moment (read_times).

The comparison dict holds counts only. Errors are reported by exception type, SQLSTATE, HTTP status or Cube category
(timeout, row_limit, invalid_response, query_error): database and Cube messages can quote row values, so they are
never kept.
"""

import http.client
import json
import re
from decimal import Decimal

from . import canon, console, db, naming, periods
from .cube_client import CubeError, CubeResponseError

_PLACEHOLDER = re.compile(r"^:([a-z_][a-z0-9_]*)$")
RESERVED_PARAMS = frozenset({"stream", "types"})   # keyword arguments pg8000 uses for other purposes
VALUE_KINDS = ("string", "time", "boolean")        # Cube measure types that are not numbers


class UnboundParameter(ValueError):
    """A ':<name>' of cube_query or of the gold SQL has no value in the binding (configuration error). The name is the
    only argument."""


class _Declared(dict):
    """The binding of a gold query for the driver's own reading of its SQL, which asks for every parameter by name. A text
    behind a colon that is no plain name (`:'x'`) can be a value, so it is left to the general error of the driver. A number
    (`[1:2]`, a slice, which the driver reads as `:2`) is no name that an entry could declare: the server refuses the text."""

    def __missing__(self, name):
        if re.fullmatch(r"[^\W\d]\w*", str(name)):
            raise UnboundParameter(name)
        if re.fullmatch(r"\d\w*", str(name)):
            return None
        raise KeyError(name)


class MissingMember(CubeResponseError):
    """A Cube row lacks a member gold.map names (or is not an object): a malformed answer, never a NULL."""


def subst(obj, params: dict):
    """Replace every string exactly equal to ':<name>' with params[name], recursively in lists and dicts."""
    if isinstance(obj, str):
        m = _PLACEHOLDER.match(obj)
        if not m:
            return obj
        if m.group(1) not in params:
            raise UnboundParameter(m.group(1))
        return params[m.group(1)]
    if isinstance(obj, list):
        return [subst(v, params) for v in obj]
    if isinstance(obj, dict):
        return {k: subst(v, params) for k, v in obj.items()}
    return obj


def _json_value(v):
    """A bound value in a form Cube accepts in JSON: Decimal and dates become their canonical text."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return canon.canon(v)


def cube_query(gold, params: dict) -> dict:
    """gold.cube_query with the binding substituted."""
    return subst(gold.cube_query, {k: _json_value(v) for k, v in params.items()})


def member_kinds(model: dict) -> dict[str, str]:
    """Comparison kind (canon.KINDS) of every member of a generated model: a dimension's own type; for a measure the
    kind cube_gen recorded from its source column (meta.sxc_kind), else 'number' unless its type is string, time or
    boolean. Dimensions of another type (geo) are left out."""
    kinds = {}
    for cube in model.get("cubes", []):
        for d in cube.get("dimensions", []):
            if d.get("type") in canon.KINDS:
                kinds[f"{cube.get('name')}.{d.get('name')}"] = d["type"]
        for m in cube.get("measures", []):
            recorded = (m.get("meta") or {}).get("sxc_kind")
            if recorded in canon.KINDS:
                kinds[f"{cube.get('name')}.{m.get('name')}"] = recorded
            else:
                kinds[f"{cube.get('name')}.{m.get('name')}"] = m["type"] if m.get("type") in VALUE_KINDS else "number"
    return kinds


def gold_kinds(gold, kinds: dict) -> dict[str, str]:
    """Kind of every gold column whose Cube member has one in member_kinds; other columns are compared untyped."""
    return {col: kinds[member] for col, member in periods.members(gold.map).items() if member in kinds}


def _clocks(cfg, gold) -> dict[str, tuple]:
    """Gold column -> (granularity or "", time zone) for every column that Cube answers with a period or with the clock of
    a zone: the timezone of the measure, else that of the query, else UTC."""
    found = {}
    for column, member in gold.map.items():
        base, granularity = periods.split(member)
        cube, _, name = base.partition(".")
        measure = cfg.measures.get(cube[2:]) if name == naming.MEASURE_TS and cube.startswith("m_") else None
        zone = measure.zone if measure else ""
        if zone or granularity:
            found[column] = granularity, periods.zone(zone or gold.cube_query.get("timezone") or "UTC")
    return found


def read_times(cfg, gold, rows: list[dict], conn=None) -> list[dict]:
    """Gold or expected rows whose periods and local times have the form that Cube gives them, so that a date, a timestamp
    and a moment of one period are one key. conn: the connection inside the transaction that read the rows."""
    for column, (granularity, zone) in _clocks(cfg, gold).items():
        values = [row[column] for row in rows if column in row]
        clock = periods.server_clock(conn, [(v, granularity) for v in values], zone) if conn and granularity else {}
        rows = [{**row, column: periods.period_start(row[column], granularity, zone, clock) if granularity
                 else periods.local(row[column], zone)} if column in row else row for row in rows]
    return rows


class GoldMetadataError(ValueError):
    """The SQL result cannot be represented faithfully using the configured mapping. `missing` are the columns of
    gold.map that it lacks."""

    def __init__(self, message: str, missing=()):
        super().__init__(message)
        self.missing = sorted(missing)


class GoldRowLimitError(ValueError):
    """The gold SQL result reached an explicit row limit and may be truncated."""


def gold_rows(conn, cfg, gold, params: dict, *, max_rows: int | None = None) -> list[dict]:
    """Rows of the gold SQL for one binding (bound parameters, READ ONLY, statement timeout)."""
    if max_rows is not None and (isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1):
        raise ValueError("max_rows must be a positive integer")
    reserved = sorted(RESERVED_PARAMS & set(params))
    if reserved:
        raise ValueError(f"gold {gold.id}: parameter names {reserved} are reserved by pg8000; rename them")
    from pg8000.native import to_statement
    sql = db.without_comments(gold.sql_path(cfg).read_text(encoding="utf-8-sig"))
    to_statement(sql)[1](_Declared(params))      # an undeclared parameter stops here, with its name
    with db.read_only(conn, cfg.source.statement_timeout_ms):
        ps = conn.prepare(sql)
        try:
            data = ps.run(**params)
            metadata = ps.columns
            if not isinstance(metadata, (list, tuple)) or not metadata:
                raise GoldMetadataError("invalid gold result metadata")
            if any(not isinstance(c, dict) or not isinstance(c.get("name"), str)
                   or not c["name"].strip() for c in metadata):
                raise GoldMetadataError("invalid gold result column label")
            cols = [c["name"] for c in metadata]
            if len(set(cols)) != len(cols):
                raise GoldMetadataError("duplicate gold result column label")
            if not set(gold.map).issubset(cols):
                raise GoldMetadataError("gold result lacks mapped columns", set(gold.map) - set(cols))
            if not isinstance(data, (list, tuple)) or any(
                    not isinstance(row, (list, tuple)) or len(row) != len(cols) for row in data):
                raise GoldMetadataError("invalid gold result row width")
            if max_rows is not None and len(data) >= max_rows:
                raise GoldRowLimitError("gold result reached row limit")
            return read_times(cfg, gold, [dict(zip(cols, row)) for row in data], conn)
        finally:
            ps.close()


def cube_rows(client, gold, params: dict) -> list[dict]:
    """Cube rows of gold.cube_query for one binding, renamed to gold columns through gold.map. A row without every
    mapped member raises MissingMember: it is never read as NULL, nor as 0 under zero_if_null."""
    data = client.load(cube_query(gold, params))
    members = tuple(gold.map.values())
    if not isinstance(data, list) or any(not isinstance(r, dict) or any(m not in r for m in members) for r in data):
        raise MissingMember("a Cube row lacks a requested member")
    return [{col: r[member] for col, member in gold.map.items()} for r in data]


def _index(rows: list[dict], key: list, types: dict) -> tuple[dict, set]:
    """An ambiguous canonical key has no representative, regardless of row order."""
    idx, duplicates = {}, set()
    for row in rows:
        k = tuple(canon.canon(row.get(c), types.get(c)) for c in key)
        if k in idx:
            duplicates.add(k)
            idx[k] = None
        else:
            idx[k] = row
    return idx, duplicates


def key_cardinality(result: dict) -> dict:
    """Distinct canonical keys per binding. The common, unique case needs no extra wire fields."""
    return result.get("key_cardinality", {
        "gold_only": result.get("missing_in_cube", 0),
        "cube_only": result.get("extra_in_cube", 0),
        "one_to_one": result.get("matched_rows", 0),
        "one_to_many": 0, "many_to_one": 0, "many_to_many": 0,
    })


def has_value(v) -> bool:
    """Whether a gold value holds something: not NULL, not numerically 0, not an empty string (a boolean is a value)."""
    if v is None:
        return False
    if isinstance(v, bool):
        return True
    if isinstance(v, (int, float, Decimal)):
        return v != 0
    if isinstance(v, str):
        return v != ""
    return True


def _shows(v, kind: str | None, decimals: int | None) -> bool:
    """has_value, and the decimals that are compared can tell the value from 0."""
    return has_value(v) and (decimals is None or not canon.same(v, 0, kind, decimals))


def _normalize_build_map(raw: dict) -> tuple[dict[str, str], int]:
    """Normalize stripped table->build_id pairs; count empty values or stripped-key collisions."""
    out: dict[str, str] = {}
    errors = 0
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(val, str) or not val.strip():
            errors += 1
            continue
        nk = key.strip()
        if nk in out:
            errors += 1
            continue
        out[nk] = val.strip()
    return out, errors


def _build_provenance(gold_builds: dict | None, cube_builds: dict | None) -> dict:
    """Compare per-table build IDs across gold and Cube sides (counts and booleans only)."""
    if not isinstance(gold_builds, dict) or not isinstance(cube_builds, dict):
        return {"shared_tables": 0, "mismatches": 0, "missing_build_ids": 1, "aligned": False}
    if not gold_builds and not cube_builds:
        return {"shared_tables": 0, "mismatches": 0, "missing_build_ids": 1, "aligned": False}
    g_norm, g_err = _normalize_build_map(gold_builds)
    c_norm, c_err = _normalize_build_map(cube_builds)
    shared = 0
    mismatches = 0
    missing = g_err + c_err
    for key in set(g_norm) & set(c_norm):
        shared += 1
        if g_norm[key] != c_norm[key]:
            mismatches += 1
    aligned = shared > 0 and mismatches == 0 and missing == 0
    return {
        "shared_tables": shared,
        "mismatches": mismatches,
        "missing_build_ids": missing,
        "aligned": aligned,
    }


def compare_rows(
    gold,
    g_rows: list[dict],
    c_rows: list[dict],
    types: dict | None = None,
    *,
    gold_truncated: bool = False,
    cube_truncated: bool = False,
    gold_table_builds: dict | None = None,
    cube_table_builds: dict | None = None,
) -> dict:
    """Strict comparison of gold rows with Cube rows (already renamed to gold columns). Counts only.

    types maps gold columns to the Cube member type of their member (gold_kinds); a column without one, or every
    column when types is None, is compared untyped. gold.decimals gives the decimals of a column that is compared to so
    many; every other column is compared exactly. Only one-to-one matches contribute to matched_rows.
    value_rows counts, per gold column, the matched rows whose gold
    value holds something (has_value): rows can be compared while no value of a measure was seen, because a Cube NULL
    counts as 0 under zero_if_null and gold SQL usually coalesces. verify keeps it out of check details.
    filled_rows counts, per gold column, the rows of either side that hold a value, matched or not, for verify's
    gold_values check: a Cube value that is not NULL (before zero_if_null makes it 0; a 0 that Cube returns is a value)
    or a gold value with has_value (a gold 0 alone may be a coalesced NULL). It stays out of check details as well.
    cube_values counts the Cube values among them, for next_step.unanswered, and stays out too.
    apart, only with a mismatched column, gives for each the largest difference (canon.apart). It is computed from values, so it
    stays out of check details too: only next_step.float_notes reads it.

    Optional v0.60.0 guards (leaving default wire keys unchanged when omitted):
    - ``gold_truncated`` / ``cube_truncated``: a truncated result never passes (``pass = False``, ``truncated = True``).
    - ``gold_table_builds`` / ``cube_table_builds``: per-table build ID alignment across sides; any mismatch or
      missing build ID sets ``pass = False`` and ``build_mismatch = True`` without echoing table names or build IDs.
    """
    if type(gold_truncated) is not bool or type(cube_truncated) is not bool:
        raise ValueError("gold_truncated and cube_truncated must be booleans")
    types = types or {}
    cols = list(gold.map)
    zero = [c for c in gold.zero_if_null if c in gold.map]
    decimals = getattr(gold, "decimals", {})
    declared = 0
    answered = {c: sum(1 for r in c_rows if r.get(c) is not None) for c in cols}
    filled = {c: answered[c] + sum(1 for r in g_rows if _shows(r.get(c), types.get(c), decimals.get(c))) for c in cols}
    cube = []
    for r in c_rows:
        r = dict(r)
        for col in zero:
            if r.get(col) is None:
                r[col] = 0
                declared += 1
        cube.append(r)
    g_idx, g_dup = _index(g_rows, gold.key, types)
    c_idx, c_dup = _index(cube, gold.key, types)
    mismatched: dict[str, int] = {}
    apart: dict[str, float] = {}
    values = dict.fromkeys(cols, 0)
    matched = 0
    for k, g in g_idx.items():
        c = c_idx.get(k)
        if g is None or c is None:
            continue
        matched += 1
        for col in cols:
            if not canon.same(g.get(col), c.get(col), types.get(col), decimals.get(col)):
                mismatched[col] = mismatched.get(col, 0) + 1
                apart[col] = max(apart.get(col, 0.0), canon.apart(g.get(col), c.get(col), types.get(col)))
            if _shows(g.get(col), types.get(col), decimals.get(col)):
                values[col] += 1
    missing = sum(1 for k in g_idx if k not in c_idx)
    extra = sum(1 for k in c_idx if k not in g_idx)
    absent = sorted(col for col in cols if any(col not in row for row in g_rows))
    truncated_sides = [side for side, flag in (("gold", gold_truncated), ("cube", cube_truncated)) if flag]
    build_prov = None
    build_mismatch = False
    if gold_table_builds is not None or cube_table_builds is not None:
        build_prov = _build_provenance(gold_table_builds, cube_table_builds)
        build_mismatch = not build_prov["aligned"]
    out = {
        "pass": not (missing or extra or g_dup or c_dup or mismatched or absent or truncated_sides or build_mismatch),
        "gold_rows": len(g_rows),
        "cube_rows": len(c_rows),
        "matched_rows": matched,
        "missing_in_cube": missing,
        "extra_in_cube": extra,
        "duplicate_keys_gold": len(g_dup),
        "duplicate_keys_cube": len(c_dup),
        "mismatched_columns": dict(sorted(mismatched.items())),
        "empty": not g_rows and not c_rows,
        "declared_null_as_zero": declared,
        "value_rows": values,
        "filled_rows": filled,
        "cube_values": answered,
        **({"apart": dict(sorted(apart.items()))} if apart else {}),
    }
    if g_dup or c_dup:
        both = len(g_dup & c_dup)
        out["key_cardinality"] = {
            "gold_only": missing, "cube_only": extra, "one_to_one": matched,
            "one_to_many": sum(k in g_idx for k in c_dup) - both,
            "many_to_one": sum(k in c_idx for k in g_dup) - both,
            "many_to_many": both,
        }
    if absent:
        out["gold_columns_missing"] = absent
    if truncated_sides:
        out["truncated"] = True
        out["truncated_sides"] = truncated_sides
    if build_prov is not None:
        out["build_provenance"] = build_prov
        if build_mismatch:
            out["build_mismatch"] = True
    return out


def decimals_lines(gold) -> list[str]:
    """One not_proven line per column that is not compared exactly."""
    return [f"gold:{gold.id} {column}: compared to {n} decimal{'' if n == 1 else 's'}" for column, n in gold.decimals.items()]


# PostgreSQL messages of these errors hold names of the SQL text only, never a value of a row.
NAME_ERRORS = {"42703", "42P01", "42883", "42803", "42702", "42704", "42501", "42601", "42804",
               "42P18", "3F000"}


def expected_errors() -> tuple:
    """Exceptions meaning a query could not be answered; they become check errors instead of crashing a stage."""
    errors = (CubeError, OSError, ValueError, http.client.HTTPException)
    try:
        from pg8000.exceptions import Error as PgError
    except ImportError:
        return errors
    return errors + (PgError,)


def error_detail(e: BaseException, gold=None) -> dict:
    """Exception type plus SQLSTATE, HTTP status or Cube category, and the parameter or the columns by which the gold SQL
    or cube_query and the entry differ; never the message, which can quote row values. With the gold entry it also holds the
    indexes of the param_sets without that parameter when others have it."""
    d: dict = {"error": type(e).__name__}
    if isinstance(e, UnboundParameter):
        d["parameter"] = e.args[0]
        sets = gold.param_sets if gold is not None else []
        without = [j for j, names in enumerate(sets) if e.args[0] not in names]
        if without and len(without) < len(sets):      # declared, but not in every entry
            d["param_sets_without"] = without
    if isinstance(e, GoldMetadataError) and e.missing:
        d["gold_columns_missing"] = e.missing
    arg = e.args[0] if e.args else None
    if isinstance(arg, dict) and arg.get("C"):
        d["sqlstate"] = str(arg["C"])
    if isinstance(e, GoldRowLimitError):
        d["gold"] = "row_limit"
        d["truncated"] = True
    if isinstance(e, CubeError):
        text = str(e)
        m = re.match(r"HTTP (\d{3})\b", text)
        if isinstance(e, CubeResponseError):
            d["cube"] = "invalid_response"
        elif m:
            d["http_status"] = int(m.group(1))
        elif text.startswith("result reached the limit"):
            d["cube"] = "row_limit"
        elif text.startswith("timed out"):
            d["cube"] = "timeout"
        else:
            d["cube"] = "query_error"
    return d


def pg_error(e: BaseException, gold=None) -> dict:
    """error_detail() plus the message of PostgreSQL when it can only hold names (NAME_ERRORS)."""
    detail = error_detail(e, gold)
    # verify needs the undefined column only. Keep its other errors limited to their code.
    if detail.get("sqlstate") in NAME_ERRORS and (gold is None or detail["sqlstate"] == "42703"):
        detail["message"] = str(e.args[0].get("M", ""))[:200]
    return detail


def names_action(detail: dict, ref: str) -> str:
    """What to correct when the entry `ref` and its gold SQL or cube_query use different names (error_detail), or ""."""
    if detail.get("side") == "gold" and detail.get("sqlstate") in NAME_ERRORS and detail.get("message"):
        return f"{ref}: {detail['message']}. Check the names in the gold SQL"
    if detail.get("error") == UnboundParameter.__name__ and detail.get("parameter"):
        place = "cube_query" if detail.get("side") == "cube" else "gold SQL"
        if without := detail.get("param_sets_without"):
            return (f"{ref}: its {place} uses the parameter :{detail['parameter']}, which "
                    f"{console.listed([f'param_sets[{j}]' for j in without])} "
                    f"{'does' if len(without) == 1 else 'do'} not have, although other entries of param_sets do. Write the same "
                    "names in every entry of param_sets")
        return (f"{ref}: its {place} uses the parameter :{detail['parameter']}, which the entry does not declare. Correct the "
                f"name in the {place}, or declare it under params or param_sets")
    if detail.get("error") == GoldMetadataError.__name__ and detail.get("gold_columns_missing"):
        names = detail["gold_columns_missing"]
        columns = f"column {names[0]}" if len(names) == 1 else f"columns {', '.join(names)}"
        return (f"{ref}: its gold SQL returns no {columns}, which map names. Give the column that name in the SELECT "
                f"(... AS {names[0]}), or correct map")
    return ""


def status(r: dict) -> str:
    """Check status of one comparison dict."""
    if "error" in r:
        return "error"
    return "pass" if r["pass"] else "fail"


def run_binding(conn, client, cfg, gold, params: dict, cache: dict | None = None, types: dict | None = None) -> dict:
    """Compare one binding. Errors become {'pass': False, 'error': type, ...}; `cache` keeps gold rows for replays
    (the mutation suite queries the same bindings against every mutant, and gold rows do not change); `types` as in
    compare_rows."""
    errors = expected_errors()
    key = (gold.id, json.dumps(params, sort_keys=True, default=str))
    try:
        if cache is not None and key in cache:
            g = cache[key]
        else:
            g = gold_rows(conn, cfg, gold, params)
            if cache is not None:
                cache[key] = g
    except errors as e:
        return {"pass": False, "side": "gold", **pg_error(e, gold)}
    try:
        c = cube_rows(client, gold, params)
    except errors as e:
        return {"pass": False, "side": "cube", "gold_rows": len(g), **error_detail(e, gold)}
    return compare_rows(gold, g, c, types)
