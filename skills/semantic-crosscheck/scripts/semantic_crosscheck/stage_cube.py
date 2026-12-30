"""`cube` stage: generate the Cube model from the configuration, serve it and check that Cube sees exactly it.

Why: values are compared only in `verify`; before that the semantic layer must be the one the configuration
describes, and every member a gold query names must be queryable, or V1-V4 would fail for reasons unrelated
to the data.

  cube:model                 the model was generated from the live catalog (cubes and members counted);
                             generator notes (skipped columns, a closure table not built yet) go to not_proven
  cube:gold_members:<gold>   every member the gold entry names (cube_query dimensions, measures, segments,
                             filters including nested and/or, timeDimensions, order, and map) exists in the
                             model and is public: Cube answers a query on a hidden member with HTTP 500
  cube:filter_spelling:<measure>:<column>   a passed check with severity = warning: that many rows are left out of the
                             measure, or stay in it, only because the exact filter knows no other spelling of its value;
                             made only when there are such rows (measure_checks, which also writes the not_proven lines about
                             floating point numbers and about days in UTC)
  cube:meta                  /meta of the running adapter lists exactly the public members of the model
                             (a primary-key dimension without public: true is hidden and must not be listed);
                             whatever its outcome, its detail records the Cube version and the SQL planner the
                             adapter was started with (cube_version, sql_planner: cube_run.runtime_facts), which
                             report compares with the ones this checkout pins

The catalog is read in a READ ONLY transaction and Cube runs read-only sessions (cube_run). Cube errors are
recorded by HTTP status only, because response bodies can quote values. The adapter writes each error to
cube/server.log as its class, code and coarse category without message text (model compile errors keep theirs; the
full text only when the user sets SXC_CUBE_DEBUG=1, and then the log can hold row values), so the next action points
at the generated model and the configuration, not at the log.

Before Cube is started, the names that it makes in its SQL are compared with the 63 characters that PostgreSQL keeps
(check_names), and an entry of crosscheck.toml whose name is too long for a query of verify is refused with exit 2. A session
that shows dates in another style than ISO ends the stage with exit 3 when a compared value is a date (check_date_style).

When a closure cube is missing, the next action follows build's closure:<h> result: rerunning build cannot help
while that check fails on a cycle or the depth limit, so the agent is sent to the hierarchy entry instead.
"""

import http.client
import os
import re
import urllib.parse
from itertools import combinations
from pathlib import Path

from . import compare, cube_gen, cube_run, db, measure_checks, naming, origin, pair_binding, periods, shape_q
from .cube_client import CubeError
from .result import EXIT_CONFIG, EXIT_ENV, Result, StageError, load_result

LIST_CAP = 20
KEPT = 63          # characters that PostgreSQL keeps of a name
_REF = re.compile(r"^(entities|measures|hierarchies)\.[a-z_][a-z0-9_]*(\.lookup\.[a-z_][a-z0-9_]*)?$")


# ---- model members --------------------------------------------------------------------------------
def is_public(definition: dict, dimension: bool) -> bool:
    """Cube visibility of one member: public: false hides it, and primary keys are hidden unless public: true."""
    if definition.get("public") is False or definition.get("shown") is False:
        return False
    return not (dimension and definition.get("primary_key") and definition.get("public") is not True)


def public_members(model: dict) -> set[str]:
    """The 'cube.member' names Cube should list in /meta and accept in queries."""
    out = set()
    for c in model["cubes"]:
        if c.get("public") is False or c.get("shown") is False:
            continue
        out |= {naming.member(c["name"], d["name"]) for d in c.get("dimensions", []) if is_public(d, True)}
        out |= {naming.member(c["name"], m["name"]) for m in c.get("measures", []) if is_public(m, False)}
    return out


def meta_members(meta: dict) -> set[str]:
    """Members listed by /cubejs-api/v1/meta (entries flagged invisible are not counted as listed)."""
    out = set()
    for c in meta.get("cubes", []) or []:
        if c.get("public") is False or c.get("isVisible") is False:
            continue
        for section in ("dimensions", "measures"):
            for m in c.get(section, []) or []:
                if m.get("public") is not False and m.get("isVisible") is not False and isinstance(m.get("name"), str):
                    out.add(m["name"])
    return out


def query_members(query: dict) -> tuple[set[str], int]:
    """Members named anywhere in a Cube query, and the number of entries that name no member."""
    names = list(query.get("dimensions") or []) + list(query.get("measures") or []) + list(query.get("segments") or [])
    names += [td.get("dimension") if isinstance(td, dict) else None for td in query.get("timeDimensions") or []]
    order = query.get("order") or []
    if isinstance(order, dict):
        names += list(order)
    else:
        names += [o[0] if isinstance(o, (list, tuple)) and o else None for o in order]
    malformed, stack = 0, list(query.get("filters") or [])
    while stack:
        f = stack.pop()
        groups = [f[k] for k in ("and", "or") if isinstance(f, dict) and isinstance(f.get(k), list)]
        named = [f[k] for k in ("member", "dimension") if isinstance(f, dict) and k in f]
        for group in groups:
            stack.extend(group)
        names += named
        if not (groups or named):
            malformed += 1
    members = {n for n in names if isinstance(n, str)}
    return members, malformed + sum(1 for n in names if not isinstance(n, str))


# ---- checks -------------------------------------------------------------------------------------
def gold_check(gold, model_members: set[str], public: set[str]) -> tuple[str, dict]:
    used, malformed = query_members(gold.cube_query)
    used |= set(periods.members(gold.map).values())
    missing = sorted(m for m in used if m not in model_members)
    hidden = sorted(m for m in used if m in model_members and m not in public)
    detail = {"members": len(used), "missing": len(missing), "hidden": len(hidden), "malformed": malformed}
    if missing:
        detail["missing_members"] = missing[:LIST_CAP]
    if hidden:
        detail["hidden_members"] = hidden[:LIST_CAP]
    return ("pass" if not (missing or hidden or malformed) else "fail"), detail


def check_kinds(cfg, model: dict) -> None:
    """StageError for a setting of a gold query that the type of its member cannot hold. Only the model knows the type."""
    kinds = compare.member_kinds(model)
    for i, g in enumerate(cfg.gold):
        for column, mapped in g.map.items():
            member, granularity = periods.split(mapped)
            for setting, given, wanted in (("a granularity", granularity, "time"), ("decimals", column in g.decimals, "number")):
                if given and kinds.get(member, wanted) != wanted:
                    raise StageError(f"crosscheck.toml [gold[{i}] {g.id}]: {setting} is for a {wanted}, and {member} ({column}) is "
                                     f"a {kinds[member]}: remove it", EXIT_CONFIG)


def read_as(query: dict) -> list[tuple[str, str]]:
    """(member, the name under which Cube reads its column back) for what a Cube query selects."""
    names = [(m, m.replace(".", "__")) for part in ("dimensions", "measures") for m in query.get(part) or [] if isinstance(m, str)]
    return names + [(t["dimension"], f"{t['dimension'].replace('.', '__')}_{t['granularity']}")
                    for t in query.get("timeDimensions") or []
                    if isinstance(t, dict) and isinstance(t.get("dimension"), str) and t.get("granularity")]


def _owners(cfg) -> dict[str, tuple[str, str]]:
    """Cube -> the entry of crosscheck.toml that its name comes from: (kind, name of the table and the entry)."""
    owners = {naming.cube_entity(e): ("entity", f"entities.{e}") for e in cfg.entities}
    owners.update({naming.cube_measure(m): ("measure", f"measures.{m}") for m in cfg.measures})
    for h in cfg.hierarchies:
        owners.update(dict.fromkeys((naming.cube_closure(h), naming.cube_ancestor(h), naming.cube_descendant(h)),
                                    ("hierarchy", f"hierarchies.{h}")))
    return owners


def _joined_twice(cfg, used: set[str]) -> set[str]:
    """The cubes of a query that Cube joins a second time, for the keys of a measure whose rows a join repeats. Two joins do
    that: the one to a closure, and the one of a node to a distinct count, which has a row for every value."""
    closures = {naming.cube_closure(h) for h in cfg.hierarchies
                if used & {naming.cube_closure(h), naming.cube_ancestor(h), naming.cube_descendant(h)}}
    values = {naming.cube_measure(m.name) for m in cfg.measures.values() if cube_gen.node_relationship(m) == "one_to_many"}
    return used | closures if closures or used & values else set()


def _too_long(cfg, model: dict):
    """(characters too many, message) for the names in the SQL that Cube writes for the gold queries and the checks of verify.
    Cube reads a member back as <cube>__<member>. Where a join repeats the rows of a measure, it joins the cubes of the query
    once more as <cube of the measure>_key_<cube>, and these names have to differ in what PostgreSQL keeps."""
    cubes, owners = {c["name"] for c in model["cubes"]}, _owners(cfg)
    asked = [(f"gold[{i}] {g.id}", read_as(g.cube_query), query_members(g.cube_query)[0]) for i, g in enumerate(cfg.gold)]
    asked += [("a check of verify", read_as({"dimensions": t["members"]}), t["members"]) for t in shape_q.tests(cfg, model)]
    for who, names, members in asked:
        used = {m.split(".", 1)[0] for m in members} & cubes
        for member, name in names:
            cube, column = member.split(".", 1)
            if cube in used and len(name) > KEPT:
                kind, entry = owners[cube]
                fixed = kind == "measure" or cube.endswith("_closure") and kind == "hierarchy"     # no column of a table
                yield len(name) - KEPT, (
                    f"crosscheck.toml [{entry}]: Cube reads {member} ({who}) under the name {name}, which has {len(name)} "
                    f"characters, and PostgreSQL ends a name after {KEPT}. Make the name of the {kind} {len(name) - KEPT} "
                    f"character(s) shorter{'' if fixed else f', or give {column} a shorter name in a view'}")
        twice = _joined_twice(cfg, used)
        for measure in sorted(cube for cube in twice if owners[cube][0] == "measure"):
            for a, b in combinations(sorted(twice), 2):
                same = len(os.path.commonprefix([a, b])) + len(f"{measure}_key_")
                if same >= KEPT:
                    yield same + 1 - KEPT, (
                        f"crosscheck.toml [{owners[measure][1]}]: Cube joins this measure ({who}) with the names {measure}_key_{a} "
                        f"and {measure}_key_{b}, and PostgreSQL ends a name after {KEPT} characters, where they are still the same. "
                        f"Make the name of the measure or of {owners[b][1]} {same + 1 - KEPT} character(s) shorter")


def check_names(cfg, model: dict) -> None:
    """StageError for the entry whose name is most too long in the SQL of Cube. Cube would answer such a query with HTTP 400 or
    500, and the next step of verify would look for the cause in the gold query."""
    worst = max(_too_long(cfg, model), key=lambda found: found[0], default=None)
    if worst:
        raise StageError(worst[1], EXIT_CONFIG)


def check_date_style(cfg, model: dict, style: str) -> None:
    """StageError when a gold query or a check of verify compares dates and the session shows them in another style than ISO.
    pg8000 and Cube both read the text: 09.03.2026 becomes September 3, other days become no date, and verify would blame a
    correct measure. style is what SHOW DateStyle answers, such as "German, DMY"."""
    shown, _, order = style.partition(", ")
    if shown == "ISO":
        return
    kinds = compare.member_kinds(model)
    asked = [(f"gold[{i}] {g.id}", m) for i, g in enumerate(cfg.gold) for m in periods.members(g.map).values()]
    asked += [("a check of verify", m) for t in shape_q.tests(cfg, model) for m in t["members"]]
    who, member = next(((who, m) for who, m in asked if kinds.get(m) == "time"), ("", ""))
    if member:
        iso = f"ISO, {order}" if order else "ISO"
        raise StageError(f"{cfg.source.dsn_env}: PostgreSQL shows dates in this session in the style {style}. This tool and Cube read "
                         f"only ISO, so {member} ({who}) would hold other days. Run ALTER ROLE ... SET DateStyle = '{iso}' for this "
                         f"role, or add options={urllib.parse.quote('-c DateStyle=' + iso.replace(' ', ''))} to the parameters of the "
                         "DSN", EXIT_ENV)


def meta_check(public: set[str], meta: dict) -> tuple[str, dict]:
    listed = meta_members(meta)
    missing, extra = sorted(public - listed), sorted(listed - public)
    detail = {"model_public": len(public), "meta_members": len(listed), "missing": len(missing), "extra": len(extra)}
    if missing:
        detail["missing_members"] = missing[:LIST_CAP]
    if extra:
        detail["extra_members"] = extra[:LIST_CAP]
    return ("pass" if not (missing or extra) else "fail"), detail


def http_status(e: Exception) -> int | None:
    m = re.match(r"^HTTP (\d{3})\b", str(e))
    return int(m.group(1)) if m else None


def config_message(e: ValueError) -> str:
    """A generator error as a configuration error naming the crosscheck.toml entry."""
    ref, sep, rest = str(e).partition(": ")
    if sep and _REF.match(ref):
        return f"crosscheck.toml [{ref}]: {rest} (Cube model generation)"
    return f"crosscheck.toml: Cube model generation failed: {e}"


def generate(cfg) -> tuple[dict, list[str]]:
    conn = db.connect(cfg.source.dsn_env)
    try:
        # The columns come from information_schema.columns, those of a materialized view from pg_catalog: these queries
        # read one snapshot. to_regclass looks a closure table up outside it. Nothing waits on Cube inside this transaction.
        with db.read_only(conn, cfg.source.statement_timeout_ms, isolation="repeatable read"):
            model, notes = cube_gen.generate(cfg, conn)
            check_date_style(cfg, model, db.scalar(conn, "SHOW DateStyle"))
            return model, notes
    except ValueError as e:
        raise StageError(config_message(e), EXIT_CONFIG) from e
    finally:
        conn.close()


def _closure_action(out: Path, missing: list[str]) -> str:
    """What makes the missing closure tables exist, from build's closure:<h> checks."""
    try:
        build = load_result(out, "build")
    except (OSError, ValueError):
        build = None
    listed = build.get("checks") if isinstance(build, dict) else None
    checks = {c.get("id"): c for c in listed if isinstance(c, dict)} if isinstance(listed, list) else {}
    for h in missing:
        c = checks.get(f"closure:{h}")
        if not c or c.get("status") == "pass":
            continue
        detail = c.get("detail")
        reason = detail.get("reason") if isinstance(detail, dict) else None
        if reason == "cycle":
            fix = (f"hierarchy {h} has cycles: fix the edge rows that form them, or set hierarchies.{h}.on_cycle = "
                   "\"report\" in crosscheck.toml")
        elif reason == "depth_limit":
            fix = f"hierarchy {h} is deeper than its max_depth: raise hierarchies.{h}.max_depth in crosscheck.toml"
        else:
            fix = f"closure:{h} did not pass in build: fix what build/result.json reports for it"
        return f"{fix}, rerun `sxc.py build` until closure:{h} passes, then rerun `sxc.py cube`"
    return "run `sxc.py build` so the closure tables exist, then rerun `sxc.py cube`"


def _next_action(res: Result, cfg, cube_names: set[str], out: Path) -> str:
    bad = {c.id: c for c in res.checks if c.status != "pass"}
    if not bad and not cfg.gold:
        return ("add a [[gold]] query (references/config.md) and rerun build and cube, or run `sxc.py verify` without one: it then "
                "compares Cube only with SQL made from the same crosscheck.toml, which does not show a wrong column or filter")
    if not bad:
        return "run `sxc.py verify` to compare the gold queries with Cube"
    if "cube:meta" in bad:
        return ("Cube did not serve the generated model as expected: compare cube/model with crosscheck.toml and fix the "
                "entry it comes from, then rerun `sxc.py cube` (cube/server.log names only the error class; the user can "
                "rerun with SXC_CUBE_DEBUG=1 for the full Cube error text, which can quote row values and stays local)")
    missing = [h for h in cfg.hierarchies if naming.cube_closure(h) not in cube_names]
    if missing:
        return _closure_action(out, missing)
    return "fix the members of the failing [[gold]] entries (cube_query, map) in crosscheck.toml, then rerun `sxc.py cube`"


class OtherFiles(StageError):
    """Files in cube/model that the tool did not write (exit 2). The stage would delete them, or Cube would serve them."""

    def __init__(self, names: list[str]):
        shown = [n for n in names if re.fullmatch(r"[A-Za-z0-9_./-]{1,100}", n)][:origin.MAX_NAMED]
        more = f" and {len(names) - len(shown)} more" if shown and len(names) > len(shown) else ""
        super().__init__(f"cube/model in the output folder of this stage holds {len(names)} .yml or .yaml file(s) that the "
                         "tool did not write, or that were changed since" + (": " if shown else "") + ", ".join(shown) + more
                         + ". cube stopped and changed none of them.", EXIT_CONFIG)
        self.detail = {"reason": "other_files", "files": len(names)}
        self.next_action = ("choose another folder with --out, or move these files out of cube/model, and rerun this stage; a "
                            "change of the model belongs in crosscheck.toml")


def recorded_files(out: Path) -> dict:
    """file name -> sha256 of the model files that the last result of this stage names; {} without such a result."""
    try:
        last = load_result(out, "cube") or {}
        cubes = [name for c in last["checks"] if c["id"] == "cube:model" for name in c["detail"]["cube_names"]]
        return {f"{name}.yml": last["origin"]["files"].get(f"cube/model/{name}.yml") for name in cubes}
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        return {}


def run(cfg, args, out: Path) -> Result:
    res = Result("cube")
    cube_dir = Path(out) / "cube"
    pair_binding.require_pairs(cfg, out, "cube")
    model, notes = generate(cfg)
    check_kinds(cfg, model)
    check_names(cfg, model)
    others = cube_gen.other_files(cube_dir / "model", getattr(args, "_model_files", None))
    if others:
        raise OtherFiles(others)
    cube_gen.write_model(model, cube_dir / "model")
    everything, public = cube_gen.members(model), public_members(model)
    cube_names = {c["name"] for c in model["cubes"]}
    res.add("cube:model", "pass", "", cubes=len(cube_names), cube_names=sorted(cube_names), members=len(everything),
            public_members=len(public), notes=len(notes))
    res.not_proven.extend(f"cube model: {n}" for n in notes)
    if not cfg.gold:
        res.not_proven.append("no [[gold]] entries: gold query members were not checked")
    for i, g in enumerate(cfg.gold):
        status, detail = gold_check(g, everything, public)
        res.add(f"cube:gold_members:{g.id}", status, f"gold[{i}] {g.id}", **detail)
    measure_checks.run(cfg, res)

    log_path = cube_dir / "server.log"
    cube_run.start_log(log_path)
    meta, answered = None, False
    with cube_run.serve(cfg, cube_dir, log_path) as client:
        # only what serve() recorded about the child it started; nothing is filled in when it is missing
        served = dict(getattr(client, "runtime", None) or {})
        try:
            meta, answered = client.meta(), True
        except CubeError as e:
            res.add("cube:meta", "error", "", http_status=http_status(e), **served)
        except (OSError, ValueError, http.client.HTTPException) as e:   # reset, timeout, truncated or non-JSON body
            res.add("cube:meta", "error", "", reason=type(e).__name__, **served)
    # every served run leaves one cube:meta with the runtime facts: report reads them (cube_runtime_missing otherwise)
    if isinstance(meta, dict):
        status, detail = meta_check(public, meta)
        res.add("cube:meta", status, "", cubes=len(meta.get("cubes", []) or []), **detail, **served)
    elif answered:   # any other JSON body, `null` included
        res.add("cube:meta", "error", "", reason="unexpected_response", **served)
    res.next_safe_action = _next_action(res, cfg, cube_names, Path(out))
    return res
