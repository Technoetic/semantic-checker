# Export as an Apache Ossie model (`ossie`)

`ossie` exports the configured entities, relationships and measures as a deterministic Apache Ossie (incubating) / Open
Semantic Interchange (OSI) `0.1.1` YAML document (metadata only: no row values, filter values, credentials or trusted SQL
text) and records `ossie:export` with the export SHA-256. The export is a derived metadata view; `crosscheck.toml` stays
authoritative. The checks do not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py ossie --config crosscheck.toml --export model.ossie.yaml --out .sxc --quiet
```

- `--export FILE` is required and must not name the configuration (`--config`, default `./crosscheck.toml`) or a file that
  a stage writes.
- `--require-full-coverage` fails whenever partial or omitted declarations exist.
- `--universe ID` exports one configured `[universes.<id>]` selection.
- `--out DIR` names the output directory; `--quiet` prints only the summary line. The output is
  `<out>/ossie/result.json` with counts, structural ids and digests.

## Coverage

`ossie:coverage` independently reads back the generated YAML before it publishes the file and checks `datasets`,
`relationships`, `metrics` and the explicit `loss_disclosure`. Missing or changed bindings fail the stage and leave any
previous export untouched. Filter values, trusted SQL, hierarchy closure arithmetic, SHACL shapes, OWL defined classes and
gold queries are outside the OSI projection and are explicitly disclosed.
