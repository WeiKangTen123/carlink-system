"""WhatsApp end to end: a draft under review, corrections, photos added,
confirm -- through the real webhook handler, the real build_draft and the
real filing, with a fake Gemini (no AI call).

The redraft rules (flow._carry_over_damage, build_draft) are shared with
Telegram; WhatsApp reaches them its own way: photos sent in review make no
redraft of their own (the next message's redraft has them), and there are
no captions. Checked here, from the third review's WhatsApp probe:

  1. the first draft from the template: the typed plate and date/time, the
     parts the photos show;
  2. a time correction keeps the list; "the bonnet is not damaged" takes
     the bonnet out;
  3. a photo in review: no AI call, "Got it -- 3 photo(s)";
  4. the next message's redraft reads all 3 photos: a part the new photo
     shows that was already listed adds nothing; a new part is added and
     the reply says "New from your photos: ..."; a part the reporter's
     words took off the list never comes back from the new photo, even
     when the words had no removal cue ("the bonnet was like that when I
     bought it");
  5. confirm files the draft as shown: the corrected plate and time, the
     parts;
  6. a part the AI keeps though the words say it's out ("the bonnet is not
     damaged", a stubborn re-read) stays listed, and nothing is asked:
     Telegram asks "Take Bonnet off the list?" with buttons (flow.
     _removal_asks), WhatsApp has none, so the AI's list stands, as before;
  7. (F4, 14 Dec 2026) "plate salah, TST 9999" with a read that never picks
     the plate out of the words: with TELEGRAM_PLATE_FROM_WORDS on, TST 9999
     at once, and filed (flow._plate_from_words, shared with Telegram); off
     (the default), the typed plate, as before;
  8. (M4, 20 Dec 2026) the plate read off a photo (AIR 0001) differing from
     the typed TST 4321: with TELEGRAM_PLATE_CHECK on, WhatsApp's chat is
     as with it off -- the same replies, no question about the plate, no
     plate check on the draft or the filed case (flow.check_plate runs in
     Telegram's staff chat only).

AI readiness, the signed-in user, the media download and the PDF are
patched; a temporary database and storage folder; no Twilio, no network.
Made-up numbers, plates and people only.

    python scripts/test_whatsapp_redraft.py
"""
import asyncio
import logging
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="whatsapp-redraft-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_BOT_TOKEN", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
             "CARLINK_STACK", "INTAKE_USER_FIELDS", "TELEGRAM_PLATE_CHECK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402

import app.channels.whatsapp as wa  # noqa: E402
import app.conversation.flow as flow  # noqa: E402
from app.conversation import state  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import Report, User  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft  # noqa: E402
from app.reports.taxonomy import CANONICAL_SEVERITIES  # noqa: E402

FROM = "whatsapp:+60000000001"  # made up
CHAT = f"whatsapp:{FROM}"
_photo = Path(_tmp, "sample.jpg")
Image.new("RGB", (64, 48), (200, 60, 30)).save(_photo, "JPEG")
FAILS: list = []

TEMPLATE = (
    "Vehicle Plate: TST 4321\n"
    "Requested by (insurer / company): Test Requester Co\n"
    "Type of claim (Own damage / Third party): Own damage\n"
    "Workshop: Test Workshop\n"
    "Date/time of accident: 2026-12-01 08:00\n"
    "Damaged Side (Left / Right / Front / Rear): Front\n"
    "What happened: Hit a pole while parking"
)


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# --- the fake Gemini --------------------------------------------------------------

AI: dict = {}
READS: list = []  # per AI call: (photos it was sent, the words)


def fake_gemini(description, photo_paths, known_facts=None, **_kw):
    """draft_report without AI: AI["shows"] (photo number -> the parts it
    shows), then the words -- a line saying a part "is not damaged" takes
    it out -- unless AI["stubborn"] (a re-read that ignores the words).
    AI["drop"]: parts this read leaves out. The plate from the words' last
    "the plate is actually ..." (else one read off a photo) -- with
    AI["deaf_plate"], the plate it was told as a known fact (a read that
    never picks it out of the words) -- 16:45 once the words say so."""
    READS.append((len(photo_paths), description))
    found: dict = {}
    shows = AI.get("shows") or {}
    for n in range(1, len(photo_paths) + 1):
        for part in shows.get(n, []):
            found.setdefault(part, f"P{n:02d}")
    if not AI.get("stubborn"):
        for line in description.splitlines():
            if "not damaged" in line.lower():
                for part in [p for p in found if p.lower() in line.lower()]:
                    found.pop(part)
    for part in AI.get("drop", []):
        found.pop(part, None)
    items = [DamageSummaryItem(part=p, damage_type="Dent", severity="Moderate", photo_reference=ref,
                               ai_confidence="High") for p, ref in found.items()]
    said = re.findall(r"plate is (?:actually )?([A-Z]{3} ?\d{4})", description)
    if AI.get("deaf_plate"):
        said = [(known_facts or {}).get("vehicle plate") or "AIR 0001"]
    return SecurityIncidentDraft(
        description="(fake read)", damage_summary=items, damaged_parts=[i.part for i in items],
        severity_level=CANONICAL_SEVERITIES[1] if items else None,
        incident_datetime="2026-12-01 16:45" if "16:45" in description else "2026-11-30 10:00",
        vehicle_info={"plate_number": said[-1] if said else "AIR 0001"},
    )


# --- fake WhatsApp ----------------------------------------------------------------

class FakeRequest:
    def __init__(self, form):
        self._form = form

    async def form(self):
        return self._form


_downloads = [0]


async def fake_download(chat_id, url, index):
    _downloads[0] += 1
    dest = Path(_tmp, f"wa_{_downloads[0]}.jpg")
    shutil.copy(_photo, dest)
    return str(dest)


def fake_render_pdf(data, photo_paths, output_path, report_id=None, **_kw):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 fake report\n%%EOF\n")


async def send(body: str = "", media: int = 0) -> str:
    """One WhatsApp message (words, or `media` photos): the reply's text."""
    form = {"From": FROM, "Body": body, "NumMedia": str(media)}
    for i in range(media):
        form[f"MediaUrl{i}"] = f"https://api.twilio.com/2010-04-01/Accounts/ACx/Messages/MMx/Media/ME{i}"
    response = await wa.whatsapp_webhook(FakeRequest(form))
    return response.body.decode()


def draft():
    return state.find_session(CHAT).draft


def parts() -> list[str]:
    return [i.part for i in draft().damage_summary or []]


def last_filed() -> dict:
    db = SessionLocal()
    try:
        report = db.query(Report).order_by(Report.created_at.desc()).first()
        return report.data if report else {}
    finally:
        db.close()


# --- the checks -------------------------------------------------------------------

async def case(label: str, photo3: list[str], removal: str, drop: list[str] | None = None) -> str:
    """A case: 2 photos, the template, a time correction, `removal`, a third
    photo showing `photo3`, a plate correction; the last reply."""
    print(label)
    state.reset_session(CHAT)
    AI.clear()
    AI["shows"] = {1: ["Front Bumper"], 2: ["Bonnet"]}
    READS.clear()
    await send(media=2)
    reply = await send(TEMPLATE)
    check(parts() == ["Front Bumper", "Bonnet"] and draft().vehicle_info.plate_number == "TST 4321"
          and draft().incident_datetime == "2026-12-01 08:00",
          "the template's first draft: the photos' parts, the typed plate and time",
          (parts(), draft().vehicle_info.plate_number, draft().incident_datetime))
    await send("correction: the time was 16:45 not 08:00")
    check(parts() == ["Front Bumper", "Bonnet"] and draft().incident_datetime == "2026-12-01 16:45",
          "a time correction: the list kept, the time corrected", (parts(), draft().incident_datetime))
    AI["drop"] = drop or []
    await send(removal)
    AI["drop"] = []
    check(parts() == ["Front Bumper"], f"{removal!r}: the bonnet off the list", parts())
    calls = len(READS)
    AI["shows"] = {1: ["Front Bumper"], 3: photo3}
    if "Bonnet" in photo3:
        AI["stubborn"] = True
    reply = await send(media=1)
    check(len(READS) == calls and "3 photo(s)" in reply, "a photo in review: no AI call, '3 photo(s)'", reply)
    reply = await send("the plate is actually TST 9999")
    check(READS[-1][0] == 3 and draft().vehicle_info.plate_number == "TST 9999",
          "the next message's redraft reads all 3 photos; the plate corrected",
          (READS[-1][0], draft().vehicle_info.plate_number))
    return reply


async def run_all() -> None:
    db = SessionLocal()
    user = db.query(User).filter(User.username == "waredrafttester").one()
    db.close()
    with mock.patch.object(wa, "ensure_ai_ready", lambda *_a, **_k: None), \
            mock.patch.object(wa, "current_user", lambda _req: user), \
            mock.patch.object(wa, "_download_media", fake_download), \
            mock.patch.object(wa, "render_pdf", fake_render_pdf), \
            mock.patch.object(flow, "draft_report", fake_gemini):
        reply = await case("1. the new photo shows a part already listed", ["Front Bumper"], "the bonnet is not damaged")
        check(parts() == ["Front Bumper"] and "New from your photos" not in reply,
              "nothing added, nothing said as new", (parts(), reply))

        reply = await case("2. the new photo shows a new part", ["Left Front Door"], "the bonnet is not damaged")
        check(parts() == ["Front Bumper", "Left Front Door"], "the new photo's door added", parts())
        check("New from your photos: Left Front Door" in reply, "...and the reply says so", reply)
        reply = await send("confirm")
        data = last_filed()
        check("Report saved" in reply and [i.get("part") for i in data.get("damage_summary") or []]
              == ["Front Bumper", "Left Front Door"], "confirm files the parts shown", data.get("damage_summary"))
        check(((data.get("vehicle_info") or {}).get("plate_number"), data.get("incident_datetime"))
              == ("TST 9999", "2026-12-01 16:45"), "...with the corrected plate and time",
              (data.get("vehicle_info"), data.get("incident_datetime")))

        await case("3. the bonnet off by words with no removal cue, then a new photo of it",
                   ["Bonnet", "Left Front Door"], "the bonnet was like that when I bought it", drop=["Bonnet"])
        check(parts() == ["Front Bumper", "Left Front Door"],
              "the bonnet (it went after words) isn't re-added; the door is", parts())

        print("4. a part the AI keeps though the words say it's out")
        state.reset_session(CHAT)
        AI.clear()
        AI["shows"] = {1: ["Front Bumper"], 2: ["Bonnet"]}
        AI["stubborn"] = True
        READS.clear()
        await send(media=2)
        await send(TEMPLATE)
        reply = await send("the bonnet is not damaged")
        check(len(READS) == 2 and parts() == ["Front Bumper", "Bonnet"] and "off the list?" not in reply
              and not state.find_session(CHAT).damage_taken_out,
              "'the bonnet is not damaged', the re-read keeping it: still listed, nothing asked (no buttons)",
              (len(READS), parts(), reply))

        print("5. (F4) a plate the words give, the read not picking it out: TELEGRAM_PLATE_FROM_WORDS off, then on")
        for switch in ("off", "on"):
            with mock.patch.object(flow.settings, "telegram_plate_from_words", switch):
                state.reset_session(CHAT)
                AI.clear()
                AI.update(shows={1: ["Front Bumper"], 2: ["Bonnet"]}, deaf_plate=True)
                READS.clear()
                await send(media=2)
                await send(TEMPLATE)
                await send("plate salah, TST 9999")
                want = "TST 9999" if switch == "on" else "TST 4321"
                check(draft().vehicle_info.plate_number == want and state.find_session(CHAT).vehicle_plate == want,
                      f"{switch}: 'plate salah, TST 9999', the read giving the typed TST 4321 back: "
                      + ("TST 9999 at once" if switch == "on" else "TST 4321, as before"),
                      draft().vehicle_info.plate_number)
                await send("confirm")
                check((last_filed().get("vehicle_info") or {}).get("plate_number") == want, f"{switch}: ...and filed",
                      last_filed().get("vehicle_info"))

        print("6. (M4) the plate read differing from the typed one: TELEGRAM_PLATE_CHECK off, then on -- the same")
        replies: dict = {}
        for switch in ("off", "on"):
            with mock.patch.object(flow.settings, "telegram_plate_check", switch):
                state.reset_session(CHAT)
                AI.clear()
                AI.update(shows={1: ["Front Bumper"], 2: ["Bonnet"]})
                READS.clear()
                said = [await send(media=2), await send(TEMPLATE), await send("the bonnet is dented too")]
                check(draft().vehicle_info.plate_number == "TST 4321"
                      and state.find_session(CHAT).ai_draft["vehicle_info"]["plate_number"] == "AIR 0001"
                      and draft().plate_check is None and "plate_check" not in draft().model_dump()
                      and not any("number plate in your photos" in reply for reply in said),
                      f"{switch}: the read AIR 0001, the typed TST 4321: no question, no plate check", said)
                said.append(await send("confirm"))
                check("plate_check" not in last_filed(), f"{switch}: ...and none filed", last_filed().get("plate_check"))
                # The same but for the new case's id in its link.
                replies[switch] = [re.sub(r"/reports/[0-9a-f]+", "/reports/<id>", reply) for reply in said]
        check(replies["on"] == replies["off"], "...every reply the same with the switch on as off (the case's id aside)",
              (replies["off"], replies["on"]))


def make_person() -> None:
    db = SessionLocal()
    try:
        db.add(User(email="wa.redraft.tester@example.com", username="waredrafttester", name="WA Redraft Tester",
                    role="user", password_hash="!", ai_company_key_allowed=True))
        db.commit()
    finally:
        db.close()


def main() -> int:
    init_db()
    make_person()
    logging.getLogger("app").setLevel(logging.CRITICAL)
    asyncio.run(run_all())
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL WHATSAPP REDRAFT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
