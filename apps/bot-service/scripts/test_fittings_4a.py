"""Step 4A, "Fittings to renew" and "Paste lines" (plans/2026-11-23-report-
and-parts P-parts section 4, P-S1 to P-S4; decisions D3, D4, D5;
app/parts/fittings.py, app/api/fittings.py) -- offline: TestClient, a
scratch database and storage, no AI call.

  1. the rules, no database: the paste parser (qty forms, bullets, blanks,
     the cap, a bad qty); the name scrub on lines (plates, long numbers,
     titles, e-mails, the case's own identifiers refused -- and said by
     line number, never echoed; a badge's model name allowed on a line);
     the generic table (body wording, sides); Necessary and Serviceable
     one click away (taxonomy, P-S3);
  2. who sees what (D3): past-case names and qty -- never a price -- for
     price-book staff (with a Carlink case's learned line) and for staff
     who may sign off (without it); only the generic table for a plain
     account, a self-signup, and anyone on a self-signup's case; the same
     model first, then the make, then every imported case; the generic
     table after the past lines, and alone for a part no past case has;
     a refused past wording never offered; signed out 401, a stranger 404;
  3. intake: ticks ride on the draft (a refused name, a repeat dropped on
     autosave); filing puts them on Annex A under their part -- kind
     "fitting", source_part, qty, condition and S/Nett as ticked -- never on
     the damage list; a tick that is a line of the past cases' kit takes the
     kit's line, never a second one;
  4. a filed case's part (PUT .../fittings/{i}): add, change, untick; a
     refused name or a repeat changes nothing; a re-sync (a damage edit,
     prefill, the Annex A save) never duplicates them nor loses "kind";
     3B's add-component fitting line is kind "fitting" too;
  5. sign-off locks them, reopen keeps them, deleting the case deletes
     them (and its learned lines);
  6. accuracy (D5, VERSION 4): an added Other with the condition Necessary
     and a person's fitting line are not misses; anything else as before;
  7. the AI untouched: no new field in the drafting schema, no AI module
     reads app/parts/fittings.py; no AI call in the whole run.

    python scripts/test_fittings_4a.py

Makes, models, references, plates and names are made up.
"""

import contextlib
import json
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

import test_annexes  # noqa: E402, F401  (the scratch storage and database, the render stand-ins)
from auth_helpers import mark_must_haves_na, sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.ai.structured as structured  # noqa: E402

GEMINI: list[str] = []


def _no_gemini(key=None):
    GEMINI.append("get_client")
    raise AssertionError("Gemini was called")


structured.get_client = _no_gemini

from app.api.main import app  # noqa: E402
from app.parts import components as C  # noqa: E402
from app.parts import fittings as F  # noqa: E402
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.reports import accuracy  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import PastAnnexLine, Report  # noqa: E402

PASSED = [0]
FAILURES: list[str] = []
OTHER = "Other / Not Listed"
LEARNED_CASE = "fit4alearned01"

# The made-up price book: (ref, make, model, item, condition, qty, section).
BOOK = [
    ("CL 90011", "Honda", "Zentra", "Rear bumper fascia", "Torn", 1, "list"),
    ("CL 90011", "Honda", "Zentra", "Rear bumper clips", "Necessary", 10, "nett"),
    ("CL 90011", "Honda", "Zentra", "Rear bumper side retainer", "Necessary", 2, "nett"),
    ("CL 90012", "Honda", "Zentra", "Rear bumper fascia", "Torn", 1, "list"),
    ("CL 90012", "Honda", "Zentra", "Rear bumper clips", "Necessary", 8, "nett"),
    ("CL 90013", "Toyota", "Quorra", "Rear bumper fascia", "Torn", 1, "list"),
    ("CL 90013", "Toyota", "Quorra", "Rear bumper stay clip", "Necessary", 4, "nett"),
    # Five digits: a part number, or a plate -- never offered.
    ("CL 90013", "Toyota", "Quorra", "Rear bumper bracket 12345", "Necessary", 1, "nett"),
    ("CL 90014", "Toyota", "Quorra", "Tail lamp gasket LH", "Serviceable", 1, "list"),
]
# A Carlink case's learned line: the price book's own readers only.
LEARNED = ("carlink:" + LEARNED_CASE, "Honda", "Zentra", "Rear bumper learnt grommet", "Necessary", 2, "nett")
PRICE_KEYS = ("usual_unit_price", "usual_unit_est", "price", "workshop_est", "book_price", "price_range")


@contextlib.contextmanager
def _section(name: str):
    try:
        yield
    except Exception as exc:
        FAILURES.append(f"section {name} crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


def add_book() -> None:
    init_db()
    db = SessionLocal()
    try:
        for ref, make, model, item, cond, qty, section in [*BOOK, LEARNED]:
            learned = ref.startswith("carlink:")
            db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=make, model=model,
                                 make_model_raw=f"{make} {model}", item=item, item_key=normalise_item(item),
                                 family=family_of(item), condition=cond, qty=qty, section=section,
                                 workshop_est=40.0 * qty, adjusted_cost=40.0 * qty,
                                 origin="carlink" if learned else "import", confirmed=not learned))
        # The learned line's case: signed off, so its lines count as history.
        db.add(Report(id=LEARNED_CASE, status="Signed Off", channel="dashboard", reporter_chat_id="x",
                      data={"sign_off": {"status": "Signed Off"}}))
        db.commit()
    finally:
        db.close()


def names(lines) -> list[str]:
    return [ln["name"] for ln in lines]


def has_price(value) -> bool:
    text = json.dumps(value)
    return any(f'"{k}"' in text for k in PRICE_KEYS)


def new_draft(client, make="Honda", model="Zentra", items=None) -> tuple[str, dict]:
    rid = client.post("/intake").json()["id"]
    data = client.get(f"/intake/{rid}").json()["data"]
    data["vehicle_info"] = {**(data.get("vehicle_info") or {}), "plate_number": "TST12", "make": make,
                            "model": model}
    data["damage_summary"] = items if items is not None else [
        {"part": "Rear Bumper", "condition": "Deformed/cut", "condition_tokens": ["Deformed", "Cut"],
         "human_verified": True}
    ]
    r = client.put(f"/intake/{rid}/data", json={"data": data})
    assert r.status_code == 200, r.text
    return rid, client.get(f"/intake/{rid}").json()["data"]


def ask(client, rid, parts):
    return client.post(f"/reports/{rid}/fittings/suggestions", json={"parts": parts})


def annex(client, rid) -> list[dict]:
    return client.get(f"/reports/{rid}").json()["data"]["annex_a"]["items"]


def fitting_rows(rows, source="Rear Bumper") -> list[dict]:
    return [r for r in rows if r.get("kind") == "fitting" and r.get("source_part") == source]


def count_of(rows, wording) -> int:
    return sum(1 for r in rows if normalise_item(r.get("part_name") or "") == normalise_item(wording))


def self_signup() -> TestClient:
    client = TestClient(app, base_url="https://carlink.test")
    r = client.post("/auth/signup", json={"username": "fitsignup", "email": "fitsignup@example.com",
                                          "password": "purple tiger lamp bicycle"},
                    headers={"X-Real-IP": "10.77.0.4"})
    assert r.status_code == 200, r.text
    return client


# ============================================================ 1. the rules


def section_rules() -> None:
    print("\n1. the rules (no database)")
    parsed = F.parse_paste("Tail lamp clips x6\n\n  Rear bumper clips x 10 \nBoot lid emblem ×2\nDoor trim clips X4\n"
                           "Grille clips×3\n- Bonnet insulator clips\n3. Rear windscreen sealant\nBox6\n")
    check([(p["line"], p["name"], p["qty"]) for p in parsed] == [
        (1, "Tail lamp clips", 6.0), (3, "Rear bumper clips", 10.0), (4, "Boot lid emblem", 2.0),
        (5, "Door trim clips", 4.0), (6, "Grille clips", 3.0), (7, "Bonnet insulator clips", 1.0),
        (8, "Rear windscreen sealant", 1.0), (9, "Box6", 1.0)],
        "paste: x6, x 6, ×6, X6, ×3 after a word; a bullet and \"3.\" go; blank lines skipped but counted; "
        "\"Box6\" is a name", parsed)
    bad = F.parse_paste("Clips x0\nClips x1000\nx6\nClips x 2.5")
    check([p.get("error") for p in bad] == ["qty", "qty", "empty", None] and bad[3]["qty"] == 2.5,
          "paste: qty 0 or over 999 refused, a qty with no name refused, 2.5 taken", bad)
    many = F.parse_paste("\n".join(f"Clip kind {chr(65 + i % 26)}" for i in range(55)))
    check(len(many) == 55 and sum(1 for p in many if p.get("error") == "over_limit") == 5
          and all(not p.get("error") for p in many[:50]), "paste: the first 50 lines taken, the rest over the cap")

    secrets_, name_words = ["tst12", "wvwzzz1kzaw000001"], {"zainal"}
    out = F.check_paste("Rear bumper clips x10\nClip SBA1234X\nMr Lim door visor\nclip@example.com\n"
                        "Spacer TST 12\nZainal clip\nBoot lid emblem ZENTRA\n\nRear windscreen sealant",
                        secrets_, name_words)
    refused = {r["line"]: r["reason"] for r in out["refused"]}
    check(names(out["lines"]) == ["Rear bumper clips", "Boot lid emblem ZENTRA", "Rear windscreen sealant"]
          and out["lines"][0]["qty"] == 10.0,
          "check: plain lines taken (a badge's model name may go on the case's own line)", out)
    check(sorted(refused) == [2, 3, 4, 5, 6] and "3 or more digits" in refused[2] and "title" in refused[3]
          and "e-mail" in refused[4] and "this case's own details" in refused[5] and "name of a person" in refused[6],
          "check: a plate's digits, a title, an e-mail, the case's own plate (any length), a name on the case "
          "-- each refused with its reason", refused)
    text = json.dumps(out["refused"])
    check(all(w not in text for w in ("SBA1234X", "Lim", "clip@", "TST 12", "Zainal")) and "component" not in text,
          "a refused line comes back by number and reason only, never its text; worded for a line", text)
    check(C.problem("Boot lid emblem ZENTRA", [], set(), "Honda", "Zentra") is not None
          and F.name_problem("Boot lid emblem ZENTRA", [], set()) is None,
          "the library's names still refuse a model name; an Annex A line may carry it (models=False)")
    hatch = F.generic_lines("Boot Lid", None, "hatch")
    lamp = F.generic_lines("Tail Lamp", "Left", None)
    check(names(hatch)[0] == "Tail gate emblem" and all(n.endswith(" LH") for n in names(lamp))
          and all(ln["condition"] == "Necessary" and ln["nett"] and ln["source"] == "generic" for ln in hatch + lamp),
          "generic: a hatchback's tail gate wording, a left part's LH, Necessary and S/Nett", (hatch, lamp))
    check(all(family_of(name) == fam for fam, rows in F.GENERIC.items() for name, _ in rows),
          "generic: every line reads as its own part's family (the past cases' rules)",
          [(fam, name, family_of(name)) for fam, rows in F.GENERIC.items() for name, _ in rows
           if family_of(name) != fam])
    from app.reports.taxonomy import FIRM_CONDITION_COMMON, FIRM_WHOLE_CONDITIONS

    ts = (HERE.parent.parent / "dashboard" / "lib" / "api.ts").read_text(encoding="utf-8")
    check({"Necessary", "Serviceable"} <= set(FIRM_CONDITION_COMMON) and {"Necessary", "Serviceable"} <= set(FIRM_WHOLE_CONDITIONS)
          and '"Necessary"' in ts and '"Serviceable"' in ts,
          "P-S3: Necessary and Serviceable in the one-click list (taxonomy, and the dashboard's fallback)")


# ============================================================ the API


def main_section() -> None:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    add_book()
    admin, staff, plain, stranger, anon = (TestClient(app) for _ in range(5))
    signup = self_signup()
    with admin, staff, plain, stranger, anon, signup:
        sign_in(admin, role="admin", name="Ada Admin")
        sign_in(staff, role="user", name="Pat Plain", may_sign_off=True)
        sign_in(plain, role="user", name="Olive Owner")
        sign_in(stranger, role="user", name="Sam Stranger")
        parts = [{"part": "Rear Bumper"}, {"part": "Front Grille"}, {"part": OTHER, "other_part_name": "Spoiler"}]

        with _section("2"):
            print("\n2. who sees what (D3)")
            a_rid, _ = new_draft(admin)
            r = ask(admin, a_rid, parts)
            check(r.status_code == 200, "price-book staff ask on their draft", r.text[:300])
            got = r.json()
            bumper, grille, other = got["parts"]
            past = [ln for ln in bumper["lines"] if ln["source"] == "past"]
            check(got["past"] is True and names(past)[0] == "Rear bumper clips" and "Rear bumper side retainer" in names(past)
                  and past[0]["qty"] == 8.0 and past[0]["cases"] == 2 and past[0]["nett"] is True
                  and past[0]["condition"] == "Necessary",
                  "price-book staff: the same model's past fittings first, qty the past median, S/Nett as most cases",
                  bumper)
            check("Rear bumper learnt grommet" in names(past), "... with a signed-off Carlink case's learned line",
                  names(past))
            check("Rear bumper fascia" not in names(bumper["lines"]) and "Rear bumper stay clip" not in names(bumper["lines"]),
                  "only fittings (not the part's own line), and not another model's while this one has history",
                  names(bumper["lines"]))
            check(not any("12345" in n for n in names(bumper["lines"])), "a past wording the scrub refuses: never offered")
            gen = [ln for ln in bumper["lines"] if ln["source"] == "generic"]
            check(gen and names(gen)[0] == "Rear bumper upper retainer"
                  and bumper["lines"].index(gen[0]) > bumper["lines"].index(past[-1])
                  and "Rear bumper clips" not in names(gen),
                  "the generic table after the past lines, without a wording the past cases gave", names(bumper["lines"]))
            check(all(ln.get("kit") for ln in past) and not any(ln.get("kit") for ln in gen),
                  "intake, price book: the past lines are the kit filing adds anyway (kit), the generic ones not")
            check(names(grille["lines"]) == ["Front grille clips", "Front grille emblem"] and grille["scope"] is None,
                  "a part no past case has: the generic table alone", grille)
            check(other["lines"] == [], "an Other: nothing to offer (type one)", other)
            check(not has_price(got), "no price anywhere in the answer (D3)", got)
            check(len(bumper["lines"]) <= F.MAX_PER_PART, "at most 10 lines a part")

            s_rid, _ = new_draft(staff)
            got = ask(staff, s_rid, parts).json()
            past = [ln for ln in got["parts"][0]["lines"] if ln["source"] == "past"]
            check(got["past"] is True and "Rear bumper clips" in names(past) and not has_price(got),
                  "staff who may sign off (no price book): past names and qty, no price (D3)", got)
            check("Rear bumper learnt grommet" not in names(past) and not any(ln.get("kit") for ln in past),
                  "... but no learned Carlink line (the price book's readers only), and no kit (nothing is added "
                  "at filing for them)", names(past))

            p_rid, _ = new_draft(plain)
            got = ask(plain, p_rid, parts).json()
            lines = got["parts"][0]["lines"]
            check(got["past"] is False and all(ln["source"] == "generic" for ln in lines)
                  and names(lines) == ["Rear bumper clips", "Rear bumper side retainer", "Rear bumper upper retainer"]
                  and not any("cases" in ln for ln in lines),
                  "a plain account: the generic table only, nothing from the price book", got)
            g_rid, _ = new_draft(signup)
            got = ask(signup, g_rid, parts).json()
            check(got["past"] is False and all(ln["source"] == "generic" for p in got["parts"] for ln in p["lines"]),
                  "a self-signup: the generic table only", got)
            got = ask(admin, g_rid, parts).json()
            check(got["past"] is False and all(ln["source"] == "generic" for p in got["parts"] for ln in p["lines"]),
                  "an admin on a self-signup's case: the generic table only (the stricter rule)", got)

            m_rid, _ = new_draft(admin, make="Mazda", model="Testa")
            got = ask(admin, m_rid, [{"part": "Rear Bumper"}]).json()
            past = [ln for ln in got["parts"][0]["lines"] if ln["source"] == "past"]
            check("Rear bumper stay clip" in names(past) and got["parts"][0]["scope"] == "all imported cases"
                  and not any(ln.get("kit") for ln in past),
                  "a make with no history: every imported case, labelled -- and nothing it will add by itself", got)
            t_rid, _ = new_draft(admin, make="Toyota", model="Corolla")
            got = ask(admin, t_rid, [{"part": "Rear Bumper"}]).json()
            check("Rear bumper stay clip" in names(got["parts"][0]["lines"]) and got["parts"][0]["scope"] == "past Toyota cases",
                  "another model of the make: the make's cases", got["parts"][0])
            got = ask(admin, t_rid, [{"part": "Left Tail Lamp"}, {"part": "Left Tail Lamp", "unsided": True}]).json()
            first = got["parts"][0]["lines"][0] if got["parts"][0]["lines"] else {}
            check(first.get("name") == "Tail lamp gasket LH" and first.get("condition") == "Serviceable"
                  and first.get("source") == "past" and names(got["parts"][0]["lines"]).count("Tail lamp gasket LH") == 1
                  and "LH" not in " ".join(names(got["parts"][1]["lines"])),
                  "a sided part keeps its side (no generic repeat of a past wording); one whose side isn't confirmed "
                  "none; Serviceable as past cases wrote it", got)

            check(anon.post(f"/reports/{a_rid}/fittings/suggestions", json={"parts": parts}).status_code == 401
                  and stranger.post(f"/reports/{a_rid}/fittings/suggestions", json={"parts": parts}).status_code == 404
                  and stranger.post(f"/reports/{a_rid}/fittings/check", json={"text": "Clips"}).status_code == 404
                  and stranger.put(f"/reports/{a_rid}/fittings/0", json={"lines": []}).status_code == 404,
                  "signed out: 401; someone else's case: 404")
            r = staff.post(f"/reports/{s_rid}/fittings/check", json={"text": "x" * (F.MAX_PASTE_CHARS + 1)})
            check(r.status_code == 422, "a paste over 6000 characters: refused", r.status_code)
            r = staff.post(f"/reports/{s_rid}/fittings/check", json={"text": "Rear bumper clips x10\nSpacer TST 12"})
            check(r.status_code == 200 and names(r.json()["lines"]) == ["Rear bumper clips"]
                  and [x["line"] for x in r.json()["refused"]] == [2],
                  "the check route: this case's own plate (TST12) refused by line number", r.text[:300])

        with _section("3"):
            print("\n3. intake: ticks ride on the draft, filing puts them on Annex A (D4)")
            data = staff.get(f"/intake/{s_rid}").json()["data"]
            data["damage_summary"][0]["fittings"] = [
                {"name": "Rear bumper clips", "qty": 8, "condition": "Necessary", "nett": True},
                {"name": "Rear bumper upper retainer", "qty": 1, "condition": "Serviceable", "nett": False},
                {"name": "rear  bumper clips", "qty": 3},
                {"name": "Clip SBA1234X", "qty": 1},
                {"name": "Spacer", "qty": 2, "component_key": "c-0000000000000000"},
            ]
            r = staff.put(f"/intake/{s_rid}/data", json={"data": data})
            stored = staff.get(f"/intake/{s_rid}").json()["data"]["damage_summary"][0].get("fittings") or []
            check(r.status_code == 200 and names(stored) == ["Rear bumper clips", "Rear bumper upper retainer", "Spacer"]
                  and stored[2].get("component_key") is None,
                  "autosave keeps the ticks; a repeat, a refused name and a made-up component go", stored)
            bad = staff.get(f"/intake/{s_rid}").json()["data"]
            bad["damage_summary"][0]["fittings"] = [*stored, {"name": "Clips", "qty": 0}, {"name": "", "qty": 1}]
            r = staff.put(f"/intake/{s_rid}/data", json={"data": bad})
            check(r.status_code == 200
                  and names(staff.get(f"/intake/{s_rid}").json()["data"]["damage_summary"][0]["fittings"]) == names(stored),
                  "a tick with a qty of 0 or no name: left out, the draft still saved", r.text[:200])
            data = staff.get(f"/intake/{s_rid}").json()["data"]
            r = staff.post(f"/intake/{s_rid}/finalize", json={"data": data})
            check(r.status_code == 200, "the staff draft is filed", r.text[:300])
            case = staff.get(f"/reports/{s_rid}").json()["data"]
            rows = case["annex_a"]["items"]
            fits = fitting_rows(rows)
            check(len(case["damage_summary"]) == 1 and "fittings" not in case["damage_summary"][0]
                  and case["damaged_parts"] == ["Rear Bumper"],
                  "the damage list: the one part, no fitting on it, nothing left on the item (D4)", case["damage_summary"])
            by = {r_["part_name"]: r_ for r_ in fits}
            check(sorted(by) == ["Rear bumper clips", "Rear bumper upper retainer", "Spacer"]
                  and all(r_["origin"] == "typed" and not r_["main"] and not r_.get("stale") for r_ in fits),
                  "Annex A: each tick a line under Rear Bumper, kind fitting, the person's (typed)", fits)
            clips, ret = by.get("Rear bumper clips", {}), by.get("Rear bumper upper retainer", {})
            check(clips.get("qty") == 8 and clips.get("condition") == "Necessary" and clips.get("is_net_item") is True
                  and clips.get("discount_pct") == 0 and ret.get("qty") == 1 and ret.get("condition") == "Serviceable"
                  and ret.get("is_net_item") is False and ret.get("discount_pct") == 0.2,
                  "qty, condition and S/Nett as ticked (a list line at the firm's 20%)", (clips, ret))
            check(all(r_.get("line_id") for r_ in rows) and [r_["item_no"] for r_ in rows] == [f"{i}.0" for i in range(1, len(rows) + 1)]
                  and rows.index(ret) < rows.index(clips),
                  "numbered in order with ids; a list line before the S/Nett ones", [r_["part_name"] for r_ in rows])

            data = admin.get(f"/intake/{a_rid}").json()["data"]
            data["damage_summary"][0]["fittings"] = [
                {"name": "Rear bumper clips", "qty": 12, "condition": "Necessary", "nett": True},
                {"name": "Rear bumper upper retainer", "qty": 1},
            ]
            assert admin.put(f"/intake/{a_rid}/data", json={"data": data}).status_code == 200
            data = admin.get(f"/intake/{a_rid}").json()["data"]
            r = admin.post(f"/intake/{a_rid}/finalize", json={"data": data})
            rows = annex(admin, a_rid) if r.status_code == 200 else []
            kit_clips = [r_ for r_ in rows if normalise_item(r_["part_name"]) == normalise_item("Rear bumper clips")]
            check(r.status_code == 200 and len(kit_clips) == 1 and kit_clips[0].get("kind") == "fitting"
                  and count_of(rows, "Rear bumper upper retainer") == 1 and count_of(rows, "Rear bumper side retainer") == 1,
                  "price-book filing: a tick that is a kit line takes the kit's line (one, now kind fitting), the "
                  "others added once; the kit's other lines as before", [(x["part_name"], x.get("kind")) for x in rows])

        with _section("4"):
            print("\n4. a filed case's part (PUT .../fittings/{i})")
            rows = annex(staff, s_rid)
            mine = fitting_rows(rows)
            sent = [{"name": x["part_name"], "qty": x["qty"], "condition": x["condition"], "nett": x["is_net_item"],
                     "line_id": x["line_id"]} for x in mine if x["part_name"] != "Rear bumper upper retainer"]
            sent[0] = {**sent[0], "qty": 9, "condition": "Serviceable", "nett": False}
            sent.append({"name": "Rear bumper side retainer", "qty": 2})
            r = staff.put(f"/reports/{s_rid}/fittings/0", json={"lines": sent})
            body = r.json()
            check(r.status_code == 200 and body.get("added") == 1 and body.get("removed") == 1 and body.get("changed") == 1,
                  "add one, untick one, change one: counted", r.text[:400])
            rows = body.get("annex_a", {}).get("items") or []
            by = {x["part_name"]: x for x in fitting_rows(rows)}
            check(sorted(by) == ["Rear bumper clips", "Rear bumper side retainer", "Spacer"]
                  and "Rear bumper upper retainer" not in [x["part_name"] for x in rows],
                  "the unticked line is gone from Annex A; the new one is under the part", sorted(by))
            clips = by.get("Rear bumper clips", {})
            check(clips.get("qty") == 9 and clips.get("condition") == "Serviceable" and clips.get("is_net_item") is False
                  and clips.get("discount_pct") == 0.2,
                  "qty, condition and S/Nett changed as sent", clips)
            check(body.get("damage_summary") and len(body["damage_summary"]) == 1 and body.get("annex_c"),
                  "the answer: the damage list (unchanged) and Annex A / C, as a damage edit answers")
            before = annex(staff, s_rid)
            r = staff.put(f"/reports/{s_rid}/fittings/0", json={"lines": [{"name": "Spacer TST 12"}]})
            check(r.status_code == 400 and r.json().get("code") == "bad_name" and "line 1" in r.json()["detail"]
                  and annex(staff, s_rid) == before, "a refused name: 400 bad_name with its line, nothing written", r.text)
            r = staff.put(f"/reports/{s_rid}/fittings/0", json={"lines": [{"name": "Clips"}, {"name": "clips"}]})
            check(r.status_code == 400 and r.json().get("code") == "duplicate" and annex(staff, s_rid) == before,
                  "the same fitting twice: 400 duplicate, nothing written", r.text)
            check(staff.put(f"/reports/{s_rid}/fittings/5", json={"lines": []}).status_code == 404,
                  "no such damage item: 404")
            d_rid, _ = new_draft(staff)
            r = staff.put(f"/reports/{d_rid}/fittings/0", json={"lines": [{"name": "Clips"}]})
            check(r.status_code == 409 and r.json().get("code") == "intake_draft", "a draft: 409 (its ticks ride on it)")

            # Re-syncs: a damage edit, prefill, the Annex A save.
            r = staff.patch(f"/reports/{s_rid}/damage-items/0", json={"condition": "Torn", "condition_tokens": ["Torn"]})
            rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
            check(r.status_code == 200 and sorted(x["part_name"] for x in fitting_rows(rows)) == sorted(by)
                  and all(count_of(rows, n) == 1 for n in by),
                  "a damage edit's re-sync: the fittings kept, once each, still kind fitting",
                  [(x["part_name"], x.get("kind")) for x in rows])
            r = staff.post(f"/reports/{s_rid}/annex-a/prefill")
            rows = annex(staff, s_rid)
            check(r.status_code == 200 and all(count_of(rows, n) == 1 for n in by) and len(fitting_rows(rows)) == 3,
                  "prefill: no second copy", r.text[:200])
            plain_rows = [{k: v for k, v in x.items() if k != "kind"} for x in rows]
            r = staff.put(f"/reports/{s_rid}/annex-a", json={"items": plain_rows})
            rows = annex(staff, s_rid)
            check(r.status_code == 200 and len(fitting_rows(rows)) == 3,
                  "an Annex A save from a page that leaves \"kind\" out keeps it", r.text[:300])
            check(not any("fittings" in it for it in staff.get(f"/reports/{s_rid}").json()["data"]["damage_summary"]),
                  "never on the damage list")

            # 3B's add-component fitting line: kind fitting too.
            fit = {"name": "Rear bumper lower stay", "kind": "fitting", "side_rule": "none", "zone": "rear_bumper",
                   "parent_key": "rear-bumper", "line": {"parent_item_index": 0, "qty": 2}}
            r = staff.post(f"/reports/{s_rid}/components", json=fit)
            line = next((x for x in (r.json().get("annex_a") or {}).get("items", []) if x.get("component_key")), None) \
                if r.status_code == 200 else None
            check(line is not None and line.get("kind") == "fitting" and line.get("source_part") == "Rear Bumper",
                  "3B: a fitting added as a component is a fitting line under its part", r.text[:300])

        with _section("5"):
            print("\n5. sign-off, reopen, delete")
            mark_must_haves_na(staff, s_rid)
            r = staff.post(f"/reports/{s_rid}/sign-off", json={"terms_accepted": True, "open_items_ack": True})
            check(r.status_code == 200, "the staff case is signed off", r.text[:300])
            check(staff.put(f"/reports/{s_rid}/fittings/0", json={"lines": []}).json().get("code") == "signed_off"
                  and ask(staff, s_rid, parts).json().get("code") == "signed_off"
                  and staff.post(f"/reports/{s_rid}/fittings/check", json={"text": "Clips"}).status_code == 409,
                  "signed off: locked (409 signed_off)")
            check(len(fitting_rows(annex(staff, s_rid))) == 4, "the lines are on the signed-off case")
            r = staff.post(f"/reports/{s_rid}/reopen")
            check(r.status_code == 200 and len(fitting_rows(annex(staff, s_rid))) == 4
                  and all(x.get("kind") == "fitting" for x in fitting_rows(annex(staff, s_rid))),
                  "reopened: the lines kept, kind and all", r.text[:200])
            r = staff.post(f"/reports/{s_rid}/sign-off", json={"terms_accepted": True, "open_items_ack": True})
            db = SessionLocal()
            try:
                learned = db.query(PastAnnexLine).filter(PastAnnexLine.case_ref == "carlink:" + s_rid).count()
            finally:
                db.close()
            r = admin.delete(f"/reports/{s_rid}")
            db = SessionLocal()
            try:
                gone = db.get(Report, s_rid) is None
                left = db.query(PastAnnexLine).filter(PastAnnexLine.case_ref == "carlink:" + s_rid).count()
            finally:
                db.close()
            check(r.status_code == 200 and gone and left == 0,
                  f"deleting the case deletes its lines, and the {learned} learned from its sign-off", r.text[:200])


# ============================================================ 6. accuracy (D5)


def section_accuracy() -> None:
    print("\n6. accuracy (D5, VERSION 4)")
    ai = {"damage_summary": [
        {"part": "Rear Bumper", "condition": "Deformed"},
        {"part": OTHER, "other_part_name": "Rear bumper clips", "condition": "Necessary"},
    ]}
    final = {
        "damage_summary": [
            {"part": "Rear Bumper", "condition": "Deformed"},
            {"part": OTHER, "other_part_name": "Rear bumper clips", "condition": "Necessary"},
            {"part": OTHER, "other_part_name": "Rear bumper side retainer", "condition": "Necessary"},
            {"part": OTHER, "other_part_name": "Boot lid spoiler", "condition": "Cracked"},
            {"part": OTHER, "other_part_name": "Tail lamp gasket", "condition": "Serviceable"},
            {"part": "Left Tail Lamp", "condition": "Cracked"},
        ],
        "annex_a": {"items": [
            {"part_name": "Rear bumper fascia", "origin": "detection", "source_part": "Rear Bumper", "main": True},
            {"part_name": "Rear bumper upper retainer", "origin": "typed", "source_part": "Rear Bumper",
             "kind": "fitting", "condition": "Necessary", "is_net_item": True},
            {"part_name": "Tail lamp LH", "origin": "detection", "source_part": "Left Tail Lamp", "main": True},
            {"part_name": "Hand line", "origin": "typed"},
        ]},
    }
    machine = [{"part_name": "Rear bumper fascia", "origin": "detection", "source_part": "Rear Bumper"}]
    m = accuracy.compare(ai, final, machine)
    d, a = m["damage"], m["annex_a"]
    check(m["version"] == accuracy.VERSION == 4, "VERSION 4", m["version"])
    check(d["kept"] == 2 and d["fittings"] == 1 and d["added"] == 3 and d["final"] == 5
          and d["fitting_parts"] == [f"{OTHER}: Rear bumper side retainer"]
          and f"{OTHER}: Rear bumper side retainer" not in d["added_parts"],
          "an Other added with Necessary: a fitting, not a miss, not in final; one the AI listed stays kept; "
          "Serviceable, a cracked Other and a listed part still misses", d)
    check(a["added_machine"] == 1 and a["added_typed"] == 2 and a["final_typed"] == 2,
          "the fitting line is the person's (added_typed), never the machine's line for a part a person added",
          {k: a[k] for k in ("added_machine", "added_typed", "final_typed", "final_machine")})
    plain = {"damage_summary": final["damage_summary"][:1] + final["damage_summary"][-1:], "annex_a": {"items": []}}
    d2 = accuracy.compare(ai, plain, machine)["damage"]
    check("fittings" not in d2 and "fitting_parts" not in d2 and d2["added"] == 1 and d2["final"] == 2
          and d2["removed"] == 1,
          "a case with no fitting: counted and stored as before (no fittings keys)", d2)
    from app.api.ai_accuracy import _summed

    old = {"damage": {"kept": 2, "added": 1, "final": 3}, "annex_a": {}}
    total = _summed([m, old])
    check(total["damage"]["fittings"] == 1 and total["damage"]["added"] == 4,
          "the sums: a VERSION 3 row adds no fittings and still sums", total["damage"])
    check("fittings" not in _summed([old, {"damage": d2}])["damage"],
          "...and with no case that has fittings, the sums have no fittings key (as before)")


# ============================================================ 7. the AI untouched


def section_ai() -> None:
    print("\n7. the AI untouched")
    from app.ai import extraction

    schema = json.dumps(extraction._response_schema())
    check(all(w not in schema for w in ('"fittings"', "FittingPick", '"kind"')),
          "the drafting schema has no new field (fittings, kind)")
    ai_dir = HERE.parent / "app" / "ai"
    readers = [p.name for p in ai_dir.rglob("*.py") if "fittings" in p.read_text(encoding="utf-8")]
    # extraction.py only clears them (review-4a L2): an AI reply never brings ticks.
    check(readers == ["extraction.py"], "no AI module reads the fittings (app/ai/*.py; extraction only clears them)",
          readers)
    check(not GEMINI, "no Gemini call in the whole run", GEMINI)


def main() -> int:
    with _section("1"):
        section_rules()
    with _section("api"):
        main_section()
    with _section("6"):
        section_accuracy()
    with _section("7"):
        section_ai()
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAILED: {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
