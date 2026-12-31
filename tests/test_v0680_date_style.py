"""v0.68.0: a database that shows dates in another style than ISO stops stage cube when a compared value is a date, and
check-model when it compares gold SQL.

With DateStyle = German, PostgreSQL sends 09.03.2026 for March 9. pg8000 and Cube read September 3, and other days as no date,
so verify failed on correct data and blamed the measure or the gold SQL. check-model also refuses extra_float_digits below 1.
"""

import os
import types
import unittest
import urllib.parse

import pgfixture
from semantic_crosscheck import config, cube_gen, db, stage_check_model, stage_cube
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


class SessionOfCheckModelTest(unittest.TestCase):
    def test_only_texts_that_hold_the_whole_value_are_compared(self):
        for style in ("ISO, DMY", "ISO, MDY", "ISO, YMD"):
            for digits in ("1", "2", "3"):
                with self.subTest(style=style, digits=digits):
                    stage_check_model.check_session("SXC_PG_DSN", style, digits)
        both = ("DateStyle = SQL, MDY and extra_float_digits = -15, so dates are read as other days and floating-point numbers lose their last "
                "digits here. Run ALTER ROLE ... SET DateStyle = 'ISO, MDY' and ALTER ROLE ... SET extra_float_digits = '1' for this role, or "
                "add options=-c%20DateStyle%3DISO%2CMDY%20-c%20extra_float_digits%3D1 to")
        for style, digits, expected in (
                ("German, DMY", "1", "DateStyle = German, DMY, so dates are read as other days here. Run ALTER ROLE ... SET DateStyle = 'ISO, DMY' "
                                     "for this role, or add options=-c%20DateStyle%3DISO%2CDMY to"),
                ("ISO, MDY", "0", "extra_float_digits = 0, so floating-point numbers lose their last digits here. Run ALTER ROLE ... SET "
                                  "extra_float_digits = '1' for this role, or add options=-c%20extra_float_digits%3D1 to"),
                ("SQL, MDY", "-15", both)):
            with self.subTest(style=style, digits=digits), self.assertRaises(StageError) as caught:
                stage_check_model.check_session("SXC_PG_DSN", style, digits)
            self.assertEqual(str(caught.exception), f"SXC_PG_DSN: this session has {expected} the parameters of the DSN")
            self.assertEqual(caught.exception.exit_code, EXIT_ENV)


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class DateStyleOfTheDatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_datestyle")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def set_style(self, style: str, digits: int = 1) -> None:
        admin = pgfixture._admin()
        try:
            admin.run(f"ALTER DATABASE \"{self.fx.name}\" SET DateStyle = '{style}'")
            admin.run(f"ALTER DATABASE \"{self.fx.name}\" SET extra_float_digits = {digits}")
        finally:
            admin.close()

    def check_model(self, dsn: str, structure_only: bool = False) -> str:
        """What check-model says about the session, before it starts Cube."""
        os.environ["SXC_PG_DSN"] = dsn
        cfg = types.SimpleNamespace(dsn_env="SXC_PG_DSN", timezone="UTC", label="cube-check.toml")
        run = types.SimpleNamespace(conn=db.connect("SXC_PG_DSN", require_pg17=False), cfg=cfg, structure_only=structure_only)
        try:
            stage_check_model.Run._check_server(run)
        except StageError as e:
            return str(e)
        finally:
            run.conn.close()
        return ""

    def test_the_settings_of_the_database_and_the_remedy_for_check_model(self):
        plain = os.environ["SXC_PG_DSN"]
        self.addCleanup(self.set_style, "ISO, MDY")
        self.addCleanup(os.environ.__setitem__, "SXC_PG_DSN", plain)
        for style, digits in (("German, DMY", 1), ("ISO, DMY", 0), ("Postgres, YMD", -1)):
            with self.subTest(style=style, digits=digits):
                self.set_style(style, digits)
                option = self.check_model(plain).partition("add ")[2].partition(" to the parameters")[0]
                self.assertTrue(option.startswith("options="), option)
                self.assertEqual(self.check_model(f"{plain}?{option}"), "")
                self.assertEqual(self.check_model(plain, structure_only=True), "")
        self.set_style("ISO, DMY", 3)
        self.assertEqual(self.check_model(plain), "")

    def test_database_role_setting_and_existing_options_remedies_reconnect(self):
        plain = os.environ["SXC_PG_DSN"]
        self.addCleanup(os.environ.__setitem__, "SXC_PG_DSN", plain)
        admin = pgfixture._admin()
        role = f'ALTER ROLE "{self.fx.check}" IN DATABASE "{self.fx.name}"'
        try:
            admin.run(f"{role} SET extra_float_digits = 0")
            text = self.check_model(plain)
            self.assertIn("ALTER ROLE ... IN DATABASE ... SET extra_float_digits = '1'", text)
            admin.run(f"{role} SET extra_float_digits = '1'")
            self.assertEqual(self.check_model(plain), "")
            existing = f"{plain}?options=-c%20extra_float_digits%3D0"
            text = self.check_model(existing)
            self.assertNotIn("ALTER ROLE", text)
            self.assertIn("existing options", text)
            self.assertEqual(self.check_model(existing + "%20-c%20extra_float_digits%3D1"), "")
        finally:
            admin.run(f"{role} RESET extra_float_digits")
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
