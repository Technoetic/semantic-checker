"""The command line outside the pipeline: every other stage, `sxc.py --help` and `sxc.py --version`.

Stages: counterexample, cube-replay, tlp, shacl-corpus, expect, shacl-repair, grain, okf, boundary-schema,
semantic-preflight, sql-structure, knowledge-evolution, data-rules, measure-oracle, plan-compare, ontop, robot, rdfunit,
contracts, self-audit, morph-kgc, odcs, ossie, pgvector-defaults, decisions, claims, universes, census, impact,
error-report, guardrail, constant-sensitivity, report-audit, challenge, signature, pairs, oracle-ledger,
shacl12-profile, sssom, mapping-evidence, change-audit, check-model.

sxc.py runs the eight stages of the pipeline itself and loads this module for everything else. The fingerprint that
those eight record does not cover this module (engine_files.py): an option, a text or a new stage here leaves their
stored results valid. What both parts use stands in sxc.py and is called as `sxc.<name>`.
"""

import argparse
import hashlib
import importlib
import sys
from pathlib import Path

import sxc   # the scripts folder is on the path: sxc.py puts it there

from . import config, mutate, origin, provenance, stops
from .result import EXIT_CONFIG, EXIT_FAIL, Result, StageError, discard, discard_own_verdict

_STANDALONE_NO_CFG = {
    "counterexample", "cube-replay", "tlp", "shacl-corpus",
    "shacl-repair", "knowledge-evolution", "boundary-schema", "plan-compare", "morph-kgc",
    "pgvector-defaults", "error-report", "oracle-ledger", "shacl12-profile", "sssom", "mapping-evidence",
}

OPTIONAL = {
    "counterexample": "counterexample",
    "cube-replay": "cube_replay",
    "tlp": "tlp",
    "shacl-corpus": "shacl_corpus",
    "expect": "expect",
    "shacl-repair": "shacl_repair",
    "grain": "grain",
    "okf": "okf",
    "knowledge-evolution": "knowledge_evolution",
    "boundary-schema": "boundary_schema",
    "semantic-preflight": "semantic_preflight",
    "sql-structure": "sql_structure",
    "data-rules": "stage_data_rules",
    "measure-oracle": "measure_oracle",
    "plan-compare": "plan_compare",
    "ontop": "stage_ontop",
    "robot": "stage_robot",
    "rdfunit": "stage_rdfunit",
    "contracts": "stage_contracts",
    "self-audit": "stage_self_audit",
    "morph-kgc": "morph_kgc",
    "odcs": "odcs",
    "ossie": "ossie",
    "pgvector-defaults": "pgvector_defaults",
    "decisions": "astra_spec",
    "claims": "astra_spec",
    "universes": "astra_spec",
    "census": "spanner_cg",
    "impact": "spanner_cg",
    "error-report": "error_report",
    "guardrail": "flashprove",
    "constant-sensitivity": "constant_sensitivity",
    "report-audit": "report_audit",
    "challenge": "challenge_contract",
    "signature": "signature",
    "pairs": "pair_binding",
    "oracle-ledger": "oracle_ledger",
    "shacl12-profile": "shacl12_profile",
    "sssom": "sssom",
    "mapping-evidence": "mapping_evidence",
    "change-audit": "change_audit",
    "check-model": "stage_check_model",
}
STAGES = {**sxc.PIPELINE, **OPTIONAL}
NEEDS_CONFIG = {*(set(sxc.PIPELINE) - sxc.WITHOUT_CONFIG), "expect", "grain", "semantic-preflight",
                "data-rules", "measure-oracle", "ontop", "robot", "rdfunit", "contracts", "odcs", "ossie",
                "decisions", "claims", "universes", "census", "impact", "guardrail", "constant-sensitivity",
                "report-audit", "challenge", "signature", "pairs"}
DIAGNOSTIC_STAGES = {"shacl-repair", "grain", "okf", "knowledge-evolution", "boundary-schema", "semantic-preflight",
                     "measure-oracle", "plan-compare", "ontop", "robot", "rdfunit", "contracts", "self-audit",
                     "morph-kgc", "odcs", "ossie", "pgvector-defaults", "decisions", "claims", "universes", "census", "impact",
                     "error-report", "guardrail", "constant-sensitivity", "report-audit", "challenge", "signature",
                     "pairs", "oracle-ledger", "shacl12-profile", "sssom", "mapping-evidence", "change-audit"}
LITERAL = {"cube_replay", "tlp", "shacl_corpus", "shacl_repair", "grain", "okf", "morph_kgc", "odcs",   # result names whose
           "ossie", "pgvector_defaults", "knowledge_evolution", "boundary_schema", "contracts", "self_audit",   # text is
           "decisions", "claims", "universes", "census", "impact", "error_report", "guardrail",          # printed as it is
           "constant_sensitivity", "report_audit", "challenge", "signature", "pairs", "oracle_ledger",
           "shacl12_profile", "sssom", "mapping_evidence", "change_audit"}
ON_ITS_OWN = ("check-model", "expect", "measure-oracle", "data-rules", "contracts")   # each has a command of its own
GROUPS = {"pipeline": tuple(sxc.PIPELINE), "useful on its own": ON_ITS_OWN,
          "for developers and special cases": tuple(sorted(set(OPTIONAL) - set(ON_ITS_OWN)))}


class _AuditUsageError(Exception):
    """An audit parser error. Its argparse message quotes what was typed: it is never rendered, stops.refused only takes
    the names of the parser's own options from it."""


class _AuditParser(argparse.ArgumentParser):
    def error(self, message):
        raise _AuditUsageError(message)


class _Groups(argparse.HelpFormatter):
    """`sxc.py --help` lists the stages in the three groups of GROUPS."""

    def _format_action(self, action):
        if not isinstance(action, argparse._SubParsersAction):
            return super()._format_action(action)
        lines, one = [], super()._format_action
        stages = {choice.dest: choice for choice in action._get_subactions()}
        for title, names in GROUPS.items():
            lines.append(f"{'' if not lines else chr(10)}{'':{self._current_indent}}{title}:\n")
            self._indent()
            lines += [one(stages[name]) for name in names]
            self._dedent()
        return "".join(lines)


def parser(*, audit_errors=False) -> argparse.ArgumentParser:
    """The complete command line of sxc.py: the stages of the pipeline, then all the others."""
    p, sub, fixed, common = sxc.base_parser(_AuditParser if audit_errors else argparse.ArgumentParser,
                                            formatter_class=_Groups)

    s = sub.add_parser("robot", parents=[common],
                       help="compare the ontologies of two configuration files with ROBOT",
                       description="ROBOT cross-configuration diff, OWL 2 profile check and SPARQL rules (diagnostic)")
    s.add_argument("--other-config", default=None, required=True, metavar="FILE",
                   help="second configuration file whose generated ontology is compared with --config's (required)")
    s.add_argument("--profile", default="auto", choices=["auto", "EL", "QL", "RL", "DL"],
                   help="OWL 2 profile for robot:profile (default: auto, the detected profile)")
    s.add_argument("--verify-queries", default=None, metavar="PATH",
                   help="SPARQL rule file or directory for robot:verify (optional)")
    s.add_argument("--extract-method", default=None, choices=["BOT", "TOP", "STAR"],
                   help="SLME module extraction around the ontology classes for robot:extract (optional)")
    s.add_argument("--verify-extract", action="store_true",
                   help="with --extract-method: cross-check seed-signature entailment preservation against the full ontology (robot:extract_entailments)")
    s.add_argument("--report-fail-on", default=None, choices=["ERROR", "WARN", "INFO", "none"],
                   help="OBO QC report threshold for robot:report (optional)")

    s = sub.add_parser("rdfunit", parents=[common],
                       help="fail when an entity has fewer rows than a minimum",
                       description="schema-derived minimum-count tests (diagnostic)")
    s.add_argument("--minimum", type=int, default=1,
                   help="minimum rows each entity must have (default: 1)")

    s = sub.add_parser("contracts", parents=[common], allow_abbrev=False,
                       help="specification-lock snapshot, drift check and controlled gold-path move (diagnostic)")
    s.add_argument("--snapshot", default=None, metavar="FILE",
                   help="write an atomic SHA-256 specification lock of --config and gold SQL to FILE")
    s.add_argument("--check", default=None, metavar="FILE",
                   help="compare --config and gold SQL against pinned specification lock FILE")
    s.add_argument("--move", default=None, metavar="FILE",
                   help="relocate a locked gold SQL path in FILE only when its normalized statement digest is unchanged")
    s.add_argument("--gold-id", default=None, metavar="ID",
                   help="gold query id to relocate (required with --move)")
    s.add_argument("--to-sql", default=None, metavar="PATH",
                   help="new config-relative SQL path for --gold-id (required with --move)")
    s.add_argument("--force", action="store_true",
                   help="allow --snapshot to overwrite an existing lock file")

    s = sub.add_parser("self-audit", parents=[common], allow_abbrev=False,
                       help="test the checks of this plugin with planted faults",
                       description="offline negative-control falsification, AST assert check, SQL anti-cheat and seam "
                                   "check (diagnostic)")
    s.add_argument("--falsify", action="store_true",
                   help="run the offline negative-control tamper-rejection suite and AST zero-assert check")
    s.add_argument("--forbid-optimize", action="store_true",
                   help="refuse execution when Python runs with -O (__debug__ is False)")
    s.add_argument("--sql-anti-cheat", action="store_true",
                   help="scan configured gold SQL files and shape sql_violation predicates for forbidden/restricted tokens")
    s.add_argument("--allowlist", default=None, metavar="FILE",
                   help="allowlist file (<target_id>:<TOKEN> lines) for restricted SQL tokens (--sql-anti-cheat)")
    s.add_argument("--allowlist-sha256", default="", metavar="HEX",
                   help="expected SHA-256 digest pinning --allowlist (--sql-anti-cheat)")
    s.add_argument("--seam-check", action="store_true",
                   help="verify symbol-for-symbol seam continuity across build, reason, cube and verify results in --out")
    s.add_argument("--shacl-preflight", action="store_true",
                   help="check configured [[shapes]] offline for unsatisfiable numeric bounds, pair cycles and subsumption")
    s.add_argument("--revisit-before", default=None, metavar="FILE",
                   help="earlier stage result.json or report.json for generational revisit diff (with --revisit-after)")
    s.add_argument("--revisit-after", default=None, metavar="FILE",
                   help="later stage result.json or report.json for generational revisit diff (with --revisit-before)")
    s.add_argument("--fail-on-regression", action="store_true",
                   help="fail self_audit:revisit_diff when any previously passing check regressed to fail or error")

    s.add_argument("--fail-on-coverage-loss", action="store_true",
                   help="fail on loss of current required-stage evidence in two reports (not_run if unavailable)")
    s.add_argument("--control-balance", default=None, metavar="FILE",
                   help="audit a covariate-matched control sample JSON contract (seed, shortfall, SMD balance)")
    s.add_argument("--representation-audit", default=None, metavar="FILE",
                   help="audit numeric representation vectors JSON for uninitialized or degenerate outputs")
    s.add_argument("--query-provenance", default=None, metavar="FILE",
                   help="audit query truncation, table build provenance, basis tier and reported-vs-artifact count bindings")
    s.add_argument("--stratified-falsify", action="store_true",
                   help="run the 4x3 stratified error-class x severity negative-control matrix with clean-input FPR")
    s.add_argument("--refutation-audit", default=None, metavar="FILE",
                   help="audit SQL equivalence refutation saturation, non-empty branch coverage and ordered-bag regime JSON")
    s.add_argument("--ddl-equivalence", default=None, metavar="FILE",
                   help="compare a DDL evolution statement sequence against fresh CREATE TABLE JSON (DDLCheck)")
    s.add_argument("--epistemic-contracts", default=None, metavar="FILE",
                   help="audit v1 BioQ/AstroQ offline epistemic contract bundle JSON (two-stage merge, rollup, split-half, 3VL, calibration, flip manifest, policy_locked)")
    s.add_argument("--integrity-audit", action="store_true",
                   help="run offline planted-fault integrity controls (SQL intent/3VL, float oracle, allocation swaps, identity integrity, numeric grounding, snapshot confirmation and reference discipline)")

    s = sub.add_parser("counterexample", parents=[fixed],
                       help="search generated data for a case where two SQL files disagree",
                       description="compare two trusted SQL files on generated synthetic fixtures and shrink a "
                                   "mismatch, or check one closure SQL against BOM metamorphic relations")
    s.add_argument("--reference-sql", default=None, metavar="FILE", help="reference SELECT file using the synthetic CTE tables (required without --metamorphic-sql)")
    s.add_argument("--candidate-sql", default=None, metavar="FILE", help="candidate SELECT file using the same synthetic CTE tables (required without --metamorphic-sql)")
    s.add_argument("--mutation-operator", choices=mutate.OPERATORS, default=None,
                   help="generate deterministic fixtures targeting this mutation operator; supply original and mutant SELECT files")
    s.add_argument("--gold-sql", default=None, metavar="FILE",
                   help="with --mutation-operator: independently authored gold SELECT, checked against original and mutant on the same fixture")
    s.add_argument("--metamorphic-sql", default=None, metavar="FILE", help="instead of two files: one closure SELECT (ancestor, descendant, qty) "
                                                                         "checked against four BOM metamorphic relations; no gold needed")
    s.add_argument("--scenario", choices=["nulls", "duplicate_join", "bom_diamond", "date_boundary", "function_boundary", "bom_exhaustive"], default=None,
                   help="default: nulls, or bom_diamond with --metamorphic-sql, which supports only bom_diamond and "
                        "bom_exhaustive (every connected acyclic BOM up to 4 parts and 5 lines, judged by the exact oracle)")
    s.add_argument("--seed", type=int, default=7, help="deterministic synthetic generator seed")
    s.add_argument("--max-examples", type=int, default=None, help="bounded search examples (default: 64); bom_exhaustive always "
                                                                    "runs every case and refuses a smaller value")
    s.add_argument("--max-shrink-steps", type=int, default=256, help="bounded row-deletion attempts (default: 256)")
    s.add_argument("--shrink-strategy", choices=["rows", "structured"], default="rows",
                   help="rows (default), or constraint-preserving group deletion and value simplification")
    s.add_argument("--witness-schema", default=None, metavar="FILE",
                   help="version 1 typed finite-domain schema; replaces --scenario in two-query search")
    s.add_argument("--solver-timeout-ms", type=int, default=3000,
                   help="total finite-domain solver budget in milliseconds (default: 3000)")
    s.add_argument("--dsn-env", default="SXC_PG_DSN", help="NAME of the environment variable holding the read-only test PostgreSQL DSN")
    s.add_argument("--statement-timeout-ms", type=int, default=10000, help="per-query time limit (default: 10000)")
    s.add_argument("--replay", default=None, metavar="FILE", help="replay a previously generated fixture with matching SQL hashes")
    s.add_argument("--constraints", default=None, metavar="FILE", help="optional version 1 integrity profile for the fixed synthetic schema; replay requires the exact same file bytes")
    s.add_argument("--constraint-audit", default=None, metavar="FILE",
                   help="opt-in v1 provenance/relaxation manifest; requires constraints and witness schema, rows shrink only; two searches each receive the configured budgets")

    s = sub.add_parser("cube-replay", parents=[fixed],
                       help="run a planted model error through real Cube on synthetic data",
                       description="replay a named synthetic mutation through actual Cube models and independent gold "
                                   "SQL")
    s.add_argument("--mutation-operator", choices=mutate.OPERATORS, required=True)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--dsn-env", default="SXC_CUBE_REPLAY_DSN", help="environment variable naming a dedicated throw-away database; never the operational DSN")
    s.add_argument("--allow-scratch-schema", action="store_true", help="explicitly permit creating and cleaning up this invocation's private synthetic schema")
    s.add_argument("--statement-timeout-ms", type=int, default=10000)
    s.add_argument("--replay", default=None, metavar="FILE", help="replay a generated synthetic Cube fixture with matching input bindings")

    s = sub.add_parser("tlp", parents=[fixed],
                       help="test one SQL aggregate over true, false and NULL partitions",
                       description="check bounded synthetic TLP partition, NoREC predicate-count, EET "
                                   "expression-equivalence or ValScope value-semantics consistency")
    s.add_argument("--oracle", choices=("tlp", "norec", "eet", "valscope"), default="tlp", help="partition consistency (default), bounded NoREC count(*) predicate consistency, 3VL-safe EET expression equivalence, or ValScope value-semantics consistency")
    s.add_argument("--spec", required=True, metavar="FILE", help="strict version 1 trusted SQL and aggregate specification")
    s.add_argument("--dsn-env", default="SXC_TLP_DSN", help="environment variable holding a dedicated read-only synthetic test connection")
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--max-examples", type=int, default=64)
    s.add_argument("--statement-timeout-ms", type=int, default=10000)
    s.add_argument("--replay", default=None, metavar="FILE", help="replay a generated synthetic fixture bound to the exact spec bytes")
    s.add_argument("--shrink", action="store_true", help="opt into bounded reduction of a confirmed TLP/NoREC/EET/ValScope discrepancy")
    s.add_argument("--max-shrink-steps", type=int, default=200, help="maximum opt-in reduction attempts (default: 200)")

    s = sub.add_parser("boundary-schema", parents=[fixed], allow_abbrev=False,
                       help="derive boundary values for test data from one SQL comparison",
                       description="derive exact offline scalar boundary hints as a finite witness schema")
    s.add_argument("--spec", required=True, metavar="FILE", help="strict version 1 scalar column/comparison declaration")

    s = sub.add_parser("semantic-preflight", parents=[fixed], allow_abbrev=False,
                       help="compare business definitions and a query plan with the configured metrics",
                       description="check authored business definitions and a structured plan offline")
    s.add_argument("--contract", required=True, metavar="FILE", help="strict version 1 business contract")
    s.add_argument("--plan", required=True, metavar="FILE", help="strict version 1 structured plan")
    s.add_argument("--reject-semi-additive", action="store_true",
                   help="fail contracts declaring period_kind=as_of with sum or count aggregation")

    s = sub.add_parser("sql-structure", allow_abbrev=False,
                       help="compare one SQL file with an expectation or audit intent/3VL",
                       description="compare PostgreSQL 17 AST syntax with authored expectations or run offline SQL intent and 3VL audit")
    s.add_argument("--sql", required=True, metavar="FILE", help="explicit bounded SQL input")
    s.add_argument("--expect", default=None, metavar="FILE", help="strict version 1 structural expectations (required without --audit)")
    s.add_argument("--audit", action="store_true",
                   help="run offline SQL intent audit (CTE/join fan-out, outer-join collapse, temporal hazards) and 3VL rewrite soundness scorecard")
    s.add_argument("--schema", default=None, metavar="FILE",
                   help="with --audit: optional DDL SQL file supplying primary/unique keys and NOT NULL metadata")
    s.add_argument("--sarif", default=None, metavar="FILE",
                   help="with --audit: write deterministic SARIF 2.1.0 findings to FILE (never aliases inputs)")
    s.add_argument("--out", metavar="DIR", help="output directory (default: .sxc next to SQL input)")
    s.add_argument("--quiet", action="store_true", help="print only the summary line")

    s = sub.add_parser("measure-oracle", parents=[fixed], allow_abbrev=False,
                       help="independently recompute one bounded raw-row SUM/COUNT and compare Cube (optional diagnostic)")
    s.add_argument("--spec", required=True, metavar="FILE", help="version 1 or 2 independent raw rule and Cube query")

    s = sub.add_parser("plan-compare", parents=[fixed], allow_abbrev=False,
                       help="compare the rows of one query under two PostgreSQL plans",
                       description="compare full synthetic row bags under two observed PostgreSQL plans (optional "
                                   "diagnostic)")
    s.add_argument("--spec", required=True, metavar="FILE", help="strict version 1 bounded declarative synthetic fixture")
    s.add_argument("--dsn-env", default="SXC_TEST_ADMIN_DSN", help="environment variable naming a dedicated synthetic PostgreSQL connection")
    s.add_argument("--statement-timeout-ms", type=int, default=1000, help="per-statement time limit (default: 1000)")
    s.add_argument("--prepared-cache", action="store_true",
                   help="also compare force_generic_plan vs force_custom_plan over prepared execution (EPSC)")
    s.add_argument("--raw-metadata", action="store_true",
                   help="also compare the indexed/analyzed table against a metadata-stripped raw copy (Radar)")

    s = sub.add_parser("ontop", parents=[common], allow_abbrev=False,
                       help="compare Ontop's answers with direct SQL keys for each entity",
                       description="compare Ontop SPARQL-to-SQL membership answers with direct SQL keys (optional "
                                   "diagnostic)")
    s.add_argument("--entity", action="append", default=[], metavar="NAME",
                   help="limit to this entity (repeatable; default: every single-column-key entity)")
    s.add_argument("--properties", default="", metavar="FILE",
                   help="Ontop JDBC properties file (required: SXC never hands Ontop the DSN password)")

    s = sub.add_parser("shacl-corpus", parents=[fixed],
                       help="compare pySHACL and Apache Jena on synthetic or W3C cases",
                       description="compare pySHACL and Apache Jena against independently expected nonrecursive "
                                   "synthetic reports")
    s.add_argument("--jena-home", default="", metavar="DIR", help="Apache Jena distribution directory (default: SXC_JENA_HOME)")
    s.add_argument("--timeout-ms", type=int, default=30000, help="per-engine-process deadline in milliseconds")
    s.add_argument("--w3c-suite", nargs="?", const="", default=None, metavar="DIR",
                   help="instead of the fixed corpus, run the W3C data-shapes core cases inside the sxc profile against "
                        "their expected reports; DIR is a w3c/data-shapes checkout (without DIR: SXC_W3C_SHACL_SUITE)")
    s.add_argument("--allow-unpinned-suite", action="store_true",
                   help="with --w3c-suite or --shacl12_suite: run a suite whose content digest differs "
                        "from the pinned commit")
    s.add_argument("--shacl12", action="store_true",
                   help="instead of the fixed corpus, record per-engine (pySHACL, Jena, shacl-engine, SemOps) support "
                        "for SHACL 1.2 Working Draft features against hand-written draft expectations")
    s.add_argument("--include-rudof", action="store_true",
                   help="with --shacl12: also record the external rudof Rust CLI validator (SXC_RUDOF or PATH; not_run when absent)")
    s.add_argument("--include-eyeleng", action="store_true",
                   help="with --shacl12: also record the external eyeleng SRL runner (SXC_EYELENG or PATH; not_run when absent)")
    s.add_argument("--shacl12-suite", nargs="?", const="", default=None, metavar="DIR",
                   help="instead of the fixed corpus, record the SemOps engine per approved Core case of the "
                        "official SHACL 1.2 test suite against its expected reports; DIR is a w3c/data-shapes "
                        "checkout (without DIR: SXC_W3C_SHACL_SUITE)")

    s = sub.add_parser("shacl-repair", parents=[fixed], allow_abbrev=False,
                       help="check before and after graphs of a written SHACL repair",
                       description="validate authored synthetic before/after SHACL repair and retention fixtures")
    s.add_argument("--spec", required=True, metavar="FILE", help="strict version 1 local synthetic repair manifest")
    s.add_argument("--timeout-ms", type=int, default=30000, help="total local validation process deadline (default: 30000)")

    s = sub.add_parser("grain", parents=[common], allow_abbrev=False,
                       help="check measure grain and join keys against an independently written contract",
                       description="check independent authored grain contracts and bounded read-only key assumptions")
    s.add_argument("--spec", required=True, metavar="FILE", help="strict version 1 intended-grain and key-provenance contract")
    s.add_argument("--max-rows", type=int, default=100000, help="maximum source or node rows per contract (default: 100000)")

    s = sub.add_parser("okf", parents=[fixed], allow_abbrev=False,
                       help="export selected gold contracts as metadata, or preview such a bundle",
                       description="export selected metadata-only OKF contracts or preview a local bundle")
    mode = s.add_mutually_exclusive_group(required=True)
    mode.add_argument("--export", metavar="DIR", help="new metadata bundle directory (never overwritten)")
    mode.add_argument("--import-preview", metavar="DIR", help="preview only; never apply imported definitions")
    s.add_argument("--select", action="append", default=[], metavar="GOLD_ID", help="explicit selected Gold ID (repeatable, export only)")

    kv = sub.add_parser("knowledge-evolution", parents=[fixed], allow_abbrev=False,
                        help="replay fixed changes of source contracts to test this plugin",
                        description="replay fixed offline synthetic source-contract checkpoints; no engines")
    kv.add_argument("--history", action="store_true",
                    help="replay the v0.62.0 withdraw_spec and supersede_spec history provenance checkpoints")

    s = sub.add_parser("expect", parents=[common], help="run the gold queries and Cube on a dedicated fixture database and compare "
                                                       "both with the literal expected rows of [[gold.expect]]")
    s.add_argument("--dsn-env", default="SXC_EXPECT_DSN", help="NAME of the environment variable holding the DSN of the dedicated "
                                                               "fixture database (never an operational one)")
    s.add_argument("--allow-fixture-database", action="store_true", help="explicitly permit building the configured views and "
                                                                          "closure tables in that database's output schema, "
                                                                          "and holding SHARE locks on the fixture's source and "
                                                                          "closure tables while the cases run (writers wait)")

    s = sub.add_parser("data-rules", parents=[common],
                       help="evaluate the [data_rules] rule file twice on one read-only snapshot (compiled PostgreSQL "
                            "and independent Python) and certify the lookup views build created")
    s.add_argument("--rule", action="append", default=[], metavar="ID", help="check only this rule id (repeatable); "
                                                                            "a narrowed run never passes")
    s = sub.add_parser("morph-kgc", parents=[fixed], allow_abbrev=False,
                       help="compare RML materialization by Morph-KGC with written expectations",
                       description="Morph-KGC RML materialization oracle on fixed synthetic cases (diagnostic; "
                                   "SXC_MORPH_KGC_PYTHON, not_run when absent)")
    s.add_argument("--rdf-isomorphic", action="store_true",
                   help="also check a blank-node case and use RDFC-1.0 graph equality (requires pyoxigraph)")
    s = sub.add_parser("odcs", parents=[common], allow_abbrev=False,
                       help="export the configuration as an ODCS data contract",
                       description="export crosscheck.toml as an ODCS v3.2.0 data contract and lint it with "
                                   "datacontract-cli when available (diagnostic)")
    s.add_argument("--export", required=True, metavar="FILE",
                   help="write the ODCS YAML export to FILE (never the config itself)")
    s.add_argument("--require-full-coverage", action="store_true",
                   help="also fail ODCS coverage on partial or unsupported measure and shape declarations")
    s = sub.add_parser("ossie", parents=[common], allow_abbrev=False,
                       help="export the configuration as an Apache Ossie semantic model",
                       description="export crosscheck.toml as an Apache Ossie (OSI v0.1.1) semantic model with "
                                   "independent readback and explicit loss disclosure (diagnostic)")
    s.add_argument("--export", required=True, metavar="FILE",
                   help="write the Apache Ossie (OSI) YAML export to FILE (never the config itself)")
    s.add_argument("--require-full-coverage", action="store_true",
                   help="also fail Ossie coverage when partial measures or omitted shapes/hierarchies/OWL/gold exist")
    s = sub.add_parser("pgvector-defaults", parents=[fixed], allow_abbrev=False,
                       help="find effects of the changed defaults in pgvector 1.0.0",
                       description="detect pgvector 1.0.0 default changes (hnsw.iterative_scan, ivfflat.probes), scan "
                                   "SQL for distance filters, and audit captured recall/boundary fixtures (diagnostic; "
                                   "no database connection)")
    s.add_argument("--show", required=True, metavar="FILE",
                   help="captured fixture JSON (pg_settings rows + extversion; "
                        "see docs/pgvector-defaults.md for the capture SQL)")
    s.add_argument("--sql", action="append", default=[], metavar="FILE",
                   help="SQL file to scan for WHERE-clause distance filters (repeatable)")
    s.add_argument("--recall", default=None, metavar="FILE",
                   help="captured exact-vs-ANN recall@k and optional vector boundary fixture JSON (version 1)")
    s.add_argument("--min-mean-recall", type=float, default=0.9, metavar="FLOAT",
                   help="minimum acceptable mean recall@k for --recall (default: 0.9)")
    s.add_argument("--min-tail-recall", type=float, default=0.5, metavar="FLOAT",
                   help="minimum acceptable p10 tail recall@k for --recall (default: 0.5)")
    s.add_argument("--fail-on-warning", action="store_true",
                   help="fail instead of only reporting a changed default, a "
                        "distance-filter pattern, or a recall/boundary warning")

    s = sub.add_parser("decisions", parents=[common], allow_abbrev=False,
                       help="check decisions, rejected options and the log of reasons",
                       description="validate ASTRA [decisions.<id>] and excluded options; optional human decision log "
                                   "(diagnostic)")
    s.add_argument("--decisions-md", default=None, metavar="FILE",
                   help="write the human-readable decision log (rationale and excluded reasons) to FILE separately "
                        "from result.json")

    s = sub.add_parser("claims", parents=[common], allow_abbrev=False,
                       help="check quoted evidence and artifact hashes behind written claims",
                       description="validate ASTRA prior_insights/findings quotes and artifact hashes (diagnostic, "
                                   "offline)")
    s.add_argument("--artifacts", action="append", default=[], metavar="LABEL=PATH",
                   help="local artifact file for a claim artifact label (repeatable)")
    s.add_argument("--lock", default=None, metavar="FILE",
                   help="claims lock FILE with pinned artifact_sha256 values")
    s.add_argument("--write-lock", default=None, metavar="FILE",
                   help="write a claims lock with the current artifact hashes to FILE")

    s = sub.add_parser("universes", parents=[common], allow_abbrev=False,
                       help="find results that belong to an older selection of decisions",
                       description="validate ASTRA [universes] derivation and report stale universe checks (diagnostic)")
    s.add_argument("--out-root", required=True, metavar="DIR",
                   help="directory holding one result output directory per universe id")

    s = sub.add_parser("census", parents=[common], allow_abbrev=False,
                       help="sort repository files and find names shared with fixtures",
                       description="SpannerCG-style repository census: scan boundary buckets, name collisions and "
                                   "reference scope")
    s.add_argument("--root", required=True, metavar="DIR", help="repository root to scan")
    s.add_argument("--include-fixtures", action="store_true",
                   help="include tests/examples/fixture files in the main scan")

    s = sub.add_parser("impact", parents=[common], allow_abbrev=False,
                       help="name the stages that a changed configuration can affect",
                       description="blast-radius report: diff --config against --config-new and map changed entries to "
                                   "checks")
    s.add_argument("--config-new", required=True, metavar="FILE", help="newer crosscheck.toml to diff against --config")

    s = sub.add_parser("error-report", parents=[fixed], allow_abbrev=False,
                       help="compare numeric errors with the drift between equal runs",
                       description="offline FlashProve numeric error report: L-inf worst-case error vs self-drift "
                                   "baseline")
    s.add_argument("--spec", required=True, metavar="FILE",
                   help="JSON file: version 1, pairs (each with a unique text key and the numbers expected and actual) "
                        "and an optional self_drift list; examples/error-report/errors.json in the plugin folder is a "
                        "complete file")

    s = sub.add_parser("guardrail", parents=[common], allow_abbrev=False,
                       help="record that the announced checks were the ones that ran",
                       description="FlashProve safeguard guardrail receipts: pre-commit rules or bind executed checks")
    s.add_argument("action", choices=["commit", "receipt"],
                   help="commit: pre-commit the guardrail hashes; receipt: bind executed checks to a commit")
    s.add_argument("--receipt", default=None, metavar="FILE",
                   help="commit: FILE to write the commitment; receipt: FILE to write the receipt "
                        "(default: <out>/guardrail/receipt.json)")
    s.add_argument("--commit", default=None, metavar="FILE", help="receipt: commit FILE written by guardrail commit")
    s.add_argument("--only", default=None, metavar="LIST",
                   help="commit scope: the --only list of the verify run that follows (default: every part)")
    s.add_argument("--gold", action="append", default=None, metavar="ID",
                   help="commit scope: a --gold id of the verify run that follows (repeatable; default: every gold query)")
    s.add_argument("--operators", default=None, metavar="LIST",
                   help="commit scope: comma-separated mutation operators; they must be those of verify.mutation_operators")
    s.add_argument("--challenge", default=None, metavar="FILE",
                   help="commit: bind the sha256 of challenge FILE into the commitment")

    s = sub.add_parser("constant-sensitivity", parents=[common], allow_abbrev=False,
                       help="find gold SQL that repeats constants of the configuration",
                       description="PFE altered-constant case plan: extract config constants and classify gold SQL "
                                   "sensitivity")
    s.add_argument("--cases", type=int, default=4, metavar="N",
                   help="deterministic straddling cases per constant, 1..64 (default: 4)")

    s = sub.add_parser("report-audit", parents=[common], allow_abbrev=False,
                       help="derive the report again from the stage results and compare",
                       description="openai-bsd Meta-Audit: re-derive report.json/report.md from trusted stage results "
                                   "(T1-T4) and optionally check numeric grounding (--grounding, T5)")
    s.add_argument("--grounding", action="store_true",
                   help="also check that literal numbers in report.md are grounded in stored stage results (meta_audit:T5_numeric_grounding)")

    s = sub.add_parser("challenge", parents=[common], allow_abbrev=False,
                       help="list the checks a configuration requires and compare stored results with it",
                       description="openai-bsd independent challenge contract: build expected statement or verify "
                                   "artifacts")
    s.add_argument("action", nargs="?", choices=["build", "verify", "manifest"], default="verify",
                   help="build: write challenge.json and manifest; verify (default): check artifacts; manifest: re-snapshot")
    s.add_argument("--catalog", default=None, metavar="SNAPSHOT.json",
                   help="optional observed catalog snapshot for gold elaborated signature comparison")

    s = sub.add_parser("signature", parents=[common], allow_abbrev=False,
                       help="compare column names, types and nullability of gold SQL and Cube",
                       description="fully elaborated statement signature comparison (gold vs Cube) with closed "
                                   "diff_kind")
    s.add_argument("--catalog", default=None, metavar="SNAPSHOT.json",
                   help="observed catalog snapshot JSON (schema_version 1); missing leaves signature:elaborated not_run")
    s.add_argument("--gold", default=None, metavar="ID", help="limit to one gold query id")
    s.add_argument("--write-lock", default=None, metavar="FILE",
                   help="write the sxc-signature-lock/v1 signature digests to FILE")

    sub.add_parser("pairs", parents=[common], allow_abbrev=False,
                   help="check that stored artifacts belong to the same configuration",
                   description="check paired artifact source_id binding and artifact digests on disk (diagnostic)")

    s = sub.add_parser("oracle-ledger", parents=[fixed], allow_abbrev=False,
                       help="audit the record of external oracle runs",
                       description="audit a recorded oracle execution ledger: retry chains, gate verdicts, engine "
                                   "failures kept distinct from findings (diagnostic)")
    s.add_argument("--ledger", required=True, metavar="FILE",
                   help="strict version 1 JSON ledger with per-run oracle records")

    s = sub.add_parser("shacl12-profile", parents=[fixed], allow_abbrev=False,
                       help="audit a declaration of SHACL 1.2 profiles and inference rules",
                       description="audit a SHACL 1.2 Profiling/Inference Rules declaration: profile imports, "
                                   "defined/used shapes, inference provenance, node-expression coverage (experimental; "
                                   "Working Draft discipline, not conformance)")
    s.add_argument("--declaration", required=True, metavar="FILE",
                   help="strict version 1 JSON declaration (profiles, inference_rules, "
                        "node_expressions)")

    s = sub.add_parser("sssom", parents=[fixed], allow_abbrev=False,
                       help="audit the evidence behind SSSOM mappings",
                       description="audit SSSOM mapping provenance (justification, overclaims, duplicates) and "
                                   "optionally write the normalized TSV export (diagnostic)")
    s.add_argument("--mappings", required=True, metavar="FILE",
                   help="SSSOM TSV mapping set to audit")
    s.add_argument("--export", default=None, metavar="FILE",
                   help="write the normalized, sorted SSSOM TSV export to FILE (never the input)")
    s = sub.add_parser("mapping-evidence", parents=[fixed], allow_abbrev=False,
                       help="audit scoped identity evidence and its declared coverage",
                       description="audit scoped mapping identity, provenance and declared evaluation coverage "
                                   "(experimental)")
    s.add_argument("--spec", required=True, metavar="FILE",
                   help="strict version 1 JSON with cases, expected slots and observations")
    s = sub.add_parser("change-audit", parents=[fixed], allow_abbrev=False,
                       help="audit SHACL terms, grade a version diff, or report conversion losses",
                       description="fail-closed SHACL 1.2/unknown term audit, consumer-perspective "
                                   "breaking-change grading, and converter loss report (experimental)")
    s.add_argument("--shapes", default=None, metavar="FILE",
                   help="Turtle shapes graph whose SHACL-namespace terms are classified "
                        "(SHACL 1.0 / 1.2 Working Draft / unknown)")
    s.add_argument("--allow-shacl12", action="store_true",
                   help="with --shapes: report SHACL 1.2 Working Draft terms without failing "
                        "(declare only when the validating engine implements them)")
    s.add_argument("--old", default=None, metavar="FILE", help="older version file for the diff")
    s.add_argument("--new", default=None, metavar="FILE", help="newer version file for the diff")
    s.add_argument("--kind", default=None, choices=["cube", "odcs", "shacl", "ddl"],
                   help="with --old/--new: what the two files are")
    s.add_argument("--allow-breaking", action="store_true",
                   help="with --old/--new: report breaking changes without failing")
    s.add_argument("--conversion-loss", action="store_true",
                   help="report what the offline converters (shapes.ttl, ODCS, Ossie) cannot "
                        "carry over from --config, with canonical artifact hashes")
    s.add_argument("--require-no-loss", action="store_true",
                   help="with --conversion-loss: fail when any declared constraint or measure "
                        "is not carried over")
    s = sub.add_parser("check-model", help="check a Cube model that already exists against PostgreSQL and gold SQL")
    s.add_argument("--config", default=None, help="path to cube-check.toml; it must exist when given (default: "
                                                  "./cube-check.toml when it is there)")
    s.add_argument("--out", default=None, help="output directory (default: .sxc next to the configuration)")
    s.add_argument("--quiet", action="store_true", help="print only the summary line")
    s.add_argument("--model", default=None, metavar="FOLDER", help="folder of the Cube model (.yml, .yaml, .js)")
    s.add_argument("--gold", default=None, metavar="FOLDER", help="folder of the gold SQL files, one SELECT per file")
    s.add_argument("--init", action="store_true",
                   help="also write a draft of cube-check.toml from the names of columns and members (never over a file)")
    s.add_argument("--fail-on-uncovered", action="store_true",
                   help="exit 1 for a gold file without an entry or a public measure with no value compared")
    s.add_argument("--structure-only", action="store_true",
                   help="check only that the model compiles and that its members, primary keys and joins fit the database")
    s.add_argument("--sql-audit", action="store_true",
                   help="run offline SQL intent and 3VL soundness audit on the configured gold SQL files using model keys")
    s.add_argument("--sarif", default=None, metavar="FILE",
                   help="with --sql-audit: write deterministic SARIF 2.1.0 findings to FILE (never aliases inputs)")
    return p


def _refused(stage: str, message: str, argv) -> stops.Stop:
    return stops.refused(stage, message, stops.command(parser(), stage), argv, takes_config=stage not in _STANDALONE_NO_CFG)


def config_path(stage: str, given: str | None) -> Path | None:
    """The configuration to load, as sxc.configuration() finds it. The stages with an input of their own take none."""
    if stage == "counterexample":
        if given is not None:
            raise StageError("counterexample uses synthetic fixtures, not --config; pass the trusted SQL instead "
                             "(--reference-sql and --candidate-sql, or --metamorphic-sql)", EXIT_CONFIG)
        return None
    if stage in _STANDALONE_NO_CFG:
        if given is not None:
            raise StageError(f"{stage} uses standalone synthetic inputs, not --config", EXIT_CONFIG)
        return None
    return sxc.configuration(given, needed=stage in NEEDS_CONFIG)


def literal(res: Result) -> bool:
    """Whether the console text of this result is printed without the path tokens that sxc.expand() replaces."""
    return res.stage in LITERAL or 'constraint_audit' in res.inputs or 'spec_sources' in res.inputs


def _audit_cli_inputs(argv, cli):
    """Identify accepted audit spellings and cleanup paths without typed parsing.

    Resolve exact options and unambiguous argparse abbreviations using the same
    command option catalog. No argument error text or input values are rendered.
    """
    if not argv or argv[0] != 'counterexample':
        return None
    command = next(action for action in cli._actions if isinstance(action, argparse._SubParsersAction)).choices['counterexample']
    options = command._option_string_actions
    tokens = argv[1:]
    if '--' in tokens:
        tokens = tokens[:tokens.index('--')]

    def resolve(token):
        name = token.split('=', 1)[0]
        if name in options:
            return options[name]
        matches = [action for option, action in options.items() if name.startswith('--') and option.startswith(name)]
        return matches[0] if len(matches) == 1 else None

    actions = [resolve(token) for token in tokens]
    if not any(action is not None and action.dest == 'constraint_audit' for action in actions):
        return None
    fields = ('constraint_audit', 'out', 'constraints', 'witness_schema', 'reference_sql', 'candidate_sql',
              'replay', 'config', 'gold_sql', 'metamorphic_sql')
    values = dict.fromkeys(fields)
    values['quiet'] = False
    for index, (token, action) in enumerate(zip(tokens, actions)):
        if action is None:
            continue
        if action.dest == 'quiet':
            values['quiet'] = True
        if action.dest not in fields:
            continue
        if '=' in token:
            values[action.dest] = token.split('=', 1)[1]
        elif index + 1 < len(tokens):
            value = tokens[index + 1]
            if not value.startswith('-') or value == '-' or command._negative_number_matcher.match(value):
                values[action.dest] = value
    return argparse.Namespace(**values)


def _audit_usage_failure(args, raw_argv=(), message=""):
    from . import constraint_audit
    out = Path(args.out) if args.out else Path.cwd() / '.sxc'
    try:
        constraint_audit.prepare_run(args, out)
    except StageError:
        discard_own_verdict(out, 'counterexample', protected_paths=raw_argv, config_hint=args.config)
        out = None  # Unsafe aliases or output errors must not overwrite a source.
    res = Result('counterexample', inputs={'constraint_audit': {'mode': 'constraint_audit'}})
    stop = _refused('counterexample', message, raw_argv)
    res.add('stage', 'error', stop.ref, reason='invalid_constraint_audit_arguments', **stop.names)
    res.next_safe_action = stop.next_step
    print(sxc._summary(res, sxc._write(res, out), args.quiet), file=sys.stderr)
    return EXIT_CONFIG


def _diagnostic_cli_inputs(argv):
    """Keep parser failures count-only; do not render untrusted option values."""
    if not argv:
        return None
    offset = 0
    if argv[0] not in DIAGNOSTIC_STAGES:
        # Also sanitize a boundary command preceded by invalid global options.
        # The first recognized stage keeps other commands' dispatch unchanged.
        found = next(((index, value) for index, value in enumerate(argv) if value in STAGES), None)
        if found is None or found[1] not in {'boundary-schema', 'mapping-evidence', 'sssom'}:
            return None
        offset = found[0]
    args = argparse.Namespace(stage=argv[offset], spec=None, config=None, out=None, quiet=False,
                              revisit_before=None, revisit_after=None, control_balance=None,
                              representation_audit=None, query_provenance=None,
                              refutation_audit=None, ddl_equivalence=None, epistemic_contracts=None,
                              export=None, mappings=None, allowlist=None, show=None, recall=None, sql=[],
                              _boundary_inputs=[], _mapping_evidence_inputs=[], _sssom_inputs=[],
                              _mapping_options=[])
    fields = {"--spec": "spec", "--config": "config", "--out": "out",
              "--revisit-before": "revisit_before", "--revisit-after": "revisit_after",
              "--control-balance": "control_balance", "--representation-audit": "representation_audit",
              "--query-provenance": "query_provenance", "--refutation-audit": "refutation_audit",
              "--ddl-equivalence": "ddl_equivalence", "--epistemic-contracts": "epistemic_contracts",
              "--export": "export", "--mappings": "mappings", "--allowlist": "allowlist",
              "--show": "show", "--recall": "recall"}
    tokens = argv[offset + 1:]
    if "--" in tokens:
        tokens = tokens[:tokens.index("--")]
    for index, token in enumerate(tokens):
        option, sep, value = token.partition("=")
        if option == "--quiet":
            args.quiet = True
        if args.stage in ("mapping-evidence", "sssom") and option in ("--spec", "--mappings", "--config", "--export", "--out", "--universe"):
            args._mapping_options.append(option)
        if option == "--sql":
            if sep:
                args.sql.append(value)
            elif index + 1 < len(tokens) and not tokens[index + 1].startswith("--"):
                args.sql.append(tokens[index + 1])
            continue
        if option in fields:
            if sep:
                setattr(args, fields[option], value)
                if args.stage == 'boundary-schema' and option in ('--spec', '--config'):
                    args._boundary_inputs.append(value)
                if args.stage == 'mapping-evidence' and option in ('--spec', '--config'):
                    args._mapping_evidence_inputs.append(value)
                if args.stage == 'sssom' and option in ('--mappings', '--config'):
                    args._sssom_inputs.append(value)
            elif index + 1 < len(tokens) and not tokens[index + 1].startswith("--"):
                setattr(args, fields[option], tokens[index + 1])
                if args.stage == 'boundary-schema' and option in ('--spec', '--config'):
                    args._boundary_inputs.append(tokens[index + 1])
                if args.stage == 'mapping-evidence' and option in ('--spec', '--config'):
                    args._mapping_evidence_inputs.append(tokens[index + 1])
                if args.stage == 'sssom' and option in ('--mappings', '--config'):
                    args._sssom_inputs.append(tokens[index + 1])
    return args


def _diagnostic_output(args):
    if args.out:
        return Path(args.out)
    beside_config = args.config and args.stage not in _STANDALONE_NO_CFG
    return (Path(args.config).parent if beside_config else Path.cwd()) / ".sxc"


def _diagnostic_prepare(args, out):
    # Reject unusable output containers before any failure path can try writing.
    stage_dir = Path(out) / args.stage.replace("-", "_")
    for directory in (Path(out), stage_dir):
        if directory.exists() and not directory.is_dir():
            raise StageError("--out: a file stands where the output directory belongs", EXIT_CONFIG)
    outputs = [stage_dir / name for name in ("result.json", "result.json.part")]
    for value in (getattr(args, 'spec', None), args.config):
        if not value:
            continue
        source = Path(value)
        for target in outputs:
            if source.resolve() == target.resolve() or (source.exists() and target.exists() and source.samefile(target)):
                raise StageError("--out: the stage would write over one of its input files", EXIT_CONFIG)
    mod = importlib.import_module(f"semantic_crosscheck.{OPTIONAL[args.stage]}")
    mod.prepare_run(args, out)
    if args.stage != "grain":
        return None, None
    # Load once before any cleanup, and reuse these exact parsed inputs below.
    # Otherwise a gold/revision input named result.json could be removed first.
    cfg_path = config_path(args.stage, args.config)
    before = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    cfg = config.load(cfg_path)
    sources = [Path(cfg.path), *[g.sql_path(cfg) for g in cfg.gold]]
    if cfg.source.data_revision_sql_file:
        sources.append(cfg.base_dir() / cfg.source.data_revision_sql_file)
    outputs = [Path(out) / "grain" / name for name in ("result.json", "result.json.part")]
    for source in sources:
        for target in outputs:
            if mod._alias(source, target):
                raise StageError("--out: the stage would write over one of its input files", EXIT_CONFIG)
    if hashlib.sha256(cfg_path.read_bytes()).hexdigest() != before:
        raise StageError("--config: the configuration changed while the stage was starting", EXIT_CONFIG)
    return cfg, before


def _diagnostic_write(res, out, args=None):
    try:
        if res.stage in {'boundary_schema', 'mapping_evidence', 'sssom'} and out is not None:
            mod = importlib.import_module(f"semantic_crosscheck.{OPTIONAL[res.stage.replace('_', '-')]}")
            mod.prepare_run(args, out)
            sxc.ensure_out(out)
            mod.prepare_run(args, out)
        if out is not None:
            # Never follow a stale temporary hardlink/symlink when writing.
            (Path(out) / res.stage / "result.json.part").unlink(missing_ok=True)
        return sxc._write(res, out)
    except Exception:
        res.add("diagnostic:output", "error", "", reason="output_unavailable", option="--out")
        return None


def _diagnostic_usage_failure(args, raw_argv=(), message=""):
    stage_name = args.stage.replace("-", "_")
    stop = _refused(args.stage, message, raw_argv)
    candidate = _diagnostic_output(args)
    if args.stage in {'boundary-schema', 'mapping-evidence', 'sssom'}:
        # Unsupported argv may conceal an input path. Remove only an unlinked,
        # non-aliased own v1 receipt; perform no new writes.
        discard_own_verdict(candidate, stage_name, protected_paths=raw_argv, config_hint=args.config)
        res = Result(stage_name)
        res.add('stage', 'error', stop.ref, reason='invalid_diagnostic_arguments', **stop.names)
        res.next_safe_action = stop.next_step
        print(sxc._summary(res, None, args.quiet), file=sys.stderr)
        return EXIT_CONFIG
    out = None
    try:
        _diagnostic_prepare(args, candidate)
        out = candidate
        discard(out, stage_name)
    except Exception:
        # An unverified alias must never delete or overwrite an input; clean only a verified own receipt.
        discard_own_verdict(candidate, stage_name, protected_paths=raw_argv, config_hint=args.config)
        out = None
    res = Result(args.stage.replace("-", "_"))
    res.add("stage", "error", stop.ref, reason="invalid_diagnostic_arguments", **stop.names)
    res.next_safe_action = stop.next_step
    try:
        path = _diagnostic_write(res, out)
    except (OSError, ValueError):
        path = None
    print(sxc._summary(res, path, args.quiet), file=sys.stderr)
    return EXIT_CONFIG


def _expect_prepare(args, out):
    """Parse verified bytes and protect inputs before any output mutation."""
    from . import knowledge_sources
    path = config_path('expect', args.config)
    candidate = out if out is not None else path.resolve().parent / '.sxc'
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    cfg = config.load(path)
    knowledge_sources.preflight(cfg, candidate)
    if hashlib.sha256(path.read_bytes()).hexdigest() != before:
        raise StageError('expect: configuration_changed', EXIT_CONFIG)
    return cfg, before, candidate, path


def _expect_verified(cfg, configuration_sha):
    """A stale parsed configuration cannot authorize cleanup or publication."""
    if cfg is None or configuration_sha is None:
        return False
    try:
        return hashlib.sha256(Path(cfg.path).read_bytes()).hexdigest() == configuration_sha
    except (OSError, ValueError):
        return False


def _expect_legacy(cfg, configuration_sha):
    return (_expect_verified(cfg, configuration_sha)
            and not any(getattr(c, 'spec_source', None) is not None for g in cfg.gold for c in g.expect))


def _expect_write(res, out, cfg, configuration_sha):
    """A changed alias must not turn an error-result write into input loss."""
    if out is None:
        return None
    try:
        from . import knowledge_sources
        if not _expect_verified(cfg, configuration_sha):
            raise StageError('expect: configuration_changed', EXIT_CONFIG)
        knowledge_sources.preflight(cfg, out)
        sxc.ensure_out(out)
        if not _expect_verified(cfg, configuration_sha):
            raise StageError('expect: configuration_changed', EXIT_CONFIG)
        return res.write(out)
    except Exception:
        res._suppress_paths = True
        res.add('stage', 'error', '', reason='protected_output_unavailable')
        return None


def _discard_refused(stage, argv, cli) -> None:
    """The earlier result of a stage whose command line is refused must not stay behind."""
    if stage in sxc.PIPELINE:
        sxc.discard_refused(stage, argv, cli)
        return
    takes_config = stage not in _STANDALONE_NO_CFG
    out, hint = sxc.refused_output(argv, stops.command(cli, stage), takes_config=takes_config)
    if stage == "check-model":
        from . import stage_check_model
        stage_check_model.discard_previous(out, protected_paths=argv, config_hint=hint)
    else:
        discard_own_verdict(out, stage.replace("-", "_"), protected_paths=argv, config_hint=hint)
    typed = [name for name in stops.FROM_CONFIG if any(token.partition("=")[0] == name for token in argv)]
    if typed and not takes_config:   # argparse stopped at something else: say this in the same run
        print(f"  next: {stops.not_taken(stage, typed, False).next_step}", file=sys.stderr)


def main(argv) -> int:
    """Run a command line that does not start with a stage of the pipeline."""
    first_stage = next((token for token in argv if token in STAGES), None)
    if first_stage in {'measure-oracle', 'plan-compare'}:
        from . import bounded_diagnostics
        return bounded_diagnostics.cli(argv, sxc._summary, sxc.ensure_out)
    if argv and (argv[0] == 'sql-structure' or
                 (argv[0].startswith('-') and 'sql-structure' in argv)):
        from . import sql_structure
        return sql_structure.cli(argv, parser, sxc._summary)
    if argv and (argv[0] == 'semantic-preflight' or
                 (argv[0].startswith('-') and 'semantic-preflight' in argv)):
        from . import semantic_preflight
        return semantic_preflight.cli(argv, parser, sxc._summary)
    if argv and argv[0] == 'okf':
        from . import okf
        return okf.cli(argv, parser, sxc._summary)
    cli = parser()
    audit_inputs = _audit_cli_inputs(argv, cli)
    diagnostic_inputs = _diagnostic_cli_inputs(argv)
    try:
        args = (parser(audit_errors=True) if audit_inputs is not None or diagnostic_inputs is not None else cli).parse_args(argv)
    except _AuditUsageError as refusal:
        return (_diagnostic_usage_failure(diagnostic_inputs, argv, str(refusal)) if diagnostic_inputs is not None
                else _audit_usage_failure(audit_inputs, argv, str(refusal)))
    except SystemExit as exc:
        known = next((token for token in argv if token in STAGES), None)
        if exc.code and known:
            _discard_refused(known, argv, cli)
        raise
    if args.stage in sxc.PIPELINE:   # `sxc.py -- verify`
        return sxc.run(args, argv, cli)
    if args.stage == "check-model":               # its own configuration file (cube-check.toml) and its own output
        from . import stage_check_model
        return stage_check_model.cli(args, sxc.ensure_out, sxc._crash_note)
    return run(args, argv, cli, diagnostic_inputs)


def run(args, argv, cli, diagnostic_inputs) -> int:
    """One stage: its earlier result goes first, then the stage runs, then its result is written."""
    stage = args.stage
    if stage == 'boundary-schema':
        args._boundary_inputs = diagnostic_inputs._boundary_inputs
    elif stage in {'mapping-evidence', 'sssom'}:
        options = diagnostic_inputs._mapping_options
        if len(options) != len(set(options)) or '--config' in options or '--universe' in options:
            return _diagnostic_usage_failure(diagnostic_inputs, argv)
        args._mapping_evidence_inputs = diagnostic_inputs._mapping_evidence_inputs
        args._sssom_inputs = diagnostic_inputs._sssom_inputs
    diagnostic_mode = stage in DIAGNOSTIC_STAGES
    audit_mode = stage == "counterexample" and args.constraint_audit is not None
    if stage == "counterexample" and args.scenario is None and args.mutation_operator is None and args.witness_schema is None and args.constraint_audit is None:
        # Operator-directed fixtures have their own generator and reject legacy scenarios.
        args.scenario = "bom_diamond" if args.metamorphic_sql is not None else "nulls"
    if stage == "counterexample" and args.max_examples is None and not (
            args.metamorphic_sql is not None and args.scenario == "bom_exhaustive"):
        args.max_examples = 64   # the exhaustive scenario has no sample size: its case count is fixed
    result_name = stage.replace("-", "_")
    cfg = None
    hidden = None   # the exception behind a refusal whose own text says nothing
    diagnostic_cfg = diagnostic_cfg_sha = None
    expect_cfg = expect_cfg_sha = None
    expect_legacy_error = False
    out = Path(args.out) if args.out else None
    cand_out = out if out is not None else (
        (Path(args.config).parent if (args.config and stage not in _STANDALONE_NO_CFG) else Path.cwd()) / ".sxc"
    )
    try:
        if stage == 'expect':
            try:
                cfg_file = config_path('expect', args.config)
            except StageError:
                discard_own_verdict(cand_out, result_name, protected_paths=argv, config_hint=args.config or sxc.DEFAULT_CONFIG)
                expect_legacy_error = True
                raise
            legacy_candidate = False
            try:
                if not cfg_file.is_symlink() and not getattr(cfg_file, 'is_junction', lambda: False)():
                    raw_expect = cfg_file.read_bytes()
                    if len(raw_expect) <= 1024 * 1024 and b'spec_source' not in raw_expect:
                        legacy_candidate = True
            except OSError:
                pass
            try:
                expect_cfg, expect_cfg_sha, out, cfg_file = _expect_prepare(args, out)
            except StageError as cause:
                discard_own_verdict(cand_out, result_name, protected_paths=argv, config_hint=cfg_file)
                if legacy_candidate:
                    expect_legacy_error = True
                    out = None
                    raise
                out, hidden = None, cause
                raise StageError('expect: invalid_or_protected_inputs', EXIT_CONFIG) from None
            except Exception as cause:
                discard_own_verdict(cand_out, result_name, protected_paths=argv, config_hint=cfg_file)
                out, hidden = None, cause
                raise StageError('expect: invalid_or_protected_inputs', EXIT_CONFIG) from None
        if diagnostic_mode:
            out = _diagnostic_output(args)
            try:
                diagnostic_cfg, diagnostic_cfg_sha = _diagnostic_prepare(args, out)
            except Exception as cause:
                discard_own_verdict(out, result_name, protected_paths=argv, config_hint=args.config)
                out, hidden = None, cause
                raise StageError("invalid diagnostic inputs", EXIT_CONFIG) from None
        if audit_mode:
            from . import constraint_audit
            out = out if out is not None else Path.cwd() / ".sxc"
            try:
                args._constraint_audit_replay_raw = constraint_audit.prepare_run(args, out)
            except StageError:
                discard_own_verdict(out, result_name, protected_paths=argv, config_hint=args.config)
                out = None  # Writing an error result must not overwrite the aliased source.
                raise
        if stage in {"cube-replay", "tlp", "shacl-corpus"}:
            # These stages have a fixed standalone output location even when
            # operational configuration is rejected before module dispatch.
            out = out if out is not None else Path.cwd() / ".sxc"
            sxc.ensure_out(out)
            discard(out, result_name)
        if stage != 'expect':
            cfg_file = config_path(stage, args.config)
        sxc.no_universe(args, cfg_file)
        if out is None:
            out = (cfg_file.resolve().parent if cfg_file else Path.cwd()) / ".sxc"
        if stage == 'expect' and not _expect_verified(expect_cfg, expect_cfg_sha):
            raise StageError('expect: configuration_changed', EXIT_CONFIG)
        sxc.ensure_out(out)
        if stage == 'expect' and not _expect_verified(expect_cfg, expect_cfg_sha):
            raise StageError('expect: configuration_changed', EXIT_CONFIG)
        discard(out, result_name)
        inputs = {}
        if cfg_file is not None:
            before = hashlib.sha256(cfg_file.read_bytes()).hexdigest()
            if stage == 'expect':
                if before != expect_cfg_sha:
                    raise StageError('expect: configuration_changed', EXIT_CONFIG)
                cfg = expect_cfg
            elif diagnostic_mode and stage == "grain":
                if before != diagnostic_cfg_sha:
                    raise StageError("--config: the configuration changed while the stage was starting", EXIT_CONFIG)
                cfg = diagnostic_cfg
            else:
                cfg = config.load(cfg_file)
            cfg, inputs = sxc.recorded_inputs(cfg, cfg_file, before, args, module=OPTIONAL[stage])
        revision_start = provenance.begin(None if diagnostic_mode else cfg, result_name)
        origin_start = origin.begin(None if diagnostic_mode else cfg, result_name, out)
        mod = importlib.import_module(f"semantic_crosscheck.{OPTIONAL[stage]}")
        if stage == "grain":
            args._diagnostic_configuration_sha = diagnostic_cfg_sha
        res = stops.run(stage, args, mod.run, cfg, args, out)
        if stage == 'expect' and any(getattr(c, 'spec_source', None) is not None for g in cfg.gold for c in g.expect):
            if hashlib.sha256(Path(cfg.path).read_bytes()).hexdigest() != expect_cfg_sha:
                raise StageError('expect: configuration_changed', EXIT_CONFIG)
        if stage == "grain":
            if (hashlib.sha256(Path(cfg.path).read_bytes()).hexdigest() != diagnostic_cfg_sha
                    or res.inputs.get("grain_config_sha256") != diagnostic_cfg_sha):
                raise StageError("--config: the configuration changed while the stage ran", EXIT_CONFIG)
        if stage not in {"cube-replay", "tlp", "shacl-corpus"} and not audit_mode and not diagnostic_mode:
            sources = res.inputs.get('spec_sources') if stage == 'expect' else None
            rules_sha = res.inputs.get('data_rules_sha256') if stage == 'data-rules' else None
            res.inputs = inputs
            if sources is not None:
                res.inputs['spec_sources'] = sources
            if rules_sha is not None:
                res.inputs['data_rules_sha256'] = rules_sha
        if stage == "grain":
            res.inputs["configuration"] = inputs
        if stage == "knowledge-evolution":
            res.inputs = {'knowledge_evolution': res.inputs['knowledge_evolution']}
        if stage in ("morph-kgc", "odcs", "ossie", "pgvector-defaults"):
            key = stage.replace("-", "_")
            res.inputs = {key: res.inputs[key]}
        if "universe" in inputs:      # `universes` looks for the selection here, in the result of every stage
            res.inputs = {**res.inputs, "universe": inputs["universe"]}
        res = provenance.finish(None if diagnostic_mode else cfg, res, revision_start)
        res = origin.finish(None if diagnostic_mode else cfg, res, origin_start, out)
    except StageError as e:
        if out is None:
            discard_own_verdict(cand_out, result_name, protected_paths=argv, config_hint=args.config or sxc.DEFAULT_CONFIG)
        res = Result(result_name)
        where = {"command": stops.command(cli, stage), "takes_config": stage not in _STANDALONE_NO_CFG,
                 "cfg": cfg or diagnostic_cfg or expect_cfg}
        stop = stops.stopped(stage, args, hidden or e, **where)
        if audit_mode:
            res.inputs = {"constraint_audit": {"mode": "constraint_audit"}}
            res.add("stage", "error", stop.ref, reason="invalid_constraint_audit_inputs", **stop.names)
        elif diagnostic_mode:
            reason = "diagnostic_environment_missing" if e.exit_code == 3 else "invalid_diagnostic_inputs"
            res.add("stage", "error", stop.ref, reason=reason, **stop.names)
        elif stage == 'expect' and not expect_legacy_error and not _expect_legacy(expect_cfg, expect_cfg_sha):
            res._suppress_paths = True
            reason = 'expect_environment_unavailable' if e.exit_code == 3 else 'invalid_expect_inputs'
            res.add('stage', 'error', stop.ref, reason=reason, **stop.names)
        else:
            res.add("stage", "error", "", message=str(e), **getattr(e, "detail", {}))
            res._note_lines = getattr(e, "lines", ())      # a StageError may bring its own lines, detail and next step
            stop = None   # the text above names the cause
        res.next_safe_action = stop.next_step if stop else (getattr(e, "next_action", "")
                                                            or stops.next_step(stage, args, str(e), **where))
        path = ((sxc._write(res, out) if expect_legacy_error and expect_cfg is None else
                 _expect_write(res, out, expect_cfg, expect_cfg_sha)) if stage == 'expect' else
                _diagnostic_write(res, out, args) if diagnostic_mode else sxc._write(res, out))
        print(sxc._summary(res, path, args.quiet), file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        res = Result(result_name)
        if audit_mode:
            res.inputs = {"constraint_audit": {"mode": "constraint_audit"}}
        res.add("stage", "error", "", reason="interrupted")
        if stage == 'expect' and not _expect_legacy(expect_cfg, expect_cfg_sha):
            res._suppress_paths = True
        res.next_safe_action = "the run was interrupted before it finished: rerun this stage"
        path = (_expect_write(res, out, expect_cfg, expect_cfg_sha) if stage == 'expect' else
                _diagnostic_write(res, out, args) if diagnostic_mode else sxc._write(res, out))
        print(sxc._summary(res, path, args.quiet), file=sys.stderr)
        return EXIT_FAIL
    except Exception as e:  # noqa: BLE001 - unexpected failure: keep only the type and SQLSTATE in the result file
        res = Result(result_name)
        if audit_mode:
            res.inputs = {"constraint_audit": {"mode": "constraint_audit"}}
            res.add("stage", "error", "", reason="constraint_audit_error")
        elif diagnostic_mode:
            res.add("stage", "error", "", reason="diagnostic_error")
        elif stage == 'expect' and not _expect_legacy(expect_cfg, expect_cfg_sha):
            res._suppress_paths = True
            res.add('stage', 'error', '', reason='expect_error')
        else:
            res.add("stage", "error", "", exception=type(e).__name__, sqlstate=sxc._db_error_code(e))
            sxc._crash_note(e)
        path = (_expect_write(res, out, expect_cfg, expect_cfg_sha) if stage == 'expect' else
                _diagnostic_write(res, out, args) if diagnostic_mode else sxc._write(res, out))
        print(sxc._summary(res, path, args.quiet), file=sys.stderr)
        return EXIT_FAIL
    stop = stops.after_run(stage, args, res, stops.command(cli, stage), cfg)
    if stop is not None:
        res.next_safe_action = stop.next_step
    path = (_expect_write(res, out, expect_cfg, expect_cfg_sha) if stage == 'expect' else
            _diagnostic_write(res, out, args) if diagnostic_mode else res.write(out))
    print(sxc._summary(res, path, args.quiet))
    return res.exit_code()
