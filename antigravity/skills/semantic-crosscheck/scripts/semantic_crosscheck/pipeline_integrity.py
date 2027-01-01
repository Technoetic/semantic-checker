"""Multi-tool identity integrity, report numeric grounding, and snapshot confirmation contracts (v0.69.0).

Pure Python 3.11+ standard library; zero network calls, zero row-value leaks:

1. FinVault multi-tool finding identity self-verification (Kumar et al., NextRxiv NR-2026.3554,
   doi:10.21203/rs.3.rs-11913967/v1, CC-BY-4.0) + BioQ /overlay convergence non-independence
   disclosure: detects normalization drift, local-ID fingerprint collisions, vacuous declared
   slots, and separates distinct-provenance corroboration from shared-source co-occurrence.
2. AstroQ Honesty Gate numeric grounding (astroq.ai3discovery.com/docs): verifies that every
   standalone number reported in rendered Markdown prose/tables traces to trusted JSON counts.
3. NextRxiv two-phase dry_run/digest confirmation, doi_entered_only vs verified reference
   separation, and data_trust_notice boundary discipline (nextrxiv.org/docs).
"""

from __future__ import annotations

from collections import defaultdict
import hashlib
import hmac
import math
import re
from typing import Any, Sequence

from . import numeric_oracle, sql_intent_guard

_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://\S+")
# Require at least one hex letter a-f so pure decimal integers (e.g. 1000000) are never stripped as SHAs.
_SHA_RE = re.compile(r"\b(?=[0-9a-f]{7,64}\b)(?=[0-9]*[a-f])[0-9a-f]{7,64}\b", re.IGNORECASE)
# Only strip explicit v-prefixed versions (v1.2, v0.69.0) or 3-part semver (1.8.47); never bare decimals (3.14).
_VERSION_RE = re.compile(r"\b(?:v\d+\.\d+(?:\.\d+)?|\d+\.\d+\.\d+)(?:-[A-Za-z0-9.]+)?\b")
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?\b")
_CHECK_TOKEN_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]*:[A-Za-z0-9_.:-]+\b")
_STAGE_ID_RE = re.compile(r"\b(?:V[1-5]|T[1-5]|P[0-3]|C\d+|R\d+)\b")
_SECTION_REF_RE = re.compile(r"\bsection\s+\d+(?:\.\d+)?\b", re.IGNORECASE)
_HRULE_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$|^\s*\|[-:|\s]+\|\s*$", re.MULTILINE)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_./:-])(?:-?\d+(?:\.\d+)?)(?![A-Za-z0-9_/:-]|\.[A-Za-z0-9])")
_LIST_PREFIX_RE = re.compile(r"^\s*\d+\.\s+", re.MULTILINE)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_LENGTH_KEYS = frozenset({"not_proven", "checks", "warnings", "drifted", "removed", "added", "relocated_unapproved"})
_TEXT_GROUND_KEYS = frozenset({"not_proven", "next_safe_action", "detail"})


# ---- FinVault finding-identity self-verification + BioQ /overlay convergence (NR-2026.3554) -------
def _norm_ns(namespace: str) -> str:
    return namespace.strip().rstrip("/#").lower()


def audit_mapping_identity_integrity(cases: dict) -> dict:
    """Detect silent under-reporting classes in scoped mapping observations and separate convergence.

    ``cases`` is the validated dict from ``mapping_evidence.validate_manifest``:
    ``case_id -> (subject, expected_slots, references, observations)``.
    Emits counts and closed finding enums only; never emits input entity strings.
    """
    expected_observed: dict[tuple[str, tuple[str, str, str]], int] = {}
    norm_to_raw_entities: dict[tuple[str, str, str], set[tuple[str, str, str]]] = defaultdict(set)
    local_id_to_scoped: dict[str, set[tuple[str, str]]] = defaultdict(set)
    distinct_corroborated = 0
    shared_cooccurrence = 0

    def _record_drift(entity: tuple[str, str, str]) -> None:
        ns, ver, lid = entity
        norm_key = (_norm_ns(ns), ver.strip().lower(), lid.strip().lower())
        norm_to_raw_entities[norm_key].add(entity)

    for case_id, (subject, expected, references, observations) in sorted(cases.items()):
        _record_drift(subject)
        for _rel, (_ref_status, ref_targets) in sorted(references.items()):
            for ref_entity in ref_targets:
                _record_drift(ref_entity)
        for slot in expected:
            expected_observed.setdefault((case_id, slot), 0)
        target_sources: dict[tuple[str, tuple[str, str, str]], list[str]] = defaultdict(list)
        for slot in expected:
            obs = observations.get(slot)
            if obs is None:
                continue
            if obs["status"] not in ("not_run", "engine_failure"):
                expected_observed[(case_id, slot)] += 1
            for entity in obs["targets"]:
                ns, ver, lid = entity
                _record_drift(entity)
                # Key by normalized (namespace, version) so spelling drift does not double-fire as collision.
                local_id_to_scoped[lid.strip().lower()].add((_norm_ns(ns), ver.strip().lower()))
                if obs["status"] == "hit" and obs["provenance"] is not None:
                    target_sources[(slot[2], entity)].append(obs["provenance"][0])
        for _rel_target, sources in target_sources.items():
            if len(sources) < 2:
                continue
            if len(set(sources)) >= 2:
                distinct_corroborated += 1
            else:
                shared_cooccurrence += 1

    normalization_drift = sum(len(raw_set) > 1 for raw_set in norm_to_raw_entities.values())
    local_id_collisions = sum(len(scoped_set) > 1 for scoped_set in local_id_to_scoped.values())
    vacuous_slots = sum(count == 0 for count in expected_observed.values())

    findings: list[str] = []
    if normalization_drift:
        findings.append("normalization_drift")
    if local_id_collisions:
        findings.append("local_id_collision")
    if vacuous_slots:
        findings.append("vacuous_expected_slot")

    return {
        "passed": not findings,
        "findings": findings,
        "normalization_drift_groups": normalization_drift,
        "local_id_collision_groups": local_id_collisions,
        "vacuous_expected_slots": vacuous_slots,
        "total_expected_slots": len(expected_observed),
        "convergence": {
            "distinct_provenance_corroborated": distinct_corroborated,
            "shared_source_cooccurrence": shared_cooccurrence,
            "non_independence_note": "shared-source co-occurrence is not independent corroboration",
        },
    }


# ---- AstroQ Honesty Gate: Markdown report numeric grounding ---------------------------------------
def _extract_prose_numbers(markdown_text: str) -> list[str]:
    text = _FENCE_RE.sub(" ", markdown_text)
    text = _INLINE_CODE_RE.sub(" ", text)
    text = _URL_RE.sub(" ", text)
    text = _HRULE_RE.sub(" ", text)
    text = _ISO_DATE_RE.sub(" ", text)
    text = _VERSION_RE.sub(" ", text)
    text = _CHECK_TOKEN_RE.sub(" ", text)
    text = _STAGE_ID_RE.sub(" ", text)
    text = _SECTION_REF_RE.sub(" ", text)
    text = _SHA_RE.sub(" ", text)
    text = _LIST_PREFIX_RE.sub(" ", text)
    return _NUMBER_RE.findall(text)


def _collect_json_numbers(obj: Any, sink: set[str]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, int):
        sink.add(str(obj))
    elif isinstance(obj, float):
        if not math.isfinite(obj):
            return
        if obj == int(obj):
            sink.add(str(int(obj)))
        sink.add(f"{obj:.6g}")
        sink.add(f"{obj:.2f}")
        sink.add(str(obj))
    elif isinstance(obj, dict):
        for key, val in obj.items():
            if key in _LENGTH_KEYS and isinstance(val, list):
                sink.add(str(len(val)))
            if key == "counts" and isinstance(val, dict):
                int_vals = [v for v in val.values() if type(v) is int]
                if int_vals:
                    sink.add(str(sum(int_vals)))
            if key in _TEXT_GROUND_KEYS:
                if isinstance(val, str):
                    sink.update(_extract_prose_numbers(val))
                elif isinstance(val, list):
                    for item in val:
                        if isinstance(item, str):
                            sink.update(_extract_prose_numbers(item))
            _collect_json_numbers(val, sink)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_json_numbers(item, sink)


def audit_report_numeric_grounding(markdown_text: str, trusted_documents: Sequence[Any]) -> dict:
    """Verify every standalone number in Markdown report prose/tables appears in trusted JSON data.

    Always permits structural count 0 (empty tally) and numbers appearing in trusted stage/report
    JSON payloads. Returns counts and closed finding enum only; never echoes arbitrary report text.
    """
    trusted_nums: set[str] = {"0"}
    for doc in trusted_documents:
        _collect_json_numbers(doc, trusted_nums)

    observed = _extract_prose_numbers(markdown_text)
    ungrounded = [n for n in observed if n not in trusted_nums]
    return {
        "passed": not ungrounded,
        "findings": ["ungrounded_number"] if ungrounded else [],
        "numbers_checked": len(observed),
        "grounded_count": len(observed) - len(ungrounded),
        "ungrounded_count": len(ungrounded),
    }


# ---- NextRxiv two-phase dry_run/digest confirmation & reference discipline ------------------------
def snapshot_digest(raw: bytes) -> str:
    """Deterministic SHA-256 hex digest of a dry-run artifact snapshot."""
    return hashlib.sha256(raw).hexdigest()


def confirm_snapshot(dry_run_digest: str, current_raw: bytes) -> dict:
    """NextRxiv two-phase dry_run -> digest -> confirm check (409 external_changed semantics)."""
    if not isinstance(dry_run_digest, str) or not _HEX64_RE.fullmatch(dry_run_digest):
        return {"status": "invalid_digest", "confirmed": False, "conflict": False}
    actual = snapshot_digest(current_raw)
    if not hmac.compare_digest(actual, dry_run_digest):
        return {"status": "external_changed", "confirmed": False, "conflict": True}
    return {"status": "confirmed", "confirmed": True, "conflict": False}


def audit_reference_records(records: Sequence[dict]) -> dict:
    """Enforce NextRxiv doi_entered_only vs verified separation, author_kind split, and trust notice."""
    verified = entered_only = missing_notice = 0
    by_author_kind = {"human": 0, "agent": 0, "unknown": 0}
    findings: list[str] = []
    for rec in records:
        if not isinstance(rec, dict):
            findings.append("malformed_record")
            continue
        is_entered = rec.get("doi_entered_only") is True
        is_verified = rec.get("verified_external") is True
        if is_entered and is_verified:
            findings.append("conflicting_verification_status")
            entered_only += 1
        elif is_entered:
            entered_only += 1
        elif is_verified:
            verified += 1
        else:
            entered_only += 1
        kind = rec.get("author_kind", "unknown")
        by_author_kind[kind if kind in ("human", "agent") else "unknown"] += 1
        if rec.get("untrusted_text") and not rec.get("data_trust_notice"):
            missing_notice += 1
    if missing_notice:
        findings.append("missing_data_trust_notice")
    return {
        "passed": not findings,
        "findings": sorted(set(findings)),
        "total": len(records),
        "verified_external": verified,
        "doi_entered_only": entered_only,
        "by_author_kind": by_author_kind,
        "missing_trust_notice": missing_notice,
    }


# ---- planted-fault integrity suite wired into self-audit --integrity-audit ------------------------
def run_v069_integrity_suite() -> dict:
    """Exercise every v0.69.0 offline verification guard on planted faults and clean controls."""
    schema_ddl = (
        "CREATE TABLE part (part_id integer PRIMARY KEY, status text, updated_at timestamptz NOT NULL);\n"
        "CREATE TABLE order_line (line_id integer PRIMARY KEY, part_id integer, qty numeric NOT NULL);\n"
    )
    schema, _ = sql_intent_guard.parse_schema_ddl(schema_ddl)

    planted_results: dict[str, bool] = {}
    clean_results: dict[str, bool] = {}

    # 1. IntentGuard outer-join collapse + temporal BETWEEN trap + SQL 3VL NOT IN
    bad_sql = (
        "SELECT p.part_id, SUM(o.qty) FROM part p LEFT JOIN order_line o ON p.part_id = o.part_id "
        "WHERE o.qty > 0 AND p.updated_at BETWEEN '2026-01-01' AND '2026-01-31' "
        "AND p.part_id NOT IN (SELECT part_id FROM order_line) GROUP BY p.part_id"
    )
    bad_audit = sql_intent_guard.audit_sql(bad_sql, schema, label="bad.sql")
    bad_ids = {f["rule_id"] for f in bad_audit["findings"]}
    planted_results["intent_outer_join_collapse"] = "intent_outer_join_collapse" in bad_ids
    planted_results["temporal_between_timestamp"] = "temporal_between_timestamp" in bad_ids
    planted_results["rule01_not_in_nullable"] = "rule01_not_in_nullable" in bad_ids

    clean_sql = (
        "SELECT p.part_id, COUNT(*) FROM part p "
        "WHERE p.updated_at >= '2026-01-01' AND p.updated_at < '2026-02-01' GROUP BY p.part_id"
    )
    clean_audit = sql_intent_guard.audit_sql(clean_sql, schema, label="clean.sql")
    clean_results["clean_sql_no_errors"] = clean_audit["counts"]["total"] == 0

    # 2. Condition-aware floating-point aggregate oracle (bug vs bounded vs indeterminate)
    fp_bug = numeric_oracle.classify_aggregate_discrepancy("100.0", "100.5", precision="float8", agg="sum", n=10)
    fp_bounded = numeric_oracle.classify_aggregate_discrepancy(
        10.0, 10.0 + 1e-15, precision="float8", agg="sum", n=10, condition_number=2.0,
    )
    fp_indet = numeric_oracle.classify_aggregate_discrepancy(
        0.0, 1e-3, precision="float8", agg="sum", values=[1e16, 1.0, -1e16, -1.0],
    )
    planted_results["float_oracle_bug"] = fp_bug["verdict"] == "bug"
    planted_results["float_oracle_indeterminate"] = fp_indet["verdict"] == "indeterminate" and fp_indet["undecided"]
    clean_results["float_oracle_bounded"] = fp_bounded["verdict"] == "bounded"

    # 3. Source-dependent allocation swap behind equal totals
    gold_alloc = [{"k": "A", "v": "100"}, {"k": "B", "v": "200"}, {"k": "C", "v": "300"}, {"k": "D", "v": "400"}]
    swapped_alloc = [{"k": "A", "v": "200"}, {"k": "B", "v": "100"}, {"k": "C", "v": "400"}, {"k": "D", "v": "300"}]
    swap_res = numeric_oracle.compare_allocation(gold_alloc, swapped_alloc, ["k"], "v")
    clean_alloc = numeric_oracle.compare_allocation(gold_alloc, list(gold_alloc), ["k"], "v")
    planted_results["allocation_swap_detected"] = swap_res["verdict"] == "allocation_swap"
    clean_results["allocation_match_clean"] = clean_alloc["verdict"] == "match"

    # 4. FinVault normalization drift & vacuous slot detection
    slot_a = ("src_a", "1", "http://www.w3.org/2004/02/skos/core#exactMatch")
    slot_b = ("src_b", "1", "http://www.w3.org/2004/02/skos/core#exactMatch")
    slot_empty = ("src_c", "1", "http://www.w3.org/2004/02/skos/core#closeMatch")
    bad_cases = {
        "c1": (("https://ex.org/", "1", "p1"), [slot_a, slot_b, slot_empty], {}, {
            slot_a: {"status": "hit", "provenance": ("src_a", "1"), "targets": frozenset([("https://t.org/", "1", "T1")])},
            slot_b: {"status": "hit", "provenance": ("src_b", "1"), "targets": frozenset([("https://t.org", "1", "t1")])},
        }),
    }
    fv_bad = audit_mapping_identity_integrity(bad_cases)
    clean_cases = {
        "c1": (("https://ex.org/", "1", "p1"), [slot_a], {}, {
            slot_a: {"status": "hit", "provenance": ("src_a", "1"), "targets": frozenset([("https://t.org/", "1", "T1")])},
        }),
    }
    fv_clean = audit_mapping_identity_integrity(clean_cases)
    planted_results["finvault_drift_and_vacuous"] = (
        "normalization_drift" in fv_bad["findings"] and "vacuous_expected_slot" in fv_bad["findings"]
    )
    clean_results["finvault_clean"] = fv_clean["passed"]

    # 5. AstroQ numeric grounding & NextRxiv snapshot confirmation
    trusted = [{"counts": {"pass": 4, "fail": 1, "error": 0, "not_run": 0}}]
    ground_bad = audit_report_numeric_grounding("Checked 4 passed, 1 failed, and 99 extra rows.", trusted)
    ground_ok = audit_report_numeric_grounding("Checked 4 passed and 1 failed out of 5 total.", trusted)
    planted_results["report_ungrounded_number"] = not ground_bad["passed"] and ground_bad["ungrounded_count"] == 1
    clean_results["report_grounded_clean"] = ground_ok["passed"]

    dig = snapshot_digest(b"snapshot-v1")
    snap_conflict = confirm_snapshot(dig, b"snapshot-v2")
    snap_ok = confirm_snapshot(dig, b"snapshot-v1")
    planted_results["snapshot_external_changed"] = snap_conflict["status"] == "external_changed" and snap_conflict["conflict"]
    clean_results["snapshot_confirmed_clean"] = snap_ok["confirmed"]

    ref_bad = audit_reference_records([{"doi_entered_only": True, "untrusted_text": True, "author_kind": "agent"}])
    ref_ok = audit_reference_records([{"verified_external": True, "untrusted_text": True,
                                       "data_trust_notice": True, "author_kind": "human"}])
    planted_results["ref_missing_trust_notice"] = not ref_bad["passed"]
    clean_results["ref_verified_clean"] = ref_ok["passed"]

    planted_detected = sum(planted_results.values())
    planted_total = len(planted_results)
    clean_fp = sum(not ok for ok in clean_results.values())
    clean_total = len(clean_results)
    return {
        "passed": planted_detected == planted_total and clean_fp == 0,
        "planted_detected": planted_detected,
        "planted_total": planted_total,
        "clean_fp": clean_fp,
        "clean_total": clean_total,
        "clean_fpr": (clean_fp / clean_total) if clean_total else 0.0,
        "planted_cases": planted_results,
        "clean_cases": clean_results,
    }
