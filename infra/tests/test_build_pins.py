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
   tools/parts_mcp/requirements-worker.txt, tools/parts_mcp/requirements-test.txt,
   infra/tests/requirements.txt and tools/lint/requirements.txt are locks
   made from their .in files (an .in's "-r other.in" included): only
   "name==version" lines (no URL, VCS, extras, ranges or pip options), each
   with at least one sha256; every direct dependency of the .in in it at a
   version its range allows; made for the Python the image runs (the lock's
   --python-version = the Dockerfile's FROM python:X.Y = the folder's
   .python-version; CI's for the infra tests' and the lint ratchet's). CI's
   setup-python is the api image's Python too, so the tests run on the
   Python production runs. The Dockerfiles install them with
   --require-hashes, and every pip install in CI is a hashed lock (its path
   read from the job's working directory). The worker's test lock holds the
   worker image's version of every package the two share.
3. RUN-TIME HARDENING. The dashboard runs as the image's "node" user, owning
   only .next; the api/bot image writes no .pyc, and production mounts its
   code read-only.
4. DEPENDABOT watches each Dockerfile folder (docker), the compose folder
   (docker-compose), the api's lock and the catalogue worker's locks (pip;
   QA-G5-5).
5. THE CHECKS' OWN CASES, on made-up file texts: the CI-vs-image Python
   check fails when they differ (deps batch 3 review L1: CI moved to 3.12
   with the CI-only locks re-labelled 3.12 passed every check above).
6. CI RUNS THE CATALOGUE WORKER'S TESTS (QA-G5-2): a job installs the
   worker's test lock with --require-hashes and runs pytest on
   tools/parts_mcp/tests, with no secrets; every action in CI is pinned to a
   full commit SHA.
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAILURES: list[str] = []
PASSED = [0]

DOCKERFILES = ("apps/bot-service/Dockerfile", "apps/dashboard/Dockerfile", "tools/parts_mcp/Dockerfile")
# The image CI's backend job stands in for: its tests run the api's code.
API_DOCKERFILE = "apps/bot-service/Dockerfile"
# (lock, its .in, the Dockerfile that installs it -- None: CI only)
LOCKS = (
    ("apps/bot-service/requirements.txt", "apps/bot-service/requirements.in", "apps/bot-service/Dockerfile"),
    ("tools/parts_mcp/requirements-worker.txt", "tools/parts_mcp/requirements-worker.in", "tools/parts_mcp/Dockerfile"),
    # The worker's pins + pytest + mcp: CI's parts-worker job (QA-G5-2).
    ("tools/parts_mcp/requirements-test.txt", "tools/parts_mcp/requirements-test.in", None),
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
    return images_in(text(dockerfile))


def images_in(dockerfile_text: str) -> list[str]:
    """The images of a Dockerfile's FROM lines."""
    return [line.split()[1] for line in dockerfile_text.splitlines() if line.strip().upper().startswith("FROM ")]


def ci_pythons(ci_text: str) -> list[str]:
    """X.Y of every python-version: in a workflow (setup-python's)."""
    return re.findall(r'python-version:\s*"?(\d+\.\d+)', ci_text)


def python_of(images: list[str]) -> str | None:
    """X.Y of the first python:X.Y-... image."""
    for image in images:
        m = re.match(r"^python:(\d+\.\d+)", image)
        if m:
            return m.group(1)
    return None


def ci_python_mismatch(ci_text: str, dockerfile_text: str) -> str | None:
    """None when every setup-python version in the workflow is the
    Dockerfile's FROM python:X.Y; else what differs."""
    ci, runs = ci_pythons(ci_text), python_of(images_in(dockerfile_text))
    if not ci:
        return "the workflow sets no python-version"
    if runs is None:
        return "the Dockerfile has no FROM python:X.Y"
    if any(v != runs for v in ci):
        return f"CI's {ci} vs the image's python:{runs}"
    return None


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_hashes(rel: str) -> dict[str, tuple[str, set[str]]]:
    """{normalized name: (version, its sha256 hashes)} of a lock file."""
    return hashes_in(text(rel))


def hashes_in(lock_text: str) -> dict[str, tuple[str, set[str]]]:
    """{normalized name: (version, its sha256 hashes)} of a lock's text."""
    out: dict[str, tuple[str, set[str]]] = {}
    current = None
    for line in lock_text.splitlines():
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", line)
        if m:
            current = norm(m.group(1))
            out[current] = (m.group(2), set())
        elif current and line.strip().startswith("--hash=sha256:"):
            out[current][1].add(line.strip().split("sha256:", 1)[1].split()[0])
    return out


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
    """{normalized name: its Requirement} of an .in file's lines, those of
    an ".in" it includes ("-r other.in", beside it) too."""
    out: dict[str, Requirement] = {}
    for raw in text(rel).splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith(("-r ", "--requirement ")):
            out.update(in_requirements((Path(rel).parent / line.split(None, 1)[1]).as_posix()))
        elif line:
            req = Requirement(line)
            out[norm(req.name)] = req
    return out


def ci_pip_installs(ci_text: str) -> list[tuple[str, str]]:
    """(working directory, line) of each pip install in a workflow's run
    steps: the step's working-directory, else its job's default, else the
    repository's root."""
    out = []
    for job in (yaml.safe_load(ci_text).get("jobs") or {}).values():
        default = ((job.get("defaults") or {}).get("run") or {}).get("working-directory", ".")
        for step in job.get("steps") or []:
            for line in re.findall(r"pip install[^\n]*", step.get("run") or ""):
                out.append((step.get("working-directory", default), line))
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
    return python_of(from_images(dockerfile))


def image_lock_gaps(image: dict, tests: dict) -> list[str]:
    """What a test lock lacks of an image's lock: a package, its version, or
    one of its hashes (review L7: the same files, not only the number)."""
    gaps = []
    for name, (version, hashes) in sorted(image.items()):
        if name not in tests:
            gaps.append(f"{name}: not in the test lock")
        elif tests[name][0] != version:
            gaps.append(f"{name}: image {version}, tests {tests[name][0]}")
        elif not hashes <= tests[name][1]:
            gaps.append(f"{name}: {len(hashes - tests[name][1])} of the image's hashes not in the test lock")
    return gaps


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
        if not check((REPO / lock).is_file() and (REPO / source).is_file(), f"{lock} and {Path(source).name} exist"):
            continue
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
            ci_python = ci_pythons(text(CI_FILE))
            check(made_for and ci_python and all(v == made_for for v in ci_python),
                  f"{lock}: made for Python {made_for}, CI's ({ci_python})")
        pinned_python = REPO / Path(lock).parent / ".python-version"
        if pinned_python.exists():
            wanted = pinned_python.read_text(encoding="utf-8").strip()
            check(wanted == made_for, f"{lock}: its folder's .python-version ({wanted}) is the lock's Python")

    # Each pair above can agree with itself while CI and the image drift
    # apart (review L1): CI's tests must run the image's Python.
    off = ci_python_mismatch(text(CI_FILE), text(API_DOCKERFILE))
    check(off is None, f"CI's setup-python is the api image's Python ({API_DOCKERFILE}: "
          f"python:{image_python(API_DOCKERFILE)})", off or "")

    ci_installs = ci_pip_installs(text(CI_FILE))
    locks = {Path(lock).as_posix() for lock, _, _ in LOCKS}

    def hashed_lock(folder: str, line: str) -> bool:
        m = re.search(r"-r\s+(\S+)", line)
        target = (REPO / folder / m.group(1)).resolve() if m else None
        return ("--require-hashes" in line and target is not None and target.is_relative_to(REPO.resolve())
                and target.relative_to(REPO.resolve()).as_posix() in locks)

    check(ci_installs and len(ci_installs) == len(re.findall(r"pip install", text(CI_FILE)))
          and all(hashed_lock(folder, line) for folder, line in ci_installs),
          "every pip install in CI is one of these locks, with --require-hashes (the tests run the image's versions)",
          repr(ci_installs))

    # The worker's tests run the worker image's files: every package of the
    # image's lock is in the test lock at the same version, and each of its
    # hashes is there too (review L7: the same files, not only the number).
    worker, test = "tools/parts_mcp/requirements-worker.txt", "tools/parts_mcp/requirements-test.txt"
    if (REPO / test).is_file():
        image = lock_hashes(worker)
        gaps = image_lock_gaps(image, lock_hashes(test))
        check(not gaps, f"{test}: holds all {len(image)} packages of the worker image's lock, at the image's versions "
              "and with all of their hashes", repr(gaps))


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
    # S-M7 (QA-G13-10): the api/bot image's own user, not root; Chromium where
    # that user can read it (not root's home, Playwright's default).
    users = re.findall(r"^USER\s+(\S+)\s*$", api, re.M)
    check(users[-1:] == ["carlink"], "the api/bot image's last USER is carlink, not root (S-M7)", repr(users))
    check(re.search(r"groupadd --system --gid 10002 carlink", api) is not None
          and re.search(r"useradd --system --uid 10002 --gid carlink --create-home --home-dir /home/carlink", api)
          is not None, "... a fixed 10002:10002, with a home of its own (Chromium's and fontconfig's caches)")
    browsers = re.search(r"^ENV PLAYWRIGHT_BROWSERS_PATH=(\S+)\s*$", api, re.M)
    install = api.find("playwright install")
    check(browsers is not None and browsers.group(1) == "/ms-playwright" and 0 <= browsers.start() < install,
          "Chromium goes to /ms-playwright (set before the install), readable by every user, not /root/.cache")
    check(api.rfind("USER carlink") > max(install, api.find("COPY . .")),
          "USER carlink comes after the installs and the code copy (they run as root, the code stays root's)")
    chmod = api.find("RUN chmod -R a+rX /app")
    check(api.find("COPY . .") < chmod < api.rfind("USER carlink"),
          "the copied code made readable by every user (a+rX) before USER carlink: COPY keeps the "
          "server checkout's modes")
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
    check("/tools/parts_mcp" in by.get("pip", set()),
          "pip: tools/parts_mcp (the worker image's lock and CI's test lock; QA-G5-5)", repr(by.get("pip")))


def own_cases() -> None:
    print("\n5. the checks' own cases (copies of ci.yml and the api Dockerfile, changed in memory)")
    api = text(API_DOCKERFILE)
    runs = python_of(images_in(api)) or "3.13"
    other = "3.12" if runs != "3.12" else "3.11"

    def ci_on(version: str) -> str:
        """ci.yml with every setup-python step on version."""
        return re.sub(r'(python-version:\s*"?)\d+\.\d+', rf"\g<1>{version}", text(CI_FILE))

    # Proved on copies set up to agree first, so these cases test the
    # check itself, whatever today's files say (section 2 checks those).
    check(ci_python_mismatch(ci_on(runs), api) is None, f"CI and the image both on {runs}: no mismatch")
    # The review's case (L1): CI and its CI-only locks moved to another
    # Python, the image and the api's lock left as they are.
    check(ci_python_mismatch(ci_on(other), api) is not None,
          f"ci.yml's setup-python on {other}, the image on {runs}: a mismatch")
    api_other = re.sub(r"(?m)^(FROM\s+python:)\d+\.\d+", rf"\g<1>{other}", api)
    check(api_other != api and ci_python_mismatch(ci_on(runs), api_other) is not None,
          f"the image moved to {other}, CI left on {runs}: a mismatch")
    second = ci_on(runs) + f'      - uses: actions/setup-python@{"a" * 40}\n        with:\n          python-version: "{other}"\n'
    check(ci_python_mismatch(second, api) is not None, f"a second setup-python step on {other}: a mismatch")
    check(ci_python_mismatch(re.sub(r"python-version:[^\n]*", "", ci_on(runs)), api) is not None,
          "a workflow with no python-version: refused")
    check(ci_python_mismatch(ci_on(runs), "FROM node:22-alpine\n") is not None, "an image that isn't python:X.Y: refused")

    # The worker-vs-test lock check (review L7), on copies of the worker's lock.
    worker = text("tools/parts_mcp/requirements-worker.txt")
    image = hashes_in(worker)
    check(bool(image) and not image_lock_gaps(image, hashes_in(worker)), "the worker's lock against itself: no gap")
    name, (version, hashes) = sorted(image.items())[0]
    swapped = worker.replace(sorted(hashes)[0], "0" * 64)
    check(image_lock_gaps(image, hashes_in(swapped)) == [f"{name}: 1 of the image's hashes not in the test lock"],
          "a test lock with the same versions but one hash changed: a gap (a versions-only check passed it)")
    bumped = re.sub(rf"(?m)^{re.escape(name)}=={re.escape(version)}\b", f"{name}==0.0.1", worker)
    check(image_lock_gaps(image, hashes_in(bumped)) == [f"{name}: image {version}, tests 0.0.1"],
          "a test lock with another version of a package: a gap")


def ci_parts_worker() -> None:
    print("\n6. CI runs the catalogue worker's offline tests (QA-G5-2); every action pinned to a commit SHA")
    ci = text(CI_FILE)
    jobs = yaml.safe_load(ci).get("jobs") or {}

    def runs(job: dict) -> list[tuple[str, str]]:
        default = ((job.get("defaults") or {}).get("run") or {}).get("working-directory", ".")
        return [(step.get("working-directory", default), step.get("run") or "") for step in job.get("steps") or []]

    found = None
    for name, job in jobs.items():
        steps = runs(job)
        installs = any(re.search(r"pip install [^\n]*--require-hashes [^\n]*-r \S*requirements-test\.txt", r)
                       and (REPO / d / re.search(r"-r (\S+)", r).group(1)).resolve()
                       == (REPO / "tools/parts_mcp/requirements-test.txt").resolve() for d, r in steps)
        tests = any(re.search(r"python -m pytest (\S+)", r)
                    and (REPO / d / re.search(r"python -m pytest (\S+)", r).group(1)).resolve()
                    == (REPO / "tools/parts_mcp/tests").resolve() for d, r in steps)
        if installs and tests:
            found = name
    check(found is not None, "a CI job installs tools/parts_mcp/requirements-test.txt (hashed) and runs pytest on "
          "tools/parts_mcp/tests", repr(sorted(jobs)))
    if found:
        job = jobs[found]
        check("secrets." not in repr(job) and "GITHUB_TOKEN" not in repr(job),
              f"... ({found}) uses no secret", repr(job)[:400])
        check(any(re.search(r"pip install [^\n]*--only-binary=:all:[^\n]*requirements-test\.txt", r) for _, r in runs(job)),
              f"... ({found}) installs wheels only (--only-binary=:all:; review L6)")
        check(isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] <= 15,
              f"... ({found}) has a short time limit ({job.get('timeout-minutes')} minutes)")
        setup = [s.get("with", {}).get("python-version") for s in job.get("steps") or []
                 if str(s.get("uses", "")).startswith("actions/setup-python@")]
        worker_python = image_python("tools/parts_mcp/Dockerfile")
        check(setup == [worker_python], f"... ({found}) on the worker image's Python ({worker_python})", repr(setup))
    uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", ci, re.M)
    loose = [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u)]
    check(uses and not loose, f"every action CI uses ({len(uses)}) is pinned to a full commit SHA", repr(loose))


def main() -> int:
    if yaml is None:
        print("FAIL: PyYAML is not installed (pip install pyyaml)")
        return 1
    for section in (base_images, python_locks, runtime, dependabot, own_cases, ci_parts_worker):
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
