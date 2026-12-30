# Quoted evidence behind claims (`claims`)

`claims` checks the `[[prior_insights]]` and `[[findings]]` entries of `crosscheck.toml` (the ASTRA form): does a quoted
passage stand word for word in the pinned local source file, and does an artifact still have the SHA-256 that a claims
lock recorded? It is offline (no URL or DOI is opened) and does not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py claims --config crosscheck.toml --write-lock claims.lock.json
python skills/semantic-crosscheck/scripts/sxc.py claims --config crosscheck.toml --lock claims.lock.json
```

- `--write-lock FILE` records the present artifact hashes; `--lock FILE` compares with a file that was written this way.
- `--artifacts LABEL=PATH` (repeatable) names the local file behind an `artifact` label other than `gold:<id>`,
  `cube:model` and `verify:result`.
- `--config`, `--out`, `--quiet` and `--universe` work as in every stage.

## Reading the result

- `claims:shape` is `not_run` (`no_claims`) when nothing is configured.
- `claims:quote` fails when a quoted passage is not in its source. It is `not_run` when the source file is missing, changed
  or not named; a passage that occurs more than once needs `prefix` or `suffix` and is counted as ambiguous.
- `claims:artifact` fails when an artifact changed after the lock. Without a lock, or without the artifact, it is `not_run`.
- Entries with `status`, `edition` or `superseded_by` get further `claims:` checks of their history.

`result.json` holds ids, counts and digests, never the text of a claim. The keys are described in
[references/config.md](../../skills/semantic-crosscheck/references/config.md) under `[[prior_insights]]`. A quotation that
is found does not make the claim true.
