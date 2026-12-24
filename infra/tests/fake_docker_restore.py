#!/usr/bin/env python3
"""A stand-in for `docker`, just enough for infra/restore_test.sh to run end
to end without Docker or root (infra/tests/test_backup_restore.py, section
3b). Volumes are folders under $MOCK_VOLS; the live stack's volume is the
folder $MOCK_LIVE_VOL; a "container" is this machine's Python with the
container's paths mapped to those folders. $MOCK_STACK (prod, the default,
or staging) says which stack is live here: only its names are known
(production: infra_bot_data, carlink_api; staging: carlink-staging_bot_data,
carlink_staging_api), so a script asking for the other stack's gets "not
found".

    inspect -f '{{.Config.Image}}' <live api>       the live api's image name
    volume inspect <live volume> --format ...       the live volume's folder
    volume create [--label x] NAME / volume rm -f NAME
    run --rm [-i] [--network none] [--user U] [--entrypoint cp|python]
        [-v SRC:DST[:ro]]... [-e K=V]... IMAGE ARGS...   cp, or python on stdin / -c
    exec -i <live api> python - ARGS...              python in the live api

Every call is appended to $MOCK_LOG, so the test can see what restore_test.sh
asked Docker to do (and that it never stopped, restarted or removed a live
container or volume). A write through a read-only mount (cp only) is
refused, as Docker would. Anything else exits 2. MOCK_VOLUME_CREATE_FAIL and
MOCK_EXEC_FAIL (the live api down) make those calls fail.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

STACKS = {"prod": ("infra_bot_data", "carlink_api"), "staging": ("carlink-staging_bot_data", "carlink_staging_api")}
LIVE_VOLUME, LIVE_API = STACKS[os.environ.get("MOCK_STACK") or "prod"]
IMAGE = "carlink-api:restore-test"


def host(path: str) -> str:
    """A path as bash printed it (/c/Users/... on Git for Windows) as this
    Python opens it."""
    if os.name == "nt":
        m = re.match(r"^/([a-zA-Z])(/.*)?$", path)
        if m:
            return f"{m.group(1).upper()}:{m.group(2) or '/'}"
    return path


def log(args) -> None:
    with open(os.environ["MOCK_LOG"], "a", encoding="utf-8") as f:
        f.write("docker " + " ".join(args) + "\n")


def vols() -> Path:
    return Path(host(os.environ["MOCK_VOLS"]))


def mapper(mounts: list[tuple[str, str, bool]]):
    """container path -> host path, by the longest mount; (path, read_only).
    /tmp/... outside any mount is the container's own (a throwaway folder)."""
    scratch = Path(tempfile.mkdtemp(prefix="fake-container-tmp-"))

    def to_host(path: str) -> tuple[str, bool]:
        for dst, src, ro in sorted(mounts, key=lambda m: len(m[0]), reverse=True):
            if path == dst or path.startswith(dst.rstrip("/") + "/"):
                return src + path[len(dst):], ro
        if path.startswith("/tmp/"):
            return str(scratch / path[len("/tmp/"):]), False
        return path, False

    return to_host, scratch


def run_python(args: list[str], env_extra: dict, to_host, cwd: str | None) -> int:
    out = []
    for a in args:
        out.append(to_host(a)[0] if a.startswith("/") else a)
    env = dict(os.environ)
    for k, v in env_extra.items():
        mapped = v
        for prefix in ("/app/storage", "/restore", "/backup", "/tmp/"):
            if prefix in v:
                i = v.index(prefix)
                mapped = v[:i] + to_host(v[i:])[0]
                break
        env[k] = mapped
    if cwd:
        env["PYTHONPATH"] = cwd + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, *out], env=env, cwd=cwd).returncode


def docker_run(args: list[str]) -> int:
    mounts, env_extra, entry, i = [], {}, None, 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a in ("--rm", "-i"):
            i += 1
        elif a == "--network":
            if args[i + 1] != "none":
                print(f"fake docker: a network ({args[i + 1]}) for a restore-test container", file=sys.stderr)
                return 2
            i += 2
        elif a == "--user":
            # Recorded in $MOCK_LOG; the fake's "container" is this user anyway.
            i += 2
        elif a == "--entrypoint":
            entry, i = args[i + 1], i + 2
        elif a == "-v":
            spec = args[i + 1].split(":")
            if os.name == "nt" and len(spec[0]) == 1 and spec[0].isalpha():
                # Git for Windows' readlink -f prints C:/...: the drive's colon.
                spec = [spec[0] + ":" + spec[1], *spec[2:]]
            ro = spec[-1] == "ro"
            src, dst = spec[0], spec[1]
            src_host = str(vols() / src) if "/" not in src else host(src)
            if "/" not in src and src == LIVE_VOLUME:
                src_host = host(os.environ["MOCK_LIVE_VOL"])
            mounts.append((dst, src_host, ro))
            i += 2
        elif a == "-e":
            k, _, v = args[i + 1].partition("=")
            env_extra[k] = v
            i += 2
        else:
            print(f"fake docker: run option {a} not known", file=sys.stderr)
            return 2
    image, rest = args[i], args[i + 1:]
    if image != IMAGE:
        print(f"fake docker: image {image} is not the live api's", file=sys.stderr)
        return 2
    to_host, scratch = mapper(mounts)
    try:
        if entry == "cp":
            (src, _), (dst, dst_ro) = to_host(rest[0]), to_host(rest[1])
            if dst_ro:
                print(f"cp: cannot create regular file '{rest[1]}': Read-only file system", file=sys.stderr)
                return 1
            shutil.copyfile(src, dst)
            return 0
        if entry == "python":
            app = next((src for dst, src, _ in mounts if dst == "/app/app"), None)
            return run_python(rest, env_extra, to_host, str(Path(app).parent) if app else None)
        print(f"fake docker: entrypoint {entry} not known", file=sys.stderr)
        return 2
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main(argv: list[str]) -> int:
    log(argv)
    if argv[:1] == ["inspect"]:
        if argv[-1] != LIVE_API:
            print(f"Error: No such object: {argv[-1]}", file=sys.stderr)
            return 1
        print(IMAGE)
        return 0
    if argv[:2] == ["volume", "inspect"]:
        if argv[2] != LIVE_VOLUME:
            return 1
        print(os.environ["MOCK_LIVE_VOL"])
        return 0
    if argv[:2] == ["volume", "create"]:
        if os.environ.get("MOCK_VOLUME_CREATE_FAIL"):
            print("Error response from daemon: no space left on device (test)", file=sys.stderr)
            return 1
        name = argv[-1]
        (vols() / name).mkdir(parents=True)
        print(name)
        return 0
    if argv[:2] == ["volume", "rm"]:
        name = argv[-1]
        if name == LIVE_VOLUME:
            print("fake docker: refusing to remove the live volume", file=sys.stderr)
            return 2
        shutil.rmtree(vols() / name, ignore_errors=True)
        return 0
    if argv[:1] == ["run"]:
        return docker_run(argv[1:])
    if argv[:2] == ["exec", "-i"] and argv[2] == LIVE_API and os.environ.get("MOCK_EXEC_FAIL"):
        print(f"Error response from daemon: container {LIVE_API} is not running (test)", file=sys.stderr)
        return 1
    if argv[:2] == ["exec", "-i"] and argv[2] == LIVE_API and argv[3] == "python":
        to_host, scratch = mapper([("/app/storage", host(os.environ["MOCK_LIVE_VOL"]), False)])
        try:
            return run_python(argv[4:], {}, to_host, None)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    print(f"fake docker: not known: {' '.join(argv)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
