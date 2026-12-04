"""Waiting on background work in the test scripts, instead of fixed sleeps
(M8 of the 2026-11-26 system check): a fixed sleep assumes a thread has
finished by then, which a busy CI runner breaks now and then.

    from waiting import ai_idle, wait_until

    check(wait_until(lambda: not pipeline.is_running(rid), 30), "the run ended")
    check(ai_idle(), "no AI work left running")   # then count the fake's calls

Not a test itself (run_ci_tests.py runs test_*.py and check_*.py only).
"""
from __future__ import annotations

import threading
import time
from typing import Callable

# The real sleep: several tests swap time.sleep for a quick fake in worker
# threads; the waits below run on the main thread anyway.
_sleep = time.sleep

# The threads the app does AI work on: an intake run (pipeline.start_reserved),
# its sort batches and zone reads, the linked check's areas, the second look,
# and one Gemini request (ai/structured._create_within).
AI_THREAD_PREFIXES = ("intake-", "sort-", "zones-", "link-", "second-look", "gemini-call")
# The threads that live on and are never waited for: the cleanup sweep, a
# run's heartbeat, and the Telegram bots' handler pools (an AI call made from
# one still runs on a "gemini-call" thread); and step 4B's learned-links
# worker (no AI call; learned_links.wait_idle waits for it). Every thread
# the app names is in one list or the other: scripts/check_ai_threads.py
# fails a new one.
NOT_AI_PREFIXES = ("intake-cleanup", "intake-beat-", "telegram", "public", "learned-links")


def wait_until(condition: Callable[[], object], timeout: float = 10.0, interval: float = 0.02) -> bool:
    """Polls condition() until it is truthy (True) or `timeout` seconds have
    passed (False, after one last look)."""
    end = time.monotonic() + timeout
    while True:
        if condition():
            return True
        if time.monotonic() >= end:
            return False
        _sleep(interval)


def ai_threads() -> list[str]:
    """The names of the AI worker threads alive in this process."""
    return [t.name for t in threading.enumerate()
            if t.name.startswith(AI_THREAD_PREFIXES) and not t.name.startswith(NOT_AI_PREFIXES)]


def ai_idle(timeout: float = 30.0) -> bool:
    """Waits until no AI worker thread is alive: every run, sort batch, zone
    read, linked check and Gemini request this process started has ended
    (so a fake has recorded every call it will get). False on timeout."""
    return wait_until(lambda: not ai_threads(), timeout)
