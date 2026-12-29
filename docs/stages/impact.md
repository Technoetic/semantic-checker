# What a change of the configuration affects (`impact`)

`impact` compares two versions of `crosscheck.toml` entry by entry and names the stages, check ids and gold queries that
the changed entries can affect. It opens no database and does not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py impact --config old.toml --config-new crosscheck.toml
```

- `--config-new FILE` is required: the newer file; `--config` names the older one.
- `--out` and `--quiet` work as in every stage. `--universe ID` applies the options of this universe to both files; a
  NOT PROVEN line says so when the newer file does not have it.
- `report --blast-radius OLD.toml` puts the same comparison into the report.

## Reading the result

`impact:config` holds the number of changed entries, `must_rerun` and `reusable` (stages), `check_id_prefixes` and
`gold_ids`; `impact/blast_radius.json` holds the paths of the changed entries with digests, without their values.

The list says what a changed entry can reach. It is no permission to keep an old result: `report` compares fingerprints
of the whole configuration and calls every result of the old file stale. The content of gold SQL files and changes in the
database are outside this comparison.
