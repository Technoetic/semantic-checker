"""The next step after a gold query and Cube disagreed names the entry that is wrong, not the query that noticed.

Why: with a wrong agg in measures.on_hand, verify said "fix the crosscheck.toml entry gold[2] q03_stock or its gold SQL",
the one part of the configuration that was right, and neither the console nor report.md said which column differed (twelve of
twelve planted configuration mistakes were reported that way).

NextStepTest runs verify without PostgreSQL or Cube: both sides read the same synthetic rows (Side), the gold side as the
demo defines them, the Cube side with one definition changed. The queries are really evaluated, so a change next_step tries
in memory (another map, zero_if_null, the other end of the closure) has the effect it would have in Cube.
DemoMistakeTest runs the stages on the demo database with Cube.
"""

import contextlib
import io
import os
import re
import shutil
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import compare, config, console, cube_run, next_step, report, stage_verify
from semantic_crosscheck.result import Result
from test_report_evidence import recorded, run_report, write_pipeline, write_stage
from test_verify_evidence import VerifyRun

CUBE_READY = cube_run.installed(cube_run.cube_home()) and bool(shutil.which("node"))
CLOSURE = "has_component_closure"
WRONG_AGG = ("measures.on_hand: column on_hand differs in q03_stock; either measures.on_hand or the gold SQL is wrong. Compare "
             "its entity (entities.stock), column (qty), agg (max), by (part_id) and filter_normalized (location_id) with the "
             "gold SQL of q03_stock first, correct the wrong side, then rerun build, cube and verify")
REFUSED = ("error", {"error": "CubeError", "http_status": 400})
A, B, C, D, E, F, G = (f"SECRET-{x}" for x in "ABCDEFG")
EDGES = [(A, B, 2), (A, C, 3), (B, D, 4), (C, D, 5), (D, E, 6), (F, C, 1)]
CLASSES = {A: "product", F: "product", B: "assembly", C: "assembly", D: "component", E: "raw", G: "raw"}
STOCK = [(B, "MAIN", 5), (B, "SUB", 2), (C, "MAIN", 7), (C, "CONSIGN", 6), (D, "SUB", 8), (D, "MAIN", 1), (D, "CONSIGN", 4),
         (D, "CONSIGN", 3), (E, "MAIN", 9)]
# part, status, total quantity, open quantity, due day, order day
ORDERS = [(A, "FIRM", 10, 4, "2026-02-01", "2025-02-01"), (A, "FIRM", 9, 2, "2026-05-01", "2025-05-01"),
          (F, "FIRM", 8, 5, "2026-05-02", "2025-05-02"), (B, "FIRM", 7, 6, "2026-08-01", "2025-08-01"),
          (B, "PLAN", 5, 5, "2026-08-02", "2025-08-02")]


class Side:
    """What one side reads from the synthetic rows: the demo's definitions, or some of them changed."""

    def __init__(self, **changed):
        self.edges, self.classes, self.stock, self.orders = EDGES, CLASSES, STOCK, ORDERS
        self.on_hand, self.consigned = (sum, ("MAIN", "SUB")), (sum, ("CONSIGN",))
        self.firm = self.firm_dated = (sum, "open", ("FIRM",))
        self.date, self.join = "due", "ancestor"
        self.key_found = True      # whether Cube finds the rows of the part table by its key
        self.__dict__.update(changed)

    def closure(self) -> dict:
        found: dict = {}
        todo = [(p, c, 1, q) for p, c, q in self.edges]
        while todo:
            top, node, depth, qty = todo.pop()
            found.setdefault((top, node), []).append((depth, qty))
            todo += [(top, c, depth + 1, qty * q) for p, c, q in self.edges if p == node]
        return {pair: (min(d for d, _q in ways), max(d for d, _q in ways), len(ways), sum(q for _d, q in ways))
                for pair, ways in found.items()}

    def stocked(self, part, definition):
        agg, places = definition
        found = [qty for p, place, qty in self.stock if p == part and place in places]
        return agg(found) if found else None

    def ordered(self, part, definition, window=None):
        agg, column, statuses = definition
        found = [total if column == "total" else left for p, status, total, left, due, placed in self.orders
                 if p == part and status in statuses
                 and (window is None or window[0] <= (due if self.date == "due" else placed) <= window[1])]
        return agg(found) if found else None

    def rows(self, cube: str, window) -> list[dict]:
        """Rows by Cube member of a query rooted at the closure, the part cube or the dated measure."""
        part = (lambda value: value) if self.key_found else (lambda value: None)
        if cube == CLOSURE:
            return [{f"{CLOSURE}.ancestor": a, f"{CLOSURE}.descendant": d, f"{CLOSURE}.min_depth": low,
                     f"{CLOSURE}.max_depth": high, f"{CLOSURE}.path_count": ways, f"{CLOSURE}.qty": qty,
                     f"{CLOSURE}.pairs": 1, "has_component_ancestor.part_class": part(self.classes.get(a)),
                     "has_component_descendant.part_class": part(self.classes.get(d)),
                     "m_firm_open.value": self.ordered(a if self.join == "ancestor" else d, self.firm)}
                    for (a, d), (low, high, ways, qty) in self.closure().items()]
        if cube == "part":
            return [{"part.part_id": p, "part.part_class": cls, "m_on_hand.value": part(self.stocked(p, self.on_hand)),
                     "m_consigned.value": part(self.stocked(p, self.consigned)), "m_firm_open.value": part(self.ordered(p, self.firm))}
                    for p, cls in self.classes.items()]
        found = {p: self.ordered(p, self.firm_dated, window) for p in sorted({o[0] for o in self.orders})}
        return [{"m_firm_open_dated.key": p, "m_firm_open_dated.value": v} for p, v in found.items() if v is not None]

    def load(self, query: dict) -> list[dict]:
        """The answer of Cube to a query: filtered, then grouped by the dimensions with the counts and sums added up."""
        dims, measures = query.get("dimensions", []), query.get("measures", [])
        cube = next(c for c in (CLOSURE, "part", "m_firm_open_dated") if any(m.startswith(c + ".") for m in dims))
        window = next((t["dateRange"] for t in query.get("timeDimensions", [])), None)
        grouped: dict = {}
        for row in self.rows(cube, window):
            if all(row[f["member"]] in f["values"] for f in query.get("filters", [])):
                kept = grouped.setdefault(tuple(row[d] for d in dims), {m: row[m] for m in dims})
                for m in measures:
                    kept[m] = row[m] if m.startswith("m_") else kept.get(m, 0) + row[m]
        return list(grouped.values())


class NextStepTest(VerifyRun):
    BINDINGS = {"q01_explosion": [("top", {"root": A}), ("mid", {"root": C}), ("empty", {"root": G})],
                "q02_where_used": [("shared", {"part": D}), ("leaf", {"part": E}), ("top", {"part": F})],
                "q03_stock": [("values", {"part_class": c}) for c in ("assembly", "component", "raw")]}

    def setUp(self):
        super().setUp()
        self.bindings = {gid: list(found) for gid, found in self.BINDINGS.items()}   # tests lengthen them in place
        for gid in ("q01_explosion", "q02_where_used"):   # the configuration asks for these strata and no others
            for param in self.gold_of(gid).params.values():
                param.strata = [stratum for stratum, _params in self.BINDINGS[gid]]
        self.gold_side: dict[str, Side] = {}   # gold id -> what its SQL reads, when it is the wrong side
        self.cube = Side()
        self.asked: list = []

    def gold_of(self, gid: str):
        return next(g for g in self.cfg.gold if g.id == gid)

    def gold_rows(self, gid: str, params: dict) -> list[dict]:
        """The demo's gold queries over the synthetic rows: independent of the map, which only the Cube side reads."""
        side = self.gold_side.get(gid, Side())
        if gid == "q01_explosion":
            return [dict(part_id=d, part_class=CLASSES[d], min_depth=low, max_depth=high, path_count=ways, qty=qty)
                    for (a, d), (low, high, ways, qty) in side.closure().items() if a == params["root"]]
        if gid == "q02_where_used":
            return [dict(part_id=a, part_class=CLASSES[a], min_depth=low, max_depth=high, path_count=ways, qty=qty,
                         firm_open=side.ordered(a, side.firm) or 0)
                    for (a, d), (low, high, ways, qty) in side.closure().items() if d == params["part"]]
        if gid == "q03_stock":
            return [dict(part_id=p, part_class=c, on_hand=side.stocked(p, side.on_hand) or 0,
                         consigned=side.stocked(p, side.consigned) or 0)
                    for p, c in side.classes.items() if c == params["part_class"]]
        if gid == "q04_depth_histogram":
            depths = [high for _low, high, _ways, _qty in side.closure().values()]
            return [dict(max_depth=n, pairs=depths.count(n)) for n in sorted(set(depths))]
        window = (params["date_from"], params["date_to"])
        found = {p: side.ordered(p, side.firm_dated, window) for p in CLASSES}
        return [dict(part_id=p, firm_open=v) for p, v in found.items() if v is not None]

    def _run_binding(self, conn, client, cfg, g, params, cache=None, types=None):
        self.asked.append(g)
        answer = self.cube.load(compare.cube_query(g, params))
        return compare.compare_rows(g, self.gold_rows(g.id, params),
                                    [{c: row[m] for c, m in g.map.items()} for row in answer], types)

    def step(self, status: str = "fail", **changed) -> str:
        """The next step of a V1-V3 run whose Cube side reads the rows with these definitions changed."""
        self.cube = Side(**changed)
        res = self.verify(only=["v1", "v2", "v3"])
        text = res.next_safe_action
        self.assertEqual(res.status, status)
        self.assertNotIn("SECRET", text, "a row value or parameter in the next step")
        self.assertLessEqual(len(re.findall(r"\.(?: |$)", text)) + 1, 2, text)
        return text

    def named(self, text: str) -> set[str]:
        return set(re.findall(r"(?:measures|hierarchies|entities)\.\w+|gold\[\d+\]", text))

    # -- the entry behind a column
    def test_a_wrong_measure_is_named_with_its_settings(self):
        self.cfg.measures["on_hand"].agg = "max"
        self.assertEqual(self.step(on_hand=(max, ("MAIN", "SUB"))), WRONG_AGG)
        page = (pgfixture.ROOT / "docs" / "reference" / "results.md").read_text(encoding="utf-8")
        self.assertIn(f"\n  next: {WRONG_AGG}\n", page, "the example of the page about results")

    def test_a_forgotten_filter_is_shown_as_none(self):
        self.cfg.measures["on_hand"].filter_normalized = {}
        text = self.step(on_hand=(sum, ("MAIN", "SUB", "CONSIGN")))
        self.assertTrue(text.startswith("measures.on_hand: "), text)
        self.assertIn("filter (none)", text)

    # -- Cube returned no value at all: a filter that selects nothing
    def test_a_filter_that_selects_nothing_comes_first(self):
        """`filter_normalized = { location_id = ["MIAN", "SBU"] }`: the filter stood last, behind four right settings."""
        self.assertEqual(self.step(on_hand=(sum, ("MIAN",))),
                         "measures.on_hand: column on_hand differs in q03_stock, and Cube returned no value for on_hand in any row, "
                         "as when a filter selects nothing. Compare measures.on_hand.filter_normalized (location_id) first, then "
                         "its entity (entities.stock), column (qty), agg (sum) and by (part_id), with the gold SQL of q03_stock, "
                         "correct the wrong side, then rerun build, cube and verify")
        self.cfg.measures["firm_open_dated"].filter = {"status": ["FRIM"]}
        text = self.step(firm_dated=(sum, "open", ("FRIM",)))
        self.assertNotIn("FRIM", text)
        self.assertTrue(text.startswith("measures.firm_open_dated: Cube lacks rows in q05_firm_window, and Cube returned no value for "
                                        "firm_open in any row, as when a filter selects nothing. Compare "
                                        "measures.firm_open_dated.filter (status) first, then its entity"), text)
        self.assertIn("date_column (due_date), then the timeDimensions of gold[4], with the gold SQL", text)

    def test_every_kind_of_filter_can_be_the_one(self):
        m = self.cfg.measures["on_hand"]
        m.filter, m.filter_not, m.filter_range = {"part_id": ["x"]}, {"location_id": ["y"]}, {"qty": {"min_inclusive": Decimal(7777)}}
        text = self.step(on_hand=(sum, ("MIAN",)))
        self.assertIn("Compare measures.on_hand.filter (part_id), measures.on_hand.filter_normalized (location_id), "
                      "measures.on_hand.filter_not (location_id) and measures.on_hand.filter_range (qty) first, then its entity", text)
        self.assertNotIn("7777", text)

    def test_a_filter_is_not_blamed_when_something_else_shows(self):
        old = "either measures.on_hand or the gold SQL is wrong. Compare its entity (entities.stock)"
        self.assertIn(old, self.step(on_hand=(sum, ("SUB",))), "the filter selects some rows")
        self.v3({"additive:m_on_hand.value:part.part_class": self.LOST})
        self.assertIn(old, self.step(on_hand=(sum, ("MIAN",))), "V3 found rows of the measure that join no part")
        self.v3({})
        self.cfg.measures["on_hand"].filter_normalized = {}
        self.assertIn(old, self.step(on_hand=(sum, ("MIAN",))), "there is no filter")

    def test_no_value_on_either_side_is_no_difference(self):
        found, tried = {}, {}
        g = self.gold_of("q03_stock")
        for gold, cube in ((0, None), (0, None)):
            next_step.count_values(found, g, compare.compare_rows(
                g, [dict(part_id=A, part_class="x", on_hand=gold, consigned=2)],
                [dict(part_id=A, part_class="x", on_hand=cube, consigned=None)]))
        next_step.unanswered(tried, self.cfg, found)
        self.assertEqual(tried, {"q03_stock": {"no_value": ["consigned"]}}, "the gold SQL has no value of on_hand either")

    def test_the_filters_of_a_composed_measure_are_those_of_its_parts(self):
        q03 = self.gold_of("q03_stock")
        q03.cube_query["measures"], q03.map = ["m_made.value"], {"part_id": "part.part_id", "on_hand": "m_made.value"}
        silent = lambda _cube, _window: [{"part.part_id": p, "part.part_class": c, "m_made.value": None, "m_on_hand.value": 7,
                                          "m_consigned.value": 7, "m_firm_open.value": 7} for p, c in CLASSES.items()]
        q03.zero_if_null = ["on_hand"]
        for kind, settings, named in (
                ("combine", {"terms": {"on_hand": Decimal(1), "consigned": Decimal(1)}},
                 "Compare measures.on_hand.filter_normalized (location_id) and measures.consigned.filter_normalized (location_id) "
                 "first, then its agg (combine) and terms (on_hand = 1, consigned = 1), with the gold SQL"),
                ("ratio", {"numerator": "on_hand", "denominator": "consigned"},     # without a numerator it would be 0
                 "Compare measures.consigned.filter_normalized (location_id) first, then its agg (ratio)")):
            self.made(kind, **settings)
            self.cfg.gold = [q03]
            text = self.step(rows=silent)
            self.assertTrue(text.startswith("measures.made: column on_hand differs in q03_stock, and Cube returned no value"), text)
            self.assertIn(named, text)

    def test_a_measure_other_queries_confirm_is_not_named(self):
        """firm_open and firm_open_dated have one definition: q05 confirms it, so of firm_open only the join is left."""
        self.cfg.measures["firm_open"].closure_join = "descendant"
        text = self.step(join="descendant")
        self.assertEqual(self.named(text), {"measures.firm_open"})
        self.assertIn("Other gold queries confirm the rest of the entry: compare its closure_join (descendant) with the "
                      "gold SQL of q02_where_used first", text)
        self.assertNotIn("agg", text)

    def test_without_that_confirmation_every_setting_stays_a_candidate(self):
        self.cfg.measures["firm_open"].filter = {"status": ["FIRM", "PLAN"]}
        text = self.step(firm=(sum, "open", ("FIRM", "PLAN")))
        self.assertEqual(self.named(text), {"measures.firm_open", "entities.sales_order"})
        for part in ("column (qty_open)", "agg (sum)", "by (part_id)", "filter (status)", "closure_join (ancestor)"):
            self.assertIn(part, text)

    def test_the_date_column_is_what_is_left_of_a_dated_measure(self):
        text = self.step(date="placed")
        self.assertEqual(self.named(text), {"measures.firm_open_dated", "gold[4]"})
        self.assertIn("Other gold queries confirm the rest of the entry: compare its date_column (due_date), then the "
                      "timeDimensions of gold[4], with the gold SQL of q05_firm_window first", text)

    def test_the_period_of_the_gold_query_is_the_other_half_of_the_date_filter(self):
        self.gold_of("q05_firm_window").cube_query["timeDimensions"][0]["dateRange"] = [":date_from", ":date_from"]
        text = self.step()
        self.assertTrue(text.startswith("measures.firm_open_dated: "), text)
        self.assertIn("then the timeDimensions of gold[4], with the gold SQL of q05_firm_window first", text)

    def test_the_filters_of_the_gold_query_decide_about_its_rows(self):
        """With one gold query nothing confirms the node table, and the wrong class stands in the query itself."""
        self.cfg.gold = [self.gold_of("q03_stock")]
        self.cfg.gold[0].cube_query["filters"][0]["values"] = ["raw"]
        text = self.step()
        self.assertEqual(self.named(text), {"entities.part", "gold[0]"})
        self.assertIn("key (part_id), then the filters of gold[0], with the gold SQL of q03_stock first", text)
        self.cfg.gold[0].cube_query["filters"][0]["values"] = [":part_class"]
        self.assertNotIn("filters", self.step(on_hand=(max, ("MAIN", "SUB"))), "the rows agree")

    def test_the_quantity_of_a_hierarchy(self):
        text = self.step(edges=[(p, c, 1) for p, c, _q in EDGES])
        self.assertTrue(text.startswith("hierarchies.has_component: column qty differs in q01_explosion and "
                                        "q02_where_used; either hierarchies.has_component or the gold SQL is wrong."), text)
        self.assertIn("Compare its quantity (qty_per) and edge (entities.bom_line) with the gold SQL of q01_explosion", text)

    def test_a_confirmed_edge_table_leaves_the_quantity(self):
        # a measure of the edge table whose gold query agrees shows that the table is the right one
        self.cfg.measures["on_hand"] = replace(self.cfg.measures["on_hand"], entity="bom_line", column="qty_per", by="child_id",
                                               filter_normalized={})
        text = self.step(edges=[(p, c, 1) for p, c, _q in EDGES])
        self.assertEqual(self.named(text), {"hierarchies.has_component"})
        self.assertIn("Compare its quantity (qty_per) with the gold SQL of q01_explosion", text)

    def test_missing_edges_point_at_edge_parent_and_child(self):
        text = self.step(edges=EDGES[:-1])
        self.assertEqual(self.named(text), {"hierarchies.has_component", "entities.bom_line", "gold[1]"})
        self.assertIn("edge (entities.bom_line), parent (parent_id) and child (child_id), then the filters of gold[1], with", text)
        self.assertNotIn("swapped", text)

    def test_a_swapped_parent_and_child_is_called_that(self):
        self.cfg.hierarchies["has_component"] = replace(self.cfg.hierarchy(), parent="child_id", child="parent_id")
        text = self.step(edges=[(c, p, q) for p, c, q in EDGES])
        self.assertEqual(self.named(text), {"hierarchies.has_component"})
        self.assertIn("the rows agree once ancestor and descendant are exchanged (tried on one comparison), so parent and "
                      "child may be swapped", text)
        self.assertIn("Compare its parent (child_id) and child (parent_id)", text)

    def test_every_measure_of_an_entity_points_at_the_entity(self):
        text = self.step(stock=[(p, place, qty + 1) for p, place, qty in STOCK])
        self.assertTrue(text.startswith("entities.stock: columns consigned and on_hand differ in q03_stock; either "
                                        "entities.stock or the gold SQL is wrong."), text)
        self.assertIn("table (sxc_demo.stock)", text)
        self.assertIn("measures.on_hand and measures.consigned", text)

    def test_an_old_node_table_points_at_the_node_entity(self):
        text = self.step(classes={p: ("raw" if c == "component" else c) for p, c in CLASSES.items() if p != E})
        self.assertTrue(text.startswith("entities.part: "), text)

    def test_parents_do_not_confirm_the_class_of_a_part_without_children(self):
        """q02 asks for ancestors only, and E is none: its rows agree although the node table is an old copy."""
        old = {**CLASSES, E: "component"}
        self.assertTrue(self.step(classes=old).startswith("entities.part: Cube lacks rows and has extra ones and column "
                                                          "part_class differs in q01_explosion and q03_stock;"))
        self.cfg.gold = [g for g in self.cfg.gold if g.id != "q03_stock"]
        text = self.step(classes=old)
        self.assertTrue(text.startswith("entities.part: column part_class differs in q01_explosion; either entities.part or "
                                        "the gold SQL is wrong. Compare its table (sxc_demo.part) and key (part_id)"), text)

    def test_both_ends_of_the_closure_confirm_the_node_table_against_a_difference_in_most_rows(self):
        """A gold query that filters by a fixed class: q01 and q02 agree on the nodes at both ends."""
        g = self.gold_of("q03_stock")
        g.cube_query["filters"] = [{"member": "part.part_class", "operator": "equals", "values": ["raw"]}]
        self.assertTrue(self.step().startswith("gold[2] q03_stock: Cube lacks rows and has extra ones, while other comparisons "
                                               "of this run confirm the entries it uses."))
        self.cfg.gold = [x for x in self.cfg.gold if x.id != "q01_explosion"]   # one end alone confirms nothing
        self.assertTrue(self.step().startswith("entities.part: Cube lacks rows and has extra ones in q03_stock; either"))

    def test_a_query_without_the_class_does_not_confirm_the_classes(self):
        """Its rows and keys agree, which says nothing about a column that it never reads."""
        q03, rows = self.gold_of("q03_stock"), self.gold_rows
        listed = replace(q03, id="stock_list", params={}, zero_if_null=["on_hand"],
                         map={"part_id": "part.part_id", "on_hand": "m_on_hand.value"},
                         cube_query={"dimensions": ["part.part_id"], "measures": ["m_on_hand.value"]})
        self.cfg.gold.append(listed)
        self.bindings["stock_list"] = [("all", {})] * 3
        self.gold_rows = lambda gid, params: [{"part_id": p, "on_hand": Side().stocked(p, Side().on_hand) or 0} for p in CLASSES] \
            if gid == "stock_list" else rows(gid, params)
        text = self.step(classes={p: c.upper() for p, c in CLASSES.items()})
        self.assertEqual(self.named(text), {"entities.part"})
        self.assertTrue(text.startswith("entities.part: Cube lacks rows and column part_class differs in q01_explosion, "
                                        "q02_where_used and q03_stock;"), text)
        self.assertNotIn("also look at", text)

    def test_an_entry_found_in_the_end_explains_what_was_left_before(self):
        """The quantities differ in two gold queries that others contradict. One of the two lacks a row as well."""
        ones = [(p, c, 1) for p, c, _q in EDGES]
        self.gold_side = {"q01_explosion": Side(edges=[*ones, (E, G, 1)]), "q02_where_used": Side(edges=ones)}
        rows, again = self.gold_rows, {"q01_again": "q01_explosion", "q02_again": "q02_where_used"}
        for gid, first in again.items():
            self.cfg.gold.append(replace(self.gold_of(first), id=gid))
            self.bindings[gid] = self.BINDINGS[first] * 9
        self.gold_rows = lambda gid, params: NextStepTest.gold_rows(mock.Mock(gold_side={}), again[gid], params) \
            if gid in again else rows(gid, params)
        text = self.step()
        self.assertTrue(text.startswith("hierarchies.has_component: Cube lacks rows and column qty differs in q01_explosion and "
                                        "q02_where_used;"), text)
        self.assertNotIn("also look at", text)

    def test_an_old_node_table_without_a_new_part_that_is_in_no_hierarchy(self):
        """No query through the closure can see that G is missing, so they confirm nothing here."""
        self.bindings["q01_explosion"] *= 9
        self.bindings["q02_where_used"] *= 9
        text = self.step(classes={p: c for p, c in CLASSES.items() if p != G})
        self.assertTrue(text.startswith("entities.part: Cube lacks rows in q03_stock; either"), text)

    def test_an_entry_behind_two_gold_queries_is_named_although_a_third_agrees(self):
        """One wrong entry is likelier than two wrong gold queries; the third one asks where the mistake does not show."""
        q03, rows = self.gold_of("q03_stock"), self.gold_rows
        self.gold_rows = lambda gid, params: rows("q03_stock" if gid in ("again", "raw") else gid, params)
        self.cfg.gold += [replace(q03, id=gid, map=dict(q03.map)) for gid in ("again", "raw")]
        self.bindings.update(again=self.BINDINGS["q03_stock"], raw=[("values", {"part_class": "raw"})] * 9)
        wrong = {"on_hand": (max, ("MAIN", "SUB"))}
        self.assertTrue(self.step(**wrong).startswith("measures.on_hand: column on_hand differs in q03_stock and again; either "
                                                      "measures.on_hand or the gold SQL is wrong. Compare its entity"))
        self.cfg.gold = [g for g in self.cfg.gold if g.id != "again"]
        self.assertTrue(self.step(**wrong).startswith("gold[2] q03_stock: column on_hand differs, while other comparisons of "
                                                      "this run confirm the entries it uses."))

    def test_two_wrong_gold_queries_whose_members_the_other_confirms(self):
        """Each is wrong in a column of its own, so nothing points at the hierarchy they share."""
        rows, wrong = self.gold_rows, {"q01_explosion": "min_depth", "q02_where_used": "max_depth"}
        self.bindings["q01_explosion"] *= 3
        self.bindings["q02_where_used"] *= 3
        self.gold_rows = lambda gid, params: [{**r, wrong[gid]: r[wrong[gid]] + 1} if gid in wrong else r for r in rows(gid, params)]
        self.assertEqual(self.named(self.step()), {"gold[0]", "gold[1]"})

    def test_two_mistakes_name_two_entries(self):
        text = self.step(on_hand=(max, ("MAIN", "SUB")), firm=(sum, "total", ("FIRM",)))
        self.assertLessEqual({"measures.on_hand", "measures.firm_open"}, self.named(text))
        self.assertNotIn("measures.consigned", text)

    # -- the gold query's own entry
    def test_a_member_confirmed_elsewhere_leaves_the_gold_query(self):
        self.gold_side["q01_explosion"] = Side(edges=[(p, c, 1) for p, c, _q in EDGES])
        text = self.step()
        self.assertEqual(text, "gold[0] q01_explosion: column qty differs, while other comparisons of this run confirm "
                               "the entries it uses. Compare its gold SQL with its cube_query and map first, correct the "
                               "wrong side, then rerun build, cube and verify")

    def test_generated_gold_sql_confirms_nothing(self):
        self.gold_side["q01_explosion"] = Side(edges=[(p, c, 1) for p, c, _q in EDGES])
        self.gold_file("q02_where_used", "SELECT * FROM sxc_out.has_component_closure")
        self.assertTrue(self.step().startswith("hierarchies.has_component: column qty differs in q01_explosion;"))

    def test_a_missing_zero_if_null(self):
        self.gold_of("q03_stock").zero_if_null = ["consigned"]
        text = self.step()
        self.assertTrue(text.startswith("gold[2] q03_stock: column on_hand differs, but agrees once Cube's missing values "
                                        "count as 0 (tried on one comparison). Add it to zero_if_null"), text)

    def test_a_zero_if_null_the_gold_sql_does_not_follow(self):
        rows = self.gold_rows
        self.gold_rows = lambda gid, params: [{**r, "consigned": r["consigned"] or None} if gid == "q03_stock" else r
                                              for r in rows(gid, params)]
        text = self.step()
        self.assertTrue(text.startswith("gold[2] q03_stock: column consigned differs, but agrees without zero_if_null"), text)

    def test_two_columns_exchanged_in_map(self):
        g = self.gold_of("q03_stock")
        g.map.update(on_hand="m_consigned.value", consigned="m_on_hand.value")
        text = self.step()
        self.assertTrue(text.startswith("gold[2] q03_stock: columns consigned and on_hand differ, but agree once their "
                                        "members are exchanged (tried on one comparison). Compare map, "
                                        "measures.on_hand and measures.consigned with the gold SQL first"), text)
        self.assertEqual(self.named(text), {"gold[2]", "measures.on_hand", "measures.consigned"})

    def test_two_measures_exchanged_are_named_beside_the_map(self):
        text = self.step(on_hand=(sum, ("CONSIGN",)), consigned=(sum, ("MAIN", "SUB")))
        self.assertEqual(self.named(text), {"gold[2]", "measures.on_hand", "measures.consigned"})

    def test_exchanged_columns_whose_entries_cannot_be_exchanged(self):
        """The ends of a path are no setting, and a measure that another gold query confirms is not the wrong side."""
        g = self.gold_of("q01_explosion")
        g.map.update(min_depth=f"{CLOSURE}.max_depth", max_depth=f"{CLOSURE}.min_depth")
        shortcut = [*EDGES, (A, D, 7)]
        self.gold_side = {gid: Side(edges=shortcut) for gid in ("q01_explosion", "q02_where_used", "q04_depth_histogram")}
        text = self.step(edges=shortcut)
        self.assertIn("agree once their members are exchanged (tried on one comparison). Compare map with the gold SQL first", text)
        self.assertEqual(self.named(text), {"gold[0]"})
        g.map.update(min_depth=f"{CLOSURE}.min_depth", max_depth=f"{CLOSURE}.max_depth")
        self.gold_side = {}
        q03 = self.gold_of("q03_stock")
        self.cfg.gold.append(replace(q03, id="q03_again", map=dict(q03.map)))
        self.bindings["q03_again"] = self.BINDINGS["q03_stock"]
        rows = self.gold_rows
        self.gold_rows = lambda gid, params: rows("q03_stock" if gid == "q03_again" else gid, params)
        q03.map.update(on_hand="m_consigned.value", consigned="m_on_hand.value")
        text = self.step()
        self.assertIn("Compare map with the gold SQL first", text)
        self.assertEqual(self.named(text), {"gold[2]"})

    def test_a_query_that_asks_for_the_wrong_end(self):
        g = self.gold_of("q01_explosion")
        turned = next_step._other_ends(g, "has_component")
        g.cube_query, g.map = turned.cube_query, turned.map
        text = self.step()
        self.assertTrue(text.startswith("gold[0] q01_explosion: "), text)
        self.assertIn("other gold queries confirm hierarchies.has_component", text)

    def test_a_column_that_reads_another_member(self):
        g = self.gold_of("q03_stock")
        g.map["consigned"] = "m_on_hand.value"
        g.cube_query["measures"] = ["m_on_hand.value"]
        self.assertTrue(self.step().startswith("gold[2] q03_stock: column consigned differs, while other comparisons"),
                        "one value of consigned in the comparison is not enough to believe the other member")
        with mock.patch.object(next_step, "HELD", 1):
            text = self.step()
        self.assertEqual(text, "gold[2] q03_stock: column consigned differs, but agrees once it reads m_consigned.value instead "
                               "of m_on_hand.value (tried on one comparison). Compare map and cube_query with the gold SQL "
                               "first, correct the wrong side, then rerun build, cube and verify")

    def test_the_measure_behind_a_column_that_agrees_with_another_member(self):
        """No other column or query reads on_hand here, so its entry can be the wrong side as well as map."""
        g = self.gold_of("q03_stock")
        del g.map["on_hand"]
        g.zero_if_null.remove("on_hand")
        g.map["consigned"], g.cube_query["measures"] = "m_on_hand.value", ["m_on_hand.value"]
        rows = self.gold_rows
        self.gold_rows = lambda gid, params: [{c: v for c, v in r.items() if c != "on_hand"} for r in rows(gid, params)]
        with mock.patch.object(next_step, "HELD", 1):
            self.assertIn("Compare map, cube_query and measures.on_hand with the gold SQL first", self.step())

    def test_no_more_than_six_other_members_are_tried(self):
        g = self.gold_of("q03_stock")
        for i in range(9):
            self.cfg.measures[f"extra{i}"] = replace(self.cfg.measures["on_hand"], name=f"extra{i}")
        asked = []
        self.assertEqual(next_step._other_member(self.cfg, g, ["on_hand"], lambda changed: asked.append(changed) or {}), [])
        self.assertEqual([a.map["on_hand"] for a in asked],
                         ["m_firm_open.value", "m_consigned.value", *[f"m_extra{i}.value" for i in range(4)]])
        self.assertEqual(asked[2].cube_query["measures"], ["m_extra0.value", "m_consigned.value"])
        self.assertEqual(g.cube_query["measures"], ["m_on_hand.value", "m_consigned.value"], "the configuration changed")

    def test_a_query_about_the_rows_of_a_measure_reads_no_other_measure(self):
        self.assertEqual(next_step._alternatives(self.cfg, self.gold_of("q05_firm_window"), "firm_open"), [])
        self.assertEqual(next_step._alternatives(self.cfg, self.gold_of("q02_where_used"), "firm_open"), [], "no other is joined")
        self.assertEqual(next_step._alternatives(self.cfg, self.gold_of("q01_explosion"), "part_id"), [], "the ends are tried apart")

    def test_a_query_grouped_by_another_depth(self):
        shortcut = [*EDGES, (A, D, 7)]
        self.gold_side = {gid: Side(edges=shortcut) for gid in ("q01_explosion", "q02_where_used", "q04_depth_histogram")}
        g = self.gold_of("q04_depth_histogram")
        g.cube_query["dimensions"], g.map["max_depth"] = [f"{CLOSURE}.min_depth"], f"{CLOSURE}.min_depth"
        text = self.step(edges=shortcut)
        self.assertTrue(text.startswith("gold[3] q04_depth_histogram: "), text)
        self.assertIn(f"once column max_depth reads {CLOSURE}.max_depth instead of {CLOSURE}.min_depth (tried on one", text)

    def test_a_key_repeated_by_cube_alone_names_the_cube_query(self):
        """A forgotten or reversed filter was reported as a wrong key or a wrong gold SQL, and both were right."""
        said = ("gold[0] q01_explosion: Cube returned a key more than once and the gold SQL did not, so those rows were not "
                "compared. Compare the {}, then the dimensions of its cube_query and the members that map gives to key with the WHERE "
                "and GROUP BY of the gold SQL first and correct the wrong side; if they agree, list every column that makes a row "
                "unique in key (now part_id), then rerun build, cube and verify")
        self.bindings["q01_explosion"].append(("mid", {"root": D}))   # its ancestors lie at two depths
        query = self.gold_of("q01_explosion").cube_query
        query["filters"] = [{**query["filters"][0], "member": f"{CLOSURE}.descendant"}]
        self.assertEqual(self.step(), said.format("filters"))
        del query["filters"]
        self.assertEqual(self.step(), said.format("filters (none)"))
        text = self.step(key_found=False)
        self.assertTrue(text.startswith("entities.part.key: "), text)   # a key that nothing finds still comes first
        self.assertTrue(text.endswith("; also look at gold[0] q01_explosion (a key came more than once in q01_explosion)"), text)

    def test_a_dimension_too_many_repeats_the_key_in_cube_alone(self):
        shortcut, rows = [*EDGES, (A, D, 7)], self.gold_rows
        self.gold_side = {gid: Side(edges=shortcut) for gid in ("q01_explosion", "q02_where_used", "q04_depth_histogram")}
        g = self.gold_of("q04_depth_histogram")
        g.cube_query["dimensions"], g.map["min_depth"] = [*g.cube_query["dimensions"], f"{CLOSURE}.min_depth"], f"{CLOSURE}.min_depth"
        self.gold_rows = lambda gid, params: [{**r, "min_depth": 1} if gid == g.id else r for r in rows(gid, params)]
        text = self.step(edges=shortcut)
        self.assertTrue(text.startswith("gold[3] q04_depth_histogram: Cube returned a key more than once and the gold SQL did"), text)
        self.assertIn("then the dimensions of its cube_query and the members that map gives to key with the WHERE", text)

    def test_a_key_repeated_by_the_gold_sql(self):
        """By the gold SQL alone: its joins and its grouping come first, but its rows can also be meant, with one of its columns
        forgotten in the entry; then a grouping without that column would pass and hide it. On both sides: key is too short, or
        the gold SQL as before."""
        rows, q03 = self.gold_rows, self.gold_of("q03_stock")
        self.gold_rows = lambda gid, params: rows(gid, params) * (2 if gid == "q03_stock" else 1)
        self.assertEqual(self.step(), "gold[2] q03_stock: the gold SQL returned a key more than once and Cube did not, so those "
                                      "rows were not compared. Let the gold SQL return one row per key (part_id): look at its "
                                      "joins, its WHERE and its GROUP BY first; when these rows are meant, add the column that "
                                      "tells them apart to dimensions, map and key instead, then rerun build, cube and verify")
        self.gold_rows = lambda gid, params: rows(gid, params) * (2 if gid in ("q02_where_used", "q03_stock") else 1)
        self.assertTrue(self.step().endswith("; also look at gold[2] q03_stock (a key came more than once in q03_stock)"))
        self.gold_rows, q03.key = rows, ["part_class"]
        self.assertEqual(self.step(), "gold[2] q03_stock: the same key came more than once, so those rows were not compared. List "
                                      "every column that makes a row unique in key (now part_class) or let the gold SQL return one "
                                      "row per key, then rerun build, cube and verify")

    def test_a_measure_without_the_join_the_query_needs(self):
        self.cfg.measures["firm_open"].closure_join = None
        run = self._run_binding

        def refuse(conn, client, cfg, g, params, cache=None, types=None):
            if g.id == "q02_where_used":
                return {"pass": False, "side": "cube", "error": "CubeError", "http_status": 400}
            return run(conn, client, cfg, g, params, cache, types)
        self._run_binding = refuse
        self.assertEqual(self.step(status="error"),
                         "Cube rejected the query of v1:q02_where_used (HTTP 400): measures.firm_open has no closure_join that "
                         "joins it to hierarchies.has_component. Add closure_join to measures.firm_open or take its member out "
                         "of gold[1] q02_where_used, then rerun build, cube and verify")
        self.cfg.measures["firm_open"].closure_join = "ancestor"
        self.assertIn("check the members, filters and parameters of gold[1] q02_where_used", self.step(status="error"))

    def unjoined(self, members):
        found = next_step.unjoined(self.cfg, members)
        return found and (found[0].name, *found[1:])

    def made(self, agg, **settings):
        """A measure `made` of other measures, in the query of q03_stock, which reads the entity part, and in that of
        q02_where_used, which reads the closure."""
        self.cfg.measures["made"] = config.Measure(name="made", agg=agg, **settings)
        config.check_measures(self.cfg)

    def test_a_measure_made_of_others_names_the_part_that_has_the_setting(self):
        """A combine or ratio has no date_column and no node of its own: a step that asks for one there is refused."""
        dated = self.cfg.measures["firm_open_dated"]
        self.cfg.measures["all_open_dated"] = replace(dated, name="all_open_dated")
        self.made("combine", terms={"firm_open_dated": 1, "all_open_dated": -1})
        q03 = self.gold_of("q03_stock")
        q03.map["made"] = "m_made.value"
        q03.cube_query["measures"] = ["m_on_hand.value", "m_made.value"]
        self.refusing("q03_stock")
        self.assertEqual(self.step(status="error"),
                         "Cube rejected the query of v1:q03_stock (HTTP 400): measures.made is made of measures.firm_open_dated, which "
                         "has a date_column, and such a measure is never joined to entities.part. Use a measure without date_column in "
                         "this query (gold[2] q03_stock), then rerun build, cube and verify")
        for m in (self.cfg.measures["firm_open"], self.cfg.measures["on_hand"]):
            m.node = "stock"
        self.made("combine", terms={"on_hand": 1, "firm_open": -1})
        q03.cube_query["measures"], q03.map["on_hand"] = ["m_made.value"], "m_made.value"
        self.assertEqual(self.step(status="error"),
                         "Cube rejected the query of v1:q03_stock (HTTP 400): measures.made has no node that joins it to "
                         "entities.part. Add node to measures.on_hand or take its member out of gold[2] q03_stock, then rerun build, "
                         "cube and verify")

    def test_a_quotient_is_not_told_to_join_the_closure(self):
        """closure_join is refused for it, so the step must not ask for one."""
        self.cfg.measures["on_hand"].closure_join = self.cfg.measures["firm_open"].closure_join = ""
        self.made("ratio", numerator="on_hand", denominator="firm_open")
        q02 = self.gold_of("q02_where_used")
        q02.cube_query["measures"] = ["m_made.value" if m == "m_firm_open.value" else m for m in q02.cube_query["measures"]]
        q02.map["firm_open"] = "m_made.value"
        self.refusing("q02_where_used")
        self.assertEqual(self.step(status="error"),
                         "Cube rejected the query of v1:q02_where_used (HTTP 400): measures.made has agg = \"ratio\", whose values of "
                         "several keys do not add up, so it is never joined to hierarchies.has_component. Take its member out of "
                         "gold[1] q02_where_used, or ask there for sum and count measures, then rerun build, cube and verify")

    def test_a_measure_joins_an_entity_only_through_node(self):
        members = {"part.part_id", "m_on_hand.value"}
        self.assertIsNone(self.unjoined(members))
        self.assertIsNone(self.unjoined({"m_firm_open_dated.key", "m_firm_open_dated.value"}))
        for node in (None, "stock"):
            self.cfg.measures["on_hand"].node = node
            self.assertEqual(self.unjoined(members), ("on_hand", "node", "entities.part"))

    def refusing(self, *gold_ids, status=400):
        """Cube answers the queries of these gold queries with HTTP 400, or another status."""
        run = self._run_binding
        self._run_binding = lambda conn, client, cfg, g, params, cache=None, types=None: (
            {"pass": False, "side": "cube", "error": "CubeError", "http_status": status} if g.id in gold_ids
            else run(conn, client, cfg, g, params, cache, types))

    def test_a_node_of_another_entity_is_not_called_missing(self):
        """`by` was wrong and node was set to the entity it fits: the step said "Add node", which was there already."""
        self.refusing("q03_stock")
        start = "Cube rejected the query of v1:q03_stock (HTTP 400): "
        end = " or take its member out of gold[2] q03_stock, then rerun build, cube and verify"
        measure = self.cfg.measures["on_hand"]
        measure.node, measure.by, measure.node_defaulted = "stock", "location_id", False
        self.assertEqual(self.step(status="error"), start + "node of measures.on_hand is stock, so it is not joined to entities.part. "
                                                            "Correct node and by (location_id) of measures.on_hand" + end)
        for node, defaulted in (("", False), ("stock", True)):     # left out, with several hierarchies or with one
            with self.subTest(node=node):
                measure.node, measure.node_defaulted = node, defaulted
                self.assertEqual(self.step(status="error"), start + "measures.on_hand has no node that joins it to entities.part. Add "
                                                                    "node to measures.on_hand" + end)

    def test_a_measure_made_of_others_names_the_part_whose_node_is_another_entity(self):
        for m in (self.cfg.measures["firm_open"], self.cfg.measures["on_hand"]):
            m.node, m.node_defaulted = "stock", False
        self.made("combine", terms={"on_hand": 1, "firm_open": -1})
        q03 = self.gold_of("q03_stock")
        q03.cube_query["measures"], q03.map["on_hand"] = ["m_made.value"], "m_made.value"
        self.refusing("q03_stock")
        self.assertEqual(self.step(status="error"),
                         "Cube rejected the query of v1:q03_stock (HTTP 400): node of measures.on_hand is stock, so measures.made is "
                         "not joined to entities.part. Correct node and by (part_id) of measures.on_hand or take the member of "
                         "measures.made out of gold[2] q03_stock, then rerun build, cube and verify")

    def test_a_measure_with_a_date_column_is_joined_to_nothing(self):
        """The step was 'Add node', which changes nothing for such a measure, so it came again after it was followed."""
        for node in ("part", None):
            self.cfg.measures["firm_open_dated"].node = node
            for cube, other in (("part.part_class", "entities.part"), (f"{CLOSURE}.ancestor", "hierarchies.has_component")):
                self.assertEqual(self.unjoined({cube, "m_firm_open_dated.value"}), ("firm_open_dated", "date_column", other))
        g = self.gold_of("q03_stock")
        g.cube_query["measures"], g.map["consigned"] = ["m_on_hand.value", "m_firm_open_dated.value"], "m_firm_open_dated.value"
        self.refusing("q03_stock")
        self.assertEqual(self.step(status="error"),
                         "Cube rejected the query of v1:q03_stock (HTTP 400): measures.firm_open_dated has a date_column, and "
                         "such a measure is never joined to entities.part. Use a measure without date_column in this query "
                         "(gold[2] q03_stock), then rerun build, cube and verify")

    # -- the key that joins the node table to everything else
    LOST = ("fail", {"equal": False, "null_group_equal": True, "null_group_rows": 0, "orphan_rows": 9, "no_value_joined": True})
    ALL_FOUND = ("pass", {"equal": True, "null_group_equal": True, "null_group_rows": 0, "orphan_rows": 0})
    KEY = ("entities.part.key: columns part_class, consigned and on_hand differ in q01_explosion, q02_where_used and q03_stock, and "
           "nothing that Cube looks up by this key agrees. Compare part_id of sxc_demo.part with measures.firm_open.by (part_id), "
           "measures.on_hand.by (part_id), hierarchies.has_component.parent (parent_id) and 1 more first, then with the gold SQL of "
           "q01_explosion, correct the wrong side, then rerun build, cube and verify")

    def test_a_key_that_nothing_finds_comes_before_the_correct_entries(self):
        """Four correct entries were named and the node entity was not: its own rows agreed, so it counted as confirmed."""
        self.assertEqual(self.step(key_found=False), self.KEY)
        self.v3({"additive:m_on_hand": self.LOST, "additive:m_consigned": self.LOST, "additive:m_firm_open": self.LOST,
                 "additive:has_component_closure": ("pass", {**self.ALL_FOUND[1], "orphan_rows": 9, "no_value_joined": True})})
        self.assertEqual(self.step(key_found=False), self.KEY)

    def test_the_additive_checks_show_a_wrong_key_without_gold_sql(self):
        for answers, named in (({"additive:m_on_hand": self.LOST, "additive:m_firm_open": self.LOST}, True),
                               ({"additive:m_on_hand": self.LOST, "additive:m_consigned": self.LOST}, True),
                               ({"additive:m_on_hand": self.LOST}, False),
                               ({"additive:m_on_hand": self.LOST, "additive:m_firm_open": self.ALL_FOUND}, False),
                               ({"additive:m_on_hand": self.LOST, "additive:m_consigned": self.LOST,
                                 "additive:m_firm_open": self.ALL_FOUND}, False)):   # one that finds rows clears the key
            with self.subTest(list(answers)):
                self.v3(answers)
                text = self.verify(only=["v3"]).next_safe_action
                if named:
                    self.assertEqual(text, "entities.part.key: no row that Cube looks up by this key is found. Compare part_id of "
                                           "sxc_demo.part with measures.firm_open.by (part_id), measures.on_hand.by (part_id), "
                                           "hierarchies.has_component.parent (parent_id) and 1 more first, correct the wrong side, "
                                           "then rerun build, cube and verify")
                else:
                    self.assertTrue(text.startswith("v3:additive:m_on_hand.value:part.part_class: "), text)

    def test_one_wrong_by_is_named_and_not_the_key(self):
        """All rows of that measure are orphans, but the other columns find the key."""
        self.cfg.measures["on_hand"].by = "location_id"
        for answers in ({}, {"additive:m_on_hand": self.LOST, "additive:m_firm_open": self.ALL_FOUND},
                        {"additive:m_on_hand": self.LOST, "additive:has_component_closure": self.ALL_FOUND}):
            with self.subTest(list(answers)):
                self.v3(answers)
                text = self.step(on_hand=(lambda found: None, ("MAIN", "SUB")))
                self.assertTrue(text.startswith("measures.on_hand: column on_hand differs in q03_stock"), text)
                self.assertEqual("; either" in text, bool(answers), "only V3 tells a wrong by from a filter that selects nothing")
                self.assertIn("by (location_id)", text)
                self.assertNotIn("entities.part.key", text)

    def test_one_wrong_gold_query_over_measures_of_two_tables_does_not_blame_the_key(self):
        """Two tables joined in one gold SQL multiply each other's rows, so every value of both measures differs."""
        q03, rows = self.gold_of("q03_stock"), self.gold_rows
        q03.cube_query["measures"].append("m_firm_open.value")
        q03.map["firm_open"] = "m_firm_open.value"
        q03.zero_if_null.append("firm_open")

        def wrong(gid, params):
            if gid != "q03_stock":
                return rows(gid, params)
            return [{**r, "on_hand": 3 * r["on_hand"], "consigned": 3 * r["consigned"], "firm_open": 9}
                    for r in rows(gid, params)]
        self.gold_rows = wrong
        self.cfg.gold = [q03]
        self.assertNotIn("entities.part.key", self.step())
        self.cfg.gold = [q03, replace(q03, id="q03_again")]       # and a second one with the same mistake
        self.bindings["q03_again"] = self.bindings["q03_stock"]
        self.gold_rows = lambda gid, params: wrong("q03_stock", params)
        self.v3({"pair:": self.pair()})                           # a few rows of both measures lack their part
        self.assertNotIn("entities.part.key", self.step())
        self.v3({"pair:": self.pair(no_key_joined=True)})
        self.assertTrue(self.step().startswith("entities.part.key: "), "no pair of measures finds a key either")

    @staticmethod
    def pair(**more) -> tuple:
        return "pass", {"keys": 7, "mismatched": {}, "duplicate_keys": 0, "alone_only_keys": {"a": 5, "b": 3}, **more}

    def test_one_fact_table_without_a_hierarchy_shows_a_wrong_key(self):
        """Its measures look the key up by one column, so entities.stock was named, a correct entry, and the key was not."""
        self.cfg.gold, self.cfg.shapes, self.cfg.ontology = [self.gold_of("q03_stock")], [], type(self.cfg.ontology)()
        self.cfg.hierarchies.clear()
        for name in ("firm_open", "firm_open_dated"):
            del self.cfg.measures[name]
        self.v3({"pair:": self.pair(no_key_joined=True)})
        self.assertEqual(self.step(key_found=False),
                         "entities.part.key: columns consigned and on_hand differ in q03_stock, and nothing that Cube looks up by "
                         "this key agrees. Compare part_id of sxc_demo.part with measures.on_hand.by (part_id) first, then with the "
                         "gold SQL of q03_stock, correct the wrong side, then rerun build, cube and verify")
        self.v3({"pair:": self.pair()})
        self.assertNotIn("entities.part.key", self.step(key_found=False), "other rows find their part")
        self.assertTrue(self.step(on_hand=(max, ("MAIN", "SUB"))).startswith("measures.on_hand: "))

    def test_a_measure_made_of_others_looks_the_key_up_by_the_columns_of_its_parts(self):
        """A ratio and a combine have no `by`: the step said "measures.made.by ()". Their parts are in the list themselves."""
        lost = {"additive:m_on_hand": self.LOST, "additive:m_firm_open": self.LOST}
        self.cfg.measures["firm_open_again"] = replace(self.cfg.measures["firm_open_dated"], name="firm_open_again")
        self.v3(lost)
        plain = self.verify(only=["v3"]).next_safe_action
        self.assertIn("measures.firm_open.by (part_id), measures.on_hand.by (part_id)", plain)
        for agg, settings in (("ratio", {"numerator": "on_hand", "denominator": "firm_open"}),
                              ("combine", {"terms": {"on_hand": 1, "firm_open": -1}}),
                              ("combine", {"terms": {"firm_open_dated": 1, "firm_open_again": -1}})):
            with self.subTest(settings):
                shutil.rmtree(self.out)
                self.made(agg, **settings)
                self.v3(lost)
                self.assertEqual(self.verify(only=["v3"]).next_safe_action, plain)

    def test_a_ratio_is_no_second_column_that_looks_a_key_up(self):
        """Two gold queries with wrong SQL over one table. Its two measures have one column that looks for the key, and their
        ratio has no other one, so the key of the parts is not shown to be wrong."""
        self.cfg.gold, self.cfg.shapes, self.cfg.ontology = [self.gold_of("q03_stock")], [], type(self.cfg.ontology)()
        self.cfg.hierarchies.clear()
        for name in ("firm_open", "firm_open_dated"):
            del self.cfg.measures[name]
        q03, rows = self.cfg.gold[0], self.gold_rows
        self.cfg.gold.append(replace(q03, id="q03_again", map=dict(q03.map)))
        self.bindings["q03_again"] = self.bindings["q03_stock"]
        self.gold_rows = lambda gid, params: rows("q03_stock", params)
        self.v3({})
        plain = self.step(key_found=False)
        self.assertNotIn("entities.part.key", plain)
        shutil.rmtree(self.out)
        self.made("ratio", numerator="on_hand", denominator="consigned")
        for gold in self.cfg.gold:
            gold.map["consigned"] = "m_made.value"
            gold.cube_query["measures"] = ["m_on_hand.value", "m_made.value"]
        real = Side.rows
        with mock.patch.object(Side, "rows", lambda *a: [{**row, "m_made.value": None} for row in real(*a)]):
            self.assertNotIn("entities.part.key", self.step(key_found=False))

    def over_two_tables(self, first: str, second: str):
        """Two gold queries over the part table with one measure each, and no hierarchy. `made` is the ratio of on_hand and
        firm_open, measures of two tables, so it looks for the key by a column of each. Here its value is any number that
        depends on both."""
        self.cfg.shapes, self.cfg.ontology = [], type(self.cfg.ontology)()
        self.cfg.hierarchies.clear()
        for name in ("consigned", "firm_open_dated"):
            del self.cfg.measures[name]
        self.cfg.measures["on_hand"].closure_join = self.cfg.measures["firm_open"].closure_join = ""
        self.made("ratio", numerator="on_hand", denominator="firm_open")
        value = {"on_hand": lambda side, p: side.stocked(p, side.on_hand), "firm_open": lambda side, p: side.ordered(p, side.firm)}
        value["made"] = lambda side, p: 100 * (value["on_hand"](side, p) or 0) + (value["firm_open"](side, p) or 0)
        q03 = self.gold_of("q03_stock")
        self.cfg.gold = [replace(q03, id=f"only_{name}", zero_if_null=[], map={"part_id": "part.part_id", name: f"m_{name}.value"},
                                 cube_query={**q03.cube_query, "dimensions": ["part.part_id"], "measures": [f"m_{name}.value"]})
                         for name in (first, second)]
        self.bindings = {g.id: [("values", {"part_class": "assembly"})] for g in self.cfg.gold}
        self.gold_rows = lambda gid, params: [{"part_id": p, gid[5:]: value[gid[5:]](Side(), p)} for p in (B, C)]
        real = Side.rows
        patched = mock.patch.object(Side, "rows", lambda side, *a: [
            {**row, "m_made.value": value["made"](side, row["part.part_id"]) if side.key_found else None} for row in real(side, *a)])
        patched.start()
        self.addCleanup(patched.stop)
        self.v3({})

    def test_a_measure_and_a_ratio_over_two_tables_share_a_column_that_looks_the_key_up(self):
        """measures.on_hand adds up a wrong column, so its values and those of the ratio over it all differ. The ratio looks for
        the key by a second column as well, and the step blamed the key, `by` and the table of firm_open, which were right."""
        self.over_two_tables("on_hand", "made")
        text = self.step(on_hand=(lambda found: sum(found) + 1, ("MAIN", "SUB")))
        self.assertEqual(text, "measures.on_hand: columns on_hand and made differ in only_on_hand and only_made; either measures.on_hand "
                               "or the gold SQL is wrong. Compare its entity (entities.stock), column (qty), agg (sum), by (part_id), "
                               "node (entities.part, key part_id) and filter_normalized (location_id) with the gold SQL of only_on_hand "
                               "first, correct the wrong side, then rerun build, cube and verify")

    def test_two_measures_of_two_tables_share_no_column_that_looks_the_key_up(self):
        """The neighbour: no single measure explains it, so the key comes first, also when their ratio is asked for as well."""
        self.over_two_tables("on_hand", "firm_open")
        text = self.step(key_found=False)
        self.assertTrue(text.startswith("entities.part.key: columns on_hand and firm_open differ in only_on_hand and only_firm_open, and "
                                        "nothing that Cube looks up by this key agrees. "), text)

    # -- a key that a single measure looks up
    def one_measure(self):
        """The stock query with one measure, the only one that is joined to the part table, and no hierarchy."""
        q03, rows = self.gold_of("q03_stock"), self.gold_rows
        self.cfg.gold, self.cfg.shapes = [q03], []
        self.cfg.ontology = type(self.cfg.ontology)(class_column=self.cfg.ontology.class_column)   # for the additive check
        self.cfg.hierarchies.clear()
        for name in ("consigned", "firm_open", "firm_open_dated"):
            del self.cfg.measures[name]
        del q03.map["consigned"]
        q03.zero_if_null.remove("consigned")
        q03.cube_query["measures"] = ["m_on_hand.value"]
        self.gold_rows = lambda gid, params: [{c: v for c, v in r.items() if c != "consigned"} for r in rows("q03_stock", params)]

    def test_a_key_that_a_single_measure_looks_up_stands_after_by(self):
        """build passes, because the wrong column is unique as well, and every setting that the step named was right."""
        self.one_measure()
        wanted = ("measures.on_hand: column on_hand differs in q03_stock; either measures.on_hand or the gold SQL is wrong. Compare "
                  "its entity (entities.stock), column (qty), agg (sum), by (part_id), node (entities.part, key part_id) and "
                  "filter_normalized (location_id) with the gold SQL of q03_stock first, correct the wrong side, then rerun build, "
                  "cube and verify")
        for answers in ({}, {"additive:m_on_hand": self.LOST}):
            with self.subTest(answers):
                self.v3(answers)
                self.assertEqual(self.step(key_found=False), wanted)

    def test_a_key_that_finds_a_row_is_not_listed(self):
        self.one_measure()
        self.assertNotIn("node (", self.step(on_hand=(max, ("MAIN", "SUB"))), "two parts have one entry each, so they agree")
        more = {"on_hand": (lambda found: sum(found) + 1, ("MAIN", "SUB"))}
        self.assertIn("node (", self.step(**more), "every value differs, and nothing shows that the key is found")
        self.v3({"additive:m_on_hand": self.ALL_FOUND})
        self.assertNotIn("node (", self.step(**more), "the V3 check found the parts by this key")

    def test_a_measure_that_another_query_confirms_by_its_own_key_leaves_the_node(self):
        """The query without the part table shows that entity, column, agg, by and filters are right."""
        self.one_measure()
        run = self._run_binding
        listed = [{"part_id": p, "on_hand": Side().stocked(p, Side().on_hand)} for p in (B, C, D, E)]
        self.cfg.gold.append(replace(self.gold_of("q03_stock"), id="stock_by_part", params={}, zero_if_null=[],
                                     map={"part_id": "m_on_hand.key", "on_hand": "m_on_hand.value"},
                                     cube_query={"dimensions": ["m_on_hand.key"], "measures": ["m_on_hand.value"]}))
        self.bindings["stock_by_part"] = [("all", {})]
        self._run_binding = lambda conn, client, cfg, g, params, cache=None, types=None: (
            compare.compare_rows(g, listed, listed, types) if g.id == "stock_by_part"
            else run(conn, client, cfg, g, params, cache, types))
        text = self.step(key_found=False)
        self.assertEqual(self.named(text), {"measures.on_hand", "entities.part"})
        self.assertIn("Other gold queries confirm the rest of the entry: compare its node (entities.part, key part_id) with the gold "
                      "SQL of q03_stock first", text)

    # -- rows that one gold query lacks
    def test_an_inner_join_in_the_gold_sql_comes_before_the_node_table(self):
        """LEFT JOIN written as JOIN: the part without stock is gone, and the step sent the reader to a correct entity."""
        rows = self.gold_rows
        self.gold_rows = lambda gid, params: [r for r in rows(gid, params) if gid != "q03_stock" or r["part_id"] != G]
        self.assertEqual(self.step(),
                         "gold[2] q03_stock: Cube has extra rows, as when an inner JOIN or a condition in the gold SQL removes rows. "
                         "Look for one first, then compare the filters of gold[2] and entities.part, its table (sxc_demo.part) and key "
                         "(part_id), with the gold SQL, correct the wrong side, then rerun build, cube and verify")

    def test_a_node_table_with_too_many_rows_in_two_gold_queries_comes_first(self):
        q03, rows = self.gold_of("q03_stock"), self.gold_rows
        more = {**CLASSES, "SECRET-H": "raw"}
        self.assertEqual(self.named(self.step(classes=more)), {"gold[2]", "entities.part"}, "one gold query shows it: both are named")
        self.gold_rows = lambda gid, params: rows("q03_stock" if gid == "q03_again" else gid, params)
        self.cfg.gold.append(replace(q03, id="q03_again", map=dict(q03.map)))
        self.bindings["q03_again"] = self.BINDINGS["q03_stock"]
        text = self.step(classes=more)
        self.assertTrue(text.startswith("entities.part: Cube has extra rows in q03_stock and q03_again; either entities.part or the "
                                        "gold SQL is wrong. Compare its table (sxc_demo.part) and key (part_id)"), text)

    def test_missing_rows_or_a_column_that_differs_as_well_leave_the_entity_first(self):
        old = {p: c for p, c in CLASSES.items() if p != G}
        self.assertTrue(self.step(classes=old).startswith("entities.part: Cube lacks rows in q03_stock; either"))
        rows = self.gold_rows
        self.gold_rows = lambda gid, params: [{**r, "part_class": "x"} if gid == "q03_stock" else r for r in rows(gid, params)
                                              if gid != "q03_stock" or r["part_id"] != G]
        self.cfg.gold = [self.gold_of("q03_stock")]
        self.assertTrue(self.step().startswith("entities.part: Cube has extra rows and column part_class differs in q03_stock; either"))

    def test_the_key_leaves_another_mistake_visible(self):
        text = self.step(key_found=False, edges=[(p, c, 1) for p, c, _q in EDGES])
        self.assertTrue(text.startswith("entities.part.key: "), text)
        self.assertIn("; also look at hierarchies.has_component (column qty differs in q01_explosion and q02_where_used)", text)

    def v3(self, answers: dict):
        """The (status, detail) of the V3 tests whose id holds a text; the others pass without a count."""
        self._run_test = lambda conn, client, cfg, model, test, budget=None, witness=None: next(
            (answer for text, answer in answers.items() if text in test["id"]), ("pass", {}))

    def test_a_measure_that_cube_refuses_without_gold_sql_comes_before_the_gold_entry(self):
        """After a wrong column or by the step named the correct gold query, although V3 checks of the measure were refused too."""
        self.refusing("q03_stock")
        self.v3({"additive:m_on_hand.value": REFUSED, "pair:m_firm_open.value+m_on_hand.value": REFUSED,
                 "pair:m_on_hand.value+m_consigned.value": REFUSED})
        self.assertEqual(self.step(status="error"),
                         "measures.on_hand: Cube rejected the query of v1:q03_stock (HTTP 400) and also "
                         "v3:additive:m_on_hand.value:part.part_class, a check of this measure without gold SQL. Check its column "
                         "(qty), agg (sum), by (part_id) and filters first, then the members, filters and parameters of gold[2] "
                         "q03_stock, then rerun build, cube and verify")

    def test_a_measure_without_an_additive_check_is_known_by_its_pairs(self):
        """min and max do not add up, so only the pairs with the other measures can show that Cube refuses one of them."""
        self.refusing("q03_stock")
        self.v3({"pair:m_firm_open.value+m_consigned.value": REFUSED, "pair:m_on_hand.value+m_consigned.value": REFUSED})
        text = self.step(status="error")
        self.assertTrue(text.startswith("measures.consigned: Cube rejected the query of v1:q03_stock (HTTP 400) and also v3:pair:m_"),
                        text)

    def test_a_refused_gold_query_whose_measures_cube_answers_is_named_itself(self):
        """A filter that Cube refuses, and V3 checks that say nothing about the measures of this query."""
        self.refusing("q03_stock")
        for answers in ({}, {"m_firm_open.value:": REFUSED, "total:m_firm_open": REFUSED},
                        {"m_on_hand.value": ("error", {"error": "CubeError", "cube": "timeout"})},
                        {"m_on_hand.value": ("error", {"error": "CubeError", "http_status": 500})},
                        {"m_on_hand.value": ("fail", {"orphan_rows": 3})}):
            with self.subTest(answers):
                self.v3(answers)
                self.assertEqual(self.step(status="error"),
                                 "Cube rejected the query of v1:q03_stock (HTTP 400): check the members, filters and parameters of "
                                 "gold[2] q03_stock, then rerun verify")

    # -- what must stay as it was
    def test_a_passing_run_tries_nothing(self):
        self.assertIn("rerun verify without them", self.step(status="not_run"))
        self.assertTrue(all(g in self.cfg.gold for g in self.asked), "a changed gold query was compared")

    def test_a_trial_that_cannot_run_leaves_the_entry(self):
        run = self._run_binding

        def refuse(conn, client, cfg, g, params, cache=None, types=None):
            if g not in cfg.gold:
                return {"pass": False, "side": "cube", "error": "CubeError", "cube": "timeout"}
            return run(conn, client, cfg, g, params, cache, types)
        self._run_binding = refuse
        text = self.step(edges=[(c, p, q) for p, c, q in EDGES])
        self.assertTrue(text.startswith("hierarchies.has_component: "), text)
        self.assertNotIn("swapped", text)

    def test_only_a_few_gold_queries_are_tried_again(self):
        q03 = self.gold_of("q03_stock")
        self.cfg.gold = [replace(q03, id=f"g{i}") for i in range(9)]
        differing: dict = {}
        for g in self.cfg.gold:
            next_step.remember(differing, g.id, {}, {"mismatched_columns": {"on_hand": 1}})
        with mock.patch.object(compare, "run_binding", side_effect=lambda conn, client, cfg, g, *a, **k: {
                "error": "CubeError", "asked": self.asked.append(g.id)}):
            self.assertEqual(next_step.trials(None, None, self.cfg, {}, differing), {f"g{i}": {} for i in range(5)})
        self.assertEqual(self.asked, [f"g{i}" for i in range(5)])

    def test_repeated_queries_are_answered_from_memory(self):
        client = mock.Mock(**{"load.return_value": [{"a.b": 1}]})
        once = next_step._Remembering(client)
        self.assertEqual([once.load({"measures": ["a.b"]}) for _ in range(3)], [[{"a.b": 1}]] * 3)
        self.assertEqual(client.load.call_count, 1)

    def test_the_step_without_a_configuration(self):
        res = Result("verify")
        res.add("v1:q03_stock", "fail", "gold[2] q03_stock", mismatched_columns={"on_hand": 1})
        self.assertIn("Compare gold[2] q03_stock", stage_verify._next_action(res))

    def test_a_check_between_generated_layers_names_no_gold_sql(self):
        for cid, detail, wanted in (
                ("v3:total:m_on_hand.value", {"equal": False}, "Cube's total differs from the SQL that crosscheck.toml"),
                ("v3:additive:m_on_hand.value:part.part_class", {"orphan_rows": 3}, "3 of its source rows hold a key"),
                ("v3:additive:m_on_hand.value:part.part_class", {"orphan_rows": 0}, "do not add up to the total"),
                ("v3:pair:a+b", {"mismatched": {"m_on_hand.value": 2}}, "asked together")):
            res = Result("verify")
            res.add(cid, "fail", "measures.on_hand", **detail)
            action = stage_verify._next_action(res, self.cfg)
            self.assertIn(wanted, action)
            self.assertIn("measures.on_hand", action)
            self.assertNotIn("its gold SQL", action)


class BriefTest(unittest.TestCase):
    """The columns that differ are part of a check's line on the console and in the report."""

    def test_columns_come_first_with_their_counts(self):
        detail = {"stratum": "values", "gold_rows": 40, "mismatched_columns": {"consigned": 3, "on_hand": 12}}
        for shown in (console.brief(detail, sxc.BRIEF), report._brief(detail)):
            self.assertEqual(shown, "mismatched_columns: on_hand=12, consigned=3; stratum=values gold_rows=40")

    def test_five_columns_then_a_count(self):
        detail = {"mismatched_columns": {f"c{i}": 1 for i in range(8)}}
        self.assertEqual(console.brief(detail, sxc.BRIEF), "mismatched_columns: c0=1, c1=1, c2=1, c3=1, c4=1, +3 more")

    def test_missing_members_are_names_too(self):
        self.assertEqual(console.brief({"reason": "members_not_in_model", "missing_members": ["m_x.value"]}, 300),
                         "missing_members: m_x.value; reason=members_not_in_model")

    def test_other_containers_and_empty_ones_stay_out(self):
        detail = {"mismatched_columns": {}, "failed_indexes": [0, 1], "errors": {"DatabaseError": 1}, "bindings": 2}
        self.assertEqual(console.brief(detail, sxc.BRIEF), "bindings=2")
        self.assertEqual(report._brief({"mismatched": 2}), "mismatched=2", "a plain count stays a value")
        self.assertEqual(report._brief("not a detail"), "")

    def test_report_md_and_report_audit_agree_on_the_line(self):
        out = Path(tempfile.mkdtemp(prefix="sxc_t_brief_"))
        self.addCleanup(shutil.rmtree, out, True)
        write_pipeline(out, recorded(), verify_checks=[
            ("v1:q03_stock", "fail", "gold[2] q03_stock", {"stratum": "values", "mismatched_columns": {"on_hand": 3}})])
        self.assertEqual(run_report(out)[0], 1)
        self.assertIn("- verify: `fail` `v1:q03_stock`, see `gold[2] q03_stock`: mismatched_columns: on_hand=3; stratum=values",
                      (out / "report.md").read_text(encoding="utf-8").split("\n"))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = sxc.main(["report-audit", "--config", str(pgfixture.DEMO_CONFIG), "--out", str(out)])
        self.assertEqual(code, 0, said.getvalue())

    def test_only_an_entry_that_is_the_one_to_correct_gets_the_word_fix(self):
        """The gold query of a failed comparison, the measure of a mutant that survived and the entry of a check that did not
        run can be right. report-audit writes the same lines."""
        gold, measure, hierarchy = "gold[2] q03_stock", "measures.on_hand", "hierarchies.has_component"
        lines = [("verify", "v1:q03_stock", "fail", gold, "see"), ("verify", "v2:q03_stock:top", "fail", gold, "see"),
                 ("verify", "v2:q03_stock:random", "not_run", gold, "see"), ("verify", "v2:q03_stock:empty", "error", gold, "fix"),
                 ("verify", "v4:measure_agg_to_max:on_hand", "fail", measure, "see"),
                 ("cube", "cube:gold_members:q03_stock", "fail", gold, "fix"),
                 ("build", "shape:child_exists", "fail", "shapes[0] child_exists", "fix"),
                 ("build", "shape:qty_positive", "error", "shapes[1] qty_positive", "fix"),
                 ("build", "closure:has_component", "fail", hierarchy, "fix"),
                 ("build", "closure:other", "not_run", hierarchy, "see")]
        out = Path(tempfile.mkdtemp(prefix="sxc_t_word_"))
        self.addCleanup(shutil.rmtree, out, True)
        write_pipeline(out, recorded())
        for minute, stage in ((2, "build"), (6, "cube"), (8, "verify")):
            write_stage(out, stage, [(cid, status, ref, {}) for where, cid, status, ref, _word in lines if where == stage], minute)
        self.assertEqual(run_report(out)[0], 1)
        shown = [line for line in (out / "report.md").read_text(encoding="utf-8").split("\n")
                 if line.startswith(("- build: `", "- cube: `", "- verify: `"))]
        self.assertEqual(sorted(shown), sorted(f"- {stage}: `{status}` `{cid}`, {word} `{ref}`" for stage, cid, status, ref, word in lines))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = sxc.main(["report-audit", "--config", str(pgfixture.DEMO_CONFIG), "--out", str(out)])
        self.assertEqual(code, 0, said.getvalue())

    def test_long_values_are_still_cut(self):
        self.assertEqual(len(console.brief({"reason": "x" * 900}, sxc.BRIEF)), 300)
        self.assertEqual(len(report._brief({"reason": "x" * 900})), 200)


@unittest.skipUnless(pgfixture.available() and CUBE_READY,
                     "needs SXC_TEST_ADMIN_DSN and the Cube adapter (SXC_CUBE_HOME) with node on PATH")
class DemoMistakeTest(unittest.TestCase):
    """The demo with agg = "max" in measures.on_hand, run through the command line: exit codes as before, the column on
    the console and in report.md, the entry in the next step."""

    def test_console_and_report_name_the_column_and_the_entry(self):
        fx = pgfixture.PgFixture("sxc_t_next_step", "clean").setup()
        self.addCleanup(fx.teardown)
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(fx.check, fx.name)
        tmp = Path(tempfile.mkdtemp(prefix="sxc_t_next_step_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copytree(pgfixture.DEMO_CONFIG.parent / "gold", tmp / "gold")
        text = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
        right = '[measures.on_hand]\nentity = "stock"\ncolumn = "qty"\nagg = "sum"'
        self.assertEqual(text.count(right), 1)
        (tmp / "crosscheck.toml").write_text(text.replace(right, right.replace('"sum"', '"max"')), encoding="utf-8")
        said, codes = {}, {}
        for stage, *more in (("build",), ("cube",), ("verify", "--only", "v1,v2,v3"), ("report",)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                codes[stage] = sxc.main([stage, "--config", str(tmp / "crosscheck.toml"), "--out", str(tmp / "out"), *more])
            said[stage] = out.getvalue()
        self.assertEqual(codes, {"build": 0, "cube": 0, "verify": 1, "report": 1}, said["verify"])
        self.assertRegex(said["verify"], r"FAIL +v1:q03_stock .*mismatched_columns: on_hand=\d+;")
        self.assertEqual(said["verify"].split("next: ", 1)[1].strip(), WRONG_AGG)
        markdown = (tmp / "out" / "report.md").read_text(encoding="utf-8")
        self.assertRegex(markdown, r"`v1:q03_stock`.*mismatched_columns: on_hand=\d+;")
        self.assertIn("verify: measures.on_hand: column on_hand differs in q03_stock", markdown)


if __name__ == "__main__":
    unittest.main()
