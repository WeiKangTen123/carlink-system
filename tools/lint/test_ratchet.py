#!/usr/bin/env python3
"""The lint ratchet's rules (tools/lint/ratchet.py), on made-up findings:
no linter runs here.

    python tools/lint/test_ratchet.py
"""
import contextlib
import io
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ratchet  # noqa: E402

A, B = "apps/bot-service/app/a.py", "apps/bot-service/app/b.py"


def ok(label: str) -> None:
    print(f"    ok   {label}")


def run_check(tool, findings, base, github=False) -> tuple[int, str]:
    out = io.StringIO()
    old = os.environ.pop("GITHUB_ACTIONS", None)
    if github:
        os.environ["GITHUB_ACTIONS"] = "true"
    try:
        with contextlib.redirect_stdout(out):
            code = ratchet.check(tool, findings, base)
    finally:
        os.environ.pop("GITHUB_ACTIONS", None)
        if old is not None:
            os.environ["GITHUB_ACTIONS"] = old
    return code, out.getvalue()


def f(path, rule, line=1, error=False):
    return ratchet.Finding(path, rule, line, 1, f"{rule} here", error=error)


def main() -> int:
    print("baseline file")
    now = Counter({(A, "F401"): 2, (B, "E402"): 1, (A, "E741"): 0})
    text = ratchet.format_baseline("ruff", now)
    lines = [ln for ln in text.splitlines() if not ln.startswith("#")]
    # Sorted by path, then rule; a zero count is left out.
    assert lines == [f"2 F401 {A}", f"1 E402 {B}"], lines
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp, "x-baseline.txt")
        p.write_text(text, encoding="utf-8")
        assert ratchet.read_baseline(p) == Counter({(A, "F401"): 2, (B, "E402"): 1})
        p.write_text("# a comment\n\n3 react-hooks/refs apps/dashboard/app/inbox/[id]/page.tsx\n", encoding="utf-8")
        assert ratchet.read_baseline(p) == Counter({("apps/dashboard/app/inbox/[id]/page.tsx", "react-hooks/refs"): 3})
        p.write_text("F401 2 x.py\n", encoding="utf-8")
        try:
            ratchet.read_baseline(p)
            raise AssertionError("a malformed line must stop the run")
        except SystemExit as e:
            assert "line 1" in str(e), e
        assert ratchet.read_baseline(Path(tmp, "missing.txt")) == Counter()
    ok("the baseline is `<count> <rule> <path>` per line, sorted, zero counts left out; it reads back; a bad line stops the run")

    print("compare")
    base = Counter({(A, "F401"): 2, (B, "E402"): 1})
    assert ratchet.compare(Counter(base), base) == ([], [])
    over, under = ratchet.compare(Counter({(A, "F401"): 3, (B, "E402"): 1}), base)
    assert over == [((A, "F401"), 3, 2)] and under == [], over
    over, under = ratchet.compare(Counter({(A, "F401"): 2, (B, "E402"): 1, (B, "F841"): 1}), base)
    assert over == [((B, "F841"), 1, 0)] and under == [], over
    over, under = ratchet.compare(Counter({(A, "F401"): 1}), base)
    assert over == [] and under == [((A, "F401"), 1, 2), ((B, "E402"), 0, 1)], under
    # Fixing one and adding another elsewhere is still a new finding.
    over, under = ratchet.compare(Counter({(A, "F401"): 1, (B, "E402"): 1, (A, "E741"): 1}), base)
    assert over == [((A, "E741"), 1, 0)] and under == [((A, "F401"), 1, 2)]
    ok("more in a file and rule fails, a new file or rule fails, fewer is noted; a fix elsewhere doesn't pay for a new one")

    print("check")
    same = [f(A, "F401", 3), f(A, "F401", 9), f(B, "E402")]
    code, out = run_check("ruff", same, base)
    assert code == 0 and "PASS" in out and "note:" not in out, out
    code, out = run_check("ruff", same + [f(A, "F401", 20)], base)
    assert code == 1 and "FAIL: 1 more" in out and f"{A}  F401: 3 now, 2 allowed" in out and f"{A}:20:1" in out, out
    assert "# noqa: <rule>" in out and "::error" not in out, out
    code, out = run_check("ruff", same + [f(A, "F401", 20)], base, github=True)
    assert code == 1 and f"::error file={A},line=20,col=1::F401" in out, out
    code, out = run_check("ruff", [f(A, "F401", 3)], base)
    assert code == 0 and "2 fewer" in out and "ratchet.py ruff --update" in out, out
    code, out = run_check("ruff", [f(A, "F401", 3)], base, github=True)
    assert code == 0 and "::notice::ruff ratchet" in out, out
    ok("check passes on the baseline, fails listing every finding of the grown file+rule (annotated on GitHub), notes fewer")

    print("ESLint")
    report = [
        {"filePath": str(ratchet.REPO / "apps/dashboard/app/page.tsx"), "messages": [
            {"ruleId": "react-hooks/refs", "severity": 1, "line": 4, "column": 2, "message": "refs in render"},
            {"ruleId": None, "severity": 1, "line": 9, "column": 5, "message": "Unused eslint-disable directive"},
        ]},
        {"filePath": str(ratchet.REPO / "apps/dashboard/lib/x.ts"), "messages": [
            {"ruleId": "no-undef", "severity": 2, "line": 1, "column": 1, "message": "x is not defined"},
            {"ruleId": None, "severity": 2, "fatal": True, "line": 3, "column": 1, "message": "Parsing error"},
        ]},
        {"filePath": str(ratchet.REPO / "apps/dashboard/lib/clean.ts"), "messages": []},
    ]
    found = ratchet.parse_eslint(report)
    assert [(x.path, x.rule, x.error) for x in found] == [
        ("apps/dashboard/app/page.tsx", "react-hooks/refs", False),
        ("apps/dashboard/app/page.tsx", "unused-disable-directive", False),
        ("apps/dashboard/lib/x.ts", "no-undef", True),
        ("apps/dashboard/lib/x.ts", "parse-error", True),
    ], [(x.path, x.rule, x.error) for x in found]
    warnings = ratchet.counts(found)
    assert warnings == Counter({("apps/dashboard/app/page.tsx", "react-hooks/refs"): 1,
                                ("apps/dashboard/app/page.tsx", "unused-disable-directive"): 1}), warnings
    # Errors fail even with every warning in the baseline, and never enter it.
    code, out = run_check("eslint", found, warnings)
    assert code == 1 and "2 ESLint error(s)" in out and "more finding" not in out, out
    code, out = run_check("eslint", [x for x in found if not x.error], warnings)
    assert code == 0, out
    assert "no-undef" not in ratchet.format_baseline("eslint", ratchet.counts(found))
    code, out = run_check("eslint", [x for x in found if not x.error] + [f("apps/dashboard/lib/y.ts", "react-hooks/purity")], warnings)
    assert code == 1 and "eslint-disable-next-line" in out, out
    ok("ESLint: warnings are ratcheted per file and rule, an unused disable comment counts as one, errors always fail and are never baselined")

    print("ruff")
    report = [
        {"filename": str(ratchet.REPO / "apps/bot-service/app/a.py"), "code": "F401", "location": {"row": 3, "column": 8},
         "message": "`os` imported but unused"},
        {"filename": str(ratchet.REPO / "apps/bot-service/app/b.py"), "code": None, "location": {"row": 1, "column": 1},
         "message": "SyntaxError: invalid syntax"},
    ]
    found = ratchet.parse_ruff(report)
    assert [(x.path, x.rule, x.line, x.error) for x in found] == [(A, "F401", 3, False), (B, "syntax-error", 1, False)]
    code, out = run_check("ruff", found, Counter({(A, "F401"): 1}))
    assert code == 1 and f"{B}  syntax-error: 1 now, 0 allowed" in out, out
    ok("ruff: findings keyed by repo-relative path and code; a syntax error (no code) is a new finding")

    print("--update")
    saved = (ratchet.HERE, dict(ratchet.RUNNERS))
    with tempfile.TemporaryDirectory() as tmp:
        try:
            ratchet.HERE = Path(tmp)
            ratchet.RUNNERS["ruff"] = lambda: [f(A, "F401"), f(A, "F401", 7), f(B, "E402")]
            with contextlib.redirect_stdout(io.StringIO()):
                assert ratchet.main(["ruff", "--update"]) == 0
                assert ratchet.read_baseline(Path(tmp, "ruff-baseline.txt")) == Counter({(A, "F401"): 2, (B, "E402"): 1})
                assert ratchet.main(["ruff"]) == 0
                ratchet.RUNNERS["ruff"] = lambda: [f(A, "F401"), f(A, "F401", 7), f(B, "E402"), f(B, "F841")]
                assert ratchet.main(["ruff"]) == 1
        finally:
            ratchet.HERE, ratchet.RUNNERS = saved[0], saved[1]
    ok("--update writes today's counts; the next run passes on them and fails on one more")

    print("\nALL LINT RATCHET CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
