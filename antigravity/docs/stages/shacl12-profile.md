# Audit of a SHACL 1.2 declaration (`shacl12-profile`)

`shacl12-profile` (experimental) audits a strict version 1 JSON declaration of a shapes graph packaging: profiles and
their imports, the shapes each profile defines and uses, inference rules with their `sh:sourceRule` provenance and
produced-triple counts, and node-expression evaluation coverage in the status vocabulary of
[`oracle-ledger`](oracle-ledger.md) (`accepted` / `findings` / `refused` / `not_run` / `engine_failure`). The checks do not
count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py shacl12-profile --declaration declaration.json --out .sxc --quiet
```

- `--declaration FILE` is required.
- `--out DIR` names the output directory; `--quiet` prints only the summary line. The output is
  `<out>/shacl12_profile/result.json` with counts only.
- `--config` is rejected; no database connection is made.

## Reading the result

Unknown imports, import cycles, shapes used but defined nowhere, shapes defined by two profiles, and rules that produced
triples without a source rule are findings (`shacl12_profile:imports`, `shacl12_profile:shapes`,
`shacl12_profile:inference_provenance`, `shacl12_profile:node_expression_coverage`).

SHACL 1.2 Profiling and Inference Rules are W3C Working Drafts. A consistent declaration is not SHACL 1.2 conformance, and
provenance does not prove an inferred triple is true.
