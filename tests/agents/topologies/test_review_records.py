"""What every topology must record, whatever its agents say: the runner's verdict, each failed
attempt in full, and agent text that is never mistaken for a runner result."""

import json
from itertools import count

import pytest
from agent_fakes import FakeLLM, rename_plan

from migproto import runner_api
from migproto.agents import loop
from migproto.agents.client.budget import ReviewBudget
from migproto.agents.client.llm import LLMError
from migproto.agents.prompts import roles
from migproto.core.runlog import RunLog
from migproto.runner import staged

AGENT = "agent:nemotron-test"
NOT_PASSED = ["fail", "refused", "error"]


class ReviewLLM(FakeLLM):
    """Sends a different plan each time. `invalid_after`: every later plan reply is unusable."""

    def __init__(self, recommendation=None, invalid_after=None):
        super().__init__(ReviewBudget(max_revisions=1, max_model_calls=50,
                                      max_total_tokens=10**6), recommendation)
        self.numbers, self.invalid_after = count(1), invalid_after

    def chat_json(self, system, user, transcript, validator=None, response_schema=None,
                  history=None, **_):
        name = response_schema["name"] if response_schema else ""
        if name == "tester_proposal":
            return {"checks": ["old_write_old_read"], "custom_cases": []}
        if name != "migration_plan":
            return super().chat_json(system, user, transcript, validator, response_schema, history)
        n = next(self.numbers)
        if self.invalid_after and n > self.invalid_after:
            raise LLMError("no JSON object found")
        self.prompts.append(user)
        plan = rename_plan(recommendation=self.recommendation)
        plan["stages"][0]["sql"].append(f"COMMENT ON TABLE account_user IS '{n}'")
        return validator(plan)


@pytest.fixture(params=["roles", "single", "solo", "parallel", "swarm", "swarm-v2"])
def review(request, monkeypatch, tmp_path):
    """Run one review whose attempts fail until `passes_on`. One planner per round."""
    monkeypatch.setattr(roles, "gather_hits", lambda *a, **k: [])
    monkeypatch.setattr(runner_api, "dry_run", lambda *a, **k: {
        "stages": [], "probes": [], "first_error": None})
    monkeypatch.setattr(loop, "SWARM_V2", request.param == "swarm-v2")
    for name in ("SWARM_SIZE", "PARALLEL_PLANNERS"):
        monkeypatch.setattr(loop, name, 1)
    monkeypatch.setattr(loop, "TESTER_CASES", True)

    def go(llm, passes_on=None):
        go.tests = []

        def run(log, plan, tests, provenance, keep_db=False, scenario=None):
            go.tests.append(tests)
            ok = len(go.tests) == passes_on
            for outcome in ["pass"] if ok else NOT_PASSED:
                log.check(f"runner.{outcome}", ok, outcome=outcome)
            return {"ok": ok, "plan_id": plan["plan_id"], "halted": None, "stages": [],
                    "failed_checks": [], "recommendation": llm.recommendation}

        monkeypatch.setattr(staged, "run", run)
        log = RunLog("t", root=tmp_path)
        result = loop.run_review(log, "llm", llm=llm, topology=request.param.partition("-")[0])
        go.events = [json.loads(line) for line in (log.dir / "events.jsonl").open()]
        return result

    go.topology = request.param
    return go


def test_a_failed_attempt_is_kept_in_full_next_to_the_one_that_passed(review):
    llm = ReviewLLM()
    result = review(llm, passes_on=2)
    assert (result["verdict"], result["ok"]) == ("PASS", True), result["reason"]
    failed = [f"runner.{outcome}" for outcome in NOT_PASSED]
    assert [(a["ok"], a["failed_checks"]) for a in result["attempts"]] == [
        (False, failed), (True, [])]
    assert all(name in llm.prompts[-1] for name in failed)   # the revision sees all three
    recorded = [e for e in review.events if e["kind"] == "attempt_result"]
    assert [(e["status"], e["failed"], e["provenance"]) for e in recorded] == [
        ("FAIL", failed, "runner"), ("PASS", [], "runner")]
    checks = [e for e in review.events if e["kind"] == "check"]
    assert [c["attempt_id"].rpartition("/")[2] for c in checks] == ["a1"] * 3 + ["a2"]


def test_agent_text_is_never_recorded_as_a_runner_result(review):
    review(ReviewLLM(), passes_on=2)
    checks = [e for e in review.events if e["kind"] == "check"]
    assert {c["provenance"] for c in checks} == {"runner"}
    assert len(checks) == 4                             # only what the runner itself recorded
    claims = [e for e in review.events if e["kind"] == "agent_claim"]
    assert bool(claims) == (review.topology in ("roles", "single"))
    for claim in claims:
        assert claim["provenance"] == AGENT
        assert not {"status", "outcome", "verdict"} & set(claim)
        assert claim["evidence"] == [c["observation_id"] for c in checks[:3]]
    assert {e["provenance"] for e in review.events if e["kind"] == "proposal"} == {AGENT}


def test_tester_cases_reach_the_runner_as_the_agents_own(review):
    review(ReviewLLM(), passes_on=1)
    expected = ({"checks": ["old_write_old_read"], "custom_cases": [], "provenance": AGENT}
                if review.topology in ("roles", "single", "parallel") else None)
    assert review.tests == [expected]


@pytest.mark.parametrize("llm, attempts", [
    (dict(), 2),                                  # every revision fails
    (dict(recommendation="reject"), None),        # planner and runner agree to reject
    (dict(invalid_after=1), 1),                   # the revision is unusable
])
def test_a_review_without_a_passing_plan_fails(review, llm, attempts):
    result = review(ReviewLLM(**llm))
    assert (result["verdict"], result["ok"]) == ("FAIL", False)
    assert not any(a["ok"] for a in result["attempts"])
    assert attempts in (None, len(result["attempts"]))


def test_a_reply_to_human_feedback_is_a_claim(tmp_path):
    log = RunLog("t", root=tmp_path)
    loop._emit_addressed_feedback(log, AGENT, 2, {"addressed_feedback": [{"id": "f1"}]})
    event, = [json.loads(line) for line in (log.dir / "events.jsonl").open()]
    assert (event["kind"], event["provenance"]) == ("agent_claim", AGENT)
    assert not {"status", "outcome", "verdict"} & set(event) and not log.checks
