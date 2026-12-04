"""Step 4A's fresh-eyes review (plans/2026-11-23-report-and-parts/
review-4a.md): each finding's fix, proved on the case as the reviewer's
probes drove it -- offline: TestClient, a scratch database and storage, no
AI call. Each check here failed on the code the review read (c7a4069).

  H1  a fitting under a part (ticked, or 3B's "Add new component" line,
      also as 3B wrote it before 4A: no kind) never stands for the part's
      own Annex A line: the main line is there after filing, a damage edit,
      Prefill and a tick on the filed case -- for staff without the price
      book, a plain owner, a make with no history, and a named Other.

    python scripts/test_fittings_4a_review.py

Makes, models, plates and names are made up.
"""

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


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    clients = {k: TestClient(app) for k in ("admin", "staff", "plain")}
    with clients["admin"], clients["staff"], clients["plain"]:
        sign_in(clients["admin"], role="admin", name="Ada Admin")
        sign_in(clients["staff"], role="user", name="Pat Plain", may_sign_off=True)
        sign_in(clients["plain"], role="user", name="Olive Owner")
        for name, fn in (("H1", section_h1),):
            with T._section(name):
                fn(clients)
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
