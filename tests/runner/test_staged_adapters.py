"""The staged path's backend operations: what it asks the database and Django for, and in what
order. Offline: connections, subprocesses, app servers and checks are all replaced.

The characterization tests patch `staged.manage` and `db.run_guarded`, so they hold with or
without the adapters in between."""

import json
import subprocess
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from migproto import runner_api
from migproto.core.config import PROPOSALS
from migproto.databases.postgresql import db
from migproto.core.runlog import RunLog
from migproto.definitions import scenarios
from migproto.runner import record_checks, staged
from migproto.databases.postgresql.adapter import PostgresAdapter
from migproto.databases.base import ColumnSchema
from migproto.runner.migration_engine import DjangoMigrationEngine

RUN_DB = "migproto_run_fake"
TARGET = "0107_rename_user_note_customer_note"
EXPAND = ["ALTER TABLE account_user ADD COLUMN customer_note text NULL"]
COPY = ["UPDATE account_user SET customer_note = note WHERE customer_note IS DISTINCT FROM note"]
CONTRACT = ["ALTER TABLE account_user DROP COLUMN note"]


def sql(phase, statements, **extra):
    return {"id": phase, "kind": "sql", "phase": phase, "sql": statements, **extra}


DEPLOY = {"id": "deploy", "kind": "deploy_new"}
ROLLBACK = {"id": "rollback", "kind": "rollback_check"}
RETIRE = {"id": "retire", "kind": "retire_old"}
FULL = [sql("expand", EXPAND), sql("backfill", COPY, repeat_until_zero_rows=True),
        DEPLOY, ROLLBACK, RETIRE, sql("contract", CONTRACT)]


def plan(*stages):
    return {"plan_id": "p", "stages": list(stages)}


def done(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class World:
    """Records every backend call. `replies` maps a manage.py argument list to its result."""

    def __init__(self):
        self.trace, self.replies, self.manage_logs = [], {}, []
        self.column_names = None
        self.checked = []   # every scenario check the runner asked for: (name, *arguments)
        self.old_up, self.renamed, self.lost = False, False, False
        self.rowcounts = [100, 0]
        self.sql_error = None
        self.final_schema = {"marketing_opt_in": ColumnSchema("boolean", False)}
        self.schema_error = None

    def run_guarded(self, dbname, statements):
        self.trace.append(("sql", dbname, tuple(statements)))
        if self.sql_error:
            raise self.sql_error
        if statements == COPY:
            return [{"sql": COPY[0], "rowcount": self.rowcounts.pop(0)}]
        self.renamed |= statements == CONTRACT
        return [{"sql": s, "rowcount": -1} for s in statements]

    def record(self, name):
        def check(ctx, *args, provenance=None):
            self.checked.append((name, *args, provenance) if provenance else (name, *args))
            return True
        return check

    def columns(self, dbname, table):
        self.trace.append(("columns", dbname, table))
        if self.column_names:
            return self.column_names
        return ["id", "customer_note"] if self.renamed else ["id", "note", "customer_note"]

    def column_schema(self, dbname, table):
        self.trace.append(("column_schema", dbname, table))
        if self.schema_error:
            raise self.schema_error
        return self.final_schema

    def manage(self, version, args, dbname, log_path=None):
        self.trace.append(("manage", version, tuple(args), dbname))
        self.manage_logs.append(log_path.name if log_path else None)
        return self.replies.get(tuple(args), done())


@pytest.fixture
def world(monkeypatch):
    w = World()

    class App:
        def __init__(self, role, version, port, dbname, log_path):
            self.role, self.up = role, False

        def start(self):
            self.up = True
            w.trace.append(("start", self.role))

        def stop(self):
            if self.up:
                w.trace.append(("stop", self.role))
            self.up = False

        def alive(self):
            return self.up

        def read_note(self, pk):
            return SimpleNamespace(ok=False, error="column does not exist")

    def no_connection(*a, **k):
        raise AssertionError("this test must stay offline")

    def new_run_db(label, template):
        w.trace.append(("clone", template))
        return RUN_DB

    monkeypatch.setattr(db, "connect", no_connection)
    monkeypatch.setattr(db, "new_run_db", new_run_db)
    monkeypatch.setattr(db, "drop", lambda name: w.trace.append(("drop", name)))
    monkeypatch.setattr(db, "run_guarded", w.run_guarded)
    monkeypatch.setattr(db, "columns", w.columns)
    monkeypatch.setattr(staged, "manage", w.manage)
    monkeypatch.setattr(staged, "AppServer", App)
    monkeypatch.setattr(staged, "port_open", lambda port: False)
    monkeypatch.setattr(staged, "_start_state", lambda *a: None)
    monkeypatch.setattr(staged.scope, "schema_state",
                        lambda name: {"note_columns": [], "triggers": []})
    monkeypatch.setattr(staged.time, "sleep", lambda s: None)
    monkeypatch.setattr(staged.checks.Context, "create",
                        lambda *a, **k: SimpleNamespace(
                            expected={1: "a note"}, is_deployed=False, is_retired=False))
    for name in ("snapshot_columns", "app_smoke", "preservation", "columns_agree", "run_case",
                 "not_null"):
        monkeypatch.setattr(staged.checks, name, w.record(name))
    return w


@pytest.fixture
def run(world, tmp_path):
    def go(*stages, **kw):
        log = RunLog("t", root=tmp_path)
        scenario = kw.pop("scenario", "rename-note")
        result = staged.run(log, plan(*stages), None, scenario=scenario, **kw)
        return result, {c["name"]: c for c in log.checks}
    return go


def test_declared_final_schema_passes_for_required_boolean(world, run):
    result, checks = run({**DEPLOY, "migration": "apply"}, RETIRE,
                         scenario="add-required-column", database=world)
    check = checks["post_contract.final_schema"]
    assert result["ok"]
    assert check["outcome"] == "pass"
    assert check["expected"] == {"table": "account_user", "columns": {
        "marketing_opt_in": {"type": "boolean", "nullable": False}}}
    assert check["observed"]["columns"] == {
        "marketing_opt_in": {"type": "boolean", "nullable": False}}
    assert ("column_schema", RUN_DB, "account_user") in world.trace


@pytest.mark.parametrize(("column", "difference"), [
    (ColumnSchema("boolean", True), "nullability_mismatch"),
    (ColumnSchema("integer", False), "type_mismatch"),
])
def test_declared_final_schema_rejects_incompatible_columns(world, run, column, difference):
    world.final_schema = {"marketing_opt_in": column}
    result, checks = run({**DEPLOY, "migration": "apply"}, RETIRE,
                         scenario="add-required-column", database=world)
    check = checks["post_contract.final_schema"]
    assert not result["ok"]
    assert check["outcome"] == "fail"
    assert check["observed"][difference] == ["marketing_opt_in"]


def test_declared_final_schema_rejects_missing_column(world, run):
    world.final_schema = {}
    result, checks = run({**DEPLOY, "migration": "apply"}, RETIRE,
                         scenario="add-required-column", database=world)
    check = checks["post_contract.final_schema"]
    assert not result["ok"]
    assert check["outcome"] == "fail"
    assert check["observed"]["missing"] == ["marketing_opt_in"]
    assert check["observed"]["columns"]["marketing_opt_in"] == {
        "type": None, "nullable": None}


@pytest.mark.parametrize(("problem", "reason"), [
    (NotImplementedError("private database details"), "column schema is unsupported"),
    (RuntimeError("private database details"), "column schema inspection failed (RuntimeError)"),
    (None, "column schema metadata is incomplete"),
])
def test_unavailable_final_schema_is_not_checked_and_cannot_pass(world, run, problem, reason):
    world.schema_error = problem
    world.final_schema = None
    result, checks = run({**DEPLOY, "migration": "apply"}, RETIRE,
                         scenario="add-required-column", database=world)
    check = checks["post_contract.final_schema"]
    assert not result["ok"]
    assert check["outcome"] == "error"
    assert check["error"] == f"not checked: {reason}"
    assert check["observed"] == {"table": "account_user", "columns": None}


PROFILE = "account_customerprofile"
DATA_CHECKS = ("not_null", "unchanged", "moved", "tables_agree", "columns_after_contract")


@pytest.fixture
def run_scenario(world, tmp_path, monkeypatch):
    """Like `run`, for any scenario and with tester proposals. No check looks at a database."""
    for name in DATA_CHECKS:
        monkeypatch.setattr(staged.checks, name, world.record(name))

    def go(scenario, *stages, tests=None):
        return staged.run(RunLog("t", root=tmp_path), plan(*stages), tests, scenario=scenario)
    return go


def migrate(target):
    return ("migrate", "account", target)


def manage_calls(world):
    return [t[2] for t in world.trace if t[0] == "manage"]


# --- characterization: true before the adapters existed, and still true ---

def test_backend_calls_of_a_whole_plan_in_order(world, run):
    result, _ = run(*FULL)
    assert result["ok"] and result["completed_all_stages"] and result["db_dropped"]
    cols = ("columns", RUN_DB, "account_user")

    def manage(*args):
        return ("manage", "new-staged", args, RUN_DB)

    assert world.trace == [
        ("clone", "migproto_seed"), ("start", "old"),
        ("sql", RUN_DB, tuple(EXPAND)), cols,
        ("sql", RUN_DB, tuple(COPY)), ("sql", RUN_DB, tuple(COPY)), cols,
        manage("sqlmigrate", "account", TARGET), manage(*migrate(TARGET)), ("start", "new"), cols,
        ("stop", "new"), manage(*migrate(scenarios.PREVIOUS_MIGRATION)),
        manage(*migrate(TARGET)), ("start", "new"),
        ("stop", "old"),
        ("sql", RUN_DB, tuple(CONTRACT)), cols,
        ("start", "old"), ("stop", "old"),   # the informational restart after the contract
        ("stop", "new"), ("drop", RUN_DB)]
    assert world.manage_logs == [None, "migrate-new-staged-p.log", "rollback-new-staged-p.log",
                                 "reapply-new-staged-p.log"]


@pytest.fixture
def smoke(world, monkeypatch):
    """Smoke tests judged by whether the app is up. `smoke.crash` = (role, event): that app dies
    right after the event is traced."""
    state = SimpleNamespace(crash=None, apps={})
    base = staged.AppServer

    class App(base):
        def __init__(self, role, *args):
            super().__init__(role, *args)
            state.apps.setdefault(role, self)

        def alive(self):
            if state.crash and self is state.apps[state.crash[0]] and state.crash[1] in world.trace:
                self.up = False
            return super().alive()

    monkeypatch.setattr(staged, "AppServer", App)
    monkeypatch.setattr(staged, "_data_checks", lambda *a: None)
    monkeypatch.setattr(staged.checks, "columns_after_contract", lambda *a: True)
    monkeypatch.setattr(staged.checks, "app_smoke", lambda ctx, role, stage: state.log.check(
        f"{stage}.{role}_smoke", state.apps[role].alive(), app_version=role,
        outcome=None if state.apps[role].alive() else "error"))
    return state


@pytest.mark.parametrize("scenario", ["rename-note", "drop-column"])
@pytest.mark.parametrize("crash, stage", [
    (("new", ("stop", "old")), "retire"),
    (("new", ("sql", RUN_DB, tuple(CONTRACT))), "contract"),
    (("old", ("sql", RUN_DB, tuple(EXPAND))), "expand"),
    (("old", ("start", "new")), "deploy"),
    (("old", ("stop", "new")), "rollback"),
])
def test_an_app_that_crashes_is_an_error_not_a_skipped_smoke_test(
        smoke, tmp_path, monkeypatch, scenario, crash, stage):
    smoke.crash, smoke.log = crash, RunLog("t", root=tmp_path)
    result = staged.run(smoke.log, plan(*FULL), None, scenario=scenario)
    outcomes = {c["name"]: c["outcome"] for c in smoke.log.checks}
    assert outcomes[f"{stage}.{crash[0]}_smoke"] == "error"
    assert not result["ok"]


def test_an_app_that_should_not_be_running_is_not_smoke_tested(smoke, tmp_path):
    """The new app is not deployed yet at retire and contract; the old one is retired at deploy."""
    smoke.log = RunLog("t", root=tmp_path)
    staged.run(smoke.log, plan(*FULL[:2], RETIRE, FULL[-1], DEPLOY), None, scenario="rename-note")
    smokes = [c["name"] for c in smoke.log.checks if c["name"].endswith("_smoke")]
    assert smokes == ["S0.old_smoke", "expand.old_smoke", "deploy.new_smoke"]


# --- which checks a run asks for. `world` replaces the checks, so the lists are the assertion ---

def asked(world, *names):
    return [c for c in world.checked if c[0] in names]


def test_a_rename_plan_checks_the_data_at_every_stage(world, run):
    assert run(*FULL)[0]["ok"]
    assert asked(world, "preservation", "columns_agree", "app_smoke") == [
        ("app_smoke", "old", "S0"), ("preservation", "note", "S0"),
        ("app_smoke", "old", "expand"), ("preservation", "note", "expand"),
        ("columns_agree", "backfill"), ("preservation", "customer_note", "backfill"),
        ("app_smoke", "new", "deploy"), ("app_smoke", "old", "deploy"),
        ("columns_agree", "deploy"), ("preservation", "customer_note", "deploy"),
        ("preservation", "note", "deploy"),
        ("preservation", "note", "rollback"), ("app_smoke", "old", "rollback"),
        ("app_smoke", "new", "rollback"),
        ("app_smoke", "new", "retire"),
        ("preservation", "customer_note", "contract"), ("app_smoke", "new", "contract")]


@pytest.mark.parametrize("scenario, columns, expected", [
    ("backfill-then-required", ["id", "note", "marketing_opt_in"], [
        ("snapshot_columns", ()), ("preservation", "note", "S0"),
        ("preservation", "note", "expand"),
        ("preservation", "note", "backfill"),
        ("not_null", "backfill", "marketing_opt_in"),
        ("preservation", "note", "deploy"), ("not_null", "deploy", "marketing_opt_in"),
        ("preservation", "note", "contract"), ("not_null", "contract", "marketing_opt_in"),
        ("columns_after_contract", "contract", ("marketing_opt_in",), ())]),
    ("unique-last-name", ["id", "note", "last_name"], [
        ("snapshot_columns", ("last_name",)), ("preservation", "note", "S0"),
        ("preservation", "note", "expand"), ("unchanged", "expand", "last_name"),
        ("preservation", "note", "backfill"), ("unchanged", "backfill", "last_name"),
        ("preservation", "note", "deploy"), ("unchanged", "deploy", "last_name"),
        ("preservation", "note", "contract"), ("unchanged", "contract", "last_name"),
        ("columns_after_contract", "contract", (), ())]),
    ("move-columns", ["id", "note", "language_code"], [
        ("snapshot_columns", ()), ("preservation", "note", "S0"),
        ("preservation", "note", "expand"),
        ("preservation", "note", "backfill"),
        ("moved", "backfill", PROFILE), ("tables_agree", "backfill", PROFILE),
        ("preservation", "note", "deploy"),
        ("moved", "deploy", PROFILE), ("tables_agree", "deploy", PROFILE),
        ("preservation", "note", "contract"),
        ("moved", "contract", PROFILE), ("tables_agree", "contract", PROFILE),
        ("columns_after_contract", "contract", (), ("note", "language_code"))]),
])
def test_other_scenarios_check_their_own_data_rules(world, run_scenario, scenario, columns,
                                                     expected):
    world.column_names = columns
    run_scenario(scenario, *FULL[:3], RETIRE, FULL[-1])
    assert asked(world, "snapshot_columns", "preservation", *DATA_CHECKS) == expected


@pytest.mark.parametrize("stage, missing, check", [
    ("expand", "note", "expand.old_column_present"),
    ("backfill", "customer_note", "backfill.both_columns_present"),
])
def test_a_rename_stage_that_lost_a_column_fails(world, run, stage, missing, check):
    world.column_names = [c for c in ["id", "note", "customer_note"] if c != missing]
    result, checks = run(*FULL)
    assert checks[check]["outcome"] == "fail" and not result["ok"]


TESTER = {"provenance": "agent:m",
          "checks": ["old_write_new_read", "old_write_old_read", "no_such_case"],
          "custom_cases": [{"id": "mine", "steps": [{"app": "old", "op": "read", "user": "A"}]}]}


@pytest.mark.parametrize("scenario, tests, added", [
    ("rename-note", None, []),
    ("rename-note", {"provenance": "agent:m", "checks": [], "custom_cases": []}, []),
    # Each scenario already requires one of the two known cases. It stays the runner's own.
    ("rename-note", TESTER, ["old_write_old_read", "tester.mine"]),
    ("drop-column", TESTER, ["old_write_new_read", "tester.mine"]),
])
def test_a_testers_cases_are_added_to_the_mandatory_ones(world, run_scenario, scenario, tests,
                                                          added):
    world.column_names = ["id", "note", "customer_note"]
    run_scenario(scenario, *FULL[:3], RETIRE, tests=tests)
    ran = [(case, provenance) for _, case, _, provenance in asked(world, "run_case")]
    mandatory = [(case, "manual") for case in scenarios.get(scenario).cases]
    assert mandatory and ran == mandatory + [(case, "agent:m") for case in added]


@pytest.mark.parametrize("outcome", ["fail", "refused", "error"])
def test_every_outcome_except_pass_fails_the_run(world, tmp_path, monkeypatch, outcome):
    log = RunLog("t", root=tmp_path)
    monkeypatch.setattr(staged.checks, "columns_agree", lambda ctx, sid: log.check(
        f"{sid}.columns_agree", False, outcome=outcome))
    report = runner_api.execute_plan(plan(*FULL[:3], RETIRE), scenario="rename-note",
                                     run_context=runner_api.RunContext(log))
    assert (report.ok, report.verdict) == (False, outcome)
    assert {c["name"] for c in report.failed_checks} == {"backfill.columns_agree",
                                                         "deploy.columns_agree"}


def test_no_rollback_stage_means_no_reverse(world, run):
    assert run(*[s for s in FULL if s is not ROLLBACK])[0]["ok"]
    assert manage_calls(world) == [("sqlmigrate", "account", TARGET), migrate(TARGET)]


def test_a_failed_migrate_halts_and_cleans_up(world, run):
    world.replies[migrate(TARGET)] = done(1, stderr="boom")
    result, checks = run(*FULL)
    assert (result["halted"], result["halted_step"]) == ("django migrate failed", "deploy")
    assert checks["deploy.django_migrate"]["error"] == "boom"
    assert ("start", "new") not in world.trace
    assert world.trace[-2:] == [("stop", "old"), ("drop", RUN_DB)]


def test_an_irreversible_migration_fails_but_rolls_forward(world, run):
    world.replies[migrate(scenarios.PREVIOUS_MIGRATION)] = done(1, stderr="irreversible")
    result, checks = run(*FULL)
    assert not result["ok"]
    assert checks["rollback.migration_reversible"]["error"] == "irreversible"
    assert checks["rollback.migration_reapplied"]["status"] == "PASS"
    assert result["halted_step"] == "contract"   # an earlier failure blocks the contract
    assert ("sql", RUN_DB, tuple(CONTRACT)) not in world.trace


def test_schema_changing_sqlmigrate_fails_a_state_only_deploy(world, run):
    world.replies["sqlmigrate", "account", TARGET] = done(stdout="alter table account_user ...")
    _, checks = run(*FULL)
    assert checks["deploy.django_migration_is_state_only"]["status"] == "FAIL"


@pytest.mark.parametrize("migration", ["state_only", "apply"])
def test_a_failed_sqlmigrate_is_an_error_and_never_deploys(world, run, migration):
    world.replies["sqlmigrate", "account", TARGET] = done(1, stderr="cannot load migration")
    result, checks = run(*[{**s, "migration": migration} if s is DEPLOY else s for s in FULL])
    assert not result["ok"]
    assert (result["halted"], result["halted_step"]) == ("django sqlmigrate failed", "deploy")
    check = checks["deploy.sqlmigrate"]
    assert (check["outcome"], check["exit"]) == ("error", 1)
    assert check["error"] == "cannot load migration"
    assert "deploy.django_migration_is_state_only" not in checks
    assert manage_calls(world) == [("sqlmigrate", "account", TARGET)]
    assert ("start", "new") not in world.trace
    assert world.trace[-2:] == [("stop", "old"), ("drop", RUN_DB)]


def test_a_successful_sqlmigrate_adds_no_check(world, run):
    _, checks = run(*FULL)
    assert "deploy.sqlmigrate" not in checks
    assert checks["deploy.django_migration_is_state_only"]["outcome"] == "pass"


def test_contract_sql_never_runs_while_the_old_app_is_up(world, run):
    result, checks = run(sql("expand", EXPAND), DEPLOY, sql("contract", CONTRACT), RETIRE)
    assert checks["retirement_gate"]["status"] == "FAIL"
    assert result["halted_step"] == "contract"
    assert ("sql", RUN_DB, tuple(CONTRACT)) not in world.trace
    assert world.trace[-1] == ("drop", RUN_DB)


def test_a_failed_check_rejects_a_plan_that_ran_every_stage(world, run):
    """The contract comes last, so no later gate stops the run: only the verdict can."""
    keeps_note = sql("contract", ["ALTER TABLE account_user ALTER COLUMN note DROP NOT NULL"])
    result, checks = run(*FULL[:-1], keeps_note)
    assert checks["contract.old_column_removed"]["outcome"] == "fail"
    assert result["completed_all_stages"] and result["halted"] is None
    assert not result["ok"] and result["recommendation"] == "reject"
    assert [c["name"] for c in result["failed_checks"]] == ["contract.old_column_removed"]


def test_a_lost_connection_ends_the_run_and_still_drops_the_database(world, run):
    world.sql_error = db.psycopg.OperationalError("server closed the connection")
    with pytest.raises(db.psycopg.OperationalError):
        run(*FULL)
    assert world.trace[-1] == ("drop", RUN_DB)


# --- tickets: a state_only deploy is judged from the database schema, not from sqlmigrate text ---

TICKETS_PLAN = json.loads(
    (PROPOSALS / "scripted" / "tickets-rename-memo" / "staged.json").read_text())
TICKETS_SQLMIGRATE = ("sqlmigrate", "tickets", "0002_rename_memo")
TICKETS_MIGRATE = ("migrate", "tickets", "0002_rename_memo")
STATE_ONLY = "deploy_new.django_migration_is_state_only"
SCHEMA = {"table public.tickets_ticket": "a", "index public.tickets_ticket_pkey": "b"}


@pytest.fixture
def tickets(world, tmp_path, monkeypatch):
    """Run the bundled plan with these schema reads; the ticket checks themselves are left out."""
    class Tickets(staged._TicketsRun):
        def __init__(self, sc):
            super().__init__(sc)
            self.server = staged.AppServer
            del self.introspect   # use the method below

        def introspect(self, log, dbname):
            if world.lost:
                raise db.psycopg.OperationalError("lost")
            log.scope["schema_state"] = {"known": True}

        def template(self, strict, rows):
            return nullcontext("tickets_seed")

        def migrations(self):
            return DjangoMigrationEngine(world.manage, "tickets", "0001_initial")

        def start(self, log, dbname, sc, new_version, servers, template_db, database):
            servers["old"].start()
            return record_checks.Context(log, dbname, servers, self.reader, False, {}, len(log.checks))

        def after_sql(self, *a):
            pass
        deployed = retired = finish = after_sql

    monkeypatch.setattr(staged, "_TicketsRun", Tickets)

    def go(*reads, stages=TICKETS_PLAN["stages"]):
        reads = list(reads)

        class Database:
            run_guarded, columns = world.run_guarded, world.columns

            def schema_objects(self, dbname, ignore_tables=()):
                world.trace.append(("schema", dbname, ignore_tables))
                found = reads.pop(0)
                if isinstance(found, Exception):
                    world.lost = True
                    raise found
                return found

        log = RunLog("t", root=tmp_path)
        result = staged.run(log, {**TICKETS_PLAN, "stages": stages}, None,
                            scenario="tickets-rename-memo", database=Database())
        assert reads == []
        return result, log.checks
    return go


def state_only_check(checks):
    found = [c for c in checks if c["name"] == STATE_ONLY]
    assert len(found) == 1
    return found[0]


def contract_ran(world):
    return any(t[0] == "sql" and "DROP COLUMN" in " ".join(t[2]) for t in world.trace)


def test_tickets_reads_the_schema_around_migrate_and_passes_unchanged(world, tickets):
    # The text alone would have failed the old keyword check.
    world.replies[TICKETS_SQLMIGRATE] = done(stdout="-- ALTER nothing")
    result, checks = tickets(SCHEMA, dict(SCHEMA))
    check = state_only_check(checks)
    assert result["ok"] and contract_ran(world)
    assert (check["outcome"], check["app_id"], check["step_id"]) == ("pass", "tickets", "deploy_new")
    assert check["observed"] == {"alters_schema": False, "read_before": True, "read_after": True,
                                 "added": [], "removed": [], "changed": []}
    read = ("schema", RUN_DB, ("public.django_migrations",))
    first = world.trace.index(read)
    assert world.trace[first - 1:first + 4] == [
        ("manage", "tickets-new", TICKETS_SQLMIGRATE, RUN_DB), read,
        ("manage", "tickets-new", TICKETS_MIGRATE, RUN_DB), read, ("start", "new")]


@pytest.mark.parametrize("after, changes", [
    ({**SCHEMA, "index public.extra": "c"}, {"added": ["index public.extra"]}),
    ({}, {"removed": sorted(SCHEMA)}),
    ({**SCHEMA, "table public.tickets_ticket": "z"}, {"changed": ["table public.tickets_ticket"]}),
], ids=["added", "removed", "changed"])
def test_a_tickets_schema_change_fails_and_blocks_the_contract(world, tickets, after, changes):
    result, checks = tickets(SCHEMA, after)   # sqlmigrate prints nothing
    check = state_only_check(checks)
    assert (check["outcome"], check["observed"]["alters_schema"]) == ("fail", True)
    assert {k: check["observed"][k] for k in ("added", "removed", "changed")} == {
        "added": [], "removed": [], "changed": [], **changes}
    assert not result["ok"] and result["halted_step"] == "contract" and not contract_ran(world)


@pytest.mark.parametrize("reads, before, migrated", [
    ([RuntimeError("secret")], False, False),
    ([SCHEMA, RuntimeError("secret")], True, True),
], ids=["before", "after"])
def test_an_unread_tickets_schema_is_an_error_and_halts(world, tickets, reads, before, migrated):
    result, checks = tickets(*reads)
    check = state_only_check(checks)
    assert (check["outcome"], check["schema_state"]) == ("error", None)   # unknown, not stale
    assert check["error"] == "schema not compared: RuntimeError"   # not the server's message
    assert check["observed"] == {"alters_schema": None, "read_before": before, "read_after": False}
    assert not result["ok"] and result["halted_step"] == "deploy_new"
    assert (TICKETS_MIGRATE in manage_calls(world)) is migrated
    assert ("start", "new") not in world.trace and not contract_ran(world)


def test_a_failed_tickets_migrate_stays_the_only_failure(world, tickets):
    world.replies[TICKETS_MIGRATE] = done(1, stderr="boom")
    result, checks = tickets(SCHEMA, RuntimeError("secret"))
    assert [c["name"] for c in checks if c["status"] == "FAIL"] == ["deploy_new.django_migrate"]
    assert result["halted"] == "django migrate failed"


def test_an_apply_deploy_of_tickets_reads_no_schema(world, tickets):
    result, checks = tickets(stages=[
        {"id": "deploy_new", "kind": "deploy_new", "migration": "apply"},
        {"id": "retire_old", "kind": "retire_old"}])
    assert result["ok"] and STATE_ONLY not in [c["name"] for c in checks]


def test_the_schema_reader_refuses_other_databases():
    with pytest.raises(db.GuardError):
        PostgresAdapter().schema_objects("migproto_seed")


# --- the adapters ---

def test_the_staged_path_uses_the_injected_backend(world, run):
    calls = []

    class Database:
        def run_guarded(self, dbname, statements):
            calls.append("run_guarded")
            return [{"sql": s, "rowcount": 0} for s in statements]

        def columns(self, dbname, table):
            calls.append("columns")
            return ["id", "note", "customer_note"]

    class Migrations:
        def sqlmigrate(self, version, migration, dbname):
            calls.append("sqlmigrate")
            return done()

        def apply_migration(self, version, migration, dbname, log_path):
            calls.append("apply")
            return done()

        def reverse_to_previous(self, version, dbname, log_path):
            calls.append("reverse")
            return done()

    run(*FULL, database=Database(), migrations=Migrations())
    assert calls == ["run_guarded", "columns", "run_guarded", "columns", "sqlmigrate", "apply",
                     "columns", "reverse", "apply", "run_guarded", "columns"]
    assert not [t for t in world.trace if t[0] in ("sql", "columns", "manage")]
    assert world.trace[-1] == ("drop", RUN_DB)   # cleanup stays with the runner


@pytest.mark.parametrize(("dbname", "statement"), [
    ("migproto_seed", "SELECT 1"), ("postgres", "SELECT 1"),
    (RUN_DB, "DROP TABLE account_user")])
def test_the_postgres_adapter_keeps_both_guards(monkeypatch, dbname, statement):
    def no_connection(*a, **k):
        raise AssertionError("the guard must refuse before connecting")
    monkeypatch.setattr(db, "connect", no_connection)
    with pytest.raises(db.GuardError):
        PostgresAdapter().run_guarded(dbname, ["SELECT 1", statement])


def test_the_django_engine_only_reverses_to_its_fixed_migration(tmp_path):
    calls = []
    engine = DjangoMigrationEngine(lambda *a: calls.append(a) or done(3), "tickets", "0001_initial")
    log = tmp_path / "x.log"
    assert engine.sqlmigrate("v2", "0002_x", RUN_DB).returncode == 3
    engine.apply_migration("v2", "0002_x", RUN_DB, log)
    engine.reverse_to_previous("v2", RUN_DB, log)
    assert calls == [("v2", ["sqlmigrate", "tickets", "0002_x"], RUN_DB),
                     ("v2", ["migrate", "tickets", "0002_x"], RUN_DB, log),
                     ("v2", ["migrate", "tickets", "0001_initial"], RUN_DB, log)]
