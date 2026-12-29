# Report Meta-Audit (`report-audit`, v0.62.0)

`sxc.py report-audit --config crosscheck.toml --out .sxc` re-derives the report view from trusted
stage results instead of trusting the produced summary. The view (`report.json`, `report.md`,
`census/census.json`, `impact/blast_radius.json`) is untrusted data: symlinked, non-regular,
duplicate-key or non-finite inputs are refused with exit 2 and no path is echoed.

Four checks report closed finding enums with counts and at most 50 logical ids:

- `meta_audit:T1_names`: stage status/counted/required flags, displayed check ids, evidence kinds.
- `meta_audit:T2_dependencies`: missing/extra check edges, `trusted_sql` classification
  (`ext_project` blocks generated/fixture SQL misclassified as authored), assumptions, census buckets.
- `meta_audit:T3_source`: byte identity of `report.md` with an independent renderer, `config_ref`
  targets and ranges, gold/config input hashes, completeness of stage rows.
- `meta_audit:T4_numbers`: root required/status/next-safe-action, used marks, counts, staleness.

Since v0.68.0 all four checks are `not_run` (`other_universe`) when `report` ran with another `--universe` than this
stage, or only one of the two had the option. The next step names the option to use.

Since v0.67.0 a stage result records the database, source data and generated objects it belongs to
([design](design.md#what-a-result-belongs-to)). When `report` compared them with the database, the audit reads the
database again, so the DSN variable must be set. Without it the audit checks the rest and says so in a NOT PROVEN line;
when the report's own verdict rests on that comparison, all four checks are `not_run` (`database_not_contacted`).
After a change of the database between the two runs the audit reports findings: run `report` again first.

Findings: `drop_edge`, `add_edge`, `edge_flag`, `ext_drop`, `ext_add`, `ext_project`, `rename`,
`flag_mismatch`, `kind_relabel`, `source_text`, `link_target`, `range`, `drop_stage`, `used_off`,
`used_on`, `root`, `cone`, `dominator`, `count_mismatch`. Exit 1 when any finding exists.

`python tools/report_mutation_check.py` builds a deterministic offline baseline, plants 19
single-field mutations (one per family) and requires 19/19 detection with minimality.

Limits: the independent renderer covers the default report view; option-added sections
(`--epistemic-audit`, `--spec-lock`, `--blast-radius`) are outside it. Meta-Audit checks the view's
consistency with trusted results; it does not prove business truth or that stage results are correct.
