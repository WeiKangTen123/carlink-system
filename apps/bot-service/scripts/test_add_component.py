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
     a plain named Other (no component), and as master 640d485's (GOLDEN,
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fake_secrets import fake_google_key

# The scratch database, storage and AI key secret, before anything imports
# the app (section 1 does): its settings are read once, and without these
# the routes wrote into the checkout's own carlink.db (review-4a re-review
# 2, N1). test_annexes, imported later, keeps them (setdefault); section
# 4's child processes set their own.
_SCRATCH = tempfile.mkdtemp(prefix="add-component-test-")
os.environ["STORAGE_DIR"] = _SCRATCH
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_SCRATCH, 'test.db').as_posix()}"
os.environ.setdefault("SECRETS_DIR", str(Path(_SCRATCH, "secrets")))

HERE = Path(__file__).resolve().parent
AI_CHILD = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--ai=")), None)
GOLDEN_MODE = "--golden" in sys.argv
ROOT = Path(os.environ.get("ADD_TEST_ROOT") or HERE.parent)

# Labels hold look-alike letters and digits: never let printing one crash
# the run (a redirected stdout on Windows is cp1252).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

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
# Taken on master 640d485 with this file (--golden, ADD_TEST_ROOT=<a git
# archive of 640d485>/apps/bot-service): every request section 4 makes.
# Re-taken the same way, this tree and 640d485 agreeing, once section 4 no
# longer turned the re-check on (intake_check_mode, retired Dec 2026), and
# again once it no longer turned the second look on (second_look_enabled,
# retired Dec 2026).
GOLDEN = "569e2ea7d79ef232887e335d26bc3c6feed498fe807ad910fbbac1c987919c29"


def ai_child(variant: str) -> int:
    """One run of section 4 in a fresh database: prints {"digest", "n",
    "kinds"} of every Gemini request, the images as their sha256 and the
    case's own ids as placeholders."""
    tmp = tempfile.mkdtemp(prefix="add-component-ai-")
    os.environ["STORAGE_DIR"] = tmp
    os.environ["SECRETS_DIR"] = str(Path(tmp, "secrets"))
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmp, 'test.db').as_posix()}"
    os.environ["GEMINI_API_KEY"] = fake_google_key("FAKEaddcomponentTESTKEY000000000001")
    os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
    os.environ["MIN_FREE_DISK_GB"] = "0"
    sys.path.insert(0, str(ROOT))
    sys.path.insert(1, str(HERE))
    import io
    import threading
    from types import SimpleNamespace

    from PIL import Image

    import app.ai.structured as structured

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

    from auth_helpers import sign_in
    from fastapi.testclient import TestClient

    import app.api.intake as intake_api
    import app.api.main as main_api
    from app.config import settings

    def fake_render(*a, output_path=None, **kw):
        path = output_path or (a[2] if len(a) > 2 else None)
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"%PDF-1.4\n%%EOF\n")

    main_api.render_pdf = fake_render
    intake_api.render_pdf = fake_render
    for name, value in dict(
        intake_links="on",
        intake_link_check="lite",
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
        if variant in ("pending", "approved"):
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
            if variant == "approved":
                # Step 3C: approved by an admin -- in everyone's search, still
                # never in the AI's lists.
                r = client.post(f"/admin/components/{pick['component_key']}/approve")
                assert r.status_code == 200, r.text
                # Review-3c L4: active other names (a core part's, the approved
                # one's) and a component merged into it, in the library too.
                for target, text in ((pick["component_key"], "Spoiler end tip"), ("rear-bumper", "Rear bumper skin")):
                    r = client.post("/admin/components/aliases", json={"target_key": target, "text": text})
                    assert r.status_code == 200, r.text
                r = client.post(f"/reports/{rid}/components", json={"name": "Spoiler end lip", "kind": "part"})
                assert r.status_code == 200, r.text
                r = client.post(
                    f"/admin/components/{r.json()['component']['key']}/merge", json={"into": pick["component_key"]}
                )
                assert r.status_code == 200, r.text
        data = client.get(f"/intake/{rid}").json()["data"]
        data["damage_summary"] = [*data["damage_summary"], item]
        assert client.put(f"/intake/{rid}/data", json={"data": data}).status_code == 200
        stored = client.get(f"/intake/{rid}").json()["data"]["damage_summary"]
        if variant in ("pending", "approved"):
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
    approved = run_ai("approved")
    if not check(other is not None and pending is not None and approved is not None, "the three runs finished"):
        return
    check(
        approved["digest"] == other["digest"] and approved["keys"] == 0,
        "3C: with the component APPROVED by an admin, other names active and another one merged into it, every "
        "request is still byte for byte a named Other's (people see data, the AI sees code)",
        f"{approved['digest']} != {other['digest']}",
    )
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
    check(other["digest"] == GOLDEN, "and the same as master 640d485's (GOLDEN)", f"{other['digest']} != {GOLDEN}")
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

    # Made up: the case's plate WA12 (short), a VIN, a policy no., its
    # people "Zainal Abidin", "Tan Ah Kow", "Lim", "Ahmad".
    secrets_ = ["szz1234z", "wba3a5c55df123456", "tanahkow", "wxy1204", "wa12", "zainalabidin"]
    names = {"tan", "kow", "tan ah", "ah kow", "zainal", "abidin", "zainal abidin", "ahmad", "lim"}
    own = "this case's own details"
    digits = "3 or more digits"
    refused = {
        "Rear bumper bracket 1234": digits,
        "Bracket 1 2 3": digits,
        "WBA3A5C55DF123456 clip": digits,
        # Review H1: a side word can't split a number past the check.
        "Spoiler cap 12 left 34": digits,
        "Bracket 1 n/s 2 o/s 3": digits,
        "Bracket 01 n/s 23 o/s 45": digits,
        # Review M4: other separators, look-alike digits and letters.
        "Bracket 1 - 2 - 3": digits,
        "Bracket 1_2_3": digits,
        "Bracket 1,2,3": digits,
        "Bracket 1:2:3": digits,
        "Bracket 1a2b3": digits,
        "Bracket ¹²³": digits,
        "Bracket ①②③": digits,
        "Bracket １２３": digits,
        "Bracket 1O2": digits,
        "Bracket WXY 12O4": digits,
        "Bracket Аhmad": "the name of a person",
        # review-3b-fixes M1: the case's own plate, however written (any
        # length), and its people's names however joined.
        "BRACKET WA 12": own,
        "Bracket wa 12": own,
        "Bracket WA.12": own,
        "Bracket WA,12": own,
        "Bracket WA(12)": own,
        "Bracket WA+12": own,
        "Bracket WA&12": own,
        "Bracket WA'12": own,
        "Bracket WA/12": own,
        "Bracket WA x 12": own,
        "Bracket Zainal,Abidin": own,
        "Clip Tan,Ah,Kow": own,
        "Bracket Zainal-clip": "the name of a person",
        "Bracket Tan(Ah)Kow": own,
        "Bracket Tan+Ah+Kow": own,
        "Mr-Lim clip": "title and name",
        "Encik-Ahmad clip": "title and name",
        "Dr. Smith clip": "title and name",
        "Vezel-emblem": "make or model",
        "Honda-badge": "make or model",
        "clip a＠b.com": "e-mail",
        "Clip©": "plain letters A-Z",
        # Normalising never lets a refused text through, and what can't be
        # printed or is risky is still refused (owner: flexible, 2 Dec).
        "Clip \U0001f642 cover": "plain letters A-Z",
        "Clip\x07cover": "U+0007",
        "Door trim АБ": "plain letters A-Z",
        "Clip – 1 2 3": digits,
        "Clip — １２３": digits,
        "Rear bumper SZZ-1234-Z": digits,
        "Tanahkow bracket": "this case's own details",
        "Zainal's bumper clip": "the name of a person",
        "Mr Lim clip": "title and name",
        "clip for a.b@example.com": "e-mail",
        "Vezel emblem": "make or model",
        "Gammamotors badge": "make or model",
        "x" * 80: "characters or fewer",
        "": "Type the component's name",
    }
    for text, why in refused.items():
        msg = C.problem(text, secrets_, names, make="Gammamotors", model="Vezel")
        check(msg and why in msg, f"refused with a reason: {text[:30]!r} ({why})", msg)

    def changed(a, b):
        return f"'{a}' to '{b}'"

    check(
        C.normalise(" Weatherstrip –  rear ‘inner’ café ＡBS ")
        == (
            "Weatherstrip - rear 'inner' cafe ABS",
            [changed("–", "-"), changed("‘", "'"), changed("’", "'"), changed("é", "e"), changed("Ａ", "A")],
        ),
        "flexible: dashes, curly quotes, accents, full-width and spaces made plain, each change listed",
        C.normalise(" Weatherstrip –  rear ‘inner’ café ＡBS "),
    )
    check(
        C.normalise("Cafe\u0301 trim") == ("Cafe trim", [changed("\u00e9", "e")])
        and C.change_note(C.normalise("x\u0301 cap")[1]) == "We removed an accent mark.",
        "L1: NFC first, so an accent typed as its own mark is made plain too; a stray mark is removed, and said",
    )
    check(
        C.change_note([changed("–", "-"), changed("é", "e")])
        == "We changed " + changed("–", "-") + " and " + changed("é", "e") + "."
        and C.change_note([]) is None,
        "flexible: the note says briefly what was changed",
    )
    check(
        C.problem("Spoiler cap 12 left 34") and C.tidy("Spoiler cap 12 left 34")[0] == "Spoiler Cap 12 34",
        "H1: the text that would be saved (side words out) is what the check reads too",
    )
    check(
        C.first_problem(["Spoiler cap", None, "Spoiler 1 left 23"]) is not None,
        "H1: first_problem checks every text it is given",
    )
    check(
        C.checked_form("Аhmad ＠ ¹") == "Ahmad @ 1" and C.as_digits("WXY 12O4 Bl2") == "WXY 1204 B12",
        "M4: the checks read NFKC, look-alikes as Latin, O / l in numbers as digits (the text is never changed)",
    )
    for text in (
        "Rear bumper side retainer",
        "A pillar trim clip",
        "Boot lid spoiler end cap",
        "Door visor",
        "Fog lamp cover clip",
        "Seal for boot lid",
        "Row 2 seat belt",
        "Clip x 2",
        "Bolt M8 bracket",
        "Door visor (front) & clip",
        "Weatherstrip – rear",
        "Seal “inner” ‘top’",
        "Café door trim",
        "ＡBS sensor clip",
        # review-3b-fixes M2: part codes and shorthand are no plate or title.
        "Pin 2",
        "Lid 2",
        "Cap 1",
        "Set of 2 clips",
        "Clip (set of 2)",
        'Rim 16"',
        "Bulb H4",
        "Bulb T10",
        "Bulb HB3",
        "Battery NS40",
        "Bumper bracket RH 2",
        "Fr dr moulding",
        "Rr dr visor",
        "IR sensor cover",
        "A-pillar trim",
        "O-ring seal",
        "Spoiler WXY 12",
        "Rear clip SBA 12 A",
        "Miss",
        # review-3b-fixes L1: an accent typed as its own mark.
        "Cafe\u0301 trim",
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
    from auth_helpers import sign_in
    from fastapi.testclient import TestClient

    from app.api import components as components_api
    from app.api.main import app
    from app.auth.permissions import PUBLIC_CHANNEL
    from app.intake import cleanup, public
    from app.parts import components as C
    from app.reports import retention
    from app.reports.db import SessionLocal
    from app.reports.models import AuditEntry, Component, QueueDecision, Report, gen_id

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
        check(r.json()["problem"] and "name" in r.json()["problem"], "... nor your own name", r.json()["problem"])
        # Review M3: another account's name is no refusal (no look-up of who
        # has an account), nor is a word someone signed up as.
        r = owner.post(f"/reports/{rid}/components/preview", json={"name": "Oscar clip"})
        check(
            r.status_code == 200 and r.json()["problem"] is None,
            "M3: another account's name is not checked (the preview tells nothing of other accounts)",
            r.text,
        )
        # Review M3 / L5: the preview has a per-account budget.
        before_budget = components_api.previews.limit
        components_api.previews.reset()
        components_api.previews.limit = 2
        codes = [owner.post(f"/reports/{rid}/components/preview", json={"name": "clip"}).status_code for _ in range(3)]
        components_api.previews.limit = before_budget
        components_api.previews.reset()
        check(codes == [200, 200, 429], "M3: past its budget the preview answers 429 rate_limited", codes)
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
            == {
                "part": "Other / Not Listed",
                "other_part_name": "Boot Lid Spoiler End Cap LH",
                "component_key": key,
                "component_rev": 0,
            },
            "add: pending, and the pick is a named Other carrying its key",
            body,
        )
        comp = rows(Component, key=key)
        dec = rows(QueueDecision, component_key=key)
        added_rows = rows(AuditEntry, report_id=rid, action="component_added")
        check(
            bool(re.fullmatch(r"c-[0-9a-f]{16}", key or ""))
            and added_rows
            and all("spoiler" not in (a.detail or "").lower() and key in a.detail for a in added_rows),
            "L1: the key is random, nothing of the name in it; the history names the key, not the name",
            [key, [a.detail for a in added_rows]],
        )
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
        # Review H1, through create(): the saved texts are checked, not only
        # the typed one.
        for name in ("Spoiler cap 12 left 34", "Bracket 1 n/s 2 o/s 3"):
            r = owner.post(f"/reports/{rid}/components", json={**new, "name": name, "prints_as": "Spoiler cap"})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_name",
                f"H1: {name!r} refused (400 bad_name)",
                r.text[:200],
            )
        r = owner.post(
            f"/reports/{rid}/components", json={**new, "name": "Spoiler stay", "prints_as": "Spoiler 12 left 3"}
        )
        check(
            r.status_code == 400 and r.json().get("code") == "bad_wording", "H1: ... and the wording as saved", r.text
        )
        check(not any("12" in c.name for c in rows(Component)), "H1: no such name was saved")
        # review-3b-fixes M1, through Add: a case whose plate is short (WA12,
        # made up) and whose driver is "Zainal Abidin".
        wa = new_case(owner, plate="WA12")
        for typed in ("Bracket WA.12", "Bracket WA(12)", "Bracket WA x 12", "Bracket Zainal,Abidin", "Mr-Lim clip"):
            r = owner.post(f"/reports/{wa}/components", json={**new, "name": typed})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_name",
                f"M1 through Add: {typed!r} refused",
                r.text[:200],
            )
        r = owner.post(f"/reports/{wa}/components", json={**new, "name": "Spoiler stay", "prints_as": "Spoiler WA+12"})
        check(
            r.status_code == 400 and r.json().get("code") == "bad_wording", "M1: ... and in the wording", r.text[:200]
        )
        check(
            C.problem("Bracket Zainal,Abidin", [], {"zainal", "abidin"}) is not None
            and C.problem("Clip Tan,Ah,Kow", [], {"tan", "kow"}) is not None,
            "M1: names joined by punctuation are caught as words too (not only as the case's details)",
        )
        # review-3b-fixes M2, through Add: part codes are no plate.
        for typed in ("Bulb T10", "Battery NS40", "Clip (set of 2)", "Fr dr moulding"):
            r = owner.post(f"/reports/{wa}/components/preview", json={"name": typed})
            check(r.status_code == 200 and r.json()["problem"] is None, f"M2: {typed!r} accepted", r.text[:200])
        # review-3b-fixes L2: the length is the same check in the preview and
        # Add, LH / RH included.
        long_name = ("Rear bumper lower side retainer trim cover strip " * 2)[:76].strip()
        r = owner.post(f"/reports/{wa}/components/preview", json={"name": long_name, "side": "left"})
        r2 = owner.post(f"/reports/{wa}/components", json={**new, "name": long_name, "side": "left"})
        check(
            r.json()["problem"] is None and r2.status_code == 200,
            f"L2: a {len(long_name)}-character name with LH: fine in the preview and on Add",
            r2.text[:200],
        )
        # review-3b-fixes L3: the preview checks exactly Add's "prints as" texts.
        for wording in ("Spoiler Zainal left", "Spoiler 1 left 23", "Spoiler stay"):
            pv = owner.post(
                f"/reports/{wa}/components/preview", json={"name": "Spoiler fin", "prints_as": wording, "side": "left"}
            ).json()
            add = owner.post(f"/reports/{wa}/components", json={**new, "name": "Spoiler fin", "prints_as": wording})
            check(
                (pv["prints_as_problem"] is None) == (add.status_code == 200),
                f"L3: preview and Add agree on prints as {wording!r}",
                [pv["prints_as_problem"], add.status_code],
            )
        # The owner's "flexible" rule: harmless punctuation and accents are
        # accepted, saved plain, and the form says so.
        pasted = "Weatherstrip – rear café “inner”"
        dash, accent, quote = "'–' to '-'", "'é' to 'e'", "'‘' to"
        r = owner.post(f"/reports/{rid}/components/preview", json={"name": pasted, "prints_as": "Weatherstrip – rear"})
        pv = r.json()
        check(
            r.status_code == 200
            and pv["problem"] is None
            and pv["name"] == 'Weatherstrip - Rear Cafe "inner"'
            and dash in (pv["note"] or "")
            and accent in (pv["note"] or "")
            and pv["prints_as_problem"] is None
            and pv["prints_as_note"] == f"We changed {dash}.",
            "flexible: the preview accepts an en-dash, curly quotes and an accent, and says what it changed",
            pv,
        )
        r = owner.post(
            f"/reports/{rid}/components",
            json={**new, "name": pasted, "prints_as": "Weatherstrip – rear ‘top’"},
        )
        made_row = rows(Component, key=r.json().get("component", {}).get("key"))
        check(
            r.status_code == 200
            and made_row
            and made_row[0].name == 'Weatherstrip - Rear Cafe "inner"'
            and made_row[0].firm_wording == "Weatherstrip - rear 'top'"
            and quote in (r.json().get("note") or ""),
            "flexible: ... and saves them normalised, with the note",
            r.text[:300],
        )
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Clip \U0001f642 cover"})
        check(r.status_code == 400 and r.json().get("code") == "bad_name", "an emoji is still refused, with the reason")
        r = owner.post(f"/reports/{rid}/components", json={**new, "name": "Clip – 1 2 3"})
        check(
            r.status_code == 400 and "digits" in r.json().get("detail", ""),
            "'Clip - 1 2 3' (an en-dash): still refused for its digits",
        )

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
        check(
            "created_case_id" not in case.get("components", {}).get(key, {})
            and owner.get("/library").json()["pending"][0].get("created_case_id") == rid,
            "L3: the case read leaves out the case it was made on (the maker's own list keeps it)",
        )
        case_x = new_case(other, plate="SZZ5678Z")
        check("components" not in other.get(f"/reports/{case_x}").json(), 'a case using none: no "components" key')
        lib_owner = owner.get("/library").json()
        lib_other = other.get("/library").json()
        check(key in [c["key"] for c in lib_owner.get("pending", [])], "the maker's own search lists it, pending")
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
        # Review L4: the same on every path -- retyped the same it stays,
        # renamed it goes.
        index = len(res["damage_summary"]) - 1
        r = owner.patch(f"/reports/{rid}/damage-items/{index}", json={"other_part_name": "boot lid spoiler end cap lh"})
        check(
            r.status_code == 200 and r.json()["damage_summary"][index].get("component_key") == key,
            "L4: PATCH retyping the same name keeps the key",
        )
        # A rename drops it.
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
        data["damage_summary"] = [
            {**data["damage_summary"][0], "other_part_name": "Boot Lid Spoiler End Cap LH", "component_key": key}
        ]
        owner.put(f"/intake/{did}/data", json={"data": data})
        check(
            owner.get(f"/intake/{did}").json()["data"]["damage_summary"][0].get("component_key") == key,
            "the maker's own pending component from another case is theirs to use (their search offers it)",
        )

        # Review M5: a key this save may not carry is dropped on autosave and
        # at filing -- another person's pending one, and a made-up one -- and
        # the maker's own stays (above). These fail without the guards.
        oid = other.post("/intake").json()["id"]
        odata = other.get(f"/intake/{oid}").json()["data"]
        odata["damage_summary"] = [
            {
                "part": "Other / Not Listed",
                "other_part_name": "Boot Lid Spoiler End Cap LH",
                "component_key": key,
                "human_verified": True,
                "condition": "Cracked",
            },
            {
                "part": "Other / Not Listed",
                "other_part_name": "Made Up Cap",
                "component_key": "c-0000000000000000",
                "human_verified": True,
                "condition": "Cracked",
            },
        ]
        r = other.put(f"/intake/{oid}/data", json={"data": odata})
        saved = other.get(f"/intake/{oid}").json()["data"]["damage_summary"]
        check(
            r.status_code == 200 and not any(it.get("component_key") for it in saved),
            "M5: autosave drops another person's pending key and a made-up one",
            saved,
        )
        r = other.post(f"/intake/{oid}/finalize", json={"data": odata})
        filed = other.get(f"/reports/{oid}").json()["data"]["damage_summary"] if r.status_code == 200 else None
        check(
            filed is not None and not any(it.get("component_key") for it in filed),
            "M5: filing drops them too",
            r.text[:200],
        )
        # Review M1: POST /reports and PUT /reports, the same.
        foreign = [
            {"part": "Other / Not Listed", "other_part_name": "Boot Lid Spoiler End Cap LH", "component_key": key},
            {"part": "Other / Not Listed", "other_part_name": "Made Up Cap", "component_key": "c-0000000000000001"},
        ]
        draft = {
            "category": ["Vehicle Collision or Damage"],
            "description": "Hit at the rear",
            "vehicle_info": {"plate_number": "SZZ7777Z", "make": "Honda", "model": "Vezel"},
            "damage_summary": foreign,
            "annex_a": {"items": [{"part_name": "Cap", "component_key": key}]},
        }
        r = other.post("/reports", json={"draft": draft})
        made = other.get(f"/reports/{r.json()['id']}").json() if r.status_code == 200 else {}
        check(
            r.status_code == 200
            and "component_key" not in json.dumps(made.get("data", {}))
            and "components" not in made,
            "M1: POST /reports drops another person's pending key and a made-up one (items and lines)",
            r.text[:200],
        )
        r = other.put(
            f"/reports/{case_x}", json={"draft": {"description": "Hit at the rear", "damage_summary": foreign}}
        )
        got = other.get(f"/reports/{case_x}").json()
        check(
            r.status_code == 200 and "component_key" not in json.dumps(got["data"]) and "components" not in got,
            "M1: PUT /reports drops them too",
            r.text[:200],
        )
        r = owner.post("/reports", json={"draft": {**draft, "damage_summary": foreign[:1], "annex_a": {}}})
        own_case = r.json().get("id")
        check(
            r.status_code == 200
            and owner.get(f"/reports/{own_case}").json()["data"]["damage_summary"][0].get("component_key") == key,
            "M1: ... while the maker's own pending key stays",
        )
        # Review L4 on PUT: renamed, the key goes.
        r = owner.put(
            f"/reports/{own_case}",
            json={
                "draft": {
                    "description": "Hit at the rear",
                    "damage_summary": [
                        {"part": "Other / Not Listed", "other_part_name": "Spoiler end cap LH", "component_key": key}
                    ],
                }
            },
        )
        check(
            r.status_code == 200
            and "component_key" not in json.dumps(owner.get(f"/reports/{own_case}").json()["data"]),
            "L4: PUT /reports with a renamed part drops the key",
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

        # The day's limit: counted from the history by maker (review L2).
        before = C.DAILY_LIMIT
        made_today = len(rows(AuditEntry, user_id=owner_id, action="component_added"))
        C.DAILY_LIMIT = made_today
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
        # Step 3C (review-3c M1): the decisions stay -- they hold no text, and
        # a rollback needs every version -- but name no deleted case.
        check(
            not any(d.report_id == rid for k in made_here for d in rows(QueueDecision, component_key=k)),
            "their decisions stay (no text in them) and no longer name the deleted case",
        )
        moved = rows(QueueDecision, component_key=key)
        check(
            any(d.action == "moved" and d.report_id == did for d in moved) and all(d.report_id != rid for d in moved),
            "M2: the move is in the log, and the log names the case it moved to",
            [(d.action, d.report_id) for d in moved],
        )
        r = owner.delete(f"/reports/{did}")
        check(
            r.status_code == 200
            and not rows(Component, key=key)
            and not rows(Component, key=dkey)
            and not any(d.report_id == did for d in rows(QueueDecision, component_key=key)),
            "deleting the draft too: nothing left of them (their decisions name no case)",
        )
        db = SessionLocal()
        try:
            check(db.get(Report, rid) is None, "(the case row is gone)")
        finally:
            db.close()

        # Review L2: deleting the drafts doesn't give the day's adds back.
        C.DAILY_LIMIT = made_today
        fresh = new_case(owner, plate="SZZ8888Z")
        r = owner.post(f"/reports/{fresh}/components", json={**new, "name": "Rear spoiler wing"})
        C.DAILY_LIMIT = before
        check(
            r.status_code == 429 and r.json().get("code") == "component_limit",
            "L2: the day's limit still counts the adds of deleted drafts",
            r.text[:200],
        )

        # Review M2: a move goes only to a case of the SAME maker that really
        # uses it (a component_key field), never one that merely mentions it.
        a2 = new_case(owner, plate="SZZ8889Z")
        k2 = owner.post(f"/reports/{a2}/components", json={**new, "name": "Rear spoiler fin"}).json()["component"][
            "key"
        ]
        y2 = new_case(owner, plate="SZZ8890Z")
        owner.put(f"/reports/{y2}", json={"draft": {"description": k2}})
        db = SessionLocal()
        try:
            x2 = db.get(Report, case_x)
            x2.data = {
                **x2.data,
                "damage_summary": [
                    *x2.data["damage_summary"],
                    {"part": "Other / Not Listed", "other_part_name": "Rear Spoiler Fin LH", "component_key": k2},
                ],
            }
            db.commit()
        finally:
            db.close()
        admin.delete(f"/reports/{a2}")
        check(
            not rows(Component, key=k2) and not any(d.report_id == a2 for d in rows(QueueDecision, component_key=k2)),
            "M2: not moved to the maker's case that only mentions the key, nor another person's case: deleted",
        )

        print("\n3b. every way a case or a draft is deleted forgets its components (review H2)")
        guard_files = [p for p in (ROOT / "app").rglob("*.py") if p.name != "case_delete.py"]
        stray = [
            str(p.relative_to(ROOT))
            for p in guard_files
            if re.search(r"\b(catalogue|components)\.forget_case\(", p.read_text(encoding="utf-8"))
        ]
        check(not stray, "only reports/case_delete.forget_case_rows calls the forget steps (one helper for all)", stray)
        # review-3b-fixes L4: every place that deletes a case or a draft row
        # is a known one, and forgets the case's rows through the helper;
        # a new one fails here until someone reviews it.
        import ast

        deleting = re.compile(r"delete\(Report\b|delete\(IntakeSession\b|db\.delete\((report|r|session)\)")
        found: dict[tuple[str, str], str] = {}
        for path in (ROOT / "app").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    body = ast.get_source_segment(text, node) or ""
                    if deleting.search(body):
                        found[(path.relative_to(ROOT).as_posix(), node.name)] = body
        known = {
            ("app/api/main.py", "delete_report"): "delete_case_parts",
            ("app/reports/retention.py", "delete_case"): "delete_case_parts",
            # One idle draft per call, so one that fails is skipped (R-L2).
            ("app/intake/cleanup.py", "_sweep_draft"): "forget_case_rows",
            ("app/intake/public.py", "_delete"): "forget_case_rows",
            ("app/reports/case_delete.py", "delete_intake_files"): None,  # called by delete_case_parts
            ("app/api/intake.py", "_finalize_claimed"): None,  # the draft's session only: the case stays
            # A chat-owned Telegram draft dropped with its chat report
            # (settings.telegram_chat_full_detection), as DELETE /reports.
            ("app/intake/telegram_bridge.py", "let_go"): "delete_case_parts",
        }
        unknown = sorted(set(found) - set(known))
        missing = sorted(
            f"{f}:{fn}" for (f, fn), helper in known.items() if helper and helper not in found.get((f, fn), "")
        )
        check(
            found and not unknown and not missing,
            "L4: every place that deletes a case or a draft is a known one that forgets through the helper",
            {"new places": unknown, "without the helper": missing},
        )

        # A taken public draft (DELETE /reports, the reporter's withdraw and
        # the 30-day sweep all go through public._delete).
        pid = gen_id()
        db = SessionLocal()
        try:
            db.add(
                Report(
                    id=pid,
                    type="security_incident",
                    status="intake",
                    channel=PUBLIC_CHANNEL,
                    reporter_chat_id="public-test",
                    owner_id=owner_id,
                    data={"vehicle_info": {}},
                )
            )
            db.commit()
        finally:
            db.close()
        r = owner.post(f"/reports/{pid}/components", json={**new, "name": "Rear spoiler lip"})
        pkey = r.json().get("component", {}).get("key")
        db = SessionLocal()
        try:
            gone = public.delete_submission(db, pid, seen_owner=owner_id, actor=None, action="deleted", detail="test")
            db.commit()
        finally:
            db.close()
        check(
            r.status_code == 200
            and gone
            and not rows(Component, key=pkey)
            and not any(d.report_id == pid for d in rows(QueueDecision, component_key=pkey)),
            "a public draft's delete",
            r.text[:200],
        )

        # The retention clean-up (a case signed off long ago).
        old = new_case(owner, plate="SZZ8891Z")
        r = owner.post(f"/reports/{old}/components", json={**new, "name": "Rear spoiler end"})
        okey = r.json().get("component", {}).get("key")
        db = SessionLocal()
        try:
            row = db.get(Report, old)
            row.status = "Signed Off"
            row.data = {**row.data, "sign_off": {"status": "Signed Off", "signature_date": "2015-01-05T10:00:00+00:00"}}
            db.commit()
        finally:
            db.close()
        counts = retention.delete_case(old, datetime(2040, 1, 1))
        check(
            counts is not None
            and not rows(Component, key=okey)
            and not any(d.report_id == old for d in rows(QueueDecision, component_key=okey)),
            "the retention clean-up",
            counts,
        )

        # The idle-draft sweep (last: it also ends the test's sign-ins).
        sid = owner.post("/intake").json()["id"]
        r = owner.post(f"/reports/{sid}/components", json={**new, "name": "Rear spoiler foot"})
        skey = r.json().get("component", {}).get("key")
        cleanup.sweep(now=datetime.now(timezone.utc) + timedelta(days=400))
        check(
            r.status_code == 200
            and not rows(Report, id=sid)
            and not rows(Component, key=skey)
            and not any(d.report_id == sid for d in rows(QueueDecision, component_key=skey)),
            "the idle-draft sweep",
            r.text[:200],
        )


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
