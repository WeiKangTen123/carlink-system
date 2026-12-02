"""Stored answers ("goldens") for the checks that proved "everything at the
defaults, byte for byte as master <commit>'s" by running their scenarios a
second time on a git archive of that commit (C4 / E1 of the 2026-11-26
system check: that second run was about 3.5 of CI's 12 minutes, and needed
the full git history).

Now the old commit's output is hashed once and stored in the test (its
GOLDEN dict); each run hashes this tree's output and compares. The same
proof -- every request, the stored data, the run log -- without the second
run. When a change is meant to alter what those scenarios send or store,
print the new hashes with the test's --golden and paste them in, saying why
in the pull request.

    from goldens import digest, probe, mismatch, print_golden

Not a test itself (run_ci_tests.py runs test_*.py and check_*.py only).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def canonical(obj) -> str:
    """obj as one canonical JSON text (keys sorted, lists in order: what
    `==` on the parsed JSON compared). A checkout with CRLF line ends (git's
    core.autocrlf on Windows) reads as LF, so a hash taken there holds on
    Linux CI."""
    text = json.dumps(obj, sort_keys=True, ensure_ascii=True, default=str, separators=(",", ":"))
    return text.replace("\\r\\n", "\\n")


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("ascii")).hexdigest()


def probe(script: Path, root: Path, env: dict, timeout: int = 1800) -> tuple[dict | None, str]:
    """Runs `script --probe OUT` from `root` in a fresh process (its own
    scratch database, as the old two-tree runs did). (the parsed output,
    where it was saved), or (None, the tail of the process's output)."""
    out = Path(tempfile.mkdtemp(prefix=f"{script.stem}-probe-")) / "here.json"
    proc = subprocess.run([sys.executable, str(script), "--probe", str(out)], capture_output=True, text=True,
                          encoding="utf-8", cwd=str(root), env=env, timeout=timeout)
    if proc.returncode != 0 or not out.exists():
        return None, (proc.stdout + proc.stderr)[-1500:]
    return json.loads(out.read_text(encoding="utf-8")), str(out)


def mismatch(name: str, got: dict, golden: dict, saved: str, script: str) -> str:
    """The failure's detail: both hashes, and where this tree's output is."""
    return (f"sha256 {digest(got.get(name))[:16]}... vs stored {str(golden.get(name))[:16]}...; this tree's output: "
            f"{saved} (key {name!r}). Compare it with the same probe on the old commit (python scripts/{script} "
            f"--probe OUT.json, C10_TEST_ROOT=<that tree>); if the change is meant, python scripts/{script} --golden")


def print_golden(script: Path, root: Path, env: dict, names) -> int:
    """For --golden: the probe's hashes, ready to paste in as GOLDEN."""
    out, where = probe(script, root, env)
    if out is None:
        print(where)
        return 1
    print("GOLDEN = {")
    for name in names:
        print(f'    "{name}": "{digest(out[name])}",')
    print("}")
    print(f"# from {where}", file=sys.stderr)
    return 0
