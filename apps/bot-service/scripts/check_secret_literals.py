"""Fails when any git-tracked file holds text shaped like a Google API key
("AIza" + 35 characters) or a Telegram bot token (8-10 digits, ":", 35
characters), real or made up (system check S-L1).

This repo is public. A real key or token there is a leak; a made-up one in
a test still looks real to every secret scanner, and each became an open
GitHub alert to triage. Tests build theirs at run time instead
(scripts/fake_secrets.py), so nothing key-shaped is ever written out whole.

    python scripts/check_secret_literals.py

Prints each hit as path:line and the kind only, never the text itself (a
real key must not reach the CI log either). First it checks itself on a
throwaway git repository: a planted key and token are found, split ones
are not. Run by scripts/run_ci_tests.py with the rest of the suite.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

# The shapes GitHub's secret scanning looks for (google_api_key,
# telegram_bot_token), on bytes so no file has to be text.
PATTERNS = (
    ("a Google API key", re.compile(rb"AIza[0-9A-Za-z_-]{35}")),
    ("a Telegram bot token", re.compile(rb"\d{8,10}:[A-Za-z0-9_-]{35}")),
)


def tracked_files(repo: Path) -> list[str]:
    """Every file git tracks in repo, as paths relative to it."""
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def hits(repo: Path) -> list[str]:
    """'path:line: kind' for each key- or token-shaped text in a tracked file."""
    found = []
    for rel in tracked_files(repo):
        path = repo / rel
        if not path.is_file():
            continue  # deleted in the working tree, or a submodule
        data = path.read_bytes()
        for kind, pattern in PATTERNS:
            for match in pattern.finditer(data):
                line = data.count(b"\n", 0, match.start()) + 1
                found.append(f"{rel}:{line}: {kind}")
    return found


def self_check() -> None:
    """The scan finds a planted key and token in a throwaway repository,
    and not the same values split the way scripts/fake_secrets.py builds
    them: a check that could find nothing would pass for the wrong reason."""
    key = "AI" + "za" + "Sy" + "0" * 33
    token = "123456789" + ":" + "x" * 35
    with tempfile.TemporaryDirectory(prefix="secret-literals-", ignore_cleanup_errors=True) as tmp:
        repo = Path(tmp)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "planted.py").write_text(f'KEY = "{key}"\n\nTOKEN = "{token}"\n', encoding="utf-8")
        (repo / "split.py").write_text('KEY = "AI" + "za" + "Sy' + "0" * 33 + '"\n'
                                       'TOKEN = "123456789" + ":" + "' + "x" * 35 + '"\n', encoding="utf-8")
        (repo / "untracked.py").write_text(f'KEY = "{key}"\n', encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "planted.py", "split.py"], check=True)
        got = hits(repo)
    want = ["planted.py:1: a Google API key", "planted.py:3: a Telegram bot token"]
    if got != want:
        sys.exit(f"check_secret_literals: the self-check found {got}, expected {want}")
    print("ok   self-check: a planted key and token are found (by line), split ones and untracked files are not")


def main() -> int:
    self_check()
    found = hits(REPO)
    for hit in found:
        print(f"FAIL {hit}")
    if found:
        print(f"\n{len(found)} key- or token-shaped text(s) in tracked files. If it is a real secret: revoke it, "
              "then remove it. If it is a made-up one for a test: build it at run time "
              "(scripts/fake_secrets.py) so no scanner takes it for a real one.")
        return 1
    print(f"ok   {len(tracked_files(REPO))} tracked files: no key- or token-shaped text")
    return 0


if __name__ == "__main__":
    sys.exit(main())
