---
description: "Check an existing Cube model: does it compile, do its keys and joins hold, do its measures agree with your SQL"
argument-hint: "[--model FOLDER] [--gold FOLDER] [--config FILE] [--init] [--structure-only] [--fail-on-uncovered] [--sql-audit] [--sarif FILE] [--out DIR] [--quiet]"
---

Run only for a model that the user trusts: its JavaScript runs on this computer. Pass each user argument separately
without shell interpolation:

```text
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" check-model --model FOLDER --structure-only
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" check-model --model FOLDER --gold FOLDER --init
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" check-model
```

This stage needs no `crosscheck.toml`, `doctor`, `build` or `cube` run. It needs a PostgreSQL role that can read the
tables (`SXC_PG_DSN`), Node.js and the installed Cube adapter (`cube-install`). It never writes to the database and never
changes the model or the SQL files.

1. `--structure-only` checks without any mapping that the model compiles, that PostgreSQL accepts the SQL of every public
   member, and that primary keys and join relationships hold in the data.
2. `--init` checks the same and writes a draft of `cube-check.toml` from the names of columns and members. It never
   overwrites a file. Read the draft with the user before the next step: an equal name is not an equal definition. The
   run ends as NOT_RUN (exit 1), not as PASS.
3. Without these options the stage reads `./cube-check.toml` (or `--config FILE`) and compares every mapped gold SQL
   file with Cube. `--model FOLDER` and `--gold FOLDER` override the two folders of the file.
4. `--sql-audit` screens the gold SQL files offline with IntentGuard and the SQL 3VL rewrite soundness scorecard using
   the compiled Cube key metadata (`model:sql_audit:<file>`). Pass `--sarif FILE` with `--sql-audit` to write
   deterministic SARIF 2.1.0 findings (never aliasing any input or stage output).

Use `--fail-on-uncovered` for a comparison to exit 1 on a gold file without a mapping or a reason to skip,
or a public measure without a comparison. Combining it with `--init` or `--structure-only` exits 2.

`--out DIR` selects the output directory (default: `.sxc` next to the configuration); a folder `check-model` in it that
this stage did not make is refused and stays as it is. `--quiet` prints only the summary line. Read
`<out>/check-model/summary.md` first; `<out>/check-model/result.json` holds the same for programs. Both hold counts and
names, never row values.

When a gold file differs, compare the named member with the SQL file and ask the user which one is right. The tool cannot
know it. Never change the gold SQL only to make the check pass. When `model:cases` is NOT_RUN, take the values for `cases`
from the tables that the gold SQL reads or from the user, never from the model. Report the `NOT PROVEN` lines together with a PASS.

Read [the guide](../docs/check-model.md) for the format of `cube-check.toml` and for what a PASS does not prove, and see
[the example](../examples/check-model/README.md).

Codex: replace `${CLAUDE_PLUGIN_ROOT}` as described in
[references/codex.md](../skills/semantic-crosscheck/references/codex.md).
