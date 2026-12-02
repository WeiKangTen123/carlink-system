"""Stored answers ("goldens") for the checks that prove "everything at the
defaults, byte for byte as <commit>'s" (C4 / E1 of the 2026-11-26 system
check). Until 2 Dec 2026 each CI run ran those scenarios a second time on a
git archive of the pinned commit -- about 3.5 of CI's 12 minutes.

Now the pinned commit's output is hashed and stored in the test (its GOLDEN
dict); each run hashes this tree's output and compares. The same proof --
every request, the stored data, the run log -- without the second run on a
pass. On a mismatch the old way runs once, to say where: the first field
that differs from the pinned commit (mismatch). The git history is needed
then (CI checks out all of it).

The stored hashes are only ever printed by a test's --golden, which runs
the scenarios on this tree AND on a git archive of the pinned commit, and
prints hashes only when the two agree (print_golden). So a change to the
shared test setup (the fake case, the fake Gemini) is re-baselined with the
same proof as before; a change in what the app does at the defaults is
refused there, with its first difference. When that change is meant, pin
the test to a merged commit that has it (its MASTER / BASE_REF), as before.

    from goldens import digest, probe, mismatch, print_golden

Not a test itself (run_ci_tests.py runs test_*.py and check_*.py only).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import types
from pathlib import Path
from typing import Callable

BOT_SERVICE = Path(__file__).resolve().parent.parent  # apps/bot-service
REPO = BOT_SERVICE.parent.parent

EnvFor = Callable[[Path], dict]  # a bot-service tree -> the probe's environment on it


def canonical(obj) -> str:
    """obj as one canonical JSON text (keys sorted, lists in order: what
    `==` on the parsed JSON compared). A checkout with CRLF line ends (git's
    core.autocrlf on Windows) reads as LF, so a hash taken there holds on
    Linux CI."""
    text = json.dumps(obj, sort_keys=True, ensure_ascii=True, default=str, separators=(",", ":"))
    return text.replace("\\r\\n", "\\n")


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("ascii")).hexdigest()


def first_diff(a, b, path="$") -> str:
    """Where a (this tree) and b (the pinned commit) first differ."""
    if type(a) is not type(b):
        return f"{path}: {type(a).__name__} here vs {type(b).__name__} there"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b), key=str):
            if k not in a or k not in b:
                return f"{path}.{k}: only {'here' if k in a else 'there'}"
            if canonical(a[k]) != canonical(b[k]):
                return first_diff(a[k], b[k], f"{path}.{k}")
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} entries here vs {len(b)} there"
        for i, (x, y) in enumerate(zip(a, b)):
            if canonical(x) != canonical(y):
                return first_diff(x, y, f"{path}[{i}]")
    return f"{path}: {json.dumps(a, default=str)[:300]} here vs {json.dumps(b, default=str)[:300]} there"


def probe(script: Path, root: Path, env: dict, timeout: int = 1800) -> tuple[dict | None, str]:
    """Runs `script --probe OUT` from `root` in a fresh process (its own
    scratch database). (the parsed output, where it was saved), or (None,
    the tail of the process's output)."""
    out = Path(tempfile.mkdtemp(prefix=f"{script.stem}-probe-")) / "out.json"
    proc = subprocess.run([sys.executable, str(script), "--probe", str(out)], capture_output=True, text=True,
                          encoding="utf-8", cwd=str(root), env=env, timeout=timeout)
    if proc.returncode != 0 or not out.exists():
        return None, (proc.stdout + proc.stderr)[-1500:]
    return json.loads(out.read_text(encoding="utf-8")), str(out)


_TREES: dict[str, Path | str] = {}
_OLD_PROBES: dict[tuple[str, str], tuple[dict | None, str]] = {}


def old_tree(commit: str) -> Path | str:
    """apps/bot-service at `commit`, from a git archive (made once per
    process), or why it could not be made (a shallow clone, say)."""
    if commit not in _TREES:
        work = Path(tempfile.mkdtemp(prefix=f"golden-{commit}-"))
        tar = work / "tree.tar"
        made = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", "-o", str(tar), commit,
                               "apps/bot-service"], capture_output=True, text=True)
        if made.returncode != 0:
            _TREES[commit] = f"git archive {commit} failed (is the history there?): {made.stderr.strip()[-300:]}"
        else:
            with tarfile.open(tar) as archive:
                archive.extractall(work / "tree", filter="data")
            _TREES[commit] = work / "tree" / "apps" / "bot-service"
    return _TREES[commit]


def probe_commit(script: Path, commit: str, env_for: EnvFor) -> tuple[dict | None, str]:
    """This tree's `script --probe`, run on `commit`'s app (C10_TEST_ROOT
    through env_for), as the old two-tree checks did; once per process."""
    key = (script.name, commit)
    if key not in _OLD_PROBES:
        tree = old_tree(commit)
        _OLD_PROBES[key] = (None, tree) if isinstance(tree, str) else probe(script, tree, env_for(tree))
    return _OLD_PROBES[key]


class mismatch:
    """A failed hash check's detail, worked out only when printed (check()
    prints it on a failure alone): runs the scenarios on the pinned commit
    and names the first field that differs."""

    def __init__(self, name: str, here: dict, golden: dict, where: str, script: Path, commit: str,
                 env_for: EnvFor):
        self.args = (name, here, golden, where, script, commit, env_for)

    def __str__(self) -> str:
        name, here, golden, where, script, commit, env_for = self.args
        head = (f"sha256 {digest(here.get(name))[:16]}... vs stored {str(golden.get(name))[:16]}... "
                f"(this tree's output: {where})")
        old, detail = probe_commit(script, commit, env_for)
        if old is None:
            return f"{head}; could not run {commit} to show where: {detail}"
        if digest(old.get(name)) == digest(here.get(name)):
            return (f"{head}; this tree gives what {commit} gives, so the stored hash is stale (the shared test setup "
                    f"changed?): python scripts/{script.name} --golden checks both trees and prints new ones")
        return f"{head}; first difference from {commit}: {first_diff(here.get(name), old.get(name))}"


def print_golden(script: Path, commit: str, env_for: EnvFor, names) -> int:
    """For --golden: the scenarios on this tree and on `commit`; their hashes
    only if the two agree on every one (then they may be pasted in as
    GOLDEN), else each first difference and no hashes."""
    here, where = probe(script, BOT_SERVICE, env_for(BOT_SERVICE))
    old, old_where = probe_commit(script, commit, env_for)
    if here is None or old is None:
        print(f"could not run the scenarios {'here' if here is None else 'on ' + commit}:\n"
              f"{where if here is None else old_where}")
        return 1
    differ = [name for name in names if digest(here[name]) != digest(old[name])]
    if differ:
        print(f"NO HASHES PRINTED: this tree's scenarios differ from {commit}'s, so the stored ones must not move.")
        for name in differ:
            print(f"  {name}: {first_diff(here[name], old[name])}")
        print("If the app is meant to change at the defaults, pin the test to a merged commit that has the change "
              "(its MASTER / BASE_REF) and run --golden again.")
        return 1
    print(f"# this tree and {commit} agree on every scenario: these may be pasted in as GOLDEN")
    print("GOLDEN = {")
    for name in names:
        print(f'    "{name}": "{digest(here[name])}",')
    print("}")
    print(f"# from {where} and {old_where}", file=sys.stderr)
    return 0


# --------------------------------------------------- the link sweeps (carmap)


def module_at(commit: str, path: str, name: str, like: types.ModuleType) -> types.ModuleType | str:
    """`path` (from the repo root) at `commit`, exec'd as its own module
    beside this tree's (its imports are this checkout's), or why not."""
    src = subprocess.run(["git", "-C", str(REPO), "show", f"{commit}:{path}"], capture_output=True, text=True,
                         encoding="utf-8")
    if src.returncode != 0:
        return f"git show {commit}:{path} failed (is the history there?): {src.stderr.strip()[-300:]}"
    module = types.ModuleType(name)
    module.__file__ = like.__file__
    sys.modules[name] = module  # dataclasses look their module up there
    exec(compile(src.stdout, f"{commit}:{path}", "exec"), module.__dict__)
    return module


def first_line_diff(here: list[str], there: list[str], what: str = "result") -> str:
    """The first of two sweeps' results (one JSON text each) that differs."""
    for i, (a, b) in enumerate(zip(here, there)):
        if a != b:
            return first_diff(json.loads(a), json.loads(b), f"{what}[{i}]")
    if len(here) != len(there):
        return f"{len(here)} {what}s here vs {len(there)} there"
    return "no difference"


class sweep_mismatch:
    """A failed sweep hash's detail, worked out only when printed: the sweep
    again through this tree and through the pinned commit's module, and the
    first result that differs. run(module_or_None, lines) runs the sweep;
    load() gives the pinned commit's module, or why not."""

    def __init__(self, key: str, got, stored, run: Callable, load: Callable):
        self.key, self.got, self.stored, self.run, self.load = key, got, stored, run, load

    def __str__(self) -> str:
        head = f"{self.got} vs stored {self.stored}"
        there = self.load()
        if isinstance(there, str):
            return f"{head}; could not run the pinned commit's code to show where: {there}"
        mine, theirs = {}, {}
        self.run(None, mine)
        self.run(there, theirs)
        if mine.get(self.key) == theirs.get(self.key):
            return f"{head}; this tree gives what the pinned commit gives, so the stored hash is stale (the sweep changed?)"
        return f"{head}; first difference: {first_line_diff(mine.get(self.key, []), theirs.get(self.key, []), self.key)}"


def print_sweep_golden(name: str, run: Callable, load: Callable) -> int:
    """For --golden on a sweep: through this tree and the pinned commit's
    module; the {key: [sha256, count]} to paste in as `name` only if the two
    agree, else the first difference and nothing to paste."""
    there = load()
    if isinstance(there, str):
        print(f"could not load the pinned commit's code: {there}")
        return 1
    mine_lines, theirs_lines = {}, {}
    mine, theirs = run(None, mine_lines), run(there, theirs_lines)
    if mine != theirs:
        print(f"NO HASHES PRINTED for {name}: this tree's sweep differs from the pinned commit's.")
        for key in mine:
            if mine[key] != theirs.get(key):
                print(f"  {key}: {first_line_diff(mine_lines.get(key, []), theirs_lines.get(key, []), key)}")
        print("If the change is meant, pin the test to a merged commit that has it (its MASTER) and run --golden again.")
        return 1
    print(f"# this tree and the pinned commit agree on the whole sweep: may be pasted in as {name}")
    print(f"{name} = {json.dumps(mine, indent=4)}")
    return 0
