"""Read schema evidence and keyed column values from PostgreSQL's public schema."""

import hashlib

from psycopg import sql

from ..base import ColumnSchema
from . import db


def column_schema(dbname: str, table: str) -> dict[str, ColumnSchema]:
    """Read explicit type and nullability metadata for a public table."""
    rows = db.query(
        dbname,
        "SELECT c.relkind, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), "
        "a.attnotnull FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid "
        "AND a.attnum > 0 AND NOT a.attisdropped "
        "WHERE n.nspname = 'public' AND c.relname = %s ORDER BY a.attnum",
        (table,),
    )
    if not rows:
        return {}
    if any(len(row) != 4 or row[0] is None for row in rows):
        raise RuntimeError(f"incomplete catalog lookup for public table {table!r}")
    kinds = {row[0] for row in rows}
    if len(kinds) != 1:
        raise RuntimeError(f"incomplete catalog lookup for public table {table!r}")
    if kinds.pop() not in ("r", "p"):
        raise NotImplementedError(f"public relation {table!r} is not a regular or partitioned table")
    columns = {}
    for _, name, type_name, not_null in rows:
        if name is None and type_name is None and not_null is None:
            continue  # A valid regular table can have no user columns.
        if name is None or type_name is None or not_null is None:
            raise RuntimeError(f"incomplete column catalog data for public table {table!r}")
        columns[name] = ColumnSchema(type=type_name, nullable=not not_null)
    return columns


def inspect_table(dbname: str, table: str) -> dict:
    """Collect the column, primary key and trigger metadata for a table."""
    relation = sql.Identifier("public", table).as_string()
    cols = db.query(dbname, "SELECT column_name, data_type, is_nullable, column_default "
                            "FROM information_schema.columns WHERE table_schema = 'public' "
                            "AND table_name = %s ORDER BY ordinal_position", (table,))
    key = db.query(dbname, "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
                           "ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                           "WHERE i.indrelid = to_regclass(%s) AND i.indisprimary "
                           "ORDER BY a.attnum", (relation,))
    trig = db.query(dbname, "SELECT t.tgname, pg_get_triggerdef(t.oid), p.prosrc "
                            "FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
                            "WHERE t.tgrelid = to_regclass(%s) AND NOT t.tgisinternal "
                            "ORDER BY t.tgname", (relation,))
    return {
        "table": table,
        "table_exists": bool(cols),
        "columns": {c[0]: {"type": c[1], "nullable": c[2] == "YES"} for c in cols},
        "primary_key": [k[0] for k in key],
        "triggers": [t[0] for t in trig],
        "schema_hash": hashlib.sha256(repr((cols, key, trig)).encode()).hexdigest()[:16],
    }


def read_values(dbname: str, table: str, key: str, column: str) -> tuple[list[tuple], str | None]:
    """Read every (key, value) in key order, or report why the query could not run."""
    statement = sql.SQL("SELECT {key}, {value} FROM {relation} ORDER BY {key}").format(
        key=sql.Identifier(key), value=sql.Identifier(column), relation=sql.Identifier("public", table),
    )
    try:
        return db.query(dbname, statement), None
    except db.psycopg.errors.ProgrammingError as exc:
        return [], str(exc).splitlines()[0]
