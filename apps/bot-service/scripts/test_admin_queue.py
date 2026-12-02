"""Step 3C, the admin queue of new components and the library's versions
(plans/2026-11-23-report-and-parts/L-library-cycle.md B.6, D.3;
app/parts/component_queue.py, app/api/component_queue.py) -- offline:
TestClient, a scratch database and storage, no AI call. (That an approved
component changes no AI request is scripts/test_add_component.py's section
4, against master's golden.)

  1. the queue: pending components with their uses (cases, people, makes),
     grouped by wording; admins only;
  2. approve: in everyone's search (GET /library "learned"), usable on
     anyone's case, prints its wording there; a duplicate is refused;
  3. edit: name and wording checked as on Add, kept for rollback on the row
     (text_history) -- no text in queue_decisions or the history;
  4. merge: an other name of the target; the open case's read says so
     (merged_into) and "Use X" / "Keep mine" work; a signed-off case is
     byte for byte unchanged;
  5. reject / retire: offered no more, kept where it is; signed-off cases
     unchanged; a rejected one goes with its case;
  6. other names: added and removed, in everyone's search, a new component
     can't take one;
  7. rollback: the search set (approved components, active other names) is
     exactly version N's again, by new decisions -- nothing deleted -- and
     rolling forward again works;
  8. every decision is a queue_decisions row (the next version) and a
     history entry; refusals change nothing.

    python scripts/test_admin_queue.py

Makes, plates and names are made up.
"""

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

import test_annexes  # noqa: E402  (the scratch storage and database, the render stand-ins)
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.parts import component_queue as Q  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import AuditEntry, Component, ComponentAlias, QueueDecision, Report  # noqa: E402

PASSED = [0]
FAILURES: list[str] = []
OTHER = "Other / Not Listed"


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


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


def search_set():
    db = SessionLocal()
    try:
        return Q.search_set(db)
    finally:
        db.close()


def statuses():
    return {c.key: (c.status, c.name, c.firm_wording) for c in rows(Component)}


def new_case(client, plate: str) -> str:
    r = client.post(
        "/reports",
        json={
            "draft": {
                "category": ["Vehicle Collision or Damage"],
                "description": "Rear-ended at a junction",
                "vehicle_info": {"plate_number": plate, "make": "Honda", "model": "Vezel"},
                "damage_summary": [{"part": "Rear Bumper", "damage_type": "Deformation", "condition": "Deformed"}],
            }
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def add(client, rid: str, name: str, **extra) -> dict:
    body = {
        "name": name,
        "kind": "part",
        "side_rule": "sided",
        "side": "left",
        "zone": "tailgate",
        "parent_key": "boot-lid",
        **extra,
    }
    r = client.post(f"/reports/{rid}/components", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def put_on(client, rid: str, pick: dict) -> dict:
    r = client.post(f"/reports/{rid}/damage-items", json={**pick, "condition": "Cracked"})
    assert r.status_code == 200, r.text
    return r.json()


def data_of(rid: str) -> dict:
    db = SessionLocal()
    try:
        return json.loads(json.dumps(db.get(Report, rid).data))
    finally:
        db.close()


def main_section() -> None:
    owner, other, admin, plain = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    with owner, other, admin, plain:
        sign_in(owner, role="user", name="Olive Owner")
        sign_in(other, role="user", name="Oscar Other")
        admin_id = sign_in(admin, role="admin", name="Ada Admin")
        sign_in(plain, role="user", name="Pat Plain", sees_all_cases=True)

        print("\n1. the queue")
        a = new_case(owner, "SZZ1001Z")
        b = new_case(owner, "SZZ1002Z")
        s = new_case(owner, "SZZ1003Z")
        p1 = add(owner, a, "Boot lid spoiler end cap")
        p2 = add(owner, a, "Rear diffuser fin", zone="rear_bumper", parent_key="rear-bumper")
        p3 = add(owner, a, "Tail gate badge plate", side_rule="none", side=None)
        p4 = add(owner, b, "Rear wiper arm cap", side_rule="none", side=None)
        k1, k2, k3, k4 = (p["component"]["key"] for p in (p1, p2, p3, p4))
        put_on(owner, a, p1["pick"])
        put_on(owner, a, p2["pick"])
        put_on(owner, b, p2["pick"])  # the maker's own pending one, from their search
        put_on(owner, b, p4["pick"])
        for p in (p1, p2, p4):
            put_on(owner, s, p["pick"])
        test_annexes.set_signed_off(s, True)
        signed = data_of(s)

        r = plain.get("/admin/components")
        check(r.status_code == 403, "a non-admin (even see-all staff) can't open the queue", r.status_code)
        r = owner.post(f"/admin/components/{k1}/approve")
        check(r.status_code == 403, "... nor decide", r.status_code)
        q = admin.get("/admin/components").json()
        by = {c["key"]: c for c in q["pending"]}
        check(set(by) == {k1, k2, k3, k4}, "the queue lists the four pending components", sorted(by))
        check(
            by[k2]["uses"] == 3
            and by[k2]["people"] == 1
            and by[k2]["makes"] == ["Honda"]
            and {c["id"] for c in by[k2]["cases"]} == {a, b, s}
            and any(c["signed_off"] for c in by[k2]["cases"]),
            "each with its uses: the cases (signed off or not), people, makes",
            by[k2],
        )
        check(
            by[k1]["maker"] == "Olive Owner" and not by[k1]["maker_staff"],
            "the maker, flagged when not staff (a self-signup)",
        )
        check(
            q["version"] >= 4 and all(d["action"] == "added" for d in q["decisions"]),
            "the versions so far: the four adds",
            q["version"],
        )

        print("\n2. approve")
        v0 = q["version"]
        snap_v0 = search_set()
        r = admin.post(f"/admin/components/{k1}/approve")
        check(
            r.status_code == 200 and r.json()["decided"] == v0 + 1, "approved: the next library version", r.text[:200]
        )
        lib = other.get("/library").json()
        check(
            any(c["key"] == k1 and "created_case_id" not in c for c in lib.get("learned", [])),
            "in everyone's search (GET /library learned), without the case it was made on",
        )
        x = new_case(other, "SZZ1004Z")
        res = put_on(other, x, {"part": OTHER, "other_part_name": "Boot Lid Spoiler End Cap RH", "component_key": k1})
        check(
            res["damage_summary"][-1].get("component_key") == k1
            and any(
                line.get("component_key") == k1 and line["part_name"] == "Tail gate spoiler end cap RH"
                for line in res["annex_a"]["items"]
            ),
            "anyone may use it now, and it prints its own wording on their case",
        )
        check(admin.post(f"/admin/components/{k1}/approve").status_code == 409, "approving twice: 409")
        d5 = add(owner, b, "Rear spoiler fin")
        d6 = add(owner, a, "Rear spoiler fin", side_rule="none", side=None)
        admin.post(f"/admin/components/{d5['component']['key']}/approve")
        r = admin.post(f"/admin/components/{d6['component']['key']}/approve")
        check(
            r.status_code == 409 and r.json().get("code") == "component_exists",
            "a second one of the same name: 409, merge it instead",
            r.text[:200],
        )
        r = owner.post(f"/reports/{b}/components", json={"name": "Rear spoiler fin", "kind": "part"})
        check(
            r.status_code == 409 and r.json().get("code") == "component_exists",
            "and a new component can't take an approved one's name (use it)",
            r.text[:200],
        )

        print("\n3. edit")
        r = admin.post(
            f"/admin/components/{k1}/edit",
            json={"name": "Boot lid spoiler end cover", "prints_as": "Boot lid spoiler end cover"},
        )
        row = rows(Component, key=k1)[0]
        check(
            r.status_code == 200
            and row.name == "Boot Lid Spoiler End Cover"
            and row.firm_wording == "Boot lid spoiler end cover"
            and row.firm_wording_hatch == "Tail gate spoiler end cover"
            and len(row.text_history or []) == 2,
            "name and wording changed; the old texts kept on the row",
            r.text[:200],
        )
        r = admin.post(f"/admin/components/{k1}/edit", json={"name": "Spoiler SZZ1001Z"})
        check(
            r.status_code == 400 and r.json().get("code") == "bad_name",
            "an edit is checked as a new name is",
            r.text[:200],
        )
        check(data_of(s) == signed, "a signed-off case is byte for byte unchanged")

        print("\n4. merge")
        r = admin.post(f"/admin/components/{k2}/merge", json={"into": "rear-bumper"})
        alias = rows(ComponentAlias, source_key=k2)
        check(
            r.status_code == 200
            and rows(Component, key=k2)[0].status == "merged"
            and alias
            and alias[0].active
            and alias[0].target_key == "rear-bumper"
            and alias[0].text == "Rear Diffuser Fin",
            "merged: its name an other name of Rear Bumper",
            r.text[:200],
        )
        lib = other.get("/library").json()
        check(
            {"text": "Rear Diffuser Fin", "target_key": "rear-bumper", "kind": "merged"} in lib.get("aliases", []),
            "the other name is in everyone's search",
        )
        read = owner.get(f"/reports/{b}").json()
        target = read.get("components", {}).get(k2, {}).get("merged_into") or {}
        check(
            target.get("key") == "rear-bumper" and target.get("names", {}).get("plain") == "Rear Bumper",
            "an open case's read says what it was merged into (the note: Use X / Keep mine)",
            target,
        )
        items = read["data"]["damage_summary"]
        i2 = next(i for i, it in enumerate(items) if it.get("component_key") == k2)
        r = owner.patch(f"/reports/{b}/damage-items/{i2}", json={"component_kept": True})
        check(
            r.status_code == 200
            and r.json()["damage_summary"][i2].get("component_kept") is True
            and r.json()["damage_summary"][i2].get("component_key") == k2,
            "Keep mine: the key stays, the note goes",
        )
        a_items = data_of(a)["damage_summary"]
        ia = next(i for i, it in enumerate(a_items) if it.get("component_key") == k2)
        r = owner.patch(f"/reports/{a}/damage-items/{ia}", json={"part": "Rear Bumper"})
        check(
            r.status_code == 200
            and "component_key" not in r.json()["damage_summary"][ia]
            and r.json()["damage_summary"][ia]["part"] == "Rear Bumper",
            "Use X: the row is Rear Bumper",
        )
        check(data_of(s) == signed, "the signed-off case is still byte for byte unchanged")
        r = admin.post(f"/admin/components/{k3}/merge", json={"into": k3})
        check(r.status_code == 400 and r.json().get("code") == "bad_target", "not into itself")

        print("\n5. reject, retire")
        r = admin.post(f"/admin/components/{k3}/reject")
        check(r.status_code == 200 and rows(Component, key=k3)[0].status == "rejected", "rejected")
        check(
            not any(c["key"] == k3 for c in owner.get("/library").json().get("pending", [])),
            "not offered any more, not even to its maker",
        )
        r = owner.post(
            f"/reports/{b}/damage-items",
            json={"part": OTHER, "other_part_name": "Tail Gate Badge Plate", "component_key": k3},
        )
        check("component_key" not in r.json()["damage_summary"][-1], "a rejected one can't be put on another case")
        r = admin.post(f"/admin/components/{k4}/approve")
        r = admin.post(f"/admin/components/{k4}/retire")
        check(
            r.status_code == 200
            and rows(Component, key=k4)[0].status == "retired"
            and not any(c["key"] == k4 for c in other.get("/library").json()["learned"]),
            "an approved one retired: offered no more",
        )
        check(any(it.get("component_key") == k4 for it in data_of(b)["damage_summary"]), "the open case keeps it")
        check(data_of(s) == signed, "the signed-off case's printed text is unchanged after reject and retire")
        check(admin.post(f"/admin/components/{k3}/retire").status_code == 409, "only an approved one retires")

        print("\n6. other names")
        r = admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Engine hood lid"})
        aid = next((x["id"] for x in r.json().get("aliases", []) if x["text"] == "Engine hood lid"), None)
        check(
            r.status_code == 200
            and aid
            and any(x["text"] == "Engine hood lid" for x in other.get("/library").json()["aliases"]),
            "an other name for a core part: in everyone's search",
            r.text[:200],
        )
        r = owner.post(f"/reports/{b}/components", json={"name": "Engine hood lid", "kind": "part"})
        check(
            r.status_code == 409 and r.json().get("code") == "component_exists",
            "a new component can't take it: the library has it",
        )
        r = admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Hood"})
        check(r.status_code == 409, "an other name the library already has: 409")
        r = admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Mr Lim hood"})
        check(r.status_code == 400 and r.json().get("code") == "bad_name", "checked as a name is")
        r = admin.post("/admin/components/aliases", json={"target_key": k3, "text": "Badge plate"})
        check(r.status_code == 400 and r.json().get("code") == "bad_target", "only for a core or an approved part")
        r = admin.delete(f"/admin/components/aliases/{aid}")
        check(r.status_code == 200 and not rows(ComponentAlias, id=aid)[0].active, "removed: inactive, not deleted")

        print("\n7. rollback")
        before_counts = (len(rows(Component)), len(rows(ComponentAlias)), len(rows(QueueDecision)))
        latest = admin.get("/admin/components").json()["version"]
        snap_latest, states_latest = search_set(), statuses()
        r = admin.post("/admin/components/rollback", json={"version": v0})
        check(
            r.status_code == 200 and r.json()["decided"]["changed"] >= 4,
            "rolled back to the version before the first approval",
            r.text[:300],
        )
        check(search_set() == snap_v0, "the search set is exactly that version's again", [search_set(), snap_v0])
        st = statuses()
        check(
            st[k1][0] == "pending"
            and st[k1][1] == "Boot Lid Spoiler End Cap"
            and st[k2][0] == "pending"
            and st[k3][0] == "pending"
            and st[k4][0] == "pending",
            "every component as it was then (texts too)",
            st,
        )
        check(not any(x.active for x in rows(ComponentAlias)), "the other names made since: inactive")
        after_counts = (len(rows(Component)), len(rows(ComponentAlias)), len(rows(QueueDecision)))
        check(
            after_counts[:2] == before_counts[:2] and after_counts[2] > before_counts[2],
            "nothing deleted: only new decisions",
            [before_counts, after_counts],
        )
        r = admin.post("/admin/components/rollback", json={"version": latest})
        check(
            r.status_code == 200 and search_set() == snap_latest and statuses() == states_latest,
            "rolling forward to the version before the rollback puts it all back",
            [search_set(), snap_latest],
        )
        check(data_of(s) == signed, "and the signed-off case never changed")
        check(
            admin.post("/admin/components/rollback", json={"version": 10_000}).status_code == 400,
            "a version that isn't behind the latest: 400",
        )

        print("\n8. the log")
        decisions = rows(QueueDecision)
        admin_actions = [d for d in decisions if d.action not in ("added", "moved")]
        audits = [e for e in rows(AuditEntry) if e.action.startswith("component_") and e.action != "component_added"]
        check(
            len(audits) == len(admin_actions) and all(e.user_id == admin_id for e in audits),
            "every admin decision has its history entry, by its admin",
            [len(audits), len(admin_actions)],
        )
        texts = ("spoiler", "diffuser", "badge", "wiper", "hood")
        blob = json.dumps([d.detail for d in decisions]).lower() + json.dumps([e.detail for e in audits]).lower()
        check(not any(t in blob for t in texts), "no name or wording in queue_decisions or the history")
        versions = [d.version for d in decisions]
        check(versions == sorted(set(versions)), "one version per decision, never given twice")

        print("\n9. a rejected component goes with its case")
        c = new_case(owner, "SZZ1005Z")
        p9 = add(owner, c, "Tail gate lamp shroud", side_rule="none", side=None)
        k9 = p9["component"]["key"]
        put_on(owner, c, p9["pick"])
        admin.post(f"/admin/components/{k9}/reject")
        r = admin.delete(f"/reports/{c}")
        check(
            r.status_code == 200 and not rows(Component, key=k9) and not rows(QueueDecision, component_key=k9),
            "deleted with it, its decisions too",
            r.text[:200],
        )
        r = admin.post(f"/admin/components/{k9}/approve")
        check(r.status_code == 404, "and gone from the queue")


def main() -> int:
    try:
        main_section()
    except Exception as exc:
        FAILURES.append(f"crashed: {exc}")
        traceback.print_exc()
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for label in FAILURES:
        print(f"  FAIL {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
