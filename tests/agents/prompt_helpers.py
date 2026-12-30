"""Capture rendered prompts and collect the answers that must never appear in them. Shared by the
agent and Gym isolation tests."""

import builtins
import io
import itertools
import json
from pathlib import Path

from migproto.agents.client.budget import ReviewBudget
from migproto.core.config import PROPOSALS, ROOT

FAKE_SQL = "COMMENT ON TABLE account_user IS 'fake_planner_statement 424242'"


def scripted_answers() -> set[str]:
    out = set()
    for path in (PROPOSALS / "scripted").rglob("*.json"):
        obj = json.loads(path.read_text())
        for st in obj.get("stages", []) if isinstance(obj, dict) else []:
            out.update(st.get("sql", []))
            if len(st.get("description", "")) > 30:
                out.add(st["description"])
        for key in ("summary", "write_consistency", "revision_notes", "rationale"):
            if isinstance(obj, dict) and len(str(obj.get(key) or "")) > 30:
                out.add(obj[key])
        for case in obj.get("custom_cases", []) if isinstance(obj, dict) else []:
            out.add(case["id"])
            out.update(s["value"] for s in case["steps"] if s.get("value"))
        for finding in obj.get("findings", []) if isinstance(obj, dict) else []:
            if len(finding.get("reason", "")) > 30:
                out.add(finding["reason"])
    return out


def verdict_labels() -> set[str]:
    out = set()
    for path in (PROPOSALS / "manual" / "scenarios").glob("*.json"):
        label = json.loads(path.read_text())
        out.add(label["note"])
        for name, expected in label["plans"].items():
            out.add(expected["why"])
            out.add(f'"verdict": "{expected["verdict"]}"')
            out.add(f"{label['scenario']}/{name}")
    return out


def reference_plans() -> set[str]:
    """SQL of the strict and negative plans. Short statements are left out: they are what anyone
    would write (`ALTER TABLE account_user DROP COLUMN note`), not a giveaway."""
    return {sql for folder in ("strict", "negative")
            for path in (PROPOSALS / folder).rglob("*.json")
            for stage in json.loads(path.read_text()).get("stages", [])
            for sql in stage.get("sql", []) if len(sql) > 60}


FORBIDDEN_PATHS = ["proposals/scripted", "proposals/manual", "patches/", "examples/",
                   "heldout/", "ground_truth", "research/scenarios", "research/evaluation",
                   "saleor-judge", "xpected verdict"]


def answers_in(text: str) -> list[str]:
    """Every hidden answer or path found in `text`, as written or as JSON escapes it."""
    answers = scripted_answers() | verdict_labels() | reference_plans()
    answers |= {json.dumps(a, ensure_ascii=False)[1:-1] for a in answers}
    return sorted(a[:80] for a in answers | set(FORBIDDEN_PATHS) if a in text)


HIDDEN_FOLDERS = ("research/scenarios", "research/evaluation/evals",
                  "research/evaluation/saleor-judge", "examples")


def watch_hidden_files(monkeypatch) -> list[str]:
    """Names of the hidden files opened from now on. It covers what a list of known answers cannot:
    case pages, patches and saved scores."""
    opened, real = [], io.open

    def spy(file, *args, **kwargs):
        if not isinstance(file, int):
            path = Path(file).resolve()
            if any(path.is_relative_to(ROOT / folder) for folder in HIDDEN_FOLDERS):
                opened.append(path.relative_to(ROOT).as_posix())
        return real(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)      # what pathlib uses
    return opened


class CapturingLLM:
    model = "capture"
    base_url = "http://capture/v1"
    temperature = 1.0
    top_p = 1.0
    reasoning_enabled = False
    force_nonempty_content = False

    def __init__(self, variant: str, new_plans: bool = False):
        """`new_plans`: never the same plan twice, since the swarm does not execute a repeat."""
        self.budget = ReviewBudget()
        self.calls: list[str] = []
        self.numbers = itertools.count(1) if new_plans else itertools.repeat(1)
        self.migration = "state_only" if variant == "state_only" else "apply"

    def serving_metadata(self):
        return {}

    def chat_json(self, system, user, transcript, validator=None, response_schema=None,
                  history=None, **_):
        self.calls += [system, user]
        name = response_schema["name"] if response_schema else ""
        if name == "migration_plan":
            sql = FAKE_SQL.replace("'", f"'{next(self.numbers)} ", 1)
            obj = {"plan_id": "p", "recommendation": "staged_rollout", "stages": [
                {"id": "e", "kind": "sql", "phase": "expand", "sql": [sql]},
                {"id": "d", "kind": "deploy_new", "migration": self.migration},
                {"id": "r", "kind": "retire_old"},
                {"id": "c", "kind": "sql", "phase": "contract", "sql": [sql]}]}
            return validator(obj) if validator else obj
        if response_schema and response_schema["name"] == "tester_proposal":
            return {"checks": [], "custom_cases": []}
        if "Summarize" in user:
            return {"summary": "fake summary", "suspected_cause": "fake cause"}
        return {"findings": [], "implicit_paths": []}
