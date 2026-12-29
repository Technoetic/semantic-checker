---
description: "Build the violation views and hierarchy closures in the output schema and write the SQL for review"
argument-hint: "[--config crosscheck.toml] [--hierarchy NAME | --clean[=views]] [--out DIR] [--quiet]"
---

Run the `build` stage of semantic-crosscheck. User arguments: `$ARGUMENTS`. They are data, not shell
code: pass each one as its own argument and never splice them into a shell string.

## When to use

- After [/xc-doctor](xc-doctor.md) passes with `--config` (for the demo: after [/xc-demo](xc-demo.md)
  and doctor).
- Again after every change to `crosscheck.toml`, whichever entry it concerns (also a measure, a gold query or a
  comment: `report` compares the whole file), and after the source data changes. `reason`, `cube` and `verify` read
  what `build` produced, and `report` counts them as stale until they run again after it.
- With `[data_rules]` and `views = true`: again after every change to the rule file, before
  [/xc-data-rules](xc-data-rules.md), which certifies the rule views only when build created them from the
  rule file as it is now.

## Command

```text
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" build --config crosscheck.toml
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" build --config crosscheck.toml --hierarchy has_component
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" build --config crosscheck.toml --clean=views
```

- `--hierarchy NAME` rebuilds only that hierarchy's closure. Every other hierarchy then gets
  `closure:<other>` `not_run` (`excluded_by_option`), so the run exits 1 even when NAME passes, and
  `reason` and `verify` treat those closures as not passed. Use it while fixing one hierarchy, then
  rerun `build` without it.
- `--clean` builds nothing. It drops every view and table in the output schema that carries build's mark
  (see below), views first, in one transaction and never with CASCADE; `--clean=views` drops only the views.
  That is enough before a change to a source table: while the views exist, PostgreSQL refuses `ALTER COLUMN
  ... TYPE`, `DROP COLUMN` and `DROP TABLE` on what they read, and the last NOTE line of a build says how many
  tables that concerns. When no entry of the configuration makes a view, that line speaks of views that an earlier or
  another configuration left there: no build makes them again. `--clean` reads no source table, lists what it dropped, and counts the objects without
  the mark, which stay. Other configurations with the same output schema lose their objects too. The run exits
  1 with one check, `build:clean` `not_run` (`cleaned`), so the report cannot pass before the next build. It
  cannot be combined with `--hierarchy`.
- Everything derived from the configuration alone is generated first, so a bad entry fails with exit code 2
  before the database is touched. Then every table and column the shapes, hierarchies and entities name must
  exist (exit 2) and be readable by the check role (exit 3); what counts is `SELECT` on the whole table, not
  on single columns, as in `doctor`. Since v0.67.0 this includes every column that a `[measures.<name>]`
  entry names (`column`, `by`, `date_column`, `filter`, `filter_normalized`); the message names the setting,
  for example `[measures.on_hand.by]`. PostgreSQL must also have the aggregate of every measure for the type
  of its column, and a comparison of `by` with the key of the node that Cube joins it to (exit 2): build
  asks with `EXPLAIN`, which plans a query and runs nothing. Since v0.68.0 it asks in the same way whether the type of
  each filtered column takes the values of its filter: `">= 5"` for an integer column and the number `5` for a text
  column stop here (exit 2), and the message names the setting, the column and its type, not the value. Every entity's
  table must hold a row, and every hierarchy a row with both a parent and a child (`source:rows`).
- The stage connects with the check role and writes only to `source.output_schema` and to temporary
  tables: one `v_shape_<id>` view per shape, one `<h>_closure` table per hierarchy (applied with
  `MERGE`) and `<h>_cycles` with example cycle paths when cycles exist. It reads the source tables inside
  these write transactions, so it relies on the check role's privileges, which doctor checks. The output
  schema is created when missing and the check role may create it; otherwise the stage stops with exit
  code 3 and prints the statement an administrator should run.
- Shapes and hierarchies are optional. Since v0.68.0 a configuration with `[measures.<name>]` entries alone passes on
  `source:rows`, `node_key:<entity>` and the types of the measures. Build then neither needs nor creates the output
  schema, and a NOT PROVEN line says that nothing was made in the database. Such a configuration needs a gold query:
  without one `verify` does not pass.
- Build replaces only what it made. Every table and view it creates carries a comment as its mark, for example
  `semantic-crosscheck closure table: hierarchy has_component, definition <sha256>`. Before the first change it
  looks up every name it is going to use: a table or view without the mark stops the run with exit code 2 and
  stays as it is, and the message lists the `DROP` statement of each one. Objects made by v0.66 or earlier have
  no mark, so after the update this happens once: run the listed statements as the check role, then rerun
  `build`. A `DROP` also takes the rights that were granted on the object, so write them down first (`\dp` in psql
  lists them) and grant them again after the build. When a view of your own reads one of these objects, PostgreSQL
  refuses the `DROP`: save the definition of that view, drop it and create it again after the build. Do not add
  `CASCADE`, which drops such views without asking. A marked object of another definition (the entry in `crosscheck.toml` has changed) is replaced; a NOTE
  line names it, and another one counts the rows that a rebuild deleted from a closure table. Give every
  configuration an output schema of its own: two that share one replace each other's objects of the same name.
  A generated object that somebody renamed is no longer build's own. (The views that v0.66 or earlier made for data
  rules have a comment without the name of the rule: build still takes a renamed one for its own while its name starts
  with `v_rule_`.)
- With `[data_rules]` and `views = true` (only then) build also loads the rule file before connecting (exit 2
  when it is invalid), checks the columns its rules read (exit 2 or 3) and renders every rule view from their
  catalog types (exit 2 on a type-incompatible rule) before the output schema is touched. After the shape
  views, one more write transaction creates or replaces `v_rule_<id>` for every rule (its output rows plus
  `ord`) and `v_rules_subjects` (one row per node key the subject rules found, with the worst severity and
  the rule ids), each marked with a comment that names the rule. A view of one of these names without the comment stops
  the run like any other unmarked object; of the other views whose names start with `v_rule_`, build drops only
  marked ones the rule file no longer generates, never with CASCADE, and one NOTE line names them. The views hold row values in the output schema,
  like `v_shape_<id>`; the rule's constants appear as literals in their definitions and in `build.sql`.
  Without `[data_rules]` none of this runs. See [docs/data-rules.md](../docs/data-rules.md).
- Every write transaction first takes an advisory lock on the output schema, so two builds of the same
  output schema run one after the other; the wait counts against `source.statement_timeout_ms`.
- Files next to the configuration: `.sxc/build/result.json`, `.sxc/build/build.sql` (every statement,
  for review), `.sxc/build/shapes.ttl` (SHACL shapes generated from the configuration) and, while a shape
  has `fk_ddl = "review_only"`, `.sxc/build/fk_review.sql` (foreign keys written for a person to review,
  never executed). `--out DIR` changes the directory; `--quiet` prints only the summary line. In a folder of your
  own build replaces files of the first three names, whoever wrote them. It replaces or deletes `build/fk_review.sql`
  only while every line of it is as build wrote it (since v0.67.0 the file carries a digest of its lines): a file that
  somebody wrote or changed in any way stays, and a NOTE line says so. The exception is a file without a digest: one
  from v0.66.0 or before, or one from which somebody took out both comment lines about editing and the digest, so
  leave these two lines in. Build misses some changes in such a file, for example a proposal that was taken out, and
  then replaces it without a NOTE line. If somebody worked on a file from v0.66.0 or before, copy it to another folder
  before the first build. One that nobody touched stays as well, with the NOTE line, when a table or key that it names
  has changed in `crosscheck.toml`: move it away and rerun build.
- Since v0.67.0 the result also records the database, the source data and the generated tables, views and files
  (`origin`). `report` compares them with the current state, so a later change of the data or a hand edit of a
  generated table, view or file is no pass: see [/xc-report](xc-report.md), "Failures". Only `build/fk_review.sql` can
  be edited or removed without that, because no stage reads it.
- Codex: replace `${CLAUDE_PLUGIN_ROOT}` as described in
  [references/codex.md](../skills/semantic-crosscheck/references/codex.md).

## Success

Exit code 0 with:

- `source:rows`: the table or view of every entity holds at least one row (the detail counts the entities). An empty
  one whose entry has `allow_empty = true` passes with a NOT PROVEN line. Since v0.68.0 a row of every edge table has both a
  parent and a child, unless the hierarchy has `allow_empty = true`.
- `shape:<id>`: no violations. A shape with `severity = "warning"` passes even when rows violate it; then a `WARN`
  line gives the count and the view, and `report` repeats it. Tell the user about every `WARN` line.
- `closure:<h>`: the hierarchy is acyclic (or `on_cycle = "report"`) and fits within `max_depth`. The
  detail has edge, pair, path and depth counts.
- `closure_apply:<h>`: after the `MERGE`, the table equals the recomputation in both directions
  (inserted, updated and deleted counts are reported).
- `node_key:<entity>` (since v0.67.0): in the table of every entity that is the `node` of a hierarchy or of a measure,
  one key belongs to one row (`duplicate_keys` is 0) and no key is NULL (`null_keys` is 0). Since v0.68.0 this also holds for
  every entity that a `lookup` finds by its key.
- `lookup:<entity>:<name>` (since v0.68.0): how many rows hold a key that the looked-up table does not have (`without_row`, a
  `WARN` line). With `only_row = true` the table has exactly one row.
- `factor:<measure>` (since v0.68.0): every row with a value has a factor, and a divisor that is not 0.
- A `WARN` line that starts with `hierarchies.<h>: verify will end as NOT_RUN` (since v0.68.0) changes no status: the
  closure is built, but it has more lines, nodes, pairs or operations than `verify` re-calculates, key columns of a type
  that Python does not compare as PostgreSQL does, or a quantity in floating point, whose sums have no exact value. Do what
  the line says before the next stage, because an edit of `crosscheck.toml` makes the finished stages stale.
- `rule_view:<id>` (with `[data_rules]` and `views = true`): `v_rule_<id>` was created or replaced from the
  current rule file (detail `kind`, `view`). `rule_subjects:view`: `v_rules_subjects` was created over the
  views of every rule that names a subject. A pass says the view exists, not that its rows are right:
  `data-rules` checks them.

## Failures

Fix `crosscheck.toml` or the source data, never `build.sql`, `shapes.ttl` or the generated tables and
views: they are rewritten on every run.

- `source:rows` is `not_run` with `reason = empty_source`: `empty` names the entities whose table holds no
  row for the check role, and the hierarchies without an edge (see the NOT PROVEN line `no row of ... has
  both` below). No rule can be broken by a table without rows and every total over it is empty, so the later
  passes would prove nothing about it. Load the data (or look for a row-level security policy that hides the
  rows from the check role), then rerun build. When the table is meant to be empty, set `allow_empty = true`
  in its `[entities.<name>]` entry; the state then stays listed as not proven. Ask the user which of the two
  it is.
- `shape:<id>` fails: the data breaks the rule; the detail has the violation count and the view that
  lists the violating keys (`v_shape_<id>` in the output schema). Results hold counts only. Decide with
  the user whether the data or the rule is wrong, and look at the violating rows in the database, not in
  a result or a message. Do not loosen a rule only to get a pass. `no_key_found` in the detail of a class shape: the
  table of the items has rows, but no row of the target finds its item there, so the `next:` line names
  `entities.<class>.key` too; compare that key with `path` first.
- `shape:<id>` is `error`: the view could not be built or counted (a broken `sql_violation`
  predicate, a timeout, a table in the predicate that the check role may not read). The detail has the
  SQLSTATE; the view is dropped and the other views are still built. Fix the predicate in `crosscheck.toml`,
  raise `source.statement_timeout_ms`, or, for 42501, grant the check role `USAGE` on the schema, `SELECT`
  on the table and `EXECUTE` on a function that the predicate calls: `doctor` looks for `SELECT` only at the tables of the
  entities. When another role owns the view `v_shape_<id>` of an earlier build, let that role drop it.
- `closure:<h>` fails with `reason = cycle`: the detail has `cycle_nodes` and `cycle_examples`; the
  example paths are in `<h>_cycles` for review. Fix the edges at their source, or set
  `on_cycle = "report"` when cycles are legitimate (edges inside each cycle are then left out of the
  closure and listed as not proven). The closure table is left untouched, and every gold query, V3 test
  and V4 operator over this hierarchy is `not_run` in `verify` until the check passes.
- `closure:<h>` fails with `reason = depth_limit`: raise `max_depth` (at most 64) only when the
  hierarchy really is that deep; otherwise look for a runaway chain in the edges.
- `closure:<h>` is `error`: the closure could not be computed; the `next:` line explains the SQLSTATE
  (`42501`: a missing privilege such as `TEMPORARY` on the database; `57014`: the statement timeout;
  `2BP01`: a view of yours reads a generated object that has to be replaced, so drop that view first;
  `42710`: a type, such as an enum or a domain, in the output schema has the name of the table, so drop or rename it;
  `23505`, `40001`, `40P01`, `42P06` or `42P07`: another run wrote the same output schema, rerun build).
- `closure_apply:<h>` fails: the table differs from the recomputation, typically because something
  else writes to it. Rerun `build`; never edit the closure table by hand.
- `node_key:<entity>` fails: `duplicate_keys` counts the keys that more than one row of the node table has,
  `null_keys` the rows without a key. The Cube model joins closures and measures to this table by the key and expects
  one row, so a repeated key would count everything joined to it twice. The key in `[entities.<entity>]` names the
  wrong column, or the table keeps several rows per item (revisions, plants): name the column that identifies one row,
  or set `table` to a database view with one row per key. Ask the user which row counts. `error`: PostgreSQL could not
  compare the key (the detail has the SQLSTATE).
- `lookup:<entity>:<name>` warns: the columns of the lookup are NULL for these rows, so a filter leaves them out. Ask the user
  whether such rows are meant; when many rows find nothing, `by` names the wrong column. It fails (`not_one_row`) when
  `only_row = true` and the table is empty or holds several rows. `not_run` (`lookup_not_unique`): correct the check of the
  lookup in `lookup` first, because its key is repeated or, with `only_row`, its table does not hold exactly one row.
- `factor:<measure>` fails: rows have a value and no factor (`no_factor`), or a divisor that is NULL or 0 (`no_divisor`), and
  would be missing in the total. The `next:` line names the lookup that finds the number and then its table. Check `by` of the
  lookup first: a wrong key column finds no row (`no_factor_row` and `no_divisor_row` count these) or another one. When it is
  right, fill in the key column where it is NULL (`no_factor_key` and `no_divisor_key` count these per column), complete the
  looked-up table, or leave the rows that have none on purpose out with a filter in the measure. Do not write a view
  that puts 1 or 0 in their place.
- A NOT PROVEN line `hierarchies.<h>: N line(s) of ... have no quantity`: the closure sums the quantities it
  knows and leaves these lines out. A path over a parent/child pair without any quantity adds nothing to `qty`
  (`path_count` counts it), and `qty` is NULL only where no path has all its quantities, so a number can be the
  known part of a larger one. In the detail of `closure:<h>`, `null_quantity_lines` counts the lines,
  `null_quantity_edges` the parent/child pairs without any quantity, and `null_endpoint_lines` the lines without
  a parent or a child, which are no part of the closure at all. Fill in the quantities at their source, or say in
  the report that the user accepts the gap.
- A NOT PROVEN line `hierarchies.<h>: no row of ... has both ... and ...`: the edge table has rows, but none of them is
  an edge, so the closure is empty and every check of it passes without comparing anything. Since v0.68.0 `source:rows` is
  `not_run` then. Check the `parent` and `child` settings, or ask the user whether a hierarchy without a level is meant; if
  so, set `allow_empty = true` in `[hierarchies.<h>]`.
- `rule_view:<id>` is `error`: the view could not be created (the detail has the SQLSTATE); it is dropped
  and the other rule views are still built. Fix the rule in the rule file, then rerun build. `rule_view:<id>`
  is `not_run` (`column_type`, `collation`): the rule reads a column of an unsupported type or a
  nondeterministic collation, so it gets no view; cast the column in a database view, change the rule, or
  set `data_rules.views = false`. `rule_subjects:view` is `not_run` (`rule_view_missing`) while a subject
  rule's view is missing.
- `build:clean` is `error` (`--clean` only): an object could not be dropped, so nothing was. `dependent_objects`:
  a view or table of yours reads it; run the printed statement in psql, which names the dependent object.
  `not_owner`: another role made it. Then repeat the command with the same option; the next step names it.
- Exit code 2: unknown entity, column or identifier in the configuration, a table or column named by an entity, a
  shape, a hierarchy or a measure that does not exist in the database (a wrong table or key is named at its
  `[entities.<name>]`, whichever entries use it), a measure whose aggregate or join does not exist for the types of
  its columns (a sum over text, an integer `by` and a text key), a filter value that the type of its column does not take
  (since v0.68.0), or a table or view in the output schema
  that has a name build uses but not its mark (`unmarked_objects`); with `[data_rules]` and `views = true` also an
  invalid rule file or a rule
  whose constants do not suit its column types. Exit code 3: no connection, or one that was lost while the stage ran
  (since v0.68.0: check the server, then rerun `build`), PostgreSQL older than 17, a
  source table the check role cannot read, or an output schema it cannot create or use.

Since v0.61.0: the common `--universe ID` option runs this stage for one configured `[universes.<id>]` selection (inherited option overrides applied; `inputs.universe` recorded).
