"""Step 4A's fresh-eyes review (plans/2026-11-23-report-and-parts/
review-4a.md): each finding's fix, proved on the case as the reviewer's
probes drove it -- offline: TestClient, a scratch database and storage, no
AI call. Each check here failed on the code the review read (c7a4069).

  H1  a fitting under a part (ticked, or 3B's "Add new component" line,
      also as 3B wrote it before 4A: no kind) never stands for the part's
      own Annex A line: the main line is there after filing, a damage edit,
      Prefill and a tick on the filed case -- for staff without the price
      book, a plain owner, a make with no history, and a named Other.
  M1  a past kit's fitting unticked on a filed case stays off -- through
      the save's own sync, a damage edit and Prefill -- until ticked again.
  M2  a kit line with a part number, sent back as it stands, never blocks
      the part's checklist; new or reworded text is still scrubbed.
  M3  an AI re-read during intake keeps the ticks on a part nobody checked
      (the same part, or the same part without its inferred side); a part
      the new reading drops stays listed with its ticks.
  L1  ticks filing couldn't place wait on the case (shown on Annex A, in
      the case record) until the next Annex A save.
  L2  an AI reply's "fittings" never survive the parse (_parse_draft).
  L3  PUT /reports/{id} never stores ticks on a filed case's items.
  L7  a plate or a driver's name typed in the same save as a tick is
      scrubbed at once (autosave, finalize).
  L9  paste: "x 2.555" is a qty problem, a lone "x" is no part.
  L10 a per-part save leaves the lines sent back unchanged as they were.
  R1  (re-review) a kit line no case gave a side, held once per family:
      unticked under the left lamp, it isn't moved under the right one.
  R2  (re-review) a fitting line under an older name of the part ("Tail
      Gate" before "Boot Lid") isn't on the checklist, so a save there never
      removes it unseen; ticked by its wording, it moves under the part.
  N2  (re-review 2) a kit line unticked and ticked again comes back as the
      kit's line -- priced from the book where the person sees it -- once,
      under its part, the untick forgotten.
  M4  (the coordinator's follow-up) the first saved tick writes the
      app_settings mark upgrade:4a-fittings-used, once (insert-or-ignore);
      nothing without a fitting; a failure to write it never fails the save.

    python scripts/test_fittings_4a_review.py

Makes, models, plates and names are made up.
"""

import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import test_fittings_4a as T  # noqa: E402  (its scratch database, price book, helpers; no AI)
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.parts import prefill  # noqa: E402

check = T.check
OTHER = T.OTHER
BUMPER = {"part": "Rear Bumper", "condition": "Deformed/cut", "condition_tokens": ["Deformed", "Cut"],
          "human_verified": True}
CLIPS = [{"name": "Rear bumper clips", "qty": 8}]


def filed(client, make, model, items) -> str:
    rid, data = T.new_draft(client, make=make, model=model, items=items)
    r = client.post(f"/intake/{rid}/finalize", json={"data": data})
    assert r.status_code == 200, r.text[:300]
    return rid


def mains(rows, source="Rear Bumper") -> list[str]:
    """The part's own lines: under it, not a fitting."""
    return [r["part_name"] for r in rows if r.get("source_part") == source and not prefill.is_fitting_row(r)]


# ============================================================ H1


def section_h1(clients: dict) -> None:
    print("\nH1. a fitting never stands for its part's own Annex A line")
    for who, client, make, model in (
        ("staff who may sign off (no price book)", clients["staff"], "Honda", "Zentra"),
        ("a plain owner", clients["plain"], "Honda", "Zentra"),
        ("an admin, a make with no history", clients["admin"], "Mazda", "Testa"),
    ):
        rid = filed(client, make, model, [{**BUMPER, "fittings": CLIPS}])
        rows = T.annex(client, rid)
        check(mains(rows) and T.fitting_rows(rows), f"{who}: filed with a tick -- the bumper's line and the clips",
              [(r["part_name"], r.get("kind")) for r in rows])
        r = client.patch(f"/reports/{rid}/damage-items/0", json={"remarks": "Replace"})
        rows = T.annex(client, rid)
        check(r.status_code == 200 and mains(rows) and T.fitting_rows(rows),
              f"{who}: a damage edit's re-sync keeps the bumper's line beside the clips",
              [(r_["part_name"], r_.get("kind")) for r_ in rows])
        r = client.post(f"/reports/{rid}/annex-a/prefill")
        rows = T.annex(client, rid)
        check(r.status_code in (200, 403) and mains(rows) and T.fitting_rows(rows),
              f"{who}: Prefill (or its refusal) keeps it too", (r.status_code, [r_["part_name"] for r_ in rows]))

    staff = clients["staff"]
    rid = filed(staff, "Honda", "Zentra", [BUMPER])
    r = staff.put(f"/reports/{rid}/fittings/0", json={"lines": CLIPS})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    check(r.status_code == 200 and mains(rows) and T.fitting_rows(rows),
          "a filed case without ticks: the first tick keeps the bumper's line in the same answer",
          (r.status_code, [r_["part_name"] for r_ in rows]))

    other = {"part": OTHER, "other_part_name": "Rear air vent", "condition": "Cracked", "condition_tokens": ["Cracked"],
             "human_verified": True, "fittings": [{"name": "Rear air vent clips", "qty": 2}]}
    rid = filed(staff, "Honda", "Zentra", [other])
    source = f"{OTHER}: Rear air vent"
    rows = T.annex(staff, rid)
    check(mains(rows, source) and T.fitting_rows(rows, source), "a named Other filed with a tick: its own line and the clips",
          [(r["part_name"], r.get("source_part")) for r in rows])
    staff.patch(f"/reports/{rid}/damage-items/0", json={"remarks": "Replace"})
    rows = T.annex(staff, rid)
    check(mains(rows, source) and T.fitting_rows(rows, source), "... and after a damage edit",
          [(r["part_name"], r.get("source_part")) for r in rows])

    # 3B's fitting line as production holds it today (written before 4A: no
    # kind; a learned component's key, main False, a person's).
    three_b = {"part_name": "Rear bumper side bracket", "condition": "Necessary", "action": "", "qty": 1.0,
               "workshop_est": 0.0, "discount_pct": 0.0, "adjusted_cost": 0.0, "is_net_item": True, "origin": "typed",
               "source_part": "Rear Bumper", "stale": False, "main": False, "component_key": "rear-bumper-side-bracket"}
    data = {"vehicle_info": {"make": "Mazda", "model": "Testa"}, "damage_summary": [BUMPER],
            "annex_a": {"items": [three_b]}}
    out = prefill.sync_annex_a(None, data, price_book=False)
    rows = out["annex_a"]["items"]
    check(prefill.is_fitting_row(three_b) and mains(rows) and any(r["part_name"] == "Rear bumper side bracket" for r in rows),
          "3B's fitting line as written before 4A (no kind): the re-sync still makes the bumper's own line",
          [(r["part_name"], r.get("main")) for r in rows])
    main_3b = {**three_b, "main": True, "part_name": "Rear spoiler"}
    check(not prefill.is_fitting_row(main_3b) and not prefill.is_fitting_row({"part_name": "Boot Lid", "origin": "typed"})
          and prefill.is_fitting_row({"part_name": "Rear bumper clips", "condition": "Necessary"}),
          "is_fitting_row: a main row (a component's too) and an old typed row stand for the part; a kit's "
          "Necessary line doesn't")


def sent_lines(rows, source="Rear Bumper", leave_out=()) -> list[dict]:
    """What the checklist sends: the fitting lines it shows ticked under the
    part, as tickedFromAnnex reads them."""
    return [{"name": r["part_name"], "qty": r.get("qty") or 1,
             "condition": r.get("condition") if r.get("condition") in ("Necessary", "Serviceable") else "Necessary",
             "nett": bool(r.get("is_net_item")), "line_id": r.get("line_id")}
            for r in rows if r.get("source_part") == source and prefill.is_fitting_row(r)
            and r["part_name"] not in leave_out]


# ============================================================ M1


def section_m1(clients: dict) -> None:
    print(chr(10) + "M1. an unticked kit fitting stays off")
    admin = clients["admin"]
    rid = filed(admin, "Honda", "Zentra", [BUMPER])
    rows = T.annex(admin, rid)
    # Two of the past kit's fittings: the clips priced from the book (two
    # cases), the retainer unpriced (one case: rebuilt by every sync).
    clips, kit = "Rear bumper clips", "Rear bumper side retainer"
    check(T.count_of(rows, kit) == 1 and any(r["part_name"] == clips and r.get("workshop_est") for r in rows),
          "price book: filing put the past kit's fittings under the bumper, the clips priced",
          [(r["part_name"], r.get("workshop_est")) for r in rows])
    r = admin.put(f"/reports/{rid}/fittings/0", json={"lines": sent_lines(rows, leave_out=(kit, clips))})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    check(r.status_code == 200 and r.json()["removed"] == 2 and T.count_of(rows, kit) == 0 and T.count_of(rows, clips) == 0,
          "both unticked: gone in the same answer (the save's own sync doesn't put them back)",
          (r.status_code, [x["part_name"] for x in rows]))
    admin.patch(f"/reports/{rid}/damage-items/0", json={"remarks": "Replace"})
    admin.post(f"/reports/{rid}/annex-a/prefill")
    rows = T.annex(admin, rid)
    check(T.count_of(rows, kit) == 0 and T.count_of(rows, clips) == 0 and mains(rows),
          "... and after a damage edit and Prefill (the bumper's own line still there)", [x["part_name"] for x in rows])
    r = admin.put(f"/reports/{rid}/fittings/0", json={"lines": [*sent_lines(rows), {"name": kit, "qty": 2}]})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    data = admin.get(f"/reports/{rid}").json()["data"]
    left = [e[1] for e in data.get("dismissed_lines") or []]
    check(r.status_code == 200 and T.count_of(rows, kit) == 1 and T.count_of(rows, clips) == 0
          and left == ["rear bumper clips"],
          "the retainer ticked again: back, no longer remembered as unticked; the clips still off",
          (r.status_code, data.get("dismissed_lines")))
    admin.patch(f"/reports/{rid}/damage-items/0", json={"remarks": "Repair"})
    rows = T.annex(admin, rid)
    check(T.count_of(rows, kit) == 1 and T.count_of(rows, clips) == 0, "... and so through the next re-sync",
          [x["part_name"] for x in rows])


# ============================================================ M2


def section_m2(clients: dict) -> None:
    print(chr(10) + "M2. a kit line with a part number never blocks its part's checklist")
    admin = clients["admin"]
    rid = filed(admin, "Toyota", "Quorra", [BUMPER])
    rows = T.annex(admin, rid)
    numbered = "Rear bumper bracket 12345"
    check(T.count_of(rows, numbered) == 1 and numbered in [x["name"] for x in sent_lines(rows)],
          "price book: filing put the kit's numbered line under the bumper, and the checklist shows it ticked",
          [r["part_name"] for r in rows])
    r = admin.put(f"/reports/{rid}/fittings/0",
                  json={"lines": [*sent_lines(rows), {"name": "Rear bumper upper retainer", "qty": 2}]})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    check(r.status_code == 200 and T.count_of(rows, "Rear bumper upper retainer") == 1 and T.count_of(rows, numbered) == 1,
          "ticking another fitting: saved, the numbered kit line sent back as it stands is no 400",
          (r.status_code, r.text[:200]))
    r = admin.put(f"/reports/{rid}/fittings/0", json={"lines": [*sent_lines(rows), {"name": "Clip 90467", "qty": 1}]})
    check(r.status_code == 400 and r.json().get("code") == "bad_name" and "line 4" in r.text,
          "a new line a person typed with a number: still refused, by its place", (r.status_code, r.text[:200]))
    renamed = [dict(x, name="Rear bumper bracket 67890") if x["name"] == numbered else x for x in sent_lines(rows)]
    r = admin.put(f"/reports/{rid}/fittings/0", json={"lines": renamed})
    check(r.status_code == 400 and r.json().get("code") == "bad_name",
          "a line sent back under its id with a new wording is scrubbed as new text", (r.status_code, r.text[:200]))
    r = admin.put(f"/reports/{rid}/fittings/0", json={"lines": sent_lines(rows, leave_out=(numbered,))})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    check(r.status_code == 200 and T.count_of(rows, numbered) == 0, "unticking the numbered line: it goes (M1: and stays)",
          (r.status_code, [x["part_name"] for x in rows]))


# ============================================================ M3


def section_m3(clients: dict) -> None:
    import copy

    from app.intake.pipeline import merge_redraft

    print(chr(10) + "M3. an AI re-read during intake keeps the ticks")
    pick = [{"name": "Rear bumper clips", "qty": 8, "condition": "Necessary", "nett": True}]
    lamp_pick = [{"name": "Tail lamp gasket", "qty": 1, "condition": "Serviceable", "nett": False}]
    grille_pick = [{"name": "Front grille clips", "qty": 4, "condition": "Necessary", "nett": True}]
    current = {"damage_summary": [
        {"part": "Rear Bumper", "condition": "Torn", "human_verified": False, "fittings": pick},
        {"part": "Bonnet", "condition": "Dented", "human_verified": True, "fittings": pick},
        {"part": "Left Tail Lamp", "condition": "Cracked", "side_inferred": True, "human_verified": False,
         "fittings": lamp_pick},
        {"part": "Front Grille", "condition": "Cracked", "human_verified": False, "fittings": grille_pick},
    ]}
    previous_ai = {"damage_summary": [{"part": "Rear Bumper", "condition": "Torn"}, {"part": "Bonnet", "condition": "Dented"},
                                      {"part": "Left Tail Lamp", "condition": "Cracked", "side_inferred": True},
                                      {"part": "Front Grille", "condition": "Cracked"}]}
    new_ai = {"damage_summary": [{"part": "Rear Bumper", "condition": "Torn/cut"}, {"part": "Bonnet", "condition": "Dented"},
                                 {"part": "Tail Lamp (side undetermined)", "condition": "Cracked"}]}
    before = copy.deepcopy(new_ai)
    merged = merge_redraft(current, previous_ai, new_ai)
    by_part = {it["part"]: it for it in merged["damage_summary"]}
    check(by_part["Rear Bumper"].get("fittings") == pick and by_part["Rear Bumper"]["condition"] == "Torn/cut"
          and not by_part["Rear Bumper"].get("human_verified"),
          "an unchecked part read again: the new reading, its ticks kept", by_part.get("Rear Bumper"))
    check(by_part["Bonnet"].get("fittings") == pick and by_part["Bonnet"].get("human_verified"),
          "a checked part: kept whole, as before")
    check(by_part.get("Tail Lamp (side undetermined)", {}).get("fittings") == lamp_pick and "Left Tail Lamp" not in by_part,
          "the same lamp read without its inferred side: the ticks follow it, no second lamp", list(by_part))
    check(by_part.get("Front Grille", {}).get("fittings") == grille_pick
          and merged["damaged_parts"].count("Front Grille") == 1,
          "a part the new reading no longer lists: still on the list, unchecked, with its ticks (never lost unseen)",
          list(by_part))
    check(new_ai == before, "the new reading itself is never changed (the AI draft keeps its own)")
    plain = merge_redraft({"damage_summary": [{"part": "Rear Bumper", "condition": "Torn", "human_verified": False}]},
                          previous_ai, {"damage_summary": [{"part": "Rear Bumper", "condition": "Torn/cut"}]})
    check(plain["damage_summary"] == [{"part": "Rear Bumper", "condition": "Torn/cut"}],
          "no ticks: the re-read exactly as before", plain["damage_summary"])
    # The M3 helper once took the name of F1's own _same_part(item, rows)
    # in the same module, so the zone fallback crashed (test_enh_batching).
    from app.intake.pipeline import with_zone_finds

    zone = with_zone_finds([{"part": "Rear Bumper", "condition": "Torn"}],
                           [{"part": "Rear Bumper", "condition": "Torn"}, {"part": "Bonnet", "condition": "Dented"}])
    check([it["part"] for it in zone] == ["Rear Bumper", "Bonnet"] and zone[1]["ai_confidence"] == "Low",
          "F1's zone list still works beside the M3 helper (no name clash)", zone)
    import ast

    clashes = {}
    for rel in ("app/intake/pipeline.py", "app/parts/prefill.py", "app/parts/fittings.py", "app/api/intake.py",
                "app/api/parts.py", "app/api/main.py", "app/ai/extraction.py"):
        tree = ast.parse((HERE.parent / rel).read_text(encoding="utf-8"))
        seen = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        twice = sorted({n for n in seen if seen.count(n) > 1})
        if twice:
            clashes[rel] = twice
    check(not clashes, "no module 4A touched defines a function or class twice (one would hide the other)", clashes)


# ============================================================ M4: the used mark


def mark_rows() -> list[tuple[str, str, str]]:
    from app.parts import fittings as F
    from app.reports.db import SessionLocal
    from app.reports.models import AppSetting

    db = SessionLocal()
    try:
        # updated_at to the microsecond: a rewrite would show.
        return [(row.key, row.value, str(row.updated_at))
                for row in db.query(AppSetting).filter(AppSetting.key == F.USED_MARK)]
    finally:
        db.close()


def drop_mark() -> None:
    from app.parts import fittings as F
    from app.reports.db import SessionLocal
    from app.reports.models import AppSetting

    db = SessionLocal()
    try:
        db.query(AppSetting).filter(AppSetting.key == F.USED_MARK).delete()
        db.commit()
    finally:
        db.close()


class Logged(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def section_mark(clients: dict) -> None:
    from app.parts import fittings as F
    from app.reports.db import SessionLocal

    print(chr(10) + "M4. the first saved tick marks 4A as used (deploy.sh's rollback guard)")
    staff = clients["staff"]
    drop_mark()
    check(F.USED_MARK == "upgrade:4a-fittings-used", "the mark is the one deploy.sh's check reads (upgrade:*)")

    # Nothing of 4A's saved: an autosave and a filing without ticks, the
    # per-part save with no line (a make with no history: no kit to
    # untick), an Annex A save -- no mark.
    rid, data = T.new_draft(staff, make="Mazda", model="Testa", items=[BUMPER])
    r1 = staff.put(f"/intake/{rid}/data", json={"data": data})
    r2 = staff.post(f"/intake/{rid}/finalize", json={"data": data})
    r3 = staff.put(f"/reports/{rid}/fittings/0", json={"lines": []})
    items = T.annex(staff, rid)
    r4 = staff.put(f"/reports/{rid}/annex-a", json={"items": items, "base": items})
    check([r.status_code for r in (r1, r2, r3, r4)] == [200] * 4 and not mark_rows(),
          "no fitting saved (autosave, filing, an empty per-part save, an Annex A save): no mark",
          ([r.status_code for r in (r1, r2, r3, r4)], mark_rows()))

    # The first tick: an intake autosave with one.
    rid, data = T.new_draft(staff, make="Mazda", model="Testa", items=[BUMPER])
    data["damage_summary"][0]["fittings"] = CLIPS
    r = staff.put(f"/intake/{rid}/data", json={"data": data})
    first = mark_rows()
    check(r.status_code == 200 and len(first) == 1, "the first saved tick (an intake autosave) writes the mark",
          (r.status_code, first))

    # Never twice: more ticks (autosave, filing, the per-part save) leave it as written.
    r1 = staff.put(f"/intake/{rid}/data", json={"data": data})
    r2 = staff.post(f"/intake/{rid}/finalize", json={"data": staff.get(f"/intake/{rid}").json()["data"]})
    r3 = staff.put(f"/reports/{rid}/fittings/0", json={"lines": CLIPS + [{"name": "Rear bumper side retainer"}]})
    check([r.status_code for r in (r1, r2, r3)] == [200] * 3 and mark_rows() == first,
          "more ticks (autosave, filing, the per-part save): the mark as first written, never again", mark_rows())

    # Each way in writes it on its own: filing with ticks, the per-part save.
    drop_mark()
    filed(staff, "Mazda", "Testa", [{**BUMPER, "fittings": CLIPS}])
    by_filing = mark_rows()
    drop_mark()
    rid = filed(staff, "Mazda", "Testa", [BUMPER])
    check(not mark_rows(), "(a filing without ticks: still none)")
    r = staff.put(f"/reports/{rid}/fittings/0", json={"lines": CLIPS})
    check(len(by_filing) == 1 and r.status_code == 200 and len(mark_rows()) == 1,
          "filing with ticks writes it; so does a filed case's first tick (the per-part save)", (by_filing, mark_rows()))

    # Insert-or-ignore: two processes that both found it missing -- one row, no error.
    real = F.SessionLocal

    class Missed:
        def __init__(self) -> None:
            self._db = real()

        def get(self, *a, **k):
            return None  # read before another process wrote it

        def __getattr__(self, name):
            return getattr(self._db, name)

    log = Logged()
    logging.getLogger("app.parts.fittings").addHandler(log)
    before = mark_rows()
    F.SessionLocal = Missed
    try:
        F.mark_used()
    finally:
        F.SessionLocal = real
    check(mark_rows() == before and not log.lines, "a race (both found it missing): insert-or-ignore, one row, no error",
          (mark_rows(), log.lines))

    # A failure to write it never fails the save: logged, the next save tries again.
    drop_mark()

    class Busy:
        def __init__(self) -> None:
            self._db = real()

        def execute(self, *a, **k):
            from sqlalchemy.exc import OperationalError

            raise OperationalError("insert", {}, Exception("database is locked"))

        def __getattr__(self, name):
            return getattr(self._db, name)

    rid, data = T.new_draft(staff, make="Mazda", model="Testa", items=[BUMPER])
    data["damage_summary"][0]["fittings"] = CLIPS
    F.SessionLocal = Busy
    try:
        r = staff.put(f"/intake/{rid}/data", json={"data": data})
        db = SessionLocal()
        try:
            from app.reports.models import Report

            stored = (db.get(Report, rid).data or {}).get("damage_summary") or []
        finally:
            db.close()
    finally:
        F.SessionLocal = real
        logging.getLogger("app.parts.fittings").removeHandler(log)
    check(r.status_code == 200 and stored and stored[0].get("fittings") and not mark_rows()
          and any(F.USED_MARK in line for line in log.lines),
          "the mark can't be written (database busy): the save still goes through, the error is logged",
          (r.status_code, mark_rows(), log.lines))
    r = staff.put(f"/intake/{rid}/data", json={"data": data})
    check(r.status_code == 200 and len(mark_rows()) == 1, "... and the next save with a tick writes it", mark_rows())


# ============================================================ R1, R2 (the re-review)


def add_lamp_book() -> None:
    """A made-up Kiaro Vela book, 2 past cases: both tail lamps and one
    clips line no case gave a side (held once per family)."""
    from app.parts.history import family_of, normalise_item
    from app.reports.db import SessionLocal
    from app.reports.models import PastAnnexLine

    db = SessionLocal()
    try:
        if db.query(PastAnnexLine).filter(PastAnnexLine.make == "Kiaro").first() is not None:
            return  # added already
        for ref in ("CL 97101", "CL 97102"):
            for item, cond, qty, sec in (("Tail lamp LH", "Cracked", 1, "list"), ("Tail lamp RH", "Cracked", 1, "list"),
                                         ("Taillamp clips", "Necessary", 4, "nett")):
                db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make="Kiaro", model="Vela",
                                     make_model_raw="Kiaro Vela", item=item, item_key=normalise_item(item),
                                     family=family_of(item), condition=cond, qty=qty, section=sec,
                                     workshop_est=30.0 * qty, adjusted_cost=30.0 * qty, origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


def section_r1(clients: dict) -> None:
    print(chr(10) + "R1. an unticked family line (no side) stays off under the other side too")
    admin = clients["admin"]
    add_lamp_book()
    lamps = [{"part": side + " Tail Lamp", "condition": "Cracked", "condition_tokens": ["Cracked"], "human_verified": True}
             for side in ("Left", "Right")]
    rid = filed(admin, "Kiaro", "Vela", lamps)
    rows = T.annex(admin, rid)
    holders = [r["source_part"] for r in rows if r["part_name"] == "Taillamp clips"]
    check(len(holders) == 1, "(filed: the family's clips once, under one lamp)", holders)
    holder = holders[0] if holders else "Left Tail Lamp"
    other = "Right Tail Lamp" if holder == "Left Tail Lamp" else "Left Tail Lamp"
    at, other_at = (0, 1) if holder == "Left Tail Lamp" else (1, 0)
    r = admin.put(f"/reports/{rid}/fittings/{at}", json={"lines": sent_lines(rows, holder, leave_out=("Taillamp clips",))})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    check(r.status_code == 200 and T.count_of(rows, "Taillamp clips") == 0,
          "unticked under one lamp: gone, and not moved under the other lamp (same answer)",
          [(x["part_name"], x.get("source_part")) for x in rows])
    admin.patch(f"/reports/{rid}/damage-items/{other_at}", json={"remarks": "Replace"})
    admin.post(f"/reports/{rid}/annex-a/prefill")
    rows = T.annex(admin, rid)
    check(T.count_of(rows, "Taillamp clips") == 0, "... nor after a damage edit on the other lamp and Prefill",
          [(x["part_name"], x.get("source_part")) for x in rows])
    r = admin.put(f"/reports/{rid}/fittings/{other_at}",
                  json={"lines": sent_lines(rows, other) + [{"name": "Taillamp clips", "qty": 4}]})
    admin.patch(f"/reports/{rid}/damage-items/{at}", json={"remarks": "Replace"})
    rows = T.annex(admin, rid)
    clips = [x.get("source_part") for x in rows if x["part_name"] == "Taillamp clips"]
    check(r.status_code == 200 and clips == [other],
          "ticked again under the other lamp: there, once, and it stays through a re-sync", clips)


def section_n2(clients: dict) -> None:
    print(chr(10) + "N2. a kit line unticked, then ticked again: the kit's line comes back, priced from the book")
    add_lamp_book()
    lamp = [{"part": "Left Tail Lamp", "condition": "Cracked", "condition_tokens": ["Cracked"], "human_verified": True}]

    def clips(rows):
        return [(x.get("source_part"), x.get("workshop_est")) for x in rows if x["part_name"] == "Taillamp clips"]

    for who, client in (("admin (the price book)", clients["admin"]), ("staff without the price book", clients["staff"])):
        rid = filed(client, "Kiaro", "Vela", lamp)
        rows = T.annex(client, rid)
        if "staff" in who:
            # No kit line for them (D3: the book's wordings aren't put on their
            # case): they tick it themselves first -- the re-tick then has no
            # kit line to bring back, and must still give exactly one line.
            check(not clips(rows), "(staff without the book: no kit clips put on their case)", clips(rows))
            r = client.put(f"/reports/{rid}/fittings/0", json={"lines": sent_lines(rows, "Left Tail Lamp")
                                                               + [{"name": "Taillamp clips", "qty": 4}]})
            rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
        before = clips(rows)
        kit = next((x for x in rows if x["part_name"] == "Taillamp clips"), {})
        r = client.put(f"/reports/{rid}/fittings/0",
                       json={"lines": sent_lines(rows, "Left Tail Lamp", leave_out=("Taillamp clips",))})
        rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
        gone = r.status_code == 200 and not clips(rows)
        again = sent_lines(rows, "Left Tail Lamp") + [{"name": "Taillamp clips", "qty": kit.get("qty") or 4,
                                                        "condition": "Necessary", "nett": bool(kit.get("is_net_item"))}]
        r = client.put(f"/reports/{rid}/fittings/0", json={"lines": again})
        rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
        answer = clips(rows)
        client.patch(f"/reports/{rid}/damage-items/0", json={"remarks": "Replace"})
        data = client.get(f"/reports/{rid}").json()["data"]
        check(gone and r.status_code == 200 and len(before) == 1 and answer == before
              and clips(data["annex_a"]["items"]) == before and not data.get("dismissed_lines"),
              f"{who}: unticked, then ticked again -- one line, under the lamp, as it was"
              + (" (the kit's, priced from the book)" if "admin" in who else " (their own: no kit line to bring back)"),
              (before, answer, clips(data["annex_a"]["items"]), data.get("dismissed_lines")))
        if "admin" in who:
            check(before and before[0][1] and before[0][1] > 0, "(the book priced the kit's clips at filing)", before)


def section_r2(clients: dict) -> None:
    print(chr(10) + "R2. a line under an older name of the part is never removed unseen")
    staff = clients["staff"]
    rid = filed(staff, "Mazda", "Testa", [{"part": "Tail Gate", "condition": "Dented", "condition_tokens": ["Dented"],
                                           "human_verified": True, "fittings": [{"name": "Tail gate clips", "qty": 6}]}])
    r = staff.patch(f"/reports/{rid}/damage-items/0", json={"part": "Boot Lid"})
    rows = T.annex(staff, rid)
    shown = sent_lines(rows, "Boot Lid")
    check(r.status_code == 200 and not shown and T.count_of(rows, "Tail gate clips") == 1,
          "(renamed Tail Gate -> Boot Lid: the clips stay under the old name; the Boot Lid checklist shows none)",
          [(x["part_name"], x.get("source_part")) for x in rows])
    r = staff.put(f"/reports/{rid}/fittings/0", json={"lines": shown + [{"name": "Boot lid hinge clip", "qty": 2}]})
    body = r.json() if r.status_code == 200 else {}
    rows = body.get("annex_a", {}).get("items", [])
    data = staff.get(f"/reports/{rid}").json()["data"]
    check(r.status_code == 200 and body.get("removed") == 0 and T.count_of(rows, "Tail gate clips") == 1
          and not data.get("dismissed_lines"),
          "a tick under the new name: the unseen clips line is neither removed nor recorded as unticked",
          (body.get("removed"), [(x["part_name"], x.get("source_part")) for x in rows], data.get("dismissed_lines")))
    r = staff.put(f"/reports/{rid}/fittings/0",
                  json={"lines": sent_lines(rows, "Boot Lid") + [{"name": "Tail gate clips", "qty": 6}]})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    clips = [x.get("source_part") for x in rows if x["part_name"] == "Tail gate clips"]
    check(r.status_code == 200 and clips == ["Boot Lid"],
          "its wording ticked under Boot Lid: the same line (no second one), now shown under Boot Lid", clips)
    r = staff.put(f"/reports/{rid}/fittings/0", json={"lines": sent_lines(rows, "Boot Lid", leave_out=("Tail gate clips",))})
    rows = r.json()["annex_a"]["items"] if r.status_code == 200 else []
    check(r.status_code == 200 and r.json()["removed"] == 1 and T.count_of(rows, "Tail gate clips") == 0,
          "... and, shown now, unticking it removes it", [(x["part_name"], x.get("source_part")) for x in rows])


# ============================================================ L1


def section_l1(clients: dict) -> None:
    from app.parts import fittings as F
    from app.reports.db import SessionLocal
    from app.reports.models import AuditEntry

    print(chr(10) + "L1. ticks filing can't place are never lost unseen")
    staff = clients["staff"]
    real = F.add_pick_lines

    def broken(data, taken):
        raise RuntimeError("made-up failure")

    F.add_pick_lines = broken
    try:
        rid = filed(staff, "Honda", "Zentra", [{**BUMPER, "fittings": [{"name": "Rear bumper clips", "qty": 8},
                                                                       {"name": "Rear bumper side retainer"}]}])
    finally:
        F.add_pick_lines = real
    data = staff.get(f"/reports/{rid}").json()["data"]
    check(data.get("fittings_not_added") == [{"part": "Rear Bumper", "name": "Rear bumper clips", "qty": 8.0},
                                             {"part": "Rear Bumper", "name": "Rear bumper side retainer", "qty": 1.0}]
          and mains(data["annex_a"]["items"]),
          "filed anyway; the ticks wait on the case for Annex A (names and qty), the bumper's line there",
          data.get("fittings_not_added"))
    db = SessionLocal()
    try:
        entry = db.query(AuditEntry).filter(AuditEntry.report_id == rid, AuditEntry.action == "fittings_not_added").one_or_none()
    finally:
        db.close()
    check(entry is not None and entry.detail.startswith("2 ticked"), "the case record says so (a count, no names)",
          entry.detail if entry else None)
    items = data["annex_a"]["items"]
    r = staff.put(f"/reports/{rid}/annex-a", json={"items": items, "base": items})
    data = staff.get(f"/reports/{rid}").json()["data"]
    check(r.status_code == 200 and "fittings_not_added" not in data, "the next Annex A save clears it (the page showed it)",
          (r.status_code, r.text[:200]))


# ============================================================ L2


def section_l2(clients: dict) -> None:
    import json

    from app.ai.extraction import _parse_draft

    print(chr(10) + "L2. an AI reply never brings ticks")
    reply = json.dumps({"description": "Made-up test reply.", "damage_summary": [
        {"part": "Rear Bumper", "condition_tokens": ["Torn"], "fittings": [{"name": "Injected clip", "qty": 5}]}]})
    draft = _parse_draft(reply)
    item = draft.damage_summary[0]
    check(item.fittings == [] and "fittings" not in item.model_dump(),
          "the one parse every reading goes through drops a fittings list from the reply",
          [p.model_dump() for p in item.fittings])


# ============================================================ L3


def section_l3(clients: dict) -> None:
    print(chr(10) + "L3. PUT /reports/{id} never stores ticks on a filed case's items")
    staff = clients["staff"]
    rid = filed(staff, "Honda", "Zentra", [BUMPER])
    damage = staff.get(f"/reports/{rid}").json()["data"]["damage_summary"]
    sent = [{**damage[0], "fittings": [{"name": "Clip Mr Lim 12345", "qty": 2}]}]
    r = staff.put(f"/reports/{rid}", json={"draft": {"category": ["Other"], "description": "Made-up edit.",
                                                     "damage_summary": sent}})
    stored = staff.get(f"/reports/{rid}").json()["data"]["damage_summary"]
    check(r.status_code == 200 and not any("fittings" in it for it in stored) and stored[0]["part"] == "Rear Bumper",
          "sent with a draft's items: dropped, the rest saved", (r.status_code, r.text[:400]))


# ============================================================ L7


def section_l7(clients: dict) -> None:
    print(chr(10) + "L7. the scrub knows the plate and names typed in the same save")
    staff = clients["staff"]
    rid, data = T.new_draft(staff)
    data["vehicle_info"] = {**data["vehicle_info"], "plate_number": "QQ77", "driver_name": "Zainal Abidin"}
    data["damage_summary"] = [{**BUMPER, "fittings": [{"name": "Clip QQ77"}, {"name": "Zainal clip"},
                                                      {"name": "Rear bumper clips", "qty": 8}]}]
    r = staff.put(f"/intake/{rid}/data", json={"data": data})
    kept = (staff.get(f"/intake/{rid}").json()["data"]["damage_summary"][0].get("fittings") or [])
    check(r.status_code == 200 and T.names(kept) == ["Rear bumper clips"],
          "autosave with a new plate (2 digits) and driver: ticks naming them dropped at once", T.names(kept))
    rid, data = T.new_draft(staff)
    data["vehicle_info"] = {**data["vehicle_info"], "plate_number": "QQ78"}
    data["damage_summary"] = [{**BUMPER, "fittings": [{"name": "Clip QQ78"}, {"name": "Rear bumper clips", "qty": 8}]}]
    r = staff.post(f"/intake/{rid}/finalize", json={"data": data})
    rows = T.annex(staff, rid)
    check(r.status_code == 200 and T.count_of(rows, "Clip QQ78") == 0 and T.count_of(rows, "Rear bumper clips") == 1,
          "a plate only in the finalize body: its tick never reaches Annex A", [x["part_name"] for x in rows])


# ============================================================ L9


def section_l9(clients: dict) -> None:
    from app.parts import fittings as F

    print(chr(10) + "L9. the two paste oddities")
    out = F.check_paste("Rear bumper clips x 2.555" + chr(10) + "x" + chr(10) + "Tail lamp clips x 2.25"
                        + chr(10) + "O2 sensor clip", [], set())
    refused = {r["line"]: r["reason"] for r in out["refused"]}
    check(sorted(refused) == [1, 2] and "2 decimals" in refused[1] and "digits" not in refused[1]
          and "2 letters" in refused[2],
          "a qty with 3 decimals is a qty problem (not \"3 or more digits\"); a lone \"x\" is no part", refused)
    check([(x["name"], x["qty"]) for x in out["lines"]] == [("Tail lamp clips", 2.25), ("O2 sensor clip", 1.0)],
          "2 decimals and a short word with a digit still taken", out["lines"])


# ============================================================ L10


def section_l10(clients: dict) -> None:
    print(chr(10) + "L10. a save leaves the lines nobody touched alone")
    admin = clients["admin"]
    rid = filed(admin, "Honda", "Zentra", [BUMPER])
    rows = T.annex(admin, rid)
    kit = {r["part_name"]: r for r in rows if r.get("source_part") == "Rear Bumper" and prefill.is_fitting_row(r)}
    r = admin.put(f"/reports/{rid}/fittings/0",
                  json={"lines": [*sent_lines(rows), {"name": "Rear bumper upper retainer", "qty": 2}]})
    body = r.json() if r.status_code == 200 else {}
    after = {x["part_name"]: x for x in body.get("annex_a", {}).get("items", [])}
    untouched = all(after.get(n, {}).get("kind") == k.get("kind") and after.get(n, {}).get("origin") == k.get("origin")
                    for n, k in kit.items())
    check(r.status_code == 200 and body.get("added") == 1 and body.get("changed") == 0 and untouched and len(kit) >= 2,
          "one tick added: the kit's lines sent back as they were keep their kind and origin, nothing counted changed",
          (body.get("added"), body.get("changed"),
           [(n, after.get(n, {}).get("kind"), after.get(n, {}).get("origin")) for n in kit]))
    lines = [dict(x, condition="Serviceable") if x["name"] == "Rear bumper clips" else x for x in sent_lines(T.annex(admin, rid))]
    r = admin.put(f"/reports/{rid}/fittings/0", json={"lines": lines})
    clips = next((x for x in r.json()["annex_a"]["items"] if x["part_name"] == "Rear bumper clips"), {})
    check(r.status_code == 200 and r.json()["changed"] == 1 and clips.get("condition") == "Serviceable"
          and clips.get("kind") == "fitting",
          "a value the person changed: that line alone, marked theirs", (r.json().get("changed"), clips.get("kind")))


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    clients = {k: TestClient(app) for k in ("admin", "staff", "plain")}
    with clients["admin"], clients["staff"], clients["plain"]:
        sign_in(clients["admin"], role="admin", name="Ada Admin")
        sign_in(clients["staff"], role="user", name="Pat Plain", may_sign_off=True)
        sign_in(clients["plain"], role="user", name="Olive Owner")
        # The test accounts' emails (auth_helpers.sign_in): role and digits only.
        # A random id's letters became the username's "name words" and once
        # refused a component called "... Cafe" (test_add_component, CI).
        import re

        from app.reports.db import SessionLocal
        from app.reports.models import User

        db = SessionLocal()
        try:
            emails = [u.email for u in db.query(User).all()]
        finally:
            db.close()
        check(emails and all(re.fullmatch(r"(admin|user)-[0-9]{6}@example[.]com", e) for e in emails)
              and len(set(emails)) == len(emails),
              "test sign-ins: unique emails with no random letters (no flaky name words)", emails)
        for name, fn in (("H1", section_h1), ("M1", section_m1), ("M2", section_m2), ("M3", section_m3), ("L1", section_l1), ("L2", section_l2), ("L3", section_l3), ("L7", section_l7), ("L9", section_l9), ("L10", section_l10), ("M4 mark", section_mark), ("R1", section_r1), ("R2", section_r2), ("N2", section_n2)):
            with T._section(name):
                fn(clients)
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
