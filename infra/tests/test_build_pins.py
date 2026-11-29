#!/usr/bin/env python3
"""Builds are reproducible: what an image installs is fixed in git.

    python infra/tests/test_build_pins.py      (needs PyYAML)

Owner's rule (CLAUDE.md "Pinning"): dependency versions locked with hashes,
base images pinned. Checked, offline, from the repo's files only:

1. BASE IMAGES. Every FROM in the three Dockerfiles, and every image a
   production compose service runs instead of building, is
   name:tag@sha256:<digest>. The dashboard's two stages use the same image,
   on an even (LTS) Node line no older than 22, and CI builds and checks on
   that same line.
2. PYTHON LOCKS. apps/bot-service/requirements.txt and
   tools/parts_mcp/requirements-worker.txt are locks made from their .in
   files: every package at one exact version with at least one sha256, every
   direct dependency of the .in in it (an exact pin in the .in at the same
   version), and the Dockerfiles -- and CI, for the api's -- install them
   with --require-hashes.
3. RUN-TIME HARDENING. The dashboard runs as the image's "node" user, owning
   only .next; the api/bot image writes no .pyc, and production mounts its
   code read-only.
4. DEPENDABOT watches each Dockerfile folder (docker), the compose folder
   (docker-compose) and the api's lock (pip).
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAILURES: list[str] = []
PASSED = [0]

DOCKERFILES = ("apps/bot-service/Dockerfile", "apps/dashboard/Dockerfile", "tools/parts_mcp/Dockerfile")
# (lock, its .in, the Dockerfile that installs it)
LOCKS = (
    ("apps/bot-service/requirements.txt", "apps/bot-service/requirements.in", "apps/bot-service/Dockerfile"),
    ("tools/parts_mcp/requirements-worker.txt", "tools/parts_mcp/requirements-worker.in", "tools/parts_mcp/Dockerfile"),
)
PINNED = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")

try:
    import yaml
except ImportError:  # pragma: no cover - reported in main()
    yaml = None


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


def text(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def from_images(dockerfile: str) -> list[str]:
    return [line.split()[1] for line in text(dockerfile).splitlines() if line.strip().upper().startswith("FROM ")]


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_entries(rel: str) -> dict[str, tuple[str, int]]:
    """{normalized name: (version, number of sha256 hashes)}."""
    out: dict[str, tuple[str, int]] = {}
    current = None
    for line in text(rel).splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", line)
        if m:
            current = norm(m.group(1))
            out[current] = (m.group(2), 0)
        elif current and line.strip().startswith("--hash=sha256:"):
            version, hashes = out[current]
            out[current] = (version, hashes + 1)
    return out


def in_requirements(rel: str) -> dict[str, str | None]:
    """{normalized name: exact version or None} of an .in file's lines."""
    out: dict[str, str | None] = {}
    for raw in text(rel).splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(==\s*([^\s;]+))?", line)
        if m:
            out[norm(m.group(1))] = m.group(3)
    return out


def base_images() -> None:
    print("\n1. base images pinned by digest")
    for dockerfile in DOCKERFILES:
        images = from_images(dockerfile)
        check(images and all(PINNED.match(i) for i in images), f"{dockerfile}: every FROM is tag@sha256", repr(images))
    dash = from_images("apps/dashboard/Dockerfile")
    check(len(dash) == 2 and dash[0] == dash[1], "the dashboard's build and run stages use the same image", repr(dash))
    m = re.match(r"^node:(\d+)", dash[0] if dash else "")
    major = int(m.group(1)) if m else 0
    check(major >= 22 and major % 2 == 0, f"the dashboard runs an LTS Node line (even, 22 or newer): {major}")
    ci = text(".github/workflows/ci.yml")
    lines = re.findall(r'node-version:\s*"?(\d+)', ci)
    check(lines and all(int(v) == major for v in lines), f"CI builds and checks the dashboard on Node {major} only",
          repr(lines))
    if yaml is not None:
        prod = yaml.safe_load(text("infra/docker-compose.prod.yml"))
        for name, svc in prod["services"].items():
            image = svc.get("image")
            check(("build" in svc and image is None) or (image and PINNED.match(image)),
                  f"compose service {name}: built here, or its image pinned by digest", repr(image))


def python_locks() -> None:
    print("\n2. Python locks with hashes, installed with --require-hashes")
    for lock, source, dockerfile in LOCKS:
        entries = lock_entries(lock)
        head = text(lock).splitlines()[:3]
        check(any(Path(source).name in line for line in head), f"{lock}: made from {Path(source).name} (its header)",
              repr(head))
        unhashed = sorted(n for n, (_, hashes) in entries.items() if hashes == 0)
        check(entries and not unhashed, f"{lock}: {len(entries)} packages, each with an exact version and sha256",
              f"no hash: {unhashed}")
        direct = in_requirements(source)
        missing = sorted(n for n in direct if n not in entries)
        check(not missing, f"{lock}: every direct dependency of {Path(source).name} is in the lock", repr(missing))
        moved = sorted(f"{n}: .in {v} vs lock {entries[n][0]}" for n, v in direct.items()
                       if v and n in entries and entries[n][0] != v)
        check(not moved, f"{lock}: the .in's exact pins are the lock's versions", repr(moved))
        installs = re.findall(r"pip install[^\n]*", text(dockerfile))
        check(any("--require-hashes" in i and Path(lock).name in i for i in installs),
              f"{dockerfile} installs {Path(lock).name} with --require-hashes", repr(installs))
    ci_installs = re.findall(r"pip install[^\n]*requirements[^\n]*", text(".github/workflows/ci.yml"))
    check(ci_installs and all("--require-hashes" in i and "requirements.txt" in i for i in ci_installs),
          "CI installs the api's lock with --require-hashes (the tests run the image's versions)", repr(ci_installs))


def runtime() -> None:
    print("\n3. run-time hardening")
    dash = text("apps/dashboard/Dockerfile")
    runner = dash.split(" AS runner", 1)[-1]
    check(re.search(r"^USER node\s*$", runner, re.M) is not None, "the dashboard's server runs as the 'node' user")
    check("COPY --from=builder --chown=node:node /app/.next ./.next" in runner,
          "only .next is the node user's (Next writes its cache there)")
    api = text("apps/bot-service/Dockerfile")
    check(re.search(r"^ENV PYTHONDONTWRITEBYTECODE=1\s*$", api, re.M) is not None,
          "the api/bot image writes no .pyc (its code is mounted read-only)")
    if yaml is not None:
        prod = yaml.safe_load(text("infra/docker-compose.prod.yml"))
        for svc in ("api", "telegram-bot"):
            mounts = [v for v in prod["services"][svc]["volumes"] if str(v).endswith(":/app/app") or ":/app/app:" in str(v)]
            check(mounts == ["../apps/bot-service/app:/app/app:ro"], f"{svc}: the code is mounted read-only", repr(mounts))


def dependabot() -> None:
    print("\n4. Dependabot watches the pins")
    if yaml is None:
        return
    updates = yaml.safe_load(text(".github/dependabot.yml"))["updates"]
    by = {}
    for u in updates:
        dirs = u.get("directories") or [u.get("directory")]
        by.setdefault(u["package-ecosystem"], set()).update(dirs)
    want_docker = {"/" + str(Path(d).parent).replace("\\", "/") for d in DOCKERFILES}
    check(want_docker <= by.get("docker", set()), "docker: every Dockerfile's folder", repr(by.get("docker")))
    check("/infra" in by.get("docker-compose", set()), "docker-compose: infra/ (nginx's pin)", repr(by.get("docker-compose")))
    check("/apps/bot-service" in by.get("pip", set()), "pip: apps/bot-service (requirements.in -> the lock)")


def main() -> int:
    if yaml is None:
        print("FAIL: PyYAML is not installed (pip install pyyaml)")
        return 1
    for section in (base_images, python_locks, runtime, dependabot):
        try:
            section()
        except Exception as exc:  # a crash is a failure, not a pass
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
