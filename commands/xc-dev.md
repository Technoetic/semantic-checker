---
description: "Run any other stage of semantic-crosscheck by name (developers and special cases)"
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
2. Every stage takes `--out DIR` (default: `.sxc` next to the configuration, or in the working directory) and `--quiet`.
   A stage that reads `crosscheck.toml` also takes `--config FILE` and, except `okf` and `semantic-preflight`,
   `--universe ID` for one `[universes.<id>]` selection.
3. Exit codes: 0 pass; 1 a check failed, had an error or did not run; 2 a wrong option or input; 3 a program, a package or
   a database is missing, and the `next:` line names it. After exit code 2 an older result file can still be there.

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
| [`census`](../docs/stages/census.md) | Sorts repository files and finds names shared with fixtures |
| [`challenge`](../docs/challenge-contract.md) | Builds or checks a separately written statement of what must hold |
| [`claims`](../docs/stages/claims.md) | Checks quoted evidence and artifact hashes behind written claims |
| [`constant-sensitivity`](../docs/stages/constant-sensitivity.md) | Finds gold SQL that repeats constants of the configuration |
| [`decisions`](../docs/stages/decisions.md) | Checks decisions, rejected options and the log of reasons |
| [`grain`](../docs/grain.md) | Checks measure grain and join keys against an independently written contract |
| [`guardrail`](../docs/guardrail.md) | Records that the announced checks were the ones that ran |
| [`impact`](../docs/stages/impact.md) | Names the stages that a changed configuration can affect |
| [`odcs`](../docs/stages/odcs.md) | Exports the configuration as an ODCS data contract |
| [`okf`](../docs/okf.md) | Exports selected gold contracts as metadata, or previews such a bundle |
| [`ontop`](../docs/ontop.md) | Compares Ontop's answers with direct SQL keys for each entity |
| [`ossie`](../docs/stages/ossie.md) | Exports the configuration as an Apache Ossie semantic model |
| [`pairs`](../docs/pair-source-binding.md) | Checks that stored artifacts belong to the same configuration |
| [`rdfunit`](../docs/rdfunit.md) | Fails when an entity has fewer rows than a minimum |
| [`report-audit`](../docs/report-meta-audit.md) | Derives the report again from the stage results and compares |
| [`robot`](../docs/robot.md) | Compares the ontologies of two configuration files with ROBOT |
| [`semantic-preflight`](../docs/semantic-preflight.md) | Compares business definitions and a query plan with the configured metrics |
| [`signature`](../docs/challenge-contract.md) | Compares column names, types and nullability of gold SQL and Cube |
| [`universes`](../docs/stages/universes.md) | Finds results that belong to an older selection of decisions |

## Stages with an input of their own

These reject `--config`; only `self-audit` takes it for some of its options.

| Stage | What it is for |
|---|---|
| [`boundary-schema`](../docs/boundary-schema.md) | Derives boundary values for test data from one SQL comparison |
| [`counterexample`](../docs/stages/counterexample.md) | Searches generated data for a case where two SQL files disagree |
| [`cube-replay`](../docs/cube-replay.md) | Runs a planted model error through real Cube on synthetic data |
| [`error-report`](../docs/error-report.md) | Compares numeric errors with the drift between equal runs |
| [`knowledge-evolution`](../docs/knowledge-evolution.md) | Replays fixed changes of source contracts to test this plugin |
| [`mapping-evidence`](../docs/mapping-evidence.md) | Audits scoped identity evidence and its declared coverage |
| [`morph-kgc`](../docs/stages/morph-kgc.md) | Compares RML materialization by Morph-KGC with written expectations |
| [`oracle-ledger`](../docs/stages/oracle-ledger.md) | Audits the record of external oracle runs |
| [`pgvector-defaults`](../docs/pgvector-defaults.md) | Finds effects of the changed defaults in pgvector 1.0.0 |
| [`plan-compare`](../docs/plan-compare.md) | Compares the rows of one query under two PostgreSQL plans |
| [`self-audit`](../docs/stages/self-audit.md) | Tests the checks of this plugin with planted faults |
| [`shacl-corpus`](../docs/shacl-corpus.md) | Compares pySHACL and Apache Jena on synthetic or W3C cases |
| [`shacl-repair`](../docs/shacl-repair.md) | Checks before and after graphs of a written SHACL repair |
| [`shacl12-profile`](../docs/stages/shacl12-profile.md) | Audits a declaration of SHACL 1.2 profiles and inference rules |
| [`sql-structure`](../docs/sql-structure.md) | Compares the structure of one SQL file with a written expectation |
| [`sssom`](../docs/stages/sssom.md) | Audits the evidence behind SSSOM mappings |
| [`tlp`](../docs/tlp.md) | Tests one SQL aggregate over true, false and NULL partitions |

`doctor --maturity` lists which stages are `stable`, `beta` or `experimental`. The stages with a command of their own are
in the [skill](../skills/semantic-crosscheck/SKILL.md), and the options of all stages in
[docs/reference/cli.md](../docs/reference/cli.md).

Codex: replace `${CLAUDE_PLUGIN_ROOT}` as described in
[references/codex.md](../skills/semantic-crosscheck/references/codex.md).
