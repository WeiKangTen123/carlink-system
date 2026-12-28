#!/usr/bin/env python3
"""Every answer from Carlink's nginx carries the browser security headers,
finds the api and the dashboard again after they restart, and passes each
route on as before.

    python infra/tests/test_nginx_headers.py      (needs PyYAML for part 4)

Security review M6. infra/nginx.conf is the compose nginx container's config
(production and staging mount the same file; the host nginx in
infra/host-nginx/ is shared with other apps and is not touched). Checked
offline, from the repo's files only:

1. THE FILE PARSES: nginx's syntax (blocks, statements ending in ";",
   quotes, comments), so a typo fails here before deploy.sh's nginx -t.
2. EVERY LOCATION GETS THE SEVEN HEADERS. nginx's rule: a location that has
   add_header lines of its own inherits none of the server's. The effective
   add_header set of the server and of every location (nested ones too) is
   worked out with that rule, and each must hold the seven SECURITY HEADERS
   (the six of M6 and X-Robots-Tag) with "always" (so errors carry them too)
   and the server's exact values.
3. THE VALUES. HSTS modest (a day to a year), no includeSubDomains or
   preload (the parent sslip.io name is shared); nosniff; X-Frame-Options
   the same as the host nginx's (a conflicting pair would mean none);
   Referrer-Policy strict-origin-when-cross-origin unless the page sent its
   own; Permissions-Policy denying microphone and location but never the
   camera for the site itself (phones take photos); the CSP REPORT-ONLY,
   with what M6 asks and what the built dashboard needs, reporting to
   /api/csp-report, and nothing that opens it wide; server_tokens off;
   X-Robots-Tag noindex, nofollow, the same as the host nginx's if it sends
   one.
4. STAGING GETS THEM TOO: the staging stack's nginx mounts this same file.
5. THE REPORT ROUTE is an exact location, rate-limited by its own zone,
   at most 8 KB, proxied to the api's public /csp-report, whose own limit
   is no bigger.
6. THE RESOLVER AND THE ROUTES (QA-G11-17). A resolver (Docker's DNS,
   127.0.0.11, re-checked every 30 s at most, no IPv6) at the http level,
   and every proxy_pass through an upstream group whose one server has
   "resolve" -- never a fixed host, which nginx looks up once, when it
   starts. Every location sends the same path and query to the same upstream
   as before (a table: production's routes with the host swapped for the
   group); a location added, dropped or changed fails here until the table
   says so. infra/tests/test_nginx_live.py runs the file in the real nginx.
7. THE REAL CLIENT ADDRESS (S-L4). The api's sign-in limits count per
   address, so it must get the visitor's, never one proxy address for
   everyone: the host nginx sites append the visitor's address to
   X-Forwarded-For; this nginx takes the last address no proxy of ours
   added (realip, recursive, trusting only this machine and Docker's
   private ranges -- all three, the same as the api's _PROXY_NETWORKS, so a
   compose network Docker numbers from 192.168.x still works), and every
   /api route sets X-Real-IP to it, over whatever a visitor sent.
8. ROBOTS (QA-G13-15): /robots.txt, answered by nginx itself, disallows
   everything, for both stacks.
"""
import ipaddress
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CONF = REPO / "infra" / "nginx.conf"
CLIENT_IP_CODE = REPO / "apps" / "bot-service" / "app" / "api" / "auth.py"
HOST_CONFS = sorted((REPO / "infra" / "host-nginx").glob("*.conf"))
FAILURES: list[str] = []
PASSED = [0]

SECURITY = ("strict-transport-security", "x-content-type-options", "x-frame-options", "referrer-policy",
            "permissions-policy", "content-security-policy-report-only", "x-robots-tag")
TOP_LEVEL = ("resolver", "resolver_timeout", "upstream", "limit_req_zone", "map", "server")

# Where each location sends a request (QA-G11-17): production's routes up to
# the resolver change, with "api:8000" and "dashboard:3000" swapped for the
# upstream groups and nothing else -- a prefix location's path part replaces
# the prefix, one without a path passes the request's own, and the one with
# variables builds the path and must carry the query ($is_args$args).
ROUTES = {
    r"location ~ ^/reports/([^/]+)/(download|download\.xlsx)$": "http://api_pool/reports/$1/$2$is_args$args",
    "location /assets/": "http://dashboard_pool/assets/",
    "location /_next/static/": "http://dashboard_pool/_next/static/",
    "location /": "http://dashboard_pool",
    "location = /api/auth/login": "http://api_pool/auth/login",
    "location = /api/auth/signup": "http://api_pool/auth/signup",
    "location = /api/csp-report": "http://api_pool/csp-report",
    "location ^~ /api/auth/links/": "http://api_pool/auth/links/",
    "location /api/": "http://api_pool/",
    "location ^~ /files/incidents/": "http://api_pool/files/incidents/",
    r"location ^~ /files/incidents/ > location ~* \.pdf$": "http://api_pool",
    "location ^~ /files/intake/": "http://api_pool/files/intake/",
}
# Answered by nginx itself, never proxied.
ANSWERED = {
    "location = /robots.txt": ["200", "User-agent: *nDisallow: /n"],  # the parser drops the backslashes
    "location ^~ /api/catalogue-worker/": ["404"],
    "location /files/": ["404"],
}
UPSTREAMS = {"api_pool": "api:8000", "dashboard_pool": "dashboard:3000"}


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


# ------------------------------------------------------------------ parsing


class ParseError(Exception):
    pass


class Directive:
    def __init__(self, name: str, args: list[str], block, line: int):
        self.name, self.args, self.block, self.line = name, args, block, line

    def __repr__(self) -> str:
        return f"{self.name} {' '.join(self.args)} (line {self.line})"


def tokens(text: str):
    """(token, line, quoted) for nginx's syntax: words, quoted strings,
    "{", "}" and ";"; comments dropped."""
    i, line, n = 0, 1, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif c.isspace():
            i += 1
        elif c == "#":
            while i < n and text[i] != "\n":
                i += 1
        elif c in "{};":
            yield c, line, False
            i += 1
        elif c in "\"'":
            j, out = i + 1, []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    out.append(text[j + 1])
                    j += 2
                    continue
                if text[j] == "\n":
                    line += 1
                out.append(text[j])
                j += 1
            if j >= n:
                raise ParseError(f"line {line}: unclosed quote")
            yield "".join(out), line, True
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in "{};\"'#":
                j += 1
            yield text[i:j], line, False
            i = j


def parse(text: str) -> list[Directive]:
    stack: list[list[Directive]] = [[]]
    words: list[str] = []
    start = 0
    opened: list[int] = []
    for tok, line, quoted in tokens(text):
        if not quoted and tok == ";":
            if not words:
                raise ParseError(f"line {line}: an empty statement")
            stack[-1].append(Directive(words[0], words[1:], None, start))
            words = []
        elif not quoted and tok == "{":
            if not words:
                raise ParseError(f"line {line}: a block without a name")
            block: list[Directive] = []
            stack[-1].append(Directive(words[0], words[1:], block, start))
            stack.append(block)
            opened.append(line)
            words = []
        elif not quoted and tok == "}":
            if words:
                raise ParseError(f"line {line}: '{' '.join(words)}' is missing its ';'")
            if len(stack) == 1:
                raise ParseError(f"line {line}: a '}}' with no block open")
            stack.pop()
            opened.pop()
        else:
            if not words:
                start = line
            words.append(tok)
    if words:
        raise ParseError(f"'{' '.join(words)}' is missing its ';' at the end")
    if len(stack) != 1:
        raise ParseError(f"the block opened on line {opened[-1]} is never closed")
    return stack[0]


def headers_of(block: list[Directive]) -> list[Directive]:
    return [d for d in block if d.name == "add_header"]


def effective(block: list[Directive], inherited: list[Directive]) -> list[Directive]:
    """nginx's add_header inheritance: a level's own lines, else its parent's."""
    own = headers_of(block)
    return own if own else inherited


def walk_locations(block: list[Directive], inherited: list[Directive], path: str = ""):
    """(where, the location's directives, its effective add_header lines) for
    every location, nested ones included."""
    for d in block:
        if d.name == "location" and d.block is not None:
            where = f"{path} > location {' '.join(d.args)}" if path else f"location {' '.join(d.args)}"
            eff = effective(d.block, inherited)
            yield where, d, eff
            yield from walk_locations(d.block, eff, where)


def by_name(lines: list[Directive]) -> dict[str, Directive]:
    return {d.args[0].lower(): d for d in lines if d.args}


def maps(top: list[Directive]) -> dict[str, dict[str, str]]:
    """{"$variable": {source value: result}} of the http-level map blocks."""
    out = {}
    for d in top:
        if d.name == "map" and d.block is not None and len(d.args) == 2:
            out[d.args[1]] = {e.name: (e.args[0] if e.args else "") for e in d.block}
    return out


def value_of(header: Directive, variables: dict[str, dict[str, str]]) -> str:
    """The header's value, a map variable taken at its default."""
    raw = header.args[1] if len(header.args) > 1 else ""
    if raw.startswith("$") and raw in variables:
        return variables[raw].get("default", "")
    return raw


def https_hosts(sources: list[str]) -> set[str]:
    """The hosts of a directive's https:// sources, parsed as URLs."""
    hosts = set()
    for source in sources:
        parts = urlsplit(source)
        if parts.scheme == "https" and parts.hostname:
            hosts.add(parts.hostname)
    return hosts


def csp_directives(policy: str) -> dict[str, list[str]]:
    out = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            out[words[0].lower()] = words[1:]
    return out


# ------------------------------------------------------------------ sections


def load() -> tuple[list[Directive], Directive]:
    print("\n1. infra/nginx.conf parses")
    text = CONF.read_text(encoding="utf-8")
    top = parse(text)
    servers = [d for d in top if d.name == "server"]
    check(len(servers) == 1, "one server block", repr(servers))
    check(all(d.name in TOP_LEVEL for d in top),
          "at the top (nginx's http level): only the resolver, upstream groups, limit_req_zone, map and the server",
          repr([d for d in top if d.name not in TOP_LEVEL]))
    return top, servers[0]


def every_location(top: list[Directive], server: Directive) -> None:
    print("\n2. the seven headers on every answer (nginx drops inherited add_header in a location with its own)")
    variables = maps(top)
    own = by_name(headers_of(server.block))
    check(set(SECURITY) <= set(own), "the server has all seven", f"missing {sorted(set(SECURITY) - set(own))}")
    check(all(own[h].args[-1] == "always" for h in SECURITY if h in own),
          "...each with 'always' (errors and 404s too)")
    locations = list(walk_locations(server.block, headers_of(server.block)))
    check(len(locations) >= 14, f"{len(locations)} locations found, nested ones included")
    with_own = [w for w, d, _ in locations if headers_of(d.block)]
    check(len(with_own) >= 4, f"{len(with_own)} of them have add_header lines of their own (Cache-Control)",
          "; ".join(with_own))
    for where, d, eff in locations:
        got = by_name(eff)
        missing = [h for h in SECURITY if h not in got]
        different = [h for h in SECURITY if h in got and (got[h].args != own[h].args)]
        check(not missing and not different, f"{where}: all seven, as the server's",
              f"missing {missing}, different {different}")
    for name in ("$carlink_csp", "$carlink_permissions", "$carlink_referrer_policy"):
        check(name in variables and "default" in variables[name], f"map {name} is defined, with a default")


def values(top: list[Directive], server: Directive) -> None:
    print("\n3. the values")
    variables = maps(top)
    own = by_name(headers_of(server.block))

    hsts = value_of(own["strict-transport-security"], variables) if "strict-transport-security" in own else ""
    age = re.fullmatch(r"max-age=(\d+)", hsts.strip())
    check(age and 86400 <= int(age.group(1)) <= 31536000,
          f"HSTS '{hsts}': max-age from a day to a year, nothing else", hsts)
    check("includesubdomains" not in hsts.lower() and "preload" not in hsts.lower(),
          "HSTS: no includeSubDomains, no preload (the parent sslip.io name isn't ours)")
    check(value_of(own.get("x-content-type-options"), variables).lower() == "nosniff"
          if "x-content-type-options" in own else False, "X-Content-Type-Options nosniff")

    xfo = value_of(own["x-frame-options"], variables).upper() if "x-frame-options" in own else ""
    check(xfo == "SAMEORIGIN", "X-Frame-Options SAMEORIGIN", xfo)
    for host in HOST_CONFS:
        theirs = re.findall(r"add_header\s+X-Frame-Options\s+\"?([A-Za-z-]+)\"?", host.read_text(encoding="utf-8"))
        check(all(v.upper() == xfo for v in theirs),
              f"...the same as the host nginx's in {host.name} (two different values would mean none)", repr(theirs))

    ref = variables.get("$carlink_referrer_policy", {})
    check(ref.get("default") == "" and ref.get("") == "strict-origin-when-cross-origin",
          "Referrer-Policy strict-origin-when-cross-origin, left out when the page sent its own (/invite)", repr(ref))
    check(own.get("referrer-policy") is not None and own["referrer-policy"].args[1] == "$carlink_referrer_policy",
          "...the header uses that map")
    for host in HOST_CONFS:
        theirs = re.findall(r"^\s*add_header\s+Referrer-Policy\b", host.read_text(encoding="utf-8"), re.M)
        check(not theirs, f"...and the host nginx's {host.name} adds none (browsers obey the last one: it would"
              " override /invite's no-referrer)", repr(theirs))
    map_source = [d.args[0] for d in top if d.name == "map" and d.args[1:] == ["$carlink_referrer_policy"]]
    check(map_source == ["$upstream_http_referrer_policy"], "...keyed on the upstream's own Referrer-Policy",
          repr(map_source))

    perms = value_of(own["permissions-policy"], variables) if "permissions-policy" in own else ""
    features = dict(p.strip().split("=", 1) for p in perms.split(",") if "=" in p)
    for feature in ("microphone", "geolocation", "payment", "usb"):
        check(features.get(feature) == "()", f"Permissions-Policy: {feature}=() (nothing here uses it)",
              repr(features.get(feature)))
    check(features.get("camera") in ("(self)", "self"), "Permissions-Policy: camera for this site only, never ()"
          " -- phones take the photos", repr(features.get("camera")))

    check("content-security-policy" not in own, "no enforcing Content-Security-Policy yet (report-only first)")
    csp = value_of(own["content-security-policy-report-only"], variables) \
        if "content-security-policy-report-only" in own else ""
    d = csp_directives(csp)
    want = {
        "default-src": ["'self'"],
        "object-src": ["'none'"],
        "base-uri": ["'self'"],
        "frame-ancestors": ["'self'"],
        "form-action": ["'self'"],
        "connect-src": ["'self'"],
    }
    for name, sources in want.items():
        check(d.get(name) == sources, f"CSP {name} {' '.join(sources)} (M6)", repr(d.get(name)))
    check({"'self'", "blob:", "data:"} <= set(d.get("img-src", [])), "CSP img-src 'self' blob: data: (photo previews)",
          repr(d.get("img-src")))
    check({"'self'", "'unsafe-inline'", "'wasm-unsafe-eval'"} <= set(d.get("script-src", [])),
          "CSP script-src: Next's inline page data, and WebAssembly for the 3D viewer's meshopt decoder",
          repr(d.get("script-src")))
    check("'unsafe-inline'" in d.get("style-src", [])
          and not https_hosts(d.get("style-src", []))
          and d.get("font-src") == ["'self'"],
          "CSP style-src / font-src: inline style attributes; fonts from this site only (self-hosted since"
          " QA-G12-12: no Google Fonts host)", f"style-src {d.get('style-src')!r}, font-src {d.get('font-src')!r}")
    check("blob:" in d.get("frame-src", []), "CSP frame-src blob: (the PDF preview)", repr(d.get("frame-src")))
    check(d.get("report-uri") == ["/api/csp-report"], "CSP reports to /api/csp-report", repr(d.get("report-uri")))
    every = [s for sources in d.values() for s in sources]
    wide = [s for s in every if s in ("*", "'unsafe-eval'", "http:", "https:", "data:*") or s.startswith("*")]
    check(not wide, "CSP: no wildcard, scheme-wide source or 'unsafe-eval'", repr(wide))
    check("data:" not in d.get("script-src", []) and "blob:" not in d.get("script-src", []),
          "CSP script-src: no data: or blob: scripts")

    tokens_off = [x for x in server.block if x.name == "server_tokens"]
    check([x.args for x in tokens_off] == [["off"]], "server_tokens off (nginx's version not shown)")

    robots = value_of(own["x-robots-tag"], variables) if "x-robots-tag" in own else ""
    words = {w.strip().lower() for w in robots.split(",")}
    check({"noindex", "nofollow"} <= words, f"X-Robots-Tag '{robots}': noindex and nofollow (QA-G13-15)", robots)
    for host in HOST_CONFS:
        theirs = re.findall(r'add_header\s+X-Robots-Tag\s+"([^"]*)"', host.read_text(encoding="utf-8"))
        check(all(v == robots for v in theirs),
              f"...the same as the host nginx's in {host.name}, if it sends one (staging's: then one value twice)",
              repr(theirs))


def staging() -> None:
    print("\n4. staging's nginx mounts the same file")
    try:
        import compose_render as cr
    except ImportError as exc:
        check(False, "compose_render imports (PyYAML installed?)", str(exc))
        return
    if cr.yaml is None:
        check(False, "PyYAML is installed (pip install pyyaml)")
        return
    files = ["infra/docker-compose.prod.yml", "infra/docker-compose.staging.yml", "infra/docker-compose.ai-shared.yml"]
    env = cr.read_env_file(REPO / "infra" / "staging.env.example")
    env["GEMINI_API_KEY"] = "placeholder-gemini-key"
    mount = "bind:<repo>/infra/nginx.conf:/etc/nginx/conf.d/default.conf:ro"
    texts = [(f, (REPO / f).read_text(encoding="utf-8")) for f in files]
    st = cr.render(texts, env)
    prod = cr.render(texts[:1], dict(cr.PROD_ENV_DEFAULTS))
    check(st["services"]["nginx"].get("volumes") == [mount], "staging: nginx mounts infra/nginx.conf, read-only",
          repr(st["services"]["nginx"].get("volumes")))
    check(prod["services"]["nginx"].get("volumes") == [mount], "production: the same file",
          repr(prod["services"]["nginx"].get("volumes")))


def report_route(top: list[Directive], server: Directive) -> None:
    print("\n5. /api/csp-report: exact, rate-limited, small, to the api's public route")
    zones = [d for d in top if d.name == "limit_req_zone" and "zone=carlink_csp:1m" in d.args]
    check(len(zones) == 1, "its own limit_req_zone carlink_csp", repr(zones))
    loc = [d for d in server.block if d.name == "location" and d.args == ["=", "/api/csp-report"]]
    if not check(len(loc) == 1, "location = /api/csp-report (exact: wins over /api/)"):
        return
    body = {d.name: d.args for d in loc[0].block}
    check(body.get("limit_req", [""])[0] == "zone=carlink_csp", "limit_req zone=carlink_csp", repr(body.get("limit_req")))
    check(body.get("limit_req_status") == ["429"], "429 when over it")
    size = body.get("client_max_body_size", [""])[0].lower()
    check(re.fullmatch(r"\d+k", size) and int(size[:-1]) <= 8, f"client_max_body_size {size} (8k at most)")
    check(body.get("proxy_pass") == ["http://api_pool/csp-report"], "proxied to the api's /csp-report",
          repr(body.get("proxy_pass")))
    middleware = (REPO / "apps/bot-service/app/auth/middleware.py").read_text(encoding="utf-8")
    check(re.search(r'^CSP_REPORT_PATH = "/csp-report"$', middleware, re.M),
          "the api's middleware lets /csp-report through without a session (CSP_REPORT_PATH)")
    route = (REPO / "apps/bot-service/app/api/csp_report.py").read_text(encoding="utf-8")
    m = re.search(r"^MAX_BODY = (\d+) \* 1024$", route, re.M)
    check(m and int(m.group(1)) <= int(size[:-1] or 0), "the api's own body limit is no bigger",
          m.group(0) if m else "MAX_BODY not found")


def proxy_pass_of(block: list[Directive]) -> list[str]:
    return [" ".join(d.args) for d in block if d.name == "proxy_pass"]


def resolver_and_routes(top: list[Directive], server: Directive) -> None:
    print("\n6. the resolver, and every route as before (QA-G11-17)")
    resolvers = [d for d in top if d.name == "resolver"]
    check(len(resolvers) == 1, "one resolver, at the http level (where upstream groups look for it)", repr(resolvers))
    inner = [where for where, d, _ in walk_locations(server.block, [])
             if any(x.name == "resolver" for x in d.block)]
    inner += ["server"] if any(x.name == "resolver" for x in server.block) else []
    check(not inner, "...and none in the server or a location (one place to change it)", repr(inner))
    args = resolvers[0].args if resolvers else []
    check(args[:1] == ["127.0.0.11"], "Docker's own DNS on the compose network (127.0.0.11)", repr(args))
    valid = [a for a in args if a.startswith("valid=")]
    m = re.fullmatch(r"valid=(\d+)s", valid[0]) if len(valid) == 1 else None
    check(m and 1 <= int(m.group(1)) <= 30, "addresses re-checked every 30 s at most (valid=)", repr(valid))
    check("ipv6=off" in args, "ipv6=off (the compose network has no IPv6 addresses)", repr(args))
    timeouts = [d.args for d in top if d.name == "resolver_timeout"]
    m = re.fullmatch(r"(\d+)s", timeouts[0][0]) if len(timeouts) == 1 and len(timeouts[0]) == 1 else None
    check(m and 1 <= int(m.group(1)) <= 10, "resolver_timeout 10 s at most, at the http level (a failed look-up is"
          " tried again after it; the default is 30 s)", repr(timeouts))

    groups = {d.args[0]: d for d in top if d.name == "upstream" and d.block is not None and len(d.args) == 1}
    check(set(groups) == set(UPSTREAMS), f"upstream groups {sorted(UPSTREAMS)}", repr(sorted(groups)))
    for name, host in UPSTREAMS.items():
        body = groups[name].block if name in groups else []
        zones = [d.args for d in body if d.name == "zone"]
        check(len(zones) == 1 and len(zones[0]) == 2 and zones[0][0] == name,
              f"{name}: in shared memory (zone {name} <size>), which \"resolve\" needs", repr(zones))
        servers = [d.args for d in body if d.name == "server"]
        check(len(servers) == 1 and servers[0][0] == host and "resolve" in servers[0][1:],
              f"{name}: one server, {host}, looked up again while nginx runs (resolve)", repr(servers))
        check(len(servers) == 1 and "max_fails=0" in servers[0][1:],
              f"{name}: max_fails=0 (a failed try never sets the one server aside)", repr(servers))
        others = [d.name for d in body if d.name not in ("zone", "server")]
        check(not others, f"{name}: nothing else in the group", repr(others))

    seen = {}
    for where, d, _ in walk_locations(server.block, []):
        seen[where] = d
    for where, d in seen.items():
        passes = proxy_pass_of(d.block)
        if where in ROUTES:
            check(passes == [ROUTES[where]], f"{where} -> {ROUTES[where]}", f"found {passes}")
        elif where in ANSWERED:
            returns = [x.args for x in d.block if x.name == "return"]
            check(not passes and returns == [ANSWERED[where]], f"{where}: answered by nginx ({ANSWERED[where][0]}),"
                  " never proxied", f"proxy_pass {passes}, return {returns}")
        else:
            check(False, f"{where}: a location not in the table (ROUTES / ANSWERED): say where it goes",
                  f"proxy_pass {passes}")
    missing = sorted((set(ROUTES) | set(ANSWERED)) - set(seen))
    check(not missing, "every route in the table is still there", repr(missing))

    every = [(where, p) for where, d in seen.items() for p in proxy_pass_of(d.block)]
    fixed = [(w, p) for w, p in every if urlsplit(p).netloc not in UPSTREAMS]
    check(not fixed, "no proxy_pass names a host itself (nginx would look it up once, at start)", repr(fixed))
    lost = [(w, p) for w, p in every if "$" in p and "$is_args$args" not in p]
    check(not lost, "a proxy_pass that builds its path from variables passes the query on ($is_args$args)",
          repr(lost))


def real_client_address(top: list[Directive], server: Directive) -> None:
    print("\n7. the real client address reaches the api, whatever a visitor sends (S-L4)")
    realip_from = sorted(" ".join(d.args) for d in server.block if d.name == "set_real_ip_from")
    check(realip_from == ["10.0.0.0/8", "127.0.0.1", "172.16.0.0/12", "192.168.0.0/16"],
          "realip trusts only this machine and Docker's private ranges, all three (where the host nginx connects"
          " from: Docker moves on to 192.168.x when 172.17-31 are used up)", repr(realip_from))
    api = re.search(r"_PROXY_NETWORKS = tuple\(.*?\(\s*(.*?)\)\)", CLIENT_IP_CODE.read_text(encoding="utf-8"), re.S)
    proxies = [ipaddress.ip_network(n) for n in re.findall(r'"([^"]+)"', api.group(1))] if api else []
    v4 = [n for n in proxies if n.version == 4]
    ours = []
    for t in realip_from:
        try:
            ours.append(ipaddress.ip_network(t))
        except ValueError:
            ours.append(None)
    check(v4 and all(n is not None and any(n.subnet_of(p) for p in v4) for n in ours)
          and all(any(n.subnet_of(p) for p in ours if p is not None) or n.is_loopback for n in v4),
          "...the same ranges the api believes X-Real-IP from (_PROXY_NETWORKS in app/api/auth.py)",
          f"nginx {realip_from}, api {[str(n) for n in v4]}")
    header = [d.args for d in server.block if d.name == "real_ip_header"]
    check(header == [["X-Forwarded-For"]], "...reading X-Forwarded-For, which the host nginx appends to", repr(header))
    recursive = [d.args for d in server.block if d.name == "real_ip_recursive"]
    check(recursive == [["on"]], "...recursively: the last address no trusted proxy added, so a visitor's own"
          " X-Forwarded-For entries are skipped", repr(recursive))
    for where, d, _ in walk_locations(server.block, []):
        passes = proxy_pass_of(d.block)
        if not passes or not urlsplit(passes[0]).netloc == "api_pool" or not where.split()[-1].startswith("/api/"):
            continue
        sets = {(x.args[0].lower(), " ".join(x.args[1:])) for x in d.block if x.name == "proxy_set_header" and x.args}
        check(("x-real-ip", "$remote_addr") in sets,
              f"{where}: X-Real-IP $remote_addr (the realip address, over any X-Real-IP a visitor sent)", repr(sets))
    for host in HOST_CONFS:
        text = host.read_text(encoding="utf-8")
        check(re.search(r"^\s*proxy_set_header\s+X-Forwarded-For\s+\$proxy_add_x_forwarded_for;", text, re.M),
              f"the host nginx's {host.name} appends the visitor's address to X-Forwarded-For"
              " (read-only copy; the live file is the lead's)")
        check(re.search(r"^\s*proxy_pass\s+http://127\.0\.0\.1:808[01];", text, re.M),
              "...and proxies to Carlink's nginx on 127.0.0.1 (a trusted address)")


def robots() -> None:
    print("\n8. /robots.txt keeps search engines out (QA-G13-15)")
    text = CONF.read_text(encoding="utf-8")
    m = re.search(r"location = /robots\.txt \{(.*?)\}", text, re.S)
    body = m.group(1) if m else ""
    check('return 200 "User-agent: *\\nDisallow: /\\n";' in body, "location = /robots.txt answers"
          r' "User-agent: *\nDisallow: /\n"', body.strip()[:200])
    check(re.search(r"^\s*default_type text/plain;", body, re.M), "...as text/plain")
    check(not re.search(r"^\s*add_header", body, re.M), "...with the server's headers (none of its own)")


def main() -> int:
    try:
        top, server = load()
    except (ParseError, OSError) as exc:
        print(f"    FAIL infra/nginx.conf: {exc}")
        print(f"\n{PASSED[0]} passed, 1 failed")
        return 1
    for section in (lambda: every_location(top, server), lambda: values(top, server), staging,
                    lambda: report_route(top, server), lambda: resolver_and_routes(top, server),
                    lambda: real_client_address(top, server), robots):
        try:
            section()
        except Exception as exc:  # a crash is a failure, not a pass
            import traceback
            traceback.print_exc()
            FAILURES.append(f"crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
