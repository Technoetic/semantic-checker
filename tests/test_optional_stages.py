"""Optional stages that gave a wrong answer or could never pass: challenge, impact, census, constant-sensitivity.

Why: on 27 December 2026 the optional stages were run on ordinary projects. `challenge verify` asked for a SHACL check
of a rule that has no SHACL form, so it could not pass for the demo. `impact` called stages reusable that `report` then
refused. `census` failed because of a second configuration file in a folder `tests`. `constant-sensitivity` failed for a
gold query that states a limit itself, and passed when it had looked at nothing. Each class below holds both sides: the
ordinary case that has to pass, and the planted mistake or gap that still has to be named.

Pure Python over the demo configuration with synthetic stage results; no server is needed.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import challenge_contract, config, report, spanner_cg, stage_reason
from semantic_crosscheck.result import Result, inputs_fingerprint

DEMO = pgfixture.ROOT / "demo"
STAGES = ("build", "reason", "cube", "verify")


class DemoCase(unittest.TestCase):
    """A copy of the demo configuration in a temporary folder, and the stages started like a user starts them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()          # macOS reaches its temporary folder through a link, which okf refuses
        no_server = mock.patch.dict(os.environ)
        no_server.start()
        self.addCleanup(no_server.stop)
        for name in ("SXC_PG_DSN", "SXC_PG_OWNER_DSN"):   # `report` would compare a database, and there is none here
            os.environ.pop(name, None)
        self.fresh("project")

    def fresh(self, name: str):
        """From here on, the test works in a new copy of the demo in a folder with this name."""
        self.project = self.tmp / name
        shutil.copytree(DEMO, self.project)
        self.cfg_path = self.project / "crosscheck.toml"
        self.out = self.project / ".sxc"

    @property
    def cfg(self):
        return config.load(self.cfg_path)

    def edit(self, *pairs, append="", path=None):
        """Replace texts of the configuration, each of which has to be there exactly once."""
        path = path or self.cfg_path
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        path.write_text(text + append, encoding="utf-8", newline="\n")

    def file(self, name: str, text: str) -> Path:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def stage(self, *argv, config=None):
        """(exit code, console text) of a stage that uses the configuration of the project, or another one."""
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sxc.main([argv[0], *map(str, argv[1:]), "--config", str(config or self.cfg_path), "--out", str(self.out)])
        return code, text.getvalue()

    def result(self, stage: str) -> dict:
        """The result.json of a stage, with its checks by id under `by_id`."""
        doc = json.loads((self.out / stage.replace("-", "_") / "result.json").read_text(encoding="utf-8"))
        return {**doc, "by_id": {c["id"]: c for c in doc["checks"]}}

    def pipeline(self, leave_out=()):
        """Results of the four pipeline stages as they are after a complete run in which everything passed."""
        cfg = self.cfg
        checks = {"build": [f"closure:{h}" for h in cfg.hierarchies] + [f"shape:{s.id}" for s in cfg.shapes],
                  "reason": list(stage_reason.expected_checks(cfg, stage_reason.PARTS)),
                  "cube": ["cube:model"],
                  "verify": [f"v1:{g.id}" for g in cfg.gold] + [f"v3:closure_oracle:{h}" for h in cfg.hierarchies]}
        for stage in STAGES:
            res = Result(stage, inputs=inputs_fingerprint(cfg))
            for check_id in checks[stage]:
                if f"{stage}/{check_id}" not in leave_out:
                    res.add(check_id, "pass")
            res.write(self.out)


class ChallengeTest(DemoCase):
    """`challenge verify` asks for the checks that the stages really make for a configuration."""

    def pinned(self):
        """[challenge] with a file that allows every assumption and every dependency that is there."""
        cfg = self.cfg
        text = "schema_version = 1\nallowed_assumptions = " + json.dumps(sorted(report.ASSUMPTION_CODES)) + "\n"
        for row in challenge_contract.observed_dependencies(cfg, self.out):
            text += f'\n[[dependencies]]\nname = "{row["name"]}"\nversion = "{row["version"]}"\n'
        spec = self.file("challenge.toml", text)
        digest = hashlib.sha256(spec.read_bytes()).hexdigest()
        self.edit(append=f'\n[challenge]\nspec = "challenge.toml"\nsha256 = "{digest}"\n')

    def verified(self, leave_out=()):
        """challenge verify after a complete run; returns (exit code, console text, result)."""
        self.pipeline(leave_out)
        self.stage("report", "--permitted-assumptions", ",".join(sorted(report.ASSUMPTION_CODES)))
        self.assertEqual(self.stage("challenge", "build")[0], 0)
        code, text = self.stage("challenge", "verify")
        return code, text, self.result("challenge")

    def test_the_demo_with_its_sql_rule_passes_all_five_checks(self):
        self.assertTrue(any(s.sql_violation for s in self.cfg.shapes))
        self.pinned()
        code, text, res = self.verified()
        self.assertEqual({c["id"]: c["status"] for c in res["checks"]},
                         {f"challenge:{n}": "pass" for n in ("sources", "statement", "assumptions", "dependencies", "manifest")}, text)
        self.assertEqual(code, 0)
        self.assertIn("NOT PROVEN  challenge:statement: looks whether every expected check is in the stage results, not "
                      "whether it passed", text)

    def test_a_check_that_is_not_there_is_named(self):
        self.pinned()
        # the rule in SQL is still covered: by the check of `build`, the only stage that evaluates it
        for missing in ("build/shape:open_le_total", "reason/shacl:qty_positive", "verify/v1:q01_explosion",
                        "build/closure:has_component"):
            with self.subTest(missing=missing):
                code, text, res = self.verified(leave_out=(missing,))
                statement = res["by_id"]["challenge:statement"]
                self.assertEqual((code, statement["status"], statement["detail"]["missing_ids"]), (1, "fail", [missing]))
                self.assertIn(f"next: these checks were left out or are not in the stage results: {missing}", text)

    def narrowed(self, stage, keep, *left_out, reason="excluded_by_only"):
        """The result of a stage as an option that narrows it leaves it: `keep` says which checks ran."""
        path = self.out / stage / "result.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        res = Result(stage, inputs=doc["inputs"])
        for check in doc["checks"]:
            if keep(check["id"]):
                res.add(check["id"], check["status"], check["config_ref"], **check["detail"])
        for check_id in left_out:
            res.add(check_id, "not_run", reason=reason)
        res.write(self.out)

    def test_a_part_that_an_option_left_out_is_named(self):
        """`verify --only v1` made every expected v1 check, so the stage passed although V2, V3 and V4 had not run."""
        self.pinned()
        first = "v1:q01_explosion"
        others = [f"v1:{g.id}" for g in self.cfg.gold if g.id != "q01_explosion"]
        rules = [f"reason/shacl:{s.id}" for s in self.cfg.shapes if not s.sql_violation]
        for case, narrow, missing in (
                ("verify --only v1", ("verify", lambda c: c.startswith("v1:"), "scope:v2", "scope:v3", "scope:v4"),
                 ["verify/scope:v2", "verify/scope:v3", "verify/scope:v4"]),
                ("verify --only v2", ("verify", lambda c: False, "scope:v1", "scope:v3", "scope:v4"),
                 [f"verify/{c}" for c in (first, *others, "scope:v1", "scope:v3", "scope:v4")]),
                ("reason --only owl", ("reason", lambda c: not c.startswith("shacl:"), "scope:shacl"), [*rules, "reason/scope:shacl"]),
                ("reason --only shacl", ("reason", lambda c: c.startswith("shacl:"), "scope:owl"), ["reason/scope:owl"])):
            with self.subTest(case=case):
                self.assertEqual(self.verified()[0], 0)
                self.narrowed(*narrow)
                code, text = self.stage("challenge", "verify")
                detail = self.result("challenge")["by_id"]["challenge:statement"]["detail"]
                self.assertEqual((code, sorted(detail["missing_ids"]), detail["missing_check_id"]), (1, sorted(missing), len(missing)))
                self.assertIn("next: these checks were left out or are not in the stage results: ", text)
                self.assertIn("without --only, --gold and --hierarchy, then rerun `sxc.py challenge verify`", text)
        with self.subTest(case="verify --gold q01_explosion"):          # each query once, as the check it did not get
            self.verified()
            self.narrowed("verify", lambda c: c not in others, *(f"scope:gold:{c[3:]}" for c in others), reason="excluded_by_gold")
            self.assertEqual(self.stage("challenge", "verify")[0], 1)
            self.assertEqual(self.result("challenge")["by_id"]["challenge:statement"]["detail"]["missing_ids"],
                             [f"verify/{c}" for c in others])
        with self.subTest(case="build --hierarchy another"):
            self.verified()
            self.narrowed("build", lambda c: not c.startswith("closure:"), "closure:has_component", reason="excluded_by_option")
            self.assertEqual(self.stage("challenge", "verify")[0], 1)
            self.assertEqual(self.result("challenge")["by_id"]["challenge:statement"]["detail"]["missing_ids"],
                             ["build/closure:has_component"])

    def test_a_check_that_ran_and_did_not_pass_is_not_missing(self):
        """The stage does not judge results: that is what report does."""
        self.pinned()
        self.verified()
        for check_id, status, reason in (("v4:measure_agg_to_max:on_hand", "fail", "survived"), ("v1:q01_explosion", "fail", ""),
                                         ("v3:closure_oracle:has_component", "not_run", "oracle_limit"),
                                         ("v4:dated_shift_one_day:firm_open_dated", "not_run", "suite_incomplete")):
            with self.subTest(check=check_id):
                self.pipeline()
                path = self.out / "verify" / "result.json"
                res = Result("verify", inputs=json.loads(path.read_text(encoding="utf-8"))["inputs"])
                for g in self.cfg.gold:
                    if f"v1:{g.id}" != check_id:
                        res.add(f"v1:{g.id}", "pass")
                res.add(check_id, status, reason=reason)
                res.write(self.out)
                self.assertEqual(self.stage("challenge", "verify")[0], 0)

    def test_a_catalog_that_is_not_there_stops_the_stage(self):
        """`--catalog typo.json` was ignored: the stage passed and said that no catalog snapshot was supplied."""
        self.pinned()
        self.verified()
        folder = self.project / "folder"
        folder.mkdir()
        for action in ("build", "verify"):
            for value, step in ((self.project / "typo.json", "--catalog: there is no such file or directory. Check the path"),
                                (folder, "--catalog: refused."), ("", "")):
                with self.subTest(action=action, value=str(value)[-9:]):
                    code, text = self.stage("challenge", action, "--catalog", value)
                    self.assertEqual(code, 2, text)
                    self.assertIn(f"next: {step}", text)
        self.assertEqual(self.stage("challenge", "verify")[0], 0)                     # without the option nothing changes
        gold = {g.id: {"columns": [{"name": name, "type": "text", "nullable": False} for name in g.map]} for g in self.cfg.gold}
        catalog = self.file("catalog.json", json.dumps({"schema_version": 1, "gold": gold}))
        for action in ("build", "verify"):
            code, text = self.stage("challenge", action, "--catalog", catalog)
            self.assertEqual(code, 0, text)

    def test_a_mistake_in_the_challenge_file_is_not_called_one_of_crosscheck_toml(self):
        """crosscheck.toml holds only `spec` and `sha256`; the message named entries that it does not have."""
        column = 'columns = [{ name = "part_id", type = "text", nullable = false }]'
        gold = f'[[statement.gold]]\nid = "q03_stock"\nkey = ["part_id"]\n{column}\n'
        cases = {"right": (gold, ""),
                 "plain column names": (gold.replace(column, 'columns = ["part_id"]'),
                                        " at statement.gold[0]: each column needs exactly name, type and nullable"),
                 "an unknown dependency": ('[[dependencies]]\nname = "secret"\n',
                                           " at dependencies[0]: name must be a unique dependency from the closed list"),
                 "an unknown assumption": ('allowed_assumptions = ["secret"]\n', ": allowed_assumptions names an unknown assumption code"),
                 "no TOML": ("secret = [", ": it is no valid TOML")}
        for number, (case, (text, words)) in enumerate(cases.items()):
            with self.subTest(case=case):
                self.fresh(f"spec{number}")
                spec = self.file("challenge.toml", "schema_version = 1\n" + text)
                self.edit(append=f'\n[challenge]\nspec = "challenge.toml"\nsha256 = "{hashlib.sha256(spec.read_bytes()).hexdigest()}"\n')
                code, shown = self.stage("challenge", "build")
                self.assertEqual(code, 2 if words else 0, shown)
                if words:
                    self.assertIn(f"next: the file of [challenge] spec is refused{words}. Correct it and write its new SHA-256 into "
                                  "[challenge] sha256, then rerun the stage\n", shown)
                    self.assertNotIn("in crosscheck.toml is refused", shown)
                self.assertNotIn("secret", shown)
        self.edit((hashlib.sha256(spec.read_bytes()).hexdigest(), "ab"))                # this one is in crosscheck.toml
        self.assertIn("next: [challenge.sha256] in crosscheck.toml is refused: ", self.stage("challenge", "build")[1])
        page = (pgfixture.ROOT / "docs" / "challenge-contract.md").read_text(encoding="utf-8")
        example = next(block for block in page.split("```toml\n")[1:] if "[[statement.gold]]" in block).split("```")[0]
        challenge_contract.parse_challenge(example.encode("utf-8"), config.load(DEMO / "crosscheck.toml"))

    def test_property_pairs_are_expected_only_where_reason_compares_them(self):
        want = lambda: challenge_contract.expected_statement(self.cfg)["required"]["reason"]   # noqa: E731
        plain = ["shacl:child_exists", "shacl:qty_positive", "shacl:stock_nonnegative"]
        self.assertEqual(want(), plain)
        self.edit(("[verify]\n", "[verify]\nshacl_pairs = true\n"))
        self.assertEqual(want(), sorted([*plain, "shacl:pair:open_le_total"]))
        self.edit(('sql_violation = "t.qty_open > t.qty_total"', 'sql_violation = "t.qty_open > t.qty_total + 1"'))
        self.assertEqual(want(), plain)

    def test_every_shape_is_expected_exactly_where_the_stages_check_it(self):
        reason = set(stage_reason.expected_checks(self.cfg, ["shacl"]))
        required = challenge_contract.expected_statement(self.cfg)["required"]
        for shape in self.cfg.shapes:
            self.assertIn(f"shape:{shape.id}", required["build"])
            self.assertEqual(f"shacl:{shape.id}" in required["reason"], f"shacl:{shape.id}" in reason, shape.id)

    def test_the_expected_checks_come_from_the_configuration_and_not_from_the_stored_document(self):
        self.pinned()
        code, text, _res = self.verified()
        self.assertEqual(code, 0, text)
        path = self.out / "challenge" / "challenge.json"
        good = json.loads(path.read_text(encoding="utf-8"))

        def store(reason_checks):
            doc = json.loads(json.dumps(good))
            doc["expected"]["required"]["reason"] = reason_checks
            doc["statement_sha256"] = challenge_contract._sha({k: v for k, v in doc.items() if k != "statement_sha256"})
            path.write_text(json.dumps(doc), encoding="utf-8")
            return self.stage("challenge", "verify"), self.result("challenge")["by_id"]

        # a document of v0.67.0, which asked for the check that cannot exist: outdated, not a missing check
        (code, text), by_id = store(["shacl:child_exists", "shacl:open_le_total", "shacl:qty_positive", "shacl:stock_nonnegative"])
        self.assertEqual((code, by_id["challenge:sources"]["status"], by_id["challenge:statement"]["status"]), (1, "fail", "pass"))
        self.assertIn("run `sxc.py challenge build`", text)
        # a document that asks for nothing does not make a missing check good
        self.pipeline(leave_out=("reason/shacl:qty_positive",))
        (code, text), by_id = store([])
        self.assertEqual((code, by_id["challenge:sources"]["status"], by_id["challenge:statement"]["status"]), (1, "fail", "fail"))

    def test_without_the_list_of_assumptions_the_next_step_says_how_to_get_it(self):
        self.pinned()
        self.pipeline()
        self.stage("report")
        self.stage("challenge", "build")
        code, text = self.stage("challenge", "verify")
        self.assertEqual((code, self.result("challenge")["by_id"]["challenge:assumptions"]["status"]), (1, "not_run"))
        self.assertIn("next: run `sxc.py report --permitted-assumptions LIST`", text)


class ImpactTest(DemoCase):
    """`impact` and `report --blast-radius` call a stage reusable exactly when `report` accepts its result."""

    # change of the project after a complete run -> the stages whose results no longer count
    CHANGES = {
        "nothing": (None, []),
        "a comment": (("version = 1\n", "version = 1   # reviewed\n"), list(STAGES)),
        "a limit of a rule": (("min_inclusive = 0", "min_inclusive = 1"), list(STAGES)),
        "the depth of a hierarchy": (("max_depth = 32", "max_depth = 16"), list(STAGES)),
        "the table of an entity": (('table = "sxc_demo.stock"', 'table = "sxc_demo.stock_new"'), list(STAGES)),
        "a class of the ontology": (('no_children = ["raw"]', 'no_children = []'), list(STAGES)),
        "the seed of the sweep": (("seed = 7", "seed = 8"), list(STAGES)),
        "the text of a gold query": ("gold/q01_explosion.sql", ["verify"]),
    }

    def changed(self, change) -> Path:
        """Changes the project (one pair of texts, several pairs, or a file that gets another line); returns the configuration as
        it was before, in a folder with its own gold files."""
        before = self.tmp / f"before-{self.project.name}"
        shutil.copytree(self.project, before, ignore=shutil.ignore_patterns(".sxc"))
        if isinstance(change, str):
            self.edit(append="\n", path=self.project / change)
        elif change:
            self.edit(*(change if isinstance(change[0], tuple) else (change,)))
        return before / "crosscheck.toml"

    def lists(self, stage: str) -> tuple:
        """(must run again, reusable) as the check impact:config of `impact` or `report` holds them."""
        detail = self.result(stage)["by_id"]["impact:config"]["detail"]
        return detail["must_rerun"], detail["reusable"]

    def stale(self) -> list:
        self.stage("report")
        return [entry["stage"] for entry in json.loads((self.out / "report.json").read_text(encoding="utf-8"))["stale"]]

    def test_every_change_gets_the_answer_of_report(self):
        for number, (name, (change, expected)) in enumerate(self.CHANGES.items()):
            with self.subTest(change=name):
                self.fresh(f"p{number}")
                self.pipeline()
                before = self.changed(change)
                self.assertEqual(self.stale(), expected)
                want = (expected, [s for s in STAGES if s not in expected])
                self.assertEqual(self.stage("impact", "--config-new", self.cfg_path, config=before)[0], 0)
                self.assertEqual(self.lists("impact"), want)
                self.stage("report", "--blast-radius", before)
                self.assertEqual(self.lists("report"), want)

    def test_a_required_contract_is_in_the_answer_too(self):
        """With [semantic_preflight], report wants the result of that stage, bound to the configuration, contract and plan."""
        stage, files = "semantic_preflight", ("contract.json", "plan.json")
        for number, (change, expected) in enumerate(((("version = 1\n", "version = 1   # reviewed\n"), [*STAGES, stage]),
                                                     ("gold/q01_explosion.sql", ["verify"]), ("plan.json", [stage]),
                                                     ("missing", [stage]))):
            with self.subTest(change=change):
                self.fresh(f"c{number}")
                for name in files:
                    shutil.copyfile(pgfixture.ROOT / "examples/semantic-preflight" / name, self.project / name)
                self.edit(append='\n[semantic_preflight]\ncontract = "contract.json"\nplan = "plan.json"\n')
                self.pipeline()
                self.stage("semantic-preflight", "--contract", self.project / files[0], "--plan", self.project / files[1])
                self.assertEqual(self.stale(), [])
                before = self.changed(None if change == "missing" else change)
                if change == "missing":                     # report calls that an error and asks for the stage again
                    (self.project / files[1]).unlink()
                else:
                    self.assertEqual(self.stale(), expected)
                want = (expected, [s for s in (*STAGES, stage) if s not in expected])
                _code, text = self.stage("impact", "--config-new", self.cfg_path, config=before)
                self.assertEqual(self.lists("impact"), want)
                self.assertEqual("`sxc.py semantic-preflight --contract FILE --plan FILE`" in text, stage in expected)
                self.assertEqual("for example only in a comment. report compares the whole file" in text, "build" in expected)
                self.assertEqual("impact: the plan of [semantic_preflight] differs. " in text, change == "plan.json")
                self.assertEqual("impact: the plan of [semantic_preflight] is missing. " in text, change == "missing")
                self.stage("report", "--blast-radius", before)
                self.assertEqual(self.lists("report"), want)

    def test_the_console_says_what_to_run_and_what_was_not_looked_at(self):
        before = self.changed(self.CHANGES["a comment"][0])
        _code, text = self.stage("impact", "--config-new", self.cfg_path, config=before)
        self.assertIn("next: run `sxc.py build`, `sxc.py reason`, `sxc.py cube` and `sxc.py verify`", text)
        self.assertIn("NOTE  results that still count with the new configuration: none", text)
        self.assertIn("NOT PROVEN  impact: the stages follow from the two configuration files and the files they name alone", text)
        self.assertIn("NOT PROVEN  impact: the files differ, but in no entry that is compared here, for example only in a comment", text)
        _code, text = self.stage("impact", "--config-new", self.cfg_path)   # the same file twice
        self.assertIn("NOTE  results that still count with the new configuration: build, reason, cube, verify", text)
        self.assertNotIn("next:", text)
        self.assertNotIn("the files differ", text)

    def test_a_file_that_no_entry_shows_is_named(self):
        """With the same crosscheck.toml twice, `impact` said that the files differ, for example only in a comment."""
        lineage = '\n[verify.gold_lineage]\nddl = "other.sql"\nbase_tables = ["sxc_demo.stock"]\n'
        contract = '\n[semantic_preflight]\ncontract = "other.sql"\nplan = "plan.json"\n'
        revision = ("[source]\n", '[source]\ndata_revision_sql_file = "other.sql"\n')
        comment = ("version = 1\n", "version = 1   # reviewed\n")
        page = (pgfixture.ROOT / "docs" / "stages" / "impact.md").read_text(encoding="utf-8")
        for row in ("| only the text of a gold SQL file, or of the file in `[verify.gold_lineage] ddl` | `verify` |",
                    "| only the text of the file in `[source] data_revision_sql_file` | `build`, `reason`, `cube` and `verify` |"):
            self.assertIn(row, page)
        for name, pairs, append, again in (("DDL of [verify.gold_lineage]", (), lineage, ["verify"]),
                                           ("contract of [semantic_preflight]", (), contract, ["semantic_preflight"]),
                                           ("data revision query", (revision,), "", list(STAGES))):
            self.fresh(name.split()[0])
            self.edit(*pairs, append=append)
            self.file("plan.json", "{}\n")
            self.file("other.sql", "SELECT 'r1'\n")
            before, line = self.changed("other.sql"), f"NOT PROVEN  impact: the {name} differs. No changed entry shows that"
            for changed_too in (False, True):
                with self.subTest(file=name, changed_too=changed_too):
                    if changed_too:                            # crosscheck.toml differs as well: both are said
                        self.edit(comment)
                    text = self.stage("impact", "--config-new", self.cfg_path, config=before)[1]
                    self.assertIn(line, text)
                    self.assertEqual("the files differ" in text, changed_too)
                    needed = report.required_stages(self.cfg)
                    self.assertEqual(self.lists("impact")[0], needed if changed_too else again)
            self.assertNotIn(line, self.stage("impact", "--config-new", self.cfg_path)[1])          # the same file twice

    def test_two_configurations_that_read_the_same_files_cannot_show_a_change_of_these(self):
        """An old copy of crosscheck.toml beside the new one names the same gold files, contract, plan, DDL and revision query."""
        contract = '\n[semantic_preflight]\ncontract = "contract.json"\nplan = "plan.json"\n'
        lineage = '\n[verify.gold_lineage]\nddl = "views.sql"\nbase_tables = ["sxc_demo.stock"]\n'
        revision = ("[source]\n", '[source]\ndata_revision_sql_file = "revision.sql"\n')
        for name, (pairs, append, files) in {
                "plain": ((), "", "gold files"), "contract": ((), contract, "gold files and the same contract or plan"),
                "lineage": ((), lineage, "gold files and the same DDL"),
                "revision": ((revision,), "", "gold files and the same data revision query")}.items():
            with self.subTest(files=files):
                self.fresh(name)
                self.file("revision.sql", "SELECT 'r1'\n")
                self.edit(*pairs, append=append)
                words = "impact: both configurations read the same "
                old = self.file("old.toml", self.cfg_path.read_text(encoding="utf-8"))
                self.assertIn(f"{words}{files}, so a change of their text does not show here\n",
                              self.stage("impact", "--config-new", self.cfg_path, config=old)[1])
                self.assertNotIn(words, self.stage("impact", "--config-new", self.cfg_path, config=self.changed(None))[1])

    def test_gold_files_are_compared_byte_by_byte_in_any_encoding(self):
        """As report does. A file that was not UTF-8 ended the stage with `diagnostic_error`, also when the new one is repaired."""
        path = self.project / "gold" / "q03_stock.sql"
        text = path.read_text(encoding="utf-8")
        versions = {"utf-8": ("-- 재고\n" + text).encode(), "cp949": ("-- 재고\n" + text).encode("cp949"),
                    "line ends": ("-- 재고\n" + text).replace("\n", "\r\n").encode()}
        for old, new in (("cp949", "utf-8"), ("utf-8", "cp949"), ("utf-8", "line ends"), ("cp949", "cp949"), ("utf-8", "utf-8")):
            with self.subTest(old=old, new=new):
                path.write_bytes(versions[old])
                shutil.rmtree(self.tmp / "before-project", ignore_errors=True)
                before = self.changed(None)
                path.write_bytes(versions[new])
                code, console_text = self.stage("impact", "--config-new", self.cfg_path, config=before)
                self.assertEqual(code, 0, console_text)
                again, changed = (["verify"], ["gold.q03_stock.sql"]) if old != new else ([], [])
                self.assertEqual(self.lists("impact"), (again, [s for s in STAGES if s not in again]))
                report_ = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
                self.assertEqual([entry["path"] for entry in report_["changed_entries"]], changed)

    def test_a_stage_that_the_configuration_does_not_need_is_in_neither_list(self):
        text = self.cfg_path.read_text(encoding="utf-8")
        rules, measures = text.index("[[shapes]]"), text.index("[measures.firm_open]")
        ontology, cube = text.index("[ontology]"), text.index("[cube]")
        self.cfg_path.write_text(text[:rules] + text[measures:ontology] + text[cube:], encoding="utf-8", newline="\n")
        self.assertEqual(report.required_stages(self.cfg), ["build", "cube", "verify"])
        before = self.changed(("seed = 7", "seed = 8"))
        self.stage("impact", "--config-new", self.cfg_path, config=before)
        self.assertEqual(self.lists("impact"), (["build", "cube", "verify"], []))
        self.stage("impact", "--config-new", self.cfg_path)
        self.assertEqual(self.lists("impact"), ([], ["build", "cube", "verify"]))

    def test_one_report_does_not_contradict_itself(self):
        """The lists of --blast-radius are those of the report around them, whatever makes a stage stale or missing."""
        old = self.file("old.toml", self.cfg_path.read_text(encoding="utf-8"))
        self.pipeline()
        shutil.rmtree(self.out / "reason")
        self.stage("report", "--blast-radius", old)
        self.assertEqual(self.lists("report"), (["reason"], ["build", "cube", "verify"]))
        self.pipeline()
        path = self.out / "build" / "result.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["finished_at"] = "2099-01-01T00:00:00+0000"            # as if build had run again after the other stages
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.stage("report", "--blast-radius", old)
        self.assertEqual(self.lists("report"), (["reason", "cube", "verify"], ["build"]))
        text = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("- Must rerun stages: reason, cube, verify\n", text)

    def test_the_gold_queries_that_read_a_changed_entry_are_named(self):
        """Until this release only a changed [[gold]] entry was: after a change of a measure, exactly the checks failed that
        impact had not named."""
        composed = ('\n[measures.free_stock]\nagg = "combine"\nterms = { on_hand = 1, consigned = -1 }\n'
                    '\n[measures.free_share]\nagg = "ratio"\nnumerator = "free_stock"\ndenominator = "on_hand"\n'
                    + "".join(f'\n[[gold]]\nid = "{gid}"\nsql = "gold/q03_stock.sql"\nkey = "part_id"\n'
                              'decimals = { x = 2 }\n[gold.cube_query]\n'
                              f'dimensions = ["part.part_id"]\nmeasures = ["{member}"]\n[gold.map]\npart_id = "part.part_id"\n'
                              f'x = "{member}"\n' for gid, member in (("q06_free", "m_free_stock.value"), ("q07_share", "m_free_share.value"))))
        looked_up = (('key = ["order_id"]\n', 'key = ["order_id"]\nlookup = { part = "part_id" }\n'),
                     ('filter = { status = ["FIRM"] }\ndate_column', 'filter = { status = ["FIRM"], "part.part_class" = ["raw"] }\ndate_column'))
        closure = ["q01_explosion", "q02_where_used", "q04_depth_histogram"]
        stock = ["q03_stock", "q06_free", "q07_share"]
        cases = {
            "a part of a sum and of a ratio": (('location_id = ["CONSIGN"]', 'location_id = ["X"]'), stock),
            "a measure": (('location_id = ["MAIN", "SUB"]', 'location_id = ["MAIN"]'), stock),
            "a composed measure": (("consigned = -1", "consigned = -2"), ["q06_free", "q07_share"]),
            "a measure joined to the closure": (('filter = { status = ["FIRM"] }\nclosure_join', 'filter = { status = ["X"] }\nclosure_join'),
                                                ["q02_where_used"]),
            "the table of measures": (('table = "sxc_demo.stock"', 'table = "sxc_demo.stock_new"'), stock),
            "the table that a measure looks up": (('table = "sxc_demo.part"', 'table = "sxc_demo.part_new"'),
                                                  sorted([*closure, *stock, "q05_firm_window"])),
            "the lines of a hierarchy": (('table = "sxc_demo.bom_line"', 'table = "sxc_demo.lines"'), closure),
            "a hierarchy": (("max_depth = 32", "max_depth = 16"), closure),
            "a hierarchy with another name": ((("[hierarchies.has_component]", "[hierarchies.contains]"),
                                               ('hierarchy = "has_component"', 'hierarchy = "contains"')), closure),
            "a measure that is gone": (('[measures.firm_open]\nentity = "sales_order"\ncolumn = "qty_open"\nagg = "sum"\nby = "part_id"\n'
                                        'filter = { status = ["FIRM"] }\nclosure_join = "ancestor"\n', ""), ["q02_where_used"]),
            "a measure with another name": (("[measures.firm_open_dated]", "[measures.firm_window]"), ["q05_firm_window"]),
            "a gold query": (('zero_if_null = ["on_hand", "consigned"]', 'zero_if_null = ["on_hand"]'), ["q03_stock"]),
            "a rule": (("min_exclusive = 0", "min_exclusive = 1"), []),
            "the ontology": (('no_children = ["raw"]', "no_children = []"), []),
            "nothing": (None, []),
        }
        for number, (name, (change, golds)) in enumerate(cases.items()):
            with self.subTest(change=name):
                self.fresh(f"g{number}")
                self.edit(*looked_up, append=composed)
                before = self.changed(change)
                code, text = self.stage("impact", "--config-new", self.cfg_path, config=before)
                self.assertEqual(code, 0, text)
                detail = self.result("impact")["by_id"]["impact:config"]["detail"]
                self.assertEqual(detail["gold_ids"], golds)
                self.assertEqual([p for p in detail["check_id_prefixes"] if p.startswith(("v1:", "v2:"))],
                                 [f"v1:{g}" for g in golds] + [f"v2:{g}:" for g in golds])
                self.assertIn("NOT PROVEN  impact: the check ids and gold ids are those that a changed measure, entity, hierarchy, rule, "
                              "ontology or gold entry can concern, from a fixed list", text)
                self.assertIn("a change of [source], [cube] or [verify] can concern all of them", text)

    def test_a_changed_rule_names_the_checks_that_exist_for_it(self):
        for rule, change, wanted in (
                ("qty_positive", ("min_exclusive = 0", "min_exclusive = 1"), {"shape:qty_positive", "shacl:qty_positive"}),
                ("open_le_total", ("t.qty_open > t.qty_total", "t.qty_open > t.qty_total + 1"), {"shape:open_le_total"})):
            with self.subTest(rule=rule):
                self.fresh(rule)
                before = config.load(self.changed(change))
                got = spanner_cg.impact_report(before, self.cfg)
                self.assertEqual({c for c in got["concrete_check_ids"] if c.endswith(rule)}, wanted)


class CensusTest(DemoCase):
    """`census` fails for a gold query that shares its name with a test file, and says where that file is."""

    LINEAGE = '\n[verify.gold_lineage]\nddl = "ddl/views.sql"\nbase_tables = ["sxc_demo.stock"]\n'
    RULES = '\n[data_rules]\nfile = "rules/limits.json"\n'

    def census(self, *more, root=None):
        """(exit code, console text, detail of the check on names)."""
        code, text = self.stage("census", "--root", root or self.project, *more)
        check = self.result("census")["by_id"]["census:name_collision"]
        self.assertEqual(check["status"], "fail" if code else "pass", text)
        return code, text, check["detail"]

    def test_a_second_configuration_in_a_folder_of_tests_is_ordinary(self):
        text = self.cfg_path.read_text(encoding="utf-8")
        for name in ("tests/crosscheck.toml", "examples/CROSSCHECK.toml", "tests/data/crosscheck.json", "build/crosscheck.toml"):
            self.file(name, text)
        code, text, detail = self.census()
        self.assertEqual((code, detail["collisions"], detail["collision_count"]), (0, [], 0), text)
        self.assertIn("NOT PROVEN  census: a pass says only that no gold query shares its name with a file in a test, example "
                      "or generated folder", text)

    def test_a_gold_file_with_the_name_of_a_test_file_fails_and_both_are_printed(self):
        self.file("tests/data/q01_explosion.sql", "SELECT 1\n")
        self.file("examples/Q01_Explosion.SQL", "SELECT 1\n")
        code, text, detail = self.census()
        self.assertEqual((code, detail["collisions"]), (1, ["q01_explosion"]))
        self.assertIn("NOTE  q01_explosion (gold/q01_explosion.sql): examples/Q01_Explosion.SQL, tests/data/q01_explosion.sql", text)
        self.assertIn("next: rename", text)
        # the result file keeps names only, so it can be passed on without the folders of the project
        self.assertNotIn("tests/", (self.out / "census" / "result.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.project), text.replace(str(self.out), ""))

    def test_every_kind_of_name_that_counts(self):
        cases = {
            "the id of a gold query": ('id = "q03_stock"', 'id = "stock_level"', "tests/stock_level.json",
                                       "stock_level (gold id): tests/stock_level.json"),
            "a gold id like the configuration": ('id = "q03_stock"', 'id = "crosscheck"', "tests/crosscheck.toml",
                                                 "crosscheck (gold id): tests/crosscheck.toml"),
            "a generated folder": ("seed = 7", "seed = 8", "dist/q03_stock.sql", "q03_stock (gold/q03_stock.sql): dist/q03_stock.sql"),
            "capital letters in the name of the gold file": (
                'sql = "gold/q03_stock.sql"', 'sql = "gold/On_Hand.sql"', "tests/on_hand.sql", "on_hand (gold/On_Hand.sql): tests/on_hand.sql"),
        }
        for name, (old, new, path, line) in cases.items():
            with self.subTest(case=name):
                self.fresh(name.replace(" ", "-"))
                shutil.copy(self.project / "gold/q03_stock.sql", self.project / "gold/On_Hand.sql")
                self.edit((old, new))
                self.assertEqual(self.census()[0], 0)
                self.file(path, "x\n")
                code, text, _detail = self.census()
                self.assertEqual(code, 1)
                self.assertIn(f"NOTE  {line}", text)

    def with_ddl_and_rules(self):
        """The project names a DDL file with one view and a rule file besides its gold queries."""
        self.edit(append=self.LINEAGE + self.RULES)
        self.file("ddl/views.sql", "CREATE VIEW sxc_demo.v_stock AS SELECT * FROM sxc_demo.stock;\n")
        self.file("rules/limits.json", "{}\n")

    def test_a_project_in_a_folder_of_examples_or_tests_does_not_collide_with_itself(self):
        """Until this release the gold file, the DDL and the rule file were listed as the test files that collide with them."""
        for number, folder in enumerate(("projects", "examples", "tests", "sub/fixtures")):
            with self.subTest(folder=folder):
                root = self.tmp / str(number)
                self.fresh(f"{number}/{folder}/shop")
                self.with_ddl_and_rules()
                code, text, detail = self.census(root=root)
                self.assertEqual((code, detail["collisions"]), (0, []), text)
                # a second file still fails, and it alone is printed
                self.file("tests/q01_explosion.sql", "SELECT 1\n")
                other = root / "examples" / "other" / "limits.json"
                other.parent.mkdir(parents=True)
                other.write_text("{}\n", encoding="utf-8", newline="\n")
                code, text, detail = self.census(root=root)
                self.assertEqual((code, detail["collisions"]), (1, ["limits", "q01_explosion"]), text)
                self.assertIn("NOTE  limits ([data_rules] file): examples/other/limits.json\n", text)
                self.assertIn(f"NOTE  q01_explosion (gold/q01_explosion.sql): {folder}/shop/tests/q01_explosion.sql\n", text)

    def test_a_folder_of_gold_queries_may_be_called_tests(self):
        shutil.move(self.project / "gold", self.project / "tests")
        self.cfg_path.write_text(self.cfg_path.read_text(encoding="utf-8").replace('sql = "gold/', 'sql = "tests/'), encoding="utf-8")
        self.assertEqual(self.census()[0], 0)
        self.file("tests/q03_stock.json", "{}\n")
        code, text, _detail = self.census()
        self.assertEqual(code, 1)
        self.assertIn("NOTE  q03_stock (tests/q03_stock.sql): tests/q03_stock.json\n", text)

    def test_the_next_step_calls_the_entry_what_it_is(self):
        for path, first, last in (("tests/q03_stock.sql", "rename the gold query or the other file", "the gold query"),
                                  ("tests/views.sql", "rename the DDL file or the other file", "the DDL file"),
                                  ("tests/limits.json", "rename the rule file or the other file", "the rule file"),
                                  ("tests/v_stock.sql", "rename the other file", "the table of the DDL")):   # the table keeps its name
            with self.subTest(path=path):
                self.fresh(path.partition(".")[0].replace("/", "-"))
                self.with_ddl_and_rules()
                self.file(path, "x\n")
                code, text, _detail = self.census()
                self.assertEqual(code, 1)
                self.assertIn(f"next: {first}, so that a search by name cannot take the test or generated file for {last}, then rerun", text)

    def test_include_fixtures_says_which_names_it_did_not_compare(self):
        self.file("tests/q03_stock.sql", "SELECT 1\n")
        skipped = ("NOT PROVEN  census: with --include-fixtures the files of test and example folders were listed like the others, and "
                   "neither their names nor the tables they create were compared with the gold queries\n")
        code, text, _detail = self.census("--include-fixtures")
        self.assertEqual(code, 0)
        self.assertIn("a pass says only that no gold query shares its name with a file in a generated folder.", text)
        self.assertIn(skipped, text)
        self.file("build/q03_stock.sql", "SELECT 1\n")         # the name of a generated file still counts
        code, text, _detail = self.census("--include-fixtures")
        self.assertEqual(code, 1)
        self.assertIn(skipped, text)
        code, text, _detail = self.census()
        self.assertEqual(code, 1)
        self.assertIn("NOTE  q03_stock (gold/q03_stock.sql): build/q03_stock.sql, tests/q03_stock.sql\n", text)
        self.assertNotIn("--include-fixtures", text)

    def test_a_long_list_is_cut(self):
        gold = self.cfg.gold
        self.edit(('id = "q04_depth_histogram"', 'id = "depths"'))          # its file still has the old name: six names
        for name in [g.id for g in gold] + ["depths"]:
            for number in range(5):
                self.file(f"tests/{number}/{name}.sql", "SELECT 1\n")
        code, text, detail = self.census()
        self.assertEqual((code, detail["collision_count"]), (1, 6))
        lines = [line for line in text.splitlines() if "NOTE  " in line]
        self.assertEqual(len(lines), 6, text)
        self.assertTrue(lines[0].endswith("depths (gold id): tests/0/depths.sql, tests/1/depths.sql, tests/2/depths.sql, +2 more"), lines[0])
        self.assertIn("NOTE  1 more name(s) in the list `collisions` of the result file", lines[-1])

    def test_a_scan_that_stops_early_says_so(self):
        with mock.patch.object(spanner_cg, "CENSUS_MAX_FILES", 3):
            _code, text, _detail = self.census()
        self.assertIn("NOT PROVEN  census: the scan ended after 3 files", text)
        self.assertNotIn("the scan ended", self.census()[1])


class ConstantSensitivityTest(DemoCase):
    """`constant-sensitivity` names the constants that a gold query writes itself, and does not call that a mistake."""

    LIMIT = ("min_exclusive = 0", "min_exclusive = 0\nmax_inclusive = 100")
    FILTER = ("[ontology]\n", '[measures.first_lines]\nentity = "bom_line"\ncolumn = "qty_per"\nagg = "sum"\nby = "child_id"\n'
              "filter = { line_no = [1, 2] }\n\n[ontology]\n")

    def constants(self, code: int):
        """(console text, checks by id) of the stage, which has to end with this exit code."""
        got, text = self.stage("constant-sensitivity")
        self.assertEqual(got, code, text)
        return text, self.result("constant-sensitivity")["by_id"]

    def gold(self, condition: str):
        """One of the gold queries of the demo with another condition."""
        self.file("gold/q04_depth_histogram.sql", f"SELECT line_no, sum(qty_per) AS total\nFROM sxc_demo.bom_line l\nWHERE {condition}\n"
                                                  "GROUP BY line_no\n")

    def test_a_constant_that_no_gold_query_names_was_not_looked_at(self):
        text, checks = self.constants(1)                             # the demo: limits of two rules, and no query has them
        self.assertEqual({k: (c["status"], c["detail"]["reason"]) for k, c in checks.items()},
                         {"constant_sensitivity:plan": ("not_run", "no_constant_in_gold")})
        self.assertIn("NOT PROVEN  constant-sensitivity: not looked at: shapes[1] qty_positive min_exclusive, "
                      "shapes[2] stock_nonnegative min_inclusive.", text)
        self.assertIn("next: nothing has to be corrected", text)

    def test_a_constant_in_the_configuration_and_in_gold_sql_is_a_note(self):
        for name, change, condition, ref in (
                ("filter", self.FILTER, "l.line_no IN (1, 2)", "measures.first_lines.filter.line_no"),
                ("limit", self.LIMIT, "qty_per <= 100", "shapes[1] qty_positive max_inclusive")):
            with self.subTest(case=name):
                self.fresh(name)
                self.edit(change)
                self.gold(condition)
                text, checks = self.constants(0)
                named = [c for k, c in checks.items() if k.startswith("alter:")]
                self.assertEqual([(c["status"], c["config_ref"], c["detail"]["gold_ids"]) for c in named], [("pass", ref, ["q04_depth_histogram"])])
                self.assertIn(f"NOT PROVEN  constant-sensitivity: {ref} (q04_depth_histogram) also stand(s) in gold SQL.", text)
                self.assertIn("NOT PROVEN  constant-sensitivity: not looked at: shapes[1] qty_positive min_exclusive", text)
                self.assertIn("NOT PROVEN  constant-sensitivity: a pass says only that a constant was found in both places.", text)
                self.assertNotIn(condition, text + (self.out / "constant_sensitivity" / "result.json").read_text(encoding="utf-8"))

    def test_the_line_says_that_only_names_and_values_are_compared(self):
        """The column can be one of the same name in another table: the reader has to look before changing the query."""
        self.edit(self.FILTER)
        for table, condition in (("the same", "l.line_no = 1"), ("another", "EXISTS (SELECT 1 FROM sxc_demo.purchase_order_line p "
                                                                    "WHERE p.part_id = l.child_id AND p.line_no = 1)")):
            with self.subTest(table=table):
                self.gold(condition)
                text, checks = self.constants(0)
                self.assertEqual(checks["alter:in_gold:first_lines.filter.line_no"]["detail"]["gold_ids"], ["q04_depth_histogram"])
                self.assertIn("when the rule changes, change the query too, unless its column belongs to another table "
                              "(only names and values are compared)\n", text)

    def test_the_values_of_one_filter_are_looked_at_one_by_one(self):
        self.edit(self.FILTER)
        self.gold("l.line_no = 1")
        text, checks = self.constants(0)
        self.assertEqual(checks["alter:in_gold:first_lines.filter.line_no"]["detail"]["gold_ids"], ["q04_depth_histogram"])
        self.assertIn("not looked at: measures.first_lines.filter.line_no (1 of 2 values), shapes[1]", text)

    def test_what_counts_as_the_same_constant(self):
        self.edit(self.LIMIT)
        for condition, found in {
                "l.qty_per <= 100": True, "100 >= l.qty_per": True, "l.qty_per::numeric(10, 2) <= 100.0": True, '"qty_per" < +100': True,
                "QTY_PER = '100'": True, "l.qty_per IN (1, 100)": True, "l.qty_per NOT IN (100)": True,
                "l.qty_per BETWEEN 1 AND 100": True, "l.qty_per BETWEEN (1 + 2) AND 100 AND l.line_no > 1": True,
                "l.qty_per <= 1000": False, "l.qty_per <= -100": False, "l.qty_per<=-100": False, "l.line_no <= 100": False,
                "l.qty_per <= :part_class": False, "l.qty_per <= l.line_no + 100": False, "l.qty_per <= 100 * l.line_no": False,
                "2 * l.qty_per <= 100": False, "l.qty_per > 1 -- qty_per <= 100": False, "l.qty_per > 1 /* qty_per <= 100 */": False,
                "l.line_no > 1 AND 'qty_per <= 100' <> ''": False, "l.line_no > 1 AND coalesce(l.qty_per, 100) > 1": False,
                "l.qty_per IN (SELECT b.qty_per FROM sxc_demo.bom_line b WHERE b.line_no < 100)": False,
                "l.qty_per BETWEEN 1 AND 2 AND l.line_no < 100": False, "l.child_id <> 'sNaN' AND l.qty_per > 'NaN'": False}.items():
            with self.subTest(condition=condition):
                self.gold(condition)
                _text, checks = self.constants(0 if found else 1)
                self.assertEqual("alter:in_gold:qty_positive.max_inclusive" in checks, found)

    def test_a_gold_file_that_is_not_utf_8_is_named(self):
        path = self.project / "gold" / "q04_depth_histogram.sql"
        text = "-- 깊이\n" + path.read_text(encoding="utf-8")
        path.write_bytes(text.encode("cp949"))
        text_shown, _checks = self.constants(2)
        self.assertIn("ERROR   stage  [gold[3] q04_depth_histogram]  reason=invalid_diagnostic_inputs", text_shown)
        self.assertIn("next: [gold[3] q04_depth_histogram] in crosscheck.toml is refused: the SQL file is not valid UTF-8, save it "
                      "as UTF-8. Correct it, then rerun constant-sensitivity", text_shown)
        path.write_bytes(text.encode("utf-8"))
        self.assertIn("nothing has to be corrected", self.constants(1)[0])       # as before for the demo

    def test_a_date_of_an_expectation(self):
        self.edit(append='[[gold.expect]]\nsource = "authored"\nspec = "section 1"\n'      # of q05_firm_window, the last entry
                         "params = { date_from = 2026-01-01, date_to = 2026-03-31 }\nrows = []\n")
        self.assertIn("gold[q05_firm_window].expect.params.date_from", self.constants(1)[0])
        self.edit(("CAST(:date_from AS date)", "DATE '2026-01-01'"), path=self.project / "gold" / "q05_firm_window.sql")
        _text, checks = self.constants(0)
        self.assertEqual([k for k in checks if k.startswith("alter:")], ["alter:in_gold:q05_firm_window.param.date_from"])

    def test_a_configuration_without_a_number_still_says_so(self):
        text = self.cfg_path.read_text(encoding="utf-8")
        rules, measures = text.index("[[shapes]]"), text.index("[measures.firm_open]")
        self.cfg_path.write_text(text[:rules] + text[measures:], encoding="utf-8", newline="\n")
        _text, checks = self.constants(1)
        self.assertEqual(checks["constant_sensitivity:plan"]["detail"]["reason"], "no_mutable_constants")


if __name__ == "__main__":
    unittest.main()
