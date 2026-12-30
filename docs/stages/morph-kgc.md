# RML materialization with Morph-KGC (`morph-kgc`)

`morph-kgc` materializes five fixed synthetic RML cases (CSV hierarchy, JSON typed literal, CSV join, and since 0.59.0
an RML 1.2 reifying map over a non-asserted base and a directional language-tagged literal) through an external
Morph-KGC 2.11.0 installation and compares the normalized N-Triples set with independently authored expectations. A pass
checks the materialization oracle wiring only, not a production mapping. The checks do not count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py morph-kgc --out .sxc --quiet
python skills/semantic-crosscheck/scripts/sxc.py morph-kgc --rdf-isomorphic --out .sxc
```

- Set `SXC_MORPH_KGC_PYTHON` to a Python that has `morph-kgc==2.11.0` installed (use a separate environment); without it
  every case is `not_run`, never a pass.
- `--rdf-isomorphic` adds a sixth synthetic case with a shared blank node. The harness checks strict N-Triples syntax,
  then compares canonical graphs with RDFC-1.0. Each successful comparison records `lexical_equal` and `graph_equal`
  independently. The graph verdict decides the check in this mode. Literal whitespace and numeric lexical forms remain
  significant. Install the pinned pyoxigraph in the interpreter that runs `sxc.py`. If it is unavailable, the requested
  check is `not_run`, even when the two line sets match.
- `--out DIR` names the output directory; `--quiet` prints only the summary line. The output is
  `<out>/morph_kgc/result.json` with counts and status flags only.
- `--config` is rejected.

The upstream RML test-case corpus (`kg-construct/rml-core`) is CC-BY-SA-4.0, so no corpus files are vendored; the cases
are synthetic.
