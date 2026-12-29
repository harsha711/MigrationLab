"""Deterministic tests for restarting a backfill after its connection is cut."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from migproto.dry_run import dry_race


class CutOff:
    def __init__(self, *, cut_off):
        self.cut_off = cut_off
        self.refused = {}
        self.rerun = False


def make_race(monkeypatch, *, cut_off):
    """Construct Race without a database and record the edit context arguments."""
    monkeypatch.setattr(
        dry_race.db,
        "query",
        lambda *_args, **_kwargs: [(10,), (20,), (30,), (40,), (50,), (60,)],
    )
    concurrent = CutOff(cut_off=cut_off)
    contexts = []

    @contextmanager
    def edits_during(dbname, edits, *, cut, hold_s):
        contexts.append((dbname, edits, cut, hold_s))
        yield concurrent

    monkeypatch.setattr(dry_race.strict, "edits_during", edits_during)
    scenario = SimpleNamespace(moved_to=None, change={"new_column": "new_note"})
    race = dry_race.Race("migproto_run_test", scenario, "copy-stage")
    return race, concurrent, contexts


def test_successful_stage_runs_once(monkeypatch):
    race, concurrent, contexts = make_race(monkeypatch, cut_off=False)
    calls = 0

    def execute():
        nonlocal calls
        calls += 1
        return "copied"

    assert race.run(execute) == "copied"
    assert calls == 1
    assert race.done is True
    assert race.interrupted is False
    assert concurrent.rerun is False
    assert len(contexts) == 1


def test_lost_connection_restarts_stage_and_returns_second_result(monkeypatch):
    race, concurrent, contexts = make_race(monkeypatch, cut_off=True)
    lost = ConnectionError("connection closed by test")
    monkeypatch.setattr(dry_race.db, "lost", lambda error: error is lost)
    calls = 0

    def execute():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise lost
        return "recovered"

    assert race.run(execute) == "recovered"
    assert calls == 2
    assert race.done is True
    assert race.interrupted is True
    assert concurrent.rerun is True
    assert len(contexts) == 1


def test_failure_on_restart_explains_retry_and_preserves_original_cause(monkeypatch):
    race, concurrent, _contexts = make_race(monkeypatch, cut_off=True)
    lost = ConnectionError("connection dropped during copy")
    retry_error = RuntimeError("database is still unavailable")
    monkeypatch.setattr(dry_race.db, "lost", lambda error: error is lost)
    calls = 0

    def execute():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise lost
        raise retry_error

    with pytest.raises(
        RuntimeError, match="connection dropped halfway.*running the stage again"
    ) as caught:
        race.run(execute)

    assert calls == 2
    assert "database is still unavailable" in str(caught.value)
    assert caught.value.__cause__ is retry_error
    assert race.interrupted is True
    assert race.done is False
    assert concurrent.rerun is True


def test_non_connection_failure_is_not_retried(monkeypatch):
    race, concurrent, _contexts = make_race(monkeypatch, cut_off=True)
    failure = ValueError("SQL statement is invalid")
    monkeypatch.setattr(dry_race.db, "lost", lambda _error: False)
    calls = 0

    def execute():
        nonlocal calls
        calls += 1
        raise failure

    with pytest.raises(ValueError, match="SQL statement is invalid") as caught:
        race.run(execute)

    assert caught.value is failure
    assert calls == 1
    assert race.done is False
    assert race.interrupted is False
    assert concurrent.rerun is False
