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
  (9-17: the review rounds' fixes; 17, review-3c-privacy: a privacy edit
     or removal takes every other name and what was learned from the cases
     -- learned lines, remembered prices, observations, history text;
     18, review-3c-collateral(-2): the exact wording in its own cases;
     copies elsewhere listed for the admin, nothing else touched;
     19, review-3c-copies: own cases are the removed part's own only;
     20, review-3c-invariant: own merge names, rolled-back merges, and
     "Remove for privacy" taking only the texts ticked.)

    python scripts/test_admin_queue.py

Makes, plates and names are made up.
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


@contextlib.contextmanager
def _section(name: str):
    """A section that crashes is a failure, and the next one still runs
    (review-3c-fixes L5)."""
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


def privacy_texts_of(admin, key: str) -> list[str]:
    """Every text "Remove for privacy" offers for this part (all ticked)."""
    queue = admin.get("/admin/components").json()
    for name in ("pending", "approved", "others"):
        for c in queue.get(name) or []:
            if c["key"] == key:
                return [t["text"] for t in c.get("privacy_texts") or []]
    return []


def data_of(rid: str) -> dict:
    db = SessionLocal()
    try:
        return json.loads(json.dumps(db.get(Report, rid).data))
    finally:
        db.close()


def main_section() -> None:
    from app.parts import components as C

    C.DAILY_LIMIT = 1000  # this test adds many components in one day
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000  # and files many cases
    owner, other, admin, plain = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    with owner, other, admin, plain:
        sign_in(owner, role="user", name="Olive Owner")
        sign_in(other, role="user", name="Oscar Other")
        admin_id = sign_in(admin, role="admin", name="Ada Admin")
        sign_in(plain, role="user", name="Pat Plain", sees_all_cases=True)

        with _section("1"):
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

        with _section("2"):
            print("\n2. approve")
            v0 = q["version"]
            snap_v0 = search_set()
            r = admin.post(f"/admin/components/{k1}/approve")
            check(
                r.status_code == 200 and r.json()["decided"] == v0 + 1,
                "approved: the next library version",
                r.text[:200],
            )
            lib = other.get("/library").json()
            check(
                any(c["key"] == k1 and "created_case_id" not in c for c in lib.get("learned", [])),
                "in everyone's search (GET /library learned), without the case it was made on",
            )
            x = new_case(other, "SZZ1004Z")
            res = put_on(
                other, x, {"part": OTHER, "other_part_name": "Boot Lid Spoiler End Cap RH", "component_key": k1}
            )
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

        with _section("3"):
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

        with _section("4"):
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

        with _section("5"):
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

        with _section("6"):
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

        with _section("7"):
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

        with _section("8"):
            print("\n8. the log")
            decisions = rows(QueueDecision)
            admin_actions = [d for d in decisions if d.action not in ("added", "moved")]
            audits = [
                e for e in rows(AuditEntry) if e.action.startswith("component_") and e.action != "component_added"
            ]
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

        with _section("9"):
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
                # The latest ADMIN decision the page showed (review-3c-fixes L3).
                latest = admin.get("/admin/components").json()["admin_version"]
                return admin.post("/admin/components/rollback", json={"version": to, "expected_latest": latest})

            def line_of(rid: str, key: str):
                return next((ln for ln in data_of(rid)["annex_a"]["items"] if ln.get("component_key") == key), None)

            def item_of(rid: str, key: str):
                items = data_of(rid)["damage_summary"]
                return next(((i, it) for i, it in enumerate(items) if it.get("component_key") == key), (None, None))

        with _section("10"):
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
            admin.post(
                f"/admin/components/{ke}/edit", json={"name": "Spoiler end cover", "prints_as": "Spoiler end cover"}
            )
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
                comp["rev"] == 1
                and comp["texts"][0]["name"] == "Spoiler End Cap"
                and comp["name"] == "Spoiler End Cover",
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
                "a pending part edited before approval: the maker's next autosave keeps it; approved with its use",
                [kept, uses],
            )
            r = roll(v_before_rename)
            check(
                r.status_code == 200 and rows(Component, key=ke)[0].name == "Spoiler End Cap",
                "rolled back to the old name",
            )
            r = other.patch(f"/reports/{x10}/damage-items/{idx}", json={"human_verified": False})
            check(
                r.json()["damage_summary"][idx].get("component_key") == ke,
                "a rollback to an old name keeps the link too (any name it ever had)",
            )
            check(data_of(s10) == signed10, "the signed-off case is byte for byte unchanged through all of it")

        with _section("11"):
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
                r.status_code == 200 and search_set() == snap_n,
                "back to N: exactly N's search set",
                [search_set(), snap_n],
            )
            roll(v_merged)
            check(
                not any("door edge guard" in a[0].lower() for a in search_set()["aliases"])
                and not rows(Component, key=kf)
                and not rows(ComponentAlias, source_key=kf),
                "even to the merge's own version: the deleted case's name stays gone",
            )

        with _section("12"):
            print("\n12. edits and other names get exactly 3B's checks (review-3c M3)")
            g = new_case(owner, "WA12B", driver="Zainal Abidin")
            kg = add(owner, g, "Rear mud flap", side_rule="none", side=None)["component"]["key"]
            r = admin.post(f"/admin/components/{kg}/edit", json={"name": "Zainal mudguard flap"})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_name", "a name on its case: refused", r.text[:200]
            )
            r = admin.post(f"/admin/components/{kg}/edit", json={"prints_as": "Mudguard WA12B flap"})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_wording",
                "its case's plate: refused",
                r.text[:200],
            )
            r = admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Ada bonnet"})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_name",
                "an other name with the admin's own name: refused",
            )

        with _section("13"):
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

        with _section("14"):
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
            r = admin.post(f"/admin/components/{kq}/redact", json={"texts": privacy_texts_of(admin, kq)})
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

        with _section("15"):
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
                r.status_code == 409 and r.json().get("code") == "component_exists",
                "L5: not a second target",
                r.text[:200],
            )
            r = admin.post(f"/admin/components/{kb}/merge", json={"into": "rear-bumper"})
            check(
                r.status_code == 200
                and len([a for a in rows(ComponentAlias) if a.wording_key == "bumper side moulding" and a.active]) == 1,
                "L5: the same target, no second other name",
            )
            # L6: a rollback from a stale page.
            r = admin.post("/admin/components/rollback", json={"version": 1, "expected_latest": version() - 1})
            check(
                r.status_code == 409 and r.json().get("code") == "stale_page",
                "L6: a stale page's rollback: 409",
                r.text,
            )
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

        with _section("16"):
            print("\n16. review-3c-fixes: old texts, removal, the smaller ones")
            # M1: an old name only on a row that already had it; a case read
            # sends only the texts its rows print.
            n1 = new_case(owner, "SZZ3001Z")
            kn = add(owner, n1, "Kamal spoiler cap", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{kn}/approve")
            admin.post(
                f"/admin/components/{kn}/edit", json={"name": "Spoiler cap trim", "prints_as": "Spoiler cap trim"}
            )
            xn = new_case(other, "SZZ3002Z")
            res = put_on(other, xn, {"part": OTHER, "other_part_name": "Kamal Spoiler Cap", "component_key": kn})
            check(
                "component_key" not in res["damage_summary"][-1], "M1: a new row under an old name doesn't get the part"
            )
            put_on(other, xn, {"part": OTHER, "other_part_name": "Spoiler Cap Trim", "component_key": kn})
            texts = other.get(f"/reports/{xn}").json()["components"][kn]["texts"]
            check(
                texts[0] is None and texts[1]["name"] == "Spoiler Cap Trim",
                "M1: the case read of a row on the current name sends no old text",
                texts,
            )
            i_n, _ = item_of(xn, kn)
            r = other.patch(f"/reports/{xn}/damage-items/{i_n}", json={"other_part_name": "Kamal Spoiler Cap"})
            check("component_key" not in r.json()["damage_summary"][i_n], "M1: nor one retyped to the old name")
            # M2 + M3: removal rewrites its other names for good, and the cases
            # that saved it stay linked and listed.
            n2 = new_case(owner, "SZZ3003Z")
            kv = add(owner, n2, "Ravi bumper cap", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{kv}/approve")
            admin.post("/admin/components/aliases", json={"target_key": kv, "text": "Ravi cap"})
            xv = new_case(other, "SZZ3004Z")
            put_on(other, xv, {"part": OTHER, "other_part_name": "Ravi Bumper Cap", "component_key": kv})
            v_before = version()
            r = admin.post(f"/admin/components/{kv}/redact", json={"texts": privacy_texts_of(admin, kv)})
            removed = {c["key"]: c for c in r.json().get("removed", [])}
            check(
                kv in removed and any(c["id"] == xv for c in removed[kv]["cases"]),
                "M3: the queue lists the cases still printing it, with links",
                r.json().get("removed"),
            )
            roll(v_before)
            check(
                admin.post(f"/admin/components/{kv}/approve").status_code == 409
                and admin.post(f"/admin/components/{kv}/edit", json={"name": "Bumper cap"}).status_code == 409,
                "M2: after a rollback it can't be approved or renamed back",
            )
            alias_texts = [a.text for a in rows(ComponentAlias, target_key=kv)]
            lib = other.get("/library").json()
            check(
                alias_texts == ["[removed]"] and not any("ravi" in a["text"].lower() for a in lib["aliases"]),
                'M2: its other names are "[removed]" for good, in no search',
                alias_texts,
            )
            iv, _ = item_of(xv, kv)
            r = other.patch(f"/reports/{xv}/damage-items/{iv}", json={"condition": "Cracked"})
            check(
                r.json()["damage_summary"][iv].get("component_key") == kv,
                "M3: a later save keeps the link on a case that saved it (traceable)",
            )
            # L1: a row saved before 3C (no revision) is revision 0: a wording-only
            # edit doesn't move it silently.
            n3 = new_case(owner, "SZZ3005Z")
            kw = add(owner, n3, "Rear lamp gasket", side_rule="none", side=None)
            put_on(owner, n3, kw["pick"])
            kw = kw["component"]["key"]
            db = SessionLocal()
            try:
                row = db.get(Report, n3)
                row.data = {
                    **row.data,
                    "damage_summary": [
                        {k: v for k, v in it.items() if k != "component_rev"} for it in row.data["damage_summary"]
                    ],
                }
                db.commit()
            finally:
                db.close()
            admin.post(f"/admin/components/{kw}/approve")
            admin.post(f"/admin/components/{kw}/edit", json={"prints_as": "Rear lamp seal gasket"})
            owner.patch(f"/reports/{n3}/damage-items/0", json={"condition": "Cracked"})
            check(
                line_of(n3, kw)["part_name"] == "Rear lamp gasket"
                and item_of(n3, kw)[1].get("component_rev") in (None, 0)
                and owner.get(f"/reports/{n3}").json()["components"][kw]["texts"][0]["firm_wording"]
                == "Rear lamp gasket",
                "L1: a pre-3C row keeps revision 0's wording (and gets the note)",
                line_of(n3, kw),
            )
            # L2: the maker's and the case owners' names are checked too.
            r = admin.post(f"/admin/components/{kw}/edit", json={"name": "Olive lamp gasket"})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_name",
                "L2: the maker's name: refused",
                r.text[:200],
            )
            n4 = new_case(other, "SZZ3006Z")
            put_on(other, n4, {"part": OTHER, "other_part_name": "Rear Lamp Gasket", "component_key": kw})
            r = admin.post(f"/admin/components/{kw}/edit", json={"name": "Oscar lamp gasket"})
            check(
                r.status_code == 400 and r.json().get("code") == "bad_name",
                "L2: a using case's owner: refused",
                r.text[:200],
            )
            # L3: a person's Add doesn't make the admin's page stale.
            page = admin.get("/admin/components").json()["admin_version"]
            add(owner, n3, "Rear lamp clip", side_rule="none", side=None)
            r = admin.post("/admin/components/rollback", json={"version": page - 1, "expected_latest": page})
            check(r.status_code == 200, "L3: a rollback after someone's Add is not refused as stale", r.text[:200])
            # L4: a part that went with a deleted case: counted as not restored.
            n5 = new_case(owner, "SZZ3007Z")
            kz = add(owner, n5, "Door seal clip", side_rule="none", side=None)["component"]["key"]
            v_z = version()
            admin.post(f"/admin/components/{kz}/merge", json={"into": "front-door"})
            roll(v_z)
            admin.delete(f"/reports/{n5}")
            admin.post("/admin/components/aliases", json={"target_key": "bonnet", "text": "Bonnet lid skin"})
            r = roll(v_z)
            check(
                r.status_code == 200 and r.json()["decided"]["skipped"] >= 1,
                "L4: the rollback says what it couldn't put back (went with a deleted case)",
                r.json().get("decided"),
            )

        with _section("17"):
            print("\n17. review-3c-privacy: every other name, what was learned, renamed rows, the removed list")
            import re

            from app.parts import learn
            from app.reports import observations
            from app.reports.models import PartObservation, PastAnnexLine

            def removed_cases(key: str) -> set[str]:
                queue = admin.get("/admin/components").json()
                return {c["id"] for e in queue["removed"] if e["key"] == key for c in e["cases"]}

            def has_word(word: str, value) -> bool:
                return bool(re.search(rf"\b{word}\b", json.dumps(value), re.I))

            # M1: a privacy edit rewrites every other name pointing at it --
            # an admin's and a merge's -- for good.
            p1 = new_case(owner, "SZZ4001Z")
            kl = add(owner, p1, "Lim spoiler lip", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{kl}/approve")
            admin.post("/admin/components/aliases", json={"target_key": kl, "text": "Lim lip"})
            p2 = new_case(other, "SZZ4002Z")
            km = add(other, p2, "Lim Spoiler Lips", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{km}/merge", json={"into": kl})
            lib = other.get("/library").json()
            check(has_word("lim", lib["aliases"]), "M1 (setup): its other names are in search first")
            v_lim = version()
            ticked = [a.id for a in rows(ComponentAlias) if a.target_key == kl]
            r = admin.post(
                f"/admin/components/{kl}/edit",
                json={"name": "Spoiler lip", "prints_as": "Spoiler lip", "redact_old": True, "redact_aliases": ticked},
            )
            lib = other.get("/library").json()
            check(
                r.status_code == 200 and not has_word("lim", lib["aliases"]) and not has_word("lim", lib["learned"]),
                "M1: after the privacy edit no other name says it (GET /library)",
                r.text[:200],
            )
            check(
                all(a.text == "[removed]" and not a.active for a in rows(ComponentAlias) if a.target_key == kl)
                and rows(Component, key=km)[0].name == "[removed]",
                "M1: the admin's and the merge's other names, and the merged part, are \"[removed]\"",
            )
            r = roll(v_lim)
            lib = other.get("/library").json()
            texts = [a.text for a in rows(ComponentAlias) if a.target_key == kl] + [
                t.get("name") for t in rows(Component, key=kl)[0].text_history or []
            ]
            check(
                r.status_code == 200
                and not has_word("lim", lib)
                and not any("lim" in (t or "").lower().split() for t in texts),
                "M1: the rollback brings none of them back",
                texts,
            )
            # L2: rolled back past the privacy edit it is approved and
            # "[removed]": listed under "Removed for privacy" (even unused).
            queue = admin.get("/admin/components").json()
            check(
                rows(Component, key=kl)[0].name == "[removed]" and any(c["key"] == kl for c in queue["removed"]),
                "L2: an approved \"[removed]\" part is in the removed list",
                [c["key"] for c in queue["removed"]],
            )
            # M1: one other name removed for privacy.
            q1 = new_case(owner, "SZZ4003Z")
            kq = add(owner, q1, "Tail garnish strip", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{kq}/approve")
            admin.post("/admin/components/aliases", json={"target_key": kq, "text": "Tan garnish"})
            admin.post("/admin/components/aliases", json={"target_key": kq, "text": "Garnish strip trim"})
            tan = next(a for a in rows(ComponentAlias) if a.target_key == kq and a.text == "Tan garnish")
            v_tan = version()
            r = admin.post(f"/admin/components/aliases/{tan.id}/redact")
            after = {a.id: a for a in rows(ComponentAlias) if a.target_key == kq}
            check(
                r.status_code == 200
                and after[tan.id].text == "[removed]"
                and not after[tan.id].active
                and any(a.text == "Garnish strip trim" and a.active for a in after.values())
                and version() == v_tan + 1,
                "M1: \"Remove for privacy\" on one other name: its text only, a version",
                r.text[:200],
            )
            roll(v_tan)
            check(
                rows(ComponentAlias, id=tan.id)[0].text == "[removed]"
                and not rows(ComponentAlias, id=tan.id)[0].active
                and not has_word("tan", other.get("/library").json()["aliases"]),
                "M1: no rollback brings it back",
            )
            check(
                admin.post(f"/admin/components/aliases/{tan.id}/redact").status_code == 404
                and plain.post(f"/admin/components/aliases/{tan.id}/redact").status_code == 403,
                "M1: removed already: 404; not an admin: 403",
            )
            check(
                not any(has_word("tan", d.detail) or has_word("lim", d.detail) for d in rows(QueueDecision)),
                "M1: no text in the version log",
            )

            # M2: what was learned from the cases goes too.
            s1 = new_case(owner, "SZZ4010Z")
            ks = add(owner, s1, "Siti rear bumper cap", side_rule="none", side=None)
            put_on(owner, s1, ks["pick"])
            ks = ks["component"]["key"]
            admin.post(f"/admin/components/{ks}/approve")
            db = SessionLocal()
            try:
                row = db.get(Report, s1)
                annex = row.data["annex_a"]
                items = [
                    {**ln, "workshop_est": 120, "qty": 1} if ln.get("component_key") == ks else ln
                    for ln in annex["items"]
                ]
                row.data = {**row.data, "annex_a": {**annex, "items": items}}
                db.add(AuditEntry(report_id=s1, action="edited", detail="Renamed a part to Siti rear bumper cap"))
                db.commit()
            finally:
                db.close()
            test_annexes.set_signed_off(s1, True)
            db = SessionLocal()
            try:
                learn.learn_case(db, s1)
                observations.capture(db, s1)
            finally:
                db.close()
            x1 = new_case(other, "SZZ4011Z")
            hist_before = admin.get("/parts-history").json()
            sugg_before = admin.get(f"/reports/{x1}/annex-suggestions").json()
            obs_before = [o.other_name for o in rows(PartObservation, report_id=s1)]
            check(
                has_word("siti", hist_before["lines"])
                and has_word("siti", sugg_before)
                and any("siti" in (n or "") for n in obs_before),
                "M2 (setup): the case was learned (a suggestion for a rear bumper) and observed with the text",
                obs_before,
            )
            signed = data_of(s1)
            r = admin.post(f"/admin/components/{ks}/redact", json={"texts": privacy_texts_of(admin, ks)})
            hist = admin.get("/parts-history").json()
            sugg = admin.get(f"/reports/{x1}/annex-suggestions").json()
            check(
                r.status_code == 200 and not has_word("siti", hist) and not has_word("siti", sugg),
                "M2: no price-book line or suggestion offers the text (/parts-history, annex-suggestions)",
                (has_word("siti", sugg_before), [ln["item"] for ln in hist["lines"] if "cap" in ln["item"].lower()]),
            )
            check(
                not any(has_word("siti", ln.item) for ln in rows(PastAnnexLine)),
                "M2: no learned line holds it",
            )
            check(
                [o.other_name for o in rows(PartObservation, component_key=ks)] == ["[removed]"],
                "M2: the observation's name is \"[removed]\"",
                [o.other_name for o in rows(PartObservation, component_key=ks)],
            )
            check(
                not any(has_word("siti", e.detail) for e in rows(AuditEntry))
                and any("[removed]" in (e.detail or "") for e in rows(AuditEntry, report_id=s1)),
                "M2: and the history entry's text",
            )
            check(data_of(s1) == signed, "M2: the signed-off case's own data is unchanged")
            # Signed off again without the row edited: learned without it.
            db = SessionLocal()
            try:
                learn.learn_case(db, s1)
                observations.capture(db, s1)
            finally:
                db.close()
            check(
                not any(has_word("siti", ln.item) for ln in rows(PastAnnexLine))
                and [o.other_name for o in rows(PartObservation, component_key=ks)] == ["[removed]"],
                "M2: a later sign-off of that case learns no line or name from the row",
            )

            # L1: a case-page rename of a row on a removed text drops the
            # key; the removed list shows only cases still printing one.
            w1 = new_case(owner, "SZZ4020Z")
            kw2 = add(owner, w1, "Wong mirror cap", side_rule="none", side=None)
            put_on(owner, w1, kw2["pick"])
            kw2 = kw2["component"]["key"]
            admin.post(f"/admin/components/{kw2}/approve")
            w2 = new_case(other, "SZZ4021Z")
            put_on(other, w2, {"part": OTHER, "other_part_name": "Wong Mirror Cap", "component_key": kw2})
            admin.post(
                f"/admin/components/{kw2}/edit",
                json={"name": "Mirror cap trim", "prints_as": "Mirror cap trim", "redact_old": True},
            )
            w3 = new_case(other, "SZZ4022Z")
            put_on(other, w3, {"part": OTHER, "other_part_name": "Mirror Cap Trim", "component_key": kw2})
            listed = removed_cases(kw2)
            check(
                {w1, w2} <= listed and w3 not in listed,
                "L1: listed: the cases printing the old text; not one on the new name",
                listed,
            )
            i2, _ = item_of(w2, kw2)
            r = other.patch(f"/reports/{w2}/damage-items/{i2}", json={"other_part_name": "Door mirror shell"})
            check(
                r.status_code == 200 and "component_key" not in r.json()["damage_summary"][i2],
                "L1: renamed on the case page, the row drops the key",
            )
            i1, _ = item_of(w1, kw2)
            r = owner.patch(f"/reports/{w1}/damage-items/{i1}", json={"other_part_name": "Mirror Cap Trim"})
            check(
                r.status_code == 200 and r.json()["damage_summary"][i1].get("component_key") == kw2,
                "L1: renamed to its current name, the row keeps it on the new text",
            )
            listed = removed_cases(kw2)
            check(not listed, "L1: and neither is listed any more", listed)
            # What the edit keeps is not cleared: a wording still printed.
            d1 = new_case(owner, "SZZ4030Z")
            kd = add(owner, d1, "Chan door visor", side_rule="none", side=None)
            put_on(owner, d1, kd["pick"])
            kd = kd["component"]["key"]
            admin.post(f"/admin/components/{kd}/approve")
            admin.post(
                f"/admin/components/{kd}/edit", json={"name": "Door visor strip", "prints_as": "Door visor strip"}
            )
            db = SessionLocal()
            try:
                db.add(
                    AuditEntry(report_id=d1, action="edited", detail="Door visor strip fitted; Chan door visor gone")
                )
                db.commit()
            finally:
                db.close()
            admin.post(f"/admin/components/{kd}/edit", json={"name": "Door visor trim", "redact_old": True})
            detail = next(e.detail for e in rows(AuditEntry, report_id=d1) if "fitted" in (e.detail or ""))
            check(
                detail == "Door visor strip fitted; [removed] gone",
                "a privacy edit clears the old texts only, not a wording it keeps",
                detail,
            )

        with _section("18"):
            print("\n18. review-3c-collateral(-2): a removal clears the exact wording in its own cases; "
                  "copies elsewhere are listed, nothing else is touched")
            import re
            from datetime import datetime

            from app.parts import learn
            from app.parts.history import normalise_item
            from app.reports import accuracy, observations
            from app.reports.models import (
                AiAccuracy,
                BookPrice,
                ComponentCopy,
                PartObservation,
                PastAnnexLine,
                UserPrice,
            )

            def has_word(word: str, value) -> bool:
                return bool(re.search(rf"\b{word}\b", json.dumps(value), re.I))

            def typed_line(text: str) -> dict:
                return {"part_name": text, "condition": "Cracked", "action": "Replace", "qty": 1,
                        "workshop_est": 100, "discount_pct": 0.2, "is_net_item": False}

            def sign_and_learn(rid: str, lines=(), others=(), metrics=None) -> None:
                """Prices every line, adds typed lines and Other rows (no
                key), signs off, learns, observes; an accuracy row."""
                db = SessionLocal()
                try:
                    row = db.get(Report, rid)
                    annex = row.data.get("annex_a") or {"items": []}
                    items = [{**ln, "workshop_est": 100, "qty": 1} for ln in annex.get("items") or []]
                    items += [typed_line(t) for t in lines]
                    damage = list(row.data.get("damage_summary") or []) + [
                        {"part": OTHER, "other_part_name": t, "damage_type": "Crack", "condition": "Cracked"}
                        for t in others
                    ]
                    row.data = {**row.data, "annex_a": {**annex, "items": items}, "damage_summary": damage}
                    if metrics is not None:
                        db.add(AiAccuracy(report_id=rid, signed_off_at=datetime(2026, 11, 30), models=[],
                                          metrics=metrics, version=1))
                    db.commit()
                finally:
                    db.close()
                test_annexes.set_signed_off(rid, True)
                db = SessionLocal()
                try:
                    learn.learn_case(db, rid)
                    observations.capture(db, rid)
                finally:
                    db.close()

            def add_prices(user_id: str, case_id: str, texts, *, shared: bool) -> None:
                db = SessionLocal()
                try:
                    for text in {normalise_item(t): t for t in texts}.values():
                        for make, model in (("Honda", "vezel"), ("Toyota", "corolla")):
                            db.add(UserPrice(user_id=user_id, make=make, model_key=model,
                                             item_key=normalise_item(text), wording=text, unit_price=150,
                                             last_case_id=case_id))
                        if shared:
                            db.add(BookPrice(make="Honda", model_key="vezel", item_key=normalise_item(text),
                                             wording=text, decision="update", unit_price=150, decided_by="admin",
                                             active=True))
                    db.commit()
                finally:
                    db.close()

            def add_history(case_id, details) -> list[int]:
                db = SessionLocal()
                try:
                    entries = [AuditEntry(report_id=case_id, action="edited", detail=d) for d in details]
                    db.add_all(entries)
                    db.commit()
                    return [e.id for e in entries]
                finally:
                    db.close()

            check(
                not [ln for ln in rows(PastAnnexLine) if not ln.case_ref.startswith(learn.LEARNED_PREFIX)],
                "(setup) a fresh install: the core library only, no imported price book",
            )
            # Oscar's world: his signed-off, learned case -- trade wordings,
            # Malay ones, and exact copies of the private ones below -- his
            # remembered prices (two makes), shared prices, history.
            LEGIT = ["Bumper cap", "Bumper cap RH", "Front bumper cap", "Bumper caps", "Wind deflector",
                     "Wind deflector LH", "Wind visor", "Penutup lampu", "Rain visor", "Hood scoop", "Mudflap",
                     "Tail lamp cover", "Bumper cap cover", "Front wind screen"]
            COPIES = ["SITI  wind deflector", "Aminah Mudflap", "Lim Bumper Cap", "Tan tail lamp cover",
                      "Kak Ros penutup lampu", "Siti rain visor", "Lim hood scoop", "Siti wind visor"]
            oscar_case = new_case(other, "SZZ5001Z")
            sign_and_learn(
                oscar_case,
                lines=LEGIT + COPIES + ["Lim's bumper cap"],
                others=["Bumper cap", "Wind deflector", "Hood scoop", "Mudflap", "Penutup lampu", "Aminah Mudflap",
                        "Siti wind deflector"],
                metrics={"damage": {"added_parts": ["Other / Not Listed: Wind deflector"]}},
            )
            oscar = rows(Report, id=oscar_case)[0].owner_id
            add_prices(oscar, oscar_case, LEGIT + COPIES, shared=True)
            add_history(oscar_case, [f"{t} noted" for t in LEGIT + COPIES] + [
                "Other / Not Listed: Wind deflector LH", "Front bumper caps fitted", "Outside caption updated",
                "Inside cap trim replaced", "Side cap swapped"])
            add_history(None, ["Honda vezel: Wind deflector -> 150", "Honda vezel: Aminah Mudflap -> 150"])

            def world() -> dict:
                """Everything of Oscar's, every shared price, the account-level history."""
                ref = learn.case_ref(oscar_case)
                return {
                    "lines": sorted(ln.item for ln in rows(PastAnnexLine, case_ref=ref)),
                    "prices": sorted((p.make, p.item_key, p.wording) for p in rows(UserPrice, user_id=oscar)),
                    "book": sorted((b.item_key, b.wording, b.active) for b in rows(BookPrice)),
                    "observations": sorted(o.other_name or "" for o in rows(PartObservation, report_id=oscar_case)),
                    "history": sorted(
                        e.detail for e in rows(AuditEntry)
                        if e.report_id == oscar_case or (e.report_id is None and "->" in (e.detail or ""))
                    ),
                    "accuracy": rows(AiAccuracy, report_id=oscar_case)[0].metrics,
                }

            base = world()
            check(len(base["lines"]) == len(LEGIT + COPIES) + 1 and len(base["book"]) >= len(COPIES),
                  "(setup) Oscar's world", {k: len(v) for k, v in base.items()})

            def listed(version: int) -> dict:
                """The removal's "Copies found elsewhere": {kind: [texts]}."""
                groups = [g for g in admin.get("/admin/components").json()["copies"] if g["version"] == version]
                out: dict = {}
                for item in (groups[0]["items"] if groups else []):
                    out.setdefault(item["kind"], []).append(item["text"])
                return out

            def lists(texts, found) -> bool:
                """Every exact copy of these texts on Oscar's case is listed:
                its line, both his prices, the shared price, its history entry."""
                flat = {" ".join(t.lower().split()) for t in texts}

                def n(kind):
                    return len([t for t in found.get(kind, []) if " ".join(t.lower().split()) in flat])
                return n("line") >= 1 and n("price") >= 2 and n("shared_price") >= 1 and found.get("history")

            def remove(key: str):
                r = admin.post(f"/admin/components/{key}/redact", json={"texts": privacy_texts_of(admin, key)})
                return r, (r.json().get("decided") if r.status_code == 200 else None)

            # Scenario 1: "Lim Bumper Cap".
            c1 = new_case(owner, "SZZ5011Z")
            k1 = add(owner, c1, "Lim Bumper Cap", side_rule="none", side=None)
            put_on(owner, c1, k1["pick"])
            k1 = k1["component"]["key"]
            admin.post(f"/admin/components/{k1}/approve")
            sign_and_learn(c1)
            r, v1 = remove(k1)
            found = listed(v1)
            check(r.status_code == 200 and world() == base, "1 (Lim Bumper Cap): nothing of another case's is changed")
            check(not [ln for ln in rows(PastAnnexLine, case_ref=learn.case_ref(c1)) if "lim" in ln.item.lower()],
                  "1: its own case's line is gone")
            check(lists(["Lim Bumper Cap"], found) and not any(t.lower() in ("bumper cap", "lim's bumper cap")
                                                                for v in found.values() for t in v),
                  "1: the exact copies elsewhere are listed; not Bumper cap, not a variant", found)

            # A: a merged "Wind Deflector", then remove "Siti Wind Deflector" (prints as "Wind deflector").
            c2 = new_case(owner, "SZZ5012Z")
            k2 = add(owner, c2, "Siti Wind Deflector", side_rule="none", side=None, prints_as="Wind deflector")
            put_on(owner, c2, k2["pick"])
            k2 = k2["component"]["key"]
            admin.post(f"/admin/components/{k2}/approve")
            c2b = new_case(other, "SZZ5013Z")
            k2b = add(other, c2b, "Wind Deflector", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{k2b}/merge", json={"into": k2})
            sign_and_learn(
                c2, lines=["Front wind screen"],
                metrics={"damage": {"added_parts": ["Other / Not Listed: Siti Wind Deflector"]},
                         "annex_a": {"added_lines": ["Wind deflector", "Front wind screen"]}},
            )
            owner_id = rows(Report, id=c2)[0].owner_id
            add_prices(owner_id, c2, ["Siti Wind Deflector", "Wind deflector LH", "Front wind screen"], shared=False)
            db = SessionLocal()
            try:
                row = db.get(Report, c2)
                row.ai_draft = {"damage_summary": [{"part": "Rear Bumper", "condition": "Deformed"}]}
                db.commit()
            finally:
                db.close()
            r, va = remove(k2)
            found = listed(va)
            check(r.status_code == 200 and world() == base,
                  "A (merged Wind Deflector, Siti Wind Deflector removed): nothing of another case's is changed")
            check(lists(["Wind deflector", "SITI  wind deflector"], found),
                  "A: the exact copies elsewhere are listed (Wind deflector too: the admin chooses)", found)
            own_lines = sorted(ln.item for ln in rows(PastAnnexLine, case_ref=learn.case_ref(c2)))
            own_prices = sorted(p.wording for p in rows(UserPrice, user_id=owner_id) if p.last_case_id == c2)
            check(
                "Front wind screen" in own_lines and not any("deflector" in t.lower() for t in own_lines)
                and own_prices == ["Front wind screen", "Front wind screen", "Wind deflector LH", "Wind deflector LH"],
                "L2: in its own case only the exact wordings go: its line; a price worded exactly so; "
                "not Front wind screen, not a price only containing it",
                (own_lines, own_prices),
            )
            own_acc = rows(AiAccuracy, report_id=c2)[0].metrics
            check(
                own_acc["annex_a"]["added_lines"] == ["[removed]", "Front wind screen"]
                and own_acc["damage"]["added_parts"] == ["Other / Not Listed: Siti Wind Deflector"]
                and any("Siti Wind Deflector" in t for t in listed(va).get("accuracy", [])),
                "invariant L1: its own case's accuracy notes: one that IS the wording goes; "
                "one only containing it is listed",
                (own_acc, listed(va).get("accuracy")),
            )
            db = SessionLocal()
            try:
                measured = accuracy.measure(db, db.get(Report, c2))
            finally:
                db.close()
            check(not has_word("siti", measured), "a later sign-off's accuracy measure leaves it out")

            # B: a plain edit "Siti Wind Visor" -> "Wind Visor", then remove.
            c3 = new_case(owner, "SZZ5014Z")
            k3 = add(owner, c3, "Siti Wind Visor", side_rule="none", side=None)
            put_on(owner, c3, k3["pick"])
            k3 = k3["component"]["key"]
            admin.post(f"/admin/components/{k3}/approve")
            admin.post(f"/admin/components/{k3}/edit", json={"name": "Wind Visor", "prints_as": "Wind visor"})
            r, vb = remove(k3)
            check(r.status_code == 200 and world() == base,
                  "B (Siti Wind Visor, edited, removed): nothing else changed")
            check(lists(["Siti wind visor", "Wind visor"], listed(vb)), "B: the exact copies are listed")

            # C: the other name "Penutup lampu" of "Kak Ros penutup lampu", then remove.
            c4 = new_case(owner, "SZZ5015Z")
            k4 = add(owner, c4, "Kak Ros penutup lampu", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{k4}/approve")
            admin.post("/admin/components/aliases", json={"target_key": k4, "text": "Penutup lampu"})
            r, vc = remove(k4)
            check(r.status_code == 200 and world() == base, "C (Malay other name): nothing else changed")
            check(lists(["Kak Ros penutup lampu"], listed(vc)), "C: the exact copies are listed")

            # D: a privacy edit "Siti Rain Visor" -> "Door visor"; the synonym "Rain visor" stays.
            c5 = new_case(owner, "SZZ5016Z")
            k5 = add(owner, c5, "Siti Rain Visor", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{k5}/approve")
            admin.post("/admin/components/aliases", json={"target_key": k5, "text": "Rain visor"})
            r = admin.post(f"/admin/components/{k5}/edit",
                           json={"name": "Door visor", "prints_as": "Door visor", "redact_old": True})
            check(
                r.status_code == 200 and world() == base
                and any(a.text == "Rain visor" and a.active for a in rows(ComponentAlias, target_key=k5)),
                "D (privacy edit with a synonym): nothing else changed; the synonym stays",
            )
            check(lists(["Siti rain visor"], listed(r.json()["decided"])), "D: the exact copies are listed")

            # E: remove "Lim Hood Scoop": Oscar's observation "hood scoop" stays.
            c6 = new_case(owner, "SZZ5017Z")
            k6 = add(owner, c6, "Lim Hood Scoop", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{k6}/approve")
            r, ve = remove(k6)
            check(r.status_code == 200 and world() == base and "hood scoop" in world()["observations"],
                  "E (Lim Hood Scoop): Oscar's observation hood scoop and the rest stay")

            # F: "Aminah Mudflap" printing as "Aminah's mudflap": the copies are listed.
            c7 = new_case(owner, "SZZ5018Z")
            k7 = add(owner, c7, "Aminah Mudflap", side_rule="none", side=None, prints_as="Aminah's mudflap")
            k7 = k7["component"]["key"]
            admin.post(f"/admin/components/{k7}/approve")
            r, vf = remove(k7)
            found = listed(vf)
            check(r.status_code == 200 and world() == base, "F (Aminah Mudflap): nothing changed by itself")
            check(lists(["Aminah Mudflap"], found) and "aminah mudflap" in found.get("observation", [])
                  and "Honda vezel: Aminah Mudflap -> 150" in found.get("history", []),
                  "F: every exact copy is listed for the admin (line, prices, shared price, observation, history)",
                  found)

            # The other name "Tan tail lamp cover"; "Side cap" in its own case's history, whole words only.
            c8 = new_case(owner, "SZZ5019Z")
            k8 = add(owner, c8, "Tail lamp garnish", side_rule="none", side=None)
            put_on(owner, c8, k8["pick"])
            k8 = k8["component"]["key"]
            admin.post(f"/admin/components/{k8}/approve")
            admin.post("/admin/components/aliases", json={"target_key": k8, "text": "Tan tail lamp cover"})
            admin.post("/admin/components/aliases", json={"target_key": k8, "text": "Side cap"})
            own_id = add_history(c8, ["Inside cap trim replaced; Outside caption updated; Side cap swapped"])[0]
            tan = next(a for a in rows(ComponentAlias, target_key=k8) if a.text == "Tan tail lamp cover")
            side = next(a for a in rows(ComponentAlias, target_key=k8) if a.text == "Side cap")
            r = admin.post(f"/admin/components/aliases/{tan.id}/redact")
            check(r.status_code == 200 and world() == base
                  and lists(["Tan tail lamp cover"], listed(r.json()["decided"])),
                  "one other name (Tan tail lamp cover): nothing else changed; its copies listed")
            admin.post(f"/admin/components/aliases/{side.id}/redact")
            check(
                rows(AuditEntry, id=own_id)[0].detail
                == "Inside cap trim replaced; Outside caption updated; [removed] swapped" and world() == base,
                "M1: its own case's history: whole phrases only; Oscar's \"Side cap swapped\" stays",
                rows(AuditEntry, id=own_id)[0].detail,
            )

            # A privacy edit takes the other names worded as a removed text
            # and those ticked; a synonym and a merged part stay.
            c9 = new_case(owner, "SZZ5020Z")
            k9 = add(owner, c9, "Kumar bumper cap", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{k9}/approve")
            admin.post("/admin/components/aliases", json={"target_key": k9, "text": "Bumper cap cover"})
            admin.post("/admin/components/aliases", json={"target_key": k9, "text": "Kumar Bumper-Cap"})
            c9b = new_case(other, "SZZ5021Z")
            km_ok = add(other, c9b, "Bumper cap moulding", side_rule="none", side=None)["component"]["key"]
            km_bad = add(other, c9b, "Kumar bumper caps", side_rule="none", side=None)["component"]["key"]
            admin.post(f"/admin/components/{km_ok}/merge", json={"into": k9})
            admin.post(f"/admin/components/{km_bad}/merge", json={"into": k9})
            bad = next(a.id for a in rows(ComponentAlias, target_key=k9) if a.source_key == km_bad)
            r = admin.post(f"/admin/components/{k9}/edit", json={"name": "Rear bumper end cap", "redact_old": True,
                                                                "prints_as": "Rear bumper end cap",
                                                                "redact_aliases": [bad]})
            names = {a.text.lower(): a.active for a in rows(ComponentAlias, target_key=k9)}
            check(
                r.status_code == 200 and world() == base
                and names.get("bumper cap cover") is True and names.get("bumper cap moulding") is True
                and rows(Component, key=km_ok)[0].name.lower() == "bumper cap moulding"
                and rows(Component, key=km_bad)[0].name == "[removed]" and "kumar bumper-cap" not in names,
                "L1: a privacy edit takes the other names worded so and those ticked; a synonym and a merged part stay",
                names,
            )
            r = admin.post(f"/admin/components/{k9}/edit", json={"name": "Rear bumper end cap trim",
                                                                "redact_old": True, "redact_aliases": [tan.id]})
            check(r.status_code == 400 and r.json().get("code") == "unknown_alias",
                  "L1: only this part's other names can be ticked", r.text[:200])

            # "Clear selected": only the ticked copies; the list closes.
            group = next(g for g in admin.get("/admin/components").json()["copies"] if g["version"] == vf)
            keep = next(i for i in group["items"] if i["kind"] == "history" and i["case_id"] == oscar_case)
            changed = next(i for i in group["items"] if i["kind"] == "line")
            ticked = [i["id"] for i in group["items"] if i["id"] != keep["id"]]
            db = SessionLocal()
            try:  # one copy changed since it was listed: not touched
                line = db.query(PastAnnexLine).filter(PastAnnexLine.case_ref == learn.case_ref(oscar_case),
                                                      PastAnnexLine.item == changed["text"]).first()
                line.item = "Aminah Mudflap (painted)"
                db.commit()
            finally:
                db.close()
            check(plain.post("/admin/components/copies/clear", json={"version": vf, "ids": ticked}).status_code == 403,
                  "Clear selected: admins only")
            check(admin.post("/admin/components/copies/clear", json={"version": vf, "ids": [10 ** 9]}).status_code
                  == 400, "Clear selected: a copy not on the list: 400")
            before_clear = version()
            r = admin.post("/admin/components/copies/clear", json={"version": vf, "ids": ticked})
            after = world()
            check(
                r.status_code == 200
                and not any(t.lower() == "aminah mudflap" for _, _, t in after["prices"])
                and ("[removed]", "[removed]", False) in after["book"]
                and "Aminah Mudflap (painted)" in after["lines"]
                and "Aminah Mudflap noted" in after["history"]
                and "Honda vezel: [removed] -> 150" in after["history"]
                and after["observations"].count("[removed]") == 1,
                "Clear selected: the ticked copies are cleared; the unticked one and a changed one stay",
                after,
            )
            check(
                [t for t in after["lines"] if "aminah" not in t.lower()]
                == [t for t in base["lines"] if "aminah" not in t.lower()]
                and [p for p in after["prices"] if "aminah" not in p[2].lower()]
                == [p for p in base["prices"] if "aminah" not in p[2].lower()],
                "Clear selected: nothing else of Oscar's changed",
            )
            check(not any(g["version"] == vf for g in admin.get("/admin/components").json()["copies"]),
                  "Clear selected: the list closes")
            d = rows(QueueDecision, version=version())[0]
            log = [e for e in rows(AuditEntry) if e.action == "component_copies_cleared"]
            check(
                version() == before_clear + 1 and d.action == "copies_cleared"
                and d.detail.get("cleared") == len(ticked) - 1 and d.detail.get("skipped") == 1
                and d.detail.get("kept") == 1 and not has_word("aminah", d.detail)
                and log and not has_word("aminah", [e.detail for e in log]),
                "Clear selected: a version-log entry and a history entry with counts only",
                (d.action, d.detail),
            )
            check(
                {c.status for c in rows(ComponentCopy, version=vf)} == {"cleared", "kept", "changed"}
                and all(c.fingerprint is None and c.spans is None for c in rows(ComponentCopy, version=vf)),
                "Clear selected: nothing of the texts is kept once decided",
            )
            check(admin.post("/admin/components/copies/clear", json={"version": vf, "ids": []}).status_code == 404,
                  "Clear selected: a closed list: 404")
            check(
                rows(ComponentCopy)
                and not any(has_word(w, [c.ref, c.component_key, c.kind, c.spans, c.status])
                            for c in rows(ComponentCopy) for w in ("siti", "aminah", "lim", "kumar", "tan", "ros")),
                "the copies table holds no text",
            )

        with _section("19"):
            print("\n19. review-3c-copies: own cases are the removed part's own; merged parts' cases and texts "
                  "are only listed")

            def case_world(rid: str) -> dict:
                """Everything of one case: its learned lines, the prices last
                set on it, its observations, history and accuracy row."""
                acc = rows(AiAccuracy, report_id=rid)
                return {
                    "lines": sorted(ln.item for ln in rows(PastAnnexLine, case_ref=learn.case_ref(rid))),
                    "prices": sorted((p.make, p.wording) for p in rows(UserPrice) if p.last_case_id == rid),
                    "observations": sorted(o.other_name or "" for o in rows(PartObservation, report_id=rid)),
                    "history": sorted(e.detail or "" for e in rows(AuditEntry, report_id=rid)),
                    "accuracy": acc[0].metrics if acc else None,
                }

            def owner_of(rid: str) -> str:
                return rows(Report, id=rid)[0].owner_id

            def add_prices(user_id: str, case_id: str, texts, *, shared: bool) -> None:  # noqa: F811
                """Remembered prices for two makes, under a model of this case's
                own (section 18's world holds the same wordings)."""
                db = SessionLocal()
                try:
                    for text in {normalise_item(t): t for t in texts}.values():
                        for make in ("Proton", "Perodua"):
                            db.add(UserPrice(user_id=user_id, make=make, model_key=f"m-{case_id}",
                                             item_key=normalise_item(text), wording=text, unit_price=150,
                                             last_case_id=case_id))
                    db.commit()
                finally:
                    db.close()

            def on_list(version: int, text: str, kinds=("line", "price", "history")) -> bool:
                found = listed(version)
                flat = " ".join(text.lower().split())
                return all(any(flat in " ".join(t.lower().split()) for t in found.get(k, [])) for k in kinds)

            # P1: Oscar's pending "Wind Deflector" merged into Olive's "Siti
            # Wind Deflector" (prints as "Wind deflector"); then removed.
            o1 = new_case(other, "SZZ6001Z")
            kp = add(other, o1, "Wind Deflector", side_rule="none", side=None)
            put_on(other, o1, kp["pick"])
            kp = kp["component"]["key"]
            sign_and_learn(o1, lines=["Wind deflector LH", "Rear wind deflector bracket"],
                           metrics={"annex_a": {"added_lines": ["Wind Deflector", "Rear wind deflector bracket"]}})
            add_prices(owner_of(o1), o1, ["Wind Deflector"], shared=False)
            add_history(o1, ["Wind Deflector fitted"])
            s1 = new_case(owner, "SZZ6002Z")
            ks = add(owner, s1, "Siti Wind Deflector", side_rule="none", side=None, prints_as="Wind deflector")
            put_on(owner, s1, ks["pick"])
            ks = ks["component"]["key"]
            admin.post(f"/admin/components/{ks}/approve")
            sign_and_learn(s1, lines=["Wind deflector clip"], others=["Wind deflector clip"])
            admin.post(f"/admin/components/{kp}/merge", json={"into": ks})
            before = case_world(o1)
            check(before["lines"] and before["prices"] and before["observations"] and before["history"],
                  "P1 (setup): Oscar's signed-off case: lines, prices, observation, history, accuracy", before)
            r, v1 = remove(ks)
            check(r.status_code == 200 and case_world(o1) == before,
                  "P1: removing a part with a merged duplicate: the merged part's case is unchanged (nothing ticked)",
                  case_world(o1))
            check(on_list(v1, "Wind Deflector"), "P1: and its copies are listed for ticking", listed(v1))
            own = case_world(s1)
            check(
                "Wind deflector clip" in own["lines"] and "wind deflector clip" in own["observations"]
                and not [t for t in own["lines"] if t.lower() == "wind deflector"]
                and any(t == "Wind deflector clip" for t in listed(v1).get("line", [])),
                "L1: in its own case only a line that IS the wording goes; Wind deflector clip stays (listed)",
                own,
            )

            # P6: Olive's "Siti Wind Deflector" (prints as "Wind deflector")
            # merged into Oscar's approved "Wind Deflector Visor"; the admin
            # removes that other name.
            o6 = new_case(other, "SZZ6003Z")
            kv = add(other, o6, "Wind Deflector Visor", side_rule="none", side=None)
            put_on(other, o6, kv["pick"])
            kv = kv["component"]["key"]
            admin.post(f"/admin/components/{kv}/approve")
            sign_and_learn(o6, lines=["Wind deflector", "Wind deflector clip"])
            add_prices(owner_of(o6), o6, ["Wind deflector"], shared=False)
            add_history(o6, ["Wind deflector fitted"])
            s6 = new_case(owner, "SZZ6004Z")
            k6s = add(owner, s6, "Siti Wind Deflector", side_rule="none", side=None, prints_as="Wind deflector")
            put_on(owner, s6, k6s["pick"])
            k6s = k6s["component"]["key"]
            sign_and_learn(s6, lines=["Siti Wind Deflector"])
            admin.post(f"/admin/components/{k6s}/merge", json={"into": kv})
            merged = next(a for a in rows(ComponentAlias, target_key=kv) if a.source_key == k6s)
            before6, olive6 = case_world(o6), case_world(s6)
            r = admin.post(f"/admin/components/aliases/{merged.id}/redact")
            v6 = r.json().get("decided")
            after_olive = case_world(s6)
            check(r.status_code == 200 and case_world(o6) == before6,
                  "P6: removing a merge's other name: every case of the target part is unchanged", case_world(o6))
            check(on_list(v6, "Wind deflector"), "P6: and the target's copies are listed", listed(v6))
            check(
                "Siti Wind Deflector" not in after_olive["lines"]
                and [t for t in after_olive["lines"] if t.lower() == "wind deflector"]
                and rows(Component, key=k6s)[0].name == "[removed]",
                "P6: the merged part's own case loses the removed name only; its plain wording stays (listed)",
                (olive6["lines"], after_olive["lines"]),
            )

            # P7: Oscar's pending "Sun Visor Strip" merged into Olive's "Kak Ros
            # Visor" (prints as "Sun visor strip"); a privacy edit, nothing ticked.
            o7 = new_case(other, "SZZ6005Z")
            kr = add(other, o7, "Sun Visor Strip", side_rule="none", side=None)
            put_on(other, o7, kr["pick"])
            kr = kr["component"]["key"]
            sign_and_learn(o7, lines=["Sun visor strip LH"])
            add_prices(owner_of(o7), o7, ["Sun Visor Strip"], shared=False)
            add_history(o7, ["Sun Visor Strip fitted", "Kak Ros Visor noted"])
            s7 = new_case(owner, "SZZ6006Z")
            kk = add(owner, s7, "Kak Ros Visor", side_rule="none", side=None, prints_as="Sun visor strip")
            put_on(owner, s7, kk["pick"])
            kk = kk["component"]["key"]
            admin.post(f"/admin/components/{kk}/approve")
            admin.post(f"/admin/components/{kr}/merge", json={"into": kk})
            before7 = case_world(o7)
            r = admin.post(f"/admin/components/{kk}/edit",
                           json={"name": "Side window visor", "prints_as": "Side window visor", "redact_old": True})
            alias7 = next(a for a in rows(ComponentAlias, target_key=kk) if a.source_key == kr)
            check(
                r.status_code == 200 and case_world(o7) == before7
                and rows(Component, key=kr)[0].name != "[removed]" and alias7.active and alias7.text != "[removed]",
                "P7: a privacy edit takes no merged part unticked; its person's case is unchanged",
                (case_world(o7), rows(Component, key=kr)[0].name),
            )
            found7 = listed(r.json()["decided"])
            check(on_list(r.json()["decided"], "Kak Ros Visor", kinds=("history",))
                  and not any("sun visor" in t.lower() for v in found7.values() for t in v),
                  "P7: the old name's copies are listed; the wording still the part's other name is not removed",
                  found7)

            # L2 and L3: two removals listing one history entry; a hyphenated copy.
            o8 = new_case(other, "SZZ6007Z")
            sign_and_learn(o8, lines=["Rosnah-Bumper-Lip"])
            shared_entry = add_history(o8, ["Rosnah Bumper Lip and Faridah Door Trim noted"])[0]
            hyphen_entry = add_history(o8, ["rosnah_bumper lip noted"])[0]
            versions = []
            for name in ("Rosnah Bumper Lip", "Faridah Door Trim"):
                c = new_case(owner, "SZZ6008Z")
                k = add(owner, c, name, side_rule="none", side=None)["component"]["key"]
                admin.post(f"/admin/components/{k}/approve")
                versions.append(remove(k)[1])
            first = listed(versions[0])
            check(
                "Rosnah-Bumper-Lip" in first.get("line", []) and "rosnah_bumper lip noted" in first.get("history", []),
                "L2: copies with hyphens or underscores are listed",
                first,
            )

            def items_of(version):
                group = next(g for g in admin.get("/admin/components").json()["copies"] if g["version"] == version)
                return group

            g1 = items_of(versions[0])
            tick = [i["id"] for i in g1["items"] if i["kind"] == "history"
                    and i["text"] == "Rosnah Bumper Lip and Faridah Door Trim noted"]
            admin.post("/admin/components/copies/clear", json={"version": versions[0], "ids": tick})
            g2 = items_of(versions[1])
            shared_item = [i for i in g2["items"] if i["kind"] == "history"]
            check(
                rows(AuditEntry, id=shared_entry)[0].detail == "[removed] and Faridah Door Trim noted"
                and [i["text"] for i in shared_item] == ["[removed] and Faridah Door Trim noted"]
                and not g2["gone"],
                "L3: after the first list clears it, the second list still has the entry, moved to its new text",
                (g2, rows(AuditEntry, id=shared_entry)[0].detail),
            )
            admin.post("/admin/components/copies/clear",
                       json={"version": versions[1], "ids": [i["id"] for i in shared_item]})
            check(
                rows(AuditEntry, id=shared_entry)[0].detail == "[removed] and [removed] noted"
                and rows(AuditEntry, id=hyphen_entry)[0].detail == "rosnah_bumper lip noted",
                "L3: the second clears its own phrase; an unticked entry stays",
                rows(AuditEntry, id=shared_entry)[0].detail,
            )
        with _section("20"):
            print("\n20. review-3c-invariant: own merge names, rolled-back merges, ticked texts on a removal")
            with TestClient(app) as una:
                sign_in(una, role="user", name="Una User")

                def entry_of(key: str) -> dict:
                    queue = admin.get("/admin/components").json()
                    return next(c for n in ("pending", "approved", "others") for c in queue.get(n) or []
                                if c["key"] == key)

                # M1 (PG2): merged, rolled back, privacy-edited, rolled back again.
                g1 = new_case(owner, "SZZ7001Z")
                kg = add(owner, g1, "Siti Bumper Lip", side_rule="none", side=None)["component"]["key"]
                g2 = new_case(other, "SZZ7002Z")
                kt = add(other, g2, "Bumper Lip Spoiler", side_rule="none", side=None)["component"]["key"]
                admin.post(f"/admin/components/{kt}/approve")
                v_before_merge = version()
                admin.post(f"/admin/components/{kg}/merge", json={"into": kt})
                v_merged = version()
                roll(v_before_merge)
                r = admin.post(f"/admin/components/{kg}/edit",
                               json={"name": "Lip Trim Strip", "prints_as": "Lip trim strip", "redact_old": True})
                roll(v_merged)
                own_merge = [a for a in rows(ComponentAlias) if a.source_key == kg]
                check(
                    r.status_code == 200 and own_merge and all(a.text == "[removed]" for a in own_merge)
                    and not has_word("siti", una.get("/library").json()),
                    "M1: a privacy edit takes the part's own merge name; a rollback brings it back to no search",
                    [(a.text, a.active) for a in own_merge],
                )

                # M2 (PD2): a rolled-back merge links nothing.
                d1 = new_case(other, "SZZ7003Z")
                ko = add(other, d1, "Mud Flap Guard", side_rule="none", side=None)["component"]["key"]
                d2 = new_case(owner, "SZZ7004Z")
                kol = add(owner, d2, "Siti Mudflap", side_rule="none", side=None)["component"]["key"]
                admin.post(f"/admin/components/{kol}/approve")
                v0 = version()
                admin.post(f"/admin/components/{ko}/merge", json={"into": kol})
                roll(v0)
                stale = next(a for a in rows(ComponentAlias) if a.source_key == ko and a.target_key == kol)
                offered = [t["text"] for t in entry_of(kol)["privacy_texts"]]
                r = admin.post(f"/admin/components/{kol}/edit",
                               json={"name": "Siti Mudflap Two", "redact_old": True, "redact_aliases": [stale.id]})
                check(r.status_code == 400 and r.json().get("code") == "unknown_alias"
                      and "Mud Flap Guard" not in offered,
                      "M2: a rolled-back merge's name is neither offered nor tickable", (r.text[:200], offered))
                r = admin.post(f"/admin/components/{kol}/redact", json={"texts": offered})
                oscar_part = rows(Component, key=ko)[0]
                check(
                    r.status_code == 200 and oscar_part.name == "Mud Flap Guard" and oscar_part.status == "pending"
                    and rows(ComponentAlias, id=stale.id)[0].text == "Mud Flap Guard"
                    and admin.post(f"/admin/components/{ko}/approve").status_code == 200,
                    "M2 (PD2): removing the old target leaves the un-merged part whole (it can still be approved)",
                    (oscar_part.name, oscar_part.status),
                )
                # PD: the same part since merged into Una's part.
                d3 = new_case(other, "SZZ7005Z")
                kp2 = add(other, d3, "Mud Flap Shield", side_rule="none", side=None)["component"]["key"]
                d4 = new_case(owner, "SZZ7006Z")
                kol2 = add(owner, d4, "Siti Mud Guard", side_rule="none", side=None)["component"]["key"]
                d5 = new_case(una, "SZZ7007Z")
                ku = add(una, d5, "Mudguard Flap", side_rule="none", side=None)["component"]["key"]
                admin.post(f"/admin/components/{kol2}/approve")
                admin.post(f"/admin/components/{ku}/approve")
                v1 = version()
                admin.post(f"/admin/components/{kp2}/merge", json={"into": kol2})
                roll(v1)
                admin.post(f"/admin/components/{kp2}/merge", json={"into": ku})
                r = admin.post(f"/admin/components/{kol2}/redact",
                               json={"texts": [t["text"] for t in entry_of(kol2)["privacy_texts"]]})
                live = [a for a in rows(ComponentAlias) if a.source_key == kp2 and a.target_key == ku]
                check(
                    r.status_code == 200 and live and live[0].active and live[0].text == "Mud Flap Shield"
                    and rows(Component, key=kp2)[0].name == "Mud Flap Shield"
                    and has_word("shield", una.get("/library").json()["aliases"]),
                    "M2 (PD): a third person's part keeps its live other name",
                    [(a.text, a.active) for a in live],
                )

                # "Remove for privacy" removes only the texts ticked (owner, 3 Dec).
                u1 = new_case(owner, "SZZ7008Z")
                kf = add(owner, u1, "Faizal Wind Deflector", side_rule="none", side=None, prints_as="Wind deflector")
                kf = kf["component"]["key"]
                admin.post(f"/admin/components/{kf}/approve")
                admin.post("/admin/components/aliases", json={"target_key": kf, "text": "Deflector shield"})
                u2 = new_case(una, "SZZ7009Z")
                put_on(una, u2, {"part": OTHER, "other_part_name": "Faizal Wind Deflector", "component_key": kf})
                sign_and_learn(u2, lines=["Wind deflector", "Faizal Wind Deflector"])
                una_id = rows(Report, id=u2)[0].owner_id
                db = SessionLocal()
                try:
                    for text in ("Wind deflector", "Faizal Wind Deflector"):
                        db.add(UserPrice(user_id=una_id, make="Honda", model_key="m-una", item_key=normalise_item(text),
                                         wording=text, unit_price=90, last_case_id=u2))
                    db.commit()
                finally:
                    db.close()
                offered = {t["text"]: t["kind"] for t in entry_of(kf)["privacy_texts"]}
                check(offered.get("Faizal Wind Deflector") == "name" and offered.get("Wind deflector") == "prints as"
                      and offered.get("Deflector shield") == "other name",
                      "the dialog offers its name, how it prints and its other names", offered)
                check(admin.post(f"/admin/components/{kf}/redact", json={"texts": []}).status_code == 400
                      and admin.post(f"/admin/components/{kf}/redact", json={"texts": ["Bonnet"]}).status_code == 400,
                      "at least one text, and only its own, must be ticked")
                v_before = version()
                r = admin.post(f"/admin/components/{kf}/redact", json={"texts": ["Faizal Wind Deflector"]})
                part = rows(Component, key=kf)[0]
                una_lines = sorted(ln.item for ln in rows(PastAnnexLine, case_ref=learn.case_ref(u2)))
                una_prices = sorted(p.wording for p in rows(UserPrice, user_id=una_id) if p.last_case_id == u2)
                shield = next(a for a in rows(ComponentAlias, target_key=kf) if a.text == "Deflector shield")
                check(
                    r.status_code == 200 and part.name == "[removed]" and part.firm_wording == "Wind deflector"
                    and part.status == "retired" and part.removed_at is not None
                    and "Wind deflector" in una_lines and "Faizal Wind Deflector" not in una_lines
                    and una_prices == ["Wind deflector"] and not shield.active,
                    "only the ticked name goes: Una's plain Wind deflector line and price stay; "
                    "an unticked other name is only switched off",
                    (part.name, part.firm_wording, una_lines, una_prices, shield.text, shield.active),
                )
                roll(v_before)
                check(
                    rows(Component, key=kf)[0].status == "retired"
                    and not rows(ComponentAlias, id=shield.id)[0].active
                    and admin.post(f"/admin/components/{kf}/approve").status_code == 409
                    and admin.post(f"/admin/components/{kf}/edit", json={"name": "Wind deflector trim"}).status_code
                    == 409
                    and not has_word("faizal", una.get("/library").json()),
                    "removed for privacy stays out: no rollback, approve or edit brings it back",
                )

                # Invariant L1, L2: in its own case only what IS a ticked wording.
                w1 = new_case(owner, "SZZ7010Z")
                kw = add(owner, w1, "Kumar Wind Spoiler", side_rule="none", side=None, prints_as="Wind spoiler assy")
                put_on(owner, w1, kw["pick"])
                kw = kw["component"]["key"]
                admin.post(f"/admin/components/{kw}/approve")
                sign_and_learn(w1, lines=["Wind spoiler assy clip"], others=["Wind spoiler"],
                               metrics={"annex_a": {"added_lines": ["Wind spoiler assy", "Wind spoiler assy clip"]}})
                r = admin.post(f"/admin/components/{kw}/redact",
                               json={"texts": ["Kumar Wind Spoiler", "Wind spoiler assy"]})
                acc = rows(AiAccuracy, report_id=w1)[0].metrics
                obs = sorted(o.other_name or "" for o in rows(PartObservation, report_id=w1))
                found = listed(r.json()["decided"])
                check(
                    "wind spoiler" in obs and acc["annex_a"]["added_lines"] == ["[removed]", "Wind spoiler assy clip"]
                    and "Wind spoiler assy clip" in found.get("line", [])
                    and any("Wind spoiler assy clip" in t for t in found.get("accuracy", [])),
                    "L1/L2: an accuracy note or observation that only shares words stays (listed when it holds "
                    "the wording)",
                    (obs, acc, found),
                )
                ids = [i["id"] for g in admin.get("/admin/components").json()["copies"]
                       if g["version"] == r.json()["decided"] for i in g["items"] if i["kind"] == "accuracy"]
                admin.post("/admin/components/copies/clear", json={"version": r.json()["decided"], "ids": ids})
                check(rows(AiAccuracy, report_id=w1)[0].metrics["annex_a"]["added_lines"]
                      == ["[removed]", "[removed] clip"],
                      "Clear selected on an accuracy note cuts the ticked phrase only")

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
