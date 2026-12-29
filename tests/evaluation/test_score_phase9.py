"""Phase 9 scoring on synthetic review folders. No model, database or saved run is needed."""

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

from migproto.agents.prompts import facts, roles
from migproto.agents.repair import sql_retry

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))
import score_phase9 as phase9  # noqa: E402

BROKEN = "CREATE TEMP TRIGGER test BEFORE UPDATE ON account_user EXECUTE FUNCTION target()"
FIXED = BROKEN.replace("TEMP ", "")
ADVISORY = ("CREATE TRIGGER test BEFORE INSERT ON account_user FOR EACH ROW "
            "WHEN (OLD.note IS NOT NULL) EXECUTE FUNCTION target()")
IDS = list(phase9.SELECTED)
driver = phase9.driver
SCORER_SHA = driver._sha(Path(phase9.__file__).read_bytes())


def _plan(sql=FIXED, plan_id="p"):
    return {"plan_id": plan_id, "stages": [
        {"id": "e", "kind": "sql", "phase": "expand",
         "sql": ["ALTER TABLE account_user ADD COLUMN extra text", sql]},
        {"id": "d", "kind": "deploy_new", "migration": "state_only"},
        {"id": "r", "kind": "retire_old"}]}


def _record(attempt, reply, total, error=None, valid=None, finish="stop"):
    return {"attempt": attempt, "messages": [{"role": "user", "content": "task"}],
            "response": reply if isinstance(reply, str) else json.dumps(reply),
            "seconds": 5.0, "finish_reason": finish, "error": error,
            "schema_valid": error is None if valid is None else valid,
            "usage": {"prompt_tokens": 100, "completion_tokens": total - 100,
                      "total_tokens": total, "prompt_tokens_details": {"cached_tokens": 10}}}


def _problem(run_id):
    """The error and the one-statement repair the controller derives for the broken draft."""
    sfacts = facts.for_scenario(phase9.SELECTED[run_id][0], roles.SEARCH_ROOTS)
    validator, draft = facts.plan_validator(sfacts), _plan(BROKEN)
    with pytest.raises(facts.SQLSyntaxError) as caught:
        validator(copy.deepcopy(draft))
    return caught.value, sql_retry.for_plan(draft, caught.value, validator,
                                            roles.plan_schema(sfacts.variants))


def _frozen(run_id):
    return _record(0, _plan(BROKEN), phase9.SELECTED[run_id][1], str(_problem(run_id)[0]))


def _patch(run_id, sql=FIXED, total=1000, **kwargs):
    metadata = dict(_problem(run_id)[1].metadata, draft_reply_sha256=hashlib.sha256(
        json.dumps(_plan(BROKEN)).encode()).hexdigest())
    return _record(1, {"sql": sql}, total, **kwargs) | {"sql_retry": metadata}


def _write(run, records, scenario, plan=None, verdict="FAIL", config=None, extra=None,
           exhausted=None, request_id="phase5", played=None):
    """A finished review folder whose summary agrees with its transcripts."""
    (run / "agents").mkdir(parents=True)
    transcripts = {"planner-1": records, **(extra or {})}
    for name, rs in transcripts.items():
        (run / "agents" / f"transcript-{name}.json").write_text(json.dumps(rs))
    (run / "agents" / "review-request.json").write_text(json.dumps(
        {"request_id": request_id, "scenario": scenario}))
    if plan:
        (run / "agents" / "planner-1.json").write_text(json.dumps(plan))
    calls = [r for rs in transcripts.values() for r in rs]
    used = [r["usage"] or {} for r in calls]
    totals = {"model_calls": len(calls), "unmetered_calls": sum(not u for u in used),
              "cached_prompt_tokens": 10 * len(calls), "cached_reported_calls": len(calls),
              "wall_seconds": 60.0, "model_seconds": 50.0, "exhausted_reason": exhausted}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        totals[key] = sum(u.get(key, 0) for u in used)
    (run / "summary.json").write_text(json.dumps({
        "run_id": run.name, "scenario": scenario, "verdict": verdict, "agent_totals": totals,
        "attempts": [], "outcome_counts": {}, "reason": None}))
    event = {"kind": "agent_config", "run_id": run.name, "scenario": scenario,
             "budget": dict(phase9.BUDGET), **phase9.SETTINGS, **(config or {})}
    events = [event] + ([{"kind": "frozen_opening", "run_id": run.name, **played}] if played else [])
    (run / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return run


def _live(root, i, arm, records, plan=None, verdict=None, record=None, **kwargs):
    """One finished review and the driver record its cell would have. `record` changes the latter."""
    base = root.parent if root.name == "again" else root
    cell = driver.CELLS.index((arm, driver.SOURCES[i]))
    config = {"solo_sql_retry": arm == "B", "timestamp": f"2026-12-28T10:00:{cell:02d}+00:00",
              **kwargs.pop("config", {})}
    source = phase9.load_source(base / IDS[i])
    verdict = verdict or ("FAIL" if plan else "ERROR")
    played = {"provenance": "replay", "source_run": IDS[i], "arm": arm,
              "reply_sha256": source.fingerprint()["reply_sha256"], "usage": source.frozen["usage"]}
    run = _write(root / f"live-{i}-{arm}", records, phase9.SELECTED[IDS[i]][0], plan, verdict, config,
                 request_id=f"phase9-{arm}-{driver.SOURCES[i]}", played=played, **kwargs)
    replies = records + [r for rs in (kwargs.get("extra") or {}).values() for r in rs]
    calls = [{"provenance": "live" if n else "frozen", "usage": r["usage"],
              "schema": "solo_sql_repair" if "sql_retry" in r else "migration_plan",
              "messages_sha256": driver._sha(r["messages"])} for n, r in enumerate(replies)]
    sidecar = {
        "mode": "live", "cell": driver.cell_name(cell + 1), "exit_code": phase9.EXIT_CODES[verdict],
        "arm": arm, "source_run": IDS[i], "source_reply": 0, "run": run.name, "refused": None,
        "fingerprint": source.fingerprint(), "calls": calls, "faults": [],
        "opening_prompt_count": "checked",
        "launch": {"allocation_id": "1", "concurrency": 8, "protocol_sha256": "p",
                   "serving_sha256": "s", "scorer_sha256": SCORER_SHA,
                   "settings": driver.COMMON | {"MIGPROTO_SOLO_SQL_RETRY": str(int(arm == "B"))},
                   "started_at": f"2026-12-28T10:00:{cell:02d}+00:00",
                   "finished_at": "2026-12-28T12:00:00+00:00"}}
    path = base / "cells" / sidecar["cell"] / "replay.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_merged(sidecar, record or {})))
    return run


def _merged(old, new):
    return {**old, **{k: _merged(old[k], v) if isinstance(v, dict) and isinstance(old.get(k), dict)
                      else v for k, v in new.items()}}


def _report(pairs, saleor=None):
    return phase9.report(pairs, saleor or {}, pairs[0][0].parent / "cells")


def _failed(run_id):
    """Both full-plan retries cut off, as in the Phase 5 baseline."""
    return [_frozen(run_id)] + [_record(n, "{", 5000, "Expecting ','", finish="length")
                                for n in (1, 2)]


@pytest.fixture
def experiment(tmp_path):
    """Draft 0 is gained by B. The others are valid in both arms, and B spends less."""
    pairs = []
    for i, run_id in enumerate(IDS):
        source = _write(tmp_path / run_id, [_frozen(run_id)], phase9.SELECTED[run_id][0],
                        verdict="ERROR")
        a = (_live(tmp_path, i, "A", _failed(run_id)) if i == 0 else
             _live(tmp_path, i, "A", [_frozen(run_id), _record(1, _plan(plan_id="full"), 4000)],
                   _plan(plan_id="full")))
        b = _live(tmp_path, i, "B", [_frozen(run_id), _patch(run_id)], _plan())
        pairs.append([source, a, b])
    return pairs


def _replace(pair, i, arm, *args, **kwargs):
    """Rewrite one review under a new root, so that its folder name stays the same."""
    pair["AB".index(arm) + 1] = _live(pair[0].parent / "again", i, arm, *args, **kwargs)


def _blockers(pairs):
    result = _report(pairs)
    assert result["decision"] == "blocked"
    assert result["criteria"] is None and result["median_opening_token_delta"] is None
    return " | ".join(result["blockers"])


def test_complete_experiment_advances(experiment):
    result = _report(experiment)
    assert result["blockers"] == [] and result["decision"] == "advance"
    assert [p["validity_change"] for p in result["pairs"]] == ["gained", "same", "same", "same"]
    assert [p["opening_token_delta_b_minus_a"] for p in result["pairs"]] == [-9000] + [-3000] * 3
    assert result["median_opening_token_delta"] == -3000 and result["notes"] == []
    first = result["pairs"][0]
    assert first["A"]["opening"]["cutoffs"] == 2 and first["A"]["opening"]["new_calls"] == 2
    # The frozen reply is charged to the review but is not part of the opening repair.
    assert first["B"]["opening"]["tokens"] == 1000
    assert first["B"]["review"]["total_tokens"] == 1000 + phase9.SELECTED[IDS[0]][1]


def test_more_valid_drafts_with_a_zero_median_does_not_advance(experiment):
    # The middle deltas cancel, so neither the largest saving nor the gain breaks the tie.
    for i in (2, 3):
        records = [_frozen(IDS[i]), _patch(IDS[i], total=7000)]
        _replace(experiment[i], i, "B", records, _plan())
    result = _report(experiment)
    assert result["blockers"] == [] and result["decision"] == "do_not_advance"
    assert [p["opening_token_delta_b_minus_a"] for p in result["pairs"]] == [-9000, -3000, 3000, 3000]
    assert result["median_opening_token_delta"] == 0
    assert result["criteria"] == {
        "no_draft_lost_validity": True,
        "at_least_one_draft_gained_validity": True,
        "median_token_delta_below_zero": False,
    }


def test_fewer_tokens_without_a_validity_gain_does_not_advance(experiment):
    full = _plan(plan_id="full")
    _replace(experiment[0], 0, "A", [_frozen(IDS[0]), _record(1, full, 4000)], full)
    result = _report(experiment)
    assert result["blockers"] == [] and result["decision"] == "do_not_advance"
    assert [p["validity_change"] for p in result["pairs"]] == ["same"] * 4
    assert result["median_opening_token_delta"] == -3000
    assert result["criteria"] == {
        "no_draft_lost_validity": True,
        "at_least_one_draft_gained_validity": False,
        "median_token_delta_below_zero": True,
    }


def test_later_requests_stay_out_of_the_opening_tokens(experiment):
    later = {"planner-1-preflight": [_record(0, _plan(), 7000)]}
    _replace(experiment[1], 1, "B", [_frozen(IDS[1]), _patch(IDS[1])], _plan(), extra=later)
    pair = _report(experiment)["pairs"][1]
    assert pair["B"]["opening"]["tokens"] == 1000
    assert pair["B"]["review"]["model_calls"] == 3


def test_a_failed_statement_retry_counts_with_the_full_retry_after_it(experiment):
    records = [_frozen(IDS[1]), _patch(IDS[1], sql="nonsense", error="does not parse"),
               _record(2, _plan(plan_id="full"), 4000)]
    _replace(experiment[1], 1, "B", records, _plan(plan_id="full"))
    opening = _report(experiment)["pairs"][1]["B"]["opening"]
    assert opening["valid"] is True and opening["tokens"] == 5000


def test_a_lost_draft_or_more_tokens_stops_advancement(experiment):
    records = [_frozen(IDS[1]), _patch(IDS[1], sql="nonsense", error="does not parse"),
               _record(2, "{", 5000, "Expecting ','", finish="length")]
    _replace(experiment[1], 1, "B", records)
    result = _report(experiment)
    assert result["decision"] == "do_not_advance"
    assert result["criteria"]["no_draft_lost_validity"] is False
    for i in (2, 3):
        _replace(experiment[i], i, "B", [_frozen(IDS[i]), _patch(IDS[i], total=9000)], _plan())
    assert _report(experiment)["criteria"]["median_token_delta_below_zero"] is False


def test_an_advisory_final_plan_is_not_a_valid_repair(experiment):
    note = "advisory pre-check not met on the final retry: OLD"
    records = _failed(IDS[0])[:2] + [_record(2, _plan(ADVISORY), 4000, note, valid=True)]
    _replace(experiment[0], 0, "A", records, _plan(ADVISORY))
    result = _report(experiment)
    assert result["blockers"] == []
    assert result["pairs"][0]["A"]["opening"]["valid"] is False


@pytest.mark.parametrize("case, expected", [
    ("missing_run", "no run folder"), ("missing_pair", "no pair was given"),
    ("usage", "usage is missing"), ("transport", "request failed"),
    ("stopped", "stopped before"), ("crash", "ERROR for a reason other"),
    ("no_summary", "summary.json is missing"), ("setting", "solo_repair_fallback"),
    ("scenario", "setting scenario"), ("swapped_arms", "setting solo_sql_retry"),
    ("other_draft", "not the source's frozen reply"), ("no_retry", "one-statement retry"),
    ("wrong_plan", "does not replay"), ("totals", "disagrees with the transcripts"),
])
def test_missing_or_contradictory_evidence_blocks(experiment, case, expected):
    pair, run_id = experiment[1], IDS[1]
    good = [_frozen(run_id), _patch(run_id)]
    if case == "missing_run":
        pair[2] = None
    elif case == "missing_pair":
        experiment.pop()
    elif case == "usage":
        good[1]["usage"] = None
        _replace(pair, 1, "B", good, _plan())
    elif case == "transport":
        lost = _patch(run_id, error="request failed: timeout") | {"usage": None, "response": None}
        _replace(pair, 1, "B", [good[0], lost, _record(2, _plan(), 4000)], _plan())
    elif case == "stopped":
        _replace(pair, 1, "B", good[:1], verdict="INCOMPLETE")
    elif case == "crash":
        _replace(pair, 1, "B", good, _plan(), verdict="ERROR")
    elif case == "no_summary":
        (pair[2] / "summary.json").unlink()
    elif case == "setting":
        _replace(pair, 1, "B", good, _plan(), config={"solo_repair_fallback": True})
    elif case == "scenario":
        _replace(pair, 1, "B", good, _plan(), config={"scenario": "move-columns"})
    elif case == "swapped_arms":
        pair[1], pair[2] = pair[2], pair[1]
    elif case == "other_draft":
        _replace(pair, 1, "B", [good[0] | {"response": "{}"}, good[1]], _plan())
    elif case == "no_retry":
        _replace(pair, 1, "B", [good[0], _record(1, _plan(), 4000)], _plan())
    elif case == "wrong_plan":
        _replace(pair, 1, "B", good, _plan(plan_id="another"))
    elif case == "totals":
        summary = json.loads((pair[2] / "summary.json").read_text())
        summary["agent_totals"]["total_tokens"] += 1
        (pair[2] / "summary.json").write_text(json.dumps(summary))
    assert expected in _blockers(experiment)


@pytest.mark.parametrize("record, expected", [
    ({"mode": "offline"}, "not live"),
    ({"refused": "opening request differs"}, "refused a request"),
    ({"exit_code": None}, "exit code"),
    ({"run": "another"}, "names another run"), ({"arm": "A"}, "names another arm"),
    ({"source_run": IDS[0]}, "names another source_run"),
    ({"fingerprint": {"reply_sha256": "0"}}, "fingerprint differs on reply_sha256"),
    ({"fingerprint": {"code_sha256": "0"}}, "the same code_sha256"),
    ({"calls": []}, "not one replayed reply"),
    ({"opening_prompt_count": "not checked against a server"}, "opening prompt's token count"),
    ({"faults": [{"request": "token count", "after_call": 2, "error": "ReadTimeout"}]},
     "request faults"),
    ({"launch": {"protocol_sha256": "other"}}, "the same protocol_sha256"),
    ({"launch": {"serving_sha256": "other"}}, "the same serving_sha256"),
    ({"launch": {"allocation_id": "2"}}, "the same allocation_id"),
    ({"launch": {"settings": {"MIGPROTO_LARGE_RUNS": "2"}}}, "other settings: MIGPROTO_LARGE_RUNS"),
    ({"launch": {"finished_at": None}}, "times are missing"),
    ({"launch": {"started_at": "2026-12-28T09:59:00+00:00"}}, "preregistered order"),
])
def test_a_wrong_driver_record_blocks(experiment, record, expected):
    _replace(experiment[1], 1, "B", [_frozen(IDS[1]), _patch(IDS[1])], _plan(), record=record)
    assert expected in _blockers(experiment)


@pytest.mark.parametrize("case, expected", [
    ("no record", "replay.json is missing"), ("replayed twice", "not one replayed reply"),
    ("other call", "do not match the recorded replies"), ("no event", "frozen_opening"),
    ("event from another draft", "frozen_opening"), ("concurrency", "above the configured")])
def test_driver_evidence_must_match_the_review(experiment, case, expected):
    run, cells = experiment[1][2], experiment[0][0].parent / "cells"
    path = cells / driver.cell_name(3) / "replay.json"
    record = json.loads(path.read_text())
    lines = (run / "events.jsonl").read_text().splitlines()
    if case == "no record":
        path.unlink()
    elif case == "replayed twice":
        record["calls"][1]["provenance"] = "frozen"
        path.write_text(json.dumps(record))
    elif case == "other call":
        record["calls"][1]["messages_sha256"] = "0"
        path.write_text(json.dumps(record))
    elif case == "no event":
        (run / "events.jsonl").write_text(lines[0] + "\n")
    elif case == "event from another draft":
        event = json.loads(lines[1]) | {"source_run": IDS[0]}
        (run / "events.jsonl").write_text(lines[0] + "\n" + json.dumps(event) + "\n")
    else:
        for each in cells.glob("*/replay.json"):
            each.write_text(json.dumps(_merged(json.loads(each.read_text()),
                                               {"launch": {"concurrency": 2}})))
    assert expected in _blockers(experiment)


@pytest.mark.parametrize("reason", [
    "wall-time budget exhausted (2100s)", "token budget exhausted (3819 prompt tokens, 9 remaining)"])
def test_a_limit_between_requests_is_an_ordinary_incomplete(experiment, reason):
    _replace(experiment[1], 1, "B", [_frozen(IDS[1]), _patch(IDS[1])], _plan(),
             verdict="INCOMPLETE", exhausted=reason)
    result = _report(experiment)
    assert result["decision"] == "advance"
    assert result["pairs"][1]["B"]["review"]["runner_verdict"] == "INCOMPLETE"


def test_a_request_cut_off_by_the_wall_limit_is_a_fault(experiment):
    late = _record(0, _plan(), 4000, "request failed: Read timed out") | {
        "usage": None, "response": None}
    _replace(experiment[1], 1, "B", [_frozen(IDS[1]), _patch(IDS[1])], _plan(),
             verdict="INCOMPLETE", exhausted="wall-time budget exhausted (2100s)",
             extra={"planner-1-preflight": [late]})
    assert "request failed" in _blockers(experiment)


def test_incomplete_needs_a_recorded_limit(experiment):
    _replace(experiment[1], 1, "B", [_frozen(IDS[1]), _patch(IDS[1])], _plan(),
             verdict="INCOMPLETE", exhausted="server exceeded token reservation (9/8)")
    assert "without a recorded call, token or time limit" in _blockers(experiment)


def test_missing_usage_is_unknown_not_zero(experiment):
    records = [_frozen(IDS[1]), _patch(IDS[1])]
    records[1]["usage"] = None
    _replace(experiment[1], 1, "B", records, _plan())
    pair = _report(experiment)["pairs"][1]
    assert pair["B"]["opening"]["tokens"] is None
    assert pair["opening_token_delta_b_minus_a"] is None and pair["validity_change"] is None


def test_historical_retries_cannot_pass_as_new_ones(experiment):
    old = _record(1, _plan(plan_id="full"), 4000)
    source = experiment[1][0]
    (source / "agents" / "transcript-planner-1.json").write_text(
        json.dumps([_frozen(IDS[1]), old]))
    assert "historical retry" in _blockers(experiment)


@pytest.mark.parametrize("case", ["historical", "same_review", "same_draft", "unselected"])
def test_bad_mappings_are_refused(experiment, case):
    if case == "historical":
        experiment[0][1] = experiment[1][0]
    elif case == "same_review":
        experiment[0][1] = experiment[1][1]
    elif case == "same_draft":
        experiment[0][0] = experiment[1][0]
    else:
        experiment[0][0] = experiment[0][1].with_name("20261227-003857-agent-loop-llm")
    with pytest.raises(ValueError):
        _report(experiment)


def test_both_judges_are_reported_without_changing_the_rule(experiment):
    good = [_frozen(IDS[1]), _patch(IDS[1])]
    _replace(experiment[1], 1, "B", good, _plan(), verdict="PASS")
    run_id = experiment[1][2].name
    review = _report(experiment)["pairs"][1]["B"]["review"]
    assert (review["saleor"], review["joint_pass"]) == ("unknown", None)
    row = {"review": run_id, "runner_verdict": "PASS", "saleor": {"verdict": "fail"}}
    result = _report(experiment, {run_id: row})
    review = result["pairs"][1]["B"]["review"]
    assert (review["saleor"], review["joint_pass"]) == ("fail", False)
    assert result["decision"] == "advance"


def test_a_different_launch_order_is_noted(experiment):
    _replace(experiment[1], 1, "B", [_frozen(IDS[1]), _patch(IDS[1])], _plan(),
             config={"timestamp": "2026-12-28T11:00:00+00:00"})
    result = _report(experiment)
    assert result["decision"] == "advance" and "launch order" in result["notes"][0]


def test_command_line_exit_codes(experiment, capsys):
    argv = ["--cells", str(experiment[0][0].parent / "cells"),
            *(x for pair in experiment for x in ("--pair", *map(str, pair)))]
    assert phase9.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "advance"
    argv[-1] = "-"
    assert phase9.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["decision"] == "blocked"


@pytest.mark.local_artifacts(*(f"runs/{run_id}" for run_id in IDS))
@pytest.mark.parametrize("run_id", IDS)
def test_saved_phase5_drafts_are_the_preregistered_ones(run_id):
    source = phase9.load_source(ROOT / "runs" / run_id)
    assert source.scenario == phase9.SELECTED[run_id][0]
