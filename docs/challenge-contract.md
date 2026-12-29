# Independent challenge contract (`challenge`, `signature`, v0.62.0)

`[challenge]` in `crosscheck.toml` pins a human-authored `challenge.toml` by SHA-256 (`spec`,
`sha256`). The challenge declares `allowed_assumptions`, `[[dependencies]]` (closed names,
optional version/sha256) and `[[statement.gold]]` (`id`, `key`, `columns`, optional `member_map`).

It checks the results of a run, not your data or your SQL: it notices a check that was left out (`--only`, `--gold`,
`build --hierarchy`, a removed stage), results of another configuration, an assumption you did not allow, and a tool version
you did not list. It does not look at whether the checks passed; `sxc.py report` does that.

```toml
schema_version = 1
allowed_assumptions = ["unbound_data_revision"]

[[dependencies]]
name = "cube"
version = "1.8.47"

[[statement.gold]]
id = "q03_stock"
key = ["part_id"]
columns = [
  { name = "part_id", type = "text", nullable = false },
  { name = "part_class", type = "text", nullable = false },
  { name = "on_hand", type = "numeric", nullable = false },
  { name = "consigned", type = "numeric", nullable = false },
]
```

After every change of this file, write its new SHA-256 into `[challenge] sha256`. A mistake in it stops the stage with
exit 2 and the place, for example `statement.gold[0]` for the first of these entries.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py challenge build --config crosscheck.toml --out .sxc
python skills/semantic-crosscheck/scripts/sxc.py challenge verify --config crosscheck.toml --out .sxc --catalog catalog.json
python skills/semantic-crosscheck/scripts/sxc.py signature --config crosscheck.toml --out .sxc --catalog catalog.json
```

`--catalog SNAPSHOT.json` names a snapshot of the observed result columns. `challenge build` and `challenge verify` stop
with exit 2 when there is no such file (since v0.68.0; before, they went on without it). `--config`, `--out`, `--quiet` and `--universe`
work as in every stage. Neither stage opens a database, and neither counts for `report` on its own.
Give `challenge verify` the `--universe` that the stages ran with: results of another selection fail
`challenge:sources` (`stage_universe_mismatch`).

## The challenge

Run it in this order:

1. `build`, `reason`, `cube` and `verify`;
2. `sxc.py report --permitted-assumptions LIST` (without the option `report.json` holds no active assumptions, and
   `challenge:assumptions` stays `not_run`);
3. `challenge build`, which derives the expected check ids from the configuration and writes `challenge/challenge.json` and
   `challenge/challenge.manifest.json`;
4. `challenge verify` (default), which reads the results as untrusted and writes five checks: `challenge:sources`,
   `challenge:statement` (`unknown_check_id`/`missing_check_id`, gold signatures against the catalog snapshot),
   `challenge:assumptions`, `challenge:dependencies` (`dependency_not_allowed`, `dependency_mismatch`) and
   `challenge:manifest` (`added`/`removed`/`changed`).

`challenge manifest` writes the dependency manifest again.

### Which checks have to be there

| Entry of the configuration | Expected check |
|---|---|
| `[[gold]]` | `v1:<id>` in `verify` |
| `[hierarchies.<name>]` | `closure:<name>` in `build` |
| `[[shapes]]` | `shape:<id>` in `build` |
| `[[shapes]]` with a SHACL form | also `shacl:<id>` in `reason` |
| `[[shapes]]` with `sql_violation` | no `shacl:<id>`: such a rule has no SHACL form and is checked in SQL only |
| `sql_violation` of the form `t.a > t.b` with `[verify] shacl_pairs = true` | also `shacl:pair:<id>` in `reason` |

Since v0.68.0 a part that an option left out is missing too, although its stage writes a `not_run` check for it:
`scope:v2` after `verify --only v1`, `scope:owl` after `reason --only shacl`, `closure:<name>` after `build --hierarchy`.

`challenge verify` derives this list from the configuration again. When `challenge.json` holds another list, for example
after an update of the plugin, `challenge:sources` fails with `expected_checks_changed`; read the change and run
`challenge build` again.

### In other stages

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
