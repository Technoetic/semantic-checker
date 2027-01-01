"""Condition-aware floating-point aggregate oracle, allocation fingerprints, and column attribution (v0.69.0).

Pure Python 3.11+ standard library (``fractions.Fraction``, ``decimal.Decimal``, ``hashlib``):

1. Condition-aware SQL aggregate oracle (Mandarapu & Kunkunuru, arXiv:2609.00381, CC BY 4.0)
   paired with exact-rational zero-tolerance checking (NextRxiv ``/api/v1/challenges/checker``):
   classifies floating-point aggregate discrepancies into ``exact``, ``bounded``, ``indeterminate``
   (undecided beyond the testability boundary kappa*) or ``bug`` instead of arbitrary epsilon.
2. Source-dependent SQL allocation fingerprints (Mundru, NextRxiv NR-2026.3374,
   doi:10.21203/rs.3.rs-12241056/v1, CC-BY-4.0): three independent seeded linear forms,
   weighted 1st/2nd/3rd moments and an order-independent multiset row hash catch key-to-key
   value swaps hidden behind equal totals.
3. Schema-ambiguity detection and 3-way column-disagreement attribution (Maleki et al.,
   NextRxiv NR-2026.2732, CC-BY-4.0): separates ``schema_ambiguity``, ``granularity_ambiguity``
   and ``definition_mismatch``.

Emits counts, closed enums and boolean flags only; never embeds row values.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
import hashlib
import math
import re
from typing import Sequence

FLOAT_PRECISIONS: dict[str, Fraction] = {
    "float4": Fraction(1, 1 << 24),   # binary32 unit roundoff u = 2^-24
    "float8": Fraction(1, 1 << 53),   # binary64 unit roundoff u = 2^-53
}
_SUPPORTED_AGGS = frozenset({"sum", "avg", "var_pop", "var_samp", "stddev", "stddev_pop", "stddev_samp"})
_VAR_STDDEV_AGGS = frozenset({"var_pop", "var_samp", "stddev", "stddev_pop", "stddev_samp"})
_STDDEV_AGGS = frozenset({"stddev", "stddev_pop", "stddev_samp"})
_PRIME = (1 << 127) - 1              # Mersenne prime M127 for modular linear fingerprints
_FINGERPRINT_SEEDS = (b"sxc-alloc-1", b"sxc-alloc-2", b"sxc-alloc-3")
_SEMANTIC_PREFIXES = ("net_", "gross_", "total_", "sum_", "avg_", "raw_", "calc_", "adj_", "est_")
_SEMANTIC_SUFFIXES = ("_amt", "_amount", "_val", "_value", "_cnt", "_count", "_qty", "_total", "_net", "_gross")


def exact_fraction(value) -> Fraction | None:
    """Exact rational representation of a finite int, Decimal, float, or numeric text; None otherwise."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(value) if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return Fraction(value) if value.is_finite() else None
    if isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except (InvalidOperation, ValueError):
            return None
        return Fraction(dec) if dec.is_finite() else None
    return None


def _safe_float(value: Fraction) -> float:
    try:
        return float(value)
    except OverflowError:
        return float("-inf") if value < 0 else float("inf")


def _fraction_sqrt(value: Fraction) -> Fraction:
    if value <= 0:
        return Fraction(0)
    with localcontext(prec=80):
        dec = Decimal(value.numerator) / Decimal(value.denominator)
        return Fraction(dec.sqrt())


def _gamma(n: int, unit_roundoff: Fraction) -> Fraction | None:
    """Higham error constant gamma_n = (n * u) / (1 - n * u); None when n * u >= 1."""
    nu = Fraction(max(1, n)) * unit_roundoff
    if nu >= 1:
        return None
    return nu / (1 - nu)


def classify_aggregate_discrepancy(
    gold_val,
    cube_val,
    *,
    precision: str = "float8",
    agg: str = "sum",
    n: int | None = None,
    condition_number: float | None = None,
    algorithm: str = "linear",
    values: Sequence | None = None,
) -> dict:
    """Classify a floating-point aggregate discrepancy as exact, bounded, indeterminate, or bug.

    Follows arXiv:2609.00381: rel_err <= C_A(n, u) * kappa^p with testability boundary
    kappa* = (1 / C_A)^(1 / p). ``indeterminate`` sets ``undecided = True`` so callers
    fail closed rather than silently passing an untestable ill-conditioned aggregate.
    """
    if precision not in FLOAT_PRECISIONS:
        raise ValueError(f"unsupported float precision {precision!r}")
    if agg not in _SUPPORTED_AGGS:
        raise ValueError(f"unsupported aggregate {agg!r}")
    u = FLOAT_PRECISIONS[precision]
    gf = exact_fraction(gold_val)
    cf = exact_fraction(cube_val)
    if gf is None or cf is None:
        return {"verdict": "bug", "undecided": False, "exact_equal": False, "precision": precision,
                "reason": "non_numeric_value"}
    if gf == cf:
        return {"verdict": "exact", "undecided": False, "exact_equal": True, "precision": precision,
                "rel_err": 0.0}

    p = 2 if (agg in _VAR_STDDEV_AGGS and algorithm == "one_pass") else 1
    exact_truth = gf
    kappa = Fraction(1)
    count = max(2, int(n)) if n is not None else 64

    if values is not None:
        clean_fracs: list[Fraction] = []
        for raw_v in values:
            if raw_v is None:
                continue
            parsed = exact_fraction(raw_v)
            if parsed is None:
                return {"verdict": "indeterminate", "undecided": True, "exact_equal": False, "precision": precision,
                        "reason": "non_finite_value"}
            clean_fracs.append(parsed)
        if not clean_fracs:
            return {"verdict": "indeterminate", "undecided": True, "exact_equal": False, "precision": precision,
                    "reason": "empty_values"}
        count = max(2, len(clean_fracs))
        exact_sum = sum(clean_fracs, Fraction(0))
        abs_sum = sum((abs(f) for f in clean_fracs), Fraction(0))
        if agg in _VAR_STDDEV_AGGS:
            mean = exact_sum / len(clean_fracs)
            sq_sum = sum(((f - mean) * (f - mean) for f in clean_fracs), Fraction(0))
            is_pop = agg in ("var_pop", "stddev_pop")
            denom = len(clean_fracs) if is_pop else max(1, len(clean_fracs) - 1)
            var_exact = sq_sum / denom
            exact_truth = _fraction_sqrt(var_exact) if agg in _STDDEV_AGGS else var_exact
            if sq_sum == 0:
                kappa = Fraction(1 << 60) if abs_sum > 0 else Fraction(1)
            else:
                sq_mag = sum((f * f for f in clean_fracs), Fraction(0))
                kappa = max(Fraction(1), sq_mag / sq_sum)
        else:
            exact_truth = exact_sum / len(clean_fracs) if agg == "avg" else exact_sum
            if exact_sum == 0:
                kappa = Fraction(1 << 60) if abs_sum > 0 else Fraction(1)
            else:
                kappa = max(Fraction(1), abs_sum / abs(exact_sum))
    elif condition_number is not None:
        if not isinstance(condition_number, (int, float)) or isinstance(condition_number, bool):
            raise ValueError("condition_number must be a numeric value >= 1.0")
        if not math.isfinite(condition_number):
            return {"verdict": "indeterminate", "undecided": True, "exact_equal": False, "precision": precision,
                    "exponent_p": p, "condition_number": float(condition_number),
                    "reason": "non_finite_condition_number"}
        if condition_number < 1.0:
            raise ValueError("condition_number must be >= 1.0")
        kappa = Fraction(condition_number)

    # Constant factor C_A(n, u): 2 * gamma_n because both engines can round in opposite directions.
    g_n = _gamma(count, u)
    if g_n is None:
        return {"verdict": "indeterminate", "undecided": True, "exact_equal": False, "precision": precision,
                "reason": "sample_size_exceeds_precision"}
    c_a = 2 * g_n
    bound = c_a * (kappa ** p)
    try:
        kappa_star = (_safe_float(1 / c_a) ** (1.0 / p)) if c_a > 0 else float("inf")
    except OverflowError:
        kappa_star = float("inf")
    kappa_f = _safe_float(kappa)

    denom_ref = abs(exact_truth) if exact_truth != 0 else max(abs(gf), abs(cf))
    diff_gold = abs(gf - exact_truth) / denom_ref if denom_ref else Fraction(0)
    diff_cube = abs(cf - exact_truth) / denom_ref if denom_ref else Fraction(0)
    rel_err = max(diff_gold, diff_cube) if values is not None else (abs(cf - gf) / denom_ref if denom_ref else Fraction(0))
    rel_err_f = _safe_float(rel_err)

    if bound >= 1:
        return {
            "verdict": "indeterminate",
            "undecided": True,
            "exact_equal": False,
            "precision": precision,
            "exponent_p": p,
            "condition_number": kappa_f,
            "testability_boundary": kappa_star,
            "rel_err": rel_err_f,
            "reason": "beyond_testability_boundary",
        }

    verdict = "bounded" if rel_err <= bound else "bug"
    return {
        "verdict": verdict,
        "undecided": False,
        "exact_equal": False,
        "precision": precision,
        "exponent_p": p,
        "condition_number": kappa_f,
        "testability_boundary": kappa_star,
        "rel_err": rel_err_f,
        "bound": _safe_float(bound),
    }


def _significant_digits(value) -> int:
    text = str(value).strip().lstrip("+-")
    mantissa = text.split("e", 1)[0].split("E", 1)[0]
    digits = mantissa.replace(".", "").lstrip("0")
    return len(digits)


def looks_like_float_reassociation(pairs: Sequence[tuple], *, precision: str = "float8") -> bool:
    """True when >= 90% (and >= 3) differing pairs fall inside IEEE-754 float reassociation envelope."""
    if len(pairs) < 3:
        return False
    needed = max(3, -(-9 * len(pairs) // 10))
    # Envelope for non-associative summation across modest group sizes (1e-11 for float8, 1e-5 for float4)
    # while requiring enough significant digits to avoid confusing 2-6 decimal rounding with float noise.
    max_rel = Fraction(1, 10 ** 11) if precision == "float8" else Fraction(1, 10 ** 5)
    min_sig = 10 if precision == "float8" else 6
    hits = 0
    for gold, cube in pairs:
        gf, cf = exact_fraction(gold), exact_fraction(cube)
        if gf is None or cf is None or gf == cf:
            continue
        denom = max(abs(gf), abs(cf))
        if denom == 0:
            continue
        rel = abs(cf - gf) / denom
        if 0 < rel <= max_rel and max(_significant_digits(gold), _significant_digits(cube)) >= min_sig:
            hits += 1
    return hits >= needed


# ---- source-dependent allocation fingerprints (NR-2026.3374) --------------------------------------
def _key_digest_int(seed: bytes, key_tuple: tuple[str, ...]) -> int:
    payload = seed + b"\0" + "\x1f".join(key_tuple).encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest()[:16], "big") % _PRIME


def _scaled_int(value: Fraction, scale_power: int = 12) -> int:
    scaled = value * (10 ** scale_power)
    return int(round(scaled))


def allocation_fingerprint(rows: Sequence[dict], key_cols: Sequence[str], measure_col: str) -> dict:
    """Exact total, 3 seeded keyed linear fingerprints, 1st-3rd weighted moments and multiset hash."""
    total = Fraction(0)
    linear = [0, 0, 0]
    m1 = m2 = m3 = 0
    row_xor = 0
    row_sum = 0
    counted = 0
    non_zero = 0
    for row in rows:
        val = exact_fraction(row.get(measure_col))
        if val is None:
            continue
        counted += 1
        if val != 0:
            non_zero += 1
        total += val
        key_tuple = tuple("" if row.get(k) is None else str(row.get(k)) for k in key_cols)
        scaled = _scaled_int(val) % _PRIME
        w0 = _key_digest_int(_FINGERPRINT_SEEDS[0], key_tuple)
        w1 = _key_digest_int(_FINGERPRINT_SEEDS[1], key_tuple)
        w2 = _key_digest_int(_FINGERPRINT_SEEDS[2], key_tuple)
        linear[0] = (linear[0] + w0 * scaled) % _PRIME
        linear[1] = (linear[1] + w1 * scaled) % _PRIME
        linear[2] = (linear[2] + w2 * scaled) % _PRIME
        w_m1 = w0
        w_m2 = (w0 * w0) % _PRIME
        w_m3 = (w_m2 * w0) % _PRIME
        m1 = (m1 + w_m1 * scaled) % _PRIME
        m2 = (m2 + w_m2 * scaled) % _PRIME
        m3 = (m3 + w_m3 * scaled) % _PRIME
        h_bytes = hashlib.sha256(("\x1f".join(key_tuple) + "\x1e" + str(val)).encode("utf-8")).digest()[:16]
        h_int = int.from_bytes(h_bytes, "big")
        row_xor ^= h_int
        row_sum = (row_sum + h_int) & ((1 << 128) - 1)
    return {
        "rows": counted,
        "non_zero": non_zero,
        "total": total,
        "linear": tuple(linear),
        "moments": (m1, m2, m3),
        "row_hash": (row_xor, row_sum),
    }


def compare_allocation(gold_rows: Sequence[dict], cube_rows: Sequence[dict],
                       key_cols: Sequence[str], measure_col: str) -> dict:
    """Detect hidden key-to-key allocation swaps masked by equal totals (never emits row values)."""
    g_fp = allocation_fingerprint(gold_rows, key_cols, measure_col)
    c_fp = allocation_fingerprint(cube_rows, key_cols, measure_col)
    if g_fp["rows"] == 0 and c_fp["rows"] == 0:
        return {"verdict": "empty", "gold_rows": 0, "cube_rows": 0, "totals_equal": True,
                "linear_fingerprints_equal": True, "third_moment_equal": True, "row_hash_equal": True}
    totals_eq = g_fp["total"] == c_fp["total"]
    lin_eq = g_fp["linear"] == c_fp["linear"]
    m3_eq = g_fp["moments"][2] == c_fp["moments"][2]
    hash_eq = g_fp["row_hash"] == c_fp["row_hash"]
    if totals_eq and lin_eq and m3_eq and hash_eq and g_fp["rows"] == c_fp["rows"]:
        verdict = "match"
    elif totals_eq and ((g_fp["non_zero"] == 0 and c_fp["non_zero"] == 0) or (lin_eq and m3_eq and not hash_eq)):
        verdict = "null_zero_difference"
    elif totals_eq and not (lin_eq and m3_eq and hash_eq):
        verdict = "allocation_swap"
    else:
        verdict = "total_mismatch"
    return {
        "verdict": verdict,
        "gold_rows": g_fp["rows"],
        "cube_rows": c_fp["rows"],
        "totals_equal": totals_eq,
        "linear_fingerprints_equal": lin_eq,
        "third_moment_equal": m3_eq,
        "row_hash_equal": hash_eq,
    }


# ---- schema-ambiguity and 3-way column-error attribution (NR-2026.2732) ---------------------------
def _stem_member(local_name: str) -> str:
    stem = re.sub(r"[^a-z0-9_]", "", local_name.lower())
    for prefix in _SEMANTIC_PREFIXES:
        if stem.startswith(prefix) and len(stem) > len(prefix) + 1:
            stem = stem[len(prefix):]
            break
    for suffix in _SEMANTIC_SUFFIXES:
        if stem.endswith(suffix) and len(stem) > len(suffix) + 1:
            stem = stem[:-len(suffix)]
            break
    return stem


def detect_schema_ambiguity(member_names: Sequence[str]) -> dict[str, list[str]]:
    """Map each public member to overlapping same-name or same-stem shadow members across cubes."""
    by_local: dict[str, list[str]] = defaultdict(list)
    by_stem: dict[str, list[str]] = defaultdict(list)
    unique_members = sorted(dict.fromkeys(member_names))
    for member in unique_members:
        if "." not in member:
            continue
        local = member.split(".", 1)[1].lower()
        by_local[local].append(member)
        stem = _stem_member(local)
        if len(stem) >= 3:
            by_stem[stem].append(member)
    ambiguous: dict[str, list[str]] = {}
    for member in unique_members:
        if "." not in member:
            continue
        local = member.split(".", 1)[1].lower()
        stem = _stem_member(local)
        peers = sorted((set(by_local.get(local, ())) | set(by_stem.get(stem, ()))) - {member})
        if peers:
            ambiguous[member] = peers[:6]
    return ambiguous


def attribute_column_disagreement(
    column: str,
    *,
    moved_period: bool,
    duplicate_candidates: Sequence[str],
    has_granularity: bool,
) -> str:
    """Closed 3-way attribution hint: granularity_ambiguity | schema_ambiguity | definition_mismatch."""
    if moved_period or has_granularity:
        return "granularity_ambiguity"
    if duplicate_candidates:
        return "schema_ambiguity"
    if column.lower() in ("day", "week", "month", "quarter", "year"):
        return "granularity_ambiguity"
    return "definition_mismatch"
