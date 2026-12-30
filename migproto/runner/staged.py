"""Execute a staged migration plan against two live app versions; decide pass/fail here.

Callers outside the runner use `runner_api.execute_plan`, which wraps `run`.
Which schema change is under review comes from a scenario (migproto/definitions/scenarios.py); the
default, `rename-note`, keeps the original rename-specific checks unchanged.
"""

import hashlib
import re
import time
from contextlib import ExitStack, nullcontext

from ..apps.saleor import scope
from ..databases.postgresql import db
from ..definitions import merge_state, plans, scenarios
from . import checks, record_checks, strict as strict_checks
from ..databases.base import DatabaseAdapter
from ..databases.postgresql.adapter import PostgresAdapter
from .migration_engine import DjangoMigrationEngine, MigrationEngine
from ..core.config import PORTS, SEED_DB
from ..core.runlog import MANUAL, SCOPE_KEYS, RunLog
from ..apps.saleor.saleor_app import AppServer, manage, port_open
from .traffic import TAKE_TURNS_ABOVE, big_template, large_run

FAILED_OUTCOMES = ("fail", "refused", "error")
POSTGRES = PostgresAdapter()
_ASCII_RUN_ID = re.compile(r"[A-Za-z0-9._-]+")


def _database_label(plan_id: str) -> str:
    """Keep the label safe in both a PostgreSQL identifier and a connection URL."""
    if _ASCII_RUN_ID.fullmatch(plan_id):
        return f"staged_{plan_id}".lower()[:30]
    digest = hashlib.sha256(plan_id.encode("utf-8")).hexdigest()
    return f"staged_{digest[:23]}"


def _run_stage_sql(dbname: str, stage: dict, database: DatabaseAdapter) -> list:
    if not stage.get("repeat_until_zero_rows"):
        return database.run_guarded(dbname, stage["sql"])
    results = []
    for i in range(10_000):
        batch = database.run_guarded(dbname, stage["sql"])
        results.append({"iteration": i, "rowcounts": [r["rowcount"] for r in batch]})
        if db.no_rows_left(batch):
            return results
    raise RuntimeError("backfill did not converge in 10000 iterations")


def _exec_sql_stage(log: RunLog, dbname: str, stage: dict, prov: str,
                    race=None, database: DatabaseAdapter = POSTGRES) -> tuple[bool, list]:
    """`race` (strict checks) says whether we closed the plan's connection ourselves: the stage
    then runs once more from its start, as an operator would do."""
    results = []
    try:
        try:
            results = _run_stage_sql(dbname, stage, database)
        except Exception as exc:
            if not (race and race.cut_off and db.lost(exc)):
                raise
            race.rerun = True
            log.event("interrupted", stage=stage["id"],
                      msg="connection closed on purpose; running the stage again")
            try:
                results = _run_stage_sql(dbname, stage, database)
            except Exception as again:
                race.rerun_error = str(again)
                raise
    except Exception as exc:
        log.check(f"stage.{stage['id']}.executes", False, provenance=prov, error=str(exc),
                  app_version="database", check_type="execution",
                  expected={"error": None}, observed={"error": str(exc)})
        if db.lost(exc):
            raise   # ends the run as ERROR: not a verdict on the plan
        return False, results
    batches = len(results) if stage.get("repeat_until_zero_rows") else None
    log.check(f"stage.{stage['id']}.executes", True, provenance=prov, batches=batches,
              app_version="database", check_type="execution",
              expected={"error": None}, observed={"error": None, "batches": batches})
    return True, results


def _fails(log: RunLog, start: int) -> int:
    return sum(c["status"] == "FAIL" for c in log.checks[start:])


def _introspect(log: RunLog, dbname: str) -> dict:
    state = scope.schema_state(dbname)
    log.scope["schema_state"] = state
    return state


def feedback_view(record: dict) -> dict:
    """A failed observation without the repeated scope keys (for results and planner feedback)."""
    return {k: v for k, v in record.items() if k not in SCOPE_KEYS}


def recommendation(ok: bool, plan: dict) -> str:
    """Runner-side reading of a result: accept as-is, staged rollout, or reject."""
    if not ok:
        return "reject"
    return "staged_rollout" if any(st["kind"] == "sql" for st in plan["stages"]) else "accept_as_is"


def _start_state(log: RunLog, dbname: str, new_version: str,
                 old_version: str = "old") -> str | None:
    """Record app identity and the starting snapshot. Returns an error message if this
    attempt does not start from the same snapshot as earlier attempts in the run."""
    log.scope["app_commits"] = {"old": scope.worktree_head(old_version),
                                "new": scope.worktree_head(new_version)}
    state = _introspect(log, dbname)
    snap = scope.snapshot_id(dbname, state)
    log.scope["database_snapshot_id"] = snap
    earlier = {a: s for a, s in log.start_states.items() if a != log.attempt_id}
    log.start_states[log.attempt_id] = snap
    log.event("start_state", template_db=SEED_DB, run_db=dbname, database_snapshot_id=snap,
              schema_state=state,
              apps={"old": scope.app_identity(old_version), "new": scope.app_identity(new_version)})
    differing = sorted(a for a, s in earlier.items() if s != snap)
    log.check("start_state.equivalent", not differing, app_version="database",
              check_type="execution",
              expected={"database_snapshot_id": sorted(set(earlier.values())) or [snap]},
              observed={"database_snapshot_id": snap, "differs_from": differing})
    if differing:
        return f"start state {snap} differs from earlier attempts {differing}"
    return None


def _after_sql_stage_rename(log, ctx, st, sid, cols) -> None:
    """Original rename-note checks after a SQL stage (unchanged)."""
    both = "note" in cols and "customer_note" in cols
    if st["phase"] == "expand":
        if not ctx.is_retired:
            checks.app_smoke(ctx, "old", sid)
        if "note" in cols:
            checks.preservation(ctx, "note", sid)
        else:   # the old version still needs it
            log.check(f"{sid}.old_column_present", False, app_version="database",
                      expected={"note_present": True}, observed={"note_present": False})
        if both and ctx.is_deployed:
            checks.columns_agree(ctx, sid)
    elif st["phase"] == "backfill":
        if both:
            checks.columns_agree(ctx, sid)
            checks.preservation(ctx, "customer_note", sid)
        else:
            log.check(f"{sid}.both_columns_present", False, columns=cols,
                      app_version="database",
                      expected={"columns": ["note", "customer_note"]},
                      observed={"columns": [c for c in cols if "note" in c]})
    elif st["phase"] == "contract":
        note_cols = [c for c in cols if "note" in c]
        log.check(f"{sid}.old_column_removed", "note" not in cols,
                  note_columns=note_cols, app_version="database",
                  expected={"note_present": False},
                  observed={"note_present": "note" in cols})
        if "customer_note" in cols:
            checks.preservation(ctx, "customer_note", sid)
        if ctx.is_deployed:
            checks.app_smoke(ctx, "new", sid)


def _data_checks(ctx, sc: scenarios.Scenario, sid: str, cols: list[str], phase: str) -> None:
    """Scenario data invariants for every column that exists at this point."""
    for col in sc.preserve:
        if col in cols:
            checks.preservation(ctx, col, sid)
    if phase in sc.not_null_phases:
        for col in sc.not_null:
            if col in cols:
                checks.not_null(ctx, sid, col)
    for col in sc.unchanged:
        if col in cols:
            checks.unchanged(ctx, sid, col)
    if sc.moved_to and phase != "expand":
        checks.moved(ctx, sid, sc.moved_to)
        if {"note", "language_code"} <= set(cols):
            checks.tables_agree(ctx, sid, sc.moved_to)


def _after_sql_stage(ctx, sc, st, sid, cols) -> None:
    if st["phase"] == "expand" and not ctx.is_retired:
        checks.app_smoke(ctx, "old", sid)
    _data_checks(ctx, sc, sid, cols, st["phase"])
    if st["phase"] == "contract":
        checks.columns_after_contract(ctx, sid, sc.present_after_contract,
                                      sc.absent_after_contract)
        if ctx.is_deployed:
            checks.app_smoke(ctx, "new", sid)


class _SaleorRun:
    compares_schema = False   # state_only is judged from the sqlmigrate text
    introspect = staticmethod(_introspect)

    @staticmethod
    def server(role, version, port, dbname, log_path):
        return AppServer(role, version, port, dbname, log_path)

    @staticmethod
    def rolled_back(ctx, sid):
        """The migration is reversed and the new app is stopped."""
        checks.preservation(ctx, "note", sid)
        if not ctx.is_retired:
            checks.app_smoke(ctx, "old", sid)

    @staticmethod
    def redeployed(ctx, sid):
        """The migration is applied again and the new app is back."""
        checks.app_smoke(ctx, "new", sid)

    @staticmethod
    def retired(ctx, sid):
        ctx.is_retired = True
        if ctx.is_deployed:
            checks.app_smoke(ctx, "new", sid)

    @staticmethod
    def template(strict, rows):
        return nullcontext(big_template(rows) if strict and rows else SEED_DB)

    @staticmethod
    def migrations():
        return DjangoMigrationEngine(manage, scenarios.APP_LABEL, scenarios.PREVIOUS_MIGRATION)

    @staticmethod
    def scope(log, dbname, new_version, sc):
        return _start_state(log, dbname, new_version, sc.old_version)

    def start(self, log, dbname, sc, new_version, servers, template_db, database):
        old = servers["old"]
        if sc.prepare_sql:
            # Scenario legacy data (manual SQL, guarded), created in this run database only.
            database.run_guarded(dbname, list(sc.prepare_sql))
            log.event("scenario_prepare", provenance=MANUAL, sql=list(sc.prepare_sql),
                      msg="legacy data for this scenario, created before the old app starts")
        old.start()
        ctx = checks.Context.create(log, dbname, servers,
                                    new_app_note_ops=sc.new_app_note_ops,
                                    languages=bool(sc.moved_to))
        if sc.merges:   # their notes change; strict_merge judges them
            for group in merge_state.groups(merge_state.snapshot(dbname).customers):
                for pk in group:
                    ctx.forget(pk)
        checks.snapshot_columns(ctx, sc.unchanged)
        checks.app_smoke(ctx, "old", "S0")
        checks.preservation(ctx, "note", "S0")
        return ctx

    def after_sql(self, log, ctx, sc, dbname, st, database):
        sid = st["id"]
        state = _introspect(log, dbname)
        cols = database.columns(dbname, "account_user")
        log.event("schema", stage=sid, note_columns=state["note_columns"],
                  triggers=state["triggers"], schema_state=state)
        if sc.rename_hooks:
            _after_sql_stage_rename(log, ctx, st, sid, cols)
        else:
            _after_sql_stage(ctx, sc, st, sid, cols)

    def deployed(self, log, ctx, sc, dbname, sid, tests, provenance, database):
        ctx.is_deployed = True
        checks.app_smoke(ctx, "new", sid)
        if not ctx.is_retired:
            checks.app_smoke(ctx, "old", sid)
        selected = list(dict.fromkeys(sc.cases))
        for cid in selected:
            checks.run_case(ctx, cid, checks.CATALOGUE[cid], provenance=MANUAL)
        tester_prov = (tests or {}).get("provenance", provenance)
        for cid in (tests or {}).get("checks", []):
            if cid in checks.CATALOGUE and cid not in selected:
                checks.run_case(ctx, cid, checks.CATALOGUE[cid], provenance=tester_prov)
            elif cid not in checks.CATALOGUE:
                log.event("tester_unknown_check", provenance=tester_prov, name=cid)
        for case in (tests or {}).get("custom_cases", []):
            checks.run_case(ctx, f"tester.{case['id']}", case["steps"],
                            provenance=tester_prov)
        cols = database.columns(dbname, "account_user")
        if sc.rename_hooks:
            # Staged rename plans have both columns here; an immediate rename (apply
            # plan) has already dropped `note`, so only compare columns that exist.
            if "customer_note" in cols:
                if "note" in cols:
                    checks.columns_agree(ctx, sid)
                checks.preservation(ctx, "customer_note", sid)
            if "note" in cols:
                checks.preservation(ctx, "note", sid)
        else:
            _data_checks(ctx, sc, sid, cols, "deploy")

    def finish(self, log, ctx, sc, dbname, plan):
        log.set_step("post_contract")
        demo = AppServer("old", sc.old_version, PORTS["old"], dbname,
                         log.dir / f"server-old-after-contract-{plan['plan_id']}.log")
        with ExitStack() as cleanup:
            cleanup.callback(demo.stop)
            demo.start()
            pk = next(iter(k for k in ctx.expected if ctx.expected[k]))
            r = demo.read_note(pk)
            log.event("observation", name="retired_old_after_contract", ok=r.ok, error=r.error,
                      msg="expected failure: old code cannot run after contract (why the gate exists)"
                      if sc.rename_hooks else
                      "old code started again after the rollout (informational, not a check)")


class _TicketsRun:
    compares_schema = True   # state_only is judged from the database, before and after migrate

    def __init__(self, sc):
        from ..apps.tickets import ticket_app, ticket_checks

        self.app = ticket_app
        self.checks = ticket_checks
        self.server = ticket_app.TicketServer
        self.old_version = sc.old_version
        self.reader = ticket_checks.TicketRecords(scenarios.ticket_rename(sc.id))
        self.introspect = self.reader.introspect

    def template(self, strict, rows):
        return self.app.seed_template(self.old_version)

    def migrations(self):
        return DjangoMigrationEngine(self.app.manage, "tickets", "0001_initial")

    def scope(self, log, dbname, new_version, sc):
        # Ticket checks bind source and database scope when they take their initial snapshot.
        return None

    def start(self, log, dbname, sc, new_version, servers, template_db, database):
        servers["old"].start()
        sources = {"old": self.app.source_hash(sc.old_version),
                   "new": self.app.source_hash(new_version)}
        return record_checks.start(log, dbname, sc, new_version, servers, template_db,
                                   self.reader, sources)

    def after_sql(self, log, ctx, sc, dbname, st, database):
        state = self.introspect(log, dbname)
        log.event("schema", stage=st["id"], schema_state=state)
        record_checks.after_sql(ctx, st)

    def deployed(self, log, ctx, sc, dbname, sid, tests, provenance, database):
        record_checks.deployed(ctx, sid)

    def retired(self, ctx, sid):
        record_checks.retired(ctx, sid)

    def finish(self, log, ctx, sc, dbname, plan):
        record_checks.finish(ctx)


def run(log: RunLog, plan: dict, tests: dict | None, provenance: str = "scripted",
        keep_db: bool = False, scenario: scenarios.Scenario | str | None = None,
        strict: bool = False, rows: int = 0, seed: int = 0, *,
        database: DatabaseAdapter = POSTGRES, migrations: MigrationEngine | None = None,
        app_id: str | None = None) -> dict:
    """Run one plan (see _run). Runs with many rows take turns (see traffic.large_run).
    `migrations` defaults to the scenario application's Django migration engine."""
    return _run(log, plan, tests, provenance, keep_db, scenario, strict, rows, seed,
                database, migrations, app_id)


def _run(log: RunLog, plan: dict, tests: dict | None, provenance: str, keep_db: bool,
         scenario: scenarios.Scenario | str | None, strict: bool, rows: int,
         seed: int, database: DatabaseAdapter, migrations: MigrationEngine | None,
         app_id: str | None) -> dict:
    """`strict` adds the checks of the scenario's page in research/scenarios/cases/ (see strict.for_scenario). With `rows` the
    table also gets that many synthetic customers, and scripted requests run during the plan.
    `seed` varies those customers' notes and the requests."""
    sc = scenario if isinstance(scenario, scenarios.Scenario) else None
    sid = sc.id if sc is not None else scenario
    selected_app = sc.app_id if sc is not None else app_id
    start = len(log.checks)
    log.set_step("validate")
    try:
        if sc is None:
            try:
                sc = scenarios.get_staged(scenario)
            except KeyError as exc:
                raise plans.PlanError(str(exc)) from exc
        sid, selected_app = sc.id, sc.app_id
        if selected_app not in ("saleor", "tickets"):
            raise plans.PlanError(f"unsupported application {selected_app!r}")
        if app_id is not None and app_id != selected_app:
            raise plans.PlanError(f"application {app_id!r} does not match scenario {sid!r} ({selected_app!r})")
        try:
            registered = scenarios.get_staged(sid)
        except KeyError as exc:
            raise plans.PlanError(str(exc)) from exc
        if registered.app_id != selected_app:
            raise plans.PlanError(f"application {selected_app!r} does not match scenario {sid!r}")
        plans.validate_plan(plan)
        plans.validate_tests(tests)
        migration = plans.deploy_migration(plan)
        try:
            variant = sc.variant(plans.deploy_variant(plan))
        except KeyError as exc:
            raise plans.PlanError(str(exc)) from exc
        if selected_app == "tickets":
            if strict or rows or seed or keep_db:
                raise plans.PlanError("tickets does not support strict, rows, seed, or keep_db")
            if any(st["kind"] == "rollback_check" for st in plan["stages"]):
                raise plans.PlanError("tickets does not support rollback_check")
            if tests is not None and tests != {"checks": []}:
                raise plans.PlanError('tickets only supports the tester proposal {"checks": []}')
            if sc.old_version != registered.old_version or variant != registered.variants.get(migration):
                raise plans.PlanError("tickets deployment variant does not match its migration mode")
            app = _TicketsRun(sc)
            app.checks.validate(sc, plan, tests)
            case = None
        else:
            app = _SaleorRun()
            case = strict_checks.for_scenario(sc)
            if strict and not case:
                raise ValueError(f"{sc.id} has no strict checks")
    except plans.PlanError as exc:
        log.check("plan.schema_valid", False, provenance=provenance, error=str(exc),
                  check_type="safety_gate", expected={"valid": True},
                  observed={"valid": False, "error": str(exc)})
        plan_id = plan.get("plan_id") if isinstance(plan, dict) else None
        try:
            plans.validate_plan_id(plan_id)
        except plans.PlanError:
            plan_id = None
        return {"ok": False, "plan_id": plan_id,
                "error": str(exc), "halted": f"plan rejected: {exc}", "halted_step": "validate",
                "completed_all_stages": False, "stages": [],
                "failed_checks": [feedback_view(c) for c in log.checks[start:]
                                  if c["outcome"] in FAILED_OUTCOMES],
                "run_db": None, "db_dropped": None, "scenario": sid,
                **({"app_id": selected_app, "template_db": None} if selected_app != "saleor" else {}),
                "recommendation": "reject"}
    new_version = variant.version
    log.event("scenario", provenance=MANUAL, scenario=sc.id, title=sc.title,
              deploy_migration=migration, new_version=new_version, old_version=sc.old_version,
              app_id=selected_app)
    log.check("plan.schema_valid", True, provenance=provenance, plan_id=plan["plan_id"],
              check_type="safety_gate", expected={"valid": True}, observed={"valid": True})
    log.write_json(f"plan-{plan['plan_id']}.json", plan)
    sql_dump = []
    for st in plan["stages"]:
        if st["kind"] == "sql":
            sql_dump.append(f"-- stage {st['id']} ({st['phase']})"
                            + (" [repeat until 0 rows]" if st.get("repeat_until_zero_rows") else ""))
            sql_dump.extend(s.rstrip().rstrip(";") + ";" for s in st["sql"])
    log.write(f"sql/plan-{plan['plan_id']}.sql", "\n".join(sql_dump) + "\n")

    with ExitStack() as cleanup:
        if strict and rows > TAKE_TURNS_ABOVE:
            cleanup.enter_context(large_run())
        template_db = cleanup.enter_context(app.template(strict, rows))
        return _execute(log, plan, tests, provenance, keep_db, sc, strict, rows, seed,
                        database, migrations if migrations is not None else app.migrations(),
                        start, migration, variant, app, case, template_db, cleanup)


def _execute(log, plan, tests, provenance, keep_db, sc, strict, rows, seed, database,
             migrations, start, migration, variant, app, case, template_db, cleanup):
    log.set_step("S0")
    dbname = db.new_run_db(_database_label(plan["plan_id"]), template_db)
    if not keep_db:
        cleanup.callback(db.drop, dbname)
    new_version = variant.version
    tag = scenarios.file_safe(new_version)
    old = app.server("old", sc.old_version, PORTS["old"], dbname,
                     log.dir / f"server-old-{plan['plan_id']}.log")
    cleanup.callback(old.stop)
    new = app.server("new", new_version, PORTS["new"], dbname,
                     log.dir / f"server-new-{plan['plan_id']}.log")
    cleanup.callback(new.stop)
    servers = {"old": old, "new": new}
    stage_log = []
    watch = None
    halted = app.scope(log, dbname, new_version, sc)
    halted_step = "S0" if halted else None
    if not halted:
        ctx = app.start(log, dbname, sc, new_version, servers, template_db, database)
        if strict:
            watch = case.Observer(log, ctx, plan, rows, seed)
            cleanup.callback(watch.close)

    for st in plan["stages"] if not halted else []:
        sid, kind = st["id"], st["kind"]
        t0 = time.monotonic()
        log.set_step(sid)
        log.event("stage", provenance=provenance, stage=sid, stage_kind=kind,
                  phase=st.get("phase"), description=st.get("description"))
        failures_before = _fails(log, start)

        if kind == "sql" and st["phase"] == "contract":
            if failures_before:
                halted = f"contract stage {sid} skipped: {failures_before} earlier check failures"
                log.check(f"stage.{sid}.preconditions", False, msg=halted,
                          app_version="database", check_type="safety_gate",
                          expected={"earlier_failures": 0},
                          observed={"earlier_failures": failures_before})
                halted_step = sid
                break
            old_alive = old.alive() or port_open(PORTS["old"])
            if not log.check("retirement_gate", not old_alive, stage=sid,
                             msg="old app must be stopped before contract SQL runs",
                             old_alive=old_alive, app_version="old",
                             check_type="safety_gate", expected={"old_alive": False},
                             observed={"old_alive": old_alive}):
                halted = f"contract stage {sid} refused: old app still running"
                halted_step = sid
                break

        if kind == "sql":
            with watch.during(st) if watch else nullcontext() as race:
                ok, _ = _exec_sql_stage(log, dbname, st, provenance, race, database)
            if not ok:
                halted = f"stage {sid} failed to execute"
                halted_step = sid
                break
            app.after_sql(log, ctx, sc, dbname, st, database)

        elif kind == "deploy_new":
            sqlm = migrations.sqlmigrate(new_version, variant.migration, dbname)
            log.write(f"sql/{tag}-{variant.migration[:4]}-sqlmigrate.sql", sqlm.stdout)
            if sqlm.returncode != 0:   # its output says nothing about the migration
                log.check(f"{sid}.sqlmigrate", False, exit=sqlm.returncode,
                          app_version="new", check_type="execution", outcome="error",
                          expected={"exit": 0}, observed={"exit": sqlm.returncode},
                          error=(sqlm.stderr or "")[-1500:])
                halted = "django sqlmigrate failed"
                halted_step = sid
                break
            compare = migration == "state_only" and app.compares_schema
            if compare:
                schema_before, unread = app.checks.read_schema(database, dbname)
                if unread:
                    app.checks.state_only(ctx, sid, None, None, unread)
                    halted = "schema could not be read before the migration"
                    halted_step = sid
                    break
            elif migration == "state_only":
                state_only = "ALTER" not in sqlm.stdout.upper()
                log.check(f"{sid}.django_migration_is_state_only", state_only,
                          provenance=MANUAL, sqlmigrate=sqlm.stdout.strip(), app_version="new",
                          expected={"alters_schema": False},
                          observed={"alters_schema": not state_only})
            else:
                log.event("observation", name=f"{sid}.migration_sql", provenance=MANUAL,
                          sqlmigrate=sqlm.stdout.strip(),
                          msg="deploy applies the new version's own migration SQL")
            mig = migrations.apply_migration(new_version, variant.migration, dbname,
                                             log.dir / f"migrate-{tag}-{plan['plan_id']}.log")
            migrated = mig.returncode == 0
            if compare:
                schema_after, unread = app.checks.read_schema(database, dbname)
            if compare and unread:   # reading again could raise before the error is recorded
                log.scope["schema_state"] = None
            else:
                app.introspect(log, dbname)
            if not log.check(f"{sid}.django_migrate", migrated, exit=mig.returncode,
                             app_version="new", check_type="execution",
                             expected={"exit": 0}, observed={"exit": mig.returncode},
                             error=None if migrated else (mig.stderr or "")[-1500:]):
                halted = "django migrate failed"
                halted_step = sid
                break
            if compare:
                app.checks.state_only(ctx, sid, schema_before, schema_after, unread)
                if unread:
                    halted = "schema could not be read after the migration"
                    halted_step = sid
                    break
            new.start()
            if watch:
                watch.app("new", True)
            app.deployed(log, ctx, sc, dbname, sid, tests, provenance, database)

        elif kind == "rollback_check":
            # Can the deployment be rolled back to the old version's schema and data?
            if watch:
                watch.app("new", False)
            new.stop()
            back = migrations.reverse_to_previous(
                new_version, dbname, log.dir / f"rollback-{tag}-{plan['plan_id']}.log")
            reversible = back.returncode == 0
            app.introspect(log, dbname)
            log.check(f"{sid}.migration_reversible", reversible, exit=back.returncode,
                      app_version="new", check_type="execution",
                      expected={"exit": 0}, observed={"exit": back.returncode},
                      error=None if reversible else (back.stderr or "")[-1500:])
            if reversible:
                app.rolled_back(ctx, sid)
            # Roll forward again so the rest of the plan runs against the deployed version.
            fwd = migrations.apply_migration(new_version, variant.migration, dbname,
                                             log.dir / f"reapply-{tag}-{plan['plan_id']}.log")
            if not log.check(f"{sid}.migration_reapplied", fwd.returncode == 0,
                             exit=fwd.returncode, app_version="new", check_type="execution",
                             expected={"exit": 0}, observed={"exit": fwd.returncode}):
                halted = "re-applying the migration after rollback failed"
                halted_step = sid
                break
            new.start()
            if watch:
                watch.app("new", True)
            app.redeployed(ctx, sid)

        elif kind == "retire_old":
            if watch:
                watch.before_retire()
                watch.app("old", False)
            old.stop()
            time.sleep(0.5)
            closed = not port_open(PORTS["old"])
            log.check(f"{sid}.old_unreachable", closed,
                      msg="old app process stopped and port closed", app_version="old",
                      expected={"port_open": False}, observed={"port_open": not closed})
            app.introspect(log, dbname)
            app.retired(ctx, sid)

        failed_here = _fails(log, start) - failures_before
        stage_log.append({"stage": sid, "kind": kind, "phase": st.get("phase"),
                          "failed_checks": failed_here,
                          "seconds": round(time.monotonic() - t0, 1)})

    done = {s["stage"] for s in stage_log}
    for st in plan["stages"]:
        if st["id"] not in done and st["id"] != halted_step:
            log.set_step(st["id"])
            log.skip(f"stage.{st['id']}.not_run", f"not run: {halted}",
                     app_version="database" if st["kind"] == "sql" else None)

    completed = halted is None and len(stage_log) == len(plan["stages"])
    if completed:
        app.finish(log, ctx, sc, dbname, plan)
        if sc.final_schema:
            checks.final_column_schema(log, database, dbname, sc.change["table"],
                                       sc.final_schema)
    if watch:
        log.set_step("strict")
        watch.finish(completed)
    failed = [c for c in log.checks[start:] if c["outcome"] in FAILED_OUTCOMES]
    ok = completed and not failed
    return {
        "ok": ok,
        "plan_id": plan["plan_id"],
        "completed_all_stages": completed,
        "halted": halted,
        "halted_step": halted_step,
        "stages": stage_log,
        "failed_checks": [feedback_view(c) for c in failed],
        "run_db": dbname,
        "db_dropped": not keep_db,
        "scenario": sc.id,
        "new_version": new_version,
        "template_db": template_db,
        **({"app_id": sc.app_id} if sc.app_id != "saleor" else {}),
        "recommendation": recommendation(ok, plan),
    }
