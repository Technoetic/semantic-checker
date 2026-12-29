"""What the `cube` stage says about the measures beyond the model that it serves: the column types and the source rows behind
them, read in READ ONLY transactions of a connection of its own.

  sums over real or double precision   their last digits depend on the order in which the rows are added, so two right
                                       queries can disagree: one not_proven line names these measures. A sum with a factor or a
                                       divisor is added up in numeric, which has no such order
  days in UTC                          a moment (timestamp with time zone) belongs to the day that it has in UTC unless the
                                       measure names a timezone: one not_proven line names the measures without one
  other spellings of a filter value    filter and filter_not compare text exactly. One query per measure counts the rows that
                                       this alone keeps out of the measure or leaves in it, because upper(btrim(value)) is a
                                       value of the filter. Rows found: a passed check with severity = warning for that column
                                       (cube:filter_spelling:<measure>:<column>). None anywhere: one not_proven line, because
                                       then no check of any stage can show whether such rows should count

No status depends on this module. Results hold names of the configuration and counts, never a value.
"""

import datetime
from dataclasses import replace

from . import compare, cube_gen, db

FLOATS = {"real", "double precision"}
SPELLED = cube_gen.STRING_TYPES - {"uuid"}
FLOAT_NOTE = ("a sum over real or double precision depends on the order of the rows, so its last digits can differ between two "
              "right queries. Cast the column to numeric in a view and name the view as the table of the entity")
UTC_NOTE = ("days are days in UTC here, because the column is a timestamp with time zone. For local days set timezone next to "
            "date_column, such as timezone = \"Asia/Seoul\", or filter on a date column that a view adds")
SPELLING_NOTE = ("filters over text: no row of this data holds a filter value in another spelling (capital letters, blanks around "
                 "it), so nothing shows whether such rows are meant too. Ask, and use filter_normalized if they are")


def run(cfg, res) -> None:
    """Adds the lines and checks to the result of the cube stage."""
    measures = [m for m in cfg.measures.values() if not m.parts]     # the parts of another measure are entries of their own
    if not measures:
        return
    conn = db.connect(cfg.source.dsn_env)
    try:
        with db.read_only(conn, cfg.source.statement_timeout_ms):
            read = {m.entity for m in measures} | {lookup.entity for m in measures for lookup in m.joined}
            types = cube_gen.with_lookups(cfg, {e: dict(cube_gen.columns(conn, cfg.entities[e].table)) for e in read})
        res.not_proven += _type_lines(measures, types)
        res.not_proven += _spellings(cfg, conn, measures, types, res)
    finally:
        conn.close()


def _type_lines(measures: list, types: dict) -> list[str]:
    def moment(m, column: str) -> bool:
        return types[m.entity].get(column) == cube_gen.TIMESTAMPTZ and not m.timezone

    floats = [m for m in measures if m.agg == "sum" and not (m.factor or m.divisor) and types[m.entity].get(m.column) in FLOATS]
    days = [m for m in measures if moment(m, m.date_column) or any(
        moment(m, column) and isinstance(value, datetime.date)
        for column, bounds in m.filter_range.items() for value in bounds.values())]
    return [f"{', '.join(f'measures.{m.name}' for m in found)}: {note}" for found, note in ((floats, FLOAT_NOTE), (days, UTC_NOTE))
            if found]


def spelling_sql(cfg, m, types: dict) -> tuple[list, str]:
    """The text columns that a measure filters exactly, as (setting, column), and the query that counts for each the rows
    whose value has another spelling. Every other clause of the measure stays, so only rows that would count are counted."""
    texts = [(key, column) for key in ("filter", "filter_not") for column, values in getattr(m, key).items()
             if types.get(column) in SPELLED and all(isinstance(v, str) for v in values)]
    upper = {column: [v.strip().upper() for v in getattr(m, key)[column]] for key, column in texts}
    loose = replace(m, filter={c: v for c, v in m.filter.items() if ("filter", c) not in texts},
                    filter_normalized={**m.filter_normalized, **{c: upper[c] for key, c in texts if key == "filter"}})
    counts = []
    for key, column in texts:
        name = cube_gen.ref(column)
        exact = f"{name} IN ({', '.join(cube_gen._lit(v) for v in getattr(m, key)[column])})"
        same = f"upper(btrim({name})) IN ({', '.join(cube_gen._lit(v) for v in upper[column])})"
        counts.append(f"count(*) FILTER (WHERE {same} AND NOT {exact})")
    return texts, f"SELECT {', '.join(counts)} FROM {cube_gen.source(cfg, m)} WHERE {cube_gen.where_sql(loose)}"


def _spellings(cfg, conn, measures: list, types: dict, res) -> list[str]:
    lines, asked, found = [], 0, 0
    for m in measures:
        texts, sql = spelling_sql(cfg, m, types[m.entity])
        if not texts:
            continue
        try:
            with db.read_only(conn, cfg.source.statement_timeout_ms):
                counts = conn.run(sql)[0]
        except compare.expected_errors() as e:
            why = compare.error_detail(e)
            lines.append(f"measures.{m.name}: other spellings of its filter values were not counted "
                         f"({why.get('sqlstate') or why['error']})")
            continue
        asked += 1
        for (key, column), n in zip(texts, counts):
            if n:
                found += 1
                res.add(f"cube:filter_spelling:{m.name}:{column}", "pass", f"measures.{m.name}.{key}.{column}",
                        severity="warning", violations=n)
    return [*lines, SPELLING_NOTE] if asked and not found else lines
