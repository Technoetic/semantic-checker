"""Ontop diagnostic stage: SPARQL-to-SQL answers against direct SQL (v0.48.0).

Why: the reason stage compares a PostgreSQL closure, SHACL shapes, an OWL
ontology and a Cube model against gold SQL, but it has no independent SPARQL
implementation. Ontop (https://github.com/ontop/ontop, Apache-2.0) translates
a SPARQL query over a virtual RDF graph into SQL over the same relational
tables, without copying the data into RDF. This stage asks Ontop the
membership question for each configured entity ("which rows are members of
this class") and compares its answers with the keys a direct SQL read of the
entity's table returns. A disagreement means Ontop's translation and SXC's
own reading of the table differ on some row, and the check detail counts
these rows for each side. Both sides take the table and the key from the same
entry ``entities.<name>``: a wrong table or key there gives two equal answers
and is not found.

Ontop is Java and is NOT bundled. The stage needs two things the user
supplies:

  - an Ontop executable: ``SXC_ONTOP`` or ``ontop`` on PATH;
  - a JDBC properties file (``--properties FILE``): Ontop connects to the
    database itself, and SXC never hands it the DSN password. Without a
    properties file every entity is ``not_run`` (``ontop_properties_missing``).

The stage is diagnostic: its checks (``ontop:<entity>``) are not part of the
default report verdict. A run that cannot reach Ontop, or whose properties
file is missing, leaves every entity ``not_run``; an Ontop error leaves the
affected entities ``error`` with the exit code and the first line of the
error text without paths, addresses and values. Ontop's answers and
the direct SQL read use different snapshots, so a disagreement on a changing
table is reported, never silently dropped.
"""

import datetime
from decimal import Decimal
from pathlib import Path

from . import canon, console, db, ident, ontop, shapes
from .result import EXIT_CONFIG, Result, StageError

SAME_SOURCE = ("ontop: both answers use the table and the key that entities.<name> declares, so a wrong table or key in the "
               "configuration is not found. Only the rows of each entity are compared, no gold SQL and no hierarchy.")
AFTER_ERROR = ("compare jdbc.url, jdbc.user and jdbc.driver in the file of --properties with the exception above, "
               "then rerun ontop")


def prepare_run(args, out):
    """CLI preflight: --entity names must be plain identifiers (existence is
    checked against the configuration in run), and --properties must name a
    file when given. It reads no database and mutates nothing."""
    try:
        for entity in getattr(args, "entity", None) or []:
            ident.check(entity)
        properties = getattr(args, "properties", None)
        if properties and not Path(properties).is_file():
            raise ValueError("properties is not a file")
    except (OSError, TypeError, ValueError, AttributeError):
        raise StageError("ontop: invalid --entity or --properties", EXIT_CONFIG) from None


def _entities(cfg, wanted):
    """The entities to compare, in configuration order: the --entity list
    when given (unknown names are a configuration error), else every
    single-column-key entity. Multi-column-key entities cannot be addressed
    by one IRI template (ontop.build_obda_mapping) and are not_run with a
    reason instead of being silently skipped."""
    if wanted:
        if not set(wanted) <= set(cfg.entities):             # what was typed is not repeated
            refused = StageError("--entity: crosscheck.toml has no [entities.<name>] table for this name, only for "
                                 + console.listed(list(cfg.entities)), EXIT_CONFIG)
            setattr(refused, "names", {"option": "--entity"})
            setattr(refused, "next_action", "correct the name, then rerun ontop")
            raise refused
        return list(wanted)
    return list(cfg.entities)


def _number(text: str) -> str:
    return str(canon.canon(text, "number"))


def _moment(text: str) -> str:
    try:
        moment = datetime.datetime.fromisoformat(text)
    except ValueError:
        return text
    return (moment.astimezone(datetime.timezone.utc) if moment.tzinfo else moment).isoformat()


def _direct_keys(conn, cfg, entity: str) -> tuple:
    """(key texts, form) of an entity's table, from one direct SQL read: text
    keys exact, other types in canonical lexical form (canon.key), booleans as
    true/false. ``form`` brings a key text of ontop.answer_keys into the same
    form: Ontop writes the number 1.5 of a numeric(6,2) as 1.50, a second
    without trailing zeros and a time in the zone of its session. A NULL key
    stays a distinct marker: Ontop's IRI template produces no triple for it,
    so it disagrees instead of vanishing."""
    ent = cfg.entities[entity]
    key = ident.quote(ent.key[0])
    rows = conn.run(f"SELECT t.{key} FROM {ident.qualified(ent.table)} t") or []
    kinds = {type(row[0]) for row in rows if row[0] is not None}
    form = _number if kinds and kinds <= {int, float, Decimal} else _moment if kinds == {datetime.datetime} else str
    keys = set()
    for row in rows:
        value = canon.key(row[0])
        if value is None:
            keys.add("<NULL>")
        elif isinstance(value, bool):
            keys.add("true" if value else "false")
        else:
            keys.add(form(str(value)))
    return keys, form


def run(cfg, args, out: Path) -> Result:
    """One ontop:<entity> check per entity. The mapping and the minimal
    ontology are generated from the configuration; Ontop answers the
    membership SPARQL for each entity; the answers are compared with the
    direct SQL keys of the same entity."""
    res = Result("ontop")
    res.not_proven.append(SAME_SOURCE)
    entities = _entities(cfg, list(getattr(args, "entity", None) or []))
    if not entities:
        res.not_proven.append("ontop: the configuration has no entities")
        return res
    exe = ontop.executable()
    if not exe:
        for entity in entities:
            res.add(f"ontop:{entity}", "not_run", f"entities.{entity}", reason="ontop_unavailable")
        res.not_proven.append("ontop did not run (no Ontop executable: set SXC_ONTOP or put ontop on PATH)")
        return res
    properties = getattr(args, "properties", None)
    if not properties:
        for entity in entities:
            res.add(f"ontop:{entity}", "not_run", f"entities.{entity}", reason="ontop_properties_missing")
        res.not_proven.append("ontop did not run (no JDBC properties file: pass --properties FILE; "
                              "SXC never hands Ontop the DSN password)")
        return res
    mapping = ontop.build_obda_mapping(cfg)
    ontology = ontop.ontology_text(cfg)
    try:
        conn = db.connect(cfg.source.dsn_env)
    except Exception as e:  # noqa: BLE001 - a database error leaves every entity errored, with the SQLSTATE only
        code = shapes.sqlstate(e)
        if not code:
            raise e
        for entity in entities:
            res.add(f"ontop:{entity}", "error", f"entities.{entity}", sqlstate=code)
        return res
    try:
        for entity in entities:
            ref = f"entities.{entity}"
            if len(cfg.entities[entity].key) != 1:
                res.add(f"ontop:{entity}", "not_run", ref, reason="multi_column_key")
                res.not_proven.append(f"ontop:{entity}: not compared (multi-column key has no single IRI template)")
                continue
            try:
                direct, form = _direct_keys(conn, cfg, entity)
            except Exception as e:  # noqa: BLE001 - one entity's read error ends only that entity
                code = shapes.sqlstate(e)
                if not code:
                    raise e
                res.add(f"ontop:{entity}", "error", ref, sqlstate=code)
                continue
            got = ontop.run_query(ontop.sparql_membership(cfg, entity), mapping, ontology,
                                  exe=exe, properties=properties)
            if got["status"] != "pass":
                failed = got["status"] == "error"
                res.add(f"ontop:{entity}", "error" if failed else "not_run", ref,
                        reason="ontop_error" if failed else "ontop_unavailable", exception=got["reason"])
                if failed:
                    res.next_safe_action = AFTER_ERROR
                continue
            compared = ontop.compare_answers(map(form, ontop.answer_keys(cfg, entity, got["rows"])), direct)
            res.add(f"ontop:{entity}", "pass" if compared["agree"] else "fail", ref,
                    ontop_rows=len(got["rows"]), sxc_rows=len(direct),
                    ontop_only=len(compared["ontop_only"]), sxc_only=len(compared["sxc_only"]))
    finally:
        conn.close()
    if not res.next_safe_action and {c.detail.get("reason") for c in res.checks if c.status != "pass"} == {"multi_column_key"}:
        single = [entity for entity in entities if len(cfg.entities[entity].key) == 1]
        if single:
            res.next_safe_action = ("to compare only the entities with one key column, rerun ontop with "
                                    + " ".join(f"--entity {entity}" for entity in single))
    return res
