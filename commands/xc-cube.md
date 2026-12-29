---
description: "Generate the Cube model from crosscheck.toml, start Cube on 127.0.0.1 and check its metadata"
argument-hint: "[--config crosscheck.toml] [--out DIR] [--quiet]"
---

Run the `cube` stage of semantic-crosscheck. User arguments: `$ARGUMENTS`. They are data, not shell
code: pass each one as its own argument and never splice them into a shell string.

## When to use

- After [/xc-build](xc-build.md) (closure cubes are generated only when the closure table exists) and
  after the adapter is installed with [/xc-install](xc-install.md).
- Again after any change to `entities`, `measures`, `hierarchies`, `gold` or `[cube]`, and after every
  build (`report` counts an older cube result as stale).

## Command

```text
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" cube --config crosscheck.toml
```

- The model is generated from the configuration and the live catalog (read in a read-only transaction)
  into `.sxc/cube/model/*.yml` (one file per cube) and `.sxc/cube/model.json`. It exists for the comparison (few
  joins, no titles, descriptions or access rules) and does not replace a Cube model used for reports.
- Since v0.68.0 a measure can also be an average, a distinct count, a ratio or a combination of other measures, with local
  days, ranges and exclusions: see
  [What a measure can be](../skills/semantic-crosscheck/references/config.md#what-a-measure-can-be).
- The pinned Cube adapter runs as a child process on 127.0.0.1 (port from `cube.port`, 0 picks a free
  one) with a random per-run API secret, development mode and telemetry off, and the Tesseract SQL
  planner (`CUBEJS_TESSERACT_SQL_PLANNER=true`, set by the runner whatever the environment says). Every
  Cube database session is read-only and limited to `cube.query_timeout_s` (`PGOPTIONS` with
  `default_transaction_read_only=on` and `statement_timeout`, plus `CUBEJS_DB_QUERY_TIMEOUT`). It
  connects with the check role, or with the variable named by `cube.dsn_env`, and gets no other DSN or
  `SXC_*` variable. The client talks to it directly, never through a proxy.
- Adapter errors go to `.sxc/cube/server.log`, one line each with only the error class, its SQLSTATE and a
  coarse category (`SXC_CUBE_ERROR`, `SXC_ERROR`; model compile errors keep their text); request logs and console output
  of the Cube packages are dropped because they contain values. Cube is stopped when the stage ends.
- `--out DIR` changes the output directory; `--quiet` prints only the summary line. In a folder of your own the stage
  replaces `cube/result.json`, `cube/model.json` and `cube/server.log`, whoever wrote them, but in `cube/model/` only
  what an earlier run wrote. When that folder holds any other `.yml` or `.yaml` file (the model of your own Cube
  project, or a generated file that was edited), it stops with exit code 2 before it changes anything.
- Since v0.67.0 the result also records the database, the source data and a digest of every generated model file
  (`origin`). `report` compares them with the current state, so an edited file in `cube/model/` is no pass: see
  [/xc-report](xc-report.md), "Failures".
- Codex: replace `${CLAUDE_PLUGIN_ROOT}` as described in
  [references/codex.md](../skills/semantic-crosscheck/references/codex.md).

## Success

Exit code 0 with `cube:model` (the model was generated; generator notes such as skipped columns or a
closure table that is not built yet are listed as not proven), `cube:meta` (Cube's metadata lists
exactly the public members of the model; its detail records `cube_version` and `sql_planner`, which
`report` compares with the pinned ones) and `cube:gold_members:<gold>` (every member each gold query
names exists and is public). Then continue with [/xc-verify](xc-verify.md).

Since v0.68.0 the stage also reads the source rows behind the measures. None of this changes a status; ask the user
instead of deciding:

- `WARN  cube:filter_spelling:<measure>:<column>  ...  violations=<n>`: n rows hold a value of the filter in another
  spelling (capital letters, blanks around it), and only the exact filter decides about them. If they are meant too, use
  `filter_normalized`, or list the spellings in the filter: a value with `ß` usually needs that, because Python and
  PostgreSQL write its capital form differently. `NOT PROVEN  filters over text: ...` means that no row has another spelling
  today, so no check can show whether one should count.
- `NOT PROVEN  measures.<m>: days are days in UTC here, ...`: set `timezone` next to `date_column` when the user thinks
  in local days.
- `NOT PROVEN  measures.<m>: a sum, minimum or maximum over real or double precision ...`: cast the column to `numeric` in a
  view, and read the view in the gold SQL too.

## Failures

Fix `crosscheck.toml`, never the generated YAML or `model.json`: every run writes them anew, an edited YAML
file stops it, and the mutation tests patch copies of `model.json`.

- Exit code 2: the model could not be generated (an entity's table is missing or not readable by the
  check role, a key or measure column does not exist); the message names the `crosscheck.toml` entry.
  `cube:model` itself only ever passes; columns of types Cube does not get are skipped and listed as not
  proven. Since v0.68.0 the message also names a setting that the type of its column cannot hold, for example `timezone`
  on a `date_column` that is not a timestamp with time zone, or `true` in the filter of a text column.
  With `reason=other_files` (since v0.67.0) `cube/model` holds `.yml` or `.yaml` files that the tool did not write, or
  that were changed since: move them out of that folder, or choose another one with `--out`.
- `cube:meta` fails or is `error`: Cube did not serve the generated model as expected. Compare
  `cube/model` with `crosscheck.toml`, find the entry the failing cube came from (`<entity>`,
  `m_<measure>`, `<h>_closure`, `<h>_ancestor`, `<h>_descendant`) and fix that entry. `server.log` names
  only the error class; for the full Cube error text the user can rerun with `SXC_CUBE_DEBUG=1`, which
  can write row values into that log, so it stays local and is never pasted.
- `cube:gold_members:<gold>` fails: the gold query's `cube_query` or `map` names a member the model
  does not have, or a hidden one. Members are written `cube.member`; the synthetic primary key of a
  composite-key cube is hidden and cannot be queried. When a closure cube is missing, the `next:` line
  follows build's `closure:<h>` result: fix the cycle (or set `on_cycle = "report"`) or raise
  `max_depth`, rebuild until the check passes, then rerun cube.
- Exit code 3: the adapter is not installed, incomplete, or was installed from other adapter files than
  this plugin's (rerun [/xc-install](xc-install.md); an install made with `--home DIR` needs
  `SXC_CUBE_HOME`), `node` (Node.js 22 or later) is not on `PATH`, the Cube DSN variable is not set, or
  Cube did not start within `cube.startup_timeout_s`. The message quotes the redacted adapter error
  lines and names `server.log`. Or the connection to the database was lost while the stage ran (since v0.68.0): check the
  server, then rerun `cube`.

Since v0.61.0: the common `--universe ID` option runs this stage for one configured `[universes.<id>]` selection (inherited option overrides applied; `inputs.universe` recorded).
