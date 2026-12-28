"""v0.67.0 against PostgreSQL 17: a mistake is named at the entry of crosscheck.toml where it stands.

Skipped unless SXC_TEST_ADMIN_DSN is set. The database, the roles and the build helper are those of the base class of
test_v0670_protect_pg. The same rules without a database are in test_v0670_messages.py.
"""

import unittest

import test_v0670_protect_pg as protect
from semantic_crosscheck.result import EXIT_FAIL, EXIT_PASS

DatabaseCase = protect.CleanTest.__bases__[0]     # that module removes the name of its base class, which has no tests


class TypeNameTest(DatabaseCase):
    """A type in the output schema that has the name of a table or view of build."""

    database = "types"

    def test_an_enum_and_a_domain_are_named_and_stay(self):
        for statement, check_id, name in (
                ("CREATE TYPE sxc_out.has_component_closure AS ENUM ('a')", "closure:has_component", "has_component_closure"),
                ("CREATE DOMAIN sxc_out.v_shape_qty_positive AS int", "shape:qty_positive", "v_shape_qty_positive")):
            with self.subTest(name):
                self.setUp()
                self.as_check(statement)
                code, console, result = self.build()
                self.assertEqual((code, protect.check_of(result, check_id)["detail"]["sqlstate"]), (EXIT_FAIL, "42710"), console)
                self.assertIn(f"a type named {name}", result["next_safe_action"])
                self.assertIn("drop or rename that type, then rerun build", result["next_safe_action"])
                self.assertEqual(self.scalar(f"SELECT count(*) FROM pg_type WHERE typname = '{name}' AND typrelid = 0"), 1)

    def test_the_row_types_of_the_tools_own_tables_are_no_obstacle(self):
        for _run in range(2):
            code, console, _result = self.build()
            self.assertEqual(code, EXIT_PASS, console)


del DatabaseCase

if __name__ == "__main__":
    unittest.main()
