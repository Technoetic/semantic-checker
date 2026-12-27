"""The helpers of tests/pgfixture.py: symbolic links that this account may not create.

No database: PgFixture itself is exercised by every test that uses it.
"""

import ast
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture

TESTS = Path(__file__).resolve().parent


class SymlinkTest(unittest.TestCase):
    def test_a_refused_link_skips_the_test(self):
        for refusal in (OSError(22, "a required privilege is not held", "link", 1314), PermissionError("not permitted"),
                        NotImplementedError("no links on this platform")):
            with self.subTest(type(refusal).__name__), mock.patch.object(os, "symlink", side_effect=refusal):
                with self.assertRaisesRegex(unittest.SkipTest, "symbolic links cannot be created here"):
                    pgfixture.symlink("target", "link")

    def test_a_mistake_in_the_test_stays_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            taken = Path(folder) / "taken"
            taken.write_text("x", encoding="utf-8")
            for mistake in (FileExistsError(), FileNotFoundError(), NotADirectoryError()):
                with self.subTest(type(mistake).__name__), mock.patch.object(os, "symlink", side_effect=mistake), \
                        self.assertRaises(type(mistake)):
                    pgfixture.symlink(folder, taken)

    def test_the_link_is_made_where_it_is_allowed(self):
        with tempfile.TemporaryDirectory() as folder:
            target, link = Path(folder) / "target", Path(folder) / "link"
            target.mkdir()
            pgfixture.symlink(target, link, target_is_directory=True)
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), target.resolve())

    def test_no_test_creates_a_link_without_a_way_out(self):
        """Every other link in the tests stands in a `try` that catches OSError."""
        unguarded = []
        for path in sorted(TESTS.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            guarded = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Try) and any(
                        handler.type is None or "OSError" in ast.unparse(handler.type) for handler in node.handlers):
                    guarded.update(id(inner) for statement in node.body for inner in ast.walk(statement))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and ast.unparse(node.func).endswith((".symlink_to", "os.symlink"))
                        and id(node) not in guarded):
                    unguarded.append(f"{path.name}:{node.lineno}")
        self.assertEqual(unguarded, [], "use pgfixture.symlink(target, link)")


if __name__ == "__main__":
    unittest.main()
