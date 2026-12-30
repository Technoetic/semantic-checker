"""After a gold query and Cube disagreed (verify's V1 and V2 checks): which configuration entry to look at first.

A failed comparison says which gold columns differ and which side lacks rows. gold.map leads from a column to a Cube
member, and naming.py from the member's cube to the entry of crosscheck.toml it is generated from. The step names that
entry instead of the gold query that happened to notice, narrowed down by what the run already knows:

  confirmed   an entry is not named when an authored gold query of the same run returned the right rows, compared values
              of the member without a difference and compared so many that it would have shown this one (UNSEEN). A
              measure is confirmed in parts: its definition (entity, column, agg, by, filters) also by another measure
              with the same definition, date_column only by a query that filters by date, closure_join only by a query
              through the closure. A lookup and the table that it finds are confirmed by another measure that reads them, one
              that only finds the date by a query that uses the date (found_right). A combine or ratio measure is followed
              by the measures that it is made of. The copy of a node table at one end of the closure confirms nothing about
              the copy at the other end, which holds other nodes (a node without children is no ancestor)
  shared      the entry that explains the most differences comes first, and every entry is named once. When two gold
              queries differ in the same member, its entry is named although a third query confirms it: that is likelier
              than two wrong gold queries, and the third may ask for rows where the mistake does not show. Lookups that
              explain the same differences are named together
  key         when nothing that Cube looks up by the key of a node entity is found (V3 additive and pair checks) or
              agrees (gold queries), the key comes before the entries that look it up. Two of them have to show it, two
              measures or a measure and a hierarchy, and one that finds a row speaks for the key. With gold queries alone
              they must not share a column that looks it up (a combine or ratio has those of its parts), because a mistake
              in one measure shows in all that share it; a run with V3 decides. When a single measure looks it up and finds
              nothing, its by and the key are the two halves of the join, so the key stands after by
  extra rows  when all that differs is that Cube has rows one gold query lacks, its gold SQL comes before the node entity:
              an inner JOIN or a condition removes rows there, while a table with too many rows shows in every gold
              query that reads it
  tried       trials() repeats the first differing comparison of up to MAX_TRIED gold queries with one thing changed in
              memory: columns moved into or out of zero_if_null, the members of two columns exchanged in map, one column
              reading another member (the value of another measure, another depth or count of the closure), the two ends
              of the closure exchanged. The change that removes the difference says what to look at
  no value    when Cube returned no value of a measure in any row of the run although the gold SQL has some, the filters
              that decide about its rows come first (unanswered): a misspelt value in a filter selects nothing
  binary      a measure over a real or double precision column comes first when no trial explains its difference: both sides
              can be right and still differ in the last digits (float_notes). So does the qty of a hierarchy whose quantity
              the closure oracle could not read exactly

A comparison cannot tell which side is wrong, so every sentence keeps the gold SQL as the other candidate. Nothing here
changes a status. The text holds names from the configuration and counts, never a row value.
"""

import json
import re
from dataclasses import dataclass, field, replace
from itertools import combinations

from . import compare, naming, periods

MAX_TRIED = 5       # gold queries whose first differing comparison trials() repeats
MAX_EXCHANGED = 4   # differing columns of one gold query whose members are exchanged in pairs
MAX_READ = 6        # other members tried for the columns of one gold query, each with a query of its own
HELD = 3            # values a column has to hold before its agreement with another member says something
NAMED = 3           # columns, gold queries or entries named in one sentence; the rest are counted
LAST_DIGITS = {"real": 1e-2, "double precision": 1e-9}   # how far two right sums can be apart (canon.apart), real over a million rows
UNSEEN = 0.05       # a query confirms an entry when the chance that its rows all miss the difference is below this
ENDS = ("ancestor", "descendant")
WALKED = ("min_depth", "max_depth", "path_count")
WALK = (*WALKED, "pairs")   # closure members that depend on the edges alone
ONCE = "tried on one comparison"
RERUN = "then rerun build, cube and verify"
FILTERS = ("filter", "filter_normalized", "filter_not", "filter_range")
# closure_oracle.KEY_TYPES, as a user writes them
ORACLE_KEYS = "smallint, integer, bigint, numeric, text, varchar, char(n), uuid, boolean, date, timestamp and timestamptz"


def oracle_notes(cfg, h) -> dict[str, str]:
    """{reason of v3:closure_oracle: what to do} for the reasons that lie in the columns of the hierarchy and not in a stage
    before verify. The reason alone does not say which column it is, nor whether the type or a value is behind it;
    closure_limits.next_steps reads the types of the keys and says more."""
    table = cfg.entities[h.edge].table
    return {"unsupported_key_type_or_collation":
            f"hierarchies.{h.name}: the independent recomputation compares parent ({h.parent}) and child ({h.child}) of {table} "
            f"only when both have the same type, one of {ORACLE_KEYS}, with a deterministic collation (a domain counts as the "
            f"type under it). Cast both, and the columns compared with them (the key of entities.{h.node}, by of its measures), to "
            "one such type in views, use the views as the tables of the entities and read them in the gold SQL too",
            "unsupported_key":
            f"hierarchies.{h.name}: parent ({h.parent}) or child ({h.child}) of {table} holds NaN or an infinity, which is no key; "
            "correct these lines",
            "unsupported_quantity":
            f"hierarchies.{h.name}: quantity ({h.quantity}) of {table} is real or double precision, or holds NaN or an "
            "infinity, so the closure has no exact quantity to compare; cast it to numeric in a view, correct NaN and infinite "
            f"values, use the view as the table of entities.{h.edge} and read it in the gold SQL too"}


def float_notes(cfg, model: dict, res=None, differing: dict | None = None) -> dict[str, str]:
    """{Cube member: what to do} for the measures whose value comes from a real or double precision column (cube_gen
    records that type as meta.sxc_type), also through a term of a combine measure, and for the qty of a hierarchy whose quantity
    the closure oracle of `res` could not read exactly. There is no tolerance: numeric gives both sides the same digits. An
    average, a ratio or a value with a divisor is calculated in numeric already, and the gold SQL rounds it. A measure that is
    further apart from a gold query of the run than last digits explain (`differing`, from remember) gets no note: a filter, a
    key column or a table is wrong, and the note would hide that. The term without a factor or a divisor is named first."""
    meta = {f"{c.get('name')}.{x.get('name')}": x.get("meta") or {} for c in model.get("cubes", []) for x in c.get("measures", [])}
    members = {m.name: f"{naming.cube_measure(m.name)}.{naming.MEASURE_VALUE}" for m in cfg.measures.values()}

    def note(t) -> str:
        found = meta[members[t.name]]
        column = found.get("sxc_column", t.column)
        return (f"measures.{t.name}: column {column} is {found['sxc_type']}, whose last digits differ between Cube and PostgreSQL and "
                "with the order of addition; cast it to numeric in a view, use the view as the table of entities."
                f"{cfg.held(t.entity, column)[0].name} and read it in the gold SQL too")
    apart: dict[str, float] = {}
    for g in cfg.gold:
        for column, part in (differing or {}).get(g.id, {}).get("apart", {}).items():
            apart[g.map[column]] = max(part, apart.get(g.map[column], 0.0))
    notes = {}
    for m in cfg.measures.values():
        inexact = [t for t in m.sources if m.agg != "ratio" and meta.get(members[t.name], {}).get("sxc_type")]
        if inexact and apart.get(members[m.name], 0.0) <= max(LAST_DIGITS.get(meta[members[t.name]]["sxc_type"], 0.0) for t in inexact):
            notes[members[m.name]] = note(min(inexact, key=lambda t: bool(t.factor or t.divisor)))
    for h in cfg.hierarchies.values():
        if any(c.id == f"v3:closure_oracle:{h.name}" and c.detail.get("reason") == "unsupported_quantity"
               for c in (res.checks if res is not None else ())):
            notes[f"{naming.cube_closure(h.name)}.qty"] = oracle_notes(cfg, h)["unsupported_quantity"]
    return notes


def float_step(note: str) -> str:
    return f"{note}, {RERUN}. A difference that stays after that has another cause"


# ---- one change tried in memory ----------------------------------------------------------------------
class _Remembering:
    """The run's Cube client with a memory: most trials only read the same rows differently."""

    def __init__(self, client):
        self.client, self.answers = client, {}

    def load(self, query: dict):
        key = json.dumps(query, sort_keys=True, default=str)
        if key not in self.answers:
            self.answers[key] = self.client.load(query)
        return self.answers[key]


def remember(differing: dict, gold_id: str, params: dict, result: dict) -> None:
    """Keep the first binding of a gold query whose columns differ, how far each column is apart at most, and the first
    binding with rows on one side only for which the gold SQL returned rows (without them no change could make rows agree)."""
    if result.get("mismatched_columns"):
        seen = differing.setdefault(gold_id, {})
        seen.setdefault("columns", (params, sorted(result["mismatched_columns"])))
        most = seen.setdefault("apart", {})
        most.update({column: max(part, most.get(column, 0.0)) for column, part in result.get("apart", {}).items()})
    if result.get("gold_rows") and (result.get("missing_in_cube") or result.get("extra_in_cube")):
        differing.setdefault(gold_id, {}).setdefault("rows", params)


def count_values(answered: dict, gold, result: dict) -> None:
    """Adds the values of one comparison, per Cube member: those that Cube returned (not NULL) and those of the gold SQL."""
    for column, member in periods.members(gold.map).items() if "cube_values" in result else ():
        cube = result["cube_values"][column]
        found = answered.setdefault(member, [0, 0])
        found[0] += cube
        found[1] += result["filled_rows"][column] - cube


def unanswered(tried: dict, cfg, answered: dict) -> None:
    """Adds to the trials of every gold query, as `no_value`, the columns for whose member Cube returned no value in any row
    of the run while the gold SQL has values."""
    for gold in cfg.gold:
        silent = [c for c, m in periods.members(gold.map).items() if m in answered and not answered[m][0] and answered[m][1]]
        if silent:
            tried.setdefault(gold.id, {})["no_value"] = silent


def trials(conn, client, cfg, kinds: dict, differing: dict) -> dict[str, dict]:
    """What removed the difference of a gold query, per gold id: `zero_if_null` (columns), `exchanged` (two columns),
    `reads` (a column and another member) or `ends` (a hierarchy). `differing` comes from remember(); a comparison that
    cannot run says nothing."""
    found: dict[str, dict] = {}
    for gold in [g for g in cfg.gold if g.id in differing][:MAX_TRIED]:
        cube, gold_rows, seen, what = _Remembering(client), {}, differing[gold.id], {}

        def again(changed, params) -> dict:
            r = compare.run_binding(conn, cube, cfg, changed, params, cache=gold_rows,
                                    types=compare.gold_kinds(changed, kinds))
            return {} if "error" in r else r

        if "columns" in seen:
            params, columns = seen["columns"]
            moved = [c for c in gold.zero_if_null if c not in columns] + [c for c in columns if c not in gold.zero_if_null]
            r = again(replace(gold, zero_if_null=moved), params)
            what["zero_if_null"] = [c for c in columns if r and c not in r["mismatched_columns"]]
            rest = [c for c in columns if r and c not in what["zero_if_null"]][:MAX_EXCHANGED]
            for a, b in combinations(rest, 2):
                r = again(replace(gold, map={**gold.map, a: gold.map[b], b: gold.map[a]}), params)
                if r and not {a, b} & set(r["mismatched_columns"]):
                    what["exchanged"] = [a, b]
                    break
            else:
                what["reads"] = _other_member(cfg, gold, rest, lambda changed: again(changed, params))
        for h in cfg.hierarchies if "rows" in seen else ():
            changed = _other_ends(gold, h)
            r = again(changed, seen["rows"]) if changed else {}
            if r.get("matched_rows") and not r["missing_in_cube"] and not r["extra_in_cube"]:
                what["ends"] = h
        found[gold.id] = {k: v for k, v in what.items() if v}
    return found


def _alternatives(cfg, gold, column: str) -> list[str]:
    """What a column may have been meant to read: another depth or count of the same closure, or the value of another
    measure that the dimensions of the query join, a measure with the name of the column first."""
    member, dimensions = gold.map[column], {d for d in gold.cube_query.get("dimensions", []) if isinstance(d, str)}
    cube, _, name = member.partition(".")
    if cube in {naming.cube_closure(h) for h in cfg.hierarchies}:
        kind = next((k for k in (WALKED, naming.CLOSURE_MEASURES) if name in k), ())
        return [f"{cube}.{other}" for other in kind if other != name]
    values = [f"{naming.cube_measure(m)}.{naming.MEASURE_VALUE}" for m in sorted(cfg.measures, key=lambda m: m != column)]
    if member not in values or any(d.startswith(f"{cube}.") for d in dimensions):   # the rows are those of the measure
        return []
    return [v for v in values if v != member and unjoined(cfg, {*dimensions, v}) is None]


def _reading(gold, column: str, member: str):
    """The gold query with one column that reads another member."""
    old, query = gold.map[column], dict(gold.cube_query)
    kept = [old] if any(m == old for c, m in gold.map.items() if c != column) else []
    for role in ("dimensions", "measures"):
        if old in query.get(role, []):
            query[role] = list(dict.fromkeys(m for x in query[role] for m in ([*kept, member] if x == old else [x])))
    return replace(gold, cube_query=query, map={**gold.map, column: member})


def _other_member(cfg, gold, differing: list, again) -> list[str]:
    """[column, member] when one column that reads this member removes the difference; [] when no such change was found.
    A dimension decides how the rows are grouped, so one that agrees can be the wrong one as well."""
    tried = 0
    for column in [*differing, *[c for c in gold.map if c not in differing]] if differing else []:
        for member in _alternatives(cfg, gold, column):
            if tried == MAX_READ:
                return []
            tried += 1
            r = again(_reading(gold, column, member))
            wanted = [column] if column in differing else differing
            if (r and not r["missing_in_cube"] and not r["extra_in_cube"] and not set(wanted) & set(r["mismatched_columns"])
                    and all(r["value_rows"].get(c, 0) >= HELD for c in wanted)):
                return [column, member]
    return []


def _other_ends(gold, h: str):
    """The gold query asked from the other end of the closure of h, or None when it names no end of it."""
    closure = naming.cube_closure(h)
    ends = dict(zip([f"{closure}.{e}" for e in ENDS], [f"{closure}.{e}" for e in reversed(ENDS)]))
    copies = {naming.cube_ancestor(h): naming.cube_descendant(h), naming.cube_descendant(h): naming.cube_ancestor(h)}

    def other(text: str) -> str:
        cube, dot, column = text.partition(".")
        return ends.get(text) or (copies[cube] + dot + column if dot and cube in copies else text)

    def walk(o):
        if isinstance(o, dict):
            return {other(k): walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return other(o) if isinstance(o, str) else o

    query = walk(gold.cube_query)
    return None if query == gold.cube_query else replace(gold, cube_query=query,
                                                         map={c: other(m) for c, m in gold.map.items()})


# ---- what the checks saw -----------------------------------------------------------------------------
@dataclass
class _Seen:
    """The V1 and V2 checks of one gold query, added up (V1 repeats a binding of V2, so it counts only without V2)."""
    gold: object
    ref: str                                      # gold[<position>] <id>, as the checks name it
    members: set                                  # every Cube member the query uses
    values: dict = field(default_factory=dict)    # member -> matched rows whose gold value holds something
    authored: bool = False                        # authored gold SQL with at least one compared row
    columns: dict = field(default_factory=dict)   # gold column -> matched rows that differ
    rows: int = 0                                 # rows the gold SQL returned
    missing: int = 0                              # keys only the gold SQL returned
    extra: int = 0                                # keys only Cube returned
    repeated: int = 0                             # keys that came more than once from Cube
    repeated_gold: int = 0                        # the same for the gold SQL
    whole: dict = field(default_factory=dict)     # gold column with values -> whether every one of them differs

    @property
    def map(self) -> dict:
        """Gold column -> Cube member, a period without its granularity."""
        return periods.members(self.gold.map)

    @property
    def rows_agree(self) -> bool:
        return not (self.missing or self.extra or self.repeated or self.repeated_gold)

    def uses(self, name: str) -> bool:
        """Whether the query uses a member, or any member of a cube."""
        return any(m == name or m.startswith(name + ".") for m in self.members)

    def share(self, column: str) -> float:
        """How much of what was compared differs: values of a column, or rows on one side only when column is ''."""
        matched = max(self.rows - self.missing, 0)
        if column:
            return min(1.0, self.columns[column] / max(matched, 1))
        return (self.missing + self.extra) / max(matched + self.missing + self.extra, 1)


def _seen(cfg, res) -> list[_Seen]:
    recorded = {g["id"]: g for g in (getattr(res, "evidence", None) or {}).get("gold", [])}
    found = []
    for i, g in enumerate(cfg.gold):
        e = recorded.get(g.id, {})
        v1 = [c.detail for c in res.checks if c.id == f"v1:{g.id}"]
        v2 = [c.detail for c in res.checks if c.id.startswith(f"v2:{g.id}:")]
        once = 1 - 1 / e["comparisons"] if v1 and v2 and e.get("comparisons", 0) > 1 else 1   # value_rows hold both
        s = _Seen(g, f"gold[{i}] {g.id}", {*periods.members(g.map).values(), *e.get("uses_only", [])},
                  {m: n * once for m, n in e.get("value_rows", {}).items()},
                  e.get("kind") == "authored" and e.get("nonempty_comparisons", 0) > 0)
        for d in v2 or v1:
            for column, n in d.get("mismatched_columns", {}).items():
                s.columns[column] = s.columns.get(column, 0) + n
            s.rows += d.get("rows_compared", d.get("gold_rows", 0))
            s.missing += d.get("missing_in_cube", 0)
            s.extra += d.get("extra_in_cube", 0)
            s.repeated += d.get("duplicate_keys_cube", 0)
            s.repeated_gold += d.get("duplicate_keys_gold", 0)
        s.whole = {column: sum(d.get("mismatched_columns", {}).get(column, 0) for d in v1 + v2) >= e["value_rows"][member]
                   for column, member in g.map.items() if e.get("value_rows", {}).get(member)}
        found.append(s)
    return found


# ---- which entry explains it --------------------------------------------------------------------------
@dataclass
class _Cause:
    """An entry that can explain differences: `parts` are the settings to compare (name -> what the entry says), `why`
    is set when a trial or the other gold queries say more than the comparison does."""
    entry: str
    parts: dict
    why: str = ""
    differences: list = field(default_factory=list)   # (_Seen, gold column, or "" for rows on one side)


def _definition(m) -> tuple:
    return (m.entity, m.column, m.agg, m.by, m.filter, m.filter_normalized, m.filter_not, m.filter_range,
            m.timezone if m.filter_range else "", m.terms, m.numerator, m.denominator, m.scale, m.factor, m.divisor, m.joined)


def settings(m, node: str = "") -> dict:
    """The settings that define what a measure adds up, as a sentence shows them. `node` is set when nothing finds its rows."""
    if m.agg == "combine":
        return {"agg": m.agg, "terms": ", ".join(f"{name} = {factor:f}" for name, factor in m.terms.items())}
    if m.agg == "ratio":
        return {"agg": m.agg, "numerator": m.numerator, "denominator": m.denominator, "scale": f"{m.scale:f}"}
    filters = {key: ", ".join(getattr(m, key)) for key in FILTERS if getattr(m, key)}
    changed = {key: getattr(m, key) for key in ("factor", "divisor") if getattr(m, key)}
    return {"entity": f"entities.{m.entity}", "column": m.column, **changed, "agg": m.agg, "by": m.by, **({"node": node} if node else {}),
            **(filters or {"filter": "none"})}


def _lookup(found) -> dict:
    return {"entity": f"entities.{found.entity}", **({"only_row": "true"} if found.only_row else {"by": ", ".join(found.by)})}


def _found_by(parts: dict) -> str:
    """The settings of a lookup (_lookup) as one part of another entry."""
    return f"the only row of {parts['entity']}" if "only_row" in parts else f"{parts['entity']} by {parts['by']}"


class _Search:
    def __init__(self, cfg, res, tried: dict, floats: dict):
        self.cfg, self.tried, self.floats = cfg, tried, floats
        self.seen, self.checks = _seen(cfg, res), res.checks
        self.owners = {naming.cube_entity(e): ("entities", e) for e in cfg.entities}
        self.owners.update({naming.cube_measure(m): ("measures", m) for m in cfg.measures})
        self.dropped = {}   # hierarchy -> edges inside cycles that on_cycle = "report" left out
        for h in cfg.hierarchies.values():
            self.owners[naming.cube_closure(h.name)] = ("hierarchies", h.name)
            self.owners[naming.cube_ancestor(h.name)] = self.owners[naming.cube_descendant(h.name)] = ("entities", h.node)
            self.dropped[h.name] = sum(c.detail.get("dropped_cycle_edges", 0) for c in res.checks
                                       if c.id == f"v3:closure_oracle:{h.name}")
        self.lost = {node: self._lost(node) for node in cfg.entities}
        self.silent = {s.map[c] for s in self.seen for c in self.tried.get(s.gold.id, {}).get("no_value", ())} & {
            f"{naming.cube_measure(m)}.{naming.MEASURE_VALUE}" for m in cfg.measures}

    # -- what other gold queries confirm against a difference in this share of the rows
    def confirmed(self, share: float, member: str, also: str = "") -> bool:
        """An authored gold query returned the right rows and compared enough values of the member without a difference
        (in one of its columns: another one that reads the member can be meant to read something else); `also` names a
        member or cube that query must use as well."""
        return any(s.authored and s.rows_agree and (not also or s.uses(also))
                   and any(m == member and c not in s.columns for c, m in s.map.items())
                   and (1 - share) ** s.values.get(member, 0) < UNSEEN for s in self.seen)

    def defined(self, share: float, m) -> bool:
        return any(self.confirmed(share, f"{naming.cube_measure(x.name)}.{naming.MEASURE_VALUE}")
                   for x in self.cfg.measures.values() if _definition(x) == _definition(m))

    def agrees(self, share: float, cube: str, column: str) -> bool:
        """An authored gold query that uses this column of the cube (any column when it is "") returned the right rows,
        enough of them for this difference to show, and no column of the cube differed."""
        for s in self.seen:
            differing = {s.gold.map[c].split(".", 1)[0] for c in s.columns if c in s.gold.map}
            if (s.authored and s.rows_agree and s.uses(f"{cube}.{column}" if column else cube) and cube not in differing
                    and (1 - share) ** s.rows < UNSEEN):
                return True
        return False

    def readable(self, share: float, entity: str, member: str = "") -> bool:
        """The entity reads the right table: a gold query agreed on its own cube or on a measure of it. `member` is the one
        the difference was seen in; unless it is the key, only a query that uses the same column says something about it.
        A copy of a node table at a closure end is confirmed by that copy as well, and the table by the copies at both
        ends when most rows differ: only nodes outside the hierarchy are in neither. A table that lookups find is confirmed
        with one of them."""
        cube, _, column = member.partition(".")
        column = "" if column in self.cfg.entities[entity].key else column
        if self.agrees(share, naming.cube_entity(entity), column):
            return True
        for h in self.cfg.hierarchies.values():
            ends = {naming.cube_ancestor(h.name), naming.cube_descendant(h.name)}
            if h.node == entity and (cube in ends or share > 0.5) and all(
                    self.agrees(share, end, column) for end in ({cube} if cube in ends else ends)):
                return True
        return not column and (any(m.entity == entity and self.defined(share, m) for m in self.cfg.measures.values()) or self.found_right(
            share, {(e.name, found.name) for e in self.cfg.entities.values() for found in e.lookup.values() if found.entity == entity}))

    # -- the parts of an entry that can explain a difference; none when all of them are confirmed
    def measure(self, s: _Seen, share: float, name: str, asked: str = "") -> dict:
        """asked: the measure of the query that this one is a part of."""
        m, value, node = self.cfg.measures[name], f"{naming.cube_measure(name)}.{naming.MEASURE_VALUE}", ""
        if m.node and not m.parts and any(seeker[0] in (name, asked) for seeker in self.lost[m.node][0]):
            node = f"entities.{m.node}, key {', '.join(self.cfg.entities[m.node].key)}"
        parts, read = ({"node": node} if node else {}), []
        if not self.defined(share, m):
            parts, read = settings(m, node), [c for c in m.columns if c != m.date_column]
        dates = [f"{naming.cube_measure(n)}.{naming.MEASURE_TS}" for n in (name, asked) if n]
        if m.date_column and any(map(s.uses, dates)) and not self.confirmed(share, value, dates[0]):
            parts["date_column"] = m.date_column
            parts.update({"timezone": m.timezone} if m.timezone else {})
            read.append(m.date_column)
        if read and not m.parts:                  # the lookups behind these settings
            parts.update({f"entities.{m.entity}.lookup.{found.name}": _found_by(_lookup(found)) for found in self.cfg.entities[m.entity].joined(read)
                          if self.lookup(share, m.entity, found)})
        closures = [naming.cube_closure(h) for h in self.cfg.hierarchies if s.uses(naming.cube_closure(h))]
        if m.closure_join and any(not self.confirmed(share, value, c) for c in closures):
            parts["closure_join"] = m.closure_join
        return parts

    def hierarchy(self, s: _Seen, share: float, name: str, member: str = "") -> dict:
        """For a closure member, or for the rows of a query through the closure when member is empty."""
        h, closure = self.cfg.hierarchies[name], naming.cube_closure(name)
        parts = {"edge": f"entities.{h.edge}", "parent": h.parent, "child": h.child}
        quantity = h.quantity or "none, so every line counts as 1"
        if self.dropped[name]:
            parts = {"on_cycle": f"{h.on_cycle}, {self.dropped[name]} edge(s) inside cycles left out", **parts}
        if any(self.confirmed(share, m) for m in ([member] if member else [f"{closure}.{end}" for end in ENDS])):
            return {}
        if member == f"{closure}.qty":
            walks = {c for c, m in s.gold.map.items() if m in {f"{closure}.{w}" for w in WALK}}
            if s.rows_agree and not walks & set(s.columns):   # the same paths: another column, or other rows of the pairs
                edge = {} if self.readable(share, h.edge) else {"edge": f"entities.{h.edge}"}
                return {"quantity": quantity, **edge}
            parts["quantity"] = quantity
        return parts

    def lookup(self, share: float, entity: str, found) -> dict:
        """A lookup of an entity, unless a measure that reads it is confirmed."""
        return {} if self.found_right(share, {(entity, found.name)}) else _lookup(found)

    def found_right(self, share: float, lookups: set) -> bool:
        """Whether a measure that reads one of these lookups, (entity, name), is confirmed. A smallest, a largest or a distinct value
        often stays the same when the rows of a wrong key are read, so min, max and count_distinct confirm none. A measure
        that differs in one gold query confirms none in another, once two gold queries differ in measures that read them."""
        def reads(m, columns) -> bool:
            return any((m.entity, found.name) in lookups for found in self.cfg.entities[m.entity].joined(columns))
        readers = {}                                       # value of a measure -> the member that a query has to use as well
        for m in self.cfg.measures.values():
            if not m.parts and reads(m, m.columns):
                cube, undated = naming.cube_measure(m.name), [c for c in m.columns if c != m.date_column]
                readers[f"{cube}.{naming.MEASURE_VALUE}"] = m.agg, "" if reads(m, undated) else f"{cube}.{naming.MEASURE_TS}"
        differing = {(s.gold.id, s.map[c]) for s in self.seen for c in s.columns if s.map.get(c) in readers}
        doubted = {value for _gold, value in differing} if len({gold_id for gold_id, _value in differing}) > 1 else set()
        return any(agg in ("sum", "count", "avg") and value not in doubted and self.confirmed(share, value, also)
                   for value, (agg, also) in readers.items())

    def entity(self, share: float, name: str, member: str = "") -> dict:
        e = self.cfg.entities[name]
        return {} if self.readable(share, name, member) else {"table": e.table, "key": ", ".join(e.key)}

    # -- a node entity whose key nothing finds
    def seeker(self, node: str, cube: str, beside: set) -> tuple:
        """What looks for the key of a node entity when a query reads this cube beside others: the name and the columns, each
        (table, by) of a measure that is joined to it (those of every part for a combine or ratio), or (edge, parent) of the
        hierarchy for a closure end; () for every other cube."""
        table, name = self.owners.get(cube, ("", ""))
        if table == "measures":
            m = self.cfg.measures[name]
            looks = frozenset((t.entity, t.by) for t in m.sources)
            return (name, looks) if m.node == node and not m.dated and naming.cube_entity(node) in beside else ()
        return next(((h.name, frozenset({(h.edge, h.parent)})) for h in self.cfg.hierarchies.values() if h.node == node
                     and cube in (naming.cube_ancestor(h.name), naming.cube_descendant(h.name))), ())

    def wrong_key(self, node: str) -> bool:
        """Whether two seekers of this key find no row and none finds one. A V3 check says it without gold SQL. Gold queries
        alone have to be two, and no column may be common to all that look: one gold SQL can be wrong in every value, and so
        can a measure, with every ratio that is made of it."""
        lost, golds, v3 = self.lost[node]
        return len(lost) > 1 and (v3 or len(golds) > 1 and not frozenset.intersection(*(looks for _name, looks in lost)))

    def _lost(self, node: str) -> tuple[set, set, bool]:
        """The seekers of this key that find no row, the gold queries that show it and whether a V3 check does; no seeker
        when one of them finds a row."""
        own, lost, golds, v3 = {naming.cube_entity(node)}, set(), set(), False
        found = set(), set(), False
        for c in self.checks:
            d, cubes = c.detail, [m.split(".", 1)[0] for m in re.split("[:+]", c.id)[2:]]
            if c.id.startswith("v3:additive:") and "orphan_rows" in d:
                seeker = self.seeker(node, cubes[0], own & {cubes[1]}) or self.seeker(node, cubes[1], own)
                if seeker and not d.get("no_value_joined"):
                    return found
                if seeker:
                    lost.add(seeker)
                    v3 = True
            elif c.id.startswith("v3:pair:") and "alone_only_keys" in d and all(self.seeker(node, cube, own) for cube in cubes):
                if d["answered_keys"] if "answered_keys" in d else not d.get("no_key_joined"):
                    return found
                lost.update(self.seeker(node, cube, own) for cube in cubes if "no_key_joined" in d)
                v3 = True
        for s in self.seen if len(self.cfg.entities[node].key) == 1 else ():
            for column, differs in s.whole.items() if s.authored else ():
                seeker = self.seeker(node, s.gold.map[column].split(".", 1)[0], {m.split(".", 1)[0] for m in s.members})
                if seeker and not differs:
                    return found
                if seeker:
                    lost.add(seeker)
                    golds.add(s.gold.id)
        return lost, golds, v3

    # -- candidates for one difference, the likeliest first
    def _owned(self, s: _Seen, share: float, member: str, rows: bool) -> list[tuple[str, dict]]:
        cube = member.split(".", 1)[0]
        table, name = self.owners.get(cube, ("", ""))
        if table == "measures":
            m = self.cfg.measures[name]
            inner = [n for n in (m.numerator, m.denominator) if n and self.cfg.measures[n].parts]
            made_of = dict.fromkeys([*inner, *(t.name for t in m.sources)] if m.parts else [])
            joined = {f"entities.{t.entity}.lookup.{found.name}": (t.entity, found) for t in m.sources for found in t.joined}
            read = dict.fromkeys([*(t.entity for t in m.sources), *(found.entity for _entity, found in joined.values())])
            return [(f"measures.{name}", self.measure(s, share, name)),
                    *((f"measures.{part}", self.measure(s, share, part, name)) for part in made_of),
                    *((entry, self.lookup(share, *where)) for entry, where in joined.items()),
                    *((f"entities.{e}", self.entity(share, e)) for e in read)]
        if table == "hierarchies":
            return [(f"hierarchies.{name}", self.hierarchy(s, share, name, "" if rows else member))]
        return [(f"entities.{name}", self.entity(share, name, member))] if table == "entities" else []

    def candidates(self, s: _Seen, column: str, share: float) -> dict[str, dict]:
        """The entry behind the column's member, then what decides which rows the query returns or adds up: the cubes of
        its dimensions, filters and time dimensions. Nothing is confirmed when share is 0."""
        found = self._owned(s, share, s.map[column], False) if column in s.map else []
        rows = s.members - set(s.gold.cube_query.get("measures", []))
        order = {"measures": 0, "hierarchies": 1}   # a node table only adds columns to the rows of a closure
        for member in sorted(rows, key=lambda m: (order.get(self.owners.get(m.split(".", 1)[0], ("",))[0], 2), m)):
            found += self._owned(s, share, member, True)
        out: dict[str, dict] = {}
        for entry, parts in found:
            if parts:
                out.setdefault(entry, parts)
        return out

    def tried_causes(self, s: _Seen) -> dict[str, _Cause]:
        """Difference -> cause, for the differences of a gold query that a trial explains."""
        out, tried = {}, self.tried.get(s.gold.id, {})
        if "ends" in tried:
            h = self.cfg.hierarchies[tried["ends"]]
            if self.hierarchy(s, s.share(""), h.name):
                cause = _Cause(f"hierarchies.{h.name}", {"parent": h.parent, "child": h.child}, "swapped")
            else:
                cause = _Cause(s.ref, {"cube_query": h.name}, "ends")
            out.update(dict.fromkeys(["", *s.columns], cause))
        if "exchanged" in tried:
            places = ["map", *self.exchangeable(s, tried["exchanged"])]
            out.update(dict.fromkeys(tried["exchanged"], _Cause(s.ref, {"places": places}, "exchanged")))
        if "reads" in tried:
            column, member = tried["reads"]
            places = ["map", "cube_query", *self.exchangeable(s, [column])]
            cause = _Cause(s.ref, {"places": places, "column": column, "member": member}, "reads")
            out.update(dict.fromkeys([column] if column in s.columns else ["", *s.columns], cause))
        if "zero_if_null" in tried:
            out.update(dict.fromkeys(tried["zero_if_null"], _Cause(s.ref, {}, "zero_if_null")))
        return out

    def exchangeable(self, s: _Seen, columns: list) -> list[str]:
        """The measures behind columns that agree once they read another member: their entries can be the wrong side instead
        of map, unless other gold queries confirm one of them."""
        owners = [self.owners.get(s.gold.map[c].split(".", 1)[0], ("", "")) for c in columns]
        if any(table != "measures" or (c in s.columns and self.defined(s.share(c), self.cfg.measures[name]))
               for (table, name), c in zip(owners, columns)):
            return []
        return [f"measures.{name}" for _table, name in owners]

    def causes(self) -> list[_Cause]:
        """The fewest entries that explain every difference (greedy: the entry that explains the most comes first)."""
        keys = {node: _Cause(f"entities.{node}.key", {}, "key") for node in self.cfg.entities if self.wrong_key(node)}
        found: dict[tuple, _Cause] = {(cause.entry, "key"): cause for cause in keys.values()}
        left: list[tuple] = []
        for s in self.seen:
            tried, cubes = self.tried_causes(s), {m.split(".", 1)[0] for m in s.members}
            if s.repeated or s.repeated_gold:
                found[s.ref, "repeated"] = _Cause(s.ref, {"key": ", ".join(s.gold.key)}, "repeated", [(s, "")])
            for column in [*([""] if s.missing or s.extra else []), *s.columns]:
                read = {s.gold.map[column].split(".", 1)[0]} if column in s.gold.map else cubes
                key = next((cause for node, cause in keys.items() if any(self.seeker(node, cube, cubes) for cube in read)), None)
                if key is not None:
                    key.differences.append((s, column))
                elif column in tried:
                    cause = found.setdefault((tried[column].entry, tried[column].why), tried[column])
                    cause.differences.append((s, column))
                elif s.repeated and not s.repeated_gold:   # rows of other parameters, or cut finer: the rest follows from that
                    found[s.ref, "repeated"].differences.append((s, column))
                elif s.gold.map.get(column) in self.floats:
                    note = self.floats[s.gold.map[column]]
                    cause = _Cause(note.split(":")[0], {"note": note}, "binary")
                    found.setdefault((cause.entry, cause.why), cause).differences.append((s, column))
                else:
                    left.append((s, column, self.candidates(s, column, s.share(column))))
        for cause in found.values():   # an entry a trial points at explains whatever else it can
            cause.differences += [(s, c) for s, c, entries in left if cause.entry in entries]
            left = [d for d in left if cause.entry not in d[2]]
        rest: dict[str, list] = {}   # member, or "" for rows -> differences whose every entry other queries confirm
        for s, column in self.attach(found, self.explain(found, left, 1)):
            member = s.map.get(column, "")
            entries = {e: p for e, p in self._owned(s, 0.0, member, False) if p} if member else self.candidates(s, column, 0.0)
            rest.setdefault(member, []).append((s, column, entries))
        unexplained = [d for same in rest.values() for d in self.explain(found, same, 2)]
        for s, column in self.attach(found, unexplained):
            found.setdefault((s.ref, "confirmed"), _Cause(s.ref, {}, "confirmed")).differences.append((s, column))
        order = {"key": -2, "binary": -1, "repeated": 0, "": 2, "confirmed": 3}   # what a trial found comes in between
        return sorted(found.values(), key=lambda c: (order.get(c.why, 1), -len(c.differences)))

    def no_value(self, cause: _Cause) -> tuple[list, dict]:
        """The columns of this cause that Cube left without a value in every row, and the filters that can be the reason:
        those of the measure, or of the parts that it adds up. For a ratio they are the parts of the denominator, because a
        missing numerator counts as 0. Nothing when no such measure has a filter or when its definition is confirmed, nor when
        the key of its node may be wrong or V3 found rows of it that join nothing: then its filters do select some."""
        columns, filters, compared = [], {}, {m for s in self.seen for m in s.map.values()}
        name = cause.entry.removeprefix("measures.") if "agg" in cause.parts and "node" not in cause.parts else ""
        lost = tuple(c.id for c in self.checks if c.id.startswith("v3:additive:") and c.detail.get("orphan_rows"))
        for s, c in [(s, c) for s, column in cause.differences for c in ([column] if column else s.map)]:
            if not name or s.map.get(c) not in self.silent:
                continue
            m = self.cfg.measures[self.owners[s.map[c].split(".", 1)[0]][1]]
            for t in [part.measure for part in m.parts if part.role != "numerator"] or [m]:
                member = f"{naming.cube_measure(t.name)}.{naming.MEASURE_VALUE}"
                found = {f"measures.{t.name}.{key}": ", ".join(getattr(t, key)) for key in FILTERS if getattr(t, key)}
                if (found and name in (t.name, m.name) and (member in self.silent or member not in compared)
                        and not any(member in cid for cid in lost)):
                    filters.update(found)
                    columns.append(c)
        return columns, filters

    def attach(self, found: dict, left: list) -> list:
        """An entry that was found wrong explains a difference that is left all the same. Returns the others."""
        others = []
        for s, column, _entries in left:
            behind = self.candidates(s, column, 0.0)
            cause = next((c for c in found.values() if c.entry in behind), None)
            if cause is not None:
                cause.differences.append((s, column))
            else:
                others.append((s, column))
        return others

    @staticmethod
    def explain(found: dict, left: list, queries: int) -> list:
        """Adds the entry that explains the most differences to `found`, then the next one, as long as an entry explains
        differences of that many gold queries. Lookups that explain the same differences are named together, because nothing says
        which one is wrong: a factor and a divisor come from two of them. Returns what is left."""
        while True:
            votes: dict[str, list] = {}
            for s, _c, entries in left:
                for rank, entry in enumerate(entries):
                    votes.setdefault(entry, []).append((rank, s.gold.id))
            votes = {entry: v for entry, v in votes.items() if len({gold_id for _rank, gold_id in v}) >= queries}
            if not votes:
                return left
            best = min(votes, key=lambda entry: (-len(votes[entry]), min(votes[entry])[0]))
            mine = [(s, c, entries[best]) for s, c, entries in left if best in entries]
            shared = [k for k in mine[0][2] if all(k in parts for _s, _c, parts in mine)]
            cause = found.setdefault((best, ""), _Cause(best, {}))
            cause.parts.update({k: v for _s, _c, p in mine for k, v in p.items() if k in shared or not shared})
            cause.differences += [(s, c) for s, c, _p in mine]
            if ".lookup." in best:
                reached = [entries for _s, _c, entries in left if best in entries]
                cause.parts.update({entry: _found_by(parts) for entry, parts in reached[0].items() if ".lookup." in entry and entry != best
                                    and len(votes.get(entry, ())) == len(reached) and all(entry in entries for entries in reached)})
            left = [d for d in left if best not in d[2]]


# ---- the sentence ------------------------------------------------------------------------------------
def _join(items: list) -> str:
    """'a', 'a and b', 'a, b and c' or 'a, b, c and 2 more'."""
    items = list(dict.fromkeys(items))
    if len(items) > NAMED:
        items = [*items[:NAMED], f"{len(items) - NAMED} more"]
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


def _differences(cause: _Cause, where: bool = True) -> str:
    """'column on_hand differs in q03_stock', 'Cube lacks rows in q01_explosion and q02_where_used'."""
    columns = list(dict.fromkeys(c for _s, c in cause.differences if c))
    rows = [s for s, c in cause.differences if not c]
    lacks, more = any(s.missing for s in rows), any(s.extra for s in rows)
    said = ["Cube lacks rows and has extra ones" if lacks and more else "Cube lacks rows" if lacks else
            "Cube has extra rows"] if lacks or more else []
    if columns:
        said.append(f"column {columns[0]} differs" if len(columns) == 1 else f"columns {_join(columns)} differ")
    return (("a key came more than once" if cause.why == "repeated" else " and ".join(said))
            + (f" in {_join([s.gold.id for s, _c in cause.differences])}" if where else ""))


def _parts(parts: dict) -> str:
    shown = [f"{name} ({value})" for name, value in parts.items()]
    return " and ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


def _gold_sentence(cause: _Cause) -> str:
    """The step when the gold query's own entry is the likely place."""
    ref, seen = cause.entry, cause.differences[0][0]
    gold, columns = seen.gold, [c for _s, c in cause.differences if c]
    it, agree = ("it", "agrees") if len(columns) == 1 else ("them", "agree")
    said = _differences(cause, where=False)
    if cause.why == "repeated":
        unique = f"every column that makes a row unique in key (now {cause.parts['key']})"
        if not seen.repeated_gold:   # Cube groups by its dimensions: rows of other parameters, or one dimension too many
            filters = "filters" if gold.cube_query.get("filters") else "filters (none)"
            return (f"{ref}: Cube returned a key more than once and the gold SQL did not, so those rows were not compared. "
                    f"Compare the {filters}, then the dimensions of its cube_query and the members that map gives to key with the "
                    f"WHERE and GROUP BY of the gold SQL first and correct the wrong side; if they agree, list {unique}, {RERUN}")
        if not seen.repeated:
            return (f"{ref}: the gold SQL returned a key more than once and Cube did not, so those rows were not compared. "
                    f"Let the gold SQL return one row per key ({cause.parts['key']}): look at its joins, its WHERE and its "
                    f"GROUP BY first; when these rows are meant, add the column that tells them apart to dimensions, map and key "
                    f"instead, {RERUN}")
        return (f"{ref}: the same key came more than once, so those rows were not compared. List {unique} or let the gold SQL "
                f"return one row per key, {RERUN}")
    if cause.why == "zero_if_null" and columns[0] in gold.zero_if_null:
        return (f"{ref}: {said}, but {agree} without zero_if_null, which reads Cube's missing values as 0 ({ONCE}). Take "
                f"{it} out of zero_if_null or let the gold SQL return 0 instead of NULL, {RERUN}")
    if cause.why == "zero_if_null":
        return (f"{ref}: {said}, but {agree} once Cube's missing values count as 0 ({ONCE}). Add {it} to zero_if_null or "
                f"let the gold SQL return NULL instead of 0, {RERUN}")
    if cause.why == "exchanged":
        return (f"{ref}: {said}, but {agree} once their members are exchanged ({ONCE}). Compare "
                f"{_join(cause.parts['places'])} with the gold SQL first, correct the wrong side, {RERUN}")
    if cause.why == "reads":
        column, member = cause.parts["column"], cause.parts["member"]
        reader = "it" if columns == [column] else f"column {column}"
        return (f"{ref}: {said}, but {agree} once {reader} reads {member} instead of {gold.map[column]} ({ONCE}). Compare "
                f"{_join(cause.parts['places'])} with the gold SQL first, correct the wrong side, {RERUN}")
    if cause.why == "ends":
        return (f"{ref}: {said}, but the rows agree once ancestor and descendant are exchanged ({ONCE}), and other gold "
                f"queries confirm hierarchies.{cause.parts['cube_query']}. Compare the closure end in cube_query and map "
                f"with the gold SQL first, correct the wrong side, {RERUN}")
    return (f"{ref}: {said}, while other comparisons of this run confirm the entries it uses. Compare its gold SQL with "
            f"its cube_query and map first, correct the wrong side, {RERUN}")


def _key_sentence(cfg, cause: _Cause) -> str:
    """The step when nothing finds the key of a node entity: it is compared with the columns that look for it."""
    name, seekers = cause.entry.split(".")[1], {}
    for m in cfg.measures.values():
        if m.node == name and not m.date_column and not m.parts:     # a combine or ratio has no by; its parts are in the list
            seekers.setdefault((m.entity, m.by), f"measures.{m.name}.by ({m.by})")
    ends = [f"hierarchies.{h.name}.{end} ({getattr(h, end)})" for h in cfg.hierarchies.values() if h.node == name
            for end in ("parent", "child")]
    said, then = "no row that Cube looks up by this key is found", ""
    if cause.differences:
        said = f"{_differences(cause)}, and nothing that Cube looks up by this key agrees"
        then = f", then with the gold SQL of {cause.differences[0][0].gold.id}"
    e = cfg.entities[name]
    return (f"{cause.entry}: {said}. Compare {e.key[0]} of {e.table} with {_join([*seekers.values(), *ends])} first{then}, correct "
            f"the wrong side, {RERUN}")


def _restrictions(cause: _Cause) -> str:
    """'the filters of gold[0]': what the gold query itself adds to the entry. Its filters and its period decide with the
    entry which rows Cube returns, and the period decides what is added up as well."""
    s = cause.differences[0][0]
    rows = any(other is s and not column for other, column in cause.differences)
    found = [name for name in ("filters", "timeDimensions")
             if s.gold.cube_query.get(name) and (rows or name == "timeDimensions")]
    return f"the {' and '.join(found)} of {s.ref.split()[0]}" if found and cause.why != "swapped" else ""


def _filter_sentence(cause: _Cause, columns: list, filters: dict) -> str:
    """The step when Cube returned no value of a measure at all: the filters that select its rows, then what is left of it."""
    rest = _parts({k: v for k, v in cause.parts.items() if f"{cause.entry}.{k}" not in filters})
    after = f", then {place}" if (place := _restrictions(cause)) else ""
    return (f"{cause.entry}: {_differences(cause)}, and Cube returned no value for {_join(columns)} in any row, as when a filter "
            f"selects nothing. Compare {_parts(filters)} first, then its {rest}{after}, with the gold SQL of "
            f"{cause.differences[0][0].gold.id}, correct the wrong side, {RERUN}")


def _entry_sentence(cfg, cause: _Cause) -> str:
    entry, gold_id = cause.entry, cause.differences[0][0].gold.id
    if cause.why == "binary":
        return float_step(cause.parts["note"])
    table, name = entry.split(".", 1)
    said, compare_it, then = _differences(cause), "Compare", [_restrictions(cause)]
    if cause.why == "swapped":
        said += (f", but the rows agree once ancestor and descendant are exchanged ({ONCE}), so parent and child may be "
                 "swapped")
    if table == "measures" and "agg" not in cause.parts:
        compare_it = "Other gold queries confirm the rest of the entry: compare"
    lone, column = cause.differences[0]
    if table == "entities" and len(cause.differences) == 1 and not column and lone.extra and not lone.missing:
        places = _join([*(place for place in then if place), f"{entry}, its {_parts(cause.parts)},"])
        return (f"{lone.ref}: Cube has extra rows, as when an inner JOIN or a condition in the gold SQL removes rows. Look for one "
                f"first, then compare {places} with the gold SQL, correct the wrong side, {RERUN}")
    if table == "entities":
        def reads(t) -> bool:
            return any(name in (t.entity, found.entity, f"{t.entity}.lookup.{found.name}") for found in t.joined) or name == t.entity
        on_it = [f"measures.{m.name}" for m in cfg.measures.values() if any(map(reads, m.sources))
                 and any(s.uses(naming.cube_measure(m.name)) for s, _c in cause.differences)]
        then = [_join(on_it) if on_it else "", *then]
        if ".lookup." not in entry:              # a table that measures find by a lookup: its key columns can be the wrong ones instead
            behind = {naming.cube_measure(m.name): m for m in cfg.measures.values()}
            measures = [behind.get(s.map.get(c, "").split(".", 1)[0]) for s, c in cause.differences]
            cause.parts.update({f"entities.{t.entity}.lookup.{found.name}": _found_by(_lookup(found)) for m in measures if m is not None
                                for t in m.sources for found in t.joined if found.entity == name})
    after = "".join(f", then {place}" for place in then if place)
    either = ", ".join([entry, *(part for part in cause.parts if part.startswith("entities."))])
    return (f"{entry}: {said}; either {either} or the gold SQL is wrong. {compare_it} its {_parts(cause.parts)}"
            f"{after + ',' if after else ''} with the gold SQL of {gold_id} first, correct the wrong side, {RERUN}")


def unjoined(cfg, members: set) -> tuple | None:
    """(measure, setting, other entry) when a query asks for a measure together with a cube it is not joined to, which Cube
    answers with HTTP 400: closure_join joins a measure to a closure, node to an entity. A measure with date_column, or
    made of such measures, is joined to neither, whatever they say; then date_column is the setting."""
    cubes = {m.split(".", 1)[0] for m in members}
    for m in cfg.measures.values():
        if naming.cube_measure(m.name) not in cubes:
            continue
        for h in cfg.hierarchies:
            if not m.closure_join and cubes & {naming.cube_closure(h), naming.cube_ancestor(h), naming.cube_descendant(h)}:
                return m, "date_column" if m.dated else "closure_join", f"hierarchies.{h}"
        for e in cfg.entities:
            if naming.cube_entity(e) in cubes and (m.node != e or m.dated):
                return m, "date_column" if m.dated else "node", f"entities.{e}"
    return None


def after_differences(cfg, res, tried: dict | None = None, floats: dict | None = None) -> str:
    """The next step when V1, V2 or V3 checks failed: at most two sentences, the entry to look at first; "" when no check of
    the result holds a difference and the V3 checks show no wrong key. `floats` comes from float_notes()."""
    search = _Search(cfg, res, tried or {}, floats or {})
    causes = search.causes()
    if not causes:
        return ""
    first = causes[0]
    columns, filters = search.no_value(first) if first.why == "" else ([], {})
    if first.why == "key":
        text = _key_sentence(cfg, first)
    elif filters:
        text = _filter_sentence(first, columns, filters)
    else:
        text = _gold_sentence(first) if first.entry.startswith("gold[") else _entry_sentence(cfg, first)
    if len(causes) > 1:
        others = [f"{c.entry} ({_differences(c)})" if c.differences else c.entry for c in causes[1:]]
        text = f"{text}; also look at {_join(others)}"
    return text
