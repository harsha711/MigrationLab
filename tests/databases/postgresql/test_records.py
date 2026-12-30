import hashlib

import pytest
from psycopg import errors

from migproto.databases.base import ColumnSchema
from migproto.databases.postgresql import db, records


def test_column_schema_catalog_shape_and_binding(monkeypatch):
    table = 'Odd"Table'
    calls = []

    def query(dbname, statement, params):
        calls.append((dbname, statement, params))
        return [("r", "id", "bigint", True), ("r", "note", "character varying(17)", False)]

    monkeypatch.setattr(records.db, "query", query)
    assert records.column_schema("migproto_run_support", table) == {
        "id": ColumnSchema("bigint", False),
        "note": ColumnSchema("character varying(17)", True),
    }
    assert [call[2] for call in calls] == [(table,)]
    assert all(call[0] == "migproto_run_support" for call in calls)
    assert "pg_catalog.format_type(a.atttypid, a.atttypmod)" in calls[0][1]
    assert "a.attnotnull" in calls[0][1]
    assert "LEFT JOIN pg_catalog.pg_attribute" in calls[0][1]


def test_column_schema_missing_table_is_empty(monkeypatch):
    monkeypatch.setattr(records.db, "query", lambda *args: [])
    assert records.column_schema("migproto_run_support", "absent") == {}


def test_column_schema_zero_column_table_is_empty(monkeypatch):
    monkeypatch.setattr(records.db, "query", lambda *args: [("r", None, None, None)])
    assert records.column_schema("migproto_run_support", "empty") == {}


@pytest.mark.parametrize("relkind", ["v", "m", "f", "S"])
def test_column_schema_unsupported_relation(monkeypatch, relkind):
    monkeypatch.setattr(records.db, "query", lambda *args: [(relkind, None, None, None)])
    with pytest.raises(NotImplementedError):
        records.column_schema("migproto_run_support", "unsupported")


@pytest.mark.parametrize("result", [[("r", "id", None, False)], [("r", "id", "integer", None)]])
def test_column_schema_rejects_incomplete_catalog(monkeypatch, result):
    monkeypatch.setattr(records.db, "query", lambda *args: result)
    with pytest.raises(RuntimeError, match="catalog"):
        records.column_schema("migproto_run_support", "support_case")


@pytest.mark.postgres
def test_column_schema_tracks_actual_set_not_null():
    dbname = db.new_run_db("column_schema", template=None)
    try:
        with db.connect(dbname) as conn:
            conn.execute("CREATE TABLE public.schema_probe (id integer, note text)")
            conn.execute("INSERT INTO public.schema_probe VALUES (1, 'present')")
        assert records.column_schema(dbname, "schema_probe") == {
            "id": ColumnSchema("integer", True), "note": ColumnSchema("text", True),
        }
        assert db.query(dbname, "SELECT count(*) FROM public.schema_probe WHERE id IS NULL") == [(0,)]
        with db.connect(dbname) as conn:
            conn.execute("ALTER TABLE public.schema_probe ALTER COLUMN id SET NOT NULL")
            with pytest.raises(errors.NotNullViolation):
                conn.execute("INSERT INTO public.schema_probe VALUES (NULL, 'later')")
        assert records.column_schema(dbname, "schema_probe")["id"] == ColumnSchema("integer", False)
        assert records.column_schema(dbname, "missing_probe") == {}
    finally:
        db.drop(dbname)


@pytest.mark.parametrize(("table", "relation"), [
    ("support_case", '"public"."support_case"'),
    ('Support."Case', '"public"."Support.""Case"'),
])
def test_inspect_table_records_metadata(monkeypatch, table, relation):
    columns = [("case_id", "bigint", "NO", None), ("description", "text", "YES", "''::text"),
               ("details", "text", "YES", None)]
    key = [("case_id",)]
    triggers = [("sync", "trigger definition", "function body")]

    def query(dbname, statement, params):
        assert dbname == "migproto_run_support"
        if "information_schema.columns" in statement:
            assert params == (table,)
            return columns
        assert params == (relation,)
        if "i.indisprimary" in statement:
            return key
        assert "pg_trigger" in statement
        return triggers

    monkeypatch.setattr(records.db, "query", query)
    assert records.inspect_table("migproto_run_support", table) == {
        "table": table,
        "table_exists": True,
        "columns": {
            "case_id": {"type": "bigint", "nullable": False},
            "description": {"type": "text", "nullable": True},
            "details": {"type": "text", "nullable": True},
        },
        "primary_key": ["case_id"],
        "triggers": ["sync"],
        "schema_hash": hashlib.sha256(repr((columns, key, triggers)).encode()).hexdigest()[:16],
    }


def test_inspect_missing_table(monkeypatch):
    monkeypatch.setattr(records.db, "query", lambda *args: [])
    state = records.inspect_table("migproto_run_support", "support_case")
    assert state["table_exists"] is False
    assert state["columns"] == {}
    assert state["primary_key"] == state["triggers"] == []


@pytest.mark.parametrize(("table", "key", "column", "expected"), [
    ("support_case", "case_id", "description",
     'SELECT "case_id", "description" FROM "public"."support_case" ORDER BY "case_id"'),
    ("support_case", "case_id", "details",
     'SELECT "case_id", "details" FROM "public"."support_case" ORDER BY "case_id"'),
    ('Support."Case', "case id", 'old"description',
     'SELECT "case id", "old""description" FROM "public"."Support.""Case" ORDER BY "case id"'),
])
def test_read_values_uses_quoted_identifiers(monkeypatch, table, key, column, expected):
    rows = [(1, "plain"), (2, None), (3, "")]

    def query(dbname, statement):
        assert dbname == "migproto_run_support"
        assert statement.as_string() == expected
        return rows

    monkeypatch.setattr(records.db, "query", query)
    assert records.read_values("migproto_run_support", table, key, column) == (rows, None)


@pytest.mark.parametrize("error", [errors.UndefinedColumn, errors.UndefinedTable])
def test_read_values_reports_query_error(monkeypatch, error):
    def query(*args):
        raise error("cannot read values\nLINE 1: SELECT ...")

    monkeypatch.setattr(records.db, "query", query)
    assert records.read_values("migproto_run_support", "support_case", "case_id", "details") == (
        [], "cannot read values",
    )


def test_read_values_propagates_connection_error(monkeypatch):
    def query(*args):
        raise errors.OperationalError("connection lost")

    monkeypatch.setattr(records.db, "query", query)
    with pytest.raises(errors.OperationalError, match="connection lost"):
        records.read_values("migproto_run_support", "support_case", "case_id", "details")
