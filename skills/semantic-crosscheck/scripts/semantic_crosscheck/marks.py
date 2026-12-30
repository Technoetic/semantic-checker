"""Marks: the COMMENT that build puts on every table and view it creates in the output schema.

build replaces, empties and drops objects by name, so a name alone must not be enough: only an object that carries
the mark of exactly this name is the tool's own. The mark names the tool, the kind of object, the hierarchy or shape
it belongs to and the SHA-256 of its definition (what decides which rows it holds):

  semantic-crosscheck closure table: hierarchy has_component, definition 3f5a...
  semantic-crosscheck cycle table: hierarchy has_component, definition 91c0...
  semantic-crosscheck shape view: shape child_exists, definition 07be...

It never holds a path, a time or a version, so the next release finds its objects again and the same configuration
always writes the same text. The views of data rules name their rule (data_rules_sql.view_marker). An object without a
mark, of another kind, or renamed by someone after build made it is foreign: build stops before it changes anything
(ForeignObjects), and `build --clean` leaves it in place. Only the rule views of v0.66 and earlier, which all have one
fixed text (data_rules_sql.VIEW_MARKER), count under every name of a rule view until the next build marks them again.
"""

import hashlib
import json
import re
from dataclasses import dataclass

from . import data_rules, data_rules_sql, ident, naming
from .result import EXIT_CONFIG, StageError

TOOL = "semantic-crosscheck"
CLOSURE, CYCLES, SHAPE, RULE = "closure table", "cycle table", "shape view", "data rule view"
TABLE, VIEW = "r", "v"                       # pg_class.relkind
# kind -> (relkind, the configuration entry the mark names, naming's function for the relation name)
_KINDS = {CLOSURE: (TABLE, "hierarchy", naming.closure_table), CYCLES: (TABLE, "hierarchy", naming.cycles_table),
          SHAPE: (VIEW, "shape", naming.shape_view)}
_MARK = re.compile(f"{TOOL} ({'|'.join(_KINDS)}): (hierarchy|shape) ([a-z_][a-z0-9_]{{0,62}}), "
                   "definition ([0-9a-f]{64})")
_DROP = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW", "f": "FOREIGN TABLE", "S": "SEQUENCE",
         "i": "INDEX", "I": "INDEX", "c": "TYPE"}
_RELATIONS = """SELECT CAST(c.relname AS text), CAST(c.relkind AS text), format('%I.%I', n.nspname, c.relname),
       coalesce(obj_description(c.oid, 'pg_class'), '')
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :s"""
NAMED_SQL = _RELATIONS + " AND c.relname = ANY(CAST(:names AS text[])) ORDER BY c.relname"
SCHEMA_SQL = _RELATIONS + " AND c.relkind IN ('r', 'p', 'v', 'm', 'f') ORDER BY c.relname"
# one row per view of the output schema and relation outside it that the view's query reads
DEPENDENCY_SQL = """SELECT DISTINCT CAST(c.relname AS text), CAST(c.relkind AS text), format('%I.%I', n.nspname, c.relname),
       coalesce(obj_description(c.oid, 'pg_class'), ''), CAST(s.oid AS bigint)
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_rewrite r ON r.ev_class = c.oid
JOIN pg_catalog.pg_depend d ON d.classid = 'pg_catalog.pg_rewrite'::regclass AND d.objid = r.oid
  AND d.refclassid = 'pg_catalog.pg_class'::regclass
JOIN pg_catalog.pg_class s ON s.oid = d.refobjid AND s.relnamespace <> c.relnamespace
JOIN pg_catalog.pg_namespace sn ON sn.oid = s.relnamespace AND sn.nspname NOT IN ('pg_catalog', 'information_schema')
WHERE n.nspname = :s AND c.relkind = 'v'"""


@dataclass(frozen=True)
class Planned:
    """A table or view build is going to create: schema.name, its relkind and the text of its mark."""
    relation: str
    relkind: str
    text: str


@dataclass(frozen=True)
class Existing:
    """A relation of the output schema: name, relkind, its name as PostgreSQL quotes it in SQL, its comment."""
    name: str
    relkind: str
    sql_name: str
    comment: str

    def drop_statement(self) -> str:
        """The exact statement that removes it (never CASCADE)."""
        return f"DROP {_DROP.get(self.relkind, 'TABLE')} {self.sql_name};"


def planned(cfg, kind: str, name: str, *definition) -> Planned:
    """The planned object of a hierarchy or shape. definition: every value that decides which rows it will hold."""
    relkind, entry, relation = _KINDS[kind]
    digest = hashlib.sha256(json.dumps([kind, 1, *definition], ensure_ascii=False).encode("utf-8")).hexdigest()
    return Planned(relation(cfg, name), relkind, f"{TOOL} {kind}: {entry} {ident.check(name)}, definition {digest}")


def made_by_build(cfg) -> bool:
    """Whether the configuration has an entry for which build makes a table or a view: a shape, a hierarchy or the views of
    data rules. Without one build writes nothing to the database, and nobody needs the output schema."""
    return bool(cfg.shapes or cfg.hierarchies or (cfg.data_rules is not None and cfg.data_rules.views))


def planned_rule_views(cfg, rule_ids) -> list[Planned]:
    """The views of the given data rules and v_rules_subjects, which build drops first whenever it builds rule views."""
    names = [data_rules.view_name(cfg, rule_id) for rule_id in rule_ids] + [data_rules.subjects_view_name(cfg)]
    return [Planned(name, VIEW, data_rules_sql.view_marker(ident.split(name)[1])) for name in names]


def comment_statement(obj: Planned) -> str:
    """COMMENT ON TABLE or VIEW with the mark (its text holds identifiers and hexadecimal digits only)."""
    if not _MARK.fullmatch(obj.text):
        raise ValueError("not a mark")
    return f"COMMENT ON {_DROP[obj.relkind]} {ident.qualified(obj.relation)} IS '{obj.text}'"


def kind_of(cfg, obj: Existing) -> str:
    """The kind of a relation build made under this very name, or '' (no mark, another kind, or a renamed object)."""
    if obj.comment in (data_rules_sql.VIEW_MARKER, data_rules_sql.view_marker(obj.name)):
        named = obj.name.startswith(data_rules.VIEW_PREFIX) or obj.name == data_rules.SUBJECTS_VIEW
        return RULE if named and obj.relkind == VIEW else ""
    m = _MARK.fullmatch(obj.comment)
    if not m:
        return ""
    relkind, entry, relation = _KINDS[m.group(1)]
    try:
        same_name = ident.split(relation(cfg, m.group(3)))[1] == obj.name
    except ident.IdentError:                 # a mark whose name would be too long for a relation
        same_name = False
    return m.group(1) if same_name and entry == m.group(2) and relkind == obj.relkind else ""


def _read(conn, sql: str, **params) -> list[Existing]:
    return [Existing(*(str(v) for v in row[:4])) for row in conn.run(sql, **params) or []]


def in_schema(conn, cfg) -> list[Existing]:
    """Every table and view of the output schema (any owner; empty when the schema does not exist)."""
    return _read(conn, SCHEMA_SQL, s=cfg.source.output_schema)


def check(conn, cfg, objects) -> dict[str, Existing]:
    """The relations that already have the names of the planned objects, by schema.name. ForeignObjects lists every
    one of them that is not the tool's own. build asks for all its names before it changes anything, and each of its
    transactions asks again under the build lock before it replaces or drops."""
    wanted = {ident.split(o.relation)[1]: o for o in objects}
    if not wanted:
        return {}
    found = _read(conn, NAMED_SQL, s=cfg.source.output_schema, names=sorted(wanted))
    foreign = [obj for obj in found if not kind_of(cfg, obj) or obj.relkind != wanted[obj.name].relkind]
    if foreign:
        raise ForeignObjects(cfg, foreign)
    return {wanted[obj.name].relation: obj for obj in found}


def dependencies(conn, cfg) -> tuple[int, int]:
    """(views of build, source tables they read). While such a view exists PostgreSQL refuses ALTER COLUMN TYPE and
    DROP COLUMN on the columns it reads and DROP TABLE on its tables."""
    views, sources = set(), set()
    for *obj, source in conn.run(DEPENDENCY_SQL, s=cfg.source.output_schema) or []:
        if kind_of(cfg, Existing(*(str(v) for v in obj))):
            views.add(obj[0])
            sources.add(source)
    return len(views), len(sources)


def redefined(existing: dict, obj: Planned) -> bool:
    """The planned object exists, with the mark of another definition."""
    old = existing.get(obj.relation)
    return old is not None and old.comment != obj.text


def drop_order(objects) -> list[Existing]:
    """Views before tables, and the view over the data rules' views before those views."""
    return sorted(objects, key=lambda o: (o.relkind not in ("v", "m"), o.name != data_rules.SUBJECTS_VIEW, o.name))


class ForeignObjects(StageError):
    """Relations of the output schema that have names build uses but not its mark (exit 2). detail goes into the
    result; lines (one statement per object, ready to run) and next_action replace the console's general advice."""

    def __init__(self, cfg, objects: list[Existing]):
        schema, n = cfg.source.output_schema, len(objects)
        found = (f"schema {schema} already holds 1 table or view under a name that build uses" if n == 1 else
                 f"schema {schema} already holds {n} tables or views under names that build uses")
        super().__init__(f"source.output_schema: {found}, without the mark that build leaves on its own objects. "
                         "build stopped and changed none of them.", EXIT_CONFIG)
        self.lines = [o.drop_statement() for o in drop_order(objects)]
        self.detail = {"reason": "unmarked_objects", "objects": n, "statements": self.lines}
        self.next_action = (
            "if semantic-crosscheck v0.66 or earlier made them (it left no mark, so this is needed once), run the DROP "
            f"statements above as the check role in the database of {cfg.source.dsn_env} and rerun this stage; if they are "
            "yours, rename them or choose another source.output_schema")
