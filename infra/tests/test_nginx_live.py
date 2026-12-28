#!/usr/bin/env python3
"""infra/nginx.conf in the REAL nginx: the image infra/docker-compose.prod.yml
pins, in Docker, with stand-ins for the api and the dashboard.

    python3 infra/tests/test_nginx_live.py      (needs Docker: CI's nginx job)

On a throwaway Docker network: an "api" and a "dashboard" (the same nginx
image, answering every request with the path, query and headers it arrived
with), and Carlink's nginx loading infra/nginx.conf as both stacks mount it.
Standard library only; made-up addresses from the documentation ranges.

1. nginx -t passes, as deploy.sh runs it before every restart.
2. EVERY ROUTE (QA-G11-17): each request reaches the same upstream with the
   same path and query as before the resolver change, and the Host passes
   through. "Before" is the same file with the fixed hosts of before
   (api:8000 / dashboard:3000 instead of the upstream groups, no resolver):
   both must give the table's answers.
3. THE REAL CLIENT ADDRESS (S-L4): X-Real-IP reaching the api is the last
   address in X-Forwarded-For (what the host nginx appends); entries a
   visitor wrote themselves, and their own X-Real-IP, change nothing.
4. ROBOTS (QA-G13-15): /robots.txt answered by nginx; X-Robots-Tag noindex
   on pages, the api, files and errors.
5. THE RESOLVER (QA-G11-17): the api is removed and started again at a NEW
   address, its old one taken by another container. With no restart, nginx
   reaches the new api within 25 s. The fixed-host form of before still
   reaches the old address after 25 s, so the check can tell the two apart.
6. NO API AT START (review of PR #162, L3): nginx starts with no api
   container at all, keeps running and answers 502 for the api (the
   dashboard 200); the api starts: 200 within 15 s, nginx not restarted.
   Started without waiting for a 200, so the start-up gap is seen as is.

Without Docker: skipped locally, a failure in CI (CI=true).
"""
from __future__ import annotations

import http.client
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CONF = REPO / "infra" / "nginx.conf"
COMPOSE = REPO / "infra" / "docker-compose.prod.yml"
NAME = f"carlink-nginx-live-{os.getpid()}"
# Tried in turn until Docker accepts one (a runner may already use some).
SUBNETS = ("172.29.231", "172.30.232", "172.31.233", "172.28.234")
FAILURES: list[str] = []
PASSED = [0]

# A stand-in for both upstreams: the path, query and headers as they arrived.
STAND_IN = r"""
server {
    listen 8000;
    listen 3000;
    location / {
        default_type text/plain;
        return 200 "who=$hostname\nport=$server_port\nuri=$request_uri\nhost=$http_host\nreal_ip=$http_x_real_ip\n";
    }
}
"""

# (method, request path, upstream, path and query that must arrive there);
# upstream None: nginx answers itself with that status.
ROUTES = [
    ("GET", "/", "dashboard", "/"),
    ("GET", "/login?next=%2Freports%2Fabc", "dashboard", "/login?next=%2Freports%2Fabc"),
    ("GET", "/reports/abc123", "dashboard", "/reports/abc123"),
    ("GET", "/settings/users?tab=2", "dashboard", "/settings/users?tab=2"),
    ("GET", "/reports/abc123/download?photos=0", "api", "/reports/abc123/download?photos=0"),
    ("GET", "/reports/abc123/download.xlsx", "api", "/reports/abc123/download.xlsx"),
    ("GET", "/assets/vehicles/sedan.v2.glb", "dashboard", "/assets/vehicles/sedan.v2.glb"),
    ("GET", "/_next/static/chunks/main-1a2b.js", "dashboard", "/_next/static/chunks/main-1a2b.js"),
    ("POST", "/api/auth/login", "api", "/auth/login"),
    ("POST", "/api/auth/signup", "api", "/auth/signup"),
    ("GET", "/api/auth/signup", "api", "/auth/signup"),
    ("POST", "/api/csp-report", "api", "/csp-report"),
    ("POST", "/api/auth/links/lookup", "api", "/auth/links/lookup"),
    ("GET", "/api/health", "api", "/health"),
    ("GET", "/api/reports?scope=all&q=two%20words", "api", "/reports?scope=all&q=two%20words"),
    ("GET", "/api//reports/abc", "api", "/reports/abc"),
    ("GET", "/api/reports/a%20b/photos", "api", "/reports/a%20b/photos"),
    ("GET", "/files/incidents/2026/abc/p1.jpg", "api", "/files/incidents/2026/abc/p1.jpg"),
    ("GET", "/files/incidents/2026/abc/report_v1.pdf?v=3", "api", "/files/incidents/2026/abc/report_v1.pdf?v=3"),
    ("GET", "/files/intake/d1/p.jpg", "api", "/files/intake/d1/p.jpg"),
    ("GET", "/api/catalogue-worker/claim", None, 404),
    ("GET", "/api/catalogue%2Dworker/claim", None, 404),
    ("GET", "/files/carlink.db", None, 404),
]


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


def docker(*args: str, check_rc: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300)
    if check_rc and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])}... failed: {r.stderr.strip()[-400:]}")
    return r


def pinned_image() -> str:
    m = re.search(r"^\s*image:\s*(nginx:\S+)\s*$", COMPOSE.read_text(encoding="utf-8"), re.M)
    if not m:
        raise RuntimeError("no nginx image in infra/docker-compose.prod.yml")
    return m.group(1)


def fixed_host_form(text: str) -> str:
    """The file as it was before the resolver: fixed hosts in proxy_pass."""
    text = re.sub(r"^resolver(_timeout)? [^;]*;\n", "", text, flags=re.M)
    text = re.sub(r"^upstream \w+ \{.*?^\}\n", "", text, flags=re.M | re.S)
    return text.replace("http://api_pool", "http://api:8000").replace("http://dashboard_pool", "http://dashboard:3000")


def request(port: int, method: str, path: str, headers: dict | None = None, timeout: float = 10):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        body = b"{}" if method == "POST" else None
        h = {"Host": "carlink.test", **(headers or {})}
        if body is not None:
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        text = r.read().decode("utf-8", "replace")
        return r.status, {k.lower(): v for k, v in r.getheaders()}, text
    finally:
        conn.close()


def fields(text: str) -> dict:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


class Stack:
    """A network with the stand-ins and one Carlink nginx in front."""

    def __init__(self, image: str, work: Path):
        self.image, self.work, self.n = image, work, 0
        self.net = f"{NAME}-net"
        for prefix in SUBNETS:
            if docker("network", "create", "--subnet", f"{prefix}.0/24", self.net, check_rc=False).returncode == 0:
                self.prefix = prefix
                break
        else:
            raise RuntimeError(f"no free subnet among {SUBNETS}")
        (work / "stand-in.conf").write_text(STAND_IN, encoding="utf-8")

    def stand_in(self, name: str, ip_last: int, alias: str | None) -> str:
        cname = f"{NAME}-{name}"
        args = ["run", "-d", "--name", cname, "--hostname", name, "--network", self.net,
                "--ip", f"{self.prefix}.{ip_last}"]
        if alias:
            args += ["--network-alias", alias]
        docker(*args, "-v", f"{self.work / 'stand-in.conf'}:/etc/nginx/conf.d/default.conf:ro", self.image)
        return cname

    def nginx(self, conf_text: str, wait: bool = True) -> tuple[str, int]:
        """Carlink's nginx with `conf_text`; with `wait`, once the api and
        the dashboard both answer 200 through it."""
        self.n += 1
        conf = self.work / f"nginx-{self.n}.conf"
        conf.write_text(conf_text, encoding="utf-8")
        cname = f"{NAME}-nginx-{self.n}"
        docker("run", "-d", "--name", cname, "--network", self.net, "-p", "127.0.0.1::80",
               "-v", f"{conf}:/etc/nginx/conf.d/default.conf:ro", self.image)
        port = int(docker("port", cname, "80/tcp").stdout.strip().splitlines()[0].rsplit(":", 1)[1])
        if not wait:
            return cname, port
        for _ in range(60):
            try:
                if request(port, "GET", "/api/health", timeout=2)[0] == 200 \
                        and request(port, "GET", "/login", timeout=2)[0] == 200:
                    return cname, port
            except OSError:
                pass
            time.sleep(0.5)
        logs = docker("logs", cname, check_rc=False)
        raise RuntimeError(f"{cname} never answered /api/health: {(logs.stdout + logs.stderr)[-600:]}")

    def nginx_t(self, conf_text: str) -> subprocess.CompletedProcess:
        conf = self.work / "nginx-t.conf"
        conf.write_text(conf_text, encoding="utf-8")
        return docker("run", "--rm", "--network", self.net, "-v", f"{conf}:/etc/nginx/conf.d/default.conf:ro",
                      self.image, "nginx", "-t", "-q", check_rc=False)

    def remove(self, cname: str) -> None:
        docker("rm", "-f", cname, check_rc=False)

    def close(self) -> None:
        names = docker("ps", "-aq", "--filter", f"name={NAME}", check_rc=False).stdout.split()
        if names:
            docker("rm", "-f", *names, check_rc=False)
        docker("network", "rm", self.net, check_rc=False)


def routes(port: int, form: str) -> None:
    for method, path, upstream, want in ROUTES:
        status, _, text = request(port, method, path)
        got = fields(text)
        if upstream is None:
            check(status == want and "uri" not in got, f"{form}: {method} {path} -> {want} from nginx itself",
                  f"{status} {got}")
        else:
            port_want = "8000" if upstream == "api" else "3000"
            check(status == 200 and got.get("port") == port_want and got.get("uri") == want
                  and got.get("host") == "carlink.test",
                  f"{form}: {method} {path} -> {upstream} {want} (Host passed on)",
                  f"{status} {got}")


def client_address(port: int) -> None:
    # One made-up visitor per route, so nginx's own request limits (shared
    # by the sign-in and link routes, per address) never come into it.
    for i, path in enumerate(("/api/auth/login", "/api/auth/signup", "/api/auth/links/accept", "/api/auth/password")):
        me = f"198.51.100.{10 + i}"
        cases = [
            ({"X-Forwarded-For": me}, "the address the host nginx appended"),
            ({"X-Forwarded-For": f"203.0.113.66, {me}"},
             "a visitor's own X-Forwarded-For entry before it is skipped (can't dodge the limit)"),
            ({"X-Forwarded-For": f"198.51.100.99, {me}"},
             "naming someone else's address in X-Forwarded-For doesn't count against them"),
            ({"X-Forwarded-For": f"172.20.0.5, {me}"}, "an entry that looks like Docker's network is skipped too"),
            ({"X-Forwarded-For": me, "X-Real-IP": "203.0.113.99"}, "a visitor's own X-Real-IP is overwritten"),
        ]
        for headers, why in cases:
            status, _, text = request(port, "POST", path, headers)
            got = fields(text).get("real_ip")
            check(status == 200 and got == me, f"POST {path}: X-Real-IP {me}: {why}", f"{status} {got!r}")
    status, _, text = request(port, "POST", "/api/auth/login", {"X-Real-IP": "203.0.113.99"})
    got = fields(text).get("real_ip", "")
    check(status == 200 and re.fullmatch(r"(127|172)\.\d+\.\d+\.\d+", got),
          "with no X-Forwarded-For (no host nginx in front): the connecting address, not the visitor's X-Real-IP",
          repr(got))


def robots(port: int) -> None:
    status, headers, text = request(port, "GET", "/robots.txt")
    check(status == 200 and text == "User-agent: *\nDisallow: /\n" and headers.get("content-type", "").startswith(
        "text/plain"), "/robots.txt: 200 text/plain, Disallow: / (nginx's own, not the dashboard's /login)",
        f"{status} {headers.get('content-type')!r} {text[:80]!r}")
    for method, path in (("GET", "/robots.txt"), ("GET", "/login"), ("GET", "/api/health"),
                         ("POST", "/api/auth/login"), ("GET", "/files/incidents/2026/abc/p1.jpg"),
                         ("GET", "/files/incidents/2026/abc/report_v1.pdf"), ("GET", "/files/intake/d1/p.jpg"),
                         ("GET", "/_next/static/chunks/a.js"), ("GET", "/assets/vehicles/sedan.v2.glb"),
                         ("GET", "/reports/abc/download"), ("GET", "/files/carlink.db"),
                         ("GET", "/api/catalogue-worker/claim")):
        status, headers, _ = request(port, method, path)
        tag = headers.get("x-robots-tag", "")
        check("noindex" in tag and "nofollow" in tag, f"{method} {path} ({status}): X-Robots-Tag {tag!r}")


def moved_api(stack: Stack, conf_text: str, form: str, first: int, want_new: bool) -> None:
    """The api leaves; another container takes its address; the api comes
    back at a new one. nginx is not restarted."""
    old = stack.stand_in(f"api-{form}-old", first, "api")
    cname, port = stack.nginx(conf_text)
    who = fields(request(port, "GET", "/api/health")[2]).get("who")
    check(who == f"api-{form}-old", f"{form}: nginx reaches the api at .{first}", repr(who))
    stack.remove(old)
    stack.stand_in(f"filler-{form}", first, None)
    stack.stand_in(f"api-{form}-new", first + 1, "api")
    start, seen = time.monotonic(), None
    while time.monotonic() - start < 25:
        try:
            seen = fields(request(port, "GET", "/api/health", timeout=5)[2]).get("who")
        except OSError as exc:
            seen = f"no answer ({type(exc).__name__})"
        if seen == f"api-{form}-new":
            break
        time.sleep(0.5)
    took = time.monotonic() - start
    restarts = docker("inspect", "-f", "{{.RestartCount}}", cname).stdout.strip()
    if want_new:
        check(seen == f"api-{form}-new" and restarts == "0",
              f"{form}: the api at a NEW address (.{first + 1}) is reached in {took:.1f} s, nginx not restarted",
              f"last answer from {seen!r}, restarts {restarts}")
        dash = fields(request(port, "GET", "/login")[2]).get("port")
        check(dash == "3000", f"{form}: the dashboard still answers", repr(dash))
    else:
        check(seen == f"filler-{form}",
              f"{form}: still sends to the OLD address after {took:.0f} s (what the resolver fixes:"
              " this check can tell the two apart)", f"last answer from {seen!r}")
    for name in (cname, f"{NAME}-filler-{form}", f"{NAME}-api-{form}-new"):
        stack.remove(name)


def no_api_at_start(stack: Stack, conf_text: str) -> None:
    cname, port = stack.nginx(conf_text, wait=False)
    first = None
    for _ in range(30):  # nginx's own start: a few hundred ms
        try:
            first = request(port, "GET", "/api/health", timeout=2)[0]
            break
        except OSError:
            time.sleep(0.5)
    time.sleep(2)  # past the first look-up: still no api, so still 502
    try:
        status = request(port, "GET", "/api/health", timeout=5)[0]
        dash = request(port, "GET", "/login", timeout=5)[0]
    except OSError as exc:
        status = dash = f"no answer ({type(exc).__name__})"
    running = docker("inspect", "-f", "{{.State.Running}} {{.RestartCount}}", cname).stdout.strip()
    check(first == 502 and status == 502 and dash == 200 and running == "true 0",
          "now: with no api container, nginx starts and keeps running; /api/health 502, the dashboard 200",
          f"first {first}, then {status}, dashboard {dash}, running/restarts {running!r}")
    api = stack.stand_in("api-late", 50, "api")
    start, status = time.monotonic(), None
    while time.monotonic() - start < 15:
        try:
            status = request(port, "GET", "/api/health", timeout=5)[0]
        except OSError as exc:
            status = f"no answer ({type(exc).__name__})"
        if status == 200:
            break
        time.sleep(0.5)
    took = time.monotonic() - start
    running = docker("inspect", "-f", "{{.State.Running}} {{.RestartCount}}", cname).stdout.strip()
    check(status == 200 and running == "true 0",
          f"now: the api starts: /api/health 200 after {took:.1f} s (15 s at most), nginx not restarted",
          f"last {status}, running/restarts {running!r}")
    for name in (cname, api):
        stack.remove(name)


def main() -> int:
    if shutil.which("docker") is None or docker("version", check_rc=False).returncode != 0:
        if os.environ.get("CI") == "true":
            print("FAIL: Docker is needed in CI (the nginx job)")
            return 1
        print("SKIP: no Docker here (CI's nginx job runs this)")
        return 0
    image = pinned_image()
    text = CONF.read_text(encoding="utf-8")
    old_form = fixed_host_form(text)
    print(f"image {image}")
    work = Path(tempfile.mkdtemp(prefix="nginx-live-"))
    stack = None
    try:
        docker("pull", "-q", image)
        stack = Stack(image, work)
        dash = stack.stand_in("dashboard", 20, "dashboard")
        api = stack.stand_in("api", 10, "api")

        print("\n1. nginx -t")
        for form, conf in (("infra/nginx.conf", text), ("the fixed-host form of before", old_form)):
            r = stack.nginx_t(conf)
            check(r.returncode == 0, f"{form}: nginx -t passes", (r.stdout + r.stderr)[-600:])
        check(not re.search(r"^(resolver|upstream)\b", old_form, re.M)
              and not re.search(r"^\s*proxy_pass\s+http://\w+_pool", old_form, re.M),
              "the form of before: no resolver, no upstream groups, fixed hosts in every proxy_pass")

        for form, conf in (("now", text), ("before", old_form)):
            print(f"\n2. every route ({form})")
            cname, port = stack.nginx(conf)
            routes(port, form)
            if form == "now":
                print("\n3. the real client address (now)")
                client_address(port)
                print("\n4. robots (now)")
                robots(port)
            stack.remove(cname)
        stack.remove(api)

        print("\n5. the api restarts at a new address")
        moved_api(stack, text, "now", 30, want_new=True)
        moved_api(stack, old_form, "before", 40, want_new=False)

        print("\n6. nginx starts while there is no api")
        no_api_at_start(stack, text)
        stack.remove(dash)
    except Exception as exc:  # a crash is a failure, not a pass
        import traceback
        traceback.print_exc()
        FAILURES.append(f"crashed: {type(exc).__name__}: {exc}")
    finally:
        if stack is not None:
            stack.close()
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
