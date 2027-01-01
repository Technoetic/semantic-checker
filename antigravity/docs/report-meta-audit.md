# Report Meta-Audit (`report-audit`, v0.62.0)

`report-audit` re-derives the report view from trusted
stage results instead of trusting the produced summary. The view (`report.json`, `report.md`,
`census/census.json`, `impact/blast_radius.json`) is untrusted data: symlinked, non-regular,
duplicate-key or non-finite inputs are refused with exit 2 and no path is echoed.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py report-audit --config crosscheck.toml --out .sxc
python skills/semantic-crosscheck/scripts/sxc.py report-audit --config crosscheck.toml --out .sxc --grounding
```

Run it after `report`, with the same `--config`, `--out` and `--universe`. Pass `--grounding` (since v0.69.0) to
additionally check that standalone numbers in `report.md` trace to stored stage results; `--quiet` prints only the
summary line. Exit code 1 means that there is a finding.

Four default checks report closed finding enums with counts and at most 50 logical ids (plus optional T5 under
`--grounding`):

- `meta_audit:T1_names`: stage status/counted/required flags, displayed check ids, evidence kinds.
- `meta_audit:T2_dependencies`: missing/extra check edges, `trusted_sql` classification
  (`ext_project` blocks generated/fixture SQL misclassified as authored), assumptions, census buckets.
- `meta_audit:T3_source`: byte identity of `report.md` with an independent renderer, `config_ref`
  targets and ranges, gold/config input hashes, completeness of stage rows.
- `meta_audit:T4_numbers`: root required/status/next-safe-action, used marks, counts, staleness.
- `meta_audit:T5_numeric_grounding` (`--grounding` only, since v0.69.0): checks standalone numbers in `report.md`
  prose and tables against numeric values recorded in the derived view and stored stage `result.json` files;
  emits counts and closed findings without echoing arbitrary prose.

Since v0.68.0 all four checks are `not_run` (`other_universe`) when `report` ran with another `--universe` than this
stage, or only one of the two had the option. The next step names the option to use.

Since v0.67.0 a stage result records the database, source data and generated objects it belongs to
([design](design.md#what-a-result-belongs-to)). When `report` compared them with the database, the audit reads the
database again, so the DSN variable must be set. Without it the audit checks the rest and says so in a NOT PROVEN line;
when the report's own verdict rests on that comparison, all four checks are `not_run` (`database_not_contacted`).
After a change of the database between the two runs the audit reports findings: run `report` again first.

A report that nobody touched has no finding when it was made without options, with `--require-doctor` or with
`--permitted-assumptions` (see Limits for the others). `source_text:<stage>.config` names a stage that ran with another
`crosscheck.toml` than the current file, `source_text:verify.gold` a `verify` result of other gold SQL. They are given
for the stages that `report` judges by these files: the first for `build`, `cube` and `verify`, `reason` when `report`
requires it, and `doctor` with `verify.doctor_observation = "require"` or `report --require-doctor`, the second for
`verify` alone. An older `reason` result does not count when `report` does not require it, and `report` takes an older
`doctor` or `demo` result as current, so a change of `crosscheck.toml` after them is no finding; their status, counts and
failing checks in the view are compared like those of every other stage. Since v0.68.0 the audit reads in
`report/result.json`, never in `report.json`, whether `--require-doctor` was given; without a valid file only the
setting counts.

Findings: `drop_edge`, `add_edge`, `edge_flag`, `ext_drop`, `ext_add`, `ext_project`, `rename`,
`flag_mismatch`, `kind_relabel`, `source_text`, `link_target`, `range`, `drop_stage`, `used_off`,
`used_on`, `root`, `cone`, `dominator`, `count_mismatch`.

`python tools/report_mutation_check.py` builds a deterministic offline baseline, plants 19
single-field mutations (one per family) and requires 19/19 detection with minimality.

Limits: the audit covers the default report view, `--require-doctor` and `--permitted-assumptions`. The lines and checks
that other options add are outside it, so it reports them as findings although nobody touched the report:
`source_text:report.md` after `--epistemic-audit`, `--failure-attribution`, `--spec-lock`, `--blast-radius` or
`--guardrail-check`, and after `--pair-check` or `--challenge-check` when their check does not pass, together with `root`
findings when such a check changes the verdict or the next step. Run `report` without these options before `report-audit`.
Meta-Audit checks the view's consistency with trusted results; it does not prove business truth or that stage results are
correct.
