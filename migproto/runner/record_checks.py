"""Runner checks for a nullable text rename, independent of the client and database."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Protocol

from ..core.runlog import MANUAL, RunLog
from ..definitions.migration import NullableTextRename

# case -> (application that writes, operation); the other application must read the value back.
CASES = {"old_write_new_read": ("old", "write"), "new_write_old_read": ("new", "write"),
         "old_create_new_read": ("old", "create"), "new_create_old_read": ("new", "create")}


def mandatory(rename: NullableTextRename) -> tuple[str, ...]:
    return (*(f"case.{c}" for c in CASES), f"preservation.{rename.source}",
            f"preservation.{rename.target}", "old_stopped", "new_after_retire", "final_columns")


class RecordReader(Protocol):
    """Direct database observations for the table bound to this run."""

    @property
    def rename(self) -> NullableTextRename: ...

    def introspect(self, log: RunLog, dbname: str) -> dict: ...

    def values(self, dbname: str, column: str) -> tuple[list[tuple], str | None]: ...


@dataclass
class Context:
    log: RunLog
    dbname: str
    servers: dict
    reader: RecordReader
    immediate: bool
    sources: dict[str, str | None]
    first: int                       # index in log.checks where this run's record checks start
    seed_rows: int = 0
    expected: dict[int, str | None] = field(default_factory=dict)
    target: int | None = None        # row the write checks update; seeded rows stay untouched
    values_made: int = 0
    is_deployed: bool = False
    is_retired: bool = False

    def check(self, name: str, passed: bool, **data) -> bool:
        return self.log.check(name, passed, app_id=self.reader.rename.app, app_sources=self.sources, **data)


def _schema(ctx: Context, stage: str, present: tuple[str, ...], absent: tuple[str, ...] = (),
            mandatory: str | None = None) -> dict:
    state = ctx.reader.introspect(ctx.log, ctx.dbname)
    rename = ctx.reader.rename
    key = rename.key
    table_ok = state.get("table") == rename.table and state.get("table_exists") is True
    cols = state["columns"]
    wrong = {c: cols.get(c) for c in present if cols.get(c) != {"type": "text", "nullable": True}}
    still = [c for c in absent if c in cols]
    key_ok = (state["primary_key"] == [key]
              and cols.get(key, {}).get("type") in ("integer", "bigint"))
    ctx.check(f"{stage}.columns", table_ok and not wrong and not still and key_ok, app_version="database",
              mandatory=mandatory,
              expected={"table": rename.table, "nullable_text": list(present), "absent": list(absent),
                        "primary_key": [key]},
              observed={"missing_or_wrong": wrong, "still_present": still,
                        "table": state.get("table"), "table_exists": state.get("table_exists"),
                        "primary_key": state["primary_key"]})
    return state


def _preserved(ctx: Context, stage: str, column: str) -> bool:
    """The column holds exactly the expected value of every row, and there are no extra rows."""
    rows, error = ctx.reader.values(ctx.dbname, column)
    actual = dict(rows)
    missing = [pk for pk in ctx.expected if pk not in actual]
    extra = [pk for pk in actual if pk not in ctx.expected]
    wrong = [pk for pk in ctx.expected if pk in actual and actual[pk] != ctx.expected[pk]]
    duplicates = len(rows) - len(actual)
    nothing = not ctx.seed_rows or not ctx.expected
    return ctx.check(
        f"{stage}.preservation.{column}",
        not (nothing or error or missing or extra or wrong or duplicates),
        app_version="database", mandatory=f"preservation.{column}",
        outcome="error" if nothing else None,
        error="no seeded rows to preserve, so nothing was tested" if nothing else error,
        expected={"column": column, "rows": len(ctx.expected), "missing": 0, "unexpected": 0,
                  "mismatched": 0, "duplicates": 0},
        observed={"column": column, "rows": None if error else len(rows), "missing": len(missing),
                  "unexpected": len(extra), "mismatched": len(wrong), "duplicates": duplicates},
        examples=[{"id": pk, "expected": ctx.expected.get(pk), "actual": actual.get(pk)}
                  for pk in (missing + wrong + extra)[:5]])


def _exercise(ctx: Context, name: str, writer: str, op: str, readers: tuple[str, ...],
              mandatory: str | None = None) -> bool:
    """Write or create text, empty and null values in one application; each reader must return them.
    A request that fails is a failed check; an application that is not running is an error."""
    ctx.values_made += 1
    trace, error, outcome = [], None, None
    for value in (f"{writer} {op} {ctx.values_made} Ünïcødé ✓ 配達 \"q\" ;--", "", None):
        step = {"app": writer, "op": op, "id": ctx.target if op == "write" else None,
                "value": value, "reads": {}}
        trace.append(step)
        doing = "liveness check"
        try:
            down = [a for a in dict.fromkeys((writer, *readers)) if not ctx.servers[a].alive()]
            if down:
                error, outcome = f"not running: {', '.join(down)}", "error"
                break
            doing = f"{writer} {op}"
            if op == "create":
                pk = ctx.servers[writer].create(value)
                if type(pk) is not int or pk in ctx.expected:
                    raise ValueError(f"create returned {pk!r}, not a new record id")
                if ctx.target is None:
                    ctx.target = pk
            else:
                pk = ctx.target
                if pk is None:
                    raise ValueError("no record to update, because creating one failed")
                ctx.servers[writer].write(pk, value)
            step["id"] = pk
            ctx.expected[pk] = value
            for reader in readers:
                doing = f"{reader} read"
                got = step["reads"][reader] = ctx.servers[reader].read(pk)
                if got != value:
                    raise ValueError(f"got {got!r}, expected {value!r}")
        except Exception as exc:   # an HTTP failure is evidence about the plan, not a crash
            error = f"{doing}: {type(exc).__name__}: {exc}"
            break
    apps = {writer, *readers}
    return ctx.check(name, error is None, provenance=MANUAL, steps=trace, mandatory=mandatory,
                     app_version="both" if len(apps) == 2 else writer, outcome=outcome,
                     error=error, expected={"all_steps_ok": True, "steps": 3},
                     observed={"all_steps_ok": error is None, "steps": len(trace), "error": error})


def _smoke(ctx: Context, stage: str, mandatory: str | None = None) -> None:
    """Every application that should be running creates and writes; all of them read it back."""
    live = tuple(a for a, on in (("old", not ctx.is_retired), ("new", ctx.is_deployed)) if on)
    for writer in live:
        for op in ("create", "write"):
            _exercise(ctx, f"{stage}.{writer}_{op}", writer, op, live, mandatory)


def _old_stopped(ctx: Context, stage: str) -> None:
    alive = bool(ctx.servers["old"].alive())
    ctx.check(f"{stage}.old_stopped", not alive, app_version="old", mandatory="old_stopped",
              expected={"old_alive": False}, observed={"old_alive": alive})


def start(log: RunLog, dbname: str, sc, new_version: str, servers: dict, template_db: str,
          reader: RecordReader, sources: dict[str, str | None]) -> Context:
    """Bind the evidence scope, snapshot the seed, then use the old application once."""
    rename = reader.rename
    immediate = "apply" in sc.variants and sc.variants["apply"].version == new_version
    ctx = Context(log, dbname, servers, reader, immediate, sources, first=len(log.checks))
    # Bundled versions have no commit of their own; `app_sources` identifies them instead.
    log.scope["app_commits"] = {"old": None, "new": None}
    state = reader.introspect(log, dbname)
    rows, error = reader.values(dbname, rename.source)
    snap = None
    if error is None:
        content = json.dumps([rename.app, rename.table, state["schema_hash"], rows], ensure_ascii=False)
        snap = f"{rename.app}:{hashlib.sha256(content.encode()).hexdigest()[:16]}"
    log.scope["database_snapshot_id"] = snap
    earlier = {a: s for a, s in log.start_states.items() if a != log.attempt_id}
    if snap:
        log.start_states[log.attempt_id] = snap
    log.event("start_state", app_id=rename.app, table=rename.table, template_db=template_db, run_db=dbname,
              database_snapshot_id=snap, schema_state=state,
              apps={"old": {"version": sc.old_version, "source_sha256": sources["old"]},
                    "new": {"version": new_version, "source_sha256": sources["new"]}})
    differing = sorted(a for a, s in earlier.items() if s != snap)
    ctx.check("start_state.equivalent", snap is not None and not differing,
              app_version="database", check_type="execution", error=error,
              expected={"database_snapshot_id": sorted(set(earlier.values())) or [snap]},
              observed={"database_snapshot_id": snap, "differs_from": differing})

    ctx.expected, ctx.seed_rows = dict(rows), len(rows)
    ctx.check("S0.seed_not_empty", bool(rows), app_version="database", check_type="execution",
              expected={"minimum_rows": 1}, observed={"rows": None if error else len(rows)})
    _schema(ctx, "S0", (rename.source,), (rename.target,))
    _smoke(ctx, "S0")
    _preserved(ctx, "S0", rename.source)
    return ctx


def after_sql(ctx: Context, st: dict) -> None:
    rename = ctx.reader.rename
    sid, phase = st["id"], st["phase"]
    if phase == "contract":
        _old_stopped(ctx, sid)
        _schema(ctx, sid, (rename.target,), (rename.source,), mandatory="final_columns")
        _preserved(ctx, sid, rename.target)
        _smoke(ctx, sid, mandatory="new_after_contract")
        return
    # Expand may take several stages, so the new column is due once something fills or uses it.
    needed = () if ctx.is_retired else (rename.source,)
    if phase == "backfill" or ctx.is_deployed:
        needed += (rename.target,)
    _schema(ctx, sid, needed)
    for column in needed:
        _preserved(ctx, sid, column)
    _smoke(ctx, sid)


def deployed(ctx: Context, sid: str) -> None:
    """Both versions are live: each must read what the other writes, and both columns must agree."""
    rename = ctx.reader.rename
    ctx.is_deployed = True
    _schema(ctx, sid, (rename.source, rename.target))
    for case, (writer, op) in CASES.items():
        reader = "new" if writer == "old" else "old"
        _exercise(ctx, f"case.{case}", writer, op, (reader,), mandatory=f"case.{case}")
    for column in (rename.source, rename.target):
        _preserved(ctx, sid, column)


def retired(ctx: Context, sid: str) -> None:
    rename = ctx.reader.rename
    ctx.is_retired = True
    _old_stopped(ctx, sid)
    if ctx.immediate:   # no contract stage follows
        _schema(ctx, sid, (rename.target,), (rename.source,), mandatory="final_columns")
    else:
        _schema(ctx, sid, (rename.target,))
    _preserved(ctx, sid, rename.target)
    _smoke(ctx, sid, mandatory="new_after_retire")


def finish(ctx: Context) -> bool:
    """Check the final state, then require that every mandatory check ran. True: nothing failed."""
    rename = ctx.reader.rename
    _schema(ctx, "final", (rename.target,), (rename.source,))
    _preserved(ctx, "final", rename.target)
    mine = [c for c in ctx.log.checks[ctx.first:] if c["attempt_id"] == ctx.log.attempt_id]
    needed = mandatory(rename)
    if not ctx.immediate:
        needed += ("new_after_contract",)
    counts = {m: sum(c.get("mandatory") == m and c["outcome"] != "skipped" for c in mine)
              for m in needed}
    not_run = [m for m, n in counts.items() if not n]
    skipped = [c["name"] for c in mine if c["outcome"] == "skipped"]
    ran = ctx.check("mandatory_checks_ran", not not_run and not skipped, check_type="execution",
                    error=f"did not run: {not_run + skipped}" if not_run or skipped else None,
                    expected={"not_run": [], "skipped": []},
                    observed={"counts": counts, "not_run": not_run, "skipped": skipped})
    return ran and all(c["outcome"] == "pass" for c in mine)
