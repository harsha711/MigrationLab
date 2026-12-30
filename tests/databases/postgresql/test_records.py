import hashlib

import pytest
from psycopg import errors

from migproto.databases.postgresql import records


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
