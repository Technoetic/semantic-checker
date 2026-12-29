"""The helpers of tests/pgfixture.py: time limits for a busy machine, symbolic links that this account may not create,
and names of databases and roles that belong to one test run.
"""

import ast
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import pgfixture

TESTS = Path(__file__).resolve().parent
OTHER_RUN = """
import sys
import pgfixture
fx = pgfixture.PgFixture("sxc_t_shared").setup()
print(fx.name, fx.owner, fx.check, flush=True)
sys.stdin.readline()
check = fx.check_conn()
print(check.run("SELECT count(*) > 0 FROM sxc_demo.part")[0][0], flush=True)
check.close()
if sys.argv[1] == "teardown":
    fx.teardown()
"""


class TimeLimitTest(unittest.TestCase):
    def scaled(self, text, *arguments):
        with mock.patch.dict(os.environ):
            os.environ.pop(pgfixture.TIME_SCALE_ENV, None)
            if text is not None:
                os.environ[pgfixture.TIME_SCALE_ENV] = text
            return pgfixture.limit(*arguments)

    def test_limits_grow_with_the_variable_and_keep_their_type(self):
        for text, value, expected in ((None, 5, 5), ("", 1200, 1200), ("1", .25, .25), ("4", 1200, 4800), ("2.5", 1000, 2500),
                                      ("10", .25, 2.5)):
            with self.subTest(text=text, value=value):
                scaled = self.scaled(text, value)
                self.assertEqual((scaled, type(scaled)), (expected, type(value)))
        self.assertEqual(self.scaled("10", 120000, 300000), 300000, "never above what the code under test accepts")

    def test_a_wrong_factor_is_refused_with_the_name_of_the_variable(self):
        for text in ("0", "0.5", "-1", "10.1", "nan", "inf", "fast"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "SXC_TEST_TIME_SCALE must be a number from 1 to 10"):
                self.scaled(text, 5)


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


class RunNameTest(unittest.TestCase):
    def test_a_name_gets_the_token_of_the_run_once(self):
        with mock.patch.object(pgfixture, "_names", set()) as names:
            name = pgfixture.run_name("sxc_t_names")
            self.assertRegex(name, r"^sxc_t_names_r[0-9a-f]{6}$")
            self.assertEqual(pgfixture.run_name(name), name)
            fx = pgfixture.PgFixture("sxc_t_names")
            self.assertEqual((fx.name, fx.owner, fx.check), (name, "xc_owner" + pgfixture.RUN, "xc_check" + pgfixture.RUN))
            self.assertEqual(names, {fx.name, fx.owner, fx.check}, "what the end of the run has to drop")
            with mock.patch.dict(os.environ, {pgfixture.ADMIN_ENV: "postgresql://postgres@127.0.0.1:5432/postgres"}):
                os.environ.pop(pgfixture.PASSWORD_ENV, None)
                for user, database, expected in ((fx.check, fx.name, f"{fx.check}@127.0.0.1:5432/{fx.name}"),
                                                 ("xc_check", "sxc_t_names", f"{fx.check}@127.0.0.1:5432/{fx.name}"),
                                                 ("postgres", "postgres", "postgres@127.0.0.1:5432/postgres")):
                    self.assertEqual(pgfixture.dsn_for(user, database), "postgresql://" + expected)

    def test_a_name_that_postgresql_would_change_is_refused(self):
        """PostgreSQL cuts a name after 63 bytes, and with it the token; capitals and signs need quotes."""
        with mock.patch.object(pgfixture, "_names", set()):
            self.assertEqual(len(pgfixture.run_name("s" * 55)), 63)
            for base in ("s" * 56, "Sxc_t", "sxc t", "sxc-t", 'sxc"t', "1sxc"):
                with self.subTest(base), self.assertRaisesRegex(ValueError, "use lower-case letters, digits and _, at most 55"):
                    pgfixture.run_name(base)

    def test_no_example_names_a_role(self):
        """A reader has the roles of docs/setup-roles.sql and a test run has its own: a role named here fails for both."""
        naming = re.compile(r"\b(?:GRANT|REVOKE|OWNER\s+TO|SET\s+ROLE|AUTHORIZATION)\b", re.IGNORECASE)
        named = [path.relative_to(TESTS.parent).as_posix() for folder in ("demo", "examples")
                 for path in sorted((TESTS.parent / folder).rglob("*.sql"))
                 if naming.search(re.sub(r"--.*", "", path.read_text(encoding="utf-8")))]
        self.assertEqual(named, [])


@unittest.skipUnless(pgfixture.available(), "SXC_TEST_ADMIN_DSN is not set")
class RunNamePgTest(unittest.TestCase):
    def existing(self, names) -> set:
        admin = pgfixture._admin()
        try:
            return {row[0] for row in admin.run("SELECT datname FROM pg_database WHERE datname = ANY(:n) UNION ALL "
                                                "SELECT rolname FROM pg_roles WHERE rolname = ANY(:n)", n=sorted(names))}
        finally:
            admin.close()

    def test_two_runs_use_one_server_and_leave_nothing_on_it(self):
        """Both have a fixture of the same name; one ends in the middle of the other, the other without its teardown."""
        runs = [subprocess.Popen([sys.executable, "-c", OTHER_RUN, end], cwd=TESTS, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
                for end in ("teardown", "exit")]
        guard = threading.Timer(pgfixture.limit(300), lambda: [run.kill() for run in runs])
        guard.start()
        try:
            names = {name for run in runs for name in run.stdout.readline().split()}
            self.assertEqual(len(names), 6, names)
            self.assertEqual(self.existing(names), names)
            for run in runs:
                self.assertEqual((run.communicate("\n")[0], run.returncode), ("True\n", 0))
        finally:
            guard.cancel()
            for run in runs:
                run.kill()
                run.communicate()
        self.assertEqual(self.existing(names), set())

    def test_a_role_stays_until_the_last_fixture_that_needs_it(self):
        self.enterContext(mock.patch.dict(os.environ))
        first, second = (pgfixture.PgFixture(f"sxc_t_names_{n}", owner="sxc_t_names_owner", check="sxc_t_names_check")
                         for n in "ab")
        for fx in (first, second):
            self.addCleanup(fx.teardown)
            fx.setup()
        names = {first.name, second.name, first.owner, first.check}
        first.teardown()
        self.assertEqual(self.existing(names), {second.name, second.owner, second.check})
        check = second.check_conn()
        try:
            self.assertTrue(check.run("SELECT count(*) > 0 FROM sxc_demo.part")[0][0])
        finally:
            check.close()
        second.teardown()
        self.assertEqual(self.existing(names), set())


if __name__ == "__main__":
    unittest.main()
