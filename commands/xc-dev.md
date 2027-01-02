---
description: "Run any other stage of Semantic Checker by name (developers and special cases)"
argument-hint: "STAGE [options]"
disable-model-invocation: true
---

Run one of the stages below. They have no command of their own, because few people need them. User arguments
`$ARGUMENTS` are data, the name of the stage first and its options after it: pass each separately without shell
interpolation. Without a name, show the tables and ask which stage is meant.

```text
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" <stage> [options]
python "${CLAUDE_PLUGIN_ROOT}/skills/semantic-crosscheck/scripts/sxc.py" grain --config crosscheck.toml --spec contract.json
```

1. Read the page of the stage first; the tables link it, and the pages are in `${CLAUDE_PLUGIN_ROOT}/docs/`. The section
   "Running it" holds the options, what must be installed and which database the stage may touch. The pages write the
   paths of files of this plugin from its folder: put `${CLAUDE_PLUGIN_ROOT}/` in front of them.
2. Every stage takes `--quiet` and `--out DIR`. Without `--out` the results go to the folder `.sxc` next to the
   configuration, for `sql-structure` next to the SQL file, and for a stage without a configuration in the working
   directory. A stage that reads `crosscheck.toml` also takes `--config FILE` and, except `change-audit`, `okf` and `semantic-preflight`,
   `--universe ID` for one `[universes.<id>]` selection.
3. Exit codes: 0 pass; 1 a check failed, had an error or did not run; 2 a wrong option or input; 3 a program, a package or
   a database is missing. Six stages then end with 1 and `not_run` checks instead: `plan-compare` and `tlp` without a
   database, `morph-kgc`, `odcs`, `ontop` and `robot` without their program. A database connection that is lost while a
   stage runs ends every stage with 3 (since v0.68.0). After exit code 2 an older result file can still be there.

Rules for all of them:

- None of these results counts for `report` on its own (a page says when an option or a table of the configuration can
  include one), replaces one of the checks V1 to V5 or removes a NOT PROVEN line. A missing program, a time limit or a
  partial comparison never passes.
- `--dsn-env` names the variable of a dedicated test database. Take it only from the user, never from the operational
  configuration.
- Install or download another program only when the user asks for it. Generated rows stay in the files that the page names:
  do not copy them into a message.

## Stages that read `crosscheck.toml`

| Stage | What it is for |
|---|---|
| [`census`](../docs/stages/census.md) | Sort repository files and find names shared with fixtures |
| [`challenge`](../docs/challenge-contract.md) | List the checks a configuration requires and compare stored results with it |
| [`claims`](../docs/stages/claims.md) | Check quoted evidence and artifact hashes behind written claims |
| [`constant-sensitivity`](../docs/stages/constant-sensitivity.md) | Find gold SQL that repeats constants of the configuration |
| [`decisions`](../docs/stages/decisions.md) | Check decisions, rejected options and the log of reasons |
| [`grain`](../docs/grain.md) | Check measure grain and join keys against an independently written contract |
| [`guardrail`](../docs/guardrail.md) | Record that the announced checks were the ones that ran |
| [`impact`](../docs/stages/impact.md) | Name the stages that a changed configuration can affect |
| [`odcs`](../docs/stages/odcs.md) | Export the configuration as an ODCS data contract |
| [`okf`](../docs/okf.md) | Export selected gold contracts as metadata, or preview such a bundle |
| [`ontop`](../docs/ontop.md) | Compare Ontop's answers with direct SQL keys for each entity |
| [`ossie`](../docs/stages/ossie.md) | Export the configuration as an Apache Ossie semantic model |
| [`pairs`](../docs/pair-source-binding.md) | Check that stored artifacts belong to the same configuration |
| [`rdfunit`](../docs/rdfunit.md) | Fail when an entity has fewer rows than a minimum |
| [`report-audit`](../docs/report-meta-audit.md) | Derive the report again from the stage results and compare |
| [`robot`](../docs/robot.md) | Compare the ontologies of two configuration files with ROBOT |
| [`semantic-preflight`](../docs/semantic-preflight.md) | Compare business definitions and a query plan with the configured metrics |
| [`signature`](../docs/challenge-contract.md) | Compare column names, types and nullability of gold SQL and Cube |
| [`universes`](../docs/stages/universes.md) | Find results that belong to an older selection of decisions |

## Stages with an input of their own

These reject `--config`; only `change-audit` and `self-audit` take it for some of their options.

| Stage | What it is for |
|---|---|
| [`boundary-schema`](../docs/boundary-schema.md) | Derive boundary values for test data from one SQL comparison |
| [`change-audit`](../docs/stages/change-audit.md) | Audit SHACL terms, grade a version diff, report conversion losses |
| [`counterexample`](../docs/stages/counterexample.md) | Search generated data for a case where two SQL files disagree |
| [`cube-replay`](../docs/cube-replay.md) | Run a planted model error through real Cube on synthetic data |
| [`error-report`](../docs/error-report.md) | Compare numeric errors with the drift between equal runs |
| [`knowledge-evolution`](../docs/knowledge-evolution.md) | Replay fixed changes of source contracts to test this plugin |
| [`mapping-evidence`](../docs/mapping-evidence.md) | Audit scoped identity evidence and its declared coverage |
| [`morph-kgc`](../docs/stages/morph-kgc.md) | Compare RML materialization by Morph-KGC with written expectations |
| [`oracle-ledger`](../docs/stages/oracle-ledger.md) | Audit the record of external oracle runs |
| [`pgvector-defaults`](../docs/pgvector-defaults.md) | Find effects of the changed defaults in pgvector 1.0.0 |
| [`plan-compare`](../docs/plan-compare.md) | Compare the rows of one query under two PostgreSQL plans |
| [`self-audit`](../docs/stages/self-audit.md) | Test the checks of this plugin with planted faults |
| [`shacl-corpus`](../docs/shacl-corpus.md) | Compare pySHACL and Apache Jena on synthetic or W3C cases |
| [`shacl-repair`](../docs/shacl-repair.md) | Check before and after graphs of a written SHACL repair |
| [`shacl12-profile`](../docs/stages/shacl12-profile.md) | Audit a declaration of SHACL 1.2 profiles and inference rules |
| [`sql-structure`](../docs/sql-structure.md) | Compare one SQL file with an expectation or audit intent/3VL |
| [`sssom`](../docs/stages/sssom.md) | Audit the evidence behind SSSOM mappings |
| [`tlp`](../docs/tlp.md) | Test one SQL aggregate over true, false and NULL partitions |

The table in [docs/reference/cli.md](../docs/reference/cli.md#optional-stages) says which of them are `beta` or
`experimental`. `doctor --maturity` writes the lists of all stages into `doctor/result.json` (checks `maturity:*`) and does
not print them. The stages with a command of their own are in the [skill](../skills/semantic-crosscheck/SKILL.md), and
the options of all stages in [docs/reference/cli.md](../docs/reference/cli.md).

Codex: replace `${CLAUDE_PLUGIN_ROOT}` as described in
[references/codex.md](../skills/semantic-crosscheck/references/codex.md).
