#!/usr/bin/env python3
"""guard.sh (the CI guard against private files), on throwaway git repos.

    python .github/scripts/test_guard.py

Each case commits a base, then adds files in a second commit, and runs the
guard on base..head as CI does: what it must block (the path rules it had
before, and since S-L8 a new picture, spreadsheet or PDF outside its
allow-list, whatever the case of the extension), what it must let through
(.env.example, code, the allow-listed places), that only ADDED files are
judged (a changed one isn't; a rename counts as an add), and that every
picture, spreadsheet and PDF tracked in this repo today is either allowed
or already blocked by a path rule (--all). Standard library and git only;
the files are a few made-up bytes, never a real photo or report.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
GUARD = REPO / ".github" / "scripts" / "guard.sh"
PASSED = [0]
FAILURES: list[str] = []
MEDIA_REASON = "picture, spreadsheet or PDF"


def find_bash() -> str:
    """Git's bash on Windows (not WSL's), else the one on PATH (as infra/tests/test_deploy.py)."""
    override = os.environ.get("CARLINK_TEST_BASH")
    if override:
        return override
    if sys.platform == "win32":
        for candidate in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(candidate).exists():
                return candidate
    return shutil.which("bash") or "bash"


BASH = find_bash()


def check(cond: bool, label: str, why: object = "") -> None:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))


def git_env(home: Path) -> dict[str, str]:
    """git with none of this machine's own settings (hooks, signing, line
    endings): the throwaway repos behave the same on every machine."""
    env = dict(os.environ)
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(home / "gitconfig"), "HOME": str(home),
                "GIT_AUTHOR_NAME": "guard test", "GIT_AUTHOR_EMAIL": "guard-test@example.invalid",
                "GIT_COMMITTER_NAME": "guard test", "GIT_COMMITTER_EMAIL": "guard-test@example.invalid"})
    return env


class Repo:
    def __init__(self, root: Path, env: dict[str, str]):
        self.root, self.env = root, env
        root.mkdir(parents=True)
        self.git("init", "-q")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def write(self, *paths: str, data: bytes = b"made-up test bytes\n") -> None:
        for rel in paths:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def guard(self, *args: str) -> tuple[int, str]:
        r = subprocess.run([BASH, str(GUARD), *args], cwd=self.root, env=self.env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr


def blocked_paths(out: str) -> dict[str, str]:
    """{path: the guard's reason} from its ::error lines."""
    return {m.group(1): m.group(2) for m in re.finditer(r"^::error file=(.+?)::blocked (.+?): ", out, re.M)}


# What a change may add, and what it may not.
BLOCKED_BY_PATH = [
    ".env", "infra/hmac.env", "infra/key-service.json", "example_case/notes.txt", "data/app.db",
    "apps/bot-service/scripts/out/run.json", "bench-trial/notes.txt", "certs/server.pem", "scraper_test/x.py",
    # A path rule wins over the media allow-list: a case folder stays blocked.
    "example_case/photo.jpg",
]
BLOCKED_BY_TYPE = [
    "apps/bot-service/photo.jpg", "IMG_0001.JPG", "uploads/IMG_0002.jpeg", "docs/claim report.pdf",
    "Report.PDF", "surveyor.xls", "Annex A.xlsx", "parts.csv", "phone.HEIC", "phone2.heif", "pic.webp",
    "anim.gif", "shot.png", "scan.tif", "scan2.TIFF", "old.bmp", "macro.xlsm",
    # Not Resource/ as a whole, nor the dashboard's public folder outside assets/.
    "Resource/another sample.pdf", "Resource/WhatsApp Image 2026-12-01 at 9.00.00 AM.jpeg",
    "apps/dashboard/public/photo.png",
    # Fresh-eyes review M1: no folder-wide pass for fixtures or a deeper assets folder.
    "apps/bot-service/scripts/fixtures/customer.jpg", "tools/parts_mcp/tests/fixtures/real.png",
    "apps/dashboard/public/assets/samples/real_case.jpg", "apps/dashboard/public/assets/vehicles/sub/real.jpg",
    # Review L1: other picture, video, document and archive types.
    "phone.jfif", "cam.jpe", "pic.avif", "raw.DNG", "clip.mp4", "clip.MOV", "letter.docx", "case.zip", "sheet.ods",
]
ALLOWED = [
    ".env.example", "apps/dashboard/.env.example", "apps/bot-service/app/x.py", "docs/notes.md",
    "apps/dashboard/public/assets/vehicles/sedan_texture.png",
    "Resource/1A6D70C1.pdf", "docs/Car Incident Report Template.pdf",
    "Resource/WhatsApp Image 2026-07-26 at 4.09.36\u202fPM.jpeg",
    "docs/Carlink Incident Reporting Dashboard \u2014 Product Spec.pdf",
]


def additions(tmp: Path) -> None:
    print("  a change that adds files")
    repo = Repo(tmp / "adds", git_env(tmp))
    repo.write("README.md")
    base = repo.commit("base")
    repo.write(*BLOCKED_BY_PATH, *BLOCKED_BY_TYPE, *ALLOWED)
    head = repo.commit("adds")
    code, out = repo.guard(base, head)
    got = blocked_paths(out)
    check(code == 1, "the guard fails the change (exit 1)", f"exit {code}\n{out}")
    for rel in BLOCKED_BY_PATH:
        check(rel in got and got[rel].startswith("path (pattern "), f"blocked by its path, as before: {rel}",
              got.get(rel, "not blocked"))
    for rel in BLOCKED_BY_TYPE:
        check(rel in got and MEDIA_REASON in got[rel], f"blocked as a new picture, spreadsheet or PDF: {rel}",
              got.get(rel, "not blocked"))
    for rel in ALLOWED:
        check(rel not in got, f"let through: {rel}", got.get(rel))
    total = len(BLOCKED_BY_PATH) + len(BLOCKED_BY_TYPE)
    check(f", {total} blocked" in out and len(got) == total, f"exactly those {total} blocked, named in the summary",
          out.splitlines()[-4:])
    check("MEDIA_ALLOWED" in out, "the message says where a made-up file a test must have goes")


def only_allowed(tmp: Path) -> None:
    print("  a change that adds only allowed files")
    repo = Repo(tmp / "allowed", git_env(tmp))
    repo.write("README.md")
    base = repo.commit("base")
    repo.write(*ALLOWED)
    head = repo.commit("adds")
    code, out = repo.guard(base, head)
    check(code == 0 and not blocked_paths(out), "passes (exit 0), nothing blocked", out)


def only_added_judged(tmp: Path) -> None:
    print("  only what a change adds is judged")
    repo = Repo(tmp / "changes", git_env(tmp))
    repo.write("photos/old.jpg", "Resource/1A6D70C1.pdf")
    base = repo.commit("base (from before the guard: tracked already)")
    repo.write("photos/old.jpg", data=b"changed made-up bytes\n")
    head = repo.commit("a change to a tracked picture")
    code, out = repo.guard(base, head)
    check(code == 0, "a change to a picture already tracked passes", out)
    repo.git("mv", "Resource/1A6D70C1.pdf", "Resource/renamed.pdf")
    renamed = repo.commit("a rename out of the allow-list")
    code, out = repo.guard(head, renamed)
    check(code == 1 and "Resource/renamed.pdf" in blocked_paths(out),
          "a rename to a path outside the allow-list counts as an add: blocked", out)


def tracked_today(_tmp: Path) -> None:
    print("  this repo's tracked files (--all)")
    r = subprocess.run([BASH, str(GUARD), "--all"], cwd=REPO, capture_output=True, text=True)
    out = r.stdout + r.stderr
    by_type = [p for p, why in blocked_paths(out).items() if MEDIA_REASON in why]
    check(not by_type, "every picture, spreadsheet and PDF tracked today is allowed or already blocked by its path",
          by_type)
    listed = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, check=True).stdout
    media = [p for p in listed.decode("utf-8").split("\0")
             if re.search(r"\.(jpe?g|png|heic|heif|webp|gif|tiff?|bmp|xlsx?|xlsm|csv|pdf)$", p, re.I)]
    check(len(media) >= 4, f"(the repo has pictures and PDFs to check: {len(media)})", media)


def main() -> int:
    print(f"guard.sh with {BASH}")
    tmp = Path(tempfile.mkdtemp(prefix="guard-test-"))
    try:
        (tmp / "gitconfig").write_text("", encoding="utf-8")
        for fn in (additions, only_allowed, only_added_judged, tracked_today):
            try:
                fn(tmp)
            except Exception as exc:  # a broken case is a failure, and the others still run
                check(False, f"{fn.__name__} raised {type(exc).__name__}", exc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\ntest_guard: {PASSED[0]} passed, {len(FAILURES)} failed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
