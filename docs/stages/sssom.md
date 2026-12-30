# Audit of SSSOM mappings (`sssom`)

`sssom` (experimental) audits a mapping set in SSSOM TSV form: mapping justification, lexical-only positive identity
overclaims, exact repeated records and distinct evidence. The checks do not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py sssom --mappings mappings.tsv --export normalized.tsv --out .sxc --quiet
```

- `--mappings FILE` is required.
- `--export FILE` writes a normalized TSV. A failed audit does not write a new export; unsupported metadata is refused
  rather than silently discarded.
- `--out DIR` names the output directory; `--quiet` prints only the summary line. The output is
  `<out>/sssom/result.json` with counts only.
- `--config` is rejected; no database connection is made.

## Reading the result

The stage preserves supported mapping-set metadata and source versions, checks resolved predicate namespaces rather than
the local spelling, and retains `predicate_modifier=Not` as negative evidence, never auto-resolving competing claims. The
legacy table-only path does not prove that unknown CURIEs resolve. The limited supported subset is not full SSSOM
conformance.

SSSOM provenance records why a mapping is believed, not that the mapping is correct; mapped terms are never dereferenced.
