"""check-model: one gold SQL file against the members of an existing Cube model.

A comparison has these steps: the gold SQL becomes one statement (gold_statement), the parameters become cases
(cases_of), a case becomes a Cube query (cube_query), both answers become canonical rows (canonical_rows), and Tally adds
up what differs. describe() turns a Tally into the lines a person reads. No line and no detail holds a row value.
"""

import datetime as _dt
import hashlib
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from pathlib import Path

from . import canon, db, numeric_oracle, periods
from .compare import GoldRowLimitError, MissingMember, _index, error_detail
from .cube_client import CubeError
from .model_config import PARAMETER, WHOLE_PARAMETER, GoldFile, Members, near, refuse
from .periods import period_start
from .sql_anti_cheat import AntiCheatError, _consume_block_comment


# ---- the gold SQL -------------------------------------------------------------------------------------------------
_TOKEN = re.compile(r"""(?P<line>--[^\n]*)|(?P<block>/\*)
    |(?P<quoted>(?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'|"(?:[^"]|"")*"
       |(?<![\w$])\$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$|::)
    |:(?P<parameter>[A-Za-z_]\w*)""", re.VERBOSE | re.DOTALL)


def _pieces(sql: str):
    """(kind, text) of the statement in order; kind is sql, comment, quoted or parameter."""
    at = 0
    while found := _TOKEN.search(sql, at):
        yield "sql", sql[at:found.start()]
        at = found.end()
        if found["block"]:
            _, at = _consume_block_comment(sql, found.start())
        kind = "comment" if found["line"] or found["block"] else "quoted" if found["quoted"] else "parameter"
        yield kind, found["parameter"] or found.group()
    yield "sql", sql[at:]


def without_comments(where: str, sql: str) -> str:
    """The statement without comments and without a final semicolon, so that it can stand inside another one."""
    try:
        text = "".join({"comment": " ", "parameter": f":{text}"}.get(kind, text) for kind, text in _pieces(sql))
    except AntiCheatError:
        refuse(where, "has a comment /* that never ends")
    text = text.rstrip().rstrip(";").rstrip()
    if not text:
        refuse(where, "holds no SQL statement")
    return text


def positional(sql: str) -> tuple[str, list[str]]:
    """The statement with $1, $2 ... for its :name parameters, and their names."""
    names, parts = [], []
    for kind, text in _pieces(sql):
        if kind == "parameter":
            if text not in names:
                names.append(text)
            text = f"${names.index(text) + 1}"
        parts.append(text)
    return "".join(parts), names


@dataclass
class GoldRows:
    """What the gold SQL of one case returned."""
    rows: list[dict]
    left_out: list[dict] = field(default_factory=list)          # the rows that do not fulfil `where`
    clock: dict = field(default_factory=dict)                   # moment -> what the clock of the server shows


class GoldSql:
    """The statement that is run for one gold file: at most max_rows rows. With `where`, a last column says for every
    row whether it is compared; the others are needed to know which Cube rows are left out with them."""

    def __init__(self, path: Path, entry: GoldFile | None = None, max_rows: int = 1):
        try:
            sql = without_comments(path.name, path.read_bytes().decode("utf-8-sig"))
        except UnicodeDecodeError:
            refuse(path.name, "is not UTF-8 text")
        self.own_parameters = positional(sql)[1]
        self.entry, self.max_rows, compared = entry, max_rows, ""
        self.has_condition = entry is not None and bool(entry.where)
        if self.has_condition:
            compared = f", (\n{without_comments(f'[gold.{entry.name}] where', entry.where)}\n) IS TRUE AS sxc_compared"
        self.statement, self.parameters = positional(
            f"SELECT sxc_gold.*{compared} FROM (\n{sql}\n) AS sxc_gold\nLIMIT {int(max_rows)}")

    def columns(self, conn) -> list[str]:
        """Names of the returned columns; PostgreSQL only parses the statement."""
        name, columns, _ = conn.prepare_statement(self.statement, ())
        conn.close_prepared_statement(name)
        names = [column["name"] for column in columns or []]
        return names[:-1] if self.has_condition else names

    def rows(self, conn, timeout_ms: int, case: dict, tz: _dt.tzinfo) -> GoldRows:
        given = (case[name] for name in self.parameters)
        values = [array_literal(value) if isinstance(value, list) else as_text(value) for value in given]
        with db.read_only(conn, timeout_ms):
            name, columns, converters = conn.prepare_statement(self.statement, ())
            try:
                context = conn.execute_named(name, values, columns, converters, self.statement)
            finally:
                conn.close_prepared_statement(name)
        if len(context.rows) >= self.max_rows:
            raise GoldRowLimitError("gold result reached row limit")
        names, found = [column["name"] for column in columns], GoldRows([])
        for row in context.rows:
            keep = not self.has_condition or row[-1]
            (found.rows if keep else found.left_out).append(dict(zip(names[:-1] if self.has_condition else names, row)))
        found.clock = server_clock(conn, self.entry, found.rows + found.left_out, tz)
        return found


def server_clock(conn, entry: GoldFile, rows: list[dict], tz: _dt.tzinfo) -> dict:
    """periods.server_clock() of the keys that are cut to a granularity."""
    return periods.server_clock(conn, ((row.get(column), target.granularity) for row in rows
                                       for column, target in entry.map.items() if target.granularity), tz)


def as_text(value) -> str:
    """A parameter or filter value as text: PostgreSQL and Cube both read the type from where it is used."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value.isoformat() if isinstance(value, _dt.date) else str(value)


def array_literal(values: list) -> str:
    """The text of a PostgreSQL array; its type comes from where it is used."""
    quoted = (as_text(item).replace("\\", "\\\\").replace('"', '\\"') for item in values)
    return "{" + ",".join(f'"{item}"' for item in quoted) + "}"


# ---- cases --------------------------------------------------------------------------------------------------------
def _texts_of(values) -> list[str]:
    return [value for value in values if isinstance(value, str)]


def mapped_parameters(entry: GoldFile) -> list[str]:
    """The parameters that filter and dates give to Cube."""
    names = []
    for conditions in entry.filter.values():
        for _, values in conditions:
            names += [found[1] for value in _texts_of(values) if (found := WHOLE_PARAMETER.match(value))]
    for days in entry.dates.values():
        names += [name for value in _texts_of(days) for name in PARAMETER.findall(value)]
    return names


def used_parameters(entry: GoldFile, sql: GoldSql) -> list[str]:
    """Every parameter that a case of this file must give."""
    return list(dict.fromkeys([*sql.parameters, *mapped_parameters(entry)]))


def model_values_of(entry: GoldFile, sql: GoldSql) -> tuple[str, str] | None:
    """(parameter, member) when the values of the only parameter can be asked from the model: it is the whole value of
    exactly one filter entry and stands nowhere else in the mapping."""
    if entry.cases or used_parameters(entry, sql) != sql.own_parameters or len(sql.own_parameters) != 1:
        return None
    name = sql.own_parameters[0]
    uses = [(member, condition) for member, conditions in entry.filter.items() for condition in conditions
            if f":{name}" in condition[1]]
    in_dates = any(name in PARAMETER.findall(value) for days in entry.dates.values() for value in _texts_of(days))
    if len(uses) != 1 or uses[0][1] != ("equals", [f":{name}"]) or in_dates:
        return None
    return name, uses[0][0]


def check_cases(where: str, entry: GoldFile, sql: GoldSql, members: Members) -> None:
    """Refuse a parameter without a value, a value without a parameter, and dates that are none."""
    needed = used_parameters(entry, sql)
    origin = model_values_of(entry, sql)
    if origin:
        found = members.by_name[origin[1]]
        if found["kind"] != "dimension" or found["type"] == "time":
            refuse(where, f"{origin[1]} cannot give the values of :{origin[0]}; add cases")
        cube_query(where, entry, {origin[0]: ""}, "UTC", 1)
        return
    for number, case in enumerate(entry.cases or [{}], 1):
        for name in needed:
            if name not in case:
                refuse(where, f"{entry.name}.sql or its mapping uses :{name}, and case {number} gives no value for it; "
                              f"add cases = [{{ {name} = ... }}]")
        for name in case:
            if name not in needed:
                refuse(where, f"case {number} gives a value for {name!r}, which nothing uses{near(name, needed)}")
        cube_query(where, entry, case, "UTC", 1)


def sample(values: list[str], limit: int) -> list[str]:
    """At most `limit` values, always the same ones: the first in the order of their MD5."""
    return sorted(values, key=lambda value: (hashlib.md5(value.encode("utf-8"), usedforsecurity=False).hexdigest(), value))[:limit]


# ---- the question to Cube -----------------------------------------------------------------------------------------
def _day(where: str, value, case: dict) -> str:
    text = PARAMETER.sub(lambda found: as_text(case[found[1]]), value) if isinstance(value, str) else as_text(value)
    try:
        if len(text) != 10:
            raise ValueError
        return _dt.date.fromisoformat(text).isoformat()
    except ValueError:
        refuse(where, "a date must be a day such as 2026-01-31 (after the parameters are filled in)")


def _filter_values(values: list, case: dict) -> list[str]:
    filled = []
    for value in values:
        found = WHOLE_PARAMETER.match(value) if isinstance(value, str) else None
        item = case[found[1]] if found else value
        filled += [as_text(part) for part in (item if isinstance(item, list) else [item])]
    return filled


def cube_query(where: str, entry: GoldFile, case: dict, timezone: str, max_rows: int) -> dict:
    targets = list(dict.fromkeys(entry.map.values()))
    measures = {entry.map[column] for column in entry.measures}
    ranges = {}
    for member, days in entry.dates.items():
        first, last = (_day(f"{where} dates.{member}", day, case) for day in days)
        if first > last:
            refuse(f"{where} dates.{member}", "the first day is after the last day")
        ranges[member] = [first, last]
    periods = [{"dimension": t.member, "granularity": t.granularity,
                **({"dateRange": ranges[t.member]} if t.member in ranges else {})} for t in targets if t.granularity]
    cut = {period["dimension"] for period in periods}
    periods += [{"dimension": member, "dateRange": days} for member, days in ranges.items() if member not in cut]
    filters = [{"member": member, "operator": operator, **({"values": _filter_values(values, case)} if values else {})}
               for member, conditions in entry.filter.items() for operator, values in conditions]
    return {"measures": [t.member for t in targets if t in measures],
            "dimensions": [t.member for t in targets if t not in measures and not t.granularity],
            "timeDimensions": periods, "filters": filters, "segments": entry.segments, "timezone": timezone,
            "limit": max_rows}


_SQLSTATE = re.compile(r"\[([0-9A-Z]{5})\]")
_NO_PATH = re.compile(r"Can't find join path to join ([\w', ]+)")


def ask_cube(client, query: dict) -> list[dict]:
    client.errors.clear()
    return client.load(query)


def cube_error(client, e: BaseException) -> dict:
    """error_detail() plus the SQLSTATE from the adapter's log and the cubes that no join connects."""
    detail = error_detail(e)
    path = _NO_PATH.search(str(e)) if isinstance(e, CubeError) else None
    if path:
        return {**detail, "reason": "no_join_path", "cubes": path[1].strip()}
    for _ in range(10):                      # the log is read by another thread
        codes = [code for line in list(client.errors) for code in _SQLSTATE.findall(line)]
        if codes:
            return {**detail, "sqlstate": codes[-1]}
        time.sleep(0.05)
    return detail


# ---- canonical rows -----------------------------------------------------------------------------------------------
def zone(name: str) -> _dt.tzinfo:
    try:
        return periods.zone(name)
    except LookupError:
        refuse("[model] timezone", f"Python knows no time zone {name}; check the name, or install the package tzdata "
                                   "where the system has no time zone data")


LOCAL_TIME = "local time"      # Cube returns a time dimension in the time zone of the query, but a time measure in UTC
_ZERO = re.compile(r"[-+]?0?(?:\.0*)?(?:e[-+]\d\d)?")       # how a number type and to_char write 0: 0, 0.00, .00, 0. and 0.0e+00


def _kind(column: str, entry: GoldFile, members: Members, gold: list[dict]) -> str | None:
    """How the values of a column are read (canon.KINDS or LOCAL_TIME); None compares untyped."""
    member = members.by_name[entry.map[column].member]
    if member["kind"] == "dimension" and member["type"] == "time":
        return LOCAL_TIME
    values = [row[column] for row in gold if row[column] is not None]
    if any(isinstance(value, _dt.date) for value in values):
        return "time"
    if column in entry.measures and any(isinstance(value, str) and canon.canon(value, "number") == "0" and not _ZERO.fullmatch(value)
                                        for value in values):
        return "string"             # 00, 00.00, 0E5: codes. Cube calls a measure of type max a number, over a column of texts too
    if member["type"] == "string" and any(not isinstance(value, str) for value in values):
        return None
    return member["type"] if member["type"] in canon.KINDS else None


def canonical_rows(rows: list[dict], names: dict, kinds: dict, entry: GoldFile, tz: _dt.tzinfo,
                   clock: dict | None = None) -> list[dict]:
    """The mapped columns of one side; names gives the key of each column in these rows."""
    result = []
    for row in rows:
        if any(key not in row for key in names.values()):
            raise MissingMember("a row lacks a mapped column")
        out = {}
        for column, key in names.items():
            value = row[key]
            if entry.map[column].granularity:
                value = period_start(value, entry.map[column].granularity, tz, clock)
            elif kinds[column] == LOCAL_TIME:
                value = canon.canon(periods.local(value, tz), "time")
            else:
                value = canon.canon(value, kinds[column])
            out[column] = "0" if value is None and entry.null_is_zero and column in entry.measures else value
        result.append(out)
    return result


# ---- the comparison -----------------------------------------------------------------------------------------------
def _holds(value) -> bool:
    """Whether a canonical value is something else than NULL and the number 0. A text such as 00 is a value: a code (_kind)."""
    return value not in (None, "0")


def _shown_decimals(value: Decimal) -> int:
    """How many decimals a number needs, without zeros at the end."""
    with localcontext(prec=200):
        return max(0, -value.normalize().as_tuple().exponent)


class Tally:
    """What the cases of one gold file added up to. Values stay in memory for describe(); details() holds counts."""

    def __init__(self, entry: GoldFile):
        self.entry = entry
        self.cases = self.failed = 0
        self.lost = 0                                             # failed cases of a value that the model does not have
        self.empty_cases: list[int] = []                          # numbers of the cases that agree on nothing
        self.within = {column: 0 for column in entry.decimals}    # values that agree only because of `decimals`
        self.finer = {column: 0 for column in entry.decimals}     # those of them whose gold value has more decimals
        self.float_bounded = {column: 0 for column in entry.float_precision}
        self.float_indeterminate = {column: 0 for column in entry.float_precision}
        self.allocation_swaps: dict[str, bool] = {}               # measure -> equal total but keyed allocation differs
        self.rows = self.gold_rows = self.cube_rows = 0
        self.only_gold = self.only_cube = self.repeated_gold = self.repeated_cube = self.zero_only = 0
        self.left_out = 0                                         # gold rows that do not fulfil `where`
        self.differing = {column: [] for column in entry.map if column not in entry.key}
        self.with_value = dict.fromkeys(entry.measures, 0)
        self.totals = {column: [Decimal(0), Decimal(0)] for column in entry.measures}
        self.first_failed: tuple[dict, list] | None = None        # the case and its canonical gold rows
        self.missing_days: set[str] = set()                        # dates alone do not say that a total moved
        self.moved = False                                        # describe(): rows went into another period

    def add(self, case: dict, gold: list[dict], cube: list[dict], left_out: int = 0, missing: bool = False) -> bool:
        """missing: the case asks for a value that the gold SQL knows and the model does not (model_values). Returns answers()."""
        entry, text = self.entry, dict.fromkeys(self.entry.key, "string")
        gold_index, repeated_gold = _index(gold, entry.key, text)
        cube_index, repeated_cube = _index(cube, entry.key, text)
        before = self._differences()
        self.cases += 1
        self.left_out += left_out
        self.gold_rows += len(gold)
        self.cube_rows += len(cube)
        self.repeated_gold += len(repeated_gold)
        self.repeated_cube += len(repeated_cube)
        if not entry.measures:
            for column in entry.key:
                if entry.map[column].granularity == "day":
                    days = {row[column] for row in gold if row[column] is not None}
                    self.missing_days.update(days.difference(row[column] for row in cube))
        for column in self.with_value:
            self.with_value[column] += sum(self._tells(column, row) for row in gold)
        for key, g in gold_index.items():
            if key not in cube_index:
                self.only_gold += self._alone(g)
            elif g is not None and cube_index[key] is not None:
                self._pair(g, cube_index[key])
        for key, c in cube_index.items():
            if key not in gold_index:
                self.only_cube += self._alone(c)
        self._add_totals(gold, cube)
        if entry.key and self._differences() != before:
            for column in entry.measures:
                alloc = numeric_oracle.compare_allocation(gold, cube, entry.key, column)
                if alloc["verdict"] == "allocation_swap":
                    self.allocation_swaps[column] = True
        answered = self.answers(gold)
        if self._differences() != before:
            self.failed += 1
            self.lost += missing and answered
            self.first_failed = self.first_failed or (case, gold)
        elif not self.tells(gold):
            self.empty_cases.append(self.cases)
        return answered

    def answers(self, gold: list[dict]) -> bool:
        """Whether a side without rows would differ from these gold rows, whatever `ignore_zero_rows` says."""
        return any(map(self._holds, gold))

    def tells(self, gold: list[dict]) -> bool:
        """Whether these gold rows say something: one holds a value of a measure, or the file has no measure."""
        return any(self._tells(column, row) for row in gold for column in self.entry.measures) if self.entry.measures else bool(gold)

    def _holds(self, row: dict) -> bool:
        """Whether a row holds more than NULL and 0 in its measures, however small. Without measures the key alone counts."""
        return not self.entry.measures or any(_holds(row[column]) for column in self.entry.measures)

    def _tells(self, column: str, row: dict) -> bool:
        """Whether a gold value can show a mistake: it holds something, no empty text, and `decimals` can tell it from 0."""
        exact, decimals = canon.number(row[column]), self.entry.decimals.get(column)
        if exact is not None and decimals is not None and abs(exact) <= canon.half_unit(decimals):
            return False
        return _holds(row[column]) and row[column] != ""

    def _differences(self) -> int:
        return (self.only_gold + self.only_cube + self.repeated_gold + self.repeated_cube
                + sum(len(pairs) for pairs in self.differing.values()))

    def _alone(self, row: dict | None) -> bool:
        """Whether a row that only one side has counts as a difference. `ignore_zero_rows` leaves out one with empty texts as well:
        a part without a note, for which a model of the notes has no row."""
        ignored = self.entry.ignore_zero_rows
        if row is None or self._holds({column: None if value == "" else value for column, value in row.items()} if ignored else row):
            return True
        self.zero_only += 1
        return not ignored

    def _pair(self, gold: dict, cube: dict) -> None:
        self.rows += 1
        for column, pairs in self.differing.items():
            decimals = self.entry.decimals.get(column)
            fp_prec = self.entry.float_precision.get(column)
            if fp_prec is not None and decimals is None:
                if gold[column] == cube[column]:
                    continue
                verdict = numeric_oracle.classify_aggregate_discrepancy(
                    gold[column], cube[column], precision=fp_prec,
                )
                if verdict["verdict"] == "exact":
                    continue
                if verdict["verdict"] == "bounded":
                    self.float_bounded[column] += 1
                    continue
                if verdict["verdict"] == "indeterminate":
                    self.float_indeterminate[column] += 1
                pairs.append((gold[column], cube[column]))
                continue
            if not canon.within(gold[column], cube[column], decimals):
                pairs.append((gold[column], cube[column]))
            elif decimals is not None and gold[column] != cube[column]:
                self.within[column] += 1
                self.finer[column] += _shown_decimals(canon.number(gold[column])) > decimals

    def _add_totals(self, gold: list[dict], cube: list[dict]) -> None:
        with localcontext(prec=200):
            for column, totals in self.totals.items():
                for side, rows in enumerate((gold, cube)):
                    totals[side] += sum(canon.number(row[column]) or 0 for row in rows)

    def without_values(self) -> list[str]:
        """The measures of which no gold row had a value; the file itself when it maps dimensions only and has no gold
        rows. For these an agreement proves nothing."""
        if not self.entry.measures:
            return [] if self.gold_rows else [self.entry.name]
        return [f"{self.entry.name}.{column}" for column, count in self.with_value.items() if not count]

    def only_zero_rows(self) -> bool:
        """Whether the only differences are rows of zeros that one side does not have."""
        return not self.entry.ignore_zero_rows and bool(self.zero_only) and self._differences() == self.zero_only

    def only_null_and_zero(self) -> bool:
        """Whether the only differences are measures that are NULL on one side and 0 on the other."""
        pairs = [pair for column in self.entry.measures for pair in self.differing[column]]
        return bool(pairs) and len(pairs) == self._differences() and all(map(_null_and_zero, pairs))

    def details(self) -> dict:
        counts = {"cases": self.cases, "failed": self.failed, "rows": self.rows}
        extra = {"rows_only_in_gold": self.only_gold, "rows_only_in_cube": self.only_cube,
                 "repeated_keys_in_gold": self.repeated_gold, "repeated_keys_in_cube": self.repeated_cube,
                 "cases_without_values": len(self.empty_cases), "values_that_the_model_lost": self.lost,
                 "values_equal_only_within_decimals": sum(self.within.values()),
                 "values_bounded_by_float_condition": sum(self.float_bounded.values()),
                 "values_float_indeterminate": sum(self.float_indeterminate.values()),
                 "allocation_swaps": sum(bool(v) for v in self.allocation_swaps.values()),
                 "gold_rows_left_out_by_where": self.left_out,
                 "zero_rows_ignored": self.zero_only if self.entry.ignore_zero_rows else 0}
        counts.update({name: count for name, count in extra.items() if count})
        if self.only_zero_rows():
            counts["only_zero_rows"] = True
        if self.only_null_and_zero():
            counts["only_null_and_zero"] = True
        differing = {column: len(pairs) for column, pairs in self.differing.items() if pairs}
        if differing:
            counts["differing_rows"] = differing
            counts["members"] = [self.entry.map[column].member for column in differing]
        return counts


# ---- what a difference looks like ---------------------------------------------------------------------------------
FACTORS = {Decimal(100): "100", Decimal("0.01"): "0.01", Decimal(1000): "1000", Decimal("0.001"): "0.001",
           Decimal(60): "60", Decimal(1) / 60: "1/60", Decimal(-1): "-1"}
ADDITIVE = ("sum", "count", "countDistinct", "count_distinct", "countDistinctApprox", "count_distinct_approx")


def _is_factor(gold: Decimal, cube: Decimal, factor: Decimal, tolerance: Decimal) -> bool:
    """Whether Cube is the gold value times the factor. A gold value that `decimals` calls rounded may be off by its
    tolerance; then only a value far above the tolerance can show a factor."""
    exact = gold * factor
    return abs(gold) > 20 * tolerance and abs(cube - exact) <= abs(factor) * tolerance + abs(exact) * Decimal("1e-9")


def _null_and_zero(pair: tuple) -> bool:
    return set(pair) == {None, "0"}


def looks_like(tally: Tally, column: str, agg: str | None, two_cubes: bool) -> str:
    """The one known cause that fits at least 90 % of the differing rows and at least 3 of them, or nothing. NULL beside 0
    needs no third row to be told."""
    pairs = tally.differing[column]
    entry = tally.entry
    needed = max(3, -(-9 * len(pairs) // 10))

    def fits(test) -> bool:
        return sum(1 for pair in pairs if test(*pair)) >= needed

    if column in entry.measures and pairs and all(map(_null_and_zero, pairs)):
        return "NULL on one side and 0 on the other (set null_is_zero = true when both mean the same)"
    if column not in entry.measures or len(pairs) < 3:
        return ""
    if numeric_oracle.looks_like_float_reassociation(pairs, precision=entry.float_precision.get(column, "float8")):
        prec = entry.float_precision.get(column, "float8")
        return (f"floating-point reassociation noise (if the column is {prec}, declare "
                f"float_precision = {{ {column} = \"{prec}\" }} or compare in exact numeric/Decimal)")
    numbers = [(g, c) for g, c in ((canon.number(g), canon.number(c)) for g, c in pairs) if g is not None and c is not None]
    pairs = numbers
    shown = max((_shown_decimals(g) for g, _ in pairs), default=0)
    if fits(lambda g, c: g and (_shown_decimals(g) or _shown_decimals(c))          # whole numbers are never rounding
            and abs(c - g) <= max(canon.half_unit(shown), abs(g) * Decimal("1e-12"))):
        return f"rounding (give the decimals of the gold value: decimals = {{ {column} = {min(shown, 6)} }})"
    both_ways = any(c < g for g, c in pairs) and any(c > g for g, c in pairs)
    if agg in ADDITIVE and both_ways and _by_period(entry) and _moved(*tally.totals[column], bool(entry.dates)):
        tally.moved = True
        return _other_period(entry)
    if agg in ADDITIVE and both_ways and column in tally.allocation_swaps:
        return ("totals match across keys, yet values swapped between groups "
                "(allocation swap; check join keys, CASE branches and dimension mappings)")
    tolerance = canon.half_unit(entry.decimals[column]) if column in entry.decimals else Decimal(0)
    for factor, name in FACTORS.items():
        if fits(lambda g, c: _is_factor(g, c, factor, tolerance)):
            return f"one constant factor of {name} (a unit or a sign)"
    multiples = {c / g for g, c in pairs if g and c / g == (c / g).to_integral_value() and c / g >= 2}
    if sum(1 for g, _ in pairs if abs(g) > 1) >= 3 and fits(lambda g, c: g and c / g in multiples):
        if len(multiples) == 1:
            return f"one constant factor of {int(multiples.pop())} (a unit, or a join that gives every row the same number of partners)"
        return "the rows are multiplied by a join (check the relationship and the condition of the joins in between)"
    compare = f"compare its filter{' and the joins of the query' if two_cubes else ''} with the gold SQL"
    if agg in ADDITIVE and fits(lambda g, c: c < g):
        return f"the measure leaves rows out ({compare})"
    if agg in ADDITIVE and fits(lambda g, c: c > g):
        return f"the measure counts rows that the gold SQL leaves out ({compare})"
    return ""


def _by_period(entry: GoldFile) -> bool:
    return any(entry.map[key].granularity for key in entry.key)


def _other_period(entry: GoldFile) -> str:
    times = ", ".join(entry.map[key].member for key in entry.key if entry.map[key].granularity)
    return (f"{times} puts the rows into another period (compare timezone in cube-check.toml and casts with AT TIME ZONE "
            "in the model and in the gold SQL)")


def _moved(gold: Decimal, cube: Decimal, window: bool) -> bool:
    """Equal totals of a measure in ADDITIVE although rows differ. A date window cuts the days that moved over its edge, so 2 % may be missing."""
    return bool(gold) and abs(gold - cube) <= (abs(gold) / 50 if window else abs(gold) * Decimal("1e-9"))


def _direction(pairs: list[tuple]) -> str:
    """In how many of the differing rows Cube is lower, higher or NULL."""
    numbers = [(canon.number(g), canon.number(c)) for g, c in pairs]
    counts = {"lower": sum(1 for g, c in numbers if g is not None and c is not None and c < g),
              "higher": sum(1 for g, c in numbers if g is not None and c is not None and c > g),
              "NULL": sum(1 for g, c in pairs if c is None)}
    named = [(name, count) for name, count in counts.items() if count]
    if len(named) == 1 and named[0][1] == len(pairs):
        return f", Cube is {named[0][0]} in all of them"
    return f", Cube is {', '.join(f'{name} in {count}' for name, count in named)}" if named else ""


def _used(entry: GoldFile) -> list[str]:
    return [target.member for target in entry.map.values()] + [*entry.filter, *entry.dates, *entry.segments]


def cubes_of(entry: GoldFile, members: Members) -> set[str]:
    """The cubes whose members a gold file is compared with, also behind views and in filters."""
    return {members.origin(name).split(".")[0] for name in _used(entry)}


def view_joins(entry: GoldFile, members: Members, shortest: list[str] = ()) -> tuple[list[str], list[str]]:
    """The joins that the members of a view bring, and the files of the views whose join_path chose one that is not in
    `shortest`; a join that the SQL of the member brings by itself is no choice of the view."""
    used = {name: members.by_name[name] for name in _used(entry) if members.by_name[name].get("joins")}
    return (sorted({join for member in used.values() for join in member["joins"]}),
            sorted({members.cubes[name.split(".")[0]]["file"] for name, member in used.items()
                    if set(member["joins"]) - set(member.get("sql_joins", ())) - set(shortest)}))


def joins_between(cubes: set[str], joins: list[dict], asked: list[str] = ()) -> list[str]:
    """The joins of a query on these cubes, also through cubes in between: those that a view asks for (view_joins), and
    for the rest the shortest ways from one cube to all others, which is how Cube looks for them. Nothing when no cube
    reaches the others, or when views ask for two ways to one cube, of which Cube takes one."""
    reached = [join.split(".")[1] for join in asked]
    if len(set(reached)) < len(reached):
        return []
    joined = {cube for join in asked for cube in join.split(".")}
    if asked and cubes <= joined:
        return sorted(asked)
    cubes, steps = cubes | joined, {}
    for start, end in ((join["from"], join["to"]) for join in joins):
        if f"{start}.{end}" in asked or (end not in reached and f"{end}.{start}" not in asked):
            steps.setdefault(start, []).append(end)
    ways = []
    for root in sorted(cubes):
        came, queue = {root: ""}, [root]
        for cube in queue:
            for following in steps.get(cube, []):
                if following not in came:
                    came[following] = cube
                    queue.append(following)
        used = set()
        for cube in cubes if cubes <= came.keys() else ():
            while came[cube]:
                used.add(f"{came[cube]}.{cube}")
                cube = came[cube]
        ways += [sorted(used)] if used else []
    return min(ways, key=len, default=[])


def key_suspects(tally: Tally) -> list[str]:
    """The members of the key to look at before the measures: rows stand on one side only, or went into another period."""
    entry = tally.entry
    alone = (tally.only_gold or tally.only_cube) and not tally.only_zero_rows()
    columns = [column for column in entry.key if alone or (tally.moved and entry.map[column].granularity)]
    return list(dict.fromkeys(entry.map[column].member for column in columns))


def also_used(entry: GoldFile) -> list[tuple[str, str]]:
    """(role, member) of what a query uses besides the mapped columns."""
    return [(role, name) for role, names in (("segment", entry.segments), ("filter", entry.filter), ("dates", entry.dates))
            for name in names]


def attribution(tally: Tally, members: Members) -> dict[str, str]:
    """3-way column disagreement attribution (granularity_ambiguity | schema_ambiguity | definition_mismatch)."""
    entry = tally.entry
    public_members = [m for kind in ("dimension", "measure") for m in members.public(kind)]
    ambiguous = numeric_oracle.detect_schema_ambiguity(public_members)
    out: dict[str, str] = {}
    for column, pairs in tally.differing.items():
        if not pairs:
            continue
        target = entry.map[column]
        out[column] = numeric_oracle.attribute_column_disagreement(
            column,
            moved_period=tally.moved,
            duplicate_candidates=ambiguous.get(target.member, ()),
            has_granularity=bool(target.granularity),
        )
    return out


def describe(tally: Tally, members: Members, place, joins: list[str], views: list[str] = ()) -> list[str]:
    """The lines below "FAIL gold:<file>". place(member) gives the file and line of a member's definition; joins are the
    joins between the cubes of the query, and views the files whose join_path chose another way than the shortest."""
    entry, lines = tally.entry, []
    for column, pairs in tally.differing.items():
        if not pairs:
            continue
        member = entry.map[column].member
        origin = members.origin(member)
        shown = f"{member} -> {origin}" if origin != member else member
        lines.append(f"{column} <- {shown} ({place(member)}): {len(pairs)} of {tally.rows} rows differ"
                     f"{_direction(pairs) if column in entry.measures else ''}")
        cause = looks_like(tally, column, members.by_name[member]["agg"], bool(joins) or len(cubes_of(entry, members)) > 1)
        if cause:
            lines.append(f"looks like: {cause}")
    keys = ", ".join(entry.key) or "no key: one row expected"
    beside = [column for column in entry.map if column not in entry.measures and column not in entry.key]
    cure = f"add {', '.join(beside)} to key" if beside else "add the missing column to map"
    for count, side in ((tally.repeated_gold, "gold"), (tally.repeated_cube, "Cube")):
        if count:
            lines.append(f"{count} keys stand in more than one {side} row (key: {keys}); {cure}")
    for count, side in ((tally.only_gold, "the gold result"), (tally.only_cube, "Cube")):
        if count:
            lines.append(f"{count} rows are only in {side} (key: {keys})")
    if tally.only_gold or tally.only_cube:
        lines += [f"key {column} <- {entry.map[column].key} ({place(entry.map[column].member)})" for column in entry.key]
    if joins:
        chosen = f" (join_path in {', '.join(views)})" if views else ""
        lines.append(f"joins in this query: {', '.join(joins)}{chosen}")
    others = [f"{role} {name} ({place(name)})" for role, name in also_used(entry)]
    if others:
        lines.append(f"also used in this query: {', '.join(others)}")
    if tally.only_gold or tally.only_cube:
        # A period that one side lacks shows that rows moved only by totals that add up, and one or two show nothing.
        totals = [both for column, both in tally.totals.items() if members.by_name[entry.map[column].member]["agg"] in ADDITIVE]
        told = totals and (tally.only_gold and tally.only_cube or tally.only_gold + tally.only_cube >= 3)
        if tally.missing_days:
            count = len(tally.missing_days)
            lines.append(f"{count} {'day' if count == 1 else 'days'} missing from the model")
        elif not tally.rows and tally.gold_rows and tally.cube_rows and not (tally.repeated_gold or tally.repeated_cube):
            lines.append(f"looks like: the key holds another form of the value ({keys}: spaces, upper and lower case, "
                         "leading zeros, a date without its granularity such as .day, a moment in another time zone); no "
                         "key is in both results")
        elif tally.only_zero_rows():
            lines.append("looks like: only rows of zeros (set ignore_zero_rows = true when a missing row means 0)")
        elif told and _by_period(entry) and not any(tally.differing.values()) and all(
                _moved(*both, bool(entry.dates)) for both in totals):
            tally.moved = True
            lines.append(f"looks like: {_other_period(entry)}")
    return lines


def canonical_case(entry: GoldFile, members: Members, gold: GoldRows, cube: list[dict], tz: _dt.tzinfo) -> tuple:
    """The canonical rows of both sides of one case; the types of the gold values decide how both are read. A Cube row
    goes when its key stands only in gold rows that `where` leaves out."""
    kinds = {column: _kind(column, entry, members, gold.rows + gold.left_out) for column in entry.map}
    own = {column: column for column in entry.map}
    kept = canonical_rows(gold.rows, own, kinds, entry, tz, gold.clock)
    asked = canonical_rows(cube, {column: target.key for column, target in entry.map.items()}, kinds, entry, tz)
    if gold.left_out:
        def key(row):
            return tuple(row[column] for column in entry.key)
        gone = {key(row) for row in canonical_rows(gold.left_out, own, kinds, entry, tz, gold.clock)} - {key(row) for row in kept}
        asked = [row for row in asked if key(row) not in gone]
    return kept, asked


def unordered(rows: list[dict]) -> list[str]:
    """A form of the rows that is equal when the rows are, in whatever order they came."""
    return sorted(repr(list(row.items())) for row in rows)
