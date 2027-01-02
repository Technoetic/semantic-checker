"""Every optional stage: a pass says what it does not show, and docs/reference/cli.md says what the stage can find.

Why: until v0.67.0, 16 of the 41 optional stages could end with a bare PASS, which reads as more than it is, and no page
said which of them can find a mistake of the user at all. Here every optional stage that needs no server and no other
program runs with an input that passes, and with a planted mistake if the table of the page says that it finds one.

Pure Python over the demo configuration and the examples; no server is needed.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import re
import shutil
import unittest
from types import SimpleNamespace
from unittest import mock

import pgfixture
import sxc
from test_optional_stages import DemoCase
from semantic_crosscheck import astra_spec, config, pair_binding, stage_maturity, stage_rdfunit
from semantic_crosscheck.result import Result, inputs_fingerprint

EXAMPLES = pgfixture.ROOT / "examples"
CORE = {"doctor", "demo", "build", "reason", "cube", "verify", "report", "cube-install"}
OPTIONAL = [stage for stage in sxc.STAGES if stage not in CORE]
# The optional stages that this module cannot run, and what each needs, as the table of the page names it.
NEEDS = {"counterexample": "PostgreSQL", "cube-replay": "PostgreSQL", "tlp": "PostgreSQL", "expect": "PostgreSQL",
         "grain": "PostgreSQL", "data-rules": "PostgreSQL", "measure-oracle": "PostgreSQL", "plan-compare": "PostgreSQL",
         "rdfunit": "PostgreSQL", "check-model": "PostgreSQL", "ontop": "Ontop", "robot": "ROBOT", "shacl-corpus": "Jena",
         "morph-kgc": "Morph-KGC"}
PACKAGES = {"sql-structure": "pglast", "shacl-repair": "pyshacl"}      # Python packages that only some installations have
# Where a planted mistake is found by a stage that this module cannot run.
FOUND_IN = {"counterexample": "test_counterexample_pg", "expect": "test_expect_pg", "grain": "test_grain_pg",
            "data-rules": "test_data_rules_pg", "measure-oracle": "test_measure_oracle_pg", "rdfunit": "test_v0500_upgrades",
            "check-model": "test_check_model_pg", "ontop": "test_ontop", "robot": "test_robot_cli"}

DECISIONS = """
[decisions.agg]
[decisions.agg.options.sum]
[decisions.agg.options.max]
excluded = "a maximum is no total"

[claims]
sources = [{{ id = "spec", file = "spec.txt", sha256 = "{digest}" }}]

[[findings]]
id = "f1"
claim = "Firm orders are those with status FIRM"
[[findings.evidence]]
artifact = "gold:q05_firm_window"
source = "spec"
quote = {{ exact = "{quote}" }}

[universes.base]
decisions = {{ agg = "sum" }}
"""
SPEC = "The firm orders are the orders whose status is FIRM.\n"
SSSOM = ("#mapping_set_id: https://example.org/m/1\n#license: https://creativecommons.org/publicdomain/zero/1.0/\n#curie_map:\n"
         "#  ex: https://example.org/a/\n#  fx: https://example.org/b/\n"
         "subject_id\tsubject_label\tpredicate_id\tobject_id\tobject_label\tmapping_justification\tconfidence\n"
         "ex:part\tpart\tskos:exactMatch\tfx:item\titem\tsemapv:{how}\t0.9\n")
DISTANCE = "SELECT id FROM t WHERE embedding <-> '[1,2,3]' < 0.5 ORDER BY embedding <-> '[1,2,3]' LIMIT 5;\n"
PGVECTOR = {"version": 1, "extversion": "1.0.0", "settings": {
    "hnsw.iterative_scan": {"setting": "strict_order", "boot_val": "strict_order", "source": "default"},
    "ivfflat.probes": {"setting": "-1", "boot_val": "-1", "source": "default"}}}
AUDITED = {       # the options of self-audit that judge a file, each with one that passes
    "--ddl-equivalence": {"version": 1, "evolution_ddl": ["CREATE TABLE t (id INT PRIMARY KEY);",
                                                          "ALTER TABLE t ADD COLUMN qty INT NOT NULL DEFAULT 0;"],
                          "fresh_ddl": "CREATE TABLE t (id INTEGER PRIMARY KEY, qty INTEGER NOT NULL DEFAULT 0);"},
    "--refutation-audit": {"version": 1, "observed_branches": [["b1", "b2"]] * 65, "declared_branches": ["b1", "b2"],
                           "fixtures": [{"branches": ["b1", "b2"], "ref_rows": 2, "cand_rows": 2}]},
    "--epistemic-contracts": {"version": 1, "two_stage_merge": {"stages": {"primary": "ok", "secondary": "ok"},
                                                                "items": [{"found_by": "both"}]}},
    "--control-balance": {"seed": 7, "balance": {"c": {"targets_mean": 1.0, "controls_mean": 1.0, "targets_std": 1.0,
                                                       "controls_std": 1.0}}},
    "--representation-audit": {"vectors": [[1.0, 2.0], [3.0, -1.0]], "weights_loaded": True},
    "--query-provenance": {"truncated": False, "tables": {"t": "b1"}, "provenance": [
        {"build_id": "b1", "retrieved_at": "2026-12-20T00:00:00Z", "license": "MIT"}]},
}
SIGNED = """version = 1
[source]
schemas = ["s"]
[entities.item]
table = "s.item"
key = ["id"]
[[gold]]
id = "q01"
sql = "q01.sql"
key = ["id"]
[gold.cube_query]
dimensions = ["item.id"]
[gold.map]
id = "item.id"
"""


class OptionalCase(DemoCase):
    """Starts a stage with or without the configuration of the project."""

    def json(self, name: str, value) -> str:
        return str(self.file(name, json.dumps(value)))

    def start(self, stage: str, *argv) -> tuple[int, str]:
        """(exit code, console text) of a stage that gets exactly these arguments and the output folder."""
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sxc.main([stage, *map(str, argv), "--out", str(self.out)])
        return code, text.getvalue()

    def decided(self, name: str, quote: str = "whose status is FIRM") -> str:
        """A project whose measure refers to a decision and whose finding quotes a file."""
        self.fresh(name)
        self.file("spec.txt", SPEC)
        self.edit(("[measures.firm_open]\n", '[measures.firm_open]\ndecision = "agg.sum"\n'),
                  append=DECISIONS.format(digest=hashlib.sha256(SPEC.encode()).hexdigest(), quote=quote))
        return self.cfg_path

    def signed(self, name: str, kind: str = "integer") -> tuple:
        """A small project with a Cube model and a list of the columns that its gold query returns."""
        self.fresh(name)
        self.file("q01.sql", "SELECT 1 AS id\n")
        cfg = self.file("signed.toml", SIGNED)
        self.file(".sxc/cube/model.json", json.dumps({"cubes": [{"name": "item", "dimensions": [
            {"name": "id", "type": "number", "sql": "{CUBE}.id", "primary_key": True}]}]}))
        catalog = self.json("catalog.json", {"schema_version": 1, "gold": {"q01": {
            "key": ["id"], "columns": [{"name": "id", "type": kind, "nullable": False}]}}})
        return "--config", cfg, "--catalog", catalog


def passing(case: OptionalCase):
    """(stage, arguments, exit code) for every kind of run of an optional stage that needs nothing else."""
    cfg = ("--config", case.cfg_path)
    preflight = EXAMPLES / "semantic-preflight"
    yield "semantic-preflight", ("--config", preflight / "crosscheck.toml", "--contract", preflight / "contract.json",
                                 "--plan", preflight / "plan.json"), 0
    yield "sql-structure", ("--sql", EXAMPLES / "sql-structure/half-open.sql",
                            "--expect", EXAMPLES / "sql-structure/half-open.expect.json"), 0
    whole = 0 if importlib.util.find_spec("pyoxigraph") else 1               # without it contracts:graph_digest is not_run
    yield "contracts", (*cfg, "--snapshot", case.tmp / "lock.json"), whole
    yield "contracts", (*cfg, "--check", case.tmp / "lock.json"), whole
    yield "contracts", (*cfg, "--move", case.tmp / "lock.json", "--gold-id", "q03_stock", "--to-sql", "gold/q03_stock.sql"), 0
    yield "knowledge-evolution", (), 0
    yield "knowledge-evolution", ("--history",), 0
    yield "shacl-repair", ("--spec", EXAMPLES / "shacl-repair/valid.json"), 0
    yield "boundary-schema", ("--spec", EXAMPLES / "boundary-schema/integer.json"), 0
    yield "mapping-evidence", ("--spec", EXAMPLES / "mapping-evidence/synthetic.json"), 0
    yield "error-report", ("--spec", EXAMPLES / "error-report/errors.json"), 0
    yield "oracle-ledger", ("--ledger", case.json("ledger.json", {"schema": 1, "runs": [{
        "oracle": "jena", "pinned_version": "6.3.0", "command": ["shacl"],
        "attempts": [{"status": "accepted", "duration_ms": 10, "gate": "pass"}]}]})), 0
    yield "shacl12-profile", ("--declaration", case.json("profile.json", {"schema": 1, "profiles": [
        {"id": "p", "imports": [], "shapes_defined": ["s1"], "shapes_used": ["s1"]}], "inference_rules": [
        {"id": "r", "source_rule": "s1", "produced_triples": 3}], "node_expressions": [{"id": "e", "status": "accepted"}]})), 0
    yield "sssom", ("--mappings", case.file("good.sssom.tsv", SSSOM.format(how="ManualMappingCuration"))), 0
    yield "change-audit", ("--shapes", case.file("shapes.ttl",
        "@prefix sh: <http://www.w3.org/ns/shacl#> .\n"
        "<http://example.com/S> a sh:NodeShape ; sh:targetClass <http://example.com/Person> .\n")), 0
    yield "pgvector-defaults", ("--show", case.json("show.json", PGVECTOR), "--sql", case.file(
        "vector.sql", "SELECT id FROM t ORDER BY embedding <-> '[1,2,3]' LIMIT 5;\n")), 0
    yield "odcs", (*cfg, "--export", case.tmp / "contract.yaml"), 1                       # its lint needs a program
    yield "ossie", (*cfg, "--export", case.tmp / "model.yaml"), 0
    yield "okf", (*cfg, "--export", case.tmp / "bundle", "--select", "q01_explosion"), 0
    yield "okf", (*cfg, "--import-preview", case.tmp / "bundle"), 0
    yield "census", (*cfg, "--root", case.project), 0
    yield "impact", (*cfg, "--config-new", case.cfg_path), 0

    for arguments in (), ("--stratified-falsify",), ("--sql-anti-cheat", *cfg), ("--shacl-preflight", *cfg):
        yield "self-audit", arguments, 0
    for option, document in AUDITED.items():
        yield "self-audit", (option, case.json("audited.json", document)), 0

    case.pipeline()
    commitment = case.tmp / "commit.json"
    yield "guardrail", ("commit", *cfg, "--receipt", commitment), 0
    yield "guardrail", ("receipt", *cfg, "--commit", commitment), 0
    yield "self-audit", ("--seam-check", *cfg), 0
    yield "self-audit", ("--revisit-before", case.out / "build/result.json", "--revisit-after", case.out / "build/result.json"), 0
    case.start("report", *cfg)
    yield "report-audit", cfg, 0

    case.edit(("min_exclusive = 0", "min_exclusive = 0\nmax_inclusive = 100"))
    case.file("gold/q04_depth_histogram.sql", "SELECT line_no, sum(qty_per) AS total FROM sxc_demo.bom_line l WHERE qty_per <= 100 "
                                              "GROUP BY line_no\n")
    yield "constant-sensitivity", cfg, 0

    yield "signature", case.signed("signed"), 0

    case.fresh("pairs")
    case.edit(append="\n[pairs]\nbind = true\n")
    case.pipeline()
    loaded = config.load(case.cfg_path)
    case.file(".sxc/build/shapes.ttl", "synthetic\n")
    case.file(".sxc/cube/model.json", "{}\n")
    for stage in ("build", "reason", "cube", "verify"):
        pair_binding.write_source(loaded, case.out, stage, inputs_fingerprint(loaded))
    yield "pairs", ("--config", case.cfg_path), 0

    decided = ("--config", case.decided("decided"))
    yield "decisions", decided, 0
    yield "claims", (*decided, "--write-lock", case.tmp / "claims.json"), 1                # nothing is pinned yet
    yield "claims", (*decided, "--lock", case.tmp / "claims.json"), 0
    recorded = Result("verify", inputs={"universe": astra_spec.universe_info(config.load(case.cfg_path), "base")})
    recorded.add("v1:q01_explosion", "pass")
    recorded.write(case.tmp / "universes/base")
    yield "universes", (*decided, "--out-root", case.tmp / "universes"), 0

    case.fresh("challenge")
    text = "schema_version = 1\nallowed_assumptions = []\n"
    digest = hashlib.sha256(case.file("challenge.toml", text).read_bytes()).hexdigest()
    case.edit(append=f'\n[challenge]\nspec = "challenge.toml"\nsha256 = "{digest}"\n')
    yield "challenge", ("build", "--config", case.cfg_path), 0
    yield "challenge", ("manifest", "--config", case.cfg_path), 0
    yield "challenge", ("verify", "--config", case.cfg_path), 1                            # no stage has run


def mistakes(case: OptionalCase):
    """(stage, arguments, id of the check that fails) for a mistake that the stage has to find."""
    cfg = ("--config", case.cfg_path)
    case.start("contracts", *cfg, "--snapshot", case.tmp / "lock.json")
    case.edit(("'FIRM'", "'PLANNED'"), path=case.project / "gold/q05_firm_window.sql")
    yield "contracts", (*cfg, "--check", case.tmp / "lock.json"), "contracts:drift"

    case.fresh("name")
    case.file("tests/q01_explosion.sql", "SELECT 1\n")
    yield "census", ("--config", case.cfg_path, "--root", case.project), "census:name_collision"

    case.fresh("limits")
    case.edit(("min_exclusive = 0", "min_exclusive = 0\nmax_inclusive = 0"))
    yield "self-audit", ("--shacl-preflight", "--config", case.cfg_path), "self_audit:shacl_preflight"
    case.fresh("random")
    case.edit(("status = 'FIRM'", "status = 'FIRM' AND random() < 2"), path=case.project / "gold/q05_firm_window.sql")
    yield "self-audit", ("--sql-anti-cheat", "--config", case.cfg_path), "self_audit:sql_anti_cheat"
    forgotten = {**AUDITED["--ddl-equivalence"], "evolution_ddl": ["CREATE TABLE t (id INT PRIMARY KEY);",
                                                                   "ALTER TABLE t ADD COLUMN qty INT DEFAULT 0;"]}
    yield "self-audit", ("--ddl-equivalence", case.json("ddl.json", forgotten)), "self_audit:ddl_equivalence"

    preflight = case.tmp / "semantic-preflight"
    shutil.copytree(EXAMPLES / "semantic-preflight", preflight)
    case.edit(('agg = "sum"', 'agg = "max"'), path=preflight / "crosscheck.toml")
    yield "semantic-preflight", ("--config", preflight / "crosscheck.toml", "--contract", preflight / "contract.json",
                                 "--plan", preflight / "plan.json"), "contract_000"
    text = (EXAMPLES / "sql-structure/half-open.sql").read_text(encoding="utf-8")
    yield "sql-structure", ("--sql", case.file("closed.sql", text.replace("< ", "<= ")),
                            "--expect", EXAMPLES / "sql-structure/half-open.expect.json"), "predicates"
    yield "signature", case.signed("text", kind="text"), "signature:mismatch"
    yield "pgvector-defaults", ("--show", case.json("show.json", PGVECTOR), "--sql", case.file("distance.sql", DISTANCE),
                                "--fail-on-warning"), "pgvector:distance_filter"
    yield "sssom", ("--mappings", case.file("lexical.sssom.tsv", SSSOM.format(how="LexicalMatching"))), "sssom:justification"
    yield "change-audit", ("--shapes", case.file("draft.ttl",
        "@prefix sh: <http://www.w3.org/ns/shacl#> .\n"
        "<http://example.com/S> a sh:NodeShape ; sh:uniqueValuesFor <http://example.com/email> .\n")), "change_audit:shacl_terms"


def with_engine_value() -> set:
    """The stages that config.md names as recording the hash of their own code. design.md names the same."""
    page = (pgfixture.ROOT / "skills/semantic-crosscheck/references/config.md").read_text(encoding="utf-8")
    design = (pgfixture.ROOT / "docs/design.md").read_text(encoding="utf-8")
    start = "Outside the pipeline, six of the stages that read a configuration"
    named, again = (set(re.findall(r"`([a-z][a-z-]*)`", text.split(start, 1)[1].split("of the others", 1)[0]))
                    for text in (page, design))
    if named != again or len(named) != 6:
        raise AssertionError(f"config.md names {sorted(named)} and design.md {sorted(again)}")
    return named


def has_engine_value(value) -> bool:
    """Whether the inputs of a result hold engine_sha256, at any depth."""
    return isinstance(value, dict) and ("engine_sha256" in value or any(map(has_engine_value, value.values())))


class OptionalPassTest(OptionalCase):
    def inputs(self, stage: str) -> dict:
        folder = stage if stage == "check-model" else stage.replace("-", "_")
        return json.loads((self.out / folder / "result.json").read_text(encoding="utf-8"))["inputs"]

    def test_every_run_says_what_it_does_not_show(self):
        """And its result records the version of the checking code exactly when config.md says so."""
        ran, named = set(), with_engine_value()
        for stage, argv, expected in passing(self):
            ran.add(stage)
            if stage in PACKAGES and not importlib.util.find_spec(PACKAGES[stage]):
                continue
            with self.subTest(stage=stage, arguments=[str(a) for a in argv if str(a).startswith("--") or str(a).isalpha()]):
                code, text = self.start(stage, *argv)
                self.assertEqual(code, expected, text)
                self.assertRegex(text, r"(?m)^\s*NOT PROVEN  \S")
                if any(str(argument) == "--config" for argument in argv):
                    self.assertEqual(has_engine_value(self.inputs(stage)), stage in named)
        self.assertEqual(sorted(ran), sorted(set(OPTIONAL) - set(NEEDS)), "a stage is neither started here nor listed in NEEDS")

    def test_the_other_stages_with_a_configuration_record_the_code_as_the_page_says(self):
        """These need a server or another program: their own work is left out here, and what is recorded around it stays."""
        spec = {"grain": EXAMPLES / "grain/contract.json", "measure-oracle": EXAMPLES / "measure-oracle/sum.json"}
        named, others = with_engine_value(), sorted(sxc.NEEDS_CONFIG & set(NEEDS))
        self.assertLessEqual(named, {*others, "okf", "check-model"})
        for stage in others:
            def run(_cfg, args, _out, name=stage.replace("-", "_")):
                res = Result(name, inputs={"grain_config_sha256": getattr(args, "_diagnostic_configuration_sha", "")})
                res.add("done", "pass")
                return res

            given = EXAMPLES / stage / "crosscheck.toml"
            argv = ["--config", given if given.is_file() else self.cfg_path]
            argv += ["--spec", spec[stage]] if stage in spec else ["--other-config", self.cfg_path] if stage == "robot" else []
            with self.subTest(stage=stage), mock.patch(f"semantic_crosscheck.{sxc.OPTIONAL[stage]}.run", run):
                code, text = self.start(stage, *argv)
                self.assertEqual(code, 0, text)
                self.assertEqual(has_engine_value(self.inputs(stage)), stage in named)
        code, text = self.start("check-model", "--config", EXAMPLES / "check-model/cube-check.toml")
        self.assertEqual(code, 3, text)                                             # without a server, and with its inputs
        self.assertEqual(has_engine_value(self.inputs("check-model")), "check-model" in named)

    def test_a_planted_mistake_is_found(self):
        for stage, argv, check in mistakes(self):
            if stage in PACKAGES and not importlib.util.find_spec(PACKAGES[stage]):
                continue
            with self.subTest(stage=stage, check=check):
                code, text = self.start(stage, *argv)
                self.assertEqual(code, 1, text)
                self.assertRegex(text, rf"(?m)^\s*FAIL\s+{re.escape(check)}\b")

    def test_a_count_of_rows_says_that_it_is_only_a_count(self):
        """rdfunit needs a database, but its own line does not depend on one."""
        cfg = self.cfg
        rows = {f"rdfunit:{e}": {"status": "pass", "count": 5, "minimum": 1} for e in cfg.entities}
        with mock.patch.object(stage_rdfunit.db, "connect"), mock.patch.object(stage_rdfunit.rdfunit, "run_tests", return_value=rows):
            res = stage_rdfunit.run(cfg, SimpleNamespace(minimum=1), self.out)
        self.assertEqual((res.status, len(res.not_proven)), ("pass", 1))
        self.assertIn("at least the minimum number of rows", res.not_proven[0])


def section() -> str:
    """The section about the optional stages in docs/reference/cli.md."""
    page = (pgfixture.ROOT / "docs/reference/cli.md").read_text(encoding="utf-8")
    return page.split('<a id="optional-stages"></a>')[1].split("\n## ", 2)[1]


def table() -> dict:
    """{stage: [what it reads, what it finds, what it needs, maturity]} of its table."""
    rows = re.findall(r"(?m)^\| `([a-z0-9-]+)` \| (.+) \|$", section())
    if len(rows) != len(dict(rows)):
        raise AssertionError("a stage stands in the table twice")
    return {stage: cells.split(" | ") for stage, cells in rows}


class TableTest(OptionalCase):
    """The table of the page against the stages, their maturity and the runs above."""

    def test_every_optional_stage_stands_in_it_with_its_maturity(self):
        self.assertEqual({stage: cells[3] for stage, cells in table().items()},
                         {stage: f"`{stage_maturity.REGISTRY[stage][0]}`" for stage in OPTIONAL})

    def test_it_says_what_a_stage_needs(self):
        for stage, (_reads, _finds, needs, _maturity) in table().items():
            with self.subTest(stage=stage):
                if stage in NEEDS:
                    self.assertIn(NEEDS[stage], needs)
                else:
                    self.assertNotRegex(needs, "PostgreSQL|Java|Node")
                self.assertIn(PACKAGES.get(stage, ""), needs.lower())

    def test_a_stage_that_makes_its_own_rows_asks_for_a_database_to_throw_away(self):
        """Such a stage takes no configuration, and its queries can still reach the real tables of the database."""
        own_rows = {stage for stage in OPTIONAL if NEEDS.get(stage) == "PostgreSQL" and stage not in sxc.NEEDS_CONFIG}
        self.assertEqual({stage for stage, cells in table().items() if "버려도 되는 PostgreSQL 데이터베이스" in cells[2]},
                         own_rows - {"check-model"})

    def test_an_option_that_stands_in_it_exists_and_is_run_here(self):
        """The row of self-audit names options; each one finds its planted mistake above."""
        named = set(re.findall(r"`(--[a-z-]+)`: ", table()["self-audit"][1]))
        self.assertEqual(named, {argv[0] for stage, argv, _check in mistakes(self) if stage == "self-audit"})

    def test_a_stage_that_finds_something_has_a_planted_mistake(self):
        rows = table()
        found = [stage for stage, (_reads, finds, _needs, _maturity) in rows.items() if not finds.startswith("없음: ")]
        self.assertEqual(set(found), {stage for stage, _argv, _check in mistakes(self)} | set(FOUND_IN))
        self.assertEqual(list(rows)[:len(found)], found, "the stages that find something come first")
        for number in f"선택 단계는 {len(rows)}개", f"표의 위쪽 {len(found)}개", f"{len(rows) - len(found)}개는 그런 잘못을 찾지 못하며":
            self.assertIn(number, section())
        for stage, module in FOUND_IN.items():
            self.assertIn(stage, NEEDS)
            self.assertTrue((pgfixture.ROOT / f"tests/{module}.py").is_file(), module)


if __name__ == "__main__":
    unittest.main()
