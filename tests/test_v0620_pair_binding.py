"""v0.62.0 tests: paired artifact source_id cross binding ([pairs] bind = true).

Pure Python, zero database/network/tool, never skipped.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pgfixture  # noqa: F401
import sxc
from semantic_crosscheck import config, pair_binding, report
from semantic_crosscheck.result import EXIT_CONFIG, StageError, inputs_fingerprint

ROOT = pgfixture.ROOT
DEMO = ROOT / "demo"

MINIMAL = '''version = 1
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
'''


def _project(tmp: str, extra: str = "") -> Path:
    root = Path(tmp) / "project"
    root.mkdir(parents=True)
    (root / "q01.sql").write_text("SELECT 1 AS id\n", encoding="utf-8", newline="\n")
    cfg_path = root / "crosscheck.toml"
    cfg_path.write_text(MINIMAL + extra, encoding="utf-8", newline="\n")
    return cfg_path


def _artifacts(cfg, out: Path) -> dict:
    files = {"build": ("build/shapes.ttl", "ttl bytes"), "cube": ("cube/model.json", '{"cubes": []}'),
             "reason": ("reason/result.json", '{"checks": []}'), "verify": ("verify/result.json", '{"checks": []}')}
    for stage, (rel, text) in files.items():
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    fp = inputs_fingerprint(cfg)
    for stage in files:
        pair_binding.write_source(cfg, out, stage, fp)
    return files


class PairBindingTest(unittest.TestCase):
    def test_bind_writes_source_json_and_all_pairs_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(_project(tmp, "\n[pairs]\nbind = true\n"))
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            doc = json.loads((out / "build" / "source.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["format"], "sxc-source-id/v1")
            self.assertEqual(doc["stage"], "build")
            self.assertEqual(doc["artifact"], "build/shapes.ttl")
            self.assertEqual(len(doc["source_id"]), 64)
            res = pair_binding.run_pairs(cfg, SimpleNamespace(), out)
            self.assertEqual(res.status, "pass")
            detail = {c.id: c for c in res.checks}
            self.assertEqual(detail["pair:source_binding"].detail["comparisons"], 4)
            self.assertEqual(detail["pair:artifact_digest"].detail["artifacts"], 4)
            self.assertEqual(detail["pair:legacy"].status, "pass")

    def test_tampered_cube_source_id_fails_pairs_and_refuses_verify_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(_project(tmp, "\n[pairs]\nbind = true\n"))
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            target = out / "cube" / "source.json"
            doc = json.loads(target.read_text(encoding="utf-8"))
            doc["source_id"] = "0" * 64
            target.write_text(json.dumps(doc), encoding="utf-8")
            res = pair_binding.run_pairs(cfg, SimpleNamespace(), out)
            binding = next(c for c in res.checks if c.id == "pair:source_binding")
            self.assertEqual(binding.status, "fail")
            self.assertEqual(binding.detail["mismatched"], 2)
            with self.assertRaises(StageError) as ctx:
                pair_binding.require_pairs(cfg, out, "verify")
            self.assertEqual(ctx.exception.exit_code, EXIT_CONFIG)
            message = str(ctx.exception)
            self.assertIn("cube->verify", message)
            self.assertIn("000000000000", message)
            self.assertNotIn(str(tmp), message)

    def test_every_paired_stage_refuses_to_start_after_a_build_with_other_inputs(self):
        """docs/pair-source-binding.md names reason, cube and verify; verify asked nothing. The exit code alone shows nothing: a
        missing earlier stage ends with 2 as well."""
        page = (ROOT / "docs" / "pair-source-binding.md").read_text(encoding="utf-8")
        self.assertIn("stages `reason`, `cube` and `verify` compare their predecessors'", page)
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = _project(tmp, "\n[pairs]\nbind = true\n")
            cfg = config.load(cfg_path)
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            pair_binding.write_source(cfg, out, "build", {**inputs_fingerprint(cfg), "config_sha256": "0" * 64})
            for stage in ("reason", "cube", "verify"):
                said = io.StringIO()
                with self.subTest(stage=stage), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                    self.assertEqual(sxc.main([stage, "--config", str(cfg_path), "--out", str(out)]), EXIT_CONFIG)
                    self.assertIn(f"pair build->{stage}: source_id mismatch", said.getvalue())
                    self.assertIn("run `sxc.py build` with the --config and --universe of this run", said.getvalue())

    def test_a_pass_names_what_the_source_id_is_made_of(self):
        """The version number is no part of it: two versions of the plugin with the same engine give one id."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(_project(tmp, "\n[pairs]\nbind = true\n"))
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            note = next(line for line in pair_binding.run_pairs(cfg, SimpleNamespace(), out).not_proven if "a pass says" in line)
            self.assertNotIn("version", note)
            reference = (ROOT / "docs" / "reference" / "cli.md").read_text(encoding="utf-8").split("\n")
            row = next(line for line in reference if line.startswith("| `pairs` | ") and "| 없음: " in line)
            self.assertIn("같은 설정·gold SQL·검증 엔진", row)
            inputs = inputs_fingerprint(cfg)
            for key, name in {**report._INPUT_NAMES, "config_sha256": "configuration"}.items():
                other = {**inputs, key: "0" * 64}
                with self.subTest(input=key):
                    self.assertNotEqual(pair_binding.source_id_from_inputs(other), pair_binding.source_id_from_inputs(inputs))
                    if key != "revision_query_sha256":           # optional, so the sentence does not name it
                        self.assertIn(name, note)
                    pair_binding.write_source(cfg, out, "cube", other)
                    binding = pair_binding.run_pairs(cfg, SimpleNamespace(), out).checks[0]
                    self.assertEqual((binding.id, binding.status), ("pair:source_binding", "fail"))

    def test_artifact_byte_change_fails_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(_project(tmp, "\n[pairs]\nbind = true\n"))
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            (out / "cube" / "model.json").write_text('{"cubes": [1]}', encoding="utf-8")
            res = pair_binding.run_pairs(cfg, SimpleNamespace(), out)
            digest = next(c for c in res.checks if c.id == "pair:artifact_digest")
            self.assertEqual(digest.status, "fail")
            self.assertEqual(digest.detail["mismatched_stages"], ["cube"])

    def test_missing_source_json_is_legacy_not_proven_and_refuses_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(_project(tmp, "\n[pairs]\nbind = true\n"))
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            (out / "build" / "source.json").unlink()
            res = pair_binding.run_pairs(cfg, SimpleNamespace(), out)
            legacy = next(c for c in res.checks if c.id == "pair:legacy")
            self.assertEqual(legacy.status, "not_run")
            self.assertEqual(legacy.detail["reason"], "source_id_absent")
            self.assertIn("build", legacy.detail["legacy_stages"])
            self.assertTrue(any("source_id_absent" in line for line in res.not_proven))
            with self.assertRaises(StageError) as ctx:
                pair_binding.require_pairs(cfg, out, "reason")
            self.assertEqual(ctx.exception.exit_code, EXIT_CONFIG)
            self.assertIn("pair_source_missing", str(ctx.exception))

    def test_without_pairs_configuration_nothing_is_written_or_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load(_project(tmp))
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            self.assertFalse((out / "build" / "source.json").exists())
            pair_binding.require_pairs(cfg, out, "verify")  # no-op
            res = pair_binding.run_pairs(cfg, SimpleNamespace(), out)
            self.assertEqual(res.checks[0].status, "not_run")
            self.assertEqual(res.checks[0].detail["reason"], "pairs_not_enabled")
            self.assertEqual(res.status, "not_run")

    def test_pairs_bind_must_be_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = _project(tmp, '\n[pairs]\nbind = "yes"\n')
            with self.assertRaises(StageError) as ctx:
                config.load(cfg_path)
            self.assertEqual(ctx.exception.exit_code, EXIT_CONFIG)

    def test_cli_pairs_and_report_pair_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = _project(tmp, "\n[pairs]\nbind = true\n")
            cfg = config.load(cfg_path)
            out = Path(tmp) / "out"
            _artifacts(cfg, out)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sxc.main(["pairs", "--config", str(cfg_path), "--out", str(out), "--quiet"])
            self.assertEqual(code, 0)
            doc = json.loads((out / "pairs" / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "pass")
            self.assertNotIn(str(tmp), json.dumps(doc))
            # report without --pair-check has no pair block (existing minimal out has no stage results)
            base_args = SimpleNamespace(permitted_assumptions=None, epistemic_audit=False, spec_lock=None,
                                        require_doctor=False, failure_attribution=False, blast_radius=None,
                                        guardrail_check=None, challenge_check=None, pair_check=False)
            report.run(cfg, base_args, out)
            plain = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertNotIn("pair_check", plain)
            opt = SimpleNamespace(**{**vars(base_args), "pair_check": True})
            rep = report.run(cfg, opt, out)
            summary = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["pair_check"]["status"], "pass")
            self.assertTrue(any(c.id == "pair:source_binding" for c in rep.checks))


if __name__ == "__main__":
    unittest.main()
