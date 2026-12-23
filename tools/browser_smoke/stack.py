"""The local stack the browser smoke drives (tools/browser_smoke/smoke.py):

    browser -> front proxy (nginx stand-in, :23000) -> api (:28080, FAKE AI)
                                                    -> dashboard (next start, :23001)

- api: apps/bot-service's FastAPI app in its own process (api_server.py,
  uvicorn), on a throwaway database, storage and secrets folder; every
  Gemini call answered by fake_gemini (nothing sent, no key). Outside
  traffic from it goes to a dead proxy, as in CI's tests.
- dashboard: the production build (`next build` with production's build
  args, as CI makes it), run with `next start`.
- accounts: three made-up ones (admin, staff, plain user) with random
  passwords kept in memory only -- never printed or written.

Sandbox only: refuses to start with an apps/bot-service/.env present (a
real stack's settings) and removes every key variable from its environment.
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BOT_SERVICE = REPO / "apps" / "bot-service"
DASHBOARD = REPO / "apps" / "dashboard"

SECRET_VARS = (
    "GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
    "TELEGRAM_BOT_TOKEN", "CATALOGUE_WORKER_TOKEN", "WHATSAPP_TOKEN", "WHATSAPP_ACCESS_TOKEN",
)
DEAD_PROXY = "http://127.0.0.1:9"

# Production's build args (infra/docker-compose.prod.yml; CI's dashboard job).
BUILD_ENV = {"NEXT_PUBLIC_API_BASE_URL": "/api", "NEXT_PUBLIC_FILES_BASE_URL": "", "NEXT_TELEMETRY_DISABLED": "1"}

COMPANY = "Carlink SMOKE (made-up data)"


@dataclass
class Account:
    username: str
    name: str
    role: str
    ticks: tuple[bool, bool, bool]  # sees_all_cases, ai_company_key_allowed, may_sign_off
    password: str = field(default="", repr=False)
    id: str = ""


ACCOUNTS = {
    "admin": Account("smoke-admin", "Smoke Admin", "admin", (True, True, True)),
    "staff": Account("smoke-staff", "Smoke Surveyor", "user", (True, True, True)),
    "user": Account("smoke-user", "Smoke Signup", "user", (False, False, False)),
}


class ApiLog:
    """The api process's log (api_server.py writes "LEVEL logger: message"
    lines): its ERROR lines and tracebacks, and its WARNING lines."""

    def __init__(self, path: Path):
        self.path = path

    def _lines(self) -> list[str]:
        try:
            return self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []

    def errors(self) -> list[str]:
        return [line[:300] for line in self._lines()
                if line.startswith(("ERROR ", "CRITICAL ")) or line.startswith("Traceback")]

    def warnings(self) -> list[str]:
        return [line[:300] for line in self._lines() if line.startswith("WARNING ")]


def _free(port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _wait_http(url: str, timeout: float, ok=lambda status: status < 500) -> None:
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url, timeout=5) as r:
                if ok(r.status):
                    return
        except urllib.error.HTTPError as exc:
            if ok(exc.code):
                return
            last = exc
        except Exception as exc:  # not up yet
            last = exc
        time.sleep(0.3)
    raise RuntimeError(f"{url} did not answer within {timeout:.0f}s: {last}")


class Stack:
    def __init__(self, *, api_port: int = 28080, front_port: int = 23000, next_port: int = 23001,
                 dashboard: Path = DASHBOARD, keep: bool = False):
        self.api_port, self.front_port, self.next_port = api_port, front_port, next_port
        self.dashboard = dashboard
        self.keep = keep
        self.base_url = f"http://localhost:{front_port}"
        self.tmp = Path(tempfile.mkdtemp(prefix="carlink-browser-smoke-"))
        self.logs = ApiLog(self.tmp / "api.log")
        self.calls_file = self.tmp / "fake-gemini-calls.json"
        self.next_log = self.tmp / "next-start.log"
        self._next: subprocess.Popen | None = None
        self._api: subprocess.Popen | None = None
        self.proxy = None
        self.accounts = {k: Account(a.username, a.name, a.role, a.ticks) for k, a in ACCOUNTS.items()}

    # ------------------------------------------------------------ set-up

    def _environment(self) -> None:
        if (BOT_SERVICE / ".env").exists():
            sys.exit("browser smoke: refused -- apps/bot-service/.env exists (a real stack's settings). "
                     "Run it in a worktree without one.")
        for var in SECRET_VARS:
            os.environ.pop(var, None)
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ[var] = DEAD_PROXY
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1,::1,testserver"
        storage = self.tmp / "storage"
        storage.mkdir()
        os.environ["STORAGE_DIR"] = str(storage)
        os.environ["SECRETS_DIR"] = str(self.tmp / "secrets")
        os.environ["DATABASE_URL"] = f"sqlite:///{(self.tmp / 'smoke.db').as_posix()}"
        # Not key-shaped (check_secret_literals); fake_gemini answers whatever it is.
        os.environ["GEMINI_API_KEY"] = "fake-browser-smoke-key"
        os.environ["PUBLIC_BASE_URL"] = self.base_url
        os.environ["CARLINK_STACK"] = "smoke"
        sys.path.insert(0, str(BOT_SERVICE))
        sys.path.insert(0, str(BOT_SERVICE / "scripts"))
        sys.path.insert(0, str(HERE))

    def _start_api(self) -> None:
        env = dict(os.environ)
        env["FAKE_GEMINI_CALLS_FILE"] = str(self.calls_file)
        env["PYTHONIOENCODING"] = "utf-8"
        self._api_out = open(self.logs.path, "w", encoding="utf-8")
        self._api = subprocess.Popen([sys.executable, str(HERE / "api_server.py"), str(self.api_port)],
                                     cwd=BOT_SERVICE, env=env, stdout=self._api_out, stderr=subprocess.STDOUT)
        _wait_http(f"http://127.0.0.1:{self.api_port}/health", 120)

    def _seed(self) -> None:
        from app.auth.core import audit
        from app.auth.passwords import hash_password
        # The api process made the tables at its start-up (init_db).
        from app.reports.db import SessionLocal
        from app.reports.models import AppSetting, User

        db = SessionLocal()
        try:
            for acct in self.accounts.values():
                acct.password = secrets.token_urlsafe(18)
                sees_all, ai_key, sign_off = acct.ticks
                user = User(email=f"{acct.username}@example.com", username=acct.username, name=acct.name,
                            role=acct.role, password_hash=hash_password(acct.password),
                            sees_all_cases=sees_all, ai_company_key_allowed=ai_key, may_sign_off=sign_off,
                            qualifications="Test qualification", license_number="TEST-0000",
                            firm_name="Smoke Test Firm")
                db.add(user)
                db.flush()
                acct.id = user.id
                audit(db, None, "user_created", detail=f"{acct.username} by tools/browser_smoke")
            if db.get(AppSetting, "company_name") is None:
                db.add(AppSetting(key="company_name", value=COMPANY))
            db.commit()
        finally:
            db.close()

    def _start_dashboard(self) -> None:
        if not (self.dashboard / ".next" / "BUILD_ID").exists():
            sys.exit(f"browser smoke: no production build in {self.dashboard / '.next'}. Build it first "
                     "(smoke.py --build, or CI's `npx next build` with NEXT_PUBLIC_API_BASE_URL=/api "
                     "NEXT_PUBLIC_FILES_BASE_URL=\"\").")
        next_bin = self.dashboard / "node_modules" / "next" / "dist" / "bin" / "next"
        env = {k: v for k, v in os.environ.items() if k not in SECRET_VARS}
        env.update(BUILD_ENV)
        env["API_INTERNAL_URL"] = f"http://127.0.0.1:{self.api_port}"
        env["NODE_ENV"] = "production"
        self._next_out = open(self.next_log, "w", encoding="utf-8")
        self._next = subprocess.Popen(
            [shutil.which("node") or "node", str(next_bin), "start", "-p", str(self.next_port), "-H", "127.0.0.1"],
            cwd=self.dashboard, env=env, stdout=self._next_out, stderr=subprocess.STDOUT,
        )
        _wait_http(f"http://127.0.0.1:{self.next_port}/login", 90)

    def _start_proxy(self) -> None:
        from front_proxy import FrontProxy

        self.proxy = FrontProxy("127.0.0.1", self.front_port, ("127.0.0.1", self.api_port),
                                ("127.0.0.1", self.next_port)).start()
        _wait_http(f"{self.base_url}/api/health", 30)

    def start(self) -> "Stack":
        for port in (self.api_port, self.front_port, self.next_port):
            if not _free(port):
                sys.exit(f"browser smoke: port {port} is in use (another run, or another agent's stack).")
        self._environment()
        self._start_api()
        self._seed()
        self._start_dashboard()
        self._start_proxy()
        return self

    # ------------------------------------------------------------ helpers

    def fake_calls(self) -> dict[str, int]:
        import fake_gemini

        return fake_gemini.read_counts(self.calls_file)

    def next_errors(self) -> list[str]:
        try:
            text = self.next_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [line for line in text.splitlines() if "error" in line.lower() or "Error:" in line][:50]

    def stop(self) -> None:
        if self.proxy is not None:
            self.proxy.stop()
        if self._next is not None:
            self._next.terminate()
            try:
                self._next.wait(15)
            except subprocess.TimeoutExpired:
                self._next.kill()
            self._next_out.close()
        if self._api is not None:
            self._api.terminate()
            try:
                self._api.wait(15)
            except subprocess.TimeoutExpired:
                self._api.kill()
            self._api_out.close()
        if not self.keep:
            # This process opened the database too (seeding): let go of it, or
            # Windows keeps smoke.db locked and the folder stays behind.
            db = sys.modules.get("app.reports.db")
            if db is not None:
                db.engine.dispose()
            for _ in range(10):
                shutil.rmtree(self.tmp, ignore_errors=True)
                if not self.tmp.exists():
                    break
                time.sleep(0.5)

    def __enter__(self) -> "Stack":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def build_dashboard(dashboard: Path = DASHBOARD) -> None:
    """`next build` with production's build args (the same build CI makes)."""
    env = {k: v for k, v in os.environ.items() if k not in SECRET_VARS}
    env.update(BUILD_ENV)
    next_bin = dashboard / "node_modules" / "next" / "dist" / "bin" / "next"
    subprocess.run([shutil.which("node") or "node", str(next_bin), "build"], cwd=dashboard, env=env, check=True)
