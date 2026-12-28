"""The parts of scripts/measure_speed.py (QA card Q3, the speed measurement)
that need no browser and no running stack, so CI keeps them honest:

  - the slowed network and CPU are DevTools' own presets, and the limits are
    the owner's (plan G12: 5 s, 10 s, 200 ms);
  - percentiles, keystrokes from Event Timing entries, the verdicts;
  - the nginx stand-in routes, compresses and caches as infra/nginx.conf
    does (run in-process against a fake upstream);
  - the Google Fonts stand-in and the synthetic photos, and the list
    cases' thumbnails;
  - the dashboard still has every selector the measurement waits for (a
    renamed class would otherwise only show as a time-out on the day it is
    run), and the hatchback is still the biggest 3D model.

    python scripts/test_measure_speed.py

Offline: no Chromium, no servers, no AI; a temp folder for the app's
settings.
"""
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="measure-speed-test-")
# Always this run's own temp folder and a fake key, never what the shell has
# (check_list_thumbnails writes photos into STORAGE_DIR: on a server a
# setdefault would have kept the real one).
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake"

import httpx  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import measure_speed as ms  # noqa: E402

DASHBOARD = REPO / "apps" / "dashboard"


def ok(msg: str) -> None:
    print(f"    ok   {msg}")


def check_presets() -> None:
    print("the slowed network and CPU, and the owner's limits")
    # Chrome's front_end/core/sdk/NetworkManager.ts, "Slow 4G".
    assert ms.SLOW_4G == {"latency_ms": 562.5, "down_bps": 180000.0, "up_bps": 84375.0}, ms.SLOW_4G
    assert ms.CPU_SLOWDOWN == 4
    assert (ms.LIMIT_PAGE_MS, ms.LIMIT_CASE_3D_MS, ms.LIMIT_KEY_MS) == (5000, 10000, 200)
    assert ms.UPLOAD_SETS["main"]["count"] == 40
    assert set(ms.PORTS.values()) >= {18080, 13000}, "the QA card's ports"
    ok("Slow 4G 562.5 ms / 180 kB/s / 84 kB/s, CPU 4x; limits 5 s, 10 s, 200 ms; 40 photos; ports 18080/13000")


def check_numbers() -> None:
    print("percentiles, keystrokes and verdicts")
    assert ms.percentile([], 95) is None
    assert ms.percentile([5.0], 95) == 5.0
    assert ms.percentile([float(i) for i in range(1, 21)], 95) == 19.0
    assert ms.percentile([float(i) for i in range(1, 101)], 50) == 50.0
    entries = [
        {"name": "keydown", "id": 7, "dur": 120}, {"name": "keyup", "id": 7, "dur": 40},
        {"name": "keypress", "id": 7, "dur": 128},
        {"name": "keydown", "id": 9, "dur": 24},
        {"name": "input", "id": 0, "dur": 400},     # no interaction: not a keystroke of its own
        {"name": "click", "id": 11, "dur": 500},    # not a key
    ]
    assert ms.keystroke_durations(entries, 4) == [128.0, 24.0, 16.0, 16.0]
    assert ms.keystroke_durations(entries, 1) == [128.0]
    assert ms.page_verdict([4000, 6000, 4500], [1000], 5000) == "PASS"
    assert ms.page_verdict([5000, 6000, 4500], [1000], 5000) == "FAIL"
    assert ms.page_verdict([], [1000], 5000) == "BLOCKED"
    assert ms.keystroke_verdict([16.0] * 19 + [500.0], 200) == "PASS"
    assert ms.keystroke_verdict([16.0] * 18 + [500.0, 500.0], 200) == "FAIL"
    good = {"photos": 40, "finished": 40, "failed": 0, "progress_seen": True}
    assert ms.upload_verdict(good) == "PASS"
    assert ms.upload_verdict({**good, "failed": 2}) == "FAIL"
    assert ms.upload_verdict({**good, "finished": 39}) == "FAIL"
    assert ms.upload_verdict({**good, "progress_seen": False}) == "FAIL"
    assert ms.upload_verdict({**good, "error": "not finished after 900 s"}) == "FAIL"
    assert ms.upload_verdict({}) == "BLOCKED"
    ok("nearest-rank percentiles; a keystroke = its slowest key event, unreported ones at 16 ms; PASS/FAIL rules")


def check_nginx_stand_in() -> None:
    print("the nginx stand-in follows infra/nginx.conf")
    conf = (REPO / "infra" / "nginx.conf").read_text(encoding="utf-8")
    for location in (r"location ~ ^/reports/([^/]+)/(download|download\.xlsx)$", "location ^~ /api/catalogue-worker/",
                     "location = /api/csp-report", "location /api/", "location ^~ /files/incidents/",
                     "location ^~ /files/intake/", "location /files/", "location /_next/static/"):
        assert location in conf, f"nginx.conf changed: {location!r} -- update measure_speed.route_for"
    listed = set(re.search(r"gzip_types\s+([^;]+);", conf).group(1).split())
    assert listed <= ms.GZIP_TYPES, listed - ms.GZIP_TYPES
    api, dash = "http://api", "http://dash"
    assert ms.route_for("/api/auth/login", api, dash) == (api, "/auth/login")
    assert ms.route_for("/api/csp-report", api, dash) == (api, "/csp-report")
    assert ms.route_for("/api/catalogue-worker/claim", api, dash) == (None, None)
    assert ms.route_for("/reports/abc/download", api, dash) == (api, "/reports/abc/download")
    assert ms.route_for("/reports/abc/download.xlsx", api, dash) == (api, "/reports/abc/download.xlsx")
    assert ms.route_for("/reports/abc", api, dash) == (dash, "/reports/abc")
    assert ms.route_for("/files/incidents/2026/x.jpg", api, dash) == (api, "/files/incidents/2026/x.jpg")
    assert ms.route_for("/files/carlink.db", api, dash) == (None, None)
    assert ms.route_for("/assets/vehicles/sedan.v2.glb", api, dash) == (dash, "/assets/vehicles/sedan.v2.glb")
    assert ms.should_gzip("application/json", None, "gzip, br", 5000)
    assert ms.should_gzip("model/gltf-binary", None, "gzip", 5000)
    assert not ms.should_gzip("application/json", "gzip", "gzip", 5000), "Next already compressed it"
    assert not ms.should_gzip("image/jpeg", None, "gzip", 5000)
    assert not ms.should_gzip("application/json", None, "identity", 5000)
    assert not ms.should_gzip("application/json", None, "gzip", 100)
    assert ms.cache_control_for("/files/incidents/a/report_v1.pdf") == "no-store"
    assert ms.cache_control_for("/files/incidents/a/p.jpg") == "private, max-age=31536000, immutable"
    assert ms.cache_control_for("/files/intake/a/p.jpg") == "private, max-age=3600"
    assert ms.cache_control_for("/reports") is None
    ok("same routes, gzip types and Cache-Control overrides as nginx.conf")

    seen = []

    class Body(httpx.AsyncByteStream):
        """A body that arrives as a stream, as over the network (a bytes
        body is read at once and can't be streamed on)."""

        def __init__(self, data: bytes):
            self.data = data

        async def __aiter__(self):
            yield self.data[: len(self.data) // 2]
            yield self.data[len(self.data) // 2:]

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/health":
            body = json.dumps({"ok": True, "pad": "x" * 3000}).encode()
            return httpx.Response(200, stream=Body(body), headers=[("content-type", "application/json"),
                                                                   ("set-cookie", "a=1; Path=/"), ("set-cookie", "b=2; Path=/")])
        if request.url.path == "/echo":
            return httpx.Response(200, stream=Body(request.content), headers={"content-type": "application/octet-stream"})
        if request.url.path.endswith(".pdf"):
            return httpx.Response(200, stream=Body(b"%PDF-1.4 stub"), headers={"content-type": "application/pdf",
                                                                               "cache-control": "public, max-age=99"})
        return httpx.Response(200, stream=Body(b"<html>page</html>"),
                              headers={"content-type": "text/html", "content-encoding": "identity"})

    app = ms.front_app("http://api.test", "http://dash.test", transport=httpx.MockTransport(upstream))
    with TestClient(app, base_url="http://localhost:13080") as client:
        r = client.get("/api/health", headers={"accept-encoding": "gzip"})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert r.headers["content-encoding"] == "gzip"
        assert seen[-1].url == "http://api.test/health", seen[-1].url
        assert seen[-1].headers["host"] == "localhost:13080", "Host passed on (the api's same-site check, Next's actions)"
        assert seen[-1].headers.get("x-forwarded-for")
        assert r.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"], r.headers
        assert r.num_bytes_downloaded < 1000, r.num_bytes_downloaded  # 3 KB of JSON, compressed
        r = client.post("/api/echo", content=b"photo-bytes" * 1000, headers={"accept-encoding": "identity"})
        assert r.content == b"photo-bytes" * 1000 and "content-encoding" not in r.headers
        n = len(seen)
        assert client.get("/api/catalogue-worker/claim").status_code == 404 and len(seen) == n, "never reaches the api"
        assert client.get("/files/carlink.db").status_code == 404 and len(seen) == n
        r = client.get("/files/incidents/2026/12/x/report_v1.pdf")
        assert r.headers.get_list("cache-control") == ["no-store"], r.headers
        r = client.get("/reports", headers={"accept-encoding": "gzip"})
        assert seen[-1].url == "http://dash.test/reports" and r.text == "<html>page</html>", "already encoded: as it came"
    ok("in-process: /api/* to the api without /api, Host kept, both cookies kept, JSON gzipped, bodies passed, 404s local")


def check_fonts_and_photos() -> None:
    print("the Google Fonts stand-in and the synthetic photos")
    css = ms.font_css()
    urls = re.findall(r"url\(([^)]+)\)", css)
    assert css.count("@font-face") == len(ms.FONT_FAMILIES) * len(ms.FONT_WEIGHTS) * 2
    assert urls and all(u.startswith("https://fonts.gstatic.com/s/") for u in urls), set(urls)
    paths = {u[len("https://fonts.gstatic.com"):] for u in urls}
    assert len(paths) == 4, paths  # variable fonts: one file per family and subset
    assert all(ms.font_file_size(p) for p in paths)
    assert ms.font_file_size("/s/other/v0/other-latin.woff2") is None
    globals_css = (DASHBOARD / "app" / "globals.css").read_text(encoding="utf-8")
    m = re.search(r"@import url\('https://fonts\.googleapis\.com/css2\?([^']+)'\)", globals_css)
    if m:  # the stand-in imitates exactly this import
        families = re.findall(r"family=([^:&]+)", m.group(1))
        assert {f.replace("+", " ") for f in families} == set(ms.FONT_FAMILIES), families
    from PIL import Image

    data, grain = ms.synthetic_photo(3, (800, 600), 120_000)
    assert abs(len(data) - 120_000) <= 120_000 * 0.15, len(data)
    again, _ = ms.synthetic_photo(4, (800, 600), noise=grain)
    assert abs(len(again) - len(data)) <= len(data) * 0.2
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG" and img.size == (800, 600) and not dict(img.getexif()), "no EXIF, no GPS"
    ok("4 font files behind 20 @font-face rules, only Google's hosts; photos JPEG at about the size asked, no EXIF")


def check_dashboard_still_matches() -> None:
    print("the dashboard still has what the measurement waits for")
    src = {p.relative_to(DASHBOARD).as_posix(): p.read_text(encoding="utf-8")
           for folder in ("app", "components") for p in (DASHBOARD / folder).rglob("*.tsx")}
    everything = "\n".join(src.values())
    for needle in ('autoComplete="username"', 'autoComplete="current-password"', 'type="submit"',
                   '"triage-table"', '"case-tab-bar"', "case-tab ", "aria-label={`Remarks for part ${",
                   '"dmap-stage-slot"', "blueprint-3d-loading", '"intake-progress-row"', "intake-tile pending",
                   '"intake-upload-notes"', "Browse photos", 'accept="image/*', "Anything the next person should know",
                   "cover-field", '"Requested by"', "<h1>New case</h1>", ">Overview</h1>", ">Cases</h1>",
                   '"intake-tile-reason"', '"Cover page"', 'aria-label="Open menu"', 'href="/reports"'):
        assert needle in everything, f"{needle!r} is gone from the dashboard -- update measure_speed's selectors"
    assert "Uploading" in src["components/intake/UploadStep.tsx"] and "Uploaded" in src["components/intake/UploadStep.tsx"]
    models = {p.name: p.stat().st_size for p in (DASHBOARD / "public" / "assets" / "vehicles").glob("*.glb")}
    assert max(models, key=models.get) == "hatchback.v2.glb", models
    model_paths = (DASHBOARD / "lib" / "vehicleModels.ts").read_text(encoding="utf-8")  # MODEL_PATHS (QA-G12-5)
    assert 'hatchback: "/assets/vehicles/hatchback.v2.glb"' in model_paths
    zones = (DASHBOARD / "lib" / "vehicleZones.ts").read_text(encoding="utf-8")
    assert 'if (norm === "hatchback") return "hatchback";' in zones, "a stated Hatchback still draws the hatchback"
    ok(f"every selector is there; the hatchback ({models['hatchback.v2.glb'] // 1024} KB) is the biggest of {len(models)} models")


def check_build_and_seed() -> None:
    print("production's build arguments and the made-up case")
    compose = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "- NEXT_PUBLIC_API_BASE_URL=/api" in compose and re.search(r"- NEXT_PUBLIC_FILES_BASE_URL=\s*$", compose, re.M)
    assert ms.BUILD_ENV["NEXT_PUBLIC_API_BASE_URL"] == "/api" and ms.BUILD_ENV["NEXT_PUBLIC_FILES_BASE_URL"] == ""
    from app.reports.taxonomy import KNOWN_PARTS

    draft = ms.speed_draft(40, 30)
    assert draft["vehicle_info"]["body_type"] == "Hatchback"
    assert draft["vehicle_info"]["plate_number"].startswith("TST ") and draft["vehicle_info"]["plate_number"] != "TST 1001 A"
    assert len(draft["damage_summary"]) == 30 and all(d["part"] in KNOWN_PARTS for d in draft["damage_summary"])
    assert {d["photo_reference"] for d in draft["damage_summary"]} <= {f"P{i:02d}" for i in range(1, 41)}
    env = ms._local_env(Path(_tmp))
    assert env["GEMINI_API_KEY"] == "fake-speed-test" and env["HTTPS_PROXY"] == ms.DEAD_PROXY
    assert "TELEGRAM_BOT_TOKEN" not in env
    ok("build args as docker-compose.prod.yml; a 30-part made-up hatchback; the sandbox has no real key and no way out")


def check_list_thumbnails() -> None:
    print("the Cases list's thumbnails (staging has about 30 on its first page)")
    from PIL import Image

    from app.storage.files import thumbnail_path_for, to_thumbnail_url

    from app.config import settings

    assert Path(settings.storage_dir).resolve() == Path(_tmp).resolve(), "the thumbnails go to this run's temp folder only"
    seen, grain = set(), None
    for k in range(3):
        path, grain = ms.list_case_photo(f"speedthumb{k}", 100 + k, grain)
        thumb = thumbnail_path_for(path)
        assert Path(path).is_file() and thumb.is_file(), path
        size = thumb.stat().st_size
        assert abs(size - ms.LIST_THUMB_BYTES) <= ms.LIST_THUMB_BYTES * 0.25, size
        img = Image.open(thumb)
        assert img.format == "JPEG" and img.size == (400, 300) and not dict(img.getexif())
        url = to_thumbnail_url(path)
        assert url.startswith("/files/") and url.endswith("/photos/photo_01_thumb.jpg"), url
        seen.add(thumb.read_bytes())
    assert len(seen) == 3, "each case's thumbnail is its own file (no shared cache entry)"
    parser_help = Path(ms.__file__).read_text(encoding="utf-8")
    assert parser_help.count('"--list-thumbs", type=int, default=30') == 2, "local and seed both default to 30"
    assert '"--list-thumbs", str(args.list_thumbs)' in parser_help, "local passes it on to seed"
    ok(f"3 distinct {ms.LIST_THUMB_BYTES // 1000} KB 400x300 JPEG thumbnails, no EXIF, served as the list's thumbnail_url")


def main() -> int:
    check_presets()
    check_numbers()
    check_nginx_stand_in()
    check_fonts_and_photos()
    check_dashboard_still_matches()
    check_build_and_seed()
    check_list_thumbnails()
    print("\nALL SPEED-MEASUREMENT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
