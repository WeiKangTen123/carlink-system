#!/usr/bin/env python3
"""Lint ratchet: today's findings may stay, a change may not add one.

    python tools/lint/ratchet.py ruff              # the Python code (needs ruff: tools/lint/requirements.txt)
    python tools/lint/ratchet.py eslint            # the dashboard (needs npm ci in apps/dashboard)
    python tools/lint/ratchet.py ruff --update     # re-make the baseline from today's findings

Each linter's findings are counted per file and rule and compared with its
baseline here (ruff-baseline.txt, eslint-baseline.txt):

- a file and rule with more findings than its baseline line (a file or rule
  not in the baseline has none) fails, listing that rule's findings in that
  file;
- fewer passes, with a note to lower the baseline (--update) so the fixed
  ones can't come back;
- an ESLint *error* always fails: the baseline holds warnings only (the
  config, apps/dashboard/eslint.config.mjs, turned today's rule hits into
  warnings).

Counts per file and rule, not line numbers, so moving code around doesn't
trip it. This is the same idea as the ESLint config's own note ("new code
should not add to them"), enforced. No big-bang fix: fix a file's findings
when you work in it, then run --update and commit the smaller baseline.

ruff checks the git-tracked .py files with the repo's ruff.toml (its rule
set is named there, not left to ruff's defaults). ESLint checks what
`npm run lint` checks. Standard library only: CI's dashboard job runs it on
the runner's own python3.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DASHBOARD = REPO / "apps" / "dashboard"

# How to keep a finding on purpose, per tool (said when the ratchet fails).
SILENCE = {
    "ruff": "`# noqa: <rule>` on the line, with the reason",
    "eslint": "`// eslint-disable-next-line <rule> -- <reason>`",
}

Key = tuple[str, str]  # (repo-relative path, rule)


class Finding:
    def __init__(self, path: str, rule: str, line: int, col: int, message: str, error: bool = False):
        self.path, self.rule, self.line, self.col, self.message, self.error = path, rule, line, col, message, error

    def where(self) -> str:
        return f"{self.path}:{self.line}:{self.col}"


def rel(path: str) -> str:
    """A linter's file name as a repo-relative POSIX path."""
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    try:
        return p.resolve().relative_to(REPO).as_posix()
    except ValueError:
        return p.as_posix()


# ------------------------------------------------------------ the linters


def parse_ruff(report: list[dict]) -> list[Finding]:
    """ruff check --output-format json. A syntax error has no code."""
    return [Finding(rel(d["filename"]), d.get("code") or "syntax-error", (d.get("location") or {}).get("row") or 0,
                    (d.get("location") or {}).get("column") or 0, d.get("message") or "")
            for d in report]


def parse_eslint(report: list[dict]) -> list[Finding]:
    """eslint --format json: severity 1 is a warning, 2 an error. A message
    with no ruleId is a file that doesn't parse (fatal) or an
    eslint-disable comment that no longer silences anything."""
    out = []
    for f in report:
        for m in f.get("messages") or []:
            fatal = bool(m.get("fatal"))
            rule = m.get("ruleId") or ("parse-error" if fatal else "unused-disable-directive")
            out.append(Finding(rel(f["filePath"]), rule, m.get("line") or 0, m.get("column") or 0,
                               m.get("message") or "", error=m.get("severity") == 2 or fatal))
    return out


def run_ruff() -> list[Finding]:
    files = subprocess.run(["git", "ls-files", "-z", "--", "*.py"], cwd=REPO, check=True,
                           capture_output=True).stdout.decode("utf-8").split("\0")
    files = [f for f in files if f]
    findings: list[Finding] = []
    # In batches: Windows caps a command line at 32k characters.
    for i in range(0, len(files), 100):
        r = subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format", "json",
                            "--exit-zero", *files[i:i + 100]], cwd=REPO, capture_output=True, text=True,
                           encoding="utf-8")
        if r.returncode != 0:
            raise SystemExit(f"ruff failed to run (exit {r.returncode}):\n{r.stderr.strip()}\n"
                             "Install it from the lock: python -m pip install --require-hashes -r tools/lint/requirements.txt")
        findings += parse_ruff(json.loads(r.stdout or "[]"))
    return findings


def run_eslint() -> list[Finding]:
    eslint = DASHBOARD / "node_modules" / "eslint" / "bin" / "eslint.js"
    if not eslint.exists():
        raise SystemExit(f"ESLint is not installed ({rel(str(eslint))}): run npm ci in apps/dashboard first")
    r = subprocess.run(["node", str(eslint), "--format", "json"], cwd=DASHBOARD, capture_output=True, text=True,
                       encoding="utf-8")
    # 0: no errors, 1: errors (judged below), 2: ESLint itself failed.
    if r.returncode not in (0, 1):
        raise SystemExit(f"ESLint failed to run (exit {r.returncode}):\n{r.stderr.strip()}")
    return parse_eslint(json.loads(r.stdout or "[]"))


RUNNERS = {"ruff": run_ruff, "eslint": run_eslint}


# ------------------------------------------------------------ the baseline


def baseline_path(tool: str) -> Path:
    return HERE / f"{tool}-baseline.txt"


def counts(findings: list[Finding]) -> Counter:
    return Counter((f.path, f.rule) for f in findings if not f.error)


def read_baseline(path: Path) -> Counter:
    """Lines of `<count> <rule> <path>`; # comments and blanks skipped."""
    base: Counter = Counter()
    if not path.exists():
        return base
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=2)
        if len(parts) != 3 or not parts[0].isdigit():
            raise SystemExit(f"{rel(str(path))} line {n}: expected `<count> <rule> <path>`, got {line!r}")
        base[(parts[2], parts[1])] += int(parts[0])
    return base


def format_baseline(tool: str, now: Counter) -> str:
    head = [
        f"# {tool} findings allowed to stay (tools/lint/ratchet.py): one line per file and rule,",
        "# `<count> <rule> <path>`. A change may lower a count, never raise one or add a line.",
        f"# Re-made by: python tools/lint/ratchet.py {tool} --update",
    ]
    rows = [f"{c} {rule} {path}" for (path, rule), c in sorted(now.items()) if c > 0]
    return "\n".join(head + rows) + "\n"


def compare(now: Counter, base: Counter) -> tuple[list[tuple[Key, int, int]], list[tuple[Key, int, int]]]:
    """(over, under): each (key, count now, count allowed), sorted."""
    over = sorted((k, now[k], base.get(k, 0)) for k in now if now[k] > base.get(k, 0))
    under = sorted((k, now.get(k, 0), base[k]) for k in base if now.get(k, 0) < base[k])
    return over, under


# ------------------------------------------------------------ main


def annotate(kind: str, f: Finding, text: str) -> None:
    """A GitHub Actions annotation on the line, when run there."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{kind} file={f.path},line={f.line},col={f.col}::{text}")


def check(tool: str, findings: list[Finding], base: Counter) -> int:
    now = counts(findings)
    errors = [f for f in findings if f.error]
    over, under = compare(now, base)
    print(f"{tool} ratchet: {sum(now.values())} finding(s) in {len({p for p, _ in now})} file(s); "
          f"the baseline allows {sum(base.values())} ({rel(str(baseline_path(tool)))})")
    failed = False
    if errors:
        failed = True
        print(f"\nFAIL: {len(errors)} ESLint error(s) -- errors are never allowed:")
        for f in errors:
            print(f"  {f.where()}  {f.rule}  {f.message}")
            annotate("error", f, f"{f.rule}: {f.message}")
    if over:
        failed = True
        extra = sum(n - a for _, n, a in over)
        print(f"\nFAIL: {extra} more finding(s) than the baseline allows:")
        for (path, rule), n, allowed in over:
            print(f"  {path}  {rule}: {n} now, {allowed} allowed")
            for f in findings:
                if (f.path, f.rule) == (path, rule) and not f.error:
                    print(f"      {f.where()}  {f.message}")
                    annotate("error", f, f"{rule} ({n} now, {allowed} allowed by tools/lint/{tool}-baseline.txt): {f.message}")
        print(f"\nFix them in the code. Only when a finding is meant, keep it with {SILENCE[tool]}.")
    if under:
        fixed = sum(a - n for _, n, a in under)
        note = (f"{fixed} fewer finding(s) than the baseline (fixed, or the file is gone): lower it so they "
                f"can't come back -- python tools/lint/ratchet.py {tool} --update, and commit the baseline")
        print(f"\nnote: {note}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::notice::{tool} ratchet: {note}")
    if not failed:
        print(f"\nPASS: no new {tool} findings")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tool", choices=sorted(RUNNERS))
    ap.add_argument("--update", action="store_true", help="re-make the baseline from today's findings")
    args = ap.parse_args(argv)
    findings = RUNNERS[args.tool]()
    path = baseline_path(args.tool)
    if args.update:
        now = counts(findings)
        path.write_text(format_baseline(args.tool, now), encoding="utf-8", newline="\n")
        print(f"wrote {rel(str(path))}: {sum(now.values())} finding(s), {len(now)} line(s)")
        errors = [f for f in findings if f.error]
        if errors:
            print(f"note: {len(errors)} ESLint error(s) are not baselined; they still fail the check")
        return 0
    return check(args.tool, findings, read_baseline(path))


if __name__ == "__main__":
    raise SystemExit(main())
