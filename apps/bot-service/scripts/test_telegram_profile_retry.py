"""Small fixes batch 6, fix 3: the bot's name and descriptions are tried once
more after Telegram's flood control (RetryAfter).

Setting them on start-up (telegram._post_init) gave up at once on a
RetryAfter, so staging's test bot kept the live bot's name (6 Dec 2026).
Now:

  1. on RetryAfter: start-up goes on; once more after Telegram's wait (+1 s),
     in the background, from the call Telegram refused (the name is not set
     twice), and an INFO line says so;
  2. refused again: the WARNING as before, now with the wait Telegram asked
     for ("RetryAfter, wait 3 s"); no third try;
  3. a wait over PROFILE_RETRY_MAX_SECONDS: that WARNING at once, with the
     wait; any other error: the WARNING as before; no retry (a wait at the
     cap is retried);
  4. staging's test-bot words are what the retry sends;
  5. the wait read from an int or a timedelta (PTB_TIMEDELTA), no warning;
  6. shutdown stops a retry still waiting;
  7. (review L4) a bot already called by its name isn't renamed (Telegram's
     tight flood limit on renaming); a name that differs, or can't be read,
     is set as before; a retry doesn't read it again.

No test waits on the clock (telegram._profile_wait is replaced). Offline:
fake bots, a temporary database; no Telegram call.

    python scripts/test_telegram_profile_retry.py
"""
import asyncio
import logging
import os
import sys
import tempfile
import warnings
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-profile-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
TOKEN = fake_telegram_token("987654321", "AAFakeTokenForRetryTestsOnly_0123456789xyz")
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
for _var in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "CARLINK_STACK",
             "PTB_TIMEDELTA"):
    os.environ.pop(_var, None)

from telegram.error import BadRequest, NetworkError, RetryAfter  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
from app.reports.db import init_db  # noqa: E402

FAILS: list = []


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


# --- fix 3 --------------------------------------------------------------------------

class ProfileClock:
    """The retry's wait (telegram._profile_wait) in the test's hands."""

    def __init__(self):
        self.up = asyncio.Event()
        self.asked: list[float] = []
        self.patch = mock.patch.object(tg, "_profile_wait", self._wait)

    async def _wait(self, seconds):
        self.asked.append(seconds)
        await self.up.wait()

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()


def fake_bot() -> mock.AsyncMock:
    bot = mock.AsyncMock()
    bot.username = "carlink_test_bot"
    return bot


def calls(bot) -> list[str]:
    return [c[0] for c in bot.method_calls if c[0].startswith("set_my_")]


async def start(bot) -> SimpleNamespace:
    app = SimpleNamespace(bot=bot)
    LOG.take()
    await asyncio.wait_for(tg._post_init(app), 5)
    return app


async def finish(clock: ProfileClock, app) -> list[logging.LogRecord]:
    task = tg._profile_retry.get("task")
    clock.up.set()
    if task is not None:
        await task
    await tg._post_shutdown(app)
    return LOG.take()


def warnings_in(records) -> list[str]:
    return [r.getMessage() for r in records if r.levelno >= logging.WARNING]


async def check_retry() -> None:
    print("1. RetryAfter: start-up goes on; once more after the wait, from the refused call")
    bot = fake_bot()
    bot.set_my_description.side_effect = [RetryAfter(7), None]
    with ProfileClock() as clock:
        app = await start(bot)
        task = tg._profile_retry.get("task")
        await asyncio.sleep(0)
        first = LOG.take()
        check(task is not None and not task.done(), "post_init returned with the retry waiting in the background")
        check(calls(bot) == ["set_my_name", "set_my_description"], "so far: the name, then the refused description",
              calls(bot))
        check(clock.asked == [8], "it waits Telegram's 7 s and 1 s to spare", clock.asked)
        check(any("wait 7 s" in r.getMessage() and r.levelno == logging.INFO for r in first) and not warnings_in(first),
              "an INFO line says so; no warning yet", [r.getMessage() for r in first])
        records = await finish(clock, app)
    check(calls(bot) == ["set_my_name", "set_my_description", "set_my_description", "set_my_short_description",
                         "set_my_commands"],
          "then the description again, the short description and the commands; the name not twice", calls(bot))
    check(bot.set_my_name.call_args.args[0] == "Carlink Car Incident Reporter"
          and bot.set_my_description.call_args.args[0].startswith("Carlink, vehicle damage surveyors."),
          "the live bot's words, as before")
    check(not warnings_in(records) and any("second try" in r.getMessage() for r in records),
          "no warning; an INFO line says it worked", [r.getMessage() for r in records])

    print("2. refused again: the same WARNING, no third try")
    bot = fake_bot()
    bot.set_my_name.side_effect = [RetryAfter(3), RetryAfter(3), None]
    with ProfileClock() as clock:
        app = await start(bot)
        records = await finish(clock, app)
    check(calls(bot) == ["set_my_name", "set_my_name"] and clock.asked == [4], "two tries of the name, one wait",
          (calls(bot), clock.asked))
    check(warnings_in(records) == ["Failed to set bot profile info (RetryAfter, wait 3 s)"],
          "the same WARNING as before, with the wait Telegram asked for", warnings_in(records))


async def check_no_retry() -> None:
    print("3. a wait over the cap, or another error: the WARNING at once, no retry")
    over = tg.PROFILE_RETRY_MAX_SECONDS + 1
    for label, error, words in ((f"RetryAfter({over})", RetryAfter(over), f"RetryAfter, wait {over} s"),
                                ("RetryAfter(3600)", RetryAfter(3600), "RetryAfter, wait 3600 s"),
                                ("BadRequest", BadRequest("Bad Request: name is too long"), "BadRequest")):
        bot = fake_bot()
        bot.set_my_name.side_effect = error
        with ProfileClock() as clock:
            app = await start(bot)
            check(tg._profile_retry.get("task") is None and clock.asked == [], f"{label}: no retry")
            records = await finish(clock, app)
        check(calls(bot) == ["set_my_name"] and warnings_in(records) == [f"Failed to set bot profile info ({words})"],
              f"{label}: one call, the WARNING ({words})", (calls(bot), warnings_in(records)))
    bot = fake_bot()
    bot.set_my_name.side_effect = [RetryAfter(tg.PROFILE_RETRY_MAX_SECONDS), None]
    with ProfileClock() as clock:
        app = await start(bot)
        records = await finish(clock, app)
    check(clock.asked == [tg.PROFILE_RETRY_MAX_SECONDS + 1] and len(calls(bot)) == 5 and not warnings_in(records),
          f"RetryAfter({tg.PROFILE_RETRY_MAX_SECONDS}), at the cap: retried", (clock.asked, calls(bot)))


async def check_staging() -> None:
    print("4. staging's test bot: the retry sends the test-bot words")
    bot = fake_bot()
    bot.set_my_name.side_effect = [RetryAfter(5), None]
    with mock.patch.dict(os.environ, {"CARLINK_STACK": "staging"}), ProfileClock() as clock:
        app = await start(bot)
        records = await finish(clock, app)
    check([c.args[0] for c in bot.set_my_name.call_args_list] == [tg.STAGING_BOT_NAME] * 2
          and bot.set_my_description.call_args.args[0] == tg.STAGING_BOT_DESCRIPTION
          and not any(name == "withdraw" for name, _ in bot.set_my_commands.call_args.args[0])
          and not warnings_in(records),
          "the test bot's name (twice: refused, then set), its description, staff commands only",
          (bot.set_my_name.call_args_list, warnings_in(records)))


def check_wait_read() -> None:
    print("5. the wait, read from an int or a timedelta")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # RetryAfter's own __init__ reads the int and warns
        whole, part = RetryAfter(12), RetryAfter(timedelta(seconds=12.5))
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        as_int = tg._retry_after_seconds(whole)
        with mock.patch.dict(os.environ, {"PTB_TIMEDELTA": "true"}):
            as_delta = tg._retry_after_seconds(part)
    check(as_int == 12 and as_delta == 12.5, "12 and 12.5 s", (as_int, as_delta))
    check(not seen, "no deprecation warning from reading it", [str(w.message) for w in seen])


async def check_shutdown() -> None:
    print("6. shutdown stops a retry still waiting")
    bot = fake_bot()
    bot.set_my_name.side_effect = [RetryAfter(5), None]
    with ProfileClock() as clock:
        app = await start(bot)
        task = tg._profile_retry.get("task")
        await asyncio.sleep(0)
        await tg._post_shutdown(app)
        await asyncio.sleep(0)
        clock.up.set()
        await asyncio.sleep(0)
    check(task is not None and task.done() and calls(bot) == ["set_my_name"] and "task" not in tg._profile_retry,
          "cancelled: no second call", calls(bot))


async def check_name_kept() -> None:
    print("7. a bot already called by its name isn't renamed")
    live_name = "Carlink Car Incident Reporter"
    bot = fake_bot()
    bot.get_my_name.return_value = SimpleNamespace(name=live_name)
    with ProfileClock() as clock:
        app = await start(bot)
        records = await finish(clock, app)
    check(calls(bot) == ["set_my_description", "set_my_short_description", "set_my_commands"]
          and not warnings_in(records), "the live name already set: no set_my_name; the rest as before",
          (calls(bot), warnings_in(records)))

    bot = fake_bot()
    bot.get_my_name.return_value = SimpleNamespace(name=live_name)
    with mock.patch.dict(os.environ, {"CARLINK_STACK": "staging"}), ProfileClock() as clock:
        app = await start(bot)
        await finish(clock, app)
    check([c.args[0] for c in bot.set_my_name.call_args_list] == [tg.STAGING_BOT_NAME],
          "staging's test bot still called by the live name: renamed to the test-bot name",
          bot.set_my_name.call_args_list)

    for label, error in (("RetryAfter", RetryAfter(5)), ("NetworkError", NetworkError("httpx.ReadError: "))):
        bot = fake_bot()
        bot.get_my_name.side_effect = error
        with ProfileClock() as clock:
            app = await start(bot)
            records = await finish(clock, app)
        check(len(calls(bot)) == 4 and bot.set_my_name.call_args.args[0] == live_name and not warnings_in(records),
              f"the name can't be read ({label}): set as before", (calls(bot), warnings_in(records)))

    bot = fake_bot()
    bot.get_my_name.return_value = SimpleNamespace(name="Some Old Name")
    bot.set_my_description.side_effect = [RetryAfter(4), None]
    with ProfileClock() as clock:
        app = await start(bot)
        await finish(clock, app)
    check(bot.get_my_name.await_count == 1 and bot.set_my_name.await_count == 1 and len(calls(bot)) == 5,
          "renamed once; the retry starts at the refused description, the name not read again",
          (bot.get_my_name.await_count, calls(bot)))


async def run_all() -> None:
    await check_retry()
    await check_no_retry()
    await check_staging()
    check_wait_read()
    await check_shutdown()
    await check_name_kept()


def main() -> int:
    init_db()
    tg.logger.addHandler(LOG)
    tg.logger.setLevel(logging.DEBUG)
    asyncio.run(run_all())
    everything = LOG.printed(LOG.every)
    check(len(LOG.every) > 10 and TOKEN not in everything and TOKEN.split(":")[1] not in everything,
          "the bot's token is in no log line")
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM PROFILE RETRY CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
