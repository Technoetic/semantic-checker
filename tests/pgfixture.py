"""Integration-test fixture: a throw-away database with the loader and check roles and the demo data.

Enabled only when SXC_TEST_ADMIN_DSN names a superuser connection (for example
postgresql://postgres@127.0.0.1:5432/postgres). SXC_TEST_ROLE_PASSWORD, when set, becomes the password of the
two test roles (needed where the server requires password authentication, such as a CI service container).

Databases and roles belong to the whole server, so their names end in a token of this test run (RUN): two runs can use
one server at the same time. In SQL take the names from the fixture (fx.name, fx.owner, fx.check) or from run_name(),
never write one out. What a run created is dropped when it ends.
"""

import atexit
import os
import re
import secrets
import sys
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "semantic-crosscheck" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from semantic_crosscheck import db, demo, shapes  # noqa: E402

ADMIN_ENV = "SXC_TEST_ADMIN_DSN"
PASSWORD_ENV = "SXC_TEST_ROLE_PASSWORD"
TIME_SCALE_ENV = "SXC_TEST_TIME_SCALE"
DEMO_CONFIG = ROOT / "demo" / "crosscheck.toml"
RUN = "_r" + secrets.token_hex(3)
_names = set()          # every database and role name of this run


def limit(value, most=None):
    """A time limit of a test, in seconds or milliseconds, multiplied by SXC_TEST_TIME_SCALE for a slow or busy machine.

    `most` is the largest value that the code under test accepts. Choose a limit that is only a guard against a hang
    generously, because it costs no time. The factor ends at 10: processes that a test expects to be stopped live for
    600 seconds, so that no limit can wait until they end by themselves."""
    try:
        scale = float(os.environ.get(TIME_SCALE_ENV) or 1)
    except ValueError:
        scale = 0.0
    if not 1 <= scale <= 10:
        raise ValueError(f"{TIME_SCALE_ENV} must be a number from 1 to 10.")
    scaled = type(value)(value * scale)
    return scaled if most is None else min(scaled, most)


def symlink(target, link, target_is_directory: bool = False) -> None:
    """Create a symbolic link, or skip the test where this account may not create one."""
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (FileExistsError, FileNotFoundError, NotADirectoryError):
        raise                                  # a mistake in the test, not a missing right
    except (OSError, NotImplementedError):
        raise unittest.SkipTest("symbolic links cannot be created here; on Windows, Developer Mode or an "
                                "elevated shell allows them") from None


def available() -> bool:
    return bool(os.environ.get(ADMIN_ENV))


def _on_server(name: str) -> str:
    """The name on the server when a test passes the short name that it gave to PgFixture or run_name()."""
    return name + RUN if name + RUN in _names else name


def dsn_for(user: str, database: str) -> str:
    user, database = _on_server(user), _on_server(database)
    base = urllib.parse.urlparse(os.environ[ADMIN_ENV])
    pw = os.environ.get(PASSWORD_ENV)
    auth = urllib.parse.quote(user) + (":" + urllib.parse.quote(pw, safe="") if pw else "")
    host = base.hostname or "127.0.0.1"
    port = f":{base.port}" if base.port else ""
    return f"postgresql://{auth}@{host}{port}/{database}"


def _admin(database: str | None = None):
    env = "SXC_TEST__ADMIN_TMP"
    base = os.environ[ADMIN_ENV]
    if database:
        u = urllib.parse.urlparse(base)
        base = urllib.parse.urlunparse(u._replace(path="/" + _on_server(database)))
    os.environ[env] = base
    try:
        return db.connect(env, require_pg17=False)
    finally:
        del os.environ[env]


def run_name(base: str) -> str:
    """The name of a database or role in this run: `base` and the token of the run (unchanged when it has it already)."""
    name = base if base.endswith(RUN) else base + RUN
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        raise ValueError(f"{base}: use lower-case letters, digits and _, at most {63 - len(RUN)} characters.")
    _names.add(name)
    return name


def _drop(databases, roles) -> list[str]:
    """Drop the databases, then the roles. Returns the roles that a database still needs, for a later call."""
    kept = []
    a = _admin()
    try:
        for name in databases:
            a.run(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        for name in roles:
            try:
                a.run(f'DROP ROLE IF EXISTS "{name}"')
            except Exception as exc:
                if shapes.sqlstate(exc) != "2BP01":      # dependent objects still exist
                    raise
                kept.append(name)
    finally:
        a.close()
    return kept


@atexit.register
def _drop_the_rest() -> None:
    """A test class whose setUpClass failed never reaches its teardown, and several fixtures share one role."""
    if not (_names and available()):
        return
    try:
        kept = _drop(sorted(_names), sorted(_names))
    except Exception as exc:
        kept = [f"{type(exc).__name__}; look for names that end in {RUN}"]
    if kept:
        print("pgfixture: left on the test server: " + ", ".join(kept), file=sys.stderr)


def _load_demo(conn, data):
    """Only the test fixture runs on 13–16. Keep the demo loader and its PostgreSQL 17 contract unchanged."""
    if db.server_version_num(conn) >= 170000:
        return demo.load(conn, data)

    def copy_without_on_error(sql, **kwargs):
        if sql.startswith(f"COPY {demo.SCHEMA}.sales_order "):
            sql = sql.replace(", ON_ERROR ignore", "")
        return conn.run(sql, **kwargs)

    loaded = demo.load(SimpleNamespace(run=copy_without_on_error), {**data, "malformed": []})
    loaded["sales_order_skipped"] += len(data["malformed"])
    return loaded


class PgFixture:
    """setup() creates database `name`, roles xc_owner/xc_check, schemas sxc_demo (owner) and sxc_out (check),
    loads the demo variant as the loader role and points SXC_PG_DSN / SXC_PG_OWNER_DSN at the new database.
    The attributes name, owner and check hold the names on the server (see run_name)."""

    def __init__(self, name: str, variant: str = "clean", owner: str = "xc_owner", check: str = "xc_check"):
        self.name, self.owner, self.check = run_name(name), run_name(owner), run_name(check)
        self.variant = variant
        self.loaded = None
        self.data = None

    def setup(self) -> "PgFixture":
        pw = os.environ.get(PASSWORD_ENV)
        a = _admin()
        try:
            for role in (self.owner, self.check):
                if not a.run("SELECT 1 FROM pg_roles WHERE rolname = :r", r=role):
                    a.run(f'CREATE ROLE "{role}" LOGIN')
                if pw:
                    a.run(f"ALTER ROLE \"{role}\" PASSWORD '{pw.replace(chr(39), chr(39) * 2)}'")
            a.run(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)')
            a.run(f'CREATE DATABASE "{self.name}"')
        finally:
            a.close()
        a = _admin(self.name)
        try:
            a.run(f'REVOKE CREATE ON SCHEMA public FROM PUBLIC')
            a.run(f'CREATE SCHEMA sxc_demo AUTHORIZATION "{self.owner}"')
            a.run(f'CREATE SCHEMA sxc_out AUTHORIZATION "{self.check}"')
            a.run(f'GRANT USAGE ON SCHEMA sxc_demo TO "{self.check}"')
            a.run(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.owner}" IN SCHEMA sxc_demo GRANT SELECT ON TABLES TO "{self.check}"')
        finally:
            a.close()
        os.environ["SXC_PG_OWNER_DSN"] = dsn_for(self.owner, self.name)
        os.environ["SXC_PG_DSN"] = dsn_for(self.check, self.name)
        self.data = demo.build(dirty=(self.variant == "dirty"))
        c = db.connect("SXC_PG_OWNER_DSN", require_pg17=False)
        try:
            with db.write_tx(c):
                self.loaded = _load_demo(c, self.data)
        finally:
            c.close()
        return self

    def check_conn(self):
        return db.connect("SXC_PG_DSN", require_pg17=False)

    def teardown(self):
        _drop([self.name], [self.owner, self.check])
