"""How long the biggest case's PDF takes, and how much memory it needs (QA
plan 20 Dec 2026, G4/G12, safety review L7). Not a test: a measurement,
run by hand. No AI call, ever (the client is switched off first).

    python scripts/measure_render.py --sandbox                 # this PC: a temporary database
    docker exec -i carlink_staging_api python - --photos 40 < scripts/measure_render.py   # staging

One made-up case is made through the app's own routes, in this process:
N synthetic photos (phone-sized 4032x3024 JPEGs drawn here, "SYNTHETIC
TEST PHOTO" on each; never a real photo), uploaded and attached as the
case page does (POST /reports/{id}/upload-photos, PUT /reports/{id}: that
save renders the PDF), then 45 Annex A lines, 6 labour lines and the
letter's figures; then the report downloaded twice: the full PDF with the
photo appendix (GET /reports/{id}/download) and the four pages without it
(?photos=0). Each step's seconds are printed -- and each render's inside
it, whole and its Chromium part -- with the PDF's size and, in a
container, the container's memory (cgroup memory.current, sampled every
0.2 s: before, peak during the step, and its cap, memory.max). The case
is deleted afterwards (--keep keeps it).

Anywhere but --sandbox it refuses unless this is staging (the same checks
as seed_staging.py: CARLINK_STACK=staging, staging's AI lane, not
production's address), and signs in as staging-admin with a session made
here (never a password; signed out at the end). Pass (QA plan G4): each
render under 60 s, the peak under 75% of the cap.
"""
import argparse
import io
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

# Piped in (python - < measure_render.py), __file__ is "<stdin>": the working
# folder is then the app's (docker exec starts in the image's WORKDIR, /app).
_HERE = Path(globals().get("__file__") or "<stdin>")
ROOT = _HERE.resolve().parent.parent if _HERE.is_file() else Path.cwd()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

PLATE = "TST 4040 Q"
MARK = "[QA Q1 render timing]"
CGROUP = Path("/sys/fs/cgroup")


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--sandbox", action="store_true", help="a temporary database and storage on this PC")
    p.add_argument("--photos", type=int, default=40, help="synthetic photos on the case (default 40; the cap is 150)")
    p.add_argument("--lines", type=int, default=45, help="Annex A lines (default 45: Annex A over two pages)")
    p.add_argument("--keep", action="store_true", help="keep the case afterwards")
    return p.parse_args(argv)


# ---------------------------------------------------------------- memory

def _cgroup_file(*names: str) -> Path | None:
    for name in names:
        if (CGROUP / name).exists():
            return CGROUP / name
    return None


class MemoryPeak:
    """The container's memory while a block runs (cgroup v2, or v1)."""

    current = _cgroup_file("memory.current", "memory/memory.usage_in_bytes")
    cap = _cgroup_file("memory.max", "memory/memory.limit_in_bytes")

    def __init__(self):
        self.before = self.peak = self._read()
        self._stop = threading.Event()

    def _read(self) -> int | None:
        try:
            return int(self.current.read_text().strip()) if self.current else None
        except (OSError, ValueError):
            return None

    def _watch(self):
        while not self._stop.wait(0.2):
            now = self._read()
            if now is not None and (self.peak is None or now > self.peak):
                self.peak = now

    def __enter__(self):
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()

    @classmethod
    def cap_bytes(cls) -> int | None:
        try:
            text = cls.cap.read_text().strip() if cls.cap else ""
            return int(text) if text.isdigit() and int(text) < 1 << 60 else None
        except OSError:
            return None

    def say(self) -> str:
        if self.peak is None:
            return "memory: n/a (not in a container)"
        cap = self.cap_bytes()
        mib = 1024 * 1024
        share = f", {100 * self.peak / cap:.0f}% of the {cap // mib} MiB cap" if cap else ""
        return f"memory: {self.before // mib} MiB before, peak {self.peak // mib} MiB{share}"


# ---------------------------------------------------------------- photos

def synthetic_photo(n: int) -> bytes:
    """A 4032x3024 JPEG (a phone's size) that is plainly not a real car."""
    from PIL import Image, ImageDraw

    w, h = 4032, 3024
    img = Image.new("RGB", (w, h), (90 + n % 60, 110, 140))
    d = ImageDraw.Draw(img)
    for y in range(0, h, 12):
        d.line([(0, y), (w, y)], fill=(70 + (y * (n + 3)) % 120, 90 + y // 30, 150 - y // 30))
    d.rounded_rectangle([600, 1300, 3400, 2200], radius=120, fill=(170, 170, 180), outline=(20, 20, 20), width=12)
    d.rectangle([0, 0, w, 360], fill=(255, 230, 0))
    d.text((60, 60), f"SYNTHETIC TEST PHOTO {n:03d} - not a real vehicle - {PLATE}", fill=(0, 0, 0), font_size=150)
    # Grain, so the file is about as big as a phone's.
    noise = Image.effect_noise((w, h), 40).convert("RGB")
    img = Image.blend(img, noise, 0.18)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


# ------------------------------------------------------------------- run

def _sandbox_env() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="measure-render-"))
    (tmp / "storage").mkdir()
    os.environ["STORAGE_DIR"] = str((tmp / "storage").resolve())
    os.environ["SECRETS_DIR"] = str((tmp / "secrets").resolve())
    os.environ["DATABASE_URL"] = f"sqlite:///{(tmp / 'test.db').as_posix()}"
    os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
    os.environ["TELEGRAM_BOT_TOKEN"] = ""
    os.environ["MIN_FREE_DISK_GB"] = "0"
    from fake_secrets import fake_google_key

    os.environ["GEMINI_API_KEY"] = fake_google_key("SyFakeCompanyKeyForMeasureRender0001")


def _client(sandbox: bool):
    from fastapi.testclient import TestClient

    import app.api.main as main

    client = TestClient(main.app, base_url="https://carlink-measure.test")
    if sandbox:
        from auth_helpers import sign_in

        sign_in(client, role="admin", name="QA Render Timing")
        return client
    from app.auth.core import SESSION_COOKIE, create_session
    from app.reports.db import SessionLocal
    from app.reports.models import User

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == "staging-admin@example.com").first()
        if user is None:
            sys.exit("measure_render: staging-admin is not there (run scripts/seed_staging.py first)")
        token = create_session(db, user)
        db.commit()
    finally:
        db.close()
    client.cookies.set(SESSION_COOKIE, token)
    return client


def _ok(response, what: str):
    if response.status_code >= 300:
        sys.exit(f"measure_render: {what} failed: {response.status_code} {response.text[:300]}")
    return response


# Each render a step set off: (what, seconds, error or "").
RENDERS: list[tuple[str, float, str]] = []


def _instrument() -> None:
    """Times every render the routes start: render_pdf whole (the photos
    made into the PDF's copies included) and its Chromium part."""
    import app.api.main as main
    from app.rendering import renderer

    def timing(name, real):
        def wrapper(*args, **kwargs):
            started, error = time.monotonic(), ""
            try:
                return real(*args, **kwargs)
            except BaseException as exc:
                error = type(exc).__name__
                raise
            finally:
                RENDERS.append((name, time.monotonic() - started, error))
        return wrapper

    main.render_pdf = timing("render_pdf", main.render_pdf)
    renderer.html_to_pdf = timing("Chromium", renderer.html_to_pdf)


def _timed(what: str, call):
    RENDERS.clear()
    with MemoryPeak() as memory:
        started = time.monotonic()
        response = call()
        seconds = time.monotonic() - started
    size = len(response.content) if response.headers.get("content-type", "").startswith("application/pdf") else None
    extra = f", {size / 1024 / 1024:.1f} MB" if size else ""
    print(f"  {what}: {response.status_code} in {seconds:.1f} s{extra}; {memory.say()}")
    for name, took, error in RENDERS:
        print(f"      {name} {took:.1f} s" + (f" FAILED ({error})" if error else ""))
    render = max((took for name, took, _ in RENDERS if name == "render_pdf"), default=0.0)
    return response, render


def main(argv=None) -> int:
    args = parse_args(argv)
    if not 1 <= args.photos <= 150 or not 1 <= args.lines <= 300:
        sys.exit("measure_render: --photos 1-150, --lines 1-300")
    if args.sandbox:
        _sandbox_env()
    else:
        from seed_staging import refuse_unless_staging

        refuse_unless_staging()
    import app.ai.structured as structured

    def _no_ai(*_a, **_k):
        raise RuntimeError("measure_render makes no AI calls")

    structured.get_client = _no_ai
    from app.reports.db import init_db

    init_db()
    _instrument()
    client = _client(args.sandbox)
    draft = {"category": ["Vehicle Collision or Damage"], "description": f"{MARK} made-up case",
             "vehicle_info": {"plate_number": PLATE, "make": "Testmake", "model": "Leakville"},
             "insurance_details": {"workshop_assigned": "Leakville Test Motors"}}
    rid = _ok(client.post("/reports", json={"draft": draft}), "new case").json()["id"]
    print(f"measure_render: case {rid}, {args.photos} synthetic photo(s), {args.lines} Annex A line(s)")
    started = time.monotonic()
    temp_paths, sizes = [], []
    for first in range(1, args.photos + 1, 10):
        batch = [(f"qa-render-{n:03d}.jpg", synthetic_photo(n), "image/jpeg")
                 for n in range(first, min(first + 10, args.photos + 1))]
        sizes += [len(f[1]) for f in batch]
        r = _ok(client.post(f"/reports/{rid}/upload-photos", files=[("photos", f) for f in batch]), "upload")
        temp_paths += r.json()["temp_photo_paths"]
    print(f"  photos drawn and uploaded: {time.monotonic() - started:.1f} s "
          f"({sum(sizes) / len(sizes) / 1024 / 1024:.1f} MB each on average)")
    results = []
    _, s = _timed("save with the photos (PUT /reports/{id}: renders the PDF)",
                  lambda: _ok(client.put(f"/reports/{rid}", json={"draft": draft, "temp_photo_paths": temp_paths}), "attach"))
    results.append(s)
    lines = [{"part_name": f"Test part {i:03d}", "workshop_est": round(100 + i * 37.37, 2), "discount_pct": 0.2,
              "is_net_item": i % 9 == 0, "qty": 1} for i in range(1, args.lines + 1)]
    _ok(client.put(f"/reports/{rid}/annex-a", json={"items": lines}), "Annex A")
    _ok(client.put(f"/reports/{rid}/annex-b", json={"items": [
        {"description": f"To do test job {i}", "workshop_est": 100.0 * i, "adjusted_cost": 90.0 * i} for i in range(1, 7)]}), "Annex B")
    _ok(client.put(f"/reports/{rid}/annex-c", json={"agreed_lump_sum": 40000, "repair_days": 21}), "Annex C")
    _, s = _timed("download with the photos (GET /reports/{id}/download)", lambda: _ok(client.get(f"/reports/{rid}/download"), "PDF"))
    results.append(s)
    _, s = _timed("download without photos (?photos=0)", lambda: _ok(client.get(f"/reports/{rid}/download?photos=0"), "PDF"))
    results.append(s)
    if not args.keep:
        _ok(client.delete(f"/reports/{rid}"), "delete")
        print(f"  case {rid} deleted")
    client.post("/auth/logout")
    print(f"measure_render: slowest render_pdf {max(results):.1f} s (pass: under 60 s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
