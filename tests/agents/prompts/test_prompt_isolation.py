"""Rendered prompts must not contain the answers that AGENTS.md hides from evaluated agents.

Each review runs with a fake model, a failing dry run and a failing runner, so the first plan,
the repair and the revision prompts are all rendered. Two checks: no known answer is in the
prompts, and no hidden file was opened on the way.
"""

import json

import pytest
from prompt_helpers import (CapturingLLM, answers_in, reference_plans, scripted_answers,
                            verdict_labels, watch_hidden_files)

from migproto import runner_api
from migproto.agents import loop
from migproto.agents.prompts import facts, roles
from migproto.core.config import ROOT
from migproto.core.runlog import RunLog
from migproto.definitions import scenarios
from migproto.runner import staged

GROUND_TRUTH = "research/scenarios/proposals/manual/investigator_ground_truth.json"


@pytest.mark.parametrize("topology", ["roles", "single", "solo", "parallel", "swarm"])
@pytest.mark.parametrize("scenario_id", sorted(scenarios.SCENARIOS))
def test_a_review_shows_no_answers(monkeypatch, tmp_path, scenario_id, topology):
    monkeypatch.setattr(roles, "gather_hits", lambda *a, **k: [
        {"ref": "saleor/account/models.py:1", "line": "x", "context": "x = 1"}])
    monkeypatch.setattr(loop, "SWARM_SIZE", 2)
    monkeypatch.setattr(loop, "PREFLIGHT", True)
    monkeypatch.setattr(runner_api, "dry_run", lambda *a, **k: {
        "stages": [], "probes": [], "first_error": {"stage": "e", "error": "fake dry-run error"}})

    def fake_run(log, plan, tests, provenance, keep_db=False, scenario=None):
        assert scenario == scenario_id
        assert "recommendation" not in plan       # agent-side field never reaches the runner
        log.check("fake-runner-check", False, provenance="runner")
        return {"ok": False, "plan_id": plan["plan_id"], "halted": "fake", "stages": [],
                "failed_checks": [], "recommendation": "reject"}

    monkeypatch.setattr(staged, "run", fake_run)
    llm = CapturingLLM(next(iter(scenarios.get(scenario_id).variants)), new_plans=True)
    opened = watch_hidden_files(monkeypatch)
    result = loop.run_review(RunLog("t", root=tmp_path), "llm", llm=llm,
                             topology=topology, scenario=scenario_id)
    monkeypatch.undo()
    assert result["scenario"] == scenario_id
    assert len(result["attempts"]) >= 2, result["reason"]
    rendered = "\n".join(llm.calls)
    assert "fake-runner-check" in rendered
    assert ("fake dry-run error" in rendered) == (topology != "parallel")   # it has no dry run
    assert answers_in(rendered) == []
    # The controller reads this one to score the investigator. Its text must stay out as well.
    assert set(opened) <= {GROUND_TRUTH}


def test_the_checks_above_can_see_a_leak(monkeypatch):
    trigger = max(scripted_answers(), key=len)
    assert "\n" in trigger
    for text in (trigger, json.dumps({"sql": trigger}),
                 next(iter(reference_plans())), "see research/scenarios/cases/rename-note.md"):
        assert answers_in(text)
    opened = watch_hidden_files(monkeypatch)
    page = ROOT / "research" / "scenarios" / "cases" / "rename-note.md"
    page.read_text()
    with page.open(), open(page):
        pass
    assert opened == ["research/scenarios/cases/rename-note.md"] * 3


def test_answer_corpus_is_not_empty():
    assert len(scripted_answers()) > 40
    assert len(verdict_labels()) > 40
    assert len(reference_plans()) > 5


def test_non_rename_contract_names_scenario_checks():
    sc = scenarios.get("add-required-column")
    text = facts.contract_text(sc)
    assert "marketing_opt_in" in text and "state_only" in text
    assert "retire_old" in text and "repeat_until_zero_rows" in text
    assert "exactly as written" in text
    only_apply = facts.contract_text(scenarios.get("add-table"))
    assert 'must set "migration": "apply"' in only_apply
