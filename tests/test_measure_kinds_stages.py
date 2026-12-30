"""Every stage besides cube, verify and expect that reads measures, on the bakery: it judges averages, distinct counts, ratios,
combinations and the settings filter_not, filter_range and timezone rightly, or it answers not_run with the reason
unsupported_measure_kind and the name of the measure. No server is needed: the stages run through the command line.
"""

import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bakeryworld as bakery
import pgfixture
import sxc
from semantic_crosscheck import config, contracts, cube_gen, db, evidence, metric_evidence, mutate, okf, ossie
from semantic_crosscheck.result import EXIT_CONFIG, StageError
from test_measure_kinds import Catalog

COMPOSED = ("profit", "margin_pct", "gift_share", "profit_by_day", "margin_by_day")
CHANGES = {   # what changes: (old text, new text, the measure or gold query)
    "scale": ("scale = 100\n", "scale = 10\n", "margin_pct"),
    "numerator": ('numerator = "gifts"', 'numerator = "paid_lines"', "gift_share"),
    "denominator": ('denominator = "sales"', 'denominator = "paid_lines"', "gift_share"),
    "terms": ("loss = -1 }", "loss = 1 }", "profit"),
    "filter_not": ('entry_type = ["TRANSFER", "STAFF"]', 'entry_type = ["TRANSFER"]', "paid_lines"),
    "filter_range": ("min_exclusive = 0 ", "min_inclusive = 0 ", "paid_lines"),
    "filter": ("is_gift = [true]", "is_gift = [false]", "gifts"),
    "agg": ('column = "unit_price"\nagg = "avg"', 'column = "unit_price"\nagg = "sum"', "avg_price"),
    "timezone": ('timezone = "Asia/Seoul"\ncolumn = "unit_price"', 'timezone = "Asia/Tokyo"\ncolumn = "unit_price"', "price_by_day"),
    "decimals": ("decimals = { margin_pct = 2 }", "decimals = { margin_pct = 1 }", "margin"),
}


class StageTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="sxc_t_kinds_stages_"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = bakery.write(self.folder, bakery.text())
        self.out = self.folder / "out"

    def stage(self, name, *args, path=None):
        """(exit code, console, result.json) of a stage. A connection is refused, so nothing reaches a server."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), \
                mock.patch.object(db, "connect", side_effect=AssertionError("no database here")):
            code = sxc.main([name, "--config", str(path or self.path), "--out", str(self.out), *map(str, args)])
        return code, said.getvalue(), json.loads((self.out / name.replace("-", "_") / "result.json").read_text(encoding="utf-8"))

    def changed(self, name) -> Path:
        old, new, _entry = CHANGES[name]
        text = self.path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path = self.folder / f"changed_{name}.toml"
        path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")
        return path

    def document(self, name, value) -> Path:
        path = self.folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def unsupported(self, result) -> list:
        return [c.get("config_ref") for c in result["checks"] if c["status"] == "not_run"
                and c["detail"].get("reason") == "unsupported_measure_kind"]


class Drift(StageTest):
    def test_the_lock_of_a_measure_of_today_is_what_it_was(self):
        """The digests that v0.67.0 wrote for the demo: a lock written before the settings existed stays valid."""
        lock = contracts.build_lock(config.load(pgfixture.DEMO_CONFIG))["declarations"]
        self.assertEqual({name: lock[name] for name in ("measure:firm_open", "measure:firm_open_dated", "gold:q03_stock")},
                         {"measure:firm_open": "8b09d20cae57c48b30af36636d77b5dd44fc69d014944b1bef86156be18a7aed",
                          "measure:firm_open_dated": "4fb1a44ff6dc01e8589281262e8ff23c1553e9e17aa9bfae1a7ee489cfa8c85d",
                          "gold:q03_stock": "489a682927fe427bd34dd35a05f350468f66564dcb1a4359722caf94ae4d5ed6"})

    def test_contracts_and_impact_see_every_setting(self):
        lock = self.folder / "lock.json"
        self.stage("contracts", "--snapshot", lock)
        same = self.stage("contracts", "--check", lock)[2]["checks"]        # the exit code also needs pyoxigraph
        self.assertEqual([c["status"] for c in same if c["id"] == "contracts:drift"], ["pass"])
        for name, (_old, _new, entry) in CHANGES.items():
            with self.subTest(name):
                path = self.changed(name)
                code, _said, result = self.stage("contracts", "--check", lock, path=path)
                drift = next(c for c in result["checks"] if c["id"] == "contracts:drift")
                self.assertEqual((code, drift["status"], drift["detail"]["drifted_count"]), (1, "fail", 1))
                self.assertEqual(self.stage("impact", "--config-new", path)[0], 0)
                report = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
                kind = "gold" if name == "decimals" else "measures"
                self.assertEqual([e["path"] for e in report["changed_entries"]], [f"{kind}.{entry}.{name}"])
                self.assertIn("verify", report["must_rerun_stages"])

    def test_a_changed_measure_names_the_measures_made_of_it(self):
        path = self.folder / "changed.toml"
        path.write_text(self.path.read_text(encoding="utf-8").replace('column = "cost"', 'column = "amount"', 1), encoding="utf-8")
        self.stage("impact", "--config-new", path)
        report = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
        named = {c.split(":", 2)[2].split(".")[0 if c.startswith("v4") else 0] for c in report["concrete_check_ids"] if c.startswith("v4:")}
        self.assertEqual(named, {"cost", "profit", "margin_pct"})
        self.assertLessEqual({"v3:total:m_cost.value", "v3:total:m_profit.value", "v3:total:m_margin_pct.value",
                              "v4:measure_term_drop:profit.cost", "v4:measure_agg_to_max:cost"}, set(report["concrete_check_ids"]))
        self.assertNotIn("v4:measure_agg_to_max:margin_pct", report["concrete_check_ids"])

    def test_every_named_mutant_exists(self):
        """impact may name only checks that verify makes."""
        for name in ("scale", "terms", "filter_not", "agg"):
            path = self.changed(name)
            self.stage("impact", "--config-new", path)
            report = json.loads((self.out / "impact" / "blast_radius.json").read_text(encoding="utf-8"))
            known = {f"v4:{op}:{target}" for op, target in evidence.operator_targets(config.load(path))}
            self.assertLessEqual({c for c in report["concrete_check_ids"] if c.startswith("v4:")}, known)


class Decisions(StageTest):
    def test_an_option_cannot_change_the_kind(self):
        """An option may exchange sum, count, min and max. A ratio has no column that a sum could add up."""
        for name, kind in (("margin_pct", "ratio"), ("profit", "combine"), ("avg_price", "avg"), ("customers", "count_distinct")):
            with self.subTest(name):
                path = self.folder / f"{name}.toml"
                path.write_text(self.path.read_text(encoding="utf-8") + f'\n[decisions.d.options.a.overrides]\n"measures.{name}.agg" = "sum"\n',
                                encoding="utf-8")
                with self.assertRaises(StageError) as caught:
                    config.load(path)
                self.assertEqual(caught.exception.exit_code, EXIT_CONFIG)
                self.assertIn(f"measures.{name}.agg", str(caught.exception))
                self.assertIn(f'agg = "{kind}"', str(caught.exception))

    def universe(self, option: str):
        path = self.folder / "universe.toml"
        path.write_text(self.path.read_text(encoding="utf-8") + '\n[decisions.d.options.a.overrides]\n"measures.cost.agg" = "max"\n'
                        '[decisions.d.options.b.overrides]\n"measures.weight.agg" = "max"\n'
                        f'[universes.u]\ndecisions = {{ d = "{option}" }}\n', encoding="utf-8")
        return config.with_universe(config.load(path), "u")[0]

    def test_a_part_stays_a_sum_or_a_count(self):
        """profit adds cost up. The option that makes cost a maximum is refused where it is chosen."""
        self.assertEqual(self.universe("b").measures["weight"].agg, "max")
        with self.assertRaises(StageError) as caught:
            self.universe("a")
        self.assertIn('[measures.profit]: terms.cost names cost with agg = "max"', str(caught.exception))

    def test_single_rows_are_not_joined_to_the_closure(self):
        """Refused in the entry and where an option asks for it. The message says what the measure is: a measure with a date, or
        a combination of such measures, which has no date_column of its own."""
        text, path = self.path.read_text(encoding="utf-8"), self.folder / "joined.toml"
        option = '\n[decisions.d.options.a.overrides]\n"measures.{}.closure_join" = "ancestor"\n[universes.u]\ndecisions = {{ d = "a" }}\n'
        for name, what in (("waste_by_day", "a dated (row-level) measure"), ("profit_by_day", "a combine of dated (row-level) measures")):
            entry = f"[measures.{name}]\n"
            for written in (text.replace(entry, f'{entry}closure_join = "ancestor"\n'), text + option.format(name)):
                with self.subTest(name, option=written.startswith(text)):
                    path.write_text(written, encoding="utf-8")
                    with self.assertRaises(StageError) as caught:
                        config.with_universe(config.load(path), "u")
                    self.assertEqual(str(caught.exception), f"crosscheck.toml [measures.{name}]: {what} cannot be joined to the closure")


class Preflight(StageTest):
    def judged(self, *metrics, period="none", flags=()):
        dated = {"kind": period, **({"date": "2026-01-31"} if period == "as_of" else {})}

        def entry(measure, gold, aggregation, grain="product_id", denominator="not_applicable", timezone="not_applicable"):
            binding = {"measure": measure, "gold": gold, "cube_member": f"m_{measure}.value"}
            context = {"unit": "krw", "grain": grain, "population": "all_orders", "aggregation": aggregation, "denominator": denominator,
                       "time_basis": "order_date", "timezone": timezone}
            return ({"id": measure, "label": measure, "aliases": [], "definition": "made up", "review": "reviewed", "binding": binding,
                     "context": context, "period_kind": period},
                    {"metric_id": measure, "term": measure, "binding": binding, "context": context, "period": dated})
        pairs = [entry(*m) if isinstance(m, tuple) else entry(**m) for m in metrics]
        code, _said, result = self.stage("semantic-preflight", "--contract", self.document("c.json", {"version": 1, "metrics": [p[0] for p in pairs]}),
                                         "--plan", self.document("p.json", {"version": 1, "selections": [p[1] for p in pairs]}), *flags)
        return code, [(c["detail"]["reason"], c.get("config_ref", "")) for c in result["checks"] if c["id"].startswith("contract_")]

    def test_right_declarations(self):
        code, found = self.judged(("profit", "margin", "combine"), ("margin_pct", "margin", "ratio", "product_id", "revenue"),
                                  ("avg_price", "lines", "avg"), ("customers", "lines", "count_distinct"),
                                  {"measure": "sales_by_day", "gold": "month_sales", "aggregation": "sum", "timezone": "asia_seoul"})
        self.assertEqual((code, found), (0, [("declarations_match", "")] * 5))

    def test_wrong_declarations(self):
        for metric, reason in ((("margin_pct", "margin", "sum", "product_id", "revenue"), "aggregation_mismatch"),
                               (("customers", "lines", "count"), "aggregation_mismatch"),
                               (("margin_pct", "margin", "ratio", "order_no", "revenue"), "grain_mismatch"),
                               (("margin_pct", "margin", "ratio"), "denominator_mismatch"),
                               (("sales_by_day", "month_sales", "sum"), "timezone_mismatch"),
                               (("profit_by_day", "month_profit", "combine"), "timezone_mismatch")):
            with self.subTest(metric[0], reason=reason):
                self.assertEqual(self.judged(metric), (1, [(reason, "")]))

    def test_a_combination_of_stocks_is_a_stock(self):
        """Stock less reserved stock adds up over products and not over days, as each of the two does. A ratio of stocks adds
        up over neither, which its own note says."""
        wrong = "semi_additive_stock_conflict"
        for metric, found in ((("revenue", "margin", "sum"), wrong), (("profit", "margin", "combine"), wrong),
                              (("margin_pct", "margin", "ratio", "product_id", "revenue"), "declarations_match")):
            with self.subTest(metric[0]):
                self.assertEqual(self.judged(metric, period="as_of", flags=["--reject-semi-additive"]), (int(found == wrong), [(found, "")]))
                self.assertEqual(self.judged(metric, period="as_of"), (0, [("declarations_match", "")]))

    def test_parts_with_two_grain_columns(self):
        """The contract names one grain column, and the parts of this measure have one each."""
        measures = {"lines": 'entity = "order_line"\nby = "product_id"\ncolumn = "line_id"\nagg = "count"\n',
                    "used": 'entity = "recipe_line"\nby = "child_id"\ncolumn = "qty"\nagg = "sum"\n',
                    "per_use": 'agg = "ratio"\nnumerator = "lines"\ndenominator = "used"\n'}
        bakery.write(self.folder, bakery.text(measures, {"per_use": {
            "sql": "lines", "key": ["product_id"], "decimals": {"v": 2}, "map": {"product_id": "product.product_id", "v": "m_per_use.value"},
            "cube_query": {"dimensions": ["product.product_id"], "measures": ["m_per_use.value"]}}}))
        self.assertEqual(self.judged(("per_use", "per_use", "ratio", "product_id", "used")),
                         (1, [("unsupported_measure_kind", "measures.per_use")]))


class Exports(StageTest):
    def test_odcs_names_the_measures_that_belong_to_no_column(self):
        target = self.folder / "contract.yaml"
        code, said, result = self.stage("odcs", "--export", target)
        self.assertEqual(code, 1)
        self.assertEqual(self.unsupported(result), [f"measures.{name}" for name in COMPOSED])
        for name in COMPOSED:
            self.assertIn(f"NOT_RUN odcs:measure:{name}  [measures.{name}]  reason=unsupported_measure_kind", said)
        coverage = next(c for c in result["checks"] if c["id"] == "odcs:coverage")["detail"]
        self.assertEqual((coverage["complete"], coverage["full_coverage"], coverage["measures"], coverage["declared_measures"]),
                         (True, False, len(bakery.MEASURES) - 5, len(bakery.MEASURES)))
        text = target.read_text(encoding="utf-8")
        bindings = {b["id"]: b for table in json.loads(text.partition("\nschema:\n")[2]) for column in table["properties"]
                    for p in column.get("customProperties", []) if p["property"] == "sxcMeasures" for b in p["value"]}
        self.assertEqual(set(bindings), set(bakery.MEASURES) - set(COMPOSED))
        self.assertEqual((bindings["paid_lines"]["excludedValueColumns"], bindings["paid_lines"]["rangeColumns"]), (["entry_type"], ["amount"]))
        self.assertEqual((bindings["customers"]["aggregate"], bindings["sales_by_day"]["timezone"]), ("count_distinct", "Asia/Seoul"))
        self.assertNotIn("TRANSFER", text)
        self.assertNotIn("excludedValueColumns", bindings["sales"])

    def test_ossie_describes_what_cannot_be_a_metric(self):
        """A metric of OSI has one expression and no place for a filter: a measure with a filter would become another number, and a
        combine or ratio is made of measures that can have filters. Both are described with their columns or parts."""
        target = self.folder / "model.yaml"
        code, said, result = self.stage("ossie", "--export", target)
        self.assertEqual((code, self.unsupported(result)), (0, []))
        text = target.read_text(encoding="utf-8")
        self.assertNotIn("TRANSFER", text)
        model = json.loads(text.partition("semantic_model:\n")[2])[0]
        metrics = {m["name"]: m["expression"]["dialects"][0]["expression"] for m in model["metrics"]}
        described = {m["measure"]: m for m in json.loads(model["custom_extensions"][0]["data"])["measures_without_metric"]}
        self.assertEqual(set(metrics), {"loss", "avg_price", "last_order", "first_waste", "weight", "price_by_day", "customers_by_day",
                                        "waste_by_day"})
        self.assertEqual(set(described), set(bakery.MEASURES) - set(metrics))
        self.assertEqual(metrics["avg_price"], "AVG(CASE WHEN order_line.product_id IS NOT NULL THEN order_line.unit_price END)")
        self.assertEqual(metrics["customers_by_day"],
                         "COUNT(DISTINCT CASE WHEN order_line.product_id IS NOT NULL THEN order_line.customer_id END)")
        self.assertEqual(described["margin_pct"], {"measure": "margin_pct", "aggregation": "ratio", "node": "product", "closure_join": "",
                                                   "filter_values_omitted": False, "numerator": "profit", "denominator": "revenue",
                                                   "scale": "100"})
        self.assertEqual(described["profit"]["terms"], {"revenue": "1", "cost": "-1", "loss": "-1"})
        self.assertEqual((described["paid_lines"]["excluded_value_columns"], described["paid_lines"]["range_columns"]),
                         (["entry_type"], ["amount"]))
        self.assertIn("because without their filter they would give another number and combine and ratio are made of other measures: ", said)
        coverage = next(c for c in result["checks"] if c["id"] == "ossie:coverage")["detail"]
        self.assertEqual((coverage["complete"], coverage["metrics"]), (True, len(metrics)))

    def test_ossie_lists_a_measure_with_any_filter_as_partial(self):
        """The file leaves the values of filters out, so nobody may take such a metric for the whole measure."""
        cfg = config.load(self.path)
        partial = set(ossie._loss_disclosure(cfg)["partial_measures"])
        for setting, name in (("filter", "sales"), ("filter_not", "revenue"), ("filter_range", "mid_price_lines")):
            m = cfg.measures[name]
            self.assertEqual([key for key in ("filter", "filter_normalized", "filter_not", "filter_range") if getattr(m, key)], [setting])
            self.assertIn(name, partial)
        self.assertNotIn("loss", partial, "a measure without a filter that nothing joins to the closure")

    def test_okf_binds_the_decimals(self):
        cfg = config.load(self.path)
        gold = okf._selected(cfg, ["margin", "month_sales"])
        configuration = hashlib.sha256(self.path.read_bytes()).hexdigest()
        digests = {}
        for decimals in ({"margin_pct": 2}, {"margin_pct": 1}, {}):
            next(g for _name, g in gold if g.id == "margin").decimals = decimals
            found = okf._observe(cfg, gold, configuration)
            digests[str(decimals)] = json.dumps(found, sort_keys=True, default=str)
        self.assertEqual(len(set(digests.values())), 3)
        self.assertIn("m_sales_by_day.ts", digests["{}"])
        self.assertNotIn("m_sales_by_day.ts.month", digests["{}"])


class Signature(StageTest):
    def judged(self, period_type: str) -> tuple:
        cfg = config.load(self.path)
        (self.out / "cube").mkdir(parents=True, exist_ok=True)
        (self.out / "cube" / "model.json").write_text(json.dumps(cube_gen.generate(cfg, Catalog())[0]), encoding="utf-8")
        columns = [("product_id", "text"), ("period", period_type), ("shown", "numeric")]
        snapshot = {"schema_version": 1, "gold": {"month_sales": {"key": ["product_id", "period"], "columns": [
            {"name": name, "type": kind, "nullable": True} for name, kind in columns]}}}
        code, _said, result = self.stage("signature", "--catalog", self.document("catalog.json", snapshot), "--gold", "month_sales")
        return code, {c["id"]: c["status"] for c in result["checks"]}

    def test_a_period_is_a_date_or_a_timestamp(self):
        for kind in ("date", "timestamp without time zone", "timestamp with time zone"):
            with self.subTest(kind):
                self.assertEqual(self.judged(kind), (0, {"signature:elaborated": "pass", "signature:mismatch": "pass"}))
        self.assertEqual(self.judged("text")[1]["signature:mismatch"], "fail")


class Constants(StageTest):
    def test_the_new_constants_are_looked_for_in_gold_sql(self):
        code, said, result = self.stage("constant-sensitivity")
        found = {c["id"].split(":", 2)[2]: c["detail"]["gold_ids"] for c in result["checks"] if c["id"].startswith("alter:in_gold:")}
        planned = {(e["target"], e["kind"]) for e in json.loads(
            (self.out / "constant_sensitivity" / "plan.json").read_text(encoding="utf-8"))["constants"]}
        self.assertEqual(code, 0)
        self.assertEqual({(name, kind) for name, kind in planned if not name.startswith(("month", "week", "window", "running"))},
                         {("paid_lines.filter_range.amount.min_exclusive", "filter_scale"),
                          ("mid_price_lines.filter_range.unit_price.min_inclusive", "filter_scale"),
                          ("mid_price_lines.filter_range.unit_price.max_exclusive", "filter_scale"),
                          ("january_waste.filter_range.wasted_on.min_inclusive", "date_window_shift"),
                          ("january_waste.filter_range.wasted_on.max_inclusive", "date_window_shift"),
                          ("january_sales.filter_range.ordered_at.min_inclusive", "date_window_shift"),
                          ("january_sales.filter_range.ordered_at.max_inclusive", "date_window_shift"),
                          ("margin_pct.scale", "ratio_scale"), ("margin_by_day.scale", "ratio_scale")})
        self.assertEqual((found["margin_pct.scale"], found["margin_by_day.scale"]), (["margin", "margin_class"], ["month_margin"]))
        self.assertEqual(found["paid_lines.filter_range.amount.min_exclusive"], ["lines", "lines_class"])
        self.assertNotIn("100", said)                      # the constants themselves are not shown


class Refusals(StageTest):
    def contract(self, measure, column="amount", function="sum", exact=None):
        return {"measure": measure, "source": {"entity": "order_line", "table": "bake.order_line", "key": ["line_id"]},
                "group_by": ["product_id"], "aggregate": {"function": function, "column": column},
                "filters": {"exact": exact or {}, "normalized": {}},
                "output": {"cube": f"m_{measure}", "key": ["key"], "value": "value", "reaggregate": "sum"},
                "node": {"entity": "product", "table": "bake.product", "key": ["product_id"]},
                "join": {"relationship": "one_to_one", "node_key": ["product_id"], "output_key": ["key"]},
                "null_policy": {"operation": "exclude", "allow_excluded_rows": True}}

    def test_grain_names_what_a_contract_cannot_say(self):
        sales = self.contract("sales", "line_id", "count", {"entry_type": ["SALE"]})
        for name, function, column in (("avg_price", "sum", "unit_price"), ("customers", "count", "customer_id"), ("profit", "sum", "amount"),
                                       ("margin_pct", "sum", "amount"), ("revenue", "sum", "amount"), ("mid_price_lines", "count", "line_id")):
            with self.subTest(name):
                spec = self.document("grain.json", {"schema_version": 1, "contracts": [sales, self.contract(name, column, function)]})
                code, said, result = self.stage("grain", "--spec", spec)
                self.assertEqual((code, self.unsupported(result), len(result["checks"])), (1, [f"measures.{name}"], 1))
                self.assertIn(f"NOT_RUN grain:c0002:contract  [measures.{name}]  reason=unsupported_measure_kind", said)

    def test_grain_compares_true_and_false(self):
        """The contract of a measure with a boolean filter is judged; only the kinds above are refused."""
        spec = {"schema_version": 1, "contracts": [self.contract("gifts", "line_id", "count", {"is_gift": [False], "entry_type": ["SALE"]})]}
        code, _said, result = self.stage("grain", "--spec", self.document("grain.json", spec))
        self.assertEqual((code, [c["status"] for c in result["checks"]], self.unsupported(result)), (1, ["fail"], []))

    def test_measure_oracle_names_the_measure(self):
        def spec(measure, **more):
            return {"schema_version": 1, "entity": "order_line", "column": "amount", "aggregation": "sum", "where": [],
                    "cube_query": {"measures": [f"m_{measure}.value"], **more.pop("query", {})}, **more}
        window = {"time_window": {"column": "ordered_at", "start": "2026-01-01", "end": "2026-02-01"},
                  "query": {"timeDimensions": [{"dimension": "m_sales_by_day.ts", "dateRange": ["2026-01-01", "2026-01-31"]}]}}
        for measure, more in (("avg_price", {}), ("customers", {}), ("profit", {}), ("margin_pct", {}), ("sales_by_day", window)):
            with self.subTest(measure):
                code, said, result = self.stage("measure-oracle", "--spec", self.document("oracle.json", spec(measure, **more)))
                self.assertEqual((code, self.unsupported(result)), (1, [f"measures.{measure}"]))
                self.assertIn(f"Compare measures.{measure} with a gold query in verify instead", said)
        code, _said, result = self.stage("measure-oracle", "--spec", self.document("oracle.json", spec("revenue")))
        self.assertEqual(self.unsupported(result), [])          # a sum with filter_not: the specification has its own predicate


class Guardrail(StageTest):
    def test_a_commitment_can_name_the_operators_of_the_kinds(self):
        """The operators of a commitment are those that verify runs, so the nine of v0.67.0 are too few here."""
        receipt = self.folder / "commit.json"
        configured = mutate.selected(config.load(self.path))
        self.assertLess(set(mutate.OPERATORS), set(configured))
        code, _said, _result = self.stage("guardrail", "commit", "--receipt", receipt, "--operators", ",".join(configured))
        self.assertEqual((code, json.loads(receipt.read_text(encoding="utf-8"))["scope"]["operators"]), (0, sorted(configured)))
        receipt.unlink()
        code, said, result = self.stage("guardrail", "commit", "--receipt", receipt, "--operators", ",".join(mutate.OPERATORS))
        self.assertNotEqual(code, 0)
        self.assertIn("operators_not_configured", json.dumps(result))
        self.assertFalse(receipt.exists())


class MetricEvidence(unittest.TestCase):
    def test_a_setting_is_shown_by_a_mutant_and_not_by_a_right_value(self):
        """A gold query that compares margin_pct says that the value is right today, not that a wrong scale would be seen."""
        facet = evidence.Facet("measures.margin_pct", "m_margin_pct.value[scale]", "part", "m_margin_pct", "m_margin_pct.value", ("m_margin_pct",))
        gold = [("margin", "authored", {"m_margin_pct.value"}, {"m_margin_pct.value"}, False)]
        row = {"element": facet.element, "facet": facet.id, "status": "gap", "reason": "not_detected", "gold": ["margin"]}
        row["compared_by"] = ["margin"]
        self.assertEqual(metric_evidence._resolve(facet, [row], gold, [], []), ("missing", "not_detected", []))
        row |= {"status": "detected", "detected_by": ["v4:measure_scale_drop:margin_pct"]}
        self.assertEqual(metric_evidence._resolve(facet, [row], gold, [], [("v4:measure_scale_drop:margin_pct", "authored")]),
                         ("mutation_only", "", ["v4:measure_scale_drop:margin_pct"]))
        self.assertEqual(set(metric_evidence.REASONS) & {"not_detected", "no_effect_on_data"}, {"not_detected", "no_effect_on_data"})


if __name__ == "__main__":
    unittest.main()
