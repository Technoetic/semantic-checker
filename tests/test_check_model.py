"""Stage check-model without a database and without Cube: the mapping file, the gold SQL text and the comparison."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "semantic-crosscheck" / "scripts"))

from semantic_crosscheck import model_config as mc  # noqa: E402
from semantic_crosscheck.result import StageError  # noqa: E402


def member(name, kind="dimension", type_="string", **more):
    return {"name": name, "kind": kind, "public": True, "type": type_, "agg": None, "alias": None, "sql": "SELECT 1", **more}


def cube(name, view=False, source="default"):
    return {"name": name, "file": f"cubes/{name}.yml", "view": view, "data_source": source, "pre_aggregations": 0,
            "key_names": [] if view else ["id"], "joins_left_out": 0, "rows": None}


FACTS = {
    "cubes": [cube("stock"), cube("orders"), cube("overview", view=True), cube("remote", source="lake")],
    "members": [
        member("stock.item_id"), member("stock.secret", public=False), member("stock.counted_on", type_="time"),
        member("stock.on_hand", "measure", "number", agg="sum"), member("stock.main_only", "segment", None),
        member("orders.item_id"), member("orders.count", "measure", "number", agg="count"),
        member("overview.on_hand", "measure", "number", agg="sum", alias="stock.on_hand"),
        member("remote.item_id"),
    ],
}
MAP = '[gold.a]\nmap = { item_id = "stock.item_id", on_hand = "stock.on_hand" }\n'


def load(body, head="version = 1\n"):
    return mc.loads(head + body, "cube-check.toml", pathlib.Path("base"))


def resolved(body):
    cfg = load(body)
    mc.resolve(cfg, mc.Members(FACTS))
    return cfg.files["a"]


class MappingFile(unittest.TestCase):
    def refused(self, body, *parts, head="version = 1\n", model=False):
        with self.assertRaises(StageError) as caught:
            resolved(body) if model else load(body, head)
        self.assertEqual(caught.exception.exit_code, 2)
        for part in parts:
            self.assertIn(part, str(caught.exception))

    def test_everything_the_format_offers(self):
        cfg = load('''
[model]
path = "model"
gold = "reports"
dsn_env = "PLANT_DSN"
timezone = "Asia/Seoul"
null_is_zero = true
ignore_zero_rows = true
max_cases = 5
statement_timeout_ms = 1000
max_rows = 10
env = ["PLANT_SCHEMA"]
[gold.a]
map = { day = "stock.counted_on.day", on_hand = "stock.on_hand", item_id = "stock.item_id" }
filter = { "stock.item_id" = ":item", "orders.item_id" = { operator = "notEquals", values = ["x", 1.50] } }
dates = { "stock.counted_on" = [":year-01-01", 2026-12-31] }
segments = ["stock.main_only"]
cases = [{ item = "A", year = 2026 }]
key = ["day"]
where = "on_hand > 0"
decimals = { on_hand = 2 }
null_is_zero = false
allow_empty = true
[gold.b]
skip = "a list, no measure"
''')
        self.assertEqual((cfg.model, cfg.gold), (pathlib.Path("base/model"), pathlib.Path("base/reports")))
        self.assertEqual((cfg.dsn_env, cfg.timezone, cfg.max_cases, cfg.env), ("PLANT_DSN", "Asia/Seoul", 5, ["PLANT_SCHEMA"]))
        entry = cfg.files["a"]
        self.assertEqual(entry.map["day"], mc.Target("stock.counted_on", "day"))
        self.assertEqual(entry.map["day"].key, "stock.counted_on.day")
        self.assertEqual(entry.filter["stock.item_id"], [("equals", [":item"])])
        self.assertEqual(entry.filter["orders.item_id"][0][0], "notEquals")
        self.assertFalse(entry.null_is_zero)          # the entry decides against [model]
        self.assertTrue(entry.ignore_zero_rows)       # [model] is the default
        self.assertEqual(cfg.files["b"].skip, "a list, no measure")

    def test_what_is_not_understood_is_refused(self):
        self.refused("", "version = 1", head="")
        self.refused("", "version = 1", head="version = true\n")
        self.refused("x = [", "no valid TOML")
        self.refused("[modle]\n", "unknown key 'modle'", "near: model")
        self.refused("[model]\npaht = 'm'\n", "[model]", "near: path")
        self.refused("[model]\nmax_rows = true\n", "max_rows")
        self.refused("[model]\nnull_is_zero = 1\n", "true or false")
        self.refused("[model]\ntimezone = \"UTC'; x\"\n", "timezone")
        self.refused("[model]\ndsn_env = 'postgresql://h/d'\n", "NAME of an environment variable")
        for name in ("PGPASSWORD", "CUBEJS_DB_PASS", "SXC_PG_DSN", "NODE_OPTIONS", "node_options"):
            self.refused(f"[model]\nenv = ['{name}']\n", name)
        self.refused("[gold.a]\n", "[gold.a]", "needs map")
        self.refused("[gold.a]\nmap = {}\n", "map")
        self.refused("[gold.a]\nskip = ' '\n", "skip")
        self.refused(MAP + "skip = 'why'\n", "skip stands alone")
        self.refused(MAP + "filtr = {}\n", "near: filter")
        self.refused("[gold.a]\nmap = { x = 'stock' }\n", "map.x", "cube.member")
        self.refused("[gold.a]\nmap = { x = 'stock.counted_on.minute' }\n", "minute", "month")
        self.refused(MAP + "filter = { 'stock.item_id' = [] }\n", "at least one value")
        self.refused(MAP + "filter = { 'stock.item_id' = { operator = 'equal', values = ['x'] } }\n", "near: equals")
        self.refused(MAP + "filter = { 'stock.item_id' = { operator = 'set', values = ['x'] } }\n", "takes no values")
        self.refused(MAP + "dates = { 'stock.counted_on' = ['2026-01-01'] }\n", "[from, to]")
        self.refused(MAP + "cases = []\n", "cases")
        self.refused(MAP + "key = ['itm_id']\n", "near: item_id")
        self.refused(MAP + "decimals = { on_hand = -1 }\n", "decimals")

    def test_members_are_held_against_the_model(self):
        entry = resolved(MAP)
        self.assertEqual((entry.key, entry.measures), (["item_id"], ["on_hand"]))
        self.refused("[gold.a]\nmap = { x = 'stock.on_hnd' }\n", "map.x", "stock.on_hnd", "near: stock.on_hand", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.secret' }\n", "not public", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.main_only' }\n", "is a segment", model=True)
        self.refused("[gold.a]\nmap = { x = 'stock.item_id.day' }\n", "no time dimension", model=True)
        self.refused("[gold.a]\nmap = { x = 'remote.item_id' }\n", "data source 'lake'", model=True)
        self.refused(MAP + "filter = { 'orders.itemid' = 'x' }\n", "near: orders.item_id", model=True)
        self.refused(MAP + "dates = { 'stock.item_id' = ['2026-01-01', '2026-01-02'] }\n", "no time dimension", model=True)
        self.refused(MAP + "segments = ['stock.on_hand']\n", "not a segment", model=True)
        self.refused(MAP + "key = ['on_hand']\n", "is a measure", model=True)
        self.refused(MAP + "decimals = { item_id = 2 }\n", "no measure", model=True)

    def test_a_view_member_knows_its_origin(self):
        members = mc.Members(FACTS)
        self.assertEqual(members.origin("overview.on_hand"), "stock.on_hand")
        self.assertEqual(members.origin("stock.on_hand"), "stock.on_hand")


if __name__ == "__main__":
    unittest.main()
