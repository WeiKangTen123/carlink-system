"""AI extraction + drafting for the security incident report (Phase 0).

One Gemini call: takes the reporter's free-text description plus any
photos, and returns a validated SecurityIncidentDraft via structured
outputs. This intentionally collapses the "extraction / vision tagging /
drafting" three-call design from docs/proposal.md section H into a single
call for Phase 0 -- split them out in Phase 2 once damage-item tagging
needs its own confidence scoring and multiple-choice fallback.

Runs through a fallback chain of models (GEMINI_MODEL_CHAIN in .env) so
that hitting one free-tier model's RPM/TPM/RPD quota doesn't stop the bot
-- each model has its own independent quota bucket. If every model in the
chain fails, the caller (channels/telegram.py, channels/whatsapp.py) tells
the reporter drafting failed rather than fabricating a report.

The draft is never final on its own: conversation/flow.py always shows it
back to the reporter for confirmation before a PDF is generated.
"""
import json
import logging
import re

from app.ai import prompt_packs, runs
from app.ai.evidence import clean_box
from app.ai.keys import AiActor
from app.ai.structured import call_structured, image_part
from app.config import READ_PACKS, pack_list, settings
from app.reports import user_fields
from app.reports.firm_words import apply_firm_words
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft
from app.reports.taxonomy import (
    BODY_TYPES,
    CANONICAL_DAMAGE_TYPES,
    CANONICAL_PARTS,
    CANONICAL_SEVERITIES,
    FIRM_CONDITION_TOKENS,
    FIRM_REMARKS,
    damage_type_from_tokens,
    firm_condition,
    split_side,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are an expert Singapore Automotive Loss Adjuster & Forensic Assessor drafting an official "
    "Car Incident & Insurance Claim Assessment Report for Carlink System, based on photos, documents, "
    "and free-text descriptions sent over chat or uploaded.\n"
    "Every field below is optional -- leave it null or empty unless it is actually stated by the "
    "reporter, directly visible in a photo, or clearly legible in an uploaded document (such as an LTA log card, "
    "police report, or workshop estimate). A human surveyor reviews and corrects this draft before it is "
    "finalized, so an honest gap (null) is always better than a plausible-sounding guess.\n"
    "1. First, write 'description' in clear, professional loss-adjuster English, summarizing what happened based "
    "strictly on what was reported and visible in the photos and evidence. Every structured field below must be "
    "consistent with this description: if a specific accident type, damaged part, severity, or insurer is named in "
    "'description', the matching structured field must reflect that fact -- never leave 'accident_type', "
    "'damaged_parts', 'severity_level', or 'category' null/empty when you've already stated that exact fact in "
    "the description you just wrote.\n"
    "2. Set 'category' to 'Vehicle Collision or Damage' for vehicle incidents, or the other security categories, based on what was actually described.\n"
    "3. For vehicle incidents:\n"
    "   - Set 'accident_type' if the described events make the type clear (e.g. Collision with another vehicle, Rear-end collision, Side impact, Front impact, Parked vehicle hit, Single vehicle accident, Hit-and-run, Scrape / minor contact).\n"
    "   - Populate 'vehicle_info' with make, model, plate_number, color, year, body_type, and driver details that are actually mentioned or legible in photos or documents. Also extract:\n"
    "     * 'odometer_reading': the odometer digits exactly as read on the dashboard/speedometer cluster, leading zeros kept, then the unit (e.g. '058615 Km'); or as stated.\n"
    "     * 'date_of_registration': the date of first registration, only as printed on the LTA log card or another registration document -- never worked out from the year or the plate.\n"
    "     * 'transmission': 'Automatic', 'Manual', or 'CVT' if stated or clearly identifiable from interior photos.\n"
    "     * 'vin' (chassis number) and 'engine_number' if visible on vehicle identification plates, log cards, or stated.\n"
    "     * 'point_of_impact': primary contact area e.g. 'Rear centre', 'Front LH corner', 'Driver side rear quarter'.\n"
    "     * 'paintwork_condition': 'Good', 'Scratched', 'Resprayed', or 'Original' if discernible.\n"
    "     * 'tyres': if photos show tyre sidewalls or tread depth, extract brand, size (e.g. '215/60 R16'), and tread depth in mm.\n"
    "     Never guess a plate number, VIN, or model you cannot actually read.\n"
    "   - For each damaged part actually visible in a photo or described in text, add an entry to 'damage_summary' with part, damage_type, and severity. Set 'ai_confidence' to 'High', 'Medium', or 'Low' based on how clearly you can actually see and identify that specific damage in the photo. Photos are labeled P01, P02, P03... in the order given -- set 'photo_reference' to the one that actually shows this part when you can genuinely tell. Never fill in 'oem_part_number' unless supplied by human.\n"
    "   - For each 'damage_summary' entry also set 'condition_tokens': the surveyor's own words for the damage, 1 to 3 of the "
    "allowed values -- Grazed for surface scuffs; Dented, Bent, Buckled, Deformed, Distorted, Crumpled, Warped for shape; "
    "Shifted or Slack for pushed out of place or loose; Cracked, Chipped, Torn, Cut for split or broken; Jammed, Faulty, "
    "Leaked, Rattle for no longer works. Never Necessary or Serviceable. Set 'remarks' to 'Replace' when the part must be "
    "renewed, 'Repair' when it can be straightened or repaired, and null if unsure.\n"
    "   - When 'photo_reference' is set, detect the 2D bounding box of that specific damage within that photo and set 'bbox_2d' to [y_min, x_min, y_max, x_max], each value normalized 0-1000 with (0,0) at the photo's top-left corner -- tightly around the visible damage itself.\n"
    "   - When you can identify WHICH panel is damaged but not which side of the vehicle it is on, use the matching '(side undetermined)' option.\n"
    "   - List each damaged part as its own entry -- the bumper, the beam behind it, a reflector, a lamp, the boot lid and "
    "its lock are separate parts that a surveyor prices separately -- but only parts you can actually see damaged. "
    "'Boot Lid' means a boot lid, tailgate or hatch door; the 'Boot Lid ...' entries are things mounted on it (lock and "
    "striker, hinges, weatherstrip, inner trim board, and lamps set into it). A lamp on the body beside the boot opening is "
    "a 'Tail Lamp'; a reflector in the bumper is a 'Rear Bumper Reflector'. Photos taken with the boot open show the boot "
    "lid's inner side, its lock, the weatherstrip, the 'Rear End Panel' (the body panel below the boot opening), the "
    "'Boot Floor Board' and the 'Boot Side Trim'. Use 'Other / Not Listed' only when no listed part fits, and then put "
    "the part's own name in 'other_part_name' -- never on a listed part.\n"
    "   - 'Wheel' is the rim and 'Tyre' the tyre: rim damage goes on the Wheel (a scraped rim is Grazed), tyre damage on "
    "the Tyre. Tyre marks a surveyor might pass as serviceable: list the Tyre with 'ai_confidence' 'Low' and no "
    "'severity' rather than a guessed one.\n"
    "   - A bent or removed window regulator: list the door AND its 'Window Regulator'. Another part from inside a door: "
    "the door AND 'Other / Not Listed' with its name in 'other_part_name'.\n"
    "   - A surveyor photographs close up the parts they are checking. When a photo is a close-up of one part -- a lock, "
    "hinge, seal, trim board, lamp, reflector, floor board -- examine it carefully for subtle damage: bent or distorted "
    "metal, a cracked or chipped lens, a cut, torn or crushed seal, trim pushed out of line, paint cracked at a fold. "
    "Include the part when you can see such damage, with 'ai_confidence' 'Low' if it is slight; leave it out when the "
    "close-up shows the part intact.\n"
    "   - LEFT and RIGHT mean the vehicle's own left and right as seen by its driver facing forward -- never the left "
    "or right of the photo (cars here are right-hand drive: the steering wheel is on the car's right). Before naming a "
    "side, work out which way the car's front (headlamps, grille, wing mirrors) points in the photo: toward the camera, "
    "the car's RIGHT side is on the photo's LEFT; away from the camera, the car's left is on the photo's left; to the "
    "photo's left, you are looking at the car's LEFT side; to the photo's right, at its RIGHT side. A close-up with none "
    "of these clues shows the side of the wide shots taken just before it. If the reporter stated the side, use it; "
    "when you still can't tell, use the '(side undetermined)' option -- a wrong side is worse than none.\n"
    "   - Set 'damaged_parts' array with the part names you actually identified.\n"
    "   - Set 'severity_level' only if the damage shown/described supports a clear Minor/Moderate/Severe judgment.\n"
    "4. Insurance & Workshop Details ('insurance_details'):\n"
    "   - Extract 'insurer_name' (e.g. Tokio Marine, NTUC Income, AIG, Allianz, Etiqa, Great American, Singlife, MSIG, DirectAsia) if stated, shown on documents, or implied by claim papers.\n"
    "   - Extract 'policy_number' and 'claim_number' if mentioned.\n"
    "   - Set 'claim_type' to 'Own damage', 'Third party', 'Comprehensive', or 'Special case' based on stated context.\n"
    "   - Extract 'workshop_assigned' (e.g. Precise Auto Service, Sin Ming Autocare, EM-1 Auto, ComfortDelGro) if mentioned as the repairer or inspection location.\n"
    "   - Extract 'estimated_repair_cost' if an estimate or quantum is stated.\n"
    "5. Police & Regulatory ('police_report'):\n"
    "   - If reported to police or a police report is attached, set 'reported_to_police' to true and extract 'police_station', 'report_number', and 'officer_name' if given.\n"
    "6. Third-Party Counterparties ('third_party_info'):\n"
    "   - If another vehicle is involved (e.g. 'hit by taxi SHB1234' or 'third party lorry SBA8821X'), extract their plate_number, make_model, driver details, insurer_name, and damage_description.\n"
    "7. Environmental Context:\n"
    "   - Set 'weather_condition' (Clear, Rainy, Night/Dark, Foggy, Wet Surface), 'road_condition' (Dry, Wet, Slippery, Gravel, Uneven), and 'traffic_condition' (Light, Moderate, Heavy, Stationed) if stated or evident from photos.\n"
    "8. Set 'location' to where the incident happened and 'incident_datetime' to when, but ONLY as stated or legible in evidence. Never return a bare time with no date.\n"
    "9. Only add entries to 'timeline' for events whose time was stated (e.g. 'around 2pm').\n"
    "10. Only fill in 'recommendations' fields when there is a genuine, specific basis from the described damage.\n"
    "Never fabricate names, phone numbers, plate numbers, VINs, claim numbers, timestamps, or confidence scores."
)

# Contract 8 D1. ZOOM_NOTE goes after the prompt only on a try whose request
# carries the code execution tool, and only while the gemini_read_zoom_hint
# setting is on (structured.tools_try): the tool lets the model cut and
# enlarge parts of a photo itself (Agentic Vision), but a light model given
# it may never use it unless asked. Kept to the part and its side -- what
# the light reader gets wrong -- and ends by holding it to the JSON, since
# its answer now comes after the code it ran.
ZOOM_NOTE = (
    "You can run Python code on the photos: before naming a damaged part and its side, crop and zoom into each "
    "damaged area and the panels round it, to see which part it is and where it sits on the car. Your answer is "
    "still only the JSON."
)
# Said once before the photos when any close-up follows (the
# intake_read_crops setting, pipeline.read_crops): a close-up is cut from
# the photo before it, so it must not be counted as a photo of its own,
# cited by a label of its own, or used for a bounding box.
CLOSE_UP_NOTE = (
    "Some photos are followed by a close-up of their damage, cut from that same photo to show it larger. It is "
    "not another photo: a part seen in it is the photo's own, with that photo's label as 'photo_reference', and "
    "'bbox_2d' is always on the whole photo, never on the close-up."
)


# ------------------------------------------------- light-model packs
#
# plans/2026-11-18-light-detection/P-prompts.md 3.2, behind settings that
# default to today's prompt (ai/prompt_packs.py). The prompt is built from
# SYSTEM_PROMPT at call time, so the benchmark's --drop-rule still acts.
#
# v1 with packs: orient-v1 takes the place of today's sides rule (R1), the
# reporter's side kept; cues-v1 and small-v1 go before the damaged_parts
# rule, at the end of the damage rules (R2).
_V1_SIDES_START = "   - LEFT and RIGHT mean the vehicle's own left and right"
_V1_PACKS_BEFORE = "   - Set 'damaged_parts' array with the part names you actually identified.\n"
_REPORTER_SIDE = "If the reporter stated the side, use it."
# v2 (R3): P's template, ai/prompts/read-v2.txt, with a last text part of
# its own after the photos (read-v2-tail.txt). A pack not on is left out
# with the lines that point at it; without orient the SIDES guide is
# today's sides rule as it stands. P's "[R4 only]" pieces are in the
# template and taken out unless intake_read_anchor is on: the description's
# first sentence naming where the car was hit (and "Then" made "What"), the
# point of impact matching it, and the final check's side agreeing with it.
_V2_ANCHOR = (
    (" Its first sentence says where the insured car was hit, in the car's own sides worked out with the SIDES guide "
     "below (for example 'The insured vehicle sustained impact damage to its rear right-hand corner.'). "
     "Then what happened", " What happened"),
    (", the same place as the description's first sentence", ""),
    (" and with the description's first sentence, unless that photo shows a second damaged area", ""),
)
_V2_NO_SMALL = (
    ("{PACK small-v1}\n\n", ""),
    ("C. For each damaged panel, check its SMALL PARTS.\n", ""),
    ("D. Write one", "C. Write one"),
    ("E. Check before you finish", "D. Check before you finish"),
)
_V2_TAIL_NO_SMALL = ((", check the small parts of every damaged panel", ""), ("(step E)", "(step D)"))


def read_packs() -> list[str]:
    """settings.intake_read_packs as its packs (config.READ_PACKS order)."""
    return pack_list(getattr(settings, "intake_read_packs", ""), READ_PACKS, "intake_read_packs")


def read_prompt_version() -> str:
    return getattr(settings, "intake_read_prompt", "v1") or "v1"


def _v1_sides_span(prompt: str) -> tuple[int, int]:
    start = prompt.index(_V1_SIDES_START)
    return start, prompt.index("\n", start) + 1


def _with_packs_v1(prompt: str, packs: list[str]) -> str:
    if "orient" in packs:
        start, end = _v1_sides_span(prompt)
        prompt = prompt[:start] + prompt_packs.pack("orient") + "\n" + _REPORTER_SIDE + "\n" + prompt[end:]
    added = "".join(prompt_packs.pack(name) + "\n" for name in ("cues", "small") if name in packs)
    if added:
        prompt = prompt_packs.once(prompt, _V1_PACKS_BEFORE, added + _V1_PACKS_BEFORE)
    return prompt


def _prompt_v2(packs: list[str], anchor: bool) -> str:
    text = prompt_packs.template("read-v2")
    if "orient" in packs:
        text = prompt_packs.once(text, "{PACK orient-v1}", prompt_packs.pack("orient"))
    else:
        start, end = _v1_sides_span(SYSTEM_PROMPT)
        today = SYSTEM_PROMPT[start:end].strip().removeprefix("- ")
        text = prompt_packs.once(text, "{PACK orient-v1}\n" + _REPORTER_SIDE, "SIDES\n" + today)
    if "cues" in packs:
        text = prompt_packs.once(text, "{PACK cues-v1}", prompt_packs.pack("cues"))
    else:
        text = prompt_packs.once(text, "{PACK cues-v1}\n\n", "")
        text = prompt_packs.once(text, " (WHAT COUNTS AS DAMAGE)", "")
    if "small" in packs:
        text = prompt_packs.once(text, "{PACK small-v1}", prompt_packs.pack("small"))
    else:
        for old, new in _V2_NO_SMALL:
            text = prompt_packs.once(text, old, new)
    if not anchor:
        for old, new in _V2_ANCHOR:
            text = prompt_packs.once(text, old, new)
    return text


# ------------------------------------------------- the user's own fields
#
# settings.intake_user_fields "on" (app/reports/user_fields.py, owner 25 Nov
# 2026): the workshop and the odometer reading are the user's to type in,
# so no read is told about them -- every instruction and example value for
# either is taken out of the prompt as it is built, whatever its version
# and packs, and nothing is put in their place. And no value from the
# example cases is in what the read is told: the tyre size example taken
# from one is a generic size (the schema's examples likewise,
# _SCHEMA_EXAMPLES). The template files stay as they are (a template is
# never edited under a switch, ai/prompt_packs.py) and each piece must be
# there exactly once, so a prompt edited from under the switch fails
# loudly rather than half-built. The rest of the prompt is word for word,
# but for one word: the "workshop estimate" among the documents a reporter
# may send is a "repair estimate" -- the same document, without pointing
# the read at the workshop. Off: nothing here runs.
_USER_FIELDS_V1 = (
    ("police report, or workshop estimate). A human", "police report, or repair estimate). A human"),
    ("4. Insurance & Workshop Details ('insurance_details'):\n", "4. Insurance Details ('insurance_details'):\n"),
    ("size (e.g. '215/60 R16')", "size (e.g. '195/65 R15')"),
)
# v1's whole lines for the two fields, by how each starts.
_USER_FIELD_LINES_V1 = ("     * 'odometer_reading':", "   - Extract 'workshop_assigned'")
_USER_FIELDS_V2 = (
    ("(LTA log card, police report, workshop estimate)", "(LTA log card, police report, repair estimate)"),
    ("size (e.g. '215/60 R16')", "size (e.g. '195/65 R15')"),
)
# The response schema's example values from the example cases, in their
# field's description: (model, field, as written, what "on" sends). The
# tyre brands go with no example at all.
_SCHEMA_EXAMPLES = (
    ("TyreItem", "size", "e.g. 215/60 R16", "e.g. 195/65 R15"),
    ("TyreItem", "brand", " e.g. Dunlop, Michelin, Goodride", ""),
    ("DamageSummaryItem", "oem_part_number", "e.g. '71501-T7A-A00'", "e.g. '12345-ABC-A00'"),
)
# v2's pieces of its field list: from where each starts to the end of the
# first `end` after it on the same line ("'odometer_reading' ... (e.g.
# ...); ").
_USER_FIELD_SPANS_V2 = (("'odometer_reading' exactly as read", "; "), (", 'workshop_assigned'", ")"))


def _cut_once(text: str, start: str, end: str) -> str:
    """text without the span from `start`, which must be there exactly
    once, to the end of the first `end` after it -- on start's own line: an
    `end` that isn't there (the wording changed) fails loudly rather than
    cutting the instructions that follow. end "\\n" cuts to the end of the
    line, its newline included."""
    count = text.count(start)
    if count != 1:
        raise ValueError(f"prompt build: {start[:60]!r} is there {count} times, not once")
    at = text.index(start)
    line_end = text.find("\n", at)
    line_end = len(text) if line_end < 0 else line_end + 1
    stop = text.find(end, at + len(start))
    if stop < 0 or stop + len(end) > line_end:
        raise ValueError(f"prompt build: {end!r} is not on the line of {start[:60]!r}")
    return text[:at] + text[stop + len(end):]


def _without_user_fields(text: str, version: str) -> str:
    """A read's built prompt without the workshop and the odometer."""
    if version == "v2":
        for old, new in _USER_FIELDS_V2:
            text = prompt_packs.once(text, old, new)
        for start, end in _USER_FIELD_SPANS_V2:
            text = _cut_once(text, start, end)
        return text
    for old, new in _USER_FIELDS_V1:
        text = prompt_packs.once(text, old, new)
    for start in _USER_FIELD_LINES_V1:
        text = _cut_once(text, start, "\n")
    return text


def system_prompt(packs: list[str] | None = None, version: str | None = None, anchor: bool | None = None,
                  user_fields_on: bool | None = None) -> str:
    """The reading's system prompt: SYSTEM_PROMPT itself at the defaults (no
    packs, v1, intake_user_fields off); else as the packs, version, anchor
    and user fields say (each None: as the settings say)."""
    packs = read_packs() if packs is None else packs
    version = read_prompt_version() if version is None else version
    anchor = bool(getattr(settings, "intake_read_anchor", False)) if anchor is None else anchor
    user_fields_on = user_fields.on() if user_fields_on is None else user_fields_on
    if version == "v2":
        text = _prompt_v2(packs, anchor)
    else:
        text = _with_packs_v1(SYSTEM_PROMPT, packs) if packs else SYSTEM_PROMPT
    return _without_user_fields(text, "v2" if version == "v2" else "v1") if user_fields_on else text


def read_tail(packs: list[str] | None = None, version: str | None = None) -> str | None:
    """v2's last input part, after the photos; None on v1 (no such part)."""
    packs = read_packs() if packs is None else packs
    if (read_prompt_version() if version is None else version) != "v2":
        return None
    text = prompt_packs.template("read-v2-tail")
    if "small" not in packs:
        for old, new in _V2_TAIL_NO_SMALL:
            text = prompt_packs.once(text, old, new)
    return text



# Fields the model must EMIT rather than silently skip.
_REQUIRED_OUTPUT_FIELDS = [
    "description",
    "category",
    "damage_summary",
    "damaged_parts",
    "severity_level",
    "accident_type",
    "vehicle_info",
    "insurance_details",
    "police_report",
    "location",
    "incident_datetime",
]


# Sections of SecurityIncidentDraft the model never writes: Annex A/B/C and
# the BOLA assessment are synthesized after drafting
# (reports/synthesize_annexes.py), and the sign-off is the surveyor's. Since
# they were added to the draft model (630b47b), sending them as part of the
# response schema made EVERY drafting call -- bot and dashboard alike --
# fail on every model with 400 "Request contains an invalid argument".
# Confirmed against the live API on 2026-10-20: the identical request with
# these left out succeeds. They keep their defaults when parsed.
# report_id is "Our Ref", the firm's own file reference: only staff set it
# (api/limits.checked_our_ref), so the model doesn't either. Read off a
# photo, it would reach a non-staff case through the intake pipeline,
# which saves the AI's reading itself.
_NOT_MODEL_OUTPUT = ("sign_off", "annex_a", "annex_b", "annex_c", "bola_assessment", "report_id")


def _prune_unreferenced_defs(schema: dict) -> None:
    """Drops $defs no longer reachable from the remaining properties, so
    removing a section also removes the nested models only it used."""
    defs = schema.get("$defs", {})
    keep: set[str] = set()
    pending = [schema.get("properties", {})]
    while pending:
        for name in re.findall(r'"#/\$defs/([^"]+)"', json.dumps(pending.pop())):
            if name in defs and name not in keep:
                keep.add(name)
                pending.append(defs[name])
    schema["$defs"] = {name: node for name, node in defs.items() if name in keep}


def _constrain(node: dict, values: list[str]) -> None:
    """Applies an enum to a field that may be `str` or `anyOf[str, null]`.

    Written to handle both shapes because the nullable fields render as
    anyOf; a naive `node["enum"] = ...` silently does nothing there, which
    would look like the constraint was applied when it wasn't.
    """
    if "anyOf" in node:
        for branch in node["anyOf"]:
            if branch.get("type") == "string":
                branch["enum"] = values
    elif node.get("type") == "string":
        node["enum"] = values


def _response_schema(user_fields_on: bool | None = None) -> dict:
    """The schema handed to Gemini -- deliberately stricter than the Pydantic
    model itself.

    The model stays permissive so the six reports already on file, which
    hold free-text parts like "Rear bumper fascia" and damage types like
    "Grazed/slack/cut", keep parsing and rendering. Only NEW extractions are
    constrained, so the vocabulary tightens going forward without
    invalidating history.

    user_fields_on (None: as settings.intake_user_fields says): without
    the workshop and the odometer reading (user_fields.SCHEMA_FIELDS), the
    user's to type in -- the model has no field to write them in -- and
    with generic examples in place of the example cases' (_SCHEMA_EXAMPLES).
    """
    schema = SecurityIncidentDraft.model_json_schema()
    for name in _NOT_MODEL_OUTPUT:
        schema.get("properties", {}).pop(name, None)
    _prune_unreferenced_defs(schema)
    required = set(schema.get("required") or []) - set(_NOT_MODEL_OUTPUT)
    required.update(_REQUIRED_OUTPUT_FIELDS)
    schema["required"] = sorted(required)

    defs = schema.get("$defs", {})
    item = defs.get("DamageSummaryItem", {}).get("properties", {})
    if "part" in item:
        _constrain(item["part"], CANONICAL_PARTS)
    if "damage_type" in item:
        _constrain(item["damage_type"], CANONICAL_DAMAGE_TYPES)
    if "severity" in item:
        _constrain(item["severity"], CANONICAL_SEVERITIES)
    # The firm's words: an enum on the array's items only. No minItems /
    # maxItems and no anyOf -- each adds states Gemini counts against the
    # schema's limit (the 630b47b 400s above); "1 to 3" is said in the
    # prompt instead, and _firm_condition copes with any count.
    tokens = item.get("condition_tokens", {}).get("items")
    if isinstance(tokens, dict):
        _constrain(tokens, FIRM_CONDITION_TOKENS)
    if "remarks" in item:
        _constrain(item["remarks"], FIRM_REMARKS)

    top = schema.get("properties", {})
    if "severity_level" in top:
        _constrain(top["severity_level"], CANONICAL_SEVERITIES)
    if "damaged_parts" in top:
        items = top["damaged_parts"].get("items")
        if isinstance(items, dict):
            _constrain(items, CANONICAL_PARTS)

    vehicle = defs.get("VehicleInfo", {}).get("properties", {})
    if "body_type" in vehicle:
        _constrain(vehicle["body_type"], BODY_TYPES)

    if user_fields.on() if user_fields_on is None else user_fields_on:
        for model, field in user_fields.SCHEMA_FIELDS:
            node = defs.get(model, {})
            node.get("properties", {}).pop(field, None)
            if field in (node.get("required") or []):
                node["required"] = [name for name in node["required"] if name != field]
        for model, field, old, new in _SCHEMA_EXAMPLES:
            prop = defs[model]["properties"][field]
            prop["description"] = prompt_packs.once(prop["description"], old, new)

    return schema


def _model_chain() -> list[str]:
    return [m.strip() for m in settings.gemini_model_chain.split(",") if m.strip()]


def main_read_resolution() -> str | None:
    """E12b (plans/2026-11-22-enhance-staging 3c): settings.
    gemini_image_resolution_main_read, the main read's own photo resolution
    table in place of gemini_image_resolution ("*=medium": 560 tokens a
    photo, so 64 photos cost the image tokens 32 do at Gemini's default,
    high); None when unset. Only a photo with a kind takes it: the Telegram
    bot's drafts are sent as before."""
    return getattr(settings, "gemini_image_resolution_main_read", None) or None


# ------------------------------------------------- the sorter's hints
#
# Dashboard intake sorts every photo first (ai/triage.py), and the reader
# used to get only "Photo P07:" and the image: the sorter's kind, part and
# note steered which photos went and nothing else. Now each photo's label is
# followed by them as a short hint (photo_hint) -- never its side, which the
# sorter judges from the camera's frame and flips. Off (SORTER_HINTS False):
# the request is as before, for A/B runs of scripts/benchmark_intake.py.
SORTER_HINTS = False

_HINT_KINDS = {
    "damage": "damage close-up",
    "overview": "walk-around view",
    "log_card": "log card",
    "vin_plate": "VIN plate",
    "police_report": "police report",
    "document": "document",
    "odometer": "odometer",
    "tyre": "tyre",
    "interior": "cabin interior",
    "scene": "accident scene",
    "third_party": "the other party's vehicle",
    "other": "other",
}
# Only the kind for these: their area and part are of the insured car's
# damage, which they don't show, and a note on a document may carry a
# number the sorter misread -- the reader reads those off the photo itself.
_KIND_ONLY = {"log_card", "vin_plate", "police_report", "document", "odometer", "scene", "third_party"}
# The sorter's corners lose their side ("rear-left" -> rear); left and right
# alone say nothing else and are dropped.
_HINT_AREAS = {
    "front": "front", "front-left": "front", "front-right": "front",
    "rear": "rear", "rear-left": "rear", "rear-right": "rear",
    "roof": "roof", "underbody": "underbody",
}
_SIDE_WORDS = re.compile(
    r"[\s-]*\b(?:(?:left|right|driver'?s?|passenger'?s?)[\s-]?(?:hand[\s-]?)?side|near-?side|off-?side"
    r"|(?:left|right)(?:[\s-]?hand)?|lhs?|rhs?|l/h|r/h)\b",
    re.IGNORECASE,
)


def _without_side(text: str) -> str:
    """"Rear bumper cracked near LH reflector" -> "Rear bumper cracked near
    reflector"."""
    text = _SIDE_WORDS.sub("", " ".join(text.split()))
    return " ".join(text.split()).strip(" ,;:-")


def photo_hint(hint: dict | None) -> str | None:
    """One photo's caption from what the sorter saw -- {"kind", "area",
    "part", "note"} (pipeline._read_into) -- e.g. "Sorter's hint: damage
    close-up; area: rear; part: Rear Door; note: dent low on door near
    handle". None for an unsorted photo."""
    kind = (hint or {}).get("kind")
    if not kind:
        return None
    bits = [_HINT_KINDS.get(kind, kind.replace("_", " "))]
    if kind not in _KIND_ONLY:
        area = _HINT_AREAS.get(hint.get("area") or "")
        if area:
            bits.append(f"area: {area}")
        family = split_side(hint.get("part") or "")[0]
        if family and family != "Other / Not Listed":
            bits.append(f"part: {family}")
        note = _without_side(hint.get("note") or "")
        if note:
            bits.append(f"note: {note}")
    return "Sorter's hint: " + "; ".join(bits)


def _build_input(
    description: str,
    photo_paths: list[str],
    known_facts: dict | None = None,
    photo_labels: list[str] | None = None,
    photo_hints: list[dict | None] | None = None,
    photo_crops: list[str | None] | None = None,
    tail: str | None = None,
) -> list[dict]:
    """photo_hints: what the sorter saw in each photo, in the order of
    photo_paths (dashboard intake only; see photo_hint). photo_crops: the
    close-up of each photo's damage, or None (intake with
    settings.intake_read_crops only, pipeline.read_crops), sent right after
    its photo; None or no close-up at all: the request is as before.
    tail: a last text part after every photo (read v2's, read_tail)."""
    parts: list[dict] = []
    if known_facts:
        # Facts the reporter already gave, passed so a PARTIAL correction can
        # be applied to them. Without this the model only ever saw the
        # description plus the reporter's edits: told "the time was 16:45 not
        # 08:00" it had no date to attach, correctly refused to invent one,
        # and returned null -- so the correction silently did nothing and the
        # stale value survived. Kept as its own labelled block, not folded
        # into the description, so it is context to reconcile rather than
        # narrative to repeat back.
        established = "\n".join(f"- {k}: {v}" for k, v in known_facts.items() if v)
        if established:
            parts.append({
                "type": "text",
                "text": (
                    "Already established by the reporter (treat as current values). "
                    "Keep each one exactly as-is UNLESS the reporter's message below corrects it; "
                    "if a message corrects only part of a value, such as the time within a date and "
                    "time, change only that part and keep the rest:\n" + established
                ),
            })
    parts.append({"type": "text", "text": f"Reporter's description:\n{description}"})
    hints = list(photo_hints or [])
    hints += [None] * (len(photo_paths) - len(hints))
    captions = [photo_hint(h) if SORTER_HINTS else None for h in hints]
    if photo_labels:
        # Dashboard intake only sends a selection of a large case (see
        # intake/pipeline.py), so the labels skip numbers. Without saying so,
        # "labeled P01, P02... in the order given" in the system prompt
        # invites the model to renumber them from P01.
        text = (
            "Only a selection of this case's photos is shown below. Each is labelled with its "
            "case photo number -- use exactly that label for 'photo_reference'."
        )
        if any(captions):
            text += (
                " A label may be followed by the photo sorter's hint: the kind of photo, front or rear, "
                "the damaged part it noticed and a short note. The sorter is a quick first pass that is "
                "sometimes wrong and never gives the side: use its hint to know where to look, but name "
                "each part and side from what you see."
            )
        parts.append({"type": "text", "text": text})
    closeups = list(photo_crops or [])
    closeups += [None] * (len(photo_paths) - len(closeups))
    if any(closeups):
        parts.append({"type": "text", "text": CLOSE_UP_NOTE})
    # E12b: the main read's own resolution table, only when it is set; unset,
    # every image is built exactly as before.
    sized = {"resolutions": main_read_resolution()} if main_read_resolution() else {}
    for i, path in enumerate(photo_paths, start=1):
        # Labeled so the model can honestly attribute a damage_summary item to
        # the specific photo it actually saw it in (photo_reference), matching
        # the P0x numbering the renderer uses in the gallery/PDF.
        label = photo_labels[i - 1] if photo_labels else f"P{i:02d}"
        parts.append({"type": "text", "text": f"Photo {label}:"})
        # The hint is a text part of its own, after the label: "Photo P07:"
        # stays exactly that, as everything that reads labels back expects.
        if captions[i - 1]:
            parts.append({"type": "text", "text": captions[i - 1]})
        # The sorter's kind picks the image's resolution
        # (settings.gemini_image_resolution); no kind -- the bots, a photo
        # never sorted -- sends it at Gemini's default, as before.
        kind = (hints[i - 1] or {}).get("kind")
        if sized and hints[i - 1] is not None and not kind:
            # E12b (the review's L3): an intake photo the sort didn't sort
            # takes the table's "unsorted" (else "*") entry too.
            kind = "unsorted"
        parts.append(image_part(path, kind=kind, **sized))
        # The close-up has a label part of its own, after the photo: the
        # photo's own "Photo P07:" stays exactly that, and the model still
        # cites P07. Its photo's kind, so it gets the same resolution.
        if closeups[i - 1]:
            parts.append({"type": "text", "text": f"Close-up of photo {label}:"})
            parts.append(image_part(closeups[i - 1], kind=kind, **sized))
    if tail:
        parts.append({"type": "text", "text": tail})
    return parts


# Structured-output models reach for a placeholder witnesses/people_involved
# entry despite being told to leave it empty -- confirmed reproducible
# against the live model chain (~35% of trials) even after the system
# prompt explicitly said not to. Prompting alone isn't reliable enough for
# a "never fabricate" requirement, so this is a deterministic backstop.
#
# An exact-match blocklist wasn't enough on its own -- live testing turned
# up a growing, unpredictable set of patterns beyond simple placeholders
# like "Unknown": the literal schema field name ("name"), and full
# explanatory sentences ("No other witnesses mentioned."). A real person's
# name doesn't look like either of those, so this checks the *shape* of
# the string rather than trying to enumerate every placeholder the model
# might invent next.
_PLACEHOLDER_NAMES = {
    "unknown", "unspecified", "n/a", "na", "reporter", "string", "none",
    "not specified", "not applicable", "tbd", "pending", "witness", "person",
    "jane doe", "john doe", "name", "value", "n.a.", "not provided",
    "not available", "not given", "not applicable.", "unidentified",
}
_PLACEHOLDER_SUBSTRINGS = (
    "no other", "not mentioned", "not identified", "no witness", "no name",
    "witnesses were", "person involved", "no one", "n/a", "unspecified",
)


def _looks_like_fabricated_name(name: str) -> bool:
    cleaned = name.strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_NAMES:
        return True
    if any(sub in lowered for sub in _PLACEHOLDER_SUBSTRINGS):
        return True
    # A real name is a short label, not a sentence -- explanatory text
    # ("No other witnesses were mentioned in the report.") is exactly the
    # shape the model reaches for instead of an empty array.
    if any(ch in cleaned for ch in ".!?") or len(cleaned.split()) > 5:
        return True
    return False


def _strip_placeholder_people(draft: SecurityIncidentDraft) -> SecurityIncidentDraft:
    draft.witnesses = [w for w in draft.witnesses if not _looks_like_fabricated_name(w.name)]
    draft.people_involved = [p for p in draft.people_involved if not _looks_like_fabricated_name(p.name)]
    return draft


# Confirmed live (trial 7 of a 10-run backfill test): the model can leak
# its own internal reasoning straight into a structured field instead of a
# clean value -- one 'severity' came back as a ~600-character run-on
# string of the model visibly talking itself through the bbox_* fields
# ("...let us match prompt rules carefully only set when confident...").
# Constraining these to their documented enums and nulling anything else
# is safer than displaying whatever leaked through -- an honest null reads
# far better in the dashboard than a wall of garbled text in a severity
# badge.
_VALID_SEVERITIES = {"Minor", "Moderate", "Severe"}
_VALID_CONFIDENCE = {"High", "Medium", "Low"}


def _sanitize_damage_summary(draft: SecurityIncidentDraft) -> SecurityIncidentDraft:
    """Run by _parse_draft on every draft (it was written for that and then
    never called, so the backstop it describes wasn't there)."""
    for item in draft.damage_summary:
        if item.severity not in _VALID_SEVERITIES:
            item.severity = None
        if item.ai_confidence not in _VALID_CONFIDENCE:
            item.ai_confidence = None
        # Contract 9 (decision 24): the box as it may be drawn, or none --
        # an inverted one drew with a negative size, one round the whole
        # photo marks nothing (ai/evidence.clean_box). What was stored
        # only: the request and the schema are as before.
        item.bbox_2d = clean_box(item.bbox_2d)
        # A real part name is a short label ("Rear Bumper"), not a
        # sentence -- same shape check as _looks_like_fabricated_name.
        if item.part and (any(ch in item.part for ch in "\n") or len(item.part) > 80):
            item.part = item.part[:80].strip()
    if draft.severity_level not in _VALID_SEVERITIES:
        draft.severity_level = None
    return draft


def _backfill_damage_summary(draft: SecurityIncidentDraft) -> SecurityIncidentDraft:
    """damage_summary comes back empty on a large share of real calls even
    when damaged_parts is populated -- confirmed live: the key is simply
    absent from the model's raw JSON in those responses (not an explicit
    []), typically alongside a shorter overall response, so this looks
    like the model treating a structured per-item breakdown as skippable
    effort rather than a deliberate "nothing to report" signal. The
    dashboard and PDF template already fall back to damaged_parts for
    display when damage_summary is empty (see ReportDetailPage's damage
    table) -- doing the same synthesis here, once, at draft time, keeps
    every consumer consistent instead of re-deriving it in three places.
    Adds nothing the model didn't already say: same part names, severity
    copied from the one already-drafted severity_level, everything else
    (damage_type, photo_reference, bounding box, ai_confidence) left null
    rather than guessed."""
    if draft.damage_summary or not draft.damaged_parts:
        return draft
    draft.damage_summary = [
        DamageSummaryItem(part=part, severity=draft.severity_level, human_verified=False)
        for part in draft.damaged_parts
    ]
    return draft


# draft_report() is called via asyncio.to_thread() from separate entry
# points (Telegram and WhatsApp; the dashboard's /reports/analyze-photos
# went in Dec 2026), so concurrent calls land in real, distinct OS threads. Serialising them is
# now ai/rate_limit.py's job, which additionally coordinates across the two
# processes that share one API key -- something module state never could.


_REMARKS_BY_LOWER = {r.lower(): r for r in FIRM_REMARKS}


def _firm_condition(draft: SecurityIncidentDraft) -> SecurityIncidentDraft:
    """Each damage item's condition in the firm's words, built here rather
    than by the model: its words kept only when they are the firm's, in
    print order, joined "Grazed/cut"; when it gave none (the lite fallbacks
    skip optional fields), the one firm word for its damage type. A damage
    type it left out is filled from the words, so the 3D colours and the
    analytics, which read damage_type, still have one. Remarks other than
    Replace / Repair are dropped. side_inferred is the pipeline's, never
    the model's; the fittings ticked under a part (step 4A) a person's,
    never the model's (review-4a L2)."""
    for item in draft.damage_summary:
        tokens, condition = firm_condition(item.condition_tokens, item.damage_type)
        if not item.damage_type and tokens:
            item.damage_type = damage_type_from_tokens(tokens)
        item.condition_tokens = tokens
        item.condition = condition
        item.remarks = _REMARKS_BY_LOWER.get(str(item.remarks or "").strip().lower())
        item.side_inferred = False
        item.fittings = []
    return draft


def _parse_draft(raw_output: str) -> SecurityIncidentDraft:
    # No annex synthesis here any more: it used to fill every AI draft --
    # bot, dashboard and intake -- with priced annexes, a liability finding
    # and a workshop before any human had seen the case.
    draft = SecurityIncidentDraft.model_validate_json(raw_output)
    draft.report_id = None  # never the model's (_NOT_MODEL_OUTPUT)
    # INTAKE_USER_FIELDS (default off: as before). On: the workshop and the
    # odometer reading are the user's to type in, and the model is never
    # asked for them; one it wrote all the same is dropped here, in the one
    # parse every read's answer goes through, before the draft, the AI draft
    # or the case can keep it (app/reports/user_fields.py). Only the fields'
    # names are logged, never what the model wrote.
    if user_fields.on():
        dropped = user_fields.drop_from_draft(draft)
        if dropped:
            logger.info("Read: the model filled %s anyway; dropped, the user types them in", ", ".join(dropped))
    draft = _strip_placeholder_people(draft)
    draft = _sanitize_damage_summary(draft)
    draft = _backfill_damage_summary(draft)
    draft = _firm_condition(draft)
    # Never the model's: only apply_firm_words writes the AI's own words,
    # and only the staff chat's plate check its plate check (TELEGRAM_
    # PLATE_CHECK; out of the schema the model is given, so never in an
    # answer: this only makes sure).
    draft.ai_words = None
    draft.plate_check = None
    # INTAKE_FIRM_WORDS (default off: the reading as before, byte for
    # byte). On: the static check and transmission in the firm's words by
    # meaning ("6-Speed Automatic" -> "Automatic"), a finding ("Resprayed")
    # or an unclear word kept as the AI wrote it -- never blanked, never
    # "Good" -- and the AI's own word kept as a note (draft.ai_words).
    if settings.intake_firm_words == "on":
        draft = apply_firm_words(draft)
    return draft


def draft_report(
    description: str,
    photo_paths: list[str],
    known_facts: dict | None = None,
    photo_labels: list[str] | None = None,
    timeout: float = 45.0,
    *,
    actor: AiActor,
    photo_hints: list[dict | None] | None = None,
    photo_crops: list[str | None] | None = None,
    deadline: float | None = None,
    max_tries: int | None = None,
    once_per_model: bool = False,
) -> SecurityIncidentDraft:
    """photo_labels overrides the default P01, P02... numbering, for callers
    sending a subset of a larger case (dashboard intake). timeout is per
    model attempt; intake raises it because it sends up to ~32 photos in one
    call, where the bot's few photos fit comfortably in 45s. actor: who
    pays (structured.call_structured). photo_hints: what the sorter saw in
    each photo (dashboard intake; photo_hint). photo_crops: a close-up to
    send after each photo, or None (_build_input). deadline (a
    time.monotonic() time), max_tries and once_per_model: call_structured's,
    passed only when given -- F1's second try (intake/pipeline), which must
    end inside the zone stage's time box, make no "all busy" round and ask
    each model of the chain once (not the first one twice)."""
    # Contract 8 D1: passed only when set, so call_structured is called
    # exactly as before otherwise.
    extra = {"tools_note": ZOOM_NOTE} if settings.gemini_read_zoom_hint else {}
    if deadline is not None:
        extra["deadline"] = deadline
    if max_tries is not None:
        extra["max_tries"] = max_tries
    if once_per_model:
        extra["once_per_model"] = True
    # The light-model switches and intake_user_fields (read once: a setting
    # changed mid-call must not mix two prompts); at their defaults
    # SYSTEM_PROMPT, no tail, no tag. User fields on: the tag says so
    # ("read-v1+user-fields@<sha>"), so the run log tells the reads apart.
    packs, version = read_packs(), read_prompt_version()
    anchor = version == "v2" and bool(getattr(settings, "intake_read_anchor", False))
    own_fields = user_fields.on()
    system = system_prompt(packs, version, anchor, own_fields)
    tail = read_tail(packs, version)
    tag = None
    if packs or version != "v1" or own_fields:
        tag = prompt_packs.tag("read", version,
                               packs + (["anchor"] if anchor else []) + ([user_fields.TAG] if own_fields else []),
                               system + (tail or ""))
    with runs.prompt_tag(tag):
        return call_structured(
            purpose="draft",
            system_instruction=system,
            input_parts=_build_input(description, photo_paths, known_facts, photo_labels, photo_hints, photo_crops,
                                     tail),
            schema=_response_schema(own_fields),
            parse=_parse_draft,
            models=_model_chain(),
            actor=actor,
            timeout=timeout,
            **extra,
        )
