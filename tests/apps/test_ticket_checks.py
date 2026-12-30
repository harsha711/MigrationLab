"""Ticket checks against an in-memory table and fake applications. No database or HTTP."""

import copy
from dataclasses import replace

import pytest

from migproto.apps.tickets import ticket_checks
from migproto.databases.postgresql import db
from migproto.runner import record_checks as tc
from migproto.definitions import plans, scenarios
from migproto.core.runlog import RunLog

SEED = {1: "plain", 2: None, 3: "", 4: "Ünï ✓ 配達"}
EXPAND = {"id": "expand", "kind": "sql", "phase": "expand",
          "sql": ["ALTER TABLE tickets_ticket ADD COLUMN internal_memo text"]}
BACKFILL = {"id": "backfill", "kind": "sql", "phase": "backfill",
            "sql": ["UPDATE tickets_ticket SET internal_memo = memo"]}
DEPLOY = {"id": "deploy", "kind": "deploy_new", "migration": "state_only"}
APPLY = {"id": "deploy", "kind": "deploy_new", "migration": "apply"}
RETIRE = {"id": "retire", "kind": "retire_old"}
CONTRACT = {"id": "contract", "kind": "sql", "phase": "contract",
            "sql": ["ALTER TABLE tickets_ticket DROP COLUMN memo"]}
STAGED = [EXPAND, BACKFILL, DEPLOY, RETIRE, CONTRACT]
ROLLBACK = {"id": "back", "kind": "rollback_check"}


def plan(*stages):
    return {"plan_id": "p", "stages": copy.deepcopy(list(stages))}


def scenario(**changes):
    return replace(scenarios.get_staged("tickets-rename-memo"), **changes)


def start(log, version, servers):
    sc = scenario()
    reader = ticket_checks.TicketRecords(scenarios.ticket_rename(sc.id))
    sources = {"old": "hash-" + sc.old_version, "new": "hash-" + version}
    return tc.start(log, "run_db", sc, version, servers, "tickets_seed", reader, sources)


class Table:
    """tickets_ticket: `sync` mirrors writes the way a plan's triggers would."""

    def __init__(self, seed=SEED):
        self.rows = {pk: {"memo": v} for pk, v in seed.items()}
        self.columns = {"id": ("integer", "NO"), "memo": ("text", "YES")}
        self.key, self.sync = [("id",)], False

    def add(self):
        self.columns["internal_memo"] = ("text", "YES")
        for row in self.rows.values():
            row["internal_memo"] = None

    def backfill(self):
        for row in self.rows.values():
            row["internal_memo"] = row["memo"]

    def drop(self, column):
        self.columns.pop(column, None)
        for row in self.rows.values():
            row.pop(column, None)

    def put(self, pk, column, value):
        if column not in self.columns:
            raise RuntimeError(f"HTTP 500: no column {column}")
        row = self.rows.setdefault(pk, {c: None for c in self.columns if c != "id"})
        row[column] = value
        if self.sync:
            row.update({c: value for c in row})

    def query(self, dbname, sql, params=None):
        if not isinstance(sql, str):
            sql = sql.as_string()
        if "information_schema" in sql:
            return [(c, t, n, None) for c, (t, n) in self.columns.items()]
        if "indisprimary" in sql:
            return self.key
        if "pg_trigger" in sql:
            return []
        if "django_migrations" in sql:
            return [("0001_initial",)]
        column = sql.split()[2].strip('"')
        if column not in self.columns:
            raise db.psycopg.errors.UndefinedColumn(f'column "{column}" does not exist')
        return [(pk, row[column]) for pk, row in sorted(self.rows.items())]


class Server:
    def __init__(self, table, column, alive=False):
        self.table, self.column, self.up = table, column, alive

    def alive(self):
        return self.up

    def read(self, pk):
        if self.column not in self.table.columns:
            raise RuntimeError("HTTP 500")
        return self.table.rows[pk][self.column]

    def write(self, pk, value):
        self.table.put(pk, self.column, value)

    def create(self, value):
        pk = max(self.table.rows, default=0) + 1
        self.table.put(pk, self.column, value)
        return pk


class Run:
    def __init__(self, tmp_path, monkeypatch, seed=SEED, version="tickets-new", table=None):
        self.table = table or Table(seed)
        monkeypatch.setattr(db, "query", self.table.query)
        self.log = RunLog("tickets", tmp_path)
        self.old = Server(self.table, "memo", True)
        self.new = Server(self.table, "internal_memo")
        self.ctx = start(self.log, version, {"old": self.old, "new": self.new})

    def expand(self, sync=True):
        self.table.add()
        self.table.sync = sync
        tc.after_sql(self.ctx, EXPAND)

    def backfill(self):
        self.table.backfill()
        tc.after_sql(self.ctx, BACKFILL)

    def deploy(self):
        self.new.up = True
        tc.deployed(self.ctx, "deploy")

    def retire(self):
        self.old.up = False
        tc.retired(self.ctx, "retire")

    def contract(self):
        self.table.drop("memo")
        tc.after_sql(self.ctx, CONTRACT)

    def until(self, last):
        for step in ("expand", "backfill", "deploy", "retire", "contract"):
            getattr(self, step)()
            if step == last:
                return self
        raise AssertionError(last)

    def outcomes(self, *wanted):
        return {c["name"]: c["outcome"] for c in self.log.checks
                if c["outcome"] in (wanted or ("fail", "error", "refused", "skipped"))}


@pytest.fixture
def make(tmp_path, monkeypatch):
    return lambda **kw: Run(tmp_path, monkeypatch, **kw)


# --- validate ---------------------------------------------------------------------------------

@pytest.mark.parametrize("stages", [
    STAGED, [APPLY, RETIRE], [EXPAND, DEPLOY, BACKFILL, RETIRE, CONTRACT],
    [EXPAND, BACKFILL, DEPLOY, CONTRACT, RETIRE],   # premature: left to the retirement gate
    [EXPAND, CONTRACT, DEPLOY, RETIRE],
])
@pytest.mark.parametrize("tests", [None, {"checks": []}, {"checks": [], "provenance": "manual"}])
def test_supported_plans(stages, tests):
    ticket_checks.validate(scenario(), plan(*stages), tests)


def test_the_declared_scenario_is_supported():
    ticket_checks.validate(scenarios.get_staged("tickets-rename-memo"), plan(*STAGED), None)


def test_changes_to_a_loaded_mapping_cannot_change_the_registered_requirement():
    sc = scenarios.get_staged("tickets-rename-description")
    sc.change["old_column"] = "memo"
    with pytest.raises(plans.PlanError, match="registered"):
        ticket_checks.validate(sc, plan(*STAGED), None)
    assert scenarios.get_staged(sc.id).change["old_column"] == "description"


def test_state_only_mapping_refuses_immediate_deployment():
    sc = scenarios.get_staged("tickets-rename-description")
    with pytest.raises(plans.PlanError, match="does not support apply"):
        ticket_checks.validate(sc, plan(APPLY, RETIRE), None)


@pytest.mark.parametrize("changes", [
    {"id": "rename-note"}, {"app_id": "saleor"}, {"app_id": None}, {"cases": ()},
    {"cases": ("old_write_new_read",)}, {"cases": (*tc.CASES, "clear_from_old")},
    {"cases": (*tc.CASES, "old_write_new_read")}, {"preserve": ()}, {"preserve": ("memo",)},
    {"present_after_contract": ()}, {"absent_after_contract": ()}, {"change": {}},
    {"change": {"table": "account_user"}}, {"old_version": "old"}, {"variants": {}},
    {"not_null": ("memo",)}, {"prepare_sql": ("SELECT 1",)}, {"rename_hooks": True},
])
def test_changed_or_shortened_scenario_is_refused(changes):
    with pytest.raises(plans.PlanError):
        ticket_checks.validate(scenario(**changes), plan(*STAGED), None)


@pytest.mark.parametrize("stages", [
    [], [EXPAND, BACKFILL, DEPLOY, RETIRE], [DEPLOY, RETIRE, CONTRACT],
    [EXPAND, RETIRE, DEPLOY, CONTRACT], [BACKFILL, EXPAND, DEPLOY, RETIRE, CONTRACT],
    [EXPAND, DEPLOY, RETIRE, CONTRACT, BACKFILL], [EXPAND, DEPLOY, ROLLBACK, RETIRE, CONTRACT],
    [EXPAND, APPLY, RETIRE, CONTRACT], [RETIRE, APPLY], [APPLY, ROLLBACK, RETIRE],
    [EXPAND, {**DEPLOY, "variant": "apply"}, RETIRE, CONTRACT],
])
def test_unsupported_plan_is_refused(stages):
    with pytest.raises(plans.PlanError):
        ticket_checks.validate(scenario(), plan(*stages), None)


@pytest.mark.parametrize("tests", [
    {}, [], {"checks": ["old_write_new_read"]}, {"checks": [], "custom_cases": []},
    {"checks": [], "provenance": "agent:x"},
])
def test_extra_checks_are_refused(tests):
    with pytest.raises(plans.PlanError):
        ticket_checks.validate(scenario(), plan(*STAGED), tests)


# --- complete runs ----------------------------------------------------------------------------

def test_correct_staged_run_passes_every_mandatory_check(make):
    run = make().until("contract")
    assert tc.finish(run.ctx) is True
    assert run.outcomes() == {}
    counts = run.log.checks[-1]["observed"]["counts"]
    assert set(counts) == {*tc.mandatory(run.ctx.reader.rename), "new_after_contract"} and min(counts.values()) > 0
    assert {None, ""} < set(run.ctx.expected.values())
    assert {pk: run.table.rows[pk]["internal_memo"] for pk in SEED} == SEED


def test_scope_names_the_application_sources_and_template(make):
    run = make()
    record = run.log.checks[-1]
    assert record["app_id"] == "tickets" and record["app_commit"] is None
    assert record["app_sources"] == {"old": "hash-tickets-old", "new": "hash-tickets-new"}
    assert record["schema_state"]["table"] == "tickets_ticket"
    assert record["database_snapshot_id"].startswith("tickets:")
    assert '"template_db": "tickets_seed"' in (run.log.dir / "events.jsonl").read_text()


def test_immediate_rename_is_an_observed_failure(make):
    run = make(version="tickets-immediate")
    run.table.backfill()
    run.table.columns["internal_memo"] = ("text", "YES")
    run.table.drop("memo")
    run.deploy()
    failed = run.outcomes()
    assert failed["case.old_write_new_read"] == failed["case.new_write_old_read"] == "fail"
    assert failed["deploy.preservation.memo"] == "fail"
    run.retire()
    assert tc.finish(run.ctx) is False
    assert "error" not in run.outcomes().values()   # the verdict stays a failure of the plan


def test_copy_without_sync_fails_cross_version_and_data_checks(make):
    run = make()
    run.expand(sync=False)
    run.backfill()
    run.deploy()
    failed = run.outcomes()
    assert {f"case.{c}" for c in tc.CASES} <= set(failed)
    assert {"deploy.preservation.memo", "deploy.preservation.internal_memo"} <= set(failed)


# --- a check that tests nothing never passes --------------------------------------------------

def test_empty_seed_is_an_error(make):
    run = make(seed={}).until("contract")
    assert tc.finish(run.ctx) is False
    assert run.outcomes()["S0.seed_not_empty"] == "error"
    assert run.outcomes()["final.preservation.internal_memo"] == "error"


def test_missing_table_is_recorded_not_raised(make):
    table = Table({})
    table.columns, table.key = {}, []
    run = make(table=table)
    failed = run.outcomes()
    assert failed["S0.columns"] == "fail" and failed["start_state.equivalent"] == "error"
    assert run.log.scope["database_snapshot_id"] is None


@pytest.mark.parametrize("step, lost", [
    ("deploy", "case.old_write_new_read"), ("retire", "new_after_retire"),
    ("contract", "new_after_contract"),
])
def test_mandatory_check_that_never_ran_is_an_error(make, step, lost):
    run = make()
    for name in ("expand", "backfill", "deploy", "retire", "contract"):
        if name != step:
            getattr(run, name)()
    run.table.drop("memo")
    assert tc.finish(run.ctx) is False
    record = run.log.checks[-1]
    assert record["name"] == "mandatory_checks_ran" and record["outcome"] == "error"
    assert lost in record["observed"]["not_run"]


def test_skipped_check_is_an_error(make):
    run = make().until("contract")
    run.log.skip("case.extra", "not applicable")
    assert tc.finish(run.ctx) is False
    assert run.log.checks[-1]["observed"]["skipped"] == ["case.extra"]


def test_checks_of_an_earlier_attempt_do_not_count(make):
    run = make().until("contract")
    run.log.set_attempt(2)
    assert tc.finish(run.ctx) is False
    assert "case.old_write_new_read" in run.log.checks[-1]["observed"]["not_run"]


# --- single faults ----------------------------------------------------------------------------

@pytest.mark.parametrize("damage", [
    lambda t: t.rows[2].update(internal_memo=""),        # null became empty
    lambda t: t.rows[3].update(internal_memo=None),      # empty became null
    lambda t: t.rows[4].update(internal_memo="Uni"),
    lambda t: t.rows.pop(1),
    lambda t: t.rows.update({99: {"memo": None, "internal_memo": None}}),
])
def test_changed_lost_or_added_row_fails(make, damage):
    run = make().until("retire")
    damage(run.table)
    run.contract()
    assert run.outcomes()["contract.preservation.internal_memo"] == "fail"
    assert tc.finish(run.ctx) is False


@pytest.mark.parametrize("damage", [
    lambda t: t.drop("internal_memo"),
    lambda t: t.columns.update(internal_memo=("text", "NO")),
    lambda t: t.columns.update(internal_memo=("character varying", "YES")),
    lambda t: t.key.clear(),
])
def test_missing_or_wrong_schema_fails(make, damage):
    run = make().until("retire")
    damage(run.table)
    run.contract()
    assert run.outcomes()["contract.columns"] == "fail"


def test_backfill_without_the_new_column_fails(make):
    run = make()
    tc.after_sql(run.ctx, BACKFILL)
    assert {"backfill.columns", "backfill.preservation.internal_memo"} <= set(run.outcomes())


def test_old_column_left_after_contract_fails(make):
    run = make().until("retire")
    tc.after_sql(run.ctx, CONTRACT)
    assert run.outcomes() == {"contract.columns": "fail"}


def test_old_application_still_running_fails(make):
    run = make().until("deploy")
    tc.retired(run.ctx, "retire")
    assert run.outcomes() == {"retire.old_stopped": "fail"}


@pytest.mark.parametrize("app", ["old", "new"])
def test_stopped_application_is_an_error_not_a_skip(make, app):
    run = make().until("backfill")
    run.new.up = True
    getattr(run, app).up = False
    tc.deployed(run.ctx, "deploy")
    assert {run.outcomes()[f"case.{c}"] for c in tc.CASES} == {"error"}


def test_new_application_broken_after_contract_fails(make):
    run = make().until("retire")

    def broken(*_):
        raise ConnectionError("HTTP 500")
    run.new.write = broken
    run.contract()
    assert run.outcomes() == {"contract.new_write": "fail"}


@pytest.mark.parametrize("returned", [None, "5", True, 1])
def test_create_must_return_a_new_id(make, returned):
    run = make().until("backfill")
    run.new.create = lambda value: returned
    run.deploy()
    assert run.outcomes()["case.new_create_old_read"] == "fail"


def test_different_start_snapshot_is_an_error(make):
    run = make()
    run.log.start_states["other/a1"] = "tickets:other"
    start(run.log, "tickets-new", run.ctx.servers)
    assert run.outcomes()["start_state.equivalent"] == "error"


def test_lost_database_connection_is_not_a_plan_failure(make, monkeypatch):
    run = make()

    def lost(*_):
        raise db.psycopg.OperationalError("connection lost")
    monkeypatch.setattr(db, "query", lost)
    with pytest.raises(db.psycopg.OperationalError):
        tc.after_sql(run.ctx, EXPAND)
