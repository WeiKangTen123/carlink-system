"""The PDF maker must treat typed text as text and never touch the network.

Why this exists: the template rendered fields unescaped and Chromium loaded
the page with the network on, so a reporter name like
<iframe src=http://internal-host/> (typed into the dashboard, or sent to the
Telegram bot by anyone) pulled that internal page into the PDF.

    python scripts/test_pdf_safety.py
"""
import base64
import re
import copy
import io
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="pdf-safety-")
os.environ.setdefault("STORAGE_DIR", _tmp)
# Its own database too (something it imports opens one): never the
# checkout's carlink.db, so it can run beside the other scripts.
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(_tmp, 'test.db').as_posix()}")

from PIL import Image  # noqa: E402

import app.rendering.renderer as renderer  # noqa: E402
from app.config import settings  # noqa: E402
from render_sample import SAMPLE_CAR_REPORT  # noqa: E402


def has_image(pdf: Path) -> bool:
    return re.search(rb"/Subtype\s*/Image", pdf.read_bytes()) is not None


def ok(msg: str) -> None:
    print(f"    ok   {msg}")


hits: list[str] = []


class Recorder(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<h1>INTERNAL PAGE</h1>")

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"

ATTACKS = [
    f'<iframe src="{BASE}/iframe"></iframe>',
    f'<img src="{BASE}/img">',
    f'<meta http-equiv="refresh" content="0;url={BASE}/refresh">',
    f'<link rel="stylesheet" href="{BASE}/css">',
    f'<script>fetch("{BASE}/script")</script>',
]
PAYLOAD = "".join(ATTACKS)

out_dir = Path(tempfile.mkdtemp(prefix="pdf-out-"))


def hostile_report() -> dict:
    report = copy.deepcopy(SAMPLE_CAR_REPORT)
    report["reporter_name"] = PAYLOAD
    report["report_id"] = PAYLOAD
    report["annex_a"] = {"items": [{
        "part_name": PAYLOAD, "condition": PAYLOAD, "action": "Replace", "qty": 1,
        "workshop_est": 100.0, "adjusted_cost": 90.0, "discount_pct": None, "is_net_item": False,
    }]}
    report["sign_off"] = {"surveyor_name": "x", "qualifications": PAYLOAD, "license_number": PAYLOAD}
    return report


# 1. Typed fields come out escaped in the HTML handed to Chromium.
captured: list[str] = []
real_html_to_pdf = renderer.html_to_pdf
renderer.html_to_pdf = lambda html, path, slot_wait=None: captured.append(html)
try:
    renderer.render_pdf(hostile_report(), [], str(out_dir / "captured.pdf"))
finally:
    renderer.html_to_pdf = real_html_to_pdf
html = captured[0]
for tag in ("<iframe", "<img src=\"http", "<meta http-equiv", "<link rel", "<script>"):
    assert tag not in html, f"{tag!r} reached the page unescaped"
assert "&lt;iframe" in html
assert "Requested by" in html and "WX 8888 A" in html  # the rest still renders
ok("typed fields are escaped (iframe, img, meta refresh, link, script)")

# 2. A whole hostile report renders, and nothing is fetched.
pdf = out_dir / "hostile.pdf"
renderer.render_pdf(hostile_report(), [], str(pdf))
assert pdf.exists() and pdf.stat().st_size > 1000
assert hits == [], f"PDF maker fetched {hits}"
ok("a hostile report renders to a PDF and makes no requests")

# 3. Even raw markup that skipped escaping can't reach the network.
raw = out_dir / "raw.pdf"
renderer.html_to_pdf(f"<html><head>{ATTACKS[2]}{ATTACKS[3]}</head><body>{PAYLOAD}</body></html>", str(raw))
assert raw.exists()
assert hits == [], f"raw markup fetched {hits}"
ok("raw iframe/img/refresh/stylesheet/script markup is blocked offline")

# 4. Inline (data:) images still print -- photos depend on them.
buf = io.BytesIO()
Image.new("RGB", (400, 300), (200, 30, 30)).save(buf, "PNG")
data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
with_img = out_dir / "with_img.pdf"
without_img = out_dir / "without_img.pdf"
renderer.html_to_pdf(f'<html><body><img src="{data_uri}"></body></html>', str(with_img))
renderer.html_to_pdf("<html><body>no image</body></html>", str(without_img))
assert has_image(with_img), "data: image missing from the PDF"
assert not has_image(without_img)
ok("data: URI images are still embedded")

# 5. A report's real photos still make it into the PDF.
photo = out_dir / "photo.jpg"
Image.new("RGB", (800, 600), (30, 120, 200)).save(photo, "JPEG")
with_photo = out_dir / "with_photo.pdf"
renderer.render_pdf(copy.deepcopy(SAMPLE_CAR_REPORT), [str(photo)], str(with_photo))
assert has_image(with_photo), "case photo missing from the PDF"
assert hits == []
ok("case photos are still embedded in a normal report")

# 6. The time limit stops a real Chromium (system check R-L8; the logic
# itself, on a fake, is scripts/test_render_time_limit.py). 3,000 page
# breaks load at once and take several seconds to print, so a 1.5 s limit
# lands while Chromium is busy: the processes it lists are stopped, the
# render ends in RenderTimeout, its slot is free, and the next one prints.
stopped: list[int] = []
real_kill = renderer._kill_process
# Its Chromium profile folder (Playwright's playwright_chromiumdev_profile-*,
# left behind after a stop): the renderer finds it on Chromium's command
# line (/proc, so Linux: CI and the containers) and removes it. Playwright
# makes it in its driver's temp folder: a folder of this test's own here, so
# no other render's folder is in the count.
own_tmp = Path(_tmp, "chromium-tmp")
own_tmp.mkdir()
temp_vars = {var: os.environ.get(var) for var in ("TMPDIR", "TEMP", "TMP")}
os.environ.update({var: str(own_tmp) for var in temp_vars})
removed: list[list[str]] = []
real_remove = renderer._remove_profiles


def recording_remove(paths: list[str]) -> None:
    removed.append(list(paths))
    real_remove(paths)


def recording_kill(pid: int) -> None:
    stopped.append(pid)
    real_kill(pid)


slow_page = "<html><body>" + "".join(
    f'<div style="page-break-after:always">Made-up page {i}</div>' for i in range(3000)) + "</body></html>"
too_slow = out_dir / "too_slow.pdf"
renderer._kill_process = recording_kill
renderer._remove_profiles = recording_remove
started = time.monotonic()
try:
    with mock.patch.object(settings, "pdf_render_timeout_seconds", 1.5):
        renderer.html_to_pdf(slow_page, str(too_slow))
    raise AssertionError("a render past the time limit still made its PDF")
except renderer.RenderTimeout:
    pass
finally:
    renderer._kill_process = real_kill
    renderer._remove_profiles = real_remove
    for var, value in temp_vars.items():
        if value is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = value
took = time.monotonic() - started
assert stopped, "no Chromium process was stopped"
assert took < 60, f"the render took {took:.1f}s to end after its 1.5 s limit"
assert renderer._render_slots._value == renderer.MAX_CONCURRENT_RENDERS, "its slot was not freed"
left = sorted(p.name for p in own_tmp.glob("playwright_chromiumdev_profile-*"))
if Path("/proc/self/cmdline").exists():
    assert len(removed) == 1 and len(removed[0]) == 1 and Path(removed[0][0]).parent == own_tmp, \
        f"the render didn't find its own profile folder on Chromium's command line: {removed}"
    assert left == [], f"a stopped render left its Chromium profile folder: {left}"
    ok("a render past the time limit leaves no Chromium profile folder (found on its command line, removed)")
else:
    print("  skip the profile folder check: no /proc here (Linux only; CI runs it)")
after = out_dir / "after_timeout.pdf"
renderer.html_to_pdf("<html><body>Made-up page after the stop</body></html>", str(after))
assert after.read_bytes().startswith(b"%PDF-")
ok(f"a render past the time limit: Chromium stopped ({len(stopped)} processes), RenderTimeout after "
   f"{took:.1f}s, the slot free, the next render prints")

server.shutdown()
print("\n  all PDF safety assertions passed\n")
