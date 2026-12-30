"""Bind supported Tickets deployments and read evidence for the runner's rename checks."""

from dataclasses import dataclass

from ...core.runlog import MANUAL, RunLog
from ...databases.base import DatabaseAdapter, schema_changes
from ...databases.postgresql import db, records
from ...definitions import plans, scenarios
from ...definitions.migration import NullableTextRename

MIGRATION_LEDGER = "public.django_migrations"


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise plans.PlanError(f"tickets: {message}")


def validate(sc: scenarios.Scenario, plan: dict, tests: dict | None) -> None:
    """Only registered declarations, complete check sets and matching deployments may run."""
    try:
        scenarios.ticket_rename(sc.id)
        registered = scenarios.get_staged(sc.id)
    except KeyError as exc:
        raise plans.PlanError(f"unsupported Tickets scenario {sc.id!r}") from exc
    _require(sc == registered, f"scenario must match the registered {sc.id} declaration")
    _require(tests is None or (isinstance(tests, dict) and tests.get("checks") == []
                               and set(tests) <= {"checks", "provenance"}
                               and tests.get("provenance", MANUAL) == MANUAL),
             'extra checks are not supported; use {"checks": []}')

    plans.validate_plan(plan)
    stages = plan["stages"]
    kinds = [st["kind"] for st in stages]
    _require("rollback_check" not in kinds, "rollback_check is not supported")
    deploy, retire = kinds.index("deploy_new"), kinds.index("retire_old")
    _require(deploy < retire, "deploy_new must come before retire_old")
    mode = plans.deploy_migration(plan)
    _require(plans.deploy_variant(plan) == mode, "variant must match the migration mode")
    _require(mode in sc.variants, f"{sc.id} does not support {mode}")
    if mode == "apply":
        _require(kinds == ["deploy_new", "retire_old"],
                 "an apply plan is deploy_new then retire_old, without sql stages")
        return
    phases = [st.get("phase") if st["kind"] == "sql" else None for st in stages]
    _require("contract" in phases, "a state_only plan needs a contract stage")
    _require("expand" in phases[:deploy], "an expand stage must come before deploy_new")
    _require("backfill" not in phases[:phases.index("expand")], "backfill cannot precede expand")
    # A contract before retire_old is allowed here: the runner's retirement gate must refuse it.
    _require(not {"expand", "backfill"} & set(phases[phases.index("contract"):]),
             "expand and backfill cannot follow contract")


@dataclass(frozen=True)
class TicketRecords:
    rename: NullableTextRename

    def introspect(self, log: RunLog, dbname: str) -> dict:
        state = records.inspect_table(dbname, self.rename.table)
        try:
            mig = db.query(dbname, "SELECT name FROM django_migrations WHERE app = %s "
                                   "ORDER BY name DESC LIMIT 1", (self.rename.app,))
        except db.psycopg.errors.UndefinedTable:
            mig = []
        state.update(app_id=self.rename.app, tickets_migration=mig[0][0] if mig else None)
        log.scope["schema_state"] = state
        return state

    def values(self, dbname: str, column: str) -> tuple[list[tuple], str | None]:
        if column not in (self.rename.source, self.rename.target):
            raise ValueError(f"unexpected column {column!r}")
        return records.read_values(dbname, self.rename.table, self.rename.key, column)


def read_schema(database: DatabaseAdapter, dbname: str) -> tuple[dict | None, str | None]:
    """The run database's schema objects, or why they could not be read. The reason leaves out the
    server's message, which can quote definitions or connection details."""
    try:
        return database.schema_objects(dbname, (MIGRATION_LEDGER,)), None
    except Exception as exc:
        state = getattr(exc, "sqlstate", None)
        return None, type(exc).__name__ + (f" (SQLSTATE {state})" if state else "")


def state_only(ctx, sid: str, before: dict | None, after: dict | None,
               error: str | None = None) -> bool:
    """The deployed migration left the database schema as it was. An unread schema is an error."""
    if error is None and (before is None or after is None):
        error = "schema was not read"
    changes = None if error else schema_changes(before, after)
    altered = None if error else any(changes.values())
    return ctx.check(
        f"{sid}.django_migration_is_state_only", altered is False, app_version="new",
        outcome="error" if error else None,
        error=f"schema not compared: {error}" if error else None,
        msg="compares schema definitions just before and after the migration, without "
            f"{MIGRATION_LEDGER}; rows, permissions, policies, rules and comments are not checked",
        expected={"alters_schema": False},
        observed={"alters_schema": altered, "read_before": before is not None,
                  "read_after": after is not None, **(changes or {})})
