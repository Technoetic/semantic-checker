"""Can verify re-calculate the closure of a hierarchy? The answer before verify runs, and what to change when it cannot.

closure_oracle.py judges a closure only where it can do so exactly: it refuses a hierarchy above its limits (closure_max_* of
[verify]), keys that Python does not compare as PostgreSQL does and quantities in floating point. That shows in the last
stage, after build, reason and cube, so doctor and build say it before, and the next step of verify names every key to raise
with a value that is enough.

Everything here is advice. It reads counts, column names and type names, no check rests on it, and a statement that fails
changes no status.
"""

from dataclasses import dataclass, field, replace

from . import closure_oracle, compare, config, db, ident, naming

COUNTED = {"closure_max_lines": "lines", "closure_max_nodes": "nodes", "closure_max_pairs": "pairs",
           "closure_max_operations": "operations"}
# The type of a key as the table declares it, and the type under a domain.
DECLARED_SQL = """WITH RECURSIVE ends(name, declared, type, modifier) AS (
        SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), a.atttypid, a.atttypmod
        FROM pg_catalog.pg_attribute a
        WHERE a.attrelid = to_regclass(:table) AND a.attnum > 0 AND NOT a.attisdropped AND a.attname IN (:parent, :child)
        UNION ALL
        SELECT e.name, e.declared, t.typbasetype, t.typtypmod
        FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type WHERE t.typtype = 'd'
    )
    SELECT e.name, e.declared, pg_catalog.format_type(e.type, e.modifier)
    FROM ends e JOIN pg_catalog.pg_type t ON t.oid = e.type AND t.typtype <> 'd'"""


@dataclass(frozen=True)
class Obstacle:
    """Why verify cannot re-calculate a closure ("because ...") and what to do about it (an instruction), which can be to set
    these values of [verify]."""
    why: str
    step: str
    values: dict = field(default_factory=dict)

    def warning(self, h) -> str:
        return f"hierarchies.{h.name}: verify will end as NOT_RUN, because {self.why}. {self.step[0].upper()}{self.step[1:]}."


def _and(items: list) -> str:
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


# ---- size --------------------------------------------------------------------------------------------
def count(conn, cfg, h, built: bool) -> dict:
    """{key of [verify]: what the hierarchy needs of it}. Lines and nodes come from the edge table; with `built` the
    pairs come from the closure table, and so does the number of operations, which is what closure_oracle counts: one per
    line, two per edge, one per descendant that an edge hands up, one per pair. Where edges inside cycles were left out
    it is a number that is enough."""
    table, p, c = ident.qualified(cfg.entities[h.edge].table), ident.quote(h.parent), ident.quote(h.child)
    ends = f"{table} WHERE {p} IS NOT NULL AND {c} IS NOT NULL"
    lines, nodes = map(int, conn.run(f"""SELECT (SELECT count(*) FROM {table}),
        (SELECT count(*) FROM (SELECT {p} FROM {ends} UNION SELECT {c} FROM {ends}) n)""")[0])
    counted = {"closure_max_lines": lines, "closure_max_nodes": nodes}
    if built:
        closure = ident.qualified(naming.closure_table(cfg, h.name))
        pairs, kept, handed_up, edges = map(int, conn.run(f"""WITH below AS (
                SELECT ancestor, count(*) AS n FROM {closure} GROUP BY ancestor)
            SELECT count(*), count(*) FILTER (WHERE x.min_depth = 1),
                   coalesce(sum(1 + coalesce(b.n, 0)) FILTER (WHERE x.min_depth = 1), 0),
                   (SELECT count(*) FROM (SELECT DISTINCT {p}, {c} FROM {ends}) e)
            FROM {closure} x LEFT JOIN below b ON b.ancestor = x.descendant""")[0])
        in_cycles = 4 * edges + 3 * nodes if edges > kept else 0           # the search for them, at most
        counted |= {"closure_max_pairs": pairs, "closure_max_operations": lines + 2 * kept + handed_up + pairs + in_cycles}
    return counted


def highest(key: str) -> int:
    return config.CLOSURE_LIMIT_FACTOR * config.CLOSURE_LIMITS[key]


def enough(key: str, counted: int) -> int:
    """A value that holds this count and, because tables grow, is rounded up to two digits, but is no higher than allowed."""
    step = 10 ** max(len(str(counted)) - 2, 0)
    return min(-(-counted // step) * step, highest(key))


def too_large(cfg, h, counted: dict) -> Obstacle | None:
    above = {key: n for key, n in counted.items() if n > getattr(cfg.verify, key)}
    if not above:
        return None
    why = "the hierarchy has " + _and([f"{n} {COUNTED[key]} (limit {getattr(cfg.verify, key)})" for key, n in above.items()])
    beyond = [f"verify.{key} can be at most {highest(key)}" for key, n in above.items() if n > highest(key)]
    if beyond:
        return Obstacle(why, f"point [entities.{h.edge}] to a view with fewer lines, for example of one plant ({_and(beyond)})")
    return _set(why, {key: enough(key, n) for key, n in above.items()})


def _set(why: str, values: dict) -> Obstacle:
    return Obstacle(why, f"set {_and([f'verify.{key} = {value}' for key, value in values.items()])} in crosscheck.toml", values)


def agreed(obstacles: dict) -> dict:
    """The same {name: obstacle} with one value for a key that several of them set. A key of [verify] holds for every
    hierarchy, so the largest value is the one that is enough."""
    largest: dict = {}
    for obstacle in obstacles.values():
        for key, value in obstacle.values.items():
            largest[key] = max(value, largest.get(key, 0))
    return {name: _set(o.why, {key: largest[key] for key in o.values}) if o.values else o for name, o in obstacles.items()}


# ---- keys --------------------------------------------------------------------------------------------
def _declared(conn, table: str, *columns: str) -> dict:
    """{column: its type in the table, with the type under a domain} for one or two columns."""
    return {name: declared if declared == base else f"{declared} over {base}"
            for name, declared, base in conn.run(DECLARED_SQL, table=table, parent=columns[0], child=columns[-1])}


def other_keys(conn, cfg, h, ends) -> Obstacle | None:
    """What keeps Python from comparing the keys of h as PostgreSQL does; `ends` are its closure_oracle.key_types. None
    when it can, or when a column is missing (build names that)."""
    if None in ends or closure_oracle.common_type(ends):
        return None
    entity, node = cfg.entities[h.edge], cfg.entities[h.node]
    types = _declared(conn, entity.table, h.parent, h.child)
    parent, child = types.get(h.parent, "unknown"), types.get(h.child, "unknown")
    if parent == child:
        why = f"{h.parent} and {h.child} of {entity.table} have the type {parent}"
    else:
        why = f"{h.parent} of {entity.table} has the type {parent} and {h.child} the type {child}"
    view = f"point [entities.{h.edge}] to a view that casts both"
    if ends[0][0] != ends[1][0]:
        key = node.key[0]
        own = closure_oracle.key_types(conn, node.table, replace(h, parent=key, child=key))
        if None not in own and not closure_oracle.common_type(own):         # both with the type of this key: the next refusal
            declared = _declared(conn, node.table, key)[key]
            why = (f"{h.parent} of {entity.table} has the type {parent}, {h.child} the type {child} and {node.table}.{key} the "
                   f"type {declared}")
            ends, parent = [(own[0][0], all(exact for _kind, exact in [*ends, *own]))] * 2, f"{parent} {declared}"
    (kind, exact), (other, other_exact) = ends
    if kind != other:
        return Obstacle(why, f"{view} to the type of {node.table}.{node.key[0]}")
    joined = (f", do the same with the columns compared with them (the key of entities.{h.node}, by of its measures), and read "
              "the views in the gold SQL too")
    if not (exact and other_exact):
        return Obstacle(f"{why} with a collation that takes different texts for equal",
                        f"{view} to text in one spelling, for example lower({h.parent}::text) COLLATE \"C\"{joined}")
    spelling = f" in one spelling, for example lower({h.parent}::text)" if "citext" in (parent + child) else ""
    return Obstacle(f"{why}, which Python cannot compare as PostgreSQL does", f"{view} to text{spelling}{joined}")


# ---- quantity ----------------------------------------------------------------------------------------
def inexact(conn, cfg, h) -> Obstacle | None:
    """A quantity in floating point. NaN and infinities in a numeric column are found by verify only, because they are values."""
    table = cfg.entities[h.edge].table
    kind = _declared(conn, table, h.quantity).get(h.quantity, "") if h.quantity else ""
    if kind.split(" over ")[-1] not in ("real", "double precision"):
        return None
    return Obstacle(f"{h.quantity} of {table} has the type {kind}, whose sums have no exact value",
                    f"point [entities.{h.edge}] to a view that casts {h.quantity} to numeric, and read the view in the gold SQL too")


# ---- what the stages say --------------------------------------------------------------------------------
def ahead(conn, cfg, hierarchies, built: bool) -> tuple[list[str], str]:
    """(one WARN text per hierarchy that verify will not be able to re-calculate, what to do about all of them or ""). The
    texts are for the console; the second stands in the next step, which result.json keeps. A hierarchy whose lines could
    not be counted gets a text as well, because nothing is known about it then."""
    said, obstacles = {}, {}
    for h in hierarchies:
        try:
            with db.read_only(conn, cfg.source.statement_timeout_ms):
                obstacle = _obstacle(conn, cfg, h, built)
        except compare.expected_errors() as e:
            code = compare.error_detail(e).get("sqlstate", "none")
            said[h.name] = (f"hierarchies.{h.name}: its lines could not be counted (SQLSTATE {code}), so it is open whether verify "
                            "can re-calculate this closure"
                            + (". Raise source.statement_timeout_ms in crosscheck.toml." if code == "57014" else "."))
            continue
        if obstacle:
            obstacles[h.name] = obstacle
    obstacles = agreed(obstacles)
    texts = [obstacles[h.name].warning(h) if h.name in obstacles else said[h.name] for h in hierarchies
             if h.name in obstacles or h.name in said]
    return texts, "; ".join(f"for hierarchies.{name} {obstacle.step}" for name, obstacle in obstacles.items())


def _obstacle(conn, cfg, h, built: bool) -> Obstacle | None:
    """The first of them, in the order in which closure_oracle.run meets them: a limit ends it before it reads a quantity."""
    ends = closure_oracle.key_types(conn, cfg.entities[h.edge].table, h)
    if None in ends:
        return None
    return other_keys(conn, cfg, h, ends) or too_large(cfg, h, count(conn, cfg, h, built)) or inexact(conn, cfg, h)


def next_steps(conn, cfg, refused: dict) -> dict[str, str]:
    """{check id: what to do} for {check id: (hierarchy, detail)} of the closures for which closure_oracle.run answered not_run;
    "" where nothing more is known than the detail says."""
    obstacles = {}
    for cid, (h, detail) in refused.items():
        if detail.get("reason") != "unsupported_key_type_or_collation" and detail.get("limit") not in closure_oracle.KEYS:
            continue
        try:
            with db.read_only(conn, cfg.source.statement_timeout_ms):
                obstacle = _obstacle(conn, cfg, h, built=True)
        except compare.expected_errors():
            continue
        if obstacle:
            obstacles[cid] = obstacle
    return dict.fromkeys(refused, "") | {cid: f"because {o.why}: {o.step}" for cid, o in agreed(obstacles).items()}
