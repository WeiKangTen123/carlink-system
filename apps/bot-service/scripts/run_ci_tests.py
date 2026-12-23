"""Runs the bot-service test suite the way CI does (.github/workflows/ci.yml).

    python scripts/run_ci_tests.py              # every scripts/test_*.py and check_*.py
    python scripts/run_ci_tests.py test_auth    # just these (names with or without .py)
    python scripts/run_ci_tests.py --jobs 4     # 4 scripts at a time (CI's setting)

Each script runs in its own process. With --jobs N (default 1: one after
another), N run side by side. Every script keeps its own state, so they can:
its own scratch database and STORAGE_DIR (each makes a temp one; the
AI rate-limit window and the day allowance live there), its own SECRETS_DIR
and its own temp folder (both given here, per script), and ports the system
picks. A script's output is kept until it ends and printed whole, so the log
reads as one script after another. Scripts named in scripts/ci_skip.txt are
skipped; each line there must give a reason.

No real secrets, ever: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN and the other key
variables are removed from the environment before any test starts. A test
that needs a key sets its own fake one (test_intake_flow does). Outside
traffic is pointed at a dead local proxy (--offline, on by default), so a test
that tries to reach Gemini, Telegram or any other host fails fast instead of
calling out; TestClient and localhost servers are not affected.

A script in RETRY_ONCE that fails is run once more; a pass then is "flaky":
listed at the end, and in the GitHub job summary ($GITHUB_STEP_SUMMARY) with
the first try's output, so a pattern shows across runs. Never hidden.

Exit code 0 when every script that ran passed (flaky ones included); 1
otherwise.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # apps/bot-service
SCRIPTS = ROOT / "scripts"
SKIP_FILE = SCRIPTS / "ci_skip.txt"

# Never handed to a test, whatever the calling shell has.
SECRET_VARS = (
    "GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
    "TELEGRAM_BOT_TOKEN", "CATALOGUE_WORKER_TOKEN", "WHATSAPP_TOKEN", "WHATSAPP_ACCESS_TOKEN",
)

# Known to fail now and then; each passes alone. Retried once; a pass on the
# retry is reported as "flaky" (and in the job summary), not hidden. Keep it
# short: a test that flakes is fixed (scripts/waiting.py), not added here.
RETRY_ONCE = {
    "test_intake_flow": "its sort-count check has failed now and then on CI, never alone",
    "test_telegram_public": "flood-control ('Please slow down') check is timing-sensitive",
}

# The slowest scripts (CI on 26 Nov 2026, and a Windows laptop), started
# first with --jobs: a long one starting last would leave the other workers
# idle at the end.
START_FIRST = (
    "test_auth", "test_case_access", "test_telegram_link_e2e", "test_signup", "test_permissions",
    "test_public_e2e", "test_enh_batching", "test_quota_guard", "test_detect_r1", "test_upload_limits",
    "test_photo_compress", "test_carmap_int", "test_enh_fixes", "test_car_map", "test_telegram_link",
    # About a minute: 600 and 2,600 made-up cases (review-4b H1).
    "test_learned_links_volume",
    # 1-2 minutes: a real uvicorn process and ~600 HTTP requests (QA Q5, 23 Dec 2026).
    "test_qa_outside_in",
)

# Port 9 (discard) on localhost: nothing listens, so a proxied request fails
# at once with a connection error.
DEAD_PROXY = "http://127.0.0.1:9"


def read_skips() -> dict[str, str]:
    """ci_skip.txt: `name  # reason` per line; blank lines and lines starting
    with # are ignored. A line without a reason is an error, as is a name
    that no longer exists (a stale entry would hide a test by accident)."""
    skips: dict[str, str] = {}
    if not SKIP_FILE.exists():
        return skips
    problems = []
    for n, line in enumerate(SKIP_FILE.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        name, _, reason = text.partition("#")
        name, reason = name.strip().removesuffix(".py"), reason.strip()
        if not reason:
            problems.append(f"ci_skip.txt line {n}: {name} has no reason (write `{name}  # why`)")
        elif not (SCRIPTS / f"{name}.py").exists():
            problems.append(f"ci_skip.txt line {n}: scripts/{name}.py does not exist (remove the line)")
        else:
            skips[name] = reason
    if problems:
        sys.exit("\n".join(problems))
    return skips


def test_env(offline: bool) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in SECRET_VARS}
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if offline:
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[var] = DEAD_PROXY
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1,::1,testserver"
    return env


def script_env(base: dict[str, str], scratch: Path) -> dict[str, str]:
    """One script's environment: its own temp folder (tempfile.mkdtemp and
    gettempdir land there, so no two scripts share a temp name) and, unless
    the caller set one, its own SECRETS_DIR (the AI key secret; a script
    that sets its own keeps it). STORAGE_DIR and DATABASE_URL are each
    script's own business: they make temp ones and look inside them."""
    env = dict(base)
    tmp = scratch / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    for var in ("TMPDIR", "TEMP", "TMP"):
        env[var] = str(tmp)
    if "SECRETS_DIR" not in base:
        env["SECRETS_DIR"] = str(scratch / "secrets")
    return env


def run_one(name: str, env: dict[str, str], timeout: int) -> tuple[bool, float, str]:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / f"{name}.py")],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        out = proc.stdout.decode("utf-8", "replace")
        ok = proc.returncode == 0
        if not ok:
            out += f"\n[exit code {proc.returncode}]"
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace") + f"\n[timed out after {timeout} s]"
        ok = False
    return ok, time.monotonic() - start, out


def run_script(name: str, base_env: dict[str, str], timeout: int, scratch_root: Path) -> tuple[str, float, str, str]:
    """(status, seconds, output, the first try's output if retried). Status:
    pass, flaky (passed on its retry) or FAIL. A passing script's scratch
    folder is removed; a failing one's is kept, to look at."""
    try:
        return _run_script(name, base_env, timeout, scratch_root)
    except Exception as exc:  # the runner's own fault: still a FAIL, with why
        import traceback

        return "FAIL", 0.0, f"run_ci_tests could not run it: {type(exc).__name__}: {exc}\n{traceback.format_exc()}", ""


def _run_script(name: str, base_env: dict[str, str], timeout: int, scratch_root: Path) -> tuple[str, float, str, str]:
    scratch = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=scratch_root))
    ok, secs, out = run_one(name, script_env(base_env, scratch / "1"), timeout)
    first = ""
    status = "pass" if ok else "FAIL"
    if not ok and name in RETRY_ONCE:
        first = out
        ok, secs2, out2 = run_one(name, script_env(base_env, scratch / "2"), timeout)
        out = out + "\n----- retry -----\n" + out2
        secs += secs2
        status = "flaky" if ok else "FAIL"
    if status != "FAIL":
        shutil.rmtree(scratch, ignore_errors=True)
    return status, secs, out, first


def step_summary(flaky: list[tuple[str, str]], failed: list[str], ran: int, wall: float, jobs: int) -> None:
    """The job summary on GitHub ($GITHUB_STEP_SUMMARY): flaky scripts with
    the first try's tail, so they show on the run's page, not only in the log."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = [f"### bot-service scripts: {ran} ran, {len(failed)} failed, {len(flaky)} flaky "
             f"({wall:.0f}s wall, {jobs} at a time)", ""]
    if failed:
        lines += ["**Failed:** " + ", ".join(f"`{n}`" for n in failed), ""]
    if flaky:
        lines += ["**Flaky** (failed, then passed on the retry -- fix it, don't rerun until green):", ""]
        for name, first in flaky:
            tail = "\n".join(first.rstrip().splitlines()[-30:])
            lines += [f"<details><summary><code>{name}</code>: {RETRY_ONCE.get(name, '')}</summary>", "",
                      "```", tail, "```", "", "</details>", ""]
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as exc:
        print(f"(could not write the job summary: {exc})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="only these scripts (default: all test_*.py and check_*.py)")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per script (default 600)")
    parser.add_argument("--jobs", type=int, default=1, help="scripts run side by side (default 1; CI uses 4)")
    parser.add_argument("--allow-network", action="store_true", help="do not point outside traffic at a dead proxy")
    parser.add_argument("--log-dir", type=Path, help="also write each script's output to <dir>/<name>.log")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be 1 or more")
    # A test's output can hold any character; a Windows console's code page
    # can't print them all, and the runner must not die reporting a failure.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    skips = read_skips()
    if args.names:
        names = [n.removesuffix(".py") for n in args.names]
        missing = [n for n in names if not (SCRIPTS / f"{n}.py").exists()]
        if missing:
            sys.exit(f"no such script: {', '.join(missing)}")
    else:
        names = sorted(p.stem for p in SCRIPTS.glob("test_*.py")) + sorted(p.stem for p in SCRIPTS.glob("check_*.py"))

    env = test_env(offline=not args.allow_network)
    github = os.environ.get("GITHUB_ACTIONS") == "true"
    if args.log_dir:
        args.log_dir.mkdir(parents=True, exist_ok=True)
    scratch_root = Path(tempfile.mkdtemp(prefix="carlink-ci-"))

    results: dict[str, tuple[str, float]] = {}  # name -> (status, seconds)
    flaky: list[tuple[str, str]] = []
    print_lock = threading.Lock()

    def report(name: str, status: str, secs: float, out: str, first: str) -> None:
        with print_lock:
            results[name] = (status, secs)
            if args.log_dir:
                (args.log_dir / f"{name}.log").write_text(out, encoding="utf-8")
            print(f"{status.upper():5} {name}  {secs:.1f}s", flush=True)
            if status == "flaky":
                flaky.append((name, first))
                print(f"      ({RETRY_ONCE[name]}: failed, then passed on the retry)", flush=True)
                if github:
                    print(f"::warning title={name} is flaky::scripts/{name}.py failed, then passed on its retry "
                          "(see the job summary)")
            if status == "FAIL":
                if github:
                    print(f"::group::{name} output")
                print(out if github else out[-6000:], flush=True)
                if github:
                    print("::endgroup::")
                    print(f"::error title={name} failed::scripts/{name}.py failed (output above)")

    todo = []
    for name in names:
        if name in skips:
            print(f"SKIP  {name}  ({skips[name]})", flush=True)
            results[name] = ("skip", 0.0)
        else:
            todo.append(name)
    if args.jobs > 1:
        todo.sort(key=lambda n: START_FIRST.index(n) if n in START_FIRST else len(START_FIRST))

    started = time.monotonic()
    if args.jobs == 1:
        for name in todo:
            report(name, *run_script(name, env, args.timeout, scratch_root))
    else:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = {name: pool.submit(run_script, name, env, args.timeout, scratch_root) for name in todo}
            for name, future in futures.items():
                future.add_done_callback(lambda f, n=name: report(n, *f.result()))
    wall = time.monotonic() - started
    if not any(status == "FAIL" for status, _ in results.values()):
        shutil.rmtree(scratch_root, ignore_errors=True)

    failed = [n for n in names if results.get(n, ("FAIL",))[0] == "FAIL"]
    ran = [n for n in names if results.get(n, ("",))[0] != "skip"]
    busy = sum(s for _, s in results.values())
    print()
    print(f"{len(ran)} ran, {len(ran) - len(failed)} passed ({len(flaky)} on retry), "
          f"{len(failed)} failed, {len(names) - len(ran)} skipped; {wall:.0f}s wall, "
          f"{busy:.0f}s of scripts, {args.jobs} at a time")
    slowest = sorted(((s, n) for n, (st, s) in results.items() if st != "skip"), reverse=True)[:5]
    print("slowest: " + ", ".join(f"{n} {s:.0f}s" for s, n in slowest))
    if flaky:
        print("FLAKY (passed on retry): " + ", ".join(n for n, _ in flaky))
    if failed:
        print("FAILED: " + ", ".join(failed))
    step_summary(flaky, failed, len(ran), wall, args.jobs)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
