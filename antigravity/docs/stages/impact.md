# What a change of the configuration affects (`impact`)

`impact` compares two versions of `crosscheck.toml`. It names the stages whose results `report` no longer accepts, and the
check ids and gold queries that the changed entries can concern. It finds no mistake in either file, opens no database and
does not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py impact --config old.toml --config-new crosscheck.toml
```

- `--config-new FILE` is required: the newer file; `--config` names the older one.
- `--out` and `--quiet` work as in every stage. `--universe ID` applies the options of this universe to both files; a
  NOT PROVEN line says so when the newer file does not have it.
- `report --blast-radius OLD.toml` puts the same comparison into the report.
- A mistake in the file of `--config-new` or `--blast-radius` stops the stage with exit 2. Since 0.68.0 the message and `next:`
  name the option, the file and the key, for example `--config-new new.toml [measures.on_hand]: unknown configuration key
  colour`. They repeat no value of that file and no name that is not allowed there, for example an address with a password;
  `doctor --config new.toml` prints the whole text.

## Reading the result

`impact:config` holds the number of changed entries, `must_rerun` and `reusable` (stages), `check_id_prefixes` and
`gold_ids`; `impact/blast_radius.json` holds the paths of the changed entries with digests, without their values. The console
names the results that still count (`NOTE`) and the commands to run (`next:`).

Since 0.68.0 `must_rerun` follows the rule by which `report` calls a result stale:

| What differs | Stages to run again |
|---|---|
| the configuration file, also when only a comment changed | all that the new configuration requires |
| only the text of a gold SQL file, or of the file in `[verify.gold_lineage] ddl` | `verify` |
| only the text of the file in `[source] data_revision_sql_file` | `build`, `reason`, `cube` and `verify` |
| only the contract or the plan of `[semantic_preflight]` | `semantic-preflight` |

The check ids come from a fixed list and are those that a changed measure, entity, hierarchy, rule, ontology or gold entry can
concern; no check was run. Since 0.68.0 `gold_ids` also holds the gold queries whose `cube_query` or `map` reads a changed measure (or
one made of it), entity (also one that a measure looks up) or hierarchy, with `v1:<id>` and `v2:<id>:` in
`check_id_prefixes`; before, it held only changed `[[gold]]` entries. A change of `[source]`, `[cube]` or `[verify]` can
concern every check, and `gold_ids` stays empty for it. The stages follow from the two configurations and the files they name. When both name the same gold file, a change of its text does not show here.
Whether the data, the database or the plugin changed too, and whether the earlier results passed, only `report` says.
