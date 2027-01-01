"""Stage check-model: a Cube model that already exists, checked against PostgreSQL and against gold SQL.

It needs a folder with a model and, for the comparison, a folder with gold SQL and cube-check.toml (model_config.py).
No crosscheck.toml, hierarchy or ontology is involved, nothing is written to the database, and the model and gold files
are only read. docs/check-model.md describes the checks and what a pass does not prove; model_report.py writes the output.
"""

import hashlib
import math
import os
import re
import secrets
import shutil
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

from . import (VERSION, cube_run, db, model_compare, model_config, model_draft, model_facts, model_report, model_values,
               provenance, sql_intent_guard, stops)
from .compare import expected_errors
from .model_config import DEFAULT_CONFIG, GoldFile, Members, ModelConfig, refuse
from .result import EXIT_CONFIG, EXIT_ENV, EXIT_FAIL, Result, StageError, _is_linked, discard, discard_own_verdict

STAGE = "check-model"
CUBE_VERSION = "1.8.47"
STARTUP_TIMEOUT_S = 120
OLDEST_SERVER = db.MIN_SERVER_VERSION
CUBE_ROW_LIMIT = 50000                      # Cube refuses a larger limit unless its environment raises it
MAX_RESPONSE_BYTES = 128 * 1024 * 1024
MARKER = ".sxc-check-model"                 # stands in the folder that this stage made, and names its copy of the model
_COPY_NAME = re.compile(r"run-[0-9a-f]{12}")


# ---- what is checked ----------------------------------------------------------------------------------------------
def configuration(args) -> ModelConfig:
    """The mapping file (--config, or ./cube-check.toml when it is there) with --model and --gold on top. With --init
    this file is the one to write, so it must not exist."""
    path = Path(args.config or DEFAULT_CONFIG)
    if args.fail_on_uncovered and (args.init or args.structure_only):
        mode = "--init" if args.init else "--structure-only"
        raise StageError(f"--fail-on-uncovered needs a comparison and cannot be used with {mode}", EXIT_CONFIG)
    if args.init and args.structure_only:
        raise StageError("--init and --structure-only: give only one of them (--init checks the structure too)", EXIT_CONFIG)
    if args.init and (path.exists() or not args.model or not args.gold):
        raise StageError(f"--init: {path.name} exists already and is not overwritten; move it away or give another --config"
                         if path.exists() else "--init: needs --model FOLDER and --gold FOLDER", EXIT_CONFIG)
    if args.config and not args.init and not path.is_file():
        raise StageError(f"--config {path.name}: no such file (check the path; nothing was run)", EXIT_CONFIG)
    cfg = model_config.load(path) if path.is_file() else ModelConfig()
    cfg.fail_on_uncovered = args.fail_on_uncovered
    cfg.model = Path(args.model) if args.model else cfg.model
    cfg.gold = Path(args.gold) if args.gold else cfg.gold
    if cfg.model is None and not path.is_file():
        raise StageError(f"no {DEFAULT_CONFIG} in this folder: change to its folder, give --config FILE or --model FOLDER, or let "
                         "--model FOLDER --gold FOLDER --init write a draft", EXIT_CONFIG)
    if cfg.model is None:
        raise StageError(f"no model: write path = \"...\" under [model] in {DEFAULT_CONFIG}, or give --model FOLDER",
                         EXIT_CONFIG)
    return cfg


def gold_files(cfg: ModelConfig) -> dict[str, Path]:
    """The .sql files directly in the gold folder by their name without .sql."""
    if cfg.gold is None:
        if cfg.files:
            refuse(cfg.label, "maps gold files but names no gold folder; add gold = \"...\" under [model]")
        return {}
    if not cfg.gold.is_dir():
        raise StageError(f"gold {cfg.gold.name}: no such folder", EXIT_CONFIG)
    found = {path.stem: path for path in sorted(cfg.gold.iterdir()) if path.suffix.lower() == ".sql" and path.is_file()}
    for name in cfg.files:
        if name not in found:
            refuse(f"{cfg.label} [gold.{name}]", f"{cfg.gold.name} has no file {name}.sql{model_config.near(name, found)}")
    return found


def model_environment(cfg: ModelConfig) -> dict[str, str]:
    """The variables of `env`, which the model's JavaScript may read."""
    values = {}
    for name in cfg.env:
        value = os.environ.get(name)
        if value is None:
            raise StageError(f"{cfg.label} [model] env: {name} is not set", EXIT_ENV)
        if cube_run._DSN_VALUE.search(value):
            refuse(f"{cfg.label} [model] env", f"{name} holds a connection string, which model code must not see")
        values[name] = value
    return values


def runner_config(cfg: ModelConfig) -> SimpleNamespace:
    """The part of a crosscheck.toml configuration that cube_run reads."""
    return SimpleNamespace(
        cube=SimpleNamespace(version=CUBE_VERSION, port=0, startup_timeout_s=STARTUP_TIMEOUT_S,
                             query_timeout_s=math.ceil(cfg.statement_timeout_ms / 1000)),
        source=SimpleNamespace(dsn_env=cfg.dsn_env, owner_dsn_env="SXC_PG_OWNER_DSN"),
        cube_dsn_env=lambda: cfg.dsn_env)


def check_session(env_name: str, style: str, digits: str, *, conn=None) -> None:
    """StageError for a session whose texts do not hold the whole value. The stage compares texts, and it takes the constants of
    the gold SQL from the text of a plan. With DateStyle = German, March 9 is read as September 3. With extra_float_digits = 0,
    1.0 / 12 is a smaller number and puts 48 inches into the class of 3 feet, so that nobody asks for a lost class of 4 feet."""
    wrong = []                                                     # (setting, its value, the value that it needs, what happens)
    if not style.startswith("ISO"):
        wrong.append(("DateStyle", style, f"ISO, {style.partition(', ')[2]}", "dates are read as other days"))
    if int(digits) < 1:
        wrong.append(("extra_float_digits", digits, "1", "floating-point numbers lose their last digits"))
    if wrong:
        now = " and ".join(f"{name} = {value}" for name, value, _, _ in wrong)
        then = " and ".join(what for *_, what in wrong)
        message = f"{env_name}: this session has {now}, so {then} here. "
        options = urllib.parse.quote(" ".join(f"-c {name}={needed.replace(' ', '')}" for name, _, needed, _ in wrong))
        parts = db._split(os.environ.get(env_name, ""))
        if parts and any(name.lower() == "options" for name, _ in parts["params"]):
            raise StageError(message + f"Append {options} to the existing options value in the DSN "
                             "(separate it from earlier settings with %20)", EXIT_ENV)
        sources = dict(conn.run("SELECT lower(name), source FROM pg_catalog.pg_settings "
                                "WHERE lower(name) IN ('datestyle', 'extra_float_digits')")) if conn is not None else {}
        commands = []
        for name, _, needed, _ in wrong:
            scope = " IN DATABASE ..." if sources.get(name.lower()) == "database user" else ""
            commands.append(f"ALTER ROLE ...{scope} SET {name} = '{needed}'")
        raise StageError(message + f"Run {' and '.join(commands)} for this role, or add options={options} "
                         "to the parameters of the DSN", EXIT_ENV)


class Run:
    """One run of the stage. check() fills `res`; the attributes below it are what the report of the coverage needs."""

    def __init__(self, cfg: ModelConfig, folder: Path, res: Result, structure_only: bool, draft: Path | None = None,
                 sql_audit: bool = False):
        """folder: the empty folder for the copy of the model, inside the stage's own output folder."""
        self.cfg, self.folder, self.res, self.structure_only, self.draft = cfg, folder, res, structure_only, draft
        self.sql_audit = sql_audit
        self.sarif_findings: list[dict] = []
        self.gold = {} if (structure_only and not sql_audit) else gold_files(cfg)
        self.output = _output_in_model(folder.parent.parent)
        self.files = model_facts.model_files(cfg.model, self.output)
        self.extra_env = model_environment(cfg)
        self.runner = runner_config(cfg)
        self.compared: dict[str, model_compare.Tally] = {}
        self.unmapped: dict[str, list[str]] = {}
        self.values: dict[str, model_values.Values] = {}          # gold file without cases -> what its parameter got
        self.python_files = 0
        self.gold_bytes = self._read_gold()
        res.inputs = {"check_model": {
            "model_sha256": model_facts.digest(self.files), "gold_sha256": model_facts.digest(self.gold_bytes),
            "engine_sha256": provenance.engine_fingerprint("stage_check_model")}}

    def _read_gold(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.gold.values()}

    def usable(self, name: str) -> bool:
        """Whether a member or a cube reads the default data source, the only one that is checked."""
        if "." in name:
            name = self.members.origin(name)
        return self.members.cubes[name.split(".")[0]]["data_source"] == "default"

    def check(self) -> None:
        self.python_files = model_facts.copy_model(self.files, self.folder)
        # _check_server enforces the shared minimum and records the version in one round trip.
        self.conn = db.connect(self.cfg.dsn_env, require_pg17=False)
        try:
            self._check_server()
            self.facts = model_facts.read_facts(self.runner, self.folder, self.extra_env)
            if "compile_error" in self.facts:
                more = model_facts.needs_more(self.facts["compile_error"], self.files)
                self.res.add("model:compile", "error" if more else "fail", "", cube=self.facts["compile_error"], **more)
            else:
                self._check_compiled()
        finally:
            self.conn.close()
        self._check_unchanged()

    def _check_server(self) -> None:
        version = db.server_version_num(self.conn)
        if version < OLDEST_SERVER:
            raise StageError(f"PostgreSQL {OLDEST_SERVER // 10000} or later is required (server_version_num {version})", EXIT_ENV)
        self.server = version // 10000
        self.server_zone = db.scalar(self.conn, "SHOW TimeZone")
        zone = self.cfg.timezone
        if zone != "UTC" and not self.conn.run("SELECT 1 FROM pg_timezone_names WHERE name = :zone", zone=zone):
            refuse(f"{self.cfg.label} [model] timezone", f"PostgreSQL knows no time zone {zone}")
        if not self.structure_only:                                # the structure needs no value
            check_session(self.cfg.dsn_env, db.scalar(self.conn, "SHOW DateStyle"),
                          db.scalar(self.conn, "SHOW extra_float_digits"), conn=self.conn)

    def _check_compiled(self) -> None:
        cfg, res, facts = self.cfg, self.res, self.facts
        self.members = Members(facts)
        if not self.structure_only:
            model_config.resolve(cfg, self.members)
        statements = {} if self.structure_only else self._statements()
        views = sum(cube["view"] for cube in facts["cubes"])
        res.add("model:compile", "pass", cubes=len(facts["cubes"]) - views, views=views)
        timeout = cfg.statement_timeout_ms
        model_facts.check_members(res, self.conn, facts, self.usable, self._place)
        self.without_key = model_facts.check_keys(res, self.conn, timeout, facts)
        self.empty_joins = model_facts.check_joins(res, self.conn, timeout, facts, self.usable)
        if self.sql_audit:
            self._audit_gold_sql()
        if statements:
            self._compare(statements)
        if self.draft:
            ready = model_draft.write(self.draft, cfg.model, cfg.gold, self.gold, self.conn, self.members, self.usable)
            res.add("model:coverage", "not_run", "", reason="nothing_compared", draft=self.draft.name,
                    gold_files=len(self.gold), entries_that_can_run=ready)
        elif not self.structure_only:
            self._check_coverage()
        res.not_proven += model_report.not_proven(self)

    def _audit_gold_sql(self) -> None:
        """Screen gold SQL files with IntentGuard + SQL 3VL Rewrite Soundness using Cube schema facts."""
        schema = sql_intent_guard.schema_from_cube_facts(self.facts)
        if not self.gold:
            self.res.add("model:sql_audit", "not_run", "", reason="no_gold_files")
            return
        for name, path in self.gold.items():
            sql_text = self.gold_bytes[path.name].decode("utf-8-sig", errors="replace")
            audited = sql_intent_guard.audit_sql(sql_text, schema, label=path.name)
            check_id = f"model:sql_audit:{name}"
            if audited["undecided"]:
                self.res.add(check_id, "not_run", path.name, reason=audited["fragment_status"], undecided=True)
                continue
            errors = [f for f in audited["findings"] if f["severity"] == "error"]
            self.sarif_findings.extend({**f, "label": path.name} for f in audited["findings"])
            self.res.add(
                check_id,
                "fail" if errors else "pass",
                path.name if errors else "",
                fragment=audited["fragment_status"],
                findings_total=audited["counts"]["total"],
                error_count=len(errors),
                warning_count=audited["counts"]["warning"],
                rule_ids=sorted({f["rule_id"] for f in audited["findings"]}),
            )
        self.res.not_proven.append(
            "check-model --sql-audit screens a static SQL fragment offline from compiled Cube metadata; "
            "clean output does not establish semantic equivalence"
        )

    # ---- gold SQL -------------------------------------------------------------------------------------------------
    def _statements(self) -> dict[str, model_compare.GoldSql]:
        """The statement of every mapped file, after the mapping was held against its columns and parameters."""
        statements, errors = {}, expected_errors()
        for name, entry in self.cfg.files.items():
            if entry.skip:
                continue
            where = f"{self.cfg.label} [gold.{name}]"
            sql = model_compare.GoldSql(self.gold[name], entry, self.cfg.max_rows)
            model_compare.check_cases(where, entry, sql, self.members)
            statements[name] = sql
            try:
                returned = sql.columns(self.conn)
            except errors:
                continue                             # the comparison reports it with the SQLSTATE
            for column in entry.map:
                if returned.count(column) != 1:
                    problem = "returns several columns" if column in returned else "returns no column"
                    refuse(f"{where} map", f"{name}.sql {problem} {column!r}; it returns {', '.join(returned)}")
            self.unmapped[name] = [column for column in returned if column not in entry.map]
        return statements

    def _compare(self, statements: dict) -> None:
        limit = {"CUBEJS_DB_QUERY_LIMIT": str(max(CUBE_ROW_LIMIT, self.cfg.max_rows))}
        with cube_run.serve(self.runner, self.folder, self.folder.parent / "server.log", entry=model_facts.SCRIPT,
                            extra_env={**self.extra_env, **limit}) as client:
            client.max_response_bytes = MAX_RESPONSE_BYTES
            self.client = client
            for name, sql in statements.items():
                self._compare_file(self.cfg.files[name], sql)

    def _compare_file(self, entry: GoldFile, sql: model_compare.GoldSql) -> None:
        check, reference = f"gold:{entry.name}", f"{self.cfg.label} [gold.{entry.name}]"
        tally = model_compare.Tally(entry)
        problem = self._compare_cases(entry, sql, tally)
        detail = tally.details()
        if tally.failed:
            cubes, joins = model_compare.cubes_of(entry, self.members), self.facts["joins"]
            asked, views = model_compare.view_joins(entry, self.members, model_compare.joins_between(cubes, joins))
            detail["joins"] = model_compare.joins_between(cubes, joins, asked)
            detail["joins_without_rows"] = [join for join in detail["joins"] if self.empty_joins.get(join)]
            detail["differences"] = model_compare.describe(tally, self.members, self._place, detail["joins"], views)
            detail["key_members"] = model_compare.key_suspects(tally)
            detail["also_used"] = [name for _, name in model_compare.also_used(entry)]
            attr = model_compare.attribution(tally, self.members)
            if attr:
                detail["attribution"] = attr
            if tally.lost:
                self._add_lost(entry, tally.lost, detail)
            given = model_compare.mapped_parameters(entry)
            detail["only_in_sql"] = [parameter for parameter in sql.own_parameters if parameter not in given]
        if problem:
            broken = [item["member"] for c in self.res.checks if c.id == "model:members" for item in c.detail.get("problems", [])]
            if broken and problem.get("side") == "cube":
                detail["broken_members"] = broken
            self.res.add(check, "error", reference, **problem, **detail)
        elif not tally.cases:
            self.res.add(check, "not_run", reference, reason="no_parameter_values")
        else:
            self.compared[entry.name] = tally
            self.res.add(check, "fail" if tally.failed else "pass", reference if tally.failed else "", **detail)

    def _compare_cases(self, entry: GoldFile, sql: model_compare.GoldSql, tally: model_compare.Tally) -> dict | None:
        """Add every case to the tally; returns what kept a case from being compared."""
        errors, tz = expected_errors(), model_compare.zone(self.cfg.timezone)

        def gold_rows(case):
            return sql.rows(self.conn, self.cfg.statement_timeout_ms, case, tz)

        try:
            cases = self._cases(entry, sql)
        except errors as e:
            return {"side": "cube", "parameter_values": "failed", **model_compare.cube_error(self.client, e)}
        values = self.values.get(entry.name)
        for number, (case, missing) in enumerate(cases, 1):
            query = model_compare.cube_query(self.cfg.label, entry, case, self.cfg.timezone, self.cfg.max_rows)
            try:
                gold = gold_rows(case)
            except errors as e:
                more = {"condition": "where"} if entry.where else {}
                more |= {"value_from": values.places()} if missing else {}
                return {"side": "gold", "case": number, **more, **model_facts.pg_error(e)}
            try:
                cube = model_compare.ask_cube(self.client, query)
                rows = model_compare.canonical_case(entry, self.members, gold, cube, tz)
            except errors as e:
                return {"side": "cube", "case": number, **model_compare.cube_error(self.client, e)}
            if tally.add(case, *rows, len(gold.left_out), missing) and values and case[values.parameter] in values.strange:
                values.answered = True
        for value in values.nobody if values else []:
            try:
                rows = model_compare.canonical_case(entry, self.members, gold_rows({values.parameter: value}), [], tz)
                values.answered |= tally.answers(rows[0])
            except errors as e:                                    # without rows there is nothing to divide by
                values.answered |= model_facts.pg_error(e).get("sqlstate") != "22012"
        if tally.first_failed:
            case, before = tally.first_failed
            try:
                now, _ = model_compare.canonical_case(entry, self.members, gold_rows(case), [], tz)
            except errors as e:
                return {"side": "gold", **model_facts.pg_error(e)}
            if model_compare.unordered(now) != model_compare.unordered(before):
                return {"reason": "data_changed"}
        return None

    def _cases(self, entry: GoldFile, sql: model_compare.GoldSql) -> list[tuple[dict, bool]]:
        """The parameter sets of a file, each with whether the model lacks its value. Without `cases` they are values of the
        dimension in the model, and values that the gold SQL can be asked for and the model does not have."""
        origin = model_compare.model_values_of(entry, sql)
        if not origin:
            return [(case, False) for case in entry.cases or [{}]]
        parameter, member = origin
        rows = model_compare.ask_cube(self.client, {"dimensions": [member], "order": {member: "asc"},
                                                    "timezone": self.cfg.timezone, "limit": self.cfg.max_rows})
        values = model_values.choose(self.conn, self.cfg, sql.statement, parameter, member, [row.get(member) for row in rows])
        self.values[entry.name] = values
        return ([({parameter: value}, False) for value in values.asked] + [({parameter: value}, True) for value in values.missing])

    def _add_lost(self, entry: GoldFile, count: int, detail: dict) -> None:
        """Say that the model lost all rows of some values, which no comparison of the measures can explain."""
        values = self.values[entry.name]
        cube = self.members.cubes[self.members.origin(values.member).split(".")[0]]
        detail["lost_rows"] = {"cube": cube["name"], "file": cube["file"], "member": values.member}
        detail["differences"].insert(0, f"the model has no row for {count} of the values in {values.places()}, with which "
                                        f"{entry.name}.sql compares :{values.parameter}, and the file returns rows for them")

    def _place(self, member: str) -> str:
        """File and line of the definition behind a mapped member."""
        origin = self.members.origin(member)
        cube = self.members.cubes[origin.split(".")[0]]
        return model_facts.place(self.files, cube["file"], origin, self.members.by_name[member]["kind"])

    # ---- the run itself -------------------------------------------------------------------------------------------
    def _check_coverage(self) -> None:
        if self.cfg.fail_on_uncovered:
            files, measures = model_report.uncovered(self)
            self.res.add("model:uncovered", "fail" if files or measures else "pass", files=files, measures=measures)
        if not self.compared:
            skipped = sum(bool(entry.skip) for entry in self.cfg.files.values())
            counts = {"mapped_files": len(self.cfg.files) - skipped, "skipped_files": skipped}
            self.res.add("model:coverage", "not_run", "", reason="nothing_compared", **{k: n for k, n in counts.items() if n})
            return
        self.res.add("model:coverage", "pass", gold_files=len(self.compared))
        empty = [column for tally in self.compared.values() if not tally.entry.allow_empty
                 for column in tally.without_values()]
        if empty:
            self.res.add("model:values", "not_run", "", reason="no_values_compared", columns=empty[:50])
        else:
            self.res.add("model:values", "pass")
        unknown = {name: values for name, values in self.values.items() if name in self.compared and not values.complete()}
        if unknown:
            self.res.add("model:cases", "not_run", "", reason="values_not_known", message=model_report.values_not_known(unknown))

    def _check_unchanged(self) -> None:
        inputs = self.res.inputs["check_model"]
        try:
            same = (model_facts.digest(model_facts.model_files(self.cfg.model, self.output)) == inputs["model_sha256"]
                    and model_facts.digest(self._read_gold()) == inputs["gold_sha256"])
        except (OSError, StageError):
            same = False
        if same:
            self.res.add("model:unchanged", "pass", model_files=len(self.files), gold_files=len(self.gold_bytes))
        else:
            self.res.add("model:unchanged", "fail", "", reason="files_changed_during_the_run")


# ---- command line -------------------------------------------------------------------------------------------------
def output_folder(args) -> Path:
    if args.out:
        return Path(args.out)
    return (Path(args.config).resolve().parent if args.config else Path.cwd()) / ".sxc"


def _output_in_model(out: Path) -> Path:
    """What to leave out when the output folder lies in the model folder: all of it when sxc made it (ensure_out), and
    otherwise only this stage's own folder, because the rest can be part of the model."""
    try:
        made_by_sxc = (out / ".gitignore").read_bytes().strip() == b"*"
    except OSError:
        made_by_sxc = False
    return out if made_by_sxc else out / STAGE


def _is_own(folder: Path) -> bool:
    """Whether this stage made the folder. Only then may it replace or remove its files there."""
    return not _is_linked(folder) and not _is_linked(folder / MARKER) and (folder / MARKER).is_file()


def _check_output(out: Path, cfg: ModelConfig, config: Path) -> None:
    """Refuse an output folder in which this run could touch a file that the stage did not make."""
    folder, label = out / STAGE, f"--out {out.resolve().name}"
    for path in (out, folder):
        if _is_linked(path):
            raise StageError(f"--out {path.name}: is a symbolic link; choose a real folder", EXIT_CONFIG)
        if path.exists() and not path.is_dir():
            raise StageError(f"--out {path.name}: is a file; choose a folder", EXIT_CONFIG)
    for name, used in (("model", cfg.model), ("gold SQL", cfg.gold), ("mapping", config)):
        if used is None:
            continue
        place = used.resolve()
        if out.resolve() == place:
            raise StageError(f"{label}: is the folder of the {name} itself; choose another folder", EXIT_CONFIG)
        if folder.resolve() in (place, *place.parents):
            raise StageError(f"{label}: this stage writes to its folder {STAGE}, which holds the {name}; choose another "
                             "folder", EXIT_CONFIG)
    if folder.exists() and any(folder.iterdir()) and not _is_own(folder):
        raise StageError(f"{label}: its folder {STAGE} was not made by this stage and stays as it is; choose another "
                         "folder", EXIT_CONFIG)


def _prepare_output(out: Path, ensure_out) -> Path:
    """Remove the previous answer, so that no earlier verdict outlives this run, and the copy that a stopped run left
    behind. Returns a new empty folder for the copy of the model."""
    ensure_out(out)
    folder = out / STAGE
    folder.mkdir(exist_ok=True)
    marker, left = folder / MARKER, []
    if marker.is_file():
        for name in marker.read_text(encoding="utf-8", errors="replace").split():
            if _COPY_NAME.fullmatch(name) and not _is_linked(folder / name):
                shutil.rmtree(folder / name, ignore_errors=True)
                left += [name] if (folder / name).exists() else []
    name = f"run-{secrets.token_hex(6)}"
    marker.write_text("\n".join([*left, name, ""]), encoding="utf-8", newline="\n")
    discard(out, STAGE)
    for old in ("summary.md", "server.log"):
        (folder / old).unlink(missing_ok=True)
    (folder / name).mkdir()
    return folder / name


def discard_previous(out: Path | None, **protected) -> None:
    """An earlier verdict must not outlive a refused run. A folder that this stage did not make is left alone."""
    if out and _is_own(out / STAGE) and discard_own_verdict(out, STAGE, **protected):
        (out / STAGE / "summary.md").unlink(missing_ok=True)


def cli(args, ensure_out, crash_note) -> int:
    """Run the stage for parsed arguments; writes result.json and summary.md and returns the exit code."""
    out, res, code, copy, run = output_folder(args), Result(STAGE), None, None, None
    config_file = Path(args.config or DEFAULT_CONFIG)
    sql_audit = bool(getattr(args, "sql_audit", False))
    sarif_arg = getattr(args, "sarif", None)
    cfg = None
    try:
        if sarif_arg and not sql_audit:
            raise StageError("--sarif requires --sql-audit", EXIT_CONFIG)
        cfg = configuration(args)
        _check_output(out, cfg, config_file)
        if sarif_arg:
            pre_dirs = [p for p in (cfg.model, cfg.gold, out, out / STAGE) if p is not None]
            sql_intent_guard.validate_sarif_target(Path(sarif_arg), forbidden=[config_file], forbidden_dirs=pre_dirs)
        copy = _prepare_output(out, ensure_out)
        run = Run(cfg, copy, res, args.structure_only, config_file if args.init else None, sql_audit=sql_audit)
        if args.fail_on_uncovered:
            res.inputs["check_model"]["fail_on_uncovered"] = True
        if config_file.is_file():
            res.inputs["check_model"]["config_sha256"] = hashlib.sha256(config_file.read_bytes()).hexdigest()
        stops.run(STAGE, args, run.check)
    except StageError as e:
        if getattr(e, "detail", {}).get("reason") == "connection_lost":   # the checks around it say nothing about the model
            res.checks.clear()
            res.not_proven.clear()
        res.add("stage", "error", "", message=str(e), **getattr(e, "detail", {}))
        code = e.exit_code
    except KeyboardInterrupt:
        res.add("stage", "error", "", reason="interrupted")
        code = EXIT_FAIL
    except Exception as e:  # noqa: BLE001 - the message can quote row values: keep the type and the SQLSTATE only
        res.add("stage", "error", "", exception=type(e).__name__, sqlstate=model_facts.pg_error(e).get("sqlstate", ""))
        crash_note(e)
        code = EXIT_FAIL
    path = None
    if copy:
        shutil.rmtree(copy, ignore_errors=True)
        res.next_safe_action = model_report.first_step(res)
        path = res.write(out)
        (out / STAGE / "summary.md").write_text(model_report.summary(res), encoding="utf-8", newline="\n")
        if sarif_arg and run is not None and cfg is not None and code is None:
            forbidden = [
                out / STAGE / "result.json",
                out / STAGE / "summary.md",
                out / STAGE / MARKER,
                out / STAGE / "server.log",
                out / ".gitignore",
                *run.gold.values(),
                *(cfg.model / rel for rel in run.files),
            ]
            if config_file.exists():
                forbidden.append(config_file)
            forbidden_dirs = [p for p in (cfg.model, cfg.gold, out, out / STAGE) if p is not None]
            try:
                sql_intent_guard.write_sarif(
                    Path(sarif_arg),
                    run.sarif_findings,
                    tool_version=VERSION,
                    forbidden=forbidden,
                    forbidden_dirs=forbidden_dirs,
                )
            except (StageError, OSError) as e:
                err = e if isinstance(e, StageError) else StageError("--sarif: could not write SARIF output file", EXIT_CONFIG)
                res.add("stage", "error", "", message=str(err))
                res.next_safe_action = model_report.first_step(res)
                path = res.write(out)
                (out / STAGE / "summary.md").write_text(model_report.summary(res), encoding="utf-8", newline="\n")
                code = err.exit_code
    else:
        discard_previous(out)
    model_report.show(res, path, args.quiet, failed_early=code is not None)
    return res.exit_code() if code is None else code
