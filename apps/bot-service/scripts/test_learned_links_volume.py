"""Step 4B "Learn in shadow" at volume (review-4b H1): the learned links
(app/parts/learned_links.py) built from 600, then 2,600 signed-off cases of
made-up data, with a writer saving every 20 ms all along.

    python scripts/test_learned_links_volume.py

Checked at each size, and once more when a 2,600-case build replaces
another (the old build's rows deleted):
  1. the rows stored stay bounded: links at most learned_links.ROW_CAP, all
     rows (with the triggers' own) at most ROW_BOUND -- only triggers with
     the minimum cases, only links near the bar
  2. the longest single write transaction of a rebuild (the insert batches,
     the purge, the pointer switch, the old build's deletion) is under
     MAX_WRITE seconds; the writer never sees "database is locked" and
     never waits that long either
  3. the build's Python memory peak (tracemalloc) is under MEM_BOUND MB
  4. the purge and the preview: their times
and prints the numbers. Offline and self-contained: a temporary database,
no AI, no outside connection. Only made-up makes, parts and names.
"""
import os
import random
import socket
import sys
import tempfile
import threading
import time
import tracemalloc
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = Path(tempfile.mkdtemp(prefix="learned-links-volume-"))
(_tmp / "storage").mkdir()
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'volume.db').as_posix()}"
for _key in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "LEARNED_LINKS_EXCLUDE"):
    os.environ.pop(_key, None)
os.environ["LEARNED_LINKS_REBUILD"] = "on"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

from sqlalchemy import event, insert, text  # noqa: E402

from app.parts import learned_links as L  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import LearnedLink, PartObservation, Report  # noqa: E402
from app.reports.taxonomy import OTHER_PART  # noqa: E402

# The bounds checked.
ROW_BOUND = L.ROW_CAP + 15000
MAX_WRITE = 1.0
MEM_BOUND = 200
NOW = datetime(2026, 11, 30, 12)

PASSED = [0]
FAILURES: list[str] = []


def check(cond, label: str, why="") -> None:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))


# ------------------------------------------------------------ made-up data
rng = random.Random(42)
MAKES = [f"Make{i}" for i in range(12)]
MODELS = {m: [f"{m.lower()}model{j}" for j in range(5)] for m in MAKES}
BODIES = ["Sedan", "Hatchback", "SUV", "MPV", "Van", "Pickup"]
BODY_OF = {mdl: rng.choice(BODIES) for ms in MODELS.values() for mdl in ms}
POOLS = {end: [f"{end.title()} Part {i}" for i in range(40)] for end in ("front", "rear", "side")}
OTHERS = [f"other thing {chr(97 + i % 26)}{chr(97 + (i // 26) % 26)} bracket" for i in range(300)]
FITS = [f"fitting wording {i}" for i in range(150)]
HITS = [None, "light", "medium", "heavy", "crush"]
SIGNERS = [f"acct-{i}" for i in range(8)]
_next = [0]


def add_cases(n: int) -> int:
    """n signed-off cases, 8-18 parts each (10% Others), 0-4 fittings a
    part, 6-12 dismissed or undecided suggestions, 80% confirmed, signed off
    over 30 months (some decayed). Returns the observations added."""
    reports, obs = [], []
    for _ in range(n):
        c = _next[0]
        _next[0] += 1
        rid = f"vol{c:06d}"
        make = rng.choice(MAKES)
        mdl = rng.choice(MODELS[make])
        end = rng.choice(["front", "rear", "side"])
        signed = NOW - timedelta(days=rng.uniform(1, 900))
        conf = rng.random() < 0.8
        reports.append({"id": rid, "status": "Signed Off", "reporter_chat_id": "dashboard",
                        "data": {"report_id": f"REF {c}"}, "photo_paths": []})
        base = {"report_id": rid, "signed_off_at": signed, "signed_by": rng.choice(SIGNERS), "make": make,
                "model_key": mdl, "body_type": BODY_OF[mdl], "impact_end": end, "vehicle_confirmed": conf,
                "impact_confirmed": conf, "kind": "part", "version": 2, "captured_at": NOW}
        for p in rng.sample(POOLS[end], rng.randint(8, 18)):
            r = rng.random()
            outcome, prompted = ("kept", False) if r < 0.6 else ("added", False) if r < 0.8 else \
                ("added", True) if r < 0.9 else ("removed", False)
            part, other = p, None
            if rng.random() < 0.1:
                part, other = OTHER_PART, rng.choice(OTHERS)
            fits = [{"wording": f, "qty": 1, "section": "list", "necessary": True}
                    for f in rng.sample(FITS, rng.randint(0, 4))]
            obs.append({**base, "part": part, "family": None if part == OTHER_PART else p, "other_name": other,
                        "hit": rng.choice(HITS), "outcome": outcome, "prompted": prompted,
                        "how": "ai_read" if outcome == "kept" else "suggestion" if prompted else "hand_added",
                        "fittings": fits})
        for _ in range(rng.randint(6, 12)):
            p = rng.choice(POOLS[end])
            obs.append({**base, "part": p, "family": p, "other_name": None, "hit": None,
                        "outcome": rng.choice(["dismissed", "left"]), "prompted": False, "how": "link", "fittings": []})
    db = SessionLocal()
    try:
        db.execute(insert(Report), reports)
        for i in range(0, len(obs), 5000):
            db.execute(insert(PartObservation), obs[i:i + 5000])
        db.commit()
    finally:
        db.close()
    # The bulk load's pages out of the write-ahead log, so the checkpoint
    # SQLite runs after a big load isn't counted against the rebuild.
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    return len(obs)


# ------------------------------------------------------------ the clocks
class WriteClock:
    """The rebuild thread's write transactions: from the first write
    statement (when SQLite takes its write lock) to the commit."""

    def __init__(self):
        self.thread = threading.get_ident()
        self.start: dict[int, float] = {}
        self.times: list[float] = []

    def before(self, conn, _cursor, statement, _params, _context, _many):
        if threading.get_ident() != self.thread or id(conn) in self.start:
            return
        if statement.lstrip()[:6].upper() in ("INSERT", "UPDATE", "DELETE"):
            self.start[id(conn)] = time.perf_counter()

    def end(self, conn):
        t = self.start.pop(id(conn), None)
        if t is not None and threading.get_ident() == self.thread:
            self.times.append(time.perf_counter() - t)


class Writer:
    """A live save every 20 ms (an UPDATE and its commit), its waits and
    errors recorded."""

    def __init__(self):
        self.waits: list[float] = []
        self.errors: list[str] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        s = SessionLocal()
        while not self.stop.is_set():
            t = time.perf_counter()
            try:
                s.execute(text("UPDATE reports SET status = status WHERE id = 'vol000000'"))
                s.commit()
                self.waits.append(time.perf_counter() - t)
            except Exception as exc:
                s.rollback()
                self.errors.append(f"{type(exc).__name__}: {str(exc)[:80]}")
            time.sleep(0.02)
        s.close()

    def __enter__(self):
        self.thread.start()
        time.sleep(0.1)
        return self

    def __exit__(self, *_exc):
        time.sleep(0.1)
        self.stop.set()
        self.thread.join(10)


def rebuild_measured(label: str) -> dict:
    clock = WriteClock()
    event.listen(engine, "before_cursor_execute", clock.before)
    event.listen(engine, "commit", clock.end)
    event.listen(engine, "rollback", clock.end)
    db = SessionLocal()
    try:
        with Writer() as w:
            t0 = time.perf_counter()
            meta = L.rebuild(db, now=NOW)
            took = time.perf_counter() - t0
    finally:
        db.close()
        event.remove(engine, "before_cursor_execute", clock.before)
        event.remove(engine, "commit", clock.end)
        event.remove(engine, "rollback", clock.end)
    db = SessionLocal()
    try:
        stored = db.query(LearnedLink).count()
        current = db.query(LearnedLink).filter(LearnedLink.build_id == meta["build_id"]).count()
    finally:
        db.close()
    longest = max(clock.times) if clock.times else 0.0
    worst = max(w.waits) if w.waits else 0.0
    t = meta.get("totals") or {}
    print(f"  {label}: rebuild {took:.1f} s; {meta['cases']['counted']} of {meta['cases']['signed_off']} cases "
          f"counted; trigger contexts {t.get('trigger_contexts')} (kept {t.get('trigger_contexts_kept')}), pairs "
          f"looked at {t.get('pairs')}, below the bar {t.get('links_below_bar')}, over the cap "
          f"{t.get('links_over_cap')}; rows stored {current} ({meta['triggers']} trigger + {meta['links']} link), "
          f"passing {meta['passing']}")
    print(f"  {label}: {len(clock.times)} write transactions, the longest {longest * 1000:.0f} ms; the live writer "
          f"{len(w.waits)} saves, worst wait {worst * 1000:.0f} ms, errors {len(w.errors)}")
    check(meta["links"] <= L.ROW_CAP and current <= ROW_BOUND and stored == current,
          f"{label}: rows bounded -- {meta['links']} links (cap {L.ROW_CAP}), {current} rows (bound {ROW_BOUND}); "
          "only the current build is left", (meta["links"], current, stored))
    check(longest < MAX_WRITE, f"{label}: the longest write transaction {longest * 1000:.0f} ms is under "
          f"{MAX_WRITE * 1000:.0f} ms", clock.times[-5:])
    check(not w.errors and w.waits, f"{label}: the live writer saved {len(w.waits)} times, never 'database is locked'",
          w.errors[:3])
    check(worst < MAX_WRITE, f"{label}: its longest wait {worst * 1000:.0f} ms is under {MAX_WRITE * 1000:.0f} ms",
          sorted(w.waits)[-5:])
    return {"meta": meta, "took": took, "longest": longest, "worst": worst}


def memory_measured(label: str) -> float:
    db = SessionLocal()
    try:
        tracemalloc.start()
        L.build(db, now=NOW)
        _cur, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    finally:
        db.close()
    mb = peak / 1e6
    print(f"  {label}: the build's Python memory peak {mb:.0f} MB (tracemalloc)")
    check(mb < MEM_BOUND, f"{label}: the build's memory peak {mb:.0f} MB is under {MEM_BOUND} MB", mb)
    return mb


def cheap_steps(label: str) -> None:
    t0 = time.perf_counter()
    purged = L.purge()
    t1 = time.perf_counter()
    db = SessionLocal()
    try:
        out = L.preview(db)
    finally:
        db.close()
    t2 = time.perf_counter()
    print(f"  {label}: purge {(t1 - t0) * 1000:.0f} ms ({purged} rows), preview {(t2 - t1) * 1000:.0f} ms "
          f"({len(out['top'])} links)")
    check(purged == 0 and out["top"], f"{label}: the purge finds nothing to remove, the preview lists links")


def main_() -> int:
    init_db()
    n_obs = add_cases(600)
    print(f"\n600 cases ({n_obs} observations, {n_obs / 600:.1f} a case)")
    first = rebuild_measured("600")
    mb600 = memory_measured("600")
    cheap_steps("600")
    n_obs += add_cases(2000)
    print(f"\n2,600 cases ({n_obs} observations)")
    second = rebuild_measured("2,600 (replacing the 600 build)")
    mb = memory_measured("2,600")
    cheap_steps("2,600")
    third = rebuild_measured("2,600 again (replacing a 2,600 build)")
    check(third["meta"]["fingerprint"] == second["meta"]["fingerprint"],
          "the same evidence again: the same fingerprint")
    runs = (first, second, third)
    print(f"\nSummary: rebuild 600 cases {first['took']:.1f} s, 2,600 cases {second['took']:.1f} s; longest write "
          f"transaction {max(x['longest'] for x in runs) * 1000:.0f} ms; a live save's longest wait "
          f"{max(x['worst'] for x in runs) * 1000:.0f} ms; memory peak 600 cases {mb600:.0f} MB, 2,600 cases "
          f"{mb:.0f} MB")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for label in FAILURES:
        print(f"  FAIL {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main_())
