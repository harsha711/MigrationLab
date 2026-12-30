import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from migproto.agents.client.budget import BudgetExceeded, PreDispatchBudgetRefusal, ReviewBudget
from migproto.agents.prompts.request import load_review_request


def test_parallel_calls_share_allowances_and_reuse_unused_tokens():
    budget = ReviewBudget(max_total_tokens=50, max_wall_seconds=5)
    first = budget.begin_call(prompt=10, max_completion=20)
    second = budget.begin_call(prompt=5, max_completion=15)
    assert budget.snapshot()["remaining"]["tokens"] == 0
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(budget.begin_call, prompt=10, max_completion=20)
        budget.finish_call({"total_tokens": 15}, 0.1, reserved=first)
        budget.finish_call({"total_tokens": 10}, 0.1, reserved=second)
        third = pending.result(timeout=2)
    assert third == 25
    budget.finish_call({"total_tokens": 25}, 0.1, reserved=third)
    assert budget.total_tokens == 50 and budget.reserved_tokens == 0
    with pytest.raises(BudgetExceeded, match="token budget"):
        budget.begin_call()


def test_server_ignoring_limit_stops_further_calls():
    budget = ReviewBudget(max_total_tokens=100)
    reserved = budget.begin_call(prompt=10, max_completion=20)
    with pytest.raises(BudgetExceeded, match="server exceeded") as overrun:
        budget.finish_call({"total_tokens": 31}, 0.1, reserved=reserved)
    assert budget.total_tokens == 31 and budget.reserved_tokens == 0
    assert type(overrun.value) is BudgetExceeded
    with pytest.raises(BudgetExceeded, match="server exceeded") as next_call:
        budget.begin_call(prompt=10, max_completion=20)
    assert type(next_call.value) is BudgetExceeded


def test_default_request_is_backward_compatible():
    request = load_review_request(None, "scripted")
    assert request["change"]["old_column"] == "note"
    assert request["change"]["new_column"] == "customer_note"
    assert request["agent_topology"] == "roles"
    assert request["budget"] == {
        "max_revisions": 1,
        "max_model_calls": 10,
        "max_total_tokens": 40_000,
        "max_wall_seconds": 600,
    }


def test_topology_override_does_not_mutate_input():
    raw = {
        "change": {"description": "rename a column"},
        "agent_topology": "roles",
        "budget": {},
    }
    loaded = load_review_request(raw, "llm", "single")
    assert loaded["agent_topology"] == "single"
    assert loaded["mode"] == "llm"
    assert raw["agent_topology"] == "roles"


def test_combined_call_and_token_budget():
    budget = ReviewBudget(max_model_calls=1, max_total_tokens=3)
    budget.begin_call()
    budget.finish_call({"prompt_tokens": 1, "completion_tokens": 2}, 0.5, valid=True)
    with pytest.raises(PreDispatchBudgetRefusal, match="model-call budget") as refusal:
        budget.begin_call()
    assert refusal.value.limit == "model_calls"
    assert budget.snapshot()["valid_proposal_rate"] == 1.0


def test_token_overrun_is_incomplete_condition():
    budget = ReviewBudget(max_total_tokens=2)
    budget.begin_call()
    with pytest.raises(BudgetExceeded, match="token budget") as overrun:
        budget.finish_call({"total_tokens": 3}, 0.1)
    assert type(overrun.value) is BudgetExceeded


def test_wall_time_takes_precedence_over_pre_dispatch_refusals():
    budget = ReviewBudget(max_model_calls=0, max_total_tokens=0)
    budget.started -= budget.max_wall_seconds
    with pytest.raises(BudgetExceeded, match="wall-time budget") as expired:
        budget.begin_call()
    assert type(expired.value) is BudgetExceeded


def test_scenario_request_uses_the_catalogue_change():
    request = load_review_request(None, "llm", scenario="add-required-column")
    assert request["scenario"] == "add-required-column"
    assert request["change"]["new_column"] == "marketing_opt_in"
    assert load_review_request(None, "llm")["scenario"] == "rename-note"


def test_request_may_not_contradict_its_scenario():
    raw = {"scenario": "drop-column", "change": {"description": "x", "old_column": "email"}}
    with pytest.raises(ValueError, match="contradicts"):
        load_review_request(raw, "llm")
    with pytest.raises(ValueError, match="unknown scenario"):
        load_review_request(None, "llm", scenario="no-such-scenario")


def test_human_feedback_is_marked_as_human_assisted():
    raw = {"scenario": "rename-note", "change": {"description": "x"},
           "human_feedback": [{"kind": "issue", "text": "keep old readers",
                               "author": "reviewer", "at": "2026-10-18T00:00:00Z"}]}
    assert load_review_request(raw, "llm")["source_tags"] == ["human-assisted"]
    raw["human_feedback"][0]["at"] = "tomorrow"
    with pytest.raises(ValueError, match="ISO timestamp"):
        load_review_request(raw, "llm")


def test_rename_scenario_text_is_unchanged():
    from migproto.agents.prompts.request import scenario_text
    text = scenario_text(load_review_request(None, "llm"))
    assert "Table: account_user; old column: note; new column: customer_note.\n" in text
    assert "Application versions: old=old, new=new-staged.\n" in text


def test_human_feedback_is_logged_without_colliding_with_the_event_kind(tmp_path):
    from migproto.agents import loop
    from migproto.core.runlog import RunLog

    log = RunLog("test", root=tmp_path)
    item = {"kind": "issue", "text": "batch the backfill", "author": "reviewer",
            "at": "2026-10-18T00:00:00Z"}
    loop._log_human_feedback(log, {"human_feedback": [item]})
    events = [json.loads(line) for line in (log.dir / "events.jsonl").read_text().splitlines()]
    fb = [e for e in events if e["kind"] == "human_feedback"]
    assert fb and fb[0]["feedback_kind"] == "issue" and fb[0]["provenance"] == "human"


def test_continue_from_loads_the_selected_plan_and_runner_outcome(tmp_path):
    from migproto.agents import loop
    from migproto.core.runlog import RunLog

    parent = tmp_path / "20261018-010101-agent-loop-llm"
    parent.mkdir()
    (parent / "summary.json").write_text(json.dumps({"attempts": [{
        "attempt": 2, "plan_id": "a2-parent", "ok": False, "halted": "contract skipped",
        "failed_checks": ["case.old_write_new_read"],
    }]}))
    (parent / "plan-a2-parent.json").write_text(json.dumps({"plan_id": "a2-parent"}))
    log = RunLog("child", root=tmp_path)
    plan, feedback = loop._continuation_base(log, {"continue_from": {
        "run_id": parent.name, "attempt": 2,
    }})
    assert plan["plan_id"] == "a2-parent"
    assert feedback["failed_checks"] == [{"name": "case.old_write_new_read"}]


@pytest.mark.parametrize("wall", [float("nan"), float("inf"), float("-inf"), 0, -1, "60"])
def test_the_wall_budget_must_be_a_positive_finite_number(wall):
    with pytest.raises(ValueError, match="max_wall_seconds must be"):
        ReviewBudget.from_dict({"max_wall_seconds": wall})
