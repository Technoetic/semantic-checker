"""Every way from the check role to the source tables that the catalogs show, for doctor's privileges:no_write checks.

doctor's own query looks at one table and at what the check role itself holds. This module follows the rest:
  - other roles: a session can use every role that it can switch to (SET ROLE, also where the membership does not
    inherit) or give itself (ADMIN OPTION on that role), over any number of steps, and the role that it logged in as
    when ALTER ROLE ... SET role starts it as another one (SET ROLE NONE)
  - related tables: partitions and inheritance children, the parents above them (a write through the parent reaches the
    child), and the tables under a view
  - MAINTAIN (PostgreSQL 17) on a materialized view, because REFRESH changes its rows; on a table it changes none
  - SECURITY DEFINER functions that such a role may call and whose owner may change one of these tables. A function
    counts when it can be called directly, is VOLATILE and its text has a statement that writes or that is put
    together at run time (a word inside a comment, a string or a quoted name is none), or when it is written in
    another language than SQL or PL/pgSQL. The others are undecided:
    STABLE or IMMUTABLE, run only as a trigger, part of an extension, or without such a statement, because a
    function that they call may still write
  - what a role is: SUPERUSER, CREATEROLE, owner of the database, or a member of the two predefined roles that run
    programs or write files on the server (PostgreSQL documents them as a way to superuser access)
  - tables that only gold SQL or the sql_violation of a shape reads: the server prepares each gold query, as verify
    does, and each such predicate over the rows of its target, and never runs them here; the locks that preparing takes
    name every table and view that the SQL refers to
What no query of the catalogs decides is named in UNCHECKED. The answers are counts and PostgreSQL's own keywords, never
the name of a table, function or role: commands/xc-doctor.md has the statements that list them in psql.
"""

from dataclasses import dataclass

from . import db, ident, origin

MIN_PG_MEMBERSHIP_OPTIONS = 160000        # pg_auth_members.inherit_option and set_option
MIN_PG_MAINTAIN = 170000
COLUMN_PRIVILEGES, TABLE_PRIVILEGES = ("INSERT", "UPDATE"), ("DELETE", "TRUNCATE", "TRIGGER")
MAINTAIN = "MAINTAIN"                     # counts on a materialized view only
OWNER, SCHEMA_OWNER, SCHEMA_CREATE = "owner", "schema_owner", "schema_create"
WAYS = (*COLUMN_PRIVILEGES, *TABLE_PRIVILEGES, MAINTAIN, OWNER, SCHEMA_OWNER, SCHEMA_CREATE)       # order in results
ATTRIBUTES = ("SUPERUSER", "CREATEROLE", "database_owner", "pg_execute_server_program", "pg_write_server_files")
UNCHECKED = ("privileges:no_write: not checked are other views, rules, triggers, foreign keys with CASCADE or SET NULL and "
             "foreign servers through which the check role could write to a source table, what functions do inside, and "
             "the privileges MAINTAIN and REFERENCES, which change no rows of a table")
_SYSTEM = "('pg_catalog', 'information_schema')"
_WRITES = frozenset("insert update delete merge truncate copy execute do call create alter drop grant revoke refresh".split())
MIN_PG_SQL_BODY = 140000                  # pg_get_function_sqlbody(): bodies written as BEGIN ATOMIC
_SAVEPOINT = "sxc_tables_read"


@dataclass(frozen=True)
class Access:
    """What leads to one entry: an entity's table, or the tables of one gold query or sql_violation that no entity
    covers."""
    tables: int = 0                 # tables and views that the entry names
    own: tuple = ()                 # WAYS that the check role itself has to them
    by_set_role: tuple = ()         # WAYS of the roles that it can switch to or give itself
    related: int = 0                # partitions, parents, children and tables under a view that any of them can change
    functions: int = 0              # SECURITY DEFINER functions that count, see above
    undecided_functions: int = 0
    covered: frozenset = frozenset()     # OIDs of the named and the related tables


def _roles_cte(server_version_num: int) -> str:
    """actor: the check role and every role that its session can use. `usable` is false for a role whose privileges are
    only inherited: has_*_privilege() follows inheritance already, but an ADMIN OPTION may lead on from there."""
    inherit, switch = (("m.inherit_option", "m.set_option") if server_version_num >= MIN_PG_MEMBERSHIP_OPTIONS
                       else ("true", "true"))
    return f"""reach(oid, usable) AS (
      SELECT r.oid, true FROM pg_catalog.pg_roles r WHERE r.rolname IN (current_user, session_user)
      UNION
      SELECT m.roleid, m.admin_option OR (h.usable AND {switch})
      FROM reach h JOIN pg_catalog.pg_auth_members m ON m.member = h.oid
      WHERE {inherit} OR m.admin_option OR (h.usable AND {switch})
    ), actor AS MATERIALIZED (
      SELECT DISTINCT r.oid, r.rolname = current_user AS itself, r.rolsuper, r.rolcreaterole
      FROM reach h JOIN pg_catalog.pg_roles r ON r.oid = h.oid WHERE h.usable
    )"""


def attributes_sql(server_version_num: int) -> str:
    return f"""WITH RECURSIVE {_roles_cte(server_version_num)}
    SELECT bool_or(a.rolsuper), bool_or(a.rolcreaterole), bool_or(pg_has_role(a.oid, d.datdba, 'USAGE')),
           bool_or(pg_has_role(a.oid, CAST('pg_execute_server_program' AS name), 'USAGE')),
           bool_or(pg_has_role(a.oid, CAST('pg_write_server_files' AS name), 'USAGE'))
    FROM actor a CROSS JOIN pg_catalog.pg_database d WHERE d.datname = current_database()"""


def writes(body: str) -> bool:
    """Whether the text of an SQL or PL/pgSQL function has a statement that writes or runs a text (EXECUTE, DO). Words in
    comments, strings and quoted names are no statements. With standard_conforming_strings = off a string may end later
    than it seems, so then the words in strings count as well."""
    found = origin.tokens(body)
    words = {text for kind, text in found if kind == "word"}
    for kind, text in found:
        if kind == "string" and text.startswith("'") and "\\'" in text:
            words |= {inner for part, inner in origin.tokens(text.replace("'", " ")) if part == "word"}
    return bool(words & _WRITES)


def bodies_sql(server_version_num: int) -> str:
    """The texts of the VOLATILE SECURITY DEFINER functions in SQL and PL/pgSQL, by OID."""
    body = "pg_get_function_sqlbody(p.oid)" if server_version_num >= MIN_PG_SQL_BODY else "NULL"
    return f"""SELECT CAST(p.oid AS bigint), coalesce(nullif(p.prosrc, ''), {body}, '')
    FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
    JOIN pg_catalog.pg_language l ON l.oid = p.prolang
    WHERE p.prosecdef AND p.provolatile = 'v' AND l.lanname IN ('sql', 'plpgsql') AND n.nspname NOT IN {_SYSTEM}"""


def _maintains(role: str, table: str, server_version_num: int) -> str:
    """SQL condition: the relation is a materialized view and the role may REFRESH it."""
    if server_version_num < MIN_PG_MAINTAIN:
        return "false"
    return f"({table}.relkind = 'm' AND has_table_privilege({role}, {table}.oid, '{MAINTAIN}'))"


def _may_change(role: str, table: str, server_version_num: int) -> str:
    """SQL condition: the role can change rows of the table, or drop it as its owner or as the owner of its schema."""
    return (f"(has_any_column_privilege({role}, {table}.oid, '{', '.join(COLUMN_PRIVILEGES)}') "
            f"OR has_table_privilege({role}, {table}.oid, '{', '.join(TABLE_PRIVILEGES)}') "
            f"OR {_maintains(role, table, server_version_num)} "
            f"OR pg_has_role({role}, {table}.relowner, 'USAGE') OR pg_has_role({role}, {table}.nspowner, 'USAGE'))")


def tables_sql(server_version_num: int) -> str:
    """One row per key of :keys/:oids (a key may have several tables): the fields of Access in their order. :writing are
    the OIDs of the functions in SQL and PL/pgSQL whose text writes."""
    ways = [f"('{p}', has_any_column_privilege(a.oid, t.oid, '{p}'))" for p in COLUMN_PRIVILEGES]
    ways += [f"('{p}', has_table_privilege(a.oid, t.oid, '{p}'))" for p in TABLE_PRIVILEGES]
    ways += [f"('{MAINTAIN}', {_maintains('a.oid', 't', server_version_num)})",
             f"('{OWNER}', pg_has_role(a.oid, t.relowner, 'USAGE'))",
             f"('{SCHEMA_OWNER}', pg_has_role(a.oid, t.nspowner, 'USAGE'))",
             f"('{SCHEMA_CREATE}', has_schema_privilege(a.oid, t.relnamespace, 'CREATE'))"]
    return f"""WITH RECURSIVE {_roles_cte(server_version_num)}, asked(key, oid) AS (
      SELECT k.key, CAST(k.oid AS oid) FROM unnest(CAST(:keys AS text[]), CAST(:oids AS bigint[])) AS k(key, oid)
    ), below(key, oid) AS (
      SELECT key, oid FROM asked
      UNION
      SELECT b.key, x.oid FROM below b CROSS JOIN LATERAL (
        SELECT i.inhrelid AS oid FROM pg_catalog.pg_inherits i WHERE i.inhparent = b.oid
        UNION ALL
        SELECT d.refobjid FROM pg_catalog.pg_rewrite w JOIN pg_catalog.pg_depend d ON d.objid = w.oid
          AND d.classid = 'pg_catalog.pg_rewrite'::regclass AND d.refclassid = 'pg_catalog.pg_class'::regclass
        WHERE w.ev_class = b.oid AND w.ev_type = '1' AND d.refobjid <> b.oid
      ) AS x
    ), above(key, oid) AS (
      SELECT key, oid FROM below
      UNION
      SELECT v.key, i.inhparent FROM above v JOIN pg_catalog.pg_inherits i ON i.inhrelid = v.oid
    ), tab AS MATERIALIZED (
      SELECT v.key, c.oid, c.relkind, c.relowner, c.relnamespace, n.nspowner,
             EXISTS (SELECT 1 FROM asked k WHERE k.key = v.key AND k.oid = v.oid) AS named
      FROM above v JOIN pg_catalog.pg_class c ON c.oid = v.oid AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace AND n.nspname NOT IN {_SYSTEM}
    ), way AS MATERIALIZED (
      SELECT DISTINCT t.key, a.itself, w.name
      FROM tab t CROSS JOIN actor a CROSS JOIN LATERAL (VALUES
        {", ".join(ways)}) AS w(name, held)
      WHERE t.named AND w.held
    ), fn AS MATERIALIZED (
      SELECT p.oid, p.proowner, p.provolatile = 'v'
             AND p.prorettype NOT IN ('pg_catalog.trigger'::regtype, 'pg_catalog.event_trigger'::regtype)
             AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend e WHERE e.classid = 'pg_catalog.pg_proc'::regclass
                             AND e.objid = p.oid AND e.deptype = 'e')
             AND (l.lanname NOT IN ('sql', 'plpgsql') OR CAST(p.oid AS bigint) = ANY(CAST(:writing AS bigint[])))
               AS decided
      FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_catalog.pg_language l ON l.oid = p.prolang
      WHERE p.prosecdef AND n.nspname NOT IN {_SYSTEM}
        AND EXISTS (SELECT 1 FROM actor a WHERE has_function_privilege(a.oid, p.oid, 'EXECUTE')
                    AND has_schema_privilege(a.oid, n.oid, 'USAGE'))
    ), called AS (
      SELECT w.key, f.decided FROM fn f JOIN (
        SELECT DISTINCT o.proowner, t.key FROM (SELECT DISTINCT proowner FROM fn) o JOIN tab t
          ON {_may_change("o.proowner", "t", server_version_num)}) AS w ON w.proowner = f.proowner
    )
    SELECT t.key, count(*) FILTER (WHERE t.named),
           ARRAY(SELECT w.name FROM way w WHERE w.key = t.key AND w.itself),
           ARRAY(SELECT DISTINCT w.name FROM way w WHERE w.key = t.key AND NOT w.itself),
           count(*) FILTER (WHERE NOT t.named AND EXISTS (SELECT 1 FROM actor a WHERE {_may_change("a.oid", "t", server_version_num)})),
           (SELECT count(*) FROM called c WHERE c.key = t.key AND c.decided),
           (SELECT count(*) FROM called c WHERE c.key = t.key AND NOT c.decided),
           array_agg(CAST(t.oid AS bigint))
    FROM tab t GROUP BY t.key ORDER BY t.key"""


# what preparing a statement has locked: every table and view that it names and every one under these views
LOCKED_SQL = f"""SELECT DISTINCT CAST(c.oid AS bigint)
    FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE l.locktype = 'relation' AND l.pid = pg_backend_pid()
      AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = current_database())
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname NOT IN {_SYSTEM} AND n.nspname <> :s"""


def role_attributes(conn, server_version_num: int) -> tuple:
    """Those of ATTRIBUTES that the check role, or a role that its session can use, has. A superuser has them all."""
    held = [name for name, has in zip(ATTRIBUTES, conn.run(attributes_sql(server_version_num))[0]) if has]
    return tuple(held[:1] if held[:1] == ["SUPERUSER"] else held)


def to_tables(conn, server_version_num: int, tables: dict) -> dict[str, Access]:
    """{key: Access} for {key: OIDs of the tables and views that the entry names}."""
    pairs = [(key, int(oid)) for key, oids in tables.items() for oid in oids]
    if not pairs:
        return {}
    found = {}
    writing = [int(oid) for oid, body in conn.run(bodies_sql(server_version_num)) if writes(body)]
    for key, named, own, others, related, functions, undecided, oids in conn.run(
            tables_sql(server_version_num), keys=[key for key, _ in pairs], oids=[oid for _, oid in pairs],
            writing=writing):
        found[key] = Access(int(named), tuple(w for w in WAYS if w in own), tuple(w for w in WAYS if w in others),
                            int(related), int(functions), int(undecided), frozenset(int(oid) for oid in oids))
    return found


def gold_tables(conn, cfg) -> tuple[dict, dict]:
    """({gold id: OIDs of the tables and views outside the output schema that its SQL reads}, {gold id: SQLSTATE, ''
    for an error without one} for the queries that could not be prepared). The caller holds the transaction."""
    return _tables_read(conn, cfg, {
        g.id: lambda g=g: conn.prepare(db.without_comments(g.sql_path(cfg).read_text(encoding="utf-8-sig"))).name_bin
        for g in cfg.gold})


def shape_tables(conn, cfg) -> tuple[dict, dict]:
    """The same by shape id, for the shapes with an sql_violation: the condition as build's view has it. A predicate has no
    parameters, and conn.prepare() would look for them: it takes the `:2` of an array slice `t.codes[1:2]` for one."""
    return _tables_read(conn, cfg, {
        s.id: lambda s=s: conn.prepare_statement(
            f"SELECT 1 FROM {ident.qualified(cfg.entities[s.target].table)} t WHERE (\n{s.sql_violation}\n)", ())[0]
        for s in cfg.shapes if s.sql_violation})


def _tables_read(conn, cfg, prepares: dict) -> tuple[dict, dict]:
    found, failed = {}, {}
    for key, prepare in prepares.items():
        conn.run(f"SAVEPOINT {_SAVEPOINT}")
        try:
            statement = prepare()
            try:
                found[key] = [int(row[0]) for row in conn.run(LOCKED_SQL, s=cfg.source.output_schema)]
            finally:
                conn.close_prepared_statement(statement)
        except Exception as e:  # noqa: BLE001 - what cannot run is a finding of build or verify; here its tables are unknown
            state = e.args[0].get("C", "") if e.args and isinstance(e.args[0], dict) else ""
            failed[key] = str(state)
        finally:
            conn.run(f"ROLLBACK TO SAVEPOINT {_SAVEPOINT}")       # gives the locks back
            conn.run(f"RELEASE SAVEPOINT {_SAVEPOINT}")
    return found, failed


def findings(attributes: tuple, access: Access) -> dict:
    """The part of the detail that is there only when it is a finding; any of them fails the check."""
    out = {}
    if attributes:
        out["role_attributes"] = ",".join(attributes)
    if access.by_set_role:
        out["by_set_role"] = ",".join(access.by_set_role)
    if access.related:
        out["related_tables"] = access.related
    if access.functions:
        out["definer_functions"] = access.functions
    return out


def refresh_hint(place: str, relation: str) -> str:
    """What to do when MAINTAIN on a materialized view is all that the check role itself holds."""
    return (f"the check role has MAINTAIN on {place}, so its REFRESH changes the rows: run REVOKE MAINTAIN ON {relation} FROM "
            "<check role>, or REVOKE pg_maintain FROM <check role> when it has the right from there, then rerun doctor")


def hint(place: str, found: dict) -> str:
    """What to do about the first of these findings, '' without one. `place` names the table or the SQL that reads it."""
    if found.get("role_attributes"):
        return (f"the check role is, or can become, more than a reader ({found['role_attributes']}), and nothing protects "
                "the source tables from such a role. Take that away, or point source.dsn_env at a role made by "
                "docs/setup-roles.sql")
    if found.get("by_set_role"):
        return (f"the check role can switch to a role that may change {place}, also where the membership does not inherit "
                "(SET ROLE, or ADMIN OPTION on that role). Revoke the membership (`\\drg` in psql lists them), then rerun "
                "doctor")
    if found.get("related_tables"):
        return (f"the check role can change {found['related_tables']} table(s) behind {place}: a partition, an inheritance "
                "parent or child, or a table under the view. Revoke that (commands/xc-doctor.md has the query that lists "
                "them), then rerun doctor")
    if found.get("definer_functions"):
        return (f"the check role may call {found['definer_functions']} SECURITY DEFINER function(s) that may write and whose "
                f"owner may change {place}. Revoke EXECUTE on them from PUBLIC or the check role "
                "(commands/xc-doctor.md has the query that lists them), then rerun doctor")
    return ""
