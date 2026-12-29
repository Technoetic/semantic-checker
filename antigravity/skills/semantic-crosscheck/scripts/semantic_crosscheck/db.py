"""PostgreSQL access through pg8000 (pure Python). DSNs come only from environment variables.

DSN format: postgresql://user[:password]@host[:port]/database[?name=value&...]
(the password may also come from PGPASSWORD; reserved characters in the user name, password or database must be
percent-encoded). A malformed DSN is an environment error that names the variable, never the DSN: an unencoded '/',
'#' or '?' in a password makes the URL parser read part of the password as the port or the database, so the parser's
own error and even a "redacted" DSN could quote it. Such DSNs are refused before anything prints them.

sslmode follows libpq as far as pg8000 allows: disable (no TLS), allow, prefer or absent (TLS when the server offers
it, unverified: pg8000's default), require (TLS, unverified), verify-ca (TLS, certificate checked against sslrootcert
or the system store) and verify-full (verify-ca plus the host name). Client certificates and revocation lists are not
supported and are refused rather than silently ignored.

HONOURED parameters work as in libpq, WITHOUT_EFFECT ones only tune the connection and are accepted (config.md lists
them), and every other name is refused, whether libpq knows it (REFUSED says what to do instead) or not.
"""

import os
import re
import socket
import ssl
import urllib.parse
from contextlib import contextmanager, suppress
from pathlib import Path

from .result import EXIT_ENV, StageError

SSLMODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
HONOURED = ("sslmode", "sslrootcert", "application_name", "connect_timeout", "options")
# libpq names that tune the TCP connection, or belong to GSSAPI, which pg8000 does not have: they change no answer. The
# client encoding is always UTF-8, and the tool sets an application name of its own.
WITHOUT_EFFECT = ("client_encoding", "fallback_application_name", "gssdelegation", "gsslib", "keepalives",
                  "keepalives_count", "keepalives_idle", "keepalives_interval", "krbsrvname", "load_balance_hosts",
                  "sslcompression", "tcp_user_timeout")
UNSUPPORTED_SSL = ("sslcert", "sslkey", "sslpassword", "sslcrl", "sslcrldir", "sslcertmode")
UNSUPPORTED_LIBPQ_SECURITY = ("channel_binding", "sslnegotiation", "target_session_attrs", "gssencmode", "require_auth")
UNSUPPORTED_PROTOCOL = ("max_protocol_version", "min_protocol_version", "requirepeer", "ssl_max_protocol_version",
                        "ssl_min_protocol_version", "sslsni")
# (names, what the message says about them); the names that hold a secret come first
REFUSED = (
    (("password", "user", "host", "hostaddr", "port", "dbname"),
     "is not read; write it into the URL itself, postgresql://user[:password]@host[:port]/database (the password may "
     "also come from PGPASSWORD)"),
    (("oauth_client_secret", "scram_client_key", "scram_server_key", "oauth_client_id", "oauth_issuer", "oauth_scope",
      "passfile", "service", "servicefile"),
     "is not supported; write user, host, port and database into the URL and the password into PGPASSWORD"),
    (UNSUPPORTED_SSL, "is not supported, because client certificates and revocation lists are not implemented"),
    (UNSUPPORTED_LIBPQ_SECURITY + UNSUPPORTED_PROTOCOL,
     "is not supported; this tool cannot enforce it, so remove it only if the connection may do without it"),
    (("ssl", "requiressl"), "is not supported; use sslmode=require, or verify-full to check the certificate as well"),
    (("replication",), "is not supported; this tool needs an ordinary connection"),
    (("sslkeylogfile",), "is not supported; no file with the keys of the connection is written"),
)
UNSUPPORTED_PG_ENV = {
    "PGSSLCERT": "sslcert",
    "PGSSLKEY": "sslkey",
    "PGSSLCRL": "sslcrl",
    "PGSSLCRLDIR": "sslcrldir",
    "PGSSLCERTMODE": "sslcertmode",
    "PGCHANNELBINDING": "channel_binding",
    "PGSSLNEGOTIATION": "sslnegotiation",
    "PGTARGETSESSIONATTRS": "target_session_attrs",
    "PGSSLMINPROTOCOLVERSION": "ssl_min_protocol_version",
    "PGSSLMAXPROTOCOLVERSION": "ssl_max_protocol_version",
    "PGGSSENCMODE": "gssencmode",
    "PGREQUIREAUTH": "require_auth",
}
CONNECT_TIMEOUT_S = 30       # for the connection attempt (connect_timeout changes it) and beyond every statement timeout
APPLICATION_NAME = "semantic-crosscheck"
MIN_SERVER_VERSION = 170000   # MERGE ... RETURNING merge_action(), WHEN NOT MATCHED BY SOURCE, COPY ON_ERROR
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})|%00")
_PLAIN_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_NOT_IN_A_HOST = re.compile(r"[^\w.\x80-\U0010ffff-]")      # an ASCII character that no host name has
_MALFORMED = ("holds a malformed DSN: use postgresql://user[:password]@host[:port]/database and percent-encode "
              "reserved characters (such as / # ? @ : %) in the user name and password")


class DsnError(ValueError):
    """Why a DSN was refused, as a short reason, and the name of the parameter it is about; no other part of the DSN."""

    def __init__(self, reason: str, parameter: str = ""):
        super().__init__(reason)
        self.parameter = parameter


class NoPassword(Exception):
    """The server asks for a password and neither the DSN nor PGPASSWORD has one."""


LOST: list[str] = []         # the variables whose connection ended while a stage used it: stops.run() empties and reads it
_CALLS = ("run", "prepare_statement", "execute_named", "close_prepared_statement", "close")   # those that reach the server


def _ended(e: Exception) -> bool:
    """Whether the server or the network ended the connection. pg8000 calls that "network error", or lets the OSError of
    the socket through; its other errors without a SQLSTATE are about the call."""
    return isinstance(e, OSError) or (type(e).__name__ == "InterfaceError" and e.args == ("network error",))


def _watch(conn, env_name: str) -> None:
    """Note in LOST that this connection ended. The error goes on as it is, with the variable on it, and a stage may catch
    it. Where only closing fails, the stage has had all its answers: that is no entry in LOST."""
    def watched(name, call):
        def noted(*args, **kwargs):
            try:
                return call(*args, **kwargs)
            except Exception as e:
                if _ended(e):
                    setattr(e, "connection_of", env_name)
                    if name != "close":
                        LOST.append(env_name)
                raise
        return noted

    for name in _CALLS:
        if hasattr(conn, name):
            setattr(conn, name, watched(name, getattr(conn, name)))


def _decode(part: str | None) -> str | None:
    if part is None:
        return None
    if _BAD_PERCENT.search(part):
        raise ValueError("bad percent-encoding")
    return urllib.parse.unquote(part, errors="strict")


def _params(query: str) -> list[tuple[str, str]]:
    """Ordered (key, value) pairs with percent-decoding only ('+' stays '+', as in libpq)."""
    out: list[tuple[str, str]] = []
    for item in query.split("&") if query else ():
        key, eq, value = item.partition("=")
        if not eq or not key:
            raise ValueError("bad parameter")
        decoded_key = _decode(key)
        decoded_value = _decode(value)
        if decoded_key is None or decoded_value is None:
            raise ValueError("bad parameter")
        out.append((decoded_key, decoded_value))
    return out


def _scheme_ok(dsn: str) -> bool:
    return dsn.lower().startswith(("postgresql://", "postgres://"))


def _split(dsn: str) -> dict | None:
    """The parts of a structurally sound DSN, or None. An '@' after the host part or any '#' means the parser cut a
    password short (the rest of it would be read as the port, database or parameters), so those are refused too. So is a
    host that no host can be: with an encoded '@' (user%3Apassword%40host) the password is a part of it, and looking it
    up would send it to the name servers. Only an IPv6 address, which stood in brackets, has a colon there."""
    if not _scheme_ok(dsn):
        return None
    try:
        u = urllib.parse.urlsplit(dsn)
        port, host = u.port, u.hostname
        if "#" in dsn or "@" in u.path or "@" in u.query or port == 0:
            return None
        if host and ":" not in host and _NOT_IN_A_HOST.search(host):
            return None
        return {"scheme": u.scheme, "path": u.path[:1], "user": _decode(u.username), "password": _decode(u.password),
                "host": host, "port": port, "database": _decode(u.path[1:]), "params": _params(u.query)}
    except ValueError:                                     # bad port or brackets, bad percent-encoding
        return None


def _refuse_parameters(names: set, env_name: str) -> None:
    """StageError(exit 3) for the first name that is not honoured or accepted. A name that libpq knows comes before an
    unknown one: in ?password=a&b=c the name b is a part of the password that somebody forgot to encode."""
    for refused, why in REFUSED:
        for name in refused:
            if name in names:
                raise StageError(f"{env_name}: DSN parameter {name} {why}", EXIT_ENV) from DsnError("unsupported_parameter", name)
    unknown = sorted(names - set(HONOURED) - set(WITHOUT_EFFECT))
    if unknown and all(_PLAIN_NAME.fullmatch(name) for name in unknown):
        raise StageError(f"{env_name}: unknown DSN parameter {unknown[0]}; correct or remove it ({', '.join(HONOURED)} have "
                         "an effect here)", EXIT_ENV) from DsnError("unknown_parameter", unknown[0])
    if unknown:
        raise StageError(f"{env_name}: a DSN parameter has a name that is no plain word; percent-encode & and = inside a "
                         "value", EXIT_ENV) from DsnError("unknown_parameter")


def _seconds(value: str, env_name: str) -> int | None:
    """connect_timeout as libpq reads it: whole seconds, no limit (None) for 0 or less; the default without a value."""
    if not value:
        return CONNECT_TIMEOUT_S
    if not re.fullmatch(r"[+-]?[0-9]{1,6}", value):
        raise StageError(f"{env_name}: connect_timeout must be a whole number of seconds",
                         EXIT_ENV) from DsnError("connect_timeout", "connect_timeout")
    return int(value) if int(value) > 0 else None


def parse_dsn(dsn: str, env_name: str) -> dict:
    """user, password, host, port, database and the HONOURED parameters of the DSN held by env_name. StageError(exit 3)
    names env_name and the problem, never the DSN or its password."""
    if not _scheme_ok(dsn):
        raise StageError(f"{env_name}: the DSN must start with postgresql:// or postgres://", EXIT_ENV) from DsnError("scheme")
    parts = _split(dsn)
    if parts is None:
        raise StageError(f"{env_name} {_MALFORMED}", EXIT_ENV) from DsnError("malformed")
    seen: dict[str, list[str]] = {}
    for key, value in parts["params"]:
        seen.setdefault(key.lower(), []).append(value)
    _refuse_parameters(set(seen), env_name)
    for pg_var in sorted(UNSUPPORTED_PG_ENV):
        if os.environ.get(pg_var):
            raise StageError(f"{env_name}: environment variable {pg_var} is not supported "
                             f"({UNSUPPORTED_PG_ENV[pg_var]} is not implemented)", EXIT_ENV) from DsnError("unsupported_parameter", pg_var)
    for name in HONOURED:
        if len(seen.get(name, ())) > 1:
            raise StageError(f"{env_name}: duplicate DSN parameter {name} is not allowed", EXIT_ENV) from DsnError("duplicate_parameter", name)
    given = {name: seen[name][0] if name in seen else "" for name in HONOURED}
    sslmode = given["sslmode"] or os.environ.get("PGSSLMODE", "")
    if sslmode and sslmode not in SSLMODES:
        raise StageError(f"{env_name}: sslmode must be one of {', '.join(SSLMODES)}", EXIT_ENV) from DsnError("sslmode", "sslmode")
    rootcert = given["sslrootcert"] or os.environ.get("PGSSLROOTCERT", "")
    if rootcert and rootcert != "system":
        rootcert = str(Path(rootcert).expanduser().resolve())     # the Cube child runs from another directory
    return {"user": parts["user"] or "", "password": parts["password"] or os.environ.get("PGPASSWORD"),
            "host": parts["host"] or "127.0.0.1", "port": parts["port"] or 5432,
            "database": parts["database"] or "postgres", "sslmode": sslmode, "sslrootcert": rootcert,
            "application_name": given["application_name"], "options": given["options"],
            "connect_timeout": _seconds(given["connect_timeout"], env_name)}


def dsn_from_env(env_name: str, purpose: str = "PostgreSQL DSN") -> dict:
    """parse_dsn() of the variable env_name; StageError(exit 3) when it is unset or malformed."""
    dsn = os.environ.get(env_name)
    if not dsn:
        raise StageError(f"environment variable {env_name} is not set ({purpose})", EXIT_ENV)
    return parse_dsn(dsn, env_name)


def ssl_context(sslmode: str, rootcert: str, env_name: str):
    """pg8000's ssl_context for an sslmode: False (no TLS), None (TLS if offered, unverified), True (TLS required,
    unverified) or a verifying ssl.SSLContext."""
    if sslmode and sslmode not in SSLMODES:
        raise StageError(f"{env_name}: sslmode must be one of {', '.join(SSLMODES)}", EXIT_ENV) from DsnError("sslmode")
    if sslmode == "disable":
        return False
    if sslmode in ("", "allow", "prefer"):
        return None
    if sslmode == "require":
        return True
    try:
        ctx = ssl.create_default_context(cafile=rootcert if rootcert and rootcert != "system" else None)
    except OSError:                                        # missing or unreadable file; ssl.SSLError is an OSError
        ctx = None
    if ctx is None:
        raise StageError(f"{env_name}: sslrootcert could not be loaded as a PEM certificate file",
                         EXIT_ENV) from DsnError("sslrootcert", "sslrootcert")
    if sslmode == "verify-ca":
        ctx.check_hostname = False                         # the certificate chain is still verified (CERT_REQUIRED)
    return ctx


def _parse(dsn: str, env_name: str) -> dict:
    """pg8000.native.Connection keyword arguments for the DSN held by env_name, without a time limit: connect() adds the
    one of the DSN, the runtime probe its own (runtime_provenance.PROBE_TIMEOUT_S)."""
    return _arguments(parse_dsn(dsn, env_name), env_name)


def _arguments(p: dict, env_name: str) -> dict:
    """The same from the parts that parse_dsn() returned."""
    kwargs = {"user": p["user"], "password": p["password"], "host": p["host"], "port": p["port"],
              "database": p["database"], "ssl_context": ssl_context(p["sslmode"], p["sslrootcert"], env_name)}
    if p["application_name"]:
        kwargs["application_name"] = p["application_name"]
    if p["options"]:
        kwargs["startup_params"] = {"options": p["options"]}
    return kwargs


def dsn_endpoint(dsn: str) -> tuple[str, int, str] | None:
    """Structural (host, port, database) of a PostgreSQL URI, or None when malformed.

    Used by endpoint-isolation guards (such as expect) so unsupported libpq query parameters
    or PG* environment variables on an operational DSN never prevent same-database detection.
    """
    parts = _split(dsn) if isinstance(dsn, str) else None
    if parts is None:
        return None
    return (parts["host"] or "127.0.0.1").lower(), int(parts["port"] or 5432), parts["database"] or "postgres"


def _shown(name: str | None, more: str = "") -> str:
    """The start of a user or database name up to the first character that such a name hardly ever has, percent-encoded.
    What follows a colon may be a password (user%3Apassword@host), so the rest is only marked as cut."""
    name = name or ""
    end = next((i for i, c in enumerate(name) if not (c.isalnum() or c in "_.@-$+~" + more)), len(name))
    return urllib.parse.quote(name[:end], safe="$+") + ("..." if end < len(name) else "")


def redact(dsn: str) -> str:
    """scheme://user@host:port/database of a DSN, without password or parameters; never raises."""
    parts = _split(dsn) if isinstance(dsn, str) else None
    if parts is None:
        return "postgresql://<malformed>"
    host = parts["host"] or ""
    host = f"[{host}]" if ":" in host else host
    user = f"{_shown(parts['user'])}@" if parts["user"] else ""
    port = f":{parts['port']}" if parts["port"] else ""
    return f"{parts['scheme']}://{user}{host}{port}{parts['path']}{_shown(parts['database'], ' ')}"


# What the most common codes mean, in fixed words: the text of the server can quote a value.
SQLSTATE_WORDS = {
    "3D000": "the database does not exist",
    "28000": "the role does not exist or may not connect this way",
    "28P01": "the role or its password was refused",
    "42P01": "a table in the SQL does not exist or is missing from its FROM",
    "42703": "a column in the SQL does not exist",
    "42804": "two types in the SQL do not fit",
    "42501": "the role lacks a right",
}


def in_words(code: str) -> str:
    """An SQLSTATE with its meaning; any other text, and a code without words here, as it is."""
    return f"{code}: {SQLSTATE_WORDS[code]}" if code in SQLSTATE_WORDS else code


def _failure(e: Exception, password: str | None) -> tuple[str, Exception]:
    """What a failed connection attempt says, and the cause to chain; never the text of the exception."""
    # pg8000 1.31.5 has no message of its own for SCRAM without a password: it decodes None (AttributeError)
    if password is None and (isinstance(e, AttributeError) or "no password" in str(e)):
        return "the server asks for a password, and there is none in the DSN or in PGPASSWORD", NoPassword()
    state = e.args[0].get("C") if e.args and isinstance(e.args[0], dict) else None
    return type(e).__name__ + (f", SQLSTATE {in_words(state)}" if state else ""), e


def _limit_reads(conn, seconds: float) -> None:
    """How long a read waits for the server. pg8000 leaves the time limit of the connection attempt on its socket, which
    would end every statement after 30 seconds, whatever its statement_timeout is. A connection that connect() did not
    open keeps its limit: the runtime probe has a short deadline of its own."""
    sock = getattr(conn, "_usock", None)
    if getattr(conn, "opened_by_connect", False) and isinstance(sock, socket.socket):
        with suppress(OSError):                            # closed already
            sock.settimeout(seconds)


def connect(env_name: str, require_pg17: bool = True):
    """Open a connection from the DSN in env_name. Raises StageError(exit 3) if missing, malformed or unreachable, and
    (unless require_pg17 is False, as in doctor which reports the version as a check) if the server is older
    than PostgreSQL 17."""
    dsn = os.environ.get(env_name)
    if not dsn:
        raise StageError(f"environment variable {env_name} is not set (PostgreSQL DSN)", EXIT_ENV)
    p = parse_dsn(dsn, env_name)
    kwargs = {**_arguments(p, env_name), "timeout": p["connect_timeout"]}
    try:
        import pg8000.native
    except ImportError as e:
        raise StageError('python package pg8000 is missing: <python> -m pip install -r "<plugin>/requirements/core.txt"', EXIT_ENV) from e
    try:
        conn = pg8000.native.Connection(**kwargs)
    except Exception as e:  # noqa: BLE001 - surface connection problems as environment errors without the DSN
        why, cause = _failure(e, kwargs["password"])
        raise StageError(f"cannot connect to {redact(dsn)} ({env_name}): {why}", EXIT_ENV) from cause
    setattr(conn, "opened_by_connect", True)
    _limit_reads(conn, CONNECT_TIMEOUT_S)
    _watch(conn, env_name)
    if "application_name" not in kwargs:
        conn.run(f"SET application_name = '{APPLICATION_NAME}'")
    if require_pg17:
        version = server_version_num(conn)
        if version < MIN_SERVER_VERSION:
            conn.close()
            raise StageError(f"PostgreSQL 17 or later is required (server_version_num {version})", EXIT_ENV)
    return conn


# ---- SQL texts of the user --------------------------------------------------------------------------------
# One step through an SQL text: what may hold a "/*" that begins no comment, the beginning of a comment, anything else.
_STEP = re.compile(r"""--[^\n]* | (?<![\w$])[eE]'(?:[^'\\]|\\.|'')*' | '(?:[^']|'')*' | "(?:[^"]|"")*"
    | (?<![\w$])\$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$ | /\* | [^-/'"$eE]+ | .""", re.VERBOSE | re.DOTALL)


def without_comments(sql: str) -> str:
    """The text with blanks in place of its /* */ comments, as pg8000 needs it. pg8000 looks for :name parameters in these
    comments and takes an apostrophe in them for the beginning of a string: `/* Report: stock */` would ask for a
    parameter, and after `/* don't */` no parameter would be found any more. Length and line ends stay, so that a
    position in an error message still fits. A comment without an end stays as it is: PostgreSQL then says so."""
    if "/*" not in sql:
        return sql
    out, i = [], 0
    while step := _STEP.match(sql, i):                             # None only at the end of the text
        start, i = step.span()
        if step[0] != "/*":
            out.append(step[0])
            continue
        depth = 1
        while i < len(sql) and depth:                              # PostgreSQL nests them
            change = {"/*": 1, "*/": -1}.get(sql[i:i + 2], 0)
            depth, i = depth + change, i + (2 if change else 1)
        out.append(sql[start:] if depth else re.sub(r"[^\n]", " ", sql[start:i]))
    return "".join(out)


def rows(conn, sql: str, **params) -> list[dict]:
    """Run SQL with :named parameters and return a list of dicts."""
    data = conn.run(sql, **params)
    cols = [c["name"] for c in (conn.columns or [])]
    return [dict(zip(cols, r)) for r in (data or [])]


def scalar(conn, sql: str, **params):
    r = conn.run(sql, **params)
    return r[0][0] if r else None


ISOLATION_LEVELS = (None, "repeatable read")


@contextmanager
def read_only(conn, timeout_ms: int = 60000, isolation: str | None = None):
    """READ ONLY transaction with a statement timeout; always rolled back.

    isolation None keeps the server default (READ COMMITTED: every statement takes a new snapshot); "repeatable read"
    makes every statement of the transaction read one snapshot, for a check that combines the results of several
    statements. Any other value is a programming error (ValueError) raised before a transaction is opened. Keep such
    a transaction short: never wait on Cube inside it, since an open REPEATABLE READ snapshot holds back vacuum."""
    if isolation not in ISOLATION_LEVELS:
        raise ValueError(f"read_only: isolation must be one of {ISOLATION_LEVELS}")
    conn.run("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" if isolation else "BEGIN TRANSACTION READ ONLY")
    _limit_reads(conn, timeout_ms / 1000 + CONNECT_TIMEOUT_S)
    try:
        conn.run(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        yield conn
    finally:
        conn.run("ROLLBACK")
        _limit_reads(conn, CONNECT_TIMEOUT_S)


@contextmanager
def write_tx(conn, timeout_ms: int = 600000):
    conn.run("BEGIN")
    _limit_reads(conn, timeout_ms / 1000 + CONNECT_TIMEOUT_S)
    try:
        conn.run(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        yield conn
        conn.run("COMMIT")
    except Exception:
        conn.run("ROLLBACK")
        raise
    finally:
        _limit_reads(conn, CONNECT_TIMEOUT_S)


def server_version_num(conn) -> int:
    return int(scalar(conn, "SHOW server_version_num"))
