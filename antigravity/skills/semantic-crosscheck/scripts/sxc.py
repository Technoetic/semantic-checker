#!/usr/bin/env python3
"""semantic-crosscheck command line.

    python sxc.py <stage> [--config crosscheck.toml] [--out DIR] [options]

Stages: doctor, demo, build, reason, cube, verify, report, cube-install.
This file runs these eight, the pipeline, and it decides their verdicts and exit codes. Every other stage, --help and
--version stand in semantic_crosscheck/optional_stages.py. A stage of the pipeline never loads that module, so a new
option or text there leaves the stored results of the pipeline valid (semantic_crosscheck/engine_files.py).
Each stage writes <out>/<stage>/result.json (counts and check ids only, never row values) and exits with
0 pass, 1 a check failed or could not run, 2 configuration or usage error, 3 environment missing.

- --config names the configuration. Given explicitly, it must exist (a typo must not turn a check off); without it,
  ./crosscheck.toml is used, and only doctor and cube-install may run without one.
- The stage's previous result.json is removed before the stage runs, so an interrupted or killed run cannot leave an
  earlier verdict for report to trust. A new output directory gets a .gitignore of `*`: results, generated files and
  logs belong to the local run, not to the user's repository.
- An unexpected exception is reported by type and location only: exception messages (database errors in particular)
  can quote row values. SXC_DEBUG=1 prints the full traceback for local debugging.
"""

import sys

if sys.version_info < (3, 11):   # checked before importing the package, which needs tomllib (Python 3.11)
    sys.stderr.write(f"semantic-crosscheck needs Python 3.11 or newer (this is {sys.version_info[0]}.{sys.version_info[1]}): "
                     "run sxc.py with a newer python\n")
    sys.exit(3)

import argparse  # noqa: E402
import hashlib  # noqa: E402
import importlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from semantic_crosscheck import VERSION, config, console, mutation_coverage, origin, provenance  # noqa: E402
from semantic_crosscheck.result import (  # noqa: E402
    EXIT_CONFIG, EXIT_FAIL, Result, StageError, _protected_resolved_set,
    _real_existing_dir, argv_option, discard, discard_own_report,
    discard_own_verdict, inputs_fingerprint,
)
from semantic_crosscheck import stops  # noqa: E402

_UNRESOLVED = object()

PIPELINE = {
    "doctor": "doctor",
    "demo": "stage_demo",
    "build": "stage_build",
    "reason": "stage_reason",
    "cube": "stage_cube",
    "verify": "stage_verify",
    "report": "report",
    "cube-install": "cube_install",
}
WITHOUT_CONFIG = {"doctor", "cube-install"}   # the others refuse to run without a configuration
DEFAULT_CONFIG = "crosscheck.toml"


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def base_parser(kind=argparse.ArgumentParser, **settings):
    """The command line with the stages of the pipeline: (parser, its stages, the options of every stage, those and
    --universe). optional_stages.parser() adds the other stages; `settings` go to the parser itself."""
    p = kind(prog="sxc.py", description="Cross-check a PostgreSQL 17 closure, SHACL rules, OWL reasoning and a Cube semantic layer.",
             **settings)
    p.add_argument("--version", action="version", version=f"semantic-crosscheck {VERSION}")
    fixed = argparse.ArgumentParser(add_help=False)   # the stages that have no [universes.<id>] selection
    fixed.add_argument("--config", default=None, help="path to crosscheck.toml; it must exist when given (default: "
                                                       "./crosscheck.toml, optional for doctor and cube-install; "
                                                       "standalone synthetic stages reject --config)")
    fixed.add_argument("--out", default=None, help="output directory (default: .sxc next to the config)")
    fixed.add_argument("--quiet", action="store_true", help="print only the summary line")
    common = argparse.ArgumentParser(add_help=False, parents=[fixed])
    common.add_argument("--universe", default=None, metavar="ID",
                        help="run this stage for one configured [universes.<id>] selection (ASTRA delta universe: "
                             "applies inherited option overrides and records inputs.universe); needs a configuration")
    sub = p.add_subparsers(dest="stage", required=True, metavar="stage")

    s = sub.add_parser("doctor", parents=[common], help="check Python, PostgreSQL 17, role privileges and optional components")
    s.add_argument("--require", type=_csv, default=["core"], help="components that must be ready: core,reason,cube (default: core)")
    s.add_argument("--maturity", action="store_true",
                   help="also report the diagnostic stage maturity registry (stable/beta/experimental)")
    s.add_argument("--coverage", action="store_true",
                   help="include read-only platform/CI verification coverage matrix and Cube install near-miss diagnostics")

    s = sub.add_parser("demo", parents=[common], help="load the synthetic demo data with the loader role")
    s.add_argument("--variant", choices=["clean", "dirty"], default="clean")
    s.add_argument("--seed", type=int, default=20261013)
    s.add_argument("--scale", type=int, default=1)

    s = sub.add_parser("build", parents=[common], help="shape violation views and hierarchy closures in the output schema")
    s.add_argument("--hierarchy", default="", help="build only this hierarchy")
    s.add_argument("--clean", nargs="?", const="all", default="", choices=["all", "views"],
                   help="build nothing: drop the views and tables that earlier builds left in the output schema, for example "
                        "before ALTER TABLE on a source table (--clean=views: only the views; objects without the mark of "
                        "build stay; exits 1, because nothing is checked)")

    s = sub.add_parser("reason", parents=[common], help="SHACL (pySHACL) and OWL (HermiT) cross-checks against SQL")
    s.add_argument("--only", type=_csv, default=["shacl", "owl"], help="shacl,owl (default: both)")
    s.add_argument("--shacl-gold", action="store_true",
                   help="also validate each SHACL value group a second time with OWL-RL inference and compare the "
                        "two runs shape by shape (shacl:gold:<shape>); a disagreement never changes a shacl verdict")
    s.add_argument("--elk", action="store_true",
                   help="also classify an OWL 2 EL ontology with ELK and report its inferred subsumptions (owl:elk); "
                        "a DL ontology leaves only a not_proven line, and ELK never changes a HermiT verdict")
    s.add_argument("--oops", action="store_true",
                   help="also scan the generated ontology with the OOPS! service (oops:<code>); the ontology is "
                        "uploaded, and a scan that cannot run leaves oops:scan not_run")
    s.add_argument("--astrea", action="store_true",
                   help="also validate the Astrea-derived shapes (astrea.py) with pySHACL and compare them with the "
                        "SQL definitions (shacl:astrea:<id>); a disagreement never changes a shacl verdict")
    s.add_argument("--jena", action="store_true",
                   help="also validate each SHACL value group with Apache Jena and compare its report with "
                        "pySHACL's (shacl:jena:<group>); Jena unavailable leaves the group not_run")
    s.add_argument("--jena-home", default=None, metavar="DIR",
                   help="Apache Jena distribution directory (default: SXC_JENA_HOME); its lib/ must contain a "
                        "jena-shacl-*.jar")
    s.add_argument("--subset-acceptance", action="store_true",
                   help="with --jena: also check that pySHACL's accepted set is a subset of Jena's accepted set "
                        "(reason:subset:jena:<group>); reference-only acceptance is disclosed, not a failure")
    s.add_argument("--owlrl", action="store_true",
                   help="also close an OWL 2 RL ontology with owlrl and compare its inferred node-class typings "
                        "with the asserted subclass typings (owl:owlrl); a DL or EL ontology leaves only a "
                        "not_proven line, and owlrl never changes a HermiT verdict")
    s.add_argument("--synthetic-witnesses", action="store_true", help="also exercise configured OWL definitions on small synthetic graphs; "
                                                                         "does not remove real-data coverage limitations")
    s.add_argument("--explain-inconsistency", action="store_true", help="after an OWL inconsistency, run bounded same-HermiT axiom localization")
    s.add_argument("--explain-max-axioms", type=int, default=128, help="maximum diagnostic axiom groups (default: 128)")
    s.add_argument("--explain-max-checks", type=int, default=64, help="maximum explanation subset checks (default: 64)")
    s.add_argument("--explain-timeout-ms", type=int, default=10000, help="total explanation process deadline in milliseconds (default: 10000)")
    s.add_argument("--explain-max-explanations", type=int, default=1,
                   help="maximum verified generated-group explanations; 1 disables enumeration (default: 1)")
    s.add_argument("--explain-max-search-nodes", type=int, default=256,
                   help="maximum admitted alternative-explanation search nodes (default: 256)")

    sub.add_parser("cube", parents=[common], help="generate the Cube model, start Cube and check its metadata")

    s = sub.add_parser("verify", parents=[common], help="V1 strict compare, V2 strata sweep, V3 query shapes, V4 mutation tests")
    s.add_argument("--only", type=_csv, default=["v1", "v2", "v3", "v4"], help="subset of v1,v2,v3,v4 (default: all)")
    s.add_argument("--gold", action="append", default=[], help="limit to this gold query id (repeatable)")
    s.add_argument("--require-gold-observation", action="store_true",
                   help="caller-enforced override: force verify.gold_observation = 'require' regardless of crosscheck.toml")
    s.add_argument("--check-deployed", action="store_true",
                   help="caller-enforced override: force verify.gold_lineage.check_deployed = true regardless of crosscheck.toml; fails with config error if [verify.gold_lineage] is absent")
    s.add_argument("--challenge", default=None, metavar="FILE",
                   help="opt-in challenge.toml FILE: its sha256 must match [challenge] sha256 before verify starts, and "
                        "verify adds challenge:sources and challenge:statement checks")

    s = sub.add_parser("report", parents=[common], help="summarise every stage result into report.md and report.json")
    s.add_argument("--require-doctor", action="store_true",
                   help="require a current passing doctor result recorded for this configuration")
    s.add_argument("--permitted-assumptions", default=None, metavar="LIST",
                   help="opt-in closed allowlist of permitted report assumption codes (comma-separated, or 'none')")
    s.add_argument("--epistemic-audit", action="store_true",
                   help="opt-in self-auditing wiring completeness, composite verdict basis, and 3-way discrepancy triage")
    s.add_argument("--spec-lock", default=None, metavar="FILE",
                   help="opt-in specification lock FILE checked against --config before granting PASS")
    s.add_argument("--failure-attribution", action="store_true",
                   help="opt-in failure attribution block separating parse/execution errors, procedure omissions, "
                        "substantive disagreements and undetermined outcomes")
    s.add_argument("--blast-radius", default=None, metavar="OLD_TOML",
                   help="opt-in blast-radius report: diff OLD_TOML against --config and list affected stages, "
                        "check ids and gold ids (impact:config)")
    s.add_argument("--guardrail-check", default=None, metavar="FILE",
                   help="opt-in guardrail receipt FILE: verify the commit, receipt and current stage results agree "
                        "(guardrail:receipt)")
    s.add_argument("--pair-check", action="store_true",
                   help="opt-in: attach the paired artifact source_id summary (pair:source_binding) to report.json")
    s.add_argument("--challenge-check", default=None, metavar="FILE",
                   help="opt-in challenge result.json FILE: attach its challenge:statement/assumptions/dependencies/"
                        "manifest/sources summary (challenge:summary) to report.json")

    s = sub.add_parser("cube-install", parents=[common], help="install the pinned Cube adapter (npm ci --ignore-scripts + SHA-256-pinned native module)")
    s.add_argument("--home", default="", metavar="DIR", help="install directory (default: per-user cache, or SXC_CUBE_HOME); the other "
                                              "stages then need SXC_CUBE_HOME set to it")
    s.add_argument("--native-file", default="", metavar="PATH", help="use this already downloaded native tarball (still SHA-256 verified)")
    s.add_argument("--force", action="store_true", help="reinstall even when already installed")

    return p, sub, fixed, common


def _optional():
    """Every other stage, --help and --version. Only what is no stage of the pipeline may load this module."""
    from semantic_crosscheck import optional_stages
    return optional_stages


def __getattr__(name):
    """What stands in optional_stages.py can also be read here: STAGES (all stages), parser() (the complete command
    line), NEEDS_CONFIG and so on. Tests and tools use it."""
    if name.startswith("__"):
        raise AttributeError(name)
    return getattr(_optional(), name)


def configuration(given: str | None, *, needed: bool) -> Path | None:
    """The configuration to load: an explicit --config must exist; otherwise ./crosscheck.toml, which only a stage that
    does not need one may run without."""
    if given is not None:
        p = Path(given)
        if not p.is_file():
            raise StageError(f"--config {p.name}: no such file (check the path; nothing was run)", EXIT_CONFIG)
        return p
    p = Path(DEFAULT_CONFIG)
    if p.is_file():
        return p
    if needed:
        raise StageError(f"no {DEFAULT_CONFIG} in the current directory: pass --config PATH", EXIT_CONFIG)
    return None


def no_universe(args, cfg_file) -> None:
    if cfg_file is None and getattr(args, "universe", None):
        raise StageError("--universe selects a [universes.<id>] table of crosscheck.toml, and there is no "
                         "configuration here: pass --config PATH or leave --universe out", EXIT_CONFIG)


def recorded_inputs(cfg, cfg_file, before, args, **scope):
    """(configuration, inputs of the result). The fingerprint is taken before the stage runs: an edit during the run then
    leaves the result recorded with the old inputs, so report sees it as stale instead of certifying files the stage
    never read. `before` is the SHA-256 of the file that was parsed; `scope` goes to inputs_fingerprint."""
    inputs = inputs_fingerprint(cfg, **scope)
    if inputs.get("config_sha256") != before:
        raise StageError(f"{cfg_file.name} changed while the stage was starting; rerun it", EXIT_CONFIG)
    if getattr(args, "universe", None):
        cfg, inputs["universe"] = config.with_universe(cfg, args.universe)
    return cfg, inputs


def ensure_out(out: Path) -> None:
    """Create the output directory; a new one gets a .gitignore of `*` (a debug server.log can quote row values)."""
    if not out.exists():
        out.mkdir(parents=True)
        (out / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")


def _write(res: Result, out: Path | None) -> Path | None:
    if out is None:
        return None
    ensure_out(out)
    return res.write(out)


BRIEF = 300   # characters of a check's single values in its console line


def _summary(res: Result, path, quiet: bool) -> str:
    """The console text of a result; `path` is its result.json, None when none was written. The texts of some optional
    stages are printed as they are, without the path tokens that expand() replaces, except the next step: it can hold a
    command."""
    literal = (getattr(res, '_suppress_paths', False)
               or (res.stage.replace("_", "-") not in PIPELINE and _optional().literal(res)))
    counts = {s: 0 for s in ("pass", "fail", "error", "not_run")}
    for c in res.checks:
        counts[c.status] += 1
    lines = [f"[sxc {res.stage}] {res.status.upper()}  checks: " + ", ".join(f"{n} {s}" for s, n in counts.items())
             + (f"  -> {path}" if path else "")]
    if not quiet:
        lines += [console.check_line(c.status.upper(), c, BRIEF) for c in res.checks if c.status != "pass"]
        lines += [console.check_line("WARN", c, BRIEF) for c in res.checks if console.is_warning(c.status, c.detail)]
        lines += [console.warning_line(w) for w in getattr(res, "_warnings", ())]
        for n in res.not_proven:
            lines.append(f"  NOT PROVEN  {n}")
        for n in getattr(res, "_evidence_lines", ()):
            lines.append(f"  EVIDENCE  {n}")
        lines += [f"  {n}" for n in getattr(res, "_note_lines", ())]
        coverage = getattr(res, "coverage", None)
        if isinstance(coverage, dict):
            from semantic_crosscheck import coverage_matrix
            lines.append(coverage_matrix.format_coverage_summary(coverage))
        if res.next_safe_action:
            lines.append(f"  next: {expand(res.next_safe_action) if literal else res.next_safe_action}")
    text = "\n".join(lines)
    return text if literal else expand(text)


PLUGIN_ROOT, expand = console.PLUGIN_ROOT, console.expand


def _absolute_out(argv) -> list[str]:
    """argv with the folder of --out as an absolute path without `..`, so that every stage works in the same folder: some
    refuse a path that holds `..`. --o and --ou are its short forms; argparse refuses them where they fit another option."""
    argv, follows = list(argv), False
    for i, token in enumerate(argv):
        if token == "--":
            break
        name, equals, value = token.partition("=")
        out = name in ("--o", "--ou", "--out")
        if out and value:
            argv[i] = f"{name}={os.path.abspath(value)}"
        elif follows and token and not token.startswith("-"):
            argv[i] = os.path.abspath(token)
        follows = out and not equals
    return argv


def _db_error_code(e: BaseException) -> str:
    """SQLSTATE of a pg8000 error without its message (messages can quote row values)."""
    arg = e.args[0] if e.args else None
    return arg.get("C", "") if isinstance(arg, dict) else ""


def _crash_note(e: BaseException) -> None:
    if os.environ.get("SXC_DEBUG") == "1":
        traceback.print_exception(e)
        return
    frames = traceback.extract_tb(e.__traceback__)
    where = f" in {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    print(f"[sxc] unexpected {type(e).__name__}{where}; set SXC_DEBUG=1 to print the traceback (its messages can "
          "quote row values: keep it local)", file=sys.stderr)


def discard_report_files(out: Path | None) -> None:
    """report.md and report.json of an earlier report: a report run that fails (even before the configuration is
    found) must not leave an earlier verdict behind."""
    if out is not None:
        for name in ("report.md", "report.json"):
            (out / name).unlink(missing_ok=True)


def _report_safe_out(out, cfg):
    if out is None:
        return None
    try:
        from semantic_crosscheck import contract_evidence
        contract_evidence.preflight(cfg, out)
        return out
    except Exception:
        return None


def _report_write(res, out, cfg):
    """Carry selected-input capture through the final CLI Result publication."""
    if out is None:
        return None
    from semantic_crosscheck import contract_evidence
    safe = _report_safe_out(out, cfg)
    evidence = getattr(res, '_contract_evidence', None)
    outputs = list(getattr(res, '_contract_report_outputs', ()))
    try:
        if safe is None:
            raise ValueError()
        if evidence is not None and evidence.refresh().invalidated:
            raise ValueError()
        target = _write(res, safe)
        if evidence is not None:
            published = contract_evidence.capture_outputs((target,))[0]
            expected = json.dumps(res.to_dict(), ensure_ascii=False, indent=1).encode('utf-8')
            if published.raw != expected:
                raise ValueError()
            outputs.append(published)
            if evidence.refresh().invalidated:
                raise ValueError()
        return target
    except Exception:
        # Current selection drift may turn an output into an input. Recheck
        # before removing only this run's unchanged artifacts.
        if _report_safe_out(out, cfg) is not None:
            contract_evidence.remove_unchanged(outputs)
        res._suppress_paths = True
        res.add('report_publication', 'error', 'semantic_preflight', reason='protected_or_changed_output')
        res.next_safe_action = 'Review the selected files locally, rerun semantic-preflight, then rerun report.'
        return None



def refused_output(argv, command, *, takes_config=True):
    """(output directory, value of --config) of a command line that argparse refuses, read from argv; None for what
    cannot be told."""
    options = tuple(command._option_string_actions) if command.allow_abbrev else ()
    given = argv_option(argv, ("--config",), option_strings=options, unresolved=_UNRESOLVED)
    out = argv_option(argv, ("--out",), option_strings=options, unresolved=_UNRESOLVED)
    hint = given if isinstance(given, str) else None
    if out is _UNRESOLVED or (out is None and takes_config and given is _UNRESOLVED):
        return None, hint
    if isinstance(out, str):
        return Path(out), hint
    return (Path(hint).parent if takes_config and hint is not None else Path.cwd()) / ".sxc", hint


def discard_refused(stage, argv, cli) -> None:
    """The earlier result of a stage of the pipeline whose command line is refused must not stay behind."""
    out, hint = refused_output(argv, stops.command(cli, stage))
    if stage == "report":
        discard_own_report(out, protected_paths=argv, config_hint=hint)
    else:
        discard_own_verdict(out, stage.replace("-", "_"), protected_paths=argv, config_hint=hint)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):   # a pipe's encoding can lack a character of a path: print its code instead
        sys.stdout.reconfigure(errors="backslashreplace")
    argv = _absolute_out(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in PIPELINE:
        return _optional().main(argv)
    cli = base_parser()[0]
    try:
        args = cli.parse_args(argv)
    except SystemExit as exc:
        if exc.code:
            discard_refused(argv[0], argv, cli)
        raise
    return run(args, argv, cli)


def run(args, argv, cli) -> int:
    """One stage of the pipeline: its earlier result goes first, then the stage runs, then its result is written."""
    stage = args.stage
    result_name = stage.replace("-", "_")
    cfg = None
    report_cfg = report_cfg_sha = None
    hint = args.config or DEFAULT_CONFIG
    out = Path(args.out) if args.out else None
    cand_out = out if out is not None else (Path(args.config).parent if args.config else Path.cwd()) / ".sxc"
    try:
        if stage == "verify":
            # Verify's output is known even when configuration discovery fails.
            try:
                if out is not None or _real_existing_dir(cand_out):
                    mutation_coverage.discard_matrix(cand_out, hint)
            except StageError:
                discard_own_verdict(cand_out, result_name, protected_paths=argv, config_hint=hint)
                out = None  # An unsafe diagnostic alias must not redirect an error-result write.
                raise
        cfg_file = configuration(args.config, needed=stage not in WITHOUT_CONFIG)
        no_universe(args, cfg_file)
        if out is None:
            out = (cfg_file.resolve().parent if cfg_file else Path.cwd()) / ".sxc"
        if stage == 'report':
            # A selected input may itself be named report.json/result.json.
            # Verify all declared input/output aliases before ensure/cleanup.
            try:
                from semantic_crosscheck import contract_evidence
                protected_inputs = [cfg_file]
                if getattr(args, "spec_lock", None):
                    protected_inputs.append(Path(args.spec_lock))
                contract_evidence.protect_paths(tuple(protected_inputs), out)
                report_raw = cfg_file.read_bytes()
                report_cfg_sha = hashlib.sha256(report_raw).hexdigest()
                contract_evidence.preflight_configuration(report_raw, cfg_file, out)
            except Exception as error:
                discard_own_report(out, protected_paths=argv, config_hint=cfg_file)
                out = None
                linked = str(error) == contract_evidence.LINKED
                raise StageError(contract_evidence.LINKED if linked else contract_evidence.PROTECTED, EXIT_CONFIG) from None
            # Legacy parse/validation errors still clear old PASS summaries.
            # Explicit selections were protected above before that can happen.
            report_cfg = config.loads(report_raw, cfg_file)
            try:
                contract_evidence.preflight(report_cfg, out)
                if hashlib.sha256(cfg_file.read_bytes()).hexdigest() != report_cfg_sha:
                    raise StageError('report: configuration_changed', EXIT_CONFIG)
            except Exception:
                discard_own_report(out, protected_paths=argv, config_hint=cfg_file)
                out = None
                raise StageError(contract_evidence.PROTECTED, EXIT_CONFIG) from None
        ensure_out(out)
        if stage == "verify":
            # Clear before parsing TOML/fingerprinting, as well as in stage_verify.run.
            try:
                mutation_coverage.discard_matrix(out, cfg_file)
            except StageError:
                out = None
                raise
        if stage == "cube":              # the last result says which model files are the tool's own
            from semantic_crosscheck import stage_cube
            args._model_files = stage_cube.recorded_files(out)
        if stage == "cube":              # the last result says which model files are the tool's own
            from semantic_crosscheck import stage_cube
            args._model_files = stage_cube.recorded_files(out)
        discard(out, result_name)
        if stage == "report":
            discard_report_files(out)
        inputs = {}
        if cfg_file is not None:
            before = hashlib.sha256(cfg_file.read_bytes()).hexdigest()
            if stage == 'report':
                if before != report_cfg_sha:
                    out = None
                    raise StageError('report: configuration_changed', EXIT_CONFIG)
                cfg = report_cfg
            else:
                cfg = config.load(cfg_file)
            scope = {}
            if stage == "verify" and cfg.verify.gold_lineage is not None:
                from semantic_crosscheck import gold_lineage
                args._lineage_snapshot = scope["lineage_snapshot"] = gold_lineage.capture(cfg)
            cfg, inputs = recorded_inputs(cfg, cfg_file, before, args, **scope)
        if stage == "build" and args.clean:     # reads no source table, so no data revision is taken around it
            from semantic_crosscheck import stage_build
            res = stops.run("build --clean", args, stage_build.clean, cfg, args, out)
            res.inputs = inputs
            print(_summary(res, res.write(out), args.quiet))
            return res.exit_code()
        revision_start = provenance.begin(cfg, result_name)
        origin_start = origin.begin(cfg, result_name, out)
        mod = importlib.import_module(f"semantic_crosscheck.{PIPELINE[stage]}")
        res = stops.run(stage, args, mod.run, cfg, args, out)
        rules_sha = res.inputs.get("data_rules_sha256")      # build says which data rules its views are
        res.inputs = inputs
        if rules_sha is not None:
            res.inputs["data_rules_sha256"] = rules_sha
        res = provenance.finish(cfg, res, revision_start)
        res = origin.finish(cfg, res, origin_start, out)
    except StageError as e:
        if stage == "report":
            if out is None:
                discard_own_report(cand_out, protected_paths=argv, config_hint=hint)
            elif cfg is None and report_cfg is None:
                from semantic_crosscheck import contract_evidence
                try:
                    contract_evidence.protect_paths((Path(args.config),) if args.config else (), out)
                    protected_argv, _ = _protected_resolved_set(argv, args.config)
                    file_targets = (
                        out / ".gitignore", out / "report.json", out / "report.md",
                        out / "report" / "result.json", out / "report" / "result.json.part",
                    )
                    if any(t.resolve() in protected_argv or t.absolute() in protected_argv for t in file_targets):
                        out = None
                except Exception:
                    out = None
                if out is None:
                    discard_own_report(cand_out, protected_paths=argv, config_hint=hint)
                else:
                    discard_report_files(out)
            else:
                out = _report_safe_out(out, cfg or report_cfg)
                discard_report_files(out)
        elif out is None:
            discard_own_verdict(cand_out, result_name, protected_paths=argv, config_hint=hint)
        res = Result(result_name)
        res.add("stage", "error", "", message=str(e), **getattr(e, "detail", {}))
        res._note_lines = getattr(e, "lines", ())      # a StageError may bring its own lines, detail and next step
        res.next_safe_action = (getattr(e, "next_action", "")
                                or stops.next_step(stage, args, str(e), stops.command(cli, stage), cfg=cfg or report_cfg))
        path = _report_write(res, out, cfg or report_cfg) if stage == 'report' else _write(res, out)
        print(_summary(res, path, args.quiet), file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        if stage == "report":
            out = _report_safe_out(out, cfg or report_cfg)
            discard_report_files(out)
        res = Result(result_name)
        res.add("stage", "error", "", reason="interrupted")
        res.next_safe_action = "the run was interrupted before it finished: rerun this stage"
        path = _report_write(res, out, cfg or report_cfg) if stage == 'report' else _write(res, out)
        print(_summary(res, path, args.quiet), file=sys.stderr)
        return EXIT_FAIL
    except Exception as e:  # noqa: BLE001 - unexpected failure: keep only the type and SQLSTATE in the result file
        if stage == "report":
            out = _report_safe_out(out, cfg or report_cfg)
            discard_report_files(out)
        res = Result(result_name)
        res.add("stage", "error", "", exception=type(e).__name__, sqlstate=_db_error_code(e))
        _crash_note(e)
        path = _report_write(res, out, cfg or report_cfg) if stage == 'report' else _write(res, out)
        print(_summary(res, path, args.quiet), file=sys.stderr)
        return EXIT_FAIL
    if stage in ("doctor", "demo", "cube-install"):   # the others weigh their next step themselves
        stop = stops.after_run(stage, args, res, stops.command(cli, stage), cfg)
        if stop is not None:
            res.next_safe_action = stop.next_step
    path = _report_write(res, out, cfg) if stage == 'report' else res.write(out)
    if stage in ("build", "reason", "cube", "verify") and cfg is not None and path is not None:
        from semantic_crosscheck import pair_binding
        pair_binding.write_source(cfg, out, stage, res.inputs if isinstance(res.inputs, dict) else inputs)
    print(_summary(res, path, args.quiet))
    return res.exit_code()


if __name__ == "__main__":
    sys.exit(main())
