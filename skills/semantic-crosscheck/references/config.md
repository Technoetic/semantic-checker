# crosscheck.toml reference

`crosscheck.toml` is the single source of truth for every stage. The generated SQL, SHACL shapes, Cube
model and OWL ontology are derived from it; when a check fails, fix this file (or the gold SQL, or the
data), never the generated output. The demo configuration `demo/crosscheck.toml` uses every section.

Validation runs before any stage does work. An invalid entry stops the run with exit code 2 and a
message that names the entry where it can, for example `crosscheck.toml [measures.on_hand]: ...`.
Unknown option keys are rejected at the top level (only the tables below exist) and in `[source]`,
`[entities.*]`, `[hierarchies.*]`, `[[shapes]]`, `[measures.*]`, `[ontology]`, `[[ontology.defined]]`,
`[cube]`, `[verify]`, `[[gold]]`, `[gold.params.*]`, `[[gold.expect]]` and `[data_rules]`. The message names the wrong key
and lists the keys that table allows (`unknown configuration key sweepk (allowed: ...)`); a key that is no plain
lower-case name is not repeated, because it can be a pasted secret. A key that is required but absent is named
(`missing required key(s): ...`). A value of the wrong type is told with its table, its key and what the key must hold, without
the value: `crosscheck.toml [measures.on_hand]: filter must be a table of lists`. User-defined keys in mappings such as
`ontology.classes`, measure filters, `gold.map` and parameter bindings remain supported; they are not option
names. The file is read as UTF-8, with or without a byte order mark.

## Conventions

- **Identifiers** (entity, hierarchy, measure, shape and gold ids, schema, table and column names) must
  be plain lower-case SQL identifiers: `^[a-z_][a-z0-9_]{0,62}$`. They are quoted when used in SQL;
  mixed-case or quoted names in the database are not supported, and a calculated value is no name. For both, make a view
  that gives the column such a name and name the view as `table` of the entity. PostgreSQL ends a name after 63
  characters, and longer names are made from some ids, so a hierarchy name has at most 52 characters
  (`<h>_descendant`), a shape id 55 (`v_shape_<id>`), a measure name 61 (`m_<measure>`), and entity
  names and gold ids 63. Cube makes longer ones still: it
  reads `<cube>.<member>` back as `<cube>__<member>`, and joins a measure to a closure as `m_<measure>_key_<h>_closure`.
  Stage `cube` refuses a name that is too long for a gold query or for a check of `verify`, and says how many characters
  have to go. Hierarchies, measures, entities and columns with names of up to 20 characters always fit.
- **Tables** are schema-qualified: `"schema.table"`.
- **Cube members** are written `cube.member`, for example `"m_on_hand.value"`. Cube names come from
  the configuration: `<entity>`, `<h>_closure`, `<h>_ancestor`, `<h>_descendant` and `m_<measure>`.
- **Credentials are never stored here.** `source.dsn_env`, `source.owner_dsn_env` and `cube.dsn_env`
  hold the NAME of an environment variable (`[A-Za-z_][A-Za-z0-9_]*`) that holds the DSN. Any other value
  is refused without being repeated in the message (which adds a hint when the value looks like a DSN),
  and a key named `dsn` or containing `password` is rejected in `[source]` and `[cube]`.
- **Integers** are type-checked: booleans, floats and strings are refused, and the limits in the tables
  below apply.
- Paths (`gold.sql`) are relative to the directory of `crosscheck.toml`. The output directory defaults
  to `.sxc` next to it.

## Top level

| Key | Type | Default | Meaning |
|---|---|---|---|
| `version` | integer | required | Format version. Only `1` is supported. |

The other top-level keys are the tables `source`, `entities`, `hierarchies`, `shapes`, `measures`,
`ontology`, `cube`, `verify` and `gold`, and the optional `semantic_preflight`, `data_rules`, `decisions`,
`prior_insights`, `findings`, `claims`, `universes`, `census`, `challenge` and `pairs`; any other key is exit 2.
`entities`, `hierarchies` and `measures` hold one table per entry with its name (`[measures.on_hand]`), `shapes` and
`gold` one `[[shapes]]` or `[[gold]]` table per entry. Shapes and hierarchies are optional: since v0.68.0 a file with
entities, measures and gold queries alone can pass `build`, which then checks the entities and the measures and makes
nothing in the database. Such a file needs a gold query: without one a full `verify` ends as `not_run`
(`no_gold_queries`), because everything that it compares comes from the same entries, and a wrong column would pass.

## `[source]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `dsn_env` | string | `"SXC_PG_DSN"` | Name of the environment variable holding the check role's DSN (`postgresql://user@host:port/database`). |
| `owner_dsn_env` | string | `"SXC_PG_OWNER_DSN"` | Name of the environment variable holding the loader role's DSN; used only by `demo`. |
| `schemas` | list of strings | required | Source schemas. Every entity table must be in one of them. |
| `output_schema` | string | `"sxc_out"` | Schema owned by the check role, where closures, cycle examples and `v_shape_<id>` views are created. Must differ from every source schema. Give every configuration its own: two that share one replace each other's objects of the same name. Build marks what it creates there with a comment; a table or view of yours that has one of these names without the mark stops build (exit 2) and stays as it is. `build --clean` drops the marked objects. Since v0.68.0 a file without shapes, hierarchies and data rule views needs no such schema. |
| `statement_timeout_ms` | integer | `60000` | `statement_timeout` for the stages' database transactions; at least 1000. Until v0.66 a statement that ran longer than 30 seconds failed whatever the value was. A build waiting for another build of the same output schema counts against it. |
| `data_fingerprint` | string | `"require"` | Since 0.67.0. What `report` does when source data changed after the checks, or could not be read to compare it: `"require"` does not pass, `"disclose"` passes with a NOT PROVEN line that names the changed entries, `"off"` does not read source data for this at all and says so. See "What a pass belongs to" below. |
| `data_revision_sql_file` | string | `""` | Optional configuration-relative trusted SQL file returning exactly one nonempty text revision. Start/end probes and report freshness checks record only its hash. |
| `runtime_evidence` | boolean | `False` | Opt into actual full-pipeline runtime binding at build/reason/cube/verify boundaries and report. Requires both PG roles, Node, Java, HermiT and the selected installed Cube adapter. Missing or changed evidence fails closed. |

When `data_revision_sql_file` is configured, the source owner must update a never-reused, monotonically
advancing revision in the same transaction as **every** relevant data change. The probe must cover all
referenced source data; a partial counter or a manually changed environment value is insufficient.
If Cube uses a different DSN, both endpoints must return the same revision. Changed/missing bindings
invalidate evidence; probe failure cannot certify freshness. The contract does not share an MVCC
snapshot between independent SQL/Cube sessions and depends on the owner's revision discipline.
Without a probe, existing verdicts remain compatible and the data revision is explicitly `unbound` /
`not_proven`; `report` still compares the content of the source data (next section). Engine and probe-file
fingerprints also participate in evidence freshness.

### What a pass belongs to (`data_fingerprint`)

Since 0.67.0 `build`, `reason`, `cube` and `verify` record what they worked on, as `origin` in their `result.json`:
the database, the state of the source data, the generated tables and views, and the generated files. `report` reads the
same again and does not count a stage for which something differs. All recorded values are counts, names from this
file, names of generated files and SHA-256 digests.

**Source data.** Every stage reads the table or view of each entity once before it starts and once after it ends, and
`report` reads them once more. A digest covers the number of rows and the values of the columns that count:

- the columns this file names, and every column whose name occurs in an `sql_violation` or in a gold SQL file;
- all columns when such a text reads them without their names (`SELECT *`, `t.*`, `NATURAL JOIN`, a table, view or join
  whose alias has a list of names as in `stock AS s(item, place)`, a name written as `U&"..."`; not `count(*)`);
- all columns of a table or view that only an `sql_violation` or a gold SQL file reads.

The order of the rows does not matter. A new index, `VACUUM`, and a new or renamed column that nothing uses therefore
change nothing.

| Value | Source data changed, or could not be read |
|---|---|
| `"require"` | `report` does not pass: `stage:<name>` is `not_run` with `why=data_changed` or `why=data_unverified`, and `names` lists the entries |
| `"disclose"` | `report` can pass; a NOT PROVEN line names the entries. For databases that never rest |
| `"off"` | source data is not read for this; one NOT PROVEN line says so |

The identity of the database, the generated tables and views and the generated files are compared whatever the value is.
Editing the value makes earlier results stale, like every edit of this file.

**Cost.** One pass over each of these tables per reading, nine readings in a complete run (two for each of the four
stages, one for `report`). A reading of 900,000 rows took about one second on the development PC. Each statement is
bound by `statement_timeout_ms`. When a reading takes longer, or the check role may not read a column that this file
names, the stage keeps its own status and `report` says `data_unverified`: raise the limit, grant SELECT, or use
`"disclose"`.

**Not seen.** A change that was undone between two readings, tables that are read only inside a function, and another
database behind `cube.dsn_env`. A view whose columns depend on `now()` or `random()` differs at every reading: use
`"disclose"` for it. Without the DSN variable `report` judges the saved results alone and says so. The result files are
not signed: a received result folder is no evidence, so run the stages yourself.

### What the engine fingerprint covers

Every result that the pipeline makes with a configuration records `engine_sha256`. `report` does not count a stage
whose value is not the one of the installed plugin (`why=inputs_changed`, `after` "verification engine"): rerun it. Until
0.67 the value covered all code, so
every update made every stored result stale. Since 0.68.0 it covers what can change the outcome of the pipeline
(`doctor`, `demo`, `build`, `reason`, `cube`, `verify`, `report`, `cube-install`):

| Covered | Not covered |
|---|---|
| `scripts/sxc.py`, and every module that it or another covered module imports, also inside a function (`compare.py`, `cube_run.py`, `spanner_cg.py`) | modules that only other stages load (`robot.py`, `stage_check_model.py`), and the options and texts of those stages (`optional_stages.py`) |
| the programs, adapter files and data files that these modules name (`_owl_explain_worker.py`, `adapters/cube/server.js` with its `package.json` and `package-lock.json`) | the version number of the plugin |
| the versions of `python`, `pg8000`, `owlready2`, `pyshacl` and `rdflib` | documents, commands, the skill, `requirements/` |

So an update that changes nothing on the left leaves stored results valid, and one changed character there makes them
stale, a comment too. The plugin reads the files from its own code; an import whose target cannot be read there makes
every file count.

Outside the pipeline, six of the stages that read a configuration record a value of their own, over their module and
what that imports: `expect`, `data-rules` and `measure-oracle` in the same place, `grain` below
`inputs.configuration`, `check-model` below `inputs.check_model` and `okf` below `inputs.okf_profile`. A stored result
of the others does not show which version of the checking code made it; the commitment of `guardrail` holds the value
of the pipeline.

The first `report` after an update to 0.68.0 finds the results of `build`, `reason`, `cube` and
`verify` of an earlier version stale. It compares the value of `doctor` only when a doctor result is required
(`--require-doctor` or `doctor_observation = "require"`) and that of `demo` never, so run `doctor` again after an update.

By itself this value does not identify the actual PostgreSQL, Node.js or Java executable version, or establish an
authenticated/tamper-proof evidence chain.

### Actual runtime binding (opt-in)

```toml
[source]
# Keep the other required source keys.
runtime_evidence = true
```

This option observes each connected PostgreSQL source/Cube endpoint's `server_version_num` and
hashes allowlisted session/database semantics (timezone, date/interval style, encoding, collation,
database locale/ICU rules and collation versions, string/float/bytea settings, text-search
configuration and search path). Nullable locale/rule metadata is preserved exactly in the hash. The two
endpoint observations must agree. It records normalized versions from the actual selected Node and
Java executables, hashes the HermiT JAR and actual classpath contents used by owlready2, and hashes the selected Cube
adapter, native artifact and installed dependency contents. Package pins alone are insufficient.
Only normalized versions, fixed identifiers, counts and hashes are retained; no DSNs, hostnames,
local paths, raw process output or database setting values are saved.

The contract covers the **complete pipeline**, including a `build` run in this mode: all listed
components must already be available. No dependency install or service startup occurs. A version probe
waits at most 30 seconds and its output is bounded; artifact traversal has file/size limits and unsupported
links fail closed. npm `.bin` launch conveniences are excluded because the adapter starts Node and
`server.js` directly. Full installed-content hashing adds I/O at each stage boundary and report.
In this mode, nonempty `JAVA_TOOL_OPTIONS`, `JDK_JAVA_OPTIONS` or `_JAVA_OPTIONS` are rejected with
a fixed reason code: otherwise injected JVM options/agents could affect HermiT without appearing in
the selected classpath evidence. Their contents are never retained. The default disabled mode keeps
the existing environment behavior.

A missing, errored or changed probe cannot preserve a previous PASS. Reports reject legacy evidence
without the runtime binding when this option is enabled. With `false` (default), no new runtime
database/subprocess probes occur, and the report explicitly labels actual runtime binding `unbound`.
Other operations, such as configured data-revision probes or normal stage work, still perform their
own existing I/O. Runtime fingerprints are observed boundary evidence, not binary attestation,
protection against between-probe replacement, or a shared PostgreSQL/Cube MVCC snapshot.

A DSN may carry the password in the URL (percent-encoded: reserved characters such as `/ # ? @ : %` in the
user name or password must be encoded); when it does not, `PGPASSWORD` is used. TLS settings go in the
DSN: `?sslmode=disable|allow|prefer|require|verify-ca|verify-full`
and `sslrootcert=<file>` (or `system`), or via `PGSSLMODE` / `PGSSLROOTCERT` when omitted from the DSN; see
SECURITY.md for what each mode verifies (Cube refuses explicit `allow`/`prefer` with exit 3 rather than downgrading
to plaintext). A malformed DSN is exit 3 naming only the variable.

### DSN parameters

Since v0.67.0 every parameter is honoured, refused, or listed here as accepted without effect. Names are
case-insensitive, the first three rows may be given once, and a refusal names the parameter, never its value: exit 3,
in `doctor` a failed `connect` with exit 1.

| Parameter | What happens |
|---|---|
| `sslmode`, `sslrootcert` | TLS, as above. |
| `application_name`, `options` | As in libpq, for the Python stages and Cube: the name of the sessions (otherwise `semantic-crosscheck` in the Python stages) and settings such as `options=-c%20work_mem%3D64MB`. For Cube the tool's own read-only and time limit settings follow them and win. |
| `connect_timeout` | Whole seconds for a connection attempt of the Python stages: 30 without it, no limit for 0 or less. How long a statement may run is `source.statement_timeout_ms`. The probe of `source.runtime_evidence` has its own limit of 30 seconds for both. |
| `client_encoding`, `fallback_application_name`, `keepalives`, `keepalives_idle`, `keepalives_interval`, `keepalives_count`, `tcp_user_timeout`, `load_balance_hosts`, `sslcompression`, `krbsrvname`, `gsslib`, `gssdelegation` | Accepted without effect: they tune the connection and change no answer. |
| `user`, `password`, `host`, `hostaddr`, `port`, `dbname` | Refused: write them into the URL itself, the password also into `PGPASSWORD`. |
| `passfile`, `service`, `servicefile`, `scram_client_key`, `scram_server_key`, `oauth_issuer`, `oauth_client_id`, `oauth_client_secret`, `oauth_scope` | Refused: these files, keys and logins are not used. |
| `sslcert`, `sslkey`, `sslpassword`, `sslcrl`, `sslcrldir`, `sslcertmode`, `ssl`, `requiressl`, `channel_binding`, `gssencmode`, `require_auth`, `requirepeer`, `sslnegotiation`, `sslsni`, `ssl_min_protocol_version`, `ssl_max_protocol_version`, `min_protocol_version`, `max_protocol_version`, `target_session_attrs`, `replication`, `sslkeylogfile` | Refused, because the connection would be weaker or another one than asked for. The `PG*` environment variables of the certificate, protocol and authentication settings (`PGSSLCERT`, `PGCHANNELBINDING`, `PGREQUIREAUTH` and the like) are refused as well. |
| any other name | Refused as unknown. |

## `[entities.<name>]`

One table per entity. `<name>` is an identifier and becomes the entity's Cube name and RDF class.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `table` | string | required | `"schema.table"`: a table, a view or, since v0.67.0, a materialized view, which is checked with the rows of its last `REFRESH`. The schema must be listed in `source.schemas`. To leave out lines (validity dates, alternatives, deleted rows) or to build a key of one column, point the entity to a view: [examples/bom-views](../../../examples/bom-views/). |
| `key` | list of strings | required | Key columns identifying a row. A single-column key becomes the Cube primary key; a composite key gets a hidden synthetic key. Node entities and `class` targets need a single-column key. In the table of a node entity, and of one that a lookup finds, one key must belong to one row and never be NULL: `build` counts both (`node_key:<entity>`, since v0.67.0). |
| `lookup` | table | `{}` | Since 0.68.0. The rows of other tables that a row of this one names by their key, for example `{ customer = "customer_id" }`. A measure of this entity can then read their columns, such as `customer.customer_type`: see [Looking up another table](#looking-up-another-table). |
| `allow_empty` | boolean | `False` | Since 0.67.0. By default `build` is `not_run` (`source:rows`, reason `empty_source`, exit 1) while the table holds no row, because every check over an empty table passes without comparing anything. `true` accepts an empty table and leaves a not_proven line in its place; it changes nothing while the table has rows. The measures over an accepted table hold no value either, so `verify` names them in `gold_values` until they are listed in `verify.accepted_gaps`. Any other type is exit 2. |

### Looking up another table

Since 0.68.0 a measure can read a column of another table when the rows of its own table hold the key of the row there. The
entity names the lookup once, and every measure of this entity can then use the name `<lookup>.<column>`:

```toml
[entities.order]
table = "shop.orders"
key = ["order_id"]
lookup = { customer = "customer_id" }      # the row of entities.customer whose key this column holds

[entities.customer]
table = "shop.customer"
key = ["customer_id"]

[measures.new_customer_orders]
entity = "order"
column = "order_id"
agg = "count"
by = "product_id"
filter = { "customer.customer_type" = ["new"] }
```

A name with a dot stands in quotes in a filter, because TOML would read the dot as a table in a table.

The short form above finds the entity with the name of the lookup. The long form names the entity, so that two lookups can find
rows of one table, and it takes a key of several columns, a table with one row and a lookup that goes on from another one:

```toml
[entities.capacity_entry]
table = "erp.capacity_ledger_entry"
key = ["entry_no"]

[entities.capacity_entry.lookup]
center = { entity = "work_center", by = "work_center_no" }
unit = { entity = "time_factor", by = "cap_unit_code" }
setup = { entity = "manufacturing_setup", only_row = true }        # a table with exactly one row
target = { entity = "time_factor", by = "setup.show_capacity_in" }  # goes on from another lookup of this entity
line = { entity = "routing_line", by = ["order_no", "line_no"] }    # in the order of key

[measures.run_time]
entity = "capacity_entry"
column = "run_time"
agg = "sum"
by = "work_center_no"
node = "work_center"
factor = "unit.minutes"                    # each row: run_time * unit.minutes / target.minutes
divisor = "target.minutes"
filter = { "center.blocked" = [false] }
```

| Key of the long form | Type | Meaning |
|---|---|---|
| `entity` | string | The entity whose row is found: any entry of `[entities]`, also this one (the row of the parent). |
| `by` | string or list of strings | The column that holds the key, or one for each column of `key` in its order: columns of the own table or `<lookup>.<column>` of another lookup of this entity, which may stand below. A circle is exit 2. |
| `only_row` | boolean | `true` instead of `by`: the table holds exactly one row, and that row belongs to every row, as in a table of settings. |

A row whose key is NULL or finds nothing stays in the measure, and every column of the lookup is NULL for it. `filter`,
`filter_not` and `filter_range` leave NULL out, and a row with a NULL in `by` is no part of the measure, as for a column of the
own table.

`build` checks what can go wrong here, for a lookup that no measure uses, too:

| Check | It fails or warns when |
|---|---|
| `node_key:<entity>` | the key of the looked-up table is repeated (its rows would count twice) or NULL |
| `lookup:<entity>:<name>` | a `WARN` line: rows hold a key that the looked-up table does not have. With `only_row` it fails unless there is exactly one row |
| `factor:<measure>` | a row of the measure has a value and no factor, or a divisor that is NULL or 0. Such a row would be missing in the sum, so correct `by` of the lookup when it names the wrong column, fill in the key column where it is NULL (the next step names it with the number of rows), add the factor or its row to the looked-up table, or leave out with a filter the rows that have none on purpose |

PostgreSQL sees `customer.customer_type` as `customer__customer_type`. This name may have 63 characters and may not be the name
of a column of the own table that the measure reads; otherwise exit 2 names the lookup that needs another name. Only
measures read lookups: hierarchies, shapes, rules and the ontology do not. The gold SQL joins the tables itself and never
needs a lookup. `verify` asks for the total of such a measure with one subquery per row, so a looked-up table with many rows
needs an index on its key.

## `[hierarchies.<name>]`

A parent/child relation stored in an edge entity. `<name>` names the closure table `<name>_closure`,
the cycles table `<name>_cycles`, the Cube cubes `<name>_closure`, `<name>_ancestor` and
`<name>_descendant`, and the OWL properties `<name>` and `<name>_plus`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `edge` | string | required | Entity holding one row per parent/child line. Several lines between the same pair form one edge whose quantity is their sum. A line with an empty (NULL) end is no edge; build counts it (`null_endpoint_lines`). |
| `node` | string | required | Entity whose single-column key identifies the nodes. |
| `parent` | string | required | Parent column of the edge entity. `verify` recomputes the closure from the edges without the generated SQL (`v3:closure_oracle:<h>`) and can do that only when `parent` and `child` have the same type, one of `smallint`, `integer`, `bigint`, `numeric`, `text`, `varchar`, `char(n)`, `uuid`, `boolean`, `date`, `timestamp` and `timestamptz`, with a deterministic collation. Two lengths of `varchar` or `char` are one type, and a domain counts as the type under it (`char(n)` and domains since 0.68.0). With two types, such as `bigint` and `integer`, or another type, such as `citext` or an enum, `doctor` and `build` warn and `verify` stays `not_run` (`unsupported_key_type_or_collation`): cast both in a view and use it as the table of `edge`. Unless the key of `node` already has that type and those values, do the same with it and with `by` of its measures, and read the views in the gold SQL too. |
| `child` | string | required | Child column of the edge entity, of the same type as `parent`. The same column as `parent` is refused (exit 2). A row without a parent or a child is no edge. When no row has both, the hierarchy is empty: see `allow_empty`. |
| `quantity` | string | `""` | Quantity column of the edge entity. The closure's `qty` is the sum over all paths of the product of the edge quantities. A line without a quantity is left out of the sums; build counts such lines and names them as not proven. Use a `numeric` or integer column: over `real` or `double precision` (`doctor` and `build` warn about them), or with NaN or an infinity in a `numeric` column, `verify` cannot recompute the sums exactly and stays `not_run` (`unsupported_quantity`), and the last digits of `qty` can differ from the gold SQL. With an `[ontology]`, NaN and infinities end `v3:additive` in an error (`ValueError`) instead. Cast the column to `numeric` in a view, use that view as the table of `edge` and read it in the gold SQL too. Optional since 0.68.0: without this key every line counts as 1, so `qty` is the number of ways from the ancestor to the descendant, repeated lines included. A constant such as `"1"` is exit 2: leave the key out. |
| `max_depth` | integer | `32` | Longest path the closure may contain, 1 to 64. A longer path fails `closure:<h>` instead of being truncated. |
| `on_cycle` | string | `"error"` | `"error"`: a cycle fails `closure:<h>` and leaves the closure table untouched. `"report"`: edges inside each cycle are dropped, the rest is closed, and the cycles are reported. |
| `decision` | string | `""` | Since v0.61.0, optional ASTRA decision selection `"<decision>.<option>"` declared under `[decisions]`; selecting an excluded option is exit 2 naming ids only. |
| `allow_empty` | boolean | `False` | Since 0.68.0. By default `build` is `not_run` (`source:rows`, reason `empty_source`, exit 1) while the edge table has rows but none with both a parent and a child, because every check of an empty hierarchy passes without comparing anything. `true` accepts such a list without levels; a not_proven line says that nothing about the hierarchy is checked. It changes nothing once a row has both. In an empty hierarchy only the stratum `empty` still has items. A gold query whose `strata` leave it out has nothing to compare: its `v1:<gold>` is `not_run` in `verify`. One with `empty` that asks about the hierarchy has no rows on either side: it passes (see `[[gold]]`), and `verify` is `not_run` when no other gold query compares a row. An edge table without any row is accepted at its entity. Any other type is exit 2. |

### A tree in one table

Since 0.68.0. A category tree, an org chart or a chart of accounts often is one table in which every row names its parent.
The entity is then `edge` and `node` at once, and there is no quantity. For `shop.category (id, parent_id, name)`:

```toml
version = 1

[source]
schemas = ["shop"]

[entities.category]
table = "shop.category"
key = ["id"]

[hierarchies.subcategory]
edge = "category"
node = "category"
parent = "parent_id"
child = "id"

[[shapes]]
id = "parent_exists"
target = "category"
path = "parent_id"
class = "category"

[[gold]]
id = "below"
sql = "gold/below.sql"
key = "id"
[gold.cube_query]
dimensions = ["subcategory_closure.descendant", "subcategory_descendant.name", "subcategory_closure.min_depth"]
measures = ["subcategory_closure.qty"]
filters = [{ member = "subcategory_closure.ancestor", operator = "equals", values = [":root"] }]
[gold.map]
id = "subcategory_closure.descendant"
name = "subcategory_descendant.name"
depth = "subcategory_closure.min_depth"
ways = "subcategory_closure.qty"
[gold.params.root]
strata = ["top", "mid", "leaf_parent", "leaf"]
```

The gold query `gold/below.sql` lists everything below one category (with an integer key write `CAST(:root AS integer)`):

```sql
WITH RECURSIVE below(id, depth) AS (
  SELECT id, 1 FROM shop.category WHERE parent_id = :root
  UNION ALL
  SELECT c.id, b.depth + 1 FROM below b JOIN shop.category c ON c.parent_id = b.id
)
SELECT b.id, c.name, min(b.depth) AS depth, count(*) AS ways
FROM below b JOIN shop.category c ON c.id = b.id
GROUP BY b.id, c.name
```

A row without a parent is a root and no line: `build` counts these rows as `null_endpoint_lines`. While every row is a root,
there is nothing to compare: `build` is `not_run` (see `allow_empty`), and so is `verify`, because these `strata` find no value.
In a tree there is one way from a category to each one below it, so `qty` is 1 everywhere, and `verify` calls the two V4
changes that need several ways equivalent on this data (not proven). A row whose parent does not exist is a violation of
`parent_exists`.

## `[[shapes]]`

Data rules. Each shape becomes a SQL view `v_shape_<id>` with the key columns of the violating rows and,
when it has a SHACL form, a node shape in `build/shapes.ttl`. A shape needs at least one of `class`, a
bound, or `sql_violation`; when it has several, a row violating any of them violates the shape.

`reason` compares a shape with SHACL only when it has a separate SHACL form. A shape with `sql_violation`
(also when it has `class` or bounds as well) has none and is reported as not proven, "checked only in SQL",
instead of compared. Since 0.11.0, `verify.shacl_pairs = true` also compares a shape whose only
constraint is an `sql_violation` of exactly the form `t.<a> <op> t.<b>` as a SHACL property pair
(`shacl:pair:<id>`, below). A shape that combines `class` with bounds is compared: `build/shapes.ttl` gives it
two property shapes (`sh:class` on the column, the bounds on the same value written as a number), and a
row that violates either one violates the shape, as in its view. Its target and class-entity rows count
against `verify.shacl_max_rows` (releases up to 0.5.0 did not export such shapes).

Shapes on the same `target` and `path` that need different kinds of RDF value (a `class` shape and a
bound shape, or `class` shapes naming different entities; a shape with `class` and bounds counts as a `class`
shape here, since its bounds read a separate value predicate) are all compared: `reason` puts each shape in
the first value group in which its column carries no other kind of value, and validates each group on its own
data graph. Without such a shared column every shape is in one group (`main`) and the export is the same
as without groups. A shape that collides opens an extra group (`extra:1`, `extra:2`, ...), which exports
its target rows (and referenced keys) again; `verify.shacl_max_rows` counts the rows of all groups
together, so adding a colliding shape can push the export over the limit, and then every SHACL check,
not only the new shape's, is `not_run` (`resource_limit`).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Identifier, unique among shapes. |
| `target` | string | required | Entity whose rows are checked. |
| `path` | string | `""` | Column of the target checked by `class` and the bounds. |
| `class` | string | `""` | Referential rule: a non-null `path` value must be a key of this entity (single-column key). SHACL form: `sh:class`. |
| `min_exclusive` | number | none | `path` must be greater than this. SHACL form: `sh:minExclusive`. |
| `min_inclusive` | number | none | `path` must be at least this. SHACL form: `sh:minInclusive`. |
| `max_inclusive` | number | none | `path` must be at most this. SHACL form: `sh:maxInclusive`. |
| `sql_violation` | string | `""` | Trusted SQL predicate over the alias `t` that is true for violating rows, for example `"t.qty_open > t.qty_total"`. It has no SHACL form, so `build` checks it and `reason` lists the shape as not proven; `report` does not ask for `reason` when every shape is of this kind and there is no `[ontology]` (since v0.67.0). Since 0.11.0, with `verify.shacl_pairs = true` a predicate of exactly `t.<a> <op> t.<b>` is also compared (`shacl:pair:<id>`), and `report` then asks for `reason`. Reports label it as trusted SQL. |
| `severity` | string | `"violation"` | `"violation"` fails `shape:<id>` when rows violate it; `"warning"` passes and prints a `WARN` line with the count in build, reason and report (exit code unchanged). |
| `fk_ddl` | string | `"none"` | `"review_only"` writes a `NOT VALID` foreign-key statement for a `class` shape to `build/fk_review.sql`, for a person to review. It is never executed, and a file that somebody has worked on is not replaced. A file from v0.66.0 or before has no digest, so `build` misses some changes in it: copy such a file before the first build. |
| `decision` | string | `""` | Since v0.61.0, optional ASTRA decision selection `"<decision>.<option>"`. |

Bounds accept integers, floats or numeric strings and are compared as exact decimals. NULL values never
violate `class` or bound rules (SHACL treats a missing value as no value).

## `[measures.<name>]`

Aggregated values per node key, exposed as the Cube cube `m_<name>` with the dimension `key` and the
measure `value`. Since 0.68.0 a measure is either computed from one column of one table (`sum`, `count`, `min`, `max`, `avg`,
`count_distinct`) or made of other measures (`combine`, `ratio`); see [What a measure can be](#what-a-measure-can-be). Every key
below that names a column, the four filters included, also takes a column that the entity
[looks up in another table](#looking-up-another-table), such as `customer.customer_type`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `entity` | string | `""` | Entity holding the rows to aggregate. Required, like `column` and `by`, unless `agg` is `"combine"` or `"ratio"`: those two take everything about tables from the measures they name and refuse the key. |
| `column` | string | `""` | Column to aggregate. Use a `numeric` or integer column for amounts: the last digits of a `real` or `double precision` value differ between Cube and PostgreSQL and with the order of addition, and `verify` has no tolerance except in a column for which the gold query names `decimals`. Such a column is not refused, but its `sum`, `min` or `max` can fail V1, V2, `v3:total` and `v3:additive` on correct data. Cast it to `numeric` in a view, use that view as the `table` of the entity and read it in the gold SQL too. |
| `factor` | string | `""` | Since 0.68.0, for `sum` and `avg`: a column with numbers, of the own table or of a lookup. The value of each row is multiplied by it. Products and quotients are computed as `numeric`, so 90 minutes divided by 60 are 1.5. For a fixed number use a `combine` with one term. |
| `divisor` | string | `""` | Since 0.68.0, for `sum` and `avg`: a column like `factor`; the value of each row is divided by it. A gold column that shows such a measure needs `decimals`. To divide by a fixed number use a `combine` with one term whose factor is 1 divided by the number (`0.0166666666666667` for 60), with `decimals` as well. |
| `agg` | string | required | `"sum"`, `"count"`, `"min"`, `"max"` and, since 0.68.0, `"avg"`, `"count_distinct"`, `"combine"` or `"ratio"`. Since v0.67.0 `build` stops with exit 2 when PostgreSQL has no such aggregate for the type of `column`, for example a sum over text. |
| `by` | string | `""` | Grain column; its values are node keys. Rows with a NULL grain are not part of the measure. Since v0.67.0 `build` stops with exit 2 when PostgreSQL cannot compare it with the key of `node`, for example an integer with a text key; types it can compare may differ. The message names `entities.<node>.key` when that column holds NULL or repeated values, or when it fits neither `parent` of its hierarchy nor `by` of any measure joined to it (without a hierarchy, two measures with different columns have to show it); `node` and `by` when this entry leaves `node` out and has no `closure_join`; and otherwise `by` and the key. |
| `terms` | table of numbers | `{}` | Since 0.68.0, for `agg = "combine"`: `sum` or `count` measures, each with a factor other than 0, for example `{ revenue = 1, cost = -1 }`. One measure is enough when its factor is not 1: `{ consumption = -1 }` turns the sign, and `{ grams = 0.001 }` gives another unit. |
| `numerator` | string | `""` | Since 0.68.0, for `agg = "ratio"`: a `sum`, `count` or `combine` measure. |
| `denominator` | string | `""` | Since 0.68.0, for `agg = "ratio"`: a `sum`, `count` or `combine` measure, another one than the numerator. |
| `scale` | number | `1` | Since 0.68.0, for `agg = "ratio"`: the quotient is multiplied by it, for example `100` for percent. Above 0. |
| `filter` | table of lists | `{}` | Exact match on raw values, for example `{ status = ["FIRM"] }`. Values are strings, integers or, since 0.68.0, `true` and `false` for a boolean column (`{ is_gift = [true] }`); each list is non-empty. When a row holds a value in another spelling (capital letters, blanks around it), `cube` prints a `WARN` line with the number of such rows. Since v0.67.0 a value with a backslash, `{`, `}`, a line break or U+0000 is refused (exit 2) here, in `filter_not` and in `filter_normalized`, because Cube passes another text on to PostgreSQL and would select other rows: filter on another column, for example one that a view over the table adds. Since 0.68.0 `build` stops with exit 2 at a value that the type of the column does not take, for example `">= 5"` for an integer column or the number `5` for a text column (write `"5"`), also in `filter_not` and `filter_range`. |
| `filter_normalized` | table of lists | `{}` | Match on `upper(btrim(column))`. Values must already be upper-case and trimmed strings. The column holds text; since 0.68.0 `build` stops with exit 2 at another type. A column cannot be in both filters. |
| `filter_not` | table of lists | `{}` | Since 0.68.0. Leaves out the rows with one of these values, like SQL `<>`: rows in which the column is NULL are left out as well. Values as in `filter`. A column in `filter_not` cannot be in `filter` or `filter_normalized`. |
| `filter_range` | table of tables | `{}` | Since 0.68.0. Bounds on number, date and timestamp columns, for example `{ amount = { min_exclusive = 0 }, price = { min_inclusive = "0.50", max_exclusive = 100 } }`: at most one of `min_inclusive` and `min_exclusive`, at most one of `max_inclusive` and `max_exclusive`, at least one of the four. A bound is a number, a number as text (exact) or a day. A day on a timestamp column is the whole day, so `max_inclusive = "2026-01-31"` keeps every moment of 31 January. Rows with NULL are left out. |
| `date_column` | string | `""` | Makes the measure row-level with a time dimension `ts`, for gold queries about a date window or, since 0.68.0, about days, weeks, months, quarters or years. Date and timestamp-without-time-zone columns are exposed as UTC timestamps. Such a measure is never joined to an entity or a closure: a gold query can combine it with its own `key` and `ts` only, not with a column of an entity (HTTP 400). Use a measure without `date_column` for that. |
| `timezone` | string | `""` | Since 0.68.0. The time zone whose days a `date_column` of type `timestamp with time zone` has, for example `"Asia/Seoul"`; days in `filter_range` are days of this zone too, except where the clock goes back at midnight (Atlantic/Azores on 2026-10-25): a day begins at the second midnight there, so its first hour counts for the day before; filter on a `date` column of a view when that hour matters. The name must be known to Python and to PostgreSQL. Without it the days are days in UTC, and `cube` says so in a not_proven line. |
| `closure_join` | string | `""` | `"ancestor"` or `"descendant"`: join the measure to that end of the closure cube. Needs exactly one hierarchy; not allowed with `date_column`, nor with `avg`, `count_distinct` and `ratio`, whose values of several keys do not add up. |
| `decision` | string | `""` | Since v0.61.0, optional ASTRA decision selection `"<decision>.<option>"`. |
| `node` | string | `""` | Entity whose key `by` refers to. Defaults to the node entity of the only hierarchy, so a measure whose `by` holds the key of another entity, for example of a customer, needs it. The measure is joined to it unless it has a `date_column`. To group a measure by a column of its own table, name its own entity here and the key of that entity in `by`. |

### Items without a row in a measure

Often a measure has no row for most items: only some items have open orders. Up to 2,000 items, the pair test
`v3:pair:<a>+<b>` compares the missing row with an empty value: NULL, or 0 for `count_distinct`. Above that it asks Cube for
the single items, where a query that lost rows would look the same. Since 0.68.0 `verify` therefore reads in PostgreSQL,
before and after Cube's queries, whether the measure has a row for each item that an answer left out. An item without one
whose value is also empty when Cube is asked for both measures together counts as compared; `no_row_keys` in the detail says
how many there were. When both reads find a row for such an item, `v3w:pair_witness:<a>+<b>` fails, and the pair test stays
`not_run` (`keys_not_answered`).

The reads use the filters of `crosscheck.toml`, so they do not show that a filter is right; a gold query does. With
`verify.existence_witness = false` nothing is read, and a pair test with such an item stays `not_run`, as before 0.68.0.

### What a measure can be

"Several keys together" is what a query by another column gives, for example by the class of the node, and the grand
total. Cube computes it from the rows, not from the values of the keys.

| `agg` | The value of one key | Several keys together | Example |
|---|---|---|---|
| `sum` | sum of the column | adds up | revenue |
| `count` | number of rows in which the column is not NULL | adds up | order lines |
| `min`, `max` | smallest, largest value | the smallest, the largest of all | last order |
| `avg` | average of the values that are not NULL | sum of all values divided by their number, not the average of the averages | average price |
| `count_distinct` | number of different values that are not NULL | a value counts once, however many keys have it | customers |
| `combine` | sums and differences of `sum` and `count` measures, each times its factor | adds up | gross profit |
| `ratio` | numerator divided by denominator, times `scale` | ratio of the sums, not the average of the ratios | margin in percent |

In `combine` a missing part counts as 0; when every part is missing, the value is NULL. In `ratio` a missing numerator is 0
when the denominator has a value. A denominator that is 0 or missing gives NULL.

The measures that a `combine` or `ratio` names have the same `node`, the same `timezone`, and all of them or none a
`date_column`. Filters belong to them, so a share of filtered rows is a `ratio` of two counts. `node` belongs to them as well:
it names the entity whose key is in `by`, and it can be left out only when that is the node of the only hierarchy.

With a `date_column`, each measure that is named needs a gold query of its own as well: `verify` moves its days
(`dated_shift_one_day` and, with a `timezone`, `dated_days_in_utc`), and the gold query of the `combine` or `ratio` does not
read them. Without a `date_column`, `verify` passes without such a query and names the measure in a NOT PROVEN line.

```toml
[measures.revenue]
entity = "order_line"
column = "amount"
agg = "sum"
by = "product_id"
node = "product"
filter_not = { entry_type = ["TRANSFER"] }

[measures.cost]
entity = "order_line"
column = "cost"
agg = "sum"
by = "product_id"
node = "product"
filter_not = { entry_type = ["TRANSFER"] }

[measures.gross_profit]
agg = "combine"
terms = { revenue = 1, cost = -1 }

[measures.margin_pct]
agg = "ratio"
numerator = "gross_profit"
denominator = "revenue"
scale = 100

[[gold]]
id = "margin"
sql = "gold/margin.sql"
key = "product_id"
cube_query = { dimensions = ["product.product_id"], measures = ["m_gross_profit.value", "m_margin_pct.value"] }
map = { product_id = "product.product_id", gross_profit = "m_gross_profit.value", margin_pct = "m_margin_pct.value" }
zero_if_null = ["gross_profit"]
decimals = { margin_pct = 2 }
```

Cube answers with a row for every product, also for one without order lines, so the gold SQL starts from the table of the
products:

```sql
-- gold/margin.sql
SELECT p.product_id,
       coalesce(sum(o.amount), 0) - coalesce(sum(o.cost), 0) AS gross_profit,
       round(100 * (coalesce(sum(o.amount), 0) - coalesce(sum(o.cost), 0)) / nullif(sum(o.amount), 0), 2) AS margin_pct
FROM bake.product p
LEFT JOIN bake.order_line o ON o.product_id = p.product_id AND o.entry_type <> 'TRANSFER'
GROUP BY p.product_id
```

### Days, months and running totals

A measure with a `date_column` can be compared by period and up to a day. With `timezone` its days begin at midnight on
the clock of that zone. Weeks begin on Monday, as in PostgreSQL's `date_trunc('week', ...)`. A period that `dateRange` cuts
holds only the days inside the range.

```toml
[measures.sales_by_day]
entity = "order_line"
column = "amount"
agg = "sum"
by = "product_id"
date_column = "ordered_at"
timezone = "Asia/Seoul"

[[gold]]
id = "sales_by_month"
sql = "gold/sales_by_month.sql"
key = ["product_id", "month"]
map = { product_id = "m_sales_by_day.key", month = "m_sales_by_day.ts.month", amount = "m_sales_by_day.value" }
param_sets = [{ date_from = "2026-01-01", date_to = "2026-03-31" }]
[gold.cube_query]
dimensions = ["m_sales_by_day.key"]
measures = ["m_sales_by_day.value"]
timeDimensions = [{ dimension = "m_sales_by_day.ts", granularity = "month", dateRange = [":date_from", ":date_to"] }]

[[gold]]
id = "sales_until"
sql = "gold/sales_until.sql"
key = "product_id"
map = { product_id = "m_sales_by_day.key", amount = "m_sales_by_day.value" }
param_sets = [{ until = "2026-01-31" }, { until = "2026-02-28" }]
[gold.cube_query]
dimensions = ["m_sales_by_day.key"]
measures = ["m_sales_by_day.value"]
filters = [{ member = "m_sales_by_day.ts", operator = "beforeOrOnDate", values = [":until"] }]
```

```sql
-- gold/sales_by_month.sql
SELECT o.product_id, date_trunc('month', o.ordered_at AT TIME ZONE 'Asia/Seoul') AS month, sum(o.amount) AS amount
FROM bake.order_line o
WHERE o.product_id IS NOT NULL
  AND (o.ordered_at AT TIME ZONE 'Asia/Seoul')::date BETWEEN CAST(:date_from AS date) AND CAST(:date_to AS date)
GROUP BY 1, 2
```

```sql
-- gold/sales_until.sql
SELECT o.product_id, sum(o.amount) AS amount
FROM bake.order_line o
WHERE o.product_id IS NOT NULL AND (o.ordered_at AT TIME ZONE 'Asia/Seoul')::date <= CAST(:until AS date)
GROUP BY o.product_id
```

`sales_until` is a running total: everything up to and including a day.

### What still needs a view

A measure reads single columns: of its table and of the rows that a [lookup](#looking-up-another-table) finds by their key. One
column can be multiplied by a second one (`factor`) and divided by a third (`divisor`). Everything else goes into a view that
has one row for each row of the measured table; the entity then names the view as its `table`.

| What you want to measure | What the view adds |
|---|---|
| any other expression over the columns of a row, such as `pieces * unit_price - amount` | the expression as a column |
| a grain of several columns, such as shop and product | the columns joined into one text, in the view of the rows and in a view of the node table |
| a filter that compares two columns, or a sum of the rows in which a column is NULL | the condition as a boolean column |
| a row of another table that no key finds, such as the price that was valid on the day | the column, joined in the view |

Write the gold SQL over the tables, not over the view: a view that repeats rows or loses them then fails. With
`security_invoker` the view reads with the rights of the role that asks, not with those of its owner; without it
`doctor` prints a NOT PROVEN line.

Rows in which a column is NULL can be counted without a view: a `combine` of all rows minus the same measure with
`filter_not` and a value that never occurs, because `filter_not` leaves out the rows with a NULL.

```sql
-- once in the database, by the owner of the tables
CREATE VIEW bake.order_line_discount WITH (security_invoker = true) AS
SELECT l.line_id, l.product_id, l.pieces * l.unit_price - l.amount AS discount
FROM bake.order_line l
```

```toml
[entities.order_line_discount]
table = "bake.order_line_discount"
key = ["line_id"]

[measures.discount]
entity = "order_line_discount"
column = "discount"
agg = "sum"
by = "product_id"
node = "product"

[[gold]]
id = "discount"
sql = "gold/discount.sql"
key = "product_id"
cube_query = { dimensions = ["product.product_id"], measures = ["m_discount.value"] }
map = { product_id = "product.product_id", discount = "m_discount.value" }
```

```sql
-- gold/discount.sql
SELECT p.product_id, sum(l.pieces * l.unit_price) - sum(l.amount) AS discount
FROM bake.product p
LEFT JOIN bake.order_line l ON l.product_id = p.product_id AND l.unit_price IS NOT NULL AND l.amount IS NOT NULL
GROUP BY p.product_id
```

### Moving windows and earlier periods

A row that counts in several periods has to stand in each of them. A view repeats it, once for every period; the period is
the `date_column` of the measure and part of the key of the entity:

| What you want to measure | How often the view holds a row | The measure |
|---|---|---|
| customers of the last 30 days, for every day | on each of the 30 days that still see it | `count_distinct` |
| sales so far, for every day | on its day and on every later one, up to a last day | `sum` |
| growth against the month before | in its month, and once more in the next one with a column `is_earlier` that is true | two sums with a `filter` on `is_earlier`, a `combine` for the change and a `ratio` of it to the earlier month, each with a gold query |

Ask such a measure only for the period that the view holds: over a whole month, a sum over a view of 30 days adds a row up
to 30 times. When the column holds only the first day of each month, let one parameter set end on such a day (`date_to =
"2026-04-01"`): V4 moves every date by one day, and a query by month notices that only at the end of its range.

```sql
-- once in the database, by the owner of the tables
CREATE VIEW bake.order_line_30_days WITH (security_invoker = true) AS
SELECT l.line_id, l.product_id, l.customer_id, (l.ordered_at AT TIME ZONE 'Asia/Seoul')::date + n AS day
FROM bake.order_line l CROSS JOIN generate_series(0, 29) AS n
```

```toml
[entities.order_line_30_days]
table = "bake.order_line_30_days"
key = ["line_id", "day"]

[measures.customers_30_days]
entity = "order_line_30_days"
column = "customer_id"
agg = "count_distinct"
by = "product_id"
date_column = "day"

[[gold]]
id = "customers_30_days"
sql = "gold/customers_30_days.sql"
key = ["product_id", "day"]
map = { product_id = "m_customers_30_days.key", day = "m_customers_30_days.ts.day", customers = "m_customers_30_days.value" }
param_sets = [{ date_from = "2026-01-20", date_to = "2026-02-10" }]
[gold.cube_query]
dimensions = ["m_customers_30_days.key"]
measures = ["m_customers_30_days.value"]
timeDimensions = [{ dimension = "m_customers_30_days.ts", granularity = "day", dateRange = [":date_from", ":date_to"] }]
```

The gold SQL starts from the days and looks back, over the table:

```sql
-- gold/customers_30_days.sql
SELECT l.product_id, d.day::date AS day, count(DISTINCT l.customer_id) AS customers
FROM generate_series(CAST(:date_from AS date), CAST(:date_to AS date), interval '1 day') AS d(day)
JOIN bake.order_line l ON (l.ordered_at AT TIME ZONE 'Asia/Seoul')::date > d.day::date - 30
                      AND (l.ordered_at AT TIME ZONE 'Asia/Seoul')::date <= d.day::date
WHERE l.product_id IS NOT NULL
GROUP BY 1, 2
```

Growth between two fixed periods needs no view: it is a `ratio` or `combine` of two measures with a `filter_range` each.

A measure with a `date_column` has no row for a day without source rows, not a 0. When the 0 is meant, add rows for the
missing days in a view.

Not available: medians and percentiles, the product of two totals, a ratio of two distinct counts, a condition on the
total of a group, and an empty value where a total is 0.

## `[ontology]`

Optional. When present, `reason` builds an OWL ontology for one hierarchy (and `report` then requires
`reason`, as it does when it can compare one of the `[[shapes]]` with SHACL).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `iri` | string | `"https://example.org/sxc#"` | Base IRI for classes, properties, rows and shapes; an http(s) IRI ending with `#` or `/`. Since 0.67.0 only ASCII characters: Java writes HermiT's answer in the character set of the system, so where that is not UTF-8, as on most Windows systems, other letters were lost and correct rows failed the V5 checks. Any other letter is exit 2, and the message gives the percent-encoded form to write instead (`https://example.org/%ED%92%88%EB%AA%A9#`); for letters in the host name, which would need punycode, it gives a general example. `)(` is exit 2 too: owlready2 splits HermiT's answer there. |
| `hierarchy` | string | required | Hierarchy modelled in OWL. |
| `class_column` | string | `""` | Column of the node entity holding the class value. V3 `additive` tests group the measures that add up by it on every cube Cube joins through many-to-one or one-to-one steps (the node cube and the closure's ancestor and descendant copies); without it there are none. |
| `classes` | table of strings | `{}` | Column value to OWL class name, for example `{ raw = "RawMaterial" }`. Names match `^[A-Za-z_][A-Za-z0-9_]*$` and are distinct; the classes are pairwise disjoint subclasses of the node class. Since 0.67.0 `reason` lists a value that no item has, and the number of items without any of the values, as not proven. |
| `no_children` | list of strings | `[]` | Class values (keys of `classes`) whose items must not have children; each becomes the axiom `C SubClassOf not (<h> some Thing)`. A value may appear only once. The rule meets no row when no item has the value; `reason` then lists it as not proven (since 0.67.0). |
| `defined` | list of tables | `[]` | Defined classes, written as `[[ontology.defined]]` entries (below). |

### `[[ontology.defined]]`

Defined classes compared with their SQL definition (`v5:defined:<name>`).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `name` | string | required | OWL class name, distinct from the `classes` names. |
| `kind` | string | required | `"has_child"`, `"has_parent"`, `"contains_class"`, `"class_with_child"` or `"class_used_as_part"`. |
| `class` | string | `""` | Key of `classes`; required for `contains_class`, `class_with_child` and `class_used_as_part`. |

| kind | OWL definition | SQL definition (node-table rows only) |
|---|---|---|
| `has_child` | Node and (`<h>` some Thing) | parents of at least one edge |
| `has_parent` | Node and (inverse `<h>` some Thing) | children of at least one edge |
| `contains_class` | Node and (`<h>_plus` some C) | ancestors in the closure of a node of class C |
| `class_with_child` | C and (`<h>` some Thing) | parents of class C |
| `class_used_as_part` | C and (inverse `<h>` some Thing) | children of class C |

## `[cube]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `version` | string | `"1.8.47"` | Cube release. Must equal the release this version of semantic-crosscheck pins (the adapter's lockfile and native hashes belong to it). |
| `port` | integer | `0` | Port on 127.0.0.1, 0 to 65535; `0` lets the adapter pick a free port. |
| `dsn_env` | string | `""` | Name of the environment variable with the DSN Cube uses; empty means `source.dsn_env`. Sessions are forced read-only either way. |
| `startup_timeout_s` | integer | `90` | Seconds to wait for the adapter to become ready; at least 1. |
| `query_timeout_s` | integer | `120` | Seconds to wait for one Cube query, including "Continue wait" polling; at least 1. It is also the `statement_timeout` of every Cube database session and Cube's own query timeout, so an abandoned query stops in PostgreSQL too. |

## `[verify]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `gold_lineage` | table | none | Set `ddl` to a config-relative SQL file of reviewed views and `base_tables` to verified schema-qualified physical tables. Optional `check_deployed = true` also compares direct relation dependencies with the PG17 catalog during verify. Unresolved paths lose authored credit. See [Gold view lineage](../../../docs/gold-lineage.md). |
| `sweep_k` | integer | `40` | Parameter values per gold query in V2, spread over its strata (k = ceil(sweep_k / strata) per stratum). At least 1. Since 0.68.0 a not proven line says how many values of a larger stratum were compared. |
| `seed` | integer | `7` | Seed of the deterministic sampling order `md5(id \|\| seed), id` (strata and the 2,000-key sample of large V3 pair tests). Any integer. |
| `mutation_operators` | string or list | `"default"` | `"default"` or a list of V4 operator names: `closure_depth_shift`, `closure_path_count_one`, `closure_qty_single_path`, `measure_filter_drop`, `measure_normalization_drop`, `measure_agg_to_max`, `dated_shift_one_day`, `closure_join_swap`, `closure_end_swap`. An unknown name, or an operator for a kind or setting that no measure has, is exit 2 as soon as the verify stage starts, before any check runs. A shorter list is allowed, and verify and report name the operators it leaves out in one not_proven line (since 0.67.0 in disclose mode too). An empty list is exit 2 since 0.67.0, because a run without V4 would pass; to leave V4 out of one run use `verify --only v1,v2,v3`, which never passes. A measure with a kind or setting of 0.68.0 has operators of its own, in the table below. |
| `mutant_bindings` | integer | `3` | Bindings per stratum replayed against each mutant. At least 1. |
| `mutant_observation` | string | `"first"` | Since 0.24.0. `"first"` retains early stopping. Opt-in `"all"` observes every selected baseline-passing suite item within `mutant_max_items`, while keeping the first non-pass authoritative result. Writes diagnostic-only `verify/mutation-matrix.json`; errors and not-run cells are not detections. Increased execution cost; no report authority. Any other value is exit 2. |
| `mutant_max_items` | integer | `10000` | Logical replay items per mutant, counting each pair chunk and NULL group separately. At least 1; one error retry is within the same item. Without an earlier non-pass, exhaustion is `not_run` (`suite_budget`). In optional `all` observation an earlier non-pass remains authoritative when the later budget exhausts; the receipt is partial. Unexecuted items remain in `verify/mutation-coverage.json`. |
| `shacl_max_rows` | integer | `200000` | Upper bound on the rows exported to RDF for the SHACL comparison; at least 1. Above it each planned shape is `not_run` (`resource_limit`), with an explanation in `not_proven`; reason and report cannot pass. |
| `owl_max_individuals` | integer | `50000` | Upper bound on the individuals (node keys and edge endpoints) given to HermiT; at least 1. Above it OWL consistency and V5 checks are `not_run` (`resource_limit`), with an explanation in `not_proven`; reason and report cannot pass. |
| `hermit_timeout_s` | integer | `600` | Since 0.68.0. Seconds that `reason` waits for HermiT, 1 to 6000 (it was 60, and no setting, before). When they are over, `owl:consistency` is an `error` (`TimeoutExpired`) and `reason` cannot pass. |
| `closure_max_lines` | integer | `1000000` | Since 0.68.0. The most lines that an edge table may have for `verify` to calculate its closure again (`v3:closure_oracle:<h>`); a line with an empty end counts too. 1 to 10000000. Above this limit or one of the next three the check is `not_run` (`budget_exceeded`) and `verify` cannot pass. A `WARN` line says so before, with a value that is enough: `doctor` for lines and nodes, `build` for all four. See [How large a hierarchy may be](#how-large-a-hierarchy-may-be). |
| `closure_max_nodes` | integer | `200000` | Since 0.68.0. The most different keys in these lines, 1 to 2000000. |
| `closure_max_pairs` | integer | `2000000` | Since 0.68.0. The most pairs of the closure, 1 to 20000000. |
| `closure_max_operations` | integer | `30000000` | Since 0.68.0. The most operations of the calculation, 1 to 300000000: one per line, two per edge, one per descendant that an edge hands up to its parent and one per pair. |
| `shacl_pairs` | boolean | `False` | Since 0.11.0. Opt in to `shacl:pair:<id>` in `reason`: a shape whose only constraint is an `sql_violation` that is, as a whole, `t.<a> <op> t.<b>` with `>`, `>=`, `<` or `<=` (two different plain column names; no comment, cast, parenthesis, constant, `=` or `<>`) is translated to `sh:lessThanOrEquals` or `sh:lessThan` and compared with pySHACL on a separate export, against `v_shape_<id>`. Both columns must be of the base types `smallint`, `integer`, `bigint` or `numeric` (a domain over them is `column_type`) without NaN or infinities and the target keys unique; otherwise the check is `not_run` (`column_type`, `non_finite_values`, `duplicate_keys`), and reason and report cannot pass: change the column type or the data, or set `shacl_pairs = false`. The pair rows count against `shacl_max_rows` after the shape export (above it the pair checks are `not_run`, `resource_limit`). With the option on and a pair-form shape configured, `reason` needs rdflib and pySHACL (exit 3) and reads a `build/shapes.ttl` that matches the configuration (exit 2), even when no other shape is compared. `build/shapes.ttl` and every other check are unchanged; `false` runs none of it. |
| `pair_key_budget` | integer | `2000` | The largest distinct key count for which the baseline V3 run of a pair test compares every key, in chunks of 2,000 plus the NULL key group, instead of the 2,000-key sample; at least 2000, the default, which keeps the sample. The Cube queries grow with the number of chunks, and every key up to the budget is read in one statement under `source.statement_timeout_ms` (a timeout makes the test an `error`) and held in memory, so size it to the memory and time available; each Cube query reads its own snapshot (listed in `not_proven`). V4 replays every bounded baseline chunk and the NULL group using the retained key partition; only above this budget does it keep the sample. |
| `existence_witness` | boolean | `True` | Since 0.11.0, by default since 0.68.0. Adds a check `v3w:pair_witness:<member>+<member>` to every sampled or chunked V3 pair test: for each asked key that Cube's together answer holds but an alone answer leaves out, it reads in PostgreSQL whether the measure has a row satisfying its `cube_gen.where_sql` (for the closure `qty`, whether the closure table has the key), once in the key-read snapshot and once after the Cube queries, binding the same texts Cube's equals filter receives. Pass: every such key has no row and an empty (NULL) together value; fail: a key with rows in both reads, or one without rows but with a non-empty together value; not_run (`witness_incomplete`), only when no key fails, since a failing key takes precedence: a key missing from the together answer, a failed cast, another failed statement (`witness_error`), a change between the two reads or a member no configuration measure backs (`not_witnessed`); not_run (`pair_error`): a witnessed pair test that is an `error` after its key read. `asked_keys`, `incomplete_keys`, `undecided_keys` and `together_absent` count keys; the other labels count absences, one per key and measure an alone answer left out. It reuses the configuration's filters and reads only the keys an alone answer left out, so a pass shows that those keys have no qualifying row under the same filters, not data completeness, and keys an alone answer holds are not witnessed. Pair tests of at most 2,000 keys compare every key unfiltered and get no witness check. Since 0.68.0 a key whose every absence passes here counts as answered in the pair test (`no_row_keys` in its detail), and any other key left out keeps that test `not_run` (`keys_not_answered`); V4 replays read nothing and expect an empty value for the keys found here. `false`: no reads, and every key left out keeps the pair test `not_run`. |
| `accepted_gaps` | list of strings | `[]` | Since 0.23.0. Known gaps of authored evidence. Each entry names an element (`measures.<m>`, `hierarchies.<h>`, or `ontology.class_column` when it is set), one of its facets (for example `m_<m>.value`, `m_<m>.ts`, `<node>+m_<m>`, `<h>_closure.qty`, `<h>_descendant.*`, `<entity>.<class_column>`), or a V4 check `v4:<operator>:<target>` of an operator on a target it applies to; anything else is exit 2 (the message gives the entry's position, not the entry). A facet without authored evidence that is listed here (or whose element is) is `accepted` in `verify/result.json` and gets the not_proven line "accepted by verify.accepted_gaps, so this is not proven" instead of the gap line. In disclose mode it changes one status only: a measure listed as `measures.<m>` or `m_<m>.value` no longer makes `gold_values` `not_run` (since 0.67.0; `[[gold]]` below). In require mode (`gold_observation`) a listed kill stays `pass` as well, and a listed facet is not a gap. |
| `gold_observation` | string | `"disclose"` | Since 0.23.0. `"disclose"` (the default) only discloses what authored evidence covers (the not_proven lines and the `evidence` key of `verify/result.json`) and changes no status; the check `gold_values` belongs to both modes. `"require"` (opt-in) turns those disclosures into statuses, and only ever a pass into a fail or not_run: a `v4:<operator>:<target>` mutant that only a check between generated layers (or of no known kind) killed is `fail` (`generated_only`, `unattributed`), or `not_run` (`suite_incomplete`) when suite items were left out; on full-scope runs every measure, hierarchy and `ontology.class_column` gets a check `gold_evidence:<element>`; a passing `v1:<gold>` of a gold query whose every comparison had zero rows is `not_run` (`no_rows_compared`). `accepted_gaps` keeps a listed kill passing and a listed gap from failing. Any other value is exit 2. |
| `doctor_observation` | string | `"disclose"` | Since 0.26.0. `"disclose"` (the default) leaves `doctor` optional in `report` (recording a `not_proven` note when `doctor` did not run, while still failing if a present `doctor` result failed). `"require"` (opt-in; also available per run as `sxc.py report --require-doctor`) adds `doctor` to the required stages of `report` and checks its recorded `config_sha256`, `engine_sha256` and `revision_query_sha256`, so a missing, unconfigured, stale or non-passing `doctor` result prevents `report` from passing. Any other value is exit 2. |

### Operators for the kinds and settings of 0.68.0

They run by default as soon as a measure has the kind or the setting, and `mutation_operators` can name them.

| Operator | What it changes |
|---|---|
| `measure_distinct_to_count` | a `count_distinct` measure counts every row |
| `measure_average_of_averages` | an `avg` or `ratio` over several keys becomes the average of the values of the keys |
| `measure_average_counts_nulls` | an `avg` also divides by the rows whose value is NULL |
| `measure_parts_swap` | a `ratio` is turned upside down |
| `measure_scale_drop` | a `ratio` loses its `scale` |
| `measure_part_filter_drop` | one part of a `combine` or `ratio` loses its filters |
| `measure_term_drop` | a `combine` loses one term |
| `measure_term_sign` | one term of a `combine` has the opposite sign |
| `measure_filter_not_drop` | a column of `filter_not` is no longer filtered |
| `measure_range_drop` | a column of `filter_range` is no longer filtered |
| `measure_range_edge` | a bound of `filter_range` includes its limit instead of leaving it out, or the other way round |
| `measure_factor_drop` | a `sum` or `avg` is computed without its `factor` |
| `measure_divisor_drop` | a `sum` or `avg` is computed without its `divisor` |
| `dated_days_in_utc` | the days of a measure with a `timezone` are days in UTC |

### How large a hierarchy may be

Since 0.68.0. `verify` calculates every closure a second time, in Python, from the lines of the edge table and without the
SQL that built it (`v3:closure_oracle:<h>`). Every line and every pair passes through the memory of that process, so the
four `closure_max_*` keys limit it. Before 0.68.0 the limits were fixed at 50,000 lines, 10,000 nodes, 100,000 pairs and
2,000,000 operations, which is less than the bill of materials of a company.

The defaults keep this check below 2 GB and below three minutes. Measured two or three times each, with made-up data, on a
PC with 16 cores that did other work at the same time (30 to 95 % CPU load) and also ran PostgreSQL 17.12:

| Hierarchy | Lines | Nodes | Pairs | Operations | Time | Memory (Python) |
|---|---|---|---|---|---|---|
| A bill of materials of a company, up to 12 levels deep | 105,000 | 15,600 | 901,322 | 2,122,804 | 10 to 18 s | 0.2 GB |
| Close to all four defaults, 2 levels deep | 997,680 | 198,784 | 1,967,880 | 29,768,400 | 36 to 73 s | 0.7 GB |
| Close to all four defaults, 19 levels deep | 950,240 | 191,200 | 1,792,400 | 28,037,920 | 42 to 78 s | 0.7 GB |

For a larger hierarchy raise the keys that the `WARN` line of `doctor` or `build` names. The time grows with the operations,
the memory with the lines and the pairs. The other way is a view with fewer lines, for example of one plant.

`build` has no such limit, but its statements take longer: on the second hierarchy `closure:<h>` was an `error` (SQLSTATE
57014) after the 60 seconds that `source.statement_timeout_ms` allows by default. With `statement_timeout_ms = 600000` the
stage passed in 181 s.

The whole pipeline on the first of these hierarchies took between 4 min 51 s and 7 min 48 s in three runs on the same busy
PC, with two measures, three gold queries, the default mutation operators and an ontology of three classes. No limit had to
be raised for it; only `pair_key_budget` was 20000, so that the pair tests compared every item and not a sample:

| Stage | Time | Largest processes |
|---|---|---|
| `doctor` | 9 to 17 s | 0.1 GB (Python) |
| `build` | 32 to 47 s | 0.1 GB (Python); PostgreSQL does the work |
| `reason` | 65 to 74 s | 0.9 GB (Java), 0.7 GB (Python) |
| `cube` | 15 to 18 s | 0.9 GB (Node.js) |
| `verify` | 162 to 322 s | 0.9 GB (Node.js), 0.2 GB (Python) |
| `report` | 4 to 8 s | 0.1 GB (Python) |

Half of `verify` is V4, which starts Cube once for each of eight changed models (the next section shortens that), and most
of the rest are Cube queries over all pairs. For items that a measure has no row for, see
[Items without a row in a measure](#items-without-a-row-in-a-measure).

In `reason` the reasoner HermiT grows fastest. Alone, on hierarchies of the same kind and with less other work on the PC (12
to 41 % CPU load):

| Nodes | Edges | Pairs | Time | Memory (Java) | Memory (Python) |
|---|---|---|---|---|---|
| 15,600 | 103,000 | 901,322 | 37 s | 1.1 GB | 0.5 GB |
| 31,200 | 206,000 | 1,793,001 | 94 s | 1.2 GB | 0.9 GB |
| 48,500 | 326,000 | 2,813,645 | 188 s | 1.6 GB | 1.4 GB |

The last one is just below the default of `owl_max_individuals`; nothing larger was measured. The time varies: the first one
took 29 to 52 s in four other runs. Where HermiT does not finish within `hermit_timeout_s`, raise that key, or take
`[ontology]` out of the configuration. Then nothing checks the class rules and the defined classes, and OWL no longer
compares the closure; `verify` still calculates it again. The rows for SHACL (120,600 in the pipeline above: the lines and
the items) are limited by `shacl_max_rows`.

### Frequent checks with a shorter operator list

V4 is the slowest part of `verify`, and it tests the gold queries rather than the data: whether the suite would notice a
broken model. For a check that runs often, for example after every load, keep a second configuration file next to the
first one, say `crosscheck-data.toml`. It is a copy that differs in one entry:

```toml
[verify]
mutation_operators = ["measure_filter_drop"]
```

Run every stage with it, in an output directory of its own, because the results of one configuration are stale for the
other. Do not run both at the same time: they build the same output schema.

```text
sxc.py build  --config crosscheck-data.toml --out .sxc-data
sxc.py reason --config crosscheck-data.toml --out .sxc-data
sxc.py cube   --config crosscheck-data.toml --out .sxc-data
sxc.py verify --config crosscheck-data.toml --out .sxc-data
sxc.py report --config crosscheck-data.toml --out .sxc-data
```

A PASS of that report says that the closure, the served model and the gold SQL agree on today's data, and that every
measure the gold queries compare held a value (build, reason, cube, V1 to V3 and `gold_values`). It no longer says that
the suite would notice the changes of the operators left out; `verify` and `report` name them in one not_proven line.
Run the complete configuration after every change to `crosscheck.toml`, the gold SQL or the plugin, and let its report
decide about the model. On the demo `verify` took 98 s with all nine operators and 34 s with this one, on the same PC.

## `[[gold]]`

Hand-written reference queries. The gold SQL is trusted code; it should compute its answer
independently (for example with its own recursive CTE instead of reading the generated closure table),
otherwise a shared mistake goes unnoticed.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Identifier, unique among gold queries. |
| `sql` | string | required | Path of the SQL file, relative to `crosscheck.toml`, read as UTF-8 with or without a byte order mark. One statement; parameters are written `:name` and bound as values (`stream` and `types` are reserved names); the query runs in a read-only transaction. |
| `key` | string or list of strings | required | Gold column(s) forming a unique row key. Each must be in `map`. |
| `cube_query` | table | `{}` | The Cube query: `dimensions`, `measures`, `filters`, `timeDimensions` (a `dateRange` and, since 0.68.0, a `granularity`: `day`, `week`, `month`, `quarter` or `year`). Every string equal to `:<param>` is replaced by the binding, also inside lists. |
| `map` | table of strings | required | Gold column to Cube member. Must cover exactly the `cube_query` dimensions and measures, and every time dimension with a `granularity`, written with it: `m_sales_by_day.ts.month`. Such a gold column is a date or a timestamp at the start of the period. A column of the gold SQL that is not in `map` is not compared, and no line says so. Each column is compared in the form of its member's Cube type: `string` as exact text, `number` as an exact decimal, `time` as a UTC timestamp, `boolean` as a boolean. |
| `zero_if_null` | list of strings | `[]` | Gold columns the gold SQL coalesces to 0; a Cube NULL counts as 0 there. The only declared equivalence. It does not turn a NULL into a value: a measure that is NULL in every answer makes `gold_values` `not_run` (below). |
| `decimals` | table of integers | `{}` | Since 0.68.0. The number of decimals, 0 to 20, to which the gold SQL rounds a column, for example `{ margin_pct = 2 }`. Two values are then the same when they differ by at most half a unit of the last decimal (0.005 for 2) and a millionth of that unit, because the model divides row by row and loses the last digits. Required for every column that shows an `avg` or `ratio` measure, a measure with a `divisor` or a `combine` of one, because the last digits of a division depend on how it is written; allowed for every other number that is not part of `key`. Each gives a not_proven line, `gold:margin margin_pct: compared to 2 decimals`. All other columns are compared exactly. |
| `params` | table | `{}` | At most one swept parameter, as `[gold.params.<name>]` with exactly one of `strata` (list of `top`, `mid`, `leaf`, `leaf_parent`, `deep`, `shared`, `empty`; optional `hierarchy`), `values_of` (`"entity.column"`: every distinct non-null value) or `values` (explicit list). |
| `param_sets` | list of tables | `[]` | Explicit bindings for multi-parameter queries, for example `[{ date_from = "2026-01-01", date_to = "2026-03-31" }]`. Not together with `params`. |
| `pair_domain` | table | none | Independent finite `values` per parameter, optional partial `exclude` assignments and optional `triples` of three named axes. V2 reports coverage and observed outcomes for the supplied `param_sets`. [Configuration and limits](../../../docs/parameter-pair-coverage.md) |
| `decision` | string | `""` | Since v0.61.0, optional ASTRA decision selection `"<decision>.<option>"`. |
| `expect` | list of tables | `[]` | Literal expected-row cases, as `[[gold.expect]]` (below). Only the `expect` stage runs them; every stage validates them, and editing one changes `crosscheck.toml`, so `report` treats earlier operational results as stale until they are rerun. |

Without `params` and `param_sets` a gold query has one binding, `all`. An empty stratum is reported as
not proven, not as a failure. When every stratum is empty the gold query has no binding, and `v1:<gold>` is `not_run`
(`no_binding`): for a hierarchy that is meant to have no edges yet, add the stratum `empty` (nodes without children) or
give fixed `values`. A binding whose gold and Cube rows are both empty passes; since 0.23.0
`verify/result.json` lists every V1/V2 check that compared no row (`zero_row_checks`; those of a stratum named
`empty`, which many gold queries answer with no row by design, in `empty_stratum_zero_row_checks`), and a gold query
whose every comparison that ran had zero rows on both sides gets a not proven line: add a binding, stratum or
parameter set with rows. With `verify.gold_observation = "require"` its passing `v1:<gold>` is `not_run`
(`no_rows_compared`).

Since 0.67.0 a full-scope `verify` run also checks that every measure the gold queries compare held a value in at
least one comparison (`gold_values`). A measure over an empty table, or whose `filter` selects no row today, holds
none: Cube answers NULL, the gold SQL coalesces to 0, and `zero_if_null` calls the two equal. The check is then
`not_run` (`no_values_compared`) and names the measures; it is also `not_run` (`no_rows_compared`) when no comparison of
the run had a row. A 0 that Cube returns is a value, because the measure had rows and they add up to 0; for
`agg = "count"`, `"count_distinct"` and `"ratio"` a 0 is none. Check the filter and the rows of a named measure, add a parameter set that reaches some,
or accept the state with `measures.<m>` in `verify.accepted_gaps`, which leaves a not_proven line. A file with measures
and without any gold query, shape, hierarchy and data rule view gets the check as `not_run` (`no_gold_queries`) for every
measure that `verify.accepted_gaps` does not list.

Since 0.23.0 verify reads each gold SQL file for text copied from the generated layers: the output schema used as a
qualifier, the bare name of a generated relation (`<h>_closure`, `<h>_cycles`, `v_shape_<id>`, `v_rule_<id>`,
`v_rules_subjects`; any rule view is reported as the one item `relation:v_rule_*`, and case folds in ASCII only) or a
measure's generated filter clause verbatim. A gold query with such text counts as
generated evidence, not authored: its `v1`/`v2` checks are counted as generated, its items run after the authored
gold items in V4, and a not proven line names what matched. Write gold SQL from the business definition against the
source tables; a paraphrased copy is not detected, and it is still not independent.

### `[[gold.expect]]`

Literal expected rows of the gold query for a small fixture, in the form of dbt and
SQLMesh unit tests: a third oracle for a gold SQL and a configuration that share one mistake. The `expect` stage runs
the gold SQL and the Cube query on a dedicated fixture database (`SXC_EXPECT_DSN`, see
[xc-expect](../../../commands/xc-expect.md)) and compares both with these rows. No other stage runs them, but every
stage validates them, and an edit, like any edit to `crosscheck.toml`, makes earlier operational results stale for
`report` until they are rerun.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `source` | string | required | `"authored"`: the rows were written from the business specification named by `spec`, the only independent evidence. `"captured"`: the rows were taken from an earlier run; they detect regressions only, never count as independent and are listed in `not_proven`. |
| `rows` | list of tables | required | The expected output rows, keyed by gold columns (the keys of `map`); `rows = []` expects no rows. Every row lists every gold column unless `partial = true`. Values are strings, numbers, booleans, dates or times; TOML has no NULL, so a NULL cell is written `{ null = true }`, which a `zero_if_null` column cannot expect. Write exact decimals as integers or strings (`"2.50"`). Keys must be unique. Rows are compared like V1: by key, in the form of each column's Cube type, order ignored. |
| `spec` | string | `""` | Where in the business specification the rows come from (a document and section). Required for `authored`. |
| `spec_source` | table | none | Since v0.15.0: optional authored-only opaque-byte binding. Required `file` (safe relative regular file, at most 512 characters) and `sha256` (64 lowercase hexadecimal digits); optional `object_id` and `revision` strings (at most 128 characters, no controls). Closed keys; captured cases reject it. Missing/changed/blocked/unavailable evidence stops cases before DB; completion drift demotes affected passes. No operational report or grain authority. See [source bindings](../../../docs/knowledge-sources.md) for paths, privacy and limits. |
| `params` | table | `{}` | The gold query's parameter values for this case: exactly the names of `params`, or the names of an entry of `param_sets`; empty for a gold query without parameters. Values are scalars. |
| `partial` | boolean | `False` | `true` compares only the columns the rows name; every row then names the same columns, every key column among them. |
| `fixture_sha256` | string | `""` | Optional pin: the `fixture_sha256` that `expect:fixture` reported for the fixture the rows were written for (64 lowercase hexadecimal digits over the source tables' names, row counts and contents). On another fixture the case is `not_run` (`fixture_mismatch`). The pin depends on the source tables' names, their rows and the order and types of their columns (and on the database encoding for text outside ASCII), not on the database's default collation or the session's settings: the digest orders the row text by `COLLATE "C"` and fixes `TimeZone`, `DateStyle`, `IntervalStyle`, `extra_float_digits`, `bytea_output` and `lc_monetary` while it reads. Pin only after checking the loaded rows against the specification. The digest is not salted, so the result can confirm guessed fixture rows: keep the fixture synthetic. |

A malformed case is exit 2 naming `gold[<n>] <id> expect[<i>]` (and `rows[<r>]`); messages name keys and
positions, never values.

## Environment variables

| Variable | Used by | Meaning |
|---|---|---|
| `SXC_PG_DSN` | every stage that reads the database except `expect` (also `report` and `check-model`), Cube | Check role DSN (name configurable with `source.dsn_env`). |
| `SXC_PG_OWNER_DSN` | `demo` | Loader role DSN (name configurable with `source.owner_dsn_env`). |
| `PGPASSWORD` | database stages, Cube | Password used when the DSN has none (`~/.pgpass` is not read). |
| `SXC_JAVA` | `doctor`, `reason`, `shacl-corpus` | Absolute path of the `java` executable, or a command name on `PATH`, when `java` itself is not on `PATH`. |
| `SXC_CUBE_HOME` | `cube-install`, `doctor` and every stage that starts Cube (`cube`, `verify`, `check-model`, `expect`, `cube-replay`, `measure-oracle`) | Install directory of the Cube adapter (default: a per-user cache); a relative value is resolved against the current directory. |
| `SXC_CUBE_DEBUG` | every stage that starts Cube | `1` writes the full Cube error text to `server.log` for local debugging; the log can then hold row values. |
| `SXC_DEBUG` | `doctor`, `demo`, `build`, `reason`, `cube`, `verify`, `report`, `cube-install`, `counterexample`, `cube-replay`, `tlp`, `shacl-corpus`, `data-rules`, `expect`, `check-model` | `1` prints the full traceback of an unexpected exception for local debugging. The diagnostic stages `shacl-repair`, `grain`, `okf`, `knowledge-evolution`, `boundary-schema`, `semantic-preflight` and `sql-structure`, `counterexample --constraint-audit`, and `expect` when a case declares `spec_source` do not read it: they print a fixed reason code and, in the `next:` line, the name of the option, table, file argument or variable to correct, never a value. |
| `SXC_EXPECT_DSN` | `expect` | DSN of the dedicated fixture database for `[[gold.expect]]` (name configurable with `--dsn-env`); refused when it equals, or names the same host, port and database as, an operational DSN variable (`source.dsn_env`, `source.owner_dsn_env` or `cube.dsn_env`) set in this environment; another name for the same server is not detected, so the fixture must be a dedicated database. |

## `[semantic_preflight]`

Optional since v0.21.0. Both paths are required together, resolved relative to
the config directory; absolute paths, traversal, schemes and unknown options
are rejected. Missing selected files cannot satisfy report. This opts report
into current matching preflight evidence; see [contract report](../../../docs/contract-report.md).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `contract` | string | required | Config-relative business contract JSON file |
| `plan` | string | required | Config-relative structured plan JSON file |

## `[data_rules]`

Optional. Names the typed rule file of the `data-rules` stage. The path follows the `[semantic_preflight]` rules:
relative to the config directory, without absolute paths, traversal, empty segments, `:` or control characters, and
the rule file must not lie inside the output directory. Without this table nothing changes: no other stage reads a
rule file. The rule file itself (TOML, `version = 1`, at most 256 KiB) holds named `[sets]`, `[refs.<name>]` and
1..128 `[[rule]]` tables with optional `[[rule.example]]` rows; it is validated as strictly as this file, and its
messages name positions (`data-rules.toml rule[2] <id> where[1]`, counted from 0) and never constants. The rule
kinds, atoms, authored examples, the semantic contract both evaluations follow, the lookup views and the limits are
described in [docs/data-rules.md](../../../docs/data-rules.md); a synthetic example is in
[examples/data-rules](../../../examples/data-rules/).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `file` | string | required | Config-relative rule file |
| `views` | boolean | `True` | build creates the lookup views `v_rule_<id>` and `v_rules_subjects` in the output schema, and data-rules checks that they return the agreed rows; `false` creates none but does not drop the views an earlier build created |
| `require_examples` | boolean | `True` | A rule without `[[rule.example]]` leaves `rule_example:<id>` `not_run` (`no_example`), so data-rules cannot pass; with `false` such a rule gets only a not-proven line |
| `max_export_rows` | integer | `200000` | 1..2000000: rows the Python evaluation may export, all entities together |
| `max_rule_rows` | integer | `200000` | 1..2000000: output rows one compiled rule may return |

## OKF metadata (since v0.15.0, no key of its own)

The stage `okf` exports the gold entries that `--select` names as metadata, or previews such a bundle
([docs/okf.md](../../../docs/okf.md)). It needs no key in this file, never changes it, runs no SQL, and its results do not
count for `report`. Paths and labels of business sources stand in the exported metadata only as hashes.

## ASTRA tables (since v0.61.0, opt-in)

All four tables are optional; without them parsing, fingerprints, specification locks and default outputs stay
byte-identical to v0.60.0.

### `[decisions.<id>]`

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `label` | string | `""` | Short human label. |
| `rationale` | string | `""` | Why the decision exists (never written to `result.json`; only the separate `--decisions-md` log). |
| `options` | table | required | At least one `[decisions.<id>.options.<option>]`; each has optional `label`, optional `excluded` (non-empty string reason only; booleans/numbers refused), and optional `overrides` (closed configuration path to scalar value). |

### `[[prior_insights]]` / `[[findings]]` and `[claims]`

`[claims]` has `sources = [{ id, file, sha256 }]` (local relative UTF-8 source files, at most 256 KiB, links refused).
Each `[[prior_insights]]` / `[[findings]]` entry has `id`, `claim`, and `evidence` (non-empty array); each evidence item
has exactly one of `doi` (bare `10.…/…`), `url` (`https://`) or `artifact` (`gold:<id>`, `cube:model`,
`verify:result` or a local `--artifacts` label), optional `source` (a `[claims].sources` id) and optional
`quote = { exact, prefix?, suffix?, location?, version? }`.

### `[universes.<id>]`

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `derived_from` | string | `""` | Optional parent universe id (no cycles); at least one universe has no `derived_from`. |
| `decisions` | table | `{}` | Decision id to non-excluded option id; inherited from `derived_from` and every decision must be filled. Option `overrides` paths are closed: `measures.<m>.agg|closure_join`, `hierarchies.<h>.on_cycle|max_depth`, `shapes.<id>.severity`, `verify.seed|sweep_k|mutant_bindings|mutant_max_items|shacl_pairs|existence_witness`. An option changes `agg` only between `sum`, `count`, `min` and `max`. Since 0.68.0 a universe in which a part of a `combine` or `ratio` is no longer a `sum` or `count` is exit 2 in every stage that runs with it. |

### `[census]`

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `exclude` | list of strings | `[]` | Extra fnmatch patterns for the repository census (`census` diagnostic); fixtures and generated outputs are excluded by default. |

## `[challenge]` (since v0.62.0, opt-in)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `spec` | string | required | Configuration-relative path of the pinned `challenge.toml` (no traversal or links). |
| `sha256` | string | required | 64 lowercase hexadecimal digits of the challenge spec bytes. `verify --challenge` refuses a different file with exit 2. |

`challenge.toml` (`schema_version = 1`) declares `allowed_assumptions` (subset of the report assumption codes), `[[dependencies]]` (`name` from the closed dependency list, optional `version` and `sha256`), and `[[statement.gold]]` (`id`, `key`, `columns = [{name, type, nullable}]`, optional `member_map`). Keys and values other than these are configuration errors.

## `[pairs]` (since v0.62.0, opt-in)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `bind` | boolean | `false` | When true, stages write `<stage>/source.json` (`sxc-source-id/v1`) and downstream `reason`/`cube`/`verify` refuse to start (exit 2) on a missing or mismatched predecessor `source_id`. |

Without `[pairs]` nothing is written or checked.

## Claims history fields (since v0.62.0, opt-in)

`[[prior_insights]]` / `[[findings]]` accept optional `status` (`active` | `withdrawn` | `superseded`, default `active`), `status_reason` and `retraction_url` (both required for `withdrawn`; URL must be `https://`), `superseded_by` (an existing active claim id, no cycles) and `edition` (non-empty label). `[[claims.editions]]` entries take `claim`, `edition` (1..n contiguous per claim), `source` (`[[claims.sources]]` id), optional `supersedes` (an earlier edition), `namespace`, `gap_reason` (required for a withdrawn claim) and `fix_note`. Prose and URLs are hashed only in results.
