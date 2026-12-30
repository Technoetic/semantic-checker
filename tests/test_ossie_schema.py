"""The export of `ossie` against the official schema of the version that it names, and the numbers of its metrics.

Why: until v0.67.0 the export of the demo broke the schema of Apache Ossie (OSI) 0.1.1, which it names, in 57 places, so no
tool that follows the schema could read it, and each measure with a filter was written as if it had none. The schema file is pinned: core-spec/
osi-schema.json of the tag osi-0.1.1-rc1 (Apache-2.0, see THIRD_PARTY.md). The stage has the rules of that file as a table
of its own, because the plugin needs no JSON schema library; the first class compares both.

Pure Python over the demo configuration; no server and no other package.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import re
import sqlite3
import unittest
from unittest import mock

import pgfixture
from test_optional_stages import DemoCase
from semantic_crosscheck import cube_gen, ossie

PINNED = pgfixture.ROOT / "tests/fixtures/ossie/osi-schema-0.1.1.json"
SCHEMA = json.loads(PINNED.read_text(encoding="utf-8"))
SHA256 = "c1e9adec39562786aa78809665fba568797b15f4c53a0847d9cbcf2dead1bc94"
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}
SCHEMA_WORDS = {"type", "const", "enum", "oneOf", "$ref", "properties", "required", "additionalProperties", "items", "minItems",
                "description", "title", "$schema", "$id", "$defs"}


def breaks(value, rule=SCHEMA, path="document") -> list:
    """Where a value breaks the pinned file: JSON Schema, as far as the file uses it."""
    if not set(rule) <= SCHEMA_WORDS:
        raise AssertionError(f"this test does not know {sorted(set(rule) - SCHEMA_WORDS)}")
    if "$ref" in rule:
        return breaks(value, SCHEMA["$defs"][rule["$ref"].rsplit("/", 1)[1]], path)
    if "type" in rule and not isinstance(value, TYPES[rule["type"]]):
        return [f"{path}: type"]
    if value != rule.get("const", value) or value not in rule.get("enum", [value]):
        return [f"{path}: value"]
    if "oneOf" in rule and sum(not breaks(value, one, path) for one in rule["oneOf"]) != 1:
        return [f"{path}: oneOf"]
    found = []
    if isinstance(value, dict):
        kinds = rule.get("properties", {})
        found += [f"{path}.{key}: missing" for key in rule.get("required", []) if key not in value]
        found += [f"{path}.{key}: unknown" for key in value if key not in kinds and rule.get("additionalProperties") is False]
        found += [error for key in value if key in kinds for error in breaks(value[key], kinds[key], f"{path}.{key}")]
    if isinstance(value, list):
        found += [f"{path}: too few"] if len(value) < rule.get("minItems", 0) else []
        found += [error for n, item in enumerate(value) for error in breaks(item, rule.get("items", {}), f"{path}[{n}]")]
    return found


def notation(rule) -> str:
    """A property of the pinned file as ossie.OBJECTS writes it."""
    if "$ref" in rule:
        return rule["$ref"].rsplit("/", 1)[1]
    if "const" in rule:
        return "Version"
    if rule["type"] == "array":
        return f"{notation(rule['items'])}[{rule.get('minItems', '')}]"
    return {"string": "text", "boolean": "bool"}[rule["type"]]


def read(path) -> dict:
    """The exported file. YAML 1.2 contains JSON, and all but the first two lines are JSON."""
    version, key, payload = path.read_text(encoding="utf-8").split("\n", 2)
    return {"version": re.fullmatch(r'version: "([^"]*)"', version)[1], key.removesuffix(":"): json.loads(payload)}


class SchemaTest(unittest.TestCase):
    def test_the_pinned_file_is_the_one_of_the_tag(self):
        self.assertEqual(hashlib.sha256(PINNED.read_bytes()).hexdigest(), SHA256)

    def test_the_rules_of_the_stage_are_those_of_the_file(self):
        for name, keys in ossie.OBJECTS.items():
            official = SCHEMA if name == "Document" else SCHEMA["$defs"][name]
            with self.subTest(object=name):
                self.assertIs(official["additionalProperties"], False)
                self.assertEqual({key[:-1] for key in keys if key.endswith("!")}, set(official.get("required", [])))
                for key, kind in keys.items():
                    self.assertEqual(notation(official["properties"][key.removesuffix("!")]), kind, key)
        words = {"Version": (SCHEMA["properties"]["version"]["const"],), **{n: tuple(SCHEMA["$defs"][n]["enum"])
                                                                           for n in ("Dialect", "Vendor")}}
        self.assertEqual(ossie.WORDS, words)
        self.assertIn(ossie.DIALECT, words["Dialect"])
        self.assertIn(ossie.VENDOR, words["Vendor"])

    @unittest.skipUnless(importlib.util.find_spec("pglast"), "needs pglast, which holds the word lists of PostgreSQL 17")
    def test_the_reserved_words_are_those_of_postgresql(self):
        from pglast import keywords
        self.assertEqual(ossie.RESERVED, frozenset(keywords.RESERVED_KEYWORDS) | frozenset(keywords.TYPE_FUNC_NAME_KEYWORDS))


# Measures of the demo tables without a filter, of every kind, with and without the grain column in the key.
MEASURES = "".join(f"""
[measures.{name}]
entity = "{entity}"
column = "{column}"
agg = "{agg}"
by = "part_id"
{more}""" for name, entity, column, agg, more in (
    ("open_sum", "sales_order", "qty_open", "sum", ""), ("open_count", "sales_order", "qty_open", "count", ""),
    ("open_least", "sales_order", "qty_open", "min", ""), ("open_most", "sales_order", "qty_open", "max", ""),
    ("stock_sum", "stock", "qty", "sum", 'closure_join = "ancestor"\n')))


class ExportTest(DemoCase):
    def export(self, *options) -> tuple:
        """(exit code, console text, exported document or None)"""
        target = self.project / "model.ossie.yaml"
        code, text = self.stage("ossie", "--export", target, *options)
        return code, text, read(target) if target.is_file() else None

    def model(self) -> dict:
        code, text, document = self.export()
        self.assertEqual(code, 0, text)
        self.assertEqual(breaks(document), [])
        return document["semantic_model"][0]

    def own(self, model) -> dict:
        """What the export says about itself in the one place that the schema leaves for it."""
        (extension,) = model["custom_extensions"]
        self.assertEqual(extension["vendor_name"], "COMMON")
        return json.loads(extension["data"])

    def test_the_demo_follows_the_schema_and_says_what_is_missing(self):
        code, text, document = self.export()
        self.assertEqual(code, 0, text)
        self.assertEqual(breaks(document), [])
        self.assertEqual(self.result("ossie")["by_id"]["ossie:schema"]["status"], "pass")
        self.assertIn("4 of 4 measures are not metrics of the export", text)
        self.assertIn("consigned, firm_open, firm_open_dated, on_hand", text)
        self.assertIn("a newer converter may refuse this version", text)

    def test_every_break_of_the_schema_is_found_by_the_stage(self):
        self.edit(append=MEASURES)
        document = {"version": "0.1.1", "semantic_model": [self.model()]}
        self.assertEqual(ossie.schema_errors(document), [])
        model, first = (lambda d: d["semantic_model"][0]), (lambda d, part: d["semantic_model"][0][part][0])
        for name, plant in {
            "keys at the top": lambda d: d.update(spec="apache-ossie-osi", generator="semantic-crosscheck"),
            "one model instead of a list": lambda d: d.update(semantic_model=model(d)),
            "another version": lambda d: d.update(version="0.3.0.dev0"),
            "no name": lambda d: model(d).pop("name"),
            "no data set": lambda d: model(d).update(datasets=[]),
            "the list of losses beside the model": lambda d: model(d).update(loss_disclosure={}),
            "a key as text": lambda d: first(d, "datasets").update(primary_key="part_id"),
            "a role": lambda d: first(d, "datasets")["fields"][0].update(role="primary_key"),
            "dimension as true": lambda d: first(d, "datasets")["fields"][0].update(dimension=True),
            "is_time as a number": lambda d: first(d, "datasets")["fields"][0].update(dimension={"is_time": 1}),
            "a dialect of its own": lambda d: first(d, "datasets")["fields"][0].update(
                expression={"dialects": [{"dialect": "POSTGRESQL", "expression": "part_id"}]}),
            "no dialect": lambda d: first(d, "datasets")["fields"][0].update(expression={"dialects": []}),
            "a kind": lambda d: first(d, "relationships").update(kind="hierarchy_edge"),
            "no column": lambda d: first(d, "relationships").update(to_columns=[]),
            "a metric without its SQL": lambda d: first(d, "metrics").pop("expression"),
            "a metric with an aggregation": lambda d: first(d, "metrics").update(aggregation="sum"),
            "a vendor of its own": lambda d: model(d).update(custom_extensions=[{"vendor_name": "SXC", "data": "{}"}]),
            "an object as extension data": lambda d: model(d).update(custom_extensions=[{"vendor_name": "COMMON", "data": {}}]),
        }.items():
            with self.subTest(planted=name):
                broken = copy.deepcopy(document)
                plant(broken)
                self.assertTrue(breaks(broken), "the pinned file allows this")
                self.assertEqual(len(ossie.schema_errors(broken)), len(breaks(broken)))

    def test_a_document_that_breaks_the_schema_is_not_written(self):
        self.export()
        target = self.project / "model.ossie.yaml"
        before = target.read_bytes()
        with mock.patch.object(ossie, "DIALECT", "POSTGRESQL"):
            code, text, _ = self.export()
        self.assertEqual(code, 1, text)
        self.assertRegex(text, r"FAIL +ossie:schema .*first=document\.semantic_model\[0\]\.datasets\[0\]\.fields\[0\]")
        self.assertRegex(text, r"FAIL +ossie:export .*reason=schema_violation")
        self.assertIn("next: nothing was written, and an earlier export is unchanged", text)
        self.assertEqual(target.read_bytes(), before)

    def test_a_metric_gives_the_number_of_its_measure(self):
        self.edit(append=MEASURES)
        metrics = {m["name"]: m["expression"]["dialects"] for m in self.model()["metrics"]}
        self.assertEqual(sorted(metrics), ["open_count", "open_least", "open_most", "open_sum", "stock_sum"])
        self.assertEqual(metrics["stock_sum"], [{"dialect": "ANSI_SQL", "expression": "SUM(stock.qty)"}])
        self.assertEqual(metrics["open_sum"][0]["expression"],
                         "SUM(CASE WHEN sales_order.part_id IS NOT NULL THEN sales_order.qty_open END)")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE sales_order (order_id, part_id, qty_open)")
        db.execute("CREATE TABLE stock (part_id, location_id, qty)")
        db.executemany("INSERT INTO sales_order VALUES (?, ?, ?)", ((1, "A", 5), (2, "A", None), (3, "B", 2), (4, None, 90),
                                                                   (5, None, -90), (6, None, 7)))
        db.executemany("INSERT INTO stock VALUES (?, ?, ?)", (("A", "MAIN", 4), ("A", "SUB", 6)))
        for name, (dialect,) in metrics.items():
            measure = self.cfg.measures[name]
            with self.subTest(measure=name):   # the reference is the SQL that the Cube model gets for the measure
                wanted = db.execute(f"SELECT {measure.agg}(t.{measure.column}) FROM {measure.entity} t "
                                    f"WHERE {cube_gen.where_sql(measure)}").fetchone()
                self.assertEqual(db.execute(f"SELECT {dialect['expression']} FROM {measure.entity}").fetchone(), wanted)

    def test_a_measure_with_a_filter_is_described_and_no_metric(self):
        self.edit(append=MEASURES)
        model = self.model()
        self.assertFalse({"firm_open", "firm_open_dated", "on_hand", "consigned"} & {m["name"] for m in model["metrics"]})
        own = self.own(model)
        described = {m["measure"]: m for m in own["measures_without_metric"]}
        self.assertEqual(sorted(described), ["consigned", "firm_open", "firm_open_dated", "on_hand"])
        self.assertEqual((described["firm_open_dated"]["filter_columns"], described["firm_open_dated"]["date_column"]),
                         (["status"], "due_date"))
        self.assertEqual(described["on_hand"]["normalized_filter_columns"], ["location_id"])
        self.assertEqual(own["loss_disclosure"]["partial_measures"],
                         ["consigned", "firm_open", "firm_open_dated", "on_hand", "stock_sum"])   # stock_sum: closure_join
        exported = (self.project / "model.ossie.yaml").read_text(encoding="utf-8")
        for value in ("FIRM", "MAIN", "CONSIGN", "qty_open > t.qty_total"):
            self.assertNotIn(value, exported)

    def test_the_roles_of_columns_are_told_by_the_schema(self):
        self.edit(append=MEASURES)
        fields = {(d["name"], f["name"]): f.get("dimension") for d in self.model()["datasets"] for f in d["fields"]}
        self.assertEqual(fields["sales_order", "due_date"], {"is_time": True})
        self.assertEqual(fields["sales_order", "part_id"], {"is_time": False})
        self.assertIsNone(fields["sales_order", "qty_open"])

    def test_reserved_words_are_quoted(self):
        self.edit(append="""
[entities.order]
table = "sxc_demo.sales_order"
key = ["order_id"]

[measures.odd]
entity = "order"
column = "end"
agg = "sum"
by = "user"
""")
        model = self.model()
        (metric,) = model["metrics"]
        sql = metric["expression"]["dialects"][0]["expression"]
        self.assertEqual(sql, 'SUM(CASE WHEN "order"."user" IS NOT NULL THEN "order"."end" END)')
        (order,) = [d for d in model["datasets"] if d["name"] == "order"]
        self.assertEqual([f["expression"]["dialects"][0]["expression"] for f in order["fields"]], ["order_id", '"end"', '"user"'])

    def test_a_reference_to_a_key_of_several_columns_is_left_out_and_named(self):
        self.edit(append='''
[measures.per_place]
entity = "sales_order"
column = "qty_open"
agg = "sum"
by = "part_id"
node = "stock"
''')
        code, text, document = self.export()
        self.assertEqual(code, 0, text)
        self.assertEqual(breaks(document), [])
        links = {r["name"]: r for r in document["semantic_model"][0]["relationships"]}
        self.assertNotIn("measure_per_place_to_stock", links)
        self.assertIn("measure_firm_open_to_part", links)
        self.assertTrue(all(len(r["from_columns"]) == len(r["to_columns"]) for r in links.values()))
        self.assertIn("because the key of their target has several columns: measure_per_place_to_stock", text)
        self.assertEqual(self.own(document["semantic_model"][0])["loss_disclosure"]["omitted_relationships"],
                         ["measure_per_place_to_stock"])

    def test_full_coverage_still_needs_every_declaration(self):
        code, text, document = self.export("--require-full-coverage")
        self.assertEqual(code, 1, text)
        self.assertRegex(text, r"FAIL +ossie:coverage")
        self.assertEqual(breaks(document), [])


if __name__ == "__main__":
    unittest.main()
