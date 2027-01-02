# Using Semantic Checker from Codex

Codex runs the same `sxc.py` stages as Claude Code. The command documents in the plugin's `commands/`
directory are shared: Claude Code exposes them as `/xc-*` slash commands, and Codex reads them through
this skill. Codex may also discover the command files itself; the skill entry point below is the
default. The stages without a command document are described below `docs/`.

## Invocation

- The plugin is installed with `codex plugin marketplace add Technoetic/semantic-checker --ref <tag>`
  and `codex plugin add semantic-crosscheck@semantic-crosscheck-local` (see [Installation](../../../docs/install.md#codex)). The skill is
  `semantic-crosscheck:semantic-crosscheck`. Ask for a stage with
  `$semantic-crosscheck:semantic-crosscheck <stage> [arguments]`, for example
  `$semantic-crosscheck:semantic-crosscheck verify --only v1,v2`.
- A request in plain language ("check my semantic layer against the gold queries") maps to the stage
  order in `SKILL.md`: `doctor`, `build`, `reason`, `cube`, `verify`, `report`; for the demo `demo` first,
  then `doctor` with `--config` and the rest.

## Paths

- The skill directory is the directory of the installed `SKILL.md`; `sxc.py` is
  `<skill directory>/scripts/sxc.py`. The plugin root is `Path(skill_file).resolve().parents[2]`
  (from a file in `references/`, `parents[3]`).
- `${CLAUDE_PLUGIN_ROOT}` in the command documents is a placeholder for that plugin root. Codex does
  not set this variable; substitute the resolved path instead of requiring or exporting it. The pages below `docs/`
  write the paths of the plugin's own files from the plugin root: put the resolved path in front.
- The Python requirements are installed from the plugin root by absolute path:
  `python -m pip install -r "<plugin root>/requirements/reason.txt"`. When a package is missing, `doctor`
  prints this command with the absolute paths filled in; run it as it is printed.
- Do not copy the scripts into the user's project. If a file the stage needs is missing, report an
  incomplete installation and stop.

## Stage map

| Codex request | Procedure | Command |
|---|---|---|
| `doctor` | [xc-doctor.md](../../../commands/xc-doctor.md) | `sxc.py doctor --config crosscheck.toml --require core,reason,cube` |
| `demo` | [xc-demo.md](../../../commands/xc-demo.md) | `sxc.py demo --config sxc-demo/crosscheck.toml --variant clean` |
| `build` | [xc-build.md](../../../commands/xc-build.md) | `sxc.py build --config crosscheck.toml` |
| `reason` | [xc-reason.md](../../../commands/xc-reason.md) | `sxc.py reason --config crosscheck.toml` |
| `cube` | [xc-cube.md](../../../commands/xc-cube.md) | `sxc.py cube --config crosscheck.toml` |
| `verify` | [xc-verify.md](../../../commands/xc-verify.md) | `sxc.py verify --config crosscheck.toml` |
| `report` | [xc-report.md](../../../commands/xc-report.md) | `sxc.py report --config crosscheck.toml` |
| `install` or `cube-install` | [xc-install.md](../../../commands/xc-install.md) | `sxc.py cube-install` |
| `expect` | [xc-expect.md](../../../commands/xc-expect.md) | `sxc.py expect --config crosscheck.toml --allow-fixture-database` |
| `data-rules` | [xc-data-rules.md](../../../commands/xc-data-rules.md) | `sxc.py data-rules --config crosscheck.toml` |
| `measure-oracle` | [xc-measure-oracle.md](../../../commands/xc-measure-oracle.md) | `sxc.py measure-oracle --config crosscheck.toml --spec oracle.json` |
| `contracts` | [xc-contracts.md](../../../commands/xc-contracts.md) | `sxc.py contracts --config crosscheck.toml --snapshot contracts.lock.json` |
| `check-model` | [xc-check-model.md](../../../commands/xc-check-model.md) | `sxc.py check-model --model model --structure-only`; `sxc.py check-model --config cube-check.toml` |

The other stages have no command document of their own. [xc-dev.md](../../../commands/xc-dev.md) lists what each of them
is for and holds the rules for all of them; the page of the stage holds its options and limits.

| Stage | Page | Example |
|---|---|---|
| `boundary-schema` | [boundary-schema.md](../../../docs/boundary-schema.md) | `sxc.py boundary-schema --spec spec.json` |
| `census` | [census.md](../../../docs/stages/census.md) | `sxc.py census --config crosscheck.toml --root .` |
| `challenge` | [challenge-contract.md](../../../docs/challenge-contract.md) | `sxc.py challenge verify --config crosscheck.toml --out .sxc` |
| `claims` | [claims.md](../../../docs/stages/claims.md) | `sxc.py claims --config crosscheck.toml --write-lock claims.lock` |
| `change-audit` | [change-audit.md](../../../docs/stages/change-audit.md) | `sxc.py change-audit --shapes shapes.ttl`, `sxc.py change-audit --old old.json --new new.json --kind cube`, `sxc.py change-audit --conversion-loss --config crosscheck.toml` |
| `constant-sensitivity` | [constant-sensitivity.md](../../../docs/stages/constant-sensitivity.md) | `sxc.py constant-sensitivity --config crosscheck.toml --cases 4` |
| `counterexample` | [counterexample.md](../../../docs/stages/counterexample.md) | `sxc.py counterexample --reference-sql reference.sql --candidate-sql candidate.sql` |
| `cube-replay` | [cube-replay.md](../../../docs/cube-replay.md) | `sxc.py cube-replay --mutation-operator measure_agg_to_max --allow-scratch-schema` |
| `decisions` | [decisions.md](../../../docs/stages/decisions.md) | `sxc.py decisions --config crosscheck.toml --decisions-md decisions.md` |
| `error-report` | [error-report.md](../../../docs/error-report.md) | `sxc.py error-report --spec errors.json` |
| `grain` | [grain.md](../../../docs/grain.md) | `sxc.py grain --config crosscheck.toml --spec contract.json` |
| `guardrail` | [guardrail.md](../../../docs/guardrail.md) | `sxc.py guardrail commit --config crosscheck.toml --receipt commit.json` |
| `impact` | [impact.md](../../../docs/stages/impact.md) | `sxc.py impact --config old.toml --config-new crosscheck.toml` |
| `knowledge-evolution` | [knowledge-evolution.md](../../../docs/knowledge-evolution.md) | `sxc.py knowledge-evolution --out .sxc-evolution --quiet` |
| `mapping-evidence` | [mapping-evidence.md](../../../docs/mapping-evidence.md) | `sxc.py mapping-evidence --spec evidence.json` (rejects `--config`) |
| `morph-kgc` | [morph-kgc.md](../../../docs/stages/morph-kgc.md) | `sxc.py morph-kgc --out .sxc --quiet` (optional `--rdf-isomorphic`) |
| `odcs` | [odcs.md](../../../docs/stages/odcs.md) | `sxc.py odcs --config crosscheck.toml --export datacontract.yaml` (optional `--require-full-coverage`) |
| `okf` | [okf.md](../../../docs/okf.md) | `sxc.py okf --config crosscheck.toml --export contract-bundle --select q01_explosion` |
| `ontop` | [ontop.md](../../../docs/ontop.md) | `sxc.py ontop --config crosscheck.toml --properties ontop.properties` |
| `oracle-ledger` | [oracle-ledger.md](../../../docs/stages/oracle-ledger.md) | `sxc.py oracle-ledger --ledger ledger.json` (rejects `--config`); `sxc.py doctor --maturity` writes the maturity labels of the stages into `doctor/result.json` |
| `ossie` | [ossie.md](../../../docs/stages/ossie.md) | `sxc.py ossie --config crosscheck.toml --export ossie.yaml` (optional `--require-full-coverage`) |
| `pairs` | [pair-source-binding.md](../../../docs/pair-source-binding.md) | `sxc.py pairs --config crosscheck.toml --out .sxc` |
| `pgvector-defaults` | [pgvector-defaults.md](../../../docs/pgvector-defaults.md) | `sxc.py pgvector-defaults --show fixture.json --out .sxc --quiet` (optional `--sql FILE`, `--recall FILE`, `--min-mean-recall FLOAT`, `--min-tail-recall FLOAT`, `--fail-on-warning`) |
| `plan-compare` | [plan-compare.md](../../../docs/plan-compare.md) | `sxc.py plan-compare --spec plan.json --dsn-env SXC_TEST_ADMIN_DSN --statement-timeout-ms 1000` |
| `rdfunit` | [rdfunit.md](../../../docs/rdfunit.md) | `sxc.py rdfunit --config crosscheck.toml` |
| `report-audit` | [report-meta-audit.md](../../../docs/report-meta-audit.md) | `sxc.py report-audit --config crosscheck.toml --out .sxc` |
| `robot` | [robot.md](../../../docs/robot.md) | `sxc.py robot --config crosscheck.toml --other-config crosscheck-alt.toml` |
| `self-audit` | [self-audit.md](../../../docs/stages/self-audit.md) | `sxc.py self-audit --falsify` or `sxc.py self-audit --revisit-before before.json --revisit-after after.json --fail-on-coverage-loss` |
| `semantic-preflight` | [semantic-preflight.md](../../../docs/semantic-preflight.md) | `sxc.py semantic-preflight --config crosscheck.toml --contract contract.json --plan plan.json` |
| `shacl-corpus` | [shacl-corpus.md](../../../docs/shacl-corpus.md) | `sxc.py shacl-corpus --jena-home /opt/apache-jena --timeout-ms 30000` |
| `shacl-repair` | [shacl-repair.md](../../../docs/shacl-repair.md) | `sxc.py shacl-repair --spec "<plugin root>/examples/shacl-repair/valid.json"` |
| `shacl12-profile` | [shacl12-profile.md](../../../docs/stages/shacl12-profile.md) | `sxc.py shacl12-profile --declaration declaration.json` |
| `signature` | [challenge-contract.md](../../../docs/challenge-contract.md) | `sxc.py signature --config crosscheck.toml --catalog catalog.json --out .sxc` |
| `sql-structure` | [sql-structure.md](../../../docs/sql-structure.md) | `sxc.py sql-structure --sql query.sql --expect expect.json` |
| `sssom` | [sssom.md](../../../docs/stages/sssom.md) | `sxc.py sssom --mappings mappings.tsv [--export normalized.tsv]` |
| `tlp` | [tlp.md](../../../docs/tlp.md) | `sxc.py tlp --spec spec.json` |
| `universes` | [universes.md](../../../docs/stages/universes.md) | `sxc.py universes --config crosscheck.toml --out-root universes` |

`measure-oracle` independently computes one bounded global SUM/COUNT from raw
rows and compares an explicitly authored Cube query. It requires `--spec`, a
configuration (`--config`, or `./crosscheck.toml`), and a current Cube receipt/model
in the selected output directory. Raw export and Cube use separate snapshots;
establish a stable-data/revision contract and retain empty-coverage disclosures.
See [the oracle contract](../../../docs/measure-oracle.md).

`plan-compare` uses only the explicit declarative synthetic `--spec` and a
dedicated test connection named by `--dsn-env` (default: `SXC_TEST_ADMIN_DSN`).
It rejects `--config`, ignores operational configuration, and creates only owned
session temporary objects. A pass requires different observed sequential/index
plans and equal complete typed row bags. Same-plan, empty, partial and budgeted
observations cannot pass; mismatch identifies disagreement, not the correct
answer. No reduction or minimality is supplied. See
[the plan comparison contract](../../../docs/plan-compare.md).

Both diagnostics are explicit opt-ins outside default report authority. They
write independent counts-and-hashes results and do not certify business truth,
global equivalence or shared source/Cube snapshots. `--quiet` prints only the
summary line; `SXC_DEBUG` does not enable traceback output for either command. When one
of them stops, its `next:` line names the option or the variable to correct.

`cube-replay`, `tlp` and `shacl-corpus` are optional standalone synthetic checks. They reject `--config`, ignore any
working-directory configuration and preserve independent Result stages; their success does not change
operational V1–V5 or global report coverage. `cube-replay` requires a dedicated throw-away connection
and explicit `--allow-scratch-schema` for its owned synthetic schema lifecycle. TLP accepts trusted SQL
in a strict versioned spec; read-only execution is not a SQL sandbox. The SHACL corpus checks both
actual validators against independent expected reports.

`expect` is different: it reads the operational `--config` for its
`[[gold.expect]]` cases, but connects only to the dedicated fixture database named by `--dsn-env`
(`SXC_EXPECT_DSN`), never to an operational DSN, and needs explicit `--allow-fixture-database`. Take both from the
user for a database the user names as a dedicated fixture: the stage refuses a fixture DSN only when it equals, or
names the same host, port and database as, an operational DSN variable set in this environment, and cannot detect
another name for the same server. Its result is also kept out of `report` and of operational V1–V5 coverage.

`semantic-preflight` separately requires explicit `--config`, `--contract` and
`--plan`, and runs offline with no DB, network, model or SQL execution. It reads
configuration and JSON declarations without reading Gold/revision SQL bodies.
Never promote caller-asserted `reviewed` status to authenticated approval, or
matching unit/population/denominator/time declarations and a plan period to SQL
proof. Unresolved selections remain `not_run`; complete conflicts fail. It adds
no operational report authority by default. Explicit paired `[semantic_preflight]`
sidecars opt report into current preflight evidence; see [report binding](../../../docs/contract-report.md) and
[schema and example](../../../docs/semantic-preflight.md).

## Arguments and execution

- Run a Python 3.11 or later interpreter with the script path and every argument as separate argv
  elements, for example `subprocess.run([python, str(sxc), "verify", "--config", str(config)],
  shell=False)`. The user's arguments are data; never interpolate them into shell code.
- `$ARGUMENTS` in the command documents means the text after the stage name in the Codex request.
- Read the exit code and the `result.json` the stage wrote; the console summary is a convenience. A run
  narrowed with `--only`, `--gold` or `--hierarchy` exits 1 and is not a result.

## Sandbox and environment

- The stages connect to PostgreSQL (and `cube`, `verify` and `expect` start a local Cube process listening on
  127.0.0.1). When the Codex sandbox blocks network access, ask the user to allow it for these
  commands instead of working around the sandbox.
- `cube-install` downloads from the npm registry and from the Cube GitHub release; it needs network
  access once.
- `SXC_PG_DSN`, `SXC_PG_OWNER_DSN` (demo only), `PGPASSWORD`, `SXC_JAVA` and `SXC_CUBE_HOME` must be
  visible to the commands Codex runs. If a stage reports a missing variable, ask the user to provide it
  through the environment; never ask for a password in the chat or write one into a file.
- Auxiliary tests use `SXC_CUBE_REPLAY_DSN` and `SXC_TLP_DSN` for dedicated synthetic test connections, and
  `expect` uses `SXC_EXPECT_DSN` for the user's dedicated fixture database.
  They never infer authorization to select operational DSNs. `SXC_JENA_HOME` selects an external Jena
  distribution for `shacl-corpus`; the tested Jena 6.3.0 distribution needs a Java 21-compatible runtime.
  This optional engine does not change HermiT's Java 11 minimum. `SXC_W3C_SHACL_SUITE` names a W3C
  data-shapes checkout for `shacl-corpus --w3c-suite` (since 0.9.0); it is read only when that
  option is given, and an unpinned suite runs no engine unless the user asks for `--allow-unpinned-suite`
  (such a run cannot pass).
- `SXC_CUBE_DEBUG=1` and `SXC_DEBUG=1` are for the user's local debugging only: their output can hold row
  values, so do not set them on your own and never paste what they print.

## Same rules as Claude Code

Edit `crosscheck.toml`, never the generated SQL, TTL or YAML. Report not proven items with every
verdict. Source data is read-only, and results, messages and commits carry counts and ids only, never
row values. See `SKILL.md` for the full list.

Optional diagnostic contracts: shacl-repair is standalone authored RDF data; grain requires configuration but is outside the default pipeline. reason accepts an opt-in bounded same-HermiT explanation after inconsistency; consult the linked command for all limits. No command automatically repairs operational data.
