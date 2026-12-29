# Audit of recorded oracle runs (`oracle-ledger`)

`oracle-ledger` audits a strict version 1 JSON ledger of external oracle runs. Each run records the oracle name, its
pinned version, the command argv, and the attempt chain (status, duration, exit code, quality-gate verdict, reason). The
checks do not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py oracle-ledger --ledger ledger.json --out .sxc --quiet
```

- `--ledger FILE` is required.
- `--out DIR` names the output directory; `--quiet` prints only the summary line. The output is
  `<out>/oracle_ledger/result.json` with counts only.
- `--config` is rejected; no database connection is made.

## Reading the result

The final status is derived, never declared: `accepted`, `findings`, `refused`, `not_run`, or `engine_failure`. A failed
quality gate demotes an `accepted` attempt to `findings`, and `engine_failure` is reported by its own check
(`oracle_ledger:engine_failures`, beside `oracle_ledger:schema` and `oracle_ledger:verdict`) so that an engine outage is
never read as a verdict on the input.

A ledger entry proves a run was recorded with its gate verdict, not that the oracle answer was correct.
`doctor --maturity` writes the maturity of all stages (`stable` / `beta` / `experimental`) into `doctor/result.json`.
