"""Change audit: silent-pass, silent-break and silent-loss checks (experimental, opt-in).

Three offline audits that turn three kinds of silence into explicit reports.
None of them runs an engine, a database or a network call, and none changes
the default output of any other stage.

1. SHACL term audit (``--shapes FILE.ttl``). Every IRI in the SHACL namespace
   (``http://www.w3.org/ns/shacl#``) that a Turtle shapes graph uses is
   classified as a SHACL 1.0 Recommendation term, a SHACL 1.2 Core Working
   Draft term (WD 2026-12-17, still a draft: no conformance is claimed), or
   an unknown term (a typo suspect). A validator that does not know a term
   ignores it, so a constraint written with a 1.2 or misspelled term can pass
   violating data without a warning; this audit fails closed instead:
   unknown terms always fail, 1.2 draft terms fail unless ``--allow-shacl12``
   declares that the operator's engine is known to implement them. List-valued
   ``sh:class`` / ``sh:datatype`` / ``sh:nodeKind`` (a 1.2 union form of a 1.0
   term) is reported as a delta form for the same reason. Terms inside string
   literals and comments are not uses and are not counted. Notice: the term
   lists are an original compilation informed by the SHACL 1.0 Recommendation
   and the SHACL 1.2 Core Working Draft under the W3C Document License 2023
   (https://www.w3.org/copyright/document-license-2023/); no specification
   text is reproduced or vendored.

2. Version diff (``--old FILE --new FILE --kind cube|odcs|shacl|ddl``).
   The consumer-perspective breaking-change grading pattern of
   datacontract-cli (MIT; pattern only, the tool itself stays an optional
   oracle in the ``odcs`` stage): each version is reduced to an inventory of
   named members, and every difference is graded ``breaking``,
   ``non_breaking``, ``rename`` or ``move``. A removed member, a tightened
   bound, a narrowed type or a changed definition is breaking because an
   existing compliant producer or consumer may fail; an added member or a
   relaxed bound is not. A removed and an added member with the same
   signature are reported as one rename (still breaking), never as an
   unrelated deletion plus addition, and the same leaf name under a new
   parent is a move. Breaking changes fail the stage unless
   ``--allow-breaking`` declares the break intentional. The grade is a
   declaration-level judgment over the parsed inventory: it does not prove
   that two versions return the same values on real data.

3. Conversion loss report (``--conversion-loss``, needs ``--config``).
   The loss-reporting pattern of LinkML (Apache-2.0; pattern only, no
   runtime dependency): every converter that runs offline from
   crosscheck.toml (SHACL shapes.ttl, the ODCS export, the Ossie export)
   reports each declared constraint or measure it could not carry over, with
   its kind and location, instead of dropping it silently. Each artifact
   also gets a canonical-content SHA-256 (sorted triple set for Turtle,
   canonical JSON for the exports) and is generated twice, so a
   non-deterministic converter is a finding, not a surprise. Losses are
   reported and pass by default because some are declared design (trusted
   SQL is never copied); ``--require-no-loss`` makes any loss fail.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .result import EXIT_CONFIG, Result, StageError

MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 100000
MAX_REPORTED = 200
SH_NS = "http://www.w3.org/ns/shacl#"

# SHACL 1.0 (W3C Recommendation 2017-07-20) vocabulary, Core and Advanced
# Features. A term here is known to a SHACL 1.0 processor; that is a statement
# about the vocabulary, not a claim that every engine implements every term.
SHACL10_TERMS = frozenset("""
Shape NodeShape PropertyShape deactivated targetClass targetNode
targetObjectsOf targetSubjectsOf message severity NodeKind BlankNode
BlankNodeOrIRI BlankNodeOrLiteral IRI IRIOrLiteral Literal ValidationReport
conforms result shapesGraphWellFormed AbstractResult ValidationResult
Severity Info Violation Warning detail focusNode resultMessage resultPath
resultSeverity sourceConstraint sourceShape sourceConstraintComponent value
shapesGraph suggestedShapesGraph entailment path inversePath alternativePath
zeroOrMorePath oneOrMorePath zeroOrOnePath Parameterizable Parameter optional
ConstraintComponent labelTemplate validator nodeValidator propertyValidator
class datatype nodeKind minCount maxCount minExclusive minInclusive
maxExclusive maxInclusive minLength maxLength pattern flags uniqueLang
languageIn equals disjoint lessThan lessThanOrEquals not and or xone node
property qualifiedValueShape qualifiedMinCount qualifiedMaxCount
qualifiedValueShapesDisjoint closed ignoredProperties hasValue in
ClassConstraintComponent DatatypeConstraintComponent NodeKindConstraintComponent
MinCountConstraintComponent MaxCountConstraintComponent
MinExclusiveConstraintComponent MinInclusiveConstraintComponent
MaxExclusiveConstraintComponent MaxInclusiveConstraintComponent
MinLengthConstraintComponent MaxLengthConstraintComponent
PatternConstraintComponent UniqueLangConstraintComponent
LanguageInConstraintComponent EqualsConstraintComponent
DisjointConstraintComponent LessThanConstraintComponent
LessThanOrEqualsConstraintComponent NotConstraintComponent
AndConstraintComponent OrConstraintComponent XoneConstraintComponent
NodeConstraintComponent PropertyConstraintComponent
QualifiedMinCountConstraintComponent QualifiedMaxCountConstraintComponent
ClosedConstraintComponent HasValueConstraintComponent InConstraintComponent
target Target TargetType SPARQLTarget select prefixes declare prefix namespace
PrefixDeclaration SPARQLConstraint sparql ask this defaultValue description
group PropertyGroup name order rule Rule TripleRule subject predicate object
SPARQLRule construct JSRule js jsLibrary jsLibraryURL jsFunctionName Function
returnType parameter SPARQLFunction JSFunction expression
""".split())

# Terms the SHACL 1.2 Core Working Draft (2026-12-17) adds over SHACL 1.0,
# from its change appendix and constraint-component sections. The draft may
# still change; a term here is declared unsupported by this audit, not
# implemented. ``condition`` existed in SHACL 1.0 Advanced Features as a rule
# condition and is a conditional-shape term in 1.2 Core, so in a shapes graph
# it is graded as a 1.2 term.
SHACL12_TERMS = frozenset("""
uniqueValuesFor someValue singleLine subsetOf rootClass memberShape
minListLength maxListLength uniqueMembers reifierShape reificationRequired
TripleTerm ByTypes ShapeClass targetWhere shape values condition Trace Debug
conformanceDisallows codeIdentifier codeType unit agentInstruction intent
DataGraph ShapesGraph conformsToShapesGraph dataGraph
UniqueValuesForConstraintComponent SomeValueConstraintComponent
SingleLineConstraintComponent SubsetOfConstraintComponent
RootClassConstraintComponent MemberShapeConstraintComponent
MinListLengthConstraintComponent MaxListLengthConstraintComponent
UniqueMembersConstraintComponent ReifierShapeConstraintComponent
""".split())

# 1.0 terms whose 1.2 form takes a list (union) value: the term is known, the
# form is not, so a 1.0 processor may ignore or misread the constraint.
_LIST_FORM_TERMS = ("class", "datatype", "nodeKind")


class ChangeAuditError(ValueError):
    """An input this audit cannot read; the stage fails closed on it."""


# ---- Turtle lexer -----------------------------------------------------------
# Bounded, stdlib-only. Strings and comments never yield terms; prefix
# bindings are resolved so any prefix bound to the SHACL namespace counts,
# and full IRIs count too.

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<comment>\#[^\n]*)
  | (?P<iri><[^<>"{}|^`\\\s]*>)
  | (?P<string>\"\"\"(?:\\.|[^"\\]|"(?!""))*\"\"\"|'''(?:\\.|[^'\\]|'(?!''))*'''
              |"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')
  | (?P<pname>(?:[A-Za-z][A-Za-z0-9_-]*)?:(?:[A-Za-z0-9_\-./%~!$&'()*+,;=:@]|\\[_~.!$&'()*+,;=/?#@%-])*)
  | (?P<number>[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)(?:[eE][+-]?[0-9]+)?)
  | (?P<punct>[;\,\.\[\]\(\)\^\^@])
  | (?P<word>[A-Za-z][A-Za-z0-9_-]*)
  | (?P<other>.)
""", re.VERBOSE)


def _tokens(text: str) -> list[tuple[str, str]]:
    out = []
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if kind in ("ws", "comment"):
            continue
        out.append((kind, match.group()))
        if len(out) > MAX_ITEMS * 4:
            raise ChangeAuditError("turtle: too many tokens")
    return out



def _expand(token: tuple[str, str], prefixes: dict[str, str]) -> str | None:
    kind, value = token
    if kind == "iri":
        return value[1:-1]
    if kind == "pname":
        prefix, _, local = value.partition(":")
        namespace = prefixes.get(prefix)
        if namespace is not None:
            return namespace + local.rstrip(".")
    return None


def shacl_term_audit(text: str) -> dict:
    """Classify every SHACL-namespace term a Turtle shapes graph uses."""
    tokens = _tokens(text)
    prefixes: dict[str, str] = {}
    counts: dict[str, int] = {}
    delta_forms: list[str] = []
    for index, token in enumerate(tokens):
        # Prefix bindings apply from their declaration onward (Turtle
        # semantics): a later redefinition must not rewrite earlier uses.
        kind, value = token
        is_decl = (kind == "punct" and value == "@" and index + 1 < len(tokens)
                   and tokens[index + 1] == ("word", "prefix")) or \
            (kind, value) == ("word", "PREFIX")
        if is_decl:
            j = index + 2 if value == "@" else index + 1
            if j + 1 < len(tokens) and tokens[j][0] == "pname" \
                    and tokens[j + 1][0] == "iri":
                prefixes[tokens[j][1].split(":", 1)[0]] = tokens[j + 1][1][1:-1]
            continue
        iri = _expand(token, prefixes)
        if iri is None or not iri.startswith(SH_NS):
            continue
        term = iri[len(SH_NS):]
        if not term:
            continue
        counts[term] = counts.get(term, 0) + 1
        if term in _LIST_FORM_TERMS and index + 1 < len(tokens) \
                and tokens[index + 1] == ("punct", "("):
            delta_forms.append(f"sh:{term} (list form)")
    known = sorted(t for t in counts if t in SHACL10_TERMS)
    draft = sorted(t for t in counts if t in SHACL12_TERMS)
    unknown = sorted(t for t in counts if t not in SHACL10_TERMS and t not in SHACL12_TERMS)
    return {
        "terms_used": len(counts),
        "occurrences": sum(counts.values()),
        "shacl10_terms": [f"sh:{t}" for t in known],
        "shacl12_terms": [f"sh:{t}" for t in draft],
        "unknown_terms": [f"sh:{t}" for t in unknown],
        "delta_forms": sorted(set(delta_forms)),
    }


# ---- Turtle triples (for the SHACL version diff and canonical hash) ---------

class _Triples:
    """Recursive-descent Turtle triple extraction over the lexer tokens.

    Blank nodes get structural ids from their outgoing triples, so the same
    anonymous shape hashes the same in both versions regardless of document
    order. Collections become ordered member lists. Anything the parser
    cannot read raises ChangeAuditError: a diff over a misread graph would
    grade silence as safety.
    """

    def __init__(self, text: str):
        self.tokens = _tokens(text)
        self.prefixes: dict[str, str] = {}
        self.pos = 0
        self.triples: list[tuple[str, str, str]] = []
        self._blank = 0

    def _peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else (None, None)

    def _next(self):
        token = self._peek()
        self.pos += 1
        return token

    def _expect(self, value: str):
        if self._next() != ("punct", value):
            raise ChangeAuditError(f"turtle: expected {value!r}")

    def parse(self) -> list[tuple[str, str, str]]:
        while self.pos < len(self.tokens):
            kind, value = self._peek()
            if (kind, value) == ("punct", "@") or (kind, value) in (
                    ("word", "PREFIX"), ("word", "BASE")):
                # Directive: skip to its terminating '.' (SPARQL-style has none;
                # the prefix IRI is the last token of the declaration).
                self._next()
                directive = value
                if value == "@":
                    directive = self._next()[1]  # prefix | base
                declared = []
                while self.pos < len(self.tokens) and self._peek()[0] in ("pname", "iri"):
                    declared.append(self._next())
                if directive in ("prefix", "PREFIX") and len(declared) == 2 \
                        and declared[0][0] == "pname" and declared[1][0] == "iri":
                    self.prefixes[declared[0][1].split(":", 1)[0]] = declared[1][1][1:-1]
                if self._peek() == ("punct", "."):
                    self._next()
                continue
            subject = self._node()
            self._predicate_object_list(subject)
            self._expect(".")
            if len(self.triples) > MAX_ITEMS:
                raise ChangeAuditError("turtle: too many triples")
        return self.triples

    def _node(self) -> str:
        kind, value = self._next()
        if kind in ("iri", "pname"):
            iri = _expand((kind, value), self.prefixes)
            if iri is None:
                raise ChangeAuditError("turtle: unbound prefix")
            return f"<{iri}>"
        if (kind, value) == ("punct", "["):
            self._blank += 1
            node = f"_:b{self._blank}"
            if self._peek() != ("punct", "]"):
                self._predicate_object_list(node)
            self._expect("]")
            return node
        if (kind, value) == ("punct", "("):
            members = []
            while self._peek() != ("punct", ")"):
                members.append(self._node())
            self._expect(")")
            return "(" + " ".join(members) + ")"
        if kind == "string":
            suffix = ""
            if self._peek() == ("punct", "^"):
                self._next()
                self._expect("^")
                datatype = self._node()
                suffix = f"^^{datatype}"
            elif self._peek() == ("punct", "@"):
                self._next()
                lang_kind, lang = self._next()
                if lang_kind not in ("word", "pname"):
                    raise ChangeAuditError("turtle: bad language tag")
                suffix = f"@{lang}"
            return value + suffix
        if kind == "number" or (kind, value) in (("word", "true"), ("word", "false")):
            return value
        raise ChangeAuditError(f"turtle: unexpected token {value!r}")

    def _predicate_object_list(self, subject: str):
        while True:
            kind, value = self._next()
            if (kind, value) == ("word", "a"):
                predicate = "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type>"
            elif kind in ("iri", "pname"):
                iri = _expand((kind, value), self.prefixes)
                if iri is None:
                    raise ChangeAuditError("turtle: unbound prefix")
                predicate = f"<{iri}>"
            else:
                raise ChangeAuditError(f"turtle: unexpected predicate {value!r}")
            while True:
                obj = self._node()
                self.triples.append((subject, predicate, obj))
                if self._peek() == ("punct", ","):
                    self._next()
                    continue
                break
            if self._peek() == ("punct", ";"):
                self._next()
                if self._peek() in (("punct", "."), ("punct", "]")):
                    return
                continue
            return


# Numeric SHACL parameters and the direction that tightens them.
_SHACL_TIGHTEN_UP = {"minCount", "minInclusive", "minExclusive", "minLength",
                     "qualifiedMinCount"}
_SHACL_TIGHTEN_DOWN = {"maxCount", "maxInclusive", "maxExclusive", "maxLength",
                       "qualifiedMaxCount"}


def _canonical_triples(text: str, *, stable_bounds: bool = False) -> list[tuple[str, str, str]]:
    """Triples with blank nodes replaced by a structural signature hash.

    With ``stable_bounds`` the signature of a blank node ignores the values
    of numeric bound parameters, so tightening ``sh:minCount`` on an
    anonymous property shape changes that one triple instead of renaming
    the whole shape in a version diff.
    """
    triples = _Triples(text).parse()
    outgoing: dict[str, list[tuple[str, str]]] = {}
    for subject, predicate, obj in triples:
        if subject.startswith("_:"):
            if stable_bounds and predicate.startswith(f"<{SH_NS}") and \
                    predicate[1:-1][len(SH_NS):] in _SHACL_TIGHTEN_UP | _SHACL_TIGHTEN_DOWN:
                continue
            outgoing.setdefault(subject, []).append((predicate, obj))

    def signature(node: str, seen: frozenset) -> str:
        if not node.startswith("_:") or node in seen:
            return node
        seen = seen | {node}
        parts = sorted(f"{p} {signature(o, seen)}" for p, o in outgoing.get(node, []))
        digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]
        return f"_:sig{digest}"

    return sorted({(signature(s, frozenset()), p, signature(o, frozenset()))
                   for s, p, o in triples})


def canonical_turtle_sha256(text: str) -> str:
    lines = [f"{s} {p} {o} ." for s, p, o in _canonical_triples(text)]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


# ---- Version diff -----------------------------------------------------------
# An inventory maps a member key ("orders.measure:total") to its attributes.
# The signature is the attribute set without the name, used for rename/move
# detection. Graders return (grade, reason) for a changed member.

def _signature(attrs: dict) -> tuple:
    return tuple(sorted((k, json.dumps(v, sort_keys=True, ensure_ascii=False))
                        for k, v in attrs.items()))


def _diff_inventories(old: dict, new: dict, grade_changed) -> dict:
    removed = sorted(set(old) - set(new))
    added = sorted(set(new) - set(old))
    changed = []
    for key in sorted(set(old) & set(new)):
        if old[key] != new[key]:
            grade, reason = grade_changed(key, old[key], new[key])
            changed.append({"member": key, "grade": grade, "reason": reason})
    # Rename/move: pair a removed with an added member of equal signature.
    # A unique signature match only: an ambiguous pairing is reported as the
    # deletion and addition it may be, never guessed into a rename.
    renames, moves = [], []
    added_by_sig: dict[tuple, list[str]] = {}
    for key in added:
        added_by_sig.setdefault(_signature(new[key]), []).append(key)
    still_removed, still_added = [], list(added)
    for key in removed:
        candidates = added_by_sig.get(_signature(old[key]), [])
        candidates = [c for c in candidates if c in still_added]
        if len(candidates) == 1:
            target = candidates[0]
            still_added.remove(target)
            leaf_old = key.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            leaf_new = target.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            entry = {"from": key, "to": target, "grade": "breaking"}
            (moves if leaf_old == leaf_new else renames).append(entry)
        else:
            still_removed.append(key)
    breaking = ([{"member": k, "grade": "breaking", "reason": "removed"}
                 for k in still_removed]
                + [c for c in changed if c["grade"] == "breaking"]
                + renames + moves)
    non_breaking = ([{"member": k, "grade": "non_breaking", "reason": "added"}
                     for k in still_added]
                    + [c for c in changed if c["grade"] != "breaking"])
    return {
        "old_members": len(old), "new_members": len(new),
        "breaking": breaking[:MAX_REPORTED],
        "non_breaking": non_breaking[:MAX_REPORTED],
        "renames": renames, "moves": moves,
        "breaking_count": len(breaking),
        "non_breaking_count": len(non_breaking),
        "truncated": len(breaking) > MAX_REPORTED or len(non_breaking) > MAX_REPORTED,
    }


def _load_json(text: str, what: str):
    try:
        return json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        raise ChangeAuditError(f"{what}: not a JSON document") from None


def _cube_inventory(text: str) -> dict:
    """Cube model JSON (generated model or /meta shape) -> member inventory."""
    document = _load_json(text, "cube model")
    cubes = document.get("cubes") if isinstance(document, dict) else None
    if not isinstance(cubes, list):
        raise ChangeAuditError("cube model: expected an object with a cubes list")
    inventory = {}
    for cube in cubes:
        if not isinstance(cube, dict) or not isinstance(cube.get("name"), str):
            raise ChangeAuditError("cube model: every cube needs a name")
        name = cube["name"]
        inventory[f"{name}"] = {"kind": "cube",
                                "public": cube.get("public", True),
                                "sql_table": cube.get("sql_table", cube.get("sqlTable", ""))}
        for section, kind in (("measures", "measure"), ("dimensions", "dimension"),
                              ("segments", "segment")):
            members = cube.get(section, [])
            if not isinstance(members, list):
                raise ChangeAuditError(f"cube model: {section} must be a list")
            for member in members:
                if not isinstance(member, dict) or not isinstance(member.get("name"), str):
                    raise ChangeAuditError(f"cube model: every {kind} needs a name")
                key = f"{name}.{kind}:{member['name']}"
                if key in inventory:
                    raise ChangeAuditError(f"cube model: duplicate member {key}")
                sql = member.get("sql", "")
                inventory[key] = {
                    "kind": kind,
                    "type": member.get("type", ""),
                    "public": member.get("public", True),
                    "sql_sha256": hashlib.sha256(str(sql).encode("utf-8")).hexdigest()[:16]
                    if sql else "",
                    "primary_key": bool(member.get("primary_key", member.get("primaryKey", False))),
                }
        for join in cube.get("joins", []) or []:
            if isinstance(join, dict) and isinstance(join.get("name"), str):
                inventory[f"{name}.join:{join['name']}"] = {
                    "kind": "join", "relationship": join.get("relationship", "")}
    if len(inventory) > MAX_ITEMS:
        raise ChangeAuditError("cube model: too many members")
    return inventory


def _grade_cube(key, old, new):
    if old.get("type") != new.get("type"):
        return "breaking", "type_changed"
    if old.get("sql_sha256") != new.get("sql_sha256") or \
            old.get("sql_table") != new.get("sql_table"):
        return "breaking", "definition_changed"
    if old.get("public") and not new.get("public"):
        return "breaking", "made_private"
    if old.get("primary_key") != new.get("primary_key"):
        return "breaking", "primary_key_changed"
    if old.get("relationship") != new.get("relationship"):
        return "breaking", "relationship_changed"
    return "non_breaking", "metadata_changed"


def _odcs_inventory(text: str) -> dict:
    """ODCS document (JSON, or this tool's YAML export) -> member inventory."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        document = _load_json(text, "odcs")
        schema = document.get("schema") if isinstance(document, dict) else None
    else:
        _header, sep, payload = text.partition("\nschema:\n")
        if not sep:
            raise ChangeAuditError("odcs: expected a JSON document or the sxc ODCS export")
        schema = _load_json(payload, "odcs")
    if not isinstance(schema, list):
        raise ChangeAuditError("odcs: schema must be a list")
    inventory = {}
    for entity in schema:
        if not isinstance(entity, dict) or not isinstance(entity.get("name"), str):
            raise ChangeAuditError("odcs: every schema object needs a name")
        name = entity["name"]
        inventory[name] = {"kind": "entity",
                           "physical_name": entity.get("physicalName", "")}
        for prop in entity.get("properties", []) or []:
            if not isinstance(prop, dict) or not isinstance(prop.get("name"), str):
                raise ChangeAuditError("odcs: every property needs a name")
            key = f"{name}.property:{prop['name']}"
            if key in inventory:
                raise ChangeAuditError(f"odcs: duplicate member {key}")
            inventory[key] = {
                "kind": "property",
                "logical_type": prop.get("logicalType", ""),
                "semantic_type": prop.get("semanticType", ""),
                "required": bool(prop.get("required", False)),
                "primary_key": bool(prop.get("primaryKey", False)),
                "unique": bool(prop.get("unique", False)),
            }
            for rule in prop.get("quality", []) or []:
                if isinstance(rule, dict) and isinstance(rule.get("name"), str):
                    query = str(rule.get("query", ""))
                    inventory[f"{key}#quality:{rule['name']}"] = {
                        "kind": "quality",
                        "must_be": rule.get("mustBe"),
                        "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
                        if query else "",
                    }
    if len(inventory) > MAX_ITEMS:
        raise ChangeAuditError("odcs: too many members")
    return inventory


def _grade_odcs(key, old, new):
    if old.get("logical_type") != new.get("logical_type") or \
            old.get("semantic_type") != new.get("semantic_type"):
        return "breaking", "type_changed"
    if not old.get("required") and new.get("required"):
        return "breaking", "required_added"
    if old.get("primary_key") != new.get("primary_key") or \
            old.get("unique") != new.get("unique"):
        return "breaking", "key_changed"
    if old.get("physical_name") != new.get("physical_name"):
        return "breaking", "physical_name_changed"
    if old.get("query_sha256") != new.get("query_sha256") or \
            old.get("must_be") != new.get("must_be"):
        return "breaking", "quality_bound_changed"
    return "non_breaking", "relaxed_or_metadata"


# Type widenings a reader survives; anything else is a breaking type change.
_DDL_WIDENING = {
    ("smallint", "integer"), ("smallint", "bigint"), ("integer", "bigint"),
    ("real", "double precision"), ("character varying", "text"),
    ("varchar", "text"), ("character", "text"), ("char", "text"),
}


def _ddl_inventory(text: str) -> dict:
    from .sql_intent_guard import parse_schema_ddl
    tables, uninterpreted = parse_schema_ddl(text)
    if uninterpreted or not tables:
        raise ChangeAuditError("ddl: no interpretable CREATE TABLE definitions "
                               "(ALTER TABLE is not interpreted; diff the full schema)")
    inventory = {}
    for table_name, table in tables.items():
        inventory[table_name] = {
            "kind": "table",
            "unique_keys": sorted("+".join(sorted(k)) for k in table.unique_keys),
        }
        for column_name, column in table.columns.items():
            inventory[f"{table_name}.column:{column_name}"] = {
                "kind": "column",
                "type": " ".join(str(column.sql_type).lower().split()),
                "not_null": bool(column.not_null),
            }
    if len(inventory) > MAX_ITEMS:
        raise ChangeAuditError("ddl: too many members")
    return inventory


def _grade_ddl(key, old, new):
    if old.get("unique_keys") != new.get("unique_keys"):
        return "breaking", "unique_keys_changed"
    old_type, new_type = old.get("type", ""), new.get("type", "")
    if old_type != new_type and (old_type, new_type) not in _DDL_WIDENING:
        return "breaking", "type_changed"
    if not old.get("not_null") and new.get("not_null"):
        return "breaking", "not_null_added"
    return "non_breaking", "widened_or_relaxed"




def _shacl_diff(old_text: str, new_text: str) -> dict:
    """Constraint-triple diff: adding a constraint breaks producers, removing
    one relaxes; a tightened numeric bound breaks, a relaxed one does not."""
    old = set(_canonical_triples(old_text, stable_bounds=True))
    new = set(_canonical_triples(new_text, stable_bounds=True))
    removed = sorted(old - new)
    added = sorted(new - old)
    # Pair a removed and added numeric bound on the same subject+predicate.
    breaking, non_breaking = [], []
    paired_added = set()
    for subject, predicate, obj in removed:
        term = predicate[1:-1].removeprefix(SH_NS) if predicate.startswith(f"<{SH_NS}") else ""
        partner = next((a for a in added
                        if a not in paired_added and a[0] == subject and a[1] == predicate), None)
        if term in _SHACL_TIGHTEN_UP | _SHACL_TIGHTEN_DOWN and partner is not None:
            paired_added.add(partner)
            try:
                old_value, new_value = float(obj), float(partner[2])
            except ValueError:
                breaking.append({"member": f"{subject} sh:{term}",
                                 "grade": "breaking", "reason": "bound_changed"})
                continue
            tightened = (new_value > old_value if term in _SHACL_TIGHTEN_UP
                         else new_value < old_value)
            entry = {"member": f"{subject} sh:{term}",
                     "grade": "breaking" if tightened else "non_breaking",
                     "reason": "bound_tightened" if tightened else "bound_relaxed"}
            (breaking if tightened else non_breaking).append(entry)
        else:
            non_breaking.append({"member": f"{subject} {predicate} {obj}",
                                 "grade": "non_breaking", "reason": "constraint_removed"})
    for subject, predicate, obj in added:
        if (subject, predicate, obj) in paired_added:
            continue
        breaking.append({"member": f"{subject} {predicate} {obj}",
                         "grade": "breaking", "reason": "constraint_added"})
    return {
        "old_members": len(old), "new_members": len(new),
        "breaking": breaking[:MAX_REPORTED],
        "non_breaking": non_breaking[:MAX_REPORTED],
        "renames": [], "moves": [],
        "breaking_count": len(breaking),
        "non_breaking_count": len(non_breaking),
        "truncated": len(breaking) > MAX_REPORTED or len(non_breaking) > MAX_REPORTED,
    }


_INVENTORIES = {
    "cube": (_cube_inventory, _grade_cube),
    "odcs": (_odcs_inventory, _grade_odcs),
    "ddl": (_ddl_inventory, _grade_ddl),
}


def version_diff(kind: str, old_text: str, new_text: str) -> dict:
    if kind == "shacl":
        return _shacl_diff(old_text, new_text)
    if kind not in _INVENTORIES:
        raise ChangeAuditError(f"kind: expected one of cube, odcs, shacl, ddl")
    inventory, grader = _INVENTORIES[kind]
    return _diff_inventories(inventory(old_text), inventory(new_text), grader)


# ---- Conversion loss report -------------------------------------------------

def _canonical_json_sha256(payload) -> str:
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def conversion_loss(cfg) -> dict:
    """Losses of every offline converter, with canonical artifact hashes.

    Each converter runs twice; differing canonical hashes are reported as a
    reproducibility finding in the returned dict, never silently accepted.
    """
    from . import odcs, ossie, shapes
    losses: list[dict] = []
    artifacts: dict[str, dict] = {}

    def record(name, generate, canonical):
        first, second = generate(), generate()
        digest_first, digest_second = canonical(first), canonical(second)
        artifacts[name] = {"sha256": digest_first,
                           "reproducible": digest_first == digest_second}
        return first

    ttl_text, skipped = record("shapes_ttl", lambda: shapes.shapes_ttl(cfg),
                               lambda pair: canonical_turtle_sha256(pair[0]))
    for shape_id in skipped:
        losses.append({"converter": "shapes_ttl", "kind": "shape_not_carried",
                       "id": shape_id, "reason": "sql_violation_has_no_shacl_form"})

    odcs_text = record("odcs", lambda: odcs.export_yaml(cfg),
                       lambda text: _canonical_json_sha256(
                           json.loads(text.partition("\nschema:\n")[2])))
    audited = odcs.audit_export(cfg, odcs_text)
    for shape_id in audited["unsupported_shapes"]:
        losses.append({"converter": "odcs", "kind": "shape_not_carried",
                       "id": shape_id, "reason": "no_numeric_bound_to_export"})
    for shape_id in audited["partial_shapes"]:
        losses.append({"converter": "odcs", "kind": "shape_partially_carried",
                       "id": shape_id, "reason": "only_the_numeric_bound_is_exported"})
    for measure in audited["partial_measures"]:
        losses.append({"converter": "odcs", "kind": "measure_partially_carried",
                       "id": measure, "reason": "filter_values_omitted"})
    if audited["declared_measures"] > audited["measures"]:
        losses.append({"converter": "odcs", "kind": "measures_not_carried",
                       "id": "", "reason": "not_over_a_table",
                       "count": audited["declared_measures"] - audited["measures"]})

    ossie_text = record("ossie", lambda: ossie.export_yaml(cfg),
                        lambda text: _canonical_json_sha256(
                            json.loads(text.partition("semantic_model:\n")[2])))
    ossie_audited = ossie.audit_export(cfg, ossie_text)
    for measure in ossie_audited["measures_without_metric"]:
        losses.append({"converter": "ossie", "kind": "measure_not_carried",
                       "id": measure, "reason": "no_metric_form"})
    for measure in ossie_audited["partial_measures"]:
        losses.append({"converter": "ossie", "kind": "measure_partially_carried",
                       "id": measure, "reason": "filter_values_omitted"})
    for relationship in ossie_audited["omitted_relationships"]:
        losses.append({"converter": "ossie", "kind": "relationship_not_carried",
                       "id": relationship, "reason": "multi_column_target_key"})
    for kind, count_key in (("shape_not_carried", "omitted_shapes_count"),
                            ("hierarchy_not_carried", "omitted_hierarchies_count"),
                            ("gold_not_carried", "omitted_gold_count"),
                            ("owl_not_carried", "omitted_owl_count")):
        if ossie_audited[count_key]:
            losses.append({"converter": "ossie", "kind": kind, "id": "",
                           "reason": "outside_the_export_projection",
                           "count": ossie_audited[count_key]})

    losses.sort(key=lambda item: (item["converter"], item["kind"], item["id"]))
    return {
        "losses": losses[:MAX_REPORTED],
        "loss_count": len(losses),
        "truncated": len(losses) > MAX_REPORTED,
        "artifacts": artifacts,
        "reproducible": all(a["reproducible"] for a in artifacts.values()),
    }


# ---- Stage ------------------------------------------------------------------

def _mode(args) -> str:
    modes = [name for name, chosen in (
        ("shapes", bool(getattr(args, "shapes", None))),
        ("version_diff", bool(getattr(args, "old", None) or getattr(args, "new", None))),
        ("conversion_loss", bool(getattr(args, "conversion_loss", False))),
    ) if chosen]
    if len(modes) != 1:
        raise StageError("change-audit: choose exactly one of --shapes FILE, "
                         "--old FILE --new FILE --kind KIND, or --conversion-loss",
                         EXIT_CONFIG)
    mode = modes[0]
    if mode == "version_diff" and not (args.old and args.new and args.kind):
        raise StageError("change-audit: --old, --new and --kind belong together",
                         EXIT_CONFIG)
    if mode != "shapes" and getattr(args, "allow_shacl12", False):
        raise StageError("change-audit: --allow-shacl12 belongs to --shapes", EXIT_CONFIG)
    if mode != "version_diff" and (getattr(args, "allow_breaking", False)
                                   or getattr(args, "kind", None)):
        raise StageError("change-audit: --kind and --allow-breaking belong to "
                         "--old/--new", EXIT_CONFIG)
    if mode != "conversion_loss" and getattr(args, "require_no_loss", False):
        raise StageError("change-audit: --require-no-loss belongs to "
                         "--conversion-loss", EXIT_CONFIG)
    return mode


def prepare_run(args, out):
    _mode(args)
    if out is None:
        return
    target = Path(out) / "change_audit" / "result.json"
    for value in (getattr(args, "shapes", None), getattr(args, "old", None),
                  getattr(args, "new", None)):
        if not value:
            continue
        source = Path(value)
        if source.resolve() == target.resolve() or (
                source.exists() and target.exists() and source.samefile(target)):
            raise StageError("--out: the stage would write over its input file",
                             EXIT_CONFIG)


def _read_input(value: str, option: str) -> tuple[str, str]:
    path = Path(value)
    try:
        raw = path.read_bytes()
    except OSError:
        raise StageError(f"{option} {path.name}: no such file (check the path; "
                         "nothing was run)", EXIT_CONFIG) from None
    if len(raw) > MAX_INPUT_BYTES:
        raise ChangeAuditError(f"{option}: input over {MAX_INPUT_BYTES} bytes")
    try:
        return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()
    except UnicodeDecodeError:
        raise ChangeAuditError(f"{option}: input is not UTF-8") from None


def run(cfg, args, out):
    mode = _mode(args)
    res = Result("change_audit")
    try:
        if mode == "shapes":
            text, digest = _read_input(args.shapes, "--shapes")
            found = shacl_term_audit(text)
            res.inputs = {"change_audit": {"mode": mode, "shapes_sha256": digest,
                                           "allow_shacl12": bool(args.allow_shacl12)}}
            unknown = found["unknown_terms"]
            draft = found["shacl12_terms"] + found["delta_forms"]
            if unknown:
                res.add("change_audit:shacl_terms", "fail", "",
                        unknown_terms=unknown[:MAX_REPORTED],
                        unknown_count=len(unknown), **{
                            k: found[k] for k in ("terms_used", "occurrences")})
            elif draft and not args.allow_shacl12:
                res.add("change_audit:shacl_terms", "fail", "",
                        shacl12_terms=found["shacl12_terms"],
                        delta_forms=found["delta_forms"],
                        reason="shacl12_working_draft_terms_not_declared_supported",
                        terms_used=found["terms_used"],
                        occurrences=found["occurrences"])
            else:
                res.add("change_audit:shacl_terms", "pass", "",
                        terms_used=found["terms_used"],
                        occurrences=found["occurrences"],
                        shacl12_terms=found["shacl12_terms"],
                        delta_forms=found["delta_forms"],
                        allow_shacl12=bool(args.allow_shacl12))
            res.not_proven.append(
                "change-audit: the term audit classifies vocabulary, not "
                "semantics; a shapes graph of known terms can still be "
                "ill-formed, and SHACL 1.2 is a Working Draft")
        elif mode == "version_diff":
            old_text, old_digest = _read_input(args.old, "--old")
            new_text, new_digest = _read_input(args.new, "--new")
            found = version_diff(args.kind, old_text, new_text)
            res.inputs = {"change_audit": {
                "mode": mode, "kind": args.kind, "old_sha256": old_digest,
                "new_sha256": new_digest,
                "allow_breaking": bool(args.allow_breaking)}}
            failed = found["breaking_count"] > 0 and not args.allow_breaking
            res.add("change_audit:version_diff", "fail" if failed else "pass", "",
                    kind=args.kind, **found)
            if failed:
                res.next_safe_action = ("review the breaking members; pass "
                                        "--allow-breaking only when the break is "
                                        "intended and announced")
            res.not_proven.append(
                "change-audit: the grade is a declaration-level judgment over "
                "the parsed inventory; it does not prove both versions return "
                "the same values on real data")
        else:
            if cfg is None:
                raise StageError("change-audit --conversion-loss needs --config",
                                 EXIT_CONFIG)
            found = conversion_loss(cfg)
            res.inputs = {"change_audit": {
                "mode": mode, "require_no_loss": bool(args.require_no_loss)}}
            failed = bool(args.require_no_loss and found["loss_count"])
            res.add("change_audit:conversion_loss",
                    "fail" if failed else "pass", "", **found)
            res.add("change_audit:reproducibility",
                    "pass" if found["reproducible"] else "fail", "",
                    artifacts={name: a["sha256"]
                               for name, a in found["artifacts"].items()})
            res.not_proven.append(
                "change-audit: the loss report covers the offline converters "
                "(shapes.ttl, ODCS, Ossie); the Cube model needs a database "
                "catalog and is not covered here")
    except ChangeAuditError as exc:
        res.add(f"change_audit:{mode}", "fail", "", reason=str(exc))
    return res
