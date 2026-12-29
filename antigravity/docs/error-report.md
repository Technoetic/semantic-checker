# A numeric error report (`error-report`)

Since v0.61.0, `error-report` compares pairs of numbers from a file, offline and without a configuration: the worst
difference between `expected` and `actual` against the differences that repeating the same calculation shows anyway.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py error-report --spec examples/error-report/errors.json
```

`--spec FILE` is required, and `--config` is rejected. `--out DIR` names the output directory (default: `.sxc` in the
working directory); `--quiet` prints only the summary line. The [example file](../examples/error-report/errors.json):

```json
{
  "version": 1,
  "pairs": [
    {"key": "on_hand/PLANT-1", "expected": 120.0, "actual": 120.0},
    {"key": "on_hand/PLANT-2", "expected": 75.5, "actual": 75.5002},
    {"key": "open_orders/PLANT-1", "expected": 42.0, "actual": 41.9999}
  ],
  "self_drift": [0.0, 0.0001, 0.0003]
}
```

- Every pair needs `key`, a text that no other pair has (here the measure and its group), and the finite numbers
  `expected` and `actual`.
- `self_drift` is optional: the differences between repeated runs of the same calculation, each 0 or more. Without it
  the verdict is `undetermined_no_baseline` and the stage does not pass.
- `within_self_drift` passes. `exceeds_self_drift` fails: the 99.5th percentile of the differences is larger than the
  one of `self_drift`. Since v0.67.0 the numbers are compared exactly as the file writes them, not rounded.
- An input that breaks a rule ends in `error` with `invalid_input`. Since v0.67.0 the line names the place, such as
  `[pairs[1].key]` for the second pair, and the rule; no value of the file is printed.
