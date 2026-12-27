# Constants that gold SQL repeats (`constant-sensitivity`)

`constant-sensitivity` collects the constants that `crosscheck.toml` owns (bounds of shapes, integer filter values of
measures, dates in the parameters of `[[gold.expect]]`) and looks for the same constant written into a gold SQL file. A gold
query that repeats the constant cannot follow when the configuration changes. It opens no database and does not count for
`report`.

## Running it

```text
python skills/semantic-crosscheck/scripts/sxc.py constant-sensitivity --config crosscheck.toml --cases 4
```

- `--cases N` (1 to 64, default 4) sets how many synthetic values around each constant go into the plan.
- `--config`, `--out`, `--quiet` and `--universe` work as in every stage.

## Reading the result

- `alter:hardcoded_constant:<target>` fails: the gold SQL named in `gold_ids` compares the column with the constant itself.
- `alter:sensitive:<target>` passes: no gold SQL file repeats this constant.
- `alter:inert_expectation:<gold>` marks `[[gold.expect]]` rows on such a query: they agree with the old and the new
  constant alike.
- `constant_sensitivity:plan` is `not_run` (`no_mutable_constants`) when the configuration holds no such constant.

`constant_sensitivity/plan.json` holds the plan. It is not executed: no value is changed and no query runs. The values of
the constants and the SQL text are not recorded.
