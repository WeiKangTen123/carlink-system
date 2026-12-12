"""What is left of the intake's second look (app/ai/second_look.py): its
own Gemini call is retired (Dec 2026; off in production since 9 Nov), and
run_for_intake only stores the read's suggestions as data["second_look"],
status "skipped" with NOTE_OFF -- what it always stored while switched off.

Covers: the car's zones and the "already listed" rules; a reading makes no
second-look call and no "second_look" run row, a re-read neither, and the
damage list is the reading's -- even with a leftover SECOND_LOOK_ENABLED=true
in the environment; at saving, parts already listed are dropped and one
part seen twice is kept once; a draft with nothing found, and a public
report, stored the same way with no call and no key looked up.

    python scripts/test_second_look.py

Offline: Gemini is a fake. Makes, references and plates are made up.
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="second-look-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = tempfile.mkdtemp(prefix="secrets-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
# A leftover line from when the call was switched on for its tests: ignored.
os.environ["SECOND_LOOK_ENABLED"] = "true"
os.environ.setdefault("GEMINI_API_KEY", "fake")

import app.ai.structured as structured  # noqa: E402

# Every marker below is the sender's or the reporter's.
SECRET_NOTES = "NOTES-MARKER rear-ended at the carpark, call me on 91234567"
SECRET_NAME = "NAME-MARKER Tan"
SECRET_CONTACT = "CONTACT-MARKER 98765432"
SECRET_PLATE = "ZZT9999Q"
MAKE, MODEL = "Gammamotors", "Vezel"

# The sort's answer per photo label: kind, area, part, shows damage.
SORT = {
    "P01": ("log_card", None, None, False),
    "P02": ("overview", "rear", None, False),
    "P03": ("damage", "rear", "Rear Bumper", True),
    "P04": ("damage", "rear", "Boot Lid", True),
    "P05": ("damage", "rear", "Boot Lid Lock", True),
    "P06": ("damage", "rear", None, True),
    "P07": ("damage", "rear-left", "Tail Lamp (side undetermined)", True),
    "P08": ("damage", "front", "Front Bumper", True),
}
PHOTO_COUNT = len(SORT)

# "other": any call that is neither the sort nor the reading -- the retired
# second look's schema (an "items" array) included.
calls = {"sort": 0, "draft": 0, "other": 0}


def _labels(parts: list[dict]) -> list[str]:
    return [m.group(1) for part in parts if part.get("type") == "text"
            for m in [re.match(r"Photo (P\d+):$", part["text"])] if m]


class FakeInteractions:
    # **_settings: thinking level, store=False (structured.call_structured).
    def create(self, *, model, system_instruction, input, response_format, timeout, **_settings):
        props = response_format["schema"].get("properties", {})
        labels = _labels(input)
        if "photos" in props:
            calls["sort"] += 1
            out = []
            for label in labels:
                kind, area, part, damage = SORT[label]
                out.append({"label": label, "kind": kind, "area": area, "quality": "good", "shows_damage": damage,
                            "part": part, "note": f"close-up {label}"})
            return SimpleNamespace(output_text=json.dumps({"photos": out}))
        if "damage_summary" not in props:
            calls["other"] += 1
            return SimpleNamespace(output_text=json.dumps({"items": []}))
        calls["draft"] += 1
        draft = {
            "description": "Insured vehicle was hit at the rear.",
            "category": ["Vehicle Collision or Damage"],
            "damaged_parts": ["Rear Bumper", "Boot Lid", "Tail Lamp (side undetermined)"],
            "damage_summary": [
                {"part": "Rear Bumper", "photo_reference": "P03", "condition_tokens": ["Cracked"], "ai_confidence": "High"},
                {"part": "Boot Lid", "photo_reference": "P04", "condition_tokens": ["Buckled"], "ai_confidence": "High"},
                {"part": "Tail Lamp (side undetermined)", "photo_reference": "P07", "condition_tokens": ["Cracked"]},
            ],
            "vehicle_info": {"make": MAKE, "model": MODEL, "plate_number": SECRET_PLATE},
        }
        return SimpleNamespace(output_text=json.dumps(draft))


structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions())
structured.acquire = lambda key=None: 0.0
structured.OVERLOADED_RETRY_SECONDS = 0.0
structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from auth_helpers import sign_in  # noqa: E402

from app.ai import second_look as sl  # noqa: E402
from app.ai.extraction import _response_schema  # noqa: E402
from app.ai.keys import AiActor  # noqa: E402
from app.api.main import app  # noqa: E402
from app.auth.permissions import PUBLIC_CHANNEL  # noqa: E402
from app.config import settings  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import AiRun, IntakePhoto, IntakeSession, Report, gen_id  # noqa: E402
from app.reports.taxonomy import CANONICAL_PARTS  # noqa: E402


def ok(msg: str) -> None:
    print(f"    ok   {msg}")


def photo_files() -> list[Path]:
    out = Path(_tmp, "photos")
    out.mkdir(exist_ok=True)
    files = []
    for i in range(PHOTO_COUNT):
        path = out / f"IMG_{i:04d}.jpg"
        Image.new("RGB", (64, 48), (30 * i % 255, 120, 255 - 25 * i)).save(path, "JPEG")
        files.append(path)
    return files


# ------------------------------------------------------------ offline parts


def test_vocabulary() -> None:
    print("\n  zones and the already-listed rules")
    for zone, parts in sl.ZONES.items():
        assert all(p in CANONICAL_PARTS for p in parts), zone
    ok("every zone part is a canonical part")
    draft = json.dumps(_response_schema())
    assert "second_look" not in draft and "SecondLook" not in draft and "items" not in json.loads(draft)["properties"]
    ok("the drafting schema (shared with the Telegram bot) is unchanged: no second_look in it")

    assert sl.covers_of("Left Tail Lamp") == ["Left Tail Lamp", "Tail Lamp (side undetermined)"]
    assert set(sl.covers_of("Tail Lamp (side undetermined)")) == {"Left Tail Lamp", "Right Tail Lamp", "Tail Lamp (side undetermined)"}
    assert sl.covers_of("Boot Lid Lock") == ["Boot Lid Lock"]
    listed = {"Tail Lamp (side undetermined)", "Right Rear Quarter Panel"}
    assert sl.is_listed("Left Tail Lamp", listed) and sl.is_listed("Quarter Panel (side undetermined)", listed)
    assert not sl.is_listed("Left Rear Quarter Panel", listed) and not sl.is_listed("Left Front Wheel", {"Left Rear Wheel"})
    ok("listed by canonical part and side: an undetermined side covers both, a sided one only its own")

    retired = ("second_look_enabled", "gemini_second_look_chain", "gemini_thinking_level_second_look")
    assert not any(hasattr(settings, name) for name in retired), [n for n in retired if hasattr(settings, n)]
    for name in ("candidates", "pick_photos", "look", "response_schema", "parse_answer", "TIME_BOX"):
        assert not hasattr(sl, name), name
    ok("the call's settings and code are gone (a leftover SECOND_LOOK_ENABLED=true in the env is ignored)")


# ------------------------------------------------------------ through the API


def wait_done(client: TestClient, rid: str, timeout: float = 60) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        state = client.get(f"/intake/{rid}").json()
        if state["stage"] in ("ready", "failed"):
            return state
        time.sleep(0.1)
    raise AssertionError("processing timed out")


def new_draft(client: TestClient, files: list[Path]) -> str:
    rid = client.post("/intake").json()["id"]
    for i, f in enumerate(files):
        with open(f, "rb") as fh:
            r = client.post(f"/intake/{rid}/photos", files={"file": (f.name, fh, "image/jpeg")}, data={"position": str(i)})
        assert r.status_code == 200, r.text
    client.put(f"/intake/{rid}/data", json={"data": {"description": "", "reporter_name": SECRET_NAME,
                                                       "reporter_contact": SECRET_CONTACT},
                                              "reporter_notes": SECRET_NOTES})
    return rid


def run_rows(rid: str) -> list[tuple[str, str]]:
    db = SessionLocal()
    try:
        rows = db.query(AiRun).filter(AiRun.report_id == rid).order_by(AiRun.started_at, AiRun.id).all()
        return [(r.kind, r.status) for r in rows]
    finally:
        db.close()


def test_reading(client: TestClient, files: list[Path]) -> None:
    print("\n  a reading: no second-look call, the suggestions stored as 'skipped'")
    rid = new_draft(client, files)
    assert client.post(f"/intake/{rid}/process", json={"mode": "all"}).status_code == 200
    state = wait_done(client, rid)
    assert state["stage"] == "ready", state
    assert calls["other"] == 0 and calls["draft"] >= 1, calls
    data = state["data"]
    look = data["second_look"]
    assert (look["status"], look["note"], look["model"]) == ("skipped", sl.NOTE_OFF, None), look
    assert look["seconds"] == 0.0 and look["photos_sent"] == 0 and look["candidates"] == 0, look
    assert [it["part"] for it in data["damage_summary"]] == ["Rear Bumper", "Boot Lid", "Left Tail Lamp"], data["damage_summary"]
    assert "second_look" not in [k for k, _ in run_rows(rid)], run_rows(rid)
    ok("no call, no run row, 'skipped' with its note; the damage list is the reading's")

    assert client.post(f"/intake/{rid}/process", json={"mode": "read"}).status_code == 200
    state = wait_done(client, rid)
    assert state["stage"] == "ready" and calls["other"] == 0, (state["stage"], calls)
    assert state["data"]["second_look"]["status"] == "skipped"
    assert "second_look" not in [k for k, _ in run_rows(rid)], run_rows(rid)
    ok("a re-read the same")

    # The store checks the form as it is when it saves: parts listed are
    # dropped.
    rid = new_draft(client, files)
    client.post(f"/intake/{rid}/process", json={"mode": "all"})
    wait_done(client, rid)
    sl._store(rid, {"status": "ok", "items": [
        {"part": "Left Tail Lamp", "photo_reference": None, "condition_tokens": [], "confidence": "High", "source": "nearby"},
        {"part": "Right Tail Lamp", "photo_reference": None, "condition_tokens": [], "confidence": "High", "source": "nearby"},
        {"part": "Rear Bumper", "photo_reference": None, "condition_tokens": [], "confidence": "High", "source": "nearby"},
        {"part": "Quarter Panel (side undetermined)", "photo_reference": None, "condition_tokens": [], "confidence": "Low",
         "source": "nearby"},
        {"part": "Left Rear Quarter Panel", "photo_reference": None, "condition_tokens": [], "confidence": "Medium",
         "source": "nearby"},
    ]})
    look = client.get(f"/intake/{rid}").json()["data"]["second_look"]
    assert [it["part"] for it in look["items"]] == ["Right Tail Lamp", "Left Rear Quarter Panel"], look["items"]
    ok("at saving, parts already listed (by canonical part and side) are dropped, and one part seen twice "
       "(a side and side undetermined) is kept once, the surer")

    nothing = gen_id()
    db = SessionLocal()
    try:
        db.add(Report(id=nothing, status="intake", channel="dashboard", reporter_chat_id="test",
                      data={"description": "", "category": [], "damage_summary": []}))
        db.add(IntakeSession(report_id=nothing, stage="reading"))
        db.commit()
    finally:
        db.close()
    before = dict(calls)
    sl.run_for_intake(nothing, AiActor.cli())
    look = _data(nothing)["second_look"]
    assert calls == before and look["status"] == "skipped" and look["note"] == sl.NOTE_OFF and look["items"] == []
    ok("no damage found: stored the same, no call")


def test_public_case(files: list[Path]) -> None:
    print("\n  a public report: no call, no key looked up")
    rid = gen_id()
    db = SessionLocal()
    try:
        # As a staff member's first read would have left it: the sender's
        # words in the description, their name and number, a plate.
        db.add(Report(id=rid, status="intake", channel=PUBLIC_CHANNEL, reporter_chat_id="public",
                      data={"description": SECRET_NOTES, "category": [], "reporter_name": SECRET_NAME,
                            "reporter_contact": SECRET_CONTACT,
                            "vehicle_info": {"make": MAKE, "model": MODEL, "plate_number": SECRET_PLATE},
                            "damage_summary": [{"part": "Boot Lid", "photo_reference": f"@{rid}-3"}]}))
        db.add(IntakeSession(report_id=rid, stage="reading", reporter_notes=SECRET_NOTES))
        folder = Path(_tmp, "public", rid)
        folder.mkdir(parents=True)
        for i, f in enumerate(files):
            target = folder / f.name
            target.write_bytes(f.read_bytes())
            kind, area, part, damage = SORT[f"P{i + 1:02d}"]
            db.add(IntakePhoto(id=f"{rid}-{i}", report_id=rid, position=i, original_name=f.name, path=str(target),
                               sha256=f"{rid}{i}", kind=kind, area=area, part=part, shows_damage=damage, quality="good",
                               note=f"close-up near {SECRET_PLATE}"))
        db.commit()
    finally:
        db.close()

    seen: list[str] = []
    real_resolve = structured.resolve_keys

    def recording(actor, **kw):
        seen.append(threading.current_thread().name)
        return real_resolve(actor, **kw)

    structured.resolve_keys = recording
    actor = AiActor(user_id=None, channel="cli", cli=True, public_case=True)
    try:
        before = dict(calls)
        sl.run_for_intake(rid, actor)
        look = _data(rid)["second_look"]
        assert calls == before and not seen, (calls, seen)
        assert look["status"] == "skipped" and look["note"] == sl.NOTE_OFF, look
        ok("stored 'skipped': nothing of the sender's can reach Gemini through it")
    finally:
        structured.resolve_keys = real_resolve


def _data(rid: str) -> dict:
    db = SessionLocal()
    try:
        return db.get(Report, rid).data or {}
    finally:
        db.close()


def main() -> int:
    init_db()
    # This file opens more drafts than one person may keep open; the limit
    # isn't what it tests.
    from app.api import limits
    limits.MAX_OPEN_DRAFTS_PER_PERSON = 50
    test_vocabulary()
    files = photo_files()
    with TestClient(app) as client:
        sign_in(client)
        test_reading(client, files)
    test_public_case(files)
    print("\nALL SECOND LOOK CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
