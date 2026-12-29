"""Lookups on the shop of lookupworld.py with PostgreSQL 17 and the pinned Cube.

  WorldTest     the gold SQL that was written by hand returns the numbers that Python computes from the rows (no Cube, no
                generated SQL: the two sides of the expectations agree with each other)

Skipped unless SXC_TEST_ADMIN_DSN names a superuser connection; the classes that serve a model also need the Cube adapter
(SXC_CUBE_HOME) with node on PATH. test_v0680_lookup.py holds what can be tested without a server.
"""

import unittest
from datetime import date
from decimal import Decimal

import lookupworld as world
import pgfixture


def plain(value):
    """A cell of either side: numbers as Decimal without trailing zeros."""
    return Decimal(value).normalize() + 0 if isinstance(value, (int, Decimal)) else value


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class WorldTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.fx = world.Shop("sxc_t_lookup_world")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def test_the_gold_sql_returns_the_numbers_of_python(self):
        admin = pgfixture._admin(self.fx.name)
        self.addCleanup(admin.close)
        for name, gold in world.GOLD.items():
            for params in gold.get("param_sets", [{}]):
                with self.subTest(name, **params):
                    rows = admin.run(world.SQL[name], **params)
                    width = len(gold["key"])
                    got = {tuple(row[:width]): tuple(map(plain, row[width:])) for row in rows}
                    self.assertEqual(len(got), len(rows))
                    self.assertEqual(got, {key: tuple(map(plain, values)) for key, values in world.expected(name, params).items()})

    def test_the_rows_hold_what_the_tests_are_about(self):
        """Every case of the specification is in the data: otherwise a test over it shows nothing."""
        orders = {o[0]: o for o in world.ORDERS}
        customers = {c[0] for c in world.CUSTOMER}
        self.assertIsNone(orders[7][1])
        self.assertNotIn(orders[8][1], customers)
        self.assertGreater(sum(o[1] != o[2] for o in world.ORDERS), 40)
        self.assertEqual({e[3] for e in world.ENTRY}, {None, "MIN", "HOUR", "DAY"})
        self.assertGreater(sum(e[3] is None and e[4] is not None and e[1] is not None for e in world.ENTRY), 0)
        self.assertTrue(any(e[3] == "MIN" and e[4] == 90 for e in world.ENTRY))          # 90 * 1 / 60 = 1.5
        self.assertGreater(world.ENTRY[88][4] * 1440, 2 ** 31)
        self.assertIn(date(2025, 12, 25), [c[3] for c in world.CUSTOMER])                # the bounds of late_orders
        self.assertIn(date(2026, 3, 20), [c[3] for c in world.CUSTOMER])
