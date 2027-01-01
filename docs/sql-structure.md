# PostgreSQL SQL structure diagnostic

`sql-structure` compares one SQL file with a JSON expectation that you write by hand: the table, the selected
columns, the grouping and the conditions. It reads one plain SELECT over one table and refuses everything else
with `not_run`: WITH, joins, subqueries, UNION and other set operations, table aliases and qualified columns
(`s.qty`), `SELECT *`, expressions and functions other than `sum`, `count`, `avg`, `min` and `max` of one column,
FILTER, OVER, DISTINCT, HAVING, ORDER BY, LIMIT, OR, NOT, IN, LIKE, IS NULL, comparisons whose left side is not a
column, decimal, NULL and typed literals (`DATE '2026-01-01'`), and every cast except that of a parameter to a type
without a length or precision. Accepted are output names (`AS firm_open`), the parameters `:name` and `$1`, and casts
of them. Of the five gold files of the demo only `q05_firm_window.sql` is accepted; the other four use WITH or a join.

The comparison is opt-in and offline. It parses with the actual PostgreSQL 17
parser through libpg_query and the optional pglast binding. It does not infer an
expectation from business prose, a semantic-preflight contract, a plan, Gold SQL,
or a database. An author must explicitly write and review the expectation.

## Running it

Run it only when the user names the SQL file and a separately written expectation.
Install the optional dependency, then run from the repository root:

```sh
python -m pip install -r requirements/sql-structure.txt
python skills/semantic-crosscheck/scripts/sxc.py sql-structure \
  --sql examples/sql-structure/half-open.sql \
  --expect examples/sql-structure/half-open.expect.json --out .sxc
```

An assistant neither installs the dependency on its own nor rewrites or generates
SQL to make the comparison pass. It reports only the status, fixed IDs, counts and
hashes, and does not repeat SQL, local paths, identifiers, literals or parser
exceptions in a message or to an external service. `--config` is rejected;
`--quiet` prints only the summary line.

The matching fixture exits 0. Replacing `half-open.sql` with
`inclusive-between.sql` exits 1 and fails the fixed `predicates` check. SQL
`BETWEEN` is represented separately from `>=` and `<`; it cannot pass an
expectation for a half-open period. This establishes the written operators,
not which dates or timestamps belong in the business period.

The gold file of the demo with an output name, named parameters and casts has an expectation, too:

```sh
python skills/semantic-crosscheck/scripts/sxc.py sql-structure \
  --sql demo/gold/q05_firm_window.sql \
  --expect examples/sql-structure/q05-firm-window.expect.json --out .sxc
```

The exact optional pin is `pglast==7.22`, using PostgreSQL 17.7 locally. Runtime
requires both that pglast version and PostgreSQL parser major 17. Missing,
unloadable or incompatible bindings return `not_run`, with CLI exit 3, and the
`next:` line holds the command that installs the pin; there is no fallback
parser or automatic installation. The core dependency set remains unchanged. [Upstream v7 documentation](https://pglast.readthedocs.io/en/v7/development.html#version-7)
identifies its PostgreSQL 17 target, and [PyPI 7.22 files](https://pypi.org/project/pglast/7.22/#files)
include Windows wheels for Python 3.11, 3.12 and 3.13, including win_amd64.
Wheel availability does not establish that every platform has been tested here.
The pglast binding is GPL-3.0-or-later, distinct from libpg_query's BSD license
and its PostgreSQL-licensed parser sources; it is externally installed and is
not bundled in this project. See [the binding source](https://github.com/lelit/pglast/tree/v7.22)
and [libpg_query's licenses](https://github.com/pganalyze/libpg_query#license).

## Expectation version 1

All five top-level fields are required; unknown fields are rejected:

```json
{
  "version": 1,
  "relation": {"schema": "sxc_demo", "name": "sales_order"},
  "select": [{"column": "part_id"}, {"aggregate": "sum", "column": "qty"}],
  "group_by": ["part_id"],
  "where": [
    {"column": "ordered_at", "op": ">=", "value": {"parameter": 1}},
    {"column": "ordered_at", "op": "<", "value": {"parameter": 2}}
  ]
}
```

`relation.schema` is optional. An omitted schema matches only an unqualified
relation in the SQL; this diagnostic does not resolve a search path. Identifier
strings match the names produced by PostgreSQL's parser, including quoted case,
and are limited to 63 UTF-8 bytes. Column references must be unqualified.

`select` is nonempty and ordered. Each item is a direct `column`, optionally
with `aggregate` equal to `sum`, `count`, `avg`, `min` or `max`. Only `count`
admits `column: "*"`. These are syntactic function-call names; database aggregate
resolution, function shadowing and numeric behavior remain unproven.

An item can have `as`, the name of the column in the answer: `{"aggregate": "sum", "column": "qty_open", "as":
"firm_open"}`. Without AS in the SQL, PostgreSQL takes the name of the column or of the function (`sum`), and that
name counts. An item without `as` accepts every name; when the SQL gives such a column another name with AS, a
`NOT PROVEN` line lists its position.

`group_by` is an explicit list of direct column names; `[]` expects no grouping. A name in GROUP BY that is also the
output name of something else is refused, because only the catalog tells which of the two PostgreSQL takes.
Grouping order and AND-conjunction order are ignored, while multiplicity is
preserved. Projection order remains significant. Duplicate predicates are not
silently removed.

`where` is an explicit conjunction; `[]` expects no filter. A scalar comparison
uses `column`, `op` and `value`. Operators are `=`, `<>`, `<`, `<=`, `>` and `>=`.
The value is exactly one of `{"parameter": 1}` (for `$1`; positive parameter number,
at most 65535), `{"parameter": "date_from"}` (for `:date_from`) or `{"literal": "synthetic-value"}`. A number never
matches a name, and SQL with both `$1` and `:name` is refused. When the SQL casts a parameter, the expectation says so:
`{"parameter": "date_from", "cast": "date"}` matches `CAST(:date_from AS date)` and `:date_from::date`. The spellings of
one type are equal (`timestamptz` and `timestamp with time zone`). If only the casts differ, `predicates` fails with
`reason=cast_mismatch`: a cast to `date` cuts off the time and can move the end of a period. Literals may be strings
(at most 4096 UTF-8 bytes), booleans or signed 32-bit integers. Types are compared
exactly: Boolean true does not match integer 1. SQL strings are compared locally
but are never copied to results. Decimal, floating-point and NULL literals are
outside this version's subset.

An inclusive range is explicit:

```json
{"column": "ordered_at", "op": "between", "lower": {"parameter": 1}, "upper": {"parameter": 2}}
```

## Fail-closed subset and result boundaries

Only one SELECT over one ordinary relation is admitted, with direct selected
columns or the supported simple calls, direct grouping, and supported predicates.
All other syntax, also what the first paragraph does not name (grouping positions
and sets, ONLY, date and time-zone expressions), returns `not_run` with reason
`unsupported_or_invalid_sql`. The entire AST is
admitted before any of the four structural checks can pass. There is no regex
recognition or SQLGlot substitute; PostgreSQL's own scanner finds the `:name`
parameters, so a colon in a string or comment is none. Syntax errors use the same sanitized reason.

A missing top-level expectation field returns `not_run` and
`needs_clarification`. Unknown fields, invalid types, duplicate JSON keys,
nonfinite numbers and over-budget inputs are input errors (exit 2). A supported
structural mismatch returns `fail` (exit 1). Unsupported or incomplete input
returns exit 1. A successful structural comparison exits 0 and still includes
the unproven business, runtime, catalog, type and parameter-value limitations.
Passing this command does not establish semantic equivalence or business
correctness, nor contribute operational report authority.

The command performs no SQL execution or generation, database connection, network
request or model call. Explicit files alone are captured, using the preflight
guarded file reader: regular single-link files, checked ancestors, bounded reads
and unchanged identity/bytes before publishing. SQL is limited to 64 KiB;
expectation capture is limited to 256 KiB. Strict JSON decoding has depth 16,
parser AST decoding depth 24, both with a node budget of 10000. These are ordinary local-change and resource
guards, not an OS sandbox or a defense against hostile ancestor replacement races
or a compromised native parser.

Results go to `<out>/sql_structure/result.json`, defaulting to `.sxc` next to
the SQL input. Results contain fixed check/reason IDs, hashes and fixed explanatory
text, with provenance and runtime bindings `not_applicable`. SQL text, identifiers,
literal values, input paths and parser exception messages are suppressed (a column
of the answer is named by its position),
including when `SXC_DEBUG=1`; the console names the result file and, when the command
stops, the option to correct. Hashes bind captured bytes; they are neither encryption
nor authentication. Input aliases of output files and link/reparse paths are
rejected before cleanup, and inputs are checked again before writing. As with
preflight, an unsafe capture cannot authorize deleting a pre-existing output;
do not treat an old file as the result of a command that exited on unsafe input.

## Static SQL Intent and 3VL Rewrite Soundness Audit (`--audit`, since v0.69.0)

Pass `--audit` to run the offline pure-Python static SQL intent audit (`sql_structure:intent_guard`) and 3-valued logic
rewrite soundness scorecard (`sql_structure:rewrite_3vl`) without needing `--expect` or `pglast`:

```sh
python skills/semantic-crosscheck/scripts/sxc.py sql-structure \
  --sql query.sql --audit --schema schema.sql --sarif findings.sarif --out .sxc
```

- `--schema FILE` (optional, with `--audit`): PostgreSQL DDL supplying `PRIMARY KEY`, `UNIQUE` and `NOT NULL` metadata.
  Uninterpreted `ALTER TABLE` statements fail closed (`uninterpreted_alter`) so superkey and `NOT NULL` assumptions are
  never overstated; malformed DDL returns `not_run` (`unparseable_schema`).
- `--sarif FILE` (optional, with `--audit`): writes deterministic SARIF 2.1.0 findings atomically (closed rule IDs,
  line numbers, severity, and fixed rule messages; never raw SQL literals, identifiers, input filenames or row values,
  and never traversing symlinks/junctions or aliasing inputs or stage outputs).
- `sql_structure:intent_guard` checks CTE bodies and bottom-up CTE superkey propagation, join fan-out against non-unique
  or unkeyed right relations, outer-join collapse from `WHERE` filters on the nullable side, recursive CTE boundaries
  (`partial_recursive_cte`), and temporal hazards (`BETWEEN` date bounds on timestamp columns, timezone-naive
  `date_trunc`/`::date` on `timestamptz`, and inclusive `<=` date bounds on timestamps). Any IntentGuard finding fails
  `sql_structure:intent_guard`; multi-statement SQL, non-`SELECT` queries, and unparseable SQL/DDL return `not_run`
  (`undecided = true`).
- `sql_structure:rewrite_3vl` screens seven SQL 3VL rewrite soundness rules (01–07): `rule01_not_in_nullable`
  (`NOT IN` over nullable/unguarded subquery, `error`), `rule02_count_nullable` (`COUNT(col)` on nullable column,
  `warning`), `rule03_outer_join_nullable_flip` (`NOT NULL` base column becoming nullable after outer join, `warning`),
  `rule04_neq_drops_null` (`<>`/`!=` dropping NULL rows, `warning`), `rule05_rollup_having_null`
  (`ROLLUP`/`CUBE`/`GROUPING SETS` with `HAVING` or `IS NULL` without `GROUPING()`, `error`),
  `rule06_avg_nullable_semantics` (`AVG(col)` excluding NULLs, `note`), and `rule07_nullable_join_key` (equi-join on a
  nullable column, `warning`). `sql_structure:rewrite_3vl` (and `check-model`'s `model:sql_audit:<file>`) fails on
  `error`-level findings and records warnings/notes in check details and SARIF.

## Tests

```sh
python -m unittest discover -s tests -p "test_sql_structure*.py" -v
```

The actual AST tests run with the optional pinned dependency and otherwise skip.
Environment and input-safety tests still run without it. The fixtures use synthetic
table/column names and do not require a PostgreSQL server. Core test discovery
does not install or require pglast.
