"""build stage: shape violation views and hierarchy closures in the output schema.

Order of work:
  1. Everything derived from the configuration alone (every view's SQL, shapes.ttl, fk_review.sql) first, so a
     bad entry fails with exit 2 before the database is touched.
  2. Every source table and column the entities, shapes, hierarchies and measures name must exist (a typo is exit 2)
     and be readable by the check role (exit 3), checked in the catalogs in this order before anything is built. The
     aggregate and the join of every measure must exist for the types of their columns, and those of its filters
     must take the values given (exit 2, node_keys.check_types and check_filters).
  3. Every name this run is going to use in the output schema is looked up at once: a table or view without the mark
     that build leaves on its own objects (marks.py) stops the stage with exit 2, before anything is changed, and the
     message lists the statement that removes each of them. Every transaction below asks again under its lock.
  4. Two questions to the source rows, in read-only transactions. The relation of every entity must hold a row
     (source:rows): an empty one is not_run (reason empty_source), because no shape, closure or gold comparison over it
     compares anything; entities.<name>.allow_empty = true accepts it with a not_proven line. The same holds for a
     hierarchy when no row of its edge table has both ends (hierarchies.<name>.allow_empty). One key of a node table
     must belong to one row (node_key:<entity>, see node_keys.py), and so must the key of a looked-up table; what the
     lookups and factors find is counted there too (lookup:<entity>:<name>, factor:<measure>). The rest is built either
     way. A build with no shape, hierarchy, rule view, measure or lookup asks neither, so it stays not_run.
  5. The output schema must exist and accept new objects from the check role. It is created when missing and
     the role may create it; otherwise the stage stops with exit 3 and the statement an administrator should run.
     A configuration without a shape, a hierarchy or rule views needs none (marks.made_by_build): build then writes
     nothing to the database. With a measure it passes on the checks of 2 and 4, and a not_proven line says so.
  6. All shape views in one write transaction, each counted (shape:<id>). A warning shape passes and reports its
     count. A database error in one view (a broken trusted predicate, a timeout) becomes an `error` check with
     its SQLSTATE while the other views still build (shapes.create_views).
  7. Each hierarchy closure in its own write transaction (closure:<h>, closure_apply:<h>; see closure.py), so a
     failing hierarchy leaves the others built. With --hierarchy h every other hierarchy gets closure:<other>
     not_run (reason excluded_by_option): its closure was not rebuilt with the current data, so reason and verify
     must not take a partial build for a full one, and the build itself is no pass.
With [data_rules] views = true (only then) the rule file is loaded before connecting (exit 2), the columns its rules
read join the source check, one catalog query gives their type plan and every rule view is rendered before the output
schema is touched (exit 2 on a type-incompatible rule). After the shape views, one more write transaction (lock first)
drops v_rules_subjects, creates or replaces v_rule_<id> for every rule under a savepoint (its comment names the rule;
rule_view:<id>), drops the marked rule views the rule file no longer generates (never an unmarked or renamed one, never
CASCADE; one NOTE line) and creates v_rules_subjects over the subject rules' views (rule_subjects:view). sxc.py data-rules certifies
those views; build records them in build.sql in literal form. Without [data_rules] nothing of this runs.
Two runs on the same output schema (two terminals, two agents) would otherwise race on the same views and closure
tables and fail with a unique violation: every write transaction starts by taking a transaction-level advisory
lock on the output schema, so concurrent builds wait for each other's transactions instead.
An object with the mark of another definition is replaced, and the console says so; rows that a rebuild deletes from a
closure table are counted there too. The last line says how many source tables the views read: PostgreSQL refuses ALTER
COLUMN TYPE, DROP COLUMN and DROP TABLE on them while the views exist.
build --clean undoes a build: clean() drops every marked view and table of the output schema in one transaction (only
the views with --clean=views), reads no source table and writes one check, build:clean = not_run, so nothing passes on it.
build.sql records every statement executed, for review. Results keep counts and configuration ids only: the
violating keys stay in the views and example cycles in naming.cycles_table.
"""

from pathlib import Path

from . import closure, closure_limits, config, db, evidence, ident, marks, naming, node_keys, shapes
from .result import EXIT_CONFIG, EXIT_ENV, Result, StageError

BUILD_SQL_HEADER = """\
-- semantic-crosscheck build: every statement this run executed, in order (generated from crosscheck.toml).
-- For review only: change crosscheck.toml and rerun `sxc.py build` instead of editing generated objects.
-- Statements with :name placeholders ran with bound parameters. A shape's sql_violation predicate is trusted
-- SQL copied from the configuration.
"""
LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(:key))"
EXCLUDED = "excluded_by_option"
CLEANED = "cleaned"
SOURCE_ROWS = "source:rows"
EMPTY_SOURCE = "empty_source"
NOTHING_MADE = ("nothing was made in the database, because the configuration has no shape and no hierarchy. No rule about the data "
                "was checked")
CONCURRENT_SQLSTATES = ("23505", "40001", "40P01", "42P06", "42P07")   # unique, serialization, deadlock, duplicates
DEPENDENT_OBJECTS, NOT_OWNER, TYPE_EXISTS = "2BP01", "42501", "42710"
# exact-name catalog lookup: to_regclass() raises instead of answering when the role lacks USAGE on the schema
SOURCE_SQL = """SELECT c.oid IS NOT NULL AS found, has_schema_privilege(n.oid, 'USAGE') AS usage,
       c.oid IS NOT NULL AND has_table_privilege(c.oid, 'SELECT') AS readable,
       coalesce((SELECT array_agg(a.attname::text) FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped), '{}') AS columns
FROM pg_namespace n
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = :t AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
WHERE n.nspname = :s"""


def selected_hierarchies(cfg, name: str) -> list:
    """Every hierarchy, or only the one named by --hierarchy (an unknown name is a configuration error)."""
    if name:
        return [cfg.hierarchy(name, "--hierarchy")]
    return list(cfg.hierarchies.values())


def source_columns(cfg, hierarchies) -> list[tuple[str, str, list[str]]]:
    """(config_ref, table, columns) for every source table that build reads: first every entity with its key, so that a
    wrong one is named there and not at a correct entry that reads it, then the paths of the shapes and the columns of
    the given hierarchies."""
    needed = [(f"entities.{e.name}", e.table, e.key) for e in cfg.entities.values()]
    needed += [(shapes.config_ref(cfg, s), cfg.entities[s.target].table, [s.path]) for s in cfg.shapes if s.path]
    return needed + [(f"hierarchies.{h.name}", cfg.entities[h.edge].table,
                      [h.parent, h.child, *([h.quantity] if h.quantity else [])]) for h in hierarchies]


def check_sources(conn, cfg, hierarchies) -> None:
    """A missing table or column is a configuration error (exit 2); a table the check role cannot read is an
    environment error (exit 3). Columns used only inside a trusted sql_violation predicate are not checked."""
    check_tables(conn, source_columns(cfg, hierarchies) + node_keys.measure_columns(cfg))


def check_tables(conn, needed, origin: str = "crosscheck.toml") -> None:
    """check_sources for any (ref, table, columns) list; origin names the file the refs belong to (the data-rules
    stage checks the rule file's columns with it)."""
    found = {}
    for ref, table, cols in needed:
        if table not in found:
            schema, name = ident.split(table)
            r = db.rows(conn, SOURCE_SQL, s=schema, t=name)
            found[table] = r[0] if r else None
        info = found[table]
        if not info or not info["found"]:
            raise StageError(f"{origin} [{ref}]: table {table} does not exist in the connected database "
                             "(fix the entity, or load the data first)", EXIT_CONFIG)
        if not (info["usage"] and info["readable"]):
            raise StageError(f"the check role cannot read {table} (used by [{ref}]): grant it USAGE on the schema "
                             "and SELECT on the table", EXIT_ENV)
        missing = [c for c in cols if c not in info["columns"]]
        if missing:
            raise StageError(f"{origin} [{ref}]: column {missing[0]} not found in {table}", EXIT_CONFIG)


def planned_objects(cfg, hierarchies, rules=None, plan=None) -> list:
    """Every table and view this run may create, replace or drop, for marks.check."""
    objects = shapes.planned(cfg)
    for h in hierarchies:
        objects += closure.planned(cfg, h)
    if rules is not None:
        from . import stage_data_rules
        unusable = stage_data_rules.type_check(rules, plan)     # build creates no view for these rules
        objects += marks.planned_rule_views(cfg, [r.id for r in rules.rules if r.id not in unusable])
    return objects


def note(res: Result, text: str) -> None:
    """One more line for the console (names and counts only); the result file has the numbers in the checks' details."""
    setattr(res, "_note_lines", [*getattr(res, "_note_lines", ()), f"NOTE  {text}"])


def warn(res: Result, texts: list[str]) -> None:
    """Lines before the notes about something that changes no status here but stops a later stage."""
    setattr(res, "_note_lines", [*(f"WARN    {text}" for text in texts), *getattr(res, "_note_lines", ())])


def note_replaced(cfg, res: Result) -> None:
    """One line for all objects that had the mark of another definition."""
    names = [c.detail["view"] if c.id.startswith("shape:") else naming.closure_table(cfg, c.id.partition(":")[2])
             for c in res.checks if c.detail.get("other_definition_replaced")]
    if names:
        note(res, f"{', '.join(names)}: replaced, because the last build used another definition (the entry in "
                  f"crosscheck.toml has changed, or another configuration writes to {cfg.source.output_schema} as well)")


def note_dependencies(cfg, res: Result, views: int, sources: int) -> None:
    """The last line of a build: its views hold the source tables in place. So do the views that it found, when this
    configuration makes none (a hierarchy makes tables only): no later build makes those again."""
    if views:
        made = cfg.shapes or cfg.data_rules is not None and cfg.data_rules.views
        note(res, f"{cfg.source.output_schema}: {views} view(s) {'now' if made else 'of an earlier or another configuration'} "
                  f"depend on {sources} source table(s), so PostgreSQL refuses ALTER COLUMN TYPE, DROP COLUMN and DROP TABLE on "
                  "what they read. " + ("Run `sxc.py build --clean=views` before such a change; the next build creates the views "
                                        "again" if made else "No entry of this configuration makes them again: when nobody needs "
                                        "them, run `sxc.py build --clean=views` as the role that owns them"))


def source_rows(conn, cfg, res: Result) -> None:
    """source:rows: whether the relation of every entity holds a row (EXISTS stops at the first one, so nothing is
    counted). A relation without a row is not_run unless its entity has allow_empty = true, which leaves a not_proven
    line instead. The same for a hierarchy when no row of its edge table has both ends: build_closure writes the line.
    A database error (a timeout in a view) is an `error` check, as for the shapes."""
    entities = list(cfg.entities.values())
    empty, accepted, ref = [], [], ""
    try:
        with db.read_only(conn, cfg.source.statement_timeout_ms):
            for e in entities:
                ref = f"entities.{e.name}"
                if not db.scalar(conn, f"SELECT EXISTS (SELECT 1 FROM {ident.qualified(e.table)})"):
                    (accepted if e.allow_empty else empty).append(ref)
            for h in cfg.hierarchies.values():
                ref, table = f"hierarchies.{h.name}", ident.qualified(cfg.entities[h.edge].table)
                if h.allow_empty or f"entities.{h.edge}" in empty + accepted:
                    continue
                if not db.scalar(conn, f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {ident.quote(h.parent)} IS NOT NULL "
                                       f"AND {ident.quote(h.child)} IS NOT NULL)"):
                    empty.append(ref)
    except Exception as problem:
        code = shapes.sqlstate(problem)
        if not code:
            raise
        res.add(SOURCE_ROWS, "error", ref, sqlstate=code, entities=len(entities))
        return
    detail = {"reason": EMPTY_SOURCE, "empty": ", ".join(empty)} if empty else {}
    detail["entities"] = len(entities)
    if accepted:
        detail["accepted_empty"] = ", ".join(accepted)
        have, their = ("has", "its") if len(accepted) == 1 else ("have", "their")
        res.not_proven.append(f"{SOURCE_ROWS}: {evidence._cut(accepted)} {have} no rows, which allow_empty = true accepts; "
                              f"nothing about {their} data is proven")
    res.add(SOURCE_ROWS, "not_run" if empty else "pass", empty[0] if empty else "", **detail)


def _empty_action(cfg, res: Result) -> str:
    """What to do about the relations and hierarchies source:rows found empty, or ""."""
    c = next((c for c in res.checks if c.id == SOURCE_ROWS and c.detail.get("reason") == EMPTY_SOURCE), None)
    if c is None:
        return ""
    named = [ref.split(".", 1) for ref in c.detail["empty"].split(", ")]
    refs = [f"entities.{name}" for kind, name in named if kind == "entities"]
    tables = evidence._cut([cfg.entities[ref.split(".", 1)[1]].table for ref in refs])
    clauses = []
    if len(refs) == 1:
        clauses.append(f"[{refs[0]}] has no rows: load rows into {tables}, or set allow_empty = true in [{refs[0]}] if the "
                       "table is meant to be empty")
    elif refs:
        clauses.append(f"{evidence._cut([f'[{ref}]' for ref in refs])} have no rows: load rows into {tables}, or set "
                       "allow_empty = true in the entries whose table is meant to be empty")
    for h in (cfg.hierarchies[name] for kind, name in named if kind == "hierarchies"):
        clauses.append(f"no row of {cfg.entities[h.edge].table} has both {h.parent} and {h.child}: correct parent and child in "
                       f"[hierarchies.{h.name}] or the rows, or set allow_empty = true there if no item is meant to have a parent")
    return "; ".join(clauses)


def _role_sql(name: str) -> str:
    """A role name written as an SQL identifier, for the statement suggested in a message."""
    try:
        return ident.check(name)
    except ident.IdentError:
        return '"' + name.replace('"', '""') + '"'


def lock_key(cfg) -> str:
    return f"semantic-crosscheck build {cfg.source.output_schema}"


def lock_output_schema(conn, cfg) -> str:
    """Wait for the output schema's build lock, held until the current transaction ends; returns the statement as
    build.sql records it. The wait counts against source.statement_timeout_ms like any statement."""
    conn.run(LOCK_SQL, key=lock_key(cfg))
    return f"{LOCK_SQL};  -- key = '{lock_key(cfg)}'"


def ensure_output_schema(conn, cfg) -> list[str]:
    """Create the output schema when it is missing and the check role may; require USAGE and CREATE on it.

    Returns the statements executed. Raises StageError(exit 3) naming the statement an administrator should run.
    A missing schema is created under the build lock, so two builds starting together do not both create it.
    """
    schema = cfg.source.output_schema
    role = _role_sql(str(db.scalar(conn, "SELECT current_user")))
    executed = []
    if not conn.run("SELECT 1 FROM pg_namespace WHERE nspname = :s", s=schema):
        with db.write_tx(conn, cfg.source.statement_timeout_ms):
            executed.append(lock_output_schema(conn, cfg))
            if not conn.run("SELECT 1 FROM pg_namespace WHERE nspname = :s", s=schema):
                stmt = f"CREATE SCHEMA {ident.quote(schema)}"
                try:
                    conn.run(stmt)
                except Exception as e:
                    code = shapes.sqlstate(e)
                    if not code:
                        raise
                    raise StageError(f"output schema {schema} is missing and the check role cannot create it (SQLSTATE "
                                     f"{code}); create it for the check role: CREATE SCHEMA {schema} AUTHORIZATION {role}",
                                     EXIT_ENV) from e
                executed.append(stmt + ";")
    usage, create = conn.run("SELECT has_schema_privilege(CAST(:s AS text), 'USAGE'), "
                             "has_schema_privilege(CAST(:s AS text), 'CREATE')", s=schema)[0]
    if not (usage and create):
        raise StageError(f"the check role needs USAGE and CREATE on output schema {schema}; "
                         f"make it the owner: ALTER SCHEMA {schema} OWNER TO {role}", EXIT_ENV)
    return executed


def build_shapes(conn, cfg, res: Result, executed: list[str]) -> None:
    """Every shape view in one write transaction; one shape:<id> check each. A database error outside the views'
    savepoints (the lock wait, the commit) rolls every view back and becomes an `error` check for each shape."""
    if not cfg.shapes:
        return
    try:
        with db.write_tx(conn, cfg.source.statement_timeout_ms):
            lock = lock_output_schema(conn, cfg)
            views = shapes.create_views(conn, cfg)
    except Exception as e:
        code = shapes.sqlstate(e)
        if not code:
            raise
        executed.append(f"-- shapes: SQLSTATE {code}, transaction rolled back (its statements are not recorded)")
        for shape in cfg.shapes:
            res.add(f"shape:{shape.id}", "error", shapes.config_ref(cfg, shape), sqlstate=code, violations=None,
                    severity=shape.severity, kind=shapes.kind(shape), view=naming.shape_view(cfg, shape.id))
        return
    executed += ["-- shapes (one transaction)", lock]
    for shape, view in zip(cfg.shapes, views):
        executed.append(view["sql"])
        detail = {"violations": view["violations"], "severity": shape.severity, "kind": shapes.kind(shape),
                  "view": naming.shape_view(cfg, shape.id)}
        if shape.sql_violation:
            detail["trusted_sql"] = True
        if view.get("replaced"):
            detail["other_definition_replaced"] = True
        if view.get("no_key_found"):
            detail["no_key_found"] = True
        if view.get("sqlstate"):
            status = "error"
            detail["sqlstate"] = view["sqlstate"]
        elif view["violations"] == 0 or shape.severity == "warning":
            status = "pass"
        else:
            status = "fail"
        res.add(f"shape:{shape.id}", status, shapes.config_ref(cfg, shape), **detail)


def rule_file(cfg, out):
    """The validated rule file when build creates the data rule views ([data_rules] with views = true), else None.
    An invalid rule file is a configuration error (exit 2) found before the database is touched."""
    if getattr(cfg, "data_rules", None) is None or not cfg.data_rules.views:
        return None
    return config.load_data_rules(cfg, out)


def prepare_rule_views(conn, cfg, spec):
    """Before the output schema is touched: the columns the rules read must exist and be readable (exit 2 or 3), and
    every rule view is rendered from their catalog type plan (exit 2 on a type-incompatible rule). Returns the plan.
    No data-dependent gate runs here: data-rules applies them."""
    from . import stage_data_rules
    check_tables(conn, stage_data_rules.rule_sources(cfg, spec.rules), spec.label)
    plan, _catalog = stage_data_rules.read_type_plan(conn, cfg, spec)
    stage_data_rules.view_statements(cfg, spec, plan)
    return plan


def _rule_view(conn, cfg, spec, plan, rule, statement: str) -> tuple[str, str]:
    """Create or replace one rule view under a savepoint and mark it; (SQLSTATE or '', the statements as build.sql
    records them, the view statement verbatim). On an error the view is dropped, as shapes._create_view does."""
    from . import data_rules, data_rules_sql as dsql, stage_data_rules as sdr
    name = data_rules.view_name(cfg, rule.id)
    view = ident.qualified(name)
    log = [statement[:-1]]                 # the statement ends with ';', which the block below writes back
    code, _ = sdr.attempt(conn, [(log[0], {})])
    if code == "42P16":                    # the view's columns changed: replace it by drop and create
        log += [f"DROP VIEW {view}", f"CREATE VIEW {view} AS\n{dsql.view_query(cfg, spec, plan, rule)}"]
        code, _ = sdr.attempt(conn, [(log[1], {}), (log[2], {})])
    if not code:
        log.append(dsql.comment_statement(name))
        code, _ = sdr.attempt(conn, [(log[-1], {})])
    if code:
        log.append(f"DROP VIEW IF EXISTS {view}")
        sdr.attempt(conn, [(log[-1], {})])  # leave no stale or broken view behind
    return code, "\n".join(s + ";" for s in log)


def _subjects_view(conn, cfg, statement: str) -> tuple[str, str]:
    from . import data_rules, data_rules_sql as dsql, stage_data_rules as sdr
    name = data_rules.subjects_view_name(cfg)
    log = [statement[:-1]]
    code, _ = sdr.attempt(conn, [(log[0], {})])
    if not code:
        log.append(dsql.comment_statement(name))
        code, _ = sdr.attempt(conn, [(log[-1], {})])
    if code:
        log.append(dsql.drop_view_statement(name))
        sdr.attempt(conn, [(log[-1], {})])
    return code, "\n".join(s + ";" for s in log)


def build_rule_views(conn, cfg, spec, plan, res: Result, executed: list[str]) -> None:
    """Every data rule view in one write transaction (lock first): drop v_rules_subjects, create or replace
    v_rule_<id> per rule under a savepoint with its marker comment (rule_view:<id>), drop the marked rule views the rule
    file no longer generates, then create v_rules_subjects when every subject rule's view exists (rule_subjects:view).
    A rule reading a column of an unsupported type or a nondeterministic collation gets no view (not_run). A database
    error outside the savepoints rolls everything back and makes every check an error, as in build_shapes. When another
    object reads v_rules_subjects, only that view cannot be made again: rule_subjects:view is the one error, and every
    view stays as it was. A view of one of these names without the marker comment stops the stage (marks.ForeignObjects)."""
    from . import data_rules, data_rules_sql as dsql, stage_data_rules as sdr
    unusable, views, subjects_sql = sdr.view_statements(cfg, spec, plan)
    subjects_view = data_rules.subjects_view_name(cfg)
    outcomes, blocks, kept, subjects_code, gone, dropped = {}, [], 0, None, [], False
    try:
        with db.write_tx(conn, cfg.source.statement_timeout_ms):
            lock = lock_output_schema(conn, cfg)
            old = marks.check(conn, cfg, marks.planned_rule_views(cfg, [r.id for r in spec.rules if r.id not in unusable]))
            drop = dsql.drop_view_statement(subjects_view)
            conn.run(drop)
            dropped = True
            blocks.append(drop + ";")
            for rule in spec.rules:
                if rule.id not in unusable:
                    outcomes[rule.id], block = _rule_view(conn, cfg, spec, plan, rule, views[rule.id])
                    blocks.append(block)
            created = {data_rules.VIEW_PREFIX + rule_id for rule_id, code in outcomes.items() if not code}
            for obj in marks.in_schema(conn, cfg):
                orphan = marks.kind_of(cfg, obj) == marks.RULE and obj.name not in created
                statement = sdr.drop_statement(cfg, obj.name) if orphan else ""
                if not statement:
                    continue
                code, _ = sdr.attempt(conn, [(statement, {})])
                kept += bool(code)
                gone += [] if code else [obj.name]
                blocks.append(f"-- a marked rule view the rule file no longer generates was not dropped (SQLSTATE "
                              f"{code})" if code else statement + ";")
            if spec.subject_rules and subjects_sql and all(outcomes.get(r.id) == "" for r in spec.subject_rules):
                subjects_code, block = _subjects_view(conn, cfg, subjects_sql)
                blocks.append(block)
            if not spec.subject_rules and subjects_view in old:
                gone.append(data_rules.SUBJECTS_VIEW)
    except Exception as e:
        code = shapes.sqlstate(e)
        if not code:
            raise
        executed.append(f"-- data rule views: SQLSTATE {code}, transaction rolled back (its statements are not "
                        "recorded)")
        held = code == DEPENDENT_OBJECTS and not dropped
        for rule in () if held else spec.rules:
            res.add(f"rule_view:{rule.id}", "error", rule.config_ref, sqlstate=code, kind=rule.kind,
                    view=data_rules.view_name(cfg, rule.id))
        if held or spec.subject_rules:
            res.add("rule_subjects:view", "error", "data_rules", sqlstate=code, view=subjects_view,
                    subject_rules=len(spec.subject_rules))
        return
    executed += ["-- data rule views (one transaction)", lock] + blocks
    if gone:
        note(res, f"{cfg.source.output_schema}: dropped {len(gone)} data rule view(s) that this build no longer creates: "
                  f"{', '.join(gone)}")
    for rule in spec.rules:
        detail = {"kind": rule.kind, "view": data_rules.view_name(cfg, rule.id)}
        if rule.id in unusable:
            res.add(f"rule_view:{rule.id}", "not_run", rule.config_ref, reason=unusable[rule.id], **detail)
        elif outcomes[rule.id]:
            res.add(f"rule_view:{rule.id}", "error", rule.config_ref, sqlstate=outcomes[rule.id], **detail)
        else:
            res.add(f"rule_view:{rule.id}", "pass", rule.config_ref, **detail)
    if spec.subject_rules:
        detail = {"view": subjects_view, "subject_rules": len(spec.subject_rules)}
        if subjects_code is None:
            res.add("rule_subjects:view", "not_run", "data_rules",
                    reason="rule_view_missing" if subjects_sql else "column_type", **detail)
        elif subjects_code:
            res.add("rule_subjects:view", "error", "data_rules", sqlstate=subjects_code, **detail)
        else:
            res.add("rule_subjects:view", "pass", "data_rules", **detail)
    if kept:
        res.not_proven.append(f"rule views: {kept} marked view(s) the rule file no longer generates could not be "
                              "dropped (another object depends on them); drop them by hand")


def build_closure(conn, cfg, h, res: Result, executed: list[str]) -> None:
    """The closure of one hierarchy in its own write transaction; a database error becomes an `error` check."""
    ref = f"hierarchies.{h.name}"
    try:
        with db.write_tx(conn, cfg.source.statement_timeout_ms):
            lock = lock_output_schema(conn, cfg)
            checks, sql_log = closure.build(conn, cfg, h)
    except Exception as e:
        code = shapes.sqlstate(e)
        if not code:
            raise
        res.add(f"closure:{h.name}", "error", ref, sqlstate=code, closure_applied=False)
        executed.append(f"-- hierarchy {h.name}: SQLSTATE {code}, transaction rolled back (its statements are not recorded)")
        return
    executed += [f"-- hierarchy {h.name} (one transaction)", lock]
    executed.extend(sql_log)
    edge_table = cfg.entities[h.edge].table
    for check_id, status, config_ref, detail in checks:
        res.add(check_id, status, config_ref, **detail)
        if detail.get("closure_applied") and detail["null_quantity_lines"]:
            res.not_proven.append(f"{ref}: {detail['null_quantity_lines']} line(s) of {edge_table} have no quantity "
                                  f"({h.quantity}) and are left out of the sums. Until they are filled in, qty of the "
                                  "pairs above them holds only the known part, and nothing where no part is known")
        if detail.get("edges") == 0 and detail["null_endpoint_lines"]:       # an edge table without a row is source:rows
            res.not_proven.append(f"{ref}: no row of {edge_table} has both {h.parent} and {h.child}, so the hierarchy is "
                                  "empty and nothing about it is checked")
        if detail.get("dropped_cycle_edges"):
            res.not_proven.append(f"closure:{h.name}: {detail['dropped_cycle_edges']} edges inside cycles are left out "
                                  f"of the closure (on_cycle = report)")
        deleted = detail.get("merge", {}).get("delete", 0)
        if detail.get("table_recreated"):
            note(res, f"{naming.closure_table(cfg, h.name)}: created again, because a column of {edge_table} has "
                      f"another type than at the last build ({deleted} old rows dropped)")
        elif deleted:
            why = ("the definition of this build does not give" if detail.get("other_definition_replaced") else
                   f"the current rows of {edge_table} no longer give")
            note(res, f"{naming.closure_table(cfg, h.name)}: {deleted} row{'' if deleted == 1 else 's'} deleted that {why}")


def exclude_hierarchies(cfg, built: list, res: Result) -> None:
    """closure:<h> not_run for every hierarchy that --hierarchy left out of this run."""
    names = {h.name for h in built}
    for name in cfg.hierarchies:
        if name not in names:
            res.add(f"closure:{name}", "not_run", f"hierarchies.{name}", reason=EXCLUDED, closure_applied=False)


def error_hint(cfg, c) -> str:
    """What to do about a database error of a shape or closure check, by SQLSTATE."""
    code = c.detail.get("sqlstate", "")
    where = "the rule file" if c.id.startswith(("rule_view:", "rule_subjects:")) else "crosscheck.toml"
    if code == "57014":
        return ("raise source.statement_timeout_ms or simplify the entry (waiting for another build of the same output "
                "schema counts against the timeout too)")
    if code in CONCURRENT_SQLSTATES:
        return f"another run was writing output schema {cfg.source.output_schema} at the same time: rerun build"
    if code == DEPENDENT_OBJECTS and c.id == "rule_subjects:view":
        return (f"another view or table in the database reads {c.detail['view']}, which every build drops and makes again. Run "
                f"`DROP VIEW {c.detail['view']};` in psql, which names that object; drop it, or let it read the views "
                "v_rule_<id> (build never uses CASCADE)")
    if code == DEPENDENT_OBJECTS:
        return (f"another view or table in the database reads the object that build makes for [{c.config_ref}], so it "
                "cannot be replaced: drop that dependent object (build never uses CASCADE)")
    if code == TYPE_EXISTS:                       # every table and view brings a row type of its own name
        name = c.id.partition(":")[2]
        made = [c.detail["view"]] if "view" in c.detail else [naming.closure_table(cfg, name), naming.cycles_table(cfg, name)]
        return (f"a type named {' or '.join(ident.split(m)[1] for m in made)} exists in output schema "
                f"{cfg.source.output_schema}, and no table or view can have the name of a type: drop or rename that type")
    if code == "42501" and c.id.startswith("shape:") and "sql" in c.detail.get("kind", "").split("+"):
        return (f"the check role may not read a table that the sql_violation of [{c.config_ref}] names, or may not use its "
                "schema or a function in it, or it does not own the view that an earlier build made. Doctor looks for "
                "SELECT only at the tables of the entities: grant the check role USAGE on the schema, SELECT on every such "
                "table and EXECUTE on the function; when another role owns the view, let that role drop it")
    if code == "42501":
        needs = ("TEMPORARY on the database for the closure's temporary tables, " if c.id.startswith("closure:") else "")
        return (f"the check role lacks a privilege the build needs ({needs}SELECT on the source tables or CREATE on the "
                "output schema) or does not own an object that an earlier build made: run `sxc.py doctor "
                f"--config crosscheck.toml` to see which privilege, or fix [{c.config_ref}] in {where}")
    return f"fix [{c.config_ref}] in {where} or the check role's privileges"


def next_action(cfg, res: Result) -> str:
    """One sentence for the agent: the first database error, else every failure to look at, else the next stage;
    when build created data rule views, data-rules comes next as well."""
    action = _next_action(cfg, res)
    if any(c.id.startswith("rule_view:") and c.status == "pass" for c in res.checks):
        action += "; run `sxc.py data-rules` to cross-check the data rules and their views"
    return action


def _next_action(cfg, res: Result) -> str:
    if not res.checks:
        return ("the configuration has no [[shapes]], [hierarchies] or [measures] entries, so build has nothing to check: add "
                "some, then rerun build")
    errors = [c for c in res.checks if c.status == "error"]
    if errors:
        c = errors[0]
        return f"{c.id} hit a database error (SQLSTATE {c.detail.get('sqlstate', '')}): {error_hint(cfg, c)}, then rerun build"
    empty = _empty_action(cfg, res)
    clauses = [empty] if empty else []
    for c in res.checks:
        kind, _, name = c.id.partition(":")
        if c.status != "fail" or kind not in ("closure", "closure_apply"):
            continue
        h = cfg.hierarchies[name]
        edges = cfg.entities[h.edge].table
        if kind == "closure_apply":
            clauses.append(f"the closure table of {name} differs from its recomputation: rerun build and report a defect if it persists")
        elif c.detail.get("reason") == "cycle":
            clauses.append(f"hierarchy {name} has cycles: inspect {naming.cycles_table(cfg, name)}, then fix the rows of "
                           f"{edges} or set hierarchies.{name}.on_cycle = \"report\"")
        else:
            clauses.append(f"hierarchy {name} is deeper than max_depth = {h.max_depth}: raise hierarchies.{name}.max_depth "
                           f"(at most 64) or fix the rows of {edges}")
    clauses += node_keys.clauses(cfg, res)
    for cls in cfg.entities.values():
        same = [(s, c) for s in cfg.shapes if s.class_ == cls.name for c in res.checks if c.id == f"shape:{s.id}"]
        failed = [(s, c) for s, c in same if c.status == "fail"]
        if failed and all(c.detail.get("no_key_found") for _s, c in same):   # no shape finds this key, so it may be wrong
            s, c = failed[0]
            clauses.append(f"entities.{cls.name}.key: no {s.path} of {cfg.entities[s.target].table} is in {cls.key[0]} of "
                           f"{cls.table}, so compare this key with path ({s.path}) of {c.config_ref} first")
    views = [c.detail["view"] for c in res.checks if c.status == "fail" and c.id.startswith("shape:")]
    if views:
        clauses.append(f"shapes failed: inspect the violating keys in {', '.join(views)}, then fix the data or the [[shapes]] entries")
    unbuilt = [c.id.partition(":")[2] for c in res.checks if c.status == "not_run" and c.id.startswith("rule_view:")]
    if unbuilt:
        clauses.append(f"no view was built for the data rules {', '.join(unbuilt)}: they read a column of an "
                       "unsupported type or a nondeterministic collation, so cast the column in a database view, "
                       "change the rule, or set data_rules.views = false")
    elif any(c.id == "rule_subjects:view" and c.status == "not_run" for c in res.checks):
        clauses.append("v_rules_subjects was not built because the node key has no supported type: cast it in a "
                       "database view, or set data_rules.views = false")
    excluded = [c.id.partition(":")[2] for c in res.checks if c.detail.get("reason") == EXCLUDED]
    if clauses and excluded:
        return "; ".join(clauses) + "; then rerun build without --hierarchy, so every closure is current"
    if clauses:
        return "; ".join(clauses) + "; then rerun build"
    if excluded:
        return (f"this run left {', '.join(excluded)} out (--hierarchy): rerun build without --hierarchy before "
                f"{shapes.rerun_stages(cfg).removeprefix('build, ')}, so every closure is current")
    if not shapes.reason_compares(cfg):
        return ("run `sxc.py cube`: without an [ontology] and without a [[shapes]] entry that has a SHACL form, reason has "
                "nothing to compare and report does not ask for it")
    return "run `sxc.py reason` to cross-check the shapes and the hierarchy with SHACL and OWL, then `sxc.py cube`"


def write_files(cfg, res: Result, out: Path, executed: list[str], ttl: str | None, fk_sql: str) -> None:
    """build.sql, shapes.ttl and fk_review.sql. Without a text the file of an earlier run goes: it would describe shapes
    whose views are gone, or propose constraints no shape asks for. fk_review.sql is there for a person to work on: one
    in which a line differs from what build wrote stays as it is, with a NOTE line (shapes.is_fk_review)."""
    d = Path(out) / "build"
    d.mkdir(parents=True, exist_ok=True)
    (d / "build.sql").write_text(BUILD_SQL_HEADER + "\n" + "\n\n".join(executed) + "\n", encoding="utf-8", newline="\n")
    for name, text in (("shapes.ttl", ttl), ("fk_review.sql", fk_sql or None)):
        if name == "fk_review.sql" and not _own_fk_review(cfg, d / name):
            note(res, "build/fk_review.sql was not written by build, was changed since, or comes from v0.66.0 or before and "
                      "proposes other keys than this configuration, so it stays as it is"
                      + (": move it away and rerun build to get the foreign keys of this configuration" if text else ""))
        elif text is None:
            (d / name).unlink(missing_ok=True)
        else:
            (d / name).write_text(text, encoding="utf-8", newline="\n")


def _own_fk_review(cfg, path: Path) -> bool:
    """Whether build may replace or delete the file: it is not there, or it is as build wrote it."""
    try:
        return not path.is_symlink() and (not path.exists() or shapes.is_fk_review(path.read_text(encoding="utf-8"), cfg))
    except (OSError, ValueError):                # a folder, unreadable, or no UTF-8
        return False


class _Refused(Exception):
    """The SQLSTATE and the objects of the DROPs that PostgreSQL refused; it rolls the transaction of clean() back."""

    def __init__(self, code: str, objects: list):
        super().__init__()
        self.code, self.objects = code, objects


def drop_objects(conn, objects) -> list[str]:
    """Drop the objects in this order, and again as long as one more goes (a view may read another one of them).
    Returns the statements that ran; raises _Refused with the objects that are left."""
    executed = []
    while objects:
        refused: dict[str, list] = {NOT_OWNER: [], DEPENDENT_OBJECTS: []}
        for obj in objects:
            code, _ = shapes.attempt(conn, [obj.drop_statement()[:-1]])
            if not code:
                executed.append(obj.drop_statement())
            elif code in refused:
                refused[code].append(obj)
            else:                                 # a timeout above all: the next object would only wait as long again
                raise _Refused(code, [obj])
        left = [obj for obj in objects if any(obj in group for group in refused.values())]
        if len(left) == len(objects):             # what another role owns may be what holds the others in place
            raise _Refused(*next((code, group) for code, group in refused.items() if group))
        objects = left
    return executed


def clean_hint(code: str, names: list[str], scope: str = "all") -> str:
    """What to do when `build --clean` could not drop an object, by SQLSTATE. It repeats the option that was used: a plain
    --clean after --clean=views would drop the closure tables too."""
    which = ", ".join(names)
    again = f"repeat `sxc.py build --clean{'=views' if scope == 'views' else ''}`"
    if code == DEPENDENT_OBJECTS:
        return (f"nothing was dropped, because another view or table in the database reads {which}. Run the DROP "
                f"statement in psql, which then names the dependent object; drop that one and {again}")
    if code == NOT_OWNER and names:
        return (f"nothing was dropped, because the check role does not own {which}: run the DROP statement as the "
                f"owner, then {again}")
    if code == "57014":
        return ("nothing was dropped within source.statement_timeout_ms, because another session is reading or building "
                f"these objects: end it or raise the timeout, then {again}")
    return f"nothing was dropped (SQLSTATE {code}): {again}"


def clean(cfg, args, out: Path) -> Result:
    """`build --clean`: drop every view and table of the output schema that has build's mark, views first and never with
    CASCADE, in one transaction; `--clean=views` drops only the views. No source table is read, so it also works when
    they are gone. Objects without the mark stay and are counted.

    The result holds one check, build:clean: not_run (reason cleaned), or error when an object could not be dropped and
    everything was rolled back. The generated files of the earlier build are removed, so no later stage takes them for
    current ones."""
    if getattr(args, "hierarchy", ""):
        raise StageError("--clean drops what every hierarchy and shape left in the output schema: use it without "
                         "--hierarchy", EXIT_CONFIG)
    res, ref, schema = Result("build"), "source.output_schema", cfg.source.output_schema
    scope = "views" if args.clean == "views" else "all"
    executed, code, refused = [], "", []
    conn = db.connect(cfg.source.dsn_env)
    try:
        with db.write_tx(conn, cfg.source.statement_timeout_ms):
            executed.append(lock_output_schema(conn, cfg))
            found = marks.in_schema(conn, cfg)
            own = marks.drop_order(obj for obj in found if marks.kind_of(cfg, obj))
            dropped = [obj for obj in own if scope == "all" or obj.relkind == marks.VIEW]
            executed += drop_objects(conn, dropped)
    except _Refused as e:
        code, refused = e.code, e.objects
    except Exception as e:
        code = shapes.sqlstate(e)
        if not code:
            raise
    finally:
        conn.close()
    if code:
        reason = {DEPENDENT_OBJECTS: "dependent_objects", NOT_OWNER: "not_owner"}.get(code, "database_error")
        res.add("build:clean", "error", ref, reason=reason, sqlstate=code, scope=scope, refused=len(refused),
                objects=[obj.name for obj in refused])
        setattr(res, "_note_lines", [obj.drop_statement() for obj in refused])
        res.next_safe_action = clean_hint(code, [obj.name for obj in refused], scope)
        write_files(cfg, res, out, [f"-- build --clean: SQLSTATE {code}, transaction rolled back (its statements are not recorded)"],
                    None, "")
    else:
        views = sum(obj.relkind == marks.VIEW for obj in dropped)
        counts = {"views": views, "tables": len(dropped) - views, "unmarked_left": len(found) - len(own)}
        res.add("build:clean", "not_run", ref, reason=CLEANED, scope=scope, **counts,
                objects=[obj.name for obj in dropped])
        note(res, f"{schema}: dropped {views} view(s) and {counts['tables']} table(s) of build"
                  + (f": {', '.join(obj.name for obj in dropped)}" if dropped else ""))
        if len(own) > len(dropped):
            note(res, f"{schema}: {len(own) - len(dropped)} table(s) of build stay (`--clean` without `=views` drops "
                      "them too)")
        if counts["unmarked_left"]:
            note(res, f"{schema}: {counts['unmarked_left']} table(s) or view(s) without the mark of build stay as they are")
        res.next_safe_action = (f"run `sxc.py build` again, then {'reason, ' if shapes.reason_compares(cfg) else ''}cube, "
                                "verify and report: the report cannot pass before that")
        write_files(cfg, res, out, ["-- build --clean (one transaction)", *executed], None, "")
    if getattr(cfg, "pairs", None) is not None and cfg.pairs.bind:
        (Path(out) / "build" / "source.json").unlink(missing_ok=True)      # it names the shapes.ttl of the earlier build
    return res


def run(cfg, args, out: Path) -> Result:
    res = Result("build")
    hierarchies = selected_hierarchies(cfg, getattr(args, "hierarchy", "") or "")
    for shape in cfg.shapes:
        shapes.violation_sql(cfg, shape)   # a bad entry stops here with exit 2, before the database is touched
    ttl, _no_shacl = shapes.shapes_ttl(cfg)   # shapes without a SHACL form are reported by the reason stage
    fk_sql = shapes.fk_review_sql(cfg) if any(s.fk_ddl == "review_only" for s in cfg.shapes) else ""
    makes = marks.made_by_build(cfg)
    rules = rule_file(cfg, out)        # [data_rules] views = true only; an invalid rule file stops here with exit 2
    if rules is not None:
        res.inputs["data_rules_sha256"] = rules.sha256     # the result says which rules these views are
    executed: list[str] = []
    conn = db.connect(cfg.source.dsn_env)
    try:
        check_sources(conn, cfg, hierarchies)
        plan = prepare_rule_views(conn, cfg, rules) if rules is not None else None
        marks.check(conn, cfg, planned_objects(cfg, hierarchies, rules, plan))    # exit 2 before anything is changed
        node_keys.check_types(conn, cfg)
        node_keys.check_filters(conn, cfg)
        if makes or cfg.measures or node_keys.has_checks(cfg):    # one pass would make a build without any of these a pass
            source_rows(conn, cfg, res)
            node_keys.add_checks(conn, cfg, res)
        if makes:
            executed += ensure_output_schema(conn, cfg)
        elif cfg.measures:
            res.not_proven.append(NOTHING_MADE)
        build_shapes(conn, cfg, res, executed)
        if rules is not None:
            build_rule_views(conn, cfg, rules, plan, res, executed)
        for h in hierarchies:
            build_closure(conn, cfg, h, res, executed)
        views, sources = marks.dependencies(conn, cfg)
        applied = {c.id.partition(":")[2] for c in res.checks if c.detail.get("closure_applied")}
        ahead, before_verify = closure_limits.ahead(conn, cfg, [h for h in hierarchies if h.name in applied], built=True)
    finally:
        conn.close()
    exclude_hierarchies(cfg, hierarchies, res)
    note_replaced(cfg, res)
    write_files(cfg, res, out, executed, ttl, fk_sql)
    note_dependencies(cfg, res, views, sources)
    warn(res, ahead)
    res.next_safe_action = next_action(cfg, res)
    if before_verify and res.status == "pass":
        res.next_safe_action = (f"{before_verify} and rerun build, because verify cannot pass before that; or "
                                + res.next_safe_action)
    return res
