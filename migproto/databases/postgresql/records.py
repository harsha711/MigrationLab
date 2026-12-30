"""Read schema evidence and keyed column values from PostgreSQL's public schema."""

import hashlib

from psycopg import sql

from . import db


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
