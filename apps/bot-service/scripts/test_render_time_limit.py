"""A PDF render has a time limit (system check R-L8; rendering/renderer.py,
settings.pdf_render_timeout_seconds).

    python scripts/test_render_time_limit.py

Chromium here is a fake with the same shape as Playwright's: its page.pdf
"prints" for a set time, or hangs until its processes are stopped; the
process stopper is a fake too, so nothing real is ever signalled.
Checked:
  1. the setting: 120 s by default, set by PDF_RENDER_TIMEOUT_SECONDS,
     refused at 0 or less;
  2. a hung render: RenderTimeout (a RenderBusy, so every caller already
     says "try again") at the limit, not later; the browser and the page's
     renderer processes stopped (both known: listed again after the page
     loads); no PDF file left; its slot free again; the log says it took
     too long, with no page text;
  3. a render inside the limit: the PDF, nothing stopped, then or later;
  4. the wait for a slot is not in the limit: with both slots busy, a
     render that waits as the Telegram bot's does
     (BOT_RENDER_SLOT_WAIT_SECONDS) and then renders inside the limit gets
     its PDF, though wait and render together take longer than the limit;
     and RenderTimeout is an Exception, which the bot answers with the
     case's link instead of the PDF;
  5. the website: POST /reports/{id}/render-pdf on a hung render answers
     429 render_busy ("Try again") at the limit, not a hung request; the
     next one, Chromium well again, renders;
  6. Chromium that can't list its processes (an older one, a test fake)
     still renders, with a warning that this render has no limit.

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, no AI, no real Chromium (test_pdf_safety stops a real one), and
made-up data only.
"""
import logging
import os
import sys
import tempfile
import threading
import time
import traceback
from itertools import count
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = Path(tempfile.mkdtemp(prefix="render-time-limit-"))
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["GEMINI_API_KEY"] = "fake"
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ.pop("PDF_RENDER_TIMEOUT_SECONDS", None)

from fastapi.testclient import TestClient  # noqa: E402
from pydantic import ValidationError  # noqa: E402

import app.rendering.renderer as renderer  # noqa: E402
from app.api.main import app  # noqa: E402
from app.config import Settings, settings  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import Report, gen_id  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

PASSED = [0]
FAILURES: list[str] = []
LIMIT = 2.0  # the limit these checks run under, in seconds
PAGE_TEXT = "Made-up page text that must not reach the log"


def check(cond, label: str, why="") -> None:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))


# ------------------------------------------------------------ fake Chromium

_pids = count(50_000, 10)
BROWSERS: dict[int, "FakeBrowser"] = {}
STOPPED: list[int] = []
MODE = {"pdf_seconds": 0.1, "lists_processes": True}


class FakeSession:
    def __init__(self, browser):
        self.browser = browser

    def send(self, method):
        assert method == "SystemInfo.getProcessInfo", method
        if not MODE["lists_processes"]:
            raise RuntimeError("'SystemInfo.getProcessInfo' wasn't found")
        listed = [{"type": "browser", "id": self.browser.pid, "cpuTime": 0}]
        if self.browser.page_loaded:  # the page's renderer exists once the page does
            listed.append({"type": "renderer", "id": self.browser.pid + 1, "cpuTime": 0})
        return {"processInfo": listed}

    def detach(self):
        pass


class FakePage:
    def __init__(self, browser):
        self.browser = browser

    def emulate_media(self, **_kw):
        pass

    def set_content(self, html, **_kw):
        self.browser.page_loaded = True

    def pdf(self, path=None, **_kw):
        # Prints for pdf_seconds (None: hangs), unless its processes are
        # stopped first: then fails at once, as Playwright's page.pdf does.
        if self.browser.stopped.wait(self.browser.pdf_seconds):
            raise RuntimeError("Page.pdf: Target page, context or browser has been closed")
        Path(path).write_bytes(b"%PDF-1.4\n% made-up test PDF\n%%EOF\n")


class FakeContext:
    def __init__(self, browser):
        self.browser = browser

    def route(self, *_a):
        pass

    def new_page(self):
        return FakePage(self.browser)


class FakeBrowser:
    def __init__(self, launch_timeout):
        self.pid = next(_pids)
        self.launch_timeout = launch_timeout
        self.page_loaded = False
        self.pdf_seconds = MODE["pdf_seconds"]
        self.stopped = threading.Event()
        BROWSERS[self.pid] = self

    def new_context(self, **_kw):
        return FakeContext(self)

    def new_browser_cdp_session(self):
        return FakeSession(self)

    def close(self):
        pass


class FakePlaywright:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def chromium(self):
        return self

    def launch(self, timeout=None, **_kw):
        return FakeBrowser(timeout)


def fake_stop(pid: int) -> None:
    STOPPED.append(pid)
    browser = BROWSERS.get(pid) or BROWSERS.get(pid - 1)
    if browser is not None:
        browser.stopped.set()


renderer.sync_playwright = FakePlaywright
renderer._kill_process = fake_stop


class Grab(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def slots_free() -> int:
    return renderer._render_slots._value


def page() -> str:
    return f"<html><body><p>{PAGE_TEXT}</p></body></html>"


# ---------------------------------------------------------------- sections

def setting_section() -> None:
    check(Settings().pdf_render_timeout_seconds == 120.0, "the default limit is 120 s")
    with mock.patch.dict(os.environ, {"PDF_RENDER_TIMEOUT_SECONDS": "45"}):
        check(Settings().pdf_render_timeout_seconds == 45.0, "PDF_RENDER_TIMEOUT_SECONDS=45 sets it")
    # nan would stop every render at once; inf or a huge number would be no
    # limit (fresh-eyes review L5).
    for bad in ("0", "-5", "nan", "inf", "1e9", "901"):
        try:
            with mock.patch.dict(os.environ, {"PDF_RENDER_TIMEOUT_SECONDS": bad}):
                Settings()
            check(False, f"PDF_RENDER_TIMEOUT_SECONDS={bad} is refused")
        except ValidationError:
            check(True, f"PDF_RENDER_TIMEOUT_SECONDS={bad} is refused")


def deadline_section() -> None:
    # Fresh-eyes review L3: a second listing that comes back empty must not
    # drop the processes the first one found.
    killed = []
    with mock.patch.object(renderer, "_kill_process", killed.append):
        d = renderer._Deadline(60)
        try:
            d.watch([101, 102])
            d.watch([])
            d.watch([102, 103])
            d._expire()
        finally:
            d.finish()
    check(sorted(killed) == [101, 102, 103], "the deadline keeps every process it was shown (an empty listing adds none, drops none)", str(killed))


def hung_section() -> None:
    MODE["pdf_seconds"] = None
    STOPPED.clear()
    out = _tmp / "hung.pdf"
    grab = Grab()
    logging.getLogger("app.rendering.renderer").addHandler(grab)
    t0 = time.monotonic()
    try:
        renderer.html_to_pdf(page(), str(out))
        raised = None
    except Exception as exc:  # noqa: BLE001 -- what it raised is the check
        raised = exc
    took = time.monotonic() - t0
    logging.getLogger("app.rendering.renderer").removeHandler(grab)
    browser = BROWSERS[max(BROWSERS)]
    check(isinstance(raised, renderer.RenderTimeout) and isinstance(raised, renderer.RenderBusy),
          "a hung render ends in RenderTimeout, a kind of RenderBusy", repr(raised))
    check(LIMIT - 0.1 <= took < LIMIT + 3, f"...at the {LIMIT:g} s limit, not later", f"{took:.2f}s")
    check(browser.launch_timeout == LIMIT * 1000, "the launch has the same limit (Playwright's own timeout, in ms)",
          browser.launch_timeout)
    check(sorted(STOPPED) == [browser.pid, browser.pid + 1],
          "its browser and the page's renderer process are stopped", STOPPED)
    check(not out.exists(), "no PDF file is left")
    check(slots_free() == renderer.MAX_CONCURRENT_RENDERS, "its slot is free again", slots_free())
    check(any("took longer than 2s" in line for line in grab.lines), "the log says it took too long", grab.lines)
    check(not any(PAGE_TEXT in line for line in grab.lines), "...with none of the page's text", grab.lines)


def quick_section() -> None:
    MODE["pdf_seconds"] = 0.1
    STOPPED.clear()
    out = _tmp / "quick.pdf"
    renderer.html_to_pdf(page(), str(out))
    check(out.read_bytes().startswith(b"%PDF-"), "a render inside the limit makes its PDF")
    time.sleep(LIMIT + 0.5)
    check(not STOPPED, "nothing is stopped, then or after the limit has passed", STOPPED)


def slot_wait_section() -> None:
    MODE["pdf_seconds"] = 1.4  # each render alone stays inside the 2 s limit
    STOPPED.clear()
    results: dict[str, object] = {}

    def render(name: str, slot_wait=None) -> None:
        started = time.monotonic()
        try:
            renderer.html_to_pdf(page(), str(_tmp / f"{name}.pdf"), slot_wait=slot_wait)
            results[name] = time.monotonic() - started
        except Exception as exc:  # noqa: BLE001
            results[name] = exc

    busy = [threading.Thread(target=render, args=(f"busy-{i}",)) for i in range(renderer.MAX_CONCURRENT_RENDERS)]
    for t in busy:
        t.start()
    deadline = time.monotonic() + 5
    while slots_free() and time.monotonic() < deadline:
        time.sleep(0.01)
    check(slots_free() == 0, "(both slots are busy)")
    render("bot", slot_wait=renderer.BOT_RENDER_SLOT_WAIT_SECONDS)
    for t in busy:
        t.join(10)
    took = results.get("bot")
    check(isinstance(took, float) and took > LIMIT and (_tmp / "bot.pdf").exists(),
          f"a render that waited for its slot as the Telegram bot's does gets its PDF, though wait and render "
          f"took longer than the {LIMIT:g} s limit", took)
    check(not STOPPED and all(isinstance(results.get(f"busy-{i}"), float) for i in range(2)),
          "the two renders ahead of it finished too; nothing stopped", (STOPPED, results))
    check(issubclass(renderer.RenderTimeout, Exception),
          "a render past the limit is an Exception, which the bot answers with the case's link")


def website_section() -> None:
    init_db()
    client = TestClient(app)
    owner = sign_in(client)
    db = SessionLocal()
    try:
        rid = gen_id()
        db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status="confirmed", owner_id=owner,
                      data={"category": ["Other"], "description": "Made-up rear-end."}))
        db.commit()
    finally:
        db.close()
    MODE["pdf_seconds"] = None
    t0 = time.monotonic()
    r = client.post(f"/reports/{rid}/render-pdf")
    took = time.monotonic() - t0
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    check(r.status_code == 429 and body.get("code") == "render_busy" and "Try again" in body.get("detail", ""),
          "POST /reports/{id}/render-pdf on a hung render: 429 render_busy, 'Try again'", (r.status_code, body))
    check(took < LIMIT + 3, "...at the limit: the request isn't left hanging", f"{took:.2f}s")
    MODE["pdf_seconds"] = 0.1
    r = client.post(f"/reports/{rid}/render-pdf")
    check(r.status_code == 200 and r.json().get("status") == "rendered", "the next one, Chromium well again, renders",
          r.text[:200])


def unlisted_section() -> None:
    MODE["pdf_seconds"], MODE["lists_processes"] = 0.1, False
    STOPPED.clear()
    grab = Grab()
    logging.getLogger("app.rendering.renderer").addHandler(grab)
    out = _tmp / "unlisted.pdf"
    try:
        renderer.html_to_pdf(page(), str(out))
    finally:
        logging.getLogger("app.rendering.renderer").removeHandler(grab)
        MODE["lists_processes"] = True
    check(out.exists(), "Chromium that can't list its processes still renders")
    check(any("no time limit on this render" in line for line in grab.lines), "...with a warning that it has no limit",
          grab.lines)


def main() -> int:
    for name, fn in (
        ("1. the setting", setting_section),
        ("2. a hung render", hung_section),
        ("3. a render inside the limit", quick_section),
        ("4. the slot wait isn't in the limit (the Telegram bot)", slot_wait_section),
        ("5. the website's answer", website_section),
        ("6. Chromium that can't list its processes", unlisted_section),
        ("7. the deadline keeps every process it was shown", deadline_section),
    ):
        print(f"  {name}")
        try:
            with mock.patch.object(settings, "pdf_render_timeout_seconds", LIMIT):
                fn()
        except Exception:
            traceback.print_exc()
            FAILURES.append(f"{name}: raised")
    print(f"\ntest_render_time_limit: {PASSED[0]} passed, {len(FAILURES)} failed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
