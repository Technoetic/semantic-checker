"""What check-model tells a person: the lines on the console, summary.md, the next steps and what is not proven.

Everything here is made of counts, names and SQLSTATE codes; row values never reach this module.
"""

import sys

from .model_config import DEFAULT_CONFIG

NAMES_SHOWN = 20
TESTED_SERVER = 17
NEXT = {
    "stage": "correct what the message names, then rerun",
    "model:compile": "repair the place that Cube names, then rerun",
    "model:members": "compare the SQL of these members with the tables of the database",
    "model:values": "choose cases for which the gold SQL returns values and check the decimals of these columns, or set "
                    "allow_empty = true for the file",
    "model:cases": "write the values into cases, because one that the model lost would go unseen. The plan of the gold SQL does "
                   "not show for certain with which columns it compares the parameter by =; or the type of the parameter drops or rounds "
                   "a part of the values, as a date does with a time (days and moments have to be written in digits, with a year of "
                   "four digits); or the file "
                   "returns rows, or fails, for a value that none of these "
                   "columns has, like a price list with a price for everybody else or NOT EXISTS; or the values of these columns could "
                   "not be read (a missing right, row security, an error, statement_timeout_ms)",
    "model:coverage": f"map a gold file in {DEFAULT_CONFIG} (check-model --init writes a draft)",
    "model:uncovered": "map each missing file or give its skip reason, and compare a value for every public measure",
    "model:unchanged": "rerun while nobody edits the model or the gold files",
    "model:sql_audit": "add gold SQL files or run without --sql-audit, then rerun",
}
NEXT_GOLD = {
    "data_changed": "the data changed while the check ran; repeat it on a quiet copy of the database",
    "no_join_path": "no join of the model connects these cubes; map members that one query can use together",
    "no_parameter_values": "the model returned no value for the parameter; add cases",
}
NEXT_OUTSIDE = {
    "needs_more_than_the_model_folder": "this stage copies only the .yml, .yaml, .js and .jinja files of the model folder, and the "
                                        "model needs a package or a file beside them; it cannot be checked here, and that is no "
                                        "mistake of the model",
    "needs_compile_context": "the model reads COMPILE_CONTEXT, which only the server of its own Cube project gives "
                             "(contextToAppId); this part cannot be checked here, and that is no mistake of the model",
}
VERDICT = {
    "pass": "Every check passed. Read what is not proven before you rely on it.",
    "fail": "The model contradicts the gold SQL or the data, or the mapping asks the two for different things.",
    "error": "At least one check could not be finished, so this run proves nothing about it.",
    "not_run": "Something that has to be compared was not compared, so this is no pass.",
}


def names(items) -> str:
    items = list(items)
    more = f" and {len(items) - NAMES_SHOWN} more" if len(items) > NAMES_SHOWN else ""
    return ", ".join(items[:NAMES_SHOWN]) + more


# ---- what to do ---------------------------------------------------------------------------------------------------
def _gold_step(name: str, status: str, detail: dict) -> str:
    if detail.get("reason") in NEXT_GOLD:
        return NEXT_GOLD[detail["reason"]]
    if status == "error":
        if "row_limit" in (detail.get("gold"), detail.get("cube")):
            if "parameter_values" in detail:
                return "the parameter has max_rows values or more; raise max_rows under [model] or write the values into cases"
            return "the result reached max_rows; raise max_rows under [model] or choose smaller cases"
        if detail.get("side") == "gold":
            also = "check where in the mapping, and " if "condition" in detail else ""
            if "value_from" in detail:
                return (f"{also}write the values into cases, or run {name}.sql by itself: it fails for a value of "
                        f"{detail['value_from']} that the model does not have")
            return f"{also}run {name}.sql by itself with the values of this case"
        first = "look first at the members that model:members names, then " if detail.get("broken_members") else ""
        return (f"Cube could not answer; {first}rerun with SXC_CUBE_DEBUG=1 and read check-model/server.log (it can then "
                "hold row values)")
    if detail.get("joins_without_rows"):
        return f"correct the condition of the join {names(detail['joins_without_rows'])}, which connects no rows at all"
    if detail.get("lost_rows"):
        return _lost_step(name, status, detail)
    if detail.get("only_zero_rows"):
        return "set ignore_zero_rows = true for this file when a missing row means 0; otherwise one of the two loses rows"
    if detail.get("only_null_and_zero"):
        return "set null_is_zero = true for this file when NULL and 0 mean the same in it; otherwise one of the two is wrong"
    first = detail.get("key_members", [])
    members = [*first, *(member for member in detail.get("members", []) if member not in first)]
    if not members and (detail.get("repeated_keys_in_gold") or detail.get("repeated_keys_in_cube")):
        return "complete the key, so that it names one row on both sides; until then nothing can be compared"
    parts = [f"the definition of {names(members)} with {name}.sql" if members else
             f"the rows that {name}.sql and the mapped cubes return"]
    if detail.get("joins") and (first or not members):
        parts.append(f"the condition of the join {names(detail['joins'])}")
    if detail.get("also_used"):
        parts.append("the other members that this query uses")
    return f"compare {', then '.join(parts)}; one of the two is wrong"


def _lost_step(name: str, status: str, detail: dict) -> str:
    """The model lost all rows of a value; other cases can differ for a reason of their own."""
    lost = detail["lost_rows"]
    joins = f", the join {names(detail['joins'])}" if detail.get("joins") else ""
    step = (f"the model leaves rows out or gives these values another form, or {name}.sql or its filter in the mapping is wrong; "
            f"compare the sql or sql_table of the cube {lost['cube']} ({lost['file']}){joins} and the dimension {lost['member']} with "
            f"{name}.sql")
    if detail["failed"] == detail["values_that_the_model_lost"]:
        return step
    return f"{step}; then {_gold_step(name, status, {key: value for key, value in detail.items() if key != 'lost_rows'})}"


def _parameters(detail: dict) -> str:
    return names(f":{name}" for name in detail["only_in_sql"])


def _compile_step(detail: dict) -> str:
    if "module is not defined" in detail["cube"]:
        return "--model must name the folder that holds only the cubes, not the project folder with cube.js"
    return NEXT["model:compile"]


def _grant_step(check) -> str:
    """The step for a right that the role lacks; what is wrong besides it follows. Empty when no right is missing."""
    problems = check.detail.get("problems", [check.detail])
    others = [problem for problem in problems if problem.get("sqlstate") != "42501"]
    if len(others) == len(problems):
        return ""
    also = f"; for the others, {_members_step(others)}" if others else ""
    return ("the database role of this run lacks a right that the messages name: GRANT USAGE ON SCHEMA and SELECT ON TABLE to it, "
            f"or EXECUTE ON FUNCTION when they name a function, then rerun{also}")


def _members_step(problems: list[dict]) -> str:
    """A time dimension that fails only by month needs another form, not another column."""
    by_month = [problem["member"] for problem in problems if problem.get("only_by_month")]
    if not by_month:
        return NEXT["model:members"]
    also = "" if len(by_month) == len(problems) else f"; for the others, {NEXT['model:members']}"
    return (f"put the SQL of {names(by_month)} into brackets when it ends in AT TIME ZONE, because Cube writes a cast behind it; a column "
            f"that is no date or timestamp needs a conversion such as to_timestamp({{CUBE}}.epoch), or another type than time{also}")


def _coverage_step(detail: dict) -> str:
    if "mapped_files" in detail:
        return "correct first what the gold files above name, then rerun"
    if "skipped_files" in detail:
        return "complete an entry that has skip and remove its skip line, so that at least one gold file is compared"
    return NEXT["model:coverage"]


def next_step(check) -> str:
    """What to do about a check that did not pass."""
    if check.detail.get("reason") in NEXT_OUTSIDE:
        return NEXT_OUTSIDE[check.detail["reason"]]
    if check.id == "model:compile":
        return _compile_step(check.detail)
    if check.detail.get("sqlstate") == "57014" or (check.id.startswith("gold:") and check.detail.get("cube") == "timeout"):
        return "the query was stopped after statement_timeout_ms; raise it under [model]"
    if _grant_step(check):
        return _grant_step(check)
    if check.id.startswith("gold:"):
        step = _gold_step(check.id[5:], check.status, check.detail)
        if check.status == "fail" and check.detail.get("only_in_sql"):
            return (f"Cube was asked without {_parameters(check.detail)}; if that chooses the rows, add it to filter or dates in "
                    f"the mapping and rerun, otherwise {step}")
        return step
    if check.detail.get("reason") == "interrupted":
        return "run it again"
    if check.detail.get("reason") == "connection_lost":
        return "check the server, then rerun check-model"
    if check.id.startswith(("model:key:", "model:join:")) and (check.status == "error" or "cube" in check.detail):
        return "this check could not run; correct first what model:members or this message names, then rerun"
    if check.id.startswith("model:key:"):
        return ("declare the columns that make a row unique as the primary key; until then a query with a join can count "
                "rows wrongly")
    if check.id.startswith("model:join:"):
        return "correct the relationship or the sql of this join; until then a query across it multiplies measures"
    if check.id.startswith("model:sql_audit:"):
        return "review the flagged IntentGuard or SQL 3VL rules in the gold SQL file and Cube definitions"
    if check.id == "model:members":
        return _members_step(check.detail.get("problems", []))
    if "draft" in check.detail:
        return f"read {check.detail['draft']} line by line, correct it, then run check-model with it"
    return _coverage_step(check.detail) if check.id == "model:coverage" else NEXT.get(check.id, "")


def first_step(res) -> str:
    return next((f"{check.id}: {next_step(check)}" for check in res.checks if check.status != "pass"), "")


# ---- what is not proven -------------------------------------------------------------------------------------------
def _never_compared(run) -> list[str]:
    """Public measures of which no value was compared. A measure seen through a view counts, not the other way round."""
    seen = set()
    for tally in run.compared.values():
        for column, count in tally.with_value.items():
            if count:
                member = tally.entry.map[column].member
                seen |= {member, run.members.origin(member)}
    return [name for name in run.members.public("measure") if name not in seen]


def _agreed_on_little(run):
    """Agreement that proves less than the word pass says: cases without a value, and values equal only in `decimals`."""
    within, finer, float_bounded = [], [], []
    for name, tally in run.compared.items():
        if tally.empty_cases:
            written = "" if name in run.values else (f" (case {names(map(str, tally.empty_cases))}: check the spelling of "
                                                         "the parameters)")
            yield (f"{name}: in {len(tally.empty_cases)} of {tally.cases} cases neither side returned a value that can be told "
                   f"from NULL and 0, so nothing was compared there{written}")
        for column, count in tally.within.items():
            if count:
                shown = f"{name}.{column} ({count} of {tally.rows} with decimals = {tally.entry.decimals[column]})"
                (finer if tally.finer[column] else within).append(shown)
        for column, count in tally.float_bounded.items():
            if count:
                float_bounded.append(
                    f"{name}.{column} ({count} of {tally.rows} with float_precision = {tally.entry.float_precision[column]})"
                )
    if within:
        yield f"these values are the same only within the decimals of the mapping: {names(within)}"
    if finer:
        yield ("these values are the same only within the decimals of the mapping, although the gold values have more "
               f"decimals than it says, so a difference can hide there: {names(finer)}")
    if float_bounded:
        yield ("these values are classified as bounded under the floating-point condition oracle rather than exact: "
               f"{names(float_bounded)}")


def values_not_known(values: dict) -> str:
    """The files for which nobody could say all that has to be asked: nothing but the model gave values, or the gold SQL
    has an answer for others than those that its columns have."""
    alone = [f"{name} (:{v.parameter}, {len(v.asked)} of {v.known} values of {v.member})" for name, v in values.items() if not v.sources]
    others = [f"{name} (:{v.parameter}, compared with {v.places()})" for name, v in values.items() if v.sources]
    return "\n".join([f"only the model could give the values of {names(alone)}"] * bool(alone)
                     + [f"the gold SQL returns rows or an error for a value that these columns do not have: {names(others)}"] * bool(others))


def _not_asked(run):
    """Per file without `cases`: the values of its parameter that nobody asked for."""
    for name, v in run.values.items():
        if name not in run.compared or not v.complete():             # model:cases names it
            continue
        left = [f"{len(v.asked)} of {v.known} values of {v.member}"] if len(v.asked) < v.known else []
        left += [f"{len(v.missing)} of {'at least ' if v.more else ''}{v.lost} in {v.places()} that {v.member} does not show"
                 ] if len(v.missing) < v.lost else []
        left += [f"NULL in {v.null}"] if v.null else []
        if left:
            yield f"{name} (:{v.parameter}: {', '.join(left)})"


def uncovered(run) -> tuple[list[str], list[str]]:
    """The two gaps that --fail-on-uncovered promotes. A reasoned skip is an explicit file entry."""
    return [name for name in run.gold if name not in run.cfg.files], _never_compared(run)


def _gold_coverage(run):
    if run.structure_only:
        yield "no number was compared: --structure-only leaves every measure and every gold file out"
        return
    if run.draft:
        yield f"no number was compared: {run.draft.name} is a draft made from names only, and nobody has read it yet"
        return
    entries = run.cfg.files
    missing, never = uncovered(run)
    if missing:
        yield f"{len(missing)} gold files have no entry in {DEFAULT_CONFIG}: {names(missing)}"
    skipped = [f"{name} ({entry.skip})" for name, entry in entries.items() if entry.skip]
    if skipped:
        yield f"{len(skipped)} gold files are skipped: {names(skipped)}"
    for name, columns in run.unmapped.items():
        if columns:
            yield f"{name}: these columns are not mapped: {names(columns)}"
    left_out = [f"{name} ({tally.left_out} gold rows)" for name, tally in run.compared.items() if tally.left_out]
    if left_out:
        yield f"where left these rows and the Cube rows with the same keys out of the comparison: {names(left_out)}"
    yield from _agreed_on_little(run)
    if never:
        yield f"{len(never)} measures were never compared: {names(never)}"
    not_asked = list(_not_asked(run))
    if not_asked:
        yield f"not every value of these parameters was asked: {names(not_asked)}"
    uses_time = any(tally.entry.dates or any(target.granularity for target in tally.entry.map.values())
                    for tally in run.compared.values())
    if uses_time and run.server_zone != run.cfg.timezone:
        yield (f"gold SQL ran in the time zone of the server ({run.server_zone}), Cube in {run.cfg.timezone}; the two "
               "differ for columns of type timestamptz")


def not_proven(run) -> list[str]:
    """What a pass of this run leaves open."""
    lines, cubes = list(_gold_coverage(run)), run.facts["cubes"]
    if run.cfg.gold is not None and not run.structure_only and any(run.cfg.gold.glob("*/**/*.sql")):
        lines.append("gold files in subfolders were not read")
    if run.without_key:
        lines.append(f"cubes without a primary key, where repeated rows go unseen: {names(run.without_key)}")
    if run.empty_joins:
        lines.append(f"joins that connect no rows, so their relationship was not tested: {names(run.empty_joins)}")
    aliased = [cube["name"] for cube in cubes if cube["joins_left_out"]]
    if aliased:
        lines.append(f"joins that do not carry the name of a cube were not checked: {names(aliased)}")
    other = [cube["name"] for cube in cubes if cube["data_source"] != "default"]
    if other:
        lines.append(f"cubes of another data source were not checked: {names(other)}")
    rollups = sum(cube["pre_aggregations"] for cube in cubes)
    if rollups:
        lines.append(f"{rollups} pre-aggregations are not checked: every query ran on the source tables")
    if run.python_files:
        lines.append(f"{run.python_files} Python files of the model were left out, because the installed Cube cannot run "
                     "them")
    lines.append("settings of cube.js or cube.py, access policies and the security context were not used")
    if run.server != TESTED_SERVER:
        lines.append(f"this stage is tested with PostgreSQL {TESTED_SERVER} only; the server has version {run.server}")
    lines.append("the answer holds for the data of this moment; other data can show other differences")
    return lines


# ---- console and summary.md ---------------------------------------------------------------------------------------
def block(check) -> list[str]:
    """The lines about one check that did not pass."""
    detail = check.detail
    below = ("cube", "message") if check.id.startswith("model:") else ("message",)      # a text of Cube, not a word such as timeout
    counts = " ".join(f"{name}={value}" for name, value in detail.items()
                      if not isinstance(value, (dict, list)) and name not in below)
    lines = [f"{check.status.upper().replace('_', ' ')} {check.id}  {counts}".rstrip()]
    for text in (detail.get("message"), detail.get("cube") if check.id.startswith("model:") else None):
        lines += [f"  {line}" for line in str(text or "").splitlines()]
    for problem in detail.get("problems", []):
        code = f" [{problem['sqlstate']}]" if "sqlstate" in problem else ""
        where = f" ({problem['place']})" if "place" in problem else ""
        only = " (only when it is asked by month; its SQL alone is accepted)" if problem.get("only_by_month") else ""
        lines.append(f"  {problem['member']}{where}{code}: {problem.get('message') or problem.get('cube') or problem['error']}{only}")
    if check.id == "model:uncovered":
        lines += [f"  missing gold entry: {name}.sql" for name in detail["files"]]
        lines += [f"  measure never compared: {name}" for name in detail["measures"]]
    if detail.get("columns"):
        lines.append("  no gold value that can be told from NULL and 0 (with the decimals of the mapping): "
                     f"{', '.join(detail['columns'])}")
    if detail.get("only_in_sql"):
        lines.append(f"  used by the gold SQL only, in no filter and no dates entry of the mapping: {_parameters(detail)}")
    lines += [f"  {line}" for line in detail.get("differences", [])]
    step = next_step(check)
    return lines + ([f"next: {check.id}: {step}"] if step else [])


def console(res, path, quiet: bool) -> str:
    counts = {status: sum(check.status == status for check in res.checks) for status in ("pass", "fail", "error", "not_run")}
    lines = [f"[sxc {res.stage}] {res.status.upper()}  checks: " + ", ".join(f"{n} {name}" for name, n in counts.items())
             + (f"  -> {path}" if path else "")]
    if not quiet:
        for check in res.checks:
            if check.status != "pass":
                lines += block(check)
        lines += [f"NOT PROVEN  {line}" for line in res.not_proven]
    return "\n".join(lines)


def show(res, path, quiet: bool, *, failed_early: bool) -> None:
    stream = sys.stderr if failed_early else sys.stdout
    encoding = stream.encoding or "utf-8"                 # a console that cannot show a name must not end the run
    print(console(res, path, quiet).encode(encoding, "backslashreplace").decode(encoding), file=stream)


def summary(res) -> str:
    """summary.md: the same content as a page to read, without local paths."""
    lines = [f"# {res.stage}", "", f"**{res.status.upper().replace('_', ' ')}.** {VERDICT[res.status]}", ""]
    gold = [check for check in res.checks if check.id.startswith("gold:")]
    other = [check for check in res.checks if check not in gold]
    if gold:
        lines += ["| Gold file | Result | Cases | Cases that differ | Cases without values | Rows compared |",
                  "|---|---|---|---|---|---|"]
        for check in gold:
            numbers = " | ".join(str(check.detail.get(name, 0)) for name in ("cases", "failed", "cases_without_values", "rows"))
            lines.append(f"| {check.id[5:]} | {check.status.replace('_', ' ')} | {numbers} |")
        lines.append("")
    for title, checks in (("Gold SQL and Cube", gold), ("Structure and coverage", other)):
        texts = ["\n".join(block(check)) for check in checks if check.status != "pass"]
        if texts:
            lines += [f"## {title}", "", "```text", "\n\n".join(texts), "```", ""]
    passed = [check.id for check in other if check.status == "pass"]
    if passed:
        lines += ["## Passed", "", *(f"- {name}" for name in passed), ""]
    if res.not_proven:
        lines += ["## Not proven", "", *(f"- {line}" for line in res.not_proven), ""]
    return "\n".join(lines)
