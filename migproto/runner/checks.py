"""Deterministic compatibility checks. Expectations are computed here, never by a model."""

import re
import uuid
from dataclasses import dataclass, field

from ..apps.saleor import seed
from ..apps.saleor.saleor_app import AppServer, OpResult
from ..databases.postgresql import db
from ..databases.base import ColumnSchema, ColumnSchemaReader
from ..core.runlog import MANUAL, RunLog

# Manually authored catalogue (provenance: manual). Steps use user labels; the
# runner maps each label to a fresh seeded customer or to a customer it creates.
CATALOGUE: dict[str, list[dict]] = {
    "old_write_new_read": [
        {"app": "old", "op": "write", "user": "A", "value": "old wrote this"},
        {"app": "new", "op": "read", "user": "A"},
    ],
    "new_write_old_read": [
        {"app": "new", "op": "write", "user": "A", "value": "new wrote this"},
        {"app": "old", "op": "read", "user": "A"},
    ],
    "old_create_new_read": [
        {"app": "old", "op": "create", "user": "N", "value": "created by old"},
        {"app": "new", "op": "read", "user": "N"},
    ],
    "new_create_old_read": [
        {"app": "new", "op": "create", "user": "N", "value": "created by new"},
        {"app": "old", "op": "read", "user": "N"},
    ],
    "alternating_same_user": [
        {"app": "old", "op": "write", "user": "A", "value": "alt-1 old"},
        {"app": "new", "op": "read", "user": "A"},
        {"app": "new", "op": "write", "user": "A", "value": "alt-2 new"},
        {"app": "old", "op": "read", "user": "A"},
        {"app": "old", "op": "write", "user": "A", "value": "alt-3 old"},
        {"app": "new", "op": "read", "user": "A"},
        {"app": "old", "op": "read", "user": "A"},
    ],
    "clear_from_old": [
        {"app": "old", "op": "clear", "user": "A"},
        {"app": "new", "op": "read", "user": "A"},
    ],
    "clear_from_new": [
        {"app": "new", "op": "clear", "user": "A"},
        {"app": "old", "op": "read", "user": "A"},
    ],
    "unicode_new_write_old_read": [
        {"app": "new", "op": "write", "user": "A", "value": "Ünïcødé ✓ 配達 \"q\" ;--"},
        {"app": "old", "op": "read", "user": "A"},
    ],
}
MANDATORY_AFTER_DEPLOY = list(CATALOGUE)

# Cases used by non-rename scenarios (migproto/definitions/scenarios.py). "create_plain" creates a customer
# without sending the note input field (for a new app whose GraphQL input has no `note`); it is
# a runner-internal op, not available to tester proposals (plans.OPS).
CATALOGUE.update({
    "old_write_old_read": [
        {"app": "old", "op": "write", "user": "A", "value": "old wrote this"},
        {"app": "old", "op": "read", "user": "A"},
    ],
    "old_create_old_read": [
        {"app": "old", "op": "create", "user": "N", "value": "created by old"},
        {"app": "old", "op": "read", "user": "N"},
    ],
    "new_create_plain_old_read": [
        {"app": "new", "op": "create_plain", "user": "N"},
        {"app": "old", "op": "read", "user": "N"},
    ],
    "old_write_long_note": [
        {"app": "old", "op": "write", "user": "A", "value": "long note " + "x" * 290},
        {"app": "old", "op": "read", "user": "A"},
    ],
    # The language and deletions, for a case that moves the language too. Runner-internal ops.
    "old_language_new_read": [
        {"app": "old", "op": "write_language", "user": "A", "value": "fr"},
        {"app": "new", "op": "read_language", "user": "A"},
        {"app": "new", "op": "read", "user": "A"},
    ],
    "new_language_old_read": [
        {"app": "new", "op": "write_language", "user": "A", "value": "de"},
        {"app": "old", "op": "read_language", "user": "A"},
        {"app": "old", "op": "read", "user": "A"},
    ],
    "old_create_language_new_read": [
        {"app": "old", "op": "create", "user": "N", "value": "created by old", "language": "fr"},
        {"app": "new", "op": "read_language", "user": "N"},
    ],
    "new_create_language_old_read": [
        {"app": "new", "op": "create", "user": "N", "value": "created by new", "language": "de"},
        {"app": "old", "op": "read_language", "user": "N"},
    ],
    "old_delete_new_gone": [
        {"app": "old", "op": "delete", "user": "A"},
        {"app": "new", "op": "gone", "user": "A"},
    ],
    "new_delete_old_gone": [
        {"app": "new", "op": "delete", "user": "A"},
        {"app": "old", "op": "gone", "user": "A"},
    ],
})
NOTE_OPS = {"read", "write", "clear"}


@dataclass
class Context:
    log: RunLog
    dbname: str
    servers: dict[str, AppServer]
    expected: dict[int, str | None]
    _free_seed: list[int] = field(default_factory=list)
    new_app_note_ops: bool = True   # False when the new app has no `note` field (scenario A3)
    # Expected language per customer, for a case that moves it. None: the case ignores languages.
    languages: dict[int, str] | None = None
    baseline: dict = field(default_factory=dict)  # column -> {id: value} at S0 (`unchanged`)
    # What the plan did, not what is up: an app that should be running but crashed is an error.
    is_deployed: bool = False
    is_retired: bool = False

    @classmethod
    def create(cls, log: RunLog, dbname: str, servers: dict[str, AppServer],
               new_app_note_ops: bool = True, languages: bool = False) -> "Context":
        expected = seed.all_rows(dbname, "note")
        free = [pk for pk, v in seed.seed_rows(dbname, "note").items() if v]
        return cls(log, dbname, servers, expected, free[len(free) // 2:], new_app_note_ops,
                   dict(db.query(dbname, "SELECT id, language_code FROM account_user"))
                   if languages else None)

    def forget(self, pk: int) -> None:
        """The customer was deleted, or another check judges them."""
        self.expected.pop(pk, None)
        if self.languages is not None:
            self.languages.pop(pk, None)

    def fresh_seed_user(self) -> int:
        return self._free_seed.pop()


def case_app_version(steps: list[dict]) -> str | None:
    """Apps named by a case definition: 'old', 'new', 'both', or None for no app steps."""
    apps = {s.get("app") for s in steps} & {"old", "new"}
    if len(apps) == 2:
        return "both"
    return next(iter(apps), None)


def run_case(ctx: Context, case_id: str, steps: list[dict], provenance: str = MANUAL) -> bool:
    if not ctx.new_app_note_ops and any(s.get("app") == "new" and s.get("op") in NOTE_OPS
                                        for s in steps):
        # Not applicable, not passed: the new app version has no `note` field to read or write.
        ctx.log.skip(f"case.{case_id}", "new app version has no note field", provenance=provenance,
                     steps=steps, app_version=case_app_version(steps))
        return True
    labels: dict[str, int] = {}
    trace = []
    ok = True
    infra_error = False
    expected_reads, observed_reads = [], []
    failed_step = None
    for i, step in enumerate(steps):
        server = ctx.servers.get(step["app"])
        label, op = step["user"], step["op"]
        entry = dict(step)
        if server is None or not server.alive():
            entry.update(ok=False, error=f"{step['app']} app not running")
            trace.append(entry)
            ok, infra_error, failed_step = False, True, i
            break
        if op in ("create", "create_plain"):
            email = f"{case_id}-{label}-{uuid.uuid4().hex[:6]}@case.migproto.test".lower()
            plain = op == "create_plain"
            language = {"language": step["language"]} if step.get("language") else {}
            res = server.create_customer(email, None if plain else step.get("value"),
                                         include_note=not plain, **language)
            if res.ok:
                labels[label] = res.value
                ctx.expected[res.value] = None if plain else step.get("value")
                if ctx.languages is not None:
                    ctx.languages[res.value] = step.get("language", "en")
        else:
            if label not in labels:
                labels[label] = ctx.fresh_seed_user()
            pk = labels[label]
            if op in ("write", "clear"):
                value = None if op == "clear" else step.get("value")
                res = server.write_note(pk, value)
                if res.ok:
                    ctx.expected[pk] = value
            elif op == "write_language":
                res = server.write_profile(pk, language_code=step["value"])
                if res.ok:
                    ctx.languages[pk] = step["value"]
            elif op == "delete":
                res = server.delete_customer(pk)
                if res.ok:
                    ctx.forget(pk)
            elif op == "gone":
                found = server.read_note(pk)
                res = OpResult(not found.ok and found.error in (None, "user not found"),
                               error=found.error or "the customer is still there")
            else:
                if op == "read_language":
                    res, want = server.read_profile(pk), (ctx.languages or {}).get(pk)
                    res.value = res.value[1] if res.ok else None
                else:
                    res, want = server.read_note(pk), ctx.expected.get(pk)
                expected_reads.append({"step": i, "user_pk": pk, "value": want})
                observed_reads.append({"step": i, "user_pk": pk,
                                       "value": res.value if res.ok else None})
                if res.ok and res.value != want:
                    res.ok = False
                    res.error = f"read {res.value!r}, expected {want!r}"
        entry.update(user_pk=labels.get(label), ok=res.ok, value=res.value, error=res.error)
        trace.append(entry)
        if not res.ok:
            ok, failed_step = False, i
            break
    ctx.log.check(
        f"case.{case_id}", ok, provenance=provenance, steps=trace,
        app_version=case_app_version(steps), outcome="error" if infra_error else None,
        expected={"all_steps_ok": True, "reads": expected_reads},
        observed={"all_steps_ok": ok, "failed_step": failed_step,
                  "error": trace[failed_step]["error"] if failed_step is not None else None,
                  "reads": observed_reads},
    )
    return ok


def preservation(ctx: Context, column: str, stage: str) -> bool:
    actual = seed.all_rows(ctx.dbname, column)
    missing = [pk for pk in ctx.expected if pk not in actual]
    mismatched = [pk for pk in ctx.expected if pk in actual and actual[pk] != ctx.expected[pk]]
    examples = [{"id": pk, "expected": ctx.expected[pk], "actual": actual.get(pk)}
                for pk in (missing + mismatched)[:5]]
    return ctx.log.check(f"{stage}.preservation.{column}", not missing and not mismatched,
                         rows=len(ctx.expected), missing=len(missing), mismatched=len(mismatched),
                         examples=examples, checksum=seed.checksum(ctx.dbname, column),
                         app_version="database",
                         expected={"column": column, "rows": len(ctx.expected), "missing": 0,
                                   "mismatched": 0},
                         observed={"column": column, "rows": len(actual),
                                   "missing": len(missing), "mismatched": len(mismatched)})


def moved(ctx: Context, stage: str, table: str) -> bool:
    """One row per customer in the new table, with that customer's current note and language, and
    none for a customer who does not exist."""
    t = _ident(table)
    want = {pk: (note, (ctx.languages or {}).get(pk)) for pk, note in ctx.expected.items()}
    try:
        with db.connect(ctx.dbname) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")   # apps keep writing
            rows = {r[0]: (r[1], r[2]) for r in
                    conn.execute(f"SELECT user_id, note, language_code FROM {t}")}
            orphans = [r[0] for r in conn.execute(
                f"SELECT user_id FROM {t} p WHERE NOT EXISTS "
                "(SELECT 1 FROM account_user u WHERE u.id = p.user_id) ORDER BY 1")]
        error = None
    except db.psycopg.errors.ProgrammingError as exc:   # the plan did not create it as asked
        rows, orphans, error = {}, [], str(exc).splitlines()[0]
    missing = [pk for pk in want if pk not in rows]
    wrong = [pk for pk in want if pk in rows and rows[pk] != want[pk]]
    return ctx.log.check(
        f"{stage}.moved", not (missing or wrong or orphans or error), app_version="database",
        error=error, expected={"table": table, "missing": 0, "mismatched": 0, "without_customer": 0},
        observed={"table": table, "missing": len(missing), "mismatched": len(wrong),
                  "without_customer": len(orphans)},
        examples=[{"id": pk, "expected": want.get(pk), "actual": rows.get(pk)}
                  for pk in (missing + wrong + orphans)[:5]])


def tables_agree(ctx: Context, stage: str, table: str) -> bool:
    """While both places exist they hold the same values for every customer."""
    try:
        rows = db.query(ctx.dbname, "SELECT u.id FROM account_user u LEFT JOIN "
                        f"{_ident(table)} p ON p.user_id = u.id WHERE p.user_id IS NULL OR "
                        "(u.note, u.language_code) IS DISTINCT FROM (p.note, p.language_code) "
                        "ORDER BY u.id")
        found, error = len(rows), None
    except db.psycopg.errors.ProgrammingError as exc:
        rows, found, error = [], None, str(exc).splitlines()[0]
    return ctx.log.check(f"{stage}.tables_agree", found == 0, app_version="database", error=error,
                         examples=[r[0] for r in rows[:5]], expected={"disagreeing_rows": 0},
                         observed={"disagreeing_rows": found})


def columns_agree(ctx: Context, stage: str, pair: tuple[str, str] = ("note", "customer_note")) -> bool:
    n, examples = _disagreements(ctx.dbname, pair)
    return ctx.log.check(f"{stage}.columns_agree", n == 0, disagreeing_rows=n, examples=examples,
                         app_version="database", expected={"disagreeing_rows": 0},
                         observed={"disagreeing_rows": n})


def _ident(name: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        raise ValueError(f"bad column name {name!r}")
    return name


def disagreement_sql(pair: tuple[str, str]) -> tuple[str, str]:
    a, b = map(_ident, pair)
    return (f"SELECT count(*) FROM account_user WHERE {a} IS DISTINCT FROM {b}",
            f"SELECT id, {a}, {b} FROM account_user WHERE {a} IS DISTINCT FROM {b} "
            "ORDER BY id LIMIT 5")


def _disagreements(dbname: str, pair: tuple[str, str] = ("note", "customer_note")) -> tuple[int, list]:
    count_sql, rows_sql = disagreement_sql(pair)
    n = db.query(dbname, count_sql)[0][0]
    rows = db.query(dbname, rows_sql)
    return n, [{"id": r[0], pair[0]: r[1], pair[1]: r[2]} for r in rows]


def null_count_sql(column: str) -> str:
    return f"SELECT count(*) FROM account_user WHERE {_ident(column)} IS NULL"


def not_null(ctx: Context, stage: str, column: str) -> bool:
    """A required column must hold a value in every row, including rows the old app inserted."""
    n = db.query(ctx.dbname, null_count_sql(column))[0][0]
    return ctx.log.check(f"{stage}.not_null.{column}", n == 0, null_rows=n, app_version="database",
                         expected={"column": column, "null_rows": 0},
                         observed={"column": column, "null_rows": n})


def columns_after_contract(ctx: Context, stage: str, present: tuple[str, ...],
                           absent: tuple[str, ...]) -> bool:
    cols = set(db.columns(ctx.dbname, "account_user"))
    missing = [c for c in present if c not in cols]
    lingering = [c for c in absent if c in cols]
    return ctx.log.check(f"{stage}.columns_after_contract", not missing and not lingering,
                         app_version="database",
                         expected={"present": list(present), "absent": list(absent)},
                         observed={"missing": missing, "still_present": lingering})


def final_column_schema(log: RunLog, database, dbname: str, table: str,
                        expected: dict[str, ColumnSchema]) -> bool:
    """Compare declared final column types and nullability with database metadata.

    This is deliberately independent of row contents: a nullable column remains nullable
    even when every current row happens to contain a value.
    """
    name = "post_contract.final_schema"
    wanted = {"table": table, "columns": {
        column: {"type": schema.type, "nullable": schema.nullable}
        for column, schema in expected.items()
    }}

    def unavailable(reason: str) -> bool:
        return log.check(name, False, app_version="database", check_type="execution",
                         outcome="error", error=reason, expected=wanted,
                         observed={"table": table, "columns": None})

    if not isinstance(database, ColumnSchemaReader):
        return unavailable("not checked: column schema is unsupported")
    try:
        actual = database.column_schema(dbname, table)
    except NotImplementedError:
        return unavailable("not checked: column schema is unsupported")
    except Exception as exc:
        # Keep server details out of records while preserving the failure category.
        reason = f"not checked: column schema inspection failed ({type(exc).__name__})"
        return unavailable(reason)

    if not isinstance(actual, dict) or any(
        not isinstance(column, ColumnSchema) or not isinstance(column.type, str)
        or not isinstance(column.nullable, bool)
        for column_name, column in actual.items() if column_name in expected
    ):
        return unavailable("not checked: column schema metadata is incomplete")

    observed = {
        column: ({"type": actual[column].type, "nullable": actual[column].nullable}
                 if column in actual else {"type": None, "nullable": None})
        for column in expected
    }
    missing = [column for column in expected if column not in actual]
    mismatched_type = [column for column in expected
                       if column in actual and actual[column].type != expected[column].type]
    mismatched_nullability = [column for column in expected
                              if column in actual and
                              actual[column].nullable != expected[column].nullable]
    return log.check(name, not missing and not mismatched_type and not mismatched_nullability,
                     app_version="database", expected=wanted,
                     observed={"table": table, "columns": observed, "missing": missing,
                               "type_mismatch": mismatched_type,
                               "nullability_mismatch": mismatched_nullability})


def snapshot_columns(ctx: Context, columns: tuple[str, ...]) -> None:
    """Remember pre-existing rows' values so `unchanged` can detect rewrites of customer data."""
    ctx.baseline = {col: dict(db.query(ctx.dbname, f"SELECT id, {_ident(col)} FROM account_user"))
                    for col in columns}


def unchanged(ctx: Context, stage: str, column: str) -> bool:
    before = ctx.baseline.get(column, {})
    now = dict(db.query(ctx.dbname, f"SELECT id, {_ident(column)} FROM account_user"))
    changed = [pk for pk, v in before.items() if pk in now and now[pk] != v]
    examples = [{"id": pk, "before": before[pk], "after": now[pk]} for pk in changed[:5]]
    return ctx.log.check(f"{stage}.unchanged.{column}", not changed, changed_rows=len(changed),
                         examples=examples, app_version="database",
                         expected={"column": column, "changed_rows": 0},
                         observed={"column": column, "changed_rows": len(changed),
                                   "rows_compared": len(before)})


def app_smoke(ctx: Context, role: str, stage: str) -> bool:
    if role == "new" and not ctx.new_app_note_ops:
        steps = [{"app": "new", "op": "create_plain", "user": "S"}]
    else:
        steps = [
            {"app": role, "op": "write", "user": "S", "value": f"smoke {role} @ {stage}"},
            {"app": role, "op": "read", "user": "S"},
        ]
    return run_case(ctx, f"{stage}.{role}_smoke", steps)
