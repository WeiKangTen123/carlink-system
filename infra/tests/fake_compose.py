#!/usr/bin/env python3
"""A stand-in for `docker compose` in infra/tests/test_deploy.py (no Docker).

    fake_compose.py -p PROJECT -f FILE [-f FILE ...] <command> [args]

`config --format json` renders the real compose files the way compose would
(compose_render.py) from the environment this process got -- so what
deploy.sh scrubbed is really gone -- plus <project dir>/.env (the shell wins,
as in compose), drops services whose profiles aren't active
(COMPOSE_PROFILES), and prints docker compose's JSON shape (container_name,
long-form ports and volumes, named top-level volumes and networks).
`config --images` prints the active services' image names (as rendered:
release tags from CARLINK_RELEASE), `config --services` their names.
`build` exits with MOCK_BUILD_EXIT and, when it works, adds the built
services' images to the image store (MOCK_IMAGE_STORE, one "name:tag" per
line, which the docker shim reads). `up` exits with MOCK_UP_EXIT -- or 1
when CARLINK_RELEASE is MOCK_UP_FAIL_RELEASE -- removes the MOCK_SLEPT marker
(new containers), and for the release MOCK_DATA_STEP_RELEASE writes a
one-time step's mark into production's database (a data step at start-up);
for MOCK_SCHEMA_RELEASE it changes the schema (MOCK_SCHEMA_CHANGE: additive,
drop, retype, unique_index, reassert). S-M7: `up` also writes, per
container, who it runs as (the rendered `user`, "" for none) into
MOCK_USERS_DIR/<container name>, which the docker shim's inspect answers
{{.Config.User}} from; `run` (deploy.sh's one-off storage_owner container)
exits with MOCK_RUN_EXIT (0).
Anything else exits 0.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compose_render as cr  # noqa: E402


def render_active(files: list[str], project):
    """The rendered config (compose_render) of the services whose profiles
    are active, or 1 when it doesn't render (the message on stderr)."""
    first_dir = (Path.cwd() / files[0]).parent
    env = {}
    dotenv = first_dir / ".env"
    if dotenv.exists():
        env.update(cr.read_env_file(dotenv))
    env.update({k: v for k, v in os.environ.items()})
    texts = [(str(Path.cwd() / f), (Path.cwd() / f).read_text(encoding="utf-8")) for f in files]
    try:
        r = cr.render(texts, env, project)
    except cr.RenderError as exc:
        print(f"error while interpolating: {exc}", file=sys.stderr)
        return 1
    active = {p.strip() for p in (env.get("COMPOSE_PROFILES") or "").split(",") if p.strip()}
    r["services"] = {svc: body for svc, body in r["services"].items()
                     if not (body.get("profiles") or []) or set(body.get("profiles") or []) & active}
    return r


def stack_db(project) -> Path:
    """The stack's database: staging's volume (MOCK_STAGING_VOL_DIR) for the
    staging project (a --rehearse-rollback run), else production's."""
    if project == "carlink-staging" and os.environ.get("MOCK_STAGING_VOL_DIR"):
        return Path(os.environ["MOCK_STAGING_VOL_DIR"]) / "carlink.db"
    return Path(os.environ.get("MOCK_PROD_VOL_DIR") or os.environ["MOCK_VOL_DIR"]) / "carlink.db"


def main(argv: list[str]) -> int:
    # Plain "\n" line ends, as docker compose prints them (Windows Python
    # would print "\r\n" into the shell's pipes).
    sys.stdout.reconfigure(newline="\n")
    project, files, rest = None, [], []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "-p":
            project = argv[i + 1]
            i += 2
        elif a == "-f":
            files.append(argv[i + 1])
            i += 2
        else:
            rest = argv[i:]
            break
    cmd = rest[0] if rest else ""
    if cmd == "version":
        print("Docker Compose version v2.30.3")
        return 0
    if cmd == "build":
        code = int(os.environ.get("MOCK_BUILD_EXIT", "0"))
        if code == 0 and os.environ.get("MOCK_IMAGE_STORE"):
            r = render_active(files, project)
            if isinstance(r, int):
                return r
            store = Path(os.environ["MOCK_IMAGE_STORE"])
            have = store.read_text(encoding="utf-8").split() if store.exists() else []
            built = [b["image"] for b in r["services"].values() if b.get("build") and b.get("image")]
            # LF endings: the docker shim greps this file.
            store.write_text("".join(f"{name}\n" for name in dict.fromkeys(have + built)), encoding="utf-8",
                             newline="\n")
        return code
    if cmd == "up":
        release = os.environ.get("CARLINK_RELEASE", "")
        if release and release == os.environ.get("MOCK_UP_FAIL_RELEASE"):
            return 1
        code = int(os.environ.get("MOCK_UP_EXIT", "0"))
        if code == 0 and os.environ.get("MOCK_SLEPT"):
            Path(os.environ["MOCK_SLEPT"]).unlink(missing_ok=True)
        if code == 0 and os.environ.get("MOCK_USERS_DIR"):
            r = render_active(files, project)
            if isinstance(r, int):
                return r
            users = Path(os.environ["MOCK_USERS_DIR"])
            users.mkdir(parents=True, exist_ok=True)
            for body in r["services"].values():
                (users / body["container_name"]).write_text(str(body.get("user") or ""), encoding="utf-8")
        if code == 0 and release and release == os.environ.get("MOCK_DATA_STEP_RELEASE"):
            # The release's start runs a one-time data step: its mark in
            # production's database (what deploy.sh compares).
            import sqlite3
            db = stack_db(project)
            con = sqlite3.connect(db)
            con.execute("insert or replace into app_settings (key, value) values ('upgrade:test_step_v1', '1')")
            con.commit()
            con.close()
        if code == 0 and release and release == os.environ.get("MOCK_SCHEMA_RELEASE"):
            # The release's start changes the schema (MOCK_SCHEMA_CHANGE).
            import sqlite3
            db = stack_db(project)
            con = sqlite3.connect(db)
            change = os.environ.get("MOCK_SCHEMA_CHANGE", "")
            if change == "additive":
                con.execute("create table new_thing (id integer primary key)")
                con.execute("alter table reports add column note2 text")
                con.execute("create index ix_new_thing on new_thing (id)")
            elif change == "drop":
                con.execute("drop table extra")
            elif change == "retype":
                con.executescript("create table reports_new (id integer primary key, note integer);"
                                  "insert into reports_new select id, note from reports;"
                                  "drop table reports; alter table reports_new rename to reports;")
            elif change == "unique_index":
                # Third review P4: constrains the old code's writes.
                con.execute("create unique index ux_reports_note on reports (note)")
            elif change == "reassert":
                # An index that is there already, asserted again at the start
                # (reports/db.py _ADDED_INDEXES): changes nothing.
                con.execute("create unique index if not exists ux_tags_name on tags (name)")
            con.commit()
            con.close()
        return code
    if cmd == "run":
        return int(os.environ.get("MOCK_RUN_EXIT", "0"))
    if cmd != "config":
        return 0
    if "--services" in rest:
        r = render_active(files, project)
        if isinstance(r, int):
            return r
        for svc in r["services"]:
            print(svc)
        return 0
    if "--images" in rest:
        r = render_active(files, project)
        if isinstance(r, int):
            return r
        for body in r["services"].values():
            if body.get("image"):
                print(body["image"])
        return 0
    r = render_active(files, project)
    if isinstance(r, int):
        return r
    out = {"name": r["name"], "services": {}, "volumes": {}, "networks": {}}
    prefix = r["name"] + "_"
    for full in r["volumes"]:
        out["volumes"][full[len(prefix):]] = {"name": full}
    for full in r["networks"]:
        out["networks"][full[len(prefix):]] = {"name": full}
    for svc, body in r["services"].items():
        s = {"container_name": body.get("container_name"),
             "environment": {k: (v if v is not None else "") for k, v in (body.get("environment") or {}).items()}}
        if body.get("user"):
            s["user"] = str(body["user"])
        ports = []
        for p in body.get("ports") or []:
            parts = p.split(":")
            host_ip, published, target = (parts if len(parts) == 3 else ["", parts[0], parts[1]])
            ports.append({"mode": "ingress", "host_ip": host_ip, "target": int(target), "published": published,
                          "protocol": "tcp"})
        if ports:
            s["ports"] = ports
        vols = []
        for v in body.get("volumes") or []:
            kind, rest_ = v.split(":", 1)
            if kind == "volume":
                src, target = rest_.split(":")[:2]
                vols.append({"type": "volume", "source": src[len(prefix):], "target": target})
            else:
                bits = rest_.rsplit(":", 2) if rest_.endswith(":ro") else rest_.rsplit(":", 1)
                vols.append({"type": "bind", "source": bits[0], "target": bits[1]})
        if vols:
            s["volumes"] = vols
        out["services"][svc] = s
    if os.environ.get("MOCK_RENDER_OUT"):
        Path(os.environ["MOCK_RENDER_OUT"]).write_text(json.dumps(out), encoding="utf-8")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
