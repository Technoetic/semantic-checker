"""SQL identifier safety. Every identifier that reaches SQL text goes through these helpers. Also here: the characters
that a text in a generated Cube model may not have."""

import re

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
CUBE_SPECIAL = "\\{}"      # Cube reads a backslash as an escape and { } as a template, also inside a quoted SQL text


class IdentError(ValueError):
    pass


def check(name: str) -> str:
    """Return the name if it is a plain lower-case identifier, else raise."""
    if not isinstance(name, str) or not _IDENT.fullmatch(name):
        raise IdentError(f"invalid identifier: {name!r} (use ^[a-z_][a-z0-9_]*$)")
    return name


def quote(name: str) -> str:
    """Quoted identifier for SQL text (after validation)."""
    return '"' + check(name) + '"'


def qualified(table: str) -> str:
    """'schema.table' -> '"schema"."table"' (both parts validated)."""
    parts = table.split(".")
    if len(parts) != 2:
        raise IdentError(f"table must be schema-qualified: {table!r}")
    return ".".join(quote(p) for p in parts)


def split(table: str) -> tuple[str, str]:
    schema, name = table.split(".")
    return check(schema), check(name)
