"""The one piece of conversation logic every channel adapter calls into.

Keeping this channel-agnostic is the point of the adapter architecture in
docs/proposal.md section D: Telegram and WhatsApp both normalize down to
"chat id, free text, list of local photo file paths" and share everything
from here on -- drafting, summarizing, and (in the channel adapters)
rendering and confirming.
"""
import re
from dataclasses import dataclass
from typing import Optional

from app.ai.extraction import draft_report
from app.ai.keys import AiActor
from app.parts.prefill import item_key, item_source
from app.reports.schema import CoverPageInfo, InsuranceDetails, SecurityIncidentDraft, VehicleInfo
from app.reports.taxonomy import CANONICAL_DAMAGE_TYPES, CANONICAL_PARTS, CANONICAL_SEVERITIES, body_type_for


@dataclass
class DraftResult:
    draft: SecurityIncidentDraft
    summary_text: str
    # What the AI itself said, as a dict, before the template's typed facts
    # were merged in: kept on the case as Report.ai_draft, so a typed plate
    # or date is never shown as "AI-read" (GET /reports/{id} ai_read).
    ai_draft: Optional[dict] = None


# The firm's condition words (taxonomy.FIRM_CONDITION_TOKENS) that only
# ever describe damage. Cut, jammed, shifted, bent, slack and torn are left
# out: "he cut into my lane", "traffic was jammed", "the location shifted"
# are everyday corrections, and counting them as damage edits threw away
# the carried-over findings (review, 2026-11-08).
_DISTINCT_CONDITION_WORDS = (
    "grazed", "dented", "buckled", "deformed", "distorted", "crumpled", "warped",
    "cracked", "chipped", "faulty", "leaked", "rattle",
)


def _damage_vocabulary() -> re.Pattern:
    """Words that mean a reporter's message is about the damage itself, built
    from the same vocabulary the model chooses parts and damage types from,
    plus the firm's distinctive condition words ("the bumper is buckled,
    not cracked"), so a new canonical part is covered without touching
    this list."""
    words = {
        "damage", "damaged", "dent", "dented", "scratch", "scratched", "scrape", "scraped",
        "broken", "crack", "cracked", "severity", "part", "parts", "left", "right", "side", "panel",
    }
    # Words that appear in part names but do not, on their own, mean the
    # message is about damage: "number"/"plate" (a plate correction),
    # "front"/"rear" (a location: "at the rear carpark"), and the generic
    # tails of a few part names.
    skip = {"side", "undetermined", "not", "listed", "other", "and", "the",
            "number", "plate", "front", "rear", "system", "assembly", "trim"}
    for name in (*CANONICAL_PARTS, *CANONICAL_DAMAGE_TYPES, *CANONICAL_SEVERITIES, *_DISTINCT_CONDITION_WORDS):
        for word in re.findall(r"[a-z]+", name.lower()):
            if len(word) > 2 and word not in skip:
                words.add(word)
    return re.compile(r"\b(" + "|".join(sorted(map(re.escape, words))) + r")\b", re.IGNORECASE)


_DAMAGE_WORDS = _damage_vocabulary()


def edit_mentions_damage(text: str) -> bool:
    return bool(_DAMAGE_WORDS.search(text or ""))


def _severity_rank(level: Optional[str]) -> int:
    """Minor < Moderate < Severe (CANONICAL_SEVERITIES); -1 for none or
    anything else."""
    low = (level or "").strip().lower()
    return next((i for i, name in enumerate(CANONICAL_SEVERITIES) if low.startswith(name.lower())), -1)


def _carry_over_damage(
    draft: SecurityIncidentDraft, previous: SecurityIncidentDraft, new_words: str,
    new_photos: bool = False, taken_out: frozenset | set = frozenset(),
) -> SecurityIncidentDraft:
    """Keeps the photo-derived findings, and the reporter's own edits to
    them, stable across a redraft.

    Every redraft is a fresh model call, and on a real filing a time-only
    correction ("16:45 not 08:00") turned two parts with photo references,
    bounding boxes and confidence into one part with none of them, and
    moved the severity from Moderate to Severe. Reproduced 3 of 3 locally.

    The rule, by what is new since the draft under review was made
    (new_words: the reporter's messages since then; new_photos: photos
    added since then -- an album, a photo or image files in review):

    * words about the damage: the model's revised list stands, and only
      metadata it left blank is filled from the matching previous item;
    * otherwise the previous findings are carried over whole -- they hold
      the reporter's own damage edits -- and, when photos were added, every
      part the new read found that they don't have is added: what the new
      photos show. Not a part the reporter's damage words took off the list
      (taken_out): a re-read of the old photos must not put back a part
      they said isn't damaged. New parts can raise the overall severity,
      never lower it.

    Until 2026-12-11 only the reporter's LAST message counted and new
    photos didn't: once a correction had been typed, the damage only the
    photos added after it showed never reached the draft, and a damage edit
    whose redraft failed was lost to the next correction.
    """
    if not previous.damage_summary:
        return draft
    if not edit_mentions_damage(new_words):
        kept = {item_key(item.model_dump()) for item in previous.damage_summary}
        added = []
        for item in (draft.damage_summary or []) if new_photos else []:
            key = item_key(item.model_dump())
            if key is not None and key not in kept and key not in taken_out:
                added.append(item)
                kept.add(key)
        read_level = draft.severity_level
        draft.damage_summary = [item.model_copy(deep=True) for item in previous.damage_summary] + added
        parts = list(previous.damaged_parts or []) or [i.part for i in previous.damage_summary]
        draft.damaged_parts = parts + [i.part for i in added if i.part not in parts]
        if previous.severity_level:
            draft.severity_level = previous.severity_level
        if added and _severity_rank(read_level) > _severity_rank(draft.severity_level):
            draft.severity_level = read_level
        return draft
    # By item_key: two "Other / Not Listed" items are two parts by their
    # names, and must not take each other's findings.
    by_part = {item_key(item.model_dump()): item for item in previous.damage_summary}
    for item in draft.damage_summary or []:
        prev = by_part.get(item_key(item.model_dump()))
        if prev is None:
            continue
        # condition and its words go together: words without the matching
        # condition would print one thing and count another.
        if not item.condition and prev.condition:
            item.condition, item.condition_tokens = prev.condition, list(prev.condition_tokens or [])
        for field_name in ("damage_type", "severity", "photo_reference", "bbox_2d", "ai_confidence", "remarks"):
            if getattr(item, field_name) in (None, "", []) and getattr(prev, field_name) not in (None, "", []):
                setattr(item, field_name, getattr(prev, field_name))
        # The same part under the same name: if its side was inferred last
        # time, it still is.
        item.side_inferred = item.side_inferred or prev.side_inferred
    return draft


# The reporter's typed facts -- the template's, a button's, a correction
# taken -- as the session keeps them, and where the draft has them.
_TYPED_FACTS = (
    ("location", None, "location"),
    ("incident_datetime", None, "incident_datetime"),
    ("vehicle_plate", "vehicle_info", "plate_number"),
    ("insurer_name", "insurance_details", "insurer_name"),
    ("workshop_name", "insurance_details", "workshop_assigned"),
    ("claim_type", "insurance_details", "claim_type"),
    ("requested_by", "cover_page", "requested_by"),
)
_BOXES = {"vehicle_info": VehicleInfo, "insurance_details": InsuranceDetails, "cover_page": CoverPageInfo}
# Words that name a fact in a reporter's message ("the workshop is ...").
# Not "may" (a month, but mostly "it may be"), "am" or "when": everyday words.
_FACT_WORDS = {
    "location": {"location", "place", "address", "road", "street", "avenue", "jalan", "carpark", "junction", "highway"},
    "incident_datetime": {
        "time", "date", "morning", "afternoon", "evening", "night", "tonight", "today", "yesterday",
        "january", "february", "march", "april", "june", "july", "august", "september", "october", "november",
        "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    },
    "vehicle_plate": {"plate", "registration"},
    "insurer_name": {"insurer", "insurance", "insured"},
    "workshop_name": {"workshop", "garage"},
    "claim_type": {"claim"},
    "requested_by": {"requested", "requester", "instructed", "behalf"},
}
# A clock time: 16:45, 4.45, 4.45pm, 5 pm.
_CLOCK = re.compile(r"\b\d{1,2}(?:[:.]\d{2}\s*(?:am|pm)?|\s*(?:am|pm))\b", re.IGNORECASE)


def _tokens(text: str) -> set[str]:
    """Its words and numbers, lower case, a number without leading zeros
    ("08" is "8"): "TST9999", "TST 9999" and "tst-9999" are the same."""
    return {(t.lstrip("0") or "0") if t.isdigit() else t for t in re.findall(r"[a-z]+|\d+", (text or "").lower())}


def _words_change(fact: str, read: str, typed: str, words: list[str]) -> bool:
    """Whether the reporter's messages since `typed` was set change that
    fact to `read`, the AI's value: every word and number of it that the
    typed value doesn't have is in them ("the plate is actually TST 9999");
    or they name the fact and give part of it ("insurer is AIG" for "AIG
    Asia Pacific Insurance"); or, for the date and time, which the AI
    rewrites ("4.45pm" is "16:45"), they name it or give a clock time. The
    typed value written another way ("TST4321" for "TST 4321") is not a
    change."""
    text = "\n".join(words)
    said = _tokens(text)
    new = _tokens(read) - _tokens(typed)
    if not new:
        return False
    if new <= said:
        return True
    named = bool(_FACT_WORDS[fact] & said)
    if fact == "incident_datetime":
        return named or bool(_CLOCK.search(text))
    return named and bool(new & said)


def _typed_since(session, fact: str) -> int:
    """How many of the reporter's messages came before the fact's typed
    value was set: the first draft's (edits_before_details), or later by
    a template caption, a button or a correction taken (details_typed_at)."""
    at = (getattr(session, "details_typed_at", None) or {}).get(fact, 0)
    return max(at, getattr(session, "edits_before_details", 0))


def details_typed(session, facts) -> None:
    """The reporter has just set these facts (a template caption, a
    button): each wins over the AI's reading until they write something
    after it (build_draft). Call after any words of theirs are added."""
    at = dict(getattr(session, "details_typed_at", None) or {})
    for fact in facts:
        at[fact] = len(session.pending_edits)
    session.details_typed_at = at


def build_draft(description: str, photo_paths: list[str], session=None, *, actor: AiActor) -> DraftResult:
    """The draft and its chat summary. actor: who pays for the drafting call
    (the Telegram bot: the linked person, AiActor.for_user(id, "telegram"))."""
    # Hand the model what the reporter already told us, so a partial
    # correction ("the time was 16:45 not 08:00") has something to be applied
    # TO. Only on a redraft: on the first pass these values are what the
    # template just supplied, and repeating them back as context would invite
    # the model to treat its own echo as corroboration.
    known_facts: dict = {}
    if session is not None:
        # The side is the one fact the photo cannot be trusted for (see the
        # prompt), so it goes in on the first draft too: the person at the
        # car stated it, and nothing in the photo can corroborate or
        # contradict it.
        if getattr(session, "damaged_side", None):
            known_facts["side of the vehicle the damage is on (stated by the reporter at the car)"] = session.damaged_side
        if session.pending_edits:
            known_facts.update({
                "incident date and time": session.incident_datetime,
                "location": session.location,
                "vehicle plate": session.vehicle_plate,
            })
            # The findings from the previous draft, so a damage-related
            # correction is applied TO them rather than re-derived from a
            # blank slate (see _carry_over_damage for the non-damage case).
            previous = getattr(session, "draft", None)
            if previous is not None and previous.damage_summary:
                # An Other with its name ("Other / Not Listed: Rear air
                # vent"), so the redraft keeps what it is.
                known_facts["damage already identified from the photos"] = "; ".join(
                    item_source(item.model_dump())
                    + (f" ({item.damage_type}, {item.severity})" if item.damage_type or item.severity else "")
                    for item in previous.damage_summary
                )
                if previous.severity_level:
                    known_facts["overall severity"] = previous.severity_level
    draft = draft_report(description, photo_paths, known_facts or None, actor=actor)
    taken_out = set(getattr(session, "damage_taken_out", None) or ())
    if session is not None and session.pending_edits and getattr(session, "draft", None) is not None:
        # What is new since the draft under review was made (the counts
        # below, kept on the session): every message since then, not only
        # the last, so a damage edit whose redraft failed still counts; and
        # whether photos were added (_carry_over_damage's rule).
        new_words = "\n".join(session.pending_edits[getattr(session, "drafted_edits", 0):])
        new_photos = len(photo_paths) > getattr(session, "drafted_photos", 0)
        previous = session.draft
        draft = _carry_over_damage(draft, previous, new_words, new_photos, taken_out)
        if edit_mentions_damage(new_words):
            # The parts the reporter's damage words took off the list stay
            # off when photos are added later (unless words put them back).
            before = {item_key(item.model_dump()) for item in previous.damage_summary or []}
            after = {item_key(item.model_dump()) for item in draft.damage_summary or []}
            taken_out = (taken_out | (before - after)) - after
    # The AI's own reading (its earlier findings carried over are its own
    # too), taken before the template's answers are merged below.
    ai_draft = draft.model_dump()
    # Merging the reporter's typed template answers with the AI's draft.
    #
    # Two failure modes have to be avoided at once, and each earlier attempt
    # traded one for the other:
    #
    #  1. Overriding unconditionally meant a genuine correction sent as a
    #     later chat message ("the plate is actually ABC1234") was extracted
    #     correctly by the AI and then immediately discarded, silently
    #     reverting to the stale first-draft value.
    #  2. Pinning only on the first draft (the fix for 1) meant ANY follow-up
    #     message dropped every template field, because the redraft comes
    #     from an AI that has never seen the reporter's name, role or phone
    #     number -- those exist only in the template. Confirmed on a real
    #     filed report: name, role, contact, location and date/time were all
    #     stored empty, and the typed plate was replaced by one the model
    #     read off the photo.
    #
    # The rule (2026-12-11), fact by fact: a fact the reporter typed (the
    # template, a button, a correction taken) keeps its value unless their
    # words since it was set actually change it (_words_change: the new
    # value is in them, or they name the fact). A value the AI merely
    # guesses or reads off the photos never replaces a typed one; a typed
    # one the AI left empty is filled, so nothing is lost (failure mode 2);
    # and a correction the AI applies wins (failure mode 1) and becomes the
    # reporter's own value: a later re-read can't undo it.
    #
    # Until 2026-12-11 the template won outright only while no message at
    # all had been typed, then only filled blanks: a photo caption sent
    # before the template made the first draft count as a redraft (a plate
    # read off a photo beat the typed one), and after ANY message ("the time
    # was 16:45", a side tap) every value the AI gave won -- a type of claim
    # or workshop it guessed included. No change to what the AI is asked.
    taken: dict = {}
    if session is not None:
        for fact, box, attr in _TYPED_FACTS:
            typed = getattr(session, fact, None)
            if not typed:
                continue
            holder = getattr(draft, box, None) if box else draft
            read = getattr(holder, attr, None) if holder is not None else None
            later = session.pending_edits[_typed_since(session, fact):]
            if read and later and _words_change(fact, str(read), str(typed), later):
                taken[fact] = read
                continue
            if holder is None:
                holder = _BOXES[box]()
                setattr(draft, box, holder)
            setattr(holder, attr, typed)
        if getattr(session, "vehicle_body_type", None):
            if draft.vehicle_info:
                draft.vehicle_info.body_type = session.vehicle_body_type

    if draft.vehicle_info:
        draft.vehicle_info.body_type = body_type_for(
            draft.vehicle_info.make,
            draft.vehicle_info.model,
            draft.vehicle_info.body_type
        )

    result = DraftResult(draft=draft, summary_text=summarize(draft), ai_draft=ai_draft)
    if session is not None:
        # What this draft is made from: the next redraft's new photos and
        # words are the ones after these. Set here, last, in the one place
        # every channel drafts through; the caller keeps the draft at once.
        session.drafted_photos = len(photo_paths)
        session.drafted_edits = len(session.pending_edits)
        session.damage_taken_out = taken_out
        # A correction taken is the reporter's value from now on (and what
        # the next redraft's known facts say).
        for fact, value in taken.items():
            setattr(session, fact, value)
        details_typed(session, taken)
    return result


# Only facts the report prints (2026-11-04): the cover page's requested-by
# and type of claim, the workshop, the vehicle, the accident, and the side
# (the one fact a photo can't be trusted for). Name, role, contact and
# "reported to authorities" were asked, never printed, and a blank police
# answer was recorded as "No".
TEMPLATE_PROMPT = (
    "📋 *Report details*\n\n"
    "Please fill in the fields below and send them back. I'll work out the "
    "*damaged parts* from your photos.\n\n"
    "Vehicle Plate: \n"
    "Requested by (insurer / company): \n"
    "Type of claim (Own damage / Third party): \n"
    "Workshop: \n"
    "Date/time of accident: \n"
    "Damaged Side (Left / Right / Front / Rear): \n"
    "What happened: "
)


def build_template_prompt() -> str:
    # Date/Time used to be pre-filled with the moment the template was sent.
    # Reporters who left it as-is recorded the wrong accident date (pinned
    # over the date the AI read from their description).
    return TEMPLATE_PROMPT


_FIELD_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("plate", re.compile(r"^\s*vehicle\s*plate\s*:\s*(.*)$", re.IGNORECASE)),
    ("requested_by", re.compile(r"^\s*requested\s*by[^:]*:\s*(.*)$", re.IGNORECASE)),
    ("claim_type", re.compile(r"^\s*(?:type\s*of\s*claim|claim\s*type)[^:]*:\s*(.*)$", re.IGNORECASE)),
    ("workshop", re.compile(r"^\s*workshop[^:]*:\s*(.*)$", re.IGNORECASE)),
    ("datetime", re.compile(r"^\s*date\s*/?\s*time[^:]*:\s*(.*)$", re.IGNORECASE)),
    ("side", re.compile(r"^\s*damaged\s*side[^:]*:\s*(.*)$", re.IGNORECASE)),
    ("description", re.compile(r"^\s*(?:what\s*happened|description)\s*:\s*(.*)$", re.IGNORECASE)),
    # Asked by older templates; still read when someone types them.
    ("location", re.compile(r"^\s*location\s*:\s*(.*)$", re.IGNORECASE)),
    ("insurer", re.compile(r"^\s*insurer[^:]*:\s*(.*)$", re.IGNORECASE)),
]


def parse_template_reply(text: str) -> Optional[dict]:
    """Pulls the reporter-filled fields out of a reply to build_template_prompt().
    Resilient: extracts any matching fields provided by user without requiring all labels."""
    values: dict[str, list[str]] = {}
    current_field: Optional[str] = None
    for line in text.splitlines():
        if not line.strip():
            current_field = None
            continue
        for key, pattern in _FIELD_PATTERNS:
            m = pattern.match(line)
            if m:
                values[key] = [m.group(1).strip()]
                current_field = key
                break
        else:
            if current_field == "description":
                values["description"].append(line.strip())

    # If neither description nor plate nor name were parsed, treat as unparsed
    if not values:
        return None

    def get(key: str) -> str:
        return " ".join(values.get(key, [])).strip()

    return {
        "vehicle_plate": get("plate") or None,
        "requested_by": get("requested_by") or None,
        "claim_type": get("claim_type") or None,
        "damaged_side": get("side") or None,
        "insurer_name": get("insurer") or None,
        "workshop_name": get("workshop") or None,
        "location": get("location") or None,
        "incident_datetime": get("datetime") or None,
        "description": get("description") or text,
    }


# INTAKE_USER_FIELDS on (app/reports/user_fields.py): a correction sent while
# the draft waits for Confirm goes to the AI, which never fills the workshop
# -- so a workshop in it would be lost and the template's old one kept. A
# "Workshop: ..." line (or "Workshop name: ...") is the person's own words and
# is applied as typed by them, on Telegram and WhatsApp alike; nothing else
# is read as one ("Workshop estimate:", "Workshop address:", "Workshops:").
# "-" or "none" clears it; an empty "Workshop:" line (the template sent
# again) leaves it as it is. A correction that only mentions a workshop gets
# the hint to send the line. Off: none of this, as before.
WORKSHOP_LINE_HINT = (
    "To set or change the workshop, send it on a line of its own, as in the template:\n"
    "Workshop: <the workshop's name>"
)
_CORRECTION_WORKSHOP = re.compile(r"^\s*workshop(?:\s+name)?\s*:\s*(\S.*)$", re.IGNORECASE)
_EMPTY_WORKSHOP_LINE = re.compile(r"^\s*workshop(?:\s+name)?\s*:\s*$", re.IGNORECASE)
_WORKSHOP_WORD = re.compile(r"\bworkshops?\b", re.IGNORECASE)
_CLEARS = {"-", "none"}


def correction_workshop(session, text: str) -> Optional[str]:
    """While INTAKE_USER_FIELDS is on, the workshop in a correction: the
    last "Workshop:" line's value becomes the session's workshop (a
    person's, as the template's), "-" or "none" clears it, and the reply
    to send says so ("Workshop set to: X", "Workshop cleared.", and which
    line was taken when there were several). A correction that mentions a
    workshop without that line returns WORKSHOP_LINE_HINT; one with only an
    empty "Workshop:" line, or no workshop at all, returns None and changes
    nothing. Off: None, nothing changed."""
    from app.reports import user_fields

    if not user_fields.on():
        return None
    lines = (text or "").splitlines()
    values = [m.group(1).strip() for line in lines if (m := _CORRECTION_WORKSHOP.match(line))]
    if values:
        value = values[-1]
        if value.lower() in _CLEARS:
            session.workshop_name = None
            reply = "Workshop cleared."
        else:
            session.workshop_name = value
            reply = f"Workshop set to: {value}"
        if len(values) > 1:
            reply += f"\n(You sent {len(values)} Workshop: lines; the last one was taken.)"
        return reply
    if any(_EMPTY_WORKSHOP_LINE.match(line) for line in lines):
        return None
    return WORKSHOP_LINE_HINT if _WORKSHOP_WORD.search(text or "") else None


# Telegram caps a message at 4096 characters. A real assessment can carry 18
# damage lines plus a long AI description, so the budget is enforced rather
# than hoped for -- and it's the DESCRIPTION that gets trimmed, never the
# damage list, because the parts list is the thing the reporter is being
# asked to verify.
_MAX_MESSAGE_CHARS = 3900

_SEVERITY_DOT = {"severe": "🔴", "moderate": "🟠", "minor": "🟢"}


def _severity_dot(severity: Optional[str]) -> str:
    """Colour-codes a part by severity, matching the dashboard's severity
    colours. Unrated deliberately gets a neutral dot rather than green --
    "nobody has assessed this" is not the same as "it's fine"."""
    return _SEVERITY_DOT.get((severity or "").strip().lower(), "⚪")


def _damage_lines(draft: SecurityIncidentDraft) -> list[str]:
    """One line per damaged part.

    Uses damage_summary rather than the bare damaged_parts name list, so the
    severity and damage type the AI already produced are actually shown --
    previously both were discarded into a single comma-separated run of
    names, which is the hardest possible shape to check against a vehicle.
    """
    items = draft.damage_summary or []
    if items:
        # The condition in the firm's words first -- what Annex A will
        # print -- then the AI's damage type when it says something else.
        return [
            f"{_severity_dot(i.severity)} {item_source(i.model_dump())}"
            + "".join(f" · {v}" for v in dict.fromkeys(v for v in (i.condition, i.damage_type) if v))
            for i in items
        ]
    # Older drafts (and any extraction that returned only names) still render.
    return [f"⚪ {p}" for p in (draft.damaged_parts or [])]


def summarize(draft: SecurityIncidentDraft) -> str:
    """Draft summary for the reporter to check before confirming.

    Grouped into sections with *bold* headers -- rendered by Telegram with
    parse_mode="Markdown" and by WhatsApp/Twilio natively, so one function
    serves both channels. Previously this was a flat run of "Label: value"
    lines sent as plain text, with the long description wedged between the
    facts and the call-to-action at the very top where it scrolled away.

    Order is deliberate: what the vehicle is and how bad it is first, then
    the damage list to check, then context, then the prose, then the action.
    """
    vehicle_bits = [b for b in [draft.vehicle_info.make if draft.vehicle_info else None,
                                draft.vehicle_info.model if draft.vehicle_info else None] if b]
    vehicle_name = " ".join(vehicle_bits) or draft.vehicle_details
    plate = draft.vehicle_info.plate_number if draft.vehicle_info else None

    body = draft.vehicle_info.body_type if draft.vehicle_info else None
    body_tag = f" ({body})" if body else ""

    # Only pair the plate with a real make/model. A generic "Vehicle" beside
    # a genuine plate number reads as though the make is unknown-but-stated.
    if plate and vehicle_name:
        head = f"🚗 *{plate}* · {vehicle_name}{body_tag}"
    elif plate:
        head = f"🚗 *{plate}*{body_tag}"
    else:
        head = f"🚗 *{vehicle_name or 'Vehicle'}*{body_tag}"
    lines = [head]

    damage = _damage_lines(draft)
    if draft.severity_level or damage:
        count = f"{len(damage)} damaged part{'' if len(damage) == 1 else 's'}" if damage else "no parts listed"
        sev = f"{_severity_dot(draft.severity_level)} *{draft.severity_level.upper()}*" if draft.severity_level else "⚪ *UNRATED*"
        lines.append(f"{sev} · {count}")

    if damage:
        lines += ["", "🔧 *Damage Found*", *damage]

    incident = []
    if draft.accident_type:
        incident.append(draft.accident_type)
    where_when = " · ".join(b for b in [draft.location, draft.incident_datetime] if b)
    if where_when:
        incident.append(where_when)
    # No "Police report: No" line: the template doesn't ask, so a "No"
    # here was an answer nobody gave.
    if incident:
        lines += ["", "📍 *Incident*", *incident]

    reporter = []
    if draft.reporter_name or draft.reporter_role:
        reporter.append(" · ".join(b for b in [draft.reporter_name, draft.reporter_role] if b))
    if draft.reporter_contact:
        reporter.append(f"📞 {draft.reporter_contact}")
    if reporter:
        lines += ["", "👤 *Reporter*", *reporter]

    if draft.people_involved:
        lines += ["", "👥 *People Involved*", *[f"• {p.name}" + (f" ({p.role})" if p.role else "") for p in draft.people_involved]]
    if draft.witnesses:
        lines += ["", "👁 *Witnesses*", *[f"• {w.name}" for w in draft.witnesses]]
    if draft.immediate_actions:
        lines += ["", "🚨 *Immediate Actions*", draft.immediate_actions]

    # Claim & Governance details
    ins_lines = []
    if draft.cover_page and draft.cover_page.requested_by:
        ins_lines.append(f"📨 *Requested by:* {draft.cover_page.requested_by}")
    if draft.insurance_details:
        if draft.insurance_details.insurer_name:
            ins_lines.append(f"🏢 *Insurer:* {draft.insurance_details.insurer_name}")
        if draft.insurance_details.workshop_assigned:
            ins_lines.append(f"🔧 *Workshop:* {draft.insurance_details.workshop_assigned}")
        if draft.insurance_details.claim_type:
            ins_lines.append(f"📋 *Claim Type:* {draft.insurance_details.claim_type}")
    if ins_lines:
        lines += ["", "💼 *Claim Governance*", *ins_lines]

    # Named rather than silently omitted: a blank location is something the
    # reporter can fix in their next message, but only if they notice it.
    missing = [label for label, value in
               [("location", draft.location), ("date/time", draft.incident_datetime)] if not value]
    if missing:
        lines += ["", f"⚠️ *Missing:* {', '.join(missing)} — tell me and I'll add it"]

    # A part the model could name but not place left/right gets no 3D
    # marker on the dashboard. The reporter is standing at the car and knows
    # the side instantly, so ask -- their reply comes back through the
    # redraft, where the model applies a stated side reliably.
    unsided = sorted({item.part.replace(" (side undetermined)", "")
                      for item in (draft.damage_summary or [])
                      if "(side undetermined)" in item.part})
    if unsided:
        lines += ["", f"❓ *Which side?* {', '.join(unsided)} — reply e.g. "
                      "\"the damage is on the right side\" and I'll place it"]

    footer = ["", "━━━━━━━━━━━━━━", "✅ Reply *confirm* to generate the PDF",
              "✏️ Or tell me what to change"]

    fixed = "\n".join(lines + footer)
    description = draft.description or ""
    room = _MAX_MESSAGE_CHARS - len(fixed) - len("\n\n📝 *What Happened*\n")
    if description and room > 120:
        if len(description) > room:
            description = description[: room - 40].rstrip() + "… _(full text in the PDF)_"
        lines += ["", "📝 *What Happened*", description]

    return "\n".join(lines + footer)


def combined_description(session) -> str:
    parts = [session.description or "", *session.pending_edits]
    return "\n".join(p for p in parts if p)


# ----------------------------------------- full detection (contract 10, T)
#
# settings.telegram_full_detection: a staff report goes to the website's
# intake pipeline (intake/telegram_bridge.py) instead of build_draft. What
# the reporter typed becomes the draft's facts and notes, and the reading
# comes back to the chat as summarize_detection's lines.

# The damage list's lines in the chat, at most: the rest are on the website.
MAX_DETECTION_PARTS = 25
# Suggestions named in the chat, at most (the website lists them all).
MAX_SUGGESTION_NAMES = 5


def detection_facts(session) -> dict:
    """The template's printed facts (TEMPLATE_PROMPT), for the draft's form:
    as on the bot's first draft, they win over what the AI reads
    (telegram_bridge.initial_data)."""
    return {
        "vehicle_plate": session.vehicle_plate,
        "requested_by": getattr(session, "requested_by", None),
        "claim_type": getattr(session, "claim_type", None),
        "insurer_name": getattr(session, "insurer_name", None),
        "workshop_name": getattr(session, "workshop_name", None),
        "location": session.location,
        "incident_datetime": session.incident_datetime,
        "vehicle_body_type": getattr(session, "vehicle_body_type", None),
    }


def detection_notes(session) -> str:
    """The draft's reporter notes, which the reading is given as the
    reporter's words (pipeline._read_into): everything they wrote, and the
    side they stated at the car -- the one fact a photo can't be trusted
    for, which the reading's prompt takes from the reporter ("If the
    reporter stated the side, use it"), as build_draft's known facts did."""
    lines = [combined_description(session)]
    if getattr(session, "damaged_side", None):
        lines.append(f"Damaged side (stated by the reporter at the car): {session.damaged_side}")
    return "\n".join(line for line in lines if line)


def _detected_line(item: dict) -> str:
    """One damage-list item as _damage_lines words a draft's: the
    severity's dot, the part, then the firm's condition and the AI's damage
    type when it says something else."""
    words = dict.fromkeys(v for v in (item.get("condition"), item.get("damage_type")) if v)
    return f"{_severity_dot(item.get('severity'))} {item_source(item)}" + "".join(f" · {v}" for v in words)


def summarize_detection(outcome) -> str:
    """The reading's answer for the chat (telegram_bridge.Outcome): the car,
    the parts on the damage list, and the suggestions waiting for a person
    on the website -- the zone reads', the second look's and the linked
    parts (contract 10), never ticked. Plain text: part names carry
    brackets and slashes that Markdown would trip over."""
    lines: list[str] = []
    vehicle = outcome.vehicle or {}
    name = " ".join(b for b in (vehicle.get("make"), vehicle.get("model")) if b)
    head = " · ".join(b for b in (vehicle.get("plate_number"), name) if b)
    if head:
        lines.append(f"🚗 {head}")

    parts = list(outcome.parts or [])
    count = len(parts)
    lines.append(f"🔧 {count} damaged part{'' if count == 1 else 's'} found" if count
                 else "🔧 No damaged parts on the list yet")
    lines += [_detected_line(item) for item in parts[:MAX_DETECTION_PARTS]]
    if count > MAX_DETECTION_PARTS:
        lines.append(f"… and {count - MAX_DETECTION_PARTS} more on the website")

    suggestions = list(outcome.suggestions or [])
    if suggestions:
        linked = sum(1 for it in suggestions if it.get("source") == "link")
        names = [str(it.get("name") or it.get("part")) for it in suggestions[:MAX_SUGGESTION_NAMES]]
        more = len(suggestions) - len(names)
        lines += [
            "",
            f"💡 {len(suggestions)} suggestion{'' if len(suggestions) == 1 else 's'} to decide on the website"
            + (f" ({linked} linked to parts on the list)" if linked else ""),
            ", ".join(names) + (f" +{more} more" if more else ""),
        ]
    return "\n".join(lines)
