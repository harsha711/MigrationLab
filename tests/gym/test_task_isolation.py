"""Frozen Gym tasks must not contain answers (AGENTS.md: never expose proposals/scripted/**,
proposals/manual/**, patches/, examples/ outcomes or expected verdicts to evaluated agents).

The answer corpus of tests/agents/prompt_helpers.py, applied to every string in
research/evaluation/gym/tasks/migration_review.jsonl, plus the scenario titles and tags, which the controller does
not show either ("... with duplicates", "safe-control").
"""

import hashlib

import pytest
from prompt_helpers import answers_in, watch_hidden_files

from migproto.definitions import scenarios
from migration_review import tasks

ALLOWED_KEYS = {"task_id", "scenario_id", "task_version", "prompt_sha256",
                "responses_create_params"}


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


ROWS = tasks.load()


def test_one_frozen_task_per_scenario():
    assert sorted(r["scenario_id"] for r in ROWS) == sorted(scenarios.SCENARIOS)
    assert len({r["task_id"] for r in ROWS}) == len(ROWS)


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["scenario_id"])
def test_task_contains_no_answers(row):
    assert set(row) == ALLOWED_KEYS
    sc = scenarios.get(row["scenario_id"])
    text = "\n".join(_strings(row))
    assert answers_in(text) == [] and '"verdict"' not in text
    assert sc.title not in text
    for tag in sc.tags:
        assert f'"{tag}"' not in text and tag not in text.split()


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["scenario_id"])
def test_task_is_well_formed(row):
    messages = row["responses_create_params"]["input"]
    assert [m["role"] for m in messages] == ["system", "user"]
    digest = hashlib.sha256((messages[0]["content"] + "\n" + messages[1]["content"]).encode())
    assert digest.hexdigest() == row["prompt_sha256"]
    assert '"recommendation"' in messages[1]["content"]


def test_builder_reads_no_answer_files(monkeypatch):
    opened = watch_hidden_files(monkeypatch)
    for sid in sorted(scenarios.SCENARIOS):
        tasks.build_task(sid, hits=[])
    assert opened == []


@pytest.mark.saleor
def test_frozen_tasks_are_current():
    assert tasks.build_all() == ROWS, "run: uv run python research/evaluation/gym/build_tasks.py"
