"""A chat redraft keeps the car's make, model, year and colour the AI read
before, when its new answer leaves them empty (flow._carry_over_vehicle).

Seen on staging (19 Dec 2026, a staff Telegram chat): the first draft's car
line had the make and model; the reporter then wrote that the damage was on
the other side, and the redraft's summary showed only "Honda (SUV)" -- the
model was gone. The reporter never typed the make or model: they come only
from the AI's read of the photos, and a redraft is a fresh read that is told
the plate, the time, the place and the damage as known facts, not the car.
The prompt says "never guess a model you cannot actually read", so a re-read
may leave it out, and nothing put the earlier read's value back.

Checked here with a fake AI (no AI call), through the real build_draft and
summarize:

  1. the staging case: the redraft's empty model is the earlier read's
     again, in the draft, the AI's own draft (so the Review step doesn't
     take it for a person's) and the chat summary; colour and year too;
  2. a value the new read gives always wins, and a read of another car (a
     different make or model) takes nothing from the earlier one;
  3. words this round about the fact (its cue words, the earlier value
     named, "wrong car") let the empty answer stand;
  4. never invented: not on a first draft, not when the earlier draft had
     none; photos added with no words carry it too.

    python scripts/test_redraft_keeps_vehicle.py
"""
import os
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("STORAGE_DIR", tempfile.mkdtemp(prefix="redraft-vehicle-test-"))

from app.ai.keys import AiActor  # noqa: E402
import app.conversation.flow as flow  # noqa: E402
from app.reports.review import person_confirmed  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft, VehicleInfo  # noqa: E402

# build_draft needs to know who pays; the fake below never looks.
ACTOR = AiActor.cli()
FAILURES: list[str] = []
# Made-up case: a test plate, a common make and model.
PLATE = "TST 1214"
SIDE_FIX = "wrong side, the damage is on the other side. it's the RIGHT side"


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


def car(**fields) -> VehicleInfo:
    return VehicleInfo(**{"plate_number": PLATE, **fields})


def previous_draft(vehicle: VehicleInfo) -> SecurityIncidentDraft:
    """The draft under review: the first read's car, one damaged part."""
    return SecurityIncidentDraft(
        description="The car was hit while parked.", severity_level="Moderate",
        damaged_parts=["Left Front Door"], vehicle_info=vehicle,
        damage_summary=[DamageSummaryItem(part="Left Front Door", damage_type="Dent", severity="Moderate",
                                          photo_reference="P01", ai_confidence="High")],
    )


FIRST_CAR = dict(make="Honda", model="HR-V", body_type="SUV", color="White", year="2019")


def session(words: list[str], vehicle: VehicleInfo | None = None, **over):
    base = dict(
        description="The car was hit while parked.", pending_edits=list(words), drafted_edits=0,
        incident_datetime="2026-12-18 09:30", location="Test Carpark", vehicle_plate=PLATE,
        damaged_side="Left", photo_paths=["p1.jpg"], drafted_photos=1,
        draft=previous_draft(vehicle or car(**FIRST_CAR)) if vehicle is not False else None,
    )
    base.update(over)
    return types.SimpleNamespace(**base)


def reread(**vehicle):
    """The redraft's AI answer: the damage moved to the right, and the car
    as given (fields left out are empty, as the model leaves them)."""
    def _call(description, photo_paths, known_facts=None, **_kw):
        return SecurityIncidentDraft(
            description="The car was hit while parked.", severity_level="Moderate",
            damaged_parts=["Right Front Door"], vehicle_info=VehicleInfo(**vehicle),
            damage_summary=[DamageSummaryItem(part="Right Front Door", damage_type="Dent", severity="Moderate",
                                              photo_reference="P01", ai_confidence="High")],
        )
    return _call


def redraft(words: list[str], answer, **session_over):
    s = session(words, **session_over)
    with mock.patch.object(flow, "draft_report", answer):
        return flow.build_draft("The car was hit while parked.\n" + "\n".join(words), list(s.photo_paths), s,
                                actor=ACTOR)


def vehicle_of(result) -> dict:
    v = result.draft.vehicle_info
    return {k: getattr(v, k) for k in ("make", "model", "year", "color", "body_type")} if v else {}


def main() -> int:
    print("1. the staging case: a side correction, the re-read leaves the model out")
    result = redraft([SIDE_FIX], reread(make="Honda", body_type="SUV"))
    got = vehicle_of(result)
    check(got["make"] == "Honda" and got["model"] == "HR-V", "the model the first read gave is kept", got)
    check(got["color"] == "White" and got["year"] == "2019", "...and its colour and year, the re-read empty on them",
          got)
    check(got["body_type"] == "SUV", "...the body type as before", got)
    head = result.summary_text.splitlines()[0]
    check("Honda HR-V (SUV)" in head and PLATE in head, "the chat summary's car line: make, model and body type",
          head)
    ai_v = result.ai_draft.get("vehicle_info") or {}
    check(ai_v.get("model") == "HR-V" and ai_v.get("make") == "Honda",
          "the AI's own draft has it too (the earlier read's: the AI's, not a person's)", ai_v)
    check(not person_confirmed(result.draft.model_dump(), result.ai_draft, "vehicle_info.model"),
          "...so the Review step doesn't count the model as a person's ('you')")
    check([i.part for i in result.draft.damage_summary] == ["Right Front Door"],
          "the side correction itself still applies", [i.part for i in result.draft.damage_summary])

    result = redraft([SIDE_FIX], reread())
    check(vehicle_of(result)["make"] == "Honda" and vehicle_of(result)["model"] == "HR-V",
          "a re-read with no car at all: make and model kept", vehicle_of(result))
    result = redraft([SIDE_FIX], lambda *a, **k: SecurityIncidentDraft(description="x", vehicle_info=None))
    check(vehicle_of(result).get("model") == "HR-V" and result.draft.vehicle_info.plate_number == PLATE,
          "a re-read with no vehicle_info: kept, beside the typed plate", vehicle_of(result))

    print("\n2. what the new read gives wins; another car takes nothing")
    result = redraft([SIDE_FIX], reread(make="Honda", model="HR-V", color="Silver"))
    check(vehicle_of(result)["color"] == "Silver", "a colour the re-read gives replaces the earlier one",
          vehicle_of(result))
    result = redraft([SIDE_FIX], reread(make="Honda", model="Vezel"))
    got = vehicle_of(result)
    check(got["model"] == "Vezel" and got["color"] is None and got["year"] is None,
          "a different model read: that model, and nothing of the earlier car's", got)
    result = redraft([SIDE_FIX], reread(make="Toyota"))
    got = vehicle_of(result)
    check(got["make"] == "Toyota" and got["model"] is None and got["color"] is None,
          "a different make read: never 'Toyota HR-V', nothing carried", got)
    result = redraft([SIDE_FIX], reread(model="HR-V"))
    check(vehicle_of(result)["make"] == "Honda", "the same model, the make left out: the make kept",
          vehicle_of(result))
    result = redraft([SIDE_FIX], reread(make="HONDA", model="hrv"))
    got = vehicle_of(result)
    check(got["make"] == "HONDA" and got["model"] == "hrv" and got["color"] == "White",
          "the same car written another way is the same car (its own spelling kept)", got)

    print("\n3. words about the fact: the empty answer stands")
    for words, gone, kept, label in (
        ("the model is wrong", {"model"}, {"make", "color", "year"}, "'the model is wrong'"),
        ("it's not a HRV", {"model"}, {"make", "color"}, "the earlier model named ('not a HRV')"),
        ("it's not a Honda", {"make", "model"}, {"color"}, "the earlier make named: neither make nor model"),
        ("the colour is wrong", {"color"}, {"make", "model"}, "'the colour is wrong'"),
        ("warna salah", {"color"}, {"make", "model"}, "Malay 'warna'"),
        ("it's not white", {"color"}, {"make", "model"}, "the earlier colour named"),
        ("wrong year", {"year"}, {"make", "model"}, "'wrong year'"),
        ("wrong car", {"make", "model", "color", "year"}, set(), "'wrong car': nothing"),
        ("this is not my car", {"make", "model", "color", "year"}, set(), "'not my car': nothing"),
    ):
        got = vehicle_of(redraft([words], reread()))
        check(all(got[k] is None for k in gone) and all(got[k] for k in kept),
              f"{label}: {', '.join(sorted(gone))} left empty", got)
    got = vehicle_of(redraft(["the brand is wrong"], reread()))
    check(got["make"] is None and got["model"] is None, "'the brand is wrong': make and model left empty", got)
    got = vehicle_of(redraft(["make sure the right side is listed"], reread()))
    check(got["make"] == "Honda" and got["model"] == "HR-V", "'make sure ...' is not about the make", got)
    got = vehicle_of(redraft(["the other car hit my right side"], reread()))
    check(got["model"] == "HR-V", "'the other car hit ...' is not 'wrong car'", got)
    got = vehicle_of(redraft(["the model is wrong", SIDE_FIX], reread(), drafted_edits=1))
    check(got["model"] == "HR-V", "words from an earlier round don't count (that round's draft still had it)", got)

    print("\n4. never invented")
    result = redraft([], reread(make="Honda"), vehicle=False, pending_edits=[])
    check(vehicle_of(result)["model"] is None, "a first draft: the AI's answer as it is", vehicle_of(result))
    got = vehicle_of(redraft([SIDE_FIX], reread(make="Honda"), vehicle=car(make="Honda", body_type="SUV")))
    check(got["model"] is None and got["color"] is None, "the earlier draft had no model: none made up", got)
    got = vehicle_of(redraft([], reread(make="Honda"), pending_edits=[], photo_paths=["p1.jpg", "p2.jpg"]))
    check(got["model"] == "HR-V", "photos added with no words: kept", got)

    print()
    if FAILURES:
        print(f"  {len(FAILURES)} FAILED")
        for f in FAILURES:
            print(f"    - {f}")
        return 1
    print("  all redraft-keeps-vehicle checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
