# Export as an ODCS data contract (`odcs`)

`odcs` exports the configured entities, measures and numeric shape bounds as a deterministic Open Data Contract Standard
(ODCS) v3.2.0 YAML document (metadata only: no row values, no credentials, no trusted SQL text) and records
`odcs:export` with the export SHA-256. The export is a derived view; `crosscheck.toml` stays authoritative. The checks do
not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py odcs --config crosscheck.toml --export datacontract.yaml --out .sxc --quiet
```

- `--export FILE` is required and must not name the configuration (`--config`, default `./crosscheck.toml`).
- When datacontract-cli 1.3.0 is available (`SXC_DATACONTRACT` or `datacontract` on PATH) the stage also lints the
  export (`odcs:datacontract_lint`); without it the lint check is `not_run`, never a pass. The lint validates the export
  document only, not the data behind it.
- `--require-full-coverage` also fails on declarations that the export holds in part or not at all. The demo deliberately
  exercises that stricter failure.
- `--universe ID` exports one configured `[universes.<id>]` selection.
- `--out DIR` names the output directory; `--quiet` prints only the summary line. The output is
  `<out>/odcs/result.json` with counts, structural ids and digests.

## Coverage

`odcs:coverage` reads back the generated schema before it publishes the file. The YAML 1.2 document uses a JSON flow
collection for `schema`. One physical column may have multiple `sxcMeasures` bindings in `customProperties` and multiple
numeric rules in `quality`. A generated check retains its severity. Inspect `complete` for the supported projection and
`full_coverage` for the absence of known omissions; retained measure ids are listed apart from partial definitions and
unsupported rules. Missing or changed bindings fail the stage and leave the previous export in place. Filter values,
reference checks and trusted SQL remain outside the supported projection.
