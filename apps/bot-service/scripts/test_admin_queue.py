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


def new_case(client, plate: str, driver: str | None = None) -> str:
    r = client.post(
        "/reports",
        json={
            "draft": {
                "category": ["Vehicle Collision or Damage"],
                "description": "Rear-ended at a junction",
                "vehicle_info": {"plate_number": plate, "make": "Honda", "model": "Vezel", "driver_name": driver},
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
    from app.parts import components as C

    C.DAILY_LIMIT = 1000  # this test adds many components in one day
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
            r.status_code == 200
            and not rows(Component, key=k9)
            and not any(d.report_id == c for d in rows(QueueDecision, component_key=k9)),
            "deleted with it; its decisions stay (no text), naming no deleted case",
            r.text[:200],
        )
        r = admin.post(f"/admin/components/{k9}/approve")
        check(r.status_code == 404, "and gone from the queue")

        def version() -> int:
            return admin.get("/admin/components").json()["version"]

        def roll(to: int):
            return admin.post("/admin/components/rollback", json={"version": to, "expected_latest": version()})

        def line_of(rid: str, key: str):
            return next((ln for ln in data_of(rid)["annex_a"]["items"] if ln.get("component_key") == key), None)

        def item_of(rid: str, key: str):
            items = data_of(rid)["damage_summary"]
            return next(((i, it) for i, it in enumerate(items) if it.get("component_key") == key), (None, None))

        print("\n10. an admin's rename or new wording never unlinks an open case (review-3c H1, M2)")
        e = new_case(owner, "SZZ2001Z")
        ke = add(owner, e, "Spoiler end cap")["component"]["key"]
        admin.post(f"/admin/components/{ke}/approve")
        x10 = new_case(other, "SZZ2002Z")
        s10 = new_case(other, "SZZ2003Z")
        pick = {"part": OTHER, "other_part_name": "Spoiler End Cap LH", "component_key": ke}
        put_on(other, x10, pick)
        put_on(other, s10, pick)
        test_annexes.set_signed_off(s10, True)
        signed10 = data_of(s10)
        idx, it = item_of(x10, ke)
        check(it and it.get("component_rev") == 0, "the row keeps the revision it was picked with (0)", it)
        v_before_rename = version()
        admin.post(f"/admin/components/{ke}/edit", json={"name": "Spoiler end cover", "prints_as": "Spoiler end cover"})
        r = other.patch(f"/reports/{x10}/damage-items/{idx}", json={"human_verified": True})
        it = r.json()["damage_summary"][idx]
        check(
            r.status_code == 200
            and it.get("component_key") == ke
            and it.get("component_rev") == 0
            and line_of(x10, ke)["part_name"] == "Spoiler end cap LH",
            "renamed: a later save keeps the link AND the line's wording (nothing changes by itself)",
            it,
        )
        comp = other.get(f"/reports/{x10}").json()["components"][ke]
        check(
            comp["rev"] == 1 and comp["texts"][0]["name"] == "Spoiler End Cap" and comp["name"] == "Spoiler End Cover",
            "the case read gives the revisions, for the note (renamed to ...)",
            comp,
        )
        r = other.patch(
            f"/reports/{x10}/damage-items/{idx}",
            json={"other_part_name": "Spoiler End Cover LH", "component_key": ke, "component_rev": 1},
        )
        check(
            r.status_code == 200
            and r.json()["damage_summary"][idx].get("component_rev") == 1
            and line_of(x10, ke)["part_name"] == "Spoiler end cover LH",
            "Use the new name: the row and its line take it",
            line_of(x10, ke),
        )
        admin.post(f"/admin/components/{ke}/edit", json={"prints_as": "Spoiler end cover moulding"})
        other.patch(f"/reports/{x10}/damage-items/0", json={"condition": "Cracked"})
        check(
            line_of(x10, ke)["part_name"] == "Spoiler end cover LH" and item_of(x10, ke)[1]["component_rev"] == 1,
            "a wording-only edit: another save doesn't change the line either (M2)",
            line_of(x10, ke),
        )
        r = other.patch(f"/reports/{x10}/damage-items/{idx}", json={"component_seen": 2})
        check(
            r.status_code == 200
            and r.json()["damage_summary"][idx].get("component_seen") == 2
            and r.json()["damage_summary"][idx].get("component_rev") == 1,
            "Keep mine: seen, the row unchanged",
        )
        d10 = owner.post("/intake").json()["id"]
        pd = add(owner, d10, "Rear wing stay")
        kd = pd["component"]["key"]
        draft = owner.get(f"/intake/{d10}").json()["data"]
        draft["damage_summary"] = [{**pd["pick"], "human_verified": True}]
        owner.put(f"/intake/{d10}/data", json={"data": draft})
        admin.post(f"/admin/components/{kd}/edit", json={"name": "Rear wing strut"})
        owner.put(f"/intake/{d10}/data", json={"data": draft})
        kept = owner.get(f"/intake/{d10}").json()["data"]["damage_summary"][0]
        admin.post(f"/admin/components/{kd}/approve")
        uses = next(c for c in admin.get("/admin/components").json()["approved"] if c["key"] == kd)["uses"]
        check(
            kept.get("component_key") == kd and uses == 1,
            "a pending part edited before approval: the maker's next autosave keeps it; it is approved with its use",
            [kept, uses],
        )
        r = roll(v_before_rename)
        check(
            r.status_code == 200 and rows(Component, key=ke)[0].name == "Spoiler End Cap", "rolled back to the old name"
        )
        r = other.patch(f"/reports/{x10}/damage-items/{idx}", json={"human_verified": False})
        check(
            r.json()["damage_summary"][idx].get("component_key") == ke,
            "a rollback to an old name keeps the link too (any name it ever had)",
        )
        check(data_of(s10) == signed10, "the signed-off case is byte for byte unchanged through all of it")

        print("\n11. a rollback never brings back a deleted case's names (review-3c M1)")
        f = new_case(owner, "SZZ2004Z")
        pf = add(owner, f, "Door edge guard strip", side_rule="none", side=None)
        kf = pf["component"]["key"]
        put_on(owner, f, pf["pick"])
        v_n, snap_n = version(), search_set()
        admin.post(f"/admin/components/{kf}/merge", json={"into": "rear-bumper"})
        v_merged = version()
        roll(v_n)
        admin.delete(f"/reports/{f}")
        admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Bonnet skin"})
        r = roll(v_n)
        check(
            r.status_code == 200 and search_set() == snap_n, "back to N: exactly N's search set", [search_set(), snap_n]
        )
        roll(v_merged)
        check(
            not any("door edge guard" in a[0].lower() for a in search_set()["aliases"])
            and not rows(Component, key=kf)
            and not rows(ComponentAlias, source_key=kf),
            "even to the merge's own version: the deleted case's name stays gone",
        )

        print("\n12. edits and other names get exactly 3B's checks (review-3c M3)")
        g = new_case(owner, "WA12B", driver="Zainal Abidin")
        kg = add(owner, g, "Rear mud flap", side_rule="none", side=None)["component"]["key"]
        r = admin.post(f"/admin/components/{kg}/edit", json={"name": "Zainal mudguard flap"})
        check(r.status_code == 400 and r.json().get("code") == "bad_name", "a name on its case: refused", r.text[:200])
        r = admin.post(f"/admin/components/{kg}/edit", json={"prints_as": "Mudguard WA12B flap"})
        check(r.status_code == 400 and r.json().get("code") == "bad_wording", "its case's plate: refused", r.text[:200])
        r = admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Ada bonnet"})
        check(
            r.status_code == 400 and r.json().get("code") == "bad_name",
            "an other name with the admin's own name: refused",
        )

        print("\n13. retiring a part switches off its other names (review-3c M4)")
        h = new_case(owner, "SZZ2005Z")
        kh = add(owner, h, "Hinge cover trim", side_rule="none", side=None)["component"]["key"]
        kc = add(owner, h, "Hinge cap trim", side_rule="none", side=None)["component"]["key"]
        admin.post(f"/admin/components/{kh}/approve")
        admin.post(f"/admin/components/{kc}/merge", json={"into": kh})
        v_r = version()
        r = admin.post(f"/admin/components/{kh}/retire")
        lib = other.get("/library").json()
        check(
            r.status_code == 200
            and not any(a["text"] == "Hinge Cap Trim" for a in lib["aliases"])
            and not rows(ComponentAlias, source_key=kc)[0].active,
            "retired: its other names off, out of search",
        )
        r = owner.post(f"/reports/{b}/components", json={"name": "Hinge cap trim", "kind": "part"})
        check(r.status_code == 200, "and no dead end: the name can be added again", r.text[:200])
        roll(v_r)
        check(
            rows(ComponentAlias, source_key=kc)[0].active and rows(Component, key=kh)[0].status == "approved",
            "a rollback puts the part and its other names back together",
        )

        print("\n14. remove for privacy (review-3c M5)")
        m = new_case(owner, "SZZ2006Z")
        km = add(owner, m, "Spoiler end bar", side_rule="none", side=None)["component"]["key"]
        admin.post(f"/admin/components/{km}/approve")
        v_m = version()
        r = admin.post(
            f"/admin/components/{km}/edit",
            json={"name": "Spoiler end rod", "prints_as": "Spoiler end rod", "redact_old": True},
        )
        row = rows(Component, key=km)[0]
        check(
            r.status_code == 200
            and row.name == "Spoiler End Rod"
            and "spoiler end bar" not in json.dumps(row.text_history).lower(),
            'Edit with the privacy tick: the old text is "[removed]" for good',
            row.text_history,
        )
        roll(v_m)
        row = rows(Component, key=km)[0]
        check(
            row.name == "[removed]" and not any(c["key"] == km for c in other.get("/library").json()["learned"]),
            'a rollback to before it restores "[removed]", kept out of search',
            row.name,
        )
        kq = add(owner, m, "Spoiler end plate", side_rule="none", side=None)["component"]["key"]
        admin.post(f"/admin/components/{kq}/approve")
        v_q = version()
        r = admin.post(f"/admin/components/{kq}/redact")
        row = rows(Component, key=kq)[0]
        check(
            r.status_code == 200
            and row.name == "[removed]"
            and row.status == "retired"
            and "spoiler end plate" not in json.dumps(row.text_history).lower(),
            "Remove for privacy: every text it had, out of search",
            [row.name, row.status],
        )
        roll(v_q)
        check(
            rows(Component, key=kq)[0].name == "[removed]"
            and not any(c["key"] == kq for c in other.get("/library").json()["learned"]),
            "no rollback brings it back",
        )
        notes = [e.detail for e in rows(AuditEntry) if e.action in ("component_redacted", "component_edited")]
        check(
            any("removed for privacy" in n for n in notes) and not any("spoiler end" in n.lower() for n in notes),
            "the history says only that it was done",
            notes,
        )

        print("\n15. the smaller fixes (review-3c lows)")
        # L1: one that was ever approved moves to anyone's case using it.
        l1 = new_case(owner, "SZZ2007Z")
        kl = add(owner, l1, "Bumper end skirt", side_rule="none", side=None)["component"]["key"]
        v_l = version()
        admin.post(f"/admin/components/{kl}/approve")
        xl = new_case(other, "SZZ2008Z")
        put_on(other, xl, {"part": OTHER, "other_part_name": "Bumper End Skirt", "component_key": kl})
        roll(v_l)
        admin.delete(f"/reports/{l1}")
        check(
            rows(Component, key=kl) and rows(Component, key=kl)[0].created_case_id == xl,
            "L1: a once-approved one whose case went moves to the case still using it",
        )
        # L2: put back to waiting with its case gone and nobody using it: it goes.
        l2 = new_case(owner, "SZZ2009Z")
        k2b = add(owner, l2, "Bumper end lip", side_rule="none", side=None)["component"]["key"]
        v_2 = version()
        admin.post(f"/admin/components/{k2b}/approve")
        admin.delete(f"/reports/{l2}")
        roll(v_2)
        check(not rows(Component, key=k2b), "L2: no waiting component is left with a deleted case")
        # L5: one wording, one other name.
        l5a, l5b = new_case(owner, "SZZ2010Z"), new_case(other, "SZZ2011Z")
        ka = add(owner, l5a, "Bumper side moulding", side_rule="none", side=None)["component"]["key"]
        kb = add(other, l5b, "Bumper side moulding", side_rule="none", side=None)["component"]["key"]
        admin.post(f"/admin/components/{ka}/merge", json={"into": "rear-bumper"})
        r = admin.post(f"/admin/components/{kb}/merge", json={"into": "bonnet"})
        check(
            r.status_code == 409 and r.json().get("code") == "component_exists", "L5: not a second target", r.text[:200]
        )
        r = admin.post(f"/admin/components/{kb}/merge", json={"into": "rear-bumper"})
        check(
            r.status_code == 200
            and len([a for a in rows(ComponentAlias) if a.wording_key == "bumper side moulding" and a.active]) == 1,
            "L5: the same target, no second other name",
        )
        # L6: a rollback from a stale page.
        r = admin.post("/admin/components/rollback", json={"version": 1, "expected_latest": version() - 1})
        check(r.status_code == 409 and r.json().get("code") == "stale_page", "L6: a stale page's rollback: 409", r.text)
        # "Use X" with a learned target; a rejected one stays on its case.
        u = new_case(owner, "SZZ2012Z")
        kx = add(owner, u, "Tail spoiler wing", side_rule="none", side=None)["component"]["key"]
        admin.post(f"/admin/components/{kx}/approve")
        pu = add(owner, u, "Tail spoiler blade")
        put_on(owner, u, pu["pick"])
        admin.post(f"/admin/components/{pu['component']['key']}/merge", json={"into": kx})
        read = owner.get(f"/reports/{u}").json()
        target = read["components"][pu["component"]["key"]]["merged_into"]
        iu, _ = item_of(u, pu["component"]["key"])
        r = owner.patch(
            f"/reports/{u}/damage-items/{iu}", json={"other_part_name": "Tail Spoiler Wing", "component_key": kx}
        )
        check(
            target["key"] == kx
            and target["names"] is None
            and r.json()["damage_summary"][iu].get("component_key") == kx,
            "Use X with a learned target: the row carries it",
        )
        pr = add(owner, u, "Tail spoiler foot")
        put_on(owner, u, pr["pick"])
        admin.post(f"/admin/components/{pr['component']['key']}/reject")
        check(
            item_of(u, pr["component"]["key"])[1] is not None
            and owner.get(f"/reports/{u}").json()["components"][pr["component"]["key"]]["status"] == "rejected",
            "a rejected one stays on its case",
        )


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
