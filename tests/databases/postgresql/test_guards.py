import json

import pytest

from migproto.core.config import PROPOSALS
from migproto.databases.postgresql import db


def load(name):
    return json.loads((PROPOSALS / "scripted" / name).read_text())


@pytest.mark.parametrize(
    ("_case", "host", "dbname"),
    [
        ("remote_host", "10.0.0.5", "migproto_run_x"),
        ("seed_db", "127.0.0.1", "migproto_seed"),
        ("postgres_db", "localhost", "postgres"),
        ("prefix_in_the_middle", "127.0.0.1", "prod_migproto_run_x"),
        ("prefix_alone", "127.0.0.1", "migproto_run_"),
        # Each of these would change what the connection URL points at.
        ("url_parameters", "127.0.0.1", "migproto_run_x?host=10.0.0.5&dbname=prod"),
        ("url_fragment", "127.0.0.1", "migproto_run_x#y"),
        ("url_escape", "127.0.0.1", "migproto_run_x%3Fhost=10.0.0.5"),
        ("trailing_newline", "127.0.0.1", "migproto_run_x\n"),
    ],
)
def test_guard_target_rejects(_case, host, dbname):
    with pytest.raises(db.GuardError):
        db.guard_target(host, dbname)


@pytest.mark.parametrize("dbname", ["migproto_run_abc", "migproto_run_staged_plan-v1.2_0a1b2c3d"])
def test_guard_target_accepts_disposable(dbname):
    db.guard_target("127.0.0.1", dbname)


@pytest.mark.parametrize(
    "statement",
    [
        "DROP DATABASE saleor",
        "drop table account_user",
        "TRUNCATE account_user",
        "COPY account_user TO PROGRAM 'sh'",
        "CREATE EXTENSION dblink",
        "ALTER SYSTEM SET fsync = off",
        "CREATE ROLE x",
        "GRANT ALL ON account_user TO public",
        "SELECT pg_read_file('/etc/passwd')",
        "CREATE FUNCTION f() RETURNS int LANGUAGE plpython3u AS $$ return 1 $$",
        "CREATE FUNCTION f() RETURNS int LANGUAGE 'plpython3u' AS $$ return 1 $$",
        'CREATE FUNCTION f() RETURNS int LANGUAGE "plpython3u" AS $$ return 1 $$',
        "CREATE FUNCTION f() RETURNS int LANGUAGE'plpython3u' AS $$ return 1 $$",
        "CREATE FUNCTION f() RETURNS int LANGUAGE $$plpython3u$$ AS 'return 1'",
        "SELECT dblink('host=x', 'SELECT 1')",
        "SELECT dblink_exec('host=x', 'DELETE FROM t')",
        "SELECT dblink_connect('host=x')",
        "DROP/**/TABLE account_user",
        "DROP /* a /* nested */ comment */ TABLE account_user",
        "DROP -- a comment\n TABLE account_user",
    ],
)
def test_guard_sql_denylist(statement):
    with pytest.raises(db.GuardError):
        db.guard_sql(statement)


def test_guard_sql_allows_plan_statements():
    for name in ("plan_v1.json", "plan_v2.json"):
        for stage in load(name)["stages"]:
            for statement in stage.get("sql", []):
                db.guard_sql(statement)


@pytest.mark.parametrize("statement", [
    "CREATE FUNCTION f() RETURNS int LANGUAGE 'plpgsql' AS $$ BEGIN RETURN 1; END $$",
    'CREATE FUNCTION f() RETURNS int LANGUAGE "sql" AS $$ SELECT 1 $$',
    "CREATE FUNCTION f() RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql",
    'ALTER TABLE account_user ADD COLUMN "language" text',
    "COMMENT ON COLUMN account_user.language_code IS 'preferred language'",
    "UPDATE account_user SET note = 'see /* here */ -- and there'",
])
def test_guard_sql_allows(statement):
    db.guard_sql(statement)
