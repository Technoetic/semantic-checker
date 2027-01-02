"""v0.71.0 tests: change-audit (SHACL terms, version diff, conversion loss).

Pure Python, zero database/network/external tools, never skipped. The five
adopted pre-release probes are exercised here: truncation boundaries,
collection completeness/order/identity, guarantee-sentence counterexamples,
actual-artifact (canonical hash) verification, and silence-path positive
controls with degenerate inputs.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pgfixture  # noqa: F401
import sxc
from semantic_crosscheck import change_audit, config, stage_maturity

PREFIX = "@prefix sh: <http://www.w3.org/ns/shacl#> .\n@prefix ex: <http://example.com/ns#> .\n"


def _args(**overrides):
    base = dict(shapes=None, allow_shacl12=False, old=None, new=None, kind=None,
                allow_breaking=False, conversion_loss=False, require_no_loss=False,
                config=None, out=None, quiet=True)
    base.update(overrides)
    return SimpleNamespace(**base)


class ShaclTermAuditTest(unittest.TestCase):
    def test_clean_shacl10_graph_passes(self):  # silence positive control
        found = change_audit.shacl_term_audit(
            PREFIX + "ex:S a sh:NodeShape ; sh:targetClass ex:Person ;"
                     " sh:property [ sh:path ex:email ; sh:minCount 1 ] .")
        self.assertEqual(found["unknown_terms"], [])
        self.assertEqual(found["shacl12_terms"], [])
        self.assertIn("sh:minCount", found["shacl10_terms"])

    def test_shacl12_terms_are_declared_unsupported(self):
        for term in ("uniqueValuesFor", "someValue", "subsetOf", "targetWhere",
                     "ByTypes", "Trace", "agentInstruction", "memberShape"):
            found = change_audit.shacl_term_audit(
                PREFIX + f"ex:S a sh:NodeShape ; sh:property [ sh:path ex:p ; sh:{term} ex:q ] .")
            self.assertEqual(found["shacl12_terms"], [f"sh:{term}"], term)

    def test_unknown_term_is_a_typo_suspect(self):  # guarantee counterexample
        found = change_audit.shacl_term_audit(
            PREFIX + "ex:S a sh:NodeShape ; sh:property [ sh:path ex:p ; sh:mincount 1 ] .")
        self.assertEqual(found["unknown_terms"], ["sh:mincount"])

    def test_alternate_prefix_and_full_iri_count(self):
        found = change_audit.shacl_term_audit(
            "@prefix shapes: <http://www.w3.org/ns/shacl#> .\n"
            "ex:S a shapes:NodeShape ; <http://www.w3.org/ns/shacl#uniqueValuesFor> ex:p ."
            .replace("ex:S", "<http://example.com/S>").replace("ex:p", "<http://example.com/p>"))
        self.assertEqual(found["shacl12_terms"], ["sh:uniqueValuesFor"])
        self.assertIn("sh:NodeShape", found["shacl10_terms"])

    def test_terms_in_strings_and_comments_are_not_uses(self):
        found = change_audit.shacl_term_audit(
            PREFIX + '# sh:uniqueValuesFor in a comment\n'
                     'ex:S a sh:NodeShape ; sh:message "sh:someValue in a string" .')
        self.assertEqual(found["shacl12_terms"], [])
        self.assertEqual(found["unknown_terms"], [])

    def test_prefix_redefinition_does_not_rewrite_earlier_uses(self):
        found = change_audit.shacl_term_audit(
            "@prefix sh: <http://www.w3.org/ns/shacl#> .\n"
            "<http://example.com/S> a sh:NodeShape .\n"
            "@prefix sh: <http://example.com/ns#> .\n"
            "<http://example.com/S> sh:uniqueValuesFor <http://example.com/p> .")
        self.assertEqual(found["shacl12_terms"], [])
        self.assertEqual(found["shacl10_terms"], ["sh:NodeShape"])

    def test_list_form_of_a_10_term_is_a_delta_form(self):
        found = change_audit.shacl_term_audit(
            PREFIX + "ex:S a sh:NodeShape ; sh:property [ sh:path ex:p ;"
                     " sh:class ( ex:A ex:B ) ] .")
        self.assertEqual(found["delta_forms"], ["sh:class (list form)"])
        self.assertEqual(found["shacl12_terms"], [])

    def test_stage_fails_closed_and_allow_flag_declares(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shapes.ttl"
            path.write_text(PREFIX + "ex:S a sh:NodeShape ; sh:targetWhere ex:q .")
            res = change_audit.run(None, _args(shapes=str(path)), Path(tmp))
            self.assertEqual(res.status, "fail")
            res = change_audit.run(None, _args(shapes=str(path), allow_shacl12=True), Path(tmp))
            self.assertEqual(res.status, "pass")
            path.write_text(PREFIX + "ex:S a sh:NodeShape ; sh:targetWheree ex:q .")
            res = change_audit.run(None, _args(shapes=str(path), allow_shacl12=True), Path(tmp))
            self.assertEqual(res.status, "fail")  # unknown fails even when declared


class VersionDiffTest(unittest.TestCase):
    def _cube(self, measures):
        return json.dumps({"cubes": [{"name": "orders", "measures": measures,
                                      "dimensions": [{"name": "id", "type": "number",
                                                      "primaryKey": True}]}]})

    def test_removed_measure_breaks_added_does_not(self):
        old = self._cube([{"name": "total", "type": "sum", "sql": "amount"}])
        new = self._cube([{"name": "total", "type": "sum", "sql": "amount"},
                          {"name": "count", "type": "count"}])
        found = change_audit.version_diff("cube", old, new)
        self.assertEqual(found["breaking_count"], 0)
        found = change_audit.version_diff("cube", new, old)
        self.assertEqual(found["breaking_count"], 1)
        self.assertEqual(found["breaking"][0]["reason"], "removed")

    def test_rename_is_one_breaking_entry_not_delete_plus_add(self):
        old = self._cube([{"name": "total", "type": "sum", "sql": "amount"}])
        new = self._cube([{"name": "gross", "type": "sum", "sql": "amount"}])
        found = change_audit.version_diff("cube", old, new)
        self.assertEqual(len(found["renames"]), 1)
        self.assertEqual(found["breaking_count"], 1)
        self.assertEqual(found["non_breaking_count"], 0)

    def test_ambiguous_rename_is_not_guessed(self):  # collection identity probe
        old = self._cube([{"name": "a", "type": "count"}, {"name": "b", "type": "count"}])
        new = self._cube([{"name": "c", "type": "count"}, {"name": "d", "type": "count"}])
        found = change_audit.version_diff("cube", old, new)
        self.assertEqual(found["renames"], [])
        self.assertEqual(found["breaking_count"], 2)

    def test_second_cube_and_proto_name_are_processed(self):  # collection probe
        old = json.dumps({"cubes": [{"name": "a", "measures": []},
                                    {"name": "__proto__",
                                     "measures": [{"name": "m", "type": "count"}]}]})
        new = json.dumps({"cubes": [{"name": "a", "measures": []},
                                    {"name": "__proto__", "measures": []}]})
        found = change_audit.version_diff("cube", old, new)
        self.assertEqual(found["breaking_count"], 1)
        self.assertIn("__proto__", found["breaking"][0]["member"])

    def test_order_does_not_change_the_grade(self):  # shuffle probe
        measures = [{"name": n, "type": "count"} for n in ("a", "b", "c")]
        old = self._cube(measures)
        new = self._cube(list(reversed(measures[:2])))
        forward = change_audit.version_diff("cube", old, new)
        shuffled = change_audit.version_diff(
            "cube", self._cube(list(reversed(measures))), self._cube(measures[:2]))
        self.assertEqual(forward["breaking_count"], shuffled["breaking_count"])

    def test_duplicate_member_is_rejected(self):
        dup = self._cube([{"name": "a", "type": "count"}, {"name": "a", "type": "sum"}])
        with self.assertRaises(change_audit.ChangeAuditError):
            change_audit.version_diff("cube", dup, dup)

    def test_truncation_keeps_the_count_and_flags_it(self):  # cap probe
        many = [{"name": f"m{i}", "type": "count"} for i in range(250)]
        found = change_audit.version_diff("cube", self._cube(many), self._cube([]))
        self.assertEqual(found["breaking_count"], 250)
        self.assertEqual(len(found["breaking"]), change_audit.MAX_REPORTED)
        self.assertTrue(found["truncated"])

    def test_identical_versions_pass(self):  # silence positive control
        same = self._cube([{"name": "total", "type": "sum", "sql": "amount"}])
        found = change_audit.version_diff("cube", same, same)
        self.assertEqual((found["breaking_count"], found["non_breaking_count"]), (0, 0))

    def test_odcs_required_and_type_changes_break(self):
        def doc(required, logical="number"):
            return json.dumps({"schema": [{"name": "orders", "properties": [
                {"name": "total", "logicalType": logical, "required": required}]}]})
        self.assertEqual(change_audit.version_diff(
            "odcs", doc(False), doc(True))["breaking_count"], 1)
        self.assertEqual(change_audit.version_diff(
            "odcs", doc(True), doc(False))["breaking_count"], 0)
        self.assertEqual(change_audit.version_diff(
            "odcs", doc(False), doc(False, "string"))["breaking_count"], 1)

    def test_ddl_widening_relaxes_narrowing_and_not_null_break(self):
        old = "CREATE TABLE t (id integer PRIMARY KEY, amount integer);"
        widened = "CREATE TABLE t (id integer PRIMARY KEY, amount bigint);"
        self.assertEqual(change_audit.version_diff("ddl", old, widened)["breaking_count"], 0)
        self.assertEqual(change_audit.version_diff("ddl", widened, old)["breaking_count"], 1)
        not_null = "CREATE TABLE t (id integer PRIMARY KEY, amount integer NOT NULL);"
        self.assertEqual(change_audit.version_diff("ddl", old, not_null)["breaking_count"], 1)
        with self.assertRaises(change_audit.ChangeAuditError):
            change_audit.version_diff("ddl", old, old + " ALTER TABLE t ADD COLUMN x int;")

    def test_shacl_bound_tightening_breaks_relaxing_does_not(self):
        def shapes(min_count):
            return (PREFIX + f"ex:S a sh:NodeShape ; sh:property "
                             f"[ sh:path ex:p ; sh:minCount {min_count} ] .")
        self.assertEqual(change_audit.version_diff(
            "shacl", shapes(1), shapes(2))["breaking_count"], 1)
        self.assertEqual(change_audit.version_diff(
            "shacl", shapes(2), shapes(1))["breaking_count"], 0)
        added = shapes(1).replace("sh:minCount 1", "sh:minCount 1 ; sh:maxCount 3")
        self.assertEqual(change_audit.version_diff(
            "shacl", shapes(1), added)["breaking_count"], 1)


class ConversionLossTest(unittest.TestCase):
    def _cfg(self):
        demo = Path(__file__).resolve().parent.parent / "demo" / "crosscheck.toml"
        return config.load(demo)

    def test_losses_are_named_with_converter_and_reason(self):
        found = change_audit.conversion_loss(self._cfg())
        self.assertGreater(found["loss_count"], 0)
        for loss in found["losses"]:
            self.assertIn(loss["converter"], ("shapes_ttl", "odcs", "ossie"))
            self.assertTrue(loss["kind"] and loss["reason"])
        self.assertTrue(found["reproducible"])
        self.assertEqual(set(found["artifacts"]), {"shapes_ttl", "odcs", "ossie"})

    def test_require_no_loss_fails_on_the_demo_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = change_audit.run(self._cfg(), _args(conversion_loss=True), Path(tmp))
            self.assertEqual(res.status, "pass")  # reported, not silent
            res = change_audit.run(self._cfg(), _args(conversion_loss=True,
                                                      require_no_loss=True), Path(tmp))
            self.assertEqual(res.status, "fail")

    def test_canonical_hash_ignores_order_and_blank_labels(self):  # artifact probe
        one = PREFIX + ("ex:S a sh:NodeShape ; sh:property [ sh:path ex:p ; sh:minCount 1 ] ;"
                        " sh:targetClass ex:Person .")
        two = PREFIX + ("ex:S sh:targetClass ex:Person ; a sh:NodeShape ;"
                        " sh:property [ sh:minCount 1 ; sh:path ex:p ] .")
        self.assertEqual(change_audit.canonical_turtle_sha256(one),
                         change_audit.canonical_turtle_sha256(two))
        three = one.replace("sh:minCount 1", "sh:minCount 2")
        self.assertNotEqual(change_audit.canonical_turtle_sha256(one),
                            change_audit.canonical_turtle_sha256(three))


class StageWiringTest(unittest.TestCase):
    def test_stage_is_registered_and_labeled(self):
        self.assertIn("change-audit", sxc.STAGES)
        self.assertEqual(stage_maturity.validate_registry(sxc.STAGES), [])

    def test_modifier_without_its_mode_is_an_error(self):
        with self.assertRaises(sxc.StageError):
            change_audit.prepare_run(_args(allow_breaking=True), None)
        with self.assertRaises(sxc.StageError):
            change_audit.prepare_run(_args(shapes="x.ttl", require_no_loss=True), None)
        with self.assertRaises(sxc.StageError):
            change_audit.prepare_run(_args(old="a", kind="cube"), None)
        with self.assertRaises(sxc.StageError):
            change_audit.prepare_run(_args(), None)

    def test_unreadable_input_fails_closed(self):  # degenerate input probe
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp) / "old.json", Path(tmp) / "new.json"
            old.write_text("not json")
            new.write_text("{}")
            res = change_audit.run(None, _args(old=str(old), new=str(new), kind="cube"),
                                   Path(tmp))
            self.assertEqual(res.status, "fail")


if __name__ == "__main__":
    unittest.main()
