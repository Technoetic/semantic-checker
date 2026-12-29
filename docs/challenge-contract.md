# Independent challenge contract (`challenge`, `signature`, v0.62.0)

`[challenge]` in `crosscheck.toml` pins a human-authored `challenge.toml` by SHA-256 (`spec`,
`sha256`). The challenge declares `allowed_assumptions`, `[[dependencies]]` (closed names,
optional version/sha256) and `[[statement.gold]]` (`id`, `key`, `columns`, optional `member_map`).

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py challenge build --config crosscheck.toml --out .sxc
python skills/semantic-crosscheck/scripts/sxc.py challenge verify --config crosscheck.toml --out .sxc --catalog catalog.json
python skills/semantic-crosscheck/scripts/sxc.py signature --config crosscheck.toml --out .sxc --catalog catalog.json
```

`--catalog SNAPSHOT.json` names a snapshot of the observed result columns. `--config`, `--out`, `--quiet` and `--universe`
work as in every stage. Neither stage opens a database, and neither counts for `report` on its own.
Give `challenge verify` the `--universe` that the stages ran with: results of another selection fail
`challenge:sources` (`stage_universe_mismatch`).

## The challenge

- `challenge build` derives the expected
  check-id statement from the configuration declarations only and writes `challenge/challenge.json`
  plus `challenge/challenge.manifest.json`.
- `challenge verify` (default) reads artifacts as untrusted and emits `challenge:sources`,
  `challenge:statement` (`unknown_check_id`/`missing_check_id`, gold signatures against the
  catalog snapshot), `challenge:assumptions`, `challenge:dependencies` (`dependency_not_allowed`,
  `dependency_mismatch`) and `challenge:manifest` (`added`/`removed`/`changed`).
- `challenge manifest` re-snapshots the observed dependency manifest.
- `guardrail commit --challenge FILE` adds `challenge_sha256` to the commitment only when given.
- `verify --challenge FILE` refuses a file hash different from `[challenge] sha256` with
  exit 2 and adds `challenge:sources`/`challenge:statement`.
- `report --challenge-check FILE` attaches the five-check summary (`challenge_check`,
  `challenge:summary`).

## The signature

`signature` compares fully elaborated gold and Cube signatures (`--gold ID` limits it to one query,
`--write-lock FILE` writes the digests) with closed `diff_kind` names:
`implicit_cast`, `alias`, `default`, `type`, `nullability`, `key`, `column_order` (`explicit_cast`
is information only). A missing catalog snapshot is `not_run` + `not_proven`
(`catalog_snapshot_missing`); nothing is guessed. Default `verify`/`report` outputs are unchanged
without these options.
