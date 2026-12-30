"""Tickets is available for staged execution and excluded from Saleor review surfaces."""

import json
import tomllib
from types import SimpleNamespace

import pytest

from migproto import cli, runner_api
from migproto.agents.prompts import request
from migproto.apps.saleor import saleor_tests
from migproto.core.config import PROPOSALS, ROOT, WORKTREES
from migproto.core.runlog import RunLog
from migproto.definitions import scenarios

TICKETS = "tickets-rename-memo"
CASES = "tickets-rename-description"
MIGRATION = ROOT / "examples" / "apps" / "tickets" / "migration.toml"


def test_tickets_scenario_uses_a_separate_staged_catalogue():
    sc = scenarios.get_staged(TICKETS)
    assert (sc.app_id, sc.change["table"], sc.old_version) == (
        "tickets", "tickets_ticket", "tickets-old")
    assert sc.variants == {
        "state_only": scenarios.Variant("tickets-new", "0002_rename_memo"),
        "apply": scenarios.Variant("tickets-immediate", "0002_rename_memo"),
    }
    assert sc.cases == ("old_write_new_read", "new_write_old_read",
                        "old_create_new_read", "new_create_old_read")
    assert sc.preserve == ("memo", "internal_memo")
    assert sc.present_after_contract == ("internal_memo",)
    assert sc.absent_after_contract == ("memo",)
    assert TICKETS not in scenarios.SCENARIOS
    assert not {"tickets-old", "tickets-new", "tickets-immediate", "cases-old", "cases-new"} & WORKTREES.keys()
    assert scenarios.get_staged(None) is scenarios.get(None)
    assert all(scenarios.get_staged(sid) is sc and sc.app_id == "saleor"
               for sid, sc in scenarios.SCENARIOS.items())
    with pytest.raises(KeyError, match="unknown scenario"):
        scenarios.get_staged("missing")
    with pytest.raises(KeyError, match="unknown scenario"):
        scenarios.get(TICKETS)


def test_support_case_uses_the_same_staged_traffic_and_gates():
    sc = scenarios.get_staged(CASES)

    assert (sc.app_id, sc.change["table"], sc.old_version) == ("tickets", "support_case", "cases-old")
    assert sc.variants == {"state_only": scenarios.Variant("cases-new", "0002_rename_description")}
    assert sc.cases == scenarios.get_staged(TICKETS).cases
    assert sc.preserve == ("description", "details")
    assert sc.present_after_contract == ("details",)
    assert sc.absent_after_contract == ("description",)
    assert CASES not in scenarios.SCENARIOS
    with pytest.raises(KeyError, match="unknown scenario"):
        scenarios.get(CASES)


@pytest.mark.parametrize("scenario_id", [TICKETS, CASES])
def test_tickets_is_refused_by_agent_gym_and_saleor_judge(scenario_id):
    from migration_review import scoring, tasks

    with pytest.raises(ValueError, match="review request scenario"):
        request.load_review_request(None, "scripted", scenario=scenario_id)
    with pytest.raises(KeyError, match="unknown scenario"):
        tasks.build_task(scenario_id)
    with pytest.raises(KeyError, match="unknown scenario"):
        scoring.verify(scenario_id, None)
    with pytest.raises(KeyError, match="unknown scenario"):
        saleor_tests.judge(scenario_id, {})


def test_saleor_request_app_validation_keeps_existing_payloads():
    default = request.scenario_request(scenarios.DEFAULT)
    assert request.load_review_request(default, "scripted") == default
    without_target = {key: value for key, value in default.items() if key != "target"}
    assert request.load_review_request(without_target, "scripted") == without_target
    mismatched = {**default, "target": {"app": "tickets"}}
    with pytest.raises(ValueError, match=r"target.app.*contradicts"):
        request.load_review_request(mismatched, "scripted")


@pytest.fixture
def staged_capture(monkeypatch, tmp_path):
    log = RunLog("staged", root=tmp_path)
    calls = []

    def execute(plan, **kwargs):
        calls.append((plan, kwargs))
        return SimpleNamespace(as_dict=lambda: {"verdict": "pass"})

    monkeypatch.setattr(cli, "_run", lambda command, go: go(log))
    monkeypatch.setattr(runner_api, "execute_plan", execute)
    return calls


@pytest.mark.parametrize("missing", ["--plan", "--tests", "--provenance"])
@pytest.mark.parametrize("target, value", [
    ("--scenario", TICKETS),
    ("--scenario", CASES),
    ("--migration", str(MIGRATION)),
    ("--migration", str(MIGRATION.with_name("case.toml"))),
])
def test_tickets_requires_explicit_staged_inputs(staged_capture, missing, target, value):
    inputs = {"--plan": "nonexistent-plan.json", "--tests": "nonexistent-tests.json",
              "--provenance": "manual"}
    del inputs[missing]
    with pytest.raises(ValueError, match="requires --plan, --tests and --provenance"):
        cli.main(["staged", target, value, *(item for pair in inputs.items() for item in pair)])
    assert staged_capture == []


@pytest.mark.parametrize("extra_tests", [{"checks": []}, None, {}])
def test_tickets_passes_only_explicit_checks(staged_capture, tmp_path, extra_tests):
    plan = {"plan_id": "test"}
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan))
    tests_path = tmp_path / "tests.json"
    tests_path.write_text(json.dumps(extra_tests))
    argv = ["staged", "--scenario", TICKETS, "--plan", str(plan_path),
            "--tests", str(tests_path), "--provenance", "manual"]
    if extra_tests != {"checks": []}:
        with pytest.raises(ValueError, match="requires --tests with a checks list"):
            cli.main(argv)
        assert staged_capture == []
        return
    assert cli.main(argv) == {"runner_verdict": "pass"}
    (loaded, kwargs), = staged_capture
    assert loaded == plan
    assert kwargs["scenario"] == TICKETS
    assert kwargs["extra_tests"] == {"checks": []}
    assert kwargs["run_context"].provenance == "manual"
    # The runner refuses these for tickets, so the command's own defaults must not set them.
    assert (kwargs["strict"], kwargs["rows"], kwargs["seed"]) == (False, 0, 0)
    assert kwargs["run_context"].keep_db is False


def test_tickets_passes_on_an_explicit_rows_value_for_the_runner_to_refuse(staged_capture, tmp_path):
    for name, value in (("plan", {"plan_id": "test"}), ("tests", {"checks": []})):
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    cli.main(["staged", "--scenario", TICKETS, "--plan", str(tmp_path / "plan.json"),
              "--tests", str(tmp_path / "tests.json"), "--provenance", "manual", "--rows", "5"])
    assert staged_capture[0][1]["rows"] == 5


def test_saleor_staged_defaults_are_unchanged(staged_capture):
    assert cli.main(["staged"]) == {"runner_verdict": "pass"}
    (plan, kwargs), = staged_capture
    root = PROPOSALS / "scripted"
    assert plan == json.loads((root / "plan_v2.json").read_text())
    assert kwargs["extra_tests"] == json.loads((root / "tester.json").read_text())
    assert kwargs["scenario"] == scenarios.DEFAULT
    assert kwargs["run_context"].provenance == "scripted"
    assert kwargs["rows"] == 100_000


def test_staged_unknown_scenario_is_refused_before_execution(staged_capture):
    with pytest.raises(KeyError, match="unknown scenario"):
        cli.main(["staged", "--scenario", "missing"])
    assert staged_capture == []


def test_staged_migration_uses_tickets_inputs_and_records_declaration(staged_capture):
    bundled = PROPOSALS / "scripted" / TICKETS
    assert cli.main(["staged", "--migration", str(MIGRATION),
                     "--plan", str(bundled / "staged.json"),
                     "--tests", str(bundled / "tester.json"),
                     "--provenance", "manual"]) == {"runner_verdict": "pass"}
    (plan, kwargs), = staged_capture
    assert plan == json.loads((bundled / "staged.json").read_text())
    assert kwargs["extra_tests"] == json.loads((bundled / "tester.json").read_text())
    assert kwargs["scenario"] == TICKETS
    assert kwargs["rows"] == 0
    assert kwargs["run_context"].provenance == "manual"
    artifact = kwargs["run_context"].log.dir / "migration.json"
    assert json.loads(artifact.read_text()) == tomllib.loads(MIGRATION.read_text())


def test_staged_migration_conflicts_with_scenario(staged_capture, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["staged", "--scenario", "rename-note", "--migration", str(MIGRATION)])
    assert exc.value.code == 2
    assert "not allowed with argument --scenario" in capsys.readouterr().err
    assert staged_capture == []


@pytest.mark.parametrize("contents", [None, "[", 'app = "saleor"'],
                         ids=["missing", "malformed", "invalid"])
def test_staged_bad_migration_is_an_error_before_execution(monkeypatch, tmp_path, contents):
    migration = tmp_path / "migration.toml"
    if contents is not None:
        migration.write_text(contents)
    log = RunLog("staged", root=tmp_path)
    monkeypatch.setattr(cli, "RunLog", lambda command: log)
    monkeypatch.setenv("MIGPROTO_LOCK_PATH", str(tmp_path / "lock"))
    monkeypatch.setattr(runner_api, "execute_plan", lambda *a, **kw: pytest.fail("executed a plan"))
    assert cli.main(["staged", "--migration", str(migration)]) == 2
    assert json.loads((log.dir / "summary.json").read_text())["verdict"] == "ERROR"
    assert not (log.dir / "migration.json").exists()
