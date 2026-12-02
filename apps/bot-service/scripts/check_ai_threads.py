"""Every thread the app starts is named, and its name is in one of
scripts/waiting.py's lists: AI_THREAD_PREFIXES (AI work, which ai_idle()
waits for) or NOT_AI_PREFIXES (threads that live on). A new thread with a
name in neither, or with no name, would be invisible to ai_idle() -- a test
would then count a fake's calls while that thread still makes them (review
L6 of the ci-speed branch, 2 Dec 2026). Offline, reads the source only.

    python scripts/check_ai_threads.py
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # apps/bot-service
sys.path.insert(0, str(ROOT / "scripts"))

import waiting  # noqa: E402

# Unnamed threads allowed, by file: none does AI work.
UNNAMED_OK = {
    "app/main.py": "the bot process's api server (start_api_server)",
}
MAKERS = {"Thread", "ThreadPoolExecutor"}


def literal_prefix(node: ast.expr) -> str | None:
    """A name's fixed start: the string itself, or an f-string's text before
    its first {...}; None when nothing is fixed."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        text = ""
        for part in node.values:
            if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                break
            text += part.value
        return text or None
    return None


def threads() -> list[tuple[str, int, str | None, bool]]:
    """(file, line, the name's fixed start or None, named at all) for every
    Thread / ThreadPoolExecutor the app makes."""
    found = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), rel)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called not in MAKERS:
                continue
            kw = next((k for k in node.keywords if k.arg in ("name", "thread_name_prefix")), None)
            found.append((rel, node.lineno, literal_prefix(kw.value) if kw else None, kw is not None))
    return found


def main() -> int:
    bad, seen = [], []
    for rel, line, prefix, named in threads():
        where = f"{rel}:{line}"
        if not named:
            if rel in UNNAMED_OK:
                seen.append(f"{where}  (unnamed: {UNNAMED_OK[rel]})")
            else:
                bad.append(f"{where}: an unnamed thread (give it a name= / thread_name_prefix= in waiting.py's lists)")
            continue
        if prefix is None:
            bad.append(f"{where}: its name has no fixed start, so ai_idle() can't tell what it is")
            continue
        if prefix.startswith(waiting.NOT_AI_PREFIXES):
            seen.append(f"{where}  {prefix!r}: lives on (NOT_AI_PREFIXES)")
        elif prefix.startswith(waiting.AI_THREAD_PREFIXES):
            seen.append(f"{where}  {prefix!r}: AI work (AI_THREAD_PREFIXES, ai_idle waits for it)")
        else:
            bad.append(f"{where}: {prefix!r} is in neither of waiting.py's lists (AI work, or a thread that lives on?)")
    for text in seen:
        print(f"    ok   {text}")
    for text in bad:
        print(f"    FAIL {text}")
    ok = not bad and len(seen) >= 10
    print(f"\n{len(seen)} threads classed, {len(bad)} not" + ("" if len(seen) >= 10 else " (fewer than 10 found?)"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
