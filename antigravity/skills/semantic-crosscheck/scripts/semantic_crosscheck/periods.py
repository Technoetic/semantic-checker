"""Periods and clocks: which day, week, month, quarter or year a value names, and what a clock shows at a moment.

A gold query can give a period as a date, a timestamp at its start, a moment (timestamp with time zone) or a label such as
2026-01 or 2026-Q1. Cube always gives the timestamp at the start. verify, expect and check-model read both sides with these
functions, so the three judge the same two values alike.
"""

import datetime as _dt
import re
import zoneinfo
from decimal import Decimal

from . import canon

GRANULARITIES = ("day", "week", "month", "quarter", "year")      # of a gold query in crosscheck.toml
_LABELS = {
    "year": re.compile(r"(\d{4})\Z"),
    "quarter": re.compile(r"(\d{4})[-/. ]?Q([1-4])\Z", re.IGNORECASE),
    "month": re.compile(r"(\d{4})[-/.]?(\d{2})\Z"),
    "week": re.compile(r"(\d{4})-?W(\d{2})\Z", re.IGNORECASE),
}
_DAY = re.compile(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})\Z")
_HOUR = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2})\Z")
_MONTHS = {"month": 1, "quarter": 3, "year": 12}


def split(member: str) -> tuple[str, str]:
    """A member in the map of a gold query as (cube.member, granularity), the granularity "" when it names none."""
    base, _, last = member.rpartition(".")
    return (base, last) if "." in base and last in GRANULARITIES else (member, "")


def members(mapped: dict) -> dict[str, str]:
    """The map of a gold query without granularities: gold column -> cube.member."""
    return {column: split(member)[0] for column, member in mapped.items()}


def later_day(day: _dt.date, days: int) -> str:
    """The day so many days (fewer than 31) after or, with a minus, before this one, as PostgreSQL reads it. Its calendar goes on
    where that of Python ends, and tables use both ends: 9999-12-31 for "still valid" and 0001-01-01 for "always valid"."""
    number, last = day.toordinal() + days, _dt.date.max.toordinal()
    if number > last:
        return f"10000-01-{number - last:02d}"
    return _dt.date.fromordinal(number).isoformat() if number > 0 else f"0001-12-{31 + number:02d} BC"


def zone(name: str) -> _dt.tzinfo:
    """The time zone of this name; LookupError when Python has no data about it."""
    try:
        return _dt.timezone.utc if name == "UTC" else zoneinfo.ZoneInfo(name)
    except (OSError, ValueError) as e:                  # a folder of the data, or a name that is no path below it
        raise LookupError(name) from e


def _label_start(text: str, granularity: str) -> _dt.date | None:
    """First day of a period written as text, such as 2026-01, 2026-Q1 or 2026-W05."""
    if found := _DAY.match(text):
        return _dt.date(*map(int, found.groups()))
    found = _LABELS[granularity].match(text) if granularity in _LABELS else None
    if not found:
        return None
    year, part = int(found[1]), int(found[2]) if granularity != "year" else 1
    if granularity == "week":
        return _dt.date.fromisocalendar(year, part, 1)
    return _dt.date(year, {"quarter": 3 * part - 2}.get(granularity, part), 1)


def _has_zone(value) -> bool:
    return isinstance(value, _dt.datetime) and value.tzinfo is not None


def local(value, tz: _dt.tzinfo):
    """A moment as the clock of this time zone shows it; everything else as it is."""
    return value.astimezone(tz).replace(tzinfo=None) if _has_zone(value) else value


def _is_start(moment, granularity: str) -> bool:
    """Whether a period of this length starts at this moment of a clock."""
    if not isinstance(moment, _dt.datetime) or moment.minute or moment.second or moment.microsecond:
        return False
    if granularity == "hour":
        return True
    if moment.hour or (granularity == "week" and moment.weekday()):
        return False
    return granularity not in _MONTHS or (moment.day == 1 and (moment.month - 1) % _MONTHS[granularity] == 0)


def server_clock(conn, values, tz: _dt.tzinfo) -> dict:
    """What the clock of the server shows for the moments that start no period in the time zone of the query; `values`
    holds pairs (value, granularity).

    date_trunc('month', <date>) is a month, but PostgreSQL returns it as the moment of midnight in the time zone of the
    session. PostgreSQL itself turns it back, so that Python needs no data about that time zone."""
    moments = sorted({value for value, granularity in values
                      if _has_zone(value) and not _is_start(local(value, tz), granularity)})
    if not moments:
        return {}
    shown = conn.run("SELECT CAST(moment AS timestamp) FROM unnest(CAST(:moments AS timestamptz[])) WITH ORDINALITY "
                     "AS sxc_moments(moment, n) ORDER BY n", moments=[moment.isoformat() for moment in moments])
    return {moment: row[0] for moment, row in zip(moments, shown)}


def period_start(value, granularity: str, tz: _dt.tzinfo, clock: dict | None = None) -> str | None:
    """The start of the period a key value names, in the time zone of the query. A value that names none keeps a form
    that equals no period, so it is reported and never matched by chance.

    clock (server_clock): a moment that starts a period only on the clock of the server names that period."""
    if value is None:
        return None
    shown = (clock or {}).get(value) if _has_zone(value) else None
    value = shown if _is_start(shown, granularity) else local(value, tz)
    if isinstance(value, _dt.date):
        return canon.canon(value, "time")
    text = str(value).strip()
    try:
        if isinstance(value, (Decimal, float)) and value % 1 == 0:         # EXTRACT(year ...) gives 2026.0
            text = str(int(value))
        start = _label_start(text, granularity)
        if start is None and (found := _HOUR.match(text)):
            text = f"{found[1]}T{found[2]}:00"
    except (ValueError, ArithmeticError):
        start = None
    form = canon.canon(start or text, "time")
    return form if isinstance(form, str) and "T" in form else f"no {granularity}: {text}"
