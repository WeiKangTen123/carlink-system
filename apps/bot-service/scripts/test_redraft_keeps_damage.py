"""Regression test: a redraft must not change the photo-derived findings
unless the reporter's message is about the damage.

Why: on a real filing a time-only correction ("16:45 not 08:00") produced a
second draft with one part instead of two, no photo reference, no bounding
box, no confidence, and a different severity -- and that second draft is
the one that got confirmed and stored. Reproduced 3 of 3 locally.

    python3 scripts/test_redraft_keeps_damage.py
"""
import os
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("STORAGE_DIR", tempfile.mkdtemp(prefix="redraft-test-"))
os.environ.setdefault("GEMINI_API_KEY", "unused")

from app.ai.keys import AiActor  # noqa: E402
import app.conversation.flow as flow  # noqa: E402
from app.conversation.flow import edit_mentions_damage  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft  # noqa: E402

# build_draft needs to know who pays; the fakes below never look.
ACTOR = AiActor.cli()


def ok(msg: str) -> None:
    print(f"    ok   {msg}")


FIRST = SecurityIncidentDraft(
    description="first",
    severity_level="Moderate",
    damaged_parts=["Right Rear Door", "Right Rear Quarter Panel"],
    damage_summary=[
        DamageSummaryItem(part="Right Rear Door", damage_type="Puncture / Tear", severity="Moderate",
                          photo_reference="P01", bbox_2d=[248, 446, 963, 836], ai_confidence="High"),
        DamageSummaryItem(part="Right Rear Quarter Panel", damage_type="Scratch", severity="Minor",
                          photo_reference="P01", bbox_2d=[100, 100, 200, 200], ai_confidence="High"),
    ],
)


def thin_redraft(*_a, **_k):
    """What the model actually returned on the failing redrafts."""
    return SecurityIncidentDraft(
        description="second",
        severity_level="Severe",
        damaged_parts=["Right Rear Door"],
        damage_summary=[DamageSummaryItem(part="Right Rear Door", damage_type="Puncture / Tear", severity="Severe")],
    )


def session(**over):
    base = dict(
        description="scraped", pending_edits=[], incident_datetime="2026-09-13 08:00 UTC",
        location="Tampines Ave 5", vehicle_plate="SDD7788N", reporter_name="Raj Kumar",
        reporter_role="Senior Adjuster", reporter_contact="90001111",
        reported_to_authorities=False, damaged_side="Right", photo_paths=[], draft=FIRST,
    )
    base.update(over)
    return types.SimpleNamespace(**base)


print("\n  edit classification")
assert not edit_mentions_damage("correction: the time was 16:45 not 08:00")
assert not edit_mentions_damage("actually it was Jurong West")
assert not edit_mentions_damage("my number is 91234567")
ok("time / location / contact corrections are not about damage")
assert edit_mentions_damage("the quarter panel is not damaged, only the door")
assert edit_mentions_damage("it's the left door not the right")
assert edit_mentions_damage("also the wing mirror is broken")
assert edit_mentions_damage("severity should be minor")
ok("part names, sides, damage words and severities are")


print("\n  time-only redraft keeps the findings")
captured = {}


def capture(description, photo_paths, known_facts=None, **_kw):
    captured["facts"] = known_facts
    return thin_redraft()


with mock.patch.object(flow, "draft_report", capture):
    s = session(pending_edits=["correction: the time was 16:45 not 08:00"])
    d = flow.build_draft("scraped\ncorrection: the time was 16:45 not 08:00", [], s, actor=ACTOR).draft
    assert [i.part for i in d.damage_summary] == ["Right Rear Door", "Right Rear Quarter Panel"], d.damage_summary
    assert d.damage_summary[0].photo_reference == "P01" and d.damage_summary[0].bbox_2d and d.damage_summary[0].ai_confidence == "High"
    assert d.damaged_parts == ["Right Rear Door", "Right Rear Quarter Panel"]
    assert d.severity_level == "Moderate"
    ok("both parts, their metadata and the severity survive")
    assert d.description == "second"
    ok("everything else still comes from the new draft")
    facts = captured["facts"]
    assert "Right Rear Quarter Panel" in facts["damage already identified from the photos"], facts
    assert facts["overall severity"] == "Moderate"
    ok("previous findings were also handed to the model as established facts")

    print("\n  damage-related redraft lets the model revise, but fills what it left blank")
    s = session(pending_edits=["the quarter panel is not damaged, only the door"])
    d = flow.build_draft("scraped\nthe quarter panel is not damaged, only the door", [], s, actor=ACTOR).draft
    assert [i.part for i in d.damage_summary] == ["Right Rear Door"]
    ok("the model's revised list stands (quarter panel dropped)")
    item = d.damage_summary[0]
    assert item.photo_reference == "P01" and item.bbox_2d == [248, 446, 963, 836] and item.ai_confidence == "High"
    assert item.severity == "Severe"
    ok("blank metadata backfilled from the matching previous item; stated severity kept")

    print("\n  first draft is untouched")
    s = session(pending_edits=[], draft=None)
    d = flow.build_draft("scraped", [], s, actor=ACTOR).draft
    assert [i.part for i in d.damage_summary] == ["Right Rear Door"] and d.severity_level == "Severe"
    assert "damage already identified from the photos" not in (captured["facts"] or {})
    ok("no carry-over and no findings fact on a first draft")

print("\n  one part under two names (photos added in review)")
same = flow._same_part
# The other side is the same part only when the reporter stated Left or
# Right (one_side): a photo can't be trusted for the side then. Otherwise
# it's the second part of a pair, as a front impact's two headlamps
# (second review M1, replacing the unconditional rule).
assert not same("Left Front Door", "Right Front Door") and not same("Left Headlamp", "Right Headlamp")
assert same("Left Front Door", "Right Front Door", one_side=True) and same("Left Headlamp", "Right Headlamp", one_side=True)
assert not same("Left Front Door", "Left Rear Door", one_side=True) and not same("Front Bumper", "Rear Bumper", one_side=True)
ok("the other side: one part only when the reporter stated a side; front and rear never")
assert same("Door (side undetermined)", "Left Rear Door") and same("Headlamp (side undetermined)", "Right Headlamp")
assert same("Headlamp (side undetermined)", "Left Headlamp") and same("Front Bumper", "Front Bumper")
assert not same("Headlamp (side undetermined)", "Tail Lamp (side undetermined)")
assert not same("Headlamp (side undetermined)", "Left Tail Lamp") and not same(None, "Bonnet")
ok("'(side undetermined)' twins are one part, stated side or not; headlamp and tail lamp are not")
other = "Other / Not Listed: "
assert same(other + "rear air vent", other + "rear bumper air vent")
assert same(other + "rear air-vent", other + "Rear Air Vent") and same(other + "cover of the tow hook", other + "tow hook cover")
assert same(other + "mud flap", other + "mud flaps") and same(other + "mudguard", other + "mud guard")
assert same(other + "Mud Guards", other + "mudguard") and not same(other + "mud flap", other + "mud guard")
ok("unlisted parts: the same words (a plural or a joining space apart too), or one name's words all in the "
   "other's with the same last word")
for a, b in (("rear wiper arm", "rear wiper blade"), ("front tow hook cover", "rear tow hook cover"),
             ("bumper", "bumper lip"), ("number plate holder", "number plate lamp"), ("left mud flap", "right mud flap"),
             ("left front door moulding", "left rear door moulding"), ("rear air vent", "rear wiper arm")):
    assert not same(other + a, other + b) and not same(other + b, other + a), (a, b)
assert not same(other + "bonnet", "Bonnet")
ok("...not two names a word apart (arm/blade, front/rear, bumper/bumper lip), nor an unlisted and a listed part")
named = flow._named
assert named("Left Front Door", "the door is fine") and named(other + "rear air vent", "the vent is ok")
assert not named("Left Front Door", "the left front is fine") and not named("Bonnet", "the time was 5pm")
ok("a part is named by a word of its name other than where it is")
assert not named("Front Bumper", "the rear bumper is also dented") and named("Front Bumper", "the front bumper is fine")
assert named("Front Bumper", "the bumper is fine") and named("Front Bumper", "the rear bumper and the front bumper")
assert not named("Left Headlamp", "the right headlamp is cracked") and named("Left Front Door", "left door")
assert not named("Front Bumper", "bumper belakang kemek") and not named("Left Headlamp", "headlamp kanan pecah")
assert not named("Left Front Door", "the door on the right is dented") and named("Left Front Door", "pintu depan kiri")
assert named("Bonnet", "bonet calar") and named("Left Front Door", "the door on the left")
assert named("Front Bumper", "the bumper rear-ended a lorry") and named("Left Front Door", "the door right after the crash")
assert not named("Right Front Door", "the front-left door") and not named("Right Front Door", "pintu kiri-depan")
ok("...not by its sibling: 'rear bumper' doesn't name the Front Bumper, 'right headlamp' the left one (L5); "
   "place words after it too ('on the right', Malay 'belakang', 'kanan'); Malay 'bonet', 'pintu'")
out = flow._said_out
assert out("Front Bumper", "the bumper is fine now, door also scratched") and not out("Bonnet", "the bumper is fine now")
assert out("Front Bumper", "bumper tak rosak, pintu calar") and out("Front Bumper", "please remove the front bumper")
assert out("Bonnet", "the front bumper and bonnet are not damaged") and out("Bonnet", "bonnet tiada kerosakan")
assert out("Front Bumper", "the bumper isn't damaged") and out("Front Bumper", "bumper ok")
assert not out("Front Bumper", "door also scratched, same as the bumper")
assert not out("Front Bumper", "the bumper and grille are cracked")
assert out("Front Bumper", "the bumper is fine but the door is dented")
assert not out("Left Front Door", "the bumper is fine but the door is dented")
assert not out("Front Bumper", "ok the bumper is badly dented") and not out("Front Bumper", "the bumper has fine scratches")
assert not out("Front Bumper", "the rear bumper is not damaged")
ok("taken out only by words that say so in the clause that names it (M2)")
# Third review: the phrasings it found missed (M2) and false cues (L1).
for key, words in (
    ("Bonnet", "the bonnet scratch is old"), ("Bonnet", "it's not the bonnet, it's the bumper"),
    ("Bonnet", "ignore the bonnet"), ("Bonnet", "bonnet was already like that before"),
    ("Bonnet", "the bonnet has no dent"), ("Bonnet", "no bonnet"), ("Bonnet", "wrong part, not bonnet"),
    ("Bonnet", "bonnet damage is from before"), ("Bonnet", "bonnet tu kerosakan lama"),
    ("Bonnet", "bonnet xde rosak"), ("Bonnet", "bonnet takde rosak"), ("Bonnet", "bonnet tak kena"),
    ("Bonnet", "buang bonnet"), ("Bonnet", "bonnet takpe"), ("Bonnet", "bonnet tak apa"), ("Bonnet", "bonnet elok"),
    ("Bonnet", "bonnet sedia ada calar"), ("Bonnet", "bonet tak rosak"), ("Left Front Door", "pintu depan kiri tak rosak"),
    ("Left Headlamp", "the left headlamp is not broken"), ("Left Headlamp", "left headlamp no damage"),
    ("Front Bumper", "remove the bumper from the report"), ("Front Bumper", "take the bumper out of the list"),
    ("Left Front Door", "pintu kiri ok"), ("Left Front Door", "the left door is fine"), ("Bonnet", "bonnet x rosak"),
    ("Bonnet", "bonnet tak rosak pun"), ("Bonnet", "the bonnet was not damaged"), ("Bonnet", "remove the bonnet"),
    ("Bonnet", "take the bonnet out of the report"), ("Bonnet", "bonnet takde apa"), ("Bonnet", "kerosakan lama pada bonnet"),
):
    assert out(key, words), (key, words)
for key, words in (
    ("Front Bumper", "bumper paint damaged"), ("Front Bumper", "the bumper mount broken"),
    ("Left Front Door", "door accident damaged badly"), ("Front Bumper", "front bumper front hit the pillar"),
    ("Front Bumper", "bukan sahaja bumper, bonnet pun kemek"), ("Front Bumper", "the bumper needs to be removed for repair"),
    ("Front Bumper", "take the bumper off to check the bracket"), ("Front Bumper", "the bumper has a fine hairline crack"),
    ("Front Bumper", "bumper dented ok"), ("Front Bumper", "is the bumper ok to repair or must replace?"),
    ("Left Front Door", "the door on the right is not damaged"), ("Bonnet", "bumper ok tapi bonnet kemek"),
    ("Bonnet", "the bumper is ok and the bonnet is dented"),
    ("Bonnet", "the bonnet is cracked, nothing wrong with the bumper"),
    ("Front Bumper", "not only the bumper, the bonnet too"),
    # Round 4 (L2): ordinary Malay and Manglish that say the part IS damaged,
    # or are about something else.
    ("Front Bumper", "bumper kemek bukan calar"), ("Front Bumper", "lebih elok tukar bumper"),
    ("Front Bumper", "kena buang bumper lama, ganti baru"), ("Front Bumper", "bumper pecah tak ada spare part"),
    ("Front Number Plate", "plate tak kena, patut TST 9999"), ("Front Bumper", "the bumper dent is new not from before"),
    ("Front Bumper", "no the bumper is dented"), ("Front Bumper", "please ignore my typo the bumper is dented"),
    ("Front Bumper", "wrong part number on the bumper quote"), ("Front Bumper", "bumper ni lama tak servis tapi sekarang pecah"),
    ("Front Bumper", "bumper pecah, saya tunggu lama dekat situ"), ("Left Wing Mirror", "the mirror is cracked not broken"),
    ("Front Bumper", "the bumper is quite old model but the crack is new"),
):
    assert not out(key, words), (key, words)
ok("third review: 'is old', 'not the bonnet', 'ignore', 'no dent', 'already like that', 'xde rosak', 'tak kena', "
   "'buang', 'takpe', 'lama', 'sedia ada', 'bonet' take a part out; 'paint damaged', 'needs to be removed for "
   "repair', 'bumper dented ok', 'bukan sahaja', 'tapi' don't")
level = flow._LEVEL_SET.search
for words in ("severity should be minor", "Severity: moderate", "it's severe", "Moderate", "the overall severity is minor",
              "change the severity to minor", "  severity: minor", "it was at the exit. Severity should be severe",
              "I think the overall severity should be moderate"):
    assert level(words), words
for words in ("what does the severity mean?", "the door severity is minor", "severity?", "also the bonnet is scratched"):
    assert not level(words), words
ok("a level SET by the reporter, not a question about it or a part's own (L2)")
side = flow._stated_side
assert side("Left") == "left" and side("right side") == "right" and side("RHS") == "right" and side("LHS") == "left"
assert side("rh") == "right" and side("L/H") == "left" and side("nearside") == "left" and side("offside") == "right"
assert side("Front") is None and side(None) is None and side("left and right") is None
# Malay, as whole words: kiri is left, kanan right, after a place word too.
assert side("kiri") == "left" and side("kanan") == "right" and side("KANAN") == "right" and side("Kiri") == "left"
assert side("sebelah kiri") == "left" and side("sebelah kanan") == "right" and side("pintu kiri") == "left"
assert side("belakang kiri") == "left" and side("depan kanan") == "right" and side("kiri dan kanan") is None
assert side("kirim") is None and side("kanannya") is None and side("Depan") is None
# Both sides named, with a slash too (third review L2): no side stated.
assert side("Left/Right") is None and side("Right/Left") is None and side("kiri/kanan") is None and side("LH/RH") is None
# Not guessed: an imported left-hand-drive car's driver side is the left.
assert side("driver side") is None and side("passenger side") is None
ok("a stated side read as left/right: the code's side words, and Malay kiri/kanan (L3)")
assert flow._photo_numbers("P04") == [4] and flow._photo_numbers("P02, p11") == [2, 11] and flow._photo_numbers(None) == []
ok("photo references read as photo numbers")

print("\n  what a draft is made from is counted before the AI call")
from app.conversation.state import Session  # noqa: E402

live = Session(description="scraped", photo_paths=["p1.jpg"], damaged_side="Right")


def late_arrivals(*_a, **_k):
    """A message and a photo that come in while the AI reads (WhatsApp)."""
    live.pending_edits.append("also the bonnet is dented")
    live.photo_paths.append("p2.jpg")
    return thin_redraft()


with mock.patch.object(flow, "draft_report", late_arrivals):
    live.draft = flow.build_draft("scraped", live.photo_paths, live, actor=ACTOR).draft
assert (live.drafted_photos, live.drafted_edits) == (1, 0), (live.drafted_photos, live.drafted_edits)
ok("a photo and a message that came in during the call are new to the next redraft, not drafted unread")

print("\n  all redraft assertions passed\n")
