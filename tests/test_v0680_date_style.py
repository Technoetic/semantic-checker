"""v0.68.0: a database that shows dates in another style than ISO stops stage cube when a compared value is a date.

With DateStyle = German, PostgreSQL sends 09.03.2026 for March 9. pg8000 and Cube read September 3, and other days as no date,
so verify failed on correct data and blamed the measure or the gold SQL.
"""

import os
import unittest
import urllib.parse

import pgfixture
from semantic_crosscheck import config, cube_gen, stage_cube
from semantic_crosscheck.result import EXIT_ENV, StageError
from test_mutate import CatalogConn

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")
LAST_DUE = '[measures.last_due]\nentity = "sales_order"\ncolumn = "due_date"\nagg = "max"\nby = "part_id"\nnode = "part"\n\n[ontology]\n'
WITH_DATE = DEMO.replace("[ontology]\n", LAST_DUE)      # the demo compares no dates: q05 only filters by them
IN_GOLD = (WITH_DATE.replace('measures = ["m_on_hand.value", ', 'measures = ["m_on_hand.value", "m_last_due.value", ')
           .replace('on_hand = "m_on_hand.value"\n', 'on_hand = "m_on_hand.value"\nlast_due = "m_last_due.value"\n'))


def load(text: str):
    return config.loads(text.encode("utf-8"), pgfixture.DEMO_CONFIG)


class DateStyleTest(unittest.TestCase):
    def refusal(self, text: str, style: str) -> str:
        cfg = load(text)
        try:
            stage_cube.check_date_style(cfg, cube_gen.generate(cfg, CatalogConn())[0], style)
        except StageError as e:
            self.assertEqual(e.exit_code, EXIT_ENV)
            return str(e)
        return ""

    def test_every_style_but_iso_is_refused_when_a_date_is_compared(self):
        for style, iso in (("German, DMY", "ISO, DMY"), ("SQL, MDY", "ISO, MDY"), ("Postgres, YMD", "ISO, YMD")):
            with self.subTest(style):
                text = self.refusal(WITH_DATE, style)
                self.assertEqual(text, f"SXC_PG_DSN: PostgreSQL shows dates in this session in the style {style}. This tool and Cube read only "
                                       "ISO, so m_last_due.value (a check of verify) would hold other days. Run ALTER ROLE ... SET DateStyle = "
                                       f"'{iso}' for this role, or add options=-c%20DateStyle%3D{iso.replace(', ', '%2C')} to the parameters "
                                       "of the DSN")
        self.assertIn("so m_last_due.value (gold[2] q03_stock) would hold other days", self.refusal(IN_GOLD, "German, DMY"))

    def test_iso_and_a_configuration_without_dates_go_on(self):
        for style in ("ISO, DMY", "ISO, MDY", "ISO, YMD"):
            with self.subTest(style):
                self.assertEqual(self.refusal(IN_GOLD, style), "")
        self.assertEqual(self.refusal(DEMO, "German, DMY"), "")


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class DateStyleOfTheDatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_datestyle")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def set_style(self, style: str) -> None:
        admin = pgfixture._admin()
        try:
            admin.run(f"ALTER DATABASE \"{self.fx.name}\" SET DateStyle = '{style}'")
        finally:
            admin.close()

    def test_the_style_of_the_session_decides_and_the_remedy_works(self):
        cfg, plain = load(WITH_DATE), os.environ["SXC_PG_DSN"]
        self.addCleanup(os.environ.__setitem__, "SXC_PG_DSN", plain)
        self.set_style("ISO, DMY")
        model, _notes = stage_cube.generate(cfg)
        self.set_style("German, DMY")
        with self.assertRaises(StageError) as caught:
            stage_cube.generate(cfg)
        self.assertEqual(caught.exception.exit_code, EXIT_ENV)
        option = str(caught.exception).partition("add ")[2].partition(" to the parameters")[0]
        self.assertEqual(urllib.parse.unquote(option), "options=-c DateStyle=ISO,DMY")
        os.environ["SXC_PG_DSN"] = f"{plain}?{option}"
        self.assertEqual(stage_cube.generate(cfg)[0], model)
        os.environ["SXC_PG_DSN"] = plain
        self.assertTrue(stage_cube.generate(load(DEMO))[0]["cubes"])


if __name__ == "__main__":
    unittest.main()
