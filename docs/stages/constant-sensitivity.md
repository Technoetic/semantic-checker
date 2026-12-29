# Constants that gold SQL repeats (`constant-sensitivity`)

`constant-sensitivity` collects the constants that `crosscheck.toml` owns and looks for the same constant written into a gold
SQL file. The constants are the bounds of shapes, the integers in `filter` of a measure, the dates in the parameters of
`[[gold.expect]]` and, since 0.68.0, the integers in `filter_not`, the numbers and days of `filter_range`, the factors in
`terms` and the `scale` of a ratio. A gold query that was written independently does repeat it, so this is a note and no
failure; but such a query does not follow when the configuration changes: change both. It opens no database and does not
count for `report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py constant-sensitivity --config crosscheck.toml --cases 4
```

- `--cases N` (1 to 64, default 4) sets how many synthetic values around each constant go into the plan.
- `--config`, `--out`, `--quiet` and `--universe` work as in every stage.

## Reading the result

- `alter:in_gold:<target>` passes and names the gold queries in `gold_ids`: they compare a column of the same name with the
  same value, or write the same date. The table of the column is not compared. No column names a factor or a scale: there it is a query that reads the measure and writes the
  same number anywhere.
- `constant_sensitivity:plan` passes when at least one constant was found in gold SQL. It is `not_run` when there was nothing
  to look at: `no_constant_in_gold` (no gold query writes such a constant) or `no_mutable_constants` (the configuration holds
  none).
- NOT PROVEN lines name the constants that were found and those that no gold query compares with its column.

No check of this stage fails. Up to 0.67.0 a gold query with such a constant failed as `alter:hardcoded_constant:<target>`.

`constant_sensitivity/plan.json` holds the plan. It is not executed: no value is changed and no query runs. The values of
the constants and the SQL text are not recorded. Whether gold SQL and Cube agree is checked by `verify`.
