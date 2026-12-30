"""Which constants of the configuration a gold query writes itself (altered-constant plan, arXiv:2612.17605).

``sxc.py constant-sensitivity --config FILE --cases N --out DIR`` lists the
numbers and dates a configuration owns (limits of rules, whole numbers in
measure filters, dates of ``[[gold.expect]]``), writes a deterministic plan of
synthetic values on both sides of each one (``plan.json``) and looks for the same
constant in the gold SQL:

  in gold SQL     a gold query compares a column of the same name with the
                  same value; which table it is of is not looked at. An
                  independent query does that, so it is a note and no
                  failure (check ``alter:in_gold:<target>``, pass)
  not looked at   no gold query was found to do so; named in ``not_proven``

Without any constant in gold SQL nothing was looked at, and the result is
``not_run`` (``no_constant_in_gold``). No check here can fail: the stage changes no
constant and runs no query. Whether a gold query and Cube agree is V1's work.

Results hold only ``config_ref``, the constant kind, digests, gold ids and
counts; the constant value and SQL text are never recorded. The default
``verify.mutation_operators = "default"`` and the nine existing V4 operator
strings are unchanged.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import console, mutation_fixtures, naming, origin, periods
from .result import EXIT_CONFIG, Result, StageError

ALTERED_KINDS = mutation_fixtures.ALTERED_CONSTANT_KINDS
DEFAULT_CASES = 4
MAX_CASES = 64
_COMPARISONS = ("=", "<", ">", "<=", ">=", "<>", "!=")
_VALUE = "value"            # a literal without its sign and quotes: a Decimal, or the text of another string
_END = ("", "")
_BEFORE_SIGN = (("symbol", "("), ("symbol", ","), ("word", "and"), ("word", "between"))      # a sign, not a subtraction


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _target(ref: str) -> str:
    return ref.replace("[", "").replace("]", "").replace(" ", ".")


def extract_constants(cfg) -> list[dict]:
    """Deterministic list of mutable constants: closed kind, config_ref and (config-only) value."""
    out = []
    for i, shape in enumerate(cfg.shapes):
        ref = f"shapes[{i}] {shape.id}"
        for bound in ("min_exclusive", "min_inclusive", "max_inclusive"):
            value = getattr(shape, bound)
            if value is None:
                continue
            d = Decimal(str(value))
            step = Decimal(1).scaleb(d.as_tuple().exponent)
            out.append({"kind": "shape_bound_shift", "config_ref": f"{ref} {bound}",
                        "target": f"{shape.id}.{bound}", "value": str(d), "mutated": str(d + step),
                        "column_ref": f"{shape.target}.{shape.path}"})
            if Decimal(0) < abs(d) <= Decimal(1):
                out.append({"kind": "ratio_scale", "config_ref": f"{ref} {bound}",
                            "target": f"{shape.id}.{bound}.ratio", "value": str(d), "mutated": str(d * 2),
                            "column_ref": f"{shape.target}.{shape.path}"})
            if bound in ("min_exclusive", "min_inclusive"):
                out.append({"kind": "inequality_flip", "config_ref": f"{ref} {bound}",
                            "target": f"{shape.id}.{bound}.flip", "value": str(d), "mutated": str(d),
                            "column_ref": f"{shape.target}.{shape.path}"})
    for name in sorted(cfg.measures):
        m = cfg.measures[name]

        def column_ref(column: str) -> str:
            held, inner = cfg.held(m.entity, column)       # the table that a lookup finds, for a column that is looked up
            return f"{held.name}.{inner}"
        for setting, filters in (("filter", m.filter), ("filter_not", m.filter_not)):
            for col, values in sorted(filters.items()):
                for v in values:
                    if isinstance(v, int) and not isinstance(v, bool):
                        out.append({"kind": "filter_scale", "config_ref": f"measures.{name}.{setting}.{col}",
                                    "target": f"{name}.{setting}.{col}", "value": str(v), "mutated": str(v * 2),
                                    "column_ref": column_ref(col)})
        for col, bounds in sorted(m.filter_range.items()):
            for bound, v in sorted(bounds.items()):
                place = {"config_ref": f"measures.{name}.filter_range.{col}.{bound}",
                         "target": f"{name}.filter_range.{col}.{bound}", "column_ref": column_ref(col)}
                if isinstance(v, Decimal):
                    out.append({"kind": "filter_scale", "value": f"{v:f}", "mutated": f"{v * 2 or 1:f}", **place})
                else:
                    day = v.date() if isinstance(v, datetime.datetime) else v
                    out.append({"kind": "date_window_shift", "value": day.isoformat(),
                                "mutated": periods.later_day(day, 1), **place})
        factors = {f"terms.{part}": abs(factor) for part, factor in m.terms.items()}
        readers = [g.id for g in cfg.gold if naming.member(naming.cube_measure(name), naming.MEASURE_VALUE) in g.map.values()]
        for setting, v in {**factors, **({"scale": m.scale} if m.agg == "ratio" else {})}.items():
            if v != 1:
                out.append({"kind": "ratio_scale", "config_ref": f"measures.{name}.{setting}", "target": f"{name}.{setting}",
                            "value": f"{v:f}", "mutated": f"{v * 2:f}", "column_ref": "", "gold": readers})
    for g in cfg.gold:
        for case in g.expect:
            for pname, value in sorted(case.params.items()):
                if isinstance(value, datetime.datetime):
                    value = value.date()
                if isinstance(value, datetime.date):
                    base = value.isoformat()
                    out.append({"kind": "date_window_shift", "config_ref": f"gold[{g.id}].expect.params.{pname}",
                                "target": f"{g.id}.param.{pname}", "value": base,
                                "mutated": periods.later_day(value, 1), "column_ref": ""})
    # de-duplicate identical (kind, config_ref, value) constants and order deterministically
    unique = {(c["kind"], c["config_ref"], c["value"]): c for c in out}
    return [unique[k] for k in sorted(unique)]


def _straddling_cases(constant: dict, cases: int) -> list[dict]:
    if constant["kind"] in ("date_window_shift",):
        base = datetime.date.fromisoformat(constant["value"])
        values = [periods.later_day(base, offset) for offset in (-1, 0, 1, 2)]
    else:
        base = Decimal(constant["value"])
        mutated = Decimal(constant["mutated"])
        step = (mutated - base) if mutated != base else Decimal(1).scaleb(base.as_tuple().exponent)
        if step == 0:
            step = Decimal("0.1")
        values = [str(base - step), str(base), str(base + step), str(mutated + step)]
    selected = []
    for i in range(cases):
        value = values[i % len(values)]
        selected.append({"case": i, "value_digest": _sha_text(value), "side": "below" if i % 4 == 0 else
                         "at" if i % 4 == 1 else "between" if i % 4 == 2 else "above"})
    return selected


def _column_name(constant: dict) -> str:
    column_ref = constant.get("column_ref", "")
    return column_ref.split(".", 1)[1] if "." in column_ref else ""


def _literal(text: str):
    try:
        value = Decimal(text.strip("'"))
        if value.is_finite():
            return value
    except InvalidOperation:
        pass
    return text[1:-1].replace("''", "'") if text.startswith("'") else text


def _values(sql: str) -> list[tuple]:
    """The tokens of a query with each literal as (_VALUE, what it is worth): without comments and casts, and with the
    sign of a number in its value."""
    toks, out, i = origin.tokens(sql), [], 0
    while i < len(toks):
        kind, text = toks[i]
        if (kind, text) == ("symbol", ":") and i + 1 < len(toks) and toks[i + 1][0] == "param":     # x::numeric(10, 2)
            i += 2
            if i < len(toks) and toks[i] == ("symbol", "("):
                while i < len(toks) and toks[i] != ("symbol", ")"):
                    i += 1
                i += 1
            continue
        if kind in ("number", "string"):
            value = _literal(text)
            sign = out[-1][1] if out and out[-1][0] == "operator" else ""
            before = out[-2] if len(out) > 1 else _END
            if kind == "number" and sign[-1:] in ("+", "-") and (sign[:-1] in _COMPARISONS or before[0] in ("", "operator")
                                                                 or before in _BEFORE_SIGN):
                out.pop()
                out += [("operator", sign[:-1])] if sign[:-1] else []
                value = -value if sign[-1] == "-" and isinstance(value, Decimal) else value
            out.append((_VALUE, value))
        else:
            out.append((kind, text))
        i += 1
    return out


def _compares(token) -> bool:
    return token[0] == "operator" and token[1] in _COMPARISONS


def _calculates(token) -> bool:
    return token[0] == "operator" and token[1] not in _COMPARISONS


def _compared(toks: list, column: str) -> set:
    """The literals that these tokens compare the column with: `column op value`, `value op column`,
    `column [NOT] IN (value, ...)` and `column [NOT] BETWEEN value AND value`."""
    at = lambda i: toks[i] if 0 <= i < len(toks) else _END      # noqa: E731
    found = set()
    for i, token in enumerate(toks):
        if token[0] not in ("word", "quoted") or token[1] != column:
            continue
        first = i - 2 if at(i - 1) == ("symbol", ".") else i                                   # l.qty_per
        if _calculates(at(first - 1)) or _calculates(at(i + 1)):
            continue
        if _compares(at(i + 1)) and at(i + 2)[0] == _VALUE and not _calculates(at(i + 3)):
            found.add(at(i + 2)[1])
        if _compares(at(first - 1)) and at(first - 2)[0] == _VALUE and not _calculates(at(first - 3)):
            found.add(at(first - 2)[1])
        k = i + 2 if at(i + 1) == ("word", "not") else i + 1
        if at(k) == ("word", "in"):
            k += 1
            while at(k) in (("symbol", "("), ("symbol", ",")) and at(k + 1)[0] == _VALUE and at(k + 2) in (("symbol", ","), ("symbol", ")")):
                found.add(at(k + 1)[1])
                k += 2
        elif at(k) == ("word", "between"):
            depth, n = 0, k + 1
            while n < len(toks) and depth >= 0:
                if not depth and at(n)[0] == _VALUE and at(n - 1)[0] == "word" and not _calculates(at(n + 1)):
                    found.add(at(n)[1])
                if not depth and at(n - 1) == ("word", "and"):
                    break
                depth += {("symbol", "("): 1, ("symbol", ")"): -1}.get(at(n), 0)
                n += 1
    return found


def in_gold(toks: list, constant: dict) -> bool:
    """Whether a query (the tokens of _values) writes the constant itself: a date anywhere in it, a number only where it
    compares the column that the entry of the configuration limits, and a factor or a scale, which no column names,
    anywhere in a query that reads the measure."""
    if constant["kind"] == "date_window_shift":
        return (_VALUE, constant["value"]) in toks
    if not constant["column_ref"]:
        return (_VALUE, Decimal(constant["value"])) in toks
    return Decimal(constant["value"]) in _compared(toks, _column_name(constant))


def sensitivity_plan(cfg, cases: int) -> dict:
    constants = extract_constants(cfg)
    gold = {}
    for i, g in enumerate(cfg.gold):
        try:
            gold[g.id] = _values(g.sql_path(cfg).read_text(encoding="utf-8"))
        except OSError:
            gold[g.id] = []
        except UnicodeDecodeError:
            why = "the SQL file is not valid UTF-8, save it as UTF-8"      # stops.py prints a text that stands in the code
            raise StageError(f"crosscheck.toml [gold[{i}] {g.id}]: {why}", EXIT_CONFIG) from None
    entries = []
    for constant in constants:
        stub = mutation_fixtures.generate_altered(constant["kind"], 7, 0)
        entries.append({
            "kind": constant["kind"],
            "config_ref": constant["config_ref"],
            "target": _target(constant["target"]),
            "value_sha256": _sha_text(constant["value"]),
            "mutated_sha256": _sha_text(constant["mutated"]),
            "cases": _straddling_cases(constant, cases),
            "fixture_rows": sum(len(rows) for rows in stub["fixture"].values()),
            "gold_ids": sorted(gid for gid, toks in gold.items() if gid in constant.get("gold", gold) and in_gold(toks, constant)),
        })
    return {"schema_version": 2, "cases_per_constant": cases, "constants": entries}


def prepare_run(args, out):
    prepare_constant_sensitivity(args, out)


def run(cfg, args, out) -> Result:
    return run_constant_sensitivity(cfg, args, out)


def prepare_constant_sensitivity(args, out):
    cases = getattr(args, "cases", None)
    if cases is None:
        return
    try:
        value = int(cases)
    except (TypeError, ValueError):
        raise StageError("constant-sensitivity: --cases must be an integer 1..64", EXIT_CONFIG)
    if not 1 <= value <= MAX_CASES:
        raise StageError("constant-sensitivity: --cases must be an integer 1..64", EXIT_CONFIG)


def run_constant_sensitivity(cfg, args, out) -> Result:
    res = Result("constant_sensitivity")
    cases = int(getattr(args, "cases", None) or DEFAULT_CASES)
    plan = sensitivity_plan(cfg, cases)
    entries = plan["constants"]
    res.inputs = {"constant_sensitivity": {"constants": len(entries), "cases_per_constant": cases}}
    if not entries:
        res.add("constant_sensitivity:plan", "not_run", "", reason="no_mutable_constants")
        res.not_proven.append("constant-sensitivity: the configuration owns no mutable numeric/date constant")
        return res
    by_ref = {}                                   # one entry can stand for several kinds and, in a filter, several values
    for entry in entries:
        by_ref.setdefault(entry["config_ref"], []).append(entry)
    both, absent = [], []
    for ref, group in by_ref.items():
        gold_ids = sorted({gid for entry in group for gid in entry["gold_ids"]})
        values = {entry["value_sha256"] for entry in group}
        missing = values - {entry["value_sha256"] for entry in group if entry["gold_ids"]}
        if gold_ids:
            target = min((entry["target"] for entry in group), key=len)       # without .flip or .ratio of the other kinds
            res.add(f"alter:in_gold:{target}", "pass", ref, gold_ids=gold_ids, gold_count=len(gold_ids))
            both.append(f"{ref} ({', '.join(gold_ids)})")
        if missing:
            absent.append(ref + (f" ({len(missing)} of {len(values)} values)" if len(values) > 1 else ""))
    kinds = {k: sum(1 for e in entries if e["kind"] == k) for k in ALTERED_KINDS}
    res.add("constant_sensitivity:plan", "pass" if both else "not_run", "", **({} if both else {"reason": "no_constant_in_gold"}),
            constant_count=len(entries), case_count=sum(len(e["cases"]) for e in entries), kind_counts=kinds, cases_per_constant=cases)
    if both:
        res.not_proven.append(f"constant-sensitivity: {console.listed(both)} also stand(s) in gold SQL. An independent query does "
                              "that, but it does not follow the configuration: when the rule changes, change the query too, "
                              "unless its column belongs to another table (only names and values are compared)")
        res.not_proven.append("constant-sensitivity: a pass says only that a constant was found in both places. The stage changes no "
                              "constant and runs no query; whether gold SQL and Cube agree is checked by `sxc.py verify`")
    else:
        res.next_safe_action = "nothing has to be corrected: without a constant in gold SQL there is nothing to look at here"
    if absent:
        res.not_proven.append(f"constant-sensitivity: not looked at: {console.listed(absent)}. No gold query was found to compare the "
                              "column with this value")
    if out is not None:
        try:
            stage_dir = Path(out) / "constant_sensitivity"
            stage_dir.mkdir(parents=True, exist_ok=True)
            (stage_dir / "plan.json").write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8", newline="\n")
        except OSError:
            res.add("constant_sensitivity:output", "error", "", reason="plan_output_unwritable")
    return res
