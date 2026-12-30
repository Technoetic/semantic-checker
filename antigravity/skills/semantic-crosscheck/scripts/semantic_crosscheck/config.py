"""crosscheck.toml: the single source of truth for every stage.

The agent edits this file, never the generated SQL/YAML. Validation errors raise StageError(exit 2) and
name the offending entry (config_ref) so failures can be traced back to the configuration.

Credentials never live here: the *_dsn_env keys hold the NAME of an environment variable. A DSN pasted into one of
them is refused without repeating it, because messages reach results, reports and the agent's console. Numbers are
type-checked here so a wrong type is a configuration error naming its entry, not a crash in a later stage.
"""

import datetime
import itertools
import re
import tomllib
import urllib.parse
from dataclasses import MISSING, dataclass, field, fields, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path, PureWindowsPath

from . import astra_spec, evidence, ident, periods
from . import parameter_pairs
from .result import EXIT_CONFIG, StageError

AGGS = ("sum", "count", "min", "max", "avg", "count_distinct")               # over a column of one table
COMPOSED = {"combine": ("terms",), "ratio": ("numerator", "denominator")}    # made of other measures: what each names
NOT_ADDITIVE = ("avg", "count_distinct", "ratio")   # the values of two keys say nothing about both keys together
BOUNDS = ("min_inclusive", "min_exclusive", "max_inclusive", "max_exclusive")
MAX_DECIMALS = 20
DEFINED_KINDS = ("has_child", "has_parent", "contains_class", "class_with_child", "class_used_as_part")
STRATA = ("top", "mid", "leaf", "leaf_parent", "deep", "shared", "empty")
CUBE_VERSION = "1.8.47"           # the adapter's package-lock and native hashes are pinned to this release
PAIR_KEY_CAP = 2000              # keys per V3 pair query (shape_q: the sample and chunk size); the least budget
# How large a hierarchy verify re-calculates (closure_oracle.Limits, whose defaults these are). references/config.md gives
# the time and the memory that were measured at these numbers.
CLOSURE_LIMITS = {"closure_max_lines": 1_000_000, "closure_max_nodes": 200_000, "closure_max_pairs": 2_000_000,
                  "closure_max_operations": 30_000_000}
CLOSURE_LIMIT_FACTOR = 10        # a limit can be raised to this many times its default
TABLES = ("version", "source", "entities", "hierarchies", "shapes", "measures", "ontology", "cube", "verify", "gold",
          "semantic_preflight", "data_rules", "decisions", "prior_insights", "findings", "claims", "universes", "census",
          "challenge", "pairs")
DATA_RULES_KEYS = ("file", "views", "require_examples", "max_export_rows", "max_rule_rows")
DATA_RULES_MAX_ROWS = 2000000    # upper bound of max_export_rows and max_rule_rows
EXPECT_SOURCES = ("authored", "captured")
GOLD_OBSERVATION = ("disclose", "require")   # verify.gold_observation: disclosure only (default) or check statuses
DOCTOR_OBSERVATION = ("disclose", "require") # verify.doctor_observation: optional disclosure (default) or required in report
DATA_FINGERPRINT = ("require", "disclose", "off")   # source.data_fingerprint: changed source data stops a pass (default) or is said
EXPECT_KEYS = ("source", "spec", "params", "rows", "partial", "fixture_sha256", "spec_source")
NULL_CELL = {"null": True}       # TOML has no NULL: an expected cell written { null = true } is SQL NULL
_SCALARS = (str, int, float, datetime.date, datetime.time)   # bool is an int and datetime a date: both accepted
_MEMBER = re.compile(r"^[a-z_][a-z0-9_]{0,62}\.[a-z_][a-z0-9_]{0,62}$")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_IRI = re.compile(r"https?://(?:(?!\)\()[^\s\x00-\x1f\x7f<>\"{}|\\^`])+[#/]")     # owlready2 splits HermiT's answer at ")("
_ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-/]{0,60}")
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_PLAIN_KEY = re.compile(r"[a-z_]{1,40}")   # an unknown key of this form is repeated in the message; a pasted secret is not
# What to do about a name in the database that this file cannot hold. For the name of an entry a view is no way out.
_COLUMN_VIEW = "make a view that gives the column such a name (or holds the calculated value) and name the view as the table of the entity"
_TABLE_VIEW = ("Schemas and tables are named in lower case with letters, digits and underscores: make a view with such a name, in a "
               "schema with such a name, and name the view as the table of the entity")


def _err(ref: str, msg: str):
    raise StageError(f"crosscheck.toml [{ref}]: {msg}", EXIT_CONFIG)


def _int(ref: str, v, lo: int | None = None, hi: int | None = None) -> int:
    """An integer setting (booleans and floats refused) within [lo, hi]."""
    if lo is not None and hi is not None:
        want = f"an integer {lo}..{hi}"
    else:
        want = "an integer" + (f" >= {lo}" if lo is not None else "")
    if isinstance(v, bool) or not isinstance(v, int):
        _err(ref, f"must be {want} (got {type(v).__name__})")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        _err(ref, f"must be {want}")
    return v


def _env_name(ref: str, v) -> str:
    """The name of the environment variable holding a DSN; the value itself is never echoed (it may be a DSN)."""
    if isinstance(v, str) and _ENV_NAME.fullmatch(v):
        return v
    looks = isinstance(v, str) and ("://" in v or "@" in v)
    _err(ref, "must be the NAME of an environment variable that holds the DSN, for example \"SXC_PG_DSN\""
              + (" (the value looks like a DSN: move it into that environment variable)" if looks else ""))


def _credentials(raw: dict):
    for section in ("source", "cube"):
        table = raw.get(section, {})
        for k in table if isinstance(table, dict) else ():
            if "password" in k.lower() or k.lower() == "dsn":
                _err(f"{section}.{k}", "credentials are never stored in the config: put the DSN in an environment "
                                       "variable and set dsn_env to the NAME of that variable, for example "
                                       "dsn_env = \"SXC_PG_DSN\"")


def _top_level(raw: dict):
    if "output" in raw:
        _err("output", "the [output] table was removed (output.show_rows was never implemented): delete it")
    unknown = sorted(set(raw) - set(TABLES))
    if unknown:
        _err(unknown[0], f"unknown top-level key (expected {', '.join(TABLES)})")


def _id(ref: str, name, made: str = "") -> None:
    """An id of the configuration: a plain identifier, short enough for the longest name that is made from it (naming.py),
    given as `made` with {} for the id. PostgreSQL ends a name after 63 characters."""
    longest = 63 - len(made.format(""))
    if isinstance(name, str) and len(name) > longest:
        _err(ref, f"the name has {len(name)} characters, at most {longest} are allowed"
                  + (f", because {made.format('<name>')} is made from it and PostgreSQL ends a name after 63" if made else ""))
    _name(ref, name)


def _name(ref: str, value, check=ident.check, way_out: str = ""):
    """What ident.check or ident.split makes of the name of a schema, table, column or parameter, refused with the entry in
    which it stands. `way_out` says what to do about a name in the database that is written otherwise, or a calculated value."""
    try:
        return check(value)
    except ident.IdentError as e:
        _err(ref, f"{e}. {way_out}" if way_out and isinstance(value, str) and value.strip() else str(e))


def _column(ref: str, value):
    return _name(ref, value, way_out=f"Columns are named in lower case with letters, digits and underscores: {_COLUMN_VIEW}")


def _known_keys(table: dict, allowed: tuple[str, ...], ref: str, required: tuple[str, ...] = ()):
    """Reject unimplemented options without echoing values or arbitrary quoted key text, then missing required keys."""
    if not isinstance(table, dict):
        _err(ref, "must be a table")
    unknown = sorted(set(table) - set(allowed))
    if unknown:
        plain = [key for key in unknown if _PLAIN_KEY.fullmatch(key)]
        _err(ref, " ".join(["unknown configuration key" + "s" * (len(plain) > 1), *([", ".join(plain)] if plain else [])])
                  + f" (allowed: {', '.join(allowed)})")
    missing = [key for key in required if key not in table]
    if missing:
        _err(ref, f"missing required key(s): {', '.join(missing)}")


def _check_keys(table: dict, cls, ref: str):
    """_known_keys for a table whose keys are the fields of a dataclass; a [<table>.<name>] entry has its name outside."""
    named = () if cls in (Shape, Gold) else ("name",)
    keys = {f.name: f.name.rstrip("_") for f in fields(cls) if f.name not in named}
    required = [keys[f.name] for f in fields(cls) if f.name in keys and f.default is MISSING and f.default_factory is MISSING]
    _known_keys(table, tuple(keys.values()), ref, tuple(required))


def _named_tables(raw: dict, section: str) -> dict:
    """[<section>.<name>] entries as {name: table}."""
    found = raw.get(section, {})
    if not isinstance(found, dict):
        _err(section, f"write each entry as a table with its name, [{section}.<name>]")
    return found


def _table_array(raw: dict, section: str) -> list:
    """[[<section>]] entries as a list of tables."""
    found = raw.get(section, [])
    if not isinstance(found, list) or not all(isinstance(entry, dict) for entry in found):
        _err(section, f"write each entry as [[{section}]]")
    return found


def _all(kind, v) -> bool:
    return isinstance(v, list) and all(isinstance(entry, kind) for entry in v)


_FITS = {   # what a key must hold, in the words of the message -> the test
    "a string": lambda v: isinstance(v, str),
    "a string of the form schema.table": lambda v: isinstance(v, str) and v.count(".") == 1,
    "a number": lambda v: isinstance(v, (int, float, str)),   # true and a string have their own message (_decimal)
    "a list": lambda v: isinstance(v, list),
    "a list of strings": lambda v: _all(str, v),
    "a list of tables": lambda v: _all(dict, v),
    "a string or a list of strings": lambda v: isinstance(v, str) or _all(str, v),
    "a table": lambda v: isinstance(v, dict),
    "a table of strings": lambda v: isinstance(v, dict) and _all(str, [*v.values()]),
    "a table of lists": lambda v: isinstance(v, dict),        # an entry that is no list has its own (_filter_values)
}
# The keys that are used without a check of their type, per table; * is a name or a position. A wrong type there ends in an
# error of Python, in a message about another entry, or in one that repeats the value.
_TYPES = {
    "source": {"a list of strings": "schemas", "a string": "output_schema"},
    "entities.*": {"a string of the form schema.table": "table", "a list of strings": "key"},
    "hierarchies.*": {"a string": "edge node parent child"},
    "shapes.*": {"a string": "id target path class", "a number": "min_exclusive min_inclusive max_inclusive"},
    "measures.*": {"a string": "entity column by date_column node", "a table of lists": "filter filter_normalized"},
    "ontology": {"a string": "hierarchy class_column", "a table of strings": "classes", "a list of strings": "no_children",
                 "a list of tables": "defined"},
    "ontology.defined.*": {"a string": "name class"},
    "gold.*": {"a string": "id sql", "a string or a list of strings": "key", "a table": "cube_query params", "a table of strings": "map",
               "a list of strings": "zero_if_null", "a list of tables": "param_sets"},
    "gold.*.cube_query": {"a list of strings": "dimensions measures", "a list of tables": "timeDimensions"},
    "gold.*.cube_query.timeDimensions.*": {"a string": "dimension"},
    "gold.*.params.*": {"a list of strings": "strata", "a string": "values_of hierarchy", "a list": "values"},
    "universes.*": {"a table of strings": "decisions"},
}


def _walk(node, path: tuple = ()):
    """(path, value) for everything in a parsed document, at most eight levels deep."""
    for key, value in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
        yield (*path, key), value
        if len(path) < 7:
            yield from _walk(value, (*path, key))


def _place(raw: dict, path) -> str:
    """A path of the document as the messages write it: measures.on_hand, gold[0] stock params.p."""
    place = "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in path)[1:]
    entry = raw[path[0]][path[1]] if len(path) > 1 and path[0] in ("shapes", "gold") else None
    name = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        return place
    head, _, rest = place.partition("]")
    return f"{head}] {name} {rest.lstrip('.')}".rstrip()


def _wrong_type(raw: dict) -> tuple[str, str] | None:
    """The place of the first value of a wrong type and what its key must hold. An entry whose own name is refused is left out."""
    for (*table, key), value in _walk(raw):
        for pattern, wanted in _TYPES.items():
            names = pattern.split(".")
            if len(names) == len(table) and all(part == name or name == "*" and (isinstance(part, int) or _NAME.fullmatch(part))
                                                for part, name in zip(table, names)):
                for kind, keys in wanted.items():
                    if key in keys.split() and not _FITS[kind](value):
                        return _place(raw, table), f"{key} must be {kind}"
    return None


def _decimal(ref: str, v) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        _err(ref, f"bound must be a number, got {v!r}")
    try:
        return Decimal(str(v))
    except InvalidOperation:
        _err(ref, f"bound must be a number, got {v!r}")


def _iri(ref: str, v) -> str:
    """A base IRI in ASCII. Java writes HermiT's answer in the character set of the system and owlready2 reads it as
    UTF-8. Where the two differ, as on most Windows systems, other letters are lost, the names in the answer match
    nothing and correct rows fail V5."""
    if not isinstance(v, str):
        _err(ref, 'write the address as text in quotes, such as "https://example.org/parts#"')
    if not v.isascii():
        encoded = urllib.parse.quote(v, safe="%:/?#[]@!$&'()*+,;=")       # a host name would need punycode instead
        usable = all(part.isascii() for part in v.split("/")[:3]) and _IRI.fullmatch(encoded)
        _err(ref, "only ASCII characters are possible here, because other letters can get lost in the answer of the "
                  f"reasoner. Write for example https://example.org/parts#{f' or {encoded}' if usable else ''}")
    if not _IRI.fullmatch(v):
        _err(ref, "iri must be an http(s) IRI ending with # or /, without spaces, quotes, )( or any of <>{}|\\^`")
    return v


@dataclass
class Source:
    dsn_env: str = "SXC_PG_DSN"
    owner_dsn_env: str = "SXC_PG_OWNER_DSN"
    schemas: list = field(default_factory=list)
    output_schema: str = "sxc_out"
    statement_timeout_ms: int = 60000
    data_revision_sql_file: str = ""  # optional query returning exactly one nonempty text revision
    runtime_evidence: bool = False  # opt in to actual full-pipeline runtime boundary probes
    data_fingerprint: str = "require"  # origin.py: does a pass need the source data the checks read? (DATA_FINGERPRINT)


@dataclass(frozen=True)
class Lookup:
    """The row of another entity, or of the same one, that each row of an entity names by its key. Only measures read it."""
    name: str
    entity: str                    # the entity that is looked up
    by: tuple = ()                 # what holds its key, in the order of the key: own columns or <lookup>.<column>
    only_row: bool = False         # the looked-up table holds one row, which belongs to every row


@dataclass
class Entity:
    name: str
    table: str
    key: list
    allow_empty: bool = False      # true: build accepts a relation without a row (source:rows) and says so
    lookup: dict = field(default_factory=dict)              # name -> Lookup

    def joined(self, columns) -> list:
        """The lookups that these columns need, in the order in which their rows can be found."""
        return joined(self.lookup, columns)


def joined(lookups: dict, columns) -> list[Lookup]:
    """The lookups that these columns need, each once, and one that another goes on from before it."""
    found: dict[str, Lookup] = {}

    def add(column: str):
        name, dot, _ = column.partition(".")
        if dot and name not in found:
            for held in lookups[name].by:
                add(held)
            found[name] = lookups[name]
    for column in columns:
        add(column)
    return list(found.values())


@dataclass
class Hierarchy:
    name: str
    edge: str          # entity holding parent/child rows
    node: str          # entity whose (single-column) key identifies nodes
    parent: str
    child: str
    quantity: str = ""        # empty: the lines have no quantity, and every line counts as 1
    max_depth: int = 32
    on_cycle: str = "error"   # error | report
    decision: str = ""        # optional ASTRA decision selection "<decision>.<option>"
    allow_empty: bool = False      # true: build accepts an edge table in which no row has both ends (source:rows)


@dataclass
class Shape:
    id: str
    target: str
    path: str = ""
    class_: str = ""                 # referential: value must be a key of this entity
    min_exclusive: object = None     # Decimal after validation
    min_inclusive: object = None
    max_inclusive: object = None
    sql_violation: str = ""          # trusted SQL predicate over alias t; listed in reports as trusted SQL
    severity: str = "violation"      # violation | warning
    fk_ddl: str = "none"             # none | review_only (written to a file, never executed)
    decision: str = ""               # optional ASTRA decision selection "<decision>.<option>"


@dataclass
class Measure:
    name: str
    entity: str = ""                 # entity, column, agg and by are required unless agg is one of COMPOSED
    column: str = ""
    agg: str = ""
    by: str = ""                     # grain column (values are node keys)
    filter: dict = field(default_factory=dict)              # exact match on raw values
    filter_normalized: dict = field(default_factory=dict)   # match on upper(btrim(col)); values must be upper/trimmed
    date_column: str = ""            # row-level cube with a time dimension (for date-window queries)
    closure_join: str = ""           # "" | "ancestor" | "descendant": join this measure to the closure cube
    node: str = ""                   # entity whose key `by` refers to (default: the node entity of the only hierarchy)
    decision: str = ""               # optional ASTRA decision selection "<decision>.<option>"
    filter_not: dict = field(default_factory=dict)          # like SQL <>: rows with one of these values or NULL are left out
    filter_range: dict = field(default_factory=dict)        # column -> {bound of BOUNDS: Decimal or date after validation}
    timezone: str = ""               # the days of date_column (timestamp with time zone) are days of this zone, not UTC days
    terms: dict = field(default_factory=dict)               # combine: measure -> factor (Decimal after validation)
    numerator: str = ""              # ratio: a sum, count or combine measure
    denominator: str = ""
    scale: object = 1                # ratio: the quotient is multiplied by it (Decimal after validation)
    factor: str = ""                 # sum, avg: a column; the value of each row is multiplied by it
    divisor: str = ""                # sum, avg: a column; the value of each row is divided by it
    parts: list = field(default_factory=list, metadata={"derived": True})   # combine, ratio: the Parts (check_measures)
    lookups: dict = field(default_factory=dict, metadata={"derived": True})  # those of its entity: name -> Lookup
    node_defaulted = False           # whether node was left out; no annotation, so no key of the table

    @property
    def columns(self) -> list:
        """The columns that a measure over a table reads, each once: those of its table, and <lookup>.<column>."""
        named = [self.column, self.by, self.date_column, *self.filter, *self.filter_normalized, *self.filter_not, *self.filter_range,
                 self.factor, self.divisor]
        return list(dict.fromkeys(c for c in named if c))

    @property
    def joined(self) -> list[Lookup]:
        """The lookups that a measure over a table reads, in the order in which their rows can be found."""
        return joined(self.lookups, self.columns)

    @property
    def dated(self) -> bool:
        """Whether the cube of this measure holds single rows with a date. It is then joined to no other cube."""
        return bool(self.date_column) or any(part.measure.date_column for part in self.parts)

    @property
    def zone(self) -> str:
        """The time zone whose days a dated measure has, or "" for days in UTC."""
        return self.timezone or next((part.measure.timezone for part in self.parts), "")

    @property
    def extras(self) -> dict:
        """What v0.68.0 added to measures and this one uses, as plain values. A digest over a measure includes it only when
        there is something in it, so that it stays what it was for every other measure."""
        def plain(value) -> str:
            return f"{value.normalize():f}" if isinstance(value, Decimal) else str(value)
        found = {"filter_not": self.filter_not, "timezone": self.timezone,
                 "filter_range": {column: {bound: plain(v) for bound, v in bounds.items()}
                                  for column, bounds in self.filter_range.items()},
                 "terms": {name: plain(factor) for name, factor in self.terms.items()}, "numerator": self.numerator,
                 "denominator": self.denominator, "scale": plain(self.scale) if self.agg == "ratio" else "",
                 "factor": self.factor, "divisor": self.divisor, "lookup": {found.name: declared(found) for found in self.joined}}
        return {name: value for name, value in found.items() if value}

    @property
    def sources(self) -> list:
        """The measures over a table that this measure is made of: itself, or its parts, each once."""
        return list({part.measure.name: part.measure for part in self.parts}.values()) or [self]


def declared(lookup: Lookup) -> dict:
    """A lookup as plain values, for a digest or an export."""
    return {"entity": lookup.entity, **({"only_row": True} if lookup.only_row else {"by": list(lookup.by)})}


@dataclass(frozen=True)
class Part:
    """One sum or count measure in a combine or ratio measure. A combine inside a ratio is taken apart into its terms."""
    role: str              # term, numerator or denominator
    factor: Decimal
    measure: Measure


@dataclass
class Defined:
    name: str
    kind: str
    cls: str = ""


@dataclass
class Ontology:
    iri: str = "https://example.org/sxc#"
    hierarchy: str = ""
    class_column: str = ""
    classes: dict = field(default_factory=dict)        # column value -> OWL class name
    no_children: list = field(default_factory=list)    # column values whose items may not have children (axioms)
    defined: list = field(default_factory=list)


@dataclass
class Param:
    name: str
    strata: list = field(default_factory=list)   # hierarchy strata (STRATA) sampled from node ids
    values_of: str = ""                          # "entity.column": every distinct non-null value
    values: list = field(default_factory=list)   # explicit values
    hierarchy: str = ""                          # for strata (default: the only hierarchy)


@dataclass
class Expect:
    """One [[gold.expect]] case: literal expected rows of the gold query on a dedicated fixture (the expect stage)."""
    source: str                    # authored (written from the specification named by spec) | captured (from a run)
    rows: list                     # expected output rows keyed by gold column; a NULL cell is None
    spec: str = ""                 # where in the business specification the rows come from (required when authored)
    params: dict = field(default_factory=dict)   # the gold query's parameter values for this case
    partial: bool = False          # compare only the columns the rows name (every key column among them)
    fixture_sha256: str = ""       # optional pin: expect:fixture's fixture_sha256 of the fixture the rows were written for
    spec_source: object = None     # optional authored opaque-byte source binding (knowledge_sources.SourceBinding)


@dataclass
class Gold:
    id: str
    sql: str                       # path relative to the config file
    key: list                      # gold column(s) forming a unique row key ("key" may be a string in TOML)
    cube_query: dict = field(default_factory=dict)
    map: dict = field(default_factory=dict)            # every gold column -> Cube member
    zero_if_null: list = field(default_factory=list)   # gold columns the gold SQL coalesces to 0 (Cube null counts as 0)
    params: dict = field(default_factory=dict)         # param name -> Param (at most one swept parameter)
    param_sets: list = field(default_factory=list)     # explicit list of {param: value} dicts (multi-parameter queries)
    expect: list = field(default_factory=list)         # [[gold.expect]] cases (Expect), checked only by the expect stage
    pair_domain: dict | None = None                    # independent finite domain for V2 pair coverage
    decision: str = ""                                 # optional ASTRA decision selection "<decision>.<option>"
    decimals: dict = field(default_factory=dict)       # gold column -> decimals that the gold SQL rounds it to

    def sql_path(self, cfg: "Config") -> Path:
        return cfg.base_dir() / self.sql


@dataclass
class Cube:
    version: str = CUBE_VERSION
    port: int = 0                  # 0 = ephemeral port chosen by the adapter
    dsn_env: str = ""              # default: source.dsn_env (sessions are forced read-only)
    startup_timeout_s: int = 90
    query_timeout_s: int = 120


@dataclass
class Verify:
    sweep_k: int = 40              # parameter values per gold query, spread over its strata
    seed: int = 7                  # deterministic sampling
    mutation_operators: object = "default"   # "default" or a list of at least one operator name
    mutant_bindings: int = 3       # bindings per stratum replayed against each mutant
    mutant_max_items: int = 10000  # logical suite items per mutant, including pair chunks and NULL groups
    mutant_observation: str = "first"  # "all": observe later items without changing the first non-pass verdict
    shacl_max_rows: int = 200000
    owl_max_individuals: int = 50000
    hermit_timeout_s: int = 600           # seconds that reason waits for HermiT
    pair_key_budget: int = PAIR_KEY_CAP   # keys a V3 pair test may compare in full, in chunks of PAIR_KEY_CAP
    closure_max_lines: int = CLOSURE_LIMITS["closure_max_lines"]            # lines of the edge table
    closure_max_nodes: int = CLOSURE_LIMITS["closure_max_nodes"]            # different keys in these lines
    closure_max_pairs: int = CLOSURE_LIMITS["closure_max_pairs"]            # rows of the closure table
    closure_max_operations: int = CLOSURE_LIMITS["closure_max_operations"]  # steps of the re-calculation
    shacl_pairs: bool = False      # opt-in: compare sql_violation t.<a> <op> t.<b> with SHACL property pairs
    existence_witness: bool = True        # sampled and chunked pair tests read whether a key left out has a row
    accepted_gaps: list = field(default_factory=list)   # elements, facets or V4 check ids with known gaps (evidence)
    gold_observation: str = "disclose"    # "require" (opt-in): missing authored evidence changes check statuses
    doctor_observation: str = "disclose"  # "require" (opt-in): report requires a current passing doctor result
    gold_lineage: dict | None = None      # optional declared local view definitions and trusted base relations


@dataclass
class SemanticPreflight:
    contract: str
    plan: str

    def paths(self, cfg: "Config") -> tuple[Path, Path]:
        return tuple(cfg.base_dir() / value for value in (self.contract, self.plan))


def _relative_file(ref: str, value) -> None:
    """A sidecar file named relative to the config: refuse platform-specific absolute paths on every host, URI
    schemes, traversal, empty segments and control characters."""
    parts = value.replace("\\", "/").split("/") if isinstance(value, str) else []
    if (not parts or not value.strip() or any(part in ("", ".", "..") for part in parts)
            or any(ord(char) < 32 for char in value) or ":" in value
            or PureWindowsPath(value).anchor or Path(value).is_absolute()):
        _err(ref, "must be a nonempty relative file path without traversal")


def _semantic_preflight(raw) -> SemanticPreflight:
    _known_keys(raw, ("contract", "plan"), "semantic_preflight")
    for key in ("contract", "plan"):
        _relative_file(f"semantic_preflight.{key}", raw.get(key))
    return SemanticPreflight(raw["contract"], raw["plan"])


@dataclass
class DataRules:
    """[data_rules]: the typed rule file of the data-rules stage (data_rules.py) and its budgets."""
    file: str                      # relative to the config, like the [semantic_preflight] sidecars
    views: bool = True             # build creates v_rule_<id> and v_rules_subjects; data-rules certifies them
    require_examples: bool = True  # a rule without [[rule.example]] leaves its example check not_run
    max_export_rows: int = 200000  # rows the Python evaluation may export, all entities together
    max_rule_rows: int = 200000    # output rows one compiled rule may return

    def path(self, cfg: "Config") -> Path:
        return cfg.base_dir() / self.file


def _census(raw) -> dict:
    _known_keys(raw, ("exclude",), "census")
    exclude = raw.get("exclude", [])
    if not isinstance(exclude, list) or len(exclude) > 256 or not all(
            isinstance(p, str) and p.strip() and len(p) <= 256 and "\x00" not in p for p in exclude):
        _err("census.exclude", "use a list of at most 256 non-empty pattern strings")
    return {"exclude": list(exclude)}


def _claims_sources(raw):
    if not isinstance(raw, dict):
        _err("claims", "must be a table with sources = []")
    _known_keys(raw, ("sources", "editions"), "claims")
    return astra_spec.validate_claim_sources(raw.get("sources", []))


@dataclass
class Challenge:
    """[challenge] (v0.62.0, opt-in): an independently authored challenge spec pinned by file hash."""
    spec: str = ""              # configuration-relative path of challenge.toml
    sha256: str = ""            # 64 lowercase hex digits of the pinned spec bytes


def _challenge(raw) -> Challenge:
    _known_keys(raw, ("spec", "sha256"), "challenge")
    spec = raw.get("spec", "")
    _relative_file("challenge.spec", spec)
    pin = raw.get("sha256", "")
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
        _err("challenge.sha256", "must be 64 lowercase hexadecimal digits")
    return Challenge(spec=spec, sha256=pin)


@dataclass
class Pairs:
    """[pairs] (v0.62.0, opt-in): paired artifact source_id cross binding."""
    bind: bool = False


def _pairs(raw) -> Pairs:
    _known_keys(raw, ("bind",), "pairs")
    bind = raw.get("bind", False)
    if type(bind) is not bool:
        _err("pairs.bind", "must be a boolean (true or false)")
    return Pairs(bind=bind)


def _data_rules(raw) -> DataRules:
    _known_keys(raw, DATA_RULES_KEYS, "data_rules")
    if "file" not in raw:
        _err("data_rules.file", "is required: the rule file, relative to this configuration")
    _relative_file("data_rules.file", raw["file"])
    rules = DataRules(**raw)
    for key in ("views", "require_examples"):
        if type(getattr(rules, key)) is not bool:
            _err(f"data_rules.{key}", "must be a boolean (true or false)")
    for key in ("max_export_rows", "max_rule_rows"):
        _int(f"data_rules.{key}", getattr(rules, key), 1, DATA_RULES_MAX_ROWS)
    return rules


@dataclass
class Config:
    path: Path
    version: int
    source: Source
    entities: dict
    hierarchies: dict
    shapes: list
    measures: dict
    ontology: Ontology
    cube: Cube
    gold: list
    verify: Verify
    semantic_preflight: SemanticPreflight | None = None
    data_rules: DataRules | None = None
    decisions: dict = field(default_factory=dict)       # ASTRA [decisions.<id>] (astra_spec.Decision)
    prior_insights: list = field(default_factory=list)  # ASTRA [[prior_insights]] (astra_spec.Claim)
    findings: list = field(default_factory=list)        # ASTRA [[findings]] (astra_spec.Claim)
    claim_sources: list = field(default_factory=list)   # [[claims.sources]] (astra_spec.ClaimSource)
    universes: dict = field(default_factory=dict)       # ASTRA [universes.<id>] (astra_spec.Universe)
    census: dict | None = None                          # [census] exclude patterns
    claim_editions: list = field(default_factory=list)  # [[claims.editions]] (astra_spec.ClaimEdition)
    challenge: Challenge | None = None                  # [challenge] pinned independent spec
    pairs: Pairs | None = None                          # [pairs] source_id cross binding
    universe: dict = field(default_factory=dict)        # what --universe selected (with_universe), {} for the file as it is

    def entity(self, name: str, ref: str) -> Entity:
        if name not in self.entities:
            _err(ref, f"unknown entity {name!r}")
        return self.entities[name]

    def held(self, entity: str, column: str) -> tuple[Entity, str]:
        """The entity whose table holds a column that a measure or a lookup of `entity` names, and its name there."""
        lookup, dot, inner = column.partition(".")
        own = self.entities[entity]
        return (self.entities[own.lookup[lookup].entity], inner) if dot else (own, column)

    def base_dir(self) -> Path:
        return self.path.parent

    def hierarchy(self, name: str = "", ref: str = "hierarchy") -> Hierarchy:
        """Named hierarchy, or the only one when name is empty."""
        if name:
            if name not in self.hierarchies:
                _err(ref, f"unknown hierarchy {name!r}")
            return self.hierarchies[name]
        if len(self.hierarchies) != 1:
            _err(ref, "name the hierarchy (the config has zero or several)")
        return next(iter(self.hierarchies.values()))

    def cube_dsn_env(self) -> str:
        return self.cube.dsn_env or self.source.dsn_env


def _read_column(ref: str, name, entity: Entity) -> str:
    """A column of the entity's own table, or <lookup>.<column> of one of its lookups."""
    lookup, dot, inner = name.partition(".") if isinstance(name, str) else ("", "", "")
    if not dot or not _NAME.fullmatch(lookup):
        return _column(ref, name)
    place = f"entities.{entity.name}"
    if lookup not in entity.lookup:
        _err(ref, f"{place} has no lookup {lookup}. Add it to {place}, such as lookup = {{ {lookup} = \"<the column that holds its key>\" }}, or "
                  "name a column of the own table")
    further, dot, last = inner.partition(".")
    if dot and _NAME.fullmatch(further):
        _err(ref, f"a name has one lookup and one column. Add a lookup {further} to {place} that goes on from {lookup} (by = "
                  f"\"{lookup}.<column>\"), and name the column as {further}.<column>")
    _column(ref, inner)
    return name


def _unquoted(ref: str, key: str, name: str, table, value: str):
    """Refuses filter = { customer.type = [...] }: without quotes TOML reads the dot as a table in a table."""
    inner = next(iter(table), None) if isinstance(table, dict) else None
    if inner is not None and _NAME.fullmatch(name) and _NAME.fullmatch(inner):
        _err(ref, f"{key}: a name with a dot needs quotes in TOML. Write {key} = {{ \"{name}.{inner}\" = {value} }}")


def _filter_values(ref: str, flt: dict, key: str, entity: Entity):
    if not isinstance(flt, dict):
        _err(ref, f"{key} must be a table of columns, such as {key} = {{ status = [\"OPEN\"] }}")
    for col, vals in flt.items():
        _unquoted(ref, key, col, vals, "[...]")
        _read_column(f"{ref}.{key}", col, entity)
        if not isinstance(vals, list) or not vals:
            _err(ref, f"{key} {col!r} needs a non-empty list of values")
        flags = sum(isinstance(v, bool) for v in vals)
        if flags and (flags != len(vals) or key == "filter_normalized"):
            _err(ref, f"{key} {col!r}: true and false stand alone in filter or filter_not, for a boolean column")
        for i, v in enumerate(vals, 1):
            if not isinstance(v, (str, int)):
                _err(ref, f"{key} {col!r}: values must be text, whole numbers, true or false; for other numbers use filter_range")
            if any(c in str(v) for c in ident.CUBE_SPECIAL):
                _err(ref, f"{key} {col!r}: value {i} holds a backslash, {{, }}, a line break or U+0000, which Cube does not pass "
                          "on to PostgreSQL as it is. Filter on another column, for example one that a view over the table adds")
            if key == "filter_normalized" and (not isinstance(v, str) or v != v.strip().upper()):
                _err(ref, f"filter_normalized {col!r}: values must be upper-case and trimmed ({v!r})")


def _bound(ref: str, v) -> Decimal | datetime.date:
    """A bound of filter_range: a number, a number written as text, or a day."""
    if type(v) is datetime.date:
        return v
    try:
        if isinstance(v, str) and _ISO_DAY.fullmatch(v):
            return datetime.date.fromisoformat(v)
        if isinstance(v, (int, float, str)) and not isinstance(v, bool) and Decimal(str(v)).is_finite():
            return Decimal(str(v))
    except (ArithmeticError, ValueError):                      # ValueError: a day that no calendar has
        pass
    _err(ref, "a bound is a number, a number as text such as \"0.50\" or a day such as \"2026-01-31\"")


def _filter_range(ref: str, ranges, entity: Entity) -> dict:
    """filter_range with checked bounds. A day as max_inclusive or min_exclusive is the whole day (cube_gen._bound_sql)."""
    if not isinstance(ranges, dict):
        _err(ref, "filter_range must be a table of columns, such as filter_range = { amount = { min_exclusive = 0 } }")
    checked = {}
    for col, bounds in ranges.items():
        if isinstance(bounds, dict) and all(isinstance(v, dict) for v in bounds.values()):
            _unquoted(ref, "filter_range", col, bounds, "{ min_inclusive = ... }")
        _read_column(f"{ref}.filter_range", col, entity)
        place = f"{ref}.filter_range.{col}"
        _known_keys(bounds, BOUNDS, place)
        found = {name: _bound(f"{place}.{name}", bounds[name]) for name in BOUNDS if name in bounds}
        low, high = ([name for name in found if name.startswith(side)] for side in ("min_", "max_"))
        if not found or len(low) > 1 or len(high) > 1:
            _err(place, "give one bound on a side and at least one bound: min_inclusive or min_exclusive, max_inclusive or "
                        "max_exclusive")
        if len({type(value) for value in found.values()}) > 1:
            _err(place, "one bound is a number and the other one a day")
        if low and high and _no_value_between(low[0], found[low[0]], high[0], found[high[0]]):
            _err(place, "no value lies between these bounds")
        if datetime.date.max in (found.get("min_exclusive"), found.get("max_inclusive")):
            _err(place, "no day comes after 9999-12-31: leave this bound out")
        checked[col] = found
    return checked


def _no_value_between(low: str, first, high: str, last) -> bool:
    if isinstance(first, Decimal):
        return first > last or (first == last and (low, high) != ("min_inclusive", "max_inclusive"))
    return (last - first).days + 1 - (low == "min_exclusive") - (high == "max_exclusive") < 1      # whole days


def _factor(ref: str, v, above_zero: bool = False) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not Decimal(str(v)).is_finite() or v == 0 \
            or (above_zero and v < 0):
        _err(ref, "must be a number above 0" if above_zero else "must be a number other than 0")
    return Decimal(str(v))


def _zone(ref: str, name):
    try:
        if not isinstance(name, str) or not _ZONE.fullmatch(name):
            raise LookupError
        periods.zone(name)
    except LookupError:
        _err(ref, "must be the name of a time zone that Python knows, such as Asia/Seoul (the package tzdata has them all)")


def _member(ref: str, m) -> str:
    if not isinstance(m, str) or not _MEMBER.fullmatch(m):
        _err(ref, f"bad Cube member {m!r} (use cube.member)")
    return m


def _mapped(ref: str, m) -> str:
    """A member in map: cube.member, or cube.<time dimension>.<granularity>."""
    base, _, last = m.rpartition(".") if isinstance(m, str) else ("", "", "")
    return m if last in periods.GRANULARITIES and _MEMBER.fullmatch(base) else _member(ref, m)


def _measure(cfg: Config, name: str, table: dict) -> Measure:
    """One [measures.<name>] entry on its own. check_measures() holds the entries against each other."""
    ref = f"measures.{name}"
    _id(ref, name, "m_{}")
    keys = tuple(f.name for f in fields(Measure) if f.name != "name" and not f.metadata.get("derived"))
    agg = table.get("agg") if isinstance(table, dict) else ""
    composed = isinstance(agg, str) and agg in COMPOSED
    _known_keys(table, keys, ref)
    if "agg" in table and not composed and agg not in AGGS:      # before the missing keys: agg decides which ones are required
        _err(ref, f"agg must be one of {', '.join((*AGGS, *COMPOSED))}")
    _known_keys(table, keys, ref, COMPOSED[agg] if composed else ("entity", "column", "agg", "by"))
    own = {key: kind for kind in COMPOSED for key in COMPOSED[kind]} | {"scale": "ratio"}
    for key in table:
        if own.get(key, agg) != agg:
            _err(ref, f"{key} is only for agg = \"{own[key]}\"")
        if composed and key not in own and key not in ("agg", "closure_join", "decision"):
            _err(ref, f"a {agg} measure takes {key} from the measures that it names: set it there and remove it here")
    mm = Measure(name=name, **table)
    if mm.closure_join not in ("", "ancestor", "descendant"):
        _err(ref, "closure_join must be '', ancestor or descendant")
    if mm.decision:
        astra_spec.decision_ref(f"{ref}.decision", mm.decision, cfg.decisions)
    if agg == "combine":
        if isinstance(mm.terms, dict):
            mm.terms = {_name(f"{ref}.terms", part): _factor(f"{ref}.terms.{part}", factor) for part, factor in mm.terms.items()}
        if not isinstance(mm.terms, dict) or not mm.terms or [*mm.terms.values()] == [1]:
            _err(ref, "terms needs at least two measures, each with a factor, such as { revenue = 1, cost = -1 }, or one measure with "
                      "a factor other than 1, such as { consumption = -1 }")
    if agg == "ratio":
        mm.scale = _factor(f"{ref}.scale", mm.scale, above_zero=True)
    if composed:
        return mm
    entity = cfg.entity(mm.entity, ref)
    mm.lookups = entity.lookup
    for c in [mm.column, mm.by] + ([mm.date_column] if mm.date_column else []):
        _read_column(ref, c, entity)
    for key in ("filter", "filter_normalized", "filter_not"):
        _filter_values(ref, getattr(mm, key), key, entity)
    for key in ("factor", "divisor"):
        if key in table and not isinstance(getattr(mm, key), str):
            _err(ref, f"{key} must name a column with numbers, such as \"unit.minutes\". For a fixed number add a measure with agg = "
                      f"\"combine\" and one term, such as terms = {{ {name} = " + ("60 }" if key == "factor" else "0.0166666666666667 } to divide "
                      "by 60: terms multiply, so write 1 divided by the number, and name decimals for its gold column"))
        if key in table:
            _read_column(f"{ref}.{key}", getattr(mm, key), entity)
    if set(mm.filter) & set(mm.filter_normalized):
        _err(ref, "a column cannot be in both filter and filter_normalized")
    if set(mm.filter_not) & (set(mm.filter) | set(mm.filter_normalized)):
        _err(ref, "a column in filter_not cannot be in filter or filter_normalized as well: list there only the values to keep")
    mm.filter_range = _filter_range(ref, mm.filter_range, entity)
    _shown_names(mm, entity)
    if mm.timezone != "":
        if not mm.date_column:
            _err(ref, "timezone says whose days date_column has: set date_column as well, or remove timezone")
        _zone(f"{ref}.timezone", mm.timezone)
    if not mm.node and len(cfg.hierarchies) == 1:
        mm.node, mm.node_defaulted = next(iter(cfg.hierarchies.values())).node, True
    if mm.node:
        cfg.entity(mm.node, ref)
    return mm


def _shown_names(m: Measure, entity: Entity):
    """In the rows of a measure (cube_gen.source) unit.minutes is called unit__minutes. PostgreSQL ends a name after 63
    characters, and no other column that the measure reads may have the name."""
    taken = {column: column for column in (*entity.key, *(c for c in m.columns if "." not in c))}
    for name in m.columns:
        lookup, dot, _ = name.partition(".")
        shown, place = name.replace(".", "__"), f"entities.{entity.name}.lookup.{lookup}"
        if dot and len(shown) > 63:
            _err(place, f"measures.{m.name} reads {name} as {shown}, which has {len(shown)} characters, and PostgreSQL ends a name "
                        "after 63: give the lookup a shorter name")
        if dot and shown in taken:
            _err(place, f"measures.{m.name} reads {name} as {shown}, and that is the name of {taken[shown]} too: give the lookup "
                        "another name")
        taken[shown] = name


def check_measures(cfg: Config):
    """Give combine and ratio measures their parts, and refuse what cannot give a right number. with_universe() runs it
    again, because an option of a decision can change agg and closure_join."""
    for m in sorted(cfg.measures.values(), key=lambda m: m.agg == "ratio"):       # a ratio can name a combine measure
        ref = f"measures.{m.name}"
        if m.agg in COMPOSED:
            _parts(cfg, m, ref)
        for setting in ("factor", "divisor"):
            if getattr(m, setting) and m.agg not in ("sum", "avg"):
                _err(ref, f"{setting} is only for agg = \"sum\" or \"avg\", and this measure has agg = \"{m.agg}\": remove {setting}, or "
                          "choose one of the two")
        if m.closure_join and m.agg in NOT_ADDITIVE:
            _err(ref, f"closure_join adds up the values of several keys, and an agg of {m.agg} does not add up: remove "
                      "closure_join here and give it to a sum or count measure")
        if m.closure_join and m.dated:
            _err(ref, f"a {'combine of dated (row-level) measures' if m.parts else 'dated (row-level) measure'} cannot be joined to "
                      "the closure")
        if m.closure_join and len(cfg.hierarchies) != 1:
            _err(ref, "closure_join needs exactly one hierarchy")


def _parts(cfg: Config, m: Measure, ref: str):
    named = [(f"terms.{part}", "term", part, factor) for part, factor in m.terms.items()]
    named = named or [(role, role, getattr(m, role), Decimal(1)) for role in COMPOSED["ratio"]]
    adds_up = ("sum", "count") if m.agg == "combine" else ("sum", "count", "combine")
    m.parts = []
    for place, role, part, factor in named:
        found = cfg.measures.get(part) if isinstance(part, str) else None
        if found is None:
            _err(ref, f"{place} must name an entry of [measures]")
        if found.agg not in adds_up:
            _err(ref, f"{place} names {part} with agg = \"{found.agg}\", and a {m.agg} measure can be made only of "
                      f"{', '.join(adds_up)} measures")
        inner = found.parts or [Part("term", Decimal(1), found)]
        m.parts += [Part(role, factor * leaf.factor, leaf.measure) for leaf in inner]
    if m.agg == "ratio" and m.numerator == m.denominator:
        _err(ref, "numerator and denominator are the same measure")
    tables = m.sources
    for setting, values in (("date_column", {bool(t.date_column) for t in tables}), ("timezone", {t.timezone for t in tables}),
                            ("node", {t.node for t in tables})):
        if len(values) > 1:
            how = "give all of them a date_column or none" if setting == "date_column" else f"set the same {setting} in all of them"
            _err(ref, f"its measures ({', '.join(t.name for t in tables)}) must agree in {setting}: {how}")
    if not tables[0].node and len({t.by for t in tables}) > 1:
        _err(ref, f"its measures ({', '.join(t.name for t in tables)}) count by columns of different names: set node in all of "
                  "them, so that it is clear that their keys are the same thing")
    m.node = tables[0].node


def _gold_periods(cfg: Config, ref: str, gg: Gold) -> set:
    """The members that cube_query.timeDimensions cuts to periods, as map writes them."""
    cut = set()
    for td in gg.cube_query.get("timeDimensions", []):
        _member(ref, td.get("dimension"))
        if "granularity" in td:
            if td["granularity"] not in periods.GRANULARITIES:
                _err(ref, f"granularity must be one of {', '.join(periods.GRANULARITIES)}")
            cut.add(f"{td['dimension']}.{td['granularity']}")
    zone = gg.cube_query.get("timezone")
    if zone is not None:
        if cut:
            _zone(f"{ref} cube_query.timezone", zone)
        moved = [m.name for m in cfg.measures.values() if m.zone and any(n.startswith(f"m_{m.name}.") for n in gg.map.values())]
        if moved:
            _err(ref, f"cube_query.timezone and the timezone of measures.{moved[0]} would both move the days: remove "
                      "cube_query.timezone")
    return cut


def _gold_decimals(cfg: Config, ref: str, gg: Gold):
    if not isinstance(gg.decimals, dict):
        _err(ref, "decimals must be a table of gold columns, such as decimals = { margin = 2 }")
    for col, places in gg.decimals.items():
        if col not in gg.map or col in gg.key:
            _err(ref, f"decimals {col!r}: name a column of map that is not in key (key columns are matched exactly)")
        _int(f"{ref} decimals.{col}", places, 0, MAX_DECIMALS)
    divided = {f"m_{m.name}.value": m for m in cfg.measures.values()
               if m.agg in ("avg", "ratio") or any(t.divisor for t in m.sources)}
    for col, member in gg.map.items():
        if member in divided and col not in gg.decimals:
            _err(ref, f"{col} shows measures.{divided[member].name}, the result of a division, whose last digits depend on how "
                      f"it is written. Say how many decimals the gold SQL rounds to, for example decimals = {{ {col} = 2 }}")


def _expect_cases(ref: str, gg: Gold, raw) -> list:
    """The [[gold.expect]] cases of one gold entry. Messages name keys and positions, never values: parameters and
    rows are expected row values."""
    if not isinstance(raw, list):
        _err(ref, "expect must be an array of tables ([[gold.expect]])")
    bindings = [set(gg.params)] if gg.params else [set(ps) for ps in gg.param_sets]
    cases = []
    for j, e in enumerate(raw):
        cref = f"{ref} expect[{j}]"
        _known_keys(e, EXPECT_KEYS, cref)
        if e.get("source") not in EXPECT_SOURCES:
            _err(cref, 'source is required: "authored" (rows written from the business specification named by spec) '
                       'or "captured" (rows taken from an earlier run)')
        spec = e.get("spec", "")
        if not isinstance(spec, str):
            _err(cref, "spec must be a string")
        if e["source"] == "authored" and not spec.strip():
            _err(cref, "an authored case needs spec: where in the business specification its rows come from")
        partial = e.get("partial", False)
        if type(partial) is not bool:
            _err(cref, "partial must be a boolean (true or false)")
        params = e.get("params", {})
        if not isinstance(params, dict):
            _err(cref, "params must be a table of the gold query's parameter values")
        if not bindings and params:
            _err(cref, "the gold query has no parameters: remove params")
        if bindings and set(params) not in bindings:
            names = ", ".join(sorted(bindings[0]))
            _err(cref, f"params must bind exactly the gold query's parameters ({names})" if gg.params else
                       f"params must name the same parameters as an entry of param_sets ({names})")
        if not all(isinstance(v, _SCALARS) for v in params.values()):
            _err(cref, "params values must be strings, numbers, booleans, dates or times")
        if "rows" not in e:
            _err(cref, "rows is required (rows = [] expects no rows)")
        pin = e.get("fixture_sha256", "")
        if not isinstance(pin, str) or (pin and not re.fullmatch(r"[0-9a-f]{64}", pin)):
            _err(cref, "fixture_sha256 must be the 64 lowercase hexadecimal digits of expect:fixture's fixture_sha256")
        spec_source = None
        if 'spec_source' in e:
            from .knowledge_sources import validate_spec_source
            if e['source'] != 'authored':
                _err(cref, 'spec_source is supported only for authored cases')
            spec_source = validate_spec_source(e['spec_source'], cref)
        cases.append(Expect(source=e["source"], rows=_expect_rows(cref, gg, e["rows"], partial), spec=spec,
                            params=dict(params), partial=partial, fixture_sha256=pin, spec_source=spec_source))
    return cases


def _expect_rows(cref: str, gg: Gold, rows, partial: bool) -> list:
    """Expected rows with { null = true } cells as None. Duplicate keys are refused as written; keys that are equal
    only in canonical form (1 and "1") make the comparison fail instead."""
    if not isinstance(rows, list):
        _err(cref, "rows must be an array of tables keyed by gold columns (possibly empty)")
    columns, named, out = set(gg.map), None, []
    for r, row in enumerate(rows):
        rref = f"{cref} rows[{r}]"
        if not isinstance(row, dict):
            _err(rref, "must be a table keyed by gold columns")
        if set(row) - columns:
            _err(rref, "names a column that is not a gold column (the keys of gold.map)")
        if partial:
            named = set(row) if named is None else named
            if set(row) != named:
                _err(rref, "a partial case names the same columns in every row")
        elif set(row) != columns:
            _err(rref, f"column {sorted(columns - set(row))[0]!r} is missing: a case lists every gold column "
                       "unless partial = true")
        cells = {}
        for col, v in row.items():
            if isinstance(v, dict):
                if set(v) != {"null"} or v["null"] is not True:   # not v != NULL_CELL: 1 == 1.0 == True
                    _err(rref, f"column {col!r}: the only table value is {{ null = true }} (SQL NULL)")
                if col in gg.zero_if_null:
                    _err(rref, f"column {col!r} is in zero_if_null: the gold SQL coalesces it to 0, so it cannot "
                               "expect NULL")
                v = None
            elif not isinstance(v, _SCALARS):
                _err(rref, f"column {col!r}: values must be strings, numbers, booleans, dates or times, or "
                           "{ null = true }")
            cells[col] = v
        out.append(cells)
    if named is not None and set(gg.key) - named:
        _err(cref, f"a partial case must name every key column ({sorted(set(gg.key) - named)[0]!r} is missing)")
    seen = {}
    for r, row in enumerate(out):
        k = tuple((type(row[c]).__name__, row[c]) for c in gg.key)
        if k in seen:
            _err(cref, f"rows[{seen[k]}] and rows[{r}] have the same key")
        seen[k] = r
    return out


def load_data_rules(cfg: Config, out: str | Path | None = None):
    """The validated rule file of [data_rules] (a data_rules.RuleFile). A missing [data_rules] table or an invalid
    rule file is a configuration error (exit 2) whose message names positions, never constants. With out (the
    stage's output directory), a rule file inside it is refused."""
    from . import data_rules
    if cfg.data_rules is None:
        _err("data_rules", "is not configured: add [data_rules] with file = \"data-rules.toml\"")
    try:
        return data_rules.load(cfg, out)
    except data_rules.RuleSpecError as e:
        raise StageError(str(e), EXIT_CONFIG) from None


def load(path: str | Path) -> Config:
    """Parse and validate crosscheck.toml. Every malformed entry is a configuration error (exit 2), including
    those found by ident.check, a missing required key or a value of the wrong shape."""
    try:
        return _load(path)
    except KeyError as e:
        raise StageError(f"crosscheck.toml: missing required key {e.args[0]!r}", EXIT_CONFIG) from e
    except (ident.IdentError, TypeError, ValueError, AttributeError) as e:
        raise StageError(f"crosscheck.toml: {e}", EXIT_CONFIG) from e


def loads(raw: bytes, path: str | Path) -> Config:
    """Validate captured UTF-8 configuration bytes without rereading the TOML.

    The path selects the configuration's identity and relative-file base; the
    TOML file need not exist. Gold SQL existence checks remain metadata-only.
    Byte limits and observation of changing inputs belong to the caller.
    """
    if not isinstance(raw, bytes):
        raise StageError("crosscheck.toml: captured input must be bytes", EXIT_CONFIG)
    try:
        return _parse(raw.decode("utf-8-sig"), Path(path))
    except KeyError as e:
        raise StageError(f"crosscheck.toml: missing required key {e.args[0]!r}", EXIT_CONFIG) from e
    except (ident.IdentError, TypeError, ValueError, AttributeError) as e:
        raise StageError(f"crosscheck.toml: {e}", EXIT_CONFIG) from e


def _repeats(words: str, value) -> int:
    """How much of a value of the file the text of a refusal holds: 3 if it ends with it, 2 for all of it, 1 for one part of a.b,
    0 for nothing."""
    if words.endswith((f", got {value!r}", f"({value!r})")):
        return 3
    if not isinstance(value, str):
        return 0
    own = {*AGGS, *COMPOSED, *DEFINED_KINDS, *STRATA, *([""] if "must be ''" in words else [])}      # words of the text itself
    if (value not in own and repr(value) in words or words.endswith(f": {value}")
            or len(value) > 2 and not value.isidentifier() and urllib.parse.unquote(value) in urllib.parse.unquote(words)):
        return 2
    return int(any(repr(part) in words for part in {*value.split(".")} - own))


def _plain(part) -> bool:
    """Whether a message may repeat this part of a path of a second file: a name of another form can be a pasted secret."""
    return not isinstance(part, str) or part == "timeDimensions" or bool(_NAME.fullmatch(part))


def _refused_key(path: Path, text: str) -> tuple[str, str, str]:
    """The place of a refusal, the key below it that it is about, and its words. The place ends before a name that is not plain
    or too long. The words are "" where they hold a value of the file or such a name."""
    words = text.removeprefix("crosscheck.toml: ")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError:                     # the words give the line, and quote a name that is declared twice
        quoted = [one or two for one, two in re.findall(r"""'([^']*)'|"([^"]*)\"""", words)]
        if all(_plain(name) or re.fullmatch(r"\W{0,3}|\\.", name) for name in quoted):
            return "", "", words
        at = re.search(r"line \d+, column \d+(?=\)$)", words)
        return "", at[0] if at else "the last line", ""
    except ValueError:
        return "", "", words                            # no UTF-8
    found = [*_walk(raw)]
    names = [(_place(raw, table), name) for (*table, name), _ in found if all(map(_plain, table))]
    names += [(f"{where[0]}[{where[1]}]", value) for where, value in found if where[2:] == ("id",) and isinstance(value, str)]
    # Each of them ends its own place only: the name of an override, for example, is the path of another key.
    odd = [rf"({re.escape(table)})[. ]?{re.escape(name)}(?:[. ].*?)?" for table, name in names
           if name and (not _plain(name) or f"]: the name has {len(str(name))} characters, " in text)]
    for place in (*sorted(odd, key=len, reverse=True), "(.*?)"):
        m = re.fullmatch(rf"crosscheck\.toml \[{place}\]: (.*)", text, re.DOTALL)
        if m:
            break
    place, words = m.groups() if m else ("", words)
    below = re.compile(re.escape(place) + r"(?!\w)[ .]?(.*)" if place else "(.*)", re.DOTALL)
    found += [(where[:-1], where[-1]) for where, _ in found if not _plain(where[-1])]      # a value of the table that holds it
    inside = [(below.fullmatch(_place(raw, [*itertools.takewhile(_plain, where)])), value) for where, value in found]
    entries = [(m[1], value) for m, value in inside if m] or [("", value) for _, value in inside]
    ranked = [(_repeats(words, value), key) for key, value in entries if not isinstance(value, (dict, list))]
    best = max((rank for rank, _ in ranked), default=0)
    if best:
        keys = [re.sub(r"^(\w+\[\d+\] \w+) (.+)", r"\2 in [\1]", key) for rank, key in ranked if rank == best and key[:1] != "["]
        return place, " or ".join(dict.fromkeys(filter(None, keys))), ""
    m = re.match(r"(?:unknown configuration keys?|missing required key\(s\):) ([a-z_]+(?:, [a-z_]+)*)|([a-z_]+) (?:must|needs|is) ",
                 words)
    return place, (m[1] or (m[2] if any(key == m[2] for key, _ in entries) else "")) if m else "", words


def load_other(path: str | Path, option: str, stage: str) -> Config:
    """load for the file of an option that names a second configuration. A refusal says so, because crosscheck.toml is the other
    file there, and names the key, but repeats no value and no name that is not plain: where its text holds one, doctor with
    this file prints it."""
    try:
        return load(path)
    except StageError as refusal:
        if not Path(path).is_file():
            raise                        # stops.py names the option
        place, key, words = _refused_key(Path(path), str(refusal))
        words = words or f"{key or 'the value'} is refused, and doctor with this file as --config prints why"
        file, at = f"{option} {Path(path).name}", f"[{place}]" if place else ""
        where = " in ".join(filter(None, (key, at)))
        refusal.args = (f"{file}{at and ' ' + at}: {words}",)
        refusal.next_action = f"correct {where + ' of ' if where else ''}{file}, then rerun {stage}"
        refusal.names = {"option": option}
        raise


def _lookups(ref: str, table, entity: Entity, entities: dict):
    """The lookups of one entity. One can go on from another one that stands below it."""
    if not isinstance(table, dict):
        _err(ref, "must be a table, such as lookup = { customer = \"customer_id\" }")
    for name, value in table.items():
        _id(ref, name)
        entity.lookup[name] = _lookup(f"{ref}.{name}", name, value, entities)

    def follow(name: str, path: tuple):
        if name in path:
            _err(f"{ref}.{name}", f"{' -> '.join([*path[path.index(name):], name])} is a circle: one of these lookups has to start from a "
                                  "column of the own table")
        for held in entity.lookup[name].by:
            if "." in held:
                follow(held.partition(".")[0], (*path, name))
    for lookup in entity.lookup.values():
        for held in lookup.by:
            _read_column(f"{ref}.{lookup.name}", held, entity)
    for name in entity.lookup:
        follow(name, ())


def _lookup(ref: str, name: str, value, entities: dict) -> Lookup:
    if isinstance(value, str) and name not in entities:
        _err(ref, f"a column alone finds the entity with the name of the lookup, and no entity is called {name}: write {name} = {{ entity = "
                  "\"<the entity>\", by = \"<the column>\" }")
    value = {"entity": name, "by": value} if isinstance(value, str) else value
    if not isinstance(value, dict):
        _err(ref, "must be the column that holds the key, such as \"customer_id\", or a table with entity and by")
    _known_keys(value, ("entity", "by", "only_row"), ref, ("entity",))
    found = entities.get(value["entity"]) if isinstance(value["entity"], str) else None
    if found is None:
        _err(ref, "entity must be the name of an entry of [entities]")
    if value.get("only_row", True) is not True:
        _err(ref, "only_row can only be true: leave it out when by names the column that holds the key")
    if ("by" in value) == ("only_row" in value):
        _err(ref, f"needs either by, the column that holds the key of entities.{found.name}, or only_row = true for a table with exactly one row")
    by = [value["by"]] if isinstance(value.get("by"), str) else value.get("by", [])
    if not _all(str, by):
        _err(ref, "by must be a string or a list of strings")
    if "by" in value and len(by) != len(found.key):
        _err(ref, f"by names {len(by)} column(s), and the key of entities.{found.name} has {len(found.key)} ({', '.join(found.key)}): name one for "
                  "each of them, in this order")
    return Lookup(name, found.name, tuple(by), "only_row" in value)


def _load(path: str | Path) -> Config:
    p = Path(path)
    if not p.is_file():
        raise StageError(f"config not found: {p.name}", EXIT_CONFIG)
    return _parse(p.read_text(encoding="utf-8-sig"), p)   # editors and PowerShell 5.1 write a BOM


def _parse(text: str, p: Path) -> Config:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise StageError(f"crosscheck.toml: {e}", EXIT_CONFIG) from e
    try:
        return _config(raw, p)
    except (StageError, KeyError, TypeError, ValueError, AttributeError):
        wrong = _wrong_type(raw)      # only now, so that all that could be loaded before still can
        if wrong is None:
            raise
    _err(*wrong)                      # says more than what followed from the wrong type


def _config(raw: dict, p: Path) -> Config:
    if raw.get("version") != 1:
        _err("version", "only version = 1 is supported")
    _top_level(raw)
    _credentials(raw)
    _check_keys(raw.get("source", {}), Source, "source")
    src = Source(**raw.get("source", {}))
    _env_name("source.dsn_env", src.dsn_env)
    _env_name("source.owner_dsn_env", src.owner_dsn_env)
    if not isinstance(src.data_revision_sql_file, str):
        _err("source.data_revision_sql_file", "must be a SQL file name or an empty string")
    if type(src.runtime_evidence) is not bool:
        _err("source.runtime_evidence", "must be a boolean (true or false)")
    if not isinstance(src.data_fingerprint, str) or src.data_fingerprint not in DATA_FINGERPRINT:
        _err("source.data_fingerprint", 'use "require", "disclose" or "off"')
    _int("source.statement_timeout_ms", src.statement_timeout_ms, 1000)
    if not isinstance(src.schemas, list) or not src.schemas:
        _err("source.schemas", "list the source schemas")
    for s in src.schemas:
        _name("source.schemas", s, way_out=_TABLE_VIEW)
    _name("source.output_schema", src.output_schema)
    if src.output_schema in src.schemas:
        _err("source.output_schema", "the output schema must differ from the source schemas")

    entities = {}
    for name, e in _named_tables(raw, "entities").items():
        ref = f"entities.{name}"
        _id(ref, name)
        _known_keys(e, ("table", "key", "allow_empty", "lookup"), ref, ("table", "key"))
        if not e.get("key"):
            _err(ref, "key is required")
        if type(e.get("allow_empty", False)) is not bool:
            _err(f"{ref}.allow_empty", "must be true or false")
        schema, _t = _name(ref, e["table"], ident.split, _TABLE_VIEW)
        if schema not in src.schemas:
            _err(ref, f"table schema {schema!r} is not listed in source.schemas")
        for k in e["key"]:
            _column(ref, k)
        entities[name] = Entity(name, e["table"], list(e["key"]), e.get("allow_empty", False))
    for name, entity in entities.items():      # a lookup can name an entity that stands below it
        _lookups(f"entities.{name}.lookup", raw["entities"][name].get("lookup", {}), entity, entities)

    _check_keys(raw.get("cube", {}), Cube, "cube")
    cube = Cube(**raw.get("cube", {}))
    _check_keys(raw.get("verify", {}), Verify, "verify")
    verify = Verify(**raw.get("verify", {}))
    if cube.version != CUBE_VERSION:
        _err("cube.version", f"this release pins Cube {CUBE_VERSION}")
    if cube.dsn_env != "":
        _env_name("cube.dsn_env", cube.dsn_env)
    _int("cube.port", cube.port, 0, 65535)
    _int("cube.startup_timeout_s", cube.startup_timeout_s, 1)
    _int("cube.query_timeout_s", cube.query_timeout_s, 1)
    _int("verify.sweep_k", verify.sweep_k, 1)
    _int("verify.seed", verify.seed)
    _int("verify.mutant_bindings", verify.mutant_bindings, 1)
    _int("verify.mutant_max_items", verify.mutant_max_items, 1)
    if not isinstance(verify.mutant_observation, str) or verify.mutant_observation not in ("first", "all"):
        _err("verify.mutant_observation", 'use "first" or "all"')
    _int("verify.shacl_max_rows", verify.shacl_max_rows, 1)
    _int("verify.owl_max_individuals", verify.owl_max_individuals, 1)
    _int("verify.hermit_timeout_s", verify.hermit_timeout_s, 1, 6000)
    _int("verify.pair_key_budget", verify.pair_key_budget, PAIR_KEY_CAP)
    for name, default in CLOSURE_LIMITS.items():
        _int(f"verify.{name}", getattr(verify, name), 1, CLOSURE_LIMIT_FACTOR * default)
    if type(verify.shacl_pairs) is not bool:
        _err("verify.shacl_pairs", "must be a boolean (true or false)")
    if type(verify.existence_witness) is not bool:
        _err("verify.existence_witness", "must be a boolean (true or false)")
    if not isinstance(verify.gold_observation, str) or verify.gold_observation not in GOLD_OBSERVATION:
        _err("verify.gold_observation", 'use "disclose" or "require"')
    if not isinstance(verify.doctor_observation, str) or verify.doctor_observation not in DOCTOR_OBSERVATION:
        _err("verify.doctor_observation", 'use "disclose" or "require"')
    if verify.gold_lineage is not None:
        ref = "verify.gold_lineage"
        _known_keys(verify.gold_lineage, ("ddl", "base_tables", "check_deployed"), ref)
        if type(verify.gold_lineage.get("check_deployed", False)) is not bool:
            _err(ref + ".check_deployed", "must be true or false")
        ddl = verify.gold_lineage.get("ddl")
        _relative_file(ref + ".ddl", ddl)
        if not ddl.lower().endswith(".sql"):
            _err(ref + ".ddl", "must name a local SQL file")
        tables = verify.gold_lineage.get("base_tables")
        if not isinstance(tables, list) or len(tables) > 256:
            _err(ref + ".base_tables", "use a list of at most 256 qualified table names")
        try:
            for table in tables:
                if not isinstance(table, str):
                    raise ValueError()
                ident.qualified(table)
            if len(set(tables)) != len(tables):
                raise ValueError()
        except ValueError:
            _err(ref + ".base_tables", "use distinct schema-qualified base table names")
    ops = verify.mutation_operators
    if ops != "default" and not (isinstance(ops, list) and all(isinstance(op, str) for op in ops)):
        _err("verify.mutation_operators", 'use "default" or a list of operator names')
    if not ops:
        _err("verify.mutation_operators", evidence.NO_OPERATORS)

    cfg = Config(p.resolve(), 1, src, entities, {}, [], {}, Ontology(), cube, [], verify)
    if "semantic_preflight" in raw:
        cfg.semantic_preflight = _semantic_preflight(raw["semantic_preflight"])
    if "data_rules" in raw:
        cfg.data_rules = _data_rules(raw["data_rules"])
    if "census" in raw:
        cfg.census = _census(raw["census"])
    if "decisions" in raw:
        cfg.decisions = astra_spec.validate_decisions(raw["decisions"])
    editions_raw = None
    if "claims" in raw:
        cfg.claim_sources = _claims_sources(raw["claims"])
        editions_raw = raw["claims"].get("editions")
    sources_by_id = {s.id: s for s in cfg.claim_sources}
    if "prior_insights" in raw:
        cfg.prior_insights = astra_spec.validate_claims("prior_insights", raw["prior_insights"], sources_by_id)
    if "findings" in raw:
        cfg.findings = astra_spec.validate_claims("findings", raw["findings"], sources_by_id)
    all_claims = [*cfg.prior_insights, *cfg.findings]
    astra_spec.validate_claim_graph(all_claims)
    if editions_raw is not None:
        cfg.claim_editions = astra_spec.validate_editions(editions_raw, all_claims)
    if "challenge" in raw:
        cfg.challenge = _challenge(raw["challenge"])
    if "pairs" in raw:
        cfg.pairs = _pairs(raw["pairs"])

    for name, h in _named_tables(raw, "hierarchies").items():
        ref = f"hierarchies.{name}"
        _id(ref, name, "{}_descendant")
        _check_keys(h, Hierarchy, ref)
        hh = Hierarchy(name=name, **h)
        cfg.entity(hh.edge, ref)
        node = cfg.entity(hh.node, ref)
        if len(node.key) != 1:
            _err(ref, "the node entity needs a single-column key")
        if type(hh.allow_empty) is not bool:
            _err(f"{ref}.allow_empty", "must be true or false")
        for c in (hh.parent, hh.child):
            _column(ref, c)
        if hh.parent == hh.child:
            _err(ref, f"parent and child are the same column {hh.parent!r}: name the column of the item above as parent and the "
                      "column of the item below it as child")
        if "quantity" in h:                # an empty name or a constant is a mistake, and not the same as no key
            try:
                ident.check(hh.quantity)
            except ident.IdentError:
                _err(f"{ref}.quantity", "must be the name of a column (lower-case letters, digits and _); leave the key out "
                                        f"when every line counts as 1. If the column has another name, {_COLUMN_VIEW}")
        if hh.on_cycle not in ("error", "report"):
            _err(ref, "on_cycle must be error or report")
        _int(f"{ref}.max_depth", hh.max_depth, 1, 64)
        if hh.decision:
            astra_spec.decision_ref(f"{ref}.decision", hh.decision, cfg.decisions)
        cfg.hierarchies[name] = hh

    seen = set()
    for i, s in enumerate(_table_array(raw, "shapes")):
        _check_keys(s, Shape, f"shapes[{i}]")
        sh = Shape(**{"class_" if key == "class" else key: value for key, value in s.items()})
        ref = f"shapes[{i}] {sh.id}"
        _id(ref, sh.id, "v_shape_{}")
        if sh.id in seen:
            _err(ref, "duplicate shape id")
        seen.add(sh.id)
        cfg.entity(sh.target, ref)
        if sh.path:
            _column(ref, sh.path)
        for b in ("min_exclusive", "min_inclusive", "max_inclusive"):
            if getattr(sh, b) is not None:
                if not sh.path:
                    _err(ref, f"{b} needs path")
                setattr(sh, b, _decimal(ref, getattr(sh, b)))
        if sh.class_:
            target_cls = cfg.entity(sh.class_, ref)
            if not sh.path:
                _err(ref, "class needs path")
            if len(target_cls.key) != 1:
                _err(ref, "class entity needs a single-column key")
        if not (sh.class_ or sh.sql_violation or sh.min_exclusive is not None or sh.min_inclusive is not None or sh.max_inclusive is not None):
            _err(ref, "a shape needs class, a bound, or sql_violation")
        if sh.severity not in ("violation", "warning") or sh.fk_ddl not in ("none", "review_only"):
            _err(ref, "bad severity or fk_ddl")
        if sh.fk_ddl == "review_only" and not sh.class_:
            _err(ref, "fk_ddl needs class")
        if sh.decision:
            astra_spec.decision_ref(f"{ref}.decision", sh.decision, cfg.decisions)
        cfg.shapes.append(sh)

    for name, m in _named_tables(raw, "measures").items():
        cfg.measures[name] = _measure(cfg, name, m)
    check_measures(cfg)

    o = raw.get("ontology", {})
    if o:
        _known_keys(o, ("iri", "hierarchy", "class_column", "classes", "no_children", "defined"), "ontology")
        ont = Ontology(iri=o.get("iri", Ontology.iri), hierarchy=o.get("hierarchy", ""), class_column=o.get("class_column", ""),
                       classes=dict(o.get("classes", {})), no_children=list(o.get("no_children", [])))
        if not ont.hierarchy or ont.hierarchy not in cfg.hierarchies:
            _err("ontology.hierarchy", f"unknown hierarchy {ont.hierarchy!r}")
        _iri("ontology.iri", ont.iri)
        if ont.class_column:
            _column("ontology.class_column", ont.class_column)
        for cname in ont.classes.values():
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", cname):
                _err("ontology.classes", f"bad OWL class name {cname!r}")
        if len(set(ont.classes.values())) != len(ont.classes):
            _err("ontology.classes", "OWL class names must be distinct")
        for v in ont.no_children:
            if v not in ont.classes:
                _err("ontology.no_children", f"{v!r} is not a key of ontology.classes")
        if len(set(ont.no_children)) != len(ont.no_children):
            _err("ontology.no_children", "list each class value at most once")
        for j, d in enumerate(o.get("defined", [])):
            _known_keys(d, ("name", "kind", "class"), f"ontology.defined[{j}]", ("name", "kind"))
            dd = Defined(name=d["name"], kind=d["kind"], cls=d.get("class", ""))
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", dd.name) or dd.name in ont.classes.values():
                _err(f"ontology.defined[{j}]", f"bad or duplicate defined class name {dd.name!r}")
            if dd.kind not in DEFINED_KINDS:
                _err(f"ontology.defined[{j}]", f"kind must be one of {DEFINED_KINDS}")
            if dd.kind in ("contains_class", "class_with_child", "class_used_as_part") and dd.cls not in ont.classes:
                _err(f"ontology.defined[{j}]", f"class {dd.cls!r} must be a key of ontology.classes")
            ont.defined.append(dd)
        cfg.ontology = ont

    gold_ids = set()
    pair_domains = 0
    for i, g in enumerate(_table_array(raw, "gold")):
        g = dict(g)
        ref = f"gold[{i}] {g.get('id', '?')}"
        _check_keys(g, Gold, ref)
        if isinstance(g.get("key"), str):
            g["key"] = [g["key"]]
        params = g.pop("params", {}) or {}
        expects = g.pop("expect", [])
        gg = Gold(**g)
        _id(ref, gg.id)
        if gg.id in gold_ids:
            _err(ref, "duplicate gold id")
        gold_ids.add(gg.id)
        if not gg.sql_path(cfg).is_file():
            _err(ref, f"gold SQL file not found: {gg.sql}")
        if not gg.key or not gg.map:
            _err(ref, "key and map are required")
        for col, member in gg.map.items():
            _name(ref, col)
            _mapped(ref, member)
        for k in gg.key + gg.zero_if_null:
            if k not in gg.map:
                _err(ref, f"column {k!r} is not in map")
        for sect in ("dimensions", "measures"):
            for m in gg.cube_query.get(sect, []):
                _member(ref, m)
        mapped = set(gg.map.values())
        queried = set(gg.cube_query.get("dimensions", [])) | set(gg.cube_query.get("measures", []))
        if mapped != queried | _gold_periods(cfg, ref, gg):
            _err(ref, "map must cover exactly the cube_query dimensions and measures, and every time dimension with a "
                      "granularity written as cube.member.granularity")
        _gold_decimals(cfg, ref, gg)
        for pname, spec in params.items():
            _name(ref, pname)
            _known_keys(spec, ("strata", "values_of", "values", "hierarchy"), f"{ref} params.{pname}")
            pp = Param(name=pname, strata=list(spec.get("strata", [])), values_of=spec.get("values_of", ""),
                       values=list(spec.get("values", [])), hierarchy=spec.get("hierarchy", ""))
            given = [bool(pp.strata), bool(pp.values_of), bool(pp.values)]
            if sum(given) != 1:
                _err(f"{ref} params.{pname}", "give exactly one of strata, values_of, values")
            for s in pp.strata:
                if s not in STRATA:
                    _err(f"{ref} params.{pname}", f"unknown stratum {s!r} (one of {STRATA})")
            if pp.strata:
                cfg.hierarchy(pp.hierarchy, f"{ref} params.{pname}")
            if pp.values_of:
                ent, col = (pp.values_of.split(".") + [""])[:2]
                cfg.entity(ent, f"{ref} params.{pname}")
                _column(f"{ref} params.{pname}", col)
            gg.params[pname] = pp
        if len(gg.params) > 1:
            _err(ref, "sweep one parameter per gold query; use param_sets for several")
        if gg.params and gg.param_sets:
            _err(ref, "use either params or param_sets")
        for ps in gg.param_sets:
            if not isinstance(ps, dict) or not ps:
                _err(ref, "param_sets entries must be non-empty tables")
            for pname in ps:
                _name(ref, pname)
        if gg.pair_domain is not None:
            pair_domains += 1
            if pair_domains > parameter_pairs.MAX_DOMAINS:
                _err(ref, "at most eight gold queries may declare a pair_domain")
            parameter_pairs.PairDomain(gg.pair_domain, gg.param_sets)
        gg.expect = _expect_cases(ref, gg, expects)
        if gg.decision:
            astra_spec.decision_ref(f"{ref}.decision", gg.decision, cfg.decisions)
        cfg.gold.append(gg)
    for did, decision in sorted(cfg.decisions.items()):
        for oname, option in sorted(decision.options.items()):
            for path, value in option.overrides.items():
                astra_spec.validate_override_path(f"decisions.{did}.options.{oname}.overrides", cfg, path, value)
    if "universes" in raw:
        cfg.universes = astra_spec.validate_universes(raw["universes"], cfg.decisions)
    _accepted_gaps(cfg)
    return cfg


def with_universe(cfg: Config, universe_id: str) -> tuple[Config, dict]:
    """The effective configuration of one configured universe (inherited option overrides applied)
    and its {id, derived_from, selection_sha256, delta_sha256} descriptor."""
    if universe_id not in cfg.universes:
        _err("universes", f"unknown universe {universe_id!r}")
    info = astra_spec.universe_info(cfg, universe_id)
    cfg = replace(cfg, universe=dict(info))
    selection = astra_spec.resolve_decision_selection(cfg.decisions, cfg.universes, universe_id)
    effective = astra_spec.apply_overrides(cfg, astra_spec.resolve_overrides(cfg.decisions, selection))
    check_measures(effective)
    return effective, info


def _accepted_gaps(cfg: Config):
    """verify.accepted_gaps names elements, facets or V4 checks of this configuration (evidence.accepted_names). The
    message gives the position of a bad entry, never the entry."""
    gaps = cfg.verify.accepted_gaps
    if not isinstance(gaps, list) or not all(isinstance(g, str) for g in gaps):
        _err("verify.accepted_gaps", "must be a list of strings")
    known = evidence.accepted_names(cfg)
    for i, g in enumerate(gaps):
        if g not in known:
            _err(f"verify.accepted_gaps[{i}]", "names no measure, hierarchy, ontology.class_column, facet or V4 check "
                                               "(operator and target) of this configuration")
