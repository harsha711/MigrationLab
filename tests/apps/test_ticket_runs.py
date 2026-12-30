"""The bundled tickets plans through the real command: PostgreSQL, Django and both servers.

This project wrote the application, the plans and the checks. There is no second judge.
"""

import json
import shutil
import socket

import pytest

from migproto import cli
from migproto.apps.tickets import ticket_checks, ticket_app
from migproto.core import config
from migproto.databases.base import schema_changes
from migproto.databases.postgresql import db
from migproto.databases.postgresql.adapter import PostgresAdapter
from migproto.core.runlog import RunLog
from migproto.definitions import scenarios
from migproto.runner import record_checks

pytestmark = [pytest.mark.postgres, pytest.mark.tickets]
MEMO = "tickets-rename-memo"
DESCRIPTION = "tickets-rename-description"
DECLARATIONS = {MEMO: "migration.toml", DESCRIPTION: "case.toml"}
CASES = {f"case.{c}" for c in record_checks.CASES}
STATE_ONLY = "deploy_new.django_migration_is_state_only"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def staged(monkeypatch, tmp_path, request):
    """Run one bundled plan. However it ends, its databases and servers must be gone."""
    made, logs, new_run_db = [], [], db.new_run_db
    ports = {"old": _free_port(), "new": _free_port()}
    for role, port in ports.items():
        monkeypatch.setitem(config.PORTS, role, port)
    monkeypatch.setenv("MIGPROTO_LOCK_PATH", str(tmp_path / "lock"))
    monkeypatch.setattr(db, "new_run_db",
                        lambda *a, **k: made.append(new_run_db(*a, **k)) or made[-1])
    monkeypatch.setattr(cli, "RunLog",
                        lambda command: logs.append(RunLog(command, root=tmp_path)) or logs[-1])

    def go(name, *extra, scenario=MEMO):
        target = getattr(request, "param", "--scenario")
        value = str(ticket_app.APP_DIR / DECLARATIONS[scenario]) if target == "--migration" else scenario
        plans = config.PROPOSALS / "scripted" / scenario
        code = cli.main(["staged", target, value,
                         "--plan", str(plans / f"{name}.json"),
                         "--tests", str(plans / "tester.json"), "--provenance", "scripted", *extra])
        summary = json.loads((logs[-1].dir / "summary.json").read_text())
        return code, summary, logs[-1].checks, made
    yield go
    assert [name for name in made if db.exists(name)] == []
    for port in ports.values():
        with socket.socket() as s:
            assert s.connect_ex(("127.0.0.1", port)) != 0


def outcomes(checks, *wanted):
    return {c["name"]: c["outcome"] for c in checks if c["outcome"] in wanted}


@pytest.mark.parametrize("staged", ["--scenario", "--migration"], indirect=True)
def test_the_staged_plan_passes_with_every_mandatory_check(staged):
    code, summary, checks, made = staged("staged")
    assert (code, summary["verdict"]) == (0, "PASS")
    assert outcomes(checks, "fail", "refused", "error", "skipped") == {}
    assert outcomes(checks, "pass")[STATE_ONLY] == "pass"
    counts = checks[-1]["observed"]["counts"]
    assert set(counts) == {*record_checks.mandatory(scenarios.ticket_rename(MEMO)), "new_after_contract"}
    assert min(counts.values()) > 0
    assert len(made) == 2   # the seed template and the run database


@pytest.mark.parametrize("name, expected", [
    ("immediate", {**dict.fromkeys(CASES, "fail"), "deploy_new.preservation.memo": "fail"}),
    ("copy-without-sync", dict.fromkeys(CASES, "fail")),
    ("early-contract", {"retirement_gate": "refused"}),
    ("missing-column", {"expand.columns": "fail", "expand.preservation.memo": "fail"}),
])
@pytest.mark.parametrize("staged", ["--scenario", "--migration"], indirect=True)
def test_a_bad_plan_fails_the_check_made_for_it(staged, name, expected):
    code, summary, checks, made = staged(name)
    assert (code, summary["verdict"]) == (1, "FAIL")
    # Rejected at validation, a plan would also "fail" without testing anything.
    assert outcomes(checks, "pass")["plan.schema_valid"] == "pass" and len(made) == 2
    failed = outcomes(checks, "fail", "refused", "error")
    assert expected.items() <= failed.items()
    if name == "early-contract":
        assert failed == expected


@pytest.mark.parametrize("staged", ["--scenario", "--migration"], indirect=True)
def test_the_support_case_rename_passes_with_its_own_schema_and_checks(staged):
    code, summary, checks, made = staged("staged", scenario=DESCRIPTION)
    assert (code, summary["verdict"]) == (0, "PASS")
    assert outcomes(checks, "fail", "refused", "error", "skipped") == {}
    passed = outcomes(checks, "pass")
    assert {STATE_ONLY, "start_state.equivalent", "S0.seed_not_empty", *CASES} <= passed.keys()
    assert len(made) == 2

    schema_checks = {c["name"]: c for c in checks if c["name"].endswith(".columns")}
    stages = ("S0", "expand", "backfill", "deploy_new", "retire_old", "contract", "final")
    assert set(schema_checks) == {f"{stage}.columns" for stage in stages}
    for check in schema_checks.values():
        assert check["app_id"] == "tickets"
        assert check["database_snapshot_id"].startswith("tickets:")
        assert set(check["app_sources"]) == {"old", "new"}
        assert all(check["app_sources"].values())
        assert check["observed"]["primary_key"] == ["case_id"]
        assert check["expected"]["table"] == check["observed"]["table"] == "support_case"
        state = check["schema_state"]
        assert state["table"] == "support_case"
        assert state["primary_key"] == ["case_id"]
        assert state["table_exists"]

    initial = schema_checks["S0.columns"]["schema_state"]
    deployed = schema_checks["deploy_new.columns"]["schema_state"]
    final = schema_checks["final.columns"]["schema_state"]
    assert set(initial["columns"]) == {"case_id", "description"}
    assert set(deployed["columns"]) == {"case_id", "description", "details"}
    assert set(final["columns"]) == {"case_id", "details"}
    assert initial["tickets_migration"] == "0001_initial"
    assert final["tickets_migration"] == "0002_rename_description"

    counts = checks[-1]["observed"]["counts"]
    assert set(counts) == {*CASES, "preservation.description", "preservation.details",
                           "old_stopped", "new_after_retire", "final_columns", "new_after_contract"}
    assert min(counts.values()) > 0


@pytest.mark.parametrize("staged", ["--scenario", "--migration"], indirect=True)
def test_copying_support_case_values_without_sync_fails_all_overlap_cases(staged):
    code, summary, checks, made = staged("copy-without-sync", scenario=DESCRIPTION)
    assert (code, summary["verdict"]) == (1, "FAIL")
    assert len(made) == 2
    passed = outcomes(checks, "pass")
    assert {"plan.schema_valid", STATE_ONLY, "deploy_new.columns"} <= passed.keys()
    failed = outcomes(checks, "fail")
    assert CASES <= failed.keys()


@pytest.mark.parametrize("sql, change, name", [
    ("CREATE INDEX tickets_extra ON tickets_ticket (id)", "added", "index public.tickets_extra"),
    ("DROP TABLE tickets_ticket CASCADE", "removed", "table public.tickets_ticket"),
], ids=["create-index", "drop-table"])
def test_a_migration_that_changes_the_schema_is_not_state_only(staged, monkeypatch, tmp_path,
                                                               sql, change, name):
    """The new version's own migration runs the SQL. Neither statement contains ALTER."""
    app = tmp_path / "tickets-app"
    for version in ("old", "new"):
        shutil.copytree(ticket_app.APP_DIR / version, app / version,
                        ignore=shutil.ignore_patterns("__pycache__", ".venv"))
    shutil.copy(ticket_app.APP_DIR / "requirements.lock", app)
    migration = app / "new" / "tickets" / "migrations" / "0002_rename_memo.py"
    source = migration.read_text()
    assert source.count("database_operations=[]") == 1
    migration.write_text(source.replace(
        "database_operations=[]", f"database_operations=[migrations.RunSQL({sql!r})]"))
    monkeypatch.setattr(ticket_app, "APP_DIR", app)   # the environment keeps its own path

    code, summary, checks, _ = staged("staged")
    assert (code, summary["verdict"]) == (1, "FAIL")
    found = [c for c in checks if c["name"] == STATE_ONLY]
    assert [c["outcome"] for c in found] == ["fail"]
    assert name in found[0]["observed"][change]
    failed = outcomes(checks, "fail", "refused", "error")
    assert failed["stage.contract.preconditions"] == "refused"
    assert "stage.contract.executes" not in {c["name"] for c in checks}
    if change == "added":   # nothing else notices an extra index
        assert failed == {STATE_ONLY: "fail", "stage.contract.preconditions": "refused"}


@pytest.fixture
def scratch():
    dbname = db.new_run_db("schema_objects", template=None)
    try:
        with db.connect(dbname) as conn:
            conn.execute("""
                CREATE TABLE django_migrations (id serial PRIMARY KEY, name text);
                CREATE TABLE t (id serial PRIMARY KEY, a text, b int);
                CREATE TABLE child (t_id int);
                CREATE INDEX t_a ON t (a);
                ALTER TABLE t ADD CONSTRAINT b_positive CHECK (b > 0);
                CREATE FUNCTION f() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
                CREATE TRIGGER g BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION f();
                CREATE AGGREGATE total(int) (SFUNC = int4pl, STYPE = int);
                CREATE VIEW v AS SELECT id FROM t;
                CREATE TYPE mood AS ENUM ('ok');
                CREATE DOMAIN positive AS int CHECK (VALUE > 0)""")
        yield dbname
    finally:
        db.drop(dbname)


def _changes(dbname, statement):
    ledger = (ticket_checks.MIGRATION_LEDGER,)
    before = PostgresAdapter().schema_objects(dbname, ledger)
    with db.connect(dbname) as conn:
        conn.execute(statement)
    return schema_changes(before, PostgresAdapter().schema_objects(dbname, ledger))


@pytest.mark.parametrize("statement", [
    "SELECT 1",
    "INSERT INTO django_migrations (name) VALUES ('0002')",
    "ALTER TABLE django_migrations ADD COLUMN applied text; CREATE INDEX ON django_migrations (name)",
    "DROP TABLE django_migrations",
    "INSERT INTO t (a, b) VALUES ('x', 1); ANALYZE t",
])
def test_rows_and_the_migration_ledger_are_not_schema_changes(scratch, statement):
    assert _changes(scratch, statement) == {"added": [], "removed": [], "changed": []}


@pytest.mark.parametrize("statement, change, name", [
    ("CREATE TABLE u (id int)", "added", "table public.u"),
    ("DROP TABLE child", "removed", "table public.child"),
    ("ALTER TABLE t ADD COLUMN c int", "added", "column public.t.c"),
    ("ALTER TABLE t ALTER COLUMN a SET DEFAULT 'x'", "changed", "column public.t.a"),
    ("ALTER TABLE t ALTER COLUMN b TYPE bigint", "changed", "column public.t.b"),
    ("DROP INDEX t_a; CREATE INDEX t_a ON t (b)", "changed", "index public.t_a"),
    ("ALTER TABLE t DROP CONSTRAINT b_positive", "removed", "constraint public.t.b_positive"),
    ("ALTER TABLE child ADD CONSTRAINT fk FOREIGN KEY (t_id) REFERENCES t", "added",
     "constraint public.child.fk"),
    ("ALTER TABLE t DISABLE TRIGGER g", "changed", "trigger public.t.g"),
    ("DROP TRIGGER g ON t", "removed", "trigger public.t.g"),
    ("CREATE OR REPLACE FUNCTION f() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END'",
     "changed", "function public.f()"),
    ("CREATE OR REPLACE VIEW v AS SELECT id FROM t WHERE id > 1", "changed", "view public.v"),
    ("ALTER SEQUENCE t_id_seq INCREMENT 2", "changed", "sequence public.t_id_seq"),
    ("ALTER TYPE mood ADD VALUE 'bad'", "changed", "type public.mood"),
    ("CREATE SCHEMA s; CREATE TABLE s.t (id int)", "added", "table s.t"),
])
def test_a_real_schema_change_is_found(scratch, statement, change, name):
    assert name in _changes(scratch, statement)[change]


def test_a_missing_database_raises_instead_of_looking_empty():
    with pytest.raises(db.psycopg.OperationalError):
        PostgresAdapter().schema_objects("migproto_run_does_not_exist")


@pytest.mark.parametrize("extra", [["--strict"], ["--rows", "5"], ["--keep-db"]], ids=" ".join)
def test_an_unsupported_option_is_refused_before_a_database_exists(staged, extra):
    code, _, checks, made = staged("staged", *extra)
    assert code == 1 and [c["name"] for c in checks] == ["plan.schema_valid"] and made == []


def test_an_interrupted_run_leaves_nothing_behind(staged, monkeypatch):
    running = []

    def interrupt(server, pk, value):
        running.append(server.alive())
        raise KeyboardInterrupt
    monkeypatch.setattr(ticket_app.TicketServer, "write", interrupt)
    with pytest.raises(KeyboardInterrupt):
        staged("staged")
    assert running == [True]
