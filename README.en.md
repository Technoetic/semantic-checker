# Semantic Checker

[한국어](README.md) | English

Checks that your SQL reports and your Cube model give the same answer for the same metric, on your real data.

[![Release](https://img.shields.io/badge/Release-v0.68.0-0D9488?style=flat)](docs/releases/v0.68.0.md)
[![CI](https://img.shields.io/github/actions/workflow/status/Technoetic/semantic-checker/tests.yml?branch=main&style=flat&label=CI&logo=github)](https://github.com/Technoetic/semantic-checker/actions/workflows/tests.yml)
[![MIT](https://img.shields.io/badge/License-MIT-8B5CF6?style=flat)](LICENSE)

<!-- md-viz:start:hero -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/en/semantic-crosscheck-hero-dark.svg">
  <img src="docs/images/en/semantic-crosscheck-hero.svg" width="640" alt="Demo data with planted mistakes, and what the checks say about them. 2 missing parts and 1 cycle fail the SQL checks, and SHACL finds the same missing parts. 2 negative stock rows give a warning. 1 raw material with a child is a contradiction for the OWL reasoner. 3 spellings of a location count as one place in Cube and in gold SQL. The report ends with FAIL, exit code 1">
</picture>
<!-- md-viz:end:hero -->

<sub>Made-up data with mistakes planted on purpose, and what the checks said about them.</sub>

Cube is a semantic layer: metrics, joins and filters are defined in one place, so that every question is answered by the same rules. The other side of the comparison is SQL that a person wrote separately. This page calls it **gold SQL**.

<a id="semantic-crosscheck"></a>
## Where it fits and where it does not

**It fits**

- when you want to know whether the numbers of a Cube model that you already use agree with your report SQL
- when you want to write metrics and data rules into one configuration file and compare the answers of several engines, also for data with parents and children, such as a bill of materials
- when people, coding agents or CI need the result as check names, counts and exit codes

**It does not fit**

- when your data is in a database other than PostgreSQL
- when you want to check dbt models, a semantic layer other than Cube, or an ontology that you wrote yourself (OWL or SHACL files). It does not read these.
- when you need proof that a calculation follows your business rule. If the SQL and the model share a mistake, they agree.

How it differs from tools such as dbt tests or Soda, and when a simpler way is enough, stands [here](docs/concepts.md#data-tests) (in Korean).

## Install and first command

The project is now **Semantic Checker**. The plugin ID `semantic-crosscheck` and the `/xc-*` commands stay the same.

Type these two lines into Claude Code, one after the other, then restart Claude Code.

```text
/plugin marketplace add Technoetic/semantic-checker
/plugin install semantic-crosscheck@semantic-crosscheck
```

Then type `/semantic-crosscheck:xc-doctor`. It checks what is still missing and runs without a configuration file. `FAIL` means that Python, the connection or PostgreSQL is not ready, and the last line, `next:`, tells you what to do. Java and Cube, which only some stages need, can be missing beside a `PASS`: a line `NOT PROVEN … is not ready` then says how to install them. With `--require core,reason,cube` they lead to `FAIL` too.

**Codex**

```text
codex plugin marketplace add Technoetic/semantic-checker --ref v0.68.0
codex plugin add semantic-crosscheck@semantic-crosscheck-local
```

**Antigravity CLI**

```text
agy plugin install https://github.com/Technoetic/semantic-checker/tree/v0.68.0/antigravity
```

The two lines for Claude Code follow the main branch. To stay on one release, clone its tag and add the local folder as the marketplace. How to update and remove the plugin is described on the [installation page](docs/install.md) (in Korean; the commands stand in code blocks).

## Two ways to begin

Run the commands below in a clone of the repository (`git clone https://github.com/Technoetic/semantic-checker`). In the plugin, use `/semantic-crosscheck:xc-check-model` with the same options instead of `python …/sxc.py check-model`, and `/semantic-crosscheck:xc-install` instead of `cube-install`.

### You already have a Cube model

`check-model` runs your model and your gold SQL against the same database and compares the values. It changes neither the database nor the model. The JavaScript of the model runs on your computer, so check only models that you trust.

You need Python and Node.js first; the versions stand under [Requirements](#requirements). Then prepare three things.

1. The folder of the model and a folder with gold SQL: one `SELECT` per file, with values that change written as names, such as `:year`.
2. A database role that can only read. Put the connection string into the environment variable `SXC_PG_DSN` and the password into `PGPASSWORD`.
3. Cube itself. `cube-install` installs it once and takes about 355 MB.

```bash
python -m pip install -r requirements/core.txt
python skills/semantic-crosscheck/scripts/sxc.py cube-install
export SXC_PG_DSN=postgresql://reader@localhost:5432/mydb      # PowerShell: $env:SXC_PG_DSN = "..."
python skills/semantic-crosscheck/scripts/sxc.py check-model --model model --gold reports --init
python skills/semantic-crosscheck/scripts/sxc.py check-model
```

Replace `model` and `reports` with your folders. `--init` drafts `cube-check.toml`. It ends as `NOT_RUN`, because nothing has been compared yet. The draft is made from names only, so read every line of it. An entry with `skip` is not compared: read the reason, fill in what is missing, and delete that line. The last command compares.

`cube-check.toml` connects the columns of the SQL with the measures and dimensions of the model. This is the file of the [example](examples/check-model/README.md) in the repository:

```toml
version = 1

[model]
path = "model"
gold = "reports"
null_is_zero = true         # a part without stock: the SQL says 0, Cube says NULL

# :part_class is the whole value of a filter: its values come from the model and from the gold SQL
[gold.01_on_hand_by_part]
map = { part_id = "part_overview.part_id", on_hand = "part_overview.on_hand" }
filter = { "part_overview.part_class" = ":part_class" }

[gold.02_firm_open_by_month]
map = { month = "orders.due_date.month", firm_open = "orders.firm_open", parts = "orders.ordered_parts" }
dates = { "orders.due_date" = [":year-01-01", ":year-12-31"] }
cases = [{ year = 2026 }]
```

If somebody changes the filter of the stock measure in this example from `IN ('MAIN', 'SUB')` to `IN ('MAIN')`, the result looks like this. The `NOT PROVEN` lines, which name what could not be checked, are left out here.

```text
[sxc check-model] FAIL  checks: 11 pass, 1 fail, 0 error, 0 not_run  -> .../examples/check-model/.sxc/check-model/result.json
FAIL gold:01_on_hand_by_part  cases=4 failed=4 rows=2000
  on_hand <- part_overview.on_hand -> stock.on_hand (parts.yml:45): 425 of 2000 rows differ, Cube is lower in all of them
  looks like: the measure leaves rows out (compare its filter and the joins of the query with the gold SQL)
  joins in this query: parts.stock
  also used in this query: filter part_overview.part_class (parts.yml:20)
next: gold:01_on_hand_by_part: compare the definition of part_overview.on_hand with 01_on_hand_by_part.sql, then the other members that this query uses; one of the two is wrong
```

| What you see | What it means |
|---|---|
| first line | 1 of 12 checks failed. The exit code is 1. |
| `on_hand <- … (parts.yml:45)` | The column with different values, the measure behind it, and the file and line where the measure is defined. |
| `looks like` | A guess from the shape of the difference, not a confirmed cause. |
| `next` | Where to look next. A person decides whether the SQL or the model is wrong. |

The other settings of the file and the list of checks stand in [check-model](docs/check-model.md). To run the example yourself, do step 1 below and the `demo` command, then `check-model --config examples/check-model/cube-check.toml`.

### You start from scratch

You write one configuration file, `crosscheck.toml`, with tables, metrics, data rules and, if your data has them, parent-child relations. Gold SQL is written separately. The tool makes a Cube model and the other sides of the comparison from the configuration and compares them with each other. The generated Cube model exists to be compared: it has few joins and descriptions and does not replace the model that you use for reports.

Try it with the made-up bill of materials in the repository.

**1. Prepare packages, a database that you can throw away, two roles and Cube.** `demo` loads the tables anew at every run. The roles need psql. A superuser is the simplest way to create them; another role needs the rights that the first lines of [this file](docs/setup-roles.sql) name. Add `-h` and `-p` for your server.

```bash
git clone https://github.com/Technoetic/semantic-checker
cd semantic-checker
python -m venv .venv
. .venv/bin/activate              # Windows: .venv\Scripts\activate
python -m pip install -r requirements/reason.txt

createdb -U postgres sxc_demo_db
psql -U postgres -d sxc_demo_db -v loader_role=sxc_loader -v check_role=sxc_check -v source_schema=sxc_demo -v output_schema=sxc_out -f docs/setup-roles.sql

export SXC_PG_OWNER_DSN=postgresql://sxc_loader@localhost:5432/sxc_demo_db
export SXC_PG_DSN=postgresql://sxc_check@localhost:5432/sxc_demo_db
python skills/semantic-crosscheck/scripts/sxc.py cube-install
```

With password authentication, set the passwords in psql with `\password sxc_loader` and `\password sxc_check`, so that they stand in no file and no shell history, and give the password in `PGPASSWORD`. Put Java on `PATH` or name it in `SXC_JAVA`.

**2. Run the seven commands in this order.**

```bash
python skills/semantic-crosscheck/scripts/sxc.py demo --config demo/crosscheck.toml --variant clean
python skills/semantic-crosscheck/scripts/sxc.py doctor --config demo/crosscheck.toml --require core,reason,cube
python skills/semantic-crosscheck/scripts/sxc.py build --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py reason --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py cube --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py verify --config demo/crosscheck.toml
python skills/semantic-crosscheck/scripts/sxc.py report --config demo/crosscheck.toml
```

All seven end with exit code 0. Together they take about a minute (56 seconds on a GitHub Linux runner with 4 virtual cores). The last one, `report`, gives the verdict. It does not pass when a check that is needed did not run or a result is out of date.

<!-- md-viz:start:stages -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/en/demo-stage-checks-dark.svg">
  <img src="docs/images/en/demo-stage-checks.svg" width="640" alt="Clean demo: 48 of 105 checks belong to verify. Checks that passed. In brackets: NOT PROVEN lines (23 in all). demo: 5; doctor: 21 (1 not proven); build: 8 (2 not proven); reason: 10 (6 not proven); cube: 7 (3 not proven); verify: 48 (10 not proven); report: 6 (1 not proven)">
</picture>
<!-- md-viz:end:stages -->

<sub>The numbers in brackets count the `NOT PROVEN` lines.</sub>

With `--variant dirty` the same commands find the mistakes that the demo data then has. To write a configuration for your own tables, start with the [configuration reference](skills/semantic-crosscheck/references/config.md) and the [pitfalls](skills/semantic-crosscheck/references/pitfalls.md).

## The four layers

When you start from scratch, one configuration file gives four layers.

- **PostgreSQL**: a table with every ancestor and descendant of a relation (the closure), and views that show the rows that break a rule
- **SHACL**: a standard language for data rules. The same rules are checked once more by another engine.
- **OWL**: a language for concepts and classes. It derives new relations from the ones that are written down.
- **Cube**: the model with metrics and joins

<!-- md-viz:start:layers -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/en/crosscheck-layers-dark.svg">
  <img src="docs/images/en/crosscheck-layers.svg" width="640" alt="One configuration gives four layers, which are compared with each other and with gold SQL. Source DB, crosscheck.toml, gold SQL → Four layers, generated and compared: PG 17+, SHACL, OWL, Cube → report">
</picture>
<!-- md-viz:end:layers -->

**If the generated layers agree, that does not show that the configuration is right.** All four come from the same configuration. A mistake in it shows only in a comparison with something that a person wrote separately: the gold SQL, or expected rows copied from the specification.

## What is compared

| Check | What it does |
|---|---|
| **V1** | Do gold SQL and Cube return the same rows and values? |
| **V2** | The same comparison again with parameter values of every kind. |
| **V3** | Are totals, group sums and questions about two measures at once right too? The closure is calculated again in Python and compared. |
| **V4** | The checks run again on models that were broken on purpose (mutants). V4 fails when no check notices a change that makes an answer different. |
| **V5** | Do the relations and classes that the ontology derives agree with SQL? |

`verify` runs V1 to V4, `reason` runs V5. Data rules, repeated keys and privileges are checked too.

## Limits to know

1. **A pass does not prove that your business rule is right.** It means that the comparison found no difference. What could not be checked stands in the `NOT PROVEN` lines; read them too.
2. **A pass belongs to the data at that time.** When source rows change afterwards, `report` no longer counts the pass. Then run the stages again from `build`.
3. **There are limits of size.** The check that calculates the closure again takes up to 1,000,000 relations, 200,000 items and 2,000,000 pairs. The configuration can change these limits, and `doctor` (relations and items) and `build` (all of them) say in advance when a hierarchy is above one. Cube answers at most 50,000 rows per query. Above a limit the result is `not_run` or an error, not a pass. Three complete runs with a made-up bill of materials of 105,000 lines took 5 to 8 minutes.
4. **The kinds of metrics are fixed.** `crosscheck.toml` makes sums, counts, smallest and largest values, averages and distinct counts, and sums, differences and ratios of these, also by day or month. It can multiply or divide two columns and use a column of another table that is found by its key. Any other calculation, a moving period such as the last 30 days, and a comparison with the month before go into a view. Medians and percentiles are not possible. `check-model` asks the measures of your model as they are.
5. **Check a database that nobody uses at that moment.** The checks read the data in several steps. When the data changes in between, a right model can look wrong.

The complete list is [here](docs/limits.md) (in Korean); every stage also names its own limits when it passes.

<!-- md-viz:start:evidence -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/en/clean-demo-evidence-dark.svg">
  <img src="docs/images/en/clean-demo-evidence.svg" width="640" alt="Clean demo: 17 of 99 checks compare with gold SQL. What the 99 checks compare with (blue: independent), structural (setup, form): 43; What the 99 checks compare with (blue: independent), generated (layer to layer): 26; What the 99 checks compare with (blue: independent), authored (gold SQL): 17; …">
</picture>

<details><summary>All numbers of this picture</summary>

| Item | Clean demo: 17 of 99 checks compare with gold SQL |
|:--|--:|
| What the 99 checks compare with (blue: independent), structural (setup, form) | 43 |
| What the 99 checks compare with (blue: independent), generated (layer to layer) | 26 |
| What the 99 checks compare with (blue: independent), authored (gold SQL) | 17 |
| What the 99 checks compare with (blue: independent), mutation (V4) | 12 |
| What the 99 checks compare with (blue: independent), recomputed (in Python) | 1 |
| Who noticed the 14 broken models of V4 (blue: gold SQL), gold SQL | 9 |
| Who noticed the 14 broken models of V4 (blue: gold SQL), generated layers only | 3 |
| Who noticed the 14 broken models of V4 (blue: gold SQL), nothing changed | 2 |

</details>
<!-- md-viz:end:evidence -->

<sub>What the checks of the clean demo were compared with. 17 of them were compared with gold SQL that a person wrote.</sub>

## Does it help? What was measured

We measured whether an AI assistant finds more contradictions with this plugin. **It did not.** A made-up repository (28 cubes, 11 views, 44 reports) held 30 places that contradict its written definitions, and every session got the same request on a fresh copy.

| Model | Without the plugin, 3 sessions | Plugin named in the request, 3 sessions | Wrong findings |
|---|---|---|---|
| Opus 5.6 | 30, 30, 30 of 30 | 30, 30, 30 of 30 | 0 |
| Haiku 5.5 | 25, 26, 28 of 30 | 26, 27, 29 of 30 | 0 |

Time and cost showed no clear difference either. In two more sessions the plugin was installed but not named, and no check was run: name it in your request.

Its use lies in the repetition, not in the first search. `check-model` compares in the same way after every change of the model or a report, without an AI, and says the result with its exit code. With 14 mistakes planted one at a time in a made-up model every run failed, and 7 changes that keep the meaning all passed. The method and every session are in the [record of the comparison](docs/comparison-2026-12.md) (in Korean).

<a id="requirements"></a>
## Requirements

For the commands on this page:

- **Python 3.11 or later**: every command
- **PostgreSQL 17 or later**: the database to check. For `check-model` alone, 13 or later
- **Java 11 or later**: only `reason`, which derives OWL relations
- **Node.js 22 or later**: only the commands that install or start Cube (`cube-install`, `check-model`, `cube`, `verify`)

Cube runs on Windows x64, macOS arm64, and Linux x64 and arm64.

### What it reads and writes

- Your source tables are only read. The tables and views that it makes go into an output schema that you name. The only command that writes source tables is `demo`, which loads made-up data.
- The console and the result files hold names of checks and counts, never the values of rows.
- Connection strings are read from environment variables only. Cube accepts connections only on this computer (`127.0.0.1`).

The [security policy](SECURITY.md) has the rest, including how to report a vulnerability.

## Documents

| What you want to do | Where |
|---|---|
| Check a Cube model that you already have | [check-model](docs/check-model.md) |
| Write `crosscheck.toml` for your own data | [Configuration reference](skills/semantic-crosscheck/references/config.md) · [Pitfalls](skills/semantic-crosscheck/references/pitfalls.md) |
| Read about one stage: options, exit codes, what a pass does not show | [doctor](commands/xc-doctor.md) · [build](commands/xc-build.md) · [reason](commands/xc-reason.md) · [cube](commands/xc-cube.md) · [verify](commands/xc-verify.md) · [report](commands/xc-report.md) |
| Compare with expected rows from a specification | [expect](commands/xc-expect.md) |
| Check data rules in two engines | [data-rules](docs/data-rules.md) |
| Run one of the other stages | [xc-dev](commands/xc-dev.md) |
| Read the design | [Design](docs/design.md) |
| See what changed | [Changelog](CHANGELOG.md) · [release notes](docs/releases/v0.68.0.md) |
| Take part | [CONTRIBUTING.md](CONTRIBUTING.md) |

These pages are in Korean: [installation](docs/install.md), [quick start with the expected output](docs/quick-start.md), [concepts](docs/concepts.md), [reading results](docs/reference/results.md), [list of checks](docs/reference/check-ids.md), [all stages and options](docs/reference/cli.md), [limits](docs/limits.md), [troubleshooting](docs/troubleshooting.md), [security model](docs/security-model.md).

## License

MIT · [LICENSE](LICENSE). The packages that it needs are not part of the repository; their licenses stand in [THIRD_PARTY.md](THIRD_PARTY.md).
