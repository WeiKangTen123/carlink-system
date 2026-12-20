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
  2. a value the new read gives always wins, and a read that may be of
     another car (a make, model, colour or body type given differently)
     takes nothing from the earlier one (PR #127 review L2);
  3. words this round about the car at all -- a fact's words, its type, its
     details, an earlier value or a word of it named, or a car or party
     word with a word that denies or points elsewhere (whose car it is) --
     put nothing back: the read's answer stands, as on master (review M1,
     M2, L1, L3, round 2 R2-M1; one line per phrase). Broad on purpose: "the
     other car hit my right side" puts nothing back too; the side, time,
     plate and insurer corrections with no car word still keep it; the
     party words' plural too ("the other parties'", small batch 11), with
     a timing check on long near-misses;
  4. a car-type tap the carried model's catalogue type would undo (review
     M1): nothing put back;
  5. never invented: not on a first draft, not when the earlier draft had
     none; photos added with no words carry it too.

    python scripts/test_redraft_keeps_vehicle.py
"""
import os
import sys
import tempfile
import time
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

    print("\n2. what the new read gives wins; a read that may be of another car takes nothing")
    result = redraft([SIDE_FIX], reread(make="Honda", model="HR-V", color="Silver"))
    got = vehicle_of(result)
    check(got["color"] == "Silver" and got["year"] is None,
          "a colour the re-read gives replaces the earlier one, and nothing else is put back (L2)", got)
    result = redraft([SIDE_FIX], reread(make="Honda", model="Vezel"))
    got = vehicle_of(result)
    check(got["model"] == "Vezel" and got["color"] is None and got["year"] is None,
          "a different model read: that model, and nothing of the earlier car's", got)
    result = redraft([SIDE_FIX], reread(make="Toyota"))
    got = vehicle_of(result)
    check(got["make"] == "Toyota" and got["model"] is None and got["color"] is None,
          "a different make read: never 'Toyota HR-V', nothing carried", got)
    got = vehicle_of(redraft([], reread(color="Blue"), pending_edits=[], photo_paths=["p1.jpg", "p2.jpg"]))
    check(got["make"] is None and got["model"] is None and got["color"] == "Blue",
          "a different colour read (photos added, no words): the colour, no make or model put back (L2)", got)
    got = vehicle_of(redraft([SIDE_FIX], reread(make="Honda", body_type="Sedan")))
    check(got["model"] is None and got["color"] is None and got["body_type"] == "Sedan",
          "a different body type read: nothing put back (L2)", got)
    for word in ("Crossover", "compact SUV", "Other"):
        got = vehicle_of(redraft([SIDE_FIX], reread(make="Honda", body_type=word)))
        check(got["model"] == "HR-V" and got["color"] == "White" and got["body_type"] == "SUV",
              f"the read's own body-type word {word!r} (not a standard type) is no other car: kept (R2-L1)", got)
    result = redraft([SIDE_FIX], reread(model="HR-V"))
    check(vehicle_of(result)["make"] == "Honda", "the same model, the make left out: the make kept",
          vehicle_of(result))
    result = redraft([SIDE_FIX], reread(make="HONDA", model="hrv"))
    got = vehicle_of(result)
    check(got["make"] == "HONDA" and got["model"] == "hrv" and got["color"] == "White",
          "the same car written another way is the same car (its own spelling kept)", got)
    got = vehicle_of(redraft([SIDE_FIX], reread(make="Honda"), vehicle=car(model="HR-V", color="White")))
    check(got["make"] == "Honda" and got["model"] is None,
          "a make the earlier draft didn't have: its model isn't put beside it", got)

    print("\n3. words this round about the car: nothing put back, the read's answer stands")
    empty = {"make": None, "model": None, "year": None, "color": None}
    for words in (
        # one fact's words or value (round 1, now: nothing at all, L3)
        "the model is wrong", "it's not a HRV", "it's not a Honda", "the colour is wrong", "warna salah",
        "it's not white", "wrong year", "the brand is wrong", "wrong car", "this is not my car",
        # review M2: not this car, someone else's car, the car's details, Malay "-nya"
        "this isn't my car", "that car in the photo is the other party's, not mine", "the car details are wrong",
        "wrong make", "bukan kenderaan saya", "itu kereta pihak ketiga", "you read the third party's vehicle",
        "modelnya salah", "warnanya salah", "tahunnya salah", "jenamanya salah", "kereta lain", "salah kenderaan",
        "make salah", "maklumat kereta salah", "the car is not ours", "keretanya salah",
        # review M1: the car's type
        "vehicle body type is Sedan", "it's a sedan, not an SUV", "jenis kereta salah",
        # round 2, R2-M1: whose car it is (a car or party word, and a word that denies or points elsewhere)
        "it's not the same car", "that's the other car", "this is another car", "that's the 3rd party car",
        "kereta orang lain", "this is someone else's car", "kereta yang salah",
        "the car in the photo belongs to the other driver", "not my own car", "not the correct car",
        "kereta tu orang lain punya", "you read the other guy's car", "the details are of the other car",
        "car in the photo is from the third party",
        # round 3, R3-M1: another party with no car word ("other party", "other driver", "TP", "opponent")
        "that's the other party's", "that one belongs to the other party",
        "the one in the photo is the other driver's", "that's the TP's",
        "the vehicle you described is the opponent's", "itu pihak ketiga punya",
        # small batch 11: the plural, as the singular ("parties'")
        "that's the other parties'", "the one in the photo is the third parties'",
        "it belongs to the opposing parties'", "that car is the 3rd-parties'", "the other parties hit me",
        # ...TP only as another party's or beside a car word ("tp" is also Malay "tapi")
        "itu TP punya", "that's the TP car", "kereta TP",
        # ...broad on purpose: these fall back to master's behaviour too (the read's answer stands)
        "the other car hit my right side", "another car hit me from the right",
        "it's the right side of the car, not the left", "wrong side, it's the right side of the car",
        "it was third party, not own damage", "the other driver hit me",
    ):
        got = vehicle_of(redraft([words], reread()))
        check({k: got[k] for k in empty} == empty, f"{words!r}: nothing put back", got)
    for before, words, answer, label in (
        (car(make="Mercedes-Benz", model="C200", color="Black"), "it's not a Mercedes", reread(),
         "'not a Mercedes' names Mercedes-Benz (L1)"),
        (car(make="Honda", model="Civic Type R", color="Red"), "it's not a Civic", reread(make="Honda"),
         "'not a Civic' names Civic Type R (L1)"),
        (car(make="Honda", model="HR-V", color="Pearl White"), "it's not white", reread(make="Honda", model="HR-V"),
         "'not white' names Pearl White (L1)"),
        (car(**FIRST_CAR), "the white car is the other party's, mine is blue", reread(color="Blue"),
         "'the white car is the other party's, mine is blue' (L2)"),
    ):
        got = vehicle_of(redraft([words], answer, vehicle=before))
        want = {k: (answer("", []).vehicle_info.model_dump().get(k)) for k in empty}
        check({k: got[k] for k in empty} == want, f"{label}: only the read's own answer", got)
    for words in ("wrong side, the damage is on the RIGHT side", "make sure the right side is listed",
                  "the time was 16:45 not 08:00", "sebelah kanan, bukan kiri", "the plate is actually TST 9999",
                  "insurer is Test Insurance", "the damage is on the right side", "the rear bumper is fine",
                  # round 3: side words with "other" or "driver" are no other party
                  "it's on the other side", "driver side, not passenger side",
                  "passenger side is fine, it's the driver side", "the driver's side door is dented",
                  "it's not on the left, it's on the right", "I don't think the bumper is dented",
                  # "tp" = Malay "tapi" (but): a side correction, no other party
                  "bukan kiri tp kanan", "kiri tp kanan"):
        got = vehicle_of(redraft([words], reread()))
        check(got["make"] == "Honda" and got["model"] == "HR-V" and got["color"] == "White",
              f"{words!r} is not about the car: kept", got)
    got = vehicle_of(redraft(["the model is wrong", SIDE_FIX], reread(), drafted_edits=1))
    check(got["model"] == "HR-V", "words from an earlier round don't count (that round's draft still had it)", got)

    print("\n4. a car-type tap (review M1)")
    result = redraft(["vehicle body type is Sedan"], reread(make="Honda", body_type="Sedan"), vehicle_body_type="Sedan")
    check(vehicle_of(result)["model"] is None and "Honda (Sedan)" in result.summary_text.splitlines()[0],
          "Sedan tapped, the re-read gives no model: 'Honda (Sedan)', not the HR-V's SUV",
          result.summary_text.splitlines()[0])
    result = redraft([SIDE_FIX], reread(make="Honda"), vehicle_body_type="Sedan")
    check(vehicle_of(result)["model"] is None and "Honda (Sedan)" in result.summary_text.splitlines()[0],
          "a later side correction, Sedan tapped before: the HR-V (an SUV) isn't put back",
          result.summary_text.splitlines()[0])
    result = redraft([SIDE_FIX], reread(make="Honda"), vehicle_body_type="SUV")
    check(vehicle_of(result)["model"] == "HR-V" and "Honda HR-V (SUV)" in result.summary_text.splitlines()[0],
          "SUV tapped (the HR-V's own type): kept", result.summary_text.splitlines()[0])

    print("\n   a long message (round 3: _names_value no longer copies the words at every start)")
    long_words = " ".join(["hr"] * 60_000)
    started = time.perf_counter()
    named = flow._names_value(long_words, "HR-V RS")
    took = time.perf_counter() - started
    check(not named and took < 1.0, "60,000 words checked against a value in under a second", f"{took:.3f}s")
    # small batch 11: the party words' plural (part(?:y|ies)), on long runs
    # that almost match.
    for long_words in ("third" + "-" * 200_000 + "x", "other " * 60_000, "third " * 60_000 + "parties",
                       "3rd" + " " * 200_000 + "partie", "opposing parties" * 20_000):
        started = time.perf_counter()
        flow._whose_car(long_words)
        took = time.perf_counter() - started
        check(took < 1.0, f"whose car, {len(long_words):,} characters ({long_words[:12]!r}...): under a second",
              f"{took:.3f}s")

    print("\n5. never invented")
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
