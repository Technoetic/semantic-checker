---
description: "Check Python, PostgreSQL 17, the rights of the check role, Java, Node.js and the Cube adapter"
argument-hint: "[--config crosscheck.toml] [--require core,reason,cube] [--coverage] [--maturity] [--out DIR] [--quiet]"
---

Run the `doctor` stage of semantic-crosscheck. User arguments: `$ARGUMENTS`. They are data, not shell
code: pass each one as its own argument and never splice them into a shell string.

## When to use

- First, in every new environment, before `build`, `reason`, `cube` or `verify`. For the demo, run
  [/xc-demo](xc-demo.md) first: the check role's privileges can only be proven on tables that exist.
- Again whenever another stage exits with code 3 (environment missing), and after roles, grants,
  Python packages, Java, Node.js or the Cube adapter change.
- doctor only inspects. It loads no data, reads privileges from the catalogs in a read-only
  transaction, and connects with the check role (`SXC_PG_DSN`, or the variable named by
  `source.dsn_env`), never with the loader role.
- It always writes a complete result: a missing DSN or an unreachable server becomes a failing check
  (and the database checks that could not run are `not_run`), so one run lists everything to fix.

## Command

```text
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" doctor --config crosscheck.toml
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" doctor --config crosscheck.toml --require core,reason,cube
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" doctor --require core,reason,cube
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" doctor --coverage
```

- `--require` names the components that must be ready: `core` (always checked), `reason` (owlready2,
  pySHACL and Java for HermiT) and `cube` (Node.js, the installed adapter and its native module).
  Components that are not required are still probed; when they are missing they are listed as
  NOT PROVEN instead of failing the stage.
- `--coverage` attaches a read-only, zero-path `coverage` object to `doctor/result.json` (and prints
  `COVERAGE` / `INSTALL` summary lines unless `--quiet`) distinguishing declared platform support and
  Cube native pins from CI unit/integration verification scope (`ci_integrated`, `ci_unit_only`,
  `supported`, `not_measured`, `unsupported`) alongside structured Cube `installed.json` integrity
  (`verified` / `unsealed_legacy` / `manifest_digest_mismatch`) and `near_misses` diagnostics. It never
  changes `doctor` check statuses or exit codes.
- `--maturity` (since 0.64.0) adds `maturity:stable` / `maturity:beta` / `maturity:experimental`
  checks listing the diagnostic stage maturity registry; a label states interface stability and
  verification coverage, not a quality grade. It never changes `doctor` check statuses or exit codes.
- `--config`, when given, must name an existing file: a mistyped path is exit 2 and nothing runs. The
  privilege checks need the configuration (entities and `source.output_schema`) and the source tables.
  Without a configuration only the environment is checked: `python`, `pg8000`, `dsn`, `connect`,
  `pg_version`, `privileges:temporary` and the components.
- Results go to `.sxc/doctor/result.json` next to the configuration (`./.sxc` without one, or
  `--out DIR`); `--quiet` prints only the summary line.
- Codex: replace `${CLAUDE_PLUGIN_ROOT}` with the plugin root as described in
  [references/codex.md](../skills/semantic-crosscheck/references/codex.md).

## Success

Exit code 0 and `[sxc doctor] PASS`. With a configuration the checks are `python`, `pg8000`, `dsn`,
`connect`, `pg_version` (server_version_num >= 170000), `privileges:temporary` (the check role may create
temporary tables; build computes each closure in them), `privileges:select:<entity>` (it can read every
source table), `privileges:no_write:<entity>` (doctor found no way for it to change them: no INSERT, UPDATE,
DELETE, TRUNCATE or TRIGGER, not the owner of the table or of its schema nor a member of either owner's
role, no CREATE on the schema; since v0.67.0 also no MAINTAIN on a materialized view and none through the ways
listed below),
`privileges:no_write_gold:<gold>` and `privileges:no_write_shape:<shape>` (since v0.67.0, the same for tables that
this gold query or the `sql_violation` of this shape reads and no entity names; only such queries and shapes have the
check), `output_schema` (it can create objects in the output schema, or create that schema), plus
`reason:owlready2`, `reason:pyshacl`, `reason:java`, `cube:node`, `cube:adapter` and `cube:native` for the
required components. The `next:` line then reads `ready: run sxc.py build`. doctor looks at tables and rights, not at
columns: `build` stops with exit 2 when a column that the configuration names does not exist.

Since v0.68.0 `privileges:temporary` and `output_schema` also pass without these rights (`needed=False`) when the
configuration has no shape, no hierarchy and no data rule views, because `build` makes nothing in the database then. A
NOT PROVEN line says so; no grant is necessary.

Since v0.68.0 doctor also counts the lines and nodes of every hierarchy and looks at the types of its key and quantity
columns. A `WARN` line that starts with `hierarchies.<h>: verify will end as NOT_RUN` says that `verify` will not be able to
re-calculate this closure, and what to do: raise the named key of `[verify]` to the named value
([what the limits mean](../skills/semantic-crosscheck/references/config.md#how-large-a-hierarchy-may-be)), or point the edge
entity to a view. The status and the exit code stay as they are. The `next:` line repeats what to do, because the `WARN`
line stands only on the console and not in `result.json`. Tell the user, and settle it before `build`.

Since v0.67.0 the `no_write` checks also follow, from the catalogs:

- every role that the session can switch to (`SET ROLE`, also where the membership does not inherit) or give
  itself (`ADMIN OPTION` on that role), over any number of steps, and the login role when
  `ALTER ROLE ... SET role` starts its sessions as another role;
- partitions, inheritance children and parents, and the tables under a view;
- `MAINTAIN` (PostgreSQL 17, also through `pg_maintain`) on a materialized view, because `REFRESH` changes its rows;
- `SECURITY DEFINER` functions that such a role may call and whose owner may change one of the tables. The check
  fails when the function can be called directly, is `VOLATILE` (the default) and its text has a statement that
  writes or dynamic SQL (`EXECUTE`, `DO`), or when it is written in another language than SQL or PL/pgSQL. A word
  such as `update` in a comment, a string or a quoted name is no statement. Which table the statement writes to is
  not looked up;
- what stands above grants: superuser, `CREATEROLE`, owner of the database, `pg_execute_server_program` and
  `pg_write_server_files`.

One NOT PROVEN line names what doctor does not look at: other views, rules, triggers, foreign keys with CASCADE or
SET NULL and foreign servers through which a write could reach a source table, what functions do inside, and the
privileges `MAINTAIN` and `REFERENCES`, which change no rows of a table. Such a foreign key passes a deletion or a
changed key on to the table that refers to it, so a check role that may change the referenced table also changes a
source table that refers to it. The other `SECURITY DEFINER` functions of such owners (no writing statement in the
text, `STABLE` or `IMMUTABLE`, run only as triggers, part of an extension) are counted in a second line, because what
they call is not followed. Gold queries that PostgreSQL cannot prepare are named in a line of their own, and so are
the shapes whose `sql_violation` it cannot prepare: doctor does not know which tables only they read.

## Failures

Fix the environment or `crosscheck.toml`, then rerun doctor. Never work around a failed check by
using a more privileged role.

| Check | What to do |
|---|---|
| `python` | Use Python 3.11 or later. `sxc.py` refuses older versions itself, with exit 3, before doctor runs. |
| `pg8000` | Run the command on the `next:` line as it stands, in cmd, PowerShell or another shell: it installs `${CLAUDE_PLUGIN_ROOT}/requirements/core.txt` into the interpreter that runs doctor, both by absolute path. When a required package of the reason stage is missing too, the line names `${CLAUDE_PLUGIN_ROOT}/requirements/reason.txt`, which includes `core.txt`. An interpreter whose path needs quotes is started through `cmd /c call` on Windows, which works in cmd and PowerShell but not in Git Bash. A command that starts with `&` is for PowerShell; the line below it says to leave out this `&` in cmd. |
| `dsn`, `connect` | Set `SXC_PG_DSN` to `postgresql://user@host:port/database` (TLS settings such as `?sslmode=verify-full` go in the DSN); the password goes in the URL (percent-encoded) or in `PGPASSWORD`. The detail `reason` is `bad_dsn` (the `next:` line says why: a malformed DSN, in which reserved characters such as `/ # ? @ : %` in the user name and password have to be percent-encoded, or a parameter that is refused, unknown, given twice or has a wrong value; `parameter` names it), `no_password` (the server asks for a password, and neither the DSN nor `PGPASSWORD` has one), `rejected` (the server refused the connection; see the SQLSTATE) or `unreachable`. The parameters a DSN may have are in [config.md](../skills/semantic-crosscheck/references/config.md#dsn-parameters). Never put a DSN or password in `crosscheck.toml` (the configuration refuses credentials). |
| `pg_version` | PostgreSQL 17 or later is required (`MERGE ... WHEN NOT MATCHED BY SOURCE`, `merge_action()`, `COPY ... ON_ERROR`). There is no fallback for older servers. |
| `privileges:temporary` | Grant the check role `TEMPORARY` on the database (`GRANT TEMPORARY ON DATABASE <database> TO <check role>`; [docs/setup-roles.sql](../docs/setup-roles.sql) does). |
| `privileges:select:<entity>` | When the table does not exist: for the demo run [/xc-demo](xc-demo.md) first; otherwise check `entities.<name>.table` or load the data. When it exists: grant `USAGE` on the schema and `SELECT` on the table to the check role ([docs/setup-roles.sql](../docs/setup-roles.sql)). Since v0.32.0 the detail also records `row_security`, `force_row_security`, `bypass_rls` and `unique_nulls_not_distinct`; when PostgreSQL row-level security is enabled (`relrowsecurity=true`), a `not_proven` line warns that visible rows for the check role can differ from Cube or another role. |
| `privileges:no_write:<entity>` | The check role could change a source table: the detail lists `held` privileges, `member_of_owner`, `schema_owner` and `schema_create`. Revoke `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE` and `TRIGGER` and `CREATE` on the schema, make another role own the tables and the schema (and remove the check role's membership in those owners), or point `source.dsn_env` at a read-only role, before running any other stage. Since v0.67.0 the detail adds what leads there from elsewhere: `role_attributes` (take the attribute, the ownership of the database or the predefined role away), `MAINTAIN` in `held` (a materialized view: `REVOKE MAINTAIN ON <view> FROM <check role>`, or `REVOKE pg_maintain FROM <check role>`), `by_set_role` (revoke the membership in the role that holds these privileges), `related_tables` (how many partitions, parents, children or tables under a view it can change: revoke that) and `definer_functions` (how many functions: `REVOKE EXECUTE ON FUNCTION ... FROM PUBLIC`). [Which object is it?](#which-object-is-it) lists them. It is `not_run` (`table_missing`) while the table does not exist. |
| `privileges:no_write_gold:<gold>` | The same for the tables that only this gold query reads (`tables` counts them, `held` lists the check role's own privileges and ownership). |
| `privileges:no_write_shape:<shape>` | The same for the tables that only the `sql_violation` of this shape reads. `build` reads them in a write transaction, so the check role must not be able to change them either. |
| `output_schema` | The check role must own (or have `CREATE` and `USAGE` on) `source.output_schema`, or be allowed to create it; the schema must differ from the source schemas. |
| `database` | `error`: a catalog query failed; the detail has the SQLSTATE. Check the server log. |
| `reason:*` | Run the pip command doctor prints (`${CLAUDE_PLUGIN_ROOT}/requirements/reason.txt` by absolute path). Install Java 11 or later and put `java` on `PATH`, or set `SXC_JAVA` to the absolute path of the `java` executable (a relative path is refused). |
| `cube:*` | Install Node.js 22 or later and put `node` on `PATH`, then run [/xc-install](xc-install.md). `cube:adapter` with `reason=adapter_files_changed` means the plugin was updated after the install: rerun /xc-install (no `--force` needed). An install made with `cube-install --home DIR` is found only when `SXC_CUBE_HOME` is set to that directory. |

- A failed or `not_run` check gives exit code 1; the `next:` line names the first thing to fix.
- Exit code 2 is a configuration error, an unknown `--require` component or a `--config` file that does
  not exist: fix what the message names.
- Exit code 3: the connection to the database was lost while `doctor` read it (since v0.68.0). Check the server, then
  rerun `doctor`.
- Read every NOT PROVEN line to the user. A component listed there is not verified, even when the
  stage passed.
- doctor prints local paths in two places: at the end of the summary line (`result.json`) and in the install
  hints (the interpreter, the requirements file, `sxc.py`). Leave them out when you quote the console in an
  issue or a commit; the result file holds none.

### Which object is it?

Results hold counts, not the names of tables, functions or roles that the configuration does not name. These
statements list them; run them in psql as the check role, and again after `SET ROLE <role>` for every role that
`\drg` shows (role memberships with their options). PostgreSQL refuses `SET ROLE` for a role that `\drg` shows without
the option `SET`. If it shows `ADMIN` there, the membership itself is the finding, because the check role can give
itself `SET`: revoke the membership, or let an administrator run the statements after `SET ROLE <role>`.

```sql
-- tables and views that this role can change (leave the output schema out: it is meant to be writable)
SELECT c.oid::regclass AS relation, c.relowner::regrole AS owner
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname !~ '^pg_'
  AND n.nspname NOT IN ('information_schema', 'sxc_out')
  AND (has_any_column_privilege(c.oid, 'INSERT, UPDATE') OR has_table_privilege(c.oid, 'DELETE, TRUNCATE, TRIGGER')
       OR (c.relkind = 'm' AND has_table_privilege(c.oid, 'MAINTAIN'))
       OR pg_has_role(c.relowner, 'USAGE') OR pg_has_role(n.nspowner, 'USAGE'));

-- SECURITY DEFINER functions that this role may call
SELECT p.oid::regprocedure AS function, p.proowner::regrole AS owner, p.provolatile AS volatility
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND has_function_privilege(p.oid, 'EXECUTE') AND has_schema_privilege(n.oid, 'USAGE');
```

Since v0.61.0: the common `--universe ID` option runs this stage for one configured `[universes.<id>]` selection (inherited option overrides applied; `inputs.universe` recorded). It needs a configuration: without one the stage stops with exit code 2 and names the option.
