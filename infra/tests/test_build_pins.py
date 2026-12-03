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
2. PYTHON LOCKS. apps/bot-service/requirements.txt,
   tools/parts_mcp/requirements-worker.txt, infra/tests/requirements.txt and
   tools/lint/requirements.txt are locks made from their .in files: only
   "name==version" lines (no URL, VCS, extras, ranges or pip options), each
   with at least one sha256; every direct dependency of the .in in it at a
   version its range allows; made for the Python the image runs (the lock's
   --python-version = the Dockerfile's FROM python:X.Y = the folder's
   .python-version; CI's for the infra tests' and the lint ratchet's). The
   Dockerfiles install them with --require-hashes, and every pip install in
   CI is a hashed lock.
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
# (lock, its .in, the Dockerfile that installs it -- None: CI only)
LOCKS = (
    ("apps/bot-service/requirements.txt", "apps/bot-service/requirements.in", "apps/bot-service/Dockerfile"),
    ("tools/parts_mcp/requirements-worker.txt", "tools/parts_mcp/requirements-worker.in", "tools/parts_mcp/Dockerfile"),
    ("infra/tests/requirements.txt", "infra/tests/requirements.in", None),
    ("tools/lint/requirements.txt", "tools/lint/requirements.in", None),  # ruff, CI's lint ratchet
)
PINNED = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")
CI_FILE = ".github/workflows/ci.yml"
# The lines a lock may hold: a pin (an environment marker allowed), its
# hashes, comments, blanks. Anything else -- "pkg @ https://...", "git+...",
# "pkg[extra]==", a range, "-e", "--index-url" -- is refused.
_PIN_LINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!_-]+(\s*;[^\\]+)?(\s*\\)?$")
_HASH_LINE = re.compile(r"^\s+--hash=sha256:[0-9a-f]{64}(\s*\\)?$")

try:
    import yaml
except ImportError:  # pragma: no cover - reported in main()
    yaml = None

try:  # CI's Python has pip's copy even when packaging itself isn't installed
    from packaging.requirements import Requirement
    from packaging.version import Version
except ImportError:  # pragma: no cover
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.version import Version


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


def in_requirements(rel: str) -> dict[str, Requirement]:
    """{normalized name: its Requirement} of an .in file's lines."""
    out: dict[str, Requirement] = {}
    for raw in text(rel).splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            req = Requirement(line)
            out[norm(req.name)] = req
    return out


def odd_lock_lines(rel: str) -> list[str]:
    """A lock's lines that are neither a plain pin, a hash, a comment nor
    blank (a URL, VCS or extras requirement, a range, a pip option)."""
    return [line for line in text(rel).splitlines()
            if line.strip() and not line.lstrip().startswith("#")
            and not _PIN_LINE.match(line) and not _HASH_LINE.match(line)]


def lock_python(rel: str) -> str | None:
    """The --python-version the lock's header says it was made for."""
    m = re.search(r"--python-version[ =](\d+\.\d+)", "\n".join(text(rel).splitlines()[:4]))
    return m.group(1) if m else None


def image_python(dockerfile: str) -> str | None:
    """X.Y of the Dockerfile's FROM python:X.Y-..."""
    for image in from_images(dockerfile):
        m = re.match(r"^python:(\d+\.\d+)", image)
        if m:
            return m.group(1)
    return None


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
        # A built service may name the image it builds: this stack's release
        # tag (ops safety: deploy.sh tags each build with its commit and
        # keeps the last 3 for rollbacks). Built here, never pulled.
        release_tag = re.compile(r"^\$\{CARLINK_NAME:-carlink\}-[a-z-]+:\$\{CARLINK_RELEASE:-latest\}$")
        for name, svc in prod["services"].items():
            image = svc.get("image")
            check(("build" in svc and (image is None or release_tag.match(image))) or (image and PINNED.match(image)),
                  f"compose service {name}: built here (named by its release tag at most), or its image pinned by digest",
                  repr(image))
        # Third review P9: the Dockerfiles checked above are every one a
        # compose file builds (a new built service's FROM is checked too).
        built = set()
        for rel in ("infra/docker-compose.prod.yml", "infra/docker-compose.staging.yml"):
            for svc in (yaml.safe_load(text(rel)) or {}).get("services", {}).values():
                b = (svc or {}).get("build")
                if b is None:
                    continue
                context, dockerfile = ((b, "Dockerfile") if isinstance(b, str)
                                       else (b.get("context", "."), b.get("dockerfile", "Dockerfile")))
                built.add((REPO / Path(rel).parent / context / dockerfile).resolve().relative_to(REPO).as_posix())
        check(bool(built) and built <= set(DOCKERFILES),
              f"every Dockerfile the compose files build is in this test's list ({len(built)}: FROM checked, Dependabot)",
              repr(sorted(built - set(DOCKERFILES))))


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
        odd = odd_lock_lines(lock)
        check(not odd, f"{lock}: only name==version pins and their hashes (no URL, VCS, extras, range or option)",
              repr(odd[:5]))
        direct = in_requirements(source)
        missing = sorted(n for n in direct if n not in entries)
        check(not missing, f"{lock}: every direct dependency of {Path(source).name} is in the lock", repr(missing))
        outside = sorted(f"{n}: {req.specifier} vs lock {entries[n][0]}" for n, req in direct.items()
                         if n in entries and not req.specifier.contains(Version(entries[n][0]), prereleases=True))
        check(not outside, f"{lock}: each locked version is inside its {Path(source).name} range", repr(outside))

        made_for = lock_python(lock)
        if dockerfile is not None:
            runs = image_python(dockerfile)
            check(made_for and made_for == runs,
                  f"{lock}: made for Python {made_for}, the image's ({dockerfile}: python:{runs})")
            installs = re.findall(r"pip install[^\n]*", text(dockerfile))
            check(any("--require-hashes" in i and Path(lock).name in i for i in installs),
                  f"{dockerfile} installs {Path(lock).name} with --require-hashes", repr(installs))
        else:
            ci_python = re.findall(r'python-version:\s*"?(\d+\.\d+)', text(CI_FILE))
            check(made_for and ci_python and all(v == made_for for v in ci_python),
                  f"{lock}: made for Python {made_for}, CI's ({ci_python})")
        pinned_python = REPO / Path(lock).parent / ".python-version"
        if pinned_python.exists():
            wanted = pinned_python.read_text(encoding="utf-8").strip()
            check(wanted == made_for, f"{lock}: its folder's .python-version ({wanted}) is the lock's Python")

    ci_installs = re.findall(r"pip install[^\n]*", text(CI_FILE))
    locks = {Path(lock).as_posix() for lock, _, _ in LOCKS}

    def hashed_lock(line: str) -> bool:
        m = re.search(r"-r\s+(\S+)", line)
        target = (REPO / "apps/bot-service" / m.group(1)).resolve() if m else None
        return ("--require-hashes" in line and target is not None
                and target.relative_to(REPO.resolve()).as_posix() in locks)

    check(ci_installs and all(hashed_lock(i) for i in ci_installs),
          "every pip install in CI is one of these locks, with --require-hashes (the tests run the image's versions)",
          repr(ci_installs))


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
