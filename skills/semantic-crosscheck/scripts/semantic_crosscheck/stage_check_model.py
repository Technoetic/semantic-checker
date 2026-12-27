"""Stage check-model: a Cube model that already exists, checked against PostgreSQL and against gold SQL.

It needs a folder with a model and, for the comparison, a folder with gold SQL and cube-check.toml (model_config.py).
No crosscheck.toml, hierarchy or ontology is involved, nothing is written to the database, and the model and gold files
are only read. docs/check-model.md describes the checks and what a pass does not prove; model_report.py writes the output.
"""

import hashlib
import math
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

from . import cube_run, db, model_compare, model_config, model_draft, model_facts, model_report, provenance
from .compare import expected_errors
from .model_config import DEFAULT_CONFIG, GoldFile, Members, ModelConfig, refuse
from .result import EXIT_CONFIG, EXIT_ENV, EXIT_FAIL, Result, StageError, _is_linked, discard, discard_own_verdict

STAGE = "check-model"
CUBE_VERSION = "1.8.47"
STARTUP_TIMEOUT_S = 120
OLDEST_SERVER = 130000
CUBE_ROW_LIMIT = 50000                      # Cube refuses a larger limit unless its environment raises it
MAX_RESPONSE_BYTES = 128 * 1024 * 1024


# ---- what is checked ----------------------------------------------------------------------------------------------
def configuration(args) -> ModelConfig:
    """The mapping file (--config, or ./cube-check.toml when it is there) with --model and --gold on top. With --init
    this file is the one to write, so it must not exist."""
    path = Path(args.config or DEFAULT_CONFIG)
    if args.init and args.structure_only:
        raise StageError("--init and --structure-only: give only one of them (--init checks the structure too)", EXIT_CONFIG)
    if args.init and (path.exists() or not args.model or not args.gold):
        raise StageError(f"--init: {path.name} exists already and is not overwritten; move it away or give another --config"
                         if path.exists() else "--init: needs --model FOLDER and --gold FOLDER", EXIT_CONFIG)
    if args.config and not args.init and not path.is_file():
        raise StageError(f"--config {path.name}: no such file (check the path; nothing was run)", EXIT_CONFIG)
    cfg = model_config.load(path) if path.is_file() else ModelConfig()
    cfg.model = Path(args.model) if args.model else cfg.model
    cfg.gold = Path(args.gold) if args.gold else cfg.gold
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


class Run:
    """One run of the stage. check() fills `res`; the attributes below it are what the report of the coverage needs."""

    def __init__(self, cfg: ModelConfig, out: Path, res: Result, structure_only: bool, draft: Path | None = None):
        self.cfg, self.out, self.res, self.structure_only, self.draft = cfg, out, res, structure_only, draft
        self.folder = out / STAGE / "run"
        self.gold = gold_files(cfg)
        self.files = model_facts.model_files(cfg.model, out)
        self.extra_env = model_environment(cfg)
        self.runner = runner_config(cfg)
        self.compared: dict[str, model_compare.Tally] = {}
        self.unmapped: dict[str, list[str]] = {}
        self.from_model: list[str] = []
        self.python_files = 0
        self.gold_bytes = self._read_gold()
        res.inputs = {"check_model": {
            "model_sha256": model_facts.digest(self.files), "gold_sha256": model_facts.digest(self.gold_bytes),
            "engine_sha256": provenance.engine_fingerprint()}}

    def _read_gold(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.gold.values()}

    def usable(self, name: str) -> bool:
        """Whether a member or a cube reads the default data source, the only one that is checked."""
        if "." in name:
            name = self.members.origin(name)
        return self.members.cubes[name.split(".")[0]]["data_source"] == "default"

    def check(self) -> None:
        self.python_files = model_facts.copy_model(self.files, self.folder)
        self.conn = db.connect(self.cfg.dsn_env, require_pg17=False)
        try:
            self._check_server()
            self.facts = model_facts.read_facts(self.runner, self.folder, self.extra_env)
            if "compile_error" in self.facts:
                self.res.add("model:compile", "fail", "", cube=self.facts["compile_error"])
            else:
                self._check_compiled()
        finally:
            self.conn.close()
        self._check_unchanged()

    def _check_server(self) -> None:
        version = db.server_version_num(self.conn)
        if version < OLDEST_SERVER:
            raise StageError(f"PostgreSQL 13 or later is required (server_version_num {version})", EXIT_ENV)
        self.server = version // 10000
        self.server_zone = db.scalar(self.conn, "SHOW TimeZone")
        zone = self.cfg.timezone
        if zone != "UTC" and not self.conn.run("SELECT 1 FROM pg_timezone_names WHERE name = :zone", zone=zone):
            refuse(f"{self.cfg.label} [model] timezone", f"PostgreSQL knows no time zone {zone}")

    def _check_compiled(self) -> None:
        cfg, res, facts = self.cfg, self.res, self.facts
        self.members = Members(facts)
        model_config.resolve(cfg, self.members)
        statements = {} if self.structure_only else self._statements()
        views = sum(cube["view"] for cube in facts["cubes"])
        res.add("model:compile", "pass", cubes=len(facts["cubes"]) - views, views=views)
        timeout = cfg.statement_timeout_ms
        model_facts.check_members(res, self.conn, facts, self.usable)
        self.without_key = model_facts.check_keys(res, self.conn, timeout, facts)
        self.empty_joins = model_facts.check_joins(res, self.conn, timeout, facts, self.usable)
        if statements:
            self._compare(statements)
        if self.draft:
            ready = model_draft.write(self.draft, cfg.model, cfg.gold, self.gold, self.conn, self.members, self.usable)
            res.add("model:coverage", "not_run", "", reason="nothing_compared", draft=self.draft.name,
                    gold_files=len(self.gold), entries_that_can_run=ready)
        elif not self.structure_only:
            self._check_coverage()
        res.not_proven += model_report.not_proven(self)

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
        with cube_run.serve(self.runner, self.folder, self.out / STAGE / "server.log", entry=model_facts.SCRIPT,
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
            cubes = model_compare.cubes_of(entry, self.members)
            detail["joins"] = [f"{join['from']}.{join['to']}" for join in self.facts["joins"]
                               if join["from"] in cubes and join["to"] in cubes]
            detail["joins_without_rows"] = [join for join in detail["joins"] if join in self.empty_joins]
            detail["differences"] = model_compare.describe(tally, self.members, self._place, detail["joins"])
        if problem:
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
            return sql.rows(self.conn, self.cfg.statement_timeout_ms, case)

        try:
            cases = self._cases(entry, sql)
        except errors as e:
            return {"side": "cube", "parameter_values": "failed", **model_compare.cube_error(self.client, e)}
        for number, case in enumerate(cases, 1):
            query = model_compare.cube_query(self.cfg.label, entry, case, self.cfg.timezone, self.cfg.max_rows)
            try:
                gold = gold_rows(case)
            except errors as e:
                return {"side": "gold", "case": number, **model_facts.pg_error(e)}
            try:
                cube = model_compare.ask_cube(self.client, query)
                rows = model_compare.canonical_case(entry, self.members, gold, cube, tz)
            except errors as e:
                return {"side": "cube", "case": number, **model_compare.cube_error(self.client, e)}
            tally.add(case, *rows)
        if tally.first_failed:
            case, before = tally.first_failed
            try:
                now, _ = model_compare.canonical_case(entry, self.members, gold_rows(case), [], tz)
            except errors as e:
                return {"side": "gold", **model_facts.pg_error(e)}
            if model_compare.unordered(now) != model_compare.unordered(before):
                return {"reason": "data_changed"}
        return None

    def _cases(self, entry: GoldFile, sql: model_compare.GoldSql) -> list[dict]:
        """The parameter sets of a file; without `cases` the values of its parameter are asked from the model."""
        origin = model_compare.model_values_of(entry, sql)
        if not origin:
            return entry.cases or [{}]
        parameter, member = origin
        rows = model_compare.ask_cube(self.client, {"dimensions": [member], "order": {member: "asc"},
                                                    "timezone": self.cfg.timezone, "limit": self.cfg.max_rows})
        values = {model_compare.as_text(row[member]) for row in rows if row.get(member) is not None}
        chosen = model_compare.sample(sorted(values), self.cfg.max_cases)
        self.from_model.append(f"{entry.name} (:{parameter}, {len(chosen)} of {len(values)} values of {member})")
        return [{parameter: value} for value in chosen]

    def _place(self, member: str) -> str:
        """File and line of the definition behind a mapped member."""
        origin = self.members.origin(member)
        cube = self.members.cubes[origin.split(".")[0]]
        return model_facts.place(self.files, cube["file"], origin, self.members.by_name[member]["kind"])

    # ---- the run itself -------------------------------------------------------------------------------------------
    def _check_coverage(self) -> None:
        if not self.compared:
            self.res.add("model:coverage", "not_run", "", reason="nothing_compared")
            return
        self.res.add("model:coverage", "pass", gold_files=len(self.compared))
        empty = [column for tally in self.compared.values() if not tally.entry.allow_empty
                 for column in tally.without_values()]
        if empty:
            self.res.add("model:values", "not_run", "", reason="no_values_compared", columns=empty[:50])
        else:
            self.res.add("model:values", "pass")

    def _check_unchanged(self) -> None:
        inputs = self.res.inputs["check_model"]
        try:
            same = (model_facts.digest(model_facts.model_files(self.cfg.model, self.out)) == inputs["model_sha256"]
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


def _prepare_output(out: Path, cfg: ModelConfig, ensure_out) -> None:
    """Remove the previous answer and copy, so that no earlier verdict outlives this run."""
    for path in (out, out / STAGE, out / STAGE / "run"):
        if _is_linked(path):
            raise StageError(f"--out {path.name}: is a symbolic link; choose a real folder", EXIT_CONFIG)
    if any(folder is not None and out.resolve() == folder.resolve() for folder in (cfg.model, cfg.gold)):
        raise StageError("--out: is the model or the gold folder itself; choose another folder", EXIT_CONFIG)
    ensure_out(out)
    discard(out, STAGE)
    for name in ("summary.md", "server.log"):
        (out / STAGE / name).unlink(missing_ok=True)
    shutil.rmtree(out / STAGE / "run", ignore_errors=True)
    (out / STAGE / "run").mkdir(parents=True)


def cli(args, ensure_out, crash_note) -> int:
    """Run the stage for parsed arguments; writes result.json and summary.md and returns the exit code."""
    out, res, code, prepared = output_folder(args), Result(STAGE), None, False
    try:
        cfg = configuration(args)
        _prepare_output(out, cfg, ensure_out)
        prepared = True
        run = Run(cfg, out, res, args.structure_only, Path(args.config or DEFAULT_CONFIG) if args.init else None)
        config_file = Path(args.config or DEFAULT_CONFIG)
        if config_file.is_file():
            res.inputs["check_model"]["config_sha256"] = hashlib.sha256(config_file.read_bytes()).hexdigest()
        run.check()
    except StageError as e:
        res.add("stage", "error", "", message=str(e))
        code = e.exit_code
    except KeyboardInterrupt:
        res.add("stage", "error", "", reason="interrupted")
        code = EXIT_FAIL
    except Exception as e:  # noqa: BLE001 - the message can quote row values: keep the type and the SQLSTATE only
        res.add("stage", "error", "", exception=type(e).__name__, sqlstate=model_facts.pg_error(e).get("sqlstate", ""))
        crash_note(e)
        code = EXIT_FAIL
    path = None
    if prepared:
        shutil.rmtree(out / STAGE / "run", ignore_errors=True)
        res.next_safe_action = model_report.first_step(res)
        path = res.write(out)
        (out / STAGE / "summary.md").write_text(model_report.summary(res), encoding="utf-8", newline="\n")
    elif discard_own_verdict(out, STAGE):            # an earlier verdict must not outlive a refused configuration
        (out / STAGE / "summary.md").unlink(missing_ok=True)
    model_report.show(res, path, args.quiet, failed_early=code is not None)
    return res.exit_code() if code is None else code
