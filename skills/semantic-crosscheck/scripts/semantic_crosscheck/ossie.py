"""Apache Ossie (incubating) / Open Semantic Interchange (OSI) YAML export stage (v0.63.0, valid against the schema since v0.68.0).

Why: crosscheck.toml is the single source of truth for entities, hierarchies,
measures, shapes and ontology declarations, while semantic-layer consumers
increasingly exchange models in the Apache Ossie (incubating) / OSI YAML format
(https://github.com/apache/ossie, Apache-2.0). This standalone diagnostic stage
exports a deterministic OSI 0.1.1 document using the Python standard library
only -- datasets per entity, relationships from hierarchies/measures/referential
shapes, and metrics from measures -- with an independent readback audit and
explicit partial-preservation / loss disclosure. A document that other tools
refuse is of no use, so ``schema_errors`` holds the rules of
``core-spec/osi-schema.json`` (tag osi-0.1.1-rc1) for every object the export
uses, the tests compare them with the pinned file, and a document that breaks
one of them is not written.

Export rules (metadata only, never row values, filter values, or credentials):
  - ``version`` is pinned to ``"0.1.1"`` (Apache Ossie / OSI v0.1.1);
  - a metric states the SQL of its measure completely. A measure with a filter
    is not a metric: without the filter, whose values are never written, it
    would give another number. Nor is a ``combine`` or ``ratio`` measure, which
    is made of other measures, nor one with a lookup, a factor or a divisor, which
    needs the row of another dataset. ``custom_extensions`` describes them instead;
  - data without a place in the schema is JSON text in ``custom_extensions`` of
    the vendor COMMON: the kind of a relationship, the declaration of a measure
    and ``loss_disclosure``;
  - trusted SQL (``sql_violation`` predicates, gold SQL), filter values, OWL
    axioms and hierarchy closure semantics are never copied into the export and
    are explicitly inventoried under ``loss_disclosure``;
  - the export file is written atomically and never overwrites the config or
    managed stage outputs.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from . import console, constraints
from .result import EXIT_CONFIG, Result, StageError

OSSIE_SPEC_VERSION = "0.1.1"
OSSIE_SPEC_TAG = "osi-0.1.1-rc1"
DIALECT, VENDOR = "ANSI_SQL", "COMMON"
# The objects of the schema with the keys that the export uses. `!` marks a required key, `X[]` a list of X, and `X[1]`
# one with at least one item. No object allows another key.
OBJECTS = {
    "Document": {"version!": "Version", "semantic_model!": "SemanticModel[]"},
    "SemanticModel": {"name!": "text", "description": "text", "datasets!": "Dataset[1]", "relationships": "Relationship[]",
                      "metrics": "Metric[]", "custom_extensions": "CustomExtension[]"},
    "Dataset": {"name!": "text", "source!": "text", "primary_key": "text[]", "fields": "Field[]"},
    "Field": {"name!": "text", "expression!": "Expression", "dimension": "Dimension"},
    "Dimension": {"is_time": "bool"},
    "Relationship": {"name!": "text", "from!": "text", "to!": "text", "from_columns!": "text[1]", "to_columns!": "text[1]",
                     "custom_extensions": "CustomExtension[]"},
    "Metric": {"name!": "text", "expression!": "Expression", "custom_extensions": "CustomExtension[]"},
    "Expression": {"dialects!": "DialectExpression[1]"},
    "DialectExpression": {"dialect!": "Dialect", "expression!": "text"},
    "CustomExtension": {"vendor_name!": "Vendor", "data!": "text"},
}
WORDS = {
    "Version": (OSSIE_SPEC_VERSION,),
    "Dialect": ("ANSI_SQL", "SNOWFLAKE", "MDX", "TABLEAU", "DATABRICKS", "MAQL"),
    "Vendor": ("COMMON", "SNOWFLAKE", "SALESFORCE", "DBT", "DATABRICKS", "GOODDATA"),
}
# Words that PostgreSQL 17 does not read as a column without quotes.
RESERVED = frozenset("""
    all analyse analyze and any array as asc asymmetric authorization binary both case cast check collate collation column
    concurrently constraint create cross current_catalog current_date current_role current_schema current_time
    current_timestamp current_user default deferrable desc distinct do else end except false fetch for foreign freeze from
    full grant group having ilike in initially inner intersect into is isnull join lateral leading left like limit localtime
    localtimestamp natural not notnull null offset on only or order outer overlaps placing primary references returning
    right select session_user similar some symmetric system_user table tablesample then to trailing true union unique user
    using variadic verbose when where window with
""".split())


def schema_errors(value, kind: str = "Document", path: str = "document") -> list[str]:
    """Where a document breaks the rules above, as `place: what`; an empty list means that it follows all of them."""
    if kind.endswith("]"):
        item, _, least = kind[:-1].rpartition("[")
        if not isinstance(value, list):
            return [f"{path}: not a list"]
        empty = [f"{path}: an empty list"] if len(value) < int(least or 0) else []
        return empty + [error for n, entry in enumerate(value) for error in schema_errors(entry, item, f"{path}[{n}]")]
    if kind in WORDS:
        return [] if value in WORDS[kind] else [f"{path}: not one of {', '.join(WORDS[kind])}"]
    if kind not in OBJECTS:
        return [] if type(value) is {"text": str, "bool": bool}[kind] else [f"{path}: not a {kind}"]
    if not isinstance(value, dict):
        return [f"{path}: not an object"]
    kinds = {key.removesuffix("!"): inner for key, inner in OBJECTS[kind].items()}
    errors = [f"{path}.{key[:-1]}: missing" for key in OBJECTS[kind] if key.endswith("!") and key[:-1] not in value]
    errors += [f"{path}.{key}: not allowed" for key in value if key not in kinds]
    return errors + [error for key, inner in kinds.items() if key in value
                     for error in schema_errors(value[key], inner, f"{path}.{key}")]


def _sql_name(name: str) -> str:
    """A name in SQL as the specification writes it, without quotes unless the word is reserved."""
    return f'"{name}"' if name in RESERVED else name


def _expression(sql: str) -> dict[str, Any]:
    return {"dialects": [{"dialect": DIALECT, "expression": sql}]}


def _extension(data: dict[str, Any]) -> list[dict[str, str]]:
    return [{"vendor_name": VENDOR, "data": json.dumps(data, sort_keys=True, allow_nan=False)}]


def _dataset_fields(cfg, entity) -> list[dict[str, Any]]:
    cols = set(entity.key)
    measure_cols: set[str] = set()
    date_cols: set[str] = set()

    def here(owner: str, columns) -> set[str]:
        """Those of the columns that stand in the table of this entity, also when a lookup of the owner finds it."""
        return {name for held, name in (cfg.held(owner, column) for column in columns if column) if held.name == entity.name}
    for m in cfg.measures.values():
        if m.entity:
            measure_cols |= here(m.entity, (m.column, m.factor, m.divisor))
            date_cols |= here(m.entity, (m.date_column,))
            cols |= here(m.entity, (m.column, m.factor, m.divisor, m.date_column, m.by))
    for e in cfg.entities.values():
        cols |= here(e.name, (column for found in e.lookup.values() for column in found.by))
    for h in cfg.hierarchies.values():
        if h.edge == entity.name:
            cols.update({h.parent, h.child, h.quantity} - {""})
    for s in cfg.shapes:
        if s.target == entity.name and s.path:
            cols.add(s.path)
    if cfg.ontology.hierarchy and cfg.ontology.class_column:
        h = cfg.hierarchies.get(cfg.ontology.hierarchy)
        if h is not None and h.node == entity.name:
            cols.add(cfg.ontology.class_column)

    ordered = [*entity.key, *sorted(cols.difference(entity.key))]
    fields: list[dict[str, Any]] = []
    for col in ordered:
        field = {"name": col, "expression": _expression(_sql_name(col))}
        if col in entity.key or col in date_cols or col not in measure_cols:   # a column that is only measured is none
            field["dimension"] = {"is_time": col in date_cols}
        fields.append(field)
    return fields


def _links(cfg) -> dict[str, tuple[str, str, str, str]]:
    """name -> (from, column, to, kind) of every reference between two entities that the configuration declares."""
    links: dict[str, tuple[str, str, str, str]] = {}
    for h in sorted(cfg.hierarchies.values(), key=lambda item: item.name):
        for endpoint, col in (("parent", h.parent), ("child", h.child)):
            links.setdefault(f"hierarchy_{h.name}_{endpoint}", (h.edge, col, h.node, "hierarchy_edge"))
    for m in sorted(cfg.measures.values(), key=lambda item: item.name):
        target_node = m.node
        if not target_node and len(cfg.hierarchies) == 1:
            target_node = next(iter(cfg.hierarchies.values())).node
        if target_node and target_node in cfg.entities and m.entity != target_node and m.by:
            held, column = cfg.held(m.entity, m.by)
            links.setdefault(f"measure_{m.name}_to_{target_node}", (held.name, column, target_node, "measure_grain"))
    for e in cfg.entities.values():
        for found in (found for found in e.lookup.values() if found.by):       # only_row has no column that refers to its row
            held, column = cfg.held(e.name, found.by[0])
            links.setdefault(f"lookup_{e.name}_{found.name}", (held.name, column, found.entity, "lookup"))
    for s in sorted(cfg.shapes, key=lambda item: item.id):
        if s.class_ and s.path and s.class_ in cfg.entities:
            links.setdefault(f"shape_{s.id}_ref", (s.target, s.path, s.class_, "shape_reference"))
    return links


def _relationships(cfg) -> list[dict[str, Any]]:
    """The references to a key with one column. OSI needs as many columns on both sides, and a reference has one."""
    return [{"name": name, "from": source, "to": target, "from_columns": [column],
             "to_columns": list(cfg.entities[target].key), "custom_extensions": _extension({"kind": kind})}
            for name, (source, column, target, kind) in _links(cfg).items() if len(cfg.entities[target].key) == 1]


def _filtered(measure) -> bool:
    return bool(measure.filter or measure.filter_normalized or measure.filter_not or measure.filter_range)


def _joined(measure) -> bool:
    return bool(measure.joined or measure.factor or measure.divisor)


def _is_metric(measure) -> bool:
    """An OSI metric has no place for a filter, combine and ratio are made of other measures, and a lookup needs the row of
    another dataset: those are only described."""
    return not (_filtered(measure) or measure.parts or _joined(measure))


def _declaration(measure) -> dict[str, Any]:
    """A measure as crosscheck.toml declares it, with the columns of its filters and without their values."""
    if measure.parts:
        return {"measure": measure.name, "aggregation": measure.agg, "node": measure.node, "closure_join": measure.closure_join,
                "filter_values_omitted": False, **measure.extras}
    added = {"excluded_value_columns": sorted(measure.filter_not), "range_columns": sorted(measure.filter_range),
             "timezone": measure.timezone, **{key: measure.extras.get(key) for key in ("factor", "divisor", "lookup")}}
    return {
        "measure": measure.name,
        "dataset": measure.entity,
        "column": measure.column,
        "aggregation": measure.agg,
        "by": measure.by,
        "node": measure.node,
        "date_column": measure.date_column,
        "closure_join": measure.closure_join,
        "filter_columns": sorted(measure.filter),
        "normalized_filter_columns": sorted(measure.filter_normalized),
        "filter_values_omitted": _filtered(measure), **{name: value for name, value in added.items() if value},
    }


def _metrics(cfg) -> list[dict[str, Any]]:
    """One metric for each measure over one table without a filter or lookup, with the SQL that the measure stands for."""
    metrics = []
    for m in sorted(cfg.measures.values(), key=lambda item: item.name):
        if not _is_metric(m):
            continue
        table = _sql_name(m.entity)
        value = f"{table}.{_sql_name(m.column)}"
        if m.by not in cfg.entities[m.entity].key:   # a measure leaves out the rows that belong to no node
            value = f"CASE WHEN {table}.{_sql_name(m.by)} IS NOT NULL THEN {value} END"
        call = f"COUNT(DISTINCT {value})" if m.agg == "count_distinct" else f"{m.agg.upper()}({value})"
        metrics.append({"name": m.name, "expression": _expression(call),
                        "custom_extensions": _extension(_declaration(m))})
    return metrics


def _loss_disclosure(cfg) -> dict[str, Any]:
    described = sorted(m.name for m in cfg.measures.values() if not _is_metric(m))
    return {
        "measures_without_metric": described,
        "partial_measures": sorted({*described, *(m.name for m in cfg.measures.values() if m.closure_join)}),
        "omitted_relationships": sorted(name for name, (_, _, target, _) in _links(cfg).items()
                                        if len(cfg.entities[target].key) != 1),
        "omitted_shapes": sorted(s.id for s in cfg.shapes),
        "omitted_hierarchy_closures": sorted(cfg.hierarchies),
        "omitted_gold_queries": sorted(g.id for g in cfg.gold),
        "omitted_owl_defined_classes": sorted(d.name for d in cfg.ontology.defined),
        "trusted_sql_omitted": True,
        "filter_values_omitted": any(_filtered(m) for m in cfg.measures.values()),
    }


def _semantic_model(cfg) -> dict[str, Any]:
    from . import VERSION
    return {
        "name": "semantic-crosscheck-export",
        "description": "Derived from crosscheck.toml, which stays authoritative. custom_extensions lists what is not part of "
                       "this model.",
        "datasets": [{"name": e.name, "source": e.table, "primary_key": list(e.key), "fields": _dataset_fields(cfg, e)}
                     for e in cfg.entities.values()],
        "relationships": _relationships(cfg),
        "metrics": _metrics(cfg),
        "custom_extensions": _extension({
            "generator": f"semantic-crosscheck {VERSION}",
            "authoritative_source": "crosscheck.toml",
            "measures_without_metric": [_declaration(m) for m in sorted(cfg.measures.values(), key=lambda item: item.name)
                                        if not _is_metric(m)],
            "loss_disclosure": _loss_disclosure(cfg),
        }),
    }


def _header() -> str:
    return f'version: "{OSSIE_SPEC_VERSION}"\n'


def export_yaml(cfg) -> str:
    """Emit deterministic YAML 1.2 with a JSON flow collection for ``semantic_model``.

    Preserves exact identifier types (including ``on``/``null``) and enables an
    independent pure-stdlib readback audit before publishing.
    """
    payload = json.dumps([_semantic_model(cfg)], indent=2, allow_nan=False)
    return _header() + "semantic_model:\n" + textwrap.indent(payload, "  ") + "\n"


def _readback(text: str) -> dict[str, Any]:
    header, sep, payload = text.partition("semantic_model:\n")
    if not sep or header != _header():
        raise ValueError("invalid ossie export header")
    return {"version": OSSIE_SPEC_VERSION, "semantic_model": constraints.decode_json(payload)}


def audit_export(cfg, text: str) -> dict[str, Any]:
    """Independently read back the exported OSI YAML and verify the schema, structural fidelity and loss disclosure."""
    expected, loss = _semantic_model(cfg), _loss_disclosure(cfg)
    model: dict[str, Any] = {}
    try:
        document = _readback(text)
        errors = schema_errors(document)
        if not errors and len(document["semantic_model"]) == 1:
            model = document["semantic_model"][0]
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        errors = ["document: not readable"]
    same = {part: model.get(part) == value for part, value in expected.items()}
    found = {metric["name"]: metric for metric in model.get("metrics", [])}
    changed = sorted(metric["name"] for metric in expected["metrics"] if found.get(metric["name"]) != metric)
    unexpected = len(model.get("metrics", [])) - sum(metric["name"] in found for metric in expected["metrics"])
    complete = model == expected
    has_loss = any(loss[part] for part in loss if part != "trusted_sql_omitted")
    return {
        "complete": complete,
        "full_coverage": complete and not has_loss,
        "schema_errors": errors,
        "datasets": len(cfg.entities) if same["datasets"] else 0,
        "declared_datasets": len(cfg.entities),
        "metrics": len(expected["metrics"]) - len(changed),
        "declared_measures": len(cfg.measures),
        "relationships": len(expected["relationships"]) if same["relationships"] else 0,
        "measures_without_metric": loss["measures_without_metric"],
        "partial_measures": loss["partial_measures"],
        "omitted_relationships": loss["omitted_relationships"],
        "omitted_shapes_count": len(loss["omitted_shapes"]),
        "omitted_hierarchies_count": len(loss["omitted_hierarchy_closures"]),
        "omitted_gold_count": len(loss["omitted_gold_queries"]),
        "omitted_owl_count": len(loss["omitted_owl_defined_classes"]),
        "missing_or_changed_metrics": changed,
        "unexpected_declarations": unexpected,
        "schema_matches": not errors and same["datasets"] and same["relationships"] and same["custom_extensions"],
    }


def prepare_run(args, out) -> None:
    export = getattr(args, "export", None)
    if not export:
        raise StageError("ossie: pass --export FILE", EXIT_CONFIG)
    if getattr(args, "config", None) is None:
        raise StageError("ossie: --config is required", EXIT_CONFIG)
    target = Path(export)
    output = Path(out)
    stage = output / "ossie"
    protected = (
        Path(args.config), output, stage, output / ".gitignore",
        stage / "result.json", stage / "result.json.part",
    )
    for other in protected:
        if target.resolve() == other.resolve() or (target.exists() and other.exists() and target.samefile(other)):
            raise StageError("ossie: --export conflicts with the config or a managed output", EXIT_CONFIG)


def run(cfg, args, out) -> Result:
    if cfg is None:
        raise StageError("ossie: --config is required", EXIT_CONFIG)
    prepare_run(args, out)
    res = Result("ossie")
    text = export_yaml(cfg)
    audited = audit_export(cfg, text)
    strict = bool(getattr(args, "require_full_coverage", False))
    res.inputs = {"ossie": {"spec_version": OSSIE_SPEC_VERSION, "require_full_coverage": strict}}
    errors = audited.pop("schema_errors")
    if errors:
        res.add("ossie:schema", "fail", "", spec_version=OSSIE_SPEC_VERSION, errors=len(errors), first=errors[0])
    else:
        res.add("ossie:schema", "pass", "", spec_version=OSSIE_SPEC_VERSION, tag=OSSIE_SPEC_TAG)

    if audited["complete"]:
        target = Path(args.export)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".sxc-ossie-", delete=False) as f:
                tmp = Path(f.name)
                f.write(text.encode("utf-8"))
            os.replace(tmp, target)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        res.inputs["ossie"]["export_sha256"] = digest
        res.add(
            "ossie:export", "pass", "",
            spec_version=OSSIE_SPEC_VERSION,
            datasets=audited["declared_datasets"],
            metrics=audited["metrics"],
            relationships=audited["relationships"],
            export_sha256=digest,
        )
    else:
        res.add("ossie:export", "fail", "", reason="schema_violation" if errors else "projection_mismatch")

    covered = audited["full_coverage" if strict else "complete"]
    res.add("ossie:coverage", "pass" if covered else "fail", "", require_full_coverage=strict, **audited)

    if errors:
        res.next_safe_action = ("nothing was written, and an earlier export is unchanged: this is a defect of the plugin, "
                                "report it with the line of ossie:schema")
    elif not audited["complete"]:
        res.next_safe_action = "review missing or changed dataset/metric declarations before replacing the OSI export"
    elif not covered:
        res.next_safe_action = (
            "review partial measures and omitted shapes/hierarchies/OWL/gold declarations against crosscheck.toml"
        )
    res.not_proven = [
        f"ossie: the export follows the schema of Apache Ossie (OSI) {OSSIE_SPEC_VERSION}. No converter and no database read "
        "it, and a newer converter may refuse this version.",
        "ossie: crosscheck.toml stays authoritative. Filter values, SQL, hierarchy closures, shapes, OWL classes and gold "
        "queries are not in the export.",
    ]
    if audited["measures_without_metric"]:
        names = audited["measures_without_metric"]
        measures = [cfg.measures[name] for name in names]
        why = [text for text, found in (("without their filter they would give another number", map(_filtered, measures)),
                                        ("combine and ratio are made of other measures", (m.parts for m in measures)),
                                        ("a lookup, factor or divisor reads more than their column", map(_joined, measures))) if any(found)]
        res.not_proven.insert(0, f"ossie: {len(names)} of {len(cfg.measures)} measures are not metrics of the export, because "
                                 f"{' and '.join(why)}: {console.listed(names)}. custom_extensions names their columns"
                                 f"{' and parts' if any(m.parts for m in measures) else ''}.")
    if audited["omitted_relationships"]:
        res.not_proven.append("ossie: these relationships are not in the export, because the key of their target has several "
                              f"columns: {console.listed(audited['omitted_relationships'])}.")
    return res
