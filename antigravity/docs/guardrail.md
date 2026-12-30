# A receipt for an announced run (`guardrail`)

Since v0.61.0, `guardrail` records that the checks ran as announced. Write the commitment before the run and the receipt
after it.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py guardrail commit --config crosscheck.toml --receipt commit.json
python skills/semantic-crosscheck/scripts/sxc.py guardrail receipt --config crosscheck.toml --commit commit.json
python skills/semantic-crosscheck/scripts/sxc.py report --config crosscheck.toml --guardrail-check .sxc/guardrail/receipt.json
```

- Run build, reason, cube and verify between the first and the second line, with the same `--config` and `--out`.
- `--receipt` names the commitment file in `commit` and the receipt file in `receipt` (default:
  `guardrail/receipt.json` in the output directory). A file of another kind is never overwritten.
- `--config`, `--out`, `--quiet` and `--universe` work as in every stage.
- For a narrowed verify run, commit the same `--only` and `--gold`. `--operators` can only name the operators that
  `verify.mutation_operators` selects. `--challenge FILE` adds the SHA-256 of a challenge file to the commitment.
- Since v0.67.0 a receipt passes only for the committed run. It fails (exit 1) and names what differs when the
  configuration, the gold SQL or a file of the plugin that the pipeline uses changed after the commitment
  (`commitment_mismatch`), when no check passed
  or failed (`no_check_executed`) or a required stage has none (`stage_not_executed`), when a stage ran with other
  inputs (`stage_inputs_differ`), and when verify or reason ran another scope (`scope_differs`).
- A passing receipt says that the checks were executed. It does not say that they passed, that they are effective, or
  when the commitment was written: keep the commitment in version control before the run.

The checks themselves are described in [commands/xc-verify.md](../skills/xc-verify/SKILL.md), and `report --guardrail-check` in
[commands/xc-report.md](../skills/xc-report/SKILL.md).
