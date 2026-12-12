"""Small fixes batch 6, fix 2: a network blip while the Telegram bot fetches
updates is one WARNING line, not an ERROR with a traceback.

python-telegram-bot hands the error handler update=None for an error while
fetching updates. A network error there happens a few times a day; the
library tries again by itself and nothing is lost, but it was logged as
ERROR with a full traceback, which trips the deploy's "no ERROR line" log
check (infra/deploy.sh check_logs). Now:

  1. update None and a NetworkError or TimedOut: ONE WARNING line, the
     error's type and short words, no traceback, never the bot token (also
     when the error's words carry it), and no line check_logs counts as an
     error;
  2. everything else as before: ERROR with the traceback (a handler's error,
     a BadRequest, any other error), never the error's text;
  3. through build_app's own error handler (Application.process_error).

Offline: a temporary database; no Telegram call.

    python scripts/test_telegram_blips.py
"""
import asyncio
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-blips-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
TOKEN = fake_telegram_token("987654321", "AAFakeTokenForBlipTestsOnly_0123456789xyz")
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
for _var in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "CARLINK_STACK"):
    os.environ.pop(_var, None)

from telegram.error import BadRequest, NetworkError, TimedOut  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
from app.reports.db import init_db  # noqa: E402

FAILS: list = []
# infra/deploy.sh check_logs: a line it counts as an error, and its token pattern.
DEPLOY_ERROR = re.compile(r"Traceback|(^|[^A-Za-z])ERROR([^A-Za-z]|$)")
DEPLOY_TOKEN = re.compile(r"[0-9]{8,10}:[A-Za-z0-9_-]{35}")


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


class Log(logging.Handler):
    """Every record the bot's logger writes, and each as logging.basicConfig
    prints it (the container log): the message, then any traceback."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self.every: list[logging.LogRecord] = []  # the whole run's
        self.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))

    def emit(self, record):
        self.records.append(record)
        self.every.append(record)

    def take(self) -> list[logging.LogRecord]:
        out, self.records = self.records, []
        return out

    def printed(self, records) -> str:
        return "\n".join(self.format(r) for r in records)


LOG = Log()


def raised(error: Exception) -> Exception:
    """The error with a traceback, as the handler gets it."""
    try:
        raise error
    except Exception as exc:
        return exc


async def on_error(update, error) -> list[logging.LogRecord]:
    LOG.take()
    await tg._on_error(update, SimpleNamespace(error=raised(error)))
    return LOG.take()


# --- fix 2 --------------------------------------------------------------------------

async def check_blips() -> None:
    print("1. a network blip while fetching updates: one WARNING line")
    for error in (NetworkError("httpx.ReadError: "), TimedOut(), NetworkError("Bad Gateway")):
        records = await on_error(None, error)
        printed = LOG.printed(records)
        check(len(records) == 1 and records[0].levelno == logging.WARNING and records[0].exc_info is None
              and type(error).__name__ in printed and "\n" not in printed and "Traceback" not in printed
              and not DEPLOY_ERROR.search(printed),
              f"{type(error).__name__}({str(error)!r}): one WARNING line, its type and words, nothing check_logs "
              "counts", printed)

    leaky = NetworkError(f"httpx.ConnectError: https://api.telegram.org/bot{TOKEN}/getUpdates failed\n  again")
    printed = LOG.printed(await on_error(None, leaky))
    secret = TOKEN.split(":")[1]
    check(TOKEN not in printed and secret not in printed and not DEPLOY_TOKEN.search(printed)
          and "<token>" in printed and "getUpdates" in printed and "\n" not in printed,
          "an error whose words carry the bot token: the token never printed, the rest on one line", printed)

    other = NetworkError(f"failed for 123456789:{'Q' * 35}")
    printed = LOG.printed(await on_error(None, other))
    check("Q" * 35 not in printed, "... nor any other bot token", printed)

    long_words = NetworkError("x" * 1000)
    records = await on_error(None, long_words)
    check(len(records[0].getMessage()) < 300, "long words are cut short", len(records[0].getMessage()))


async def check_unchanged_errors() -> None:
    print("2. everything else as before: ERROR with the traceback")
    update = SimpleNamespace(update_id=4242, message=SimpleNamespace(text="Test Person +6500000000"))
    cases = (
        ("a handler's network error (an update)", update, NetworkError("httpx.ReadError: send failed")),
        ("a BadRequest while fetching updates", None, BadRequest("Bad Request: wrong offset")),
        ("any other error while fetching updates", None, ValueError("something else")),
        ("a handler's other error", update, ValueError("Test Person +6500000000")),
    )
    for label, upd, error in cases:
        records = await on_error(upd, error)
        printed = LOG.printed(records)
        check(len(records) == 1 and records[0].levelno == logging.ERROR
              and f"failed: {type(error).__name__}" in printed and 'File "' in printed
              and str(error) not in printed,
              f"{label}: ERROR, its type and where, never its text", printed)


async def check_wired() -> None:
    print("3. through build_app's error handler")
    app = tg.build_app()
    LOG.take()
    await app.process_error(None, raised(NetworkError("httpx.RemoteProtocolError: Server disconnected")))
    records = [r for r in LOG.take() if r.name == tg.logger.name]
    check(len(records) == 1 and records[0].levelno == logging.WARNING,
          "Application.process_error(update=None, NetworkError): one WARNING", LOG.printed(records))
    await app.process_error(SimpleNamespace(update_id=7, message=object()), raised(NetworkError("x")))
    records = [r for r in LOG.take() if r.name == tg.logger.name]
    check(len(records) == 1 and records[0].levelno == logging.ERROR, "... with an update: ERROR, as before",
          LOG.printed(records))


async def run_all() -> None:
    await check_blips()
    await check_unchanged_errors()
    await check_wired()


def main() -> int:
    init_db()
    tg.logger.addHandler(LOG)
    tg.logger.setLevel(logging.DEBUG)
    asyncio.run(run_all())
    everything = LOG.printed(LOG.every)
    check(len(LOG.every) > 5 and TOKEN not in everything and TOKEN.split(":")[1] not in everything,
          "the bot's token is in no log line")
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM BLIP CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
