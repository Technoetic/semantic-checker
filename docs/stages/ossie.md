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

## What becomes part of the document

A measure without a filter becomes a metric with its complete SQL. A measure with a filter does not: its filter values are
never written, and without them the metric would give another number. Nor does a `combine` or `ratio` measure (since
0.68.0), which is made of other measures. The console names such measures, and `custom_extensions` (vendor `COMMON`) lists
their columns, or their parts with the factors. In the demo this concerns all four measures, each with a filter. A
relationship is left out and named when the key of its target has several columns.

`ossie:schema` compares the document with the rules of the official schema (`core-spec/osi-schema.json`, tag
`osi-0.1.1-rc1`); a document that breaks one is not written. Only version `0.1.1` was tested, and no converter read the
file. Newer converters may refuse it: the schema of the project's main branch accepts only `0.3.0.dev0` (December 2026).

## Coverage

`ossie:coverage` independently reads back the generated YAML before it publishes the file and checks `datasets`,
`relationships`, `metrics` and the `loss_disclosure` in `custom_extensions`. Missing or changed bindings fail the stage and leave any
previous export untouched. Filter values, trusted SQL, hierarchy closure arithmetic, SHACL shapes, OWL defined classes and
gold queries are outside the OSI projection and are explicitly disclosed.
