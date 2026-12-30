"""An existing Cube model as check-model sees it: its files, what Cube compiles from them, and the checks of its
structure (members, primary keys, joins) that need PostgreSQL but no gold SQL.

The model folder is only read. Cube works on a copy in the output directory (copy_model), and adapters/cube/own-model.cjs
turns the copy into facts: every public member, primary key and join as SQL. The model's JavaScript runs in that child,
so only a trusted model may be checked.
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from . import cube_run, db, procutil
from .compare import error_detail, expected_errors
from .result import EXIT_CONFIG, EXIT_ENV, StageError, _is_linked

SCRIPT = cube_run.ADAPTER_DIR / "own-model.cjs"
SUFFIXES = (".yml", ".yaml", ".js", ".jinja")
MAX_FILES = 2000
MAX_BYTES = 20 * 1024 * 1024
FACTS_TIMEOUT_S = 180
# PostgreSQL messages of these errors hold names of the SQL text only, never a value of a row.
NAME_ERRORS = {"42703", "42P01", "42883", "42803", "42702", "42704", "42501", "42601", "42804",
               "42P18", "3F000"}
_REGISTERS = re.compile(rb"^\s*@\s*\w+\.(function|filter|variable)\b|\.add_(function|filter|variable)\s*\(", re.MULTILINE)


# ---- the files ----------------------------------------------------------------------------------------------------
def model_files(root: Path, out: Path) -> dict[str, bytes]:
    """Every file of the model folder by its relative name, except those in the output directory."""
    if not root.is_dir() or _is_linked(root):
        raise StageError(f"model {root.name}: is no folder (a symbolic link is refused)", EXIT_CONFIG)
    files, size = {}, 0
    for folder, folders, names in os.walk(root):
        here = Path(folder)
        folders[:] = sorted(name for name in folders if (here / name).resolve() != out.resolve())
        for name in folders + names:
            if _is_linked(here / name):
                raise StageError(f"model {(here / name).relative_to(root).as_posix()}: is a symbolic link; "
                                 "put the file itself into the folder", EXIT_CONFIG)
        for name in sorted(names):
            path = here / name
            size += path.stat().st_size
            if len(files) >= MAX_FILES or size > MAX_BYTES:
                raise StageError(f"model {root.name}: holds more than {MAX_FILES} files or {MAX_BYTES >> 20} MB; "
                                 "name the folder that holds only the Cube model", EXIT_CONFIG)
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def copy_model(files: dict[str, bytes], run_dir: Path) -> int:
    """Write the files that Cube reads to run_dir/model; returns how many Python files were left out."""
    readable = {name: data for name, data in files.items() if name.lower().endswith(SUFFIXES)}
    if not any(name.lower().endswith((".yml", ".yaml", ".js")) for name in readable):
        raise StageError("model: the folder holds no .yml, .yaml or .js file", EXIT_CONFIG)
    python = [name for name in files if name.lower().endswith(".py")]
    for name in python:
        if _REGISTERS.search(files[name]):
            raise StageError(f"model {name}: gives Jinja functions, filters or variables to the model, and the installed "
                             "Cube cannot run Python. Write their results into the YAML files to check this model.",
                             EXIT_CONFIG)
    for name, data in readable.items():
        target = run_dir / "model" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return len(python)


def digest(files: dict[str, bytes]) -> str:
    total = hashlib.sha256()
    for name in sorted(files):
        total.update(name.encode("utf-8") + b"\0" + hashlib.sha256(files[name]).digest())
    return total.hexdigest()


# ---- what Cube compiles -------------------------------------------------------------------------------------------
def read_facts(cfg, run_dir: Path, extra_env: dict) -> dict:
    """The facts of run_dir/model, or {"compile_error": text}. Needs no database."""
    home = cube_run.require_installed(cfg.cube.version)
    node = procutil.which("node")
    if not node:
        raise StageError(f"node (Node.js >= {cube_run.MIN_NODE}) is not on PATH", EXIT_ENV)
    env = {**cube_run.inherited_env(cfg), **cube_run.PLANNER_ENV, **extra_env}
    try:
        done = subprocess.run([node, str(SCRIPT), "facts", str(home)], cwd=str(run_dir), env=env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=FACTS_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise StageError(f"Cube did not compile the model within {FACTS_TIMEOUT_S} s; rerun it when the computer is "
                         "less busy", EXIT_ENV) from None
    try:
        facts = json.loads((run_dir / "facts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        own = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line.startswith("SXC_ERROR")]
        raise StageError(f"Cube stopped while it compiled the model (code {done.returncode}): "
                         f"{own[-1][:300] if own else 'no message of the adapter'}", EXIT_ENV) from None
    if "compile_error" in facts:
        facts["compile_error"] = _short(facts["compile_error"], run_dir)
    return facts


# Node's words for a require() or a file access that finds nothing: the copy holds the model folder only, without the
# packages and the other files of the user's Cube project.
_MISSING = re.compile(r"\bCannot find (?:module|package) |\bENOENT\b")
_UNDEFINED = re.compile(r"undefined value in (.+):(\d+)")
_JINJA_TAG = re.compile(r"\{#.*?#\}|\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)


def _jinja_reads_context(text: str, files: dict[str, bytes]) -> bool:
    """Whether Jinja stopped at a line of which a tag reads COMPILE_CONTEXT: there it is empty, and Cube's message names no variable."""
    found = _UNDEFINED.fullmatch(text)
    source = files.get(found[1].replace("\\", "/"), b"").decode("utf-8", "replace") if found else ""
    return any(source.count("\n", 0, tag.start()) < int(found[2]) <= source.count("\n", 0, tag.end()) + 1
               and not tag[0].startswith("{#") and re.search(r"\bCOMPILE_CONTEXT\b", tag[0]) for tag in _JINJA_TAG.finditer(source))


def needs_more(text: str, files: dict[str, bytes] | None = None) -> dict:
    """The reason when Cube refuses something for lack of the user's own Cube project; empty when the model is wrong. files
    are those of the model, for an error of the whole model."""
    if "COMPILE_CONTEXT can't be used" in text or _jinja_reads_context(text, files or {}):
        return {"reason": "needs_compile_context"}
    return {"reason": "needs_more_than_the_model_folder"} if _MISSING.search(text) else {}


def _refused(res, check: str, file: str, text: str, **detail) -> None:
    """Add a key or a join for which Cube gives no SQL."""
    more = needs_more(text)
    res.add(check, "error" if more else "fail", file, **detail, **more, cube=text)


def _short(text: str, run_dir: Path) -> str:
    """Cube's compile error without stack frames, without the files that asked for a module and without the path of the
    copy: a result names no local path."""
    text = re.sub(r"\r?\nRequire stack:(?:\r?\n- [^\n]*)*", "", text)
    text = re.split(r"\r?\n\s+at\s", text, maxsplit=1)[0]
    for path in {str(run_dir.resolve()), run_dir.resolve().as_posix()}:
        text = text.replace(path, "")
    return re.sub(r"\s*\n\s*", "\n", text).strip()[:1500]


# ---- structure checks ---------------------------------------------------------------------------------------------
def pg_error(e: BaseException) -> dict:
    """error_detail() plus the message of PostgreSQL when it can only hold names (NAME_ERRORS)."""
    detail = error_detail(e)
    if detail.get("sqlstate") in NAME_ERRORS:
        detail["message"] = str(e.args[0].get("M", ""))[:200]
    return detail


def check_members(res, conn, facts: dict, usable, place) -> None:
    """PostgreSQL parses and plans the types of the SQL of every public member; nothing is executed. place(member) gives
    the file and line of a definition."""
    broken, checked, errors = [], 0, expected_errors()

    def refused(sql: str) -> dict:
        try:
            name, _, _ = conn.prepare_statement(sql, ())
            conn.close_prepared_statement(name)
        except errors as e:
            return pg_error(e)
        return {}

    for member in facts["members"]:
        if not member["public"] or not usable(member["name"]):
            continue
        checked += 1
        if "error" in member:
            broken.append({"member": member["name"], "place": place(member["name"]), "cube": member["error"]})
            continue
        problem = refused(member["sql"])
        if problem:
            by_month = {"only_by_month": True} if member.get("plain_sql") and not refused(member["plain_sql"]) else {}
            broken.append({"member": member["name"], "place": place(member["name"]), **problem, **by_month})
    if broken:
        more = [needs_more(problem.get("cube", "")) for problem in broken]
        res.add("model:members", "error" if all(more) else "fail", "", members=checked, broken=len(broken),
                **(more[0] if all(more) else {}), problems=broken[:50])
    elif checked:
        res.add("model:members", "pass", members=checked)
    else:
        res.add("model:members", "not_run", "", reason="no_public_members")


def _counts(conn, timeout_ms: int, sql: str) -> list:
    with db.read_only(conn, timeout_ms):
        return conn.run(sql)[0]


def check_keys(res, conn, timeout_ms: int, facts: dict) -> list[str]:
    """model:key:<cube> for every cube with a primary key; returns the names of the cubes without one."""
    without, errors = [], expected_errors()
    for cube in facts["cubes"]:
        rows = cube["rows"]
        if cube["view"] or cube["data_source"] != "default":
            continue
        check = f"model:key:{cube['name']}"
        if "error" in rows:
            _refused(res, check, cube["file"], rows["error"])
            continue
        if not rows["keys"]:
            without.append(cube["name"])
            continue
        names = [f"k{i}" for i in range(len(rows["keys"]))]
        columns = ", ".join(f"{key} AS {name}" for key, name in zip(rows["keys"], names))
        null = " OR ".join(f"{name} IS NULL" for name in names)
        sql = (f"WITH sxc_keys AS (SELECT {', '.join(names)}, count(*) AS n FROM "
               f"(SELECT {columns} FROM {rows['table']} AS {rows['alias']}) AS sxc_rows GROUP BY {', '.join(names)}) "
               f"SELECT coalesce(sum(n), 0)::bigint, count(*) FILTER (WHERE n > 1 AND NOT ({null})), "
               f"coalesce(sum(n) FILTER (WHERE {null}), 0)::bigint FROM sxc_keys")
        try:
            total, repeated, nulls = _counts(conn, timeout_ms, sql)
        except errors as e:
            res.add(check, "error", cube["file"], **pg_error(e))
            continue
        key = ", ".join(cube["key_names"])
        if repeated or nulls:
            res.add(check, "fail", cube["file"], key=key, rows=total, repeated_keys=repeated, null_key_rows=nulls)
        else:
            res.add(check, "pass", key=key, rows=total)
    return without


def _side(side: dict, own: str) -> tuple[str, str]:
    """FROM item and identity of one row: its primary key, or a row number when the cube declares none."""
    if side["keys"]:
        return f"{side['table']} AS {side['alias']}", f"ROW({', '.join(side['keys'])})"
    return (f"(SELECT sxc_all.*, row_number() OVER () AS {own} FROM {side['table']} AS sxc_all) AS {side['alias']}",
            f"{side['alias']}.{own}")


def check_joins(res, conn, timeout_ms: int, facts: dict, usable) -> dict[str, bool]:
    """model:join:<from>.<to>: no row has more partners than the relationship allows. Returns the joins that connect no
    rows at all, because their relationship holds only for lack of a pair; True when both cubes have rows, so that the
    condition of the join is the reason and not an empty table."""
    empty, errors = {}, expected_errors()
    files = {cube["name"]: cube["file"] for cube in facts["cubes"]}
    for join in facts["joins"]:
        if not usable(join["from"]) or not usable(join["to"]):
            continue
        name = f"{join['from']}.{join['to']}"
        check, declared = f"model:join:{name}", join["relationship"]
        if "error" in join:
            _refused(res, check, files[join["from"]], join["error"], relationship=declared)
            continue
        left, a = _side(join["left"], "sxc_left")
        right, b = _side(join["right"], "sxc_right")
        many = ("(SELECT count(*) FROM (SELECT 1 FROM sxc_pairs GROUP BY {} HAVING count(DISTINCT {}) > 1) AS sxc_many)")
        from_many = many.format("a", "b") if declared in ("one_to_one", "many_to_one") else "0"
        to_many = many.format("b", "a") if declared in ("one_to_one", "one_to_many") else "0"
        sql = (f"WITH sxc_pairs AS MATERIALIZED (SELECT {a} AS a, {b} AS b FROM {left} JOIN {right} ON {join['on']}) "
               f"SELECT {from_many}, {to_many}, EXISTS (SELECT 1 FROM sxc_pairs), "
               f"EXISTS (SELECT 1 FROM {left}) AND EXISTS (SELECT 1 FROM {right})")
        try:
            many_from, many_to, any_pair, both_have_rows = _counts(conn, timeout_ms, sql)
        except errors as e:
            res.add(check, "error", files[join["from"]], relationship=declared, **pg_error(e))
            continue
        if many_from or many_to:
            detail = {f"rows_of_{join['from']}_with_several_{join['to']}": many_from,
                      f"rows_of_{join['to']}_with_several_{join['from']}": many_to}
            res.add(check, "fail", files[join["from"]], relationship=declared, **{k: n for k, n in detail.items() if n})
        else:
            res.add(check, "pass", relationship=declared)
            if not any_pair:
                empty[name] = both_have_rows
    return empty


# ---- where a member is written ------------------------------------------------------------------------------------
_KEY = r"(?:^|[\s{{,-]){}\s*:\s*[\"']?{}[\"']?\s*(?:$|[,}}#])"


def _indent(line: str) -> int:
    """Column of the first key of a YAML line; "- name" counts from the n."""
    return len(line) - len(re.sub(r"^\s*(?:-\s+)*", "", line))


def _yaml_line(lines: list[str], cube: str, section: str, member: str) -> int | None:
    named = re.compile(_KEY.format("name", re.escape(cube)))
    filled = [i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")]
    starts = [i for i in filled if named.search(lines[i])]
    if not starts:
        return None
    start = min(starts, key=lambda i: _indent(lines[i]))
    column = _indent(lines[start])

    def outside(i):                                      # the next list item, or something further out
        return _indent(lines[i]) < column or (_indent(lines[i]) == column and lines[i].lstrip().startswith("- "))

    first = max((i for i in filled if i <= start and outside(i)), default=0)
    last = min((i for i in filled if i > start and outside(i)), default=len(lines))
    wanted, inside = re.compile(_KEY.format("name", re.escape(member))), False
    for i in range(first, last):
        if i in filled and _indent(lines[i]) == column:
            inside = lines[i].lstrip(" -").startswith(f"{section}:")
        if inside and wanted.search(lines[i]):
            return i + 1
    return None


def _js_line(text: str, cube: str, section: str, member: str) -> int | None:
    start = re.search(rf"\bcube\(\s*[`'\"]{re.escape(cube)}[`'\"]", text)
    if not start:
        return None
    following = re.compile(r"^\s*(?:cube|view)\(", re.MULTILINE).search(text, start.end())
    end = following.start() if following else len(text)
    part = re.compile(rf"\b{section}\s*:\s*\{{").search(text, start.end(), end)
    found = part and re.compile(rf"(?<![\w.]){re.escape(member)}\s*:\s*\{{").search(text, part.end(), end)
    return text.count("\n", 0, found.start()) + 1 if found else None


def place(files: dict[str, bytes], facts_file: str, member: str, kind: str) -> str:
    """'cubes/stock.yml:24' of a cube's member; without the line when a text search does not find it."""
    text = files.get(facts_file, b"").decode("utf-8", "replace")
    cube, _, short = member.partition(".")
    if facts_file.lower().endswith(".js"):
        line = _js_line(text, cube, f"{kind}s", short)
    else:
        line = _yaml_line(text.splitlines(), cube, f"{kind}s", short)
    return f"{facts_file}:{line}" if line else facts_file
