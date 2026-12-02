"""Step 3B, "+ Add new component" (plans/2026-11-23-report-and-parts/
L-library-cycle.md B.4, B.5, B.7; app/parts/components.py, app/api/
components.py) -- offline: TestClient, a scratch database and storage, no
AI call (section 4's Gemini is a fake that only records what it is sent).

  1. the rules, no database: the name tidied and its side lifted; how it
     prints (sentence case, "assy" only on a panel, the tail-gate
     variant); the kind from its words; the zones per side; the scrub
     REFUSES a plate, a VIN, the case's own details, a person's name (on
     the case or an account's), a title, an e-mail, a make or model and a
     run of 3+ digits, each with a sentence saying why; a name the library
     has is "already exists" (never one only filed under a part); the
     placement suggestions give a main part for the trade's usual
     wordings (history.family_of coverage) and say why;
  2. the routes: preview; add -> a PENDING components row and its
     "added" queue_decisions row (the next version, never given twice);
     the same name on the same case is the same component; 409
     component_exists, 400 bad_name with its message, 429 after the day's
     limit; the pick put on the case (POST /damage-items) keeps its key,
     Annex A prints the component's wording (LH last, the tail-gate words
     on a hatch) and the line carries the key; the case read adds its 3D
     zones; the creator's own search lists it pending, nobody else's; a
     rename drops the key; someone else's pending key is dropped; a small
     fitting goes on Annex A under its part (D4) on a filed case and is
     refused with a reason on a draft; a draft's autosave keeps the key;
     a signed-off case is locked; a stranger gets 404; Phase 1's checks
     still pass (it has a name; a main part still needs a condition);
  3. deleting the case deletes its pending components and their
     decisions -- one another case of its maker uses moves there instead;
  4. no AI change: a draft read, re-read (the person's pending component
     kept on the list) and filed, then "Ask the AI" for Annex A lines --
     every Gemini request byte for byte the same as for the same case with
     a plain named Other (no component), and as master 7a0ff7d's (GOLDEN,
     taken there with --golden). Each variant runs in a process of its own.

    python scripts/test_add_component.py
    python scripts/test_add_component.py --golden   (prints section 4's
        golden; ADD_TEST_ROOT=<a bot-service checkout> runs it there)

Makes, plates and names are made up.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI_CHILD = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--ai=")), None)
GOLDEN_MODE = "--golden" in sys.argv
ROOT = Path(os.environ.get("ADD_TEST_ROOT") or HERE.parent)

PASSED = [0]
FAILURES: list[str] = []


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


# ======================================================== 4. the AI child

# The case's pending component, and the same part as a plain named Other.
PENDING_NAME = "Boot lid spoiler end cap"
PENDING_OTHER = "Boot Lid Spoiler End Cap LH"
# Taken on master 7a0ff7d with this file (--golden, ADD_TEST_ROOT=<a git
# archive of 7a0ff7d>/apps/bot-service): every request section 4 makes.
GOLDEN = "c27aae027f5127ad101662a6bdc7dde84979d078928b4e85cf089271ecd457e2"


def ai_child(variant: str) -> int:
    """One run of section 4 in a fresh database: prints {"digest", "n",
    "kinds"} of every Gemini request, the images as their sha256 and the
    case's own ids as placeholders."""
    tmp = tempfile.mkdtemp(prefix="add-component-ai-")
    os.environ["STORAGE_DIR"] = tmp
    os.environ["SECRETS_DIR"] = str(Path(tmp, "secrets"))
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmp, 'test.db').as_posix()}"
    os.environ["GEMINI_API_KEY"] = "AIzaFAKEaddcomponentTESTKEY000000000001"
    os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
    os.environ["MIN_FREE_DISK_GB"] = "0"
    sys.path.insert(0, str(ROOT))
    sys.path.insert(1, str(HERE))
    import io
    import threading
    from types import SimpleNamespace

    import app.ai.structured as structured
    from PIL import Image

    requests: list[dict] = []
    lock = threading.Lock()

    def labels_of(parts) -> list[str]:
        return [
            m.group(1)
            for part in parts
            if part.get("type") == "text"
            for m in [re.match(r"Photo (P\d+):$", part["text"])]
            if m
        ]

    def answer(kwargs) -> dict:
        props = kwargs["response_format"]["schema"].get("properties", {})
        labels = labels_of(kwargs["input"])
        if "photos" in props:
            area = {"P01": "rear", "P02": "rear", "P03": "rear-left"}
            return {
                "batch_sides": None,
                "photos": [
                    {
                        "label": lb,
                        "kind": "damage",
                        "angle": None,
                        "area": area.get(lb, "rear"),
                        "quality": "good",
                        "shows_damage": True,
                        "part": "Rear Bumper" if lb == "P01" else None,
                        "note": f"photo {lb}",
                    }
                    for lb in labels
                ],
            }
        if "answers" in props:
            text = kwargs["input"][0]["text"]
            return {
                "answers": [
                    {
                        "id": ref,
                        "cue": "cannot_see",
                        "verdict": "cannot_tell",
                        "photo": None,
                        "box_2d": None,
                        "reason": "Not visible in these photos.",
                    }
                    for ref in re.findall(r"^- (C\d+):", text, re.M)
                ]
            }
        if "findings" in props:
            refs = props["findings"]["items"]["properties"]["ref"]["enum"]
            return {"findings": [{"ref": ref, "damaged": "unsure", "reason": "Hard to tell."} for ref in refs]}
        if "parts" in props and "damage_summary" not in props:
            return {"parts": [{"part": "Rear Bumper", "lines": [{"name": "Rear bumper clips", "qty": 6}]}]}
        if "suggestions" in props or "items" in props:
            return {"items": [], "suggestions": []}
        return {
            "description": "The car was hit at the rear while parked.",
            "category": ["Vehicle Collision or Damage"],
            "damaged_parts": ["Rear Bumper", "Boot Lid"],
            "damage_summary": [
                {
                    "part": "Rear Bumper",
                    "photo_reference": "P01" if "P01" in labels else None,
                    "ai_confidence": "High",
                    "condition_tokens": ["Cracked"],
                    "severity": "Severe",
                    "remarks": "Replace",
                },
                {
                    "part": "Boot Lid",
                    "photo_reference": "P02" if "P02" in labels else None,
                    "ai_confidence": "Medium",
                    "condition_tokens": ["Dented"],
                    "severity": "Moderate",
                },
            ],
            "vehicle_info": {"make": "Gammamotors", "model": "Vezel", "year": "2019", "plate_number": "SZZ1234Z"},
        }

    class FakeInteractions:
        def create(self, **kwargs):
            with lock:
                requests.append(kwargs)
            return SimpleNamespace(
                output_text=json.dumps(answer(kwargs)),
                usage=SimpleNamespace(total_input_tokens=1000, total_output_tokens=100),
            )

    structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions())
    structured.acquire = lambda key=None: 0.0
    structured.OVERLOADED_RETRY_SECONDS = 0.0
    structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

    import app.api.intake as intake_api
    import app.api.main as main_api
    from app.config import settings
    from auth_helpers import sign_in
    from fastapi.testclient import TestClient

    def fake_render(*a, output_path=None, **kw):
        path = output_path or (a[2] if len(a) > 2 else None)
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"%PDF-1.4\n%%EOF\n")

    main_api.render_pdf = fake_render
    intake_api.render_pdf = fake_render
    for name, value in dict(
        second_look_enabled=True,
        intake_links="on",
        intake_link_check="lite",
        intake_check_mode="lite",
        gemini_model_chain="fake-strong,fake-lite",
        gemini_triage_model_chain="fake-sort",
    ).items():
        setattr(settings, name, value)

    def jpeg(i: int) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (40 * i % 256, 110, (230 - 30 * i) % 256)).save(buf, "JPEG", quality=85)
        return buf.getvalue()

    def wait_done(client, rid: str) -> dict:
        end = time.time() + 90
        while time.time() < end:
            state = client.get(f"/intake/{rid}").json()
            if state["stage"] in ("ready", "failed"):
                return state
            time.sleep(0.1)
        raise AssertionError("the reading timed out")

    ids: list[str] = []
    with TestClient(main_api.app) as client:
        ids.append(sign_in(client, role="admin", name="Ada Admin", may_sign_off=True))
        rid = client.post("/intake").json()["id"]
        ids.append(rid)
        for i in range(3):
            r = client.post(
                f"/intake/{rid}/photos",
                files={"file": (f"IMG_{i:04d}.jpg", jpeg(i), "image/jpeg")},
                data={"position": str(i)},
            )
            assert r.status_code == 200, r.text
            ids.append(r.json()["photo"]["id"])
        data = client.get(f"/intake/{rid}").json()["data"]
        data["vehicle_info"] = {**(data.get("vehicle_info") or {}), "plate_number": "SZZ1234Z"}
        assert (
            client.put(f"/intake/{rid}/data", json={"data": data, "reporter_notes": "Hit at the rear."}).status_code
            == 200
        )
        assert client.post(f"/intake/{rid}/process", json={"mode": "all"}).status_code == 200
        state = wait_done(client, rid)
        assert state["stage"] == "ready", state.get("error")

        # The person adds the part: as a new component ("pending"), or --
        # what master can only do -- as a named Other of the same name.
        item = {
            "part": "Other / Not Listed",
            "other_part_name": PENDING_OTHER,
            "human_verified": True,
            "condition": "Cracked",
            "condition_tokens": ["Cracked"],
            "severity": None,
        }
        if variant == "pending":
            r = client.post(
                f"/reports/{rid}/components",
                json={
                    "name": PENDING_NAME,
                    "kind": "part",
                    "side_rule": "sided",
                    "side": "left",
                    "zone": "tailgate",
                    "parent_key": "boot-lid",
                },
            )
            assert r.status_code == 200, r.text
            pick = r.json()["pick"]
            assert pick["other_part_name"] == PENDING_OTHER, pick
            item["component_key"] = pick["component_key"]
        data = client.get(f"/intake/{rid}").json()["data"]
        data["damage_summary"] = [*data["damage_summary"], item]
        assert client.put(f"/intake/{rid}/data", json={"data": data}).status_code == 200
        stored = client.get(f"/intake/{rid}").json()["data"]["damage_summary"]
        if variant == "pending":
            assert any(it.get("component_key") for it in stored), "the key was dropped on autosave"
        # A re-read: the person's ticked part stays, the follow-ups see it.
        assert client.post(f"/intake/{rid}/process", json={"mode": "read"}).status_code == 200
        state = wait_done(client, rid)
        assert state["stage"] == "ready", state.get("error")
        data = state["data"]
        assert any(it.get("other_part_name") == PENDING_OTHER for it in data["damage_summary"]), "kept on re-read"
        r = client.post(f"/intake/{rid}/finalize", json={"data": data})
        assert r.status_code == 200, r.text
        sugg = client.get(f"/reports/{rid}/annex-suggestions").json()
        r = client.post(f"/reports/{rid}/annex-suggestions/ai", json={"parts": sugg["without_history"][:40]})
        assert r.status_code == 200, r.text
        case = client.get(f"/reports/{rid}").json()
        printed = [row["part_name"] for row in case["data"]["annex_a"]["items"]]

    def image_free(o):
        if isinstance(o, dict):
            return {
                k: (hashlib.sha256(v.encode()).hexdigest() if k == "data" and isinstance(v, str) else image_free(v))
                for k, v in o.items()
            }
        if isinstance(o, (list, tuple)):
            return [image_free(v) for v in o]
        return o

    text = json.dumps(
        [image_free({k: v for k, v in kw.items() if k != "timeout"}) for kw in requests],
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    for n, value in enumerate(ids):
        text = text.replace(value, f"<id{n}>")
    kinds = []
    for kw in requests:
        props = kw["response_format"]["schema"].get("properties", {})
        kinds.append(
            "sort"
            if "photos" in props
            else "link"
            if "answers" in props
            else "check"
            if "findings" in props
            else "read"
            if "damage_summary" in props
            else "ask_ai"
            if "parts" in props
            else "other"
        )
    print(
        "AI-RESULT "
        + json.dumps(
            {
                "digest": hashlib.sha256(text.encode()).hexdigest(),
                "n": len(requests),
                "kinds": kinds,
                "printed": printed,
                "mentions": text.count("Spoiler End Cap") + text.count("spoiler end cap"),
                "keys": text.count("component_key"),
            }
        )
    )
    return 0


def run_ai(variant: str) -> dict | None:
    env = {**os.environ}
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), f"--ai={variant}"],
        capture_output=True,
        text=True,
        env=env,
        timeout=600,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("AI-RESULT "):
            return json.loads(line[len("AI-RESULT ") :])
    print(proc.stdout[-3000:])
    print(proc.stderr[-3000:])
    return None


def section_ai() -> None:
    print("\n4. no AI change: the requests with a pending component are a plain named Other's, and master's")
    other = run_ai("other")
    if GOLDEN_MODE:
        print(f'GOLDEN = "{other and other["digest"]}"')
        return
    pending = run_ai("pending")
    if not check(other is not None and pending is not None, "both runs finished"):
        return
    check(
        pending["n"] == other["n"] and pending["n"] >= 6,
        f"the same {other['n']} Gemini requests ({', '.join(sorted(set(other['kinds'])))})",
        f"{pending['n']} with the pending component, {other['n']} with a named Other",
    )
    check(
        pending["digest"] == other["digest"],
        "every request byte for byte the same as for a plain named Other (the key, the components table, the "
        "wording and the zone reach no prompt or list)",
    )
    check(other["digest"] == GOLDEN, "and the same as master 7a0ff7d's (GOLDEN)", f"{other['digest']} != {GOLDEN}")
    check(pending["keys"] == 0, "no request holds the word component_key")
    check(
        pending["mentions"] == other["mentions"],
        f"the part's name is sent where any named Other's is ({other['mentions']} mention(s), as on master)",
    )
    check(
        any(p == "Tail gate spoiler end cap LH" for p in pending["printed"]),
        "while Annex A prints the component's tail-gate wording on the Vezel (a hatch)",
        pending["printed"],
    )
    check(
        any(p == "Boot Lid Spoiler End Cap LH" for p in other["printed"]),
        "(the named Other prints its typed name, as before)",
        other["printed"],
    )


# ============================================================ 1. the rules


def section_rules() -> None:
    from app.parts import components as C
    from app.parts import library

    print("\n1. the rules, no database")
    check(
        C.tidy("rear bumper side retainer lh") == ("Rear Bumper Side Retainer", "left"),
        "name tidied to Title Case, its side lifted (LH)",
        C.tidy("rear bumper side retainer lh"),
    )
    check(
        C.tidy("Left hand side door visor") == ("Door Visor", "left"),
        '"left hand side" is the side, all of it',
        C.tidy("Left hand side door visor"),
    )
    check(
        C.tidy("ABS sensor bracket R/H") == ("ABS Sensor Bracket", "right"),
        "abbreviations kept; R/H the right",
        C.tidy("ABS sensor bracket R/H"),
    )
    check(
        C.wording_of("Rear Bumper Side Retainer", "fitting") == "Rear bumper side retainer", "prints in sentence case"
    )
    check(C.wording_of("Rear Garnish Panel", "panel") == "Rear garnish panel assy", '"assy" added on a panel')
    check(C.wording_of("Door Moulding Assy", "part") == "Door moulding", '"assy" taken off anything else')
    check(
        C.hatch_wording("Boot lid spoiler") == "Tail gate spoiler" and C.hatch_wording("Rear bumper clip") is None,
        'a leading "Boot lid" prints "Tail gate" on a tail-gate car; others have no variant',
    )
    check(
        C.prints_as(
            {"firm_wording": "Boot lid spoiler", "firm_wording_hatch": "Tail gate spoiler", "side_rule": "sided"},
            "right",
            "SUV",
        )
        == "Tail gate spoiler RH",
        "LH / RH last when printed",
    )
    check(
        C.kind_of("Rear bumper side retainer") == "fitting" and C.kind_of("Boot lid spoiler") == "part",
        "kind from the words: a retainer is a small fitting",
    )
    check(
        C.zones_for("l_door_front", "sided") == {"left": "l_door_front", "right": "r_door_front"},
        "a sided component on a side panel takes its mirror for the other side",
    )
    check(
        C.zones_for("tailgate", "sided") == {"left": "tailgate", "right": "tailgate"}
        and C.zones_for(None, "none") == {"plain": None},
        "a middle panel for both sides; no panel: no marker",
    )

    secrets_, names = ["szz1234z", "wba3a5c55df123456", "tanahkow"], {"tan", "kow", "tan ah", "ah kow", "zainal"}
    refused = {
        "Rear bumper bracket 1234": "number of 3 or more digits",
        "Bracket 1 2 3": "number of 3 or more digits",
        "WBA3A5C55DF123456 clip": "number of 3 or more digits",
        "Rear clip SBA 12 A": "number plate",
        "Spoiler WXY 12": "number plate",
        "Rear bumper SZZ-1234-Z": "number of 3 or more digits",
        "Tanahkow bracket": "this case's own details",
        "Zainal's bumper clip": "a person's name",
        "Mr Lim clip": "title or name",
        "clip for a.b@example.com": "e-mail",
        "Vezel emblem": "make or model",
        "Gammamotors badge": "make or model",
        "x" * 80: "characters or fewer",
        "": "Type the component's name",
    }
    for text, why in refused.items():
        msg = C.problem(text, secrets_, names, make="Gammamotors", model="Vezel")
        check(msg and why in msg, f"refused with a reason: {text[:30]!r} ({why})", msg)
    for text in (
        "Rear bumper side retainer",
        "A pillar trim clip",
        "Boot lid spoiler end cap",
        "Door visor",
        "Fog lamp cover clip",
        "Seal for boot lid",
    ):
        check(
            C.problem(text, secrets_, names, make="Gammamotors", model="Vezel") is None,
            f"kept: {text!r}",
            C.problem(text, secrets_, names),
        )
    check(C.existing("Rear bumper fascia")["key"] == "rear-bumper", '"Rear bumper fascia" already exists: Rear Bumper')
    check(
        C.existing("Hood")["key"] == "bonnet" and C.existing("Taillamp")["key"] == "tail-lamp",
        "a synonym or the firm's typo already exists too",
    )
    check(C.existing("Rear air vent") is None, "a name only filed under a part is not that part (review N1)")
    check(C.existing("Rear bumper side retainer") is None, "a new name is new")

    core = library.load_core()
    sug = C.suggestions("Rear bumper side retainer", core=core)
    check(
        sug and sug[0]["key"] == "rear-bumper" and "rear bumper" in sug[0]["reason"],
        "belongs to: Rear Bumper, because the name says so",
        sug[:1],
    )
    sug = C.suggestions("door trim clip", zone="l_door_front", core=core)
    check(
        any(s["key"] == "front-door" and s["reason"] == "the panel you picked" for s in sug),
        "the picked panel's own part is offered",
        [s["key"] for s in sug],
    )
    sug = C.suggestions("bracket", zone="rear_bumper", from_key="tail-lamp", core=core)
    check(
        sug and sug[0]["key"] == "tail-lamp" and sug[0]["reason"] == "where you started",
        "where the person started comes first",
        sug[:1],
    )
    check(len(C.suggestions("rear bumper clip", zone="rear_bumper", core=core)) <= 3, "at most three")
    # family_of coverage: the trade's usual fitting and sub-part wordings
    # (made up, in the firm's style) get a main part from the rules alone.
    wordings = [
        "Rear bumper side retainer",
        "Front bumper lower grille",
        "Tail gate lock striker",
        "Tail lamp clips",
        "Headlamp bracket",
        "Front fender liner clips",
        "Rear windscreen moulding",
        "Front door inner trim board clips",
        "Boot lid emblem",
        "Rear bumper reinforcement bracket",
        "Side mirror cover",
        "Front bumper absorber",
        "Rear door weatherstrip",
        "Front windscreen sealant",
        "Bonnet insulator",
        "Rear quarter inner panel",
        "Fog lamp cover",
        "Rear bumper wheel arch protector ganrish",
        "Front grille emblem",
        "Rear bumper clips",
    ]
    placed = [w for w in wordings if C.suggestions(w, core=core)]
    check(
        len(placed) >= 17,
        f"{len(placed)} of {len(wordings)} usual wordings get a main part from the wording rules alone (no AI)",
        sorted(set(wordings) - set(placed)),
    )
    pv = C.preview("rear bumper side retainer LH", zone="rear_bumper", core=core)
    check(
        pv["name"] == "Rear Bumper Side Retainer"
        and pv["side"] == "left"
        and pv["kind"] == "fitting"
        and pv["prints_as"] == "Rear bumper side retainer"
        and pv["parents"][0]["key"] == "rear-bumper"
        and pv["area"] == "rear"
        and pv["problem"] is None
        and pv["existing"] is None,
        "preview: name, side, kind, wording, main part, area",
        pv,
    )


# ============================================================ 2-3. the routes


def section_routes() -> None:
    import test_annexes
    from app.api.main import app
    from app.parts import components as C
    from app.reports.db import SessionLocal
    from app.reports.models import Component, QueueDecision, Report
    from auth_helpers import sign_in
    from fastapi.testclient import TestClient

    print("\n2. the routes")

    def new_case(client, plate="SZZ1234Z") -> str:
        r = client.post(
            "/reports",
            json={
                "draft": {
                    "category": ["Vehicle Collision or Damage"],
                    "description": "Rear-ended at a junction",
                    "vehicle_info": {
                        "plate_number": plate,
                        "make": "Honda",
                        "model": "Vezel",
                        "driver_name": "Zainal Abidin",
                    },
                    "damage_summary": [
                        {"part": "Rear Bumper", "damage_type": "Deformation", "condition": "Deformed"},
                        {"part": "Boot Lid", "damage_type": "Dent"},
                    ],
                }
            },
        )
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def rows(model, **where):
        db = SessionLocal()
        try:
            q = db.query(model)
            for k, v in where.items():
                q = q.filter(getattr(model, k) == v)
            out = q.all()
            for o in out:
                db.expunge(o)
            return out
        finally:
            db.close()

    owner, other, admin, stranger = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    with owner, other, admin, stranger:
        owner_id = sign_in(owner, role="user", name="Olive Owner")
        sign_in(other, role="user", name="Oscar Other")
        sign_in(admin, role="admin", name="Ada Admin")
        sign_in(stranger, role="user", name="Stan Stranger")
        rid = new_case(owner)

        r = owner.post(
            f"/reports/{rid}/components/preview", json={"name": "boot lid spoiler end cap lh", "zone": "tailgate"}
        )
        pv = r.json()
        check(
            r.status_code == 200
            and pv["name"] == "Boot Lid Spoiler End Cap"
            and pv["side"] == "left"
            and pv["prints_as"] == "Boot lid spoiler end cap"
            and pv["prints_as_hatch"] == "Tail gate spoiler end cap"
            and pv["parents"]
            and pv["parents"][0]["key"] == "boot-lid",
            "preview: tidied, LH lifted, wording (and the tail-gate one), Boot Lid as its main part",
            pv,
        )
        r = owner.post(f"/reports/{rid}/components/preview", json={"name": "SZZ1234Z spoiler"})
        check(
            r.json()["problem"] and "number" in r.json()["problem"],
            "preview says why a plate can't stay",
            r.json()["problem"],
        )
        r = owner.post(f"/reports/{rid}/components/preview", json={"name": "Zainal spoiler"})
        check(r.json()["problem"] and "name" in r.json()["problem"], "... nor a name on the case", r.json()["problem"])
        r = owner.post(f"/reports/{rid}/components/preview", json={"name": "Olive clip"})
        check(
            r.json()["problem"] and "account" in r.json()["problem"], "... nor an account's name", r.json()["problem"]
        )
        r = owner.post(f"/reports/{rid}/components/preview", json={"name": "Rear bumper fascia"})
        check(
            r.json()["existing"] and r.json()["existing"]["key"] == "rear-bumper", "preview: already exists -> use it"
        )

        new = {
            "name": "Boot lid spoiler end cap",
            "kind": "part",
            "side_rule": "sided",
            "side": "left",
            "zone": "tailgate",
            "parent_key": "boot-lid",
        }
        r = owner.post(f"/reports/{rid}/components", json=new)
        body = r.json()
        key = body.get("component", {}).get("key")
        check(
            r.status_code == 200
            and not body["reused"]
            and body["component"]["status"] == "pending"
            and body["pick"]
            == {"part": "Other / Not Listed", "other_part_name": "Boot Lid Spoiler End Cap LH", "component_key": key},
            "add: pending, and the pick is a named Other carrying its key",
            body,
        )
        comp = rows(Component, key=key)
        dec = rows(QueueDecision, component_key=key)
        check(
            len(comp) == 1
            and comp[0].created_case_id == rid
            and comp[0].created_by == owner_id
            and comp[0].zones == {"left": "tailgate", "right": "tailgate"}
            and comp[0].firm_wording_hatch == "Tail gate spoiler end cap",
            "a components row: its case, its maker, its zones, both wordings",
        )
        check(
            len(dec) == 1
            and dec[0].action == "added"
            and comp[0].version_added == dec[0].version
            and dec[0].report_id == rid
            and "spoiler" not in json.dumps(dec[0].detail or {}).lower(),
            'an "added" decision: the next library version, no name in it',
        )
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Boot Lid Spoiler End-Cap"})
        check(
            r.status_code == 200
            and r.json()["reused"]
            and r.json()["component"]["key"] == key
            and len(rows(Component, created_case_id=rid)) == 1,
            "the same name again on this case: the same component",
        )
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Bonnet"})
        check(
            r.status_code == 409 and r.json().get("code") == "component_exists" and "Bonnet" in r.json()["detail"],
            'a name the library has: 409 component_exists, "use it"',
            r.text,
        )
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Spoiler SZZ 1234 Z"})
        check(
            r.status_code == 400 and r.json().get("code") == "bad_name" and "number" in r.json()["detail"],
            "the case's plate: 400 bad_name, saying why",
            r.text,
        )
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Spoiler cap", "zone": "moon"})
        check(r.status_code == 400 and r.json().get("code") == "bad_zone", "a zone the map doesn't have: 400 bad_zone")
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Spoiler cap", "prints_as": "Spoiler Mr Tan"})
        check(r.status_code == 400 and r.json().get("code") == "bad_wording", "the wording is scrubbed too", r.text)

        # Put on the case as the case page does.
        r = owner.post(f"/reports/{rid}/damage-items", json={**body["pick"], "condition": "Cracked"})
        res = r.json()
        item = res["damage_summary"][-1] if r.status_code == 200 else {}
        check(
            r.status_code == 200 and item.get("component_key") == key, "POST /damage-items keeps the key", r.text[:300]
        )
        line = next((row for row in res.get("annex_a", {}).get("items", []) if row.get("component_key") == key), None)
        check(
            line is not None
            and line["part_name"] == "Tail gate spoiler end cap LH"
            and line["main"]
            and line["condition"] == "Cracked",
            "Annex A prints the component's wording (a Vezel: the tail-gate words), LH last, the key on its line",
            line,
        )
        case = owner.get(f"/reports/{rid}").json()
        check(
            case.get("components", {}).get(key, {}).get("zones") == {"left": "tailgate", "right": "tailgate"},
            "the case read adds its 3D zones (the map's marker) and wording",
        )
        case_x = new_case(other, plate="SZZ5678Z")
        check("components" not in other.get(f"/reports/{case_x}").json(), 'a case using none: no "components" key')
        lib_owner = owner.get("/library").json()
        lib_other = other.get("/library").json()
        check([c["key"] for c in lib_owner.get("pending", [])] == [key], "the maker's own search lists it, pending")
        check(lib_other.get("pending") == [], "nobody else's does")
        # Phase 1: it has a name (no "Other without a name"), condition set.
        review = case.get("review") or {}
        check(item.get("other_part_name") and item.get("condition"), "Phase 1: a named Other with its condition")
        check(r.status_code == 200 and isinstance(review, dict), "the case's review still reads")

        # Someone else's pending key on their own case: dropped.
        r = other.post(f"/reports/{case_x}/damage-items", json={**body["pick"], "condition": "Cracked"})
        check(
            r.status_code == 200 and "component_key" not in r.json()["damage_summary"][-1],
            "another person's pending component isn't theirs to use: the key is dropped (the name stays)",
        )
        # A rename drops it.
        index = len(res["damage_summary"]) - 1
        r = owner.patch(f"/reports/{rid}/damage-items/{index}", json={"other_part_name": "Spoiler end cap LH"})
        check(
            r.status_code == 200 and "component_key" not in r.json()["damage_summary"][index],
            "renaming the part drops its key: it is another part",
        )
        r = owner.patch(f"/reports/{rid}/damage-items/{index}", json={"condition": "Scratched"})
        r = owner.post(f"/reports/{rid}/damage-items", json={**body["pick"], "condition": "Cracked"})
        check(r.status_code == 200 and r.json()["damage_summary"][-1].get("component_key") == key, "picked again: kept")

        # A small fitting on a filed case: an Annex A line under its part.
        fit = {
            "name": "Rear bumper side retainer",
            "kind": "fitting",
            "side_rule": "sided",
            "side": "right",
            "zone": "rear_bumper",
            "parent_key": "rear-bumper",
            "line": {"parent_item_index": 0, "qty": 2},
        }
        r = owner.post(f"/reports/{rid}/components", json=fit)
        out = r.json()
        fkey = out.get("component", {}).get("key")
        fline = next((row for row in out.get("annex_a", {}).get("items", []) if row.get("component_key") == fkey), None)
        check(
            r.status_code == 200
            and fline
            and fline["part_name"] == "Rear bumper side retainer RH"
            and fline["condition"] == "Necessary"
            and fline["is_net_item"]
            and fline["qty"] == 2
            and fline["source_part"] == "Rear Bumper"
            and fline["origin"] == "typed"
            and not fline["main"],
            "a small fitting: an Annex A line under Rear Bumper, Necessary, S/Nett, qty 2 (D4)",
            out.get("annex_a"),
        )
        check(all(it.get("component_key") != fkey for it in out_damage(owner, rid)), "never a damaged-parts row")
        r = owner.post(f"/reports/{rid}/annex-a/prefill")
        kept = owner.get(f"/reports/{rid}").json()["data"]["annex_a"]["items"]
        check(any(row.get("component_key") == fkey for row in kept), "it stays through a re-sync (a person's line)")
        # An Annex A save from a page that leaves the key out keeps it; a
        # key the case may not carry (someone else's pending one) is dropped.
        sent = [{k: v for k, v in row.items() if k != "component_key"} for row in kept]
        plain = next(i for i, row in enumerate(kept) if not row.get("component_key"))
        sent[plain] = {**sent[plain], "component_key": "not-yours-000000"}
        r = owner.put(f"/reports/{rid}/annex-a", json={"items": sent})
        saved = r.json().get("annex_a", {}).get("items", [])
        check(
            r.status_code == 200
            and any(row.get("component_key") == fkey for row in saved)
            and "not-yours-000000" not in json.dumps(saved),
            "an Annex A save keeps a line's key when the page leaves it out, and drops one the case may not carry",
            r.text[:300],
        )

        # A draft: the key kept on autosave; no fitting before filing.
        did = owner.post("/intake").json()["id"]
        r = owner.post(f"/reports/{did}/components", json={**fit, "name": "Tail lamp lower retainer"})
        check(
            r.status_code == 409
            and r.json().get("code") == "fitting_after_filing"
            and "after filing" in r.json()["detail"],
            "a fitting on a draft: 409 with what to do instead",
            r.text,
        )
        r = owner.post(f"/reports/{did}/components", json={**new, "name": "Rear diffuser fin"})
        dkey = r.json()["component"]["key"]
        data = owner.get(f"/intake/{did}").json()["data"]
        data["damage_summary"] = [{**r.json()["pick"], "human_verified": True}]
        r = owner.put(f"/intake/{did}/data", json={"data": data})
        state = owner.get(f"/intake/{did}").json()
        check(
            r.status_code == 200
            and state["data"]["damage_summary"][0].get("component_key") == dkey
            and dkey in state.get("components", {}),
            "a draft's autosave keeps the key; its state has the component",
        )
        data["damage_summary"] = [{**data["damage_summary"][0], "component_key": key}]
        owner.put(f"/intake/{did}/data", json={"data": data})
        check(
            owner.get(f"/intake/{did}").json()["data"]["damage_summary"][0].get("component_key") == key,
            "the maker's own pending component from another case is theirs to use (their search offers it)",
        )

        # Permissions and the lock.
        r = stranger.post(f"/reports/{rid}/components/preview", json={"name": "x"})
        check(r.status_code == 404, "a stranger: 404 (the case isn't theirs to see)")
        r = stranger.post(f"/reports/{rid}/components", json=new)
        check(r.status_code == 404, "... and can't add one")
        r = admin.post(f"/reports/{rid}/components", json={**new, "name": "Rear spoiler stay"})
        check(r.status_code == 200, "an admin may add one on anyone's case")
        test_annexes.set_signed_off(rid, True)
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Rear spoiler fin"})
        check(r.status_code == 409 and r.json().get("code") == "signed_off", "a signed-off case is locked")
        test_annexes.set_signed_off(rid, False)

        # The day's limit.
        before = C.DAILY_LIMIT
        C.DAILY_LIMIT = len(rows(Component, created_by=owner_id))
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Rear spoiler wing"})
        C.DAILY_LIMIT = before
        check(
            r.status_code == 429 and r.json().get("code") == "component_limit" and "today" in r.json()["detail"],
            "past the day's limit: 429, saying so",
            r.text,
        )

        print("\n3. deleting the case deletes its pending components")
        made_here = {c.key for c in rows(Component, created_case_id=rid)}
        r = admin.delete(f"/reports/{rid}")
        check(r.status_code == 200, "the case deleted (by an admin: it was filed)", r.text[:200])
        left = {c.key for c in rows(Component) if c.key in made_here}
        check(left == {key}, "its pending components went, but the one its maker also used on a draft", sorted(left))
        check(rows(Component, key=key)[0].created_case_id == did, "... which moved to that draft")
        check(not any(rows(QueueDecision, component_key=k) for k in made_here - {key}), "their decisions went too")
        r = owner.delete(f"/reports/{did}")
        check(
            r.status_code == 200
            and not rows(Component, key=key)
            and not rows(Component, key=dkey)
            and not rows(QueueDecision, component_key=key),
            "deleting the draft too: nothing left of them",
        )
        db = SessionLocal()
        try:
            check(db.get(Report, rid) is None, "(the case row is gone)")
        finally:
            db.close()


def out_damage(client, rid: str) -> list[dict]:
    return client.get(f"/reports/{rid}").json()["data"]["damage_summary"]


# ================================================================ main


def main() -> int:
    if AI_CHILD:
        return ai_child(AI_CHILD)
    if not GOLDEN_MODE:
        sys.path.insert(0, str(ROOT))
        sys.path.insert(0, str(HERE))
        for name, fn in (("rules", section_rules), ("routes", section_routes)):
            try:
                fn()
            except Exception as exc:
                FAILURES.append(f"{name} crashed: {exc}")
                traceback.print_exc()
    try:
        section_ai()
    except Exception as exc:
        FAILURES.append(f"ai crashed: {exc}")
        traceback.print_exc()
    if GOLDEN_MODE:
        return 0
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for label in FAILURES:
        print(f"  FAIL {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
