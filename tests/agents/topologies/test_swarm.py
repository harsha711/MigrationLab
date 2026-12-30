"""Topology `swarm`: merge, dry-run filter, selection, trail and budget behaviour."""

import copy
import json

import pytest
from agent_fakes import fake_runner as _runner
from prompt_helpers import answers_in
from swarm_fakes import REQUEST, SwarmLLM, add, report
from swarm_fakes import swarm_plan as plan

from migproto import runner_api
from migproto.agents import loop
from migproto.agents.prompts import roles
from migproto.agents.topologies import swarm
from migproto.core.runlog import RunLog
from migproto.definitions import scenarios
from migproto.runner import staged


def test_identical_plans_merge_and_one_plan_is_executed_per_round(setup):
    llm = SwarmLLM(lambda rnd, n: add("a") if n < 4 else add("b"))
    result, executed, dried, events = setup(llm, [0])
    assert result["verdict"] == "PASS" and len(result["attempts"]) == 1
    assert dried == [add("a"), add("b")]             # four planners, two distinct plans
    assert executed == [(add("a"), None)]            # majority; no tester cases
    assert "selector-1" not in llm.prompts           # same behaviour: nothing to choose
    assert result["agent_totals"]["model_calls"] == 5
    assert len({llm.prompts[f"planner-1-{n}"] for n in range(1, 5)}) == 4   # different focus


def test_selector_can_overrule_the_majority_on_dry_run_facts(setup):
    llm = SwarmLLM(lambda rnd, n: add("a") if n < 4 else add("b"), choice=2)
    result, executed, _, events = setup(
        llm, [0], dry=lambda p: report(synced="ADD COLUMN b" in p["stages"][0]["sql"][0]))
    assert executed[0][0] == add("b")
    assert '"proposed_by_planners": 3' in llm.prompts["selector-1"]
    chosen = [e for e in events if e["kind"] == "proposal"]
    assert chosen[0]["chosen_by"] == "selector" and chosen[0]["support"] == 1


def test_plans_with_dry_run_errors_are_not_executed_while_a_clean_one_exists(setup):
    llm = SwarmLLM(lambda rnd, n: add("a") if n < 4 else add("b"))
    _, executed, _, _ = setup(
        llm, [0], dry=lambda p: report("boom" if "COLUMN a" in p["stages"][0]["sql"][0]
                                       else None))
    assert executed[0][0] == add("b")


def test_failed_round_leaves_a_trail_and_a_failed_plan_is_not_repeated(setup):
    llm = SwarmLLM(lambda rnd, n: add("a") if n < 4 else add(f"b{rnd}"))
    result, executed, _, _ = setup(llm, [2, 0])
    assert [sql for sql, _ in executed] == [add("a"), add("b2")]
    repair, restart = llm.prompts["planner-2-1"], llm.prompts["planner-2-2"]
    assert "EXECUTED and FAILED" in repair and "EXECUTED and FAILED" not in restart
    assert "case.0" in restart and "not executed" in restart
    assert "Other plans already tried" not in llm.prompts["planner-1-1"]


def test_sharing_off_is_an_independent_control(setup, monkeypatch):
    monkeypatch.setattr(loop, "SWARM_SHARE", False)
    llm = SwarmLLM(lambda rnd, n: add("a") if n < 4 else add(f"b{rnd}"), choice=2)
    _, executed, _, _ = setup(
        llm, [1, 0], dry=lambda p: report(synced="COLUMN b" in p["stages"][0]["sql"][0]))
    assert executed[0][0] == add("a")
    assert not [k for k in llm.prompts if k.startswith("selector")]
    assert not [u for u in llm.prompts.values() if "Other plans already tried" in u]


def test_executions_never_exceed_the_shared_revision_budget(setup):
    llm = SwarmLLM(lambda rnd, n: add(f"c{rnd}_{n}"))
    result, executed, _, _ = setup(llm, [1, 1, 1])
    assert result["verdict"] == "FAIL" and len(executed) == 3    # max_revisions + 1


def test_round_shrinks_to_the_remaining_call_budget(setup):
    llm = SwarmLLM(lambda rnd, n: add(f"c{rnd}_{n}"), max_model_calls=8)
    _, _, _, events = setup(llm, [1, 0])
    assert [e["planners"] for e in events if e["kind"] == "swarm_round"] == [4, 2]


def test_trail_is_bounded_and_keeps_executed_plans_first():
    c = {"plan": plan("SELECT " + "x" * 3000), "report": report()}
    trail = [swarm.trail_entry(c, {"failed_checks": ["kept"]})] + [swarm.trail_entry(c)] * 9
    text = swarm.render_trail(trail, limit=8000)
    assert "kept" in text and len(json.loads(text)) == 2


def test_fingerprint_ignores_names_but_not_sql():
    a, b = plan(), plan()
    b["plan_id"], b["stages"][0]["id"], b["stages"][0]["description"] = "q", "z", "words"
    assert swarm.fingerprint(a) == swarm.fingerprint(b)
    assert swarm.fingerprint(a) != swarm.fingerprint(plan("ALTER TABLE account_user DROP note"))


@pytest.mark.parametrize("scenario_id", sorted(scenarios.SCENARIOS))
def test_swarm_prompts_contain_no_answers(monkeypatch, tmp_path, scenario_id):
    """Same rule as test_prompt_isolation, for the planner, trail and selector prompts."""
    monkeypatch.setattr(roles, "gather_hits", lambda *a, **k: [])
    monkeypatch.setattr(loop, "SWARM_SIZE", 3)
    sc = scenarios.get(scenario_id)
    migration = "state_only" if "state_only" in sc.variants else "apply"

    class LLM(SwarmLLM):
        def __copy__(self):
            new = object.__new__(LLM)
            new.__dict__.update(self.__dict__)
            return new

        def chat_json(self, system, user, transcript, validator=None, **k):
            if not self.trace_name.startswith("planner"):
                return super().chat_json(system, user, transcript, validator)
            self.budget.begin_call()
            with self.lock:
                self.prompts[self.trace_name] = system + user
            p = plan(f"COMMENT ON TABLE account_user IS '{self.trace_name}'")
            p["stages"][1]["migration"] = migration
            return validator(p)

    monkeypatch.setattr(runner_api, "dry_run", lambda sid, p: report(
        synced=p["stages"][0]["sql"][0].endswith("-1'")))
    monkeypatch.setattr(staged, "run", _runner([1, 1, 1], recommendation="reject")[1])
    llm = LLM(None)
    result = loop.run_review(RunLog("t", root=tmp_path), "llm", llm=llm, topology="swarm",
                             scenario=scenario_id)
    assert len(result["attempts"]) == 3 and "selector-2" in llm.prompts, result["reason"]
    rendered = "\n".join(llm.prompts.values())
    assert answers_in(rendered) == []


# --- version 2 ------------------------------------------------------------------------------

def flagged(*flags, error=None):
    return {**report(error), "flags": list(flags)}


@pytest.fixture
def v2(setup, monkeypatch):
    monkeypatch.setattr(loop, "SWARM_V2", True)
    return setup


def test_v2_skips_investigator_and_selector_and_picks_the_cleanest_plan(v2):
    llm = SwarmLLM(lambda rnd, n: add("a") if n < 4 else add("b"))
    result, executed, _, events = v2(
        llm, [0], dry=lambda p: flagged(*(["note lost"] if "COLUMN a" in p["stages"][0]["sql"][0]
                                          else [])))
    assert [sql for sql, _ in executed] == [add("b")]          # one vote beats three
    assert sorted(llm.prompts) == [f"planner-1-{n}" for n in range(1, 5)]
    assert result["agent_totals"]["model_calls"] == 4
    assert next(e for e in events if e["kind"] == "proposal")["chosen_by"] == "dry-run facts"
    assert "Investigator findings" not in llm.prompts["planner-1-1"]


def test_v2_repairs_before_executing_only_when_every_plan_has_a_problem(v2, monkeypatch):
    class LLM(SwarmLLM):
        def __copy__(self):
            new = object.__new__(LLM)
            new.__dict__.update(self.__dict__)
            return new

        def chat_json(self, system, user, transcript, validator=None, **k):
            if not self.trace_name.endswith("-repair"):
                return super().chat_json(system, user, transcript, validator)
            with self.lock:
                self.prompts[self.trace_name] = user
            return validator(copy.deepcopy(plan(add("fixed"))))

    llm = LLM(lambda rnd, n: add("a") if n < 4 else add("b"))
    _, executed, _, events = v2(
        llm, [0], dry=lambda p: flagged(*([] if "fixed" in p["stages"][0]["sql"][0]
                                          else ["note lost"])))
    assert [sql for sql, _ in executed] == [add("fixed")]
    assert "note lost" in llm.prompts["planner-1-1-repair"]
    assert next(e for e in events if e["kind"] == "swarm_repair")["plans"] == 2


def test_v2_rank_prefers_clean_then_not_giving_up_then_support():
    def c(name, dry, votes=1, **top):
        return {"plan": plan(add(name), **top), "key": name, "votes": votes, "planners": [1],
                "report": dry}
    err, bad = c("err", flagged(error="boom"), 4), c("bad", flagged("x"), 3)
    quits, works = c("quits", flagged(), 5, recommendation="reject"), c("works", flagged())
    order = [x["key"] for x in swarm.rank([err, bad, quits, works], set())]
    assert order == ["works", "quits", "bad", "err"]
    assert [x["key"] for x in swarm.rank([works, bad], {"works"})] == ["bad"]


def test_v2_rank_reads_a_dry_run_where_the_customer_is_gone():
    """The move-columns dry run reports "no row" after a deletion instead of column values."""
    def c(name, *after, flags=()):
        probe = {"point": "p", "writes": [{"write": "the old version deletes a customer",
                                           "after": a} for a in after]}
        return {"plan": plan(add(name)), "key": name, "votes": 1, "planners": [1],
                "report": {**flagged(*flags), "probes": [probe]}}
    kept = {"note": "old", "language_code": "en"}
    ranked = swarm.rank([c("keeps", kept, flags=["row kept"]), c("a", "no row"), c("b", "no row")],
                        set())
    assert [(x["key"], x["support"]) for x in ranked] == [("a", 2), ("b", 2), ("keeps", 1)]


def test_v2_one_reject_round_does_not_end_the_review(monkeypatch, tmp_path):
    monkeypatch.setattr(loop, "SWARM_V2", True)

    class LLM(SwarmLLM):
        def __copy__(self):
            new = object.__new__(LLM)
            new.__dict__.update(self.__dict__)
            return new

        def chat_json(self, *a, validator=None, **k):
            return super().chat_json(*a, validator=lambda p: validator(
                {**p, "recommendation": "reject"}), **k)

    monkeypatch.setattr(roles, "gather_hits", lambda *a, **k: [])
    monkeypatch.setattr(loop, "SWARM_SIZE", 3)
    monkeypatch.setattr(runner_api, "dry_run", lambda sid, p: flagged())
    monkeypatch.setattr(staged, "run", _runner([1] * 5, recommendation="reject")[1])
    result = loop.run_review(RunLog("t", root=tmp_path), "llm", request=REQUEST, llm=LLM(
        lambda rnd, n: add(f"c{rnd}_{n}"), max_revisions=4))
    assert len(result["attempts"]) == 2      # asked once more, then the answer stands


def test_v2_trail_lists_problems_instead_of_every_write():
    entry = swarm.trail_entry({"plan": plan(), "report": flagged("note lost")})
    assert entry["dry_run_problems"] == ["note lost"] and "dry_run_writes" not in entry


def test_goal_is_stated_to_every_topology(v2, monkeypatch):
    monkeypatch.setattr(loop, "STATE_GOAL", True)
    llm = SwarmLLM(lambda rnd, n: add("a"))
    v2(llm, [0], dry=lambda p: flagged())
    assert loop.GOAL in llm.prompts["planner-1-1"]


def test_plans_that_differ_inside_quotes_are_not_merged():
    one, other = (plan(f"UPDATE account_user SET note = 'x' WHERE email LIKE '{d}'")
                  for d in ("%@SEED.TEST", "%@seed.test"))
    assert swarm.fingerprint(one) != swarm.fingerprint(other)
    assert swarm.fingerprint(plan("UPDATE t  SET a = 1;")) == swarm.fingerprint(
        plan("update t set a = 1"))


class CappedLLM(SwarmLLM):
    """The fourth planner needs a retry that the call budget no longer pays for."""

    def __copy__(self):
        new = object.__new__(CappedLLM)
        new.__dict__.update(self.__dict__)
        return new

    def chat_json(self, *args, **kwargs):
        if self.trace_name == "planner-1-4":
            self.budget._exhaust("model-call budget exhausted (4)")
        return super().chat_json(*args, **kwargs)


@pytest.mark.parametrize("failures, verdict", [(0, "PASS"), (1, "INCOMPLETE")])
def test_plans_received_before_the_budget_ran_out_are_still_used(v2, failures, verdict):
    llm = CappedLLM(lambda rnd, n: add("a"))
    result, executed, _, _ = v2(llm, [failures], dry=lambda p: flagged("x"))
    assert (result["verdict"], len(executed)) == (verdict, 1)
    assert sorted(llm.prompts) == ["planner-1-1", "planner-1-2", "planner-1-3"]  # no later calls


def test_a_budget_that_ran_out_before_any_plan_is_incomplete(v2):
    llm = SwarmLLM(lambda rnd, n: add("a"), max_total_tokens=5)
    result, executed, _, _ = v2(llm, [])
    assert (result["verdict"], executed) == ("INCOMPLETE", [])


def test_broken_rules_survive_a_long_dry_run_report(v2):
    llm = SwarmLLM(lambda rnd, n: add("a"))
    v2(llm, [1, 1, 1], dry=lambda p: {**flagged("note lost"), "stages": [{"id": "s" * 40_000}]})
    assert "note lost" in llm.prompts["planner-1-1-repair"]


def test_v2_repairs_again_while_allowed_and_only_the_better_half(v2, monkeypatch):
    monkeypatch.setattr(loop, "DRY_RUN_FIXES", 3)

    class LLM(SwarmLLM):
        def __copy__(self):
            new = object.__new__(LLM)
            new.__dict__.update(self.__dict__)
            return new

        def chat_json(self, system, user, transcript, validator=None, **k):
            if "-repair" not in self.trace_name:
                return super().chat_json(system, user, transcript, validator)
            with self.lock:
                self.prompts[self.trace_name] = user
            planner = self.trace_name.split("-")[2]
            fixed = "done" if self.trace_name.endswith("repair-2") else "half"
            return validator(copy.deepcopy(plan(add(f"{fixed}{planner}"))))

    llm = LLM(lambda rnd, n: add(f"c{n}"))
    _, executed, _, events = v2(llm, [0], dry=lambda p: flagged(
        *([] if "done" in p["stages"][0]["sql"][0] else ["note lost"])))
    assert "done" in executed[0][0] and len(executed) == 1
    waves = [e["plans"] for e in events if e["kind"] == "swarm_repair"]
    assert waves == [4, 2]                     # each planner's newest plan, then the better half
    again = next(u for k, u in llm.prompts.items() if k.endswith("repair-2"))
    assert "half" in again                     # it repairs its own last fix


def test_agents_are_told_the_size_limits():
    from migproto.agents.prompts import facts
    from migproto.definitions import plans
    assert f"at most {plans.MAX_STAGES} stages" in facts.PLAN_SCHEMA_TEXT
    assert f"at most {plans.MAX_STATEMENTS} strings" in facts.PLAN_SCHEMA_TEXT


@pytest.fixture
def grow(v2, monkeypatch):
    monkeypatch.setattr(loop, "SWARM_GROW", True)
    monkeypatch.setattr(loop, "DRY_RUN_FIXES", 3)
    return v2


class RepairLLM(SwarmLLM):
    """Repairs come back as fix<wave>c<planner>."""

    def __copy__(self):
        new = object.__new__(RepairLLM)
        new.__dict__.update(self.__dict__)
        return new

    def chat_json(self, system, user, transcript, validator=None, **k):
        if "-repair" not in self.trace_name:
            return super().chat_json(system, user, transcript, validator)
        with self.lock:
            self.prompts[self.trace_name] = user
        _, rnd, planner, _, *again = self.trace_name.split("-")
        return validator(copy.deepcopy(plan(add(f"fix{(again or ['1'])[0]}c{planner}"))))


def problems_unless(*good):
    return lambda p: flagged(*([] if any(g in p["stages"][0]["sql"][0] for g in good)
                               else ["note lost"]))


def test_grow_stops_at_one_planner_when_its_plan_is_clean(grow):
    llm = RepairLLM(lambda rnd, n: add(f"c{n}"))
    result, executed, _, _ = grow(llm, [0], dry=problems_unless("c1"))
    assert result["verdict"] == "PASS" and len(executed) == 1
    assert list(llm.prompts) == ["planner-1-1"]


def test_grow_lets_the_planner_fix_its_plan_before_sending_more(grow):
    llm = RepairLLM(lambda rnd, n: add(f"c{n}"))
    _, executed, _, _ = grow(llm, [0], dry=problems_unless("fix1c1"))
    assert "fix1c1" in executed[0][0]
    assert sorted(llm.prompts) == ["planner-1-1", "planner-1-1-repair"]


def test_grow_sends_two_more_when_the_fix_did_not_help(grow):
    llm = RepairLLM(lambda rnd, n: add(f"c{n}"))
    _, executed, _, events = grow(llm, [0], dry=problems_unless("c3"))
    assert "c3" in executed[0][0]              # a fresh plan was clean, so no more repairs
    assert sorted(llm.prompts) == ["planner-1-1", "planner-1-1-repair", "planner-1-2",
                                   "planner-1-3"]
    assert [e["planners"] for e in events if e["kind"] == "swarm_grow"] == [2]


def test_grow_after_a_runner_failure_uses_two_repairs_and_one_fresh_start(grow):
    llm = RepairLLM(lambda rnd, n: add(f"r{rnd}c{n}"))
    result, executed, _, _ = grow(llm, [1, 0], dry=problems_unless("c1", "c2", "c3"))
    assert result["verdict"] == "PASS" and len(executed) == 2
    second = {k: v for k, v in llm.prompts.items() if k.startswith("planner-2")}
    assert sorted(second) == ["planner-2-1", "planner-2-2", "planner-2-3"]
    assert ["r1c1" in second[f"planner-2-{n}"] and "previous plan" in second[
        f"planner-2-{n}"].lower() for n in (1, 2, 3)] == [True, False, True]


def test_grow_sends_more_when_the_first_planner_returns_no_usable_plan(grow):
    class LLM(RepairLLM):
        def __copy__(self):
            new = object.__new__(LLM)
            new.__dict__.update(self.__dict__)
            return new

        def chat_json(self, *args, **kwargs):
            if self.trace_name == "planner-1-1":
                raise loop.LLMError("three unusable replies")
            return super().chat_json(*args, **kwargs)

    result, executed, _, _ = grow(LLM(lambda rnd, n: add(f"c{n}")), [0],
                                  dry=problems_unless("c2"))
    assert result["verdict"] == "PASS" and "c2" in executed[0][0]
