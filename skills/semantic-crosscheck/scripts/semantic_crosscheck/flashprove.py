"""FlashProve (Anthropic, 2026-12-17) opt-in contracts.

Three pure-stdlib, offline contracts:

  numeric error report  ``sxc.py error-report --spec FILE``: ``L-inf`` worst-case
                        error (max_abs_error plus mean and p50/p95/p99/p99.5)
                        reported beside a self-drift baseline (a repeated
                        recomputation series) as ``numeric_error_basis``. An
                        average alone can hide a tail, so the mean is reported
                        explicitly labelled and never alone. Verdict:
                        ``within_self_drift`` | ``exceeds_self_drift`` |
                        ``undetermined_no_baseline`` | ``invalid_input``.
                        The numbers are compared exactly as they stand in the
                        file; only the reported figures are rounded. A refused
                        input names its place and the rule it breaks, never a
                        value.
  tolerance basis       Threshold/approximation passes carry
                        ``tolerance_basis`` (exact | bounded_error | threshold),
                        ``tolerance_kind``, ``tolerance_value`` and
                        ``close_variant_possible: true``. A close variant inside
                        the tolerance can also pass; equivalence is not proven.
                        ``epistemic_audit`` routes such passes to
                        ``needs_confirmation`` (``close_variant_pass``).
  guardrail receipts    ``sxc.py guardrail commit --config FILE --receipt FILE``
                        writes down the hashes of the configuration, gold SQL,
                        engine, rules and safeguard rules and the scope of the
                        run that will follow. ``sxc.py guardrail receipt --out
                        DIR --commit FILE`` binds the executed check ids and
                        outcome counts of the stage results to that commitment,
                        and ``report --guardrail-check FILE`` verifies the
                        commit <-> receipt <-> results three-way match. Fast
                        engine subset acceptance (``reason --subset-acceptance``)
                        is ``fast_accepts_not_in_reference == 0`` with
                        reference-only acceptance disclosed, never a failure.

A receipt passes only for the run its commitment describes: the current files
match the commitment, every required stage among build, reason, cube and verify
executed at least one check, every recorded stage ran with the committed files
it depends on (configuration, engine and data revision query; for verify the
gold SQL, for build with views = true the data-rules file), and verify and
reason ran the committed scope. It then proves that the rules were
executed as committed. It does not prove their effectiveness, the legitimacy of
the safeguard policy, or that the commitment was written before the run.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal
from pathlib import Path

from .evidence import _cut
from .result import EXIT_CONFIG, Result, StageError, inputs_fingerprint
from .result_contract import ResultContractError, validate_result

GUARDRAIL_COMMIT_FORMAT = "sxc-guardrail-commit/v1"
GUARDRAIL_RECEIPT_FORMAT = "sxc-guardrail-receipt/v1"
TOLERANCE_BASES = ("exact", "bounded_error", "threshold")
ERROR_VERDICTS = ("within_self_drift", "exceeds_self_drift", "undetermined_no_baseline", "invalid_input")
GUARDRAIL_STAGES = ("build", "reason", "cube", "verify")
EXECUTED = ("pass", "fail")   # an error or a not_run check reached no verdict: its rule was not executed
COMMITTED_FIELDS = {"config_sha256": "configuration", "engine_sha256": "plugin version", "gold_sha256": "gold SQL",
                    "rules_sha256": "rules", "safeguard_spec_sha256": "safeguard rules"}
STAGE_INPUTS = ("config_sha256", "engine_sha256", "gold_sha256")   # those that stage results record by the same name
BOUND_BY_RULES = {"revision_query_sha256": "data revision query",  # files under rules_sha256 that stage results record
                  "data_rules_sha256": "data rules"}
SAFEGUARD_NOTE = ("guardrail: this receipt proves that the committed safeguard rules were executed on the recorded "
                  "results; it does not prove their effectiveness or the legitimacy of the safeguard policy")
CLOSE_VARIANT_TEMPLATE = ("approximate pass: a close variant within tolerance can also pass; equivalence is not proven")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SCOPE_NAME = re.compile(r"[A-Za-z0-9_]{1,63}")
_EXACT = Context(prec=2000, Emin=MIN_EMIN, Emax=MAX_EMAX)   # keeps every digit of numbers in the range of a double
FILE_LIMIT = 4 * 1024 * 1024
ERROR_INPUT_FIELDS = ("version", "pairs", "key", "expected", "actual", "self_drift", "values")


class InputProblem(ValueError):
    """What is wrong with a JSON input: its place and the rule it breaks, never a value of the file."""

    def __init__(self, place: str, rule: str):
        super().__init__(f"{place}: {rule}")
        self.place, self.rule = place, rule


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _sha(value) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _load_json(raw: bytes, **options):
    """JSON without a name given twice and without NaN or Infinity; options of json.loads. Raises InputProblem."""
    def hook(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise InputProblem(k if k in ERROR_INPUT_FIELDS else "a field", "is given twice in one object")
            out[k] = v
        return out

    def reject(_text):
        raise InputProblem("a number", "is NaN or Infinity; only finite numbers can be compared")

    if raw.startswith(b"\xef\xbb\xbf"):
        raise InputProblem("the file", "starts with a byte order mark; save it as UTF-8 without one")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=hook, parse_constant=reject, **options)
    except InputProblem:
        raise
    except UnicodeDecodeError:
        raise InputProblem("the file", "is not UTF-8 text") from None
    except json.JSONDecodeError as e:
        raise InputProblem(f"line {e.lineno}, column {e.colno}", "is not valid JSON") from None
    except (ValueError, ArithmeticError, RecursionError):
        raise InputProblem("the file", "is nested too deeply, or holds a number with too many digits or too large an "
                                       "exponent") from None


def _strict_json(raw: bytes, label: str):
    try:
        return _load_json(raw)
    except InputProblem:
        raise StageError(f"{label}: malformed or duplicate-key JSON", EXIT_CONFIG) from None


def _read_bounded(path: Path, label: str) -> bytes:
    try:
        st = path.lstat()
    except OSError:
        raise StageError(f"{label}: file unreadable", EXIT_CONFIG)
    if not path.is_file() or path.is_symlink() or st.st_size > FILE_LIMIT:
        raise StageError(f"{label}: file must be a plain regular file within the size limit", EXIT_CONFIG)
    try:
        return path.read_bytes()
    except OSError:
        raise StageError(f"{label}: file unreadable", EXIT_CONFIG)


# ---- numeric error report -------------------------------------------------------------------------


def _is_number(v) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:   # an integer beyond the range of a double
        return False


def _exact(v) -> Decimal:
    """The number as the file writes it: 0.9 - 0.7 is 0.2, not 0.20000000000000007."""
    return Decimal(repr(v)) if isinstance(v, float) else Decimal(v)


def _quantile(ordered: list[Decimal], p: float) -> Decimal:
    return ordered[min(max(1, math.ceil(p * len(ordered))), len(ordered)) - 1]


def _figure(value: Decimal) -> float:
    """A reported number: six decimals, below 1 six significant digits, so that a small error is not shown as 0."""
    x = float(min(value, Decimal(repr(sys.float_info.max))))
    return round(x, 6) if x >= 1 else float(f"{x:.6g}")


def _stats(ordered: list[Decimal]) -> dict:
    return {
        "count": len(ordered),
        "max_abs_error": _figure(ordered[-1]),
        "mean_abs_error": _figure(sum(ordered) / len(ordered)),
        "p50": _figure(_quantile(ordered, 0.50)),
        "p95": _figure(_quantile(ordered, 0.95)),
        "p99": _figure(_quantile(ordered, 0.99)),
        "p99_5": _figure(_quantile(ordered, 0.995)),
        "mean_label": "mean alone can hide the tail; read with max_abs_error and p99_5",
    }


def _pair_errors(pairs) -> list[Decimal]:
    """The sorted absolute differences of the pairs; InputProblem names the first pair that breaks a rule."""
    if not isinstance(pairs, list) or not pairs:
        raise InputProblem("pairs", "must be a list with at least one pair")
    seen = set()
    errors = []
    for i, item in enumerate(pairs):
        if not isinstance(item, dict):
            raise InputProblem(f"pairs[{i}]", "must be an object with key, expected and actual")
        key = item.get("key")
        if not isinstance(key, str) or not key:
            raise InputProblem(f"pairs[{i}].key", "is missing or not a text; every pair needs a key of its own")
        if key in seen:
            raise InputProblem(f"pairs[{i}].key", "is the key of an earlier pair; every pair needs a key of its own")
        seen.add(key)
        for name in ("expected", "actual"):
            if not _is_number(item.get(name)):
                raise InputProblem(f"pairs[{i}].{name}", "is missing or not a finite number")
        errors.append(_EXACT.subtract(_exact(item["actual"]), _exact(item["expected"])).copy_abs())
    return sorted(errors)


def _drift_errors(drift) -> list[Decimal] | None:
    """The sorted differences of the baseline, or None without one."""
    if drift is None:
        return None
    place = "self_drift"
    if isinstance(drift, dict):
        place, drift = "self_drift.values", drift.get("values")
    if not isinstance(drift, list) or not drift:
        raise InputProblem(place, "must be a list with at least one number; leave it out when there is no baseline")
    for i, v in enumerate(drift):
        if not _is_number(v) or v < 0:
            raise InputProblem(f"{place}[{i}]", "must be a finite number of 0 or more")
    return sorted(_exact(v) for v in drift)


def numeric_error_report(doc) -> dict:
    """Validate a version-1 error input and build the L-inf vs self-drift report. Raises InputProblem, a ValueError."""
    if not isinstance(doc, dict):
        raise InputProblem("the file", "must be one JSON object with version and pairs")
    if isinstance(doc.get("version"), bool) or doc.get("version") != 1:
        raise InputProblem("version", "must be 1")
    errors = _pair_errors(doc.get("pairs"))
    drift = _drift_errors(doc.get("self_drift"))
    if drift is None:
        verdict = "undetermined_no_baseline"
    elif _quantile(errors, 0.995) > _quantile(drift, 0.995):
        verdict = "exceeds_self_drift"
    else:
        verdict = "within_self_drift"
    return {"schema_version": 1, "verdict": verdict, "worst_case": _stats(errors),
            "self_drift": None if drift is None else _stats(drift),
            "exceeds_self_drift": verdict == "exceeds_self_drift", "has_self_drift_baseline": drift is not None}


def numeric_error_basis_from_result(doc) -> dict | None:
    """Read the compact ``numeric_error_basis`` block from an error_report result, or None."""
    if not isinstance(doc, dict):
        return None
    detail = None
    try:
        checks = validate_result(doc)["checks"]
    except ResultContractError:
        return None
    for check in checks:
        if check.get("id") == "error_report:verdict" and isinstance(check.get("detail"), dict):
            detail = check["detail"]
            break
    if not isinstance(detail, dict):
        return None
    worst = detail.get("worst_case") if isinstance(detail.get("worst_case"), dict) else {}
    drift = detail.get("self_drift") if isinstance(detail.get("self_drift"), dict) else None
    verdict = detail.get("verdict")
    if verdict not in ERROR_VERDICTS:
        return None
    return {
        "schema_version": 1,
        "verdict": verdict,
        "exceeds_self_drift": verdict == "exceeds_self_drift",
        "worst_case_p99_5": worst.get("p99_5"),
        "max_abs_error": worst.get("max_abs_error"),
        "mean_abs_error": worst.get("mean_abs_error"),
        "self_drift_p99_5": drift.get("p99_5") if isinstance(drift, dict) else None,
    }


def prepare_error_report(args, out):
    spec = getattr(args, "spec", None)
    if not spec or not Path(spec).is_file():
        raise StageError("error-report: --spec FILE is required and must name a file", EXIT_CONFIG)


def run_error_report(cfg, args, out) -> Result:
    res = Result("error_report")
    try:
        raw = _read_bounded(Path(args.spec), "error-report")
        report = numeric_error_report(_load_json(raw, parse_float=Decimal))
    except (StageError, InputProblem) as e:
        place, rule = (e.place, e.rule) if isinstance(e, InputProblem) else (
            "--spec", f"must be a regular file of at most {FILE_LIMIT // 2 ** 20} MiB")
        res.add("error_report:verdict", "error", place, verdict="invalid_input", reason="invalid_input", problem=rule)
        res.next_safe_action = ("correct this place in the --spec file (positions count from 0), then rerun; "
                                "examples/error-report/errors.json in the plugin folder is a complete file")
        return res
    worst = report["worst_case"]
    drift = report["self_drift"]
    res.inputs = {"error_report": {"spec_sha256": hashlib.sha256(raw).hexdigest()}}
    res.not_proven.append("error-report: the numbers of the file were taken as they are. A pass says that they differ no more "
                          "than repeated runs of one calculation do, not that one of the two sides is right.")
    res.add("error_report:worst_case", "pass", "", **worst,
            tolerance_basis="bounded_error",
            tolerance_kind="self_drift_p99_5" if drift else "none",
            tolerance_value=drift["p99_5"] if drift else None,
            close_variant_possible=bool(drift))
    if drift is None:
        res.add("error_report:self_drift", "not_run", "", reason="undetermined_no_baseline")
        res.not_proven.append("error_report: no self-drift baseline was supplied; the verdict is undetermined_no_baseline")
    else:
        res.add("error_report:self_drift", "pass", "", **drift)
    verdict = report["verdict"]
    res.add("error_report:verdict", "fail" if verdict == "exceeds_self_drift" else "pass", "", verdict=verdict,
            exceeds_self_drift=report["exceeds_self_drift"], worst_case=worst, self_drift=drift,
            tolerance_basis="bounded_error" if drift else "exact")
    if verdict == "exceeds_self_drift":
        res.not_proven.append("error_report: worst-case L-inf error exceeds the self-drift baseline")
    return res


# ---- tolerance basis (close variant) --------------------------------------------------------------


def tolerance_detail(basis: str, kind: str, value=None) -> dict:
    """Structured tolerance detail for a passing check; exact passes carry no close-variant flag."""
    if basis not in TOLERANCE_BASES:
        raise ValueError("unknown tolerance basis")
    if basis == "exact":
        return {"tolerance_basis": "exact"}
    return {"tolerance_basis": basis, "tolerance_kind": kind,
            "tolerance_value": round(float(value), 6) if isinstance(value, (int, float)) and not isinstance(value, bool) else value,
            "close_variant_possible": True}


def close_variant_line(check_id: str, detail: dict) -> str:
    return (f"{CLOSE_VARIANT_TEMPLATE} (check {check_id}, tolerance_basis={detail.get('tolerance_basis')}, "
            f"tolerance={detail.get('tolerance_kind')}={detail.get('tolerance_value')})")


# ---- guardrail receipts ---------------------------------------------------------------------------


def _rules_and_safeguard(cfg) -> tuple[str, str]:
    from . import contracts
    try:
        lock = contracts.build_lock(cfg)
    except Exception:  # noqa: BLE001 - sanitized configuration error
        raise StageError("guardrail: the configuration lock could not be computed", EXIT_CONFIG) from None
    rules_sha = lock["lock_sha256"]
    shapes = sorted(
        [sh.id, sh.severity, hashlib.sha256(sh.sql_violation.encode("utf-8")).hexdigest(),
         str(sh.min_exclusive), str(sh.min_inclusive), str(sh.max_inclusive)] for sh in cfg.shapes)
    verify = {f: getattr(cfg.verify, f) for f in ("mutation_operators", "accepted_gaps", "gold_observation",
                                                   "shacl_pairs", "existence_witness")}
    safeguard = _sha({"shapes": shapes, "verify": verify})
    return rules_sha, safeguard


def _scope(args) -> dict:
    """The scope the verify run will have. An empty list means no option: every part and gold query, and the
    operators of verify.mutation_operators."""
    def _list(name):
        value = getattr(args, name, None)
        if isinstance(value, str):
            value = value.split(",")
        return sorted({str(v).strip() for v in value or ()} - {""})
    return {"only": _list("only"), "gold": _list("gold"), "operators": _list("operators")}


def _scopes(cfg, left_out: dict, committed: dict | None = None) -> dict:
    """{what: names} of a run: everything the configuration runs without the scope:* checks in `left_out` (names per
    stage), or with `committed` the scope a commitment stands for."""
    from . import mutate, stage_reason, stage_verify
    verify = left_out.get("verify", ())
    full = {"verify parts": [p for p in stage_verify.PARTS if p not in verify],
            "gold queries": [g.id for g in cfg.gold if f"gold:{g.id}" not in verify],
            "mutation operators": list(mutate.selected(cfg)),
            "reason parts": [p for p in stage_reason.PARTS if p not in left_out.get("reason", ())]}
    if committed is None:
        return full
    named = {"verify parts": committed["only"], "gold queries": committed["gold"],
             "mutation operators": committed["operators"]}
    return {what: ([n for n in names if n in named[what]] + [n for n in named[what] if n not in names])
            if named.get(what) else names for what, names in full.items()}


def _names(names: list) -> str:
    return _cut(names) or "none"


def _scope_problem(cfg, scope: dict) -> dict:
    """{} when a verify run of this configuration can have the scope, else which option names something else."""
    full = _scopes(cfg, {})
    for option, name, allowed in (("--only", "only", full["verify parts"]), ("--gold", "gold", full["gold queries"])):
        if set(scope[name]) - set(allowed):
            return {"reason": "scope_unknown", "option": option, "allowed": _names(allowed)}
    if scope["operators"] and set(scope["operators"]) != set(full["mutation operators"]):
        return {"reason": "operators_not_configured", "option": "--operators",
                "configured": _names(full["mutation operators"])}
    return {}


def _commit_document(cfg, scope: dict, challenge_sha: str = "") -> dict:
    """The commitment of the current files for one scope."""
    rules_sha, safeguard_sha = _rules_and_safeguard(cfg)
    inputs = inputs_fingerprint(cfg)
    bound = {**{name: inputs[name] for name in STAGE_INPUTS}, "rules_sha256": rules_sha,
             "safeguard_spec_sha256": safeguard_sha, "scope": scope}
    if challenge_sha:
        bound["challenge_sha256"] = challenge_sha
    return {"format": GUARDRAIL_COMMIT_FORMAT, "schema_version": 1, **bound, "commitment": _sha(bound)}


def _is_commit(doc) -> bool:
    """True for a document with exactly the fields of _commit_document, each of its type."""
    if not isinstance(doc, dict) or doc.get("format") != GUARDRAIL_COMMIT_FORMAT or doc.get("schema_version") != 1:
        return False
    hashes = {*COMMITTED_FIELDS, "commitment"}
    if set(doc) - {"challenge_sha256"} != hashes | {"format", "schema_version", "scope"}:
        return False
    hashes |= set(doc) & {"challenge_sha256"}
    if not all(isinstance(doc[name], str) and _SHA256.fullmatch(doc[name]) for name in hashes):
        return False
    scope = doc["scope"]
    return (isinstance(scope, dict) and set(scope) == {"only", "gold", "operators"}
            and all(isinstance(names, list) and all(isinstance(n, str) and _SCOPE_NAME.fullmatch(n) for n in names)
                    for names in scope.values()))


def guardrail_commit(cfg, args) -> dict:
    challenge_sha = ""
    challenge_path = getattr(args, "challenge", None)
    if challenge_path:
        raw = _read_bounded(Path(challenge_path), "guardrail challenge")
        challenge_sha = hashlib.sha256(raw).hexdigest()
    return _commit_document(cfg, _scope(args), challenge_sha)


def _recorded(out: Path) -> dict:
    """{stage: {"inputs": what it recorded, "checks": [(id, status), ...]}} of the readable stage results under out."""
    recorded = {}
    for stage in GUARDRAIL_STAGES:
        path = out / stage / "result.json"
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            checks = validate_result(doc)["checks"]
        except (OSError, ValueError, ResultContractError):
            continue
        recorded[stage] = {"inputs": doc.get("inputs") if isinstance(doc.get("inputs"), dict) else {},
                           "checks": [(str(c.get("id")), c.get("status")) for c in checks]}
    return recorded


def _checks(recorded: dict) -> list[tuple]:
    return [check for r in recorded.values() for check in r["checks"]]


def _bound(recorded: dict) -> dict:
    """What a receipt binds of the recorded results: hashes and counts only."""
    ids = sorted(cid for cid, status in _checks(recorded) if status in EXECUTED)
    outcomes = {s: sum(status == s for _cid, status in _checks(recorded)) for s in ("pass", "fail", "error", "not_run")}
    return {"executed_check_ids_sha256": _sha(ids), "executed_check_count": len(ids),
            "outcome_counts_sha256": _sha(outcomes), "outcome_counts": outcomes,
            "stages": {stage: len(r["checks"]) for stage, r in recorded.items()},
            "stage_inputs_fingerprint": _sha({stage: {k: r["inputs"].get(k, "") for k in STAGE_INPUTS}
                                              for stage, r in recorded.items()})}


def _counts(recorded: dict) -> dict:
    """The counts next to a verdict. not_executed leaves out the scope:* checks: they are the committed scope."""
    checks = _checks(recorded)
    return {"executed_checks": sum(status in EXECUTED for _cid, status in checks),
            "failed": sum(status == "fail" for _cid, status in checks),
            "not_executed": sum(status not in EXECUTED and not cid.startswith("scope:") for cid, status in checks)}


def _current_inputs(cfg) -> dict:
    """What the stages record of the files they read, for the current files; the data-rules file only when build
    evaluates its rules (views = true)."""
    from . import stage_build
    now = inputs_fingerprint(cfg)
    rules = stage_build.rule_file(cfg, None)
    if rules is not None:
        now["data_rules_sha256"] = rules.sha256
    return now


def _changed(commit: dict, current: dict) -> list[str]:
    """The committed fields that differ from the current files; `commitment` when only its own hash does, as in an
    edited document."""
    fields = [name for name in COMMITTED_FIELDS if commit[name] != current[name]]
    return fields or (["commitment"] if commit["commitment"] != current["commitment"] else [])


def _run_problem(cfg, commit: dict, recorded: dict) -> dict:
    """{} when the recorded results are the run that the commitment describes, else the reason and what differs.

    Results that are missing or reached no verdict, that other files or another plugin version produced, or that a run
    of another scope wrote, prove nothing about the committed rules: each of them fails the receipt. _changed() found
    the current files equal to the committed ones, so the recorded inputs are compared with the current files. As in
    report, a stage answers only for the files it depends on: an edited gold query asks for verify, not for build."""
    from .report import INPUTS, required_stages
    executed = {stage for stage, r in recorded.items() if any(status in EXECUTED for _cid, status in r["checks"])}
    missing = [s for s in required_stages(cfg) if s in GUARDRAIL_STAGES and s not in executed]
    if missing:
        return {"reason": "stage_not_executed" if executed else "no_check_executed", "missing": ", ".join(missing)}
    differs, now, names = [], _current_inputs(cfg), {**COMMITTED_FIELDS, **BOUND_BY_RULES}
    for stage, r in recorded.items():
        files = [name for name in names if name in INPUTS[stage] or (stage == "build" and name == "data_rules_sha256")]
        fields = [names[name] for name in files if r["inputs"].get(name) != now.get(name)]
        if "universe" in r["inputs"]:   # a --universe run has another effective configuration under the same file
            fields.append("universe")
        if fields:
            differs.append(f"{stage}: {', '.join(fields)}")
    if differs:
        return {"reason": "stage_inputs_differ", "differs": "; ".join(differs)}
    left_out = {stage: {cid.removeprefix("scope:") for cid, _status in r["checks"] if cid.startswith("scope:")}
                for stage, r in recorded.items()}
    committed, ran = _scopes(cfg, {}, commit["scope"]), _scopes(cfg, left_out)
    differs = [f"{what}: committed {_names(committed[what])}, ran {_names(ran[what])}" for what in ran
               if committed[what] != ran[what]]
    return {"reason": "scope_differs", "differs": "; ".join(differs)} if differs else {}


def _judge(cfg, commit: dict, recorded: dict) -> tuple[dict, list[str]]:
    """(problem, changed fields) of a commitment, the current files and the recorded results; both are empty when the
    results are the committed run."""
    changed = _changed(commit, _commit_document(cfg, commit["scope"], commit.get("challenge_sha256", "")))
    if changed:
        return {"reason": "commitment_mismatch",
                "differs": ", ".join(COMMITTED_FIELDS.get(name, name) for name in changed)}, changed
    return _run_problem(cfg, commit, recorded), []


def safeguard_notes(counts: dict) -> list[str]:
    """What a passing receipt proves and what it does not. A receipt that fails proves nothing and gets no line."""
    executed, failed, left = counts["executed_checks"], counts["failed"], counts["not_executed"]
    notes = [SAFEGUARD_NOTE if not left else
             f"guardrail: this receipt proves that {executed} of the {executed + left} recorded checks were executed as "
             f"committed; the other {left} did not run or stopped with an error. It does not prove the effectiveness of "
             "the committed safeguard rules or the legitimacy of the safeguard policy"]
    if failed:
        notes.append(f"guardrail: {failed} of the executed checks failed; the receipt says that they were executed, not "
                     "that they passed")
    return notes


def receipt_action(detail: dict) -> str:
    """The next step for a guardrail:receipt check that did not pass."""
    run, differs = detail.get("missing"), detail.get("differs")
    return {
        "commit_unreadable": "name the file that guardrail commit wrote with --commit",
        "commit_format_invalid": "write a new commitment with this version of the plugin (guardrail commit), rerun every "
                                 "stage, then run guardrail receipt again",
        "commitment_mismatch": f"changed after the commitment: {differs}. Restore it, or write a new commitment and rerun "
                               "every stage; then run guardrail receipt again",
        "no_check_executed": f"run {run} with the committed configuration and this --out, then guardrail receipt",
        "stage_not_executed": f"run {run} with the committed configuration and this --out, then guardrail receipt",
        "stage_inputs_differ": "rerun the stages that differ and the stages after them with the committed files, then "
                               "guardrail receipt",
        "scope_differs": "rerun with the committed scope, or write a commitment for the scope you want and rerun every "
                         "stage; then run guardrail receipt again",
        "file_of_another_kind": "--receipt names a file that is not a receipt: name another one",
        "receipt_unwritable": "name a file that can be written with --receipt",
    }.get(detail.get("reason"), "run guardrail receipt again for the current results, then report")


def prepare_guardrail(args, out):
    action = getattr(args, "action", None)
    if action not in ("commit", "receipt"):
        raise StageError("guardrail: action must be commit or receipt", EXIT_CONFIG)
    if action == "commit":
        receipt = getattr(args, "receipt", None)
        if not receipt or not str(receipt).strip():
            raise StageError("guardrail commit: --receipt FILE is required", EXIT_CONFIG)
    else:
        commit = getattr(args, "commit", None)
        if not commit or not Path(commit).is_file():
            raise StageError("guardrail receipt: --commit FILE is required and must name a file", EXIT_CONFIG)


def _write_document(path: Path, document: dict) -> str:
    """"" when the document was written, else the reason. A file of another kind is never replaced: --receipt names
    the commitment in `commit` and the receipt in `receipt`, and a mix-up must not cost a file."""
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return "unwritable"
        if path.exists():
            try:
                old = _strict_json(_read_bounded(path, "guardrail"), "guardrail")
            except StageError:
                old = None
            if not isinstance(old, dict) or old.get("format") != document["format"]:
                return "file_of_another_kind"
        path.write_text(json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8", newline="\n")
    except OSError:
        return "unwritable"
    return ""


def run_guardrail_commit(cfg, args, out) -> Result:
    res = Result("guardrail")
    problem = _scope_problem(cfg, _scope(args))
    if problem:   # verify never runs such a scope, so no result could ever match the commitment
        res.add("guardrail:commit", "error", "", **problem)
        res.next_safe_action = (f"name with {problem['option']} what verify runs with this configuration, or leave the "
                                "option out")
        return res
    commit = guardrail_commit(cfg, args)
    failed = _write_document(Path(args.receipt), commit)
    if failed:
        res.add("guardrail:commit", "error", "", reason="commit_unwritable" if failed == "unwritable" else failed)
        res.next_safe_action = "name a new file for the commitment with --receipt"
        return res
    res.inputs = {"guardrail": {"action": "commit", "commitment": commit["commitment"]}}
    res.add("guardrail:commit", "pass", "", commitment=commit["commitment"],
            **{name: commit[name] for name in COMMITTED_FIELDS},
            scope_entries=sum(len(v) for v in commit["scope"].values()))
    res.not_proven.append("guardrail: a commitment only writes down the inputs and the scope of a later run. No check ran, and "
                          "the file does not show when it was written.")
    return res


def run_guardrail_receipt(cfg, args, out) -> Result:
    res = Result("guardrail")
    try:
        commit = _strict_json(_read_bounded(Path(args.commit), "guardrail"), "guardrail commit")
    except StageError:
        check = res.add("guardrail:receipt", "error", "", reason="commit_unreadable")
        res.next_safe_action = receipt_action(check.detail)
        return res
    if not _is_commit(commit):
        check = res.add("guardrail:receipt", "fail", "", reason="commit_format_invalid")
        res.next_safe_action = receipt_action(check.detail)
        return res
    recorded = _recorded(Path(out))
    problem, changed = _judge(cfg, commit, recorded)
    counts = _counts(recorded)
    receipt = {"format": GUARDRAIL_RECEIPT_FORMAT, "schema_version": 1, "status": "fail" if problem else "pass",
               "reason": problem.get("reason", ""), "commitment": commit["commitment"], "commit": commit,
               **_bound(recorded)}
    path = Path(getattr(args, "receipt", None) or (Path(out) / "guardrail" / "receipt.json"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        failed = _write_document(path, receipt)
    except OSError:
        failed = "unwritable"
    if failed and not problem:
        problem = {"reason": "receipt_unwritable" if failed == "unwritable" else failed}
    res.inputs = {"guardrail": {"action": "receipt", "commitment": commit["commitment"],
                                "receipt_sha256": "" if failed else _sha(receipt)}}
    check = res.add("guardrail:receipt", "fail" if problem else "pass", "", **problem, commitment_match=not changed,
                    mismatch_fields=changed, **counts, stages=sorted(recorded), receipt_written=not failed)
    if problem:
        res.next_safe_action = receipt_action(check.detail)
    else:
        res.not_proven.extend(safeguard_notes(counts))
    return res


def report_guardrail_check(receipt_path: Path, cfg, out: Path, results: dict) -> dict:
    """Three-way check of commit <-> receipt <-> current stage results under out (for report --guardrail-check). The
    results are judged again by the rules of `guardrail receipt`, so a receipt file cannot say more than they do."""
    try:
        receipt = _strict_json(_read_bounded(receipt_path, "guardrail"), "guardrail receipt")
    except StageError:
        return {"status": "fail", "reason": "receipt_unreadable"}
    if not isinstance(receipt, dict) or receipt.get("format") != GUARDRAIL_RECEIPT_FORMAT or receipt.get("schema_version") != 1:
        return {"status": "fail", "reason": "receipt_format_invalid"}
    commit = receipt.get("commit")
    if not _is_commit(commit):
        return {"status": "fail", "reason": "commit_format_invalid"}
    recorded = _recorded(Path(out))
    try:
        problem, changed = _judge(cfg, commit, recorded)
    except StageError:
        return {"status": "fail", "reason": "current_rules_unavailable"}
    now = _bound(recorded)
    match = {"executed_ids_match": receipt.get("executed_check_ids_sha256") == now["executed_check_ids_sha256"],
             "outcome_counts_match": receipt.get("outcome_counts_sha256") == now["outcome_counts_sha256"],
             "stages_match": (receipt.get("stages") == now["stages"]
                              and receipt.get("stage_inputs_fingerprint") == now["stage_inputs_fingerprint"])}
    if not problem and not all(match.values()):
        problem = {"reason": "results_changed"}
    if not problem and (receipt.get("status") != "pass" or receipt.get("commitment") != commit["commitment"]):
        problem = {"reason": "receipt_not_passed"}
    return {"status": "fail" if problem else "pass", **problem, "commitment_match": not changed, **match,
            "mismatch_fields": changed, **_counts(recorded)}


# ---- fast engine subset acceptance ----------------------------------------------------------------


def subset_acceptance(fast_violations: set, reference_violations: set) -> dict:
    """Fast engine accepted set must be a subset of the reference oracle accepted set.

    Both arguments are violation tuples over the same finite universe: accepted = universe - violations.
    fast_accepts_not_in_reference = reference_violations - fast_violations; reference_only_accepts =
    fast_violations - reference_violations (disclosed, never a failure).
    """
    fast_only = len(set(reference_violations) - set(fast_violations))
    reference_only = len(set(fast_violations) - set(reference_violations))
    return {"fast_accepts_not_in_reference": fast_only, "reference_only_accepts": reference_only,
            "status": "pass" if fast_only == 0 else "fail",
            "reference_only_disclosed": reference_only > 0}


def prepare_run(args, out):
    prepare_guardrail(args, out)


def run(cfg, args, out) -> Result:
    if getattr(args, "action", None) == "commit":
        return run_guardrail_commit(cfg, args, out)
    return run_guardrail_receipt(cfg, args, out)
