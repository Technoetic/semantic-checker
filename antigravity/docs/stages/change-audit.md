# Change audit (`change-audit`)

`change-audit` (experimental) makes three kinds of silence explicit. It runs offline, changes no other stage's
default output, and its checks do not count for `report`. Choose exactly one mode per run; a modifier flag
without its mode is an error (exit 2).

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py change-audit --shapes shapes.ttl
python skills/semantic-crosscheck/scripts/sxc.py change-audit --old model-v1.json --new model-v2.json --kind cube
python skills/semantic-crosscheck/scripts/sxc.py change-audit --conversion-loss --config crosscheck.toml
```

`--out DIR` chooses where `change_audit/result.json` is written (default `.sxc` next to the configuration, or
`./.sxc` without one) and `--quiet` prints only failures. `--config` is read only by `--conversion-loss`.

## SHACL term audit

```text
python skills/semantic-crosscheck/scripts/sxc.py change-audit --shapes shapes.ttl
```

Every IRI in the SHACL namespace (`http://www.w3.org/ns/shacl#`) that the Turtle shapes graph uses is classified
as a SHACL 1.0 Recommendation term, a SHACL 1.2 Core Working Draft term (WD 2026-12-17), or an unknown term.
Any prefix bound to the namespace counts, and so do full IRIs; terms inside string literals and comments are
not uses. A validator that does not know a term ignores it, so a constraint written with a draft or misspelled
term can pass violating data without a warning. This audit fails closed instead: unknown terms always fail, and
1.2 draft terms — including the list-valued `sh:class` / `sh:datatype` / `sh:nodeKind` union form — fail unless
`--allow-shacl12` declares that the validating engine implements them. SHACL 1.2 is a Working Draft; the audit
classifies vocabulary, not semantics, and claims no conformance.

## Version diff

```text
python skills/semantic-crosscheck/scripts/sxc.py change-audit --old model-v1.json --new model-v2.json --kind cube
```

`--kind` is `cube` (Cube model JSON, generated model or `/meta` shape), `odcs` (ODCS JSON document or this
tool's ODCS export), `shacl` (Turtle shapes graph) or `ddl` (PostgreSQL `CREATE TABLE` definitions; `ALTER
TABLE` is not interpreted, so diff the full schema). Each version is reduced to an inventory of named members
and every difference is graded from the consumer's side, following the datacontract-cli breaking-change pattern
(MIT, pattern only): a removed member, a tightened bound, a narrowed type, an added `NOT NULL` or `required`,
or a changed definition is `breaking`; an added member or a relaxed bound is `non_breaking`. A removed and an
added member with the same signature are reported as one rename, and the same leaf name under a new parent as
a move; both are breaking, and an ambiguous pairing is never guessed into a rename. For SHACL, adding a
constraint breaks producers and removing one relaxes. Breaking changes fail the stage unless `--allow-breaking`
declares the break intentional. The grade is a declaration-level judgment over the parsed inventory; it does
not prove both versions return the same values on real data.

## Conversion loss report

```text
python skills/semantic-crosscheck/scripts/sxc.py change-audit --conversion-loss --config crosscheck.toml
```

Following the LinkML loss-reporting pattern (Apache-2.0, pattern only), every offline converter — the SHACL
`shapes.ttl` generation, the ODCS export and the Ossie export — reports each declared shape, measure or
relationship it could not carry over, with its kind and reason, instead of dropping it silently. Each artifact
also gets a canonical-content SHA-256 (sorted triple set for Turtle, canonical JSON for the exports) and is
generated twice; differing hashes fail `change_audit:reproducibility`. Losses are reported and pass by default
because some are declared design (trusted SQL is never copied); `--require-no-loss` makes any loss fail. The
Cube model needs a database catalog and is not covered here.
