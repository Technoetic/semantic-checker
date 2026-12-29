"""v0.62.0 tests: openai-bsd untrusted export challenge contract, dependency whitelist,
manifest-diff, guardrail challenge binding and elaborated statement signatures.

Pure Python, zero database/network/tool, never skipped.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pgfixture  # noqa: F401
import sxc
from semantic_crosscheck import challenge_contract as cc
from semantic_crosscheck import config, flashprove, report, report_audit, signature
from semantic_crosscheck.result import EXIT_CONFIG, StageError, inputs_fingerprint

ROOT = pgfixture.ROOT
ACTIVE_BASELINE = ["doctor_not_run", "trusted_sql_present", "unbound_data_revision",
                   "unbound_runtime_evidence", "verification_evidence_missing"]
PACKAGES = {"owlrl": "owlrl", "pg8000": "pg8000", "pglast": "pglast", "pyoxigraph": "oxigraph", "pyshacl": "pyshacl",
            "z3-solver": "z3"}      # package in requirements/ -> its name in a challenge file


def _pinned(root: Path = ROOT) -> list[tuple[str, str]]:
    """What a challenge file has to allow in the tree `root`: Cube and the pinned packages. The versions are read here
    and not by the program, so a security update changes requirements/ alone and a wrong reading of the program shows."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in (root / "requirements").glob("*.txt")
                     if not path.name.endswith(".lock.txt"))
    pins = dict(re.findall(r"(?m)^([A-Za-z0-9-]+)==([0-9][\w.]*)[ \t]*$", text))
    return [("cube", config.CUBE_VERSION), *((name, pins[package]) for package, name in PACKAGES.items())]


BASELINE_DEPS = _pinned()


def _challenge_text(assumptions=None, deps=None) -> str:
    assumptions = ACTIVE_BASELINE if assumptions is None else assumptions
    deps = BASELINE_DEPS if deps is None else deps
    text = "schema_version = 1\nallowed_assumptions = [" + ", ".join(json.dumps(a) for a in assumptions) + "]\n"
    for name, version in deps:
        text += f'[[dependencies]]\nname = "{name}"\nversion = "{version}"\n'
    return text


def _challenge_baseline(base: Path, challenge_text: str | None = None):
    project = base / "project"
    project.mkdir(parents=True, exist_ok=True)
    spec_path = project / "challenge.toml"
    spec_path.write_text(_challenge_text() if challenge_text is None else challenge_text, encoding="utf-8")
    pin = hashlib.sha256(spec_path.read_bytes()).hexdigest()
    extra = f'\n[challenge]\nspec = "challenge.toml"\nsha256 = "{pin}"\n'
    cfg_path, out = report_audit.build_baseline(base, extra_config=extra)
    return cfg_path, out, spec_path


def _run_cli(argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return sxc.main(argv)


class ChallengeContractTest(unittest.TestCase):
    def test_build_and_verify_pass_on_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, _spec = _challenge_baseline(base)
            self.assertEqual(_run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"]), 0)
            doc = json.loads((out / "challenge" / "challenge.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["format"], "sxc-challenge/v1")
            self.assertEqual(doc["counts"]["gold"], 2)
            self.assertIn("v1:q01", doc["expected"]["required"]["verify"])
            self.assertNotIn(str(tmp), json.dumps(doc))
            code = _run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, 0)
            res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
            by_id = {c["id"]: c for c in res["checks"]}
            for cid in ("challenge:sources", "challenge:statement", "challenge:assumptions",
                        "challenge:dependencies", "challenge:manifest"):
                self.assertEqual(by_id[cid]["status"], "pass", cid)
            self.assertEqual(by_id["challenge:statement"]["detail"]["missing_check_id"], 0)
            self.assertEqual(by_id["challenge:dependencies"]["detail"]["observed"], 7)

    def test_a_document_is_outdated_by_its_list_of_checks_not_by_the_version_that_wrote_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out, _spec = _challenge_baseline(Path(tmp))
            self.assertEqual(_run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"]), 0)
            path = out / "challenge" / "challenge.json"
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(inputs_fingerprint(config.load(cfg_path))["engine_sha256"], text)
            doc = json.loads(text)
            doc["expected"]["required"]["verify"].pop()          # as a version that expected less would have written it
            doc["statement_sha256"] = cc._sha({k: v for k, v in doc.items() if k != "statement_sha256"})
            path.write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(_run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out), "--quiet"]), 1)
            res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
            sources = next(c for c in res["checks"] if c["id"] == "challenge:sources")
            self.assertEqual(sources["detail"]["problems"], ["expected_checks_changed"])
            self.assertIn("holds another list of expected checks", res["next_safe_action"])
            self.assertNotIn("version", res["next_safe_action"])

    def test_statement_detects_unknown_and_missing_check_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, _spec = _challenge_baseline(base)
            self.assertEqual(_run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"]), 0)
            verify_path = out / "verify" / "result.json"
            original = verify_path.read_text(encoding="utf-8")
            doc = json.loads(original)
            doc["checks"].append({"id": "rogue:thing", "status": "pass", "detail": {}, "config_ref": ""})
            verify_path.write_text(json.dumps(doc), encoding="utf-8")
            _run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
            st = next(c for c in res["checks"] if c["id"] == "challenge:statement")
            self.assertEqual(st["status"], "fail")
            self.assertEqual(st["detail"]["unknown_check_id"], 1)
            doc = json.loads(original)
            doc["checks"] = [c for c in doc["checks"] if c["id"] != "v1:q02"]
            verify_path.write_text(json.dumps(doc), encoding="utf-8")
            _run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
            st = next(c for c in res["checks"] if c["id"] == "challenge:statement")
            self.assertEqual(st["status"], "fail")
            self.assertEqual(st["detail"]["missing_check_id"], 1)
            self.assertIn("verify/v1:q02", st["detail"]["missing_ids"])

    def test_assumptions_disallowed_code_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, _spec = _challenge_baseline(base)
            _run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            report_path = out / "report.json"
            summary = json.loads(report_path.read_text(encoding="utf-8"))
            summary["assumption_policy"]["active"].append("gold_no_rows")
            report_path.write_text(json.dumps(summary), encoding="utf-8")
            code = _run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, 1)
            res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
            a = next(c for c in res["checks"] if c["id"] == "challenge:assumptions")
            self.assertEqual(a["status"], "fail")
            self.assertEqual(a["detail"]["disallowed_ids"], ["gold_no_rows"])

    def test_dependencies_whitelist_and_manifest_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, _spec = _challenge_baseline(base)
            cfg = config.load(cfg_path)
            self.assertEqual(cc.dependencies_check(cfg, {"dependencies": []}, out)["status"], "fail")
            self.assertIn("cube", cc.dependencies_check(cfg, {"dependencies": []}, out)["not_allowed_ids"])
            mismatch = cc.dependencies_check(cfg, {"dependencies": [{"name": "cube", "version": "1.8.40",
                                                                    "sha256": ""}]}, out)
            self.assertEqual(mismatch["status"], "fail")
            self.assertIn("cube", mismatch["mismatch_ids"])
            # manifest version change detected by verify
            _run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            manifest_path = out / "challenge" / "challenge.manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["dependencies"][0]["version"] = "0.0.0"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(_run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out),
                                       "--quiet"]), 1)
            res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
            m = next(c for c in res["checks"] if c["id"] == "challenge:manifest")
            self.assertEqual(m["status"], "fail")
            self.assertEqual(m["detail"]["changed"], 1)
            # manifest action re-snapshots and verify passes again
            self.assertEqual(_run_cli(["challenge", "manifest", "--config", str(cfg_path), "--out", str(out),
                                       "--quiet"]), 0)
            self.assertEqual(_run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out),
                                       "--quiet"]), 0)

    def test_the_version_in_requirements_is_the_one_to_allow(self):
        """One package raised in a copy of requirements/, as a security update does it."""
        module = "skills/semantic-crosscheck/scripts/semantic_crosscheck/challenge_contract.py"
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out, _spec = _challenge_baseline(Path(tmp))
            cfg = config.load(cfg_path)
            for package, name in PACKAGES.items():
                root = Path(tmp) / name
                shutil.copytree(ROOT / "requirements", root / "requirements")
                for path in (root / "requirements").glob("*.txt"):
                    text = path.read_text(encoding="utf-8")
                    path.write_text(re.sub(rf"(?m)^({package}==[\w.]+)", r"\g<1>.1", text), encoding="utf-8")
                raised = _pinned(root)
                cases = {"the new version": (raised, {}), "the version before": (BASELINE_DEPS, {"mismatch_ids": [name]}),
                         "left out": ([dep for dep in raised if dep[0] != name], {"not_allowed_ids": [name]})}
                for case, (deps, found) in cases.items():
                    with self.subTest(package=package, case=case), mock.patch.object(cc, "__file__", str(root / module)):
                        spec = cc.parse_challenge(_challenge_text(deps=deps).encode("utf-8"), cfg)
                        got = cc.dependencies_check(cfg, spec, out)
                        self.assertEqual(got["status"], "fail" if found else "pass")
                        self.assertEqual({key: got[key] for key in ("mismatch_ids", "not_allowed_ids")},
                                         {"mismatch_ids": [], "not_allowed_ids": [], **found})

    def test_verify_refuses_an_old_version_and_a_package_that_is_left_out(self):
        others = [dep for dep in BASELINE_DEPS if dep[0] != "pyshacl"]
        for case, deps in {"old version": [*others, ("pyshacl", "0.0.1")], "left out": others}.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                cfg_path, out, _spec = _challenge_baseline(Path(tmp), _challenge_text(deps=deps))
                _run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"])
                self.assertEqual(_run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out),
                                           "--quiet"]), 1)
                res = json.loads((out / "challenge" / "result.json").read_text(encoding="utf-8"))
                self.assertEqual([c["id"] for c in res["checks"] if c["status"] != "pass"], ["challenge:dependencies"])

    def test_verify_challenge_hash_mismatch_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, spec = _challenge_baseline(base)
            wrong = base / "wrong.toml"
            wrong.write_text(spec.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    code = sxc.main(["verify", "--config", str(cfg_path), "--out", str(out), "--challenge",
                                     str(wrong), "--quiet"])
                except SystemExit as exc:
                    code = exc.code
            self.assertEqual(code, EXIT_CONFIG)

    def test_guardrail_commit_binds_challenge_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, spec = _challenge_baseline(base)
            cfg = config.load(cfg_path)
            commit_path = base / "commit.json"
            res = flashprove.run_guardrail_commit(cfg, SimpleNamespace(receipt=str(commit_path), only=None,
                                                                       gold=None, operators=None, challenge=str(spec)), out)
            self.assertEqual(res.status, "pass")
            commit = json.loads(commit_path.read_text(encoding="utf-8"))
            self.assertEqual(commit["challenge_sha256"], hashlib.sha256(spec.read_bytes()).hexdigest())
            receipt = flashprove.run_guardrail_receipt(cfg, SimpleNamespace(commit=str(commit_path), receipt=None), out)
            self.assertEqual(receipt.status, "pass")
            check = flashprove.report_guardrail_check(out / "guardrail" / "receipt.json", cfg, out, {})
            self.assertEqual(check["status"], "pass")
            # without --challenge the commitment names no challenge
            plain_path = base / "plain.json"
            flashprove.run_guardrail_commit(cfg, SimpleNamespace(receipt=str(plain_path), only=None, gold=None,
                                                                  operators=None, challenge=None), out)
            plain = json.loads(plain_path.read_text(encoding="utf-8"))
            self.assertNotIn("challenge_sha256", plain)
            self.assertNotEqual(plain["commitment"], commit["commitment"])

    def test_report_challenge_check_attaches_five_check_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_path, out, _spec = _challenge_baseline(base)
            _run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            _run_cli(["challenge", "verify", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            cfg = config.load(cfg_path)
            result_path = out / "challenge" / "result.json"

            def go(**over):
                args = dict(permitted_assumptions=sorted(ACTIVE_BASELINE), epistemic_audit=False, spec_lock=None,
                            require_doctor=False, failure_attribution=False, blast_radius=None, guardrail_check=None,
                            challenge_check=None, pair_check=False)
                args.update(over)
                return report.run(cfg, SimpleNamespace(**args), out)

            go()
            plain = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertNotIn("challenge_check", plain)
            rep = go(challenge_check=str(result_path))
            summary = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["challenge_check"]["status"], "pass")
            self.assertTrue(any(c.id == "challenge:summary" and c.status == "pass" for c in rep.checks))
            self.assertEqual(set(summary["challenge_check"]["checks"]),
                             {"challenge:sources", "challenge:statement", "challenge:assumptions",
                              "challenge:dependencies", "challenge:manifest"})

    def test_verify_statement_helper_checks_statement_gold_against_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, out, _spec = _challenge_baseline(Path(tmp))
            _run_cli(["challenge", "build", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            cfg = config.load(cfg_path)
            raw, spec = cc.load_challenge(cfg)
            verify_doc = json.loads((out / "verify" / "result.json").read_text(encoding="utf-8"))
            spec["statement"] = {"gold": [{"id": "q01", "key": ["id"], "columns": [
                {"name": "id", "type": "integer", "nullable": False}], "member_map": {}}]}
            ok = cc.verify_statement_check(cfg, spec, verify_doc)
            self.assertEqual(ok["status"], "pass")
            # `verify --only v1 --challenge FILE`: the run says not_run itself; `challenge verify` counts the part as missing
            left_out = {"id": "scope:v3", "status": "not_run", "config_ref": "", "detail": {"reason": "excluded_by_only"}}
            narrowed = {**verify_doc, "checks": [*verify_doc["checks"], left_out]}
            self.assertEqual(cc.verify_statement_check(cfg, spec, narrowed)["status"], "pass")
            got = cc.statement_check(cfg, spec, None, out, results_override={**cc._read_results(cfg, out), "verify": narrowed})
            self.assertEqual((got["status"], got["missing_ids"]), ("fail", ["verify/scope:v3"]))
            spec["statement"]["gold"][0]["key"] = ["other"]
            bad = cc.verify_statement_check(cfg, spec, verify_doc)
            self.assertEqual(bad["status"], "fail")
            self.assertEqual(bad["statement_config_mismatch"], 1)


SIG_CONFIG = '''version = 1
[source]
schemas = ["s"]
[entities.item]
table = "s.item"
key = ["id"]
[measures.qty]
entity = "item"
column = "qty"
agg = "sum"
by = "id"
[[gold]]
id = "q01"
sql = "q01.sql"
key = ["id"]
[gold.cube_query]
dimensions = ["item.id"]
measures = ["m_qty.value"]
[gold.map]
id = "item.id"
qty = "m_qty.value"
'''
SIG_MODEL = {"cubes": [
    {"name": "item", "dimensions": [{"name": "id", "type": "number", "sql": "{CUBE}.id", "primary_key": True}]},
    {"name": "m_qty", "dimensions": [{"name": "key", "type": "number", "sql": "{CUBE}.key", "primary_key": True}],
     "measures": [{"name": "value", "type": "sum", "sql": "{CUBE}.value", "meta": {"sxc_kind": "number"}}]},
]}


class SignatureTest(unittest.TestCase):
    def _sig(self, tmp: str, columns, key=None):
        root = Path(tmp) / "sig"
        root.mkdir(parents=True, exist_ok=True)
        (root / "q01.sql").write_text("SELECT 1 AS id, 2 AS qty\n", encoding="utf-8")
        cfg_path = root / "crosscheck.toml"
        cfg_path.write_text(SIG_CONFIG, encoding="utf-8")
        cfg = config.load(cfg_path)
        out = Path(tmp) / "out"
        (out / "cube").mkdir(parents=True, exist_ok=True)
        (out / "cube" / "model.json").write_text(json.dumps(SIG_MODEL), encoding="utf-8")
        snapshot = {"schema_version": 1, "gold": {"q01": {"key": ["id"] if key is None else key,
                                                          "columns": columns}}}
        cat = Path(tmp) / "catalog.json"
        cat.write_text(json.dumps(snapshot), encoding="utf-8")
        return cfg, out, cat

    BASE_COLUMNS = [{"name": "id", "type": "integer", "nullable": False},
                    {"name": "qty", "type": "numeric(10,2)", "nullable": True}]

    def _run(self, cfg, out, cat):
        res = signature.run_signature(cfg, SimpleNamespace(gold=None, catalog=str(cat) if cat else None,
                                                           write_lock=None), out)
        return {c.id: c for c in res.checks}

    def test_equal_signature_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, out, cat = self._sig(tmp, self.BASE_COLUMNS)
            checks = self._run(cfg, out, cat)
            self.assertEqual(checks["signature:elaborated"].status, "pass")
            self.assertEqual(checks["signature:mismatch"].status, "pass")
            self.assertEqual(checks["signature:mismatch"].detail["diff_total"], 0)

    def test_each_diff_kind_is_detected(self):
        cases = {
            "implicit_cast": [{"name": "id", "type": "integer", "nullable": False, "source_type": "text"},
                              self.BASE_COLUMNS[1]],
            "alias": [{"name": "id", "type": "integer", "nullable": False, "source_name": "item_id"},
                      self.BASE_COLUMNS[1]],
            "default": [{"name": "id", "type": "integer", "nullable": False, "has_default": True},
                        self.BASE_COLUMNS[1]],
            "type": [{"name": "id", "type": "text", "nullable": False}, self.BASE_COLUMNS[1]],
            "nullability": [{"name": "id", "type": "integer", "nullable": False, "cube_nullable": True},
                            self.BASE_COLUMNS[1]],
        }
        for kind, columns in cases.items():
            with self.subTest(kind=kind):
                with tempfile.TemporaryDirectory() as tmp:
                    cfg, out, cat = self._sig(tmp, columns)
                    checks = self._run(cfg, out, cat)
                    self.assertEqual(checks["signature:mismatch"].status, "fail")
                    self.assertGreater(checks["signature:mismatch"].detail[f"diff_kind_counts"][kind], 0)
                    self.assertEqual(checks["signature:mismatch"].detail["mismatch_gold_ids"], ["q01"])

    def test_explicit_cast_is_informational_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            columns = [{"name": "id", "type": "integer", "nullable": False, "source_type": "text",
                        "explicit_cast": True}, self.BASE_COLUMNS[1]]
            cfg, out, cat = self._sig(tmp, columns)
            checks = self._run(cfg, out, cat)
            self.assertEqual(checks["signature:mismatch"].status, "pass")
            self.assertEqual(checks["signature:elaborated"].detail["explicit_cast_count"], 1)

    def test_key_and_column_order_diffs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, out, cat = self._sig(tmp, self.BASE_COLUMNS, key=[])
            checks = self._run(cfg, out, cat)
            self.assertGreater(checks["signature:mismatch"].detail["diff_kind_counts"]["key"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            cfg, out, cat = self._sig(tmp, list(reversed(self.BASE_COLUMNS)))
            checks = self._run(cfg, out, cat)
            self.assertGreater(checks["signature:mismatch"].detail["diff_kind_counts"]["column_order"], 0)

    def test_timestamp_without_tz_vs_cube_time_is_type_diff(self):
        model = {"cubes": [{"name": "item", "dimensions": [
            {"name": "id", "type": "time", "sql": "{CUBE}.id"},
            {"name": "qty", "type": "number", "sql": "{CUBE}.qty"}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            columns = [{"name": "id", "type": "timestamp without time zone", "nullable": False},
                       self.BASE_COLUMNS[1]]
            cfg, out, cat = self._sig(tmp, columns)
            (out / "cube" / "model.json").write_text(json.dumps(model), encoding="utf-8")
            checks = self._run(cfg, out, cat)
            self.assertGreater(checks["signature:mismatch"].detail["diff_kind_counts"]["type"], 0)

    def test_missing_snapshot_is_not_run_and_not_proven(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, out, cat = self._sig(tmp, self.BASE_COLUMNS)
            cat.unlink()
            res = signature.run_signature(cfg, SimpleNamespace(gold=None, catalog=str(cat), write_lock=None), out)
            by_id = {c.id: c for c in res.checks}
            self.assertEqual(by_id["signature:elaborated"].status, "not_run")
            self.assertEqual(by_id["signature:elaborated"].detail["reason"], "catalog_snapshot_missing")
            self.assertTrue(any("catalog_snapshot_missing" in line for line in res.not_proven))

    def test_statement_signature_ok_flags_mismatch(self):
        entry = {"name": "id", "type": "integer", "nullable": False}
        observed = {"columns": [{"name": "id", "type": "int4", "nullable": False}]}
        ok = signature.statement_signature_ok(None, {"columns": [entry]}, observed)
        self.assertTrue(ok)
        bad = signature.statement_signature_ok(None, {"columns": [{**entry, "type": "text"}]}, observed)
        self.assertFalse(bad)

    def test_default_verify_parser_has_challenge_option_and_guardrail_has_challenge(self):
        parser = sxc.parser()
        self.assertEqual(parser.parse_args(["verify", "--challenge", "c.toml"]).challenge, "c.toml")
        self.assertEqual(parser.parse_args(["guardrail", "commit", "--challenge", "c.toml"]).challenge, "c.toml")


if __name__ == "__main__":
    unittest.main()
