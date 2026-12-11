"""Photos added to a Telegram draft under review must reach its damage list.

A staff draft under review (TELEGRAM_FULL_DETECTION off) is redrafted from
every photo and every word so far each time photos are added (an album,
one photo, image files). flow._carry_over_damage keeps the previous damage
list WHOLE on a redraft whose words are not about the damage -- it was
written for corrections like "the time was 16:45", when the photos had not
changed. It looked only at the reporter's LAST message, so once a
correction had been typed, every later redraft for new photos threw away
what the new photos showed: the draft never got the new damage.

Checked here, through the real handlers, the real draft_and_reply and the
real build_draft, with a fake Gemini whose damage list depends on which
photos it is sent (no AI call):

  1. draft from photos 1-3 -> a correction ("the time was 16:45") -> an
     album whose photos show a new damaged part: the redraft lists it, keeps
     the earlier parts and the corrected time, and the overall severity
     rises with it; the chat summary names it;
  2. the same with one photo on its own, and with the correction sent while
     the album's wait is not over (its own redraft has every photo);
  3. an album with no words in between (no message after the template):
     the new part is listed, as before;
  4. the reporter's own damage edits stick when a later re-read of the
     photos ignores the words (the fake "stubborn" re-read): "the bonnet is
     not damaged", then new photos (with or without a correction between):
     no bonnet; "also the left wing mirror is broken" (not in any photo),
     then new photos: the mirror is kept; the bonnet taken out and then put
     back by words: kept;
  5. a redraft that failed is not skipped: "the bonnet is not damaged" with
     the AI failing, then a correction: the damage words are still applied
     (the redraft looks at every message since the last draft, not only
     the last one);
  6. a correction with no new photos still keeps the list whole, even when
     the re-read drops a part (the original reason for the carry-over);
  7. the typed details (plate, date/time, type of claim, workshop,
     requested by) win over what the AI reads off the photos even when an
     album captioned "front damage" came before the template (the caption
     used to make the first draft count as a redraft, where the AI's
     reading wins); a photo-only redraft keeps them; a correction typed
     after the template still wins; a template sent again as a photo's
     caption in review wins; the flow with no caption first is unchanged;
  8. photos added (review 2026-12-11, H1): only a part the read saw in a
     NEW photo is added; a "(side undetermined)" part a new photo places is
     placed in place (not if the reporter stated the other side); the
     other side of a listed door is never added, from an old photo or a
     new one; an unlisted part renamed ("rear bumper air vent") is the same
     part, a different one is added;
  9. the overall severity (M1) rises only to the most severe part added,
     never to the read's own overall label, and never over a level the
     reporter set ("severity should be minor");
 10. removals (M2): a part the reporter's words took out stays out through
     a side tap (damage words) whose re-read lists it again, and through
     later photos; "also the bonnet ..." puts it back; every part removed,
     then photos: only the new photo's part; a part the model dropped on
     its own (its name not in the words) isn't a removal: new photos can
     bring it back;
 11. captions before the first draft (M5), both orders: a caption sent
     BEFORE the typed details can't correct them (the typed plate wins over
     the AI's reading); one sent AFTER them ("sorry plate is TST 9999", a
     photo after the template caption) is a correction the AI applies;
 12. a template line sent as a photo's caption in review ("Vehicle Plate:
     TST 5555") keeps the story typed before (review L2): the next redraft's
     words still have it.

Offline: fake Telegram updates and downloads, no AI call, a temporary
database and storage folder. Made-up people and plates only.

    python scripts/test_telegram_redraft_photos.py
"""
import asyncio
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-redraft-photos-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:fake-token-for-redraft-tests-abcdefgh"
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
import app.conversation.flow as flow  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.conversation import state  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, User  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft  # noqa: E402
from app.reports.taxonomy import CANONICAL_SEVERITIES  # noqa: E402

CHAT = 6702
_photo = Path(_tmp, "sample.jpg")
Image.new("RGB", (64, 48), (200, 60, 30)).save(_photo, "JPEG")
FAILS: list = []

TEMPLATE_REPLY = (
    "Vehicle Plate: TST 4321\n"
    "Requested by (insurer / company): Test Requester Co\n"
    "Type of claim (Own damage / Third party): Own damage\n"
    "Workshop: Test Workshop\n"
    "Date/time of accident: 2026-12-01 08:00\n"
    "Damaged Side (Left / Right / Front / Rear): Front\n"
    "What happened: Hit a pole while parking"
)
TIME_FIX = "correction: the time was 16:45 not 08:00"
NO_BONNET = "the bonnet is not damaged"
MIRROR = "also the left wing mirror is broken"
BONNET_BACK = "also the bonnet is scratched after all"


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# --- the fake Gemini -------------------------------------------------------------

# Photo number (1-based, its place in the case) -> the damaged part it shows.
# Photos 1-3 are the first draft's; 4 and up are the ones added in review.
SHOWS = {1: "Front Bumper", 2: "Bonnet", 3: "Front Bumper", 4: "Left Front Door", 5: "Left Front Door",
         6: "Left Front Door"}
SEVERITY = {"Front Bumper": "Moderate", "Bonnet": "Minor", "Left Front Door": "Severe", "Left Wing Mirror": "Minor"}
NAMED = tuple(SEVERITY)
AI = {"stubborn": False, "fail": 0, "drop": None, "facts": False, "shows": None, "sev": {}, "level": None}
FRESH_AI = dict(AI)
# What the AI "reads off the photos" when AI["facts"] (made up): each loses to
# the typed template's value.
PHOTO_FACTS = {"plate": "AIR 0001", "when": "2026-11-30 10:00", "claim": "Third party", "workshop": "Sign Shop Garage",
               "requested_by": "Logo On The Van"}
READS: list = []  # per AI call: (photos it was sent, the known facts it was given, the words)
OTHER = "Other: "  # in AI["shows"], "Other: rear air vent" is an unlisted part with that name


def fake_gemini(description, photo_paths, known_facts=None, **_kw):
    """draft_report without AI: the parts its photos show (SHOWS), then the
    reporter's words -- a line saying a part "is not damaged" takes it
    out, one starting "also" adds the parts it names -- unless AI["stubborn"]:
    a re-read that goes by the photos alone and ignores the words, as the
    model's fresh re-reads have done (the reason _carry_over_damage exists).
    AI["drop"]: a part this read leaves out, photos or not (a noisy re-read).
    AI["shows"]: photo number -> the parts it shows, for this read (in place of
    SHOWS; "Other: <name>" an unlisted part); AI["sev"]: a part's severity;
    AI["level"]: the read's overall label, whatever its parts say.
    The time: 16:45 once a message says so. AI["facts"]: the plate, date,
    type of claim, workshop and requester it reads off the photos
    (PHOTO_FACTS) -- the plate from "the plate is actually ..." when the
    words say so."""
    READS.append((len(photo_paths), dict(known_facts or {}), description))
    if AI["fail"]:
        AI["fail"] -= 1
        raise RuntimeError("fake AI unavailable")
    found: dict[str, str | None] = {}
    shows = AI["shows"] or {n: [part] for n, part in SHOWS.items()}
    for n in range(1, len(photo_paths) + 1):
        for part in shows.get(n, []):
            found.setdefault(part, f"P{n:02d}")
    known = set(NAMED) | {part for parts in shows.values() for part in parts}
    if not AI["stubborn"]:
        for line in description.splitlines():
            low = line.lower()
            named = [p for p in known if p.lower() in low]
            if "not damaged" in low:
                for p in named:
                    found.pop(p, None)
            elif low.startswith("also"):
                for p in named:
                    found.setdefault(p, None)
    if AI["drop"]:
        found.pop(AI["drop"], None)
    items = [DamageSummaryItem(part="Other / Not Listed" if p.startswith(OTHER) else p,
                               other_part_name=p[len(OTHER):] if p.startswith(OTHER) else None,
                               damage_type="Dent", severity=AI["sev"].get(p) or SEVERITY.get(p, "Moderate"),
                               photo_reference=ref, ai_confidence="High" if ref else None)
             for p, ref in found.items()]
    worst = max((CANONICAL_SEVERITIES.index(i.severity) for i in items), default=None)
    if AI["level"]:
        worst = CANONICAL_SEVERITIES.index(AI["level"])
    facts = {}
    if AI["facts"]:
        said = re.findall(r"plate is (?:actually )?([A-Z]{3} ?\d{4})", description)
        facts = dict(
            vehicle_info={"plate_number": said[-1] if said else PHOTO_FACTS["plate"]},
            insurance_details={"claim_type": PHOTO_FACTS["claim"], "workshop_assigned": PHOTO_FACTS["workshop"]},
            cover_page={"requested_by": PHOTO_FACTS["requested_by"]},
        )
    when = "2026-12-01 16:45" if "16:45" in description else PHOTO_FACTS["when"] if AI["facts"] else None
    return SecurityIncidentDraft(
        description="(fake read)", damage_summary=items, damaged_parts=[i.part for i in items],
        severity_level=CANONICAL_SEVERITIES[worst] if worst is not None else None,
        incident_datetime=when, **facts,
    )


# --- fake Telegram ----------------------------------------------------------------

class Outbox:
    def __init__(self):
        self.sent: list[str] = []


class FakeFile:
    async def download_to_drive(self, path):
        Path(path).write_bytes(_photo.read_bytes())


class FakePhoto:
    async def get_file(self):
        return FakeFile()


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=False, media_group_id=None, caption=None):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto()] if photo else []
        self.document = None
        self.media_group_id = media_group_id
        self.forward_origin = None

    async def reply_text(self, text, **_kw):
        await asyncio.sleep(0)
        self.outbox.sent.append(text)


def message_update(outbox: Outbox, **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=msg, message=msg, callback_query=None,
    )


async def photo(out: Outbox, album: str | None = None, caption: str | None = None) -> None:
    await tg.handle_photo(message_update(out, photo=True, media_group_id=album, caption=caption), None)


async def text(out: Outbox, words: str) -> None:
    await tg.handle_text(message_update(out, text=words), None)


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.message = message

    async def answer(self, *_a, **_kw):
        await asyncio.sleep(0)


async def tap(out: Outbox, data: str) -> None:
    """A button on the draft (a side, an insurer), as the chat lock takes it."""
    query = FakeQuery(data, FakeMessage(out))
    await tg.handle_callback(SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=query.message, message=None, callback_query=query,
    ), None)


def session():
    return state.find_session(str(CHAT))


class AlbumClock:
    """The album's wait (telegram._album_wait) in the test's hands: no wait
    is over until release()."""

    def __init__(self):
        self.go = asyncio.Event()
        self.patch = mock.patch.object(tg, "_album_wait", self._wait)

    async def _wait(self):
        await self.go.wait()

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()

    async def release(self) -> None:
        """The wait is over: the album's one timer runs its redraft, and
        this returns once it is done."""
        task = session().album_ack
        self.go.set()
        if task is not None:
            await task
        for _ in range(10):
            await asyncio.sleep(0)


async def album(out: Outbox, count: int, name: str, caption: str | None = None, before_wait=None) -> None:
    """`count` photos as one album; `before_wait` (a send) before its wait
    is over."""
    with AlbumClock() as clock:
        for i in range(count):
            await photo(out, album=name, caption=caption if i == 0 else None)
        if before_wait is not None:
            await before_wait(out)
        await clock.release()


async def first_draft(photos: int = 3, template: str = TEMPLATE_REPLY, **ai) -> Outbox:
    """A new chat: photos 1..photos on their own, the template, its draft
    (ai: this case's AI settings)."""
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={})
    AI.update(ai)
    READS.clear()
    out = Outbox()
    for _ in range(photos):
        await photo(out)
    await text(out, template)
    return out


def parts() -> list[str]:
    return [i.part for i in (session().draft.damage_summary or [])]


def last_summary(out: Outbox) -> str:
    return next((t for t in reversed(out.sent) if t.startswith("👤 Filing as")), "")


# --- the checks -------------------------------------------------------------------

async def check_correction_then_photos() -> None:
    print("1. a correction, then an album showing a new damaged part")
    out = await first_draft()
    check(parts() == ["Front Bumper", "Bonnet"] and session().draft.incident_datetime == "2026-12-01 08:00",
          "first draft: the 2 parts photos 1-3 show, the template's time", (parts(), session().draft.incident_datetime))
    check(READS[0][2] == "Hit a pole while parking", "...its AI given what happened, nothing else (no captions)",
          READS[0][2])
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper", "Bonnet"] and session().draft.incident_datetime == "2026-12-01 16:45",
          "the correction: same parts, the time corrected", (parts(), session().draft.incident_datetime))
    await album(out, 2, "a1")
    check(READS[-1][0] == 5, "ONE redraft, with all 5 photos", READS)
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "the album's redraft lists the door photos 4-5 show, and keeps the earlier parts", parts())
    door = next((i for i in session().draft.damage_summary if i.part == "Left Front Door"), None)
    check(door is not None and door.photo_reference == "P04" and door.severity == "Severe",
          "...with what the read said about it (photo, severity)", door)
    check(session().draft.incident_datetime == "2026-12-01 16:45", "...and the corrected time stays",
          session().draft.incident_datetime)
    check(session().draft.severity_level == "Severe", "...and the overall severity rises with the new part",
          session().draft.severity_level)
    check(session().draft.damaged_parts == ["Front Bumper", "Bonnet", "Left Front Door"],
          "...damaged_parts too", session().draft.damaged_parts)
    check("Left Front Door" in last_summary(out), "the chat's draft names the door", last_summary(out))
    check("Front Bumper" in READS[-1][1].get("damage already identified from the photos", ""),
          "the AI was told the damage already found", READS[-1][1])

    print("2. the same with one photo on its own, and with the correction sent during the album's wait")
    out = await first_draft()
    await text(out, TIME_FIX)
    await photo(out)
    check(READS[-1][0] == 4 and parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "a photo on its own: its redraft lists the door", (READS[-1][0], parts()))

    out = await first_draft()
    await album(out, 2, "a2", before_wait=lambda o: text(o, TIME_FIX))
    check(len(READS) == 2 and READS[-1][0] == 5, "a correction during the album's wait: one redraft, all 5 photos",
          [r[0] for r in READS])
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"]
          and session().draft.incident_datetime == "2026-12-01 16:45",
          "...it lists the door and has the corrected time", (parts(), session().draft.incident_datetime))
    await text(out, "it was at the carpark exit")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "a second correction with no new photos: the list kept as it is", parts())


async def check_plain_album() -> None:
    print("3. an album with no words in between")
    out = await first_draft()
    await album(out, 2, "a3")
    check(READS[-1][0] == 5 and parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "the redraft lists the door (a fresh read, as before)", (READS[-1][0], parts()))
    check("Left Front Door" in last_summary(out), "the chat's draft names it", last_summary(out))


async def check_damage_edits_stick() -> None:
    print("4. the reporter's own damage edits stick when a re-read ignores the words")
    out = await first_draft()
    await text(out, NO_BONNET)
    check(parts() == ["Front Bumper"], "'the bonnet is not damaged': the bonnet goes", parts())
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper"], "a correction: still no bonnet", parts())
    AI["stubborn"] = True
    await album(out, 2, "a4")
    check(parts() == ["Front Bumper", "Left Front Door"],
          "new photos, the re-read listing the bonnet again: the door added, the bonnet stays out", parts())

    out = await first_draft()
    await text(out, NO_BONNET)
    AI["stubborn"] = True
    await album(out, 2, "a5")
    check(parts() == ["Front Bumper", "Left Front Door"],
          "the same with no correction between the edit and the photos", parts())
    await photo(out)
    check(parts() == ["Front Bumper", "Left Front Door"], "...and after one more photo", parts())

    out = await first_draft()
    await text(out, MIRROR)
    check(parts() == ["Front Bumper", "Bonnet", "Left Wing Mirror"], "'also the left wing mirror is broken': added",
          parts())
    AI["stubborn"] = True
    await album(out, 2, "a6")
    check(parts() == ["Front Bumper", "Bonnet", "Left Wing Mirror", "Left Front Door"],
          "new photos (no mirror in any): the mirror kept, the door added", parts())

    out = await first_draft()
    await text(out, NO_BONNET)
    await text(out, BONNET_BACK)
    check(parts() == ["Front Bumper", "Bonnet"], "the bonnet taken out, then put back by words", parts())
    AI["stubborn"] = True
    await album(out, 2, "a7")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "new photos: the bonnet stays, the door added", parts())

    out = await first_draft()
    AI["stubborn"] = True
    await album(out, 2, "a8", caption="also the left front door is dented")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "an album whose caption is about the damage: the re-read's list stands, as before", parts())


async def check_failed_redraft() -> None:
    print("5. a damage edit whose redraft failed, then a correction")
    out = await first_draft()
    AI["fail"] = 1
    await text(out, NO_BONNET)
    check(out.sent[-1] == tg.DRAFT_FAILED and parts() == ["Front Bumper", "Bonnet"],
          "the AI failing: the draft as it was, and it says so", (out.sent[-1], parts()))
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper"] and session().draft.incident_datetime == "2026-12-01 16:45",
          "the correction's redraft applies the bonnet edit too, and the time", (parts(),
                                                                                 session().draft.incident_datetime))


async def check_correction_keeps_list() -> None:
    print("6. a correction with no new photos, the re-read dropping a part")
    out = await first_draft()
    AI["drop"] = "Bonnet"
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper", "Bonnet"] and session().draft.severity_level == "Moderate",
          "the list and the severity kept whole, as before", (parts(), session().draft.severity_level))


def typed() -> tuple:
    """The draft's plate, date/time, type of claim, workshop and requester."""
    d = session().draft
    return (d.vehicle_info.plate_number, d.incident_datetime, d.insurance_details.claim_type,
            d.insurance_details.workshop_assigned, d.cover_page.requested_by)


TYPED = ("TST 4321", "2026-12-01 08:00", "Own damage", "Test Workshop", "Test Requester Co")


async def check_typed_details_win() -> None:
    print("7. the typed details win over what the AI reads off the photos")
    for how, caption in (("an album captioned before the template", "front damage, close-ups follow"),
                         ("no caption first (unchanged)", None)):
        state.reset_session(str(CHAT))
        AI.update(FRESH_AI, sev={}, facts=True)
        out = Outbox()
        await album(out, 3, f"t-{bool(caption)}", caption=caption)
        check(session().pending_edits == ([caption] if caption else []), f"{how}: the caption is kept as words",
              session().pending_edits)
        await text(out, TEMPLATE_REPLY)
        check(typed() == TYPED, f"{how}: the first draft has the typed details, not the AI's photo reading", typed())
        await album(out, 2, f"t2-{bool(caption)}")
        check(typed() == TYPED and len(parts()) == 3, f"{how}: an album later (no words): still the typed details",
              (typed(), parts()))
        await text(out, "the plate is actually TST 9999")
        # Only the plate here: after words typed later, a value the AI gives
        # wins over the typed one (build_draft's rule for corrections).
        check(typed()[0] == "TST 9999", f"{how}: a plate correction typed after the template wins", typed())
        await photo(out, caption="Vehicle Plate: TST 5555")
        check(typed()[0] == "TST 5555", f"{how}: the template's plate sent again as a caption in review wins",
              typed())
        check(caption is None or caption in session().pending_edits[:1], f"{how}: the caption's words kept", caption)


LEFT_TEMPLATE = TEMPLATE_REPLY.replace("Rear): Front", "Rear): Left")
RIGHT_TEMPLATE = TEMPLATE_REPLY.replace("Rear): Front", "Rear): Right")


def others() -> list:
    return [i.other_part_name.lower() for i in session().draft.damage_summary if i.part == "Other / Not Listed"]


async def check_new_photo_parts() -> None:
    print("8. photos added: only what the NEW photos show, no second name for a listed part")
    first = {1: ["Headlamp (side undetermined)"], 2: ["Front Bumper"], 3: ["Bonnet"]}
    for how, album_read, want in (
        ("the new photo places it", {2: ["Front Bumper"], 3: ["Bonnet"], 4: ["Left Headlamp", "Left Front Fender"]},
         ["Left Headlamp", "Front Bumper", "Bonnet", "Left Front Fender"]),
        ("only an old photo places it", {1: ["Left Headlamp"], 2: ["Front Bumper"], 3: ["Bonnet"],
                                         4: ["Left Front Fender"]},
         ["Headlamp (side undetermined)", "Front Bumper", "Bonnet", "Left Front Fender"]),
    ):
        out = await first_draft(shows=first)
        await text(out, TIME_FIX)
        AI["shows"] = album_read
        await album(out, 1, f"h1a-{how[:8]}")
        check(parts() == want, f"a '(side undetermined)' headlamp, {how}: {want}", parts())
    out = await first_draft(template=RIGHT_TEMPLATE, shows=first)
    await text(out, TIME_FIX)
    AI["shows"] = {2: ["Front Bumper"], 3: ["Bonnet"], 4: ["Left Headlamp"]}
    await album(out, 1, "h1a-right")
    check(parts() == ["Headlamp (side undetermined)", "Front Bumper", "Bonnet"],
          "...the reporter said Right, the new photo says Left: not placed, not added", parts())
    upgraded = None
    out = await first_draft(shows=first)
    await text(out, TIME_FIX)
    AI["shows"] = {2: ["Front Bumper"], 3: ["Bonnet"], 4: ["Left Headlamp"]}
    await album(out, 1, "h1a-meta")
    upgraded = session().draft.damage_summary[0]
    check(upgraded.part == "Left Headlamp" and upgraded.photo_reference == "P01"
          and session().draft.damaged_parts[0] == "Left Headlamp",
          "...placed in place, keeping its own photo; damaged_parts renamed too",
          (upgraded.part, upgraded.photo_reference, session().draft.damaged_parts))

    for how, album_read in (("an old photo", {1: ["Right Front Door"], 2: ["Front Bumper"], 3: ["Left Wing Mirror"]}),
                            ("the new photo", {2: ["Front Bumper"], 3: ["Right Front Door", "Left Wing Mirror"]})):
        out = await first_draft(photos=2, template=LEFT_TEMPLATE, shows={1: ["Left Front Door"], 2: ["Front Bumper"]})
        await text(out, TIME_FIX)
        AI["shows"] = album_read
        await album(out, 1, f"h1b-{how[:5]}")
        check(parts() == ["Left Front Door", "Front Bumper", "Left Wing Mirror"],
              f"the reporter said Left; the re-read calls the door 'Right' in {how}: no second door", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Other: rear air vent"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Front Bumper"], 3: ["Other: rear bumper air vent", "Other: rear wiper arm"]}
    await album(out, 1, "h1c")
    check(others() == ["rear air vent", "rear wiper arm"],
          "an unlisted part renamed in the new photo is the same part; a different one is added", others())


async def check_added_severity() -> None:
    print("9. the overall severity rises only to the parts added")
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]})
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Wing Mirror"]}, level="Severe")
    await album(out, 1, "m1a")
    check(parts() == ["Front Bumper", "Left Wing Mirror"] and session().draft.severity_level == "Moderate",
          "a Minor part added, the read's overall label Severe: still Moderate", (parts(),
                                                                                  session().draft.severity_level))
    out = await first_draft(photos=1, shows={1: ["Bonnet"]})
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Bonnet"], 2: ["Left Front Fender"]}, sev={"Left Front Fender": "Moderate"}, level="Severe")
    await album(out, 1, "m1b")
    check(session().draft.severity_level == "Moderate",
          "a Moderate part added over Minor, the read saying Severe: Moderate, never past it",
          session().draft.severity_level)
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]})
    AI["level"] = "Minor"
    await text(out, "severity should be minor")
    check(session().draft.severity_level == "Minor", "'severity should be minor': Minor",
          session().draft.severity_level)
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Front Door"]}, level="Severe")
    await album(out, 1, "m1c")
    check(parts() == ["Front Bumper", "Left Front Door"] and session().draft.severity_level == "Minor",
          "...a Severe part added later: the reporter's Minor stands", (parts(), session().draft.severity_level))


async def check_removals_stick() -> None:
    print("10. a part the reporter's words removed stays removed")
    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    await text(out, NO_BONNET)
    AI["stubborn"] = True
    await tap(out, "side_left")
    check(parts() == ["Front Bumper"], "'the bonnet is not damaged', then a side tap re-read listing it: still out",
          parts())
    AI["shows"] = {1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Left Front Door"]}
    await album(out, 1, "m2a")
    check(parts() == ["Front Bumper", "Left Front Door"], "...and after new photos", parts())
    AI["stubborn"] = False
    await text(out, BONNET_BACK)
    check("Bonnet" in parts(), "'also the bonnet is scratched after all': back", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    await text(out, "the front bumper and bonnet are not damaged")
    check(parts() == [], "every part removed by words", parts())
    AI.update(stubborn=True, shows={1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Left Front Door"]})
    await album(out, 1, "m2z")
    check(parts() == ["Left Front Door"], "...then photos: only the new photo's part, not the removed ones", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    AI["drop"] = "Bonnet"
    await text(out, "the front bumper is dented, not scratched")
    check(parts() == ["Front Bumper"] and not session().damage_taken_out,
          "the model dropping the bonnet on its own (words about the bumper): not a removal",
          (parts(), session().damage_taken_out))
    AI.update(drop=None, shows={1: ["Front Bumper"], 3: ["Bonnet"]})
    await text(out, TIME_FIX)
    await album(out, 1, "m2n")
    check("Bonnet" in parts(), "...so a new photo of it brings it back", parts())


async def check_caption_order() -> None:
    print("11. captions before the first draft: before the details or after them")
    for how, captions, want in (
        ("a caption, then the template as a caption", ["front damage, close-ups follow", TEMPLATE_REPLY], "TST 4321"),
        ("the template as a caption, then 'sorry plate is TST 9999'", [TEMPLATE_REPLY, "sorry plate is TST 9999"],
         "TST 9999"),
    ):
        state.reset_session(str(CHAT))
        AI.update(FRESH_AI, sev={}, facts=True)
        READS.clear()
        out = Outbox()
        for caption in captions:
            await photo(out, caption=caption)
        await text(out, "Hit a pole while parking")
        check(session().draft.vehicle_info.plate_number == want, f"{how}: the first draft's plate is {want}",
              session().draft.vehicle_info.plate_number)
        words = next(c for c in captions if c != TEMPLATE_REPLY)
        check(len(READS) == 1 and words in READS[0][2], f"{how}: the first draft's AI is given the caption's words",
              READS)
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={}, facts=True)
    out = Outbox()
    await photo(out, caption="front damage, close-ups follow")
    await text(out, TEMPLATE_REPLY)
    check(session().draft.vehicle_info.plate_number == "TST 4321",
          "a caption, then the template typed: the typed plate (as section 7)", session().draft.vehicle_info.plate_number)


async def check_caption_keeps_story() -> None:
    print("12. a template line as a caption in review keeps what happened")
    out = await first_draft()
    await photo(out, caption="Vehicle Plate: TST 5555")
    check(session().description == "Hit a pole while parking" and "Hit a pole while parking" in READS[-1][2],
          "the story typed before is kept, and the redraft's AI has it", (session().description, READS[-1][2]))
    check(session().draft.vehicle_info.plate_number == "TST 5555", "the caption's plate is applied",
          session().draft.vehicle_info.plate_number)
    await photo(out, caption="What happened: Reversed into a bollard")
    check(session().description == "Reversed into a bollard", "a caption with its own 'What happened:' replaces it",
          session().description)


def make_person() -> None:
    db = SessionLocal()
    try:
        user = User(email="redraft.tester@example.com", username="redrafttester", name="Redraft Tester",
                    role="user", password_hash="!", ai_company_key_allowed=True)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(CHAT), user_id=user.id, linked_at=utc_now()))
        db.commit()
    finally:
        db.close()


async def run_all() -> None:
    with mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0), mock.patch.object(flow, "draft_report", fake_gemini):
        await check_correction_then_photos()
        await check_plain_album()
        await check_damage_edits_stick()
        await check_failed_redraft()
        await check_correction_keeps_list()
        await check_typed_details_win()
        await check_new_photo_parts()
        await check_added_severity()
        await check_removals_stick()
        await check_caption_order()
        await check_caption_keeps_story()


def main() -> int:
    init_db()
    make_person()
    logging.getLogger("app").setLevel(logging.CRITICAL)  # the failing AI's ERROR is expected in 5
    assert re.match(r"^P\d\d$", tg.photo_label(3)) and tg.photo_label(3) == "P04", tg.photo_label(3)
    asyncio.run(run_all())
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM REDRAFT-PHOTO CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
