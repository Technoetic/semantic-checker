# Check a Cube model that already exists

`check-model` answers one question: does a Cube model that you wrote say the same as your database and your own SQL?
It needs no `crosscheck.toml`, no hierarchy and no ontology. It never writes to the database and never changes the model
or the SQL files.

You need:

- a folder with the model (`.yml`, `.yaml`, `.js`; Jinja inside YAML works, Python files do not),
- PostgreSQL 17 or later and a role that may read the tables, named by `SXC_PG_DSN` (tested with 17),
- Node.js 22 or later and the Cube adapter (`sxc.py cube-install`, once),
- for the comparison: a folder with gold SQL, one `SELECT` per file with `:name` parameters, and a session that writes dates
  in the ISO style (`DateStyle`) and floating-point numbers with all their digits (`extra_float_digits` 1 or more).
  PostgreSQL does both unless somebody changed it. In another session the stage stops with exit code 3 and names the
  statement that helps, because it compares texts.

**Check only models that you trust.** The JavaScript of the model runs on your computer with your rights, as it does in
Cube: it can read your files and the database connection of this run. Let `SXC_PG_DSN` name a role that may only read.
The stage works on a copy of the `.yml`, `.yaml`, `.js` and `.jinja` files. A model that also needs an npm package or a
file outside its folder cannot be checked; `require()` of Node's own modules works.

## Three steps

```bash
sxc.py check-model --model model --structure-only              # 1. the structure, without any mapping
sxc.py check-model --model model --gold reports --init         # 2. the same, and a draft of cube-check.toml
sxc.py check-model                                             # 3. compare; reads ./cube-check.toml
```

The draft of step 2 is made from names only. A file for which every parameter has a source gets an entry that runs; the
others get `skip` with the reason and a proposal in comment lines. A parameter such as `:year`, which is no name of a
dimension, needs two things: its values in `cases`, and a `dates` or `filter` entry that gives it to Cube. Read every line:
an equal name is not an equal definition. This run ends as `NOT_RUN` (exit code 1).

## cube-check.toml

```toml
version = 1

[model]
path = "model"              # folder of the Cube model, relative to this file
gold = "reports"            # folder of the gold SQL files
null_is_zero = true         # NULL and 0 of a measure are the same value
ignore_zero_rows = true     # a row that only one side has is no difference when all its measures are 0, NULL or an empty text

[gold.01_on_hand_by_item]   # the name of the .sql file without .sql
map    = { item_id = "items.item_id", on_hand = "stock.on_hand" }
filter = { "items.item_class" = ":item_class" }

[gold.02_firm_open_by_due]
map   = { item_id = "order_lines.item_id", firm_open = "order_lines.firm_open" }
dates = { "order_lines.due_date" = [":from_date", ":to_date"] }
cases = [{ from_date = "2026-10-01", to_date = "2026-10-31" }]

[gold.03_receipt_amount_by_month]
map      = { month = "receipts.received_on.month", amount = "receipts.receipt_amount" }
dates    = { "receipts.received_on" = [":year-01-01", ":year-12-31"] }
decimals = { amount = 2 }   # the gold value is rounded to 2 decimals
cases    = [{ year = 2026 }]
```

`[model]`

| Key | Meaning | Default |
|---|---|---|
| `path`, `gold` | the two folders; `--model` and `--gold` override them | none |
| `dsn_env` | name of the environment variable with the connection string | `"SXC_PG_DSN"` |
| `timezone` | time zone of every Cube query | `"UTC"` |
| `null_is_zero`, `ignore_zero_rows` | see above; an entry can override both | `false` |
| `max_cases` | how many values of a parameter without `cases` are asked for one file, and as many again that only the gold SQL knows | `20` |
| `statement_timeout_ms`, `max_rows` | limits of one query; a result that reaches `max_rows` is an error, never a pass | `60000`, `50000` |
| `env` | names of the environment variables that the model reads; no other variable of your shell is passed on | none |

`[gold.<name of the file>]`

| Key | Meaning |
|---|---|
| `map` | gold column = `"cube.member"`, `"view.member"` or `"cube.time_dimension.month"` (`hour`, `day`, `week`, `month`, `quarter`, `year`) |
| `filter` | member = a value, a list, `":parameter"`, or `{ operator = "notEquals", values = [...] }` with an operator of Cube |
| `dates` | time dimension = `[from, to]`, both days included; a parameter may stand inside the text |
| `segments` | list of Cube segments |
| `cases` | list of parameter sets; each is one comparison |
| `key` | gold columns that identify a row; without it, the columns mapped to dimensions; a file with measures only has one row |
| `where` | an SQL condition on the columns of the gold result; a row that does not fulfil it is left out, and so is the Cube row with the same key (`max_rows` counts the rows before `where`) |
| `decimals` | column = number of decimals of the gold value: values are the same when they differ by at most half a unit of the last decimal and a millionth of that unit (the digits that a division loses); the output counts the values that are the same only in this way |
| `float_precision` | column = `"float4"` or `"float8"` (since v0.69.0; cannot be combined with `decimals` on the same column): IEEE-754 aggregate discrepancy oracle (`exact` / `bounded` / `bug`, plus `indeterminate` when `numeric_oracle.classify_aggregate_discrepancy` is called with raw group values or a condition number beyond `kappa*`); `check-model` compares aggregated cells against the default condition-1 IEEE-754 rounding envelope, keeps `NULL == NULL` equal, and discloses bounded passes in `NOT PROVEN` |
| `null_is_zero`, `ignore_zero_rows` | override for this file |
| `allow_empty` | accept a file whose gold values are all NULL or 0 |
| `skip` | a reason; the file is deliberately not compared |

Without `cases`, a file with exactly one parameter that is the whole value of one `filter` entry is compared for the
values of this dimension (of any type but `time`): those that the model has, and those that only the gold SQL knows.
PostgreSQL says which column the gold SQL compares with the parameter, and the stage reads the values of that column. So a
model that lost all rows of a class fails, although it does not know the class any more, and so does a model that reads
another table.

This needs a comparison with `=` in the gold SQL, such as `part_class = :part_class` or
`to_char(due_date, 'YYYY-MM') = :month`: a column, or an expression over one row of one table. The table can stand in a
view or a subquery. And the gold SQL must have no answer for a value that nobody has; it runs once more with a made-up one,
such as `sxc-nobody-10`, to find out. No row is no answer, and neither is a row with nothing but 0 and NULL in the mapped
measures. 0.004 counts as an answer, whatever `decimals` says, and so does a text such as `00` or an empty one (the text `0`
does not, nor does `0.00` in a measure that Cube calls a number). `model:cases` ends as `NOT_RUN`, and the values have to be
written into `cases`, when the gold SQL

- has an answer for everybody: a price list with a general price for a customer without a price of their own, or a list of
  what is missing with `NOT EXISTS`. No column that it compares with the parameter names these customers;
- uses the parameter in another way as well: `LIKE`, `>=`, `lower(:part_class)`, or as one of the values of
  `IN (SELECT old_class ... UNION SELECT :part_class)`;
- shortens or rounds the parameter first, as in `CAST(:part_no AS varchar(6))`: `P-1001-B` then finds the row of `P-1001`,
  although no row has this number;
- compares it in a type that drops or rounds a part of the values. A `date` drops the time: with `valid_on = :booked_at`,
  `2026-03-02 14:30` finds the rows of 2 March, and so does `2026-03-02 AM`. So days and moments have to be written in
  digits with a year of four, such as `2026-03-02`, `20260302` or `2026-03-02 14:30:00`, with at most six decimals of a
  second; `260302` and `infinity` need `cases`. When the values of the model are plain days, or moments at midnight only,
  nothing shows that the file answers for other moments as well, so write `cases` if it is asked with one. A `timestamp`
  drops the zone in the same way: `14:30+01:00` finds the rows of `14:30+09:00`, and nothing shows it when all moments of
  the model have the zone of the server. A parameter of the type `money`, `interval` or `time with time zone`, or of a
  domain, always needs `cases`, and so does one of the type `double precision` beside a `real` column, or the other way
  round;
- has it as a text in one place and as a number or a date in another, as in `SELECT CAST(:price AS text) ... WHERE price =
  CAST(:price AS numeric)`: write the same type in both;
- compares it with something that is no value of one row of a table any more: the result of an aggregate, a window function
  or a function such as `generate_series`, or a column of a subquery with `LIMIT`, or with `DISTINCT ON` or a window function
  that does not divide the rows by this column, or of a `WITH` query that is read twice or is `MATERIALIZED`;
- compares it inside `FILTER`, `CASE`, `coalesce` or a subquery of the `SELECT` list with a column of a `UNION` or of a
  partitioned table, or behind a `LEFT JOIN` with a value that the joined view or subquery computes;
- contains a `VALUES` list, reads a foreign table, or reads a table to which it gives other column names
  (`FROM part AS p (id, class)`) or to which a view or an SQL function anywhere in the database gives other ones;

and when the role cannot read all rows of the table, or not within `statement_timeout_ms`. A dimension with `max_rows`
values or more ends as `ERROR`: raise `max_rows` or write the values into `cases`. So does a file that fails for one of the
values, such as a share that divides by the number of rows of a class without rows: divide by `nullif(count(*), 0)`, in the
file and in the measure of the model, or write the values into `cases`.

Two things stay unseen here, and only `cases` help. A conversion that PostgreSQL makes by itself does not stand in the
plan: when an SQL function or `JOIN ... USING` turns a number with decimals into `double precision` and the file compares
its text, the stage asks for `2.50` although the file knows `2.5`. And two texts that the type takes for one value count
as one: `EUR` with and without a blank behind it in a `char(4)` column, `1.5` and `1.50` in a number.

A value in `cases` goes to the gold SQL. Cube gets it only through `filter` or `dates`: with `cases = [{ year = 2026 }]`
alone, Cube counts all years. When a file differs, the output names the parameters that Cube did not get. Write a value as
the model shows it: for a dimension `{CUBE}.opens_at::text`, Cube finds `09:30:00` and not `09:30`.

A month may be written in the gold SQL as a date, as `2026-01`, `202601` or `2026/01`, a quarter as `2026-Q1`, a week as
`2026-W05`, a year as `2026`. `date_trunc('month', due_date)` works for a column of type `date` too, whatever the time
zone of the server is. A date that is no period start needs its granularity (`cube.time_dimension.day`): without one,
Cube returns a moment on the clock of `timezone`. For a column of type `timestamptz`, write the time zone into the gold
SQL (`AT TIME ZONE`), because the server cuts the months in its own.

Text is compared exactly: `"A "` is not `"A"`. Numbers are compared as decimals without tolerance. A code such as `00` that
the gold SQL returns in a measure is a text and not the number 0, also when Cube calls the measure a number, unless the
column has `decimals`. When only the model returns it, in a measure that Cube calls a number, it still counts as 0. When the
gold SQL computes with floating-point numbers, set `decimals` or `float_precision`. Cube hides a primary key; a dimension
that is one needs `public: true` in the model before it can be mapped.

Since v0.69.0, `--init` annotates overlapping same-name or same-stem members across cubes with `# schema_ambiguity` comments
in the drafted `cube-check.toml`. During comparison, failing `gold:<file>` details also record `allocation_swaps` (equal
totals with values swapped across keys) and a closed 3-way column `attribution` (`granularity_ambiguity`,
`schema_ambiguity`, or `definition_mismatch`), without emitting row values. Optional `--sql-audit` screens the gold SQL
files offline with IntentGuard and the SQL 3VL rewrite soundness scorecard (`model:sql_audit:<file>`), and `--sarif FILE`
writes deterministic SARIF 2.1.0 findings.

## What is checked

| Check | Passes when |
|---|---|
| `model:compile` | Cube compiles a copy of the folder |
| `model:members` | PostgreSQL accepts the SQL of every public dimension, measure and segment, and of every time dimension by month (nothing is executed) |
| `model:key:<cube>` | the primary key is unique and never NULL |
| `model:join:<from>.<to>` | no row has more partners than `one_to_one`, `one_to_many` or `many_to_one` allows |
| `model:sql_audit:<file>` | with `--sql-audit` (v0.69.0): the gold SQL file has no error-level IntentGuard or SQL 3VL rewrite soundness findings (`model:sql_audit` is `not_run` when no gold files exist) |
| `gold:<file>` | the gold SQL and Cube return the same rows for every case |
| `model:values` | every mapped measure had at least one gold value other than NULL, 0 and an empty text that its `decimals` can tell from 0 |
| `model:cases` | the gold SQL showed all values that it has an answer for, for every parameter without `cases` (printed only when it did not) |
| `model:coverage` | at least one gold file was compared |
| `model:uncovered` | with `--fail-on-uncovered`, all gold files have entries and every public measure was compared |
| `model:unchanged` | the model files and the gold files were the same before and after |

A relationship that is wider than the data (`one_to_many` although every row has one partner) passes, and so do rows
without a partner.

A time dimension that PostgreSQL refuses only by month is marked in the output. Cube writes a cast behind its SQL, so an
expression that ends in `AT TIME ZONE '...'` needs brackets around it. A number needs a conversion, such as
`to_timestamp({CUBE}.epoch)`; a column of type `time` holds no day and cannot be a time dimension.

A failure names the member, the file and the line, and counts the rows:

```text
FAIL gold:01_on_hand_by_item  cases=4 failed=4 rows=873
  on_hand <- stock.on_hand (cubes/stock.yml:23): 291 of 873 rows differ, Cube is lower in all of them
  looks like: the measure leaves rows out (compare its filter and the joins of the query with the gold SQL)
  joins in this query: items.stock
  also used in this query: filter items.item_class (cubes/items.yml:33)
next: gold:01_on_hand_by_item: compare the definition of stock.on_hand with 01_on_hand_by_item.sql, then the other members that this query uses; one of the two is wrong
```

`looks like` is a hint, not a finding. It appears only when it fits at least 90 % of the differing rows and at least
three of them. Two hints need fewer rows: NULL beside 0 is named when every differing row is one, and for rows that moved
into another period, one row on each side is enough when the totals of sums or counts agree. The tool never says which
side is wrong, because it cannot know.

`joins in this query` names the joins between the cubes of the members in `map`, `filter`, `dates` and `segments`. A join
that only the SQL of a cube's member brings, such as the measure filter `{customers.region} = 'EU'`, is not named, and
without other joins the line is missing: read the SQL of the measure for it. For members of a view the line names every
join that they need. When its `join_path` is not the shortest way between the cubes, the line names the file of the view
as well.

The output (`.sxc/check-model/summary.md` for people, `result.json` for programs) holds names and counts and no row
values. The stage writes to the folder `check-model` in `--out` and nowhere else. It refuses such a folder when it did
not make it itself, or when the model, the gold SQL or the mapping lies in it.

Exit codes are 0 for a pass, 1 for a failed check or an incomplete run, 2 for invalid configuration and 3 for environment errors.

### Require coverage in CI

By default a missing mapping for a gold SQL file or a public measure left untested appears under `NOT PROVEN`.
Add `--fail-on-uncovered` to require both. The `model:uncovered` check names the files and measures and exits
with 1 if either list has entries. A file with `skip = "reason"` has an entry. Skipping it cannot supply a
comparison for a measure. The other `NOT PROVEN` lines and the checks on mapped values keep their usual meaning.

The option requires a comparison. Combining it with `--init` or `--structure-only` exits with 2. See the
[read-only workflow and its third gold report](../examples/check-model/README.md#require-coverage-in-github-actions).

## What a PASS does not prove

- **The gold SQL is the measure.** When the SQL and the model contain the same mistake, they agree.
- **Only mapped measures were compared**, with these dimensions, filters and cases. The `NOT PROVEN` lines name the
  measures, columns and files that were left out; they do not name the dimensions and joins that no comparison used. A
  measure can be right by item and wrong in a query with another cube.
- **A report with `LIMIT` cannot be compared.** The mapping has no order and no limit, so the first ten rows of a gold
  file stand against all rows of Cube. Compare the file without its `LIMIT`, or give it `skip`.
- **Only the data of this moment were compared.** A status or a location that no row has yet cannot show a wrong filter.
  The data can change between the two queries; when that happens during a failing check, the stage says `data_changed`.
- **A case without values compared nothing.** When a parameter is misspelled, both sides can agree on no rows. A
  `NOT PROVEN` line names these cases, and `summary.md` counts them.
- **The model was asked without its surroundings.** Cube 1.8.47 answers, whatever version you run. `cube.js` and
  `cube.py`, access policies and the security context are not used, and pre-aggregations are switched off: every query
  reads the source tables. A stale or wrong pre-aggregation is not found here. `COMPILE_CONTEXT` is empty here. What
  reads it ends as `ERROR`, which says nothing against the model. In the table or the SQL of a cube, in the filter of
  a measure and in a join, only this part stays unchecked. In the SQL of a dimension, a measure, a segment or a key it
  stops the whole model, and so do Jinja that reads a value in it (`{{ COMPILE_CONTEXT.securityContext.site }}`) and
  JavaScript that reads it at the top of a file. Two forms of Jinja are not recognised: a name set from it and read in
  another line ends as `FAIL`, and `{{ COMPILE_CONTEXT.site }}` or an `if` on `COMPILE_CONTEXT.securityContext` alone
  is taken as empty without a message.
- **`null_is_zero`, `ignore_zero_rows`, `decimals`, `float_precision` and `where` hide differences on purpose.** Use them
  where the business meaning says that both forms are the same, and not to make a check pass.
- Cubes of another data source, joins that do not carry the name of a cube, and hidden members are not checked by
  themselves.

A complete example is in [examples/check-model](../examples/check-model/README.md).
