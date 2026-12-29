# Decisions and rejected options (`decisions`)

`decisions` checks the `[decisions.<id>]` tables of `crosscheck.toml` (the ASTRA form): which options were open, which one
an entry selected with `decision = "<id>.<option>"`, and why an option was `excluded`. It is offline and does not count
for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py decisions --config crosscheck.toml --decisions-md decisions.md
```

- `--decisions-md FILE` writes the decision log for people, with the rationale and the reasons for excluding an option.
  Only this file holds those texts.
- `--config`, `--out`, `--quiet` and `--universe` work as in every stage.

## Reading the result

- `decisions:options` fails when a decision has no option left to select. Without a `[decisions]` table it is `not_run`
  (`no_decisions`).
- `decisions:selected` counts the entries that select an option. An entry that selects an unknown or excluded option is
  refused when the configuration is read (exit code 2), whichever stage reads it.
- `decisions:covered` never fails; it counts the decisions that no entry refers to, and a NOT PROVEN line repeats the number.
- `decisions:digest` records SHA-256 digests of the tables and of the reasons. `result.json` holds ids, counts and digests
  only.

The keys are described in [references/config.md](../../skills/semantic-crosscheck/references/config.md) under
`[decisions.<id>]`. A complete table does not show that the decisions were right.
