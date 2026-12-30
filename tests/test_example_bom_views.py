"""examples/bom-views: tables with validity dates, alternative lines and a key of two columns, read through views.

Why: an entity has no filter for lines, and until 0.68.0 no document said that a view is the way. The example runs here as
its README describes it, and so do the two mistakes that it names: a view that lost its validity condition while the gold SQL
kept it, and a key without the plant.
"""

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, db
from test_docs_quickstart import _prerequisites

EXAMPLE = pgfixture.ROOT / "examples" / "bom-views"
STAGES = ("doctor", "build", "reason", "cube", "verify", "report")


def statements(name: str) -> list[str]:
    """The statements of an SQL file of the example (none of them holds a semicolon in a text)."""
    text = re.sub(r"--[^\n]*", "", (EXAMPLE / name).read_text(encoding="utf-8"))
    return [part.strip() for part in text.split(";") if part.strip()]


class ExampleFilesTest(unittest.TestCase):
    def test_the_readme_names_every_file_and_every_stage(self):
        readme = (EXAMPLE / "README.md").read_text(encoding="utf-8")
        for path in (p for p in EXAMPLE.rglob("*") if p.is_file() and ".sxc" not in p.parts and p.name != "README.md"):
            self.assertIn(f"`{path.name}`" if path.parent == EXAMPLE else f"`{path.parent.name}/*{path.suffix}`", readme)
        self.assertEqual(re.findall(r"sxc\.py (\w+) --config examples/bom-views/crosscheck\.toml\n", readme), list(STAGES))

    def test_the_gold_sql_reads_the_tables_and_not_the_views(self):
        cfg = config.load(EXAMPLE / "crosscheck.toml")
        self.assertEqual({e.table for e in cfg.entities.values()}, {"erp.v_item", "erp.v_bom", "erp.v_stock"})
        for gold in cfg.gold:
            text = (EXAMPLE / gold.sql).read_text(encoding="utf-8")
            self.assertRegex(text, r"\bFROM erp\.(?:bom|item)\b")
            self.assertNotRegex(text, r"\berp\.v_")


@unittest.skipIf(_prerequisites(), _prerequisites() or "ready")
class ExampleRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_bom_views", "clean", owner="xc_views_owner", check="xc_views_check")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        admin = pgfixture._admin(cls.fx.name)
        try:
            admin.run(f'CREATE SCHEMA erp AUTHORIZATION "{cls.fx.owner}"')
            admin.run(f'GRANT USAGE ON SCHEMA erp TO "{cls.fx.check}"')
            admin.run(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{cls.fx.owner}" IN SCHEMA erp GRANT SELECT ON TABLES TO "{cls.fx.check}"')
        finally:
            admin.close()
        cls.as_owner([*statements("tables.sql"), *statements("views.sql")])
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)

    @classmethod
    def as_owner(cls, texts) -> None:
        with mock.patch.dict(os.environ, {"SXC_PG_OWNER_DSN": pgfixture.dsn_for(cls.fx.owner, cls.fx.name)}):
            conn = db.connect("SXC_PG_OWNER_DSN")
        try:
            with db.write_tx(conn):
                for text in texts:
                    conn.run(text)
        finally:
            conn.close()

    def replace_views(self, change) -> None:
        """The three views again with changed texts; the views of the file come back after the test."""
        def create(texts):
            self.as_owner([f"DROP VIEW IF EXISTS erp.{view} CASCADE" for view in ("v_item", "v_bom", "v_stock")] + texts)
        texts = statements("views.sql")
        changed = [change(text) for text in texts]
        self.assertNotEqual(changed, texts)
        self.addCleanup(create, texts)
        create(changed)

    def run_stages(self, name: str, *stages: str) -> dict:
        """{stage: (exit code, console, {check id: check})} in a copy of the example."""
        shutil.copytree(EXAMPLE, self.folder / name, ignore=shutil.ignore_patterns(".sxc"))
        seen = {}
        with mock.patch.dict(os.environ, {"SXC_PG_DSN": pgfixture.dsn_for(self.fx.check, self.fx.name)}):
            for stage in stages:
                argv = [*stage.split(), "--config", str(self.folder / name / "crosscheck.toml")]
                with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
                    code = sxc.main(argv)
                path = self.folder / name / ".sxc" / argv[0] / "result.json"
                seen[argv[0]] = code, said.getvalue(), {c["id"]: c for c in json.loads(path.read_text(encoding="utf-8"))["checks"]}
        return seen

    def test_the_example_passes_every_stage(self):
        seen = self.run_stages("as_shipped", *STAGES)
        self.assertEqual({stage: code for stage, (code, _text, _checks) in seen.items()}, dict.fromkeys(STAGES, 0),
                         "\n".join(text for code, text, _checks in seen.values() if code))
        closure = seen["build"][2]["closure:has_component"]["detail"]
        # eight lines in P1 (without the alternative, the old and the future seal), four in P2
        self.assertEqual((closure["edges"], closure["pairs"], closure["multi_path_pairs"]), (12, 16, 3))

    def test_a_view_without_the_validity_condition_is_found(self):
        self.replace_views(lambda text: re.sub(r"\n  AND valid_from.*", "", text))
        seen = self.run_stages("all_lines", "build", "cube", "verify --only v1,v2")
        self.assertEqual([code for code, _text, _checks in seen.values()], [0, 0, 1])
        self.assertEqual(seen["build"][2]["closure:has_component"]["detail"]["edges"], 14)
        _code, text, checks = seen["verify"]
        self.assertEqual({c["status"] for name, c in checks.items() if name.startswith("v2:explosion:") and name.endswith((":top", ":mid"))},
                         {"fail"})
        self.assertEqual(checks["v1:stock_by_class"]["status"], "pass")
        self.assertRegex(text, r"next: hierarchies\.has_component: Cube has extra rows in explosion")

    def test_a_key_without_the_plant_is_found(self):
        self.replace_views(lambda text: text.replace("plant || '/' || ", ""))
        seen = self.run_stages("no_plant", "build")
        code, _text, checks = seen["build"]
        self.assertEqual((code, checks["node_key:item"]["status"], checks["node_key:item"]["detail"]["duplicate_keys"]), (1, "fail", 4))


if __name__ == "__main__":
    unittest.main()
