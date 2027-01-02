# Semantic Checker design

Semantic Checker is a verification harness for an ontology plus semantic layer built on PostgreSQL 17.
It does not try to be another modelling tool. It generates four layers from one configuration file and
checks that they agree with each other and with hand-written "gold" SQL:

| Layer | Technology | Produced by |
|---|---|---|
| Hierarchy closure | PostgreSQL 17 (`WITH RECURSIVE`, `CYCLE`, `MERGE ... RETURNING merge_action()`) | `build` |
| Data rules | SQL violation views + generated SHACL shapes checked with pySHACL | `build`, `reason` |
| Ontology | OWL 2 classes and axioms checked with HermiT (through owlready2) | `reason` |
| Semantic layer | Cube Core data model (YAML) served on 127.0.0.1 | `cube` |

Disagreement between two layers is a defect in one of them; the harness reports which check failed, the
`crosscheck.toml` entry it belongs to and what to correct first. Everything is generated: the agent edits the
configuration, never the generated SQL or YAML. This document is the contract the stages, the command documents and the tests
follow; the configuration keys are in `skills/semantic-crosscheck/references/config.md`.

## 1. Stages and command line

```
python skills/semantic-crosscheck/scripts/sxc.py <stage> [--config PATH] [--universe ID] [--out DIR] [--quiet] [stage options]
python skills/semantic-crosscheck/scripts/sxc.py --version
```

| Stage | Role | Stage options | Writes (under the output directory) |
|---|---|---|---|
| `doctor` | Python, pg8000, the check-role DSN, PostgreSQL >= 17, the check role's privileges, optional components | `--require core,reason,cube` (default `core`) | `doctor/result.json` |
| `demo` | loads the synthetic demo with the loader role | `--variant clean\|dirty` (default `clean`), `--seed N` (default 20261013), `--scale N` (default 1) | `demo/result.json`, `demo/expected.json` |
| `build` | shape violation views and hierarchy closures in the output schema; with `[data_rules]` and `views = true` also the data rule views (section 7, Data rules); with `--clean` it drops them instead (section 5) | `--hierarchy NAME`, `--clean[=views]` | `build/result.json`, `build/build.sql`, `build/shapes.ttl`, `build/fk_review.sql` (only while a shape has `fk_ddl = "review_only"`) |
| `reason` | SHACL against SQL, OWL consistency, OWL against SQL (V5) | `--only shacl,owl` (default both) | `reason/result.json` |
| `cube` | generates the Cube model, serves it, checks gold members and metadata | none | `cube/result.json`, `cube/model/*.yml`, `cube/model.json`, `cube/server.log` |
| `verify` | V1 strict compare, V2 strata sweep, V3 query shapes, V4 mutation tests | `--only v1,v2,v3,v4` (default all), `--gold ID` (repeatable) | `verify/result.json`, `verify/server.log`, `verify/mutants/<operator>__<target>/` (`model/*.yml`, `model.json`, `server.log`) |
| `report` | summary of every stage | `--require-doctor`, `--permitted-assumptions LIST`, `--epistemic-audit`, `--spec-lock FILE` | `report/result.json`, `report.md`, `report.json` |
| `cube-install` | installs the pinned Cube adapter once per user | `--home DIR`, `--native-file PATH`, `--force` | `cube_install/result.json`, `cube_install/npm-ci.log`, `cube_install/smoke.log` |
| `counterexample` | optional synthetic SQL mismatch search and reduction, or BOM metamorphic relations (and, with `--scenario bom_exhaustive`, the exact closure oracle over a bounded-exhaustive enumeration) for one closure SQL | `--reference-sql`, `--candidate-sql`, `--metamorphic-sql`, `--scenario`, `--seed`, `--max-examples`, `--max-shrink-steps`, `--dsn-env`, `--statement-timeout-ms`, `--constraints`, `--replay` | `counterexample/result.json`, `counterexample/fixture.json` |
| `cube-replay` | optional actual original/mutant Cube replay against independent gold SQL on owned synthetic tables | required `--mutation-operator`, `--allow-scratch-schema`, `--seed` (7), `--dsn-env` (`SXC_CUBE_REPLAY_DSN`), `--statement-timeout-ms` (10000), `--replay` | `cube_replay/result.json`, successful bound `cube_replay/fixture.json` |
| `tlp` | optional ternary-logic partition, NoREC predicate-count or 3VL-safe EET expression-equivalence consistency of a synthetic relation | required `--spec FILE`, `--oracle tlp\|norec\|eet`, `--seed` (7), `--max-examples` (64), `--dsn-env` (`SXC_TLP_DSN`), `--statement-timeout-ms` (10000), `--replay`, `--shrink`, `--max-shrink-steps` (200) | `tlp/result.json`, `tlp/fixture.json` |
| `shacl-corpus` | optional actual pySHACL and Apache Jena comparison against independent expected nonrecursive reports, or (since 0.9.0) against the pinned W3C SHACL core suite's expected reports inside the sxc profile | `--jena-home` (`SXC_JENA_HOME`), `--timeout-ms` (30000 per case and engine), `--w3c-suite [DIR]` (bare: `SXC_W3C_SHACL_SUITE`), `--allow-unpinned-suite` | `shacl_corpus/result.json` |
| `expect` | optional literal expected rows of `[[gold.expect]]` against the gold SQL and Cube on a dedicated fixture database | required `--allow-fixture-database`, `--dsn-env` (`SXC_EXPECT_DSN`) | `expect/result.json`, `expect/build/`, `expect/cube/`, `expect/server.log` |
| `data-rules` | since 0.22.0, optional: the typed rules of the `[data_rules]` rule file, each evaluated twice on one read-only snapshot (compiled PostgreSQL and an independent Python evaluation), their authored examples, and the lookup views build created (section 7, Data rules) | `--rule ID` (repeatable) | `data_rules/result.json`, `data_rules/rules.sql` |
| `contracts` | since 0.52.0, optional diagnostic: specification-lock snapshot, drift check and controlled gold-path move | `--snapshot FILE [--force]`, `--check FILE`, `--move FILE --gold-id ID --to-sql PATH` | `contracts/result.json` |
| `self-audit` | since 0.52.0 (extended in 0.55.0, 0.57.0, 0.60.0), optional diagnostic: offline negative-control falsification, AST assert check, SQL anti-cheat, seam check, SHACL static preflight, generational revisit diff, and control-balance / representation-provenance / query-provenance audits | `--falsify`, `--forbid-optimize`, `--sql-anti-cheat`, `--allowlist FILE`, `--allowlist-sha256 HEX`, `--seam-check`, `--shacl-preflight`, `--revisit-before FILE`, `--revisit-after FILE`, `--fail-on-regression`, `--fail-on-coverage-loss`, `--control-balance FILE`, `--representation-audit FILE`, `--query-provenance FILE` | `self_audit/result.json` |

This table holds the pipeline and the optional stages that this document describes. [The reference](reference/cli.md) has
a row for every stage, in the three groups of `sxc.py --help`.

Common options:

- `--config PATH` names the operational configuration. When supplied to an operational stage, the file must
  exist, `doctor` and `cube-install` included: `--config <name>: no such file (check the path; nothing was run)`,
  exit 2. Without it, operational stages use `./crosscheck.toml`; `doctor` and `cube-install` may run without
  one, and other operational stages stop with exit 2 (`no crosscheck.toml in the current directory: pass
  --config PATH`). The sixteen stages that work on their own inputs (`boundary-schema`, `counterexample`,
  `cube-replay`, `error-report`, `knowledge-evolution`, `mapping-evidence`, `morph-kgc`, `oracle-ledger`,
  `pgvector-defaults`, `plan-compare`, `shacl-corpus`, `shacl-repair`, `shacl12-profile`, `sql-structure`, `sssom`,
  `tlp`) reject `--config` with exit 2 and never load a configuration from the working directory. `expect` needs
  the operational configuration like `build`, but connects only to its fixture database.
- `--universe ID` runs a stage for one `[universes.<id>]` table of the configuration. Without a configuration, and in
  every stage that does not apply it (the sixteen above, `change-audit`, `check-model`, `measure-oracle`, `okf`, `semantic-preflight`), it
  is a usage error (exit 2); it was ignored there before.
- `--out DIR` is the output directory. Default: `.sxc` next to the configuration, or `./.sxc` in the current
  directory when there is no configuration (`doctor` and `cube-install` without `--config`, or a standalone
  synthetic stage). `sxc.py` makes a relative path absolute before a stage uses it, so `--out ../x` is the same folder in
  every stage. The stages that write the log of Cube there (`cube`, `verify`, `expect`) and `report` refuse a path that
  leads through a symbolic link or a junction with exit 2, and the message names `--out`. A stage replaces the files that
  the table names for it, whoever wrote them, with two exceptions since v0.67.0: `cube/model/*.yml` and
  `build/fk_review.sql` are replaced or deleted only when an earlier run wrote them (section 5).
- `--quiet` prints only the summary line.

A run goes through these steps:

1. `sxc.py` refuses Python older than 3.11 before importing anything: exit 3 with `Semantic Checker needs
   Python 3.11 or newer (this is X.Y)` on stderr. doctor's own `python` check can therefore only be seen on 3.11
   or newer.
2. The configuration path is resolved as above and the output directory is created. A directory created here
   gets a `.gitignore` containing `*` (results, generated files and logs belong to the local run); an existing
   directory is left alone.
3. The stage's previous `<stage>/result.json` is deleted, so an interrupted or killed run cannot leave an earlier
   verdict behind for `report`.
4. An operational configuration, when present, is loaded and validated (exit 2 on any malformed entry,
   see config.md).
5. The stage module runs: `run(cfg, args, out: Path) -> Result` (`cfg` is `None` for standalone synthetic
   stages, and for `doctor` and `cube-install` without a configuration). `sxc.py` writes the result atomically
   (`result.json.part`, then a rename) and prints the summary.

When the stage cannot produce its own checks, the result holds a single `stage` check with status `error`:
`message` for a `StageError` (exit 2 or 3; `build` adds `reason=unmarked_objects` and the `statements` that remove
objects it did not make, `cube` adds `reason=other_files` and the number of `files` in `cube/model` that the tool did
not write), `reason=interrupted` for Ctrl-C (exit 1), or `exception` (the type)
and `sqlstate` for an unexpected exception (exit 1). An unexpected exception prints only its type and location on
stderr; `SXC_DEBUG=1` prints the full traceback for local debugging (its messages can quote row values).
The optional diagnostics hold a fixed `reason` instead of the message, because an error text can quote what was typed or
what a file holds. Beside it stand the names of the place, never a value: `option`, `table` or `variable`, or the entry of
`crosscheck.toml` as `config_ref`. The `next:` line says what to do there; it repeats an error text only when that text
stands word for word in the engine's code (`stops.py`). Since 0.68.0 a refusal of the second configuration (`impact
--config-new`, `report --blast-radius`) names the option, the file without its folder and the key. It leaves out every value of
the file, and every name that is no plain identifier or is too long (`config.load_other`).

A connection to the database that ends while the stage runs is such a stop in every stage since 0.68.0 (`stops.run()`):
exit 3, `reason=connection_lost` beside a `message` with the variable of the connection, and the check of the server as
the next step; the optional diagnostics keep their fixed reason and name the variable. The stop also replaces the checks
of a stage that caught the error and went on, since they say nothing about the data. A connection that ends after the last
answer is no such stop, unless closing it raises an error that the stage lets through (`grain`, `plan-compare` and
`cube-replay` make a cleanup check of it). Neither is one that ends in a reading of the source data before or after the
stage: that gives a NOT PROVEN line. An error with a SQLSTATE is an answer of the server and is told as before.

Console output: one summary line `[sxc <stage>] <STATUS>  checks: N pass, N fail, N error, N not_run  -> <path of
result.json>` (every stage names the path, and only when it wrote the file), then, unless `--quiet`, every check that did
not pass with its `config_ref` and a short detail, a `WARN` line for every passed check of a rule with
`severity = "warning"` that rows violate (`violations` above 0) and, since 0.68.0, for every `cube:filter_spelling:*`, every
`lookup:*` whose key finds nothing for some rows and
(from `doctor` and `build`) for every hierarchy that `verify` will not be able to re-calculate, every `NOT PROVEN` line, the
`NOTE` lines of
`build` (what it replaced or deleted, and how many source tables its views hold in place) and a `next:` line.
`cube-install` prints its progress on stderr, and so does `verify`, with one line before each mutant of V4
(`V4 12/47 measure_agg_to_max:on_hand`); `--quiet` turns both off. A character that the encoding of a pipe lacks is
printed as its code (`\u0141`), so the letters of a path never stop a stage.

Exit codes:

| Code | Meaning | Typical causes |
|---|---|---|
| 0 | the stage status is `pass` | every check passed |
| 1 | a check failed, errored or did not run | a `fail`, `error` or `not_run` check; a run narrowed by `--only`, `--gold`, `--hierarchy` or `--rule`; `build --clean`; `report` with a missing or stale required stage; Ctrl-C; an unexpected exception |
| 2 | configuration or usage error | a malformed `crosscheck.toml` entry, an explicit `--config` that does not exist, no `./crosscheck.toml` for a stage that needs one, an unknown `--require`, `--only`, `--gold`, `--rule` or `verify.mutation_operators` value, an empty `verify.mutation_operators` list, `data-rules` without a `[data_rules]` table, an invalid data rule file or a data rule whose constants or example values do not suit the column types, `--scale` below 1, a missing prerequisite result (`run sxc.py <stage> first`), `build/shapes.ttl` older than the shapes in the configuration, a configured table or column that does not exist, a measure whose aggregate or join PostgreSQL does not have for the types of its columns (since v0.67.0, asked with `EXPLAIN` before build changes anything), a filter value that the type of its column does not take (since 0.68.0, asked in the same way), demo tables with other columns than the demo defines, a `--native-file` that does not exist, a `--home` directory that is neither empty nor an adapter install, `expect` with cases but without `--allow-fixture-database`, with a `--dsn-env` that is not a variable name, or with a fixture DSN that equals, or names the same host, port and database as, an operational DSN variable set in this environment (another name for the same server is not detected) |
| 3 | environment missing | a DSN variable that is not set or holds a malformed DSN, an unsupported `sslmode` or DSN parameter, an unreadable `sslrootcert`, a failed connection, a connection that is lost while the stage runs (since 0.68.0), PostgreSQL older than 17, pg8000 or the reason packages missing, Java missing (`reason`), Node.js missing or older than 22, the Cube adapter missing, incomplete or stale, Cube not starting, the check role unable to read a source table or to create in the output schema (`build`), an unsupported platform or a glibc too old (`cube-install`), Python older than 3.11 |

`doctor` reports a missing DSN, a failed connection and an old server as failing checks (exit 1) instead of
exit 3, so one run lists everything to fix. A connection that is lost while it reads the database ends it with exit 3.

## 2. Result contract (`result.py`)

- `Result(stage)`; `res.add(check_id, status, config_ref, **detail)` with status `pass|fail|error|not_run`.
- Stage status is fail-closed: any `error` > any `fail` > any `not_run` > all `pass`; no checks = `not_run`.
- `not_run` means the check could not run or was deliberately left out (a gated closure, a narrowed run, a
  missing prerequisite). It is never a pass: a stage with a `not_run` check and no failures has status `not_run`
  and exits 1.
- `detail` holds counts, ids of configuration entries and small enums only. **Never row values** (no keys,
  names, quantities from the database), never DSNs or secrets, never local paths. Messages of database errors
  are not stored (they can quote values); the SQLSTATE is. Install hints are stored with the placeholders
  `<python>` and `<plugin>`, which `sxc.py` expands only when it prints, so result files stay path-free (a `--home`
  directory the user typed is repeated as typed) and a printed command runs from any directory. It runs as it stands in
  cmd, PowerShell and Git Bash; only an interpreter whose path needs quotes is started through `cmd /c call`, which works
  in cmd and PowerShell. PowerShell drops these quotes when the path has no blank, and `call` changes `^` and `%NAME%`
  inside them. Where that would break the path of the interpreter or of the plugin (`&`, `(`, `)`, `;`, `,`, `=`, `^`,
  `%NAME%`), the command is the one of PowerShell, `& "<path>"`, and the line below it says that cmd takes it without
  this `&`. A `$` in the path in PowerShell and `%NAME%` in cmd remain for the user to correct.
- `res.not_proven` lists what the run could not prove (an empty or sampled stratum, an equivalent mutant, a shape compared
  only in SQL, a vacuous defined class, a SHACL or closure comparison of two empty sets, a pair test that compared
  no key, a sampled or chunked pair test, a join path additivity does not apply to, a component that is not
  installed). It does not change the status; `report` shows every line. Since v0.68.0 every run of an optional stage
  that reaches a verdict has a line that says what a pass of this stage does not show, except a `guardrail` receipt
  that fails: it proves nothing (`tests/test_optional_passes.py`). A passing check that compared empty sets
  on both sides says so with `empty = true` in its detail: `v1:<gold>` (whose detail holds `empty` whenever the
  comparison ran) and, since 0.25.0, `shacl:<id>`, `shacl:pair:<id>`, `v5:closure:<h>`, `v5:defined:<name>` and
  `v3:pair:<member>+<member>` (which hold the key only when it is true). On a pair test the flag means that no key
  of the together answer was compared by value; its alone answers may still hold keys (`alone_only_keys`).
- Since 0.23.0 a verify result also has a top-level `evidence` object (section 8, "Evidence kinds"). It is not a
  field of `Result`: `Result.to_dict` adds it only when a stage set it, and only verify does, so no other stage's
  result changes. It holds counts, check ids, gold ids, Cube member names, facet ids and small enums, never SQL text
  or row values.
- Since 0.67.0 the results of build, reason, cube and verify also have a top-level `origin` object: the database, the
  source data and the generated tables, views and files the stage worked on (section 8, "What a result belongs to").
  It holds counts, names of configuration entries, names of generated objects and files, small enums and SHA-256
  digests, never identifiers of the server, row values or relation names that only gold SQL holds.
- `res.next_safe_action` is one sentence the agent can follow.
- `started_at` and `finished_at` are local times with UTC offset at one-second resolution; `report` uses them
  to find stale results.
- Prior stage results: `load_result(out, stage)`, `check_status(out, stage, check_id)` and
  `require_stage(out, stage)`, which raises exit 2 with `run sxc.py <stage> first (no <stage>/result.json in
  the output directory)`. `discard(out, stage)` removes a result before its stage runs again; `Result.write`
  replaces `result.json` atomically.

## 3. Security model

- **Two database roles.** The **loader** (`SXC_PG_OWNER_DSN`, named by `source.owner_dsn_env`) is used only by
  `demo`. The **check role** (`SXC_PG_DSN`, named by `source.dsn_env`) reads the source tables and owns the
  output schema (`source.output_schema`), where all generated tables and views live. `docs/setup-roles.sql`
  creates both with psql as a superuser.
- **doctor checks the check role's privileges** with a configuration: `privileges:select:<entity>` (USAGE on the
  schema, SELECT on the table), `privileges:no_write:<entity>` (no INSERT or UPDATE on any column, no DELETE,
  TRUNCATE or TRIGGER; not the owner of the table or of its schema, nor a member of either owner's role; no
  CREATE on the schema), `privileges:temporary` (temporary tables for the closure) and `output_schema`. Only `build`
  needs the last two, for shapes, hierarchies and data rule views. Since v0.68.0 they pass without the right when the
  configuration has none of these (detail `needed` false), and one `not_proven` line says so.
  Since v0.67.0 the `no_write` checks also follow the ways that lead to a table from elsewhere
  (`write_access.py`, catalogs only):
  - roles that the session can switch to (`SET ROLE`, also where the membership does not inherit) or give itself
    (`ADMIN OPTION`), over any number of steps; a role whose privileges are only inherited does not hand its own
    `SET` on, but its `ADMIN OPTION` counts. The start is the session's current role and its login role
    (`ALTER ROLE ... SET role` makes them differ);
  - partitions, inheritance children, the parents above them, and the tables under a view;
  - MAINTAIN (PostgreSQL 17, also through `pg_maintain`) on a materialized view: REFRESH changes its rows. On a
    table it changes none, so there it does not count;
  - SECURITY DEFINER functions outside `pg_catalog` and `information_schema` that such a role may call and whose
    owner may change one of these tables. A function fails the check when it can be called directly, is VOLATILE
    and its text has a statement that writes or that is put together at run time (`EXECUTE`, `DO`), or when it is
    written in another language than SQL or PL/pgSQL. `write_access.writes` reads the text with the tokens of
    `origin`, so words in comments, strings and quoted names do not count; which table a statement writes to is not
    looked up, therefore the remedy says "may write". The others (no such statement, STABLE or
    IMMUTABLE, run only as a trigger, part of an extension) are counted in a `not_proven` line: a function that
    they call may still write;
  - what stands above grants: superuser, CREATEROLE, owner of the database, and the predefined roles
    `pg_execute_server_program` and `pg_write_server_files`;
  - tables that no entity names and only gold SQL reads (`privileges:no_write_gold:<gold>`): the server prepares
    the query and never runs it, and the locks that preparing takes name every table and view it refers to. The same
    for tables that only the `sql_violation` of a shape reads (`privileges:no_write_shape:<shape>`).

  A pass therefore means that none of these ways was found, not that there is none: one `not_proven` line names
  what no catalog query decides (other views, rules, triggers, foreign keys with CASCADE or SET NULL and foreign
  servers through which a write could reach a source table, what functions do inside, MAINTAIN and REFERENCES, which
  change no rows of a table). Details carry counts, never the name of a role, a function or a table that the
  configuration does not name.
- **Transactions.** `doctor`, `reason`, the catalog reads of `cube` and every read of `verify` (gold SQL,
  sampling, witnesses, V3 SQL) run in `READ ONLY` transactions with `source.statement_timeout_ms`
  (`db.read_only`). The SQL reads inside one check share one snapshot: where a check combines the results of
  several statements, they run in one `REPEATABLE READ` transaction (the key count and the key sample of a V3
  pair test, and the catalog reads the `cube` stage builds the model from, through
  `db.read_only(..., isolation="repeatable read")`; the row exports of `reason` and the counterexample
  comparisons set the same level inside their transaction). A read of one statement (gold SQL, a witness, a
  strata sample, a V3 total) keeps the default `READ COMMITTED`, under which that statement sees one snapshot.
  Catalog lookups such as `to_regclass` are not frozen by either level. No transaction stays open while Cube
  answers, and no snapshot is exported to another session: Cube's sessions, the stages, and the SQL reads
  before and after a Cube query share no snapshot, so a run relies on stable data or on the
  `source.data_revision_sql_file` contract (section 8). Since 0.67.0 each data stage compares the source data at its
  start and its end and says when it changed (section 8, "What a result belongs to"). `build` reads the source tables
  inside its write transactions (it counts the shape views and copies the edges into temporary tables there) and
  relies on the check role's privileges; it writes only to the output schema and to temporary tables. Each build transaction
  first takes `pg_advisory_xact_lock(hashtext('semantic-crosscheck build <output_schema>'))`, so two builds of
  one output schema wait for each other. `demo` writes with the loader role under its own advisory lock, in one
  transaction with a 10-minute statement timeout. `data-rules` runs every gate, rule, lookup and export statement of
  a run in one `READ ONLY REPEATABLE READ` transaction (`db.read_only(..., isolation="repeatable read")`), so both
  of its evaluations see one snapshot, then its authored examples in a second `READ ONLY` transaction that reads no
  table; it writes nothing. With `[data_rules]` and `views = true`, `build` creates the data rule views in one more
  write transaction of its own, after the shape views and before the closures, under the same advisory lock.
- **Cube sessions are read-only and bounded.** Cube connects with the check role (or `[cube].dsn_env`), with
  `PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=<cube.query_timeout_s * 1000>'` and
  `CUBEJS_DB_QUERY_TIMEOUT=<cube.query_timeout_s>`. Cube's Postgres driver sets `statement_timeout` from the
  latter on every connection (its default is 10 minutes, and it is also the queue's execution timeout), so a
  query the client gave up on stops in PostgreSQL as well.
- **The Cube child's environment** starts from an explicit allowlist of OS and locale variables
  (`cube_run.INHERITED_ENV_ALLOWLIST`: `PATH`, `PATHEXT`, `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `TEMP`, `TMP`,
  `TMPDIR`, `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `HOMEDRIVE`, `HOMEPATH`, `LANG`, `LC_ALL`,
  `LC_CTYPE`, `TZ`), minus any configured DSN variable name and any value containing `postgres://` or
  `postgresql://`; plus the connection parsed from the Cube DSN, a random per-run API secret, development mode
  and telemetry off, `CUBEJS_LOG_LEVEL=error`, `CUBEJS_TESSERACT_SQL_PLANNER=true`,
  `CUBEJS_TRANSPILATION_WORKER_THREADS_COUNT=1`, TLS settings from the DSN's `sslmode`, `SXC_PORT`, `SXC_MODEL_DIR`
  and, only when it is `1`, `SXC_CUBE_DEBUG`. `node` is looked up on `PATH` only.
- **Cube compiles the model on one thread** (`cube_run.THREADS_ENV`). By itself Cube 1.8.47 starts a worker thread for
  each model file, up to the number of logical processors less one, and each of them loads the whole transpiler. On a
  computer with 32 logical processors one Cube process took 1,460 MB with 14 model files, 2,905 MB with 31 and 3,474 MB
  with 300; with one thread it took 270, 277 and 481 MB. The first answer came after 7 to 11 s instead of 11 to 19 s. The
  threads and the single one run the same code, so the model is the same.
- **The Cube SQL planner is pinned and recorded.** Cube 1.8.47 picks its SQL planner from
  `CUBEJS_TESSERACT_SQL_PLANNER` (default `true`, the Tesseract planner; `false` selects the legacy planner, which
  Cube warns it will remove). The runner sets `true` itself (`cube_run.PLANNER_ENV`), so neither Cube's implicit
  default nor an inherited value (excluded because `CUBEJS_*` is outside `INHERITED_ENV_ALLOWLIST`) decides which planner serves a
  result. The legacy-planner SQL injection GHSA-cfx6-94gc-h774 affected Cube 1.7.x and earlier, not the pinned
  1.8.47; pinning the planner keeps a later Cube move from silently changing it. `serve` records the Cube version
  and the planner the child was started with (`cube_run.runtime_facts`: `cube_version`, `sql_planner`), the cube
  stage writes both into the `cube:meta` detail and `report` treats a cube result that recorded another version or
  planner, or neither, as stale (section 8). The value is the one the runner passes, not one read back from Cube;
  it lives in `cube_run.py`, which the engine fingerprint hashes.
- **The adapter listens on 127.0.0.1 only** and requires an HS256 JWT signed with the per-run secret. The client
  talks to it through an opener without proxies, so `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and the system
  proxy settings never see the JWT or filter values, and no `NO_PROXY` entry is needed. `cube-install` downloads
  still honour proxy settings (their content is hash-pinned).
- **Adapter logs are redacted.** `server.js` drops request logs (they contain filter values) and writes each
  error as one line, `SXC_CUBE_ERROR <event>: <class> [code] (category)`: no message text at all, because
  PostgreSQL quotes values in a style that depends on its message language ('x', »x«, « x »). The code is the
  SQLSTATE when Cube passes one (wrapped query errors usually carry none); the category is `timeout` or `model`, and only model compile errors keep their text
  (they quote the generated model, never rows). Startup, uncaught and
  unhandled errors use the prefix `SXC_ERROR`. Console output of the Cube packages is replaced by one
  `SXC_CONSOLE` notice. `SXC_CUBE_DEBUG=1` adds `SXC_DEBUG` lines with the full text and lets console output
  through; such a log can hold row values and must stay local. Results and startup error messages never include
  `SXC_DEBUG` lines.
- **Credentials only in the environment.** `source.dsn_env`, `source.owner_dsn_env` and `cube.dsn_env` hold the
  NAME of a variable (`[A-Za-z_][A-Za-z0-9_]*`); a value that looks like a DSN is refused without being echoed.
  A key named `dsn` or containing `password` is refused in `[source]` and `[cube]`. A malformed DSN is refused
  before anything prints it (exit 3, naming the variable only); messages show a DSN as
  `postgresql://user@host:port/database` at most.
- **TLS** follows the DSN's `sslmode` (section 3.1).
- **Supply chain.** The Cube adapter is installed with `npm ci --ignore-scripts` from a committed lockfile; the
  native module is downloaded over https (redirects must stay on https) from the Cube GitHub release and
  accepted only if its size and SHA-256 match `native-sha256.json`; only the regular file `native/index.node`
  is extracted. On Linux the glibc version is checked first (2.34 for x64, 2.30 for arm64). `installed.json`
  records the hashes of `server.js`, `package.json` and `package-lock.json`, so an install made from other
  adapter files counts as stale.
- **Programs** (`node`, `npm`, `java`) are looked up on `PATH` only (`procutil.which`), never in the current
  directory.
- **Generated SQL** uses validated identifiers (`ident.py`) and bound parameters; `sql_violation` predicates and
  gold SQL files are trusted code from the configuration and are labelled as such in reports. Data rules are
  compiled from a closed rule language without SQL text: `data-rules` binds their constants as parameters
  (`CAST(:pN AS type)`; the compiler never writes `::`), and the rule view definitions build creates and records in
  `build.sql` carry them as escaped `E'...'` literals from the validated rule file.

### 3.1 TLS

| `sslmode` in the DSN (or `PGSSLMODE`) | Python stages (pg8000) | Cube child |
|---|---|---|
| `disable` | no TLS | `CUBEJS_DB_SSL=false` |
| absent | TLS when the server offers it, unverified | `CUBEJS_DB_SSL=false` (no TLS) |
| `allow`, `prefer` | TLS when the server offers it, unverified | refused with exit 3 (Cube cannot negotiate opportunistic TLS and will not silently downgrade to plaintext) |
| `require` | TLS required, unverified | `CUBEJS_DB_SSL=true`, `CUBEJS_DB_SSL_REJECT_UNAUTHORIZED=false` |
| `verify-ca` | certificate checked against `sslrootcert` / `PGSSLROOTCERT` (or the system store when absent or `system`), no host name check | `CUBEJS_DB_SSL=true`, `CUBEJS_DB_SSL_REJECT_UNAUTHORIZED=true`, `CUBEJS_DB_SSL_CA=<absolute sslrootcert>`; Node.js then also checks the host name |
| `verify-full` | certificate and host name checked | as `verify-ca` |

DSN query parameter keys are matched case-insensitively. Since v0.67.0 every name that libpq 17 or 18 knows is in one
of three groups in `db.py`: `HONOURED` (`sslmode`, `sslrootcert`, `application_name`, `connect_timeout`, `options`;
given twice they are refused with exit 3), `WITHOUT_EFFECT` (TCP tuning, GSSAPI names, the client encoding: accepted,
because they change no answer) and `REFUSED` (exit 3, with what to do instead); any other name is refused as unknown.
A known name is refused before an unknown one, because an `&` that somebody forgot to encode in a password makes the
rest of the password look like a name. The Cube child gets `application_name` as `PGAPPNAME` and `options` in front of
the runner's own `PGOPTIONS`, of which the last value of a setting wins. Another `sslmode` value is exit 3 (`<VAR>:
sslmode must be one of disable, allow, prefer, require, verify-ca, verify-full`); an `sslrootcert` that cannot be
loaded as a PEM file is exit 3; a relative `sslrootcert` (or `PGSSLROOTCERT`) is resolved against the current
directory. The `PG*` environment variables in `UNSUPPORTED_PG_ENV` (client certificates, revocation lists, protocol
and authentication requirements) are refused with exit 3 as well.

Messages name the variable and the parameter, never a value, and a DSN appears only as `redact` writes it: user, host,
port and database, the user and the database name only up to the first character that such names hardly ever have. A
password behind an encoded colon (`user%3Apassword@host`) is cut off that way (`user...`). With an encoded `@` as well
(`user%3Apassword%40host`) the password is a part of the host, so a host with an ASCII character that no host name has
is a malformed DSN and is never looked up. `NoPassword` is the cause of the error when the server asks for a password
and none is configured (pg8000 itself raises an AttributeError for SCRAM).

## 4. Shared modules (stable contracts)

| Module | Contract |
|---|---|
| `ident` | `check`, `quote`, `qualified('schema.table')`, `split`, `CUBE_SPECIAL` (backslash and braces, which no text in a generated Cube model may have; `config` refuses filter values with them) |
| `canon` | `canon(v, kind=None)`: strict canonical form; `kind` is one of `KINDS = ('string', 'number', 'time', 'boolean')`, `None` compares untyped; `same(a, b, kind=None, decimals=None)`; `within(a, b, decimals)` (two canonical values, equal or two numbers at most `half_unit(decimals)`, half a unit and a millionth of one, apart); `key(v)`: text exactly, other values untyped (RDF IRIs and key sets) |
| `config` | `load(path) -> Config` (dataclasses; see the module); `cfg.hierarchy(name='')`, `cfg.entity(name, ref)`, `cfg.cube_dsn_env()`; of a `Measure`: `dated`, `parts` (the `Part(role, factor, measure)` of a `combine` or `ratio`), `sources` (the measures over a table behind it) |
| `db` | `connect(env_name, require_pg17=True)` (doctor passes `False`), `parse_dsn`, `redact`, `rows(conn, sql, **params) -> list[dict]`, `scalar`, `read_only(conn, ms, isolation=None)` (`None` or `"repeatable read"`), `write_tx(conn, ms)`, `server_version_num` |
| `procutil` | `which(name)`: absolute path of a program on `PATH`, never the current directory |
| `fixture_relations` | `relations(sql) -> [(schema, table), ...] \| None`: the relations of one query that none of its WITH items covers, read from the text with PostgreSQL's rules (`None`: not one readable SELECT); `refuse(option, path, sql, tables)` raises `OutsideFixture` (exit 2) unless the query reads only `tables` and has no parameter |
| `naming` | every generated name: closure/cycles tables, shape views, cube and member names, RDF IRIs, OWL property names |
| `marks` | the comment that build puts on every table and view it creates: `planned(cfg, kind, name, *definition)`, `check(conn, cfg, objects)` (raises `ForeignObjects`, exit 2, for objects without it), `in_schema(conn, cfg)`, `kind_of(cfg, obj)`, `dependencies(conn, cfg)` |
| `write_access` | what doctor's `no_write` checks follow: `role_attributes(conn, version)`, `to_tables(conn, version, {key: OIDs}) -> {key: Access}`, `gold_tables(conn, cfg) -> (OIDs per gold query, SQLSTATE per query that cannot be prepared)`, `shape_tables(conn, cfg)` (the same per `sql_violation`), `writes(body)`, `findings(attributes, access)`, `hint(place, found)` |
| `closure` | `build(conn, cfg, h) -> (checks, sql_log)` inside the caller's transaction, which holds the output schema's build lock; the temporary tables are always written as `pg_temp.<name>` |
| `closure_oracle` | `run(conn, cfg, h, *, limits=None) -> (status, detail)`: the independent re-calculation of section 7; `Limits`, `limits_of(cfg)`, `KEYS` (limit to key of `[verify]`), `key_types(conn, table, h)`, `common_type(ends)`, `expected_quantities(edges)` |
| `closure_limits` | whether verify can re-calculate a closure, said before verify runs: `ahead(conn, cfg, hierarchies, built) -> (WARN texts, step)` for doctor (`built=False`) and build, `next_steps(conn, cfg, {check id: (h, detail)})` for verify, `count(conn, cfg, h, built)`, `enough(key, counted)` |
| `cube_gen` | `generate(cfg, conn) -> (model, notes)`, `members(model)`, `to_yaml`, `write_model(model, dir)`, `other_files(dir, recorded)`, `load_model(out)`, `where_sql(measure)`, `source(cfg, m)` (the rows of a measure as a FROM item, with the lookups that it reads) and `ref(column)` (a column in them), `joins(cfg, entity, columns)`, `measure_cube(cfg, m, cols)`, `composed_cube(cfg, m, types)` (`combine` and `ratio`), `node_relationship(m)`, `columns(conn, table)` |
| `measure_checks` | `run(cfg, res)`: what `cube` adds about the column types and the source rows behind the measures (`cube:filter_spelling:*`, and the not_proven lines `FLOAT_NOTE`, `UTC_NOTE`, `SPELLING_NOTE`), `spelling_sql(cfg, m, types)` |
| `periods` | one reading of periods and clocks for `verify`, `expect` and `check-model`: `GRANULARITIES`, `split(member) -> (cube.member, granularity)`, `members(map)`, `zone(name)`, `local(value, tz)`, `server_clock(conn, values, tz)`, `period_start(value, granularity, tz, clock=None)` |
| `cube_run` | `cube_home()` (absolute), `install_state(home) -> 'ok'\|'missing'\|'incomplete'\|'stale'`, `installed(home)`, `adapter_hashes()`, `serve(cfg, run_dir, log_path) -> CubeClient` (context manager; `client.runtime` is `runtime_facts` of the started child), `runtime_facts(version, env=None) -> {'cube_version', 'sql_planner'}`, `sql_planner(env) -> 'tesseract'\|'legacy'\|'unknown'`, `PLANNER_ENV`, `ADAPTER_DIR`, `MIN_NODE` |
| `cube_client` | `CubeClient.load(query) -> list[dict]` (polls "Continue wait", explicit limit 50,000, never `renewQuery`, no proxies; accepts only Cube's load envelope, a JSON object whose `data` is a list of row objects, and raises `CubeResponseError`, a `CubeError`, for any other HTTP 2xx answer without an `error` member instead of returning no rows), `meta()` |
| `compare` | `run_binding(conn, client, cfg, gold, params, cache=None, types=None)`, `cube_rows(client, gold, params)` (a row without every mapped member raises `MissingMember`, a `CubeResponseError`), `compare_rows(gold, g_rows, c_rows, types=None)`, `read_times(cfg, gold, rows, conn=None)` (periods and local times of gold or expected rows in the form that Cube gives them), `decimals_lines(gold)`, `member_kinds(model)`, `gold_kinds(gold, kinds)`, `error_detail(e)` (`cube`: `timeout`, `row_limit`, `invalid_response`, `query_error`) |
| `sweep` | `bindings(conn, cfg, gold)`, `strata_names(gold)`, `md5_order(column)` |
| `shape_q` | `tests(cfg, model)`, `run_test(..., budget=None, witness=None)` (the baseline V3 run passes `verify.pair_key_budget` and, with `verify.existence_witness`, a `PairWitness` of each pair test), `pair_keys(conn, cfg, test, budget=None, witness=None)`, `PairWitness(conn, cfg, test)` (`result(pair_status)`), `witness_id(test)`, `witness_note()`, `sampled(test)`, `d95_keys(sampled, total)`, `sample_note(detail)`, `chunk_note(detail)`, `compared_no_key(detail)`, `empty_note()`, `PAIR_KEY_CAP = 2000` (defined in `config`), `join_path(cubes, measure_cube, dim_cube)`, `additive_path(steps)`, `null_group_sql(cfg, test)`, `measure_total_sql(cfg, m, types=None)`, `same_quotient(a, b)`, `QUOTIENT_LIMIT`, `not_applicable(cfg, model)` |
| `mutate` | `OPERATORS`, `KIND_OPERATORS`, `CLOSURE_OPERATORS`, `OUTCOMES`, `selected(cfg)`, `left_out(cfg)`, `column_note(cfg)`, `run_mutants(cfg, out, conn, model, suite, closure=None, sampled_items=())`, `verdict(status, item)`, `closure_status(cfg, out)` |
| `demo` | `build(dirty, seed, scale) -> {"parts","edges","orders","stock","malformed","expected"}`, `load(conn, data)`, `reference(expected, variant, seed, scale)`, `TABLES`, `TableMismatch` |
| `cube_replay` | `run(None, args, out) -> Result('cube_replay')`: actual model generation, named mutation, original/gold agreement and mutant/gold disagreement on owned synthetic schemas; hash-bound replay and scoped cleanup |
| `tlp` | `run(None, args, out) -> Result('tlp')`: strict versioned trusted spec, bounded synthetic fixtures, materialized predicate partitions, exact multiset/aggregate comparisons and hash-bound replay |
| `expect` | `run(cfg, args, out) -> Result('expect')`; `fixture_env(cfg, args)` (the guards before any connection) and `operational_variables(cfg) -> (compared, unset)`, `fixture_config(cfg, env)`, `compared_columns(gold, case)`, `judge(gold, case, gold_rows, cube_rows, types)`, `run_case(conn, client, cfg, gold, case, types)`, `fixture_relations(cfg, hierarchies)`, `fixture_digest(conn, cfg, hierarchies=()) -> {fixture_sha256, tables_sha256, rows}`, `share_locks(env, cfg, relations)` (context manager yielding whether the SHARE locks were taken) |
| `shacl_corpus` | `run(None, args, out) -> Result('shacl_corpus')`: fixed independent expected reports compared with actual pySHACL and Jena; bounded output/deadlines and owned process-tree cleanup. Since 0.9.0, `load_w3c_suite(root)` reads W3C core manifests (bounded, inside the suite, digested) and classifies each entry against the profile; `run_w3c` runs both engines on in-profile cases |

## 5. Generated objects (names from `naming.py`)

PostgreSQL, in the output schema (since 0.68.0 a configuration without shapes, hierarchies and data rule views neither
needs nor creates that schema, see `marks.made_by_build`):
- `<h>_closure(ancestor, descendant, min_depth, max_depth, path_count, qty)`: one row per pair; `qty` is the
  sum over all paths of the product of the edge quantities; edges are (parent, child) pairs with the summed
  quantity of their lines. Built level by level (no path enumeration); applied with MERGE. Sums leave out what is
  empty: a line without a quantity adds nothing to its edge, a path over an edge without any quantity adds nothing
  to `qty`, and `qty` is NULL only where no path has all its quantities. `closure:<h>` counts those lines
  (`null_quantity_lines`), and a closure built over any of them has a NOT PROVEN line that names the table and the
  column. A hierarchy without a `quantity` key (since 0.68.0) counts every line as 1: `qty` is then the number of ways
  from the ancestor to the descendant, each repeated line being a way of its own, while `path_count` counts the paths
  over (parent, child) pairs as before.
- `<h>_cycles(start, length, path)`: example cycles (only when cycles exist).
- `v_shape_<id>`: key columns of the target rows violating shape `<id>`.
- Only with `[data_rules]` and `views = true` (names from `data_rules.view_name()` and `data_rules.SUBJECTS_VIEW`,
  not from `naming.py`, which is unchanged):
  - `v_rule_<id>`: the output columns of data rule `<id>` plus `ord bigint`, the row number in canonical order
    (`row_number() OVER (ORDER BY` each output column, text with `COLLATE "C"`, `NULLS FIRST)`);
  - `v_rules_subjects(subject, severity, severity_rank, rule_count, rules, ord)`: one row per non-NULL subject value
    over the rules that name a subject, with the worst severity (`violation` rank 0, `warning` rank 1), the number of
    rules and their ids as `text[]` in configuration order; `ord` orders by severity rank, then subject.

  Each carries the comment `semantic-crosscheck data rule view: rule <id>, rows are cross-checked only by sxc.py
  data-rules` (`subjects` in place of the rule for `v_rules_subjects`; without that part until v0.66).
  A rule id whose `v_rule_<id>` would equal a name `naming.py` generates is refused (exit 2); `v_rules_` has `s` at
  index 6, where every `v_rule_<id>` has `_`, so the subjects view never collides with a rule view.

**Marks.** Every one of these tables and views carries a comment that says who made it, since v0.67.0 also the closure
and cycle tables and the shape views: `semantic-crosscheck <closure table|cycle table|shape view>: <hierarchy|shape>
<id>, definition <sha256>`. The digest covers what decides which rows the object holds (a closure: edge table, parent,
child and quantity column and `on_cycle`; a shape view: its SELECT) and nothing that changes with a release, a path or
the time. `marks.kind_of` counts an object as build's own only when the mark, the name and the kind of relation fit
together, so a renamed copy belongs to whoever renamed it. The mark of a data rule view names its rule; the one fixed
comment of v0.66 and earlier counts under every name of a rule view until the next build marks the view again.
- Before its first change build looks up every name it is going to use. A relation without the mark stops the run
  (exit 2, `unmarked_objects`): all of them are listed, each with the exact `DROP` statement, and none is changed.
  Each write transaction asks again under the build lock. Objects of v0.66 or earlier have no mark (data rule views
  excepted), so their statements have to be run once. An enum or domain with one of these names is not looked up: it
  makes the check of that object an error with SQLSTATE 42710, and the next step names the type.
- A marked object of another definition is replaced (`other_definition_replaced`, one NOTE line for all of them). A
  closure table is kept and brought up to date by MERGE; it is created again only when a column of the edge table has
  another type (`table_recreated`). NOTE lines count the rows that were deleted.
- A view holds the columns it reads: while the views exist, PostgreSQL refuses `ALTER COLUMN ... TYPE`, `DROP COLUMN`
  and `DROP TABLE` on them. The last NOTE line of a build says how many source tables that concerns.
- `build --clean` drops every marked object of the output schema, whichever configuration made it, and `--clean=views`
  every marked view: one transaction, views first, never CASCADE, no source table read, no data revision asked. Unmarked
  objects stay and are counted. Its only check is `build:clean`, and `build/shapes.ttl` and `build/fk_review.sql` are
  removed, so `reason` stops (exit 2) and `report` cannot pass before the next build. When one object cannot be dropped
  (another relation reads it, or another role owns it), nothing is.
- A person works on `build/fk_review.sql` before applying it. Build replaces or deletes the file only while every line is
  as a build wrote it (`shapes.is_fk_review`): the file carries the SHA-256 of its other lines. A file of v0.66.0 or
  earlier has no digest; it is build's own while it holds only proposals with the generated names, and those of a shape
  that the configuration still has are the ones build would write. Otherwise the file stays, with a NOTE line.

Cube (see `cube_gen.py` for the exact model):
- Cube serves every model file in `cube/model/`, and the stage writes that folder anew. Before its first change it asks
  `cube_gen.other_files` for `.yml` and `.yaml` files, also in subfolders, that no earlier run wrote. When there is one,
  the stage stops with exit 2 (`other_files`). A file is the tool's own when it reads as `cube/model.json` gives it (line ends
  and the line breaks of v0.66 aside; the start of the text is enough, because a run can be interrupted) or has the
  digest that the last result recorded in `origin.files`. So an edited file stops the stage as well.
  The folders of the V4 mutants and of `cube-replay` belong to the tool alone and are written without this question.
- `<entity>` cubes; `<h>_closure` with `qty` (sum) and `pairs` (count); `<h>_ancestor` / `<h>_descendant`
  copies of the node cube; `m_<measure>` with `key` and `value` (pre-aggregated per key) or, with a
  `date_column`, a row-level cube with `key`, `ts` and `value`.
- Since 0.68.0 the cube of an `avg` or `ratio` measure has the same rows and two more members, `numerator` and
  `denominator`, whose sums add up over keys and days; `value` is their quotient, so every group shows the average of its
  rows or the ratio of its sums. The cube of a `combine` holds the rows of its terms, each times its factor. That of an
  undated `count_distinct` holds one row per different (key, value) pair and joins `one_to_many` to the node cube, so a
  value counts once in every group.
- A `ts` with a `timezone` is the clock of that zone, cut to milliseconds, because Cube ends the last day of a
  `dateRange` at 23:59:59.999.
- `cube/model.json` keeps the column types behind the cubes of those kinds (`types`), so that V4 can generate a changed
  cube without a catalog. A configuration without a kind or setting of 0.68.0 has no `types` and the same model as in
  0.67.0.

RDF/SHACL: `naming.rdf_*` helpers define the IRIs of entity classes, rows (reversible key encoding of
`canon.key` values, so two text keys never share an IRI), predicates (`<iri><entity>.<column>`), node shapes and
property shapes (`<iri>shape/<id>/p`; `<iri>shape/<id>/b` for the bounds of a shape with class and bounds;
since 0.11.0, `<iri>shape/<id>/pair` for the reason-time property-pair shape of `verify.shacl_pairs`).

## 6. Check catalogue

| Stage | Check ID | Meaning | Non-pass behavior |
|---|---|---|---|
| semantic-preflight | `input_validation` | Explicit captured inputs could not be parsed/validated safely | sanitized `error`; no business text or paths |
| semantic-preflight | `contract_<index>` | Authored metric binding/grain/aggregation agrees with existing Config declarations | `fail` on declared binding disagreement; `not_run` (`unsupported_measure_kind`) for a `combine` or `ratio` whose parts have different `by` columns and for a measure whose `by` is a column of a lookup, because a contract names one column of the own table as the grain; not SQL meaning proof |
| semantic-preflight | `selection_<index>` | Structured metric/context/period declarations match the reviewed caller contract | missing/ambiguous/candidate is `not_run`; complete conflict is `fail` |
| claims | `claims:status`, `claims:revisions`, `claims:withdrawn_ref` | since v0.62.0 (only when status or edition fields are configured): status enum `active|withdrawn|superseded` with required gap/retraction fields, contiguous editions with `supersedes` links and preserved previous sources, namespace mismatch disclosure; references to withdrawn or superseded claims are reported | `fail` on `previous_edition_missing`, missing `gap_reason` or invalid `supersedes`; `needs_confirmation` on namespace mismatch; prose and URLs are hashed only |
| pairs | `pair:source_binding`, `pair:artifact_digest`, `pair:legacy` | since v0.62.0, opt-in `[pairs] bind = true`: paired artifact `source.json` `source_id` match, artifact byte digest, legacy artifacts disclosed | `fail` on source mismatch or changed artifact bytes; `not_run` (`source_id_absent`, `pairs_not_enabled`) with `not_proven` for legacy artifacts |
| challenge | `challenge:sources`, `challenge:statement`, `challenge:assumptions`, `challenge:dependencies`, `challenge:manifest`, `challenge:output`, `challenge:summary` | since v0.62.0, openai-bsd untrusted export contract: pinned challenge hash and input fingerprint, config-derived check statement and signature, allowed assumptions, dependency whitelist, manifest diff. A `sql_violation` rule has no SHACL form, so `shape:<id>` of `build` is expected for it and `shacl:<id>` is not | `fail` on hash/config drift, a document with another list of expected checks (`expected_checks_changed`), missing/unknown ids, a part that `--only` or `build --hierarchy` left out (since 0.68.0), disallowed assumptions or dependencies, changed manifest; `not_run` (`built_only`, `manifest_missing`, `report_assumptions_unavailable`) |
| signature | `signature:elaborated`, `signature:mismatch`, `signature:lock` | since v0.62.0, fully elaborated statement signature: gold catalog columns/types/nullability/key against Cube member kind with closed `diff_kind` (`implicit_cast`, `alias`, `default`, `type`, `nullability`, `key`, `column_order`) | `fail` on any diff; `not_run` (`catalog_snapshot_missing`, `cube_model_missing`, `catalog_gold_missing`) with `not_proven`; `error` when the lock cannot be written |
| report-audit | `meta_audit:T1_names`, `meta_audit:T2_dependencies`, `meta_audit:T3_source`, `meta_audit:T4_numbers`, `meta_audit:T5_numeric_grounding` | since v0.62.0 (extended v0.69.0), openai-bsd Meta-Audit: independent re-derivation of the report view from trusted stage results across T1 names/flags/kinds, T2 dependency edges/trusted_sql/assumptions/census buckets, T3 source text/links/ranges/completeness, T4 root/used marks/numbers/staleness; with `--grounding`, T5 verifies standalone numbers in `report.md` against stored stage result JSON | `fail` with closed finding enum counts and up to 50 ids (19 families) on any finding; `not_run` (`view_missing`, `report_md_missing`, and since v0.68.0 `other_universe` when `report` ran with another `--universe` than this stage); exit 1 on findings, exit 2 on refused view inputs |

Since v0.15.0, [offline evolution](knowledge-evolution.md) uses one packaged bounded
fixture and a separate literal oracle. Five checkpoints retain 26 contracts even
on observation errors. Actual config, fingerprint, source capture/finish and
report staleness/counting APIs operate only on a temporary synthetic project and
fixed-time in-memory evidence. Restoration never promotes a retained case;
retirement changes configuration and rejects old synthetic receipts. There is
no new operational result, engine execution, semantic measurement or report gate.
Related [source pins](knowledge-sources.md) and [OKF metadata](okf.md) preserve
their authored-only and selected-metadata-only scopes; all are available
since v0.15.0.

Every check id a result can hold. `<entity>`, `<h>`, `<id>`, `<gold>`, `<name>` and `<target>` are
configuration ids; `<member>` is a Cube member (`cube.member`); `<stratum>` is a stratum name, `values`,
`param_sets` or `all`. In the first column `any` is every stage, and `optional` is every stage outside the
pipeline.

| Stage | Check id | Passes when | Other outcomes |
|---|---|---|---|
| any | `stage` | never passes | `error`: the stage stopped before its own checks (`message` for exit 2 or 3, `reason=interrupted`, or `exception` and `sqlstate`), or lost its connection to the database (since 0.68.0, exit 3 and `reason=connection_lost`) |
| optional | `diagnostic:output` | never passes | `error` (`output_unavailable`): the stage could not write its result safely. The path is not shown, and completed checks do not become a pass |
| measure-oracle | `measure_oracle` | A separately authored bounded SUM/COUNT matches an explicit Cube query globally, by one group/period, or for global related-row eligibility | `fail` on a value mismatch; `not_run` for unsupported types or exhausted bounds, and since 0.68.0 (`unsupported_measure_kind`) for an `avg`, `count_distinct`, `combine` or `ratio` measure, for one with a `factor`, a `divisor` or a column of a lookup, and for a `time_window` over a measure with a `timezone`; sanitized `error` for invalid/stale inputs or execution failure. Optional diagnostic only: empty coverage and separate raw/Cube snapshots remain disclosed, and a pass adds no default report authority. |
| measure-oracle | `diagnostic` | never passes; `plan-compare` uses the same id | `error`: an input file is invalid or cannot be read (`invalid_or_unavailable_inputs`), or the stage stopped unexpectedly (`execution_failed`) |
| any | `data_revision:stable` | build/reason/cube/verify configured start/end source and Cube revision hashes agree | `fail` on change; `error` when a probe cannot run; omitted and explicitly unbound without a probe |
| report | `data_revision:current` | error check only | `error` when the configured current revision cannot be read; missing or changed stage evidence is also stale |
| any | `runtime_evidence:stable` | opted-in build/reason/cube/verify actual full-pipeline evidence agrees at start/end | `fail` on change; `error` on a failed end probe; a failed start probe stops the stage |
| report | `runtime_evidence:current` | error check only | `error` when opted-in current runtime cannot be read; missing/changed stage binding is also stale |
| counterexample | `counterexample:search` | never proves general equivalence | `fail` with a reduced successful mismatch; `not_run` when bounded examples agree (since 0.68.0 `empty_tables` names a table that the queries read and that had no row in any example) |
| counterexample | `counterexample:query`, `counterexample:recheck`, `counterexample:inputs`, `counterexample:artifact` | error checks only | `error` on query failure, unstable witness, changed inputs or a replay artifact exceeding 1 MiB; no new replay fixture |
| counterexample | `counterexample:audit_<arm>` | never passes; opt-in audit with fixed arm names `declared` and `relaxed`, unchanged finite values/types/row bounds, and PostgreSQL-confirmed disagreement | Declared arm: `fail` only for `declared_domain_disagreement`. Relaxed arm: `not_run`, `found=true`, `outside_declared_domain` only while satisfying the projected profile and violating the full declared profile. Either arm: `not_run` for bounded no-witness, incomplete generation or the other arm's replay (`not_replayed`); `error` on execution, reduction, confirmation or artifact-size failure. Outside evidence is not an automatic production defect, false-constraint finding or equivalence proof |
| counterexample | `counterexample:audit_inputs` | error check only | `error` (`inputs_changed_during_run`) when original SQL, spec, profile, manifest or projected-profile bytes change during execution; no new audit witness is published |
| counterexample | `counterexample:audit_publication` | error check only | `error` (`artifact_publication_error`) when final audit admissibility or atomic artifact publication fails; audit witness files are removed |
| counterexample | `counterexample:audit_` | composition prefix only, never emitted as a standalone result check | Appending the fixed arm name produces the arm-family IDs above; this prefix has no independent status. Audit errors dominate declared failures, diagnostics and no-witness outcomes; no audit outcome is `pass` |
| counterexample | `counterexample:mutation:search` | never proves equivalence or a real-data V4 verdict | `fail` when supplied original/mutant SQL differ on an admissible operator-directed synthetic fixture; `not_run` when no difference is found within the bound |
| counterexample | `counterexample:mutation:gold_agreement` | supplied original and independent gold SQL agree on the saved synthetic fixture | `fail` on disagreement; this does not establish correspondence to an actual Cube model |
| counterexample | `counterexample:mutation:query`, `counterexample:mutation:recheck`, `counterexample:mutation:inputs` | no synthetic detection is established by an error | `error` on execution failure, unstable witness or changed inputs; an unknown column is `not_run` (a relation outside the fixture is refused before the run, exit 2) |
| counterexample | `counterexample:metamorphic:<relation>` | `--metamorphic-sql` only (`<relation>`: `mr1_unfold`, `mr2_scale`, `mr3_disjoint`, `mr4_unit_node`): every admissible case with a non-vacuous transform agrees exactly with the relation's expected path-product answer | `fail` on a violated relation (replay fixture saved); `not_run` when vacuous in every case (`not_run_reasons`); with `bom_exhaustive` also `not_run` after a resource bound (`resource_bound`), an early stop (`stopped_at_first_failure`) or in a replay (`replay_covers_one_case`) |
| counterexample | `counterexample:metamorphic:oracle` | `--metamorphic-sql --scenario bom_exhaustive` only: every admissible case of the whole bounded enumeration (1,743 structures under 2 label placements) agrees exactly with the independent closure-oracle fold (qty only) | `fail` at the first disagreeing case (replay fixture saved); `not_run` when a case was not compared (`enumeration_incomplete`, e.g. `size_bound`), the run stopped at another check's failure, in a replay (`replay_covers_one_case`) or with no admissible case |
| counterexample | `counterexample:metamorphic:shape` | error check only | `error` when the SQL answer is not closure-shaped (`reason`: missing or duplicate columns, duplicate pair, NULL, non-text id, non-exact qty) |
| cube-replay | `cube_replay:comparison` | actual original Cube answers equal independent gold SQL, and actual named-mutant answers differ on the same frozen synthetic fixture | `fail` when either comparison condition is false; `not_run` for an unsupported operator; errors do not count as mutation detections |
| cube-replay | `cube_replay:runtime` | error or unavailable-runtime check only | `not_run` when Cube does not start; `error` for runtime execution failure, since 0.67.0 with `cube_timeout` when Cube did not answer within `--statement-timeout-ms`. Since 0.67.0 a DSN variable that is not set, a database that cannot be used and a missing Cube adapter or Node.js end the stage before anything is created: exit 3 and a `stage` check that names what is missing, as in the other stages (exit 1 and `cube_replay:runtime` before). Since 0.68.0 a connection that is lost during the run ends it with exit 3 too, and the next step says that the schemas of the run can still be in the database |
| cube-replay | `cube_replay:cleanup` | only this invocation's recorded schemas were removed | `error` for schema ownership changes, schema cleanup or connection cleanup failure |
| cube-replay | `cube_replay:artifact` | error check only | `error` when the bound successful replay fixture could not be written |
| cube-replay | `cube_replay:inputs` | error check only | `error` when replay file bytes change during execution; no successful fixture is retained |
| tlp | `tlp:consistency` | every bounded comparison has the same complete row multiset and exact COUNT or SUM after partitioning by predicate TRUE, FALSE and NULL | `fail` when a complete row or aggregate comparison disagrees; a pass proves internal partition consistency only |
| tlp | `tlp:engine` | unavailable-engine check only | `not_run` when PostgreSQL cannot be reached |
| tlp | `tlp:execution` | error check only | `error` for invalid/unsupported answers, timeout, unstable execution, changed spec/generator/replay inputs or artifact failure |
| tlp | `norec:consistency`, `norec:engine`, `norec:execution` | since 0.10.0, `--oracle norec` selects independent WHERE and CASE counts over a bounded relation, `count(*)` only | strict integer counts; missing/error/unstable execution cannot pass; oracle-bound replay; outside operational V1-V5 |
| tlp | `eet:consistency`, `eet:engine`, `eet:execution` | since 0.52.0, `--oracle eet` compares the original predicate with a 3VL-safe Equivalent Expression Transformation over one materialized relation (complete row multiset and exact aggregate) | `fail` on bag or aggregate disagreement; `not_run` when PostgreSQL cannot be reached; `error` on invalid/unstable execution; oracle-bound replay; outside operational V1-V5 |
| tlp | `valscope:consistency`, `valscope:engine`, `valscope:execution` | since 0.55.0, `--oracle valscope` compares the original query with exact numeric/NULL-preserving algebraic rewrites and 3VL value-indicator predicate lifting over one materialized relation | `fail` on bag or aggregate disagreement; `not_run` when PostgreSQL cannot be reached; `error` on invalid/unstable execution; oracle-bound replay; outside operational V1-V5 |
| expect | `expect:<gold>[<i>]` | the gold SQL and the gold's Cube query, run on the fixture with case `<i>`'s parameters, both equal the case's expected rows | `fail` (`reason` `common_mode`: gold and Cube agree but differ from authored rows; `regression`: they agree but differ from captured rows; `gold_mismatch`, `cube_mismatch`, `both_mismatch`: they disagree); `error` (`side`, error type, SQLSTATE, HTTP status, since 0.68.0 `parameter` (`param_sets_without`) or `gold_columns_missing` as in `v1:<gold>`; `expected_duplicate_keys`: expected keys equal in their typed form); `not_run` with a `not_proven` line (`fixture_mismatch`, `closure_not_passed`, `cube_not_passed`, `gold_members_not_passed`, `fixture_changed`, `fingerprint_failed`, `fixture_unreadable`) |
| expect | `expect:build`, `expect:cube` | the fixture's closure checks passed in the inner build; `cube:meta` passed in the inner cube stage | the worst closure status (`fail`, `error`); the `cube:meta` status (`error` when it is missing) |
| expect | `expect:fixture` | the fixture's source tables hashed the same before the build and after the cases, and its source and built closure tables the same before and after the cases (`fixture_sha256` of the source tables, `locked`, `operational_variables_compared`) | `error` (`fixture_changed`, `fingerprint_failed`); `not_run` (`no_case_ran`): every case was gated |
| expect | `expect:cases` | never passes | `not_run` (`no_cases`): no `[[gold.expect]]` case in the configuration |
| expect | `expect:spec_source:<gold-id>[<case-index>]` | since v0.15.0: authored source bytes match the pin at observation boundaries | `not_run` when changed, missing, blocked or unavailable; affected passing cases become `not_run`; no semantic validity, object existence, approval or operational report authority |
| shacl-corpus | `pyshacl:<case>`, `jena:<case>` | each actual engine independently matches the case's hand-written canonical constraint-report multiset | `fail` on a constraint, path, severity or semantic value mismatch; `error` on timeout, nonzero engine exit, malformed/missing report or cleanup failure; valid conforming empty reports are compared explicitly |
| shacl-corpus | `shacl12:<engine>:<case>` | since 0.53.0, `--shacl12`: per-engine (pySHACL, Jena, shacl-engine, since 0.54.0 SemOps as positive control, since 0.55.0 optional `rudof` with `--include-rudof`, and since 0.63.0 optional `eyeleng` with `--include-eyeleng`) support for SHACL 1.2 Working Draft features against hand-written draft expectations | `pass` when the outcome is classified (`supported` or `unsupported` in the detail); `not_run` when the engine is unavailable; unsupported is a recorded fact, not a conformance failure |
| shacl-corpus | `shacl12_suite:semops:<case>` | since 0.54.0, `--shacl12-suite`: SemOps engine support per approved Validate case of every lane (core, sparql, node-expr, inference-rules, ui; since 0.58.0) of the official SHACL 1.2 test suite against its expected reports | `pass` when the outcome is classified (`supported` or `unsupported` in the detail); `not_run` for proposed entries, EvalNodeExpr/Infer/EvalOrder entries (SemOps exposes no evaluator or rule runner), an unpinned suite, or a missing engine; unsupported is a recorded fact, not a conformance failure |
| shacl-corpus | `shacl12_suite:purrdf:<case>` | since 0.59.0, `--shacl12-suite`: PurRDF oracle support per approved EvalNodeExpr/Infer entry of the official SHACL 1.2 test suite against its expected outputs (numeric literals by value, blank nodes up to isomorphism) | `pass` when classified (`supported`/`unsupported` in the detail; an expected `sht:Failure` is supported only when the engine actually fails); `error` on engine rejection of a non-failure entry; `not_run` without purrdf (Python 3.13+) or an unpinned suite; unsupported is a recorded fact, not a conformance failure |
| shacl-corpus | `w3c:<engine>:<case>` | since 0.9.0, with `--w3c-suite`: the engine (`pyshacl` or `jena`) matches the W3C suite's expected report for an approved core `sht:Validate` entry inside the sxc profile (canonical multiset; absent path/value compared, `sh:sourceShape` ignored) | `not_run` with `reason` for every entry outside the profile, and for every entry of an unpinned suite without `--allow-unpinned-suite` (`suite_not_pinned`, `duplicate_entry`, `unsupported_component`, `complex_path`, `non_iri_focus`, ...); `fail` on a mismatch; `error` as for the fixed corpus |
| shacl-corpus | `shacl12_suite:suite` | never passes | `not_run` (`suite_not_pinned`): an unpinned SHACL 1.2 suite ran under `--allow-unpinned-suite`, so its expected reports are not verified as the suite's and the stage cannot pass |
| shacl-corpus | `w3c:suite` | never passes | `not_run` (`suite_not_pinned`): an unpinned suite ran under `--allow-unpinned-suite`, so its expected reports are not verified as the W3C suite's and the stage cannot pass |
| doctor | `python` | Python >= 3.11 | `fail` |
| doctor | `source:columns:<index>` | The configured reference names columns that exist on its source table. | `fail` with the reference and missing column names |
| doctor | `pg8000` | pg8000 can be imported | `fail`, with the absolute pip command as the next action |
| doctor | `dsn` | the check-role DSN variable (`source.dsn_env`, or `SXC_PG_DSN` without a configuration) is set | `fail`; the database checks after it are `not_run` (`no_dsn`) |
| doctor | `connect` | a connection opens | `fail` (`reason` `bad_dsn` (since v0.67.0 with `parameter`), `no_password` (since v0.67.0), `rejected` with SQLSTATE, or `unreachable`; later checks `not_run`, `no_connection`); `not_run` (`no_pg8000`) |
| doctor | `pg_version` | server_version_num >= 170000 | `fail` |
| doctor | `privileges:temporary` | the check role may create temporary tables in the database; since v0.68.0 it also passes without that right (detail `needed` false, one `not_proven` line) when the configuration has no shape, no hierarchy and no data rule views | `fail` |
| doctor | `privileges:select:<entity>` | USAGE on the schema and SELECT on the table | `fail` (a missing table gets a load hint, not a grant hint) |
| doctor | `privileges:no_write:<entity>` | no write privilege, no ownership or owner membership of the table or its schema, no CREATE on the schema; since v0.67.0 also no MAINTAIN on a materialized view, none for a role that the session can switch to or give itself, on a related table or through a SECURITY DEFINER function, and no attribute above grants (section 3) | `fail` (detail `held`, `member_of_owner`, `schema_owner`, `schema_create`; since v0.67.0 also `role_attributes`, `by_set_role`, `related_tables`, `definer_functions`, each only when it is a finding); `not_run` (`table_missing`) |
| doctor | `privileges:no_write_gold:<gold>` | since v0.67.0, only for a gold query that reads a table no entity names: the same for these tables | `fail` (detail `tables`, `held` and the same findings); a query that PostgreSQL cannot prepare has a `not_proven` line instead |
| doctor | `privileges:no_write_shape:<shape>` | since v0.67.0, only for a shape whose `sql_violation` reads a table no entity names: the same for these tables | `fail` (detail `tables`, `held` and the same findings); a condition that PostgreSQL cannot prepare has a `not_proven` line instead |
| doctor | `output_schema` | the output schema exists with CREATE and USAGE, or the role may create it; without a shape, a hierarchy and data rule views as `privileges:temporary` | `fail` |
| doctor | `database` | never passes | `error`: a catalog query failed (exception type, SQLSTATE) |
| doctor | `maturity:<level>` | since v0.64.0, opt-in `--maturity`: stage maturity registry listing (`stable`/`beta`/`experimental` stage names) | descriptive pass only; a label states interface stability, not a quality grade |
| doctor | `reason:owlready2`, `reason:pyshacl`, `reason:java` | with `--require reason`: the packages import; Java 11 or later (`SXC_JAVA` or `java` on `PATH`) | `fail`; without `--require reason` a missing component is a `not_proven` line instead of a check |
| doctor | `cube:node`, `cube:adapter`, `cube:native` | with `--require cube`: Node.js 22 or later on `PATH`; the adapter installed from this checkout's adapter files; `index.node` matches the install record and the pin | `fail` (adapter `reason`: `missing`, `no_install_record`, `incomplete`, `adapter_files_changed`, `adapter_files_missing`; native `reason`: `no_install_record`, `missing`, `hash_mismatch`, `no_pin`, `pin_mismatch`); without `--require cube` a `not_proven` line |
| demo | `demo:rows:<table>` | the table holds exactly the generated rows (for `sales_order`: the valid orders) | `fail` |
| demo | `demo:copy_on_error` | `COPY ... ON_ERROR ignore` skipped exactly the malformed rows (0 clean, 2 dirty) | `fail` |
| demo | `demo:load` | never passes | `error`: the load was rolled back (SQLSTATE) |
| build | `source:rows` | since v0.67.0: the relation of every entity holds at least one row, as the check role sees it (`EXISTS`, never a count; detail `entities`); a relation without a row whose entity has `allow_empty = true` passes, is named under `accepted_empty` and listed in `not_proven`. Since 0.68.0 a row of the edge table of every hierarchy also has both ends, unless that table is empty or the hierarchy has `allow_empty = true`. Runs before the output schema is touched and only when the configuration has a shape, a hierarchy, a rule view or (since 0.68.0) a measure or a lookup | `not_run` (`empty_source`; the detail `empty` names the entities and hierarchies, the rest is still built); `error` (SQLSTATE) |
| build | `node_key:<entity>` | since v0.67.0, for every entity that is the `node` of a hierarchy or of a measure and, since 0.68.0, for every entity that a lookup finds by its key: no row whose key has a NULL (detail `null_keys`) and no key that more than one row has (`duplicate_keys`). Cube joins closures and measures to the node table, and a lookup to the rows of a measure, by this key as one row per key. One read-only scan per entity before the output schema is touched. Since 0.68.0 a configuration with measures alone has it too: build then passes on this check and `source:rows`, with a `not_proven` line that nothing was made in the database | `fail` (`reason` `null_keys` or `duplicate_keys`; the rest is still built); `error` (SQLSTATE) |
| build | `lookup:<entity>:<name>` | since 0.68.0, for every lookup, used or not: `rows` counts the rows of the entity and `without_row` those that hold a complete key which no row of the looked-up table has. Such rows can be meant, so the check passes with a `WARN` line (`severity = "warning"`, `violations`). With `only_row`: the looked-up table holds exactly one row (`rows`) | `fail` (`not_one_row`, only with `only_row`); `not_run` (`lookup_not_unique`: this lookup goes on from the one in `lookup`, whose key more than one row has, or whose table does not hold exactly one row with `only_row`); `error` (SQLSTATE) |
| build | `factor:<measure>` | since 0.68.0, for every measure with a `factor` or a `divisor`: of its rows with a value (`rows`, all filters applied) none is without a factor (`no_factor`), and none has a divisor that is NULL or 0 (`no_divisor`). Such a row would be missing in the sum without a word, or end the query with a division by zero. `no_factor_row` and `no_divisor_row` count those of them for which the lookup of the number finds no row, and `no_factor_key` and `no_divisor_key` name the key columns that are NULL there, each with its rows (a row counts once, at the first such column on the way to the number); `next_safe_action` names its `by` before the table, because a wrong key column finds no row or another one | `fail` (`no_factor`, `no_divisor`); `not_run` (`lookup_not_unique`, as above); `error` (SQLSTATE) |
| build | `shape:<id>` | no violations (a `warning` shape passes; its count is in the detail and in a `WARN` line) | `fail` (`no_key_found` when the table of the shape's class entity has rows and no row of the target finds its key: `next_safe_action` then names `entities.<class>.key` as well); `error` (SQLSTATE; the view is dropped, the other views still build) |
| build | `closure:<h>` | acyclic (or `on_cycle = "report"`) within `max_depth`; since 0.67.0 a `not_proven` line says when the edge table has rows and none of them has both ends (`edges` 0), because the hierarchy is then empty (since 0.68.0 `source:rows` is `not_run` then) | `fail` (`reason` `cycle` or `depth_limit`); `error` (SQLSTATE); `not_run` (`excluded_by_option`: left out by `--hierarchy`) |
| build | `closure_apply:<h>` | after the MERGE the table equals the recomputation in both directions | `fail` |
| build | `build:clean` | never passes; the only check of `build --clean[=views]` (detail `scope`, `views`, `tables`, `unmarked_left`, `objects`) | `not_run` (`cleaned`: the marked objects are gone); `error` (`dependent_objects`, `not_owner`, `database_error` with the SQLSTATE: everything was rolled back) |
| build | `rule_view:<id>` | with `[data_rules] views = true`: `v_rule_<id>` was created or replaced from the current rule file and marked by a comment that names the rule (detail `kind`, `view`) | `error` (SQLSTATE; the view is dropped and the other views still build; every rule view after an error outside the savepoints); `not_run` (`column_type`, `collation`: the rule reads a column of an unsupported type or a nondeterministic collation, so it gets no view) |
| build | `rule_subjects:view` | `v_rules_subjects` was created over the views of every rule that names a subject | `not_run` (`rule_view_missing`; `column_type` when the node key has no supported type); `error` (SQLSTATE) |
| data-rules | `data_rules:snapshot` | the row budget was counted, the gates were read and the export was complete in one READ ONLY REPEATABLE READ snapshot (detail `rows_<entity>`, `rows_total`, `limit`) | `not_run` (`resource_limit`, with a `not_proven` line: no rule, lookup or export statement ran; `server_encoding`); `error` (SQLSTATE outside the rule savepoints; `export_incomplete`) |
| data-rules | `data_rules:key:<entity>` | the node entity, and any entity a rule reports by key, has no NULL and no duplicate key | `fail` (`null_keys`, `duplicate_keys`); the rules depending on it are `not_run` (`key_null`, `key_not_unique`) |
| data-rules | `rule:<id>` | the compiled PostgreSQL and the independent Python evaluation agree, no authored example failed, and the rule found nothing or is a `warning` (its `violations` are still reported) | `fail` (they agree and a `violation` rule found rows); `not_run` (`paths_disagree`, `example_mismatch`, `resource_limit`, `column_type`, `collation`, `non_finite_values`, `null_values`, `key_null`, `key_not_unique`, `server_encoding`, `cycle_or_depth_limit`, `value_too_long`, `snapshot_not_read`); `error` (SQLSTATE, with `timeout_ms` for 57014; `evaluator` with the exception type) |
| data-rules | `rule_xcheck:<id>` | the two canonical output multisets are equal (`sql_outputs`, `py_outputs`, `sql_ms`, `py_ms`) | `fail` (`sql_only`, `py_only`); `not_run` (the reason a path was not evaluated, `not_evaluated=python` when only the Python gate tripped; `path_error`) |
| data-rules | `rule_example:<id>` | for every authored `[[rule.example]]` the SQL output, the Python output and the authored rows are equal | `fail` (counts per reason: `common_mode`, `sql_mismatch`, `py_mismatch`, `both_mismatch`); `not_run` (`no_example` under `require_examples`; `example_not_evaluable` with the `gate` that tripped); `error` (SQLSTATE, `evaluator`). Without `require_examples` a rule without examples gets no check, only a `not_proven` line |
| data-rules | `rule_lookup:<id>` | with `views = true`: `v_rule_<id>` returns exactly the agreed rows, and its `ord` order is the canonical order | `fail` (`lookup_only`, `agreed_only`, `order_differs`); `not_run` (`build_missing`, `view_not_built`, `view_stale`, `view_missing`, `rule_not_agreed`); `error` (SQLSTATE) |
| data-rules | `rule_subjects:lookup` | with `views = true` and a rule naming a subject: `v_rules_subjects` equals the Python roll-up of the agreed outputs (subject, severity, rule count, rule ids) in order | `fail` (`lookup_only`, `agreed_only`, `order_differs`); `not_run` (`incomplete`, `excluded_by_option`, `build_missing`, `view_not_built`, `view_stale`, `view_missing`); `error` (SQLSTATE) |
| data-rules | `scope:rules` | never passes | `not_run` (`excluded_by_option`, `rules_excluded`): the rules `--rule` left out |
| data-rules | `data_rules:inputs` | error check only | `error` (`inputs_changed`): crosscheck.toml or the rule file changed while the stage ran |
| reason | `shacl:<id>` | pySHACL's focus nodes equal the keys in `v_shape_<id>`; since 0.25.0 a pass where neither side flagged a key has `empty = true` and is listed in `not_proven` | `fail` (`shacl_only`, `sql_only`); `error` (SQLSTATE or `validation_failure`); `not_run` (`shape_not_built`, `view_missing`, `resource_limit`) |
| reason | `shacl:meta:generated` | since 0.10.0, generated shapes conform to the pinned shacl-shacl syntax subset before source export | `fail` for nonconformance, sanitized `error` for parse/engine/report failure; affected comparisons `not_run` (`generated_shapes_invalid`), independent OWL may proceed |
| reason | `shacl:pair:<id>` | since 0.11.0, opt-in `verify.shacl_pairs`: for a shape whose `sql_violation` is exactly `t.<a> <op> t.<b>`, pySHACL's focus nodes for the generated `sh:lessThan` or `sh:lessThanOrEquals` property shape equal the keys in `v_shape_<id>`; since 0.25.0 a pass where neither side flagged a key has `empty = true` and is listed in `not_proven` | `fail` (`shacl_only`, `sql_only`); `error` (SQLSTATE or `validation_failure`); `not_run` (`generated_shapes_invalid`, `shape_not_built`, `view_stale`, `view_missing`, `column_type`, `non_finite_values`, `duplicate_keys`, `resource_limit`) |
| reason | `shacl:gold:<id>` | since 0.48.0, opt-in `--shacl-gold`: a second pySHACL validation of the same value group with OWL-RL inference agrees with the plain validation on the shape's focus-node keys | `fail` on a focus-node disagreement (the answer depends on inference the pipeline does not run); `not_run` when pySHACL is unavailable or the second snapshot cannot be read; never changes the `shacl:<id>` verdict |
| reason | `owl:elk` | since 0.48.0, opt-in `--elk` on an OWL 2 EL ontology: the ELK classification of the generated ontology ran; inferred subsumptions beyond the asserted subclass axioms are listed | `not_run` (`elk_unavailable`, or the ontology is DL); `error` on a wrapper, timeout or parse failure; never changes a HermiT verdict |
| reason | `oops:<code>` | since 0.48.0, opt-in `--oops`: the OOPS! service found no Critical pitfall of this code in the generated ontology | `fail` when the pitfall is Critical; `not_run` when the scan could not run |
| reason | `oops:scan` | since 0.48.0, opt-in `--oops`: the OOPS! scan of the generated ontology completed | `pass` when no pitfall was found; `not_run` when the service is unreachable or its response cannot be read; `error` when the ontology cannot be saved for upload |
| reason | `shacl:astrea:<id>` | since 0.50.0, opt-in `--astrea`: pySHACL's reading of an Astrea-derived shape flags the same focus nodes as the SQL definitions of its defined class (or the edge table, for `no_children`) | `fail` on a focus-node disagreement; `not_run` when pySHACL is unavailable, the derived shapes fail the syntax preflight, or a defined class's SQL members could not be read; never changes the `shacl:<id>` verdict |
| reason | `shacl:jena:<group>` | since 0.50.0, opt-in `--jena`: Apache Jena's SHACL validation of one value group reports the same (focus, path, component, severity) violation tuples as pySHACL on the same graphs | `fail` on a tuple-set disagreement; `not_run` (`jena_unavailable`, `jena_error`); value nodes are not compared here; never changes the `shacl:<id>` verdict |
| reason | `owl:owlrl` | since 0.50.0, opt-in `--owlrl` on an OWL 2 RL ontology: owlrl's forward-chaining closure over the ontology data graph and TBox infers exactly the node-class typings the asserted subclass axioms imply | `fail` on a typing disagreement; `not_run` (`owlrl_unavailable`, or the ontology is DL or EL); `error` on an owlrl failure; never changes a HermiT verdict |
| ontop | `ontop:<entity>` | since 0.48.0, optional diagnostic stage: Ontop's SPARQL-to-SQL membership answers for the entity equal the keys a direct SQL read of its table returns | `fail` on a row-set disagreement (`ontop_only`, `sxc_only` counts); `not_run` (`ontop_unavailable`, `ontop_properties_missing`, `multi_column_key`); `error` with the exit code and the first line of the error text (no paths, addresses, names or values) on an Ontop execution failure; a wrong table or key in `entities.<name>` is on both sides and is not found |
| robot | `robot:diff` | since 0.50.0, optional diagnostic stage: the ontologies two configuration files generate over the same database agree axiom for axiom (`robot diff`) | `fail` on a disagreement (the axioms only one side has, at most the first 10 in the detail); `not_run` (`robot_unavailable`, or either configuration has no `[ontology]` section); `error` on a ROBOT failure |
| robot | `robot:profile` | since 0.50.0, optional diagnostic stage: the generated ontology conforms to its detected OWL 2 profile (`robot validate-profile`; `--profile` overrides the detected EL/QL/RL/DL) | `fail` on non-conformance (violations count and the first 10 axioms); `not_run` (`robot_unavailable`); `error` on a ROBOT failure |
| robot | `robot:verify` | since 0.50.0, optional diagnostic stage with `--verify-queries`: every SPARQL rule passes against the generated ontology (`robot verify`) | `fail` when a rule fails (result files by name only); `not_run` (`robot_unavailable`); `error` when ROBOT errors without writing results |
| robot | `robot:extract` | since 0.54.0, optional diagnostic stage with `--extract-method BOT|TOP|STAR`: an SLME module around the generated ontology's classes extracts (`robot extract`) | `pass` when a non-empty module is written (terms and module bytes in the detail); `not_run` (`robot_unavailable`, or no seed terms); `error` on a ROBOT failure |
| robot | `robot:extract_entailments` | since 0.55.0, optional diagnostic stage with `--extract-method ... --verify-extract`: extracted SLME module preserves all seed-signature SubClassOf/EquivalentClasses/DisjointClasses entailments of the full ontology with zero spurious axioms | `fail` on lost seed entailments or spurious axioms; `not_run` (`robot_unavailable`, or no seed terms); `error` on a ROBOT reason/diff failure |
| robot | `robot:report` | since 0.54.0, optional diagnostic stage with `--report-fail-on ERROR|WARN|INFO|none`: the OBO QC report has no violation at or above the threshold (`robot report`) | `fail` on a violation at or above the threshold (level and rule counts in the detail); `not_run` (`robot_unavailable`); `error` without a parseable report |
| rdfunit | `rdfunit:<entity>` | since 0.50.0, optional diagnostic stage: the entity's table holds at least `--minimum` rows (default 1) | `fail` when the count is below the minimum; a count of 0 is listed in `not_proven` (any comparison over an empty layer holds vacuously); `error` (SQLSTATE) when the count cannot be read |
| contracts | `contracts:snapshot`, `contracts:integrity`, `contracts:drift`, `contracts:move`, `contracts:graph_digest` | since 0.52.0, optional diagnostic stage: atomic SHA-256 specification lock snapshot, lock self-digest integrity, zero declaration drift against `--config` and gold SQL, and digest-preserving gold path move; since 0.53.0 also the RDFC-1.0 canonical digest of the lock declaration graph via the Oxigraph oracle | `fail` on unreadable/tampered lock, drifted/removed/added/unapproved relocated declarations, or changed statement during `--move`; `contracts:drift` is `not_run` when lock integrity failed; `contracts:graph_digest` is `not_run` (`pyoxigraph_unavailable`) without pyoxigraph and never fails the stage |
| self-audit | `self_audit:falsify`, `self_audit:stratified_falsify`, `self_audit:v069_integrity`, `self_audit:ast_no_assert`, `self_audit:optimize_guard`, `self_audit:sql_anti_cheat`, `self_audit:seam_assembly`, `self_audit:shacl_preflight`, `self_audit:revisit_diff`, `self_audit:control_balance`, `self_audit:representation_provenance`, `self_audit:query_provenance`, `self_audit:sql_refutation`, `self_audit:ddl_equivalence`, `self_audit:epistemic_contracts` | since 0.52.0 (extended in 0.55.0, 0.57.0, 0.60.0, 0.63.0, 0.69.0), optional diagnostic stage: offline negative-control tamper-rejection suite, 4x3 stratified error-class x severity matrix with clean-input FPR (`--stratified-falsify`), offline v0.69.0 planted-fault and clean-control integrity suite (`--integrity-audit`), zero bare `assert` statements in runtime package modules, opt-in `python -O` refusal guard, lexical SQL anti-cheat scan with optional pinned allowlist, cross-stage seam continuity across `build`/`reason`/`cube`/`verify`, offline SHACL static satisfiability/pair-cycle/subsumption and OWL x SHACL OWA-vs-CWA hazard preflight (`--shacl-preflight`), generational revisit diff (`--revisit-before`/`--revisit-after`), covariate control-balance audit (`--control-balance`), representation provenance audit (`--representation-audit`), query provenance/truncation/binding audit (`--query-provenance`), SQL refutation saturation/branch-coverage/order-mode audit (`--refutation-audit`), DDL evolution equivalence audit (`--ddl-equivalence`), and v1 BioQ/AstroQ epistemic contract bundle audit (`--epistemic-contracts`) | `fail` when any negative control fails or clean positive control produces a false positive, any bare `assert` is found, `python -O` is active with `--forbid-optimize`, any forbidden or non-allowlisted restricted SQL token is found, any seam/timestamp/fingerprint gap is detected, any unsatisfiable numeric bound or strict property-pair inequality cycle is detected, `--fail-on-regression` observes a regressed check, `--fail-on-coverage-loss` observes lost required-stage coverage, SQL refutation finds a distinguishing witness or order asymmetry risk, DDL evolution diverges or drifts physically, or an offline contract reports violation/imbalance/shortfall/mismatch; `not_run` for underpowered pool, vacuous/incomplete refutation, policy-locked/unavailable layer or unavailable coverage mode; `error` on unreadable/malformed input JSON |
| reason | `owl:consistency` | HermiT finds the ontology consistent; since 0.67.0 only when it also returned the inferences that show it read the file, and SQL counts no item of a `no_children` class with a child and none with two classes | `fail` (`sql_disagrees` when only one of HermiT and SQL finds a contradiction); `error` (SQLSTATE, `reasoner_error`, `ontology_not_read` or `expected_check_missing`); `not_run` (`resource_limit`) |
| reason | `owl:explanation` | requested same-HermiT explanation completed all retained-deletion checks over generated axiom groups; original consistency failure remains; since 0.14.0, detail `uniqueness` is `unique` only when removing each retained group alone from the full set is consistent, `not_unique` when one removal stays inconsistent | `not_run` on caps, deadline, initial-consistent disagreement or reasoner/worker errors; no independent or global-minimum proof; `uniqueness` stays `not_proven` when its checks hit caps, deadline or errors, or a repeated `ontology.no_children` value or edge would generate one axiom twice |
| grain | `grain:c` | composition prefix only; never emitted as a standalone check | Adding an ordinal and obligation produces the contract/evidence families below |
| grain | `grain:c<case>:contract` | independently authored source/group/output/key/filter/null-policy operation agrees with the supported derived fragment | `fail` on a declared mismatch; `not_run` (`unsupported_measure_kind`) for a measure of a kind or with a setting of 0.68.0 that a contract cannot state, a lookup included, and then no contract of the file is evaluated; malformed or otherwise unsupported requests are configuration errors |
| grain | `grain:c<case>:evidence` | actual bounded visible source/node key and join obligations all completed and passed | `fail` on null/duplicate keys, orphan/fanout or disallowed exclusion; `not_run` on empty/unsupported/oversized scope |
| grain | `grain:execution` | never passes | `error` on incomplete SQL, input binding or connection cleanup |
| okf | `okf:profile` | since v0.15.0: selected metadata export or local preview completed within the closed profile | `error` for unsupported profiles, noncurrent inputs, unsafe output or exceeded bounds; runtime, correctness, authenticity and application remain unproven |
| knowledge-evolution | `knowledge_evolution:<checkpoint>:<contract>` | since v0.15.0: fixed synthetic observation agrees with independent literal oracle; five checkpoints, 26 contracts; since v0.62.0 also `withdraw_spec`/`supersede_spec` history operations | `fail` on disagreement, `error` on missing/unavailable observations; no engine or semantic coverage claim |
| morph-kgc | `morph_kgc:<case>` | since v0.56.0: fixed synthetic RML case materialized by external Morph-KGC 2.11.0 equals the independently authored N-Triples set | `fail` on triple-set difference (counts only); `error` on engine failure or malformed output; `not_run` (`morph_kgc_unavailable`, timeout) when no Morph-KGC Python is configured; synthetic wiring only, no production mapping claim |
| boundary-schema | `boundary_schema:derived` | the declaration was converted to a witness schema, and the file on disk is the one that was written | none |
| boundary-schema | `boundary_schema:inputs`, `boundary_schema:artifact` | error checks only | `error` when the declaration or the program changed during the run (`inputs_changed`), or when the file could not be written or read back (`artifact_unavailable`, `artifact_changed`) |
| sql-structure | `structure_admission` | never passes; it stands alone when the two files could not be compared | `not_run` when the expectation lacks an entry (`needs_clarification`), the parser is missing (`parser_unavailable`) or the SQL is outside the supported form (`unsupported_or_invalid_sql`); `error` for an unusable expectation or SQL file (`invalid_expectation_or_sql`) |
| sql-structure | `relation`, `selection`, `grouping`, `predicates`, `sql_structure:intent_guard`, `sql_structure:rewrite_3vl` | the table, the selected columns, the grouping or the conditions of the SQL are the ones of the expectation; with `--audit` (since v0.69.0), pure-Python static IntentGuard (`sql_structure:intent_guard`) and SQL 3VL rewrite soundness scorecard (`sql_structure:rewrite_3vl`) | `fail` (`structure_mismatch`, `cast_mismatch`, or error-level intent/3VL findings); `not_run` (`undecided`) when `--audit` encounters syntax outside its static fragment |
| pgvector-defaults | `pgvector:hnsw_iterative_scan`, `pgvector:ivfflat_probes`, `pgvector:distance_filter`, `pgvector:tail_recall`, `pgvector:boundary_invariants` | since 0.59.0 (extended in 0.60.0): pgvector 1.0.0 default-change detection from a captured pg_settings fixture (hnsw.iterative_scan off→strict_order, ivfflat.probes 1→-1), lexical WHERE-clause distance-filter scan of `--sql` files (operator forms, distance functions, non-materialized CTE aliases), and optional captured exact-vs-ANN tail-recall@k and vector boundary-invariant diagnostics (`--recall`); no database connection | `pass` with classification/statistics in the detail and `not_proven` warnings (a changed default or recall/boundary warning is a recorded fact); `fail` under `--fail-on-warning` or unconditionally on truncated recall results, duplicate result IDs, dimension mismatch, or non-finite vectors; `not_run` on a missing/unknown fixture value or all-vacuous recall queries |
| odcs | `odcs:export`, `odcs:datacontract_lint`, `odcs:coverage`, `odcs:v320_delta` | since v0.56.0: ODCS v3.2.0 YAML export of entities/measures/shape bounds written with recorded SHA-256; external datacontract-cli 1.3.0 lint agrees the document is valid; since v0.65.0 the export carries a contract-level `context` block (instructions/constraints, no fabricated verifiedStatements) and `odcs:v320_delta` audits the v3.2.0 delta fields (semanticType enumeration, synonyms shape, vector dimensions/distanceMetric; verifiedStatements counted as claims, never evidence) | `fail` on lint rejection or delta findings; lint `not_run` (`datacontract_unavailable`) when the CLI is absent; metadata only, trusted SQL never exported |
| odcs | `odcs:measure:<measure>` | since 0.68.0, one for each `combine` and `ratio` measure and each one with a lookup, a `factor` or a `divisor`. The document describes a metric below the column that it is computed from; the first two have none and the others need more than one, so it is written without them | never passes: `not_run` (`unsupported_measure_kind`) |
| ossie | `ossie:schema`, `ossie:export`, `ossie:coverage` | since v0.63.0: Apache Ossie (OSI 0.1.1) YAML export of datasets, relationships and metrics written atomically with recorded SHA-256 and independent readback plus explicit `loss_disclosure`. Since 0.68.0 the document follows the official schema of that version (`ossie:schema`), and a measure with a filter, a `combine`, a `ratio` and a measure with a lookup, a `factor` or a `divisor` are described in `custom_extensions` instead of becoming a metric that says something else | `fail` on a broken rule of the schema (nothing is written), on readback `projection_mismatch`, or under `--require-full-coverage` when partial measures or omitted shapes/hierarchies/OWL/gold declarations exist; metadata only, filter values and trusted SQL never exported |
| oracle-ledger | `oracle_ledger:schema`, `oracle_ledger:verdict`, `oracle_ledger:engine_failures` | since v0.64.0: strict v1 JSON oracle execution ledger audit (retry chains, quality-gate verdicts, derived final status; `engine_failure` kept distinct from findings/refusal); `doctor --maturity` reports the stage maturity registry (`stable`/`beta`/`experimental`) | `fail` on schema violation, findings/refused runs, or any engine failure (named separately); `not_run` when no run was accepted; a ledger entry proves recording, not oracle correctness |
| shacl12-profile | `shacl12_profile:schema`, `shacl12_profile:imports`, `shacl12_profile:shapes`, `shacl12_profile:inference_provenance`, `shacl12_profile:node_expression_coverage` | since v0.65.0 (experimental): strict v1 JSON SHACL 1.2 Profiling/Inference Rules declaration audit (profile imports, defined/used shapes, `sh:sourceRule` provenance, node-expression coverage in the oracle-ledger status vocabulary) | `fail` on unknown/cyclic imports, used-not-defined or multiply-defined shapes, produced triples without a source rule, or engine failure; Working Draft discipline only, never a SHACL 1.2 conformance claim |
| sssom | `sssom:schema`, `sssom:justification`, `sssom:duplicates`, `sssom:assertions`, `sssom:export` | since v0.65.0 (experimental), extended in v0.66.0: supported mapping-set metadata, source versions, namespace-aware positive predicates, evidence duplicates and opposite polarity, with normalized sorted TSV export | `fail` on overclaims, unknown justifications or duplicate records; opposed assertions are preserved and counted, not reconciled; refused inputs do not produce a new export; provenance is not proof of correctness |
| mapping-evidence | `mapping_evidence:schema`, `mapping_evidence:coverage:NNNN`, `mapping_evidence:agreement:NNNN`, `mapping_evidence:skos_direction`, `mapping_evidence:identity_integrity` | since v0.66.0 (experimental), extended in v0.69.0: scoped candidate sets and explicit expected observation slots, group-level coverage, separate pairwise agreement by declared source, and finding-identity self-verification (`normalization_drift`, `local_id_collision`, `vacuous_expected_slot`, distinct vs shared provenance convergence) | reference mismatches, pair disagreements, scoped same-direction SKOS conflicts, normalization drift or local-ID collisions fail; incomplete coverage, vacuous expected slots or no distinct-declared-source comparables are not_run; no field truth or completeness claim |
| change-audit | `change_audit:shacl_terms`, `change_audit:version_diff`, `change_audit:conversion_loss`, `change_audit:reproducibility` | since v0.71.0 (experimental): fail-closed SHACL-namespace term classification (1.0 / 1.2 Core Working Draft / unknown), consumer-perspective breaking/non-breaking/rename/move grading of Cube/ODCS/SHACL/DDL version diffs, and offline converter loss reporting with canonical-hash reproducibility | unknown terms always fail, draft terms fail without `--allow-shacl12`, breaking changes fail without `--allow-breaking`, losses fail only with `--require-no-loss`; no SHACL 1.2 conformance claim |
| check-model | `model:compile`, `model:members`, `model:key:<cube>`, `model:join:<from>.<to>`, `model:sql_audit`, `model:sql_audit:<file>` | since v0.68.0 (extended v0.69.0): a copy of an existing Cube model compiles; PostgreSQL prepares the SQL of every public member; the declared primary key is unique and not NULL; no row has more partners than the declared relationship allows; with `--sql-audit`, static IntentGuard and SQL 3VL rewrite soundness screening of gold SQL files | `fail` with names, SQLSTATE and counts; `error` when a statement could not finish or the model reads `COMPILE_CONTEXT` or needs a package or a file outside its folder; `not_run` when `--sql-audit` finds no gold files or hits an undecided SQL fragment |
| check-model | `gold:<file>` | since v0.68.0: gold SQL and the mapped members return the same rows for every case ([the guide](check-model.md)) | `fail` with the member, its file and line and the number of differing rows; `error` for a refused or cut-off query, cubes that no join connects, or `data_changed`; `not_run` without parameter values |
| check-model | `model:values`, `model:cases`, `model:coverage`, `model:unchanged` | since v0.68.0: every mapped measure had a gold value other than NULL, 0 and an empty text that its `decimals` can tell from 0; the gold SQL showed all values that it has an answer for, for every parameter without `cases` (added only when it did not); at least one gold file was compared; the model and gold files did not change during the run | `not_run` (`no_values_compared`, `values_not_known`, `nothing_compared`), so agreement on nothing is no pass; `fail` when a file changed |
| check-model | `model:uncovered` | since v0.70.0: with `--fail-on-uncovered`, every gold file is mapped or explicitly skipped, and every public measure was compared | `fail` naming unmapped gold SQL files and never-compared public measures; exit 2 when combined with `--init` or `--structure-only` |
| shacl-repair | `fixture:<case>:profile` | local graph and shapes are inside the supported nonrecursive profile | `not_run` for unsupported profile; `error` for malformed input |
| shacl-repair | `fixture:<case>:before`, `fixture:<case>:after` | actual normalized report bags equal independent authored expectations | `fail` on disagreement; `error` on validation/protocol failure |
| shacl-repair | `fixture:<case>:retention` | explicit shape targets remain targeted before and after | `fail` when an obligation is absent or erased |
| shacl-repair | `fixture:<case>:immutable` | declared immutable predicate/triple facts are preserved exactly | `fail` on missing obligations or changed hard facts |
| shacl-repair | `fixture:<case>:edits` | finite add/remove costs recorded separately from hard obligations | descriptive pass only; never overrides any other failed gate |
| shacl-repair | `fixture:execution` | never passes | `error` on incomplete real pySHACL execution or output validation |
| reason | `v5:closure:<h>` | the OWL closure pairs equal the closure table (since 0.25.0 a hierarchy without a pair on either side passes with `empty = true` and is listed in `not_proven`) | `fail`; `not_run` (`closure_not_passed`, `cycle_edges_dropped`, `closure_table_missing`, `inconsistent`, `owl_not_run`, `resource_limit`) |
| reason | `v5:defined:<name>` | the members of the defined class equal its SQL definition (a class without members on either side passes, since 0.25.0 with `empty = true`, and is listed in `not_proven`) | `fail`; `not_run` (as `v5:closure:<h>`; `contains_class` reads the closure table) |
| reason | `v5:witness:<name>` | opt-in synthetic expected memberships agree with both HermiT and the configured SQL translation; includes nonmember controls under open-world semantics | `fail` on any disagreement; `error` on execution failure; `not_run` for a configuration gap, an impossible positive, inconsistent synthetic ontology or resource limit; `<name>` is `scope` when no definitions are configured |
| reason | `scope:shacl`, `scope:owl` | never passes | `not_run` (`excluded_by_only`): the part `--only` left out |
| cube | `cube:model` | the model was generated (a generator error is exit 2 instead) | none |
| cube | `cube:gold_members:<gold>` | every member the gold entry names exists in the model and is public | `fail` (`missing`, `hidden`, `malformed` counts) |
| cube | `cube:filter_spelling:<measure>:<column>` | since 0.68.0, one for each text column of `filter` or `filter_not` in which rows hold a value of the filter in another spelling (capital letters, blanks around it): `violations` is the number of rows whose trimmed value in capital letters is one of the filter, that the exact filter does not select, and that pass every other clause of the measure. A capital form counts as Python or as the server writes it, because they differ for `ß` and, in a database with locale C, for umlauts. Always `pass` with `severity = "warning"`, a WARN line. Without such a row in any measure there is one not_proven line instead (section 7) | none |
| cube | `cube:meta` | Cube's `/meta` lists exactly the public members of the model | `fail` (`missing`, `extra`); `error` (HTTP status, connection error, unexpected response). Every outcome records `cube_version` and `sql_planner` of the adapter that answered |
| verify | `v1:<gold>` | the first binding matches exactly (both sides empty passes with `empty = true` and is listed in the `evidence` zero-row lists) | `fail`; `error` (gold or Cube side: error type, SQLSTATE, HTTP status, `cube` `timeout`/`row_limit`/`invalid_response`/`query_error`; since 0.68.0 `parameter`, a `:<name>` of the gold SQL or of `cube_query` that the entry does not declare (with `param_sets_without`, the indexes of the `param_sets` that lack it, when others have it), or `gold_columns_missing`, the columns of `map` that the gold SQL does not return; `members_not_in_model`; `bindings_failed`); `not_run` (`closure_not_passed`, `no_binding`; with `verify.gold_observation = "require"` also `no_rows_compared`: a passing check of a gold query whose every comparison that ran had zero rows on both sides; an `error` or `fail` stays) |
| verify | `v2:<gold>:<stratum>` | every binding of the stratum matches exactly; an empty stratum passes (`empty_stratum`) and is listed in `not_proven`; since 0.68.0 the detail of a stratum of the hierarchy holds its size (`stratum_size`), and one `not_proven` line per gold query names the strata that have more values than were compared | `fail`; `error` (binding errors counted by type under `errors` and by SQLSTATE under `sqlstates`, without `side`, HTTP status or `cube`; since 0.68.0 with `side`, `error` and `parameter` (`param_sets_without`) or `gold_columns_missing` as in `v1:<gold>` when the first error is about such a name; a gold query that could not be planned gives the plan problem as in `v1:<gold>`: `members_not_in_model`, or `bindings_failed` with its error type and any SQLSTATE); `not_run` (`closure_not_passed`) |
| verify | `v3:total:<member>` | the Cube total equals SQL computed from the configuration (or the closure table); the total of a measure is compared in the form of its kind, so a `min` or `max` over a time column as a time | `fail`; `error` (since 0.67.0 also `expected_check_missing`: the configuration asks for this check and the run left it out; section 7 names the checks it covers); `not_run` (`closure_not_passed`) |
| verify | `v3:additive:<member>:<member>` | the groups of the measure by the ontology class column of a cube joined through many_to_one / one_to_one steps only, the NULL group included, add up to its total, and the NULL group equals independent SQL over the measure source (`null_group_equal`: an anti-join, or the matched rows without a class when Cube roots the query at the dimension's cube) | as `v3:total:<member>`; a join path with a one_to_many or unknown step gets no check, only a `not_proven` line (not applicable) |
| verify | `v3:pair:<member>+<member>` | the two measures queried together equal the same measures queried alone, per key; since 0.25.0 a pass that compared no key has `empty = true` and is listed in `not_proven` | as `v3:total:<member>`; since 0.9.0 also `not_run` (`keys_not_answered`): a chunked or (since 0.10.0) sampled test whose Cube answers left out keys it asked for; a key that a measure has no row for is no such key since 0.68.0 (`no_row_keys`, found by `v3w:pair_witness`) |
| verify | `v3w:pair_witness:<member>+<member>` | since 0.11.0, by default since 0.68.0 (`verify.existence_witness`), for a sampled or chunked `v3:pair:<member>+<member>` test: every asked key the together answer holds but an alone answer leaves out has no row satisfying the measure's `cube_gen.where_sql` in two PostgreSQL reads that bracket Cube's queries, and its together value is empty, which is NULL or, for a distinct count, 0 (`absent_no_facts`); passes with nothing absent when every key was answered | `fail` (`absent_with_facts`: a row in both reads, for the closure `qty` a closure row; `witness_value_mismatch`: no row but a non-empty together value); `not_run` (`witness_incomplete`: a key missing from the together answer, a failed cast or statement, a change between the two reads; `pair_error`: the witnessed pair test is an `error` after its key read). Since 0.68.0 the pair test counts a key whose every absence is `absent_no_facts` as answered, and any other label leaves it `not_run`; an unfiltered pair test (or one whose key read failed) gets no witness, not even when it errors |
| verify | `v3:closure_oracle:<h>` | raw edges independently recomputed in Python match every stored closure pair's exact quantity, logical path count and minimum/maximum depth in one read-only REPEATABLE READ snapshot | `fail` on differences, error-mode cycles or an exceeded configured depth; `error` on query failure or an internal oracle defect (`scc_removal_left_cycle`); `not_run` for a failed build gate (`closure_not_passed`), parent and child columns of two types or of a type or collation that Python does not compare as PostgreSQL does (`unsupported_key_type_or_collation`), a key that is NaN or infinite (`unsupported_key`), a quantity that is `real`, `double precision`, NaN or infinite (`unsupported_quantity`) or exceeded resource bounds (`budget_exceeded`; since 0.68.0 the size limits are `verify.closure_max_lines`, `closure_max_nodes`, `closure_max_pairs` and `closure_max_operations`, and `doctor` and `build` warn about a hierarchy above them). In `on_cycle = report` mode the oracle removes the edges inside strongly connected components itself and records `cycle_handling`, `dropped_cycle_edges` and `cycle_nodes` (informational, never compared with build's statistics); a pass that removed edges is listed in `not_proven` |
| pairs | `pair:<member>+<member>` | shape_q internal V3 pair-test item id (suite item id, not a top-level result check; grouped here so the prefix is catalogued) | internal item id only; never emitted as a result check |
| verify | `v4:<operator>:<target>` | the mutant was killed: a replayed suite item failed against it (`killed_by`). The item can be a gold item or a V3 item; `detection` says which kind (`authored` only when a gold item a person wrote failed). With `verify.gold_observation = "require"` only an `authored` kill passes, or a kill `verify.accepted_gaps` lists | `fail` (it survived; in require mode also a kill whose `detection` is `generated_only` or `unattributed`, with that `reason` and `killed_by` kept); `error` (`suite_error`, `startup`, `cube`, `write`, `model_mismatch`, `witness`); `not_run` (`closure_not_passed`, `suite_incomplete`: a survivor of a suite with items left out, and in require mode also such a kill). Equivalent and not applicable mutants get no check, only a `not_proven` line |
| verify | `v4:suite` | never passes | `not_run` (`no_passing_suite_item`): no suite item passes on the unmutated model |
| verify | `scope:v1`, `scope:v2`, `scope:v3`, `scope:v4`, `scope:gold:<gold>` | never pass | `not_run` (`excluded_by_only`, `excluded_by_gold`): the part or gold query a narrowed run left out |
| verify | `gold_values` | since 0.67.0, in both modes, one check on a full-scope run in which a gold query ran (since 0.68.0 also for a configuration with measures and no gold query, shape, hierarchy or data rule view, unless `verify.accepted_gaps` lists every measure): every measure those gold queries compare had a value in at least one comparison, and at least one comparison had a row. A value is a Cube value that is not NULL, read before `zero_if_null` makes it 0, or a gold value other than NULL and 0; for a `count`, `count_distinct` or `ratio` measure 0 is no value, because nothing was counted. The detail counts `measures` and `gold_queries`; what `verify.accepted_gaps` lists is named in `accepted_empty` or `accepted_empty_gold` and in `not_proven` | `not_run`: `no_values_compared` names the measures (`empty`); `no_rows_compared` names the gold queries (`empty_gold`) when every comparison of the run had zero rows on both sides; `no_gold_queries` names the measures (`empty`) of a configuration that has nothing else, because Cube was compared only with SQL made from the same entries. Never `fail`: nothing was found wrong, nothing was compared. A measure that no gold query compares, or whose gold queries did not run, is not judged here (N4, or the check of that gold query, names it) |
| verify | `gold_lineage:deployed_relations` | optional PG17 check of declared base relation kinds and direct view-to-relation edges against one catalog snapshot | `fail` for a mismatch, `not_run` for incomplete coverage without a known mismatch; details contain counts only |
| verify | `gold_evidence:<element>` | opt-in (`verify.gold_observation = "require"`), full-scope runs only, one per measure, hierarchy and `ontology.class_column` (`<element>` is `measures.<m>`, `hierarchies.<h>` or `ontology.class_column`): no facet of the element is a gap (each is compared with rows holding values by an authored gold query, detected by an authored V4 kill, or accepted by `verify.accepted_gaps`); the detail counts `facets`, `with_evidence`, `accepted`, `gaps` and names `operators_not_selected` | `fail` with the reason of the first gap that does not make it `not_run` (`no_values`, `no_rows_compared`, `generated_text`, `filter_only`, `no_gold_reads`, `not_detected`); `not_run` when every gap is `gold_not_run`, `not_in_model` or `no_effect_on_data` (reason: the first of them), or the element has no facet in the model (`not_in_model`) |
| report | `stage:<name>` | the stage (`doctor`, `demo`, `build`, `reason`, `cube`, `verify`) ran, is current and passed | its own status; `not_run` with `reason` `missing` (a required stage without a result) or `stale` (`after`, `why`; since 0.67.0 also `names`, when the database, the source data or a generated table, view or file is not the one the stage worked on) |
| report | `report_publication` | never passes; only with `[semantic_preflight]` | `error` (`protected_or_changed_output`): the report could not be written safely beside the selected input files |
| report | `assumptions:permitted` | opt-in (`--permitted-assumptions`): every active closed-enum trust assumption derived from structured stage receipts belongs to the caller's allowlist | `fail` (`disallowed`, `active`, `permitted`); omitted when `--permitted-assumptions` is not passed |
| report | `epistemic:wiring` | opt-in (`--epistemic-audit`): no unknown unwired stage directory under `--out` and no check ID in a verdict-included stage missing from `evidence.RULES` | `fail` (`unwired_unknown`, `unclassified_check_ids`, `complete`); omitted when `--epistemic-audit` is not passed |
| report | `contracts:lock` | since 0.52.0, opt-in (`--spec-lock FILE`): current `--config` and gold SQL declarations match the pinned specification lock | `fail` on lock integrity failure or declaration drift; `not_run` (`config_required`) when no configuration is loaded; omitted when `--spec-lock` is not passed |
| cube-install | `cube_install:npm_ci`, `cube_install:native_sha256`, `cube_install:extract`, `cube_install:smoke` | each install step passed | `fail` or `error`; the steps after a failed one are `not_run` |
| cube-install | `cube_install:already_installed` | an install matching the pins and this checkout's adapter files exists, so nothing was reinstalled | none |

| decisions | `decisions:options`, `decisions:selected`, `decisions:covered`, `decisions:digest`, `decisions:log` | since v0.61.0, ASTRA `[decisions.<id>]`: every decision has a selectable option, every `decision =` reference names a non-excluded option, unreferenced decisions are disclosed (informational), and `--decisions-md` writes a separate human log | `fail` when a decision has no option left to select (`decisions:options`); an entry that selects an excluded or unknown option is refused when the configuration is read (exit 2); `not_run` (`no_decisions`) without `[decisions]`; result holds ids, counts, closed enums and `reason_sha256` only |
| claims | `claims:shape`, `claims:quote`, `claims:artifact`, `claims:lock` | since v0.61.0, ASTRA `[[prior_insights]]`/`[[findings]]`: exactly one of DOI/URL/artifact per evidence item, `quote.exact` found byte-for-byte in a pinned local `[[claims.sources]]` file, artifact SHA-256 equal to the claims lock, optional `--write-lock` | `fail` on a quote mismatch or artifact drift; `not_run` (`quote_source_unavailable`, `artifact_missing`, `artifact_unpinned`, `claims_lock_unavailable`); repeated quotes without prefix/suffix are `ambiguous_quote` (`needs_confirmation`); no network call |
| universes | `universes:derivation`, `universes:stale` | since v0.61.0, ASTRA `[universes.<id>]`: `derived_from` inheritance covers every decision without cycles and only non-excluded options; under `--out-root`, checks whose recorded `selection_sha256`/`delta_sha256` changed are `NOT_RUN:stale` (`universe_base_changed`) | never `fail`: cycles, unknown universes, excluded options or missing decisions are refused when the configuration is read (exit 2); `not_run` (`no_universes`, `out_root_missing`) |
| census | `census:scan`, `census:name_collision`, `census:reference_scope`, `census:output` | since v0.61.0, SpannerCG-style repository census: closed exclusion buckets (fixtures and generated outputs excluded by default, `--include-fixtures` opt-in), no collision between authored and fixture/generated names, gold SQL fixture-only references disclosed | `fail` on a name collision; `error` when `census.json` cannot be written; results and census.json hold logical labels, sizes, SHA-256 and bucket counts only, never paths. Since 0.68.0 the name of the configuration file does not count (a second `crosscheck.toml` in a folder of tests is ordinary), no file of the configuration collides with itself when the project lies in a folder of examples or tests, capital letters make no difference, and the console prints the colliding files with their path below `--root`; with `--include-fixtures` the names in folders of tests and examples are not compared, which the console says |
| impact | `impact:config`, `impact:output` | since v0.61.0, blast-radius diff of `--config` against `--config-new`: changed closed path addresses mapped to check id prefixes and gold ids, since 0.68.0 also the gold queries that read a changed measure, entity or hierarchy. Since 0.68.0 the stages to run again are those whose results `report` stops counting (`report.staleness`), so any change of the configuration file, also of a comment, means every required stage, and a change of gold SQL alone means `verify`. With `[semantic_preflight]` that stage is one of them, also when only its contract or plan changed. A file without an entry that differs (DDL of `[verify.gold_lineage]`, data revision query, contract, plan) is named in a `NOT PROVEN` line | `error` when `blast_radius.json` cannot be written; no configuration value text is recorded |
| error-report | `error_report:worst_case`, `error_report:self_drift`, `error_report:verdict` | since v0.61.0, FlashProve numeric error report: L-inf worst-case error (`max_abs_error`, `p50`/`p95`/`p99`/`p99_5`) beside a self-drift baseline; `within_self_drift` or `exceeds_self_drift`. Since 0.67.0 the numbers are compared exactly as the file writes them; only the reported figures are rounded | `fail` when worst-case `p99_5` exceeds the self-drift `p99_5`; `not_run` (`undetermined_no_baseline`); `error` (`invalid_input`) on malformed, duplicate-key or non-finite input. Since 0.67.0 `config_ref` holds the place in the file (`pairs[1].key`, `self_drift[0]`, `line 3, column 7`) and `problem` the rule it breaks, never a value |
| guardrail | `guardrail:commit`, `guardrail:receipt` | since v0.61.0, FlashProve Proof of Safeguards: `commit` writes down the hashes of the configuration, gold SQL, engine, rules and safeguard rules and the scope of the run that follows; `receipt` binds executed check ids, outcome counts and stage inputs to that commitment. Since 0.67.0 it passes only for the committed run: the current files match the commitment, `build`, `cube`, `verify` and, where the configuration needs it, `reason` have a check that passed or failed, every recorded stage ran with the committed files it depends on (configuration, engine and data revision query; `verify` also the gold SQL, `build` also the data-rules file whose views it creates), and `verify` and `reason` ran the committed scope | `fail` with the reason: `commitment_mismatch`, `no_check_executed`, `stage_not_executed`, `stage_inputs_differ`, `scope_differs`, `commit_format_invalid`, `file_of_another_kind` or `receipt_unwritable`; `commit` is an `error` for a scope that no run of the configuration can have (`scope_unknown`, `operators_not_configured`). A receipt proves execution, not that a check passed, not safeguard effectiveness and not when the commitment was written; the console says so for a passing receipt only |
| constant-sensitivity | `constant_sensitivity:plan`, `constant_sensitivity:output` | since v0.61.0, PFE altered-constant case plan: deterministic straddling cases per configuration constant (closed kinds `shape_bound_shift`, `filter_scale`, `date_window_shift`, `ratio_scale`, `inequality_flip`), and which of these constants a gold query writes itself. Since 0.68.0 it passes only when at least one was found there | `not_run` (`no_mutable_constants`, `no_constant_in_gold`: nothing was looked at; the demo gives this); `error` when `plan.json` cannot be written; constant values are hashed only |
| constant-sensitivity | `alter:<kind>:<target>` | since 0.68.0 `<kind>` is always `in_gold`: a gold query compares a column of the same name with the same value (or writes the same date, or, in a query that reads the measure, the number of a factor in `terms` or of `scale`). An independent query does that, so it passes with a `NOT PROVEN` line that names the entry and the gold ids; an entry that no gold query was found to use is named as not looked at. Until 0.67.0 such a query failed as `hardcoded_constant`, the others passed as `sensitive`, and `inert_expectation` was disclosed | nothing: the stage changes no constant and runs no query, so no mistake can fail it; whether gold SQL and Cube agree is V1's check. It never changes default V4 mutation operators |
| reason | `reason:subset:jena:<group>` | since v0.61.0, opt-in `reason --subset-acceptance` with `--jena`: pySHACL's accepted set is a subset of Jena's accepted set over the same value group | `fail` when Jena flags a violation pySHACL accepted (`fast_accepts_not_in_reference > 0`); reference-only acceptance is disclosed in `not_proven`, not a failure |

The optional plan comparison emits the dotted check IDs `plan_compare.consistency`,
`plan_compare.prepared_cache` (since 0.55.0, opt-in `--prepared-cache`),
`plan_compare.raw_metadata` (since 0.55.0, opt-in `--raw-metadata`),
and `plan_compare.cleanup`. Consistency passes only when the same bounded
declarative synthetic query returns equal complete typed row bags under observed
sequential and index plans. A disagreement fails; unavailable PostgreSQL,
insufficient plan diversity, empty coverage or exhausted bounds are `not_run`.
Execution failure, changed inputs and connection cleanup failure are errors.
Neither check adds default report authority, global equivalence or a minimality
claim. See [the exact diagnostic contract](plan-compare.md).

Repair case ordinals and six worker gates are composed dynamically; the catalogue test resolves their format-prefix concatenation.

## 7. Verification semantics

**Independent runtime checks.** Standalone `cube-replay`, `tlp` and `shacl-corpus` use synthetic inputs and
retain separate Result stages. Their successes never promote real-data V4, operational V1–V5 or the global
report's coverage. Each preserves explicit `not_proven` scope limits, and missing engines, partial
comparisons, timeouts and malformed output cannot pass.

Cube replay uses the existing compiler and mutation implementation, runs both actual Cube models, and
requires original/gold agreement plus mutant/gold disagreement. Its dedicated database is selected only
through `SXC_CUBE_REPLAY_DSN` or `--dsn-env`; explicit `--allow-scratch-schema` permits creating and
removing this invocation's private synthetic schemas. Schema names and OIDs are recorded for scoped
cleanup. A fixture is saved only after successful comparison and cleanup; hashes bind its operator,
generator, seed and exact data. This does not certify arbitrary supplied SQL or production models.

TLP evaluates a strict versioned relation/predicate/COUNT-or-SUM specification on bounded synthetic
fixtures, materializing each relation and predicate for a stable comparison. TRUE, FALSE and NULL
partitions must preserve duplicates and NULL-sensitive aggregates, including empty/all-NULL SUM.
Exact decimals never pass through floating point. Spec and replay hashes are checked before retaining
evidence. Trusted SQL and custom functions retain the counterexample trust boundary: a read-only
transaction and fixture CTEs do not constitute a SQL sandbox or prove business-query correctness.

The SHACL corpus uses the production shape generator and RDF exporter, with independent literal
expectations for class, bounds, NULL/no-triple, decimal, combined class+bounds and colliding value-group
cases. Actual pySHACL and Jena must each match focus/path/component/severity/value multisets; result
blank-node names, source-shape labels and diagnostic messages are ignored. Missing reports are distinct
from valid conforming empty reports. Both engines have bounded stdout/stderr, a per-case deadline and
owned descendant cleanup. Jena is an external optional runtime; the verified Jena 6.3.0 test distribution
uses a Java 21-compatible runtime, while HermiT's main Java 11 minimum is unchanged. Since
0.9.0, `--w3c-suite` takes expected reports from the W3C SHACL core test suite instead, so they cannot
share a mistake with the fixed corpus. Both engines validate the suite's own shapes and data graphs: the mode
checks engine conformance on the components sxc emits, not sxc's exporter, so it complements the fixed corpus
(run both) and says so in `not_proven`. Only approved entries inside the sxc profile run: the components and
severities `shapes.shapes_ttl()` emits (sh:class and the three numeric bounds, one Violation or Warning
severity; since 0.11.0, also sh:lessThan and sh:lessThanOrEquals with an IRI value on property shapes,
which `reason` generates for `verify.shacl_pairs`) on IRI focus nodes, through sh:targetClass, sh:targetNode, implicit class targets or node-level
shapes, with no path or one IRI path; everything else is `not_run` with a reason id. The suite is pinned by a
SHA-256 over the sorted relative paths and bytes of the files read; a different digest runs no engine unless
`--allow-unpinned-suite`, and then the `not_run` check `w3c:suite` keeps the stage from passing. It is read
at test time, never vendored. Details and scope
are in `docs/cube-replay.md`, `docs/tlp.md` and `docs/shacl-corpus.md`.

**Literal expected rows (`expect`).** When the gold SQL and the configuration share a
mistake they agree and V1 passes. `[[gold.expect]]` cases add rows a person wrote from the business
specification for a small fixture, the literal expected-row form of dbt and SQLMesh unit tests; closures are
recursive and cannot be mocked, so both sides really run. `expect` is the first stage that runs the operational
gold entries and model on other data, so it keeps the standalone rule: it is reported separately, `report` never
reads it, and no pass widens operational V1–V5 or report coverage.

- Guards before anything connects: a configuration without cases is `expect:cases` `not_run`; otherwise
  `--allow-fixture-database` is required (exit 2), the `--dsn-env` value must be a variable name (exit 2) and the
  variable (`SXC_EXPECT_DSN`) must be set (exit 3). The fixture DSN is refused (exit 2, no value printed) when it
  is, equals, or names the same host, port and database as, an operational DSN variable (`source.dsn_env`,
  `source.owner_dsn_env`, `cube.dsn_env`) set in this environment. Another name for the same server is not
  detected, so the fixture must be a dedicated database: `expect:fixture` records `operational_variables_compared`,
  and `not_proven` says what was compared and names the variables that were not set.
- The user loads the fixture (the source tables and a few rows, for example `examples/expect/fixture.sql`); sxc
  never runs fixture SQL and creates no scratch schema. The fixture's source tables are fingerprinted first
  (`fixture_sha256`); a case whose optional `fixture_sha256` pin differs is `not_run` (`fixture_mismatch`). A copy of
  the configuration whose DSN variables all name the fixture variable (data revision and runtime probes off) runs
  `stage_build.run` and `stage_cube.run` into `<out>/expect/`: build writes its views and closure tables into the
  fixture database's output schema (what the consent permits), where they stay until the next run rebuilds them, and
  the operational `build/` and `cube/` results are never touched. All cases of all gold entries share the one fixture
  database. `expect:build` mirrors the closure checks (shape results are counted, not gated) and `expect:cube` the
  `cube:meta` check with its Cube version and planner.
- The inner cube stage starts Cube for `cube:meta`; one more Cube process then serves the cases. For each case the gold SQL (READ ONLY, bound parameters) and the
  gold's `cube_query` run with the case's `params`; a Cube row without a requested member is an error. Each side is
  compared with the expected rows by `compare.compare_rows`, typed by the model's member kinds: gold strictly (its
  SQL coalesces the `zero_if_null` columns itself, and a column it does not return never matches a NULL), Cube
  with the declared `zero_if_null` equivalence, and gold with Cube as in V1. A partial case compares only the
  columns its rows name.
- `expect:<gold>[<i>]` passes only when both sides equal the expected rows. It fails with `reason`
  `common_mode` when gold and Cube agree with each other but not with the rows of an authored case, `regression`
  when they agree but not with captured rows (only authored rows with a `spec` decide `common_mode`), and
  `gold_mismatch`, `cube_mismatch` or `both_mismatch` when they disagree; `gold_equals_expected`,
  `cube_equals_expected` and `gold_equals_cube` say which side matched. Counts follow `compare_rows` per pair
  (`gold_vs_expected`, `cube_vs_expected`, `gold_vs_cube`). A side that cannot run is `error` (type, SQLSTATE or
  HTTP status); so are expected rows whose keys are equal in their typed form (`expected_duplicate_keys`). A case is
  `not_run` when a closure it uses did not pass (`closure:<h>` or `closure_apply:<h>`; `closure_not_passed`), Cube
  did not serve the model (`cube_not_passed`) or its members did not pass `cube:gold_members:<gold>`
  (`gold_members_not_passed`); every `not_run` case gets a `not_proven` line. The next action for `common_mode`
  starts with checking that the fixture rows and the expected rows follow the cited specification: a wrongly loaded
  fixture gives the same verdict, and changing the gold SQL and the configuration to match it would create the shared
  mistake this stage looks for. Captured rows need not cite a specification and come from a run, so the next action
  for `regression` starts with checking that the loaded fixture is the one the rows were captured on (compare
  `expect:fixture`'s `fixture_sha256` with the case's pin, or pin it).
- `expect:fixture` hashes the row count and an in-database md5 of every source table before the build, and of every
  source and built closure table before and after the cases, each digest in one REPEATABLE READ snapshot. While the
  cases run, a second session holds SHARE locks on those tables (as `cube-replay` does), so a writer waits; locks
  that cannot be taken (for example a role without UPDATE, DELETE, TRUNCATE or MAINTAIN, or a conflicting lock held
  past `source.statement_timeout_ms`) are recorded (`locked: false`) and disclosed in `not_proven`. A changed digest
  (`fixture_changed`) or a failed fingerprint (`fingerprint_failed`) is an error and turns every passing case into
  `not_run`. The digests show equality at those points, not one shared snapshot, cover only the entity and built
  closure tables, and the gold SQL and Cube read in separate sessions; `not_proven` says so. `fixture_sha256` covers
  the source tables only and is not salted, so the result can confirm guessed fixture rows: keep the fixture
  synthetic. A case stores it as a pin compared across runs and databases, so each digest orders the row text by
  `COLLATE "C"` and fixes `TimeZone`, `DateStyle`, `IntervalStyle`, `extra_float_digits`, `bytea_output` and
  `lc_monetary` with `SET LOCAL` in its transaction: a pin depends on the source tables' names, their rows and the
  order and types of their columns (and on the database encoding for text outside ASCII), not on the database's
  default collation or the session's settings. The digest format is versioned (`sxc-expect-fixture-v2`).
- Captured passes carry `independent: false` and a `not_proven` line: their rows come from a run, not from a
  specification, and a pass of captured cases only says so in its next action. Authored rows are independent only as
  far as they follow the cited specification. Results hold counts, ids and the fixture hash, never rows, parameter
  values or DSNs. The cases live in the operational `crosscheck.toml`: editing one changes `config_sha256`, so
  `report` treats earlier operational results as stale until they are rerun.

**Independent closure oracle.** V3 also reads raw edge lines and the closure table in a single
read-only REPEATABLE READ transaction, before starting Cube. A reverse-topological Python fold
computes expected results with exact rational arithmetic, without invoking the builder's SQL or
reading its temporary tables. Duplicate parent/child lines form one logical edge with summed
quantity: path counts count paths through those logical edges. SQL SUM ignores NULL products and
an all-NULL sum remains NULL. Null endpoints are omitted, as in build. Both minimum and maximum
depth are compared. Empty input is explicitly disclosed as lacking nonempty coverage.

The fold goes from the leaves up. It compares the pairs of an ancestor as soon as its descendants are complete and gives
up the descendants of a node when its last parent has read them, so it never holds every pair twice. Quantities are
whole numbers over a common denominator (D^k for a node with paths of up to k steps), which is as exact as
`fractions.Fraction` and several times faster; when such a number could reach the size limit, the fold uses fractions and
asks after every number.

This check is bounded, not sampled. Since 0.68.0 the limits are keys of `[verify]` (`closure_max_lines`,
`closure_max_nodes`, `closure_max_pairs`, `closure_max_operations`): 1,000,000 raw lines, 200,000 nodes, 2,000,000
stored/expected pairs and 30,000,000 counted operations by default, and at most ten times that. They were fixed at
50,000, 10,000, 100,000 and 2,000,000 before, less than the bill of materials of a company. The defaults keep the Python
process below 2 GB and the re-calculation below three minutes; [config.md](../skills/semantic-crosscheck/references/config.md)
has the measured numbers. The numeric-size bounds stay in `closure_oracle.Limits`.
No matching prefix can pass when a limit is exceeded: the check is `not_run` (`budget_exceeded`), and the next step names
every key to raise with a value that is enough, also when another check failed. The keys hold for every hierarchy, so two
hierarchies above the same limit ask for the same value, the larger one. `closure_limits` says it before that:
`doctor` counts lines and nodes, `build` knows pairs and operations as well, and both print one `WARN` line per hierarchy
that `verify` will not be able to re-calculate, without changing a status; their next step repeats what to do, because the
`WARN` line is not part of `result.json`. The number of operations follows from counts
that PostgreSQL gives: one per line, two per edge, one per descendant that an edge hands up and one per pair, and for
the search for cycles at most three per node and four per edge.
A raw cycle fails in `on_cycle = error` mode.
In `on_cycle = report` mode the oracle reproduces build's rule independently: an iterative (non-recursive)
Tarjan search, charged to the operation budget, finds the strongly connected components of the logical
edge graph; every logical edge whose parent and child share a component (self-loops included) is removed
and the rest is folded as above, depth limit and NULL semantics unchanged. A cycle left after removal is
an internal `error`, never a pass. `dropped_cycle_edges` and `cycle_nodes` are informational; the verdict
is the exact closure comparison, not agreement with build's counts, and a pass discloses the removal in
`not_proven`. Only endpoint types whose equality is the same in Python and in PostgreSQL are supported
(`closure_oracle.KEY_TYPES`), and both ends need the same type and a deterministic collation. Since 0.68.0 that includes
`character(n)`, read through a cast to `text`, which removes the trailing blanks that PostgreSQL does not compare, and a
domain, which compares like the type under it. citext, floating-point keys, two different types and a nondeterministic
collation are refused (`unsupported_key_type_or_collation`), and `doctor` and `build` say so in a `WARN` line that names
the column, its type and the view to write. They say the same about a quantity in `real` or `double precision`, whose sums
have no exact value (`unsupported_quantity`). A NaN or an infinity in a `numeric` column is a value, so only `verify` finds
it. These database-only checks are not replayed as V4
Cube mutation suite items. They do not create a shared snapshot with Cube or other stages.

**Synthetic OWL definition witnesses.** `reason --synthetic-witnesses` adds separate small graph
checks for the configured definition kinds. Expected memberships and closure pairs are specified
independently of both translations; SQL relation bindings become bound-value CTEs and HermiT keeps
the configured ontology axioms. These are logical translation checks on synthetic text keys,
not tests of all production column types. Nonmember controls express lack of entailment, never
explicit OWL negation. An impossible positive example is not repaired by removing an axiom.
Synthetic success leaves real-data empty-class `not_proven` entries intact.

**Operator-directed SQL fixtures.** `counterexample --mutation-operator` uses small deterministic
templates on the fixed four-table synthetic schema, instead of the ordinary scenario generator.
Original and mutant SQL must return different successful answers to establish a distinction.
When `--gold-sql` is supplied, gold observation also requires original/gold agreement and
mutant/gold disagreement. The same condition is preserved while shrinking; query errors and
invalid fixtures are not detections. SQL, operator, generator, seed and exact integrity-profile
bytes are bound in replay. This command neither verifies that supplied queries came from the
selected Cube operator nor changes the real-data V4 verdict. SQL that names a relation outside this
schema is refused before it runs; a function that it calls can still read real data, so use a dedicated
test database.

**V1/V2 compare.** Gold rows come from the gold SQL (read as UTF-8 with or without a BOM, one prepared
statement, bound parameters, read-only transaction; the parameter names `stream` and `types` are reserved). Cube
rows come from `cube_query` after substituting every string equal to `:<param>` (also inside lists and tables).
A parameter that the entry does not declare is an error on both sides, and the detail names it (since 0.68.0): for the
SQL the reading of the driver decides, so a cast, a string or a comment holds none.
`map` renames Cube members to gold columns and must cover exactly the queried members. Each mapped column is
compared in the form of its Cube member type in `cube/model.json`:

| Member type | Canonical form |
|---|---|
| `string` | text exactly as written: `'1.10'` differs from `'1.1'`, `'1e3'` from `'1000'`, `'true'` stays text; a gold value that is not text takes its untyped form |
| `number` | exact decimals: `'2.50'` equals `2.5`, `'1e3'` equals `1000`; no tolerance, except in a column with `decimals` (below) |
| `time` | `YYYY-MM-DDTHH:MM:SS.mmm` in UTC: a date equals its midnight, an aware timestamp is converted to UTC, Cube's `YYYY-MM-DDTHH:MM:SS.mmm` is parsed (naive values count as UTC); digits finer than a millisecond are cut off on both sides, because Cube does not return them |
| `boolean` | booleans; the texts `true`/`false` and `t`/`f` become booleans |

**Rounded columns** (since 0.68.0). `decimals` names the gold columns that the gold SQL rounds. Two numbers of such a
column are the same when they differ by at most half a unit of that decimal, the limit included: with 2 decimals 12.345
agrees with 12.34 and with 12.35. A millionth of the unit is added to the limit, because the model divides every row and
a rounded quotient loses its last digits: 20, 20 and 23 minutes add up to 1.04999999999999999999 hours, the gold SQL makes
1.1 of 1.05, and both are right. A difference of 0.501 units still fails. `decimals` is required for a column that shows an
`avg` or `ratio` measure or one with a `divisor`, because PostgreSQL gives a quotient of two numerics as many decimals as its inputs suggest, so two right ways to write it end in other
digits. A column with `decimals` counts a gold value for `value_rows` only when it differs from 0 by more than that
limit, and each such column of a gold query that ran gives one not_proven line, `gold:<g> <column>: compared to 2
decimals`. Every other column stays exact.

**Periods and clocks** (since 0.68.0). A time dimension with a `granularity` is mapped as `<cube>.<member>.<granularity>`.
Cube answers with the timestamp at the start of the period; the gold value may be a date, a timestamp or a moment
(timestamp with time zone) at its start, and `periods.period_start` gives them one form. A value inside the period names
no period and equals none. A moment is read on the clock of the zone (the `timezone` of the measure, else that of the
query, else UTC) and, when it starts no period there, on the clock of the server, because `date_trunc('month', <date>)`
is midnight in the time zone of the session. A gold column that maps the `ts` of a measure with a `timezone` is read on
the clock of that zone as well.

**What `cube` says about the source** (since 0.68.0, `measure_checks`). None of it changes a status.

- One query per measure with a text column in `filter` or `filter_not` counts the rows with another spelling of a filter
  value (`cube:filter_spelling:<measure>:<column>`, section 6). When no measure has such a row, one not_proven line says
  that nothing in this data shows whether other spellings count; no check of any stage could.
- Cube and PostgreSQL write the last digits of a `real` or `double precision` number differently, and those of a sum depend on
  the order of the rows, so two right queries can disagree. One not_proven line names the measures with a `sum`, `min` or
  `max` of such a column. An `avg` and a sum with a `factor` or a `divisor` are calculated in `numeric` and are not named.
- A `date_column` or a day in `filter_range` over `timestamp with time zone` without a `timezone` gives days in UTC. One
  not_proven line names these measures.

Measures are numbers unless their type is `string`, `time` or `boolean`; members without a known type are
compared untyped (decimals normalised, numeric-looking text folded, other text exact). A value the type cannot
read keeps its untyped form and so differs from every value the type did read. Rows are matched on the canonical
key and a duplicate key on either side fails. For matched rows every column must be canonically identical; the
only declared equivalences are `zero_if_null` (a Cube NULL counts as 0 for those columns) and `decimals`. Both sides empty is a
pass with `empty = true`. A gold query whose Cube members belong to a hierarchy whose `closure:<h>` did not pass
in `build` is `not_run`. Detail keys: `gold_rows`, `cube_rows`, `matched_rows`, `missing_in_cube`,
`extra_in_cube`, `duplicate_keys_gold`, `duplicate_keys_cube`, `mismatched_columns`, `empty`,
`declared_null_as_zero` (V2 adds `bindings`, `failed_bindings`, `error_bindings`, `empty_bindings`,
`rows_compared`, the `stratum_size` of a stratum of the hierarchy and the positions of failed bindings).

**After a difference.** The console line and `report.md` name the columns that differ with their counts, the highest
count first and at most five (`mismatched_columns: on_hand=12, consigned=3`). `next_safe_action` names the entry of
`crosscheck.toml` behind them, not the gold query that noticed (`next_step.py`): `map` leads from a column to its Cube
member, and the member's cube to `measures.<m>`, `hierarchies.<h>` or `entities.<e>`. Rows on one side only lead to the
entries that decide which rows the query returns; the `filters` and `timeDimensions` of the gold query decide that as
well, so the step names them after the entry. What the run already knows narrows the candidates:

- An authored gold query of the same run confirms an entry when it returned the right rows and compared values of the
  member without a difference, so many that a difference of this size would have shown (the chance that all of them miss
  it is below 5%). A measure is confirmed in parts: `date_column` only by a query that filters by date, `closure_join`
  only by a query through the closure, the other settings also by another measure with the same definition. A column of a
  node table is confirmed only by a query that uses it. The nodes at one end of a closure confirm nothing about the node
  table seen from the other end, which holds other nodes; both ends together confirm the table when most of its rows
  differ.
- A lookup, and the table that it finds, is confirmed by another measure that reads it and is a sum, a count or an average.
  A smallest, a largest or a distinct value often stays the same when a wrong key column finds other rows. When two gold
  queries differ in measures that read the lookup, none of these measures confirms it in a third one.
- The entry that explains the most differences of the run comes first, and every entry is named once. When the same
  member differs in two gold queries, its entry is named although a third query confirms it: one wrong entry is likelier
  than two wrong gold queries. Lookups that explain the same differences are named together, because a factor and a
  divisor often come from two of them. A table is named with the lookups that find it: a wrong key column finds wrong rows
  of a right table.
- The first differing comparison of up to five gold queries is repeated with one thing changed in memory: columns moved
  into or out of `zero_if_null`, the members of two differing columns exchanged in `map`, one column reading another
  member (the value of another measure, another depth or count of the closure), ancestor and descendant exchanged. When
  that removes the difference, the step says so ("tried on one comparison"). No status depends on it. Every other member
  costs one more Cube query, so at most six are tried per gold query, and a column has to hold at least three values
  before its agreement counts.
- When Cube returned no value of a measure in any row of the run while the gold SQL has some, the step says so and puts the
  filters first (since 0.68.0), because a misspelt filter value selects nothing. For a `combine` measure they are the
  filters of its parts, for a `ratio` those of its denominator (without a numerator it is 0). The old order stays for a
  measure without a filter, for one whose rows join no node (`orphan_rows` of the additive tests), and while the key of
  its node may be wrong.
- A measure over a `real` or `double precision` column comes first when no such change explains its difference and the
  values of the run are nowhere further apart than last digits are: by 1 part in 10^9, or in 100 for `real`, whose sums
  PostgreSQL adds up in single precision (over a million rows of 0.1, two right ones were 0.95 % apart). For values
  below 1 the limit is that part of 1 and not of the value, so there it also covers larger errors. Both
  sides can be right then. The step names the column and its type and asks for a view that casts
  it to `numeric`, as the table of the entity and in the gold SQL. A larger difference or a value on one side only has another
  reason, and the step names the entry. A `factor` counts like the column, because gold SQL can multiply in double precision.
  `v3:total` and `v3:additive` do the same for the column alone (they multiply in `numeric` on both sides), and so does
  the `qty` of a closure when `v3:closure_oracle:<h>` is `not_run` with `unsupported_quantity`, also when a NaN or an
  infinity there ends `v3:additive` in an error (`ValueError`). There is no tolerance, and no status depends on it.
- The key of a node entity (`entities.<node>.key`) comes before everything else when nothing that Cube looks up by it is
  found (`no_value_joined` of the additive tests, `no_key_joined` or no answered key of the pair tests) or, in two gold
  queries or more, every value of the columns looked up by it differs. Two of them have to show it, two measures or a
  measure and a hierarchy, and one of them that finds a row or agrees speaks for the key. When only gold queries show it,
  as in a run without V3, there must be no column by which all that show it look the key up (the table and `by` of a
  measure, or of every part for a `combine` or `ratio`): a mistake in one measure shows in every measure that shares it. A
  sum and a count of one table, or a measure and its ratio, then lead to the entry that they share, and a run with V3
  decides whether it is the key.
- Rows whose key came more than once are not compared, and the step names the side that repeats it. When Cube alone does
  (`duplicate_keys_cube`), that is the `cube_query` of the gold query, its `filters` before its `dimensions`, and then the
  members that `map` gives to `key`: the other differences of that query follow from them. When the gold SQL alone does,
  it is the gold SQL, its joins, `WHERE` and `GROUP BY` first; the step also says what to do when those rows are meant,
  because a column that `dimensions`, `map` and `key` leave out looks the same. When both do, `key` is likely too short.

When the comparisons of the run confirm every entry a query uses, the step names the gold query itself. A comparison
cannot tell which side is wrong, so the sentence keeps the gold SQL as the other candidate.

After HTTP 400 for a gold query, the step names a measure of it first when Cube refused a V3 check of that measure as
well, because a V3 check reads no gold entry; otherwise it names the gold query.

Since 0.23.0 `compare_rows` also counts `value_rows`: per mapped gold column, the matched rows whose gold value has a
value (not NULL, a number other than 0, a non-empty string; every boolean counts, `False` included). It is a count
only, kept out of the V1 and V2 check details and summed per gold query into verify's `evidence` object, because a
Cube NULL counts as 0 under `zero_if_null` and gold SQL often writes `coalesce(..., 0)`: rows can be compared while
no value of a measure was seen. A V1 check with `empty = true`, and a V2 check whose bindings were all empty
(`empty_bindings == bindings`) or whose stratum was empty, compared no row; the `evidence` object lists them
(`zero_row_checks`, or `empty_stratum_zero_row_checks` for a stratum named `empty`). A gold query whose every
comparison that ran had zero rows on both sides gets the not_proven line `gold:<g>: every comparison that ran (<n>)
had zero rows on both sides; ...` (section 8, "Evidence kinds"), whatever its statuses.

Since 0.67.0 it counts `filled_rows` as well: per mapped gold column, the rows of either side, matched or not, that
hold a value. On the Cube side that is any value but NULL, read before `zero_if_null` makes a NULL 0; on the gold side
a value in the sense of `value_rows`. A 0 that Cube returns is a value (the measure had rows and they add up to 0), a
NULL is not (the measure selected no row), and a 0 of the gold SQL alone is not, because it may be a coalesced NULL.
The counts stay out of the check details and of the `evidence` object; the check `gold_values` (section 6) reads them.
Until 0.66.0 an emptied stock table, or a measure filter that selected no row, passed every check and left only
not_proven lines.

**Malformed Cube answers.** `CubeClient.load` accepts an answer only in Cube's load envelope, a JSON object whose
`data` is a list of row objects, and raises `CubeResponseError` for any other HTTP 2xx answer without an `error`
member (an answer with an `error` member, or with an HTTP error status whatever its body, is not a
`CubeResponseError`), for a 2xx body that is not JSON as well (`meta()` leaves such a body to its decode error,
which `cube:meta` reports as its `reason`). `compare.cube_rows` requires every row of a gold query to hold every
mapped member (Cube answers each requested dimension and measure, NULL included) and raises `MissingMember`
otherwise. Both make the check an `error`, never zero rows, a NULL or, under `zero_if_null`, a 0: read as no rows,
such an answer would pass V1 and V2 vacuously against empty gold rows, pass a V3 pair test of at most `PAIR_KEY_CAP`
keys over no keys whatever the source data holds, and kill a V4 mutant against non-empty gold rows. A V1 or V3 check
and an `expect` case carry `cube` = `invalid_response`, and a V1 or V3 check gets the adapter next action; a V2
stratum check counts such bindings by type under `errors` and keeps the general next action, as for its other
binding errors. Every V3 load also checks each returned row for every requested dimension and measure before
canonicalization, including totals, additive groups, pair samples, chunks and NULL groups. Missing members are
`MissingMember`/`invalid_response`; an explicitly present NULL remains valid. The same check applies to their V4
replays, where invalid responses remain suite errors rather than kills. Both sides empty still passes when Cube
really answered an empty `data` list.

**Bindings.** No parameters: one binding in stratum `all`. `param_sets`: stratum `param_sets` with each set.
One swept parameter: `values` (stratum `values`), `values_of = "entity.column"` (every distinct non-null value,
stratum `values`), or `strata` sampled from the hierarchy (k = ceil(sweep_k / number of strata) per stratum,
deterministic order `md5(id || seed) COLLATE "C", id`):

| Stratum | Nodes (node ids = node-entity keys plus edge endpoints) |
|---|---|
| `top` | has children, no parents |
| `mid` | has parents and children |
| `leaf` | has parents, no children |
| `leaf_parent` | has children, and none of its children has children |
| `deep` | has children; ordered by the depth of its subtree (deepest first) |
| `shared` | has at least two distinct parents |
| `empty` | node-entity keys without children |

V1 compares the first binding; V2 compares every binding of each stratum. The statement that samples the strata also
returns their sizes. Since 0.68.0 one `not_proven` line per gold query says `compared 8 of 377 values in top` for every
stratum with more values than k. An empty stratum is `not_proven`, not a failure; a gold query without any binding is
`not_run` (`no_binding`) in V1.

**V3 query shapes** (derived from the model): `total` compares each measure's Cube total with SQL computed from
the configuration (`cube_gen.where_sql`), and the closure cube's `qty`/`pairs` with the closure table (a NULL
count total counts as 0, flagged `null_as_zero`); `additive` checks that the groups by the ontology class column
add up to the total (since 0.67.0 no group at all adds up to a count of 0, so that an empty hierarchy, accepted with
`allow_empty`, does not fail here); `pair` checks that measures queried
together (the closure `qty` with each closure-joined measure, and every two measures joined to the same node
cube) equal the same measures queried one at a time, per key, which exposes join fan-out. Pair-test keys are
typed like V1/V2 keys. A pair test whose key source (the node table key, or the closure end) has more than
`shape_q.PAIR_KEY_CAP` = 2,000 distinct values compares a deterministic sample of 2,000 keys (ordered by
`md5(key || seed) COLLATE "C", key`), read once (the key count and the sample in one `REPEATABLE READ` snapshot)
and filtered with an `equals` filter in each of its queries; the detail gains `sampled_keys` and `total_keys`, and
`not_proven` says `compared 2000 of N keys`. The cap is fixed. The detail also gains the sample's detection bound
`d95_keys`, the smallest D >= 1 with C(N - D, n) / C(N, n) <= 0.05 for n sampled out of N keys (zero-acceptance
hypergeometric sampling, computed exactly on integers), and `d95_rate` = D / N; for n = 2,000 the bound is 6 at
N = 5,000, 29 at N = 20,000, 149 at N = 100,000 and 1,496 at N = 1,000,000. The `not_proven` line keeps its prefix
and adds that a mismatch affecting at least D keys (r%) is detected with 95% probability, assuming the mismatching
keys are independent of the fixed md5 sample order, and that fewer mismatching keys may be missed. Since 0.9.0
it also says that the NULL key group is not compared in a sample: the `equals` filter leaves it out, so
the bound covers the non-NULL keys only. Since 0.10.0, sampled V3 and V4 replay require every requested
key in the together and every alone answer. Confirmed mismatches/duplicates still fail; otherwise missing answers
are `not_run` (`keys_not_answered`). `answered_keys` counts requested keys present in every response, with each
dimension's canonical type. Incomplete samples carry no D95 bound and their not-proven note reports requested
versus fully answered keys without claiming a detection probability. A complete sample retains the existing bound.

The completeness contract is conservative: a standalone measure cube rightly omits node keys with no matching fact
rows, and an answer that lost rows looks the same. Up to 0.67.0 such sparse data was `not_run` above the sampling
cap even without a Cube defect, so `verify` could not pass on more than 2,000 items when a measure had no row for
some of them. Since 0.68.0 the existence witness below supplies the evidence, and a key that it explains counts as
answered. Without that evidence no key counts; the unfiltered path at or below the cap is unchanged.

**Existence witness** (since 0.11.0; limitation M5). With `verify.existence_witness = true` (the default
since 0.68.0) the baseline run gives every sampled or chunked pair test a check of its own,
`v3w:pair_witness:<member>+<member>` (`shape_q.PairWitness`). An alone query reads the measure cube by its own key
column (`SELECT by, agg(column) FROM table t WHERE where_sql GROUP BY by`, no join), so its answer has a row for a
key exactly when a source row with that key satisfies `cube_gen.where_sql(m)`. The witness asks PostgreSQL that
condition directly: `SELECT DISTINCT t.<by> FROM <table> t WHERE <where_sql> AND t.<by> IN (:k0, ...)`, binding
the texts Cube's `equals` filter receives, untyped as Cube's PostgreSQL driver sends them, so PostgreSQL casts them
to the key column's type as it does for Cube (`'01'` finds the integer 1); answers are canonicalised with the alone
dimension's kind. The first read runs in the key-read `READ ONLY REPEATABLE READ` transaction of `pair_keys`, one
statement per alone measure and slice of 2,000 asked keys, each under a savepoint so a failed statement does not
abort the key read. The second runs after the sample's or chunk's Cube queries, in a new read-only `REPEATABLE
READ` transaction, for the absent keys only. The closure cube's `qty` gets no first statement: its alone query reads
the closure table by the column the keys came from, without a filter, so in the key-read snapshot every asked key
has closure rows and the key read is its first read. Its second read asks the closure table again (`SELECT DISTINCT
t.<column> FROM <closure table> t WHERE t.<column> IN (...)`), so a closure rebuilt between the reads, for example
by a concurrent `build`, is `witness_changed`, not a failure. Only asked keys present in the together answer and
missing from an alone answer are classified, one label per key and measure whose alone answer left the key out (an
absence): `absent_no_facts` (no row in either read and an empty together value), `witness_value_mismatch` (no row
but a non-empty together value), `absent_with_facts` (a row in both reads) and undecided (`witness_type`: a failed
cast, SQLSTATE class 22; `witness_error`: another failed statement, or a failed savepoint command or second-read
transaction; `witness_changed`: the two reads disagree; `not_witnessed`: no configuration
measure backs the member). An asked key missing from the together answer is labelled once, per key
(`together_absent`): a fact-table witness cannot tell why the together query left it out. The empty together value
is NULL for every aggregate, since count is re-aggregated as a sum of per-key counts (`cube_gen.measure_cube`);
`tests/test_pair_witness_pg.py` pins it through Cube 1.8.47 and PostgreSQL for sum and count measures on a node pair
and on the closure pair (a row with a NULL value, and no alone row). The check passes when every absence is
`absent_no_facts` (with nothing absent it passes with zero counts), fails on any `absent_with_facts` or
`witness_value_mismatch`, and is otherwise `not_run` (`witness_incomplete`) when a key is undecided; a known failure
wins. A witnessed pair test that is an `error` after its key read leaves it `not_run` (`pair_error`) and discards
what earlier chunks found, since the pair test's error already makes verify an error. Its detail holds `mode`
(`sampled` or `chunked`) and counts only, never keys: `asked_keys`, `incomplete_keys`, `undecided_keys` (keys with an
undecided absence or `together_absent`, once each) and `together_absent` count keys; the other labels count
absences, so a key missing from both alone answers is one incomplete key and two absences. The witness checks one
direction: a key an alone answer holds is not witnessed, even when no row qualifies for it (a measure cube that
dropped a filter is not seen here). Its `not_proven` line says that the witness reuses `crosscheck.toml`'s
`where_sql`, so it shows only that the asked keys Cube left out of an alone answer have no qualifying row under the
same filters, not that the data is complete or the filters right (common mode); that keys an alone answer holds are
not witnessed; that the NULL key group is outside it; and that the two reads bracket the per-query Cube snapshots
without sharing them, so a change undone between the reads is not seen. Whatever the witness's own work raises
(`compare.expected_errors()`) stays in the witness as `witness_error`, except a lost connection, which stops `verify`
since 0.68.0. A failure to end the key-read
transaction after a failed witness savepoint is the witness's, and the chunked `elapsed_ms` leaves the witness reads
out. The unfiltered path at or below the cap gets no witness,
not even when it errors (it already compares an absence as NULL), and neither does a pair test whose key read
failed. In chunked mode the witness adds about ceil(N / 2,000) statements per measure to the key
read and one per measure and chunk with absent keys afterwards.

Since 0.68.0 the pair test takes the answer of the witness: an asked key counts as answered when every absence of it
is `absent_no_facts`, which needs no row in either read and an empty value (NULL, or 0 for a distinct count) in the
together answer. `no_row_keys` in the pair test's detail and its `not_proven` line count these keys, and a sample in
which every key is answered or explained keeps its D95 bound. A key with any other label stays unanswered: the pair
test is `not_run` (`keys_not_answered`) and the witness check says why. The two pieces of evidence are independent:
the reads of the source table say that the alone query had nothing to show for the key, and the together query, which
reaches the measure through its join, showed no value for it either. The first uses the `where_sql` of the model, so
a filter that is wrong in `crosscheck.toml` stays invisible here, as in every comparison of generated layers. V4
replays read nothing: they take the keys that the baseline explained (`test["no_rows"]`) and hold their together
value against the empty one, so a mutant that gives such a key a value fails the pair test, and one that leaves out
another key leaves it `not_run`, which counts as an error and not as a kill. Without the witness every key that an
alone answer leaves out keeps the pair test `not_run`, as up to 0.67.0.

**Chunked pair tests** (since 0.9.0). `verify.pair_key_budget` (default 2000, at least the cap) is the
largest key count the baseline V3 run compares in full; the default keeps the sample above the cap. A pair test with
more keys than the cap and no more than the budget reads the key count and every non-NULL key, in the same md5 order,
in one `REPEATABLE READ` snapshot (the keys in one statement under `source.statement_timeout_ms`, a timeout making the
test an `error`, and held in memory for the baseline run), splits them into consecutive chunks of 2,000 keys (the last
chunk holds the rest)
and runs the same `equals`-filtered together and alone queries per chunk, so the cost grows linearly with the keys
(ceil(N / 2,000) times that of the sample) instead of with their square. The NULL key group, which the unfiltered
queries of at most 2,000 keys include and an `equals` filter leaves out, is then compared with a `notSet` filter
(together on the grouped member, alone on each alone dimension). Mismatched keys, duplicate keys and alone-only keys
add up over the chunks and the NULL key group; the test passes only when every chunk and the NULL key group pass and
the together and (since 0.10.0) every alone answer held every key the chunks asked for (`answered_keys`,
equal to `compared_keys`; since 0.68.0 a key that the existence witness explains is one of them). Any other key
missing there is never fully compared by value, so without a mismatch or a
duplicate key the test is then `not_run` (`keys_not_answered`), never a pass. A query that cannot run in any chunk
makes it an `error` whose detail says `mode`, `chunks` and `chunks_compared` (the chunks that finished; all of them
when the NULL key group failed). The detail of a finished comparison gains `mode = "chunked"`, `chunks`,
`compared_keys` (the keys the chunks asked for), `answered_keys`, `total_keys`, `null_key_group` (the NULL key group's
own `keys`, `mismatched`, `duplicate_keys` and `alone_only_keys`, which the top-level counts include) and `elapsed_ms`
(from the key read to the last answer; since 0.11.0, without the existence witness's reads), and
carries no `sampled_keys`, `d95_keys` or `d95_rate`. The alone queries are filtered to the chunk's keys, so the chunked `alone_only_keys` count keys of the key table only, and
`duplicate_keys` counts duplicates within one chunk (two keys equal in canonical form in different chunks are each
compared with their own alone value). Its `not_proven` line says that every key was compared in C chunks plus the
NULL key group (or, when the answers held fewer, how many of the keys asked for they held), that the key set comes
from one `REPEATABLE READ` snapshot at the start, and that each Cube query (the together query and every alone query
of every chunk and of the NULL key group) reads its own snapshot, shared with no other query and not with SQL: the
longer the run, the longer that unshared window. Above the budget the sample and its bound stay, the
detail gains `pair_key_budget`, and the `not_proven` line adds that the key count exceeds the budget. V4 now
replays every chunk and the NULL group of a passing chunked baseline from the same in-memory key partition,
without a new key read. Each chunk is an explicit suite item; above the key budget, the sample and
`sample_blind_possible` disclosure remain. The separate positive `verify.mutant_max_items` budget (default 10000)
limits logical items per mutant. Without an earlier non-pass, exhaustion is `not_run` (`suite_budget`), never a
survival verdict. Optional `all` observation retains an earlier non-pass and marks later exhaustion partial.
[Per-mutant coverage](mutation-coverage.md) records executed and unexecuted items, including early stops.

Since 0.25.0 a pair test that passes without comparing a key carries `empty = true`, and one `not_proven` line per
run names up to ten such tests and counts the rest (`, and N more`): `{ids}: no key was compared, so a pass does not
show that the measures queried together equal the measures queried alone`. `shape_q.compared_no_key` reads the
count of each mode: `keys` 0 (unfiltered), `answered_keys` 0 (sampled), `answered_keys` 0 and `keys` 0 in
`null_key_group` (chunked); a count the detail does not hold is never read as 0. With the modes as they are only an
unfiltered test can pass that way, when Cube's together answer holds no key (its alone answers may hold keys:
`alone_only_keys`, which is no failure). The status, the V4 baseline and the replays stay as they are, in both
`gold_observation` modes. An unfiltered pair test says `no_key_joined = true` when every alone answer holds keys and the
together answer has none of them: it can pass, but no row of these measures finds the node table, which `verify` reads
as a wrong key ("After a difference").

**V3 totals.** `v3:total:<member>` compares the total that Cube gives with SQL that is written from the configuration. Both
sides are compared by the type of the member, so since 0.68.0 a `min` or `max` over timestamps is compared as time; until
then it was compared as text, and the two texts of one moment differ. The SQL of an `avg` is `avg(...)`, that of a
`count_distinct` is `count(DISTINCT ...)`, and that of a `combine` or `ratio` has one subquery per part. The totals of an
`avg` or a `ratio` agree when they differ by at most one part in 10^9 (`shape_q.QUOTIENT_LIMIT`), not only when every digit
is the same: the number of decimals of a numeric division depends on the scale of its inputs, and the two sides divide
different expressions. Every other total is exact.

**V3 additivity over join paths.** Predefined joins inflate totals when a row matches several rows of the
joined cube ("Aggregation Consistency Errors in Semantic Layers and How to Avoid Them", HILDA 2023,
arXiv 2307.00417). An `additive` test exists for every sum/count measure (each configuration measure with `agg`
`sum` or `count` and no `date_column`, and the closure cube's `qty` and `pairs`; since 0.68.0 also each undated `combine`,
and the `numerator` and `denominator` of each undated `avg` and `ratio`; `min`, `max`, a distinct count and a quotient
are not additive, and one not_proven line names the averages, ratios and distinct counts that Cube can group) and every cube exposing `ontology.class_column` that Cube can join to the measure's
cube on its own. Cube joins the cubes of a query from one of them through declared joins, so the join path
(`shape_q.join_path`, shortest, joins in declaration order) runs from the measure's cube to the dimension's cube
with the relationships as declared, or from the dimension's cube to the measure's with each step inverted, and is
read from the measure's side. Only a path made of `many_to_one` and `one_to_one` steps gets a test (Cube's
`belongs_to`/`has_many`/`has_one` spellings are folded); a path with a `one_to_many` step or a relationship Cube
does not define (many-to-many) gets none, because a row legitimately counts in several groups, and is listed in
`not_proven` as not applicable. In a generated model the tests are the node cube of each measure with a node
(joined one-to-one) and, per hierarchy, `qty` and `pairs` over the ancestor and descendant copies (joined
many-to-one), so the demo has seven; the class column bounds the number of groups. Each test sums every group,
the NULL group included, against the measure's Cube total (`equal`), and compares the NULL group with SQL from the
configuration (`null_group_equal`): the measure over the source rows (the measure's entity table with its WHERE
clause, or the closure table) that Cube puts in the NULL group. Which rows those are depends on the cube Cube roots
the grouped query at, recorded per test as `root`. When the measure's cube reaches the dimension's cube itself (a
forward path, the closure ends: `root = measure`), Cube left-joins the dimension to every measure row, and the NULL
group is the rows for which no dimension row with that key has a non-null class: the rows with no dimension row at
all (an anti-join, `NOT EXISTS`) and the rows whose dimension row has no class. When only the dimension's cube
reaches the measure's (a backward path, a generated node cube's one-to-one join to its measure cube:
`root = dimension`), Cube starts from the dimension rows and drops the measure rows with no dimension row instead
of grouping them, so the NULL group is only the matched rows whose class is NULL. A count's empty NULL group
counts as 0 on both sides. The test fails unless both hold; its detail adds `null_group_rows` and `orphan_rows`
(the source rows of the SQL NULL group and those without any dimension row; under a backward path the orphans are
counted but are not in the NULL group), and `no_value_joined` when no value of the measure found a dimension row, never
the values. Measure rows with values that Cube drops (a measure key
missing from the node table, which Cube's node-rooted join leaves out) fail the sum; orphan rows that add up to 0
change neither side and pass. A join declared many-to-one that matches several rows (a repeated node key) fails the sum.
The SQL side is read once per test and reused by the V4 replays. An additive path no configuration entry
describes (a hand-edited model) has no independent SQL, gets no test and is listed in `not_proven`.

**The checks a verify run must have.** The V3 tests are derived from the generated model, so a model with a wrong or
missing join has fewer of them, and a pass would only be a shorter list. Since 0.67.0 `verify` ends by comparing its
checks with `stage_verify.expected_checks`, which reads the ids off the configuration and the options and uses neither
the model nor the code that plans tests from it: `v1:<gold>` and `v2:<gold>:<stratum>` for every gold query of the run,
`v3:closure_oracle:<h>`, `v3:total:<member>` for every measure and for `qty` and `pairs` of every hierarchy,
`v3:pair:<member>+<member>` for every two undated measures of a node with a single-column key and for every measure
with `closure_join`, and `scope:*` for what `--only` and `--gold` left out. A missing one is added as `error` with the
reason `expected_check_missing`. A hierarchy whose closure did not pass in build is asked for its closure comparison
only, because its cubes may be missing. Three kinds are not in the list. The additive tests need the type of the class
column, which only the database knows. A mutant can end without a check, and the evidence object counts it instead.
Checks that a setting or an option switches on are planned by their own code.

**V4 mutation tests.** Each operator patches a deep copy of the model; a fresh Cube process serves each mutant
(from `verify/mutants/<operator>__<target>/`) and the suite runs against it. The suite replays V1 (the first
binding of every gold query), V2 (the first `verify.mutant_bindings` bindings of every stratum) and V3, but only
the items that passed against the unmutated model (the others are counted in a `not_proven` line), with gold rows
computed once. Its authoritative result is the first item that does not pass. Default `first` observation
stops there; optional `all` continues within the budget and records only diagnostic later observations:

- a **failing** item kills the mutant: the check passes and `killed_by` names the item (`v1:<gold>`,
  `v2:<gold>:<stratum>[<position>]` with the position in the deterministic binding order, or a V3 check
  id);
- an item that **errors** is retried once; if it still errors, the check is `error` with `reason=suite_error` and
  `item`, because a query that could not run proves nothing about the mutant (a suite that raises gives
  `reason=suite_error` with `exception`); a Cube answer outside the load envelope, or a gold-query row without a
  mapped member, is such an error (`CubeResponseError` or `MissingMember`), never a kill;
- when every item passes the mutant **survived** and the check fails (`killed_by` is empty).

Before Cube starts, a witness SQL query counts what the mutation changes on the current data, independent of the
suite; witness 0 means the mutant is equivalent here and goes to `not_proven` without a check. For undated
`measure_filter_drop` and `measure_normalization_drop`, it compares the generated original/mutant key-value
relations with `EXCEPT ALL` in both directions. Counts describe differing output rows, not changed source rows:
three changed keys can contribute three original plus three mutant rows. This preserves NULL versus zero and
missing keys while recognizing cancellation in SUM and unchanged MIN/MAX values. Dated measures retain the
existing conservative source-row and key/day witness. This is current exposed-data observability, not arbitrary
SQL equivalence or a shared Cube/SQL snapshot. The closure
operators (and `closure_join_swap`, through the hierarchy its measure joins) are gated like V1–V3: when build's
`closure:<h>` did not pass, their checks are `not_run` (`closure_not_passed`) and no Cube process starts. When
suite items are missing because a closure gated them, their gold query could not be planned
(`members_not_in_model`, `bindings_failed`), an item failed its baseline, or `--gold` left it out, a surviving mutant is `not_run`
(`suite_incomplete`, detail `excluded`) instead of failed: the missing items might have killed it. A kill by part
of the suite is still a pass. A closure operator whose closure cube is not in the model is listed in
`not_proven` (not applicable). Every V4 detail holds `witness` and the run's `summary` counts (`killed`,
`survived`, `equivalent`, `error`, `not_applicable`, `not_run`). The detail of a mutant that survived a suite
replaying a sampled V3 pair test (fewer keys compared than exist) also holds `sample_blind_possible = true` and
`sampled_items` (those V3 check ids): the mutant may change only keys outside the samples. The marker changes no
status.

**What killed a mutant** (since 0.23.0). A pass means that a suite item failed against the mutant, and the suite
holds V3 items, which compare generated layers, so a pass alone is not a gold detection. Before the suite is built,
its items are sorted (stably) by the kind of their gold query: rank 0 the items of authored gold queries and of gold
queries whose kind is unknown, rank 1 the items of gold queries whose SQL contains generated text (section 8,
"Evidence kinds"), rank 2 every other item. Without such a gold query this is the planned order, so the same items
run in the same order as before. With one, its items run after the authored ones, so `killed_by` and the V4 status
can change for that configuration: another item can be the first to fail, or an item error or the item budget can
be met first. The change goes either way: `error` or `not_run` can become `pass`, and `pass` can become `error` or
`not_run`; the coverage receipts change with it. Every V4 detail with a `killed_by` key gains, right after it:

- `detection`: the kind of the `killed_by` item. `authored` (an item of an authored gold query), `generated_only` (a
  V3 item or an item of a gold query with generated text), `unattributed` (an item of no known kind) or `none`
  (nothing killed it). Because authored items run first and the authoritative result is the first non-pass,
  `generated_only` means that every replayed authored item ran and passed against the mutant. It is exact for the
  replayed bindings only (the first binding in V1, the first `verify.mutant_bindings` per stratum in V2), and later
  items are not run in default `first` mode, so only the first detecting item and its kind are known there.
  Optional `all` observations never upgrade this authoritative first-detector classification;
- `facet`: what the operator changes (the facet table below), and `gold_comparing`: the authored gold queries of this
  run whose `map` compares that facet.

A detail without a `killed_by` key (an error, a gated mutant) gains no key. In the default disclose mode a kill whose
detection is `generated_only` gets the not_proven line N5 with a remedy for its operator, one whose detection is
`unattributed` the line N6; in require mode (below) the rewritten status and its next action take their place. A kill
that `verify.accepted_gaps` lists gets N5a instead, in both modes (the lines are in section 8, "Evidence kinds").
`verify/mutation-coverage.json` keeps `schema_version` 1 and gains `detection` on every row that has a `killed_by` key
and `kind` on every receipt item ([mutation coverage](mutation-coverage.md)). The mutant split of the `evidence` object
puts every selected mutant in exactly one bucket, the first that applies: `not_judged` (a V4 check `not_run` or
`error`, or a coverage row without a check that is neither equivalent nor not applicable), `survived` (no killer,
check `fail`), `accepted` (a `generated_only` or `unattributed` kill `verify.accepted_gaps` lists),
`killed_authored`, `killed_generated_only`, `unattributed` (also a pass without a `killed_by` key); a mutant without a
check is `equivalent` or `not_applicable` from its coverage row. It also records `operators_selected`,
`operators_not_selected` and, when the configuration needs any, `operators_of_kinds` (the operators of 0.68.0 below
that a measure has a target for; the others are the nine of every run), so a shorter `verify.mutation_operators` is visible in the split and in the not_proven line
N7. Since 0.67.0 an empty list is exit 2: it left V4 out of every run, and such a run passed.

**Require mode** (`verify.gold_observation = "require"`, opt-in; the default `"disclose"` changes no status apart from
the suite order above, and `gold_values` belongs to both modes). In the V4 loop, after the attribution, a `pass` check whose detection is `generated_only` or
`unattributed` and whose id `verify.accepted_gaps` does not list becomes `fail` with `reason` set to the detection, or,
when suite items were left out (the `suite_incomplete` condition), `not_run` with `reason=suite_incomplete` and
`excluded`, the line N5b and its own next action (the survivor next action is not used: the mutant was killed).
`killed_by`, `detection`, `facet` and `gold_comparing` stay, so a require-mode `fail` can carry a non-empty
`killed_by`: read `detection`. The run's `summary` moves the mutant from `killed` to `survived` (fail) or `not_run`
(not_run), and its coverage row gets that `outcome` and `reason` (and `excluded`); the mutant split keeps a rewritten
fail in its detection bucket and a rewritten not_run in `not_judged`. An `error` is never rewritten, and no rewrite
makes a status less severe.

Both modes write N7 when `verify.mutation_operators` leaves operators out (until 0.66.0 only require mode did; also on
narrowed runs, because the line is about the configuration), and report repeats it next to its verdict.

| Operator | Facet it changes (`facet`) |
|---|---|
| `measure_filter_drop`, `measure_normalization_drop`, `measure_agg_to_max` | `m_<m>.value` |
| `dated_shift_one_day` | `m_<m>.ts` |
| `closure_join_swap` | `<h>_closure+m_<m>` |
| `closure_qty_single_path` | `<h>_closure.qty` |
| `closure_path_count_one` | `<h>_closure.path_count` |
| `closure_depth_shift` | `<h>_closure.min_depth` |
| `closure_end_swap` | `<h>_descendant.*` |

**The operators of the kinds and settings of 0.68.0.** They belong to a run as soon as a measure has a target for them, and
`verify.mutation_operators` can name only those that one has. Their facets are the settings that a value depends on
(section 8, "Gold accounting and facets"). `<m>.<part>` is a target with a name: a term of a `combine`, or `numerator` or
`denominator` of a `ratio`.

| Operator | Applies to | Target | Mutation | Facet (`facet`) |
|---|---|---|---|---|
| `measure_average_of_averages` | `avg`, `ratio` | `<m>` | the mean of the quotients of the keys (of the days of each key when dated) instead of the quotient of the sums | `m_<m>.value[<agg>]` |
| `measure_average_counts_nulls` | `avg` | `<m>` | rows without a value count in the denominator | `m_<m>.value[<agg>]` |
| `measure_distinct_to_count` | `count_distinct` | `<m>` | `count` instead of `count_distinct` | `m_<m>.value[<agg>]` |
| `measure_parts_swap` | `ratio` | `<m>` | numerator and denominator exchanged | `m_<m>.value[<agg>]` |
| `measure_scale_drop` | `ratio` with a `scale` other than 1 | `<m>` | the ratio without its scale | `m_<m>.value[scale]` |
| `measure_part_filter_drop` | each part of a `combine` or `ratio` that has a filter | `<m>.<part>` | this part without all its filters | `m_<m>.value[<part>]` |
| `measure_term_drop` | each term of a `combine` with more than one | `<m>.<part>` | the term left out | `m_<m>.value[<part>]` |
| `measure_term_sign` | each term of a `combine` | `<m>.<part>` | the term with the opposite sign | `m_<m>.value[<part>]` |
| `measure_filter_not_drop` | each column of `filter_not` | `<m>.<column>` | the column no longer filtered | `m_<m>.value[filter_not.<column>]` |
| `measure_range_drop` | each column of `filter_range` | `<m>.<column>` | the column no longer filtered | `m_<m>.value[filter_range.<column>]` |
| `measure_range_edge` | each bound of `filter_range` | `<m>.<column>.<bound>` | the bound includes its limit instead of excluding it, or the other way round | `m_<m>.value[filter_range.<column>]` |
| `measure_factor_drop` | `sum` and `avg` with a `factor` | `<m>` | the value of each row without its factor | `m_<m>.value[factor]` |
| `measure_divisor_drop` | `sum` and `avg` with a `divisor` | `<m>` | the value of each row without its divisor | `m_<m>.value[divisor]` |
| `dated_days_in_utc` | measures with a `timezone`, or with parts that have one | `<m>` | days in UTC instead of days of the zone | `m_<m>.ts[timezone]` |

Their witness is one query: it computes the measure from the rows of the original and of the mutated cube, per key, per
day of a key when the rows are dated, and in total, and counts the values that differ. Sums and quotients differ from one
part in 10^9 on, so that the order of floating point numbers and the digits of a division are no difference. The filters
of an `avg` and a `count_distinct` use the same witness with `measure_filter_drop` and `measure_normalization_drop`,
whose facets there are `m_<m>.value[filter]` and `m_<m>.value[filter_normalized]`; `measure_agg_to_max` also applies to
`combine`. A filter can be there to leave out the rows whose `divisor` is 0. Its mutant reads them, so it divides by
`NULLIF(<divisor>, 0)`: such a row has no value in it, and for a `sum`, a `combine` or a `ratio` a filter that keeps only such
rows out is equivalent on this data; an `avg` still counts the row. For a dated measure with a `factor` or a `divisor` a day on which
no row has a value is therefore no difference; for every other dated measure a day that only one side has counts. Two rare differences
stay unseen this way, although a gold query by month shows them: a month of a key whose only rows are rows without a value that the
filter keeps out, and amounts of a `ratio` that cancel each other out in the key and lie on days without a denominator.
The served model keeps the plain division, which ends the query. No operator reads another column or another lookup, because which one could be meant is not known: a not_proven line names the
`avg` and `count_distinct` measures, for which only a gold query shows a wrong column.

`closure_join_swap` counts which measure row each end of a pair joins, not the two values: Cube aggregates a
measure reached through the closure's `many_to_one` join over the distinct primary keys of the measure cube in each
group, so a fork whose parts hold one value still changes the sum grouped by its ancestor. Separately, the
measure's `key` is a public dimension, and a NULL at one end against 0 at the other differs for V1 unless
`zero_if_null`. With witness 0 the mutant joins every closure row to the same measure row as the model (or to
none, as the model does), so every query answers the same. Through 0.13.0 the witness compared the values
(missing as 0 for `sum`/`count`) and could call such an observable mutant equivalent.

| Operator | Applies to | Mutation | Witness (rows of the current data) |
|---|---|---|---|
| `closure_depth_shift` | every hierarchy | `min_depth + 1` | closure rows |
| `closure_path_count_one` | every hierarchy | `path_count` = 1 | pairs with `path_count > 1` |
| `closure_qty_single_path` | every hierarchy | `qty / path_count` | pairs with `path_count > 1` and `qty <> 0` |
| `measure_filter_drop` | measures with `filter` | the exact filter removed | rows selected by exactly one of the two WHERE clauses whose value can move the measure (non-null; non-zero for `sum`) |
| `measure_normalization_drop` | measures with `filter_normalized` | the normalised filter compared on raw values | as `measure_filter_drop` |
| `measure_agg_to_max` | `sum` and `count` measures | the value measure becomes `max`; since 0.68.0 a dated `count` takes the maximum of its values as text, because the counted column can have any type | on the measure cube's own row SQL: keys whose rows give a different sum (count) than max, plus 1 when the total differs, plus 1 when two keys queried together would differ (two non-zero values, or a negative value next to another) |
| `dated_shift_one_day` | measures with `date_column` | `ts + 1 day` | rows of the measure cube's row SQL with a non-null `ts` |
| `closure_join_swap` | measures with `closure_join` | the measure joined on the other end of the pair | pairs whose two ends join different rows of the measure cube (a key at one end only, or two different keys), whatever their values |
| `closure_end_swap` | every hierarchy | the descendant copy joined on `ancestor` | pairs whose two ends are different node rows (one of them may be missing from the node table) |

A model whose element an operator patches does not look as the configuration generates it (another
configuration, a hand edit) gives an `error` check with `reason=model_mismatch`, never a silently different test.

**SHACL vs SQL.** `build` writes `shapes.ttl` from the configuration: a node shape per configuration shape
targeting the entity class, with one property shape (`sh:class`, `sh:minExclusive`, `sh:minInclusive`,
`sh:maxInclusive`) and the configured severity. A shape that combines `class` with bounds gets two property shapes
in its node shape, both with its severity, because one RDF value cannot be a row IRI and a number at once (SHACL
2017-07-20, 4.3: a value node that cannot be compared with a bound violates it): `<iri>shape/<id>/p` with
`sh:class` on the column's predicate `<iri><entity>.<column>`, and `<iri>shape/<id>/b` with the bounds on the value
predicate `<iri><entity>.<column>/value` (`naming.rdf_value_predicate`; no other generated IRI can equal it, since
identifiers contain neither `.` nor `/`). The export writes, for every non-NULL value of such a column, both the
referenced row's IRI on the column's predicate and the same value as a bound literal on the value predicate,
whether or not the referenced row exists, so the bounds apply as in the view, which ORs the dangling reference
with each bound; NULL writes neither. The results of both property shapes count for the shape, so its SHACL keys
are the union of their focus nodes. `reason` exports the needed rows as RDF in memory (target rows
with the shape paths; referenced entities with their types) in one read-only `REPEATABLE READ` transaction,
counting them first against `verify.shacl_max_rows`, runs pySHACL without inference and compares, per shape, the
set of focus-node keys with the keys in `v_shape_<id>` (both in `canon.key` form).

One RDF predicate carries one kind of value, and shapes on the same target column can need different kinds (a
`class` shape and a bound shape, or `class` shapes naming different entities): in one graph each value would
violate the other shape's constraint. The compared shapes are therefore split into value groups
(`shacl_check.groups`): each shape goes, in configuration order, to the first group in which its column
(target, path) carries no other kind of value (`bound` literals or `class:<entity>` row IRIs; a shape with `class`
and bounds needs `class:<entity>`, since its literals go to the value predicate, which carries nothing else, so it
shares a group with `class` shapes naming the same entity and is split from bound shapes on its column), and a shape whose
column carries another kind in every group so far opens a new group. The first group is `main`, the others are
`extra:1`, `extra:2`, ... in the order they are opened. Every shape that needs no split stays in `main`, so a
configuration without a column shared by two value kinds (the demo included) exports one graph with exactly the
rows of 0.3.0; only the colliding shapes move to extra groups. Each group gets its own data graph with only what
its shapes need (their target rows and paths; the typed keys of the class entities they reference), and pySHACL
validates every group graph once with the same shapes graph. The focus nodes of a group graph are read only for
that group's shapes, so every group has the single-kind semantics above. Counting, exporting every group and
reading the views stay in the one transaction. The row limit applies to the sum over the groups (a table that two
groups read counts twice, so an extra group adds the rows it exports again), so it does not grow with the number
of groups; above it, every planned shape leaves a `not_run` check with `reason=resource_limit`, and the
explanation also appears in `not_proven`. When validating one group graph fails (pySHACL returns no results graph
or raises any exception), only that group's shapes are `error` (`reason=validation_failure`; `exception` holds a
type name only, the raised exception's or the type of pySHACL's non-graph answer, never a message); the other
groups are still compared. The row cap and
database errors occur before validation and still decide every shape. Each `shacl:<id>` check names its
`value_group` and `group_rows`; `rows_exported` is the sum over the groups.

Since 0.25.0 a pass where neither pySHACL nor the view flagged a key carries `empty = true` (the key V1 uses for a
comparison with no row on either side), and one `not_proven` line per run names such `shacl:<id>` and
`shacl:pair:<id>` checks (up to ten in each part, then `, and N more`): `{ids}: neither pySHACL nor the SQL view
flagged a key, so a pass shows only that neither engine flagged a row of this data, not that both would flag the same
violating row`, followed by `; {ids} had no row to check at all (no row was exported for the comparison)` for the
checks whose `group_rows` (for a pair check `rows_exported`) is 0. A shape whose target is empty while another entity
of its value group has rows is named only in the first part: no detail field says that its own target had no row.
Likewise the `rows_exported` of a `shacl:pair:<id>` check counts the run's whole pair export (the rows of every pair
entity compared in that run, the same number for each pair check), so a pair check whose own target is empty is named
in the second part only when every compared pair entity is empty. Statuses do not change.

One kind of shape is not compared and is listed in `not_proven` instead ("checked only in SQL"):

- `sql_violation`: any shape with an `sql_violation` predicate, also when it has `class` or bounds as well
  (no SHACL form).

**Property pairs (opt-in, since 0.11.0).** With `verify.shacl_pairs = true`, a shape whose only
constraint is an `sql_violation` that is, as a whole, `t.<a> <op> t.<b>` (op `>`, `>=`, `<` or `<=`; SQL
whitespace only; two different identifiers that pass `ident.check`) is also compared with SHACL 2017 section 4.5.
Anything else keeps the line above: comments, parentheses, casts, constants, quoted or upper-case names, `=`, `<>`
and `!=` (`sh:equals` and `sh:disjoint` are never used), and shapes that also have `path`, `class` or bounds. The
violation predicate maps to the property shape the valid rows satisfy (`shapes.PAIR_OPS`): `a > b` to `sh:path`
V(a) with `sh:lessThanOrEquals` V(b), `a >= b` to V(a) `sh:lessThan` V(b), `a < b` to V(b) `sh:lessThanOrEquals`
V(a) and `a <= b` to V(b) `sh:lessThan` V(a), where V(c) is the value predicate `<iri><entity>.<c>/value`, which
carries literals only. The pair shapes graph (node shape `<iri>shape/<id>`, property shape `<iri>shape/<id>/pair`,
the shape's severity) is generated at reason time and never written to `shapes.ttl`, so build's output, the
`shapes.ttl` comparison and every `shacl:<id>` check are unchanged; it passes the same shacl-shacl preflight first
(failure: every pair check `not_run`, `generated_shapes_invalid`). A pair check needs a view that build created
from the predicate as configured now: `shape:<id>` passed or failed (else `shape_not_built`) and `build/build.sql`
holds the view statement the configuration generates now (else `view_stale`).

`shacl_check.run_pairs` then reads, in its own read-only `REPEATABLE READ` transaction (after the shape
comparison's, so a pair query can never turn a `shacl:<id>` check into an error): the view keys (`view_missing`
when the view is gone); both column types from `pg_attribute`, which must be the base types `smallint`, `integer`,
`bigint` or `numeric` (`column_type` otherwise, with the type names; `real`, `double precision`, text, dates,
booleans and domains over the four types included); the rows holding NaN or an infinity in a numeric column (`non_finite_values`); and the rows
repeating a target key (`duplicate_keys`). pySHACL 0.40.1 compares rdflib Literals: rdflib orders any comparison
involving NaN as less-than in both directions, so a NaN pair never violates, while SHACL makes an incomparable
pair a violation and PostgreSQL orders NaN above every number; literals of unrelated datatypes are ordered by
datatype IRI (an `xsd:date` against an `xsd:integer` conforms one way round and violates the other). `tests/test_shacl_pairs.py` pins these behaviours
so a pySHACL change is noticed before the preconditions are relaxed. A repeated key would give one RDF node the
values of several rows and pair them across rows. NULL needs no rule: no triple, no pair, no violation, as the SQL
predicate is unknown there. The target rows of the remaining shapes are counted; the rows the shape comparison
counted plus these may not exceed `verify.shacl_max_rows` (else every remaining pair check is `not_run`,
`resource_limit`, while the `shacl:<id>` checks keep their own outcome). The rows are exported as one pair data
graph (`rdf:type` and the non-NULL literals of the compared columns, `literal()` typing), a key repeated among the
exported RDF nodes is still `duplicate_keys`, and pySHACL validates it without inference after the transaction.
A database error in that transaction, even on one target entity, makes every pair check that reached it `error`
with its SQLSTATE (all or nothing, as the shape comparison is after a database error).
`shacl:pair:<id>` passes iff the focus-node keys of `<iri>shape/<id>/pair` equal the keys in `v_shape_<id>`; its
detail holds the operator, constraint, column names and types, counts (`violations`, `shacl_focus_nodes`,
`shacl_only`, `sql_only`, `rows_exported`), severity and view, never a value. Only when it passes or fails does the
shape's not-proven line change to name the pair check, with one note that a pass shows agreement on this snapshot,
not that the rule is right; a `not_run` keeps the line and adds its reason. `reason` runs pySHACL only (Jena runs in
`shacl-corpus`). With the option off none of this runs.

Releases up to 0.3.0 left every shape on a column shared by two value kinds uncompared (`shared_path`); value
groups replace that exclusion. Releases up to 0.5.0 also left a shape combining `class` with bounds uncompared
(`class_and_bounds`); the second property shape on the value predicate replaces that exclusion. Its `shapes.ttl`
text changed, so a build output written before cannot be reasoned on (exit 2: rerun `build`), and the engine
fingerprint marks the earlier results stale in `report`.

`shapes.ttl` must equal what the configuration generates now; otherwise `reason` stops with exit 2 (rerun
`build`).

**OWL (V5).** `reason` builds an in-memory ontology: a class for the node entity, one subclass per
`ontology.classes` value (pairwise disjoint), the edge property `<h>` and its transitive super-property
`<h>_plus`, individuals for node keys and edge endpoints (endpoints missing from the node table are plain
`Thing`s), `no_children` axioms (`C SubClassOf not (<h> some Thing)`) and defined classes:

| kind | OWL definition | SQL definition (node-table rows only) |
|---|---|---|
| `has_child` | Node and (`<h>` some Thing) | parents of at least one edge |
| `has_parent` | Node and (inverse `<h>` some Thing) | children of at least one edge |
| `contains_class` | Node and (`<h>_plus` some C) | ancestors in the closure of a node of class C |
| `class_with_child` | C and (`<h>` some Thing) | parents of class C |
| `class_used_as_part` | C and (inverse `<h>` some Thing) | children of class C |

HermiT runs with `infer_property_values=True` in a private temporary directory that is removed afterwards; the
Pellet reasoner bundled with owlready2 is never called.

HermiT ends normally, with exit code 0 and no inference, when it cannot use the address of its input file. Until
0.66.0 such a run counted as "consistent": with a space, `%`, `[` or `]` in the path of the temporary folder,
contradictory rows passed `owl:consistency` and correct rows failed V5. Since 0.67.0 `owl.hermit` percent-encodes the
address, and each run adds a few axioms of its own to the file (`owl._Canary`, in a namespace with a random part that
shares no name with the ontology): `a step b`, `b step c`, `step` below a transitive `reach`, and a class equivalent
to `step some Thing`. HermiT must return `a reach c` and the membership of `a`, which the file does not state. They are
the two kinds of inference V5 reads. A consistent answer without them is `error` (`ontology_not_read`), whatever the
cause; an inconsistent answer is its own proof, because an ontology that was not read is never inconsistent. The added
axioms are removed before the answers are read, so counts, members and exports never hold them.

Rows can contradict this ontology in two ways only: an item of a `no_children` class has a child, or an item has two
different configured classes. Since 0.67.0 the snapshot that reads the graph also counts both in SQL
(`owl.class_counts_sql`), together with the items per `ontology.classes` value and the items without one. The counts
stand in the detail of `owl:consistency`, and they decide what the next step names: `hierarchies.<h>` and
`ontology.no_children` when at least 90 % of the `no_children` items that occur in an edge have a child (swapped
`parent` and `child` look like this, and so does a wrong class in `no_children`), otherwise the tables and the class
column. They are also a second opinion. A contradiction that only one side finds
is `fail` with the reason `sql_disagrees`: an axiom was lost, or PostgreSQL finds keys equal that differ in the
ontology (`char` against `varchar`). A class value that no item has switches its rules off without a contradiction,
so it gets a `not_proven` line, and so does the number of items without a configured class; neither changes a status.

The OWL closure is the inferred `<h>_plus` values united
with the asserted `<h>` edges. `v5:closure:<h>` and `contains_class` need build's `closure:<h>` to have passed
with no cycle edges dropped; an inconsistent ontology entails everything, so the V5 checks are then `not_run`.
A `v5:closure:<h>` pass with no pair in OWL or in SQL carries `empty = true` and the `not_proven` line
`v5:closure:<h>: the hierarchy has no closure pair in OWL or in SQL, so the comparison holds vacuously` (since
0.25.0); a defined class without members on either side carries `empty = true` and its line `v5:defined:<name>: the
class has no members in OWL or in SQL, so the comparison holds vacuously`.
Above `verify.owl_max_individuals`, `owl:consistency` and every configured V5 comparison are `not_run` with
`reason=resource_limit`. Size limits never turn a selected engine into a successful untested part of a run.

**The checks a run must have.** A check that the code forgets leaves no trace in a result, so a pass could be a shorter
list. Since 0.67.0 `reason` ends by comparing its checks with `stage_reason.expected_checks`, which reads the ids off
the configuration and the options and uses none of the code that plans or adds checks: `shacl:meta:generated` and
`shacl:<id>` for every shape with a SHACL form, `owl:consistency`, `v5:closure:<h>`, `v5:defined:<name>` for every
definition (with `--synthetic-witnesses` also `v5:witness:<name>`), and `scope:shacl` or `scope:owl` for the part
`--only` left out. A missing one is added as `error` with the reason `expected_check_missing`. A lost rule is as silent
as a lost check, because no row can contradict a rule the ontology does not hold. `owl.missing_axioms` therefore looks
up the axiom of every `ontology.no_children` entry in the generated ontology before HermiT starts; without it
`owl:consistency` is `error` with the same reason and the entry in `missing`. The optional comparisons
(`shacl:pair:<id>`, `shacl:gold:<id>`, `shacl:jena:<group>`, `owl:elk` and the others with an option of their own) are
not covered.

### Data rules

`data-rules` (since 0.22.0) is optional and outside the report pipeline. The rule file named by `[data_rules] file`
holds typed rules of six kinds (`row`, `duplicate`, `mode_outlier`, `same_signature`, `stored_metric`,
`text_quantity`), named sets and reference sets, and authored `[[rule.example]]` rows. `data_rules.py` validates it
closed at every level, with messages that name positions and never a constant, a cell or the pattern (exit 2).
[data-rules.md](data-rules.md) is the reference for the file, the atoms, the pattern subset and the semantic contract
both evaluation paths implement separately. The stage (`stage_data_rules.py`):

1. Removes the previous `data_rules/rules.sql` first (so a configuration error leaves none), then loads and validates
   the rule file and records its SHA-256; `--rule` narrows the run (an unknown id is exit 2). With `views = true` it
   reads `build/result.json` and `build/build.sql`; their absence is not exit 2 (the lookups are `not_run`,
   `build_missing`).
2. Connects (exit 3), checks every table and column the rules read with build's source check (exit 2 or 3), reads one
   catalog type plan and type-checks every atom, constant and example value (exit 2). A rule that reads a column of an
   unsupported type (anything but `int2`, `int4`, `int8`, `numeric`, `text`, `varchar`, `bpchar`, `bool`; domains
   included) or text with a nondeterministic collation is `not_run` (`column_type`, `collation`). Compared text
   columns of two different deterministic collations (the node key and the edge endpoints, a ref column and the
   column compared with it) are not detected here: a rule comparing them fails with SQLSTATE 42P22 (an `error`
   without a verdict), and parent and child columns of different collations fail the height gate of a
   `stored_metric` rule with 42P21, which ends the snapshot.
3. Takes one READ ONLY REPEATABLE READ snapshot: the server encoding (UTF8); the rows of every needed entity, counted
   no further than `max_export_rows + 1` (a total above `max_export_rows` makes every rule `not_run`,
   `resource_limit`, and no rule, lookup or export statement runs); the gates (NULL and duplicate keys, NaN and
   infinities, NULL edge quantities, unbounded heights, text length); every eligible rule under its own savepoint,
   at most `max_rule_rows + 1` rows (a parameterized variant of the shape savepoint, so `shapes.py` is unchanged);
   the lookups of `v_rule_<id>` and `v_rules_subjects` in `ord` order, each under a savepoint; and the export of
   the needed columns, whose row count must equal the budget count (`export_incomplete`). It is rolled back.
4. Runs every authored example in a second READ ONLY transaction: the rule compiled over CTEs of its bound example
   values, under a savepoint each. No table is read.
5. Path 2, `data_rules_eval.py`, evaluates every rule whose gates passed over the exported typed rows (str, Decimal,
   int, bool, None) and every example over its own rows, with explicit three-valued logic and Decimal arithmetic at
   precision 60 with Inexact trapped (an inexact step is an evaluator error). It imports only the standard library
   and the pinned `canon` module, never the compiler (`data_rules_sql.py`), the stage modules, `config`, `db` or
   `result`; an AST test checks the import independence in both directions.
6. Compares the canonical output multisets (duplicates count). `rule:<id>` gets a verdict only when they are equal
   (`rule_xcheck:<id>` passes) and no example failed; a disagreement leaves it `not_run` (`paths_disagree`), and an
   example where both evaluations agree but differ from the authored rows (`common_mode`) leaves it `not_run`
   (`example_mismatch`). The subjects are rolled up in Python from the agreed outputs and compared with
   `v_rules_subjects`.
7. Re-hashes `crosscheck.toml` and the rule file (`data_rules:inputs`) and writes `rules.sql`: the statements the run
   executed, in order, with `:pN` placeholders and identifiers only. `sxc.py` keeps the stage's `data_rules_sha256`
   in the result inputs next to `inputs_fingerprint(cfg)`; since 0.67.0 a `build` with rule views records it as well.

**Build.** Only with `[data_rules]` and `views = true`, build loads the rule file before connecting (exit 2), adds the
columns its rules read to the source check, reads their type plan and renders every view statement before the output
schema is touched (exit 2 on an incompatible rule); it applies no data-dependent gate. After the shape transaction and
before the closures, one more write transaction (advisory lock first) drops `v_rules_subjects`, creates or replaces
`v_rule_<id>` per rule under a savepoint (dropped and created again on 42P16, then marked with its comment;
`rule_view:<id>`, `error` with the view dropped when either fails), drops the marked rule views the rule file no
longer generates (never an unmarked or renamed one, never CASCADE; one NOTE line names them, and a drop that fails
leaves a `not_proven` line) and creates
`v_rules_subjects` when every subject rule's view exists (`rule_subjects:view`, else `not_run`,
`rule_view_missing`). An error outside the savepoints makes every `rule_view:<id>` an `error`. A rule that reads an
unusable column gets no view (`not_run`, `column_type` or `collation`). `build.sql` records the statements in
literal form and `next_safe_action` adds the data-rules step only when rule views were built. Without `[data_rules]`
nothing of this runs (compatibility goldens: the statements and files of v0.21.1 with the marks and the `pg_temp` names
of v0.67.0), and `expect` builds its fixture without rule views.

**Lookups.** `rule_lookup:<id>` compares the rows of `v_rule_<id>` with the agreed multiset and requires `ord` to be
1..N in canonical order: NULL < false < true < numbers by value < text by code point, which equals UTF-8 byte order
and `COLLATE "C"`. It counts a view only when build created it from the rule file as it is now: `build/build.sql`
must hold the exact statement data-rules regenerates (`view_stale` otherwise), as reason requires for shape views.
`rule_subjects:lookup` compares `v_rules_subjects` with the Python roll-up (subject, severity, rule count, rule ids,
order); it is `not_run` (`incomplete`) unless every subject rule agreed. The views are live and equal the certified
rows only at check time.

**Not proven and next action.** Every run with an agreed rule adds the line that agreement of the PostgreSQL and
Python evaluations does not show that a rule or its constants are the right business rule, and that authored
examples pin only the cases they contain. Vacuous comparisons (both outputs empty, an entity with 0 rows), rules
without examples under `require_examples = false`, `views = false` (no lookup view was certified; build does not
drop the rule views an earlier build created), budgets and gates add their own lines. `next_safe_action` takes the
first match of: an error with its SQLSTATE hint (57014 a timeout, 42501 a privilege, 42P21 or 42P22 a collation
mismatch between compared columns);
a disagreement; `common_mode`; a gate or budget; a lookup; violations found (query
`<output_schema>.v_rules_subjects ORDER BY ord` and `v_rule_<id>` in the database with the user); otherwise a rerun
hint.

**Boundary.** The result and console hold counts, check ids, configuration ids (rule ids, entity and relation names),
small enums, SQLSTATEs, exception type names and input hashes; detail values are scalars. Row values live only in the
output-schema views, as in `v_shape_<id>`; rule constants appear as literals in the view definitions and in
`build.sql`, and authored example rows are bound as parameters and never stored.

## 8. Report

`report` reads the results of `doctor`, `demo`, `build`, `reason`, `cube` and `verify` in the output directory. It
writes nothing to the database. Since 0.67.0 it reads it, in one read-only transaction, when a result records its
origin and the variable named by `source.dsn_env` is set ("What a result belongs to" below).

- **Required stages** are `build`, `cube` and `verify`, plus `reason` when the configuration has an `[ontology]`
  or a shape that `reason` can compare, plus `semantic_preflight` when `[semantic_preflight]` is configured, and (since
  0.26.0) `doctor` when `[verify] doctor_observation = "require"` or `sxc.py report --require-doctor` is set. A required
  stage without a result is `stage:<name>` `not_run` (`reason=missing`). `reason` can compare a shape with a `class` or
  a bound and without an `sql_violation`, and with `verify.shacl_pairs = true` also a property pair
  (`shapes.only_in_sql` lists the others). Before 0.67.0 any shape counted, so a configuration whose only rules are
  `sql_violation` predicates could not pass. When `reason` can compare nothing (`shapes.reason_compares`), `build` names
  `cube` as the next stage, `reason` says that `report` does not ask for it, and the report itself says in a `not_proven`
  line per shape that it is checked only in SQL; a result of `reason` has that line too.
- **Staleness.** Dependencies: `build` after `demo`; `reason` and `cube` after `build`; `verify` after `build`
  and `cube`. A stage that started before a dependency finished its latest run is stale (`why=newer`), so is a
  stage that depends on a stale one (`stale_dependency`) and one whose run times cannot be read
  (`no_timestamp`). A stale required stage counts as at least `not_run` (`reason=stale`, `after`, `why`,
  `last_status`).
- **Cube runtime.** A cube result whose `cube:meta` recorded another `cube_version` or `sql_planner` than
  `cube_run.runtime_facts` of the configured (pinned) Cube version is stale (`after=Cube runtime`,
  `why=cube_runtime_changed`); one whose `cube:meta` lacks either value is stale too (`why=cube_runtime_missing`,
  for example a result from a release that did not pin the planner). verify then follows as `stale_dependency`. A
  cube result without `cube:meta` (the stage stopped before Cube answered) is left to its own error.
- **Universe** (since 0.68.0). An option that `--universe ID` selects gives other values under the same
  `crosscheck.toml`, so the fingerprint of the file cannot tell its results from others. A result of build, reason,
  cube or verify counts only for the selection it was made with: its `inputs.universe` (`selection_sha256` and
  `delta_sha256`) has to equal that of the report run, and without the option both have to lack it. Otherwise the
  stage is stale (`after=universe`, `why=universe_changed`, `names`: how the stage ran), and the next step names the
  `--universe` to use. A report with the option has a `not_proven` line that says which selection was judged. doctor
  reads no setting that an option can change, so its selection is not compared. `report-audit`, `impact` and
  `report --blast-radius` follow the same rule: `impact` applies the options to both files, and `report-audit`
  compares nothing (`not_run`, `reason=other_universe`) when `report` ran with another selection than it did.
  `challenge verify` fails `challenge:sources` for such results (`stage_universe_mismatch`), and the `source_id` of
  `[pairs]` and `self-audit --seam-check` compare the selection as well.
- **Optional stages** (`doctor` unless required by `doctor_observation = "require"` or `--require-doctor`, and
  `demo`): when optional, a present result that passed, failed or errored is mirrored (a failing doctor or demo
  fails the report); one that is `not_run` gets only a `not_proven` line. Their recorded inputs are not compared,
  so a result of an earlier version or configuration counts like a current one. A missing `doctor` adds
  the `not_proven` line that the check role's privileges were not verified. When `doctor` is required, a missing,
  `not_run`, configless or stale `doctor` (`config_sha256` or `engine_sha256` mismatch) counts as `not_run` and
  prevents `report` from passing.
- **Data rules** are not a report stage. When the configuration has `[data_rules]`, report adds one `not_proven`
  line (data rules run in the separate data-rules stage; report does not read `data_rules/result.json`, so data-rule
  findings do not change its verdict). Required stages, inputs and staleness rules are unchanged, and a configuration
  without `[data_rules]` gets byte-identical reports apart from the engine fingerprint.
- Each stage's status is recomputed from its checks (fail-closed; an edited `status` alone can only make it
  worse). The result files themselves are not signed: whoever can write to the output directory can write a passing
  result with matching fingerprints, so a result folder that somebody sends is no evidence. A stage whose own status is
  `not_run` (a run narrowed with `--only`, `--gold` or `--hierarchy`) is `stage:<name>` `not_run`.
- The overall status (and exit 0) is `pass` only when every required stage ran, is current and passed.
- `report.json` holds `status`, `generated_at`, `config` (file name), `required`, `missing_required`, `stages`
  (per stage: `status`, `counted_as`, `required`, `stale`, `counts`, `failing`, `not_proven`,
  `next_safe_action`, `started_at`, `finished_at`), `not_run`, `stale`, `not_proven`, `trusted_sql` and
  `next_safe_action`, and since 0.67.0 `origin` when a stage recorded one (how it was compared, in counts). An
  unreadable `result.json` becomes a synthetic `result_file` error for that stage.
  `report.md` renders the same: a status table, missing or stale stages, the checks that did not pass, every
  not-proven line, every stage's next action and the trusted code (`sql_violation` shapes and gold SQL files).
- **Warnings** (since 0.67.0): when rows violate a rule with `severity = "warning"` in a stage that is not stale,
  `report.json` has `warnings` (`stage`, `id`, `config_ref`, `violations`; each rule once, from the first stage that
  recorded it), `report.md` a `## Warnings` section and the console a `WARN` line per rule. No status changes. Since
  0.68.0 the `cube:filter_spelling:*` checks of `cube` and the `lookup:*` checks of `build` are among them.
- **Evidence** (since 0.23.0, only when a verify result is among the results): `report.json` gains `evidence` (its
  last key), `report.md` a `## Evidence` section before `## Not proven`, and the console `  EVIDENCE  ` lines after
  the NOT PROVEN lines. Since 0.67.0 they also count the gold queries with authored expected rows (a mistake that the
  gold SQL shares with `crosscheck.toml` passes every stage of the pipeline; such rows can show it, and for one SUM or
  COUNT the definition of `measure-oracle` can) and name the shapes and `no_children` values, up to five, because every
  check of such a rule reads the same entry. They change no verdict; see "Evidence kinds"
  below. A report without a verify result has none of them (the compatibility goldens hold this).
- Inputs: `sxc.py` records `result.inputs_fingerprint(cfg)` (SHA-256 of `crosscheck.toml` and of the gold SQL
  files) in every result, taken before the stage runs. Every byte counts, comments and line ends included; the results
  are current again when a file gets its old bytes back. `report` marks build, reason and cube stale when the
  configuration changed since they ran, and verify when the configuration or a gold file changed
  (`reason=stale`, `why=inputs_changed`); a result without a fingerprint cannot be shown to be current. A stage that
  stopped leaves the single `stage` error and no fingerprint. Since 0.68.0 `report` tells it as such (`why=stopped`,
  `after` "its own stop") and repeats the stage's own next step in its `next:` line; until 0.67 it named `crosscheck.toml`
  as changed. After Ctrl+C or an unexpected error there is no step to repeat, and the line names the stage to run again.
  The verdict is the same.
- A result of doctor that did not pass counts, whatever its age. When a later stage of the pipeline finished after it
  (`finished_at`), the next step says since 0.68.0 that doctor has to run again, and `report.md` leaves out what doctor
  advised then; `report.json` keeps it under `stages`.
- Engine: the same inputs hold `engine_sha256`. Since 0.68.0 `engine_files.py` reads from the code which files it
  covers. The search starts at `sxc.py` and follows every import of the package, at any depth, also one inside a
  function or through the table of stages, and adds the programs, adapter files and data files that a reached module
  names in quotes. An import whose target cannot be read makes every file count. Left out are the version number in
  `__init__.py` and `optional_stages.py`, the command line of all other stages: `sxc.py` loads it only when the command
  line does not start with a stage of the pipeline. Outside the pipeline, six of the stages that read a configuration
  record the hash of their own files: `expect`, `data-rules`, `measure-oracle`, `grain`, `check-model` and `okf`. The
  results of the others do not show which version of the code made them. `tests/test_engine_files.py` changes files on
  both sides, and
  `tests/test_engine_files_pg.py` compares the derived files with those that real runs of the pipeline load. The
  table for users is in [config.md](../skills/semantic-crosscheck/references/config.md#what-the-engine-fingerprint-covers).

### What a result belongs to

Since 0.67.0 (`origin.py`). A saved pass says that the checks held, not where and when. `origin.begin` and
`origin.finish` run around build, reason, cube and verify, next to the data revision and runtime probes, and store the
result's `origin`:

| Key | Content |
|---|---|
| `database_sha256`, `database_form` | SHA-256 over the system identifier of the server (`pg_control_system()`), the oid of the database and the output schema (`control`). Where the check role may not execute that function, or the service does not offer it: over the name and the oid of the database and the output schema (`catalog`) |
| `source` | `mode` (`source.data_fingerprint`), `status` (`stable`, `changed`, `unavailable`), `reason`, `relations` with `rows` and `sha256` per relation, `changed` (names of the entries whose data changed while the stage ran); `names`, `unreadable` and `unexplained` only when they say something |
| `generated` | `rows` and `sha256` of every closure table (`closure:<h>`), `sha256` of the definition of every generated view (`view:shape:<id>`, `view:rule:<id>`, `view:rules_subjects`). build records them when it ends, reason and verify when they start; cube has no such key |
| `files` | `sha256` of the files in `build/` (build; without `fk_review.sql`, which no stage reads and a person edits) and of `cube/model.json` and everything below `cube/model/` (cube when it ends, verify when it starts, which is what Cube serves); reason has no such key |

- **Digest of a relation.** SHA-256 over the relation's name, the names and types of the columns that count, the number
  of rows and `sum(hashtextextended(ROW(columns)::text, 0))`, read with fixed session settings. The order of the rows
  does not matter, repeated rows do. It is salted with the identifiers of the database, so a guess about a small table
  cannot be confirmed from a result file.
- **Relations.** `entities.<name>` is the table or view of an entity. `shapes.<n>` is a relation that only an
  `sql_violation` reads. `gold.<n>` (verify only) is a relation that only gold SQL reads, or further columns of an
  entity that only gold SQL names; the other stages do not depend on them. Numbered entries list the shapes or gold
  queries in `names`. They come from `EXPLAIN (GENERIC_PLAN, VERBOSE, FORMAT JSON)`, which shows tables, and from the
  names in the text, which show views. A view is read as a view, so a new definition that gives other rows is seen.
  System catalogues are left out, and so is what `build` writes: that is compared as `generated`, also when gold SQL
  reads it. Other tables and views in the output schema count, because the check role can create its own only there.
- **Columns.** Of an entity: those the configuration names and those whose name occurs as a word in an `sql_violation`,
  for verify also in gold SQL; every column when such a text reads columns it does not name (`*` other than `count(*)`
  and multiplication, `NATURAL JOIN`, a whole row, a table, view or join whose alias has a list of names, a name written
  as `U&"..."`). Such a list behind a function or a subquery or in the header of a CTE does not count. Of the other
  relations: every readable column. Tables and columns that only SQL texts name and the check role may not read are
  counted in a NOT PROVEN line.
- **One reading** is one short connection with one `READ ONLY REPEATABLE READ` transaction under
  `source.statement_timeout_ms`. A stage makes one before it opens its own connection and one after it closed it.
- **A stage's status never changes** because of its origin. When the source data changed while it ran, it says so in a
  NOT PROVEN line, and if it failed, its next step starts with that: the comparison may have seen two states.

`report` reads the same values again. A stage whose inputs, Cube runtime, data revision and runtime evidence still match
is judged by the first difference, in this order:

| `after` | `why` | When |
|---|---|---|
| `database` | `database_unreachable` | the DSN variable is set, but no connection is possible (one that is lost during the comparison stops `report` with exit 3 since 0.68.0) |
| `database` | `database_changed` | another `database_sha256` |
| `generated files` | `generated_files_changed` | a file that the stage wrote or served differs or is missing, or `cube/model/` has one more. The `.yml` and `.yaml` files among them at which `cube` would stop are listed under `move_out`, and the next step of `report` begins with moving them out |
| `generated tables` | `generated_tables_changed` | a closure table or generated view differs from the one the stage recorded (build, reason, verify) |
| `source data` | `data_changed` | a digest differs, or the data changed while the stage ran |
| any | `data_unverified` | a value could not be read then or now, or a passing result does not record it |

Such a stage is stale (`reason=stale`, with `names`), and the stages after it follow as `stale_dependency`. With
`source.data_fingerprint = "disclose"` the last two rows, as far as they are about source data, give NOT PROVEN lines
instead; with `"off"` the source data is not read. The database, the generated tables, views and files are compared in
every mode. When the DSN variable is not set, the database is not contacted: the files are compared, the stages are
compared with the one that finished last, and a NOT PROVEN line says that later changes are not seen. Results of an
earlier version have no `origin`; their engine fingerprint makes them stale. When no result has one, `report` says that
nothing was compared with the database. `report --permitted-assumptions` knows two codes for this:
`database_not_contacted` and `source_data_not_compared`.

Not seen: a change that was undone between two readings, tables that are read only inside a function, and another
database behind `cube.dsn_env`. A view with `now()` or `random()` in a column that counts differs at every reading. A
grant or revoke of `pg_control_system()` between two stages looks like another database. A physical copy of the server
(a standby, a restored base backup) has the identity of the original; its data and generated tables are compared all
the same.

### Evidence kinds

Every check of `doctor`, `demo`, `build`, `reason`, `cube`, `verify`, `report` and `semantic-preflight` has one
evidence kind, which says what the two sides of the check are. It does not say that a side is right.

- **authored**: one side is the rows of a gold SQL file a person wrote, with no generated text in it. Authored says
  who wrote one side; it does not say that the gold SQL is right or independent of the configuration.
- **recomputed**: one side is recomputed from source rows by engine code that imports no generator module and reads
  no generated artifact on that side. It is independent of generator code, not of the configuration entry (the
  closure oracle reimplements the builder's rules).
- **generated**: both sides come from `crosscheck.toml` through generators, or one generated layer is compared with
  itself. A second engine is not enough: the OWL closure check runs HermiT, but its OWL side is built by the
  ontology generator and its SQL side reads the generated closure table.
- **structural**: there is one side only: a rule on the data, the configuration, the environment, the served
  model, the scope or the bookkeeping of a run.
- **mutation**: a V4 mutant check. A pass means that a suite item failed against the mutant, not that a gold query
  did.
- **unclassified**: no row below names the check. It is never counted as authored or recomputed.

To decide a kind, name the code behind each side, then take the first that applies: one side only is structural;
a V4 mutant is mutation; a side that is a gold SQL file without generated text is authored; a side that reads only
source rows through code whose module-level imports reach no generator module (`cube_gen`, `closure`, `shapes`,
`shape_q`, `mutate`, `owl`) is recomputed; anything else is generated. Sharing the configuration does not make a
side generated; sharing generator code or a generated artifact does. Imports inside functions that only serve
provenance metadata do not count. A unit test pins the module-level imports of every recomputed row.

The registry is `evidence.RULES`. Its rows are ordered, the first row that names a check wins and there is no
default row. The table is rendered from the registry, and a unit test keeps the two equal. `*` stands for one or
more id segments.

| # | Stage | Check ids | Kind | Why |
|---|---|---|---|---|
| 1 | any | `stage`, `data_revision:stable`, `data_revision:current`, `runtime_evidence:stable`, `runtime_evidence:current` | structural | the stage run and its data and runtime revisions: one side |
| 2 | doctor, demo, cube, semantic-preflight, report | every id | structural | the environment, the demo load, the served model, an offline preflight, report bookkeeping: one side |
| 3 | build | `source:rows`, `node_key:<entity>`, `lookup:<entity>:<name>`, `factor:<measure>`, `shape:<id>`, `closure:<h>`, `rule_view:<id>`, `rule_subjects:view`, `build:clean` | structural | a rule on the source data, or the build's own outcome: one side |
| 4 | build | `closure_apply:<h>` | generated | the closure table against a recomputation by the same builder in the same transaction |
| 5 | reason | `shacl:meta:generated`, `owl:consistency`, `owl:explanation`, `scope:shacl`, `scope:owl`, `v5:witness:<name>`, `oops:<code>`, `oops:scan` | structural | the generated shapes' syntax, the ontology's consistency, parts left out, synthetic graphs the engine wrote, and an external pitfall scan's judgement on the generated ontology: one side, not this data |
| 6 | reason | `shacl:pair:<id>`, `shacl:<id>`, `shacl:gold:<id>`, `shacl:astrea:<id>`, `shacl:jena:<group>`, `owl:elk`, `owl:owlrl`, `v5:defined:<name>`, `v5:closure:<h>` | generated | both sides come from one shape entry or one ontology definition; the OWL closure is built by the ontology generator and compared with the generated closure table (a second engine is not an independent side) |
| 7 | verify | `v1:<gold>`, `v2:<gold>:<stratum>` | authored (generated when the gold SQL contains generated text, unclassified without a recorded gold kind) | one side is the rows of a gold SQL file a person wrote; authored says who wrote it, not that it is right |
| 8 | verify | `v3:closure_oracle:<h>` | recomputed | the raw edges recomputed in Python by code that imports no generator module |
| 9 | verify | `v3:*`, `v3w:*` | generated | Cube against SQL built from the configuration by generator code (the measure filter, the closure table), or Cube against Cube |
| 10 | verify | `v4:suite`, `scope:v1`, `scope:v2`, `scope:v3`, `scope:v4`, `scope:gold:<gold>`, `gold_values`, `gold_evidence:<element>`, `gold_lineage:deployed_relations` | structural | scope, suite coverage, whether a value was compared, element evidence and deployed relation structure |
| 11 | verify | `v4:<operator>:<target>` | mutation | a broken copy of the generated model served to the suite; pass means a suite item failed against it |
| 12 | reason | `reason:subset:jena:<group>` | generated | the fast engine's accepted set checked as a subset of the reference oracle's accepted set over one generated shape and data graph (a second engine is not an independent side) |
| 13 | decisions, claims, universes, census, impact, error-report, guardrail, constant-sensitivity, report-audit, challenge, signature, pairs | every id | structural | an optional offline diagnostic contract over local declarations, files or receipts: one side |

The only kind a stage records is the kind of a gold query in the verify result, and it applies to `v1:<gold>` and
`v2:<gold>:<stratum>` only. It can lower authored to generated, never raise a kind: a gold entry recorded as
authored with generated text, or with any value other than authored or generated, counts as generated and is
counted as overridden. Without a gold entry these checks count as unclassified.

#### Generated text in gold SQL

At plan time verify reads each gold file once (the file the input fingerprint hashes) and matches its text; the text
is never stored. Comments (`--` to the end of the line, `/* */`, nested as PostgreSQL nests them) are removed outside
single-quoted literals and double-quoted identifiers, each comment becomes one space, and whitespace runs collapse to
one space. No other normalisation. Then, in this order:

1. `output_schema`: the output schema as a qualifier, `(?<![A-Za-z0-9_"])"?<schema>"?\s*\.`, case-insensitive.
   Reading generated tables or views is never independent.
2. `relation:<name>`: the bare name of a generated relation as an identifier, `(?<![A-Za-z0-9_."])"?<name>"?(?![A-Za-z0-9_])`,
   case-insensitive: `<h>_closure` and `<h>_cycles` of every hierarchy, `v_shape_<id>` of every shape, any `v_rule_`
   followed by 1 to 56 characters of `[a-z0-9_]`, and `v_rules_subjects`, in this order. verify does not read the
   rule file, so rule views are matched by their prefix, and any number of matches gives the one fixed item
   `relation:v_rule_*`, never the text that matched (it may be the content of a literal). Gold SQL runs with the
   connection's own `search_path`, so a gold query can read a generated table without naming the schema. A source
   table or CTE with the same name is found too; that only lowers a kind.
3. `filter:measures.<m>`: a clause of `cube_gen.where_clauses(m)` other than the first (the grain clause
   `t."<by>" IS NOT NULL` is too common), whitespace-collapsed, occurs in the text. `cube_gen.where_sql(m)` is these
   clauses joined with `AND`.

Case folding in rules 1 and 2 is ASCII only, as PostgreSQL folds unquoted identifiers: a non-ASCII lookalike of a
letter (U+017F for `s`, U+212A for `k`) does not match, and a non-ASCII letter right after a name does not stop a
match. Rule 3 is an exact, case-sensitive substring match. Every item is built from the configuration or is fixed
text, so nothing the gold SQL holds reaches a result.

Any match makes the kind of the gold query `generated` (`gold[].kind` and `generated_text` in the evidence object):
its `v1:<gold>` and `v2:<gold>:<stratum>` checks count as generated, its items run after the authored items in V4
(section 7), and its comparisons and kills give no facet authored evidence. V1 and V2 statuses do not change; V4
statuses and `killed_by` can change, because the suite order changes (section 7, "What killed a mutant"). Not found:
paraphrased copies (a hand-written `upper(btrim(s.location_id)) IN ('MAIN', 'SUB')` does not match the generated
`upper(btrim(t."location_id")) IN ('MAIN', 'SUB')`), generated SQL reached through a view the user made, and
dynamic SQL. A gold file that cannot be read is not flagged; its comparisons error as before. A unit test holds the
five demo gold queries free of every match.

#### Hard cases

| Case | Kind | Why |
|---|---|---|
| Gold SQL copied from generated SQL (a verbatim filter clause, the output schema or a generated relation's name) | `generated`, the whole gold query; its facets and kills give no authored evidence | the rule above |
| Gold SQL copied but paraphrased | `authored` | not detectable; every authored count reads "a person wrote one side" |
| `v3:total:<member>` of a measure | `generated` | its SQL side calls `cube_gen.where_sql`, the same call that builds the Cube measure's WHERE |
| `v3:total:<member>` of a closure member | `generated` | both sides read the closure table build wrote |
| `v3:additive:<member>:<member>`, `v3:pair:<member>+<member>`, `v3w:pair_witness:<member>+<member>` | `generated` | Cube against Cube, or against SQL built with `cube_gen.where_sql` |
| Expected rows of `expect` | not counted | report never reads the expect result |
| `v3:closure_oracle:<h>` | `recomputed`, but no facet evidence | it never reads Cube and is not replayed against mutants |
| `v5:closure:<h>` | `generated` | a second engine, but its OWL side comes from the ontology generator and its SQL side is the generated closure table: a swapped `parent`/`child` in the configuration reaches both the same way |
| `closure_apply:<h>` | `generated` | the same builder in the same transaction |
| `v5:witness:<name>` | `structural` | a synthetic graph the engine wrote: it tests templates, not this data |
| A V4 kill by an authored item that sees the change only through a join | `mutation`, `detection = authored` | the gold rows differed from Cube's |
| A V2 stratum whose bindings were all empty, a V1 binding with no row | `authored`, listed in `zero_row_checks` (`empty_stratum_zero_row_checks` for a stratum named `empty`) | the kind says who wrote the side; the list says nothing was compared |
| A `shacl:<id>` or `shacl:pair:<id>` pass with no flagged key, a `v5:closure:<h>` pass without pairs, a `v3:pair:<member>+<member>` pass that compared no key (since 0.25.0) | `generated`, not in the zero-row lists; `empty = true` and a `not_proven` line in its own stage | the kind says what the sides are; the flag and the line say that no key was flagged (SHACL), that there was no closure pair, or that no key was compared (pair tests); the evidence object and its rule version are unchanged |
| `v1:<gold>` and `v2:<gold>:<stratum>` of a gold query without parameters | both `authored`; the same binding is compared twice (`comparisons` counts 2) | V1 replays the first binding and V2 the same single binding (`all`); the report.md table says "v1 repeats the first binding of v2" |
| Optional diagnostics, `data-rules`, `expect` | not counted | they are not report stages |

#### Gold accounting and facets

Per gold query verify records `compares` (the Cube members of its `map`, the only members `compare_rows` compares),
`uses_only` (members used only in filters, time dimensions or segments), `comparisons` (V1 and V2 comparisons that ran
without error), `nonempty_comparisons` (those with a row on either side) and `value_rows` (per compared member, see
section 7, V1/V2 compare). The kind of every planned gold query is stored before planning can stop (a gated gold query
has a kind too); items of a gold query unknown to the plan have kind `unclassified` and keep rank 0 in the V4 order.

A facet is a part of a measure, hierarchy or class column that a gold query can compare. The facets come from the
configuration and, for the class column, from the entity cubes of the served model; the generated model has no other
joins.

| Element | Facet | Compared by a gold query whose `map` holds | Mutated by |
|---|---|---|---|
| `measures.<m>` | `m_<m>.value` | it | `measure_filter_drop`, `measure_normalization_drop`, `measure_agg_to_max` |
| `measures.<m>` with a kind or setting of 0.68.0 | `m_<m>.value[<setting>]`: the kind itself (`avg`, `count_distinct`, `ratio`), `scale`, each part (`numerator`, `denominator`, the name of a term), `filter_not.<column>`, `filter_range.<column>`, `factor`, `divisor`; for `avg` and `count_distinct` also `filter` and `filter_normalized` | never by a right value alone (below) | the operators of 0.68.0 (section 7), `measure_filter_drop`, `measure_normalization_drop` |
| `measures.<m>` with a `timezone`, its own or that of its parts | `m_<m>.ts[timezone]` | never by a right value alone (below) | `dated_days_in_utc` |
| `measures.<m>` with `date_column` | `m_<m>.ts` | it | `dated_shift_one_day` |
| `measures.<m>` with `closure_join` (one hierarchy) | `<h>_closure+m_<m>` | a member of `<h>_closure` and `m_<m>.value` | `closure_join_swap` |
| `measures.<m>` with a node, no `date_column`, a single-column node key | `<node>+m_<m>` | a member of the node cube and `m_<m>.value` | none |
| `ontology.class_column` (when set) | `<entity>.<class_column>` for every entity cube of the model that has the column; when none has it, the one facet `*.<class_column>` (cube `*`, never in a model, so its reason is `not_in_model`) | it | none |
| `hierarchies.<h>` | `<h>_closure.qty`, `<h>_closure.path_count`, `<h>_closure.min_depth` | it | `closure_qty_single_path`, `closure_path_count_one`, `closure_depth_shift` |
| `hierarchies.<h>` | `<h>_closure.max_depth`, `<h>_closure.pairs` | it | none |
| `hierarchies.<h>` | `<h>_ancestor.*`, `<h>_descendant.*` | any member of that cube | none; `closure_end_swap` for the descendant cube |

A facet in brackets is a setting that the value depends on. That a gold query shows the right value today does not say that
a wrong setting would be seen, so such a facet is never `compared`: it is `detected` when an authored gold query failed
against one of its mutants. When authored gold queries compared values of the measure and none of them did, the gap is
`no_effect_on_data` (every mutant of the setting is equivalent on this data) or else `not_detected`. These two gaps have
no line N4, because every mutant already has a check or a not_proven line of its own, or line N7 names its operator.

The status of a facet is the first that applies: `compared` (an authored gold query compares it, had a comparison
with rows and counted `value_rows` above 0 for a member of the facet, for a join facet `m_<m>.value`; this means
compared with rows that hold a value, not that a wrong value would be seen), `detected` (a V4 check on the facet has
`detection = authored`; only this shows that a change was seen), `accepted` (the facet or its element is listed in
`verify.accepted_gaps`), else `gap` with the first reason that applies: `not_in_model` (a cube of the facet is not in
the model, for example a closure cube skipped at cube time), `no_values` (authored gold queries compared rows, every
gold value of the facet was NULL, 0 or empty), `no_rows_compared` (they ran, every comparison was empty),
`gold_not_run` (none of them ran: gated, a plan problem, no binding, every comparison errored), `generated_text` (only
gold queries with generated text compare it, or use it), `filter_only` (authored gold queries use it only in filters,
time dimensions or segments), `no_gold_reads` (no gold query uses it). A gap line names the golds behind its reason:
the authored ones that compare the facet for `no_values`, `no_rows_compared` and `gold_not_run`, the generated ones
for `generated_text`, the authored filter users for `filter_only`, none otherwise. Facets are judged only on
full-scope runs (every part of `--only` and every configured gold query planned; a `--gold` naming all of them is full
scope). A narrowed run records `facets` null and `facets_reason` "narrowed", writes no facet line and never shows
"0 of 0".

In disclose mode a facet gap changes no status, with one exception that is a check of its own: `gold_values` (section
6) is `not_run` when the gold comparisons held no value at all of a measure they compare. It does not follow the facet
status: every kind of gold query counts, a 0 that Cube returns is a value although the facet reason is then
`no_values`, and a facet that is `detected` through a mutant kill is still named when its measure had no value. It is
`not_run` as well for a configuration of measures alone, without a gold query (`no_gold_queries`).

#### The verify evidence object

`verify/result.json` gains the top-level key `evidence` (only verify writes it): `schema_version` 1, `rule_version`
(of the registry), `mode` (`disclose` or `require`), `scope` (`full` or `narrowed`), `gold` (one entry per selected
gold query of the run: `id`, `kind`, `generated_text`, `compares`, `uses_only`, `comparisons`, `nonempty_comparisons`,
`value_rows`), `facets` (one row per facet: `element`, `facet`, `status`, `reason`, `compared_by`, `uses_only_by`,
`detected_by`; null on a narrowed run), `facets_reason` ("" or "narrowed"), `zero_row_checks`,
`empty_stratum_zero_row_checks`, `gold_no_rows` (gold ids with at least one comparison and none with rows) and
`mutation` (`operators_selected`, `operators_not_selected`, the eight buckets, `generated_only`: the ids of the
`killed_generated_only` bucket, and `operators_of_kinds` when the configuration needs operators of 0.68.0). On a run without V4 the buckets are all 0; report does not show such a split as clean.
Lists hold ids only; lists in lines are cut at 10 ids with `, and <n> more`.

#### Codes

| Where | Codes |
|---|---|
| V4 `detection` | `authored`, `generated_only`, `unattributed`, `none` |
| facet `status` | `compared`, `detected`, `accepted`, `gap` |
| facet `reason`, `gold_evidence` `reason` | `not_in_model`, `no_values`, `no_rows_compared`, `gold_not_run`, `generated_text`, `filter_only`, `lineage_unresolved`, `generated_dependency`, `no_gold_reads`, `not_detected`, `no_effect_on_data` |
| mutant split buckets | `killed_authored`, `killed_generated_only`, `unattributed`, `accepted`, `survived`, `not_judged`, `equivalent`, `not_applicable` |
| V4 `reason` (require mode) | `generated_only`, `unattributed`, `suite_incomplete` |
| `v1:<gold>` `reason` (require mode) | `no_rows_compared` |
| `gold_values` `reason` | `no_values_compared`, `no_rows_compared`, `no_gold_queries` |
| report.json `mutation_reason` | `not_recorded`, `not_included`, `v4_not_run` (empty when the split is shown) |
| report.json `facets_reason` | `not_recorded`, `not_included`, `narrowed` (empty when facets are shown) |

#### Not proven lines

verify writes these lines (exact texts; `{...}` is filled in, lists are cut at 10). Order: the gold lines (per gold
query: N1, R, N2, N3) after the V3 lines and before V4's; N5, N5a, N5b and N6 right after V4's own lines and before
the sampled-pair line; then G1 or G2 and N7; the facet lines N4 and N4a last, before the unbound-evidence lines.

| Line | When | Text |
|---|---|---|
| N1 | the gold SQL names the output schema | `gold:{g}: the gold SQL names the output schema {schema}; v1:{g} and v2:{g}:* count as generated evidence, not authored` |
| R | the gold SQL names a generated relation; `{names}` are the matched names, comma-separated, in the order of rule 2 (a rule view reads `v_rule_*`) | `gold:{g}: the gold SQL names the generated relation {names}; v1:{g} and v2:{g}:* count as generated evidence, not authored` |
| N2 | the gold SQL contains a generated filter clause | `gold:{g}: the gold SQL contains the generated filter of {refs} verbatim; v1:{g} and v2:{g}:* count as generated evidence, not authored` |
| N3 | every comparison of the gold query that ran ({n} of them) had zero rows on both sides; {ids} is `v1:{g}`, `v2:{g}:*` or both, for the parts that ran | `gold:{g}: every comparison that ran ({n}) had zero rows on both sides; {ids} pass without comparing any row; add a binding, stratum or parameter set with rows` |
| N4 | disclose mode, full scope: an element with a facet gap; each gap reads `{facet} ({reason}: {golds})`, without `: {golds}` when none is named | `{element}: no authored evidence for {gaps}; only checks between generated layers cover these facets; add a gold query, stratum or parameter set that compares them, or list them in verify.accepted_gaps` |
| N4a | both modes, full scope: an element with accepted facets | `{element}: no authored evidence for {facets}; accepted by verify.accepted_gaps, so this is not proven` |
| N5 | disclose mode: a `generated_only` kill not listed in `verify.accepted_gaps` | `{cid}: killed by {item}, a check between generated layers; no replayed gold item detected this change to {config_ref} ({readers}); {remedy}` |
| N5a | both modes: a `generated_only` or `unattributed` kill listed in `verify.accepted_gaps` | `{cid}: killed only by {item}, a check between generated layers or of no known kind; accepted by verify.accepted_gaps, so this is not proven` |
| N5b | require mode: such a kill, not listed, with suite items left out (`not_run`, `suite_incomplete`) | `{cid}: killed only by {killer}; gold items were left out ({excluded}), which might have detected it; not judged` |
| N6 | disclose mode: an `unattributed` kill not listed | `{cid}: killed by {item}, which no evidence rule classifies; no replayed gold item is shown to have detected this change to {config_ref}` |
| N7 | both modes: `verify.mutation_operators` leaves operators out (also on narrowed runs); report writes the same line when it shows the mutant split | `verify.mutation_operators leaves out {ops}; V4 judges only the selected operators, so changes of those kinds are not proven to be detected` |
| G1 | both modes, full scope: measures without a value in any gold comparison that `verify.accepted_gaps` lists | `gold_values: {refs} held no value in any gold comparison; accepted by verify.accepted_gaps, so this is not proven` |
| G2 | both modes, full scope: every gold comparison had zero rows on both sides, and `verify.accepted_gaps` lists every facet those gold queries compare | `gold_values: every gold comparison had zero rows on both sides ({golds}); accepted by verify.accepted_gaps, so nothing they compare is proven` |

`{readers}` is `gold queries that compare {facet}: {ids}` or `no authored gold query compares {facet}` (`{facet}` is
"the changed element" for an operator without a facet). `{killer}` is `{item}, a check between generated layers` for a
`generated_only` kill and `{item}, which no evidence rule classifies` for an `unattributed` one. `{remedy}` depends on
the operator (`{m}` is `measures.<m>`):

| Operator | Remedy |
|---|---|
| `measure_agg_to_max` | `a gold query that returns one row per key of {m} cannot see this change, because the measure cube holds one pre-aggregated row per key; add a gold query that aggregates {m} over more than one key` |
| `measure_filter_drop`, `measure_normalization_drop` | `add a gold query, stratum or parameter set whose keys have source rows that the filter of {m} excludes` |
| `dated_shift_one_day` | `add a parameter set whose date range ends on a date with rows of {m}` |
| `measure_average_of_averages` | `add a gold query that shows {m} for several keys in one row, for example per class, or for several days of a dated measure` |
| `measure_average_counts_nulls` | `add a gold query, stratum or parameter set whose keys have source rows of {m} without a value` |
| `measure_distinct_to_count` | `add a gold query in which a value of {m} occurs more than once, for example per class` |
| `measure_part_filter_drop` | `add a gold query, stratum or parameter set whose keys have source rows that the filters of this part of {m} exclude` |
| `measure_term_drop`, `measure_term_sign` | `add a gold query, stratum or parameter set whose keys have rows of this term of {m}` |
| `measure_filter_not_drop` | `add a gold query, stratum or parameter set whose keys have source rows that filter_not of {m} excludes` |
| `measure_range_drop` | `add a gold query, stratum or parameter set whose keys have source rows outside the range of {m}` |
| `measure_range_edge` | `add a gold query, stratum or parameter set whose keys have a source row exactly at this limit of {m}` |
| `measure_factor_drop` | `add a gold query, stratum or parameter set whose keys have source rows of {m} with another factor than 1` |
| `measure_divisor_drop` | `add a gold query, stratum or parameter set whose keys have source rows of {m} with another divisor than 1` |
| `dated_days_in_utc` | `add a gold query that shows {m} by day or month, or a parameter set whose date range starts or ends on a day with rows in the hours in which UTC has another date` |
| any other | `add a gold query, stratum or parameter set that would detect it` |

Next actions (`next_safe_action`) for the checks require mode adds or rewrites, and the texts both modes use:

| Check | Text |
|---|---|
| `v4:<operator>:<target>` `fail` (`generated_only`; for `unattributed` the middle reads `no replayed gold item is shown to have detected it ({readers})`) | `{cid}: only {killer}, detected the mutant; no replayed gold item did ({readers}); {remedy}, or list {cid} in verify.accepted_gaps, then rerun verify (do not drop the operator)` |
| `v4:<operator>:<target>` `not_run` (`suite_incomplete`) after a kill | `{cid}: killed only by {killer}, while gold items were left out ({excluded}): make every gold query and closure run (full verify, passing builds), then rerun verify` |
| `gold_evidence:<element>` `fail` | `{cid}: no authored evidence for {facets}; add a gold query that maps them and compares rows, or list them in verify.accepted_gaps, then rerun verify` |
| `gold_evidence:<element>` `fail` (`no_values`) | `{cid}: no authored evidence for {facets}: compared rows held no value of them (NULL, 0 or empty); add a binding or parameter set whose rows hold values, then rerun verify` |
| `gold_evidence:<element>` `fail` (`not_detected`) | `{cid}: every authored gold query still agreed when {facets} was changed: the not_proven lines of its v4 checks say which gold query would show it. Add one, or list it in verify.accepted_gaps, then rerun verify` |
| `gold_evidence:<element>` `fail` (`not_detected`, while `verify.mutation_operators` leaves operators out) | `{cid}: no authored gold query is shown to see a change of {facets}, and verify.mutation_operators leaves out {ops}: name the operators that change it, or list it in verify.accepted_gaps, then rerun verify` |
| `gold_evidence:<element>` `not_run` (`no_effect_on_data`) | `{cid}: no row of this data depends on {facets}, so no gold query can show a mistake in it: load rows for which it matters, or list it in verify.accepted_gaps, then rerun verify` |
| `gold_evidence:<element>` `not_run` | `{cid}: the gold queries that compare {facets} did not run, or the model lacks their cube; fix their errors or gates (rerun build and cube for a missing closure cube), then rerun verify` |
| `v1:<gold>` `not_run` (`no_rows_compared`) | `{cid}: every comparison of this gold query had zero rows on both sides; check its parameters, strata and the data, then rerun verify` |
| `gold_values` `not_run` (`no_values_compared`, both modes; `{its}` and `{it}` read "their" and "them" for several measures) | `{refs} held no value in any gold comparison (NULL, nothing counted, or no row at all): check {its} filter and load rows it selects, add a parameter set that reaches some, or list {it} in verify.accepted_gaps; then rerun verify` |
| `gold_values` `not_run` (`no_rows_compared`, both modes) | `every gold comparison had zero rows on both sides ({golds}), so nothing was compared: check the data and the parameters and strata of these gold queries, then rerun verify` |
| `gold_values` `not_run` (`no_gold_queries`, both modes) | `crosscheck.toml has no [[gold]] entry, so Cube was compared only with SQL made from the same file, which does not show a wrong column or filter of {refs}: add a [[gold]] query that reads {it} (references/config.md), or list {it} in verify.accepted_gaps; then rerun build, cube and verify` |
| `v4:<operator>:<target>` `fail`, survived (both modes) | `{cid} survived: no replayed suite item detects this kind of error in {config_ref}; add a gold query, a mapped column or a stratum that would, then rerun verify (do not drop the operator)` |

#### Configuration

`[verify] gold_observation`: `"disclose"` (default) or `"require"`; any other value is exit 2. `[verify]
accepted_gaps`: a list of strings, default `[]`; each is an element (`measures.<m>`, `hierarchies.<h>`,
`ontology.class_column` when it is set), a facet id of the table above (class facets are accepted for every
configured entity, since configuration validation has no model; the facet `*.<class_column>` is accepted through the
element `ontology.class_column`), or a V4 check id `v4:<operator>:<target>` of an
operator on a target it applies to; anything else is exit 2 naming the entry's position. A measure listed as
`measures.<m>` or `m_<m>.value` is accepted by `gold_values` too, which then passes with the line G1. Both keys live in
`crosscheck.toml`, so changing them changes the configuration hash and makes earlier results stale. In require mode,
on full-scope runs, every measure, hierarchy and `ontology.class_column` (when set) gets one `gold_evidence:<element>`
check after every other check (section 6): `pass` when no facet is a gap; `not_run` when every gap is `gold_not_run`,
`not_in_model` or `no_effect_on_data` (the reason is the first of them), and an element without any facet in the model is `not_run`
`not_in_model` (a set class column always has a facet: with `*.<class_column>` alone its check is `not_run`
`not_in_model` with `facets` 1 and `gaps` 1); otherwise `fail` with the reason of the first other gap in facet
order. Its detail holds `reason` (not on a pass), `facets`, `with_evidence` (compared and detected), `accepted`,
`gaps` and `operators_not_selected`, so a passing check shows which operators were dropped.

#### In report

With a verify result among the results it reads, report adds the `evidence` key to `report.json`, the
`## Evidence` section to `report.md` (before `## Not proven`) and `  EVIDENCE  ` console lines (after the NOT PROVEN
lines, before `next:`, not with `--quiet`); `report/result.json` gains no key and no report verdict changes. When the
shown mutant split leaves operators out, report also adds the line N7 to its own not_proven lines. The
fields and the exact texts are in [report evidence](contract-report.md#evidence-kinds-in-the-report). Kinds come from
this registry; the only recorded kind report reads is `gold[].kind`, lowered as above. Every check of an included stage
(a stage that counts towards the verdict and is not stale) counts once.

### Synthetic counterexamples and data provenance

The optional `counterexample` command is independent of the configured pipeline. It always ignores
the working-directory config and rejects an explicit `--config`. Two trusted SQL files run against
generated CTE fixtures using bound values in PostgreSQL read-only transactions. Since v0.68.0 every mode refuses a query
that names a schema, another relation than the generated tables or a parameter, or that is not one readable SELECT
(`fixture_relations`; exit 2 with the option, the file and the names, before a connection is opened): PostgreSQL would
read the real table, and the answer would say nothing about the generated rows. What a called function reads is not
seen. NULLs, duplicate join
keys, BOM diamond paths and date boundaries have deterministic generators. Successful unequal exact
row multisets are witnesses; query errors cannot be witnesses. Bounded agreement is `not_run` and
never proves equivalence. The shrinker preserves a mismatch while deleting rows and reports whether
it completed a deletion-1-minimal pass or exhausted its budget. Optional `--constraints FILE` validates
PK/UNIQUE/NOT NULL/FK/allowlisted CHECK rules before every SQL comparison; inadmissible deletions
are rejected without cascading. Minimality is then relative to admissible single-row deletions.
Profiles bind exact file bytes and mode in replay; constrained text uses explicit `C` collation.
Only the separate synthetic replay
artifact contains generated row values; results and reports contain statistics, IDs and hashes.

`--metamorphic-sql FILE` replaces the two-file comparison with a gold-independent check of one trusted
closure SELECT (columns `ancestor`, `descendant`, `qty`) over seeded `bom_diamond` fixtures (or the bounded
`bom_exhaustive` enumeration described below), with or without
`--constraints`. Q(a, d) is the path-product quantity: the sum over all paths of the product of `qty_per`. Each
admissible case runs the SQL on the original fixture and on four transformed fixtures, each in its own read-only
REPEATABLE READ transaction with bound values: `mr1_unfold` (shared sub-assemblies copied into a forest; summed
over copies, every instance answers like its original), `mr2_scale` (one multi-path line times K = 2:
Q'(a, d) = Q(a, d) + (K-1)·q·Q(a, u)·Q(v, d)), `mr3_disjoint` (a fresh component leaves original pairs unchanged
and adds no cross pair) and `mr4_unit_node` (a line split through a fresh unit node: original pairs unchanged,
Q'(a, w) = Q(a, u)·q, Q'(w, d) = Q(v, d)). Expected values use exact decimal arithmetic and the `number`
canonical form; absent pairs are 0, Q(x, x) = 1 only inside the formulas, and reflexive answer rows are not
compared. Every relation of a case is `not_run` when its fixture has no BOM line (`no_bom_lines`), a NULL parent,
child or quantity (`null_bom_value`), a quantity outside `numeric(18,6)` (`invalid_bom_value`) or a cycle
(`cycle`); a single relation is `not_run` without a diamond (`no_diamond`), a multi-path line
(`no_multi_path_edge`) or a quantity other than 1 (`no_non_unit_quantity`) where it needs one, when its
transformed fixture leaves the type domain or the profile (`type_domain`, `integrity_profile`), exceeds the row
bound (`size_bound`), needs an expected value exact arithmetic cannot represent (`inexact_arithmetic`), or
compares no pair (`no_pairs`); never `pass` without a compared pair. A relation `not_run` in every case gives the
check reason `no_admissible_generated_examples` (no case was checked) or `vacuous_for_every_case`. Database
and driver errors are `counterexample:query` errors; a lost connection (since 0.68.0) stops the stage with exit 3, and any
other exception propagates to `stage` (error). The search stops at the first case that
violates any relation and saves the original rows, the failed relations and every transform specification in
`fixture.json` (format `sxc-synthetic-metamorphic`); replay recomputes the transforms and refuses a file whose
recorded ones differ. Results carry counts, the seed and transform hashes. These relations cannot see errors
invariant under them (edge direction, a wrong quantity column, a filter mapping) and test only the given SQL:
the generated closure is tied to gold through V1/V3/V5, and a passing relation upgrades no other check. The idea
follows EDC (Detecting Logic Bugs in DBMSs via Equivalent Data Construction, PACMMOD 3(6), 2025); no code is used.

The seeded `bom_diamond` fixtures share one diamond topology, so a closure that uses `UNION` (set semantics) instead
of `UNION ALL` and collapses equal-product paths is seen only where the seeded quantities collide: with seed 7 the
original diamond has two equal-product paths in 2 of the 64 default cases (19 and 39, caught by unfolding) and
scaling creates one in 4 more. `--scenario bom_exhaustive` (with `--metamorphic-sql` only) replaces sampling by a
bounded-exhaustive enumeration (`bom_exhaustive.py`): every connected acyclic BOM of 2 to 4 parts with 1 to 5
`bom_line` rows, at most 2 rows per (parent, child) pair and `qty_per` in {1, 2}, one canonical representative per
isomorphism class (1,743 structures: 5, 153 and 1,585 for 2, 3 and 4 parts), each under two label placements
because ids are values in SQL: `topological` (parents get the smaller labels) and `reverse` (children do), 3,486
cases in a fixed order (case i is structure i // 2 under placement i % 2). Each original answer is compared with
`closure_oracle.expected_quantities`, the same exact Fraction fold that judges generated closures (duplicate lines
summed), in check `counterexample:metamorphic:oracle` (absent pairs 0, reflexive rows ignored, `Decimal` answers
converted exactly); the four relations also run on every case where they are not vacuous. The enumeration is not
sampled: `--max-examples` must be omitted or cover every case, and the oracle passes only when every admissible
case was compared. No check passes partially: a resource bound (`size_bound`, `inexact_arithmetic`) in an original
answer makes every check `not_run`; one hit only in a relation's own transform, transformed answer or comparison
makes only that relation `not_run`; at the first failure and in a one-case replay the failed checks `fail` and the
others are `not_run`; statement timeouts stay `counterexample:query` errors.
Inadmissible cases under `--constraints` are counted (`invalid_domain_examples`) and named in `not_proven`. The
first failing case stops the run and `fixture.json` also binds the case index, placement, structure index and the
SHA-256 of the whole enumeration; replay requires exactly that case. With the reference SQL a full run took 28 s
(26 s with the example profile) on a loopback PostgreSQL 17.5. The `UNION` closure fails deterministically at case 4
(two parallel `A -> B` lines with `qty_per` 1), the `min` candidate at the same case and a filter
`parent_id < child_id` passes every `topological` case but fails case 1 (`reverse`). Only the stated scope, both
placements and the `qty` column are tested; synthetic fixtures do not establish correctness on real data. The method
follows Marinov, Andoni, Daniliuc, Khurshid and Rinard, "An Evaluation of Exhaustive Testing for Data Structures"
(MIT CSAIL technical report, 2003); no code is used.
See [counterexample reference](../skills/semantic-crosscheck/references/counterexamples.md).

Optional `source.data_revision_sql_file` supplies a trusted, read-only single-text-scalar probe.
The operator must advance a never-reused revision atomically with every relevant source change.
Start/end probes bind build/reason/cube/verify evidence to the hashed revision; if Cube uses a different
DSN, probes on both endpoints must agree. The report checks current bindings only when the probe is
configured; otherwise it lists the data revision as unbound. The comparison of the content ("What a result belongs to")
does not replace a revision: it sees the data at the start and the end of a stage, not in between.
Missing or different bindings and changed engine/probe inputs invalidate evidence. A revision contract
does not provide a shared MVCC snapshot, and cannot detect omitted or reused revisions. SQL probes
and reference queries remain trusted code, not a security boundary. The engine digest covers plugin
Python/CLI sources, adapter files/pins and Python/direct Python package-version metadata. Optional
`source.runtime_evidence=true` separately binds actual PG endpoint versions/semantic settings,
Node/Java executable versions, the used HermiT JAR/classpath and the selected Cube installation's consumed
contents, with the pinned Cube version and the SQL planner the runner fixes (`cube_version`, `sql_planner`;
configured values, not read back from Cube) next to its package versions, so evidence recorded under another
planner no longer matches. It requires the complete installed runtime, adds bounded metadata/version/hash probes,
and invalidates missing/errored/changed evidence. With it disabled, no new runtime probes occur.
Historical results without current fingerprints must be rerun. These are observed boundary facts,
not cryptographic authentication, runtime attestation or a shared cross-session snapshot.

## 9. Demo reference (`expected.json`)

`demo` writes `demo/expected.json` in the output directory (`demo/.sxc/demo/expected.json` for the shipped
demo configuration): the numbers its independent Python implementation computed, grouped by what they are
compared with: `rows` (both variants; `demo:rows:<table>` and `demo:copy_on_error`), `graph` (both variants; edges,
orphan child references, `has_cycle`), `closure` (clean variant only: pairs, path counts, multi-path pairs,
depth histogram and a quantity checksum, compared with `closure:has_component`, `v5:closure:has_component` and
gold query `q04_depth_histogram`; the dirty variant has a cycle, so build refuses that closure and the section
says `compared: false`) and `planted_defects` (dirty variant: each defect's count and the check that reports it,
or the checks it exercises without being reported). See `commands/xc-demo.md` for the list.

## 10. Tests

- `python -m unittest discover -s tests -v` from the repository root (stdlib unittest only).
- Unit tests need no database. Integration tests are skipped unless `SXC_TEST_ADMIN_DSN` names a superuser
  connection; `tests/pgfixture.py` creates a throw-away database, the loader/check roles, the schemas and loads
  the demo, and `tests/test_docs_setup_roles.py` runs `docs/setup-roles.sql` through a minimal psql interpreter.
  Database and role names end in a token of the test run and are dropped when it ends, so two runs can use one
  server. `SXC_TEST_TIME_SCALE` (1 to 10, default 1) multiplies the time limits of the tests.
  Cube tests are also skipped unless an adapter installed from this checkout is present
  (`cube_run.installed(cube_home())`), OWL tests unless Java is available (`SXC_JAVA` or `java` on `PATH`).
- `tests/test_packaging.py` and `tests/test_docs_*.py` keep the documents, manifests and CI workflow in line with
  the code: stages, options, check ids, configuration keys and defaults, minimum versions and pins.
- The demo's `expected` numbers come from an independent Python implementation and are the reference for the
  closure, the shapes and the dirty-data findings.
- Data rules: `tests/test_data_rules_spec.py` (the rule-file model, the pattern subset, typing and position-only
  messages), `tests/test_data_rules_sql.py` (golden SQL per atom and kind, no configured constant in parameterized
  SQL, literal escaping, and a parse of both renderings with pglast when it is installed),
  `tests/test_data_rules_eval.py` (the hand-written outputs of the clean-room example in `examples/data-rules/`,
  three-valued logic, boundaries and planted evaluator defects), `tests/test_data_rules_stage.py` (a fake connection
  that answers only the statements the compiler generates: every status and reason, budgets, result-boundary scans,
  import independence) and `tests/test_data_rules_compat.py` (goldens captured on v0.21.1 for a configuration
  without `[data_rules]`). `tests/test_data_rules_pg.py` runs the example fixture on PostgreSQL 17, including SQL
  mutants that must make `rule_xcheck:<id>` fail; the strict CI integration job allows no skip.
- Evidence kinds (since 0.23.0, no database): `tests/test_evidence.py` (every registry row, no default row, the
  catalogue complete, the table of section 8 equal to the registry, downgrade only, the module-level imports of the
  recomputed row), `tests/test_gold_text.py` (generated-text matching, `where_clauses`, `value_rows`),
  `tests/test_verify_evidence.py` (gold accounting, facets and their reasons, zero rows, the suite order, the V4
  attribution guard `v4_pass_is_not_gold_detection`, a trace of a generated-only kill, the mutant split),
  `tests/test_require_mode.py` (every require-mode rewrite, and disclose outputs pinned by digest),
  `tests/test_gold_values.py` (since 0.67.0: a measure without a value in any gold comparison, a 0 that is a value,
  acceptance, narrowed runs), `tests/test_expected_checks.py` (since 0.67.0: models without a join or a closure cube,
  lost gold and scope checks, the expected list against the models of other configurations),
  `tests/test_config.py` (the two keys), `tests/test_report_evidence.py` (report section, lines and keys, the
  compatibility goldens without them) and `tests/test_docs_evidence.py` (the line texts, codes and tables of these
  documents against the code).
- Empty comparisons (since 0.25.0): `tests/test_empty_passes.py` (no database: `empty = true` and the `not_proven`
  lines of `shacl:<id>`, `shacl:pair:<id>`, `v5:closure:<h>`, `v5:defined:<name>` and the V3 pair tests in every
  mode, unchanged non-empty passes and fails, the same verdicts and evidence object in both `gold_observation`
  modes, the SHACL line of a whole reason run with pair checks, the same id cut in every stage),
  `tests/test_reason.py` (the clean demo's shapes and a demo emptied of parts, lines, stock and sales orders, with and
  without pair checks, on PostgreSQL) and `tests/test_docs_evidence.py` (the line texts this document quotes). The
  regular-expression match choice of the data rules: `RegexEnginesTest` (a difference that changes the output is a
  disagreement) and `RegexSameOutputsTest` (one that changes no output changes no verdict) in
  `tests/test_data_rules_pg.py`, and `tests/test_data_rules_eval.py`.


## Opt-in structured and finite-domain counterexample search

Saved operational result envelopes use the explicit `schema_version: 1` contract
in `result_contract.py`; valid unversioned legacy envelopes are supported. Strict
JSON decoding, field types, unique nonblank check IDs and supported statuses are
validated before aggregation. A malformed optional-stage file is a counted error
even if freshness fields are absent. Live generated SHACL reports likewise need a
usable declared PropertyShape and matching path before violation projection;
structural validity is not evidence authentication.

The standalone offline `boundary-schema --spec FILE` command derives a witness-v1
declaration for one supported integer, numeric(p,s) or date comparison. It does
not execute SQL, infer business constraints, invoke Z3 or become an operational
report stage. See [boundary-schema.md](boundary-schema.md). Separate opt-in TLP/
NoREC reduction uses the existing structured reducer with stable mismatch
signatures and source-bound replay; see [tlp.md](tlp.md) for its narrower claims.

The two-query mode adds `--shrink-strategy structured` and `--witness-schema FILE`.
The existing row-only path and version 1 replay remain the default. Structured reduction
attempts row deletion, reverse-FK closures and finite-rank non-key value simplifications
under one trial budget; each accepted operation descends the row-count/cell-rank measure
and restarts row deletion. The final single-row minimality flag is never global minimality.

A strict user declaration supplies types, finite domains and row bounds; optional Z3
encodes only the existing integrity language. It does not introspect operational schema
or encode SQL query conditions. One `--solver-timeout-ms` deadline covers compilation
and lexicographic model enumeration. Candidate models are independently domain-validated
and evaluated by the existing PostgreSQL read-only REPEATABLE READ comparator. The same
finite-domain and row-bound validator applies to reduction and replay steps.

Extended fixture version 2 binds exact declaration/profile and SQL bytes, generator,
strategy, seed and original synthetic input. Structured accepted traces are regenerated
from that input and checked before DB connection; row-only reductions must be subsets.
Saved statistics are untrusted: replay reevaluates SQL and recomputes shrink claims.
Only fixture files contain rows and transformation values; count-only results omit them.
Input drift and size limits prevent saving. No-model/no-disagreement/solver-unavailable
outcomes are not_run plus not_proven, never correctness or equivalence proofs.
See [the full input and replay contract](../skills/semantic-crosscheck/references/counterexamples.md#structured-reduction-and-typed-finite-domain-inputs).

## Optional diagnostic contracts

The [diagnostic design](diagnostic-contracts.md) defines three bounded opt-in paths. [SHACL repair](shacl-repair.md) binds independent reports and explicit target/immutable obligations to the same supported shapes before and after. [Grain contracts](grain.md) bind intended operation/key provenance independently of configuration and check real visible key/join assumptions. [OWL explanations](owl-explanations.md) preserve inconsistency and localize sufficient generated-axiom groups using the same reasoner; incomplete searches never certify minimality, and only finished full-set checks report a unique explanation over those groups. Since v0.48.0 the [Ontop diagnostic](ontop.md) compares Ontop SPARQL-to-SQL membership answers with direct SQL keys per entity; it is outside the default report verdict.

Standalone grain and shacl_repair results are not added to PIPELINE or promoted into default report success. Existing source revision probes and default semantics remain unchanged. Alias guards run before cleanup/failure writes; unverified aliases suppress writes. New stages return counts/ids/digests only. These features do not discharge current general-grain, shared-snapshot, full-SHACL or independent-reasoner limitations.

## Offline business-definition and structured-plan preflight

The optional [semantic-preflight diagnostic](semantic-preflight.md) evaluates
host-authored version-1 metric contracts and structured selections against
existing measure, Gold and generated Cube-member declarations. The pure
`business_contracts.evaluate(cfg, contract_document, plan_document)` constructs a
`semantic_preflight` Result with bounded positional checks, counts and fixed
reasons. Explicit metric IDs disambiguate normalized label/alias collisions;
complete conflicting bindings/context/period kinds fail. Missing information,
unresolved selections and selected candidates remain `not_run` with
`needs_clarification`. Empty scopes and malformed documents cannot pass.

A dedicated early CLI route requires explicit `--config`, `--contract` and
`--plan`, captures at most 256 KiB per file, and parses configuration from the
captured bytes with `config.loads`. It bypasses operational engine/Gold
fingerprint reads: Gold/revision SQL bodies, DB, network and model execution are
outside this route. Strict JSON shape/duplicate-key/type/depth/node limits and
input/output identity/content/alias guards precede cleanup and atomic result
publication. Evidence retains captured-input/generator digests and counts, not
supplied labels, definitions, terms, selected values, metric IDs, paths or SQL.
Observed local guards do not lock ancestors against hostile concurrent changes.

`reviewed` is an unauthenticated caller assertion. Unit, population,
denominator, time basis and timezone agreement does not prove SQL semantics;
period declarations neither bind SQL parameters nor establish date filtering.
No business truth, reviewer identity or generated Cube behavior is certified.
The NVIDIA sources are existing conceptual references reused for this specific
application; no upstream code/runtime or performance claim is incorporated.

The diagnostic is not in the default PIPELINE and cannot replace its operational
checks. Since v0.21.0 paired explicit sidecars opt report into current preflight
evidence; see the following section. Existing defaults and core dependency
pins are unchanged.

## v0.21.0 explicit evidence and separate diagnostics

[Contract report evidence](contract-report.md) extends authority only for paired
`[semantic_preflight]` selections. Exact selected-input and evaluator fingerprints,
recomputed checks and observed late-change validation prevent missing, stale or
different-sidecar evidence from satisfying that gate. Legacy configurations keep
their report behavior. [SQL structure](sql-structure.md) is a separate bounded
PostgreSQL17 parser diagnostic with explicit authored expectations and optional
pglast; it has no operational report authority. Since v0.68.0 it also reads output names (`as` in the expectation),
`:name` parameters and casts of parameters (`cast`); an output name without `as` is listed as not compared, a cast
without `cast` fails with `cast_mismatch`. [Bag/provenance fixtures](provenance-fixtures.md)
use original finite reference operations and literal expectations with separate
PostgreSQL companion tests, not a production provenance engine or universal proof.
No common cross-engine snapshot is introduced.


## v0.24.0 bounded mutation observation and authored aggregate fixtures

`verify.mutant_observation` defaults to `"first"`. Optional `"all"` continues the selected baseline-passing
suite within the existing per-mutant item budget, while returning the first non-pass result to authoritative
V4. The [matrix sidecar](mutation-matrix.md) separates observed mismatches from execution, errors and missing
observations; no report reader consumes it as proof. Later detections do not retroactively change the first
detector's evidence kind or satisfy require mode. Additional observations cost time and remain limited to the
selected data, operators, items and bindings. No shared cross-engine snapshot is introduced.

The separate [join/aggregate fixture corpus](join-aggregate-fixtures.md) extends synthetic test evidence with
duplicate equijoin cardinalities, NULL keys and aggregate empty/all-NULL rules. Original bounded Python
arithmetic and PostgreSQL are compared with independently authored literal expectations. Existing one-column
provenance fixtures remain unchanged. This is not an operational measure oracle or a general SQL evaluator.
No default dependency, CLI stage or production database workflow is added.

## v0.25.0 disclosed empty comparisons

A pass that compared empty sets is disclosed, never rewritten: `shacl:<id>` and `shacl:pair:<id>` where neither
pySHACL nor the view flagged a key, `v5:closure:<h>` and `v5:defined:<name>` without a pair or member on either side,
and a V3 pair test that compared no key (`shape_q.compared_no_key`) carry `empty = true`, the detail key V1 uses (on
a pair test: no key of the together answer was compared, while the alone answers may hold keys), and a `not_proven`
line (section 7; `v5:defined:<name>` had its line before). Statuses, the V4 baseline, the evidence object, its
schema and `RULE_VERSION` do not change, in either `gold_observation` mode; `report.md` lists the lines with every
stage's. Since 0.26.0 a passing `expect` case whose expected, gold and Cube rows are all empty also carries `empty = true` and a `not_proven` line. The data-rules pattern subset is
documented for what it guarantees (the same syntax read the same way, the refused constructs) and what it does not (a
backtracking bound, the same chosen match: [data-rules.md](data-rules.md#pattern-subset-text_quantity)); a difference
there that changes the rule's output stays a disagreement (`paths_disagree`), and one that changes no output leaves
the verdict the same under either reading.

## v0.26.0 runtime isolation, verdict hygiene and opt-in doctor gate

- **Stale own-verdict cleanup on exit 2:** early argument, preflight and configuration rejections remove an existing
  unaliased `result.json` of the invoked stage (and `report.json` / `report.md` for `report`) only when the file is a
  regular single-link file in an existing non-symlink directory, matches no CLI or configuration input path, and parses
  as a valid receipt of that stage. Input-alias and concurrent-writer guards remain intact.
- **Exit-code parity:** `grain` propagates `StageError` exit code 3 (`EXIT_ENV`) on missing DSN or unreachable database
  instead of collapsing it into an internal error; `expect` surfaces standard `config.load` errors when `spec_source` is
  not used while retaining full suppression whenever `spec_source` is present.
- **Runtime bounds and child environment allowlist:** `cube_run.child_env` passes only an explicit allowlist of OS and
  locale variables (`INHERITED_ENV_ALLOWLIST`) plus the Cube runtime variables, `db.connect` sets a bounded 30-second
  socket timeout (`CONNECT_TIMEOUT_S`; since v0.67.0 `read_only` and `write_tx` add their statement timeout to it,
  because it ended every statement after 30 seconds), `owl.hermit` bounds the HermiT Java subprocess (60 seconds;
  since 0.68.0 `verify.hermit_timeout_s`, 600 by default), and closure-table queries in `closure_oracle`, `sweep` and
  `shape_q` quote `naming.closure_table(...)` with `ident.qualified(...)`.
- **Opt-in `doctor` gate and `expect` empty-case disclosure:** `[verify] doctor_observation = "disclose" | "require"`
  (default `"disclose"`) and `sxc.py report --require-doctor` let callers require a current passing `doctor` result in
  `report` without changing default report verdicts; passing `expect` cases with zero expected, gold and Cube rows set
  `empty = true` in `detail` and record a `not_proven` line.

## v0.48.0 external oracles

Five opt-in external oracles are added as second opinions; none of them
changes a verdict, and a missing oracle leaves its checks `not_run`.

- **Ontop** ([ontop.md](ontop.md)): the `ontop` diagnostic stage compares
  Ontop SPARQL-to-SQL membership answers with direct SQL keys per entity
  (`ontop:<entity>`). Ontop is not bundled; a JDBC properties file is
  required because SXC never hands Ontop the DSN password. Both sides take
  the table and the key from the configuration, so a mistake there is not
  found.
- **pySHACL gold** ([shacl-engines.md](shacl-engines.md)): `reason
  --shacl-gold` validates each SHACL value group a second time with OWL-RL
  inference and reports `shacl:gold:<id>`; a disagreement means the answer
  depends on inference the pipeline does not run.
- **ELK** ([elk.md](elk.md)): `owl_profile.detect_profile` labels the
  ontology EL only when no complement and no inverse property is used;
  `reason --elk` classifies an EL ontology with an ELK wrapper and reports
  `owl:elk`. HermiT is not replaced.
- **OOPS!** ([oops.md](oops.md)): `reason --oops` uploads the generated
  ontology to the OOPS! REST API and reports one `oops:<code>` check per
  pitfall; an unreachable service leaves `oops:scan` `not_run`.
- **Trav-SHACL ordering and shacl-engine** ([shacl-engines.md](shacl-engines.md)):
  value groups are validated cheapest-first (Trav-SHACL's idea only; its
  GPL-3.0 code is never copied or integrated), and `shacl_engine.py` defines
  the contract for a shacl-engine (MIT) comparison with pySHACL.

## Optional verification of independent evidence

For declared view dependencies, per-fact contributions, as-of stock and executed parameter pairs, see the [v0.40.0 verification guides](https://github.com/Technoetic/semantic-checker/blob/v0.71.0/docs/releases/v0.40.0.md).

Gold lineage uses a fresh traversal budget for each reference query. The [date-window example](parameter-pair-coverage.md) combines V2 comparison coverage with independently authored expected rows to detect a shared filter omission. See the [v0.41.0 checks](https://github.com/Technoetic/semantic-checker/blob/v0.71.0/docs/releases/v0.41.0.md).

The [deployed view check](gold-lineage.md) compares direct relation dependencies before crediting the declared lineage. The [parameter audit](parameter-pair-coverage.md) can measure explicitly selected triples on the same V2 schedule. The [temporal BOM example](temporal-bom.md) independently checks how overlapping validity intervals affect scalar and grouped counts.

## Declaration and evidence coverage in v0.57.0

A property may represent several named measures. The ODCS emitter groups
by entity and column, keeps independent `sxcMeasures` bindings and places
all numeric checks on the same property. The readback walks the original
declarations independently. Unsupported and partial declarations are named
in the receipt. The stricter `--require-full-coverage` policy rejects them.
ODCS lint and disclosure of information loss are separate checks.

The revisit diagnostic keeps raw regressions separate from changes in
`counted_as`. `--fail-on-coverage-loss` gates on required stages only. It needs
comparable reports. A stale optional stage is an exclusion. See
[`self-audit`](stages/self-audit.md) for handling legacy reports.

When either side contains duplicate canonical keys, `key_cardinality` counts
`gold_only`, `cube_only`, `one_to_one`, `one_to_many`, `many_to_one` and
`many_to_many`. Each key belongs to one class per binding. Across strata
these counts are sums over bindings. `matched_rows` counts only comparable
pairs, independent of input order. Existing duplicate guards still fail.

`morph-kgc --rdf-isomorphic` requires a strict N-Triples parse for both
inputs before applying RDFC-1.0. Default comparisons retain line-set
semantics. Neither mode entails arbitrary statements about production data.

## SHACL 1.2 suite lanes in v0.58.0

The official suite pin moves to `4198021` (2026-12-19; the Data Shapes
WG charter runs to 2027-06-30), and `--shacl12-suite`
enumerates every lane the top manifest includes (core, sparql,
node-expr, inference-rules, ui; 609 entries). Only `sht:Validate`
entries run; `sht:EvalNodeExpr`/`sht:Infer`/`sht:EvalOrder` entries are
`not_run` with their entry type as the reason, and `sht:Failure`
expectations run as expected engine failures. Core check ids are
unchanged. SHACL 1.2 remains a Working Draft: the matrix is draft
tracking, not conformance. See the
[corpus contract](shacl-corpus.md) for the measured counts.

## v0.61.0 opt-in contracts (ASTRA, FlashProve, SpannerCG, PFE)

Version 0.61.0 absorbs four offline verification contracts without adding any runtime dependency, network call
or default report authority. Every new table, command and flag is opt-in; a configuration without
`[decisions]`, `[[prior_insights]]`, `[[findings]]`, `[claims]`, `[universes]` or `[census]` parses, fingerprints,
locks and reports byte-identically to v0.60.0 (compat goldens unchanged).

- **ASTRA (`astra-spec` 0.1.0)**: `config.py` accepts `[decisions.<id>]` with `excluded = "<reason>"` (non-empty
  string only; booleans and numbers refused), optional `decision = "<id>.<option>"` on measure/hierarchy/shape/gold
  entries, `[[prior_insights]]`/`[[findings]]` with DOI/URL/artifact evidence and `quote.exact`, pinned
  `[[claims.sources]]`, and `[universes.<id>]` delta definitions whose option `overrides` cover a closed path set
  (`measures.<m>.agg|closure_join`, `hierarchies.<h>.on_cycle|max_depth`, `shapes.<id>.severity`,
  `verify.seed|sweep_k|mutant_bindings|mutant_max_items|shacl_pairs|existence_witness`). Diagnostics: `decisions`,
  `claims`, `universes` (see section 6). `contracts.build_lock` adds `astra.decisions`, `astra.claims`,
  `astra.universes` tokens only when those tables are present. Stages that load a configuration accept `--universe ID` to run with the
  universe's effective configuration and record `inputs.universe = {id, derived_from, selection_sha256, delta_sha256}`.
  Since 0.68.0 `report` counts a result only for the selection it was made with (section 8, "Universe").
- **FlashProve (2026-12-17)**: `error-report --spec FILE` reports L-inf worst-case error beside a self-drift
  baseline (`error_report:*`); threshold/tolerance passes carry `tolerance_basis`/`tolerance_kind`/
  `tolerance_value`/`close_variant_possible` (`pgvector:tail_recall`, `self_audit:control_balance`,
  `error_report:worst_case`); `epistemic_audit` maps non-exact passes to `needs_confirmation`
  (`close_variant_pass`) and surfaces `approximation`, `numeric_error_basis` (with `error_exceeds_self_drift`).
  `guardrail commit|receipt` plus `report --guardrail-check FILE` verify commit <-> receipt <-> results
  (`guardrail:receipt`). Until 0.66.0 a receipt also passed without a single result, for another scope and over
  results of another configuration; since 0.67.0 it passes for the committed run only (section 6), and `report`
  judges the results by the same rules again. `reason --subset-acceptance` checks fast-engine acceptance as a subset
  of the reference oracle (`reason:subset:jena:<group>`).
- **SpannerCG**: `census --root DIR` scans with closed exclusion buckets (fixtures/generated excluded by default,
  `--include-fixtures`), reports name collisions and fixture-only references; `impact --config-new NEW.toml` and
  `report --blast-radius OLD.toml` produce the blast-radius block (`impact:config`, `## Blast radius`). `[census]
  exclude` adds user patterns. The list of stages to run again is `report`'s own rule for a stale stage; until 0.67.0
  it came from a second table, which called stages reusable that `report` then refused.
- **Physics First Exam (`arXiv:2612.17605`)**: `constant-sensitivity --cases N` emits the altered-constant plan and
  names the constants that also stand in gold SQL (`alter:in_gold:<target>`). It compares names and values and resolves
  no alias, so the column can be one of the same name in another table; `mutation_fixtures.ALTERED_CONSTANT_KINDS` /
  `generate_altered` build straddling synthetic fixtures without touching the nine V4 operator strings or
  `verify.mutation_operators = "default"`; `report --failure-attribution` adds the four-axis
  `failure_attribution` block (`parse_or_execution_error`, `procedure_omission`, `substantive_disagreement`,
  `undetermined`).

## v0.62.0 opt-in contracts (Meta-Audit, challenge/signature, claims history, pair binding)

Version 0.62.0 absorbs five offline verification-contract patterns from openai-bsd,
openai/math `history.md`, and meta-models/muse-inference without adding a runtime dependency,
network call or changing default `build`/`report` outputs or the v0.61.0 `contracts.build_lock`
digest for existing configurations.

- **Meta-Audit (`report_audit.py`, `tools/report_mutation_check.py`)**: `report-audit --config FILE
  --out DIR` treats `report.json`, `report.md`, `census/census.json` and `impact/blast_radius.json`
  as an untrusted view. Trusted inputs are validated stage results, `crosscheck.toml`, gold SQL and
  the current input fingerprint. Checks `meta_audit:T1_names`, `meta_audit:T2_dependencies`,
  `meta_audit:T3_source` and `meta_audit:T4_numbers` report closed findings
  (`drop_edge`, `add_edge`, `edge_flag`, `ext_drop`, `ext_add`, `ext_project`, `rename`,
  `flag_mismatch`, `kind_relabel`, `source_text`, `link_target`, `range`, `drop_stage`, `used_off`,
  `used_on`, `root`, `cone`, `dominator`, `count_mismatch`) with counts and logical ids only;
  `ext-project` blocks generated or fixture artifacts misclassified as trusted authored inputs.
  Input hashes are compared for the stages that `report` requires (`build`, `cube`, `verify`, and `reason` and `doctor`
  when they are required), not for an optional `reason`, `doctor` or `demo` result; the hash of the gold SQL (since
  0.68.0) for `verify` alone. Whether `report` ran with `--require-doctor` is read from the check `stage:doctor` in the
  validated `report/result.json` (since 0.68.0), never from the view.
  Symlinked, duplicate-key or non-finite view files are refused with exit 2; any finding exits 1.
  `tools/report_mutation_check.py` plants 19 single-field mutations and asserts 19/19 detection and
  minimality.
- **Challenge and signature (`challenge_contract.py`, `signature.py`)**: `[challenge]` holds
  `spec` and `sha256` of a pinned `challenge.toml` (`schema_version = 1`, `allowed_assumptions`,
  `[[dependencies]]` closed names, `[[statement.gold]]`). `challenge build|verify|manifest` writes
  the config-derived expected statement and dependency manifest, and `verify` derives the statement
  again (`shape:<id>` for every rule, `shacl:<id>` only for one with a SHACL form); `guardrail commit --challenge
  FILE`, `verify --challenge FILE` (hash mismatch exit 2) and `report --challenge-check FILE` opt in
  without changing default bytes. `signature --catalog SNAPSHOT.json` compares elaborated gold and
  Cube signatures (implicit cast, alias, default, type, nullability, key, column order); a missing
  snapshot is `not_run` + `not_proven` (`catalog_snapshot_missing`).
- **Claims history (`astra_spec.py`, `knowledge_evolution.py`)**: optional claim fields `status`,
  `status_reason`, `retraction_url`, `superseded_by`, `edition` and `[[claims.editions]]` preserve
  withdrawn and superseded editions; `claims:status`, `claims:revisions` and `claims:withdrawn_ref`
  appear only when configured and hash prose/URLs. `knowledge-evolution --history` replays
  `withdraw_spec` and `supersede_spec`; the original five checkpoints stay byte-identical.
- **Pair binding (`pair_binding.py`)**: `[pairs] bind = true` writes `<stage>/source.json`
  (`sxc-source-id/v1`) beside build/reason/cube/verify artifacts, refuses downstream starts with
  exit 2 on missing or mismatched `source_id` (`pair_source_missing`/mismatch, truncated hashes
  only), and adds `pairs` (`pair:source_binding`, `pair:artifact_digest`, `pair:legacy`) and
  `report --pair-check`.
- **Excluded scope**: mathematical proofs, Lean/Mathlib/lean4export/comparator/kernel, GPU inference
  runtimes and the Muse Glimmer 1.5 model itself are not implemented; they are recorded only in
  `docs/references.md`. New guides: `docs/report-meta-audit.md`, `docs/challenge-contract.md`,
  `docs/pair-source-binding.md`.
