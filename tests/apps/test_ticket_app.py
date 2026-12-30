"""Offline: a small stand-in for manage.py runs as a real process. Django and Postgres are not used."""

import ast
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from migproto.apps.tickets import ticket_app
from migproto.apps.tickets.ticket_app import TicketError, TicketServer
from migproto.databases.postgresql import db

DB = "migproto_run_tickets_test"
FAKE_MANAGE = r'''
import json, os, signal, socket, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
MODE = open("mode").read()
if sys.argv[1] != "runserver":
    if MODE == "hang":
        time.sleep(60)
    print(json.dumps({"args": sys.argv[1:], "env": dict(os.environ)}))
    print("caf\u00e9", file=sys.stderr)
    sys.exit(3)
if MODE == "exit":
    sys.exit("cannot start")
if MODE == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if MODE == "hang":
    time.sleep(60)
rows = {1: "a", 2: None}
class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def do_GET(self):
        if self.path == "/health":
            mine = os.environ["TICKETS_INSTANCE"]
            return self.reply(200, {"instance": "other" if MODE == "impostor" else mine})
        if MODE == "garbage":
            return self.reply(200, b"<html>")
        if MODE == "wrong-field":
            return self.reply(200, {"id": 1, "other": "x"})
        if MODE == "die":
            os._exit(1)
        pk = int(self.path.rsplit("/", 1)[1])
        if pk not in rows:
            return self.reply(500, {"error": "ProgrammingError: no column"})
        self.reply(200, {"id": pk, "memo": rows[pk]})
    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))["memo"]
    def do_PUT(self):
        pk = int(self.path.rsplit("/", 1)[1])
        rows[pk] = self.body()
        self.reply(200, {"id": pk, "memo": rows[pk]})
    def do_POST(self):
        pk = max(rows) + 1
        rows[pk] = self.body()
        self.reply(201, {"id": pk, "memo": rows[pk]})
host, port = sys.argv[2].split(":")
assert host == "127.0.0.1" and sys.argv[3] == "--noreload"
socket.getfqdn = lambda name: name  # this lookup can take over 30 seconds on macOS
HTTPServer((host, int(port)), Handler).serve_forever()
'''


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Call it with a mode to choose how the stand-in behaves."""
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "manage.py").write_text(FAKE_MANAGE)
    monkeypatch.setattr(ticket_app, "APP_DIR", tmp_path)
    # The stand-in only needs the standard library. On Windows, launch it directly
    # so the process under test is the server instead of a venv launcher.
    python = sys._base_executable if os.name == "nt" else sys.executable
    monkeypatch.setattr(ticket_app, "VENV_PY", Path(python))
    set_mode = (tmp_path / "old" / "mode").write_text
    set_mode("ok")
    return set_mode


@pytest.fixture
def server(app, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = TicketServer("old", "tickets-old", port, DB, tmp_path / "logs" / "old.log")
    yield server
    if server.alive():
        server.proc.kill()
        server.proc.wait()


def assert_stopped(server):
    assert not server.alive()
    assert not ticket_app._port_open(server.port)


def test_server_round_trip_and_stop(server):
    server.start()
    assert server.alive()
    assert (server.read(1), server.read(2)) == ("a", None)
    server.write(1, "Zürich ☕")
    assert server.read(1) == "Zürich ☕"
    assert server.read(server.create(None)) is None
    with pytest.raises(TicketError, match="already running"):
        server.start()
    server.stop()
    server.stop()
    assert_stopped(server)
    with pytest.raises(TicketError, match="not running"):
        server.read(1)
    server.start()
    assert server.read(1) == "a"


def test_errors_are_explicit(server, app):
    server.start()
    with pytest.raises(TicketError, match="HTTP 500: ProgrammingError") as err:
        server.read(99)
    assert err.value.status == 500
    server.stop()
    for mode, message in (("garbage", "HTTP 200"), ("wrong-field", "unexpected answer"),
                          ("die", "GET /tickets/1")):
        app(mode)
        server.start()
        with pytest.raises(TicketError, match=message):
            server.read(1)
        server.stop()


@pytest.mark.parametrize("mode, message", [
    ("exit", "exited early"), ("hang", "did not start"), ("impostor", "another service")])
def test_failed_start_leaves_nothing_running(server, app, mode, message):
    app(mode)
    with pytest.raises(TicketError, match=message):
        server.start(timeout=1 if mode == "hang" else 20)
    assert server.proc is not None
    assert_stopped(server)


def test_interrupted_start_stops_the_server(server, monkeypatch):
    def interrupt(*args):
        assert server.alive()
        raise KeyboardInterrupt

    monkeypatch.setattr(server, "_wait_ready", interrupt)
    with pytest.raises(KeyboardInterrupt):
        server.start()
    assert_stopped(server)


def test_interrupted_stop_still_kills_the_server(server, monkeypatch):
    server.start()
    wait, calls = server.proc.wait, []

    def interrupted_once(timeout=None):
        calls.append(timeout)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return wait(timeout=timeout)

    monkeypatch.setattr(server.proc, "wait", interrupted_once)
    with pytest.raises(KeyboardInterrupt):
        server.stop()
    assert_stopped(server)


def test_stop_waits_until_the_port_closes(server, monkeypatch):
    """On Windows the port can stay open briefly after the process has ended."""
    server.start()
    real, answers = ticket_app._port_open, [True, True]
    monkeypatch.setattr(ticket_app, "_port_open",
                        lambda port: answers.pop() if answers else real(port))
    server.stop()
    assert not answers
    assert_stopped(server)


def test_server_that_ignores_terminate_is_killed(server, app, monkeypatch):
    app("stubborn")
    server.start()
    if os.name == "nt":
        # TerminateProcess cannot be ignored. Leave the server alive to exercise kill on timeout.
        monkeypatch.setattr(server.proc, "terminate", lambda: None)
    wait = server.proc.wait
    monkeypatch.setattr(server.proc, "wait", lambda timeout: wait(timeout=min(timeout, 1)))
    server.stop()
    assert_stopped(server)
    if os.name != "nt":
        assert server.proc.returncode == -signal.SIGKILL


def test_occupied_port_is_refused_and_left_alone(server):
    with socket.create_server(("127.0.0.1", server.port)):
        with pytest.raises(TicketError, match="already in use"):
            server.start()
        assert server.proc is None and not server.alive()
        assert ticket_app._port_open(server.port)


def test_manage_returns_output_and_isolates_the_environment(app, tmp_path, monkeypatch):
    for name in ("MIGPROTO_LLM_API_KEY", "PGHOST", "PYTHONPATH", "CACHE_URL"):
        monkeypatch.setenv(name, "leak")
    log = tmp_path / "logs" / "manage.log"
    proc = ticket_app.manage("tickets-old", ["migrate", "tickets"], DB, log)
    assert proc.returncode == 3 and proc.stderr == "café\n"
    seen = json.loads(proc.stdout)
    assert seen["args"] == ["migrate", "tickets"]
    assert seen["env"]["TICKETS_DB_NAME"] == DB
    assert "leak" not in seen["env"].values()
    logged = log.read_text(encoding="utf-8")
    assert "# exit=3" in logged and "café" in logged


@pytest.mark.parametrize("version, settings, directory, field", [
    ("cases-old", "cases_old_settings", "old", "memo"),
    ("cases-new", "cases_new_settings", "new", "internal_memo"),
])
def test_case_versions_use_the_overlay_and_existing_api(version, settings, directory, field):
    assert ticket_app._sources(version) == [
        ticket_app.APP_DIR / directory,
        ticket_app.APP_DIR / "cases",
    ]
    env = ticket_app._env(version, DB)
    assert env["DJANGO_SETTINGS_MODULE"] == settings
    assert env["PYTHONPATH"] == str(ticket_app.APP_DIR / "cases")
    assert ticket_app.FIELDS[version] == field


def test_manage_timeout_and_missing_environment_are_explicit(app, tmp_path, monkeypatch):
    app("hang")
    started = time.monotonic()
    with pytest.raises(TicketError, match="timed out"):
        ticket_app.manage("tickets-old", ["migrate"], DB, timeout=1)
    assert time.monotonic() - started < 20
    monkeypatch.setattr(ticket_app, "VENV_PY", tmp_path / "missing")
    with pytest.raises(TicketError, match="does not exist"):
        ticket_app.manage("tickets-old", ["migrate"], DB)


def test_unsafe_database_and_unknown_version_are_refused(server):
    server.dbname = "migproto_seed"
    with pytest.raises(db.GuardError):
        server.start()
    with pytest.raises(db.GuardError):
        ticket_app.manage("tickets-old", ["migrate"], "migproto_seed")
    with pytest.raises(TicketError, match="unknown tickets version"):
        ticket_app.manage("old", ["migrate"], DB)


def test_source_hash_covers_what_each_version_runs(tmp_path, monkeypatch):
    copy = tmp_path / "copy"
    shutil.copytree(ticket_app.APP_DIR, copy,
                    ignore=shutil.ignore_patterns(".venv", "__pycache__"))
    before = {v: ticket_app.source_hash(v) for v in ticket_app.SOURCES}
    assert len(set(before.values())) == len(before) and all(len(h) == 64 for h in before.values())
    monkeypatch.setattr(ticket_app, "APP_DIR", copy)

    def changed():
        return {v for v in before if ticket_app.source_hash(v) != before[v]}

    assert changed() == set()
    for ignored in (".venv", "__pycache__"):
        (copy / "new" / ignored).mkdir()
        (copy / "new" / ignored / "x.py").write_text("x")
    assert changed() == set()
    (copy / "immediate" / "extra.py").write_text("")
    assert changed() == {"tickets-immediate"}
    (copy / "new" / "extra.py").write_text("")
    assert changed() == {"tickets-new", "tickets-immediate", "cases-new"}
    (copy / "cases" / "extra.py").write_text("")
    assert changed() == {"tickets-new", "tickets-immediate", "cases-new", "cases-old"}
    (copy / "requirements.lock").write_text("")
    assert changed() == set(before)


def test_application_sources_parse_and_use_only_django_and_the_standard_library():
    allowed = {"settings", "tickets", "django", "cases_settings"} | sys.stdlib_module_names
    for root in ("old", "new", "immediate", "cases"):
        for path in (ticket_app.APP_DIR / root).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    names = [node.module]
                assert all(n.split(".")[0] in allowed for n in names), path


class FakeConnection:
    def __init__(self):
        self.rows = []
        self.inserts = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def executemany(self, sql, rows):
        self.inserts.append(sql)
        self.rows += rows


@pytest.fixture
def fake_db(monkeypatch):
    conn, created, dropped = FakeConnection(), [], []
    monkeypatch.setattr(db, "create", lambda name, template: created.append((name, template)))
    monkeypatch.setattr(db, "drop", dropped.append)
    monkeypatch.setattr(db, "connect", lambda name: conn)
    return conn, created, dropped


def finished(code):
    return lambda *a, **k: subprocess.CompletedProcess([], code, "", "bad migration")


@pytest.mark.parametrize("error", [None, ValueError, KeyboardInterrupt])
def test_seed_template_is_fresh_and_always_dropped(fake_db, monkeypatch, error):
    conn, created, dropped = fake_db
    monkeypatch.setattr(ticket_app, "manage", finished(0))

    def use():
        with ticket_app.seed_template() as name:
            assert created == [(name, None)] and dropped == []
            memos = [row[0] for row in conn.rows]
            assert len(memos) >= 6 and None in memos and "" in memos
            assert any(memo and not memo.isascii() for memo in memos)
            if error:
                raise error

    if error:
        with pytest.raises(error):
            use()
    else:
        use()
    assert dropped == [created[0][0]] and dropped[0].startswith("migproto_run_tickets_seed_")


def test_failed_seed_migration_drops_the_database(fake_db, monkeypatch):
    conn, created, dropped = fake_db
    monkeypatch.setattr(ticket_app, "manage", finished(1))
    with pytest.raises(TicketError, match="bad migration"):
        with ticket_app.seed_template():
            pytest.fail("yielded an unusable template")
    assert conn.rows == [] and dropped == [created[0][0]]


def test_case_seed_uses_the_old_case_schema(fake_db, monkeypatch):
    conn, _, _ = fake_db
    calls = []

    def manage(version, args, name):
        calls.append((version, args, name))
        return finished(0)()

    monkeypatch.setattr(ticket_app, "manage", manage)
    with ticket_app.seed_template("cases-old") as name:
        assert calls == [("cases-old", ["migrate", "--noinput"], name)]
        assert conn.inserts == ["INSERT INTO support_case (description) VALUES (%s)"]
        assert conn.rows == [(memo,) for memo in ticket_app.SEED_MEMOS]
