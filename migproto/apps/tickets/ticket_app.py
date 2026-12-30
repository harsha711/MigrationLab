"""Run the bundled tickets application: manage.py commands, loopback servers and its seed.

This project wrote the application under examples/apps/tickets/. It has its own environment
(examples/apps/tickets/.venv, from requirements.lock) and never uses Saleor's seed, code or cache."""

import hashlib
import http.client
import json
import os
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ...databases.postgresql import db
from ...core.config import PG_HOST, PG_PASSWORD, PG_PORT, PG_USER, ROOT, venv_python

APP_DIR = ROOT / "examples" / "apps" / "tickets"
VENV_PY = venv_python(APP_DIR / ".venv")
# Source directories of each version. The first holds manage.py; later ones are overlays.
SOURCES = {
    "tickets-old": ("old",),
    "tickets-new": ("new",),
    "tickets-immediate": ("new", "immediate"),
    "cases-old": ("old", "cases"),
    "cases-new": ("new", "cases"),
}
VERSION_SETTINGS = {
    "tickets-immediate": "immediate_settings",
    "cases-old": "cases_old_settings",
    "cases-new": "cases_new_settings",
}
FIELDS = {"tickets-old": "memo", "tickets-new": "internal_memo",
          "tickets-immediate": "internal_memo", "cases-old": "memo",
          "cases-new": "internal_memo"}
SEED_INSERTS = {
    "tickets-old": "INSERT INTO tickets_ticket (memo) VALUES (%s)",
    "cases-old": "INSERT INTO support_case (description) VALUES (%s)",
}
SEED_MEMOS = ("Call back on Monday", None, "", "Zürich ☕ 東京", "first line\nsecond line",
              "  padded  ", "it's \"quoted\" \\ 100%", "Refund approved")
KEPT_ENV = ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT")


class TicketError(RuntimeError):
    """`status` is the HTTP status, or None when the application gave no usable answer."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _sources(version: str) -> list[Path]:
    if version not in SOURCES:
        raise TicketError(f"unknown tickets version {version!r}; known: {', '.join(SOURCES)}")
    return [APP_DIR / name for name in SOURCES[version]]


def _env(version: str, dbname: str) -> dict:
    """Built from a short list, so model keys and PG* or Django settings do not leak in."""
    env = {k: os.environ[k] for k in KEPT_ENV if k in os.environ}
    overlays = _sources(version)[1:]
    env.update(
        DJANGO_SETTINGS_MODULE=VERSION_SETTINGS.get(version, "settings"),
        PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", PYTHONUTF8="1",
        TICKETS_DB_NAME=dbname, TICKETS_DB_HOST=PG_HOST, TICKETS_DB_PORT=str(PG_PORT),
        TICKETS_DB_USER=PG_USER, TICKETS_DB_PASSWORD=PG_PASSWORD,
    )
    if overlays:
        env["PYTHONPATH"] = os.pathsep.join(map(str, overlays))
    return env


def _command(args: list[str]) -> list[str]:
    if not VENV_PY.is_file():
        raise TicketError(f"{VENV_PY} does not exist; install {APP_DIR / 'requirements.lock'} "
                          "into that environment first")
    return [str(VENV_PY), "manage.py", *args]


def manage(version: str, args: list[str], dbname: str, log_path: Path | None = None,
           timeout: int = 120) -> subprocess.CompletedProcess:
    """The caller reads the exit code. Raises only when the command could not run or finish."""
    db.guard_target(PG_HOST, dbname)
    cwd, cmd = _sources(version)[0], _command(args)
    env = {**_env(version, dbname), "PGAPPNAME": db.PLAN_APP}
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TicketError(f"{version} manage.py {' '.join(args)} failed: {exc}") from exc
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            f"$ (cd {cwd} && {' '.join(cmd)})\n# database={dbname}\n# exit={proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n", encoding="utf-8")
    return proc


def source_hash(version: str) -> str:
    """SHA-256 of the Python files a version runs and its requirements.lock, with their paths."""
    files = [APP_DIR / "requirements.lock"]
    for root in _sources(version):
        found = [p for p in root.rglob("*.py")
                 if not {".venv", "__pycache__"} & set(p.relative_to(root).parts)]
        if not found:
            raise TicketError(f"no source files in {root}")
        files += found
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(APP_DIR).as_posix()):
        data = path.read_bytes()
        digest.update(f"{path.relative_to(APP_DIR).as_posix()}\0{len(data)}\0".encode() + data)
    return digest.hexdigest()


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


@dataclass
class TicketServer:
    """One tickets version on a fixed loopback port."""

    role: str  # "old" or "new"
    version: str
    port: int
    dbname: str
    log_path: Path
    proc: subprocess.Popen | None = field(default=None, init=False, repr=False)

    def start(self, timeout: float = 30) -> None:
        db.guard_target(PG_HOST, self.dbname)
        if self.alive():
            raise TicketError(f"{self.role} server is already running")
        if _port_open(self.port):
            raise TicketError(f"port {self.port} already in use; stop stray servers first")
        cmd = _command(["runserver", f"127.0.0.1:{self.port}", "--noreload"])
        instance = uuid.uuid4().hex
        # The server gives up on a blocked statement before the client stops waiting for it.
        env = {**_env(self.version, self.dbname), "TICKETS_INSTANCE": instance,
               "PGOPTIONS": "-c statement_timeout=10000"}
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.log_path.open("a") as log:   # the child keeps its own copy of the handle
                self.proc = subprocess.Popen(cmd, cwd=_sources(self.version)[0], env=env,
                                             stdin=subprocess.DEVNULL, stdout=log,
                                             stderr=subprocess.STDOUT)
            self._wait_ready(instance, timeout)
        except BaseException as exc:   # includes Ctrl-C: never leave a half-started server
            self.stop()
            if isinstance(exc, OSError):
                raise TicketError(f"{self.role} server could not start: {exc}") from exc
            raise

    def _wait_ready(self, instance: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            if not self.alive():
                raise TicketError(f"{self.role} server exited early, see {self.log_path}")
            if _port_open(self.port):
                answer = self._call("GET", "/health", timeout=min(left, 5))
                if answer.get("instance") != instance:
                    raise TicketError(f"another service answered on port {self.port}")
                return
            time.sleep(0.1)
        raise TicketError(f"{self.role} server did not start within {timeout}s, "
                          f"see {self.log_path}")

    def stop(self) -> None:
        if not self.alive():
            return
        try:
            self._end_process()
        finally:
            self._wait_closed()

    def _end_process(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        except BaseException:   # interrupted while waiting
            self.proc.kill()
            self.proc.wait(timeout=10)
            raise

    def _wait_closed(self, timeout: float = 5) -> None:
        """Windows can keep the port open briefly after the process ends. If it stays open, the
        runner's own port check reports it."""
        deadline = time.monotonic() + timeout
        while _port_open(self.port) and time.monotonic() < deadline:
            time.sleep(0.05)

    def alive(self) -> bool:
        """Whether the process this object started is running, whoever else holds the port."""
        return self.proc is not None and self.proc.poll() is None

    def read(self, pk: int) -> str | None:
        return self._ticket("GET", f"/tickets/{pk}", pk=pk)[1]

    def write(self, pk: int, value: str | None) -> None:
        self._ticket("PUT", f"/tickets/{pk}", {FIELDS[self.version]: value}, pk=pk)

    def create(self, value: str | None) -> int:
        return self._ticket("POST", "/tickets", {FIELDS[self.version]: value})[0]

    def _ticket(self, method: str, path: str, body: dict | None = None,
                pk: int | None = None) -> tuple[int, str | None]:
        answer, name = self._call(method, path, body), FIELDS[self.version]
        found = answer.get("id")
        if (type(found) is not int or (pk is not None and found != pk) or name not in answer
                or not isinstance(answer[name], (str, type(None)))):
            raise TicketError(f"{self.role} {method} {path}: unexpected answer {answer}")
        return found, answer[name]

    def _call(self, method: str, path: str, body: dict | None = None,
              timeout: float = 15) -> dict:
        where = f"{self.role} {method} {path}"
        if not self.alive():
            raise TicketError(f"{where}: server is not running, see {self.log_path}")
        # http.client ignores proxy variables and redirects, so this stays on loopback.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, None if body is None else json.dumps(body),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            status, raw = response.status, response.read()
        except (OSError, http.client.HTTPException) as exc:
            raise TicketError(f"{where}: {type(exc).__name__}: {exc}") from exc
        finally:
            conn.close()
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        if status not in (200, 201) or not isinstance(answer, dict):
            detail = (answer.get("error") if isinstance(answer, dict) else None) or raw[:300]
            raise TicketError(f"{where}: HTTP {status}: {detail}", status)
        return answer


@contextmanager
def seed_template(old_version: str = "tickets-old") -> Iterator[str]:
    """A fresh seeded database at the old schema, to clone run databases from. Always dropped."""
    if old_version not in SEED_INSERTS:
        raise TicketError(f"cannot seed tickets version {old_version!r}")
    dbname = db.new_run_db("tickets_seed", template=None)
    db.guard_target(PG_HOST, dbname)
    try:
        proc = manage(old_version, ["migrate", "--noinput"], dbname)
        if proc.returncode:
            raise TicketError(f"tickets seed migration failed: {proc.stderr[-2000:]}")
        with db.connect(dbname) as conn, conn.cursor() as cur:
            cur.executemany(SEED_INSERTS[old_version], [(memo,) for memo in SEED_MEMOS])
        yield dbname
    finally:
        db.drop(dbname)
