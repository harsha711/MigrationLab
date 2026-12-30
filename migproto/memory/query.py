"""Exact-scope queries over the evidence store.

Rules (see also the AGENTS.md evidence rules):
- Filters match exactly. A filter left as None does not filter. NULL (unknown) scope never
  matches a concrete filter value.
- Outcomes from different runs, attempts or scopes are returned side by side with their
  scope. They are never merged and never flagged as conflicts.

Note for agent code: `examples/` are frozen outcomes. Evaluated agents must not
query fixture runs (pass `source_kind="local_run"`).
"""

import json
import sqlite3

from . import adapter, diagnosis

APP_ORDER = ["old", "new-staged", "new-unsafe"]


def _obj(value):
    return None if value is None else json.loads(value)


def _steps(conn, observation_id):
    return [dict(s) for s in conn.execute(
        "SELECT step, app_version, op, user_label AS user, ok, value, error "
        "FROM observation_steps WHERE observation_id = ? ORDER BY step", (observation_id,))]


def _observation(conn, row) -> dict:
    o = dict(row)
    for key in ("schema_state", "raw", "app_commit", "expected", "observed"):
        o[key] = _obj(o.pop(f"{key}_json"))
    o["steps"] = _steps(conn, o["observation_id"])
    o["app_versions"] = sorted({s["app_version"] for s in o["steps"] if s["app_version"]},
                               key=APP_ORDER.index)
    return o


def query_observations(conn: sqlite3.Connection, *, run_id=None, attempt_id=None, plan_id=None,
                       stage_id=None, check_name=None, status=None, outcome=None,
                       check_type=None, app_scope=None, app_version=None,
                       source_kind=None) -> list[dict]:
    """Exact-match filter.

    `app_version` matches checks with a step on that app version (old / new-staged /
    new-unsafe). `app_scope` matches the runner's v1 `app_version` field (old / new / both /
    database); v0 checks have no app_scope and never match it.
    """
    where, args = [], []
    for col, val in (("o.run_id", run_id), ("o.attempt_id", attempt_id), ("o.plan_id", plan_id),
                     ("o.stage_id", stage_id), ("o.check_name", check_name),
                     ("o.status", status), ("o.outcome", outcome), ("o.check_type", check_type),
                     ("o.app_scope", app_scope), ("r.source_kind", source_kind)):
        if val is not None:
            where.append(f"{col} = ?")
            args.append(val)
    if app_version is not None:
        where.append("EXISTS (SELECT 1 FROM observation_steps s "
                     "WHERE s.observation_id = o.observation_id AND s.app_version = ?)")
        args.append(app_version)
    sql = ("SELECT o.* FROM observations o JOIN runs r USING (run_id)"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY o.run_id, o.seq")
    return [_observation(conn, row) for row in conn.execute(sql, args)]


def get_observation(conn, observation_id) -> dict | None:
    row = conn.execute("SELECT * FROM observations WHERE observation_id = ?",
                       (observation_id,)).fetchone()
    return _observation(conn, row) if row else None


def check_history(conn, check_name) -> list[dict]:
    """Every recorded outcome of one check, one row per scope, labeled, never merged."""
    return [{k: o[k] for k in ("observation_id", "run_id", "attempt_id", "plan_id", "stage_id",
                               "status", "outcome", "schema_state", "app_versions",
                               "app_scope", "database_snapshot_id", "scope_source")}
            for o in query_observations(conn, check_name=check_name)]


def list_runs(conn) -> list[dict]:
    # Keep the library route lightweight. The UI used to request full run_detail() for every
    # row just to display these two counts, which meant 100+ HTTP requests for a real batch.
    rows = conn.execute(
        "SELECT r.run_id, r.source_kind, r.command, r.verdict, r.elapsed_s, r.checks_total, "
        "r.provenance, r.model, "
        # Runs stored before app_id was indexed have no such key; their summary may record it.
        "CASE WHEN json_type(r.meta_json, '$.app_id') IS NULL "
        " THEN json_extract(r.summary_json, '$.app_id') "
        " ELSE json_extract(r.meta_json, '$.app_id') END AS app_id, "
        "(SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.run_id) AS attempt_count, "
        "(SELECT COUNT(*) FROM observations o WHERE o.run_id = r.run_id "
        " AND o.status = 'FAIL') AS checks_failed "
        "FROM runs r ORDER BY r.source_kind, r.run_id")
    return [dict(r) for r in rows]


def _claims(conn, where: str, args: tuple) -> list[dict]:
    """Claims with their cited evidence (observation status / outcome when resolved)."""
    out = []
    for c in conn.execute("SELECT run_id, claim_id, role, kind, text, provenance, structured FROM claims "
                          f"WHERE {where} ORDER BY claim_id", args):
        c = dict(c)
        run_id = c.pop("run_id")
        c["evidence"] = [dict(e) for e in conn.execute(
            "SELECT ce.observation_id, ce.resolved, o.check_name, o.status, o.outcome "
            "FROM claim_evidence ce LEFT JOIN observations o USING (run_id, observation_id) "
            "WHERE ce.run_id = ? AND ce.claim_id = ? ORDER BY o.seq", (run_id, c["claim_id"]))]
        out.append(c)
    return out


def outcome_counts(conn, attempt_id) -> dict | None:
    """v1 outcome counts for one attempt; None when no observation recorded an outcome (v0)."""
    rows = conn.execute("SELECT outcome, COUNT(*) AS n FROM observations "
                        "WHERE attempt_id = ? AND outcome IS NOT NULL GROUP BY outcome",
                        (attempt_id,)).fetchall()
    return {r["outcome"]: r["n"] for r in rows} or None


def run_detail(conn, run_id) -> dict | None:
    run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if not run:
        return None
    run = dict(run)
    notes = [_obj(e["raw_json"]) for e in conn.execute(
        "SELECT raw_json FROM events WHERE run_id = ? AND kind IN ('observation', 'scenario') "
        "ORDER BY seq", (run_id,))]
    # Read from the stored events, so runs ingested before app_id was indexed show it too.
    app_id = adapter.recorded_app_id(notes, _obj(run["summary_json"]))
    attempts = []
    for a in conn.execute("SELECT * FROM attempts WHERE run_id = ? ORDER BY attempt", (run_id,)):
        a = dict(a)
        a["failed"] = _obj(a.pop("failed_json"))
        aid = a["attempt_id"]
        a["plans"] = [{"plan_id": p["plan_id"], "file": p["file"], "body": _obj(p["body_json"]),
                       "sql": p["sql"], "parent_plan_id": p["parent_plan_id"],
                       "solution_origin": p["solution_origin"]}
                      for p in conn.execute("SELECT * FROM plans WHERE attempt_id = ?", (aid,))]
        a["stages"] = [dict(s) for s in conn.execute(
            "SELECT stage_id, stage_kind, phase, description FROM stages "
            "WHERE attempt_id = ? ORDER BY seq", (aid,))]
        counts = conn.execute(
            "SELECT COUNT(*) AS total, SUM(status = 'FAIL') AS failed FROM observations "
            "WHERE attempt_id = ?", (aid,)).fetchone()
        a["checks_total"], a["checks_failed"] = counts["total"], counts["failed"] or 0
        a["outcome_counts"] = outcome_counts(conn, aid)
        a["failures"] = [diagnosis.explain(o, app_id) for o in
                         query_observations(conn, attempt_id=aid, status="FAIL")]
        a["claims"] = _claims(conn, "attempt_id = ?", (aid,))
        attempts.append(a)
    unattached_claims = _claims(conn, "run_id = ? AND attempt_id IS NULL", (run_id,))
    retrievals = [_obj(e["raw_json"]) for e in conn.execute(
        "SELECT raw_json FROM events WHERE run_id = ? AND kind = 'retrieval' ORDER BY seq",
        (run_id,))]
    return {
        "run_id": run_id,
        "source_kind": run["source_kind"],
        "meta": {**(_obj(run["meta_json"]) or {}), "app_id": app_id},
        "summary": _obj(run["summary_json"]),
        "manifest": _obj(run["manifest_json"]),
        "attempts": attempts,
        "claims_without_attempt": unattached_claims,
        "runner_notes": notes,
        "retrievals": retrievals,
        "results": results_panel(conn, run_id),
    }


def matrix(conn, run_id, attempt_id) -> dict:
    """Old/new compatibility matrix for one attempt of one run.

    Rows: app-level cases (checks with steps), in execution order, with their stage.
    Columns: writer -> reader, from the first and last step's app version, or "mixed" when
    a case starts and ends on one version but crosses to the other in between.
    Each case fills exactly one column; every other column reads "not tested".
    `path` and `ops` list the app and action of each step that ran. A case that stopped early
    has fewer steps than its definition.
    Database-level checks (no steps, no app version) are listed per stage separately.
    """
    obs = query_observations(conn, run_id=run_id, attempt_id=attempt_id)
    columns, rows, db_checks = [], [], []
    for o in obs:
        apps = [s["app_version"] for s in o["steps"]]
        if not apps:
            db_checks.append({"observation_id": o["observation_id"], "stage_id": o["stage_id"],
                              "check_name": o["check_name"], "status": o["status"],
                              "outcome": o["outcome"], "check_type": o["check_type"]})
            continue
        if apps[0] == apps[-1] and len(set(apps)) > 1:
            col = "mixed"  # starts and ends on one version but crosses to another in between
        else:
            col = f"{apps[0] or 'unknown'} -> {apps[-1] or 'unknown'}"
        if col not in columns:
            columns.append(col)
        rows.append({"observation_id": o["observation_id"], "stage_id": o["stage_id"],
                     "check_name": o["check_name"], "status": o["status"],
                     "outcome": o["outcome"], "column": col,
                     "path": apps, "ops": [s["op"] for s in o["steps"]],
                     "definition_provenance": o["definition_provenance"]})
    rank = lambda c: tuple(APP_ORDER.index(p) if p in APP_ORDER else 99
                           for p in c.split(" -> "))
    columns.sort(key=rank)
    return {"run_id": run_id, "attempt_id": attempt_id, "columns": columns, "rows": rows,
            "db_checks": db_checks, "empty_cell": "not tested"}


def results_panel(conn, run_id) -> dict:
    """Measurements from saved data only. Absent fields are None ("not recorded")."""
    run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    meta = _obj(run["meta_json"]) or {}
    calls = _obj(run["model_calls_json"]) or []
    per_attempt = [dict(r) for r in conn.execute(
        "SELECT a.attempt_id, a.status, a.ok, "
        "  (SELECT COUNT(*) FROM observations o WHERE o.attempt_id = a.attempt_id) AS checks, "
        "  (SELECT COUNT(*) FROM observations o WHERE o.attempt_id = a.attempt_id "
        "     AND o.status = 'FAIL') AS failed_or_refused "
        "FROM attempts a WHERE a.run_id = ? ORDER BY a.attempt", (run_id,))]
    for a in per_attempt:
        a["outcome_counts"] = outcome_counts(conn, a["attempt_id"])
    usage = [c.get("usage") or {} for c in calls]
    total = lambda key: sum(u.get(key) or 0 for u in usage) if calls else None
    totals = meta.get("agent_totals") or {}  # review controller summary, preferred when present
    pick = lambda key, fallback: totals[key] if totals.get(key) is not None else fallback
    return {
        "verdict": meta.get("verdict"),
        "elapsed_s": meta.get("elapsed_s"),
        "per_attempt": per_attempt,
        "model": meta.get("model"),
        "base_url": meta.get("base_url"),
        "checkpoint_revision": meta.get("checkpoint_revision"),
        "serving_backend": meta.get("serving_backend"),
        "hardware": meta.get("hardware"),
        "dev_only_model": meta.get("dev_only_model"),
        "model_calls": [{"role": c.get("role"), "seconds": c.get("seconds"),
                         "total_tokens": (c.get("usage") or {}).get("total_tokens"),
                         "error": c.get("error")} for c in calls],
        "model_call_count": pick("model_calls", len(calls) if calls else None),
        "model_seconds": pick("model_seconds", round(sum(c.get("seconds") or 0 for c in calls), 1)
                              if calls else None),
        "prompt_tokens": pick("prompt_tokens", total("prompt_tokens")),
        "completion_tokens": pick("completion_tokens", total("completion_tokens")),
        "total_tokens": pick("total_tokens", total("total_tokens")),
        "valid_proposal_rate": totals.get("valid_proposal_rate"),
        "budget": meta.get("budget"),
        "budget_remaining": totals.get("remaining"),
        "topology": meta.get("topology"),
        "reason": meta.get("reason"),
        "sampling": {k: meta.get(k) for k in ("temperature", "top_p", "reasoning_enabled")},
        "serving": {k: meta.get(k) for k in ("serving_version", "driver", "cuda",
                                             "brev_instance", "prefix_caching")},
        "contract_version": meta.get("contract_version"),
        "recorded_run_id": meta.get("recorded_run_id"),
        "database_snapshot_ids": sorted({s.get("database_snapshot_id") for s in
                                         meta.get("start_states") or []
                                         if s.get("database_snapshot_id")}) or None,
        "start_states": meta.get("start_states") or [],
        "gym": None,  # NeMo Gym results not connected (research/evaluation/gym/results/ does not exist)
    }
