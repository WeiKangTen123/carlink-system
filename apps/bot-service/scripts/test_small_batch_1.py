"""Small batch 1, fix 2: a family line (a past kit line no case gave a side,
shared by a pair: "Taillamp clips" for both tail lamps) is held once per
family, whatever the order of edits -- offline: TestClient, a scratch
database and storage, no AI call.

Before: removing the lamp that held the line left its priced row stale and
gave the other lamp a fresh copy; adding the lamp back un-staled the old
row, so the line printed twice, priced twice (review-4a re-review 3, "seen
in passing"). Now the stale row moves under the family's damaged lamp
(prefill.sync_annex_a, stale_family), with its price and values.

  1. remove the holding lamp, add it back (then Prefill, a damage edit):
     one line throughout, its price and line id kept; each lamp's own sided
     line stays its own (the removed lamp's goes stale, never moved: H1);
  2. remove the other lamp and add it back; remove both, add them back one
     at a time; back and forth twice: one line at every step;
  3. R1 / M1 intact: unticked under the holding lamp, the line stays off
     after that lamp is removed and added back;
  4. the sync on its own: a person's price on the line moves with it; no
     price book (no kit lines): the stale line stays where it was, once;
  5. a family line that is the lamps' only line (the part's main row):
     one row, under the remaining lamp, taking its condition and remarks;
  6. (review-sb1 M1) that row edited by a person first: moved, it still
     takes the remaining lamp's condition, remarks and Repair rule (a
     Repair lamp disallows it in full; leaving Repair puts back 20%), the
     person's price, qty and discount otherwise kept; a shared fitting that
     isn't the lamp's own row keeps its own terms.

    python scripts/test_small_batch_1.py

Makes, models, references, plates and names are made up.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import test_fittings_4a as T  # noqa: E402  (the scratch database and storage, check(), no AI)
import test_fittings_4a_review as R  # noqa: E402  (filed(), the made-up Kiaro Vela lamp book)
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.parts import prefill  # noqa: E402
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastAnnexLine  # noqa: E402

check = T.check
CLIPS = "Taillamp clips"
LEFT, RIGHT = "Left Tail Lamp", "Right Tail Lamp"


def lamp(side: str, remarks: str = "", condition: str = "Cracked") -> dict:
    return {"part": f"{side} Tail Lamp", "condition": condition, "condition_tokens": [condition],
            "human_verified": True, **({"remarks": remarks} if remarks else {})}


def held(rows, wording=CLIPS) -> list[tuple]:
    """(source part, estimate, stale) of each row worded so, on the same
    side (prefill.line_key: "Tail lamp LH" is not "Tail lamp RH")."""
    return [(r.get("source_part"), r.get("workshop_est"), bool(r.get("stale"))) for r in rows
            if prefill.line_key(r.get("part_name") or "") == prefill.line_key(wording)]


def live(rows, wording=CLIPS) -> list[tuple]:
    return [h for h in held(rows, wording) if not h[2]]


def index_of(client, rid, part) -> int:
    items = client.get(f"/reports/{rid}").json()["data"]["damage_summary"]
    return next(i for i, it in enumerate(items) if it.get("part") == part)


def remove(client, rid, part) -> list[dict]:
    r = client.delete(f"/reports/{rid}/damage-items/{index_of(client, rid, part)}")
    assert r.status_code == 200, r.text[:300]
    return T.annex(client, rid)


def add(client, rid, part) -> list[dict]:
    r = client.post(f"/reports/{rid}/damage-items", json={"part": part, "condition": "Cracked"})
    assert r.status_code == 200, r.text[:300]
    return T.annex(client, rid)


def clip_ids(rows) -> list:
    return [r.get("line_id") for r in rows if r.get("part_name") == CLIPS]


# ============================================================ 1


def section_holder(admin) -> None:
    print("\n1. remove the lamp that holds the family line, then add it back")
    rid = R.filed(admin, "Kiaro", "Vela", [lamp("Left"), lamp("Right")])
    rows = T.annex(admin, rid)
    first = held(rows)
    check(len(first) == 1 and first[0][1] and first[0][1] > 0, "(filed: the clips once, priced from the book)", first)
    holder = first[0][0] if first else LEFT
    other = RIGHT if holder == LEFT else LEFT
    ids = clip_ids(rows)

    rows = remove(admin, rid, holder)
    check(held(rows) == [(other, first[0][1], False)] if first else False,
          "holding lamp removed: the clips once, under the other lamp, not stale, the same price", held(rows))
    check(clip_ids(rows) == ids, "... the same line (its id kept): moved, not made again", (ids, clip_ids(rows)))
    own = "Tail lamp LH" if holder == LEFT else "Tail lamp RH"
    other_own = "Tail lamp RH" if holder == LEFT else "Tail lamp LH"
    check(held(rows, own) == [(holder, held(rows, own)[0][1] if held(rows, own) else None, True)]
          and live(rows, other_own) == [(other, live(rows, other_own)[0][1] if live(rows, other_own) else None, False)],
          "... the removed lamp's own line stays its own, stale (never moved); the other lamp keeps its own (H1)",
          (held(rows, own), held(rows, other_own)))

    rows = add(admin, rid, holder)
    check(held(rows) == [(other, first[0][1], False)] if first else False,
          "lamp added back: still the clips once, priced once (was twice: 120.00 + 120.00)", held(rows))
    check(live(rows, own) and len(held(rows, own)) == 1, "... and the lamp's own line is back, once", held(rows, own))

    admin.post(f"/reports/{rid}/annex-a/prefill")
    rows = T.annex(admin, rid)
    check(len(held(rows)) == 1, "... once after Prefill", held(rows))
    r = admin.patch(f"/reports/{rid}/damage-items/{index_of(admin, rid, holder)}", json={"remarks": "Replace"})
    rows = T.annex(admin, rid)
    total = sum(h[1] or 0 for h in held(rows))
    check(r.status_code == 200 and len(held(rows)) == 1 and first and total == first[0][1],
          "... once after a damage edit, the estimate counted once", (held(rows), total))


# ============================================================ 2


def section_orders(admin) -> None:
    print("\n2. other orders of edits: one line at every step")
    rid = R.filed(admin, "Kiaro", "Vela", [lamp("Left"), lamp("Right")])
    holder = held(T.annex(admin, rid))[0][0]
    other = RIGHT if holder == LEFT else LEFT
    rows = remove(admin, rid, other)
    steps = [held(rows)]
    rows = add(admin, rid, other)
    steps.append(held(rows))
    check(all(len(s) == 1 and not s[0][2] for s in steps), "the other lamp removed and added back", steps)

    rid = R.filed(admin, "Kiaro", "Vela", [lamp("Left"), lamp("Right")])
    steps = []
    for act, part in (("remove", LEFT), ("remove", RIGHT), ("add", RIGHT), ("add", LEFT)):
        rows = (remove if act == "remove" else add)(admin, rid, part)
        steps.append((act, part, held(rows)))
    check(all(len(s[2]) == 1 for s in steps), "both removed (the line stale, once), then added back one at a time",
          steps)
    check(steps[1][2] and steps[1][2][0][2], "(both lamps gone: the one line waits as stale, Keep or Remove)", steps[1])
    check(all(not s[2][0][2] for s in steps[2:] if s[2]), "(a lamp back: the line is live again, under a listed lamp)",
          steps[2:])

    rid = R.filed(admin, "Kiaro", "Vela", [lamp("Left"), lamp("Right")])
    steps = []
    for _ in range(2):
        holder = held(T.annex(admin, rid))[0][0]
        steps.append(held(remove(admin, rid, holder)))
        steps.append(held(add(admin, rid, holder)))
    check(all(len(s) == 1 and not s[0][2] for s in steps),
          "back and forth twice (each time the lamp holding it): once, live, at every step", steps)


# ============================================================ 3


def section_r1(admin) -> None:
    print("\n3. R1 / M1: an unticked family line stays off through removing and adding the lamp back")
    rid = R.filed(admin, "Kiaro", "Vela", [lamp("Left"), lamp("Right")])
    rows = T.annex(admin, rid)
    holder = held(rows)[0][0]
    at = index_of(admin, rid, holder)
    r = admin.put(f"/reports/{rid}/fittings/{at}", json={"lines": R.sent_lines(rows, holder, leave_out=(CLIPS,))})
    check(r.status_code == 200 and not held(r.json()["annex_a"]["items"]), "unticked under the holding lamp: gone",
          r.status_code)
    rows = remove(admin, rid, holder)
    check(not held(rows), "... the lamp removed: not put under the other lamp", held(rows))
    rows = add(admin, rid, holder)
    data = admin.get(f"/reports/{rid}").json()["data"]
    check(not held(rows) and data.get("dismissed_lines"), "... the lamp added back: still off, the untick remembered",
          (held(rows), data.get("dismissed_lines")))
    check(live(rows, "Tail lamp LH") and live(rows, "Tail lamp RH"), "... each lamp's own line there (H1)",
          [r_["part_name"] for r_ in rows])


# ============================================================ 4


def section_sync() -> None:
    print("\n4. the sync on its own (prefill.sync_annex_a)")
    vehicle = {"make": "Kiaro", "model": "Vela"}
    typed = {"part_name": CLIPS, "condition": "Necessary", "action": "", "qty": 3.0, "workshop_est": 99.0,
             "discount_pct": 0.0, "adjusted_cost": 0.0, "is_net_item": True, "origin": "typed",
             "source_part": LEFT, "stale": False, "kind": "fitting", "price_source": "typed"}
    left_own = {"part_name": "Tail lamp LH", "condition": "Cracked", "action": "", "qty": 1.0, "workshop_est": 30.0,
                "discount_pct": 0.2, "adjusted_cost": 0.0, "is_net_item": False, "origin": "typed",
                "source_part": LEFT, "stale": False, "main": True}
    data = {"vehicle_info": vehicle, "damage_summary": [lamp("Right")], "dismissed_parts": [LEFT],
            "annex_a": {"items": [left_own, typed]}}
    db = SessionLocal()
    try:
        out = prefill.sync_annex_a(db, data, price_book=True)
    finally:
        db.close()
    rows = out["annex_a"]["items"]
    clips = [r for r in rows if r["part_name"] == CLIPS]
    check(len(clips) == 1 and clips[0]["source_part"] == RIGHT and not clips[0]["stale"]
          and clips[0]["workshop_est"] == 99.0 and clips[0]["qty"] == 3.0 and clips[0]["origin"] == "typed",
          "a person's price on the line (99.00, qty 3) moves with it under the listed lamp; no book copy beside it",
          held(rows))
    check(held(rows, "Tail lamp LH") == [(LEFT, 30.0, True)] and live(rows, "Tail lamp RH"),
          "the removed lamp's own line stays its own, stale; the listed lamp gets its own line", held(rows, "Tail lamp LH"))

    out = prefill.sync_annex_a(None, data, price_book=False)
    rows = out["annex_a"]["items"]
    check(held(rows) == [(LEFT, 99.0, True)],
          "no price book (no kit lines asked for): the line stays under its lamp, stale, once", held(rows))


# ============================================================ 5


def add_assy_book() -> None:
    """A made-up Kiaro Duna book: 2 past cases whose only lamp line is
    "Taillamps assy" x2, no side -- the family line is the lamps' own row."""
    db = SessionLocal()
    try:
        if db.query(PastAnnexLine).filter(PastAnnexLine.model == "Duna").first() is not None:
            return
        for ref in ("CL 97201", "CL 97202"):
            db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make="Kiaro", model="Duna",
                                 make_model_raw="Kiaro Duna", item="Taillamps assy",
                                 item_key=normalise_item("Taillamps assy"), family=family_of("Taillamps assy"),
                                 condition="Cracked", qty=2, section="list", workshop_est=200.0, adjusted_cost=160.0,
                                 origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


def section_main(admin) -> None:
    print("\n5. a family line that is the lamps' own row (\"Taillamps assy\" x2)")
    add_assy_book()
    rid = R.filed(admin, "Kiaro", "Duna", [lamp("Left", remarks="Replace"), lamp("Right", remarks="Replace")])
    rows = T.annex(admin, rid)
    first = held(rows, "Taillamps assy")
    check(len(first) == 1 and first[0][1], "(filed: the assy once, priced)", first)
    holder = first[0][0] if first else LEFT
    other = RIGHT if holder == LEFT else LEFT
    # The remaining lamp's remarks differ from the holder's, to see them follow.
    admin.patch(f"/reports/{rid}/damage-items/{index_of(admin, rid, other)}", json={"remarks": "Repair"})
    rows = remove(admin, rid, holder)
    assy = [r for r in rows if r["part_name"] == "Taillamps assy"]
    check(len(assy) == 1 and assy[0]["source_part"] == other and not assy[0]["stale"] and assy[0].get("main")
          and assy[0]["action"] == "Repair",
          "the holding lamp removed: the assy once, under the other lamp, its own row (takes its remarks)",
          [(r["source_part"], r.get("stale"), r.get("main"), r.get("action")) for r in assy])
    rows = add(admin, rid, holder)
    check(len(held(rows, "Taillamps assy")) == 1, "... added back: still once", held(rows, "Taillamps assy"))


# ============================================================ 6 (review-sb1 M1)


def sync_duna(items: list[dict], damage: list[dict], dismissed=()) -> dict:
    db = SessionLocal()
    try:
        return prefill.sync_annex_a(db, {"vehicle_info": {"make": "Kiaro", "model": "Duna"}, "damage_summary": damage,
                                         "dismissed_parts": list(dismissed), "annex_a": {"items": items}},
                                    price_book=True)
    finally:
        db.close()


def typed_assy(holder_terms: dict) -> tuple[list[dict], str, str, str]:
    """Both lamps filed (Replace); then a person edits the lamps' one
    "Taillamps assy" x2 row: 500.00 typed, plus holder_terms. Answers
    (the rows, the holding lamp, the other lamp, the row's line id)."""
    base = sync_duna([], [lamp("Left", remarks="Replace"), lamp("Right", remarks="Replace")])
    items = [dict(r) for r in base["annex_a"]["items"]]
    assy = next(r for r in items if r["part_name"] == "Taillamps assy")
    assy.update(origin="typed", workshop_est=500.0, price_source="typed", prefilled=False, **holder_terms)
    holder = assy["source_part"]
    other = RIGHT if holder == LEFT else LEFT
    return items, holder, other, assy["line_id"]


def section_m1() -> None:
    print("\n6. review-sb1 M1: a moved main row a person edited takes the new lamp's condition, remarks and Repair rule")
    add_assy_book()

    def moved(items, holder, other_item):
        out = sync_duna(items, [other_item], dismissed=[holder])
        rows = [r for r in out["annex_a"]["items"] if r["part_name"] == "Taillamps assy"]
        return rows, out["annex_a"]

    # The reviewer's case: the remaining lamp is Repair.
    items, holder, other, line_id = typed_assy({})
    rows, annex = moved(items, holder, lamp(other.split()[0], condition="Repair", remarks="Repair"))
    row = rows[0] if len(rows) == 1 else {}
    check(len(rows) == 1 and row.get("source_part") == other and not row.get("stale") and row.get("main")
          and row.get("line_id") == line_id,
          "one assy row, moved under the remaining lamp, still its own row (same line)", rows)
    check(row.get("condition") == "Repair" and row.get("action") == "Repair" and row.get("discount_pct") == 1.0
          and row.get("is_net_item") is False,
          "the remaining lamp is Repair: the moved row says Repair and is disallowed in full (was Cracked / Replace at 20%)",
          {k: row.get(k) for k in ("condition", "action", "discount_pct", "is_net_item")})
    check(row.get("workshop_est") == 500.0 and row.get("qty") == 2.0 and row.get("origin") == "typed"
          and row.get("price_source") == "typed" and annex.get("total_adjusted_cost") == 0.0,
          "... the person's price, qty and origin kept; Annex A charges 0.00 for it (was 400.00)",
          (row.get("workshop_est"), row.get("qty"), row.get("origin"), annex.get("total_adjusted_cost")))

    # The remaining lamp is Replace: nothing changes but the lamp the row is under.
    items, holder, other, _ = typed_assy({"discount_pct": 0.1})
    rows, annex = moved(items, holder, lamp(other.split()[0], condition="Dented", remarks="Replace"))
    row = rows[0] if len(rows) == 1 else {}
    check(len(rows) == 1 and row.get("source_part") == other and row.get("condition") == "Dented"
          and row.get("action") == "Replace" and row.get("discount_pct") == 0.1 and row.get("workshop_est") == 500.0
          and annex.get("total_adjusted_cost") == 450.0,
          "the remaining lamp is Replace: its condition and remarks; the person's 10% discount and 500.00 kept (450.00)",
          {k: row.get(k) for k in ("source_part", "condition", "action", "discount_pct", "workshop_est")})

    # Moved off a Repair lamp onto a Replace lamp: the Repair rule both ways.
    items, holder, other, _ = typed_assy({"condition": "Repair", "action": "Repair", "discount_pct": 1.0,
                                          "is_net_item": False})
    rows, annex = moved(items, holder, lamp(other.split()[0], remarks="Replace"))
    row = rows[0] if len(rows) == 1 else {}
    check(len(rows) == 1 and row.get("condition") == "Cracked" and row.get("action") == "Replace"
          and row.get("discount_pct") == 0.2 and row.get("workshop_est") == 500.0
          and annex.get("total_adjusted_cost") == 400.0,
          "moved off a Repair lamp onto a Replace lamp: Replace, the standard 20% back (400.00, was 0.00)",
          {k: row.get(k) for k in ("condition", "action", "discount_pct", "workshop_est")})

    # A shared line that isn't the lamp's own row keeps its own terms.
    clips = {"part_name": CLIPS, "condition": "Necessary", "action": "", "qty": 4.0, "workshop_est": 99.0,
             "discount_pct": 0.0, "adjusted_cost": 0.0, "is_net_item": True, "origin": "typed",
             "source_part": LEFT, "stale": False, "kind": "fitting", "price_source": "typed"}
    db = SessionLocal()
    try:
        out = prefill.sync_annex_a(db, {"vehicle_info": {"make": "Kiaro", "model": "Vela"},
                                        "damage_summary": [lamp("Right", condition="Repair", remarks="Repair")],
                                        "dismissed_parts": [LEFT], "annex_a": {"items": [clips]}}, price_book=True)
    finally:
        db.close()
    rows = [r for r in out["annex_a"]["items"] if r["part_name"] == CLIPS]
    row = rows[0] if len(rows) == 1 else {}
    check(len(rows) == 1 and row.get("source_part") == RIGHT and row.get("condition") == "Necessary"
          and row.get("discount_pct") == 0.0 and row.get("is_net_item") is True and not row.get("main"),
          "a moved shared fitting (not the lamp's own row) keeps its own Necessary / S/Nett terms under a Repair lamp",
          {k: row.get(k) for k in ("source_part", "condition", "discount_pct", "is_net_item", "main")})


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    R.add_lamp_book()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", lambda: section_holder(admin)), ("2", lambda: section_orders(admin)),
                         ("3", lambda: section_r1(admin)), ("4", section_sync), ("5", lambda: section_main(admin)),
                         ("6", section_m1)):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
