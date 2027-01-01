import json
import re
from pathlib import Path

import pytest

from migproto import agents
from migproto.agents import loop
from migproto.agents.prompts import roles
from migproto.core.runlog import CONTRACT_VERSION, RunLog
from migproto.runner import checks


@pytest.fixture
def log(tmp_path):
    return RunLog("unit", root=tmp_path)


def lines(log):
    return [json.loads(x) for x in (log.dir / "events.jsonl").read_text().splitlines()]


def test_failed_check_prints_one_line_and_keeps_full_error(log, capsys):
    error = "create failed:\r\n  missing\tcolumn\x07"
    log.check("old_app.create", False, error=error)
    output = capsys.readouterr().out.splitlines()
    assert len(output) == 1
    assert output[0].endswith("old_app.create: create failed: missing column")
    assert lines(log)[0]["error"] == error


def test_long_check_error_preserves_both_ends(log, capsys):
    error = "Traceback\n" + "x" * 500 + "\nValueError: missing field"
    log.check("new_app.read", False, error=error)
    reason = capsys.readouterr().out.split("new_app.read: ")[-1].rstrip()
    assert reason.startswith("Traceback ")
    assert reason.endswith("ValueError: missing field")
    assert len(reason) <= 160
    assert lines(log)[0]["error"] == error


@pytest.mark.parametrize("kind,status,data", [
    ("check", "FAIL", {}),
    ("check", "FAIL", {"error": "  \n "}),
    ("check", "PASS", {"error": "ignored"}),
    ("check", "SKIP", {"error": "ignored"}),
    ("stage", "FAIL", {"error": "ignored"}),
])
def test_unrelated_terminal_lines_are_unchanged(log, capsys, kind, status, data):
    record = log.event(kind, name="sample", status=status, **data)
    assert capsys.readouterr().out == f"[{record['t']:8.1f}s] {kind:<14} {status:<6} sample\n"


def test_check_keeps_v0_keys_and_adds_scope(log):
    log.scope["app_commits"] = {"old": "abc", "new": "def"}
    log.scope["schema_state"] = {"schema_hash": "h"}
    log.scope["database_snapshot_id"] = "seed:x"
    log.set_step("deploy_new")
    log.check("case.x", True, provenance="manual", steps=[], app_version="both",
              expected={"a": 1}, observed={"a": 1})
    rec = lines(log)[0]
    for key in ("t", "kind", "provenance", "name", "status", "steps"):
        assert key in rec
    assert rec["status"] == "PASS" and rec["kind"] == "check" and rec["provenance"] == "manual"
    assert rec["contract_version"] == CONTRACT_VERSION
    assert rec["run_id"] == log.dir.name
    assert rec["attempt_id"] == f"{log.dir.name}/a1"
    assert rec["step_id"] == "deploy_new"
    assert rec["observation_id"] == f"{log.dir.name}/a1/case.x#0"
    assert rec["outcome"] == "pass" and rec["check_type"] == "assertion"
    assert rec["app_commit"] == {"old": "abc", "new": "def"}
    assert rec["schema_state"] == {"schema_hash": "h"}
    assert rec["database_snapshot_id"] == "seed:x"
    assert rec["executed_by"] == "runner"
    assert re.match(r"\d{4}-\d\d-\d\dT", rec["timestamp"])


def test_unknown_scope_stays_null(log):
    log.check("plan.schema_valid", True, check_type="safety_gate")
    rec = lines(log)[0]
    for key in ("app_version", "app_commit", "schema_state", "database_snapshot_id", "step_id",
                "expected", "observed"):
        assert rec[key] is None


def test_single_app_commit_is_not_both(log):
    log.scope["app_commits"] = {"old": "abc", "new": "def"}
    log.check("x", True, app_version="old")
    log.check("y", True, app_version="database")
    old, dbrec = lines(log)
    assert old["app_commit"] == {"old": "abc"}
    assert dbrec["app_commit"] is None


@pytest.mark.parametrize(
    ("check_type", "outcome", "status"),
    [("assertion", "fail", "FAIL"), ("safety_gate", "refused", "FAIL"),
     ("execution", "error", "FAIL")],
)
def test_failure_outcome_by_check_type(log, check_type, outcome, status):
    log.check("x", False, check_type=check_type)
    rec = lines(log)[0]
    assert (rec["outcome"], rec["status"]) == (outcome, status)


def test_explicit_error_outcome_and_skip(log):
    log.check("case.y", False, outcome="error")
    log.skip("stage.c.not_run", "halted")
    err, skip = lines(log)
    assert (err["outcome"], err["status"]) == ("error", "FAIL")
    assert (skip["outcome"], skip["status"]) == ("skipped", "SKIP")
    s = log.summary("FAIL")
    assert s["checks_failed"] == ["case.y"]
    assert s["outcome_counts"][log.attempt_id]["skipped"] == 1


@pytest.mark.parametrize(
    "kwargs",
    [{"check_type": "vibes"}, {"app_version": "new-staged"}, {"outcome": "pass"}],
)
def test_check_rejects_bad_values(log, kwargs):
    with pytest.raises(ValueError):
        log.check("x", False, **kwargs)


def test_observation_ids_unique_and_attempt_scoped(log):
    log.check("retirement_gate", False, check_type="safety_gate")
    log.event("attempt", name="attempt 1")
    log.check("retirement_gate", True, check_type="safety_gate")
    log.event("attempt", name="attempt 2")
    log.check("retirement_gate", True, check_type="safety_gate")
    recs = [r for r in lines(log) if r["kind"] == "check"]
    ids = [r["observation_id"] for r in recs]
    assert len(set(ids)) == 3
    assert [r["attempt_id"].rsplit("/", 1)[1] for r in recs] == ["a1", "a1", "a2"]
    counts = log.summary("PASS")["outcome_counts"]
    assert counts[f"{log.run_id}/a1"]["refused"] == 1
    assert counts[f"{log.run_id}/a2"]["pass"] == 1


def test_new_attempt_clears_scope(log):
    log.scope["schema_state"] = {"schema_hash": "h"}
    log.set_step("contract")
    log.event("attempt", name="attempt 1")
    log.event("attempt", name="attempt 2")
    log.check("x", True)
    rec = lines(log)[-1]
    assert rec["schema_state"] is None and rec["step_id"] is None


def test_progress_listener_gets_every_event_and_cannot_break_logging(log):
    seen = []
    log.listeners.append(seen.append)
    log.listeners.append(lambda r: 1 / 0)
    log.event("stage", stage="expand")
    log.check("x", True)
    assert [r["kind"] for r in seen] == ["stage", "check"]
    assert len(lines(log)) == 2


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (checks.CATALOGUE["old_write_new_read"], "both"),
        ([{"app": "old", "op": "write", "user": "S"}, {"app": "old", "op": "read", "user": "S"}],
         "old"),
        ([{"app": "new", "op": "read", "user": "S"}], "new"),
        ([], None),
    ],
)
def test_case_app_version(steps, expected):
    assert checks.case_app_version(steps) == expected


def test_agents_never_create_observations():
    files = list(Path(agents.__file__).parent.rglob("*.py"))
    assert Path(loop.__file__) in files and Path(roles.__file__) in files
    for path in files:
        text = path.read_text()
        assert not re.search(r"\.check\(|\.skip\(", text), f"{path} records an observation"


def test_runlogs_started_in_the_same_second_get_separate_directories(tmp_path, monkeypatch):
    from datetime import datetime as real

    import migproto.core.runlog as runlog

    class Frozen(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 10, 17, 21, 4, 17, tzinfo=tz)

    monkeypatch.setattr(runlog, "datetime", Frozen)
    a, b = RunLog("agent-loop-llm", root=tmp_path), RunLog("agent-loop-llm", root=tmp_path)
    assert a.run_id == "20261017-210417-agent-loop-llm"
    assert b.run_id == "20261017-210417-agent-loop-llm-2"
    assert a.dir != b.dir and a.dir.is_dir() and b.dir.is_dir()
