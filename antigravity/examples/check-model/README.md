# check-model example

A small Cube model written by hand (YAML, JavaScript and a view), two gold SQL files and the mapping between them, for
the invented tables that the stage `demo` loads into the schema `sxc_demo`. The format of `cube-check.toml` and the
meaning of each check are described in [docs/check-model.md](../../docs/check-model.md).

Load the demo data with the stage `demo` (`--config demo/crosscheck.toml`), let `SXC_PG_DSN` name the read-only role and
install the Cube adapter once (`cube-install`). Then:

```bash
python skills/semantic-crosscheck/scripts/sxc.py check-model --config examples/check-model/cube-check.toml
```

Every check passes. To see a failure, remove `'SUB'` from `on_hand` in `model/parts.yml` and run it again: the output
names `stock.on_hand` with file and line, and says that Cube is lower in all rows that differ.

## Require coverage in GitHub Actions

The two original reports leave one public measure open. Add `--fail-on-uncovered` to the command above and it
exits with 1, naming `parts.part_count`. The [workflow](ci/check-model.yml) copies the two reports and
[a third query](ci/03_part_count.sql) into a temporary folder. The [CI mapping](ci/cube-check.toml) compares
that count with the same model. A clean demo passes all three comparisons with exit code 0.

1. In a disposable PostgreSQL database, load the clean demo as the loader. Give a separate login only `CONNECT`
   to the database, `USAGE` on `sxc_demo` and `SELECT` on its tables. Give it no write privileges or ownership.
2. Once v0.70.0 is published, copy `ci/check-model.yml` into `.github/workflows/` on the default branch.
   The job checks out that release. To test a pre-release, pin the exact reviewed commit instead.
3. Set the Actions secret `SXC_READONLY_DSN` to the reader's connection URL on a database reachable by your runner.
   Use a trusted runner and model. Only the comparison step receives this secret.
4. Start the workflow manually. Open `model-summary` to read `summary.md` even after a failed comparison.
   Keep the repository and artifacts private if the summary contains sensitive details. The artifact expires
   after seven days.

The repository's integration job runs the same comparison commands against its own temporary database.
The demo loader and database administrator are never needed by the example workflow.
