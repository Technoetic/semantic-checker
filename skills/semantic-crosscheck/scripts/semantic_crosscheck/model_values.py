"""check-model: the values that the parameter of a gold file gets when the mapping gives no `cases`.

The model alone cannot give them. A model that lost all rows of a class does not know the class any more, so nobody would
ask for it, and the loss would pass. PostgreSQL says which column of which table the SQL of a dimension shows, through
subqueries too, and the definition of a view leads on to its table. The values that only this column has are asked as well.
"""

from dataclasses import dataclass, field

from . import db
from .compare import expected_errors
from .model_compare import array_literal, as_text, sample

MAX_VIEWS = 20                              # views that read views
_COLUMN = """SELECT quote_ident(n.nspname) || '.' || quote_ident(c.relname), quote_ident(a.attname),
       CASE WHEN c.relkind IN ('v', 'm') THEN pg_get_viewdef(c.oid) END
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_attribute a ON a.attrelid = c.oid
WHERE c.oid = :relation AND a.attnum = :number
      AND has_schema_privilege(n.oid, 'USAGE') AND has_column_privilege(c.oid, a.attnum, 'SELECT')"""


@dataclass(frozen=True)
class Column:
    """A column of a table, both names as SQL writes them."""
    table: str
    name: str


@dataclass
class Values:
    """What one parameter is asked with. column None: nothing but the model could give its values."""
    parameter: str
    member: str
    asked: list[str]                        # of the `known` values that the model has
    known: int
    null: bool                              # the model also has NULL, which no parameter can ask for
    column: Column | None = None
    lost: int = 0                           # how many values only the table has
    missing: list[str] = field(default_factory=list)      # those of them that are asked


def column_of(conn, sql: str) -> Column | None:
    """The column of a table that the SQL of a dimension shows, behind every view. None for an expression, a UNION and a
    table that this role may not read. PostgreSQL only parses the statements."""
    for _ in range(MAX_VIEWS):
        statement, columns, _ = conn.prepare_statement(sql, ())
        conn.close_prepared_statement(statement)
        found = conn.run(_COLUMN, relation=columns[0]["table_oid"], number=columns[0]["column_attrnum"])
        if not found:
            break
        table, name, view = found[0]
        if view is None:
            return Column(table, name)
        sql = f"SELECT {name} FROM (\n{view.rstrip().rstrip(';')}\n) AS sxc_view"
    return None


def _others(conn, timeout_ms: int, column: Column, known: list[str], limit: int) -> list[str]:
    """The values of the column that are not among the known ones. PostgreSQL compares them, in the type of the column."""
    sql = (f"SELECT CAST(sxc_value AS text) FROM (SELECT DISTINCT {column.name} AS sxc_value FROM {column.table} OFFSET 0) "
           f"AS sxc_values WHERE sxc_value IS NOT NULL AND sxc_value <> ALL (:known) ORDER BY 1 LIMIT {int(limit)}")
    with db.read_only(conn, timeout_ms):
        return [row[0] for row in conn.run(sql, known=array_literal(known))]


def choose(conn, cfg, parameter: str, member: dict, given: list) -> Values:
    """given: the values that Cube returned for the dimension, not more than max_rows. At that number the list may be cut
    off, and then nobody can say what the model lacks."""
    known = sorted({as_text(value) for value in given if value is not None})
    values = Values(parameter, member["name"], sample(known, cfg.max_cases), len(known), None in given)
    if len(given) >= cfg.max_rows:
        return values
    try:
        column = column_of(conn, member["sql"])
        others = _others(conn, cfg.statement_timeout_ms, column, known, cfg.max_rows) if column else []
    except expected_errors():
        return values
    values.column, values.missing, values.lost = column, sample(others, cfg.max_cases), len(others)
    return values
