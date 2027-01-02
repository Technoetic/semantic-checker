# Alternative selections of the decisions (`universes`)

A universe is one complete selection of the options in `[decisions.<id>]`: `[universes.<id>]` takes over the selection of
`derived_from` and changes some of it (the ASTRA form). Every stage that reads `crosscheck.toml`, except `change-audit`, `check-model`,
`measure-oracle`, `okf` and `semantic-preflight`, accepts `--universe ID`, applies the `overrides` of the selected options
and records the selection in `inputs.universe` of its result. `universes` checks the derivations and finds results that
belong to an older selection. It is offline and does not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py verify --config crosscheck.toml --universe strict --out runs/strict
python skills/semantic-crosscheck/scripts/sxc.py universes --config crosscheck.toml --out-root runs
```

- `--out-root DIR` is required: the folder that holds one output directory for each universe, named like the universe.
- `--config`, `--out` and `--quiet` work as in every stage.
- To judge one universe, give `report` the `--universe ID` and the `--out` of its stages. Since v0.68.0 `report`,
  `report-audit` and `challenge verify` accept a result of the pipeline only for the selection that it was made with, and
  one made without `--universe` only without it.

## Reading the result

- `universes:derivation` is `not_run` (`no_universes`) without a `[universes]` table. An unknown parent, a cycle or a
  decision without a selection is a configuration error (exit code 2).
- `universes:stale` lists the universes whose results are current, stale (`universe_base_changed`: the selection changed
  after the run, or a result in the folder was made without this `--universe`) or missing. It does not fail for a stale
  universe: read `stale_universes` and the NOT PROVEN lines, and run those universes again. Without the folder it is
  `not_run` (`out_root_missing`).
- A stage that takes no `--universe`, such as `semantic-preflight`, records no selection: its result always makes the
  universe of its folder stale.

The keys and the closed list of `overrides` paths are described in
[references/config.md](../../skills/semantic-crosscheck/references/config.md) under `[universes.<id>]`.
