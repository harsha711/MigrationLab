"""UI server serves read-only JSON; memory/UI code has no execution paths."""

import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import pytest

from migproto.memory import store
from migproto.ui import labels, server

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "migproto" / "ui" / "static"


def test_server_starts_without_looking_up_the_machine_name(monkeypatch):
    # The standard library does this while binding. On macOS it can take over 30 seconds.
    def lookup(host):
        raise AssertionError(f"looked up {host}")

    monkeypatch.setattr("socket.getfqdn", lookup)
    with server.LocalHTTPServer(("127.0.0.1", 0), server.make_handler(None, threading.Lock())) as httpd:
        assert (httpd.server_name, httpd.server_port) == httpd.server_address


@pytest.fixture(scope="module")
def base_url():
    conn = store.connect(":memory:")
    store.ingest_all(conn, sources=(ROOT / "examples",))
    httpd = server.LocalHTTPServer(("127.0.0.1", 0), server.make_handler(conn, threading.Lock()))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.read()


def get_json(url):
    return json.loads(get(url)[1])


def get_matrix(base_url, run, attempt):
    return get_json(f"{base_url}/api/matrix?run={run}&attempt=" + quote(f"{run}/{attempt}", safe=""))


def test_static_and_runs(base_url):
    status, body = get(base_url + "/")
    assert status == 200 and b"evidence-drawer" in body
    data = get_json(base_url + "/api/runs")
    assert {r["run_id"] for r in data["runs"]} == {
        "unsafe-rename", "scripted-sync-failure", "scripted-staged-success", "live-ordering-revision",
        "agent-repair-move-columns"}
    assert all("attempt_count" in run and "checks_failed" in run for run in data["runs"])


def test_run_and_observation_endpoints(base_url):
    run = get_json(base_url + "/api/run?id=live-ordering-revision")
    assert [a["attempt"] for a in run["attempts"]] == ["a1", "a2"]
    m = get_matrix(base_url, "scripted-sync-failure", "a1")
    oid = next(r["observation_id"] for r in m["rows"] if r["check_name"] == "case.old_write_new_read")
    o = get_json(base_url + "/api/observation?id=" + quote(oid, safe=""))
    assert o["status"] == "FAIL" and o["schema_state"] is None


def test_no_traversal(base_url):
    for path in ("/../store.py", "/..%2Fserver.py", "/nope.html"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(base_url + path)
        assert e.value.code == 404


@pytest.mark.parametrize("path", ["/api/review", "/api/chat", "/api/jobs/unsafe-rename/decision"])
def test_the_ui_accepts_no_writes(base_url, path):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(urllib.request.Request(base_url + path, data=b"", method="POST"))
    assert e.value.code == 501


def test_every_api_path_the_page_calls_exists(base_url):
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    called = {re.sub(r"\$\{.*?\}", "unsafe-rename", path).split("?")[0]
              for path in re.findall(r'api\([`"](/api/[^`"]+)[`"]\)', js)}
    assert "/api/runs" in called and "/api/matrix" in called
    for path in called:
        try:
            get(base_url + path)
        except urllib.error.HTTPError as e:
            assert json.loads(e.read())["error"] != "unknown endpoint", path


def test_memory_and_ui_have_no_execution_paths():
    forbidden = re.compile(r"^\s*(import|from)\s+(psycopg|subprocess|requests|importlib|"
                           r"(migproto\.|\.\.)"
                           r"(core|databases|apps|runner|runner_api|dry_run|agents)\b)", re.M)
    for path in list((ROOT / "migproto" / "memory").glob("*.py")) + \
            list((ROOT / "migproto" / "ui").glob("*.py")):
        assert not forbidden.search(path.read_text(encoding="utf-8")), path


def test_page_scripts_and_styles_are_all_served_and_used():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    linked = set(re.findall(r'(?:src|href)="([\w.-]+\.(?:js|css))"', html))
    assert linked == {p.name for p in STATIC.iterdir() if p.suffix in (".js", ".css")}


def test_run_list_does_not_load_every_run():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    page = js[js.index("async function pageRuns()"):js.index("function filterRuns")]
    assert "Promise.all" not in page and "getRun(" not in page


def test_run_table_checkbox_labels_include_escaped_run_id():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    page = js[js.index("async function pageRuns()"):js.index("function filterRuns")]
    checkbox = re.search(r'<input\b[^>]*class="pick"[^>]*>', page)
    assert checkbox is not None
    label = re.search(r'aria-label="([^"]+)"', checkbox.group(0))
    assert label is not None and "${esc(d.run_id)}" in label.group(1)
    assert "isOtherApp({meta: d})" in checkbox.group(0) and "disabled" in checkbox.group(0)


def test_run_table_column_headers_have_scope():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    page = js[js.index("async function pageRuns()"):js.index("function filterRuns")]
    table = re.search(
        r'<div class="card table-wrap runs-card"><table>(.*?)</table></div>', page, re.S)
    assert table is not None
    headers = re.findall(r"<th\b[^>]*>", table.group(1))
    assert len(headers) == 8
    assert all(re.search(r'\bscope="col"', tag) for tag in headers)


def test_checks_page_separates_app_paths_from_the_attempt_outcome():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    page = js[js.index("async function pageMatrix"):js.index("async function pageEvidence")]
    assert "does not override a failed attempt outcome" in page
    assert "Other runner checks" in page


def rollouts(base_url, run):
    return [a["rollout"] for a in get_json(f"{base_url}/api/run?id={run}")["attempts"]]


def test_the_rollout_shows_where_a_plan_broke_and_its_repair(base_url):
    failed, passed = rollouts(base_url, "agent-repair-move-columns")
    assert [s["label"] for s in failed["steps"]] == [
        "Add new structure", "Copy old rows", "Add new structure", "Start new app",
        "Test rollback", "Stop old app", "Remove old structure"]
    assert [s["result"] for s in failed["steps"]] == [
        "No failures", "No failures", "No failures", "1 failed", "No failures", "No failures", "Refused"]
    assert (failed["new_starts"], failed["old_stops"], failed["elsewhere"]) == (3, 5, 2)
    assert {s["result"] for s in passed["steps"]} == {"No failures"} and passed["elsewhere"] == 0


def test_the_rollout_keeps_the_old_app_running_when_it_was_never_stopped(base_url):
    failed, _ = rollouts(base_url, "live-ordering-revision")
    assert failed["old_stops"] == len(failed["steps"])
    assert failed["steps"][-1]["label"] == "Stop old app"
    assert [s["result"] for s in failed["steps"]][-2:] == ["1 failed", "Not reached"]


def test_a_run_without_a_staged_plan_has_no_rollout(base_url):
    assert all(r is None for r in rollouts(base_url, "unsafe-rename"))


def test_each_check_is_described_by_the_steps_that_ran(base_url):
    rows = {r["check_name"]: r for r in get_matrix(base_url, "agent-repair-move-columns", "a1")["rows"]}
    names = ["case.old_delete_new_gone", "case.new_delete_old_gone", "case.old_write_new_read",
             "case.old_create_new_read", "case.clear_from_old", "case.alternating_same_user"]
    # The failed delete stopped after its first step. It never wrote or read a value.
    assert rows[names[0]]["status"] == "FAIL" and rows[names[0]]["ops"] == ["delete"]
    assert [rows[name]["label"] for name in names] == [
        "Old app deletes", "New app deletes → Old app confirms it is gone",
        "Old app writes → New app reads", "Old app creates → New app reads",
        "Old app clears → New app reads", "Old and new app take turns (7 steps)"]


def test_unknown_steps_are_not_given_a_made_up_action():
    assert labels.path_label([None], [None]) == "Unknown app: action not recorded"
    assert labels.path_label(["old"], ["swap_rows"]) == "Old app: swap rows"
