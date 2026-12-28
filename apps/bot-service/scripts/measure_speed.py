"""Speed on a slow PC or phone (QA card Q3, plan group G12): how the website
feels with Chrome's CPU slowed 4x and DevTools' "Slow 4G" network, set
through the Chrome DevTools Protocol (CDP).

What it measures, against the limits the owner accepted on 23 Dec 2026
(plans/2026-12-20-qa/plan.md, G12):

  pages      sign-in, Overview, Cases list, a case page, New case: usable
             (main content shown AND React attached, so a click works)
             under 5 s, on an empty browser cache (first visit) and again
             with it warm;
  3D         the case page with its 3D map drawn, the biggest model
             (hatchback, 2.3 MB): under 10 s;
  typing     on the case page: under 200 ms a keystroke (95th percentile;
             Chrome's Event Timing, the way INP measures it);
  upload     40 synthetic photos on New case: progress shows and every one
             finishes. Plus a probe with phone-camera-sized photos.

Numbers are recorded, not only pass/fail (out/speed.json and speed.md).
Not a CI test: it needs a whole running stack. CI runs test_measure_speed.py
(the pure parts below, no browser).

    # SANDBOX: everything on this PC. Fake AI, made-up data, no outside network.
    python scripts/measure_speed.py build      # the dashboard, as production builds it
    python scripts/measure_speed.py local --out <folder>

    # A running stack, e.g. STAGING (0 AI calls; the account's password from
    # the environment, never printed; an admin, as only an admin may delete
    # the filed case --cleanup removes):
    SPEED_USER=staging-admin SPEED_PASSWORD=... python scripts/measure_speed.py measure \
        --base https://carlink-staging.34-16-92-98.sslip.io --make-case --cleanup --out <folder>

Ports for `local` (QA card Q3): api 18080, dashboard 13000, the nginx
stand-in 13080 (the browser's address), the Google Fonts stand-in 18443.

Nothing here calls the AI: `local` replaces the Gemini client with a fake
before the api starts, and `measure` never presses Process, Re-read or an
AI suggestion button. Pictures are drawn at run time ("SYNTHETIC TEST
PHOTO"), kept in a temp folder and deleted; never committed.
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import math
import os
import platform
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # apps/bot-service
REPO = ROOT.parent.parent
DASHBOARD = REPO / "apps" / "dashboard"

# ------------------------------------------------------------------ settings

# DevTools' "Slow 4G" preset (Chrome 126+; it was called "Fast 3G" before):
# 150 ms x 3.75 latency, 1.6 Mbit/s down and 750 kbit/s up x 0.9 -- the same
# numbers as Chrome's own front_end/core/sdk/NetworkManager.ts. In bytes a
# second, as Network.emulateNetworkConditions takes them.
SLOW_4G = {"latency_ms": 150 * 3.75, "down_bps": 1.6e6 / 8 * 0.9, "up_bps": 750e3 / 8 * 0.9}
# DevTools' "4x slowdown": every task on the page's main thread takes 4x.
CPU_SLOWDOWN = 4

# The owner's limits (plan section 7, answer 6).
LIMIT_PAGE_MS = 5000
LIMIT_CASE_3D_MS = 10000
LIMIT_KEY_MS = 200

PORTS = {"api": 18080, "dashboard": 13000, "front": 13080, "fonts": 18443}

PAGES = ("login", "overview", "cases", "case", "new")

# The two device profiles: a slow laptop and a phone (Playwright's Pixel 7:
# its screen, pixel ratio, touch and user agent). CPU and network are the
# same slowed ones for both.
PROFILES = ("laptop", "phone")
LAPTOP = {"viewport": {"width": 1366, "height": 768}, "device_scale_factor": 1}

# What a person types into the case page: 30 keystrokes, about 6 a second
# (a quick typist), so each one has its own frame to be measured in.
TYPED_TEXT = "Leakville Test Insurer Branch1"
KEY_DELAY_MS = 160

# The photos the upload tests send (drawn here, see synthetic_photo):
#   main:  40 photos about 0.45 MB each -- what a phone shares at "standard"
#          size, the size the 4 example cases' photos mostly have;
#   phone: 6 photos about 4 MB each -- straight from a phone camera, which
#          the website sends as they are (no resizing; system check M15).
UPLOAD_SETS = {
    "main": {"count": 40, "size": (1600, 1200), "bytes": 450_000},
    "phone": {"count": 6, "size": (4000, 3000), "bytes": 4_000_000},
}

# Where outside traffic goes in the processes `local` starts: nowhere (the
# same dead proxy as scripts/run_ci_tests.py --offline).
DEAD_PROXY = "http://127.0.0.1:9"

# ------------------------------------------------------------------ pure helpers (tested in CI)


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (pct 0-100) of values; None for none."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def keystroke_durations(entries: list[dict], keys: int, floor_ms: float = 16.0) -> list[float]:
    """One duration per keystroke from Chrome's Event Timing entries
    (PerformanceEventTiming: name, interactionId, duration). A keystroke's
    keydown, keypress and keyup share an interactionId; its duration is the
    longest of them -- from the key press to the next frame painted after
    its handlers, as INP counts it. Chrome only reports events of 16 ms or
    more, so a keystroke with no entry took under 16 ms: counted as
    floor_ms (the most it could have taken), never left out."""
    by_id: dict[int, float] = {}
    for e in entries:
        if e.get("name") not in ("keydown", "keypress", "keyup"):
            continue
        iid = int(e.get("id") or 0)
        if iid <= 0:
            continue
        by_id[iid] = max(by_id.get(iid, 0.0), float(e.get("dur") or 0.0))
    found = sorted(by_id.values(), reverse=True)[:keys]
    return found + [floor_ms] * max(0, keys - len(found))


def page_verdict(cold_ms: list[float], warm_ms: list[float], limit_ms: float) -> str:
    """PASS when the median of the cold loads (empty cache: the worst case,
    a first visit) is under the limit; FAIL otherwise; BLOCKED without
    numbers. The warm loads are reported beside it."""
    if not cold_ms:
        return "BLOCKED"
    return "PASS" if median(cold_ms) < limit_ms else "FAIL"


def keystroke_verdict(durations: list[float], limit_ms: float) -> str:
    """PASS when the 95th percentile keystroke is under the limit."""
    if not durations:
        return "BLOCKED"
    return "PASS" if percentile(durations, 95) < limit_ms else "FAIL"


def upload_verdict(result: dict) -> str:
    """PASS when progress was shown and every photo finished (done or a
    duplicate skipped), none failed."""
    if not result or result.get("error"):
        return "FAIL" if result else "BLOCKED"
    ok = (result.get("progress_seen") and result.get("finished") == result.get("photos")
          and not result.get("failed"))
    return "PASS" if ok else "FAIL"


def route_for(path: str, api: str, dashboard: str) -> tuple[str | None, str | None]:
    """Where infra/nginx.conf sends a request: (upstream, path there), or
    (None, None) for nginx's 404s. The same order of rules as the file."""
    if re.fullmatch(r"/reports/[^/]+/(download|download\.xlsx)", path):
        return api, path
    if path.startswith("/api/catalogue-worker/"):
        return None, None
    if path == "/api/csp-report":
        return api, "/csp-report"
    if path.startswith("/api/"):
        return api, path[len("/api"):]
    if path.startswith(("/files/incidents/", "/files/intake/")):
        return api, path
    if path.startswith("/files/"):
        return None, None
    return dashboard, path


# nginx's gzip_types (infra/nginx.conf) plus text/html, which nginx always
# compresses.
GZIP_TYPES = {
    "text/html", "text/plain", "text/css", "text/xml", "text/javascript", "application/json",
    "application/javascript", "application/x-javascript", "application/xml", "application/xml+rss",
    "image/svg+xml", "model/gltf-binary", "model/gltf+json", "application/octet-stream",
}


def should_gzip(content_type: str | None, content_encoding: str | None, accept_encoding: str | None, size: int) -> bool:
    """nginx's gzip rule here: a listed type, not already encoded upstream
    (Next compresses its own pages and files), a client that takes gzip, and
    at least gzip_min_length (1024) bytes."""
    if content_encoding or "gzip" not in (accept_encoding or "").lower():
        return False
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return kind in GZIP_TYPES and size >= 1024


def cache_control_for(path: str) -> str | None:
    """The Cache-Control nginx puts in place of the upstream's, or None to
    keep the upstream's (infra/nginx.conf)."""
    if path.startswith("/_next/static/"):
        return "public, max-age=31536000, immutable"
    if path.startswith("/files/incidents/"):
        return "no-store" if path.lower().endswith(".pdf") else "private, max-age=31536000, immutable"
    if path.startswith("/files/intake/"):
        return "private, max-age=3600"
    return None


# The Google Fonts stand-in. globals.css @imports
# fonts.googleapis.com/css2?family=Plus+Jakarta+Sans...&family=JetBrains+Mono...;
# outside traffic is not allowed in the sandbox, so the browser's requests
# for both Google hosts go to a local HTTPS server instead (--fonts stand-in):
# the stylesheet's shape as Google answers it (both families are variable
# fonts: one file per script subset, shared by every weight) and font files
# of about the size of their real latin subsets. They are not real fonts
# (the text falls back to the system font); what counts here is the extra
# render-blocking stylesheet and the bytes on the slow line.
FONT_FAMILIES = {"Plus Jakarta Sans": ("plusjakartasans", 30_000), "JetBrains Mono": ("jetbrainsmono", 40_000)}
FONT_WEIGHTS = (400, 500, 600, 700, 800)
LATIN = "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD"
LATIN_EXT = "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF"


def font_css() -> str:
    """The stand-in's answer to /css2: an @font-face per family, weight and
    subset, as Google writes them."""
    out = []
    for family, (slug, _) in FONT_FAMILIES.items():
        for weight in FONT_WEIGHTS:
            for subset, ranges in (("latin-ext", LATIN_EXT), ("latin", LATIN)):
                out.append(
                    f"/* {subset} */\n@font-face {{\n  font-family: '{family}';\n  font-style: normal;\n"
                    f"  font-weight: {weight};\n  font-display: swap;\n"
                    f"  src: url(https://fonts.gstatic.com/s/{slug}/v0/{slug}-{subset}.woff2) format('woff2');\n"
                    f"  unicode-range: {ranges};\n}}\n"
                )
    return "".join(out)


def font_file_size(path: str) -> int | None:
    """Bytes of the stand-in font file at path, None if it isn't one."""
    m = re.fullmatch(r"/s/([a-z]+)/v0/\1-(latin|latin-ext)\.woff2", path)
    if not m:
        return None
    for slug, size in FONT_FAMILIES.values():
        if slug == m.group(1):
            return size if m.group(2) == "latin" else size // 2
    return None


def synthetic_photo(n: int, size: tuple[int, int], target_bytes: int | None = None, noise: float | None = None) -> tuple[bytes, float]:
    """A JPEG that is plainly not a photo of a real car: a gradient, a box
    of a car, a yellow "SYNTHETIC TEST PHOTO" band and a TST plate, with
    grain mixed in so it weighs about what a real photo of that size does
    (a flat picture compresses to almost nothing). Returns (bytes, the
    grain used); pass the grain back in to skip finding it again."""
    from PIL import Image, ImageDraw

    w, h = size
    hue = (n * 47) % 255
    img = Image.new("RGB", (w, h), (40 + hue // 4, 60 + hue // 5, 80 + hue // 6))
    d = ImageDraw.Draw(img)
    for y in range(0, h, 8):
        d.line([(0, y), (w, y)], fill=(60 + (y * hue) % 120, 90 + (y * 255 // h) // 3, 140 - (y * 255 // h) // 3))
    d.rectangle([0, h * 2 // 3, w, h], fill=(70, 70, 75))
    d.rounded_rectangle([w // 6, h // 2, w * 5 // 6, h * 3 // 4], radius=max(4, w // 30), fill=(180 - hue // 3, 180, 190),
                        outline=(30, 30, 30), width=max(2, w // 300))
    d.rectangle([0, 0, w, max(20, h // 8)], fill=(255, 230, 0))
    d.text((w // 40, h // 50), f"SYNTHETIC TEST PHOTO -- not a real vehicle -- speed test {n}", fill=(0, 0, 0))
    d.text((w // 2 - 40, h * 3 // 4 - 30), f"TST 93{n % 100:02d}", fill=(0, 0, 0))

    def encode(amount: float) -> bytes:
        pic = img
        if amount > 0:
            grain = Image.effect_noise((w, h), 64).convert("RGB")
            pic = Image.blend(img, grain, amount)
        buf = io.BytesIO()
        pic.save(buf, "JPEG", quality=90)
        return buf.getvalue()

    if noise is None:
        if not target_bytes:
            return encode(0.0), 0.0
        lo, hi = 0.0, 1.0
        noise = 0.5
        for _ in range(8):  # bisection: within a few % of the target
            data = encode(noise)
            if abs(len(data) - target_bytes) <= target_bytes * 0.04:
                return data, noise
            lo, hi = (noise, hi) if len(data) < target_bytes else (lo, noise)
            noise = (lo + hi) / 2
        return encode(noise), noise
    return encode(noise), noise


LIST_THUMB_BYTES = 20_000  # staging's Cases list thumbnails weigh about this (400 px, quality 78)


def list_case_photo(report_id: str, n: int, grain: float | None = None) -> tuple[str, float]:
    """One photo for a small list case, with the thumbnail the Cases list
    shows: photo_01.jpg (a flat synthetic picture: nothing loads it) and
    photo_01_thumb.jpg beside it (LIST_THUMB_BYTES of grain, distinct per
    case, so the browser fetches every one as it does on staging). Written
    where files.save_photo puts a case's photos. Returns (the photo's path
    for Report.photo_paths, the grain used)."""
    from app.storage.files import incident_dir, thumbnail_path_for

    photo = incident_dir(report_id) / "photos" / "photo_01.jpg"
    photo.write_bytes(synthetic_photo(n, (1600, 1200))[0])
    thumb, grain = synthetic_photo(n, (400, 300), LIST_THUMB_BYTES, grain)
    thumbnail_path_for(str(photo)).write_bytes(thumb)
    return str(photo), grain


# ------------------------------------------------------------------ the sandbox stack


def _local_env(state: Path) -> dict[str, str]:
    """The environment of every process `local` starts: its own database,
    storage and secrets in the state folder, a fake AI key, no real keys,
    and outside traffic pointed at a dead proxy."""
    env = {k: v for k, v in os.environ.items() if k not in (
        "GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
        "TELEGRAM_BOT_TOKEN", "CATALOGUE_WORKER_TOKEN", "WHATSAPP_TOKEN", "WHATSAPP_ACCESS_TOKEN")}
    env.update({
        "STORAGE_DIR": str(state / "storage"),
        "SECRETS_DIR": str(state / "secrets"),
        "DATABASE_URL": f"sqlite:///{(state / 'speed.db').as_posix()}",
        "GEMINI_API_KEY": "fake-speed-test",
        "RUN_BACKGROUND_CLEANUP": "false",
        "TWILIO_ACCOUNT_SID": "",
        "TWILIO_AUTH_TOKEN": "",
        "HTTP_PROXY": DEAD_PROXY, "HTTPS_PROXY": DEAD_PROXY, "http_proxy": DEAD_PROXY, "https_proxy": DEAD_PROXY,
        "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1",
        "PYTHONIOENCODING": "utf-8",
    })
    return env


def _use_env(state: Path) -> None:
    """This process: the sandbox environment, set before app.config is
    imported (it reads it once)."""
    wanted = _local_env(state)
    for k in [k for k in os.environ if k not in wanted]:
        del os.environ[k]  # the key variables only: _local_env keeps the rest
    os.environ.update(wanted)
    sys.path.insert(0, str(ROOT))


def install_fake_ai() -> None:
    """The Gemini client replaced by a fake that never leaves the process:
    a sort answers every photo "damage" of the front, anything else gets a
    small made-up reading. The speed run never presses Process; this is in
    case something does."""
    from types import SimpleNamespace

    import app.ai.structured as structured

    class FakeInteractions:
        def create(self, *, model, system_instruction, input, response_format, timeout, **settings):
            labels = [m.group(1) for part in input if part.get("type") == "text"
                      for m in [re.match(r"Photo (P\d+):", part.get("text", ""))] if m]
            if "photos" in response_format.get("schema", {}).get("properties", {}):
                out = [{"label": label, "kind": "damage", "area": "front", "quality": "good", "shows_damage": True,
                        "note": "fake AI"} for label in labels]
                return SimpleNamespace(output_text=json.dumps({"photos": out}))
            return SimpleNamespace(output_text=json.dumps({
                "description": "Made-up reading (fake AI, speed test).",
                "category": ["Vehicle Collision or Damage"],
                "damaged_parts": ["Front Bumper"],
                "damage_summary": [{"part": "Front Bumper", "severity": "Moderate"}],
                "vehicle_info": {"make": "Testmake", "model": "Testhatch", "plate_number": "TST 9300"},
            }))

    structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions())
    structured.acquire = lambda key=None: 0.0


def speed_draft(photos: int, parts: int) -> dict:
    """The big made-up case: a hatchback (the biggest 3D model) with
    `parts` damaged parts, each pointing at one of its photos."""
    from app.reports.schema import SecurityIncidentDraft
    from app.reports.taxonomy import CANONICAL_DAMAGE_TYPES, CANONICAL_SEVERITIES, KNOWN_PARTS

    names = list(KNOWN_PARTS)[:parts]
    types = list(CANONICAL_DAMAGE_TYPES)
    sevs = list(CANONICAL_SEVERITIES)
    items = [{"part": p, "damage_type": types[i % len(types)], "severity": sevs[i % len(sevs)],
              "remarks": "Replace" if i % 3 else "Repair", "photo_reference": f"P{i % photos + 1:02d}",
              "bbox_2d": [200, 200, 600, 700]} for i, p in enumerate(names)]
    return SecurityIncidentDraft(
        description="[speed test] A made-up case for timing the website: no real vehicle, person or claim.",
        category=["Vehicle Collision or Damage"],
        report_id="TEST REF 9301",
        location="1 Test Street, Leakville",
        incident_datetime="2026-12-01T09:30:00",
        reporter_name="Speed Tester",
        vehicle_info={"plate_number": "TST 9301", "make": "Testmake", "model": "Testhatch", "year": "2020",
                      "color": "Grey", "body_type": "Hatchback", "transmission": "Automatic",
                      "point_of_impact": "Front centre"},
        insurance_details={"insurer_name": "Test Insurer", "claim_type": "Own damage"},
        cover_page={"date_of_request": "2nd December 2026", "requested_by": "Test Insurer"},
        damage_summary=items,
        damaged_parts=names,
    ).model_dump()


def cmd_seed(args) -> int:
    """Made-up data for `local`: one admin, the big case (40 photos, 30
    parts, filed: its PDF rendered), and `--list-cases` small filed cases
    so the Overview and the Cases list carry a realistic load; the newest
    `--list-thumbs` of them have a photo, so the Cases list's first page
    loads thumbnails as staging's does (about 30 there in Dec 2026).

    The admin's password comes from SPEED_SEED_PASSWORD (`local` makes a
    new one for each run and keeps it in memory only); it is never
    written anywhere. A state folder seeded before only gets the new
    password."""
    state = Path(args.state)
    password = os.environ.get("SPEED_SEED_PASSWORD", "")
    if len(password) < 16:
        raise SystemExit("seed: set SPEED_SEED_PASSWORD (16+ characters; never written anywhere)")
    _use_env(state)
    os.environ.pop("SPEED_SEED_PASSWORD", None)
    install_fake_ai()
    from fastapi.testclient import TestClient

    import app.api.main as main
    from app.auth.core import SESSION_COOKIE, create_session
    from app.auth.passwords import hash_password
    from app.reports.db import SessionLocal, init_db
    from app.reports.models import AppSetting, Report, User, gen_id

    init_db()
    db = SessionLocal()
    try:
        if (state / "seed.json").exists():
            user = db.query(User).filter(User.username == "speed-admin").one()
            user.password_hash = hash_password(password)
            db.commit()
            print("seed: already seeded; speed-admin has the new password")
            return 0
        user = User(email="speed-admin@example.com", username="speed-admin", name="Speed Admin", role="admin",
                    password_hash=hash_password(password), sees_all_cases=True, ai_company_key_allowed=True,
                    may_sign_off=True, qualifications="Test qualification", license_number="TEST-0000",
                    firm_name="Speed Test Firm")
        db.add(user)
        db.add(AppSetting(key="company_name", value="Carlink SPEED TEST (made-up data)"))
        db.commit()
        token = create_session(db, user)
        db.commit()
        user_id = user.id
    finally:
        db.close()

    client = TestClient(main.app, base_url="http://localhost")
    client.cookies.set(SESSION_COOKIE, token)

    def ok(r, what):
        if r.status_code >= 300:
            raise SystemExit(f"seed: {what} failed: {r.status_code} {r.text[:300]}")
        return r.json() if r.content else {}

    rid = ok(client.post("/intake"), "new intake")["id"]
    grain = None
    for i in range(1, args.photos + 1):
        data, grain = synthetic_photo(i, (1600, 1200), 350_000, grain)
        ok(client.post(f"/intake/{rid}/photos", files={"file": (f"speed-{i:02d}.jpg", data, "image/jpeg")},
                       data={"position": str(i)}), f"photo {i}")
    draft = speed_draft(args.photos, args.parts)
    ok(client.put(f"/intake/{rid}/data", json={"data": draft, "reporter_notes": "[speed test] made-up notes"}), "the form")
    t0 = time.perf_counter()
    ok(client.post(f"/intake/{rid}/finalize", json={"data": draft}), "filing")
    finalize_s = time.perf_counter() - t0

    db = SessionLocal()
    try:
        big = db.get(Report, rid)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        thumb_grain = None
        for k in range(args.list_cases):
            small = dict(big.data)
            small["damage_summary"] = big.data["damage_summary"][: 1 + k % 4]
            small["damaged_parts"] = [d["part"] for d in small["damage_summary"]]
            small["vehicle_info"] = {**big.data["vehicle_info"], "plate_number": f"TST {1000 + k}",
                                     "body_type": ("Sedan", "SUV", "MPV", "Hatchback")[k % 4]}
            small["report_id"] = f"TEST REF {k:04d}"
            small_id = gen_id()
            photos: list[str] = []
            if k < args.list_thumbs:
                path, thumb_grain = list_case_photo(small_id, 100 + k, thumb_grain)
                photos = [path]
            db.add(Report(id=small_id, type=big.type, status=big.status, channel=big.channel,
                          reporter_chat_id=big.reporter_chat_id, data=small, photo_paths=photos, pdf_path=None,
                          created_at=now - timedelta(hours=k * 7), owner_id=user_id))
        db.commit()
    finally:
        db.close()
    seed = {"case_id": rid, "photos": args.photos, "parts": args.parts, "list_cases": args.list_cases,
            "list_thumbs": min(args.list_thumbs, args.list_cases), "finalize_render_s": round(finalize_s, 2)}
    (state / "seed.json").write_text(json.dumps(seed, indent=2), encoding="utf-8")
    print(f"seed: case {rid} ({args.photos} photos, {args.parts} parts) filed in {finalize_s:.1f} s; "
          f"{args.list_cases} small cases added, {min(args.list_thumbs, args.list_cases)} with a thumbnail")
    return 0


def cmd_serve_api(args) -> int:
    """The api, as production runs it (one uvicorn process), on the
    sandbox's database and storage, with the fake AI."""
    _use_env(Path(args.state))
    install_fake_ai()
    import uvicorn

    from app.api.main import app

    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def front_app(api: str, dashboard: str, transport=None):
    """A stand-in for the stack's nginx (infra/nginx.conf): the same routes
    (route_for), the Host header passed on, gzip as nginx does it
    (should_gzip) and its Cache-Control overrides (cache_control_for).
    transport: an httpx transport, for the test."""
    import httpx
    from starlette.applications import Starlette
    from starlette.background import BackgroundTask
    from starlette.responses import Response, StreamingResponse
    from starlette.routing import Route

    hop = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade"}
    holder: dict = {}

    def client():
        if "c" not in holder:
            holder["c"] = httpx.AsyncClient(timeout=httpx.Timeout(300.0), trust_env=False, follow_redirects=False,
                                            transport=transport)
        return holder["c"]

    async def handle(request):
        upstream, path = route_for(request.url.path, api, dashboard)
        if upstream is None:
            return Response(status_code=404)
        url = upstream + path + (f"?{request.url.query}" if request.url.query else "")
        headers = [(k, v) for k, v in request.headers.raw if k.decode("latin-1").lower() not in hop]
        peer = request.client.host if request.client else "127.0.0.1"
        headers += [(b"x-real-ip", peer.encode()), (b"x-forwarded-for", peer.encode())]
        body = request.stream() if request.method not in ("GET", "HEAD", "OPTIONS") else None
        upstream_req = client().build_request(request.method, url, headers=headers, content=body)
        resp = await client().send(upstream_req, stream=True)
        out = [(k, v) for k, v in resp.headers.raw if k.decode("latin-1").lower() not in hop]
        override = cache_control_for(request.url.path)
        if override:
            out = [(k, v) for k, v in out if k.lower() != b"cache-control"] + [(b"cache-control", override.encode())]
        ctype = resp.headers.get("content-type")
        if should_gzip(ctype, resp.headers.get("content-encoding"), request.headers.get("accept-encoding"), 1024):
            data = await resp.aread()
            await resp.aclose()
            out = [(k, v) for k, v in out if k.lower() != b"content-length"]
            if len(data) >= 1024 and request.method != "HEAD":
                data = gzip.compress(data, compresslevel=6)
                out += [(b"content-encoding", b"gzip"), (b"vary", b"Accept-Encoding")]
            response = Response(data, status_code=resp.status_code)
            response.raw_headers = out + [(b"content-length", str(len(data)).encode())]
            return response
        response = StreamingResponse(resp.aiter_raw(), status_code=resp.status_code, background=BackgroundTask(resp.aclose))
        response.raw_headers = out
        return response

    methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    return Starlette(routes=[Route("/{path:path}", handle, methods=methods)])


def fonts_app():
    """The Google Fonts stand-in (font_css, font_file_size)."""
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.routing import Route

    async def handle(request):
        path = request.url.path
        if path == "/css2":
            return Response(font_css(), media_type="text/css", headers={"cache-control": "private, max-age=86400"})
        size = font_file_size(path)
        if size is None:
            return Response(status_code=404)
        return Response(b"\0" * size, media_type="font/woff2",
                        headers={"cache-control": "public, max-age=31536000", "access-control-allow-origin": "*"})

    return Starlette(routes=[Route("/{path:path}", handle)])


def _self_signed(folder: Path) -> tuple[str, str]:
    """A throwaway certificate for the two Google hosts (the browser is
    told to accept it: --ignore-certificate-errors). In the temp folder,
    deleted with it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "speed-test fonts stand-in")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("fonts.googleapis.com"),
                                                        x509.DNSName("fonts.gstatic.com")]), critical=False)
            .sign(key, hashes.SHA256()))
    folder.mkdir(parents=True, exist_ok=True)
    key_path, cert_path = folder / "stand-in-key.txt", folder / "stand-in-cert.txt"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(key_path), str(cert_path)


def cmd_serve_front(args) -> int:
    import uvicorn

    uvicorn.run(front_app(args.api, args.dashboard), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def cmd_serve_fonts(args) -> int:
    import uvicorn

    key, cert = _self_signed(Path(args.state) / "fonts-tls")
    uvicorn.run(fonts_app(), host="127.0.0.1", port=args.port, log_level="warning", ssl_keyfile=key, ssl_certfile=cert)
    return 0


def _wait_http(url: str, seconds: float, verify: bool = True) -> None:
    import httpx

    end = time.time() + seconds
    last = None
    while time.time() < end:
        try:
            r = httpx.get(url, timeout=5, trust_env=False, verify=verify)
            if r.status_code < 500:
                return
            last = r.status_code
        except Exception as exc:  # not up yet
            last = type(exc).__name__
        time.sleep(0.5)
    raise SystemExit(f"{url} did not answer in {seconds:.0f} s ({last})")


# Production's build arguments (infra/docker-compose.prod.yml, CI's Build
# step). Set from here, not from a shell: Git Bash turns "/api" into
# "C:/Program Files/Git/api", and PowerShell drops an empty variable, which
# makes lib/api.ts fall back to http://localhost:8000.
BUILD_ENV = {"NEXT_PUBLIC_API_BASE_URL": "/api", "NEXT_PUBLIC_FILES_BASE_URL": "", "NEXT_TELEMETRY_DISABLED": "1",
             "MSYS_NO_PATHCONV": "1"}


def build_problem() -> str | None:
    """Why the dashboard's build can't be measured as production's, or None."""
    if not (DASHBOARD / ".next" / "BUILD_ID").exists():
        return "no dashboard build"
    for chunk in (DASHBOARD / ".next" / "static" / "chunks").glob("*.js"):
        text = chunk.read_text(encoding="utf-8", errors="ignore")
        if "Program Files/Git/api" in text or 'NEXT_PUBLIC_FILES_BASE_URL??"http://localhost:8000"' in text:
            return f"the build was made with other build arguments than production's ({chunk.name})"
    return None


def cmd_build(args) -> int:
    """next build with production's build arguments (BUILD_ENV)."""
    npx = shutil.which("npx") or "npx"
    return subprocess.run([npx, "next", "build"], cwd=DASHBOARD, env={**os.environ, **BUILD_ENV}).returncode


def cmd_local(args) -> int:
    """The whole sandbox run: seed, start the api, the dashboard's
    production build, the nginx and fonts stand-ins, measure, stop."""
    problem = build_problem()
    if problem:
        raise SystemExit(f"{problem}: run `python scripts/measure_speed.py build` first")
    state = Path(args.state or tempfile.mkdtemp(prefix="speed-state-"))
    state.mkdir(parents=True, exist_ok=True)
    env = _local_env(state)
    me = [sys.executable, str(Path(__file__).resolve())]
    logs = state / "logs"
    logs.mkdir(exist_ok=True)
    procs: list[subprocess.Popen] = []

    def start(name: str, cmd: list[str], cwd: Path, extra: dict | None = None):
        log = open(logs / f"{name}.log", "w", encoding="utf-8")
        procs.append(subprocess.Popen(cmd, cwd=cwd, env={**env, **(extra or {})}, stdout=log, stderr=subprocess.STDOUT))

    # This run's password for the made-up admin: in memory and in the seed
    # step's environment only, never in a file or a log.
    password = secrets.token_urlsafe(24)
    try:
        subprocess.run(me + ["seed", "--state", str(state), "--photos", str(args.photos), "--parts", str(args.parts),
                             "--list-cases", str(args.list_cases), "--list-thumbs", str(args.list_thumbs)], cwd=ROOT, env={**env, "SPEED_SEED_PASSWORD": password},
                       check=True)
        seed = json.loads((state / "seed.json").read_text(encoding="utf-8"))
        start("api", me + ["serve-api", "--state", str(state), "--port", str(PORTS["api"])], ROOT)
        start("dashboard", ["node", str(DASHBOARD / "node_modules" / "next" / "dist" / "bin" / "next"), "start",
                            "-p", str(PORTS["dashboard"]), "-H", "127.0.0.1"], DASHBOARD,
              {"API_INTERNAL_URL": f"http://127.0.0.1:{PORTS['api']}", "NODE_ENV": "production",
               "NEXT_TELEMETRY_DISABLED": "1"})
        start("front", me + ["serve-front", "--port", str(PORTS["front"]), "--api", f"http://127.0.0.1:{PORTS['api']}",
                             "--dashboard", f"http://127.0.0.1:{PORTS['dashboard']}"], ROOT)
        if args.fonts == "stand-in":
            start("fonts", me + ["serve-fonts", "--state", str(state), "--port", str(PORTS["fonts"])], ROOT)
        _wait_http(f"http://127.0.0.1:{PORTS['api']}/health", 90)
        _wait_http(f"http://127.0.0.1:{PORTS['dashboard']}/login", 90)
        _wait_http(f"http://127.0.0.1:{PORTS['front']}/api/health", 30)
        if args.fonts == "stand-in":
            _wait_http(f"https://127.0.0.1:{PORTS['fonts']}/css2", 30, verify=False)
        result = run_measurements(
            base=f"http://localhost:{PORTS['front']}", user="speed-admin", password=password, case_id=seed["case_id"],
            out=Path(args.out), reps=args.reps, profiles=args.profiles, fonts=args.fonts, uploads=args.uploads,
            stack="local sandbox (Windows PC, fake AI)", seed=seed, cleanup=True)
        return 0 if result else 1
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
        if not args.keep_state:
            shutil.rmtree(state, ignore_errors=True)


# ------------------------------------------------------------------ the browser


# Run in every page before its own scripts: the paint, long-task and event
# timings the measurements read.
INIT_JS = """
window.__speed = { lcp: null, longTasks: [], events: [] };
try { new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__speed.lcp = e.startTime; })
  .observe({ type: "largest-contentful-paint", buffered: true }); } catch (e) {}
try { new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__speed.longTasks.push([e.startTime, e.duration]); })
  .observe({ type: "longtask", buffered: true }); } catch (e) {}
try { new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__speed.events.push(
  { name: e.name, id: e.interactionId, start: e.startTime, dur: e.duration,
    proc: e.processingEnd - e.processingStart, delay: e.processingStart - e.startTime }); })
  .observe({ type: "event", buffered: true, durationThreshold: 16 }); } catch (e) {}
"""

# "Usable": the page's main content is on screen AND React has attached to
# it (hydrated: the node carries React's own keys), so a tap does
# something. Returns performance.now() (ms since the navigation started)
# once it is, else false.
USABLE_JS = """
(kind) => {
  const hyd = (el) => !!el && Object.keys(el).some((k) => k.startsWith("__reactFiber$") || k.startsWith("__reactProps$"));
  const shown = (el) => { if (!el) return false; const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden"; };
  const q = (s) => document.querySelector(s);
  const h1 = (t) => [...document.querySelectorAll("h1")].find((e) => e.textContent.trim().startsWith(t));
  const btn = (t) => [...document.querySelectorAll("button")].find((e) => e.textContent.includes(t));
  // The way on to the cases: the side menu's link, or on a phone (the menu
  // a drawer) the top bar's menu button.
  const nav = () => { const link = q('a[href="/reports"]'); return shown(link) ? link : q('button[aria-label="Open menu"]'); };
  const sets = {
    login: () => [q('input[autocomplete="username"]'), q('input[autocomplete="current-password"]'), q('button[type="submit"]')],
    overview: () => [h1("Overview"), nav()],
    cases: () => [h1("Cases"), q("table.triage-table tbody tr")],
    case_shell: () => [q("h1"), q(".case-tab-bar .case-tab")],
    case: () => [q("h1"), q(".case-tab-bar .case-tab"), q('select[aria-label^="Remarks for part"]')],
    new: () => [h1("New case"), btn("Browse photos")],
  };
  const els = sets[kind]();
  return els.every((e) => shown(e) && hyd(e)) ? performance.now() : false;
}
"""

# The 3D map drawn: its canvas there and no "Loading" placeholder or
# overlay left (DamageMapPanel MapStage, VehicleBlueprint3D ModelReady).
MODEL_READY_JS = """
() => {
  const slot = document.querySelector(".dmap-stage-slot");
  if (!slot || !slot.querySelector("canvas") || slot.querySelector(".blueprint-3d-loading")) return false;
  return performance.now();
}
"""

METRICS_JS = """
() => {
  const nav = performance.getEntriesByType("navigation")[0] || {};
  const paint = Object.fromEntries(performance.getEntriesByType("paint").map((e) => [e.name, e.startTime]));
  const res = performance.getEntriesByType("resource");
  const glb = res.filter((r) => r.name.includes(".glb")).map((r) => ({ name: r.name.split("/").pop(),
    start: r.startTime, end: r.responseEnd, transfer: r.transferSize, encoded: r.encodedBodySize, decoded: r.decodedBodySize }));
  const big = res.filter((r) => r.initiatorType === "script" && r.decodedBodySize > 500000).map((r) => ({
    name: r.name.split("/").pop(), start: r.startTime, end: r.responseEnd, transfer: r.transferSize, decoded: r.decodedBodySize }));
  // The api calls in order (what the page waits on), and what kinds of
  // files it fetched (img, script, fetch, css...).
  const api = res.filter((r) => r.initiatorType === "fetch" || r.initiatorType === "xmlhttprequest")
    .map((r) => ({ path: new URL(r.name).pathname, start: r.startTime, end: r.responseEnd, transfer: r.transferSize }));
  const kinds = {};
  for (const r of res) kinds[r.initiatorType] = (kinds[r.initiatorType] || 0) + 1;
  // Google Fonts' two hosts (the dashboard before QA-G12-12), and any web
  // font file: since then the fonts come from the page's own host.
  const fonts = res.filter((r) => /fonts\\.(googleapis|gstatic)\\.com|\\.woff2(\\?|$)/.test(r.name)).map((r) => ({
    host: new URL(r.name).host, name: r.name.split("/").pop().slice(0, 40),
    start: r.startTime, end: r.responseEnd, blocking: r.renderBlockingStatus || null }));
  return {
    ttfb: nav.responseStart || null, dcl: nav.domContentLoadedEventEnd || null, load: nav.loadEventEnd || null,
    doc: { end: nav.responseEnd || null, transfer: nav.transferSize || 0, decoded: nav.decodedBodySize || 0 },
    fcp: paint["first-contentful-paint"] ?? null, lcp: window.__speed ? window.__speed.lcp : null,
    requests: res.length + 1,
    transfer_bytes: res.reduce((a, r) => a + (r.transferSize || 0), 0) + (nav.transferSize || 0),
    long_tasks: window.__speed ? window.__speed.longTasks : [],
    glb, fonts, big, api, kinds,
    heap_mb: performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : null,
  };
}
"""


def _throttle(page) -> None:
    """Slow 4G and the 4x CPU on this page, before it loads anything."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": SLOW_4G["latency_ms"], "downloadThroughput": SLOW_4G["down_bps"],
        "uploadThroughput": SLOW_4G["up_bps"], "connectionType": "cellular4g"})
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": CPU_SLOWDOWN})


def _tbt(long_tasks: list, until_ms: float) -> float:
    """Total blocking time up to until_ms: what each long task ran over 50 ms."""
    return round(sum(max(0.0, d - 50) for s, d in long_tasks if s < until_ms), 1)


def _ms(x):
    return None if x is None else round(float(x), 1)


class Run:
    """One measurement session: a browser, the signed-in state, results."""

    def __init__(self, pw, base: str, user: str, password: str, fonts: str):
        self.pw, self.base, self.user, self.password = pw, base, user, password
        # WebGL without a GPU (headless): SwiftShader, Chrome's software one.
        args = ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
        if fonts == "stand-in":  # both Google hosts to the local stand-in
            args += [f"--host-resolver-rules=MAP fonts.googleapis.com 127.0.0.1:{PORTS['fonts']},"
                     f"MAP fonts.gstatic.com 127.0.0.1:{PORTS['fonts']}", "--ignore-certificate-errors"]
        elif fonts == "blocked":  # both fail at once, as with no network
            args += ["--host-resolver-rules=MAP fonts.googleapis.com ~NOTFOUND,MAP fonts.gstatic.com ~NOTFOUND"]
        self.browser = pw.chromium.launch(headless=True, args=args)
        self.states: dict[str, dict] = {}

    def device(self, profile: str) -> dict:
        if profile == "phone":
            return dict(self.pw.devices["Pixel 7"])
        return dict(LAPTOP)

    def signed_in(self, profile: str) -> dict:
        """Cookies of a signed-in session for this profile (signed in once,
        through the real sign-in page, unthrottled)."""
        if profile not in self.states:
            ctx = self.browser.new_context(**self.device(profile))
            page = ctx.new_page()
            page.goto(self.base + "/login")
            page.fill('input[autocomplete="username"]', self.user)
            page.fill('input[autocomplete="current-password"]', self.password)
            page.click('button[type="submit"]')
            page.wait_for_url(lambda u: "/login" not in u, timeout=60000)
            self.states[profile] = ctx.storage_state()
            ctx.close()
        return self.states[profile]

    def context(self, profile: str, signed_in: bool = True):
        ctx = self.browser.new_context(**self.device(profile), storage_state=self.signed_in(profile) if signed_in else None)
        ctx.add_init_script(INIT_JS)
        return ctx

    def load(self, page, path: str, kind: str, timeout_ms: int = 60000) -> dict:
        page.goto(self.base + path, wait_until="commit", timeout=timeout_ms)
        extra = {}
        if kind == "case":  # the header and tabs first, then the parts table
            extra["shell_ms"] = _ms(page.wait_for_function(USABLE_JS, arg="case_shell", polling=50,
                                                           timeout=timeout_ms).json_value())
        usable = page.wait_for_function(USABLE_JS, arg=kind, polling=50, timeout=timeout_ms).json_value()
        m = page.evaluate(METRICS_JS)
        longest = sorted(m["long_tasks"], key=lambda t: -t[1])[:3]
        doc = m["doc"]
        extra["page_html"] = {"end_ms": _ms(doc["end"]), "transfer_kb": round(doc["transfer"] / 1024, 1),
                              "size_kb": round(doc["decoded"] / 1024, 1)}
        extra["api_calls"] = [{"path": a["path"], "start_ms": _ms(a["start"]), "end_ms": _ms(a["end"]),
                               "transfer_kb": round((a["transfer"] or 0) / 1024, 1)} for a in m["api"]]
        extra["request_kinds"] = m["kinds"]
        return {"usable_ms": _ms(usable), **extra, "ttfb_ms": _ms(m["ttfb"]), "fcp_ms": _ms(m["fcp"]),
                "lcp_ms": _ms(m["lcp"]), "dcl_ms": _ms(m["dcl"]), "requests": m["requests"],
                "transfer_kb": round(m["transfer_bytes"] / 1024, 1), "tbt_ms": _tbt(m["long_tasks"], usable),
                "longest_tasks_ms": [[_ms(s), _ms(d)] for s, d in longest], "fonts": m["fonts"]}

    def model_ready(self, page, timeout_ms: int = 90000) -> dict:
        """Scrolls the 3D map into view as soon as it is on the page (a
        person going straight to it) and waits until the model is drawn."""
        page.wait_for_selector(".dmap-stage-slot", state="attached", timeout=timeout_ms)
        in_view = page.evaluate("""() => { const r = document.querySelector(".dmap-stage-slot").getBoundingClientRect();
                                   return r.top < innerHeight + 300 && r.bottom > -300; }""")
        if not in_view:
            page.evaluate("""() => document.querySelector(".dmap-stage-slot").scrollIntoView({ block: "center" })""")
        ready = page.wait_for_function(MODEL_READY_JS, polling=50, timeout=timeout_ms).json_value()
        m = page.evaluate(METRICS_JS)
        glb = m["glb"][0] if m["glb"] else None
        big = m["big"][0] if m["big"] else None
        renderer = page.evaluate("""() => { try { const gl = document.createElement("canvas").getContext("webgl");
            const ext = gl && gl.getExtension("WEBGL_debug_renderer_info");
            return ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : (gl ? "webgl" : "none"); } catch (e) { return "error"; } }""")
        return {"model_ready_ms": _ms(ready), "scrolled_to_map": not in_view, "heap_mb": m["heap_mb"],
                "glb": None if not glb else {"file": glb["name"], "start_ms": _ms(glb["start"]), "end_ms": _ms(glb["end"]),
                                             "transfer_kb": round(glb["transfer"] / 1024, 1),
                                             "size_kb": round(glb["decoded"] / 1024, 1)},
                "three_js_chunk": None if not big else {"start_ms": _ms(big["start"]), "end_ms": _ms(big["end"]),
                                                        "transfer_kb": round(big["transfer"] / 1024, 1),
                                                        "size_kb": round(big["decoded"] / 1024, 1)},
                "webgl": renderer}

    def type_into(self, page, locator, label: str) -> dict:
        locator.scroll_into_view_if_needed()
        locator.click()
        page.evaluate("() => { window.__speed.events = []; }")
        page.wait_for_timeout(300)
        t0 = time.perf_counter()
        page.keyboard.type(TYPED_TEXT, delay=KEY_DELAY_MS)
        wall = time.perf_counter() - t0
        page.wait_for_timeout(1000)  # the last key's entry
        events = page.evaluate("() => window.__speed.events")
        durs = keystroke_durations(events, len(TYPED_TEXT))
        procs = [e["proc"] for e in events if e["name"] == "keydown"]
        delays = [e["delay"] for e in events if e["name"] == "keydown"]
        inputs = [e["proc"] for e in events if e["name"] == "input"]
        return {"target": label, "keys": len(TYPED_TEXT), "reported_over_16ms": sum(1 for d in durs if d > 16),
                "p50_ms": _ms(median(durs)), "p95_ms": _ms(percentile(durs, 95)), "max_ms": _ms(max(durs)),
                "keydown_handler_max_ms": _ms(max(procs) if procs else None),
                # Waiting before the key's handlers ran (the page busy with
                # the key before), and the work of React's onChange.
                "input_delay_p50_ms": _ms(median(delays)), "onchange_p50_ms": _ms(median(inputs)),
                "onchange_max_ms": _ms(max(inputs) if inputs else None),
                "typing_wall_s": round(wall, 2), "durations_ms": [_ms(d) for d in durs],
                "verdict": keystroke_verdict(durs, LIMIT_KEY_MS)}

    def close(self):
        self.browser.close()


def measure_pages(run: Run, profile: str, case_id: str, reps: int, log) -> tuple[list, list]:
    paths = {"login": "/login", "overview": "/", "cases": "/reports", "case": f"/reports/{case_id}", "new": "/reports/new"}
    pages, model = [], []
    for kind in PAGES:
        for rep in range(reps):
            ctx = run.context(profile, signed_in=kind != "login")
            page = ctx.new_page()
            _throttle(page)
            for cache in ("cold", "warm"):
                try:
                    row = run.load(page, paths[kind], kind)
                    if kind == "case":
                        m = run.model_ready(page)
                        model.append({"profile": profile, "cache": cache, "rep": rep + 1, "usable_ms": row["usable_ms"], **m})
                    pages.append({"profile": profile, "page": kind, "cache": cache, "rep": rep + 1, **row})
                    log(f"  {profile:6} {kind:8} {cache} #{rep + 1}: usable {row['usable_ms']:.0f} ms"
                        + (f", 3D {model[-1]['model_ready_ms']:.0f} ms" if kind == "case" else ""))
                except Exception as exc:
                    pages.append({"profile": profile, "page": kind, "cache": cache, "rep": rep + 1,
                                  "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                    log(f"  {profile:6} {kind:8} {cache} #{rep + 1}: ERROR {type(exc).__name__}")
            ctx.close()
    return pages, model


def measure_sign_in(run: Run, profile: str) -> dict:
    """From pressing Sign in to the Overview usable (wall clock), throttled,
    on a warm cache (the login page was just loaded)."""
    ctx = run.context(profile, signed_in=False)
    page = ctx.new_page()
    _throttle(page)
    try:
        run.load(page, "/login", "login")
        page.fill('input[autocomplete="username"]', run.user)
        page.fill('input[autocomplete="current-password"]', run.password)
        t0 = time.perf_counter()
        page.click('button[type="submit"]')
        page.wait_for_url(lambda u: "/login" not in u, timeout=60000)
        page.wait_for_function(USABLE_JS, arg="overview", polling=50, timeout=60000)
        return {"profile": profile, "sign_in_to_overview_ms": round((time.perf_counter() - t0) * 1000)}
    except Exception as exc:
        return {"profile": profile, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    finally:
        ctx.close()


# Timeline of one cold load: when the main content is first SHOWN (the
# server's HTML) and when React has attached to it, and every file's
# start and end, to see where the time between the two goes.
MARKS_JS = """
(kind) => {
  const t = performance.now();
  const hyd = (el) => !!el && Object.keys(el).some((k) => k.startsWith("__reactFiber$") || k.startsWith("__reactProps$"));
  const m = window.__marks = window.__marks || {};
  const h1 = document.querySelector("h1");
  const main = kind === "case" ? document.querySelector('select[aria-label^="Remarks for part"]')
                               : document.querySelector("table.triage-table tbody tr");
  if (h1 && !m.heading_shown) m.heading_shown = t;
  if (hyd(h1) && !m.heading_clickable) m.heading_clickable = t;
  if (main && !m.main_shown) m.main_shown = t;
  if (hyd(main) && !m.main_clickable) { m.main_clickable = t; return m; }
  return false;
}
"""

FILES_JS = """
() => {
  const nav = performance.getEntriesByType("navigation")[0];
  const files = performance.getEntriesByType("resource").map((r) => ({
    kind: r.initiatorType, name: new URL(r.name).pathname.split("/").slice(-2).join("/").slice(0, 60),
    start: r.startTime, end: r.responseEnd, transfer: r.transferSize, size: r.decodedBodySize }));
  return { html_end: nav.responseEnd, html_size: nav.decodedBodySize, html_transfer: nav.transferSize, files,
           long_tasks: window.__speed ? window.__speed.longTasks : [] };
}
"""


def measure_timeline(run: Run, profile: str, case_id: str) -> list:
    """One cold load of the case page and the Cases list with every file's
    timing (the queue behind the photo thumbnails, the size of the page)."""
    out = []
    for kind, path in (("case", f"/reports/{case_id}"), ("cases", "/reports")):
        ctx = run.context(profile)
        page = ctx.new_page()
        _throttle(page)
        try:
            page.goto(run.base + path, wait_until="commit", timeout=60000)
            marks = page.wait_for_function(MARKS_JS, arg=kind, polling=50, timeout=60000).json_value()
            d = page.evaluate(FILES_JS)
            out.append({"profile": profile, "page": kind, "marks_ms": {k: _ms(v) for k, v in marks.items()},
                        "html": {"end_ms": _ms(d["html_end"]), "size_kb": round(d["html_size"] / 1024, 1),
                                 "transfer_kb": round(d["html_transfer"] / 1024, 1)},
                        "files": [{"kind": f["kind"], "name": f["name"], "start_ms": _ms(f["start"]),
                                   "end_ms": _ms(f["end"]), "transfer_kb": round((f["transfer"] or 0) / 1024, 1),
                                   "size_kb": round((f["size"] or 0) / 1024, 1)}
                                  for f in sorted(d["files"], key=lambda f: f["start"])],
                        "long_tasks_ms": [[_ms(s), _ms(t)] for s, t in d["long_tasks"] if t > 50]})
        except Exception as exc:
            out.append({"profile": profile, "page": kind, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
        finally:
            ctx.close()
    return out


def measure_typing(run: Run, profile: str, case_id: str) -> list:
    """Typing on the case page, the 3D map drawn: in the Cover page's
    "Requested by" (Damage detection and Cover mounted), then in Annex C's
    notes after opening every tab (all five mounted, the heaviest page)."""
    ctx = run.context(profile)
    page = ctx.new_page()
    _throttle(page)
    out = []
    try:
        run.load(page, f"/reports/{case_id}", "case")
        run.model_ready(page)
        tab = lambda name: page.locator(".case-tab-bar .case-tab", has_text=name).first  # noqa: E731
        tab("Cover page").click()
        field = page.locator("label.cover-field", has_text=re.compile(r"^\s*Requested by")).locator("input").first
        out.append({"profile": profile, **run.type_into(page, field, "Cover page: Requested by")})
        for name in ("Annex A", "Annex B", "Annex C"):
            tab(name).click()
            page.wait_for_timeout(1500)
        notes = page.locator('textarea[placeholder="Anything the next person should know"]').first
        out.append({"profile": profile, **run.type_into(page, notes, "Annex C: notes (all 5 tabs open)")})
    except Exception as exc:
        out.append({"profile": profile, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    finally:
        ctx.close()  # never saved: the typing stays unsaved
    return out


def measure_upload(run: Run, profile: str, name: str, photos: list[Path], log) -> dict:
    """New case: choose the photos, watch the progress line every 250 ms
    until all are up (or failed, or the time ran out), then delete the
    draft it made."""
    total = sum(p.stat().st_size for p in photos)
    # Enough for every byte at the slowed upload speed, twice, plus the
    # four tries of a photo that times out (lib/intake.ts: 2 min each).
    budget_s = 2 * total / SLOW_4G["up_bps"] + 4 * 125 + 60
    ctx = run.context(profile)
    page = ctx.new_page()
    _throttle(page)
    result = {"set": name, "photos": len(photos), "total_mb": round(total / 1e6, 1),
              "avg_photo_mb": round(total / len(photos) / 1e6, 2), "profile": profile}
    draft = None
    try:
        run.load(page, "/reports/new", "new")
        t0 = time.perf_counter()
        page.set_input_files('input[type="file"][accept^="image"]', [str(p) for p in photos])
        samples, first, max_retrying, reasons = [], None, 0, set()
        while time.perf_counter() - t0 < budget_s:
            s = page.evaluate("""() => {
                const row = document.querySelector(".intake-progress-row span");
                const chips = [...document.querySelectorAll(".intake-upload-notes .intake-chip")].map((c) => c.textContent);
                const retrying = document.querySelectorAll(".intake-tile.pending.retrying").length;
                const reasons = [...document.querySelectorAll(".intake-tile.pending .intake-tile-reason span")].map((e) => e.textContent);
                return { text: row ? row.textContent : null, chips, retrying, reasons }; }""")
            t = round(time.perf_counter() - t0, 2)
            max_retrying = max(max_retrying, s["retrying"])
            reasons.update(s["reasons"])
            if s["text"]:
                m = re.search(r"(Uploading|Uploaded)\s+(\d+)\s*/\s*(\d+)", s["text"])
                if m:
                    first = first if first is not None else t
                    done, of = int(m.group(2)), int(m.group(3))
                    if not samples or samples[-1][1] != done:
                        samples.append((t, done, of))
                        if done % 10 == 0 or s["retrying"]:
                            log(f"    {t:7.1f} s  {s['text'].strip()}" + (f", {s['retrying']} retrying" if s["retrying"] else ""))
                    failed = sum(int(x) for c in s["chips"] for x in re.findall(r"(\d+) failed", c))
                    refused = sum(int(x) for c in s["chips"] for x in re.findall(r"(\d+) refused", c))
                    if m.group(1) == "Uploaded":
                        result.update(finished=done, failed=failed, refused=refused)
                        break
            page.wait_for_timeout(250)
        else:
            result["error"] = f"not finished after {budget_s:.0f} s"
        result.update(progress_seen=first is not None, first_progress_s=first, done_s=round(time.perf_counter() - t0, 1),
                      samples=samples[:200], max_retrying_at_once=max_retrying, failure_reasons=sorted(reasons))
        result.setdefault("finished", samples[-1][1] if samples else 0)
        result["effective_kbps_up"] = round(total / 1024 / max(result["done_s"], 0.1), 1)
        m = re.search(r"draft=([^&]+)", page.url)
        draft = m.group(1) if m else None
        log(f"  upload {name}: {result.get('finished')}/{len(photos)} in {result['done_s']} s"
            + (f" ({result['error']})" if result.get("error") else ""))
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        ctx.close()
    if draft:
        result["draft_deleted"] = _delete(run, draft)
    result["verdict"] = upload_verdict(result)
    return result


def _delete(run: Run, report_id: str) -> int:
    ctx = run.context("laptop")
    try:
        return ctx.request.delete(f"{run.base}/api/reports/{report_id}", headers={"origin": run.base}).status
    finally:
        ctx.close()


def measure_render(run: Run, case_id: str) -> dict:
    """PDF times, unthrottled (the server's own time): the no-photos PDF is
    rendered fresh on every download; the full one is kept once made."""
    ctx = run.context("laptop")
    out = {}
    try:
        for label, path in (("pdf_no_photos_s", f"/reports/{case_id}/download?photos=0"),
                            ("pdf_full_s", f"/reports/{case_id}/download")):
            t0 = time.perf_counter()
            r = ctx.request.get(run.base + path, timeout=300000)
            out[label] = round(time.perf_counter() - t0, 2)
            out[label.replace("_s", "_status")] = r.status
            out[label.replace("_s", "_mb")] = round(len(r.body()) / 1e6, 2) if r.ok else None
        t0 = time.perf_counter()
        r = ctx.request.get(run.base + "/api/health")
        out["health_ms"] = round((time.perf_counter() - t0) * 1000)
    finally:
        ctx.close()
    return out


def make_case(run: Run, photos: int, parts: int, log) -> str:
    """A made-up hatchback case on a running stack, through its own API
    (unthrottled; 0 AI calls: upload, the form, file). For staging."""
    ctx = run.context("laptop")
    req, origin = ctx.request, {"origin": run.base}
    try:
        r = req.post(f"{run.base}/api/intake", headers=origin)
        rid = r.json()["id"]
        grain = None
        for i in range(1, photos + 1):
            data, grain = synthetic_photo(i, (1600, 1200), 350_000, grain)
            r = req.post(f"{run.base}/api/intake/{rid}/photos", headers=origin, timeout=120000,
                         multipart={"file": {"name": f"speed-{i:02d}.jpg", "mimeType": "image/jpeg", "buffer": data},
                                    "position": str(i)})
            if not r.ok:
                raise SystemExit(f"make-case: photo {i} failed ({r.status})")
        sys.path.insert(0, str(ROOT))
        draft = speed_draft(photos, parts)
        r = req.put(f"{run.base}/api/intake/{rid}/data", headers=origin, data={"data": draft})
        if not r.ok:
            raise SystemExit(f"make-case: the form failed ({r.status})")
        t0 = time.perf_counter()
        r = req.post(f"{run.base}/api/intake/{rid}/finalize", headers=origin, data={"data": draft}, timeout=300000)
        if not r.ok:
            raise SystemExit(f"make-case: filing failed ({r.status})")
        log(f"make-case: {rid} filed in {time.perf_counter() - t0:.1f} s (includes its PDF render)")
        return rid
    finally:
        ctx.close()


def run_measurements(*, base: str, user: str, password: str, case_id: str | None, out: Path, reps: int,
                     profiles: list[str], fonts: str, uploads: list[str], stack: str, seed: dict | None = None,
                     cleanup: bool = False, make: bool = False) -> dict:
    from playwright.sync_api import sync_playwright

    out.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)
    lines: list[str] = []

    log_file = out / "speed.log"
    log_file.write_text("", encoding="utf-8")

    def log(msg: str):
        print(msg, flush=True)
        lines.append(msg)
        with log_file.open("a", encoding="utf-8") as f:  # as it goes: a long run cut short keeps its numbers
            f.write(msg + "\n")

    def save():
        (out / "speed.partial.json").write_text(json.dumps(result, indent=2), encoding="utf-8")

    result: dict = {"meta": {
        "stack": stack, "base": base, "started_utc": started.isoformat(timespec="seconds"),
        "commit": _git_head(), "network": "DevTools Slow 4G", "latency_ms": SLOW_4G["latency_ms"],
        "down_kBps": round(SLOW_4G["down_bps"] / 1000, 1), "up_kBps": round(SLOW_4G["up_bps"] / 1000, 1),
        "cpu_slowdown": CPU_SLOWDOWN, "reps": reps, "profiles": profiles, "fonts": fonts, "seed": seed,
        # The slowdown is relative: 4x this machine's own speed.
        "host": f"{platform.system()} {platform.release()}, {platform.processor() or '?'}, {os.cpu_count()} logical CPUs"}}
    photos_dir = Path(tempfile.mkdtemp(prefix="speed-photos-"))
    made = None
    try:
        with sync_playwright() as pw:
            run = Run(pw, base, user, password, fonts)
            result["meta"]["browser"] = run.browser.version
            try:
                if make:
                    case_id = made = make_case(run, 40, 30, log)
                if not case_id:
                    raise SystemExit("No case to measure: give --case <id> or --make-case")
                result["meta"]["case_id"] = case_id
                result["pages"], result["model"], result["typing"], result["sign_in"] = [], [], [], []
                for profile in profiles:
                    log(f"[{profile}] page loads ({reps} cold + {reps} warm each)")
                    pages, model = measure_pages(run, profile, case_id, reps, log)
                    result["pages"] += pages
                    result["model"] += model
                    save()
                    result["sign_in"].append(measure_sign_in(run, profile))
                    if profile == profiles[0]:
                        result["timeline"] = measure_timeline(run, profile, case_id)
                        for t in result["timeline"]:
                            log(f"  {profile:6} timeline {t['page']}: {t.get('marks_ms', t.get('error'))}")
                    log(f"[{profile}] typing on the case page")
                    result["typing"] += measure_typing(run, profile, case_id)
                    for t in result["typing"][-2:]:
                        log(f"  {profile:6} typing {t.get('target')}: p95 {t.get('p95_ms')} ms, max {t.get('max_ms')} ms"
                            + (f" ({t['error']})" if t.get("error") else ""))
                    save()
                result["upload"] = []
                for name in uploads:
                    spec = UPLOAD_SETS[name]
                    files, grain = [], None
                    for i in range(1, spec["count"] + 1):
                        data, grain = synthetic_photo(100 + i, spec["size"], spec["bytes"], grain)
                        f = photos_dir / f"{name}-{i:02d}.jpg"
                        f.write_bytes(data)
                        files.append(f)
                    log(f"[laptop] upload {name}: {len(files)} photos, {sum(f.stat().st_size for f in files) / 1e6:.1f} MB")
                    result["upload"].append(measure_upload(run, "laptop", name, files, log))
                    save()
                result["render"] = measure_render(run, case_id)
                if made and cleanup:
                    result["meta"]["made_case_deleted"] = _delete(run, made)
            finally:
                run.close()
    finally:
        shutil.rmtree(photos_dir, ignore_errors=True)
    result["verdicts"] = verdicts(result)
    result["meta"]["minutes"] = round((datetime.now(timezone.utc) - started).total_seconds() / 60, 1)
    (out / "speed.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (out / "speed.md").write_text(summary_md(result), encoding="utf-8")
    log(f"\nwritten: {out / 'speed.json'} and {out / 'speed.md'}")
    print(summary_md(result))
    return result


def verdicts(result: dict) -> list[dict]:
    """One line per check and profile: the numbers and PASS / FAIL."""
    out = []
    for profile in result["meta"]["profiles"]:
        for kind in PAGES:
            rows = [r for r in result.get("pages", []) if r["profile"] == profile and r["page"] == kind and "usable_ms" in r]
            cold = [r["usable_ms"] for r in rows if r["cache"] == "cold"]
            warm = [r["usable_ms"] for r in rows if r["cache"] == "warm"]
            out.append({"check": f"page {kind}", "profile": profile, "cold_median_ms": _ms(median(cold)),
                        "cold_max_ms": _ms(max(cold) if cold else None), "warm_median_ms": _ms(median(warm)),
                        "limit_ms": LIMIT_PAGE_MS, "verdict": page_verdict(cold, warm, LIMIT_PAGE_MS)})
        rows = [r for r in result.get("model", []) if r["profile"] == profile and r.get("model_ready_ms")]
        cold = [r["model_ready_ms"] for r in rows if r["cache"] == "cold"]
        warm = [r["model_ready_ms"] for r in rows if r["cache"] == "warm"]
        out.append({"check": "case page with 3D", "profile": profile, "cold_median_ms": _ms(median(cold)),
                    "cold_max_ms": _ms(max(cold) if cold else None), "warm_median_ms": _ms(median(warm)),
                    "limit_ms": LIMIT_CASE_3D_MS, "verdict": page_verdict(cold, warm, LIMIT_CASE_3D_MS)})
        for t in result.get("typing", []):
            if t["profile"] == profile:
                out.append({"check": f"typing: {t.get('target', '?')}", "profile": profile, "p95_ms": t.get("p95_ms"),
                            "max_ms": t.get("max_ms"), "limit_ms": LIMIT_KEY_MS,
                            "verdict": t.get("verdict", "FAIL" if t.get("error") else "BLOCKED"),
                            **({"error": t["error"]} if t.get("error") else {})})
    for u in result.get("upload", []):
        out.append({"check": f"upload {u['set']} ({u['photos']} x {u['avg_photo_mb']} MB)", "profile": u["profile"],
                    "first_progress_s": u.get("first_progress_s"), "done_s": u.get("done_s"),
                    "finished": f"{u.get('finished')}/{u['photos']}", "failed": u.get("failed"), "verdict": u["verdict"],
                    **({"error": u["error"]} if u.get("error") else {})})
    return out


def summary_md(result: dict) -> str:
    meta = result["meta"]
    lines = [f"# Speed run ({meta['stack']})", "",
             f"- {meta['started_utc']} UTC, commit {meta.get('commit')}, Chromium {meta.get('browser')}, "
             f"{meta.get('minutes')} min; {meta.get('host')}",
             f"- {meta['network']}: {meta['latency_ms']} ms latency, {meta['down_kBps']} kB/s down, "
             f"{meta['up_kBps']} kB/s up; CPU {meta['cpu_slowdown']}x slower; fonts: {meta['fonts']}",
             f"- case {meta.get('case_id')}; seed {json.dumps(meta.get('seed'))}", "",
             "| check | profile | numbers | limit | verdict |", "|---|---|---|---|---|"]
    for v in result.get("verdicts", []):
        nums = ", ".join(f"{k} {v[k]}" for k in ("cold_median_ms", "cold_max_ms", "warm_median_ms", "p95_ms", "max_ms",
                                                   "first_progress_s", "done_s", "finished", "failed", "error")
                         if v.get(k) is not None)
        lines.append(f"| {v['check']} | {v['profile']} | {nums} | {v.get('limit_ms', '')} | {v['verdict']} |")
    for s in result.get("sign_in", []):
        lines.append(f"\nSign in -> Overview usable ({s['profile']}): {s.get('sign_in_to_overview_ms', s.get('error'))} ms")
    if result.get("render"):
        lines.append(f"\nRender (unthrottled): {json.dumps(result['render'])}")
    for m in result.get("model", [])[:1]:
        lines.append(f"\n3D: {json.dumps(m.get('glb'))}; WebGL {m.get('webgl')}")
    for t in result.get("timeline", []):
        lines.append(f"\nTimeline, {t['page']} ({t['profile']}, cold): {json.dumps(t.get('marks_ms', t.get('error')))}; "
                     f"page HTML {json.dumps(t.get('html'))}; {len(t.get('files', []))} files")
    return "\n".join(lines) + "\n"


def _git_head() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=REPO, capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except Exception:
        return None


def cmd_measure(args) -> int:
    user, password = os.environ.get("SPEED_USER", ""), os.environ.get("SPEED_PASSWORD", "")
    if not user or not password:
        raise SystemExit("Set SPEED_USER and SPEED_PASSWORD (a made-up test account; never printed)")
    if args.make_case:
        sys.path.insert(0, str(ROOT))
    result = run_measurements(base=args.base.rstrip("/"), user=user, password=password, case_id=args.case,
                              out=Path(args.out), reps=args.reps, profiles=args.profiles, fonts=args.fonts,
                              uploads=args.uploads, stack=args.stack, cleanup=args.cleanup, make=args.make_case)
    return 0 if result else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--out", required=True, help="folder for speed.json and speed.md")
        p.add_argument("--reps", type=int, default=3, help="cold + warm loads per page and profile (default 3)")
        p.add_argument("--profiles", nargs="*", default=list(PROFILES), choices=PROFILES)
        p.add_argument("--uploads", nargs="*", default=list(UPLOAD_SETS), choices=list(UPLOAD_SETS))

    p = sub.add_parser("build", help="build the dashboard with production's build arguments")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("local", help="the whole sandbox run on this PC")
    common(p)
    p.add_argument("--state", help="state folder (default: a new temp folder, deleted after)")
    p.add_argument("--keep-state", action="store_true")
    p.add_argument("--photos", type=int, default=40)
    p.add_argument("--parts", type=int, default=30)
    p.add_argument("--list-cases", type=int, default=300)
    p.add_argument("--list-thumbs", type=int, default=30, help="how many of the newest list cases have a thumbnail")
    p.add_argument("--fonts", choices=("stand-in", "blocked"), default="stand-in")
    p.set_defaults(fn=cmd_local)

    p = sub.add_parser("measure", help="measure a running stack (staging)")
    common(p)
    p.add_argument("--base", required=True, help="the stack's address, e.g. https://carlink-staging....")
    p.add_argument("--case", help="a case to open (a hatchback with photos; else --make-case)")
    p.add_argument("--make-case", action="store_true", help="file a made-up 40-photo, 30-part hatchback case first")
    p.add_argument("--cleanup", action="store_true", help="delete the case --make-case filed, at the end")
    p.add_argument("--stack", default="staging")
    p.add_argument("--fonts", choices=("real", "stand-in", "blocked"), default="real",
                   help="real: Google's own (staging); a local stack: stand-in (serve-fonts running) or blocked")
    p.set_defaults(fn=cmd_measure)

    p = sub.add_parser("seed")
    p.add_argument("--state", required=True)
    p.add_argument("--photos", type=int, default=40)
    p.add_argument("--parts", type=int, default=30)
    p.add_argument("--list-cases", type=int, default=300)
    p.add_argument("--list-thumbs", type=int, default=30)
    p.set_defaults(fn=cmd_seed)
    p = sub.add_parser("serve-api")
    p.add_argument("--state", required=True)
    p.add_argument("--port", type=int, default=PORTS["api"])
    p.set_defaults(fn=cmd_serve_api)
    p = sub.add_parser("serve-front")
    p.add_argument("--port", type=int, default=PORTS["front"])
    p.add_argument("--api", required=True)
    p.add_argument("--dashboard", required=True)
    p.set_defaults(fn=cmd_serve_front)
    p = sub.add_parser("serve-fonts")
    p.add_argument("--state", required=True)
    p.add_argument("--port", type=int, default=PORTS["fonts"])
    p.set_defaults(fn=cmd_serve_fonts)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
