"""cube-check.toml: which gold SQL file is compared with which members of an existing Cube model (stage check-model).

load() reads the file and refuses everything it does not understand; resolve() holds the entries against the model that
Cube compiled. Every refusal is a StageError with exit code 2 that names the entry. The format is described in
docs/check-model.md.
"""

import datetime as _dt
import difflib
import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .result import EXIT_CONFIG, StageError

DEFAULT_CONFIG = "cube-check.toml"
GRANULARITIES = ("hour", "day", "week", "month", "quarter", "year")
OPERATORS = frozenset((
    "equals", "notEquals", "contains", "notContains", "startsWith", "notStartsWith", "endsWith", "notEndsWith",
    "gt", "gte", "lt", "lte", "set", "notSet", "inDateRange", "notInDateRange", "beforeDate", "beforeOrOnDate",
    "afterDate", "afterOrOnDate"))
WITHOUT_VALUES = ("set", "notSet")
RUNNER_ENV = ("PG", "CUBEJS_", "SXC_", "NODE_")
PARAMETER = re.compile(r":(\w+)")
WHOLE_PARAMETER = re.compile(r":(\w+)\Z")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-/]*\Z")
_SCALARS = (str, int, Decimal, _dt.date)          # bool is an int, datetime is a date


@dataclass(frozen=True)
class Target:
    """What a gold column is compared with: a member, or a time dimension cut to a granularity."""
    member: str
    granularity: str = ""

    @property
    def key(self) -> str:
        """The name of the value in a Cube row."""
        return f"{self.member}.{self.granularity}" if self.granularity else self.member


@dataclass
class GoldFile:
    name: str
    skip: str = ""
    map: dict = field(default_factory=dict)               # gold column -> Target
    filter: dict = field(default_factory=dict)            # member -> [(operator, [values])]
    dates: dict = field(default_factory=dict)             # time dimension -> (from, to)
    segments: list = field(default_factory=list)
    cases: list = field(default_factory=list)             # [{parameter: value}]
    key: list = field(default_factory=list)
    where: str = ""
    decimals: dict = field(default_factory=dict)          # gold column -> decimals of the gold value
    float_precision: dict = field(default_factory=dict)   # gold column -> "float4" or "float8"
    null_is_zero: bool = False
    ignore_zero_rows: bool = False
    allow_empty: bool = False
    measures: list = field(default_factory=list)          # filled by resolve(): the mapped columns that are measures


@dataclass
class ModelConfig:
    label: str = "command line"                           # how messages name the file
    model: Path | None = None
    gold: Path | None = None
    dsn_env: str = "SXC_PG_DSN"
    timezone: str = "UTC"
    null_is_zero: bool = False
    ignore_zero_rows: bool = False
    max_cases: int = 20
    statement_timeout_ms: int = 60000
    max_rows: int = 50000
    env: list = field(default_factory=list)
    files: dict = field(default_factory=dict)             # gold file name -> GoldFile
    fail_on_uncovered: bool = False                      # command line only


def refuse(where: str, problem: str):
    raise StageError(f"{where}: {problem}", EXIT_CONFIG)


def near(name: str, names) -> str:
    """' (near: a, b)' with at most three names that look like `name`, or nothing."""
    found = difflib.get_close_matches(name, sorted(names), n=3, cutoff=0.5)
    return f" (near: {', '.join(found)})" if found else ""


# ---- reading ------------------------------------------------------------------------------------------------------
def _known_keys(where: str, table, allowed) -> None:
    if not isinstance(table, dict):
        refuse(where, "must be a table")
    for name in table:
        if name not in allowed:
            refuse(where, f"unknown key {name!r}{near(name, allowed)}; allowed: {', '.join(allowed)}")


def _text(where: str, value) -> str:
    if not isinstance(value, str) or not value.strip():
        refuse(where, "must be a text that is not empty")
    return value


def _flag(where: str, value) -> bool:
    if not isinstance(value, bool):
        refuse(where, "must be true or false")
    return value


def _number(where: str, value, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        refuse(where, f"must be a whole number from {low} to {high}")
    return value


def _texts(where: str, value) -> list[str]:
    if not isinstance(value, list) or not value:
        refuse(where, "must be a list with at least one text")
    texts = [_text(where, item) for item in value]
    if len(set(texts)) != len(texts):
        refuse(where, "names an entry twice")
    return texts


def _scalar(where: str, value):
    if not isinstance(value, _SCALARS) or (isinstance(value, Decimal) and not value.is_finite()):
        refuse(where, "must be a text, a number, true, false or a date")
    return value


def _target(where: str, value) -> Target:
    parts = _text(where, value).split(".")
    if len(parts) == 2 and all(parts):
        return Target(value)
    if len(parts) == 3 and all(parts):
        if parts[2] not in GRANULARITIES:
            refuse(where, f"{parts[2]!r} is no granularity; use one of {', '.join(GRANULARITIES)}")
        return Target(f"{parts[0]}.{parts[1]}", parts[2])
    refuse(where, "must be written cube.member or cube.time_dimension.granularity")


def _filter(where: str, value) -> list:
    operator, values = "equals", value
    if isinstance(value, dict):
        _known_keys(where, value, ("operator", "values"))
        operator, values = value.get("operator", "equals"), value.get("values", [])
        if operator not in OPERATORS:
            refuse(where, f"{operator!r} is no operator of Cube{near(str(operator), OPERATORS)}")
    values = values if isinstance(values, list) else [values]
    if operator in WITHOUT_VALUES and values:
        refuse(where, f"the operator {operator} takes no values")
    if operator not in WITHOUT_VALUES and not values:
        refuse(where, "needs at least one value")
    return [(operator, [_scalar(where, item) for item in values])]


def _cases(where: str, value) -> list[dict]:
    if not isinstance(value, list) or not value or not all(isinstance(case, dict) and case for case in value):
        refuse(where, "must be a list of parameter sets, such as [{ year = 2026 }]")
    for number, case in enumerate(value, 1):
        for name, item in case.items():
            for scalar in item if isinstance(item, list) and item else [item]:
                _scalar(f"{where} {number}.{name}", scalar)
    return value


def _table(where: str, value) -> dict:
    if not isinstance(value, dict) or not value:
        refuse(where, "must be a table with at least one entry")
    return value


FILE_KEYS = ("map", "filter", "dates", "segments", "cases", "key", "where", "decimals", "float_precision",
             "null_is_zero", "ignore_zero_rows", "allow_empty", "skip")
FLOAT_PRECISION_KINDS = ("float4", "float8")


def _precision(where: str, value) -> str:
    text = _text(where, value)
    if text not in FLOAT_PRECISION_KINDS:
        refuse(where, f"{text!r} is no float precision; use one of {', '.join(FLOAT_PRECISION_KINDS)}")
    return text


def _gold_file(label: str, name: str, table, defaults: ModelConfig) -> GoldFile:
    where = f"{label} [gold.{name}]"
    _known_keys(where, table, FILE_KEYS)
    entry = GoldFile(name, null_is_zero=defaults.null_is_zero, ignore_zero_rows=defaults.ignore_zero_rows)
    if "skip" in table:
        if len(table) > 1:
            refuse(where, "skip stands alone: remove it or the other keys")
        entry.skip = _text(f"{where} skip", table["skip"])
        return entry
    if "map" not in table:
        refuse(where, "needs map (gold column = \"cube.member\") or skip = \"reason\"")
    entry.map = {column: _target(f"{where} map.{column}", value)
                 for column, value in _table(f"{where} map", table["map"]).items()}
    if "filter" in table:
        entry.filter = {member: _filter(f"{where} filter.{member}", value)
                        for member, value in _table(f"{where} filter", table["filter"]).items()}
    for member, value in _table(f"{where} dates", table["dates"]).items() if "dates" in table else ():
        if not isinstance(value, list) or len(value) != 2:
            refuse(f"{where} dates.{member}", "must be [from, to]; both days are included")
        entry.dates[member] = tuple(_scalar(f"{where} dates.{member}", day) for day in value)
    if "segments" in table:
        entry.segments = _texts(f"{where} segments", table["segments"])
    if "cases" in table:
        entry.cases = _cases(f"{where} cases", table["cases"])
    if "key" in table:
        entry.key = _texts(f"{where} key", table["key"])
    if "where" in table:
        entry.where = _text(f"{where} where", table["where"])
    if "decimals" in table:
        entry.decimals = {column: _number(f"{where} decimals.{column}", value, 0, 20)
                          for column, value in _table(f"{where} decimals", table["decimals"]).items()}
    if "float_precision" in table:
        entry.float_precision = {column: _precision(f"{where} float_precision.{column}", value)
                                 for column, value in _table(f"{where} float_precision", table["float_precision"]).items()}
    for flag in ("null_is_zero", "ignore_zero_rows", "allow_empty"):
        if flag in table:
            setattr(entry, flag, _flag(f"{where} {flag}", table[flag]))
    for option in ("key", "decimals", "float_precision"):
        for column in getattr(entry, option):
            if column not in entry.map:
                refuse(f"{where} {option}", f"{column!r} is not in map{near(column, entry.map)}")
    overlap = sorted(set(entry.decimals) & set(entry.float_precision))
    if overlap:
        refuse(f"{where} float_precision.{overlap[0]}", "cannot be combined with decimals for the same column")
    return entry


MODEL_KEYS = ("path", "gold", "dsn_env", "timezone", "null_is_zero", "ignore_zero_rows", "max_cases",
              "statement_timeout_ms", "max_rows", "env")
LIMITS = {"max_cases": (1, 1000), "statement_timeout_ms": (1, 3_600_000), "max_rows": (1, 1_000_000)}


def _env_names(where: str, value) -> list[str]:
    names = _texts(where, value)
    for name in names:
        if not _NAME.match(name):
            refuse(where, "holds names of environment variables, never their values")
        if name.upper().startswith(RUNNER_ENV):
            refuse(where, f"{name} is set by the runner or kept away from the model's code; remove it")
    return names


def loads(text: str, label: str, folder: Path) -> ModelConfig:
    """The configuration in `text`; `folder` is what its paths are relative to."""
    try:
        document = tomllib.loads(text, parse_float=Decimal)
    except (tomllib.TOMLDecodeError, RecursionError) as e:
        refuse(label, f"is no valid TOML: {e}")
    _known_keys(label, document, ("version", "model", "gold"))
    if type(document.get("version")) is not int or document["version"] != 1:
        refuse(label, "needs version = 1")
    cfg = ModelConfig(label=label)
    where, table = f"{label} [model]", document.get("model", {})
    _known_keys(where, table, MODEL_KEYS)
    if "path" in table:
        cfg.model = folder / _text(f"{where} path", table["path"])
    if "gold" in table:
        cfg.gold = folder / _text(f"{where} gold", table["gold"])
    if "dsn_env" in table:
        if not isinstance(table["dsn_env"], str) or not _NAME.match(table["dsn_env"]):
            refuse(f"{where} dsn_env", "must be the NAME of an environment variable, never a connection string")
        cfg.dsn_env = table["dsn_env"]
    if "timezone" in table:
        cfg.timezone = _text(f"{where} timezone", table["timezone"])
        if not _ZONE.match(cfg.timezone):
            refuse(f"{where} timezone", "must be the name of a time zone, such as Asia/Seoul")
    for flag in ("null_is_zero", "ignore_zero_rows"):
        if flag in table:
            setattr(cfg, flag, _flag(f"{where} {flag}", table[flag]))
    for name, (low, high) in LIMITS.items():
        if name in table:
            setattr(cfg, name, _number(f"{where} {name}", table[name], low, high))
    if "env" in table:
        cfg.env = _env_names(f"{where} env", table["env"])
    files = document.get("gold", {})
    if not isinstance(files, dict):
        refuse(f"{label} [gold]", "must hold one table for each gold file, such as [gold.01_on_hand]")
    cfg.files = {name: _gold_file(label, name, entry, cfg) for name, entry in files.items()}
    return cfg


def load(path: Path) -> ModelConfig:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        refuse(path.name, "cannot be read as UTF-8 text")
    return loads(text, path.name, path.resolve().parent)


# ---- against the model --------------------------------------------------------------------------------------------
class Members:
    """The members that Cube compiled, by name."""

    def __init__(self, facts: dict):
        self.by_name = {member["name"]: member for member in facts["members"]}
        self.cubes = {cube["name"]: cube for cube in facts["cubes"]}

    def public(self, kind: str | None = None) -> list[str]:
        return [name for name, m in self.by_name.items() if m["public"] and kind in (None, m["kind"])]

    def origin(self, name: str) -> str:
        """The member of a cube that a view member stands for; any other member is its own origin."""
        cube = self.cubes[name.split(".")[0]]
        return (self.by_name[name].get("alias") or name) if cube["view"] else name

    def find(self, where: str, name: str, kinds: tuple, wanted: str) -> dict:
        """The public member `name`, or a refusal that says what is wrong with it."""
        member = self.by_name.get(name)
        usable = [n for n in self.public() if self.by_name[n]["kind"] in kinds]
        if member is None:
            refuse(where, f"the model has no member {name!r}{near(name, usable)}")
        cube, _, short = name.partition(".")
        hidden_alone = any(other.startswith(f"{cube}.") for other in usable)          # not a cube that is private as a whole
        if not member["public"] and short in self.cubes[cube]["key_names"] and hidden_alone:
            refuse(where, f"{name} is a primary key, which Cube hides; add public: true to it in the model, or map the same "
                          "column of another cube")
        if not member["public"]:
            refuse(where, f"{name} is not public, so no query can ask for it{near(name, usable)}")
        if member["kind"] not in kinds:
            refuse(where, f"{name} is a {member['kind']}, not {wanted}")
        source = self.cubes[self.origin(name).split(".")[0]]
        if source["data_source"] != "default":
            refuse(where, f"{name} reads the data source {source['data_source']!r}; only the default one is checked")
        return member


def _time(members: Members, where: str, name: str) -> None:
    if members.find(where, name, ("dimension",), "a time dimension")["type"] != "time":
        refuse(where, f"{name} is no time dimension")


def resolve(cfg: ModelConfig, members: Members) -> None:
    """Check every member the entries name, and fill in which mapped columns are measures and which are the key."""
    for entry in cfg.files.values():
        where = f"{cfg.label} [gold.{entry.name}]"
        entry.measures = []
        for column, target in entry.map.items():
            if target.granularity:
                _time(members, f"{where} map.{column}", target.member)
                continue
            found = members.find(f"{where} map.{column}", target.member, ("dimension", "measure"),
                                 "a dimension or a measure")
            if found["kind"] == "measure":
                entry.measures.append(column)
        for name in entry.filter:
            members.find(f"{where} filter", name, ("dimension", "measure"), "a dimension or a measure")
        for name in entry.dates:
            _time(members, f"{where} dates", name)
        for name in entry.segments:
            members.find(f"{where} segments", name, ("segment",), "a segment")
        for column in entry.key:
            if column in entry.measures:
                refuse(f"{where} key", f"{column} is a measure; a key is made of dimensions")
        for column in entry.decimals:
            if column not in entry.measures:
                refuse(f"{where} decimals", f"{column} is no measure")
        entry.key = entry.key or [column for column in entry.map if column not in entry.measures]
