"""The sections of references/config.md about the kinds of measures and about lookups, against the code: the table of the kinds,
the table of the operators and the tables of the lookups name what the code has, the examples load and give a model, and the links
into config.md have a target. No database is needed; test_measure_kinds_pg.py runs the examples of the kinds with PostgreSQL
and Cube.
"""

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import bakeryworld as bakery
import pgfixture
import test_measure_kinds as unit
from semantic_crosscheck import config, cube_gen, evidence, mutate, next_step, node_keys, shape_q, stage_cube

REFERENCES = pgfixture.ROOT / "skills" / "semantic-crosscheck" / "references"
CONFIG_MD = (REFERENCES / "config.md").read_text(encoding="utf-8")


def section(heading: str) -> str:
    """The text under a ### heading, up to the next heading of the same or a higher level."""
    return re.split(r"\n##+ ", CONFIG_MD.split(f"\n### {heading}\n", 1)[1])[0]


def rows(text: str) -> list[list[str]]:
    """The cells of the first table, without its header."""
    lines = re.search(r"(?:^\|.*\n)+", text, re.MULTILINE)[0].splitlines()
    return [[cell.strip() for cell in line.strip("|").split(" | ")] for line in lines[2:]]


def examples(heading: str = "") -> tuple[str, dict, dict]:
    """(TOML, views, SQL files) of the examples from "What a measure can be" on, or of one section, as they are printed."""
    text = section(heading) if heading else CONFIG_MD.split("\n### What a measure can be\n", 1)[1].split("\n## ", 1)[0]
    views, files = {}, {}
    for block in re.findall(r"```sql\n(.*?)```", text, re.DOTALL):
        first, _, sql = block.partition("\n")
        if name := re.fullmatch(r"-- gold/(\w+)\.sql", first):
            files[name[1]] = sql
        else:
            views[re.match(r"CREATE VIEW bake\.(\w+) WITH \(security_invoker = true\) AS\n", sql)[1]] = sql
    return "\n".join(re.findall(r"```toml\n(.*?)```", text, re.DOTALL)), views, files


def anchor(heading: str) -> str:
    """The anchor that GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


class ExampleCatalog(unit.Catalog):
    """The columns of the bakery and of the views of the examples."""
    VIEWS = {"order_line_discount": [["line_id", "integer"], ["product_id", "text"], ["discount", "numeric"]],
             "order_line_30_days": [["line_id", "integer"], ["product_id", "text"], ["customer_id", "text"], ["day", "date"]]}

    def run(self, sql, **params):
        if "information_schema.columns" in sql and params["t"] in self.VIEWS:
            return self.VIEWS[params["t"]]
        return super().run(sql, **params)


class ConfigTables(unittest.TestCase):
    def test_the_page_begins_with_what_the_file_is(self):
        first = CONFIG_MD.split("\n\n")[1]
        self.assertTrue(first.startswith("`crosscheck.toml` is the single source of truth for every stage."), first)
        self.assertIn("docs/okf.md)", CONFIG_MD.split("\n## `[data_rules]`", 1)[1])

    def test_what_a_measure_can_be(self):
        table = rows(section("What a measure can be"))
        kinds = [re.findall(r"`(\w+)`", row[0]) for row in table]
        self.assertEqual([kind for names in kinds for kind in names], [*config.AGGS, *config.COMPOSED])
        add_up = {kind for names, row in zip(kinds, table) for kind in names if row[2] == "adds up"}
        self.assertEqual(add_up, {*config.AGGS, *config.COMPOSED} - {*config.NOT_ADDITIVE, "min", "max"})

    def test_operators(self):
        table = rows(section("Operators for the kinds and settings of 0.68.0"))
        self.assertCountEqual([row[0].strip("`") for row in table], list(evidence.KIND_OPERATORS))

    def test_the_three_rules_for_missing_values(self):
        text = " ".join(section("What a measure can be").split())
        for sentence in ("In `combine` a missing part counts as 0; when every part is missing, the value is NULL.",
                         "In `ratio` a missing numerator is 0 when the denominator has a value.",
                         "A denominator that is 0 or missing gives NULL."):
            self.assertIn(sentence, text)


class Examples(unittest.TestCase):
    def loaded(self, text: str, files: dict):
        folder = Path(tempfile.mkdtemp(prefix="sxc_t_docs_kinds_"))
        self.addCleanup(shutil.rmtree, folder, True)
        return config.load(bakery.write(folder, text, files))

    def test_they_load_and_give_a_model(self):
        toml, views, files = examples()
        cfg = self.loaded(bakery.text({}, {}) + "\n" + toml, files)
        self.assertEqual(sorted(files), sorted(g.id for g in cfg.gold))
        self.assertLessEqual({"combine", "ratio"}, {m.agg for m in cfg.measures.values()})
        self.assertEqual(sorted(views), sorted(ExampleCatalog.VIEWS))
        model = cube_gen.generate(cfg, ExampleCatalog())[0]
        stage_cube.check_kinds(cfg, model)
        self.assertLessEqual({f"m_{name}" for name in cfg.measures}, {cube["name"] for cube in model["cubes"]})

    def test_they_need_no_hierarchy(self):
        """Without one nothing gives a measure its node, and Cube refuses a query that asks for it next to a column of the products."""
        toml, _view, files = examples()
        cfg = self.loaded(bakery.HEAD.split("[hierarchies.", 1)[0] + toml, files)
        self.assertEqual(cfg.hierarchies, {})
        self.assertEqual({g.id: next_step.unjoined(cfg, set(g.map.values())) for g in cfg.gold}, dict.fromkeys(files))

    def test_the_value_of_an_item_without_a_row(self):
        """The pair test takes 0 for no value where a kind has 0 without a row, and NULL alone everywhere else."""
        cfg = self.loaded(bakery.text(bakery.MEASURES, {}), {})
        pairs = [t for t in shape_q.tests(cfg, cube_gen.generate(cfg, unit.Catalog())[0]) if t["kind"] == "pair"]
        kind = {f"m_{m.name}.value": m.agg for m in cfg.measures.values()}      # and the quantity of the closure, a sum
        self.assertLessEqual({"sum", "count", "avg", "count_distinct", "combine", "ratio"}, {kind.get(m, "sum") for t in pairs for m in t["measures"]})
        zero = {kind[m] for t in pairs for m in t.get("zero_if_absent", ())}
        said = re.search(r"an empty value: NULL, or 0 for ((?:`\w+`(?: and )?)+)", " ".join(section("Items without a row in a measure").split()))
        self.assertEqual(set(re.findall(r"`(\w+)`", said[1] if said else "")), zero)

    def test_the_days_of_a_part_are_its_own(self):
        """A mutant that moves the days of a measure leaves the measures made of it as they are, so a gold query of those cannot
        kill it. The text names the operators and asks for a gold query of the measure itself."""
        parts = ("sales_by_day", "cost_by_day", "profit_by_day")
        measures = {name: bakery.MEASURES[name] for name in (*parts, "margin_by_day")}
        cfg = self.loaded(bakery.text(measures, {"month_margin": bakery.GOLD["month_margin"]}), {})
        model = cube_gen.generate(cfg, unit.Catalog())[0]
        moved = [m for m in mutate.operators(cfg, model) if m.target in parts and m.operator.startswith("dated_")]
        for mutant in moved:
            changed = {cube["name"] for cube, was in zip(mutant.model["cubes"], model["cubes"]) if cube != was}
            self.assertEqual(changed, {f"m_{mutant.target}"}, mutant.check_id)
        self.assertEqual({m.target for m in moved}, {*parts})
        text = " ".join(section("What a measure can be").split())
        sentence = next((s for s in text.split(". ") if s.startswith("With a `date_column`")), "")
        self.assertEqual(set(re.findall(r"`(dated_\w+)`", sentence)), {m.operator for m in moved})
        self.assertIn("a gold query of its own", sentence)


class LookupCatalog:
    """The columns of the tables that the examples of the lookups name; those without a type are text."""
    COLUMNS = {"orders": "order_id product_id customer_id", "customer": "customer_id customer_type", "product": "product_id",
               "capacity_ledger_entry": "entry_no work_center_no cap_unit_code order_no line_no run_time:integer", "work_center": "work_center_no blocked:boolean",
               "time_factor": "unit_code minutes:integer", "manufacturing_setup": "setup_id show_capacity_in", "routing_line": "order_no line_no"}

    def run(self, _sql, **params):
        return [[name, kind or "text"] for name, _, kind in (column.partition(":") for column in self.COLUMNS[params["t"]].split())]


class LookupSection(unittest.TestCase):
    """Looking up another table: the two examples with the entities that they name, and the tables."""
    TEXT = section("Looking up another table")
    NAMED = {"product": ["product_id"], "work_center": ["work_center_no"], "time_factor": ["unit_code"], "manufacturing_setup": ["setup_id"],
             "routing_line": ["order_no", "line_no"]}

    def test_the_examples_give_a_model(self):
        folder = Path(tempfile.mkdtemp(prefix="sxc_t_docs_lookup_"))
        self.addCleanup(shutil.rmtree, folder, True)
        text = 'version = 1\n[source]\ndsn_env = "SXC_PG_DSN"\nschemas = ["shop", "erp"]\noutput_schema = "out"\n'
        text += "".join(f'[entities.{name}]\ntable = "erp.{name}"\nkey = {json.dumps(key)}\n' for name, key in self.NAMED.items())
        (folder / "crosscheck.toml").write_text("\n".join([text, *re.findall(r"```toml\n(.*?)```", self.TEXT, re.DOTALL)]), encoding="utf-8")
        cfg = config.load(folder / "crosscheck.toml")
        self.assertEqual({name: sorted(entity.lookup) for name, entity in cfg.entities.items() if entity.lookup},
                         {"order": ["customer"], "capacity_entry": ["center", "line", "setup", "target", "unit"]})
        sql = {cube["name"]: cube["sql"] for cube in cube_gen.generate(cfg, LookupCatalog())[0]["cubes"] if cube["name"].startswith("m_")}
        self.assertIn("t.\"customer__customer_type\" IN ('new')", sql["m_new_customer_orders"])
        self.assertIn('t."run_time"::numeric * t."unit__minutes"::numeric / t."target__minutes"::numeric', sql["m_run_time"])

    def test_the_tables(self):
        tables = [rows(part) for part in self.TEXT.split("| Check |")]
        self.assertEqual([row[0].strip("`") for row in tables[0]], ["entity", "by", "only_row"])
        self.assertEqual([row[0].strip("`").partition(":")[0] + ":" for row in rows("|" + self.TEXT.split("| Check |")[1])],
                         [node_keys.PREFIX, node_keys.LOOKUP, node_keys.FACTOR])


class OtherPages(unittest.TestCase):
    """What the pages of the checks say about a lookup, a factor and a divisor. Each pattern matches the passage of one page."""

    def assert_passages(self, passages: dict, words: list):
        for page, pattern in passages.items():
            with self.subTest(page=page):
                found = re.search(pattern, " ".join((pgfixture.ROOT / page).read_text(encoding="utf-8").split()))
                self.assertIsNotNone(found, "the passage is there")
                self.assertEqual([word for word in words if f"`{word}" not in found[0]], [])

    def test_a_lookup_that_goes_on_from_an_only_row_table(self):
        """build gives lookup_not_unique for a repeated key and for an only_row table that does not hold exactly one row."""
        self.assert_passages({"commands/xc-build.md": r"`not_run` \(`lookup_not_unique`\):[^.]*\.",
                              "docs/design.md": r"`not_run` \(`lookup_not_unique`:[^)]*\)",
                              "docs/reference/check-ids.md": r"[^.]*not_run\(`lookup_not_unique`\)"}, ["only_row"])

    def test_every_list_of_the_settings_with_operators_is_complete(self):
        self.assert_passages({"commands/xc-verify.md": r"- Since v0\.68\.0 the kinds .*? \[operators of their own\]",
                              "docs/design.md": r"\| Element \| Facet \|.*?\| `hierarchies\.",
                              "docs/reference/check-ids.md": r"\| `gold_evidence:<element>` \|.*? \| \|"},
                             ["filter_not", "filter_range", "factor", "divisor"])
        self.assert_passages({"commands/xc-verify.md": r"- Since v0\.68\.0 the kinds .*? \[operators of their own\]",
                              "docs/reference/check-ids.md": r"\| `gold_evidence:<element>` \|.*? \| \|"}, ["timezone"])


class Links(unittest.TestCase):
    def test_links_into_config_md(self):
        known = {anchor(heading) for heading in re.findall(r"^#+ (.+)$", CONFIG_MD, re.MULTILINE)} | set(re.findall(r'<a id="([^"]+)"', CONFIG_MD))
        used = {(REFERENCES / "config.md", name) for name in re.findall(r"\]\(#([^)]+)\)", CONFIG_MD)}
        for folder in ("commands", "docs", "skills"):
            for path in (pgfixture.ROOT / folder).rglob("*.md"):
                used |= {(path, name) for name in re.findall(r"\]\([^)#]*config\.md#([^)]+)\)", path.read_text(encoding="utf-8"))}
        self.assertIn("what-a-measure-can-be", {name for _path, name in used})
        self.assertEqual([f"{path.name}#{name}" for path, name in sorted(used) if name not in known], [])


if __name__ == "__main__":
    unittest.main()
