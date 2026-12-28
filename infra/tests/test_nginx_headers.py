#!/usr/bin/env python3
"""Every answer from Carlink's nginx carries the browser security headers.

    python infra/tests/test_nginx_headers.py      (needs PyYAML for part 4)

Security review M6. infra/nginx.conf is the compose nginx container's config
(production and staging mount the same file; the host nginx in
infra/host-nginx/ is shared with other apps and is not touched). Checked
offline, from the repo's files only:

1. THE FILE PARSES: nginx's syntax (blocks, statements ending in ";",
   quotes, comments), so a typo fails here before deploy.sh's nginx -t.
2. EVERY LOCATION GETS THE SIX HEADERS. nginx's rule: a location that has
   add_header lines of its own inherits none of the server's. The effective
   add_header set of the server and of every location (nested ones too) is
   worked out with that rule, and each must hold the six SECURITY HEADERS
   with "always" (so errors carry them too) and the server's exact values.
3. THE VALUES. HSTS modest (a day to a year), no includeSubDomains or
   preload (the parent sslip.io name is shared); nosniff; X-Frame-Options
   the same as the host nginx's (a conflicting pair would mean none);
   Referrer-Policy strict-origin-when-cross-origin unless the page sent its
   own; Permissions-Policy denying microphone and location but never the
   camera for the site itself (phones take photos); the CSP REPORT-ONLY,
   with what M6 asks and what the built dashboard needs, reporting to
   /api/csp-report, and nothing that opens it wide; server_tokens off.
4. STAGING GETS THEM TOO: the staging stack's nginx mounts this same file.
5. THE REPORT ROUTE is an exact location, rate-limited by its own zone,
   at most 8 KB, proxied to the api's public /csp-report, whose own limit
   is no bigger.
"""
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CONF = REPO / "infra" / "nginx.conf"
HOST_CONFS = sorted((REPO / "infra" / "host-nginx").glob("*.conf"))
FAILURES: list[str] = []
PASSED = [0]

SECURITY = ("strict-transport-security", "x-content-type-options", "x-frame-options", "referrer-policy",
            "permissions-policy", "content-security-policy-report-only")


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
    check(all(d.name in ("limit_req_zone", "map", "server") for d in top),
          "at the top (nginx's http level): only limit_req_zone, map and the server",
          repr([d for d in top if d.name not in ("limit_req_zone", "map", "server")]))
    return top, servers[0]


def every_location(top: list[Directive], server: Directive) -> None:
    print("\n2. the six headers on every answer (nginx drops inherited add_header in a location with its own)")
    variables = maps(top)
    own = by_name(headers_of(server.block))
    check(set(SECURITY) <= set(own), "the server has all six", f"missing {sorted(set(SECURITY) - set(own))}")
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
        check(not missing and not different, f"{where}: all six, as the server's",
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
    check(body.get("proxy_pass") == ["http://api:8000/csp-report"], "proxied to the api's /csp-report",
          repr(body.get("proxy_pass")))
    middleware = (REPO / "apps/bot-service/app/auth/middleware.py").read_text(encoding="utf-8")
    check(re.search(r'^CSP_REPORT_PATH = "/csp-report"$', middleware, re.M),
          "the api's middleware lets /csp-report through without a session (CSP_REPORT_PATH)")
    route = (REPO / "apps/bot-service/app/api/csp_report.py").read_text(encoding="utf-8")
    m = re.search(r"^MAX_BODY = (\d+) \* 1024$", route, re.M)
    check(m and int(m.group(1)) <= int(size[:-1] or 0), "the api's own body limit is no bigger",
          m.group(0) if m else "MAX_BODY not found")


def main() -> int:
    try:
        top, server = load()
    except (ParseError, OSError) as exc:
        print(f"    FAIL infra/nginx.conf: {exc}")
        print(f"\n{PASSED[0]} passed, 1 failed")
        return 1
    for section in (lambda: every_location(top, server), lambda: values(top, server), staging,
                    lambda: report_route(top, server)):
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
