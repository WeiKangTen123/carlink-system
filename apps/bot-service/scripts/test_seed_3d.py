"""Step 3D, "Seed from the price book" (plans/2026-11-23-report-and-parts/
L-library-cycle.md F 3D, G8, C.4, D.6; app/parts/seed.py, GET / POST
/admin/components/seed) -- offline: TestClient, a scratch database and
storage, no AI call.

  1. the rules, no database: an item's id is a fingerprint (no text); the
     price book's own makes and models are refused in a name; a seed's 3D
     zones come from its main part;
  2. admins only: GET and POST refused to a plain account, to see-all
     staff and to anyone signed out;
  3. the view: the imported reports' wording keys grouped by main part --
     no core part's wording, no Carlink case's learned line, no side,
     number, make or model in a name; a name a check refuses is shown with
     its reason and not ticked;
  4. one click per group: each ticked item an APPROVED component, source
     "seed", no case, with its "seeded" queue_decisions row (the next
     version, before = retired) and history entry -- no text in either --
     and the other spellings as other names; in everyone's search; an
     unticked item stays offered; the admin's edits are checked as 3B's
     names are (a plate, a long number, a title, an e-mail, a make or model
     from the price book), all or nothing;
  5. idempotent: seeding a group twice adds nothing, nor after a rename;
  6. never evidence: counts_as_evidence / seed_keys; the queue's counts;
     no observation, accuracy row, price or price-book line written, the
     3B day's limit untouched;
  7. rollback through 3C's versions: out of search (retired, other names
     off) by new decisions, nothing deleted, not offered again; forward
     again puts them back;
  8. as any approved component (3C): a person can't add its name, a
     pending part merges into it, an other name is added to it, removal
     for privacy takes its texts out of the seed view and GET /library;
  9. deleting a case that uses a seed (and its own pending part) leaves
     every seed row as it was;
 10. prices and their stored keys untouched throughout; the AI's modules
     never read the seed or the components table.

    python scripts/test_seed_3d.py

Makes, models, references, plates and names are made up.
"""

import contextlib
import json
import re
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
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.parts import component_queue as Q  # noqa: E402
from app.parts import components as C  # noqa: E402
from app.parts import seed as S  # noqa: E402
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AiAccuracy,
    AuditEntry,
    BookPrice,
    Component,
    ComponentAlias,
    PartObservation,
    PastAnnexLine,
    QueueDecision,
    User,
    UserPrice,
)

PASSED = [0]
FAILURES: list[str] = []
OTHER = "Other / Not Listed"

# The made-up price book: four imported reports (two made-up models, so the
# price book's own model names are refused), and one Carlink case's learned
# line that must never be seeded.
BOOK = [
    ("CL 90001", "Honda", "Zentra", "Rear bumper side retainer LH", "Necessary"),
    ("CL 90001", "Honda", "Zentra", "Rear bumper side retainer RH", "Necessary"),
    ("CL 90001", "Honda", "Zentra", "Rear bumper clips", "Necessary"),
    ("CL 90001", "Honda", "Zentra", "Tail gate chrome strip", "Scratched"),
    ("CL 90001", "Honda", "Zentra", "Tail lamp LH", "Cracked"),
    ("CL 90001", "Honda", "Zentra", "Rear bumper fascia", "Torn"),
    ("CL 90002", "Honda", "Zentra", "Rear bumper side retainer L/H", "Necessary"),
    ("CL 90002", "Honda", "Zentra", "Tailgate chrome strip", "Scratched"),
    ("CL 90002", "Honda", "Zentra", "Rear bumper lower moulding (2 pcs)", "Scratched"),
    ("CL 90003", "Toyota", "Quorra", "Boot lid emblem QUORRA", "Necessary"),
    ("CL 90003", "Toyota", "Quorra", "Mr Testname door visor", "Scratched"),
    ("CL 90003", "Toyota", "Quorra", "Body panel joint sealer", "Necessary"),
    ("CL 90004", "Toyota", "Quorra", "Wheel nut x 4", "Necessary"),
    ("CL 90004", "Toyota", "Quorra", "Boot lid emblem", "Necessary"),
    ("CL 90004", "Toyota", "Quorra", "Tail gate chrome strip", "Scratched"),
    # Review-3d M4: the plural in two reports, the singular in one -- one part.
    ("CL 90002", "Honda", "Zentra", "Rear bumper clips", "Necessary"),
    ("CL 90003", "Toyota", "Quorra", "Rear bumper clip", "Necessary"),
    # Review-3d L1: an accent only -- one part, on purpose.
    ("CL 90003", "Toyota", "Quorra", "Door mouldíng", "Scratched"),
    ("CL 90004", "Toyota", "Quorra", "Door moulding", "Scratched"),
    # Review-3d M2 (b) and (c): a seed renamed for privacy, a person's part
    # of a price-book wording removed for privacy.
    ("CL 90004", "Toyota", "Quorra", "Bonnet insulator pad", "Necessary"),
    ("CL 90002", "Honda", "Zentra", "Wind deflector", "Scratched"),
]
# The price book's wordings no plain account or self-signup may read
# (review-3d H1): none is a core part's name.
BOOK_WORDS = ("side retainer", "bumper clip", "chrome strip", "lower moulding", "emblem", "joint seal",
              "door mould", "insulator pad", "deflector")
LEARNED = ("carlink:abc123", "Honda", "Zentra", "Learnedonly mudguard clip", "Necessary")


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


def table_dump(model) -> list:
    """Every row of a table as plain values (the snapshot a write is
    compared with)."""
    db = SessionLocal()
    try:
        cols = [c.name for c in model.__table__.columns]
        return sorted(
            (json.dumps({c: getattr(r, c) for c in cols}, sort_keys=True, default=str) for r in db.query(model)),
        )
    finally:
        db.close()


def library_rows() -> tuple:
    return table_dump(Component), table_dump(ComponentAlias), table_dump(QueueDecision)


def price_rows() -> tuple:
    return table_dump(PastAnnexLine), table_dump(UserPrice), table_dump(BookPrice)


def add_book() -> None:
    init_db()
    db = SessionLocal()
    try:
        for ref, make, model, item, cond in BOOK:
            db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=make, model=model,
                                 make_model_raw=f"{make} {model}", item=item, item_key=normalise_item(item),
                                 family=family_of(item), condition=cond, qty=1, workshop_est=100.0,
                                 adjusted_cost=90.0, origin="import", confirmed=True))
        ref, make, model, item, cond = LEARNED
        db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=make, model=model,
                             make_model_raw=f"{make} {model}", item=item, item_key=normalise_item(item),
                             family=family_of(item), condition=cond, qty=1, workshop_est=100.0,
                             adjusted_cost=90.0, origin="carlink", confirmed=False))
        # A person's remembered price and a shared price on a seeded wording:
        # never touched.
        db.add(UserPrice(user_id="u-price", make="Honda", model_key="zentra", item_key="rear bumper clips",
                         wording="Rear bumper clips", unit_price=12.0, last_case_id=None))
        db.add(BookPrice(make="Honda", model_key="zentra", item_key="tailgate chrome strip", wording="Tail gate chrome strip",
                         decision="update", unit_price=80.0, decided_by="admin", active=True))
        db.commit()
    finally:
        db.close()


def new_case(client, plate: str) -> str:
    r = client.post(
        "/reports",
        json={
            "draft": {
                "category": ["Vehicle Collision or Damage"],
                "description": "Rear-ended at a junction",
                "vehicle_info": {"plate_number": plate, "make": "Honda", "model": "Zentra"},
                "damage_summary": [{"part": "Rear Bumper", "damage_type": "Deformation", "condition": "Deformed"}],
            }
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def items_of(view: dict) -> dict[str, dict]:
    """{name: item} over every group (a removed one by its id)."""
    out = {}
    for g in view["groups"]:
        for it in g["items"]:
            out[it["name"] if it["name"] != C.REDACTED else it["id"]] = {**it, "group_key": g["key"]}
    return out


def has_text(value, *words) -> bool:
    text = json.dumps(value).lower()
    return any(w.lower() in text for w in words)


def self_signup() -> TestClient:
    """A real self-signup (POST /auth/signup): a plain "user" account, no ticks."""
    client = TestClient(app, base_url="https://carlink.test")
    r = client.post("/auth/signup", json={"username": "samsignup", "email": "samsignup@example.com",
                                          "password": "purple tiger lamp bicycle"},
                    headers={"X-Real-IP": "10.77.0.1"})
    assert r.status_code == 200, r.text
    return client


def lib_texts(lib: dict) -> set[str]:
    """Every name GET /library offers in search -- learned parts, other
    names, fittings and their other spellings -- as 3C compares texts (any
    case, spacing or punctuation)."""
    texts = [c["name"] for c in lib.get("learned", [])] + [a["text"] for a in lib.get("aliases", [])]
    for f in lib.get("fittings", []):
        texts += [f["name"]] + [a.get("text") for a in f.get("aliases") or []]
    return {Q._flat(t) for t in texts if t}


def seed_free(lib: dict, keys) -> tuple[bool, list]:
    """GET /library without a seed, an other name of one, a price-book
    wording or "source" (review-3d H1). (ok, what was found)."""
    keys = set(keys)
    found = [c["key"] for c in lib.get("learned", []) if c["key"] in keys or "source" in c]
    found += [a["text"] for a in lib.get("aliases", []) if a["target_key"] in keys]
    found += [w for w in BOOK_WORDS if has_text(lib, w)]
    found += ["fittings"] if lib.get("fittings") else []
    return not found and lib.get("staff") is False, found


# ============================================================ 1. the rules


def section_rules() -> None:
    print("\n1. the rules (no database)")
    sid = S.seed_id("rear bumper side retainer")
    check(
        re.fullmatch(r"[0-9a-f]{16}", sid) and sid == S.seed_id("rear bumper side retainer")
        and sid != S.seed_id("rear bumper clips"),
        "an item's id is a stable 16-hex fingerprint of its wording key, never the text",
        sid,
    )
    banned = {"zentra", "quorra"}
    check(S.model_problem(["Zentra bumper clip"], banned) is not None, "a model the price book holds is refused")
    check(S.model_problem(["ZENTRA emblem"], banned) is not None, "... in capitals too")
    check(S.model_problem(["Rear bumper clip", None], banned) is None, "a plain part name passes")
    core = C.library.load_core()
    comps = {c["key"]: c for c in core["components"]}
    known = C.known_zones(core)
    rb = S._zones(comps["rear-bumper"], "sided", known)
    check(rb["left"] == rb["right"] and rb["left"], "a sided seed under the rear bumper: the bumper on both sides", rb)
    tl = S._zones(comps["tail-lamp"], "sided", known)
    check(tl["left"] != tl["right"] and tl["left"] and tl["right"], "under a sided part: its left and right", tl)
    check(S._zones(comps["tail-lamp"], "none", known) == {"plain": None},
          "a side-less one under a sided part: no panel (none to choose)")
    check(S._zones(None, "none", known) == {"plain": None}, "with no main part: no panel")
    row_seed = Component(key="c-x", name="X", wording_key="x", firm_wording="X", source=C.SEED)
    row_person = Component(key="c-y", name="Y", wording_key="y", firm_wording="Y", source=C.PERSON)
    check(not C.counts_as_evidence(row_seed) and C.counts_as_evidence(row_person),
          "counts_as_evidence: a seed never, a person's component yes")


# ============================================================ the API


def main_section() -> None:
    C.DAILY_LIMIT = 1000
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    add_book()
    prices_before = price_rows()
    admin, owner, staff, anon = TestClient(app), TestClient(app), TestClient(app), TestClient(app)
    signup = self_signup()
    with admin, owner, staff, anon, signup:
        admin_id = sign_in(admin, role="admin", name="Ada Admin")
        sign_in(owner, role="user", name="Olive Owner")
        pat_id = sign_in(staff, role="user", name="Pat Plain", sees_all_cases=True, may_sign_off=True)
        plain = (("a plain account", owner), ("a self-signup", signup))

        with _section("2"):
            print("\n2. admins only")
            for who, client, code in (("a plain account", owner, 403), ("a self-signup", signup, 403),
                                      ("see-all staff", staff, 403), ("signed out", anon, 401)):
                r1 = client.get("/admin/components/seed")
                r2 = client.post("/admin/components/seed", json={"group": "rear-bumper", "items": [{"id": "x"}]})
                check(r1.status_code == code and r2.status_code == code,
                      f"{who}: GET and POST refused ({code})", (r1.status_code, r2.status_code))
            check(rows(Component) == [] and rows(QueueDecision) == [], "... and nothing was written")

        with _section("3"):
            print("\n3. the view")
            r = admin.get("/admin/components/seed")
            check(r.status_code == 200, "the admin opens the seed view", r.text[:200])
            view = r.json()
            items = items_of(view)
            groups = {g["key"]: g for g in view["groups"]}
            check(view["reports"] == 4, "the price book's imported reports: 4 (the learned case not one)",
                  view["reports"])
            check(
                {"Rear Bumper Side Retainer", "Rear Bumper Clips", "Rear Bumper Lower Moulding"}
                <= {it["name"] for it in groups.get("rear-bumper", {}).get("items", [])},
                "grouped by main part: the rear bumper's wordings under Rear Bumper",
                sorted(groups),
            )
            check(
                groups.get("rear-bumper", {}).get("name") == "Rear Bumper"
                and items.get("Tail Gate Chrome Strip", {}).get("group_key") == "boot-lid"
                and items.get("Boot Lid Emblem", {}).get("group_key") == "boot-lid"
                and items.get("Body Panel Joint Sealer", {}).get("group_key") == S.UNPLACED,
                "each group named by its part; one no rule places in its own group",
            )
            check(not any(k in items for k in ("Tail Lamp", "Rear Bumper", "Rear Bumper Fascia")),
                  "a core part's own wording is not offered (it is the core part)")
            check(not has_text(view, "learnedonly"), "a Carlink case's learned line is never seeded")
            names = " ".join(it["name"] for it in items.values())
            check(not re.search(r"\d|\b(LH|RH|L/H)\b|zentra|quorra", names, re.I),
                  "no number, side, make or model in any name", names)
            ret = items.get("Rear Bumper Side Retainer", {})
            check(
                ret.get("side_rule") == "sided" and ret.get("kind") == "fitting" and ret.get("reports") == 2
                and ret.get("prints_as") == "Rear bumper side retainer" and ret.get("state") == "new"
                and ret.get("ticked") is True,
                "an item: sided, a small fitting by its words, in 2 reports, prints in sentence case, ticked",
                ret,
            )
            garnish = items.get("Tail Gate Chrome Strip", {})
            check(
                [a["text"] for a in garnish.get("aliases", [])] == ["Tailgate chrome strip"]
                and garnish.get("prints_as_hatch") is None,
                "its other spelling in the price book is offered as an other name",
                garnish,
            )
            db = SessionLocal()
            try:
                facts = S._items(db, db.get(User, admin_id), C.library.load_core())[1]
                said = (S._alias_problem(db, "Rear bumper fascia", facts),
                        S._alias_problem(db, "Quorra chrome strip", facts),
                        S._alias_problem(db, "Tailgate chrome strip", facts))
            finally:
                db.close()
            check(
                bool(said[0]) and "already has" in said[0] and bool(said[1]) and said[2] is None,
                "an other name the library has, or a check refuses, is shown with why (left out by default)",
                said,
            )
            visor = next((it for n, it in items.items() if "Visor" in n), {})
            check(
                visor.get("problem") and "title" in visor["problem"].lower() and visor.get("ticked") is False,
                "a wording with a person's title and name: shown with the reason, not ticked",
                visor,
            )
            check(view["counts"]["new"] == len(items) and view["counts"]["seeded"] == 0,
                  "counts: all new, none seeded yet", view["counts"])
            # Review-3d M4: singular and plural are one part, the other wording
            # its other name (ticked unless a check refuses it).
            clips_item = items.get("Rear Bumper Clips", {})
            check(
                "Rear Bumper Clip" not in items and clips_item.get("reports") == 2
                and {"text": "Rear Bumper Clip", "why": S.SAME_PART, "problem": None} in clips_item.get("aliases", []),
                "plural and singular: ONE item (the one most reports wrote), the other its other name",
                clips_item,
            )
            # Review-3d L1: an accent only folds on purpose -- one item, so no
            # two items share an id.
            ids = [it["id"] for g in view["groups"] for it in g["items"]]
            mould = [it for g in view["groups"] for it in g["items"] if it["name"] == "Door Moulding"]
            check(
                len(ids) == len(set(ids)) and len(mould) == 1,
                "an accent-only difference: one item (both tidy to one name); every id unique",
                mould,
            )
            # Review-3d L4: a "front or rear" family is not placed.
            for name in ("Wheel Nut", "Door Moulding"):
                it = items.get(name, {})
                check(
                    it.get("group_key") == S.UNPLACED and it.get("parent_key") is None and it.get("area") is None,
                    f"{name}: belongs to front or rear (two main parts): not placed, no main part or area",
                    it,
                )
            # Review-3d H1: the price book's wordings reach staff only.
            for who, client in plain:
                ok, found = seed_free(client.get("/library").json(), set())
                check(ok, f"before seeding, {who}'s GET /library: no price-book wording, no fittings", found)
            check(staff.get("/library").json()["fittings"], "... while staff get them (2A, G9)")
            check(rows(Component) == [], "reading the view writes nothing")

        with _section("4"):
            print("\n4. one click per group")
            v0 = Q.current_version(SessionLocal())
            rb = groups["rear-bumper"]
            ticked = [{"id": it["id"]} for it in rb["items"] if it["ticked"]]
            r = admin.post("/admin/components/seed", json={"group": "rear-bumper", "items": ticked})
            body = r.json()
            check(r.status_code == 200 and body["decided"]["added"] == len(ticked) == 3,
                  "one click approves the group's ticked items (3)", r.text[:300])
            keys = body["decided"]["keys"]
            seeds = {c.key: c for c in rows(Component)}
            check(
                set(seeds) == set(keys)
                and all(c.status == "approved" and c.source == "seed" and c.created_case_id is None
                        and c.created_by == admin_id for c in seeds.values()),
                "each an APPROVED component, source seed, on no case",
            )
            decs = {d.component_key: d for d in rows(QueueDecision, action="seeded")}
            check(
                set(decs) == set(keys)
                and sorted(d.version for d in decs.values()) == list(range(v0 + 1, v0 + 4))
                and all(seeds[k].version_added == decs[k].version for k in keys),
                "each with its own seeded decision: the next library versions",
                sorted(d.version for d in decs.values()),
            )
            check(
                all(d.detail["before"]["status"] == "retired" and d.detail["after"]["status"] == "approved"
                    and d.detail["from"] == "price_book" and re.fullmatch(r"[0-9a-f]{16}", d.detail["seed"])
                    for d in decs.values()),
                "the decision: before = retired (not in the library), after = approved, the item's fingerprint",
            )
            check(not any(has_text(d.detail, "retainer", "clip", "moulding") for d in decs.values()),
                  "no name or wording in any decision")
            listed = [d for d in admin.get("/admin/components").json()["decisions"] if d["action"] == "seeded"]
            check(
                len(listed) == 1 and listed[0]["count"] == 3 and listed[0]["from_version"] == v0 + 1
                and listed[0]["version"] == v0 + 3 and listed[0]["reversible"] and listed[0]["component"] is None,
                "the queue's versions list the click as ONE line (seeded: 3, versions a-b), a 'roll back to here'",
                listed,
            )
            hist = [a for a in rows(AuditEntry) if a.action == "component_seeded"]
            check(len(hist) == 3 and not any(has_text(a.detail, "retainer", "clip", "moulding") for a in hist),
                  "a history entry each, with no name or wording", [a.detail for a in hist])
            retainer = next(c for c in seeds.values() if c.name == "Rear Bumper Side Retainer")
            check(
                retainer.side_rule == "sided" and retainer.kind == "fitting" and retainer.parent_key == "rear-bumper"
                and retainer.area == "rear" and retainer.zones.get("left") and retainer.firm_wording
                == "Rear bumper side retainer",
                "it carries its main part, area, 3D zone, kind, sides and wording",
                (retainer.zones, retainer.area),
            )
            lib = staff.get("/library").json()
            check(
                set(keys) <= {c["key"] for c in lib.get("learned", [])}
                and not any("source" in c for c in lib["learned"]),
                "in staff's search (GET /library learned) -- never said to be a seed",
            )
            clip_alias = [a for a in lib.get("aliases", []) if a["text"] == "Rear Bumper Clip"]
            check(clip_alias and clip_alias[0]["target_key"] in keys and clip_alias[0]["kind"] == "wording",
                  "the singular is the plural's other name (kind wording), in staff's search", clip_alias)
            for who, client in plain:
                ok, found = seed_free(client.get("/library").json(), keys)
                check(ok, f"after seeding, {who}'s GET /library: no seed, no other name of one, no price-book "
                          f"wording, no 'source' (review-3d H1)", found)

            # Review-3d M1: staff's waiting part worded as a seed's price-book
            # spelling (made before the seed exists: after, staff get a 409).
            pat_case = new_case(staff, "TST1005A")
            r = staff.post(f"/reports/{pat_case}/components", json={"name": "Tailgate chrome strip", "kind": "part",
                                                                    "side_rule": "none"})
            pat_part = r.json()["component"]["key"]
            r2 = staff.post(f"/reports/{pat_case}/damage-items", json={
                "part": OTHER, "other_part_name": "Tailgate Chrome Strip", "component_key": pat_part,
                "condition": "Cracked", "damage_type": "Crack"})
            check(r.status_code == 200 and r2.status_code == 200, "staff's case with a waiting 'Tailgate chrome strip'",
                  (r.text[:200], r2.text[:200]))

            # The boot lid: one edited, one with its other spelling, one unticked.
            bl = {it["name"]: it for it in groups["boot-lid"]["items"]}
            r = admin.post("/admin/components/seed", json={"group": "boot-lid", "items": [
                {"id": bl["Tail Gate Chrome Strip"]["id"]},
            ]})
            g = next(c for c in rows(Component) if c.name == "Tail Gate Chrome Strip")
            al = rows(ComponentAlias, target_key=g.key)
            check(
                r.status_code == 200 and [(a.text, a.kind, a.active) for a in al] == [("Tailgate chrome strip", "wording", True)]
                and al[0].version_added == g.version_added,
                "its other spelling becomes its other name (kind wording), in the same version",
                r.text[:300],
            )
            check(
                rows(QueueDecision, component_key=g.key)[0].detail.get("aliases") == [[al[0].id, False, True]],
                "... recorded on its decision, so a rollback switches it off",
            )
            spelling = {"text": "Tailgate chrome strip", "target_key": g.key, "kind": "wording"}
            check(
                spelling in staff.get("/library").json().get("aliases", [])
                and not any(spelling in c.get("/library").json().get("aliases", []) for _, c in plain),
                "and staff's search finds it by that spelling -- a plain account's and a self-signup's don't",
            )
            v = admin.get("/admin/components/seed").json()
            emblem = items_of(v)["Boot Lid Emblem"]
            check(emblem["state"] == "new" and emblem["ticked"],
                  "an item left unticked stays offered (ticked by default)")

            # The admin's edits are checked as 3B's names are; all or nothing.
            before = library_rows()
            bad_edits = [
                ({"name": "Zentra emblem"}, "bad_name", "a model the price book holds"),
                ({"name": "Emblem TST1234"}, "bad_name", "a run of digits (a plate)"),
                ({"name": "Mr Testname emblem"}, "bad_name", "a title and a name"),
                ({"name": "Emblem a@b.co"}, "bad_name", "an e-mail"),
                ({"prints_as": "QUORRA emblem"}, "bad_wording", "how it prints with a model"),
                ({"aliases": ["Anything else"]}, "unknown_alias", "an other name not from its list"),
                ({"name": "Rear Bumper Side Retainer"}, "component_exists", "a name the library has"),
                ({"kind": "gizmo"}, "bad_kind", "an unknown kind"),
            ]
            for edit, code, label in bad_edits:
                r = admin.post("/admin/components/seed", json={"group": "boot-lid", "items": [
                    {"id": emblem["id"], **edit}]})
                check(r.status_code in (400, 409) and r.json().get("code") == code, f"refused: {label} ({code})",
                      r.text[:200])
            r = admin.post("/admin/components/seed", json={"group": "rear-bumper", "items": [{"id": emblem["id"]}]})
            check(r.status_code == 400 and r.json().get("code") == "unknown_item", "an item of another group: 400")
            r = admin.post("/admin/components/seed", json={"group": "boot-lid", "items": []})
            check(r.status_code == 400 and r.json().get("code") == "choose_items", "nothing ticked: 400")
            r = admin.post("/admin/components/seed", json={"group": "no-such-part", "items": [{"id": "abc"}]})
            check(r.status_code == 404, "an unknown group: 404")
            unplaced = groups[S.UNPLACED]["items"]
            visor_id = visor["id"]
            vis_group = items_of(view)[visor["name"]]["group_key"]
            r = admin.post("/admin/components/seed", json={"group": vis_group, "items": [{"id": visor_id}]})
            check(r.status_code == 400 and r.json().get("code") == "bad_name",
                  "the item a check refuses, sent as it is: 400 with the reason", r.text[:200])
            check(library_rows() == before, "every refusal saved nothing")
            # All or nothing: a good item and a bad one in one click.
            sealer = next(it for it in unplaced if it["name"] == "Body Panel Joint Sealer")
            r = admin.post("/admin/components/seed", json={"group": S.UNPLACED, "items": [
                {"id": sealer["id"]}, {"id": sealer["id"]}]})
            check(r.status_code == 400 and library_rows() == before, "an item twice: 400, nothing saved")

            # An edit that passes: renamed, its old wording kept as an other
            # name only because the admin ticked it.
            r = admin.post("/admin/components/seed", json={"group": "boot-lid", "items": [
                {"id": emblem["id"], "name": "Boot lid badge", "prints_as": "Boot lid badge", "kind": "fitting",
                 "side_rule": "none", "aliases": ["Boot lid emblem"]}]})
            badge = next((c for c in rows(Component) if c.name == "Boot Lid Badge"), None)
            check(
                r.status_code == 200 and badge is not None and badge.firm_wording == "Boot lid badge"
                and badge.firm_wording_hatch == "Tail gate badge" and badge.kind == "fitting"
                and [a.text for a in rows(ComponentAlias, target_key=badge.key)] == ["Boot Lid Emblem"],
                "an edited item: its name, wording (and the tail-gate one), kind; the old wording only as ticked",
                r.text[:300],
            )
            r = admin.post("/admin/components/seed", json={"group": S.UNPLACED, "items": [
                {"id": sealer["id"], "name": "Body panel joint sealant"}]})
            sealant = next((c for c in rows(Component) if c.name == "Body Panel Joint Sealant"), None)
            check(
                r.status_code == 200 and sealant is not None and rows(ComponentAlias, target_key=sealant.key) == []
                and sealant.parent_key is None and sealant.zones == {"plain": None},
                "renamed and no other name ticked: none kept (a rename may be for what the wording held)",
            )
            # Review-3d L6 / N4: one click of Approve is one line of the
            # versions list (three clicks in a row: three lines), so the
            # versions before them stay listed, each a 'roll back to here'.
            saved = Q.VERSION_ROWS
            Q.VERSION_ROWS = 5
            try:
                decs = admin.get("/admin/components").json()["decisions"]
            finally:
                Q.VERSION_ROWS = saved
            check(
                [(d["action"], d["count"]) for d in decs] == [("seeded", 1)] * 3 + [("added", 1), ("seeded", 3)]
                and decs[-1]["from_version"] == v0 + 1 and decs[-1]["version"] == v0 + 3
                and all(d["reversible"] for d in decs if d["action"] == "seeded"),
                "5 lines list all 7 versions: one line per click (three clicks in a row by one admin: three "
                "lines), the oldest version still there",
                [(d["action"], d["from_version"], d["version"]) for d in decs],
            )

            def seed_states() -> dict:
                return {c.name: c.status for c in rows(Component) if c.source == "seed"}

            def roll_to(version: int):
                latest = admin.get("/admin/components").json()["admin_version"]
                return admin.post("/admin/components/rollback", json={"version": version, "expected_latest": latest})

            last_click, before_last, before_that = decs[0]["version"], decs[1]["version"], decs[2]["version"]
            r = roll_to(before_last)
            st = seed_states()
            check(
                r.status_code == 200 and st.get("Body Panel Joint Sealant") == "retired"
                and st.get("Boot Lid Badge") == "approved" and st.get("Tail Gate Chrome Strip") == "approved",
                "the last click undone alone: roll back to the line below it",
                (r.text[:200], st),
            )
            r = roll_to(before_that)
            st = seed_states()
            check(
                r.status_code == 200 and st.get("Boot Lid Badge") == "retired"
                and st.get("Tail Gate Chrome Strip") == "approved"
                and st.get("Rear Bumper Clips") == "approved",
                "and the click before it: its line's own rollback point",
                (r.text[:200], st),
            )
            r = roll_to(last_click)
            check(r.status_code == 200 and set(seed_states().values()) == {"approved"},
                  "forward again: every seed back", (r.text[:200], seed_states()))

        with _section("5"):
            print("\n5. idempotent")
            before = library_rows()
            r = admin.post("/admin/components/seed", json={"group": "rear-bumper", "items": ticked})
            check(r.status_code == 200 and r.json()["decided"]["added"] == 0
                  and r.json()["decided"]["skipped"] == 3 and library_rows() == before,
                  "the same group again: nothing added, nothing changed", r.text[:200])
            v = admin.get("/admin/components/seed").json()
            states = {it["name"]: it["state"] for it in items_of(v).values()}
            check(
                all(states.get(n) == "seeded" for n in ("Rear Bumper Side Retainer", "Rear Bumper Clips",
                                                        "Tail Gate Chrome Strip")),
                "they show as seeded, with their component",
                states,
            )
            r = admin.post(f"/admin/components/{retainer.key}/edit", json={"name": "Rear bumper end retainer"})
            v = admin.get("/admin/components/seed").json()
            it = items_of(v).get("Rear Bumper Side Retainer", {})
            check(
                r.status_code == 200 and it.get("state") == "seeded"
                and it.get("component", {}).get("name") == "Rear Bumper End Retainer",
                "renamed afterwards (3C edit): still seeded, never offered again",
                it,
            )
            before = library_rows()
            r = admin.post("/admin/components/seed", json={"group": "rear-bumper", "items": [{"id": it["id"]}]})
            check(r.status_code == 200 and r.json()["decided"]["added"] == 0 and library_rows() == before,
                  "and sending it again adds nothing")

        with _section("6"):
            print("\n6. never evidence")
            db = SessionLocal()
            try:
                sk = C.seed_keys(db)
                check(sk == {c.key for c in rows(Component) if c.source == "seed"} and len(sk) == 6,
                      "seed_keys: every seeded component (6)", len(sk))
            finally:
                db.close()
            rid = new_case(owner, "TST1001A")
            p = owner.post(f"/reports/{rid}/components", json={"name": "Rear diffuser fin", "kind": "part",
                                                               "side_rule": "none", "zone": "rear_bumper",
                                                               "parent_key": "rear-bumper"}).json()
            q = admin.get("/admin/components").json()
            seeds_q = [c for c in q["approved"] if c["source"] == "seed"]
            person_q = [c for c in q["pending"] if c["key"] == p["component"]["key"]]
            check(
                len(seeds_q) == 6 and all(c["evidence"] is False and c["uses"] == 0 and c["people"] == 0
                                          and c["makes"] == [] for c in seeds_q)
                and person_q and person_q[0]["evidence"] is True,
                "the queue: a seed is never evidence and has no uses, people or makes of its own; "
                "a person's is evidence",
            )
            # Review-3d L5: what 4B / 4D's counts must leave out -- the seeds,
            # and only them (a person's approved part stays in).
            r = admin.post(f"/admin/components/{p['component']['key']}/approve")
            db = SessionLocal()
            try:
                sk = C.seed_keys(db)
            finally:
                db.close()
            check(
                r.status_code == 200 and sk == {c.key for c in rows(Component) if c.source == "seed"}
                and len(sk) == 6 and p["component"]["key"] not in sk,
                "seed_keys after a person's part is approved: still exactly the 6 seeds, not that part",
                r.text[:200],
            )
            check(rows(PartObservation) == [] and rows(AiAccuracy) == [],
                  "seeding wrote no part observation and no AI accuracy row")
            obs = admin.get("/admin/observations/summary").json()
            check(obs["totals"]["cases"] == 0 and obs["by_part"] == [],
                  "'What people changed' counts nothing from seeds", obs["totals"])
            check(
                not [a for a in rows(AuditEntry) if a.user_id == admin_id and a.action == C.ADDED_ACTION],
                "no 3B 'added' entry: the admin's day's limit of new components is untouched",
            )
            check(price_rows() == prices_before,
                  "past_annex_lines, user_prices and book_prices unchanged (stored keys too)")

        with _section("7"):
            print("\n7. rollback through 3C's versions")
            seeded_versions = sorted(d.version for d in rows(QueueDecision, action="seeded"))
            first = seeded_versions[0]
            n_components = len(rows(Component))
            n_back = len(rows(QueueDecision, action="rolled_back"))
            latest = admin.get("/admin/components").json()["admin_version"]
            r = admin.post("/admin/components/rollback", json={"version": first - 1, "expected_latest": latest})
            n_back = len(rows(QueueDecision, action="rolled_back")) - n_back
            seeds = [c for c in rows(Component) if c.source == "seed"]
            wording = [a for a in rows(ComponentAlias) if a.kind == "wording"]
            lib = staff.get("/library").json()
            check(
                r.status_code == 200 and len(rows(Component)) == n_components
                and all(c.status == "retired" for c in seeds) and wording and not any(a.active for a in wording),
                "rolled back past the seeds: all retired, their other names off -- nothing deleted",
                r.text[:200],
            )
            check(
                not ({c.key for c in seeds} & {c["key"] for c in lib.get("learned", [])})
                and not any(a["kind"] == "wording" for a in lib.get("aliases", [])),
                "out of staff's search too",
            )
            check(any(d.action == "rolled_back" for d in rows(QueueDecision)), "by new decisions (rolled_back)")
            top = admin.get("/admin/components").json()["decisions"][0]
            check(
                n_back > 3 and top["action"] == "rolled_back" and top["count"] == n_back
                and top["to_version"] == first - 1 and top["version"] - top["from_version"] == n_back - 1,
                f"the undo of the whole seeding ({n_back} decisions) is ONE line of the versions list (review-3d N3)",
                (n_back, top),
            )
            v = admin.get("/admin/components/seed").json()
            it = items_of(v)
            check(
                it["Rear Bumper Clips"]["state"] == "seeded" and it["Rear Bumper Clips"]["component"]["status"]
                == "retired",
                "the seed view shows them seeded (retired), not offered again",
            )
            before = library_rows()
            r = admin.post("/admin/components/seed", json={"group": "rear-bumper", "items": ticked})
            check(r.json()["decided"]["added"] == 0 and library_rows() == before, "seeding again adds nothing")
            last_seed = seeded_versions[-1]
            latest = admin.get("/admin/components").json()["admin_version"]
            r = admin.post("/admin/components/rollback", json={"version": last_seed, "expected_latest": latest})
            seeds = {c.key: c for c in rows(Component) if c.source == "seed"}
            lib = staff.get("/library").json()
            check(
                r.status_code == 200 and all(c.status == "approved" for c in seeds.values())
                and all(a.active for a in rows(ComponentAlias) if a.kind == "wording")
                and set(seeds) <= {c["key"] for c in lib["learned"]},
                "forward again to the last seed: approved, other names on, in search",
                r.text[:200],
            )
            # Review-3d N3 with a small cap: every rollback one line, so the
            # oldest version stays listed though far more decisions were made.
            total = Q.current_version(SessionLocal())
            saved = Q.VERSION_ROWS
            Q.VERSION_ROWS = 15
            try:
                decs = admin.get("/admin/components").json()["decisions"]
            finally:
                Q.VERSION_ROWS = saved
            check(
                total >= 30 and decs[-1]["from_version"] == v0 + 1 and decs[0]["action"] == "rolled_back"
                and decs[0]["count"] > 3 and decs[1]["count"] == n_back,
                f"{total} versions in at most 15 lines, the oldest still there: each rollback is one line",
                (total, [(d["action"], d["from_version"], d["version"]) for d in decs]),
            )
            check(price_rows() == prices_before, "prices untouched by the rollbacks")

        with _section("8"):
            print("\n8. as any approved component (3C)")
            rid = new_case(owner, "TST1002A")
            clips = next(c for c in rows(Component) if c.name == "Rear Bumper Clips")
            r = staff.post(f"/reports/{pat_case}/components", json={"name": "Rear bumper clips", "kind": "fitting"})
            check(r.status_code == 409 and r.json().get("code") == "component_exists",
                  "staff can't add a seed's name: 'use it from the search'", r.text[:200])
            # Review-3d H1: the seed isn't in a plain account's search, so their
            # own part of that name is made (an admin merges it later) -- no
            # 409 tells them the price book has it.
            r = owner.post(f"/reports/{rid}/components", json={"name": "Rear bumper clips", "kind": "fitting",
                                                               "side_rule": "none"})
            mine = r.json().get("component") or {}
            check(r.status_code == 200 and mine.get("status") == "pending" and mine.get("key") != clips.key,
                  "a plain account adding a seed's name: their own waiting part", r.text[:200])
            p2 = owner.post(f"/reports/{rid}/components", json={"name": "Rear bumper clip set", "kind": "fitting",
                                                                "side_rule": "none", "zone": "rear_bumper",
                                                                "parent_key": "rear-bumper"}).json()
            r = admin.post(f"/admin/components/{p2['component']['key']}/merge", json={"into": clips.key})
            check(
                r.status_code == 200 and any(a.text == "Rear Bumper Clip Set" and a.kind == "merged" and a.active
                                             for a in rows(ComponentAlias, target_key=clips.key)),
                "a pending part merges into a seed (its name an other name of it)",
                r.text[:200],
            )
            got = owner.get(f"/reports/{rid}").json()
            check(
                "merged_into" not in (got.get("components") or {}).get(p2["component"]["key"], {})
                and clips.key not in json.dumps(got),
                "... a plain account's case gets no note pointing at the seed (review-3d H1): its row keeps its name",
            )
            r = admin.post("/admin/components/aliases", json={"target_key": clips.key, "text": "Bumper push pins",
                                                              "kind": "synonym"})
            check(r.status_code == 200, "an other name is added to a seed", r.text[:200])
            # A seed on a case: only where the saver and the case's owner are
            # staff (review-3d H1).
            now = rows(Component, key=retainer.key)[0].name  # the roll forward undid section 5's rename
            pick = {"part": OTHER, "other_part_name": f"{now} LH", "component_key": retainer.key,
                    "condition": "Cracked", "damage_type": "Crack"}
            r = owner.post(f"/reports/{rid}/damage-items", json=pick)
            items = r.json().get("damage_summary") or []
            check(
                r.status_code == 200 and len(items) == 2 and items[-1].get("other_part_name")
                and not items[-1].get("component_key"),
                "a plain account's pick of a seed: the row is kept, the seed's key dropped",
                r.text[:300],
            )
            r = admin.post(f"/reports/{rid}/damage-items", json=pick)
            check(r.status_code == 200 and not r.json()["damage_summary"][-1].get("component_key"),
                  "... and an admin's on that account's case (the case's owner never sees a seed)", r.text[:200])
            r = staff.post(f"/reports/{pat_case}/damage-items", json=pick)
            check(r.status_code == 200 and r.json()["damage_summary"][-1].get("component_key") == retainer.key,
                  "staff put a seed on their own case", r.text[:200])
            got = staff.get(f"/reports/{pat_case}").json()
            check(
                (got.get("components") or {}).get(retainer.key, {}).get("firm_wording") == "Rear bumper side retainer"
                and "source" not in got["components"][retainer.key],
                "... their case read has its wording (no 'source')",
            )
            # A wording a person's approved component already is: in the library.
            nut = owner.post(f"/reports/{rid}/components", json={"name": "Wheel nut", "kind": "fitting",
                                                                 "side_rule": "none"}).json()
            it = items_of(admin.get("/admin/components/seed").json())["Wheel Nut"]
            check(it["state"] == "new" and it["waiting"] == 1,
                  "a person's pending part of the same name: still offered, with 'waiting: 1' (merge it after)")
            admin.post(f"/admin/components/{nut['component']['key']}/approve")
            it = items_of(admin.get("/admin/components/seed").json())["Wheel Nut"]
            check(it["state"] == "in_library" and it["existing"]["key"] == nut["component"]["key"]
                  and not it["ticked"],
                  "once approved: 'in the library' as that part, not offered", it)
            before = library_rows()
            r = admin.post("/admin/components/seed", json={"group": it["group"], "items": [{"id": it["id"]}]})
            check(r.status_code == 200 and r.json()["decided"]["added"] == 0 and library_rows() == before,
                  "... and sending it adds nothing")
            # Staff's GET /library: the seeded wordings carry their component,
            # the singular folded into the plural too (review-3d M4).
            fits = {f["name"]: f for f in staff.get("/library").json()["fittings"]}
            check(
                fits.get("Rear bumper clips", {}).get("component_key") == clips.key
                and fits.get("Rear bumper clips", {}).get("component_status") == "approved"
                and fits.get("Rear bumper clip", {}).get("component_key") == clips.key
                and "component_key" not in fits.get("Mr Testname door visor", {"component_key": 1}),
                "staff's library: a seeded wording (and its singular) carries its component",
                sorted(fits),
            )

            # Review-3d M1: staff's waiting part worded exactly as the seed's
            # price-book spelling, merged into the seed as the page says.
            r = admin.post(f"/admin/components/{pat_part}/approve")
            check(r.status_code == 409 and r.json().get("code") == "component_exists",
                  "approving the waiting part: 409, the library has it -- merge it", r.text[:200])
            r = admin.post(f"/admin/components/{pat_part}/merge", json={"into": g.key})
            got = staff.get(f"/reports/{pat_case}").json()
            entry = (got.get("components") or {}).get(pat_part, {})
            q = admin.get("/admin/components").json()
            other = next((c for c in q["others"] if c["key"] == pat_part), {})
            check(
                r.status_code == 200 and entry.get("status") == "merged"
                and (entry.get("merged_into") or {}).get("key") == g.key
                and (other.get("merged_into") or {}).get("key") == g.key,
                "the SAME wording merged into the seed: the open case's 'An admin merged this into X' note, "
                "and the queue's target",
                (r.text[:200], entry, other.get("merged_into")),
            )
            # A self-signup's part of that wording merged into the seed: no
            # note, nothing of the seed on their case (review-3d H1).
            s_case = new_case(signup, "TST1006A")
            r = signup.post(f"/reports/{s_case}/components", json={"name": "Tailgate chrome strip", "kind": "part",
                                                                   "side_rule": "none"})
            s_part = (r.json().get("component") or {}).get("key")
            signup.post(f"/reports/{s_case}/damage-items", json={
                "part": OTHER, "other_part_name": "Tailgate Chrome Strip", "component_key": s_part,
                "condition": "Cracked", "damage_type": "Crack"})
            r2 = admin.post(f"/admin/components/{s_part}/merge", json={"into": g.key})
            got = signup.get(f"/reports/{s_case}").json()
            entry = (got.get("components") or {}).get(s_part, {})
            check(
                r.status_code == 200 and r2.status_code == 200 and entry.get("status") == "merged"
                and "merged_into" not in entry and "source" not in entry
                and not has_text(got, g.key, "Tail Gate Chrome Strip"),
                "a self-signup's part merged into the seed: their row keeps its own name, no note naming the seed",
                (r.text[:200], r2.text[:200], entry),
            )

            # Review-3d M2 (a): an other name removed for privacy stays out of
            # the seed view and staff's library -- its twins with it (the
            # merge names of the parts merged into the seed, worded the same).
            spelling = next(a for a in rows(ComponentAlias, target_key=g.key) if a.kind == "wording")
            r = admin.post(f"/admin/components/aliases/{spelling.id}/redact")
            v = admin.get("/admin/components/seed").json()
            lib = staff.get("/library").json()
            fits = {f["name"]: f for f in lib["fittings"]}
            twins = [a for a in rows(ComponentAlias, target_key=g.key) if a.kind in ("wording", "merged")]
            check(
                r.status_code == 200 and not has_text(v, "tailgate") and "tailgate chrome strip" not in lib_texts(lib)
                and fits.get("Tail gate chrome strip", {}).get("component_key") == g.key
                and twins and all(a.text == C.REDACTED and not a.active for a in twins)
                and all(C.is_removed(rows(Component, key=k)[0]) for k in (pat_part, s_part)),
                "an other name removed for privacy: gone from the seed view, staff's fittings and search, with "
                "its twins (the parts merged under it go whole, as 3C's merge names do)",
                (r.text[:200], [(a.kind, a.text, a.active) for a in twins]),
            )

            # Review-3d M3: removing a seed used on a case clears no remembered
            # price and no learned line by itself -- they are listed.
            r = staff.post(f"/reports/{pat_case}/damage-items", json={
                "part": OTHER, "other_part_name": "Tail Gate Chrome Strip", "component_key": g.key,
                "condition": "Cracked", "damage_type": "Crack"})
            check(r.status_code == 200 and r.json()["damage_summary"][-1].get("component_key") == g.key,
                  "the seed on staff's case", r.text[:200])
            from app.parts.learn import case_ref

            db = SessionLocal()
            try:
                db.add(UserPrice(user_id=pat_id, make="Honda", model_key="zentra", item_key="tail gate chrome strip",
                                 wording="Tail gate chrome strip", unit_price=70.0, last_case_id=pat_case))
                db.add(PastAnnexLine(case_ref=case_ref(pat_case), source_file="", plate="", make="Honda",
                                     model="Zentra", make_model_raw="Honda Zentra", item="Tail gate chrome strip",
                                     item_key="tail gate chrome strip", family=family_of("Tail gate chrome strip"),
                                     condition="Scratched", qty=1, workshop_est=80.0, adjusted_cost=70.0,
                                     origin="carlink", confirmed=True))
                db.commit()
            finally:
                db.close()
            prices_before = price_rows()
            card = next(c for c in admin.get("/admin/components").json()["approved"] if c["key"] == g.key)
            ticks = [t["text"] for t in card["privacy_texts"]]
            r = admin.post(f"/admin/components/{g.key}/redact", json={"texts": ticks})
            copies = [(i["kind"], i["text"]) for grp in admin.get("/admin/components").json()["copies"]
                      if grp["component_key"] == g.key for i in grp["items"]]
            check(
                r.status_code == 200 and price_rows() == prices_before
                and ("price", "Tail gate chrome strip") in copies and ("line", "Tail gate chrome strip") in copies
                and ("shared_price", "Tail gate chrome strip") in copies,
                "removing a seed: its case's remembered price and learned line stay, listed with the shared price "
                "for the admin to tick (nothing cleared by itself)",
                (r.text[:200], ticks, copies),
            )
            v = admin.get("/admin/components/seed").json()
            fits = staff.get("/library").json()["fittings"]
            check(
                not has_text(v, "chrome strip") and not has_text(fits, "chrome strip")
                and any(it.get("component", {}) and it["component"].get("removed") for it in items_of(v).values()),
                "removed for privacy: its texts gone from the seed view and staff's library, still not offered",
            )

            # Review-3d M2 (b): a privacy rename of a seed -- the old wording
            # stays out of the seed view and staff's library.
            pad = items_of(admin.get("/admin/components/seed").json())["Bonnet Insulator Pad"]
            r = admin.post("/admin/components/seed", json={"group": pad["group"], "items": [{"id": pad["id"]}]})
            pad_key = r.json()["decided"]["keys"][0]
            r = admin.post(f"/admin/components/{pad_key}/edit", json={
                "name": "Bonnet underside pad", "prints_as": "Bonnet underside pad", "redact_old": True})
            v = admin.get("/admin/components/seed").json()
            done = [it for it in items_of(v).values() if (it.get("component") or {}).get("key") == pad_key]
            check(
                r.status_code == 200 and not has_text(v, "insulator pad")
                and not has_text(staff.get("/library").json(), "insulator pad")
                and len(done) == 1 and done[0]["name"] == C.REDACTED
                and done[0]["component"]["name"] == "Bonnet Underside Pad",
                "a seed renamed for privacy: its old wording gone from the seed view (seeded as the new name) and "
                "staff's library",
                (r.text[:200], done),
            )

            # Review-3d M2 (c): a person's part removed for privacy -- the price
            # book's same wording is never offered (it would put the text back).
            it = items_of(admin.get("/admin/components/seed").json()).get("Wind Deflector", {})
            check(it.get("state") == "new" and it.get("ticked"), "the price book's 'Wind deflector': new, ticked")
            wd = owner.post(f"/reports/{rid}/components", json={"name": "Wind deflector", "kind": "part",
                                                                "side_rule": "none"}).json()["component"]["key"]
            r = admin.post(f"/admin/components/{wd}/redact", json={"texts": ["Wind Deflector"]})
            v = admin.get("/admin/components/seed").json()
            gone = [it for it in items_of(v).values() if it["state"] == "removed"]
            check(
                r.status_code == 200 and len(gone) == 1 and gone[0]["id"] == it["id"]
                and gone[0]["name"] == C.REDACTED and not gone[0]["ticked"] and not has_text(v, "deflector")
                and v["counts"]["removed"] == 1,
                "a person's part of that wording removed for privacy: the item shows 'removed', no text, unticked",
                (r.text[:200], gone),
            )
            before = library_rows()
            r = admin.post("/admin/components/seed", json={"group": gone[0]["group"], "items": [{"id": gone[0]["id"]}]})
            check(r.status_code == 200 and r.json()["decided"]["added"] == 0 and library_rows() == before,
                  "... sent anyway: nothing added", r.text[:200])
            check(not has_text(staff.get("/library").json(), "deflector"), "... and staff's library leaves it out")

            # Review-3d N2: a removal keeps a print only for a wording the
            # price book holds -- never a hash of a person's own text.
            def prints_now() -> set:
                db = SessionLocal()
                try:
                    return Q.removed_prints(db)
                finally:
                    db.close()

            wd_dec = next(d for d in rows(QueueDecision, component_key=wd) if d.action == "redacted")
            check(wd_dec.detail.get("removed_prints") == [Q._book_print("Wind deflector")],
                  "removing a price-book wording keeps its print (a hash of the book's wording, no text)",
                  wd_dec.detail)
            kp = owner.post(f"/reports/{rid}/components", json={"name": "Kapow bonnet scoop", "kind": "part",
                                                                "side_rule": "none"}).json()["component"]["key"]
            cards = admin.get("/admin/components").json()["pending"]
            book_texts = {c["name"]: c.get("book_texts") for c in cards}
            check(
                book_texts.get("Kapow Bonnet Scoop") == [] and book_texts.get("Rear Bumper Clips") == ["Rear Bumper Clips"],
                "the queue card says which of a part's texts are price-book wordings (review-3d N1: the dialogs warn)",
                book_texts,
            )
            before = prints_now()
            r = admin.post(f"/admin/components/{kp}/redact", json={"texts": ["Kapow Bonnet Scoop"]})
            kp_dec = next(d for d in rows(QueueDecision, component_key=kp) if d.action == "redacted")
            check(
                r.status_code == 200 and "removed_prints" not in kp_dec.detail and prints_now() == before
                and not has_text([d.detail for d in rows(QueueDecision)], "kapow"),
                "removing a text the price book doesn't hold: no print and no text kept anywhere (review-3d N2)",
                (r.text[:200], kp_dec.detail),
            )
            check(price_rows() == prices_before, "the price book's lines and prices stay")

        with _section("9"):
            print("\n9. deleting a case")
            before = library_rows()
            seeds_before = [c for c in before[0] if '"source": "seed"' in c]
            rid = new_case(owner, "TST1003A")
            p3 = owner.post(f"/reports/{rid}/components", json={"name": "Rear tow eye cap", "kind": "part",
                                                                "side_rule": "none", "zone": "rear_bumper",
                                                                "parent_key": "rear-bumper"}).json()
            owner.post(f"/reports/{rid}/damage-items", json={
                "part": OTHER, "other_part_name": "Rear Bumper Clips", "component_key": clips.key,
                "condition": "Cracked", "damage_type": "Crack"})
            r = admin.delete(f"/reports/{rid}")
            after = library_rows()
            check(
                r.status_code == 200 and rows(Component, key=p3["component"]["key"]) == []
                and [c for c in after[0] if '"source": "seed"' in c] == seeds_before,
                "the case's own pending part goes with it; every seed row is exactly as it was",
                r.text[:200],
            )
            seed_keys = {c.key for c in rows(Component) if c.source == "seed"}
            check(
                [a for a in after[1] if any(k in a for k in seed_keys)]
                == [a for a in before[1] if any(k in a for k in seed_keys)]
                and [d for d in after[2] if any(k in d for k in seed_keys)]
                == [d for d in before[2] if any(k in d for k in seed_keys)],
                "... and so are their other names and decisions",
            )

        with _section("10"):
            print("\n10. prices and the AI")
            check(price_rows() == prices_before,
                  "past_annex_lines, user_prices, book_prices: the same rows, the same stored keys")
            ai_dirs = [HERE.parent / "app" / d for d in ("ai", "intake")]
            readers = [
                str(p.relative_to(HERE.parent)) for d in ai_dirs for p in d.rglob("*.py")
                if re.search(r"parts\.seed|parts import seed|parts\.components|parts import components|Component\b",
                             p.read_text(encoding="utf-8"))
            ]
            check(not readers, "no AI or intake module reads the seed, the components or their table", readers)


def main() -> int:
    for fn in (section_rules, main_section):
        try:
            fn()
        except Exception as exc:
            FAILURES.append(f"crashed: {exc}")
            traceback.print_exc()
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for label in FAILURES:
        print(f"  FAIL {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
