"""Learned components: "+ Add new component" (plans/2026-11-23-report-and-
parts/L-library-cycle.md B.4, B.5, B.7, C.2; step 3B).

When the part picker (step 3A) finds nothing, a person adds the part as a
new component of the parts library. It is usable on their case at once,
as a PENDING row of the components table (models.Component), and in their
own search marked "pending" (decision G3); nobody else is offered it until
an admin decides (step 3C). Each add is a queue_decisions row, the
library's version log (D.3).

On the case a pending component rides on today's "Other" slot (A.6 step
2): a damage item with part "Other / Not Listed", other_part_name its name
with the side last ("Rear Bumper Side Retainer LH") and component_key. So
every existing guard keeps working, and what the AI is sent is exactly
what it is sent for any named Other -- the AI never reads this module or
the table (the rule: what the AI sees is code). component_key is read only
by new code: Annex A prints the component's wording (prefill), the case
read adds its 3D zone (case_components), the part observations keep it.
A small fitting is an Annex A line under its main part (decision D4),
never a row on the damaged-parts list: on a filed case only, where Annex A
is (api/components.py).

The person places it, not the AI (C.2): suggestions() gives the main part
it belongs to from the price book's wording rules (history.family_of) and
the panel picked, the kind from its words (B.4 rule 4), and how it prints
by the firm's rules (B.4 rule 6). No AI call anywhere here.

The guards (B.4 rule 1, B.7): problem() refuses a name holding the case's
plate, VIN, engine or chassis no., policy or claim no., a person's name on
the case or of an account, a title ("Mr", "Encik"), an e-mail, a number
plate's shape, a make or model name, or a run of 3+ digits -- each with a
sentence saying why and what to do (the owner's "flexible" rule: explain,
don't just block). A name the library already has is refused with the
entry to use instead; the same name twice on one case is the same pending
component; at most DAILY_LIMIT new components a day per person.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, cast

from app.parts import library
from app.parts.history import family_of, normalise_item
from app.reports.taxonomy import OTHER_PART, SIDE_CODES, body_class

# The name as typed, without its side: LH / RH (3 characters) still fits
# after it in the case's 80-character Other name (taxonomy.MAX_OTHER_NAME).
MAX_NAME = 76
# B.7's per-person limit (proposed, for the owner to set).
DAILY_LIMIT = 20
SIDE_RULES = ("sided", "none")
KINDS = library.KINDS
PENDING = "pending"
# Step 3C, an admin's decisions (app/parts/component_queue.py): approved is
# in everyone's search; merged is another name of a library entry now;
# rejected stays on its case only; retired (was approved) is offered no more.
APPROVED = "approved"
MERGED = "merged"
REJECTED = "rejected"
RETIRED = "retired"
ADDED = "added"
MOVED = "moved"
# What a text removed for privacy reads as (review-3c M5): in a
# component's text_history, its name and wording, an other name. Nothing
# shows one in search; a case prints its own name instead.
REDACTED = "[removed]"
# The history action of an add (api/components.py): the day's limit counts
# these, which outlive a deleted draft (review L2).
ADDED_ACTION = "component_added"
# Where a component came from (models.Component.source): a person's "+ Add
# new component" (3B), or the price book's wordings, seeded by an admin
# (step 3D, app/parts/seed.py).
PERSON = "person"
SEED = "seed"


def counts_as_evidence(row) -> bool:
    """Whether a component's own row may count toward any learning or
    promotion threshold (L-library-cycle C.4 P1 -> P4, D.6; K-pricing K3,
    4B / 4D): only one a person added. A seed never does (decision G8, the
    C.4 fair-test trap): the price book's imported reports ARE the 4
    practice cases, so a seed is their wording, not new evidence -- and
    nor is its price-book count (the seeded decision's "reports"). Only
    real cases that pick a component later are observations
    (part_observations), counted by their own rules. Every count of
    components for learning or promotion must go through this (or leave
    out seed_keys).

    TODO(4B / 4D, review-3d L5): nothing counts components for learning or
    promotion yet, so this is a stated requirement, not a guard in use.
    Those counts must leave out seed_keys() rows AND the seeded decision's
    "reports" number, and the exclusion list must also cover picks of
    seeds on staging re-entries of the 4 practice cases (C.4's fair-test
    trap). scripts/test_seed_3d.py checks seed_keys() returns the seeds."""
    return getattr(row, "source", None) != SEED


def seed_keys(db) -> set[str]:
    """The keys of every component seeded from the price book (step 3D),
    whatever its status now: what a learning or promotion count leaves
    out as a component row of its own (counts_as_evidence)."""
    from app.reports.models import Component

    return {key for (key,) in db.query(Component.key).filter(Component.source == SEED)}


def sees_price_book_words(user) -> bool:
    """Review-3d H1: a seed is the price book's wording, so it reaches the
    same people as 2A's price-book wordings (GET /library's fittings,
    decision G9): admins, "see all cases" and "may sign off" staff. Plain
    accounts and self-signups never get a seed or its other names."""
    from app.auth.permissions import can_view_all_cases, is_staff

    return user is not None and (can_view_all_cases(user) or is_staff(user))


def seeds_on_case(db, report_id: str | None, user_id: str | None) -> bool:
    """Review-3d H1: whether a seed may be newly put on this case by this
    person (or count as "the library has it" when they add a part): they
    see the price book's wordings, and so does the case's owner, or it has
    none -- a self-signup's case never gets one, whoever edits it, as
    api/parts.price_book_for_case keeps the firm's prices off it."""
    from app.reports.models import Report, User

    user = db.get(User, user_id) if user_id else None
    if not sees_price_book_words(user):
        return False
    report = db.get(Report, report_id) if report_id else None
    owner_id = getattr(report, "owner_id", None)
    if owner_id is None or owner_id == user_id:
        return True
    return sees_price_book_words(db.get(User, owner_id))


def owner_sees_seeds(db, report) -> bool:
    """A case read's seeds (review-3d H1): the case's owner (or none) sees
    the price book's wordings -- else no merge note points at a seed."""
    from app.reports.models import User

    owner_id = getattr(report, "owner_id", None)
    return owner_id is None or sees_price_book_words(db.get(User, owner_id))

# B.4 rule 4: the words that make a component a small fitting.
FITTING_WORDS = library.FITTING_WORDS

_LEFT = re.compile(r"^(?:l\.?/?h\.?s?|left|near-?side|n/s)\.?$", re.I)
# Words joining a name that stay lower case in its Title Case.
_SMALL = frozenset({"and", "or", "of", "for", "with", "the", "to", "in", "on", "at", "a", "an", "c/w"})


class Refused(Exception):
    """A new component the form may not save: `message` says why and what
    to do, `code` names it for the API (400 / 409 / 429)."""

    def __init__(self, message: str, code: str, status: int = 400, existing: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.existing = existing


# ------------------------------------------------------------ the name


def lift_side(text: str | None) -> tuple[str, str | None]:
    """(the words without any naming a side, "left" / "right" / None):
    "Rear bumper side retainer LH" -> ("Rear bumper side retainer",
    "left"); "left hand side mirror cover" -> ("mirror cover", "left").
    Side words as library._SIDE_TOKEN reads them (LH, L/H, L.H.S., left,
    nearside, N/S; the right ones the same)."""
    kept: list[str] = []
    side = None
    expect = None  # "hand" after "left" / "right", then "side"
    for raw in str(text or "").split():
        word = library.edge_strip(raw)
        key = word.lower()
        if expect and key == expect:
            expect = "side" if key == "hand" else None
            continue
        expect = None
        if word and library._SIDE_TOKEN.match(word):
            side = side or ("left" if _LEFT.match(word) else "right")
            expect = "hand" if key in ("left", "right") else None
            continue
        kept.append(raw)
    return " ".join(kept), side


def _title(word: str, first: bool) -> str:
    if len(word) > 1 and word.isupper():
        return word  # an abbreviation: ABS, LED
    if not first and word.lower() in _SMALL:
        return word.lower()
    return word[:1].upper() + word[1:].lower()


def tidy(text: str | None) -> tuple[str, str | None]:
    """(the standard name: Title Case, no side, spaces collapsed; the side
    the words named). "rear bumper side retainer lh" -> ("Rear Bumper Side
    Retainer", "left")."""
    base, side = lift_side(text)
    words = base.split()
    return " ".join(_title(w, i == 0) for i, w in enumerate(words)), side


def wording_of(name: str, kind: str | None = None) -> str:
    """How it prints (B.4 rule 6): sentence case, abbreviations kept, the
    firm's "assy" only on a panel (taxonomy's _FIRM_WORDING: "assy" for a
    whole panel) -- added to a panel's, taken off anything else's. The side
    code goes last when printed (prints_as)."""
    words = str(name or "").split()
    out = [w if (len(w) > 1 and w.isupper()) else w.lower() for w in words]
    while out and out[-1].lower() in ("assy", "assembly"):
        out.pop()
    if kind == "panel" and out:
        out.append("assy")
    text = " ".join(out)
    return text[:1].upper() + text[1:]


def hatch_wording(wording: str | None) -> str | None:
    """The tail-gate variant (taxonomy's _FIRM_WORDING_HATCH): a leading
    "Boot lid" becomes "Tail gate"; None when it reads the same."""
    swapped = re.sub(r"^boot\s*lid\b", "Tail gate", str(wording or ""), flags=re.I)
    return swapped if swapped != (wording or "") else None


def kind_of(name: str) -> str:
    """B.4 rule 4: "fitting" when the words say clip, seal, retainer,
    emblem ...; else "part". (A panel is the person's choice.)"""
    return library.fitting_kind(name)


def with_side(name: str, side: str | None) -> str:
    """The case's Other name: the name, LH / RH last."""
    return f"{name} {SIDE_CODES[side.capitalize()]}" if side in ("left", "right") else name


# ------------------------------------------------------------ the guards


def _banned(make: str | None = None, model: str | None = None) -> set[str]:
    """The make and model words a component name may not hold (B.4 rule 6:
    a badge's lettering stays on the case's line): every make and model
    fragment the code knows (library._banned_words), and the case's own."""
    words = library._banned_words([])
    for text in (make, model):
        words |= {library._key_of(w) for w in str(text or "").split() if len(library._key_of(w)) >= 3}
    return words


# Characters a component name may hold (review M4): plain letters, digits,
# spaces and the punctuation part names use, once normalise() has made the
# harmless ones plain. Anything else -- a control character, an emoji,
# another alphabet's letter, a symbol -- is refused with a reason.
_ALLOWED = re.compile(r"[A-Za-z0-9 &()'\"/.,+\-]*")
# Harmless punctuation as pasted from a document or a phone (the owner's
# "flexible" rule: accept and normalise, say what was done).
_DASHES = frozenset("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63")
_SINGLE_QUOTES = frozenset("\u2018\u2019\u201a\u201b\u2032")
_DOUBLE_QUOTES = frozenset("\u201c\u201d\u201e\u201f\u2033")


def _plain_letter(ch: str) -> str | None:
    """An accented Latin letter as its plain one ("e" for an e with an
    acute, "fi" for the ligature); None for anything else."""
    base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
    return base if base and base != ch and all(c.isascii() and c.isalpha() for c in base) else None


def normalise(text: str | None) -> tuple[str, list[str]]:
    """(the text with its harmless punctuation made plain, what was changed):
    dashes and minus signs as "-", curly quotes as straight ones, full-width
    ASCII as ASCII, accented Latin letters as plain ones, any run of spaces
    (a non-breaking one too) as one space, the ends trimmed. What was
    changed is said ("'\u2013' to '-'"); spaces are tidied silently. Anything
    else stays as it is, for problem() to refuse with its reason; the
    privacy checks read the text before and after (problem)."""
    changes: dict[str, str] = {}
    out = []
    # NFC first: an accent typed as its own mark (text from a PDF or a Mac)
    # joins its letter, which is then made plain below.
    for ch in unicodedata.normalize("NFC", str(text or "")):
        if unicodedata.combining(ch):
            changes.setdefault(ch, "")
            continue
        if ch.isspace():
            out.append(" ")
            continue
        if ch in _DASHES:
            new = "-"
        elif ch in _SINGLE_QUOTES:
            new = "'"
        elif ch in _DOUBLE_QUOTES:
            new = '"'
        elif "\uff01" <= ch <= "\uff5e":
            new = chr(ord(ch) - 0xFEE0)
        else:
            new = _plain_letter(ch) or ch
        if new != ch:
            changes.setdefault(ch, new)
        out.append(new)
    notes = [f"'{a}' to '{b}'" for a, b in changes.items() if b]
    if any(not b for b in changes.values()):
        notes.append(REMOVED_MARK)
    return " ".join("".join(out).split()), notes


REMOVED_MARK = "removed an accent mark"


def change_note(changes: list[str]) -> str | None:
    """ "We changed '\u2013' to '-' and 'e' ... ." for the form; None for none."""
    swaps = [c for c in changes if c != REMOVED_MARK]
    parts = []
    if swaps:
        parts.append("changed " + (swaps[0] if len(swaps) == 1 else ", ".join(swaps[:-1]) + " and " + swaps[-1]))
    if REMOVED_MARK in changes:
        parts.append(REMOVED_MARK)
    return f"We {' and '.join(parts)}." if parts else None


# Look-alike letters of the Cyrillic and Greek alphabets, read as the Latin
# letter they look like, so the checks below see "Ahmad" in a Cyrillic "Ahmad".
_CONFUSABLES = str.maketrans(
    "АВЕКМНОРСТХУаеорсухіІјѕԁӏΑΒΕΖΗΙΚΜΝΟΡΤΥΧοικνρτυχα",
    "ABEKMHOPCTXYaeopcyxiIjsdlABEZHIKMNOPTYXoikvptuxa",
)
# Titles of a person (review-3b-fixes M2): refused only before another word
# ("Mr Lim"; a title alone is no one's data). Not "dr" (door) or "ir"
# (infra-red); "Dr." with its dot before a capitalised word is.
_TITLE_WORDS = frozenset(
    {
        "mr",
        "mrs",
        "ms",
        "miss",
        "mdm",
        "madam",
        "encik",
        "cik",
        "puan",
        "tuan",
        "dato",
        "datuk",
        "datin",
    }
)
_DR_TITLE = re.compile(r"\bDr\.\s*[A-Z][a-z]")
_POSSESSIVE = re.compile(r"'s\b")
_LONE_X = re.compile(r"(?<![A-Za-z0-9])x(?![A-Za-z0-9])", re.I)
_DIGIT_TOKEN = re.compile(r"\S*\d\S*")
_AS_DIGITS = str.maketrans("OoIl|", "00111")


def checked_form(text: str | None) -> str:
    """A text as the checks read it (never as it is saved): NFKC (full-width
    letters and "@", superscript and circled digits become plain ones), the
    look-alike letters as Latin, spaces collapsed."""
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).translate(_CONFUSABLES).split())


def as_digits(text: str) -> str:
    """In a token holding a digit, O / o read as 0 and I / l / | as 1
    ("12O4" is 1204, "Bl2" is B12): how a number is disguised."""
    return _DIGIT_TOKEN.sub(lambda m: m.group(0).translate(_AS_DIGITS), text)


def problem(
    text: str | None,
    secrets_: list[str] | tuple = (),
    name_words: set[str] | frozenset = frozenset(),
    make: str | None = None,
    model: str | None = None,
    *,
    models: bool = True,
) -> str | None:
    """Why a component name (or its wording) may not be kept, in a sentence
    that says what to do instead; None when it may. models=False leaves out
    the make and model check (step 4A: a case's own Annex A line may name
    its badge, "Boot lid emblem 'Zentra'"; the privacy checks all stay).
    The privacy checks read
    the text as typed AND as normalise() saves it, each as checked_form
    reads it, numbers also with as_digits -- so normalising never lets a
    refused text through. The characters allowed are checked on the
    normalised text: harmless punctuation is accepted (and said), anything
    else refused. `secrets_`, `name_words`: the case's identifiers and its
    people's name words, and the person's own (guards_for)."""
    typed = " ".join(str(text or "").split())
    norm = normalise(text)[0]
    if not checked_form(typed) and not norm:
        return 'Type the component\'s name, for example "Rear bumper side retainer".'
    # Once, on the name without its side words: the same for every form
    # of it checked (review-3b-fixes L2), LH / RH always fit after it.
    if len(lift_side(norm)[0]) > MAX_NAME:
        return f"Keep the name to {MAX_NAME} characters or fewer: it is a part's name, not a note."
    for raw in dict.fromkeys((checked_form(typed), checked_form(norm))):
        why = _privacy_problem(raw, secrets_, name_words, make, model, models=models)
        if why:
            return why
    if not _ALLOWED.fullmatch(norm):
        odd = next(ch for ch in norm if not _ALLOWED.fullmatch(ch))
        shown = odd if odd.isprintable() else f"U+{ord(odd):04X}"
        return (
            f'"{shown}" can\'t go in a component name: type it with plain letters A-Z, digits, spaces and '
            "- / ( ) & . , ' \" + only, so the name can be checked, printed and searched."
        )
    return None


def _letter_runs(raw: str) -> list[str]:
    """The words of a text as runs of letters, lower case, a possessive 's
    dropped: any punctuation splits them ("Zainal,Abidin", "Mr-Lim",
    "Zainal-clip"), as spaces do (review-3b-fixes M1)."""
    return re.findall(r"[a-z]+", _POSSESSIVE.sub("", raw.lower()))


def _privacy_problem(raw: str, secrets_, name_words, make, model, *, models: bool = True) -> str | None:
    """problem()'s privacy checks on one form of the text (checked_form):
      - an e-mail; 3 or more digits anywhere (most plates have 3-4);
      - the case's own identifiers (its plate at any length, VIN, numbers)
        and its people's longer names, against the text's letters and
        digits alone -- "WA.12", "WA(12)", "WA x 12" are the plate WA12;
      - a title before a word, a name of a person on the case (or the
        person's own), a make or model word -- read as letter runs.
    No guess at plate shapes: it can't tell a plate from "Pin 2", "Bulb
    T10" or "Battery NS40" (the lead's decision, 2 Dec 2026); the case's
    own plate, the digit rule and the admin's check (3C) cover it."""
    from app.parts.history import _COMMON_WORDS

    if not raw:
        return None
    digits = as_digits(raw)
    if "@" in raw:
        return "An e-mail address can't go in a component name. Type the part's name only."
    if sum(ch.isdigit() for ch in digits) >= 3:
        return (
            "A component name can't hold 3 or more digits: they could be a plate, VIN, phone or claim "
            "number. Type the part's name only; the case keeps its own numbers."
        )
    # Letters and digits only -- and once more without a lone "x" (a
    # quantity's sign: "WA x 12") -- so no punctuation hides the plate.
    forms = (raw, digits, _LONE_X.sub(" ", raw), _LONE_X.sub(" ", digits))
    flats = {re.sub(r"[^a-z0-9]", "", form.lower()) for form in forms}
    if any(secret and secret in flat for secret in secrets_ for flat in flats):
        return (
            "The name holds this case's own details (its plate, VIN, engine or chassis no., policy or claim "
            "no., or a name on it). A component name is shared with other cases: type the part's name only."
        )
    runs = _letter_runs(raw)
    titled = any(run in _TITLE_WORDS for run in runs[:-1]) or any(
        a == "tan" and b == "sri" for a, b in zip(runs[:-2], runs[1:-1])
    )
    if titled or _DR_TITLE.search(raw):
        return (
            "A person's title and name can't go in a component name (it is shared with other cases). "
            "Type the part's name only."
        )
    pairs = [f"{a} {b}" for a, b in zip(runs, runs[1:])]
    named = [w for w in runs if w in name_words] or [p for p in pairs if p in name_words]
    if named:
        return (
            f'"{named[0]}" is the name of a person on this case (or yours). A component name is shared with '
            "other cases, so it can't hold a name: type the part's name only."
        )
    if not models:
        return None
    banned = _banned(make, model)
    words = re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", raw) + re.findall(r"[A-Za-z0-9]+", raw)
    for word in words:
        key = library._key_of(word)
        if key in banned and (key not in _COMMON_WORDS or word.isupper()):
            return (
                f'"{word}" is a make or model name. Name the part only (for example "Boot lid emblem"): '
                "a badge's lettering stays on the case's own line."
            )
    return None


def first_problem(texts, secrets_=(), name_words=frozenset(), make=None, model=None) -> str | None:
    """problem() of each text in turn (review H1: every text that is saved
    -- the name as typed, as tidied, with its side, the wording -- is
    checked, not only the one typed); the first refusal, or None."""
    for text in texts:
        if text is None:
            continue
        why = problem(text, secrets_, name_words, make, model)
        if why:
            return why
    return None


# The case's identifiers checked at any length (guards_for): plates, the
# car's numbers, policy, claim and police numbers.
IDENTIFIER_FIELDS = (
    "vehicle_info.plate_number",
    "vehicle_info.vin",
    "vehicle_info.engine_number",
    "vehicle_info.chassis_number",
    "third_party_info.plate_number",
    "insurance_details.policy_number",
    "insurance_details.claim_number",
    "police_report.report_number",
    "police_report.reference_number",
    "report_id",
)


def guards_for(report, user) -> tuple[list[str], set[str]]:
    """(identifiers, name words) a component name made on `report` is
    checked against (review M3): the case's own -- its plate, VIN, numbers
    and its people (observations.case_secrets without the accounts) -- and
    the person's own account. Never every account's: that refusal told an
    open-signup user which names have an account, and a signup named
    "bracket" blocked the word for everyone. The admin's check of every new
    component (step 3C) is the backstop for anything else."""
    from app.reports.observations import _key, _name_words, _texts, case_secrets

    secrets_, names = case_secrets(report, None)
    # The case's own identifiers at ANY length, not only 5+ characters
    # (review-3b-fixes M1): a 2-digit plate is still this case's plate.
    data = report.data if isinstance(report.data, dict) else {}
    for path in IDENTIFIER_FIELDS:
        for value in _texts(data, path):
            key = _key(value)
            if len(key) >= 2 and key not in secrets_:
                secrets_.append(key)
    own = [v for v in (getattr(user, "name", None), getattr(user, "username", None)) if v]
    email = getattr(user, "email", None)
    for value in own + ([str(email).split("@")[0]] if email else []):
        key = _key(value)
        if len(key) >= 5 and key not in secrets_:
            secrets_.append(key)
    return secrets_, set(names) | _name_words(own)


# ------------------------------------------------------------ the library


def _entries(core: dict) -> list[dict]:
    return list(core["components"]) + list(core["twins"])


_CORE_INDEX: dict[str, dict[str, dict]] = {}


def core_index(core: dict) -> dict[str, dict]:
    """{wording key: the first core entry that is it} -- a component's or a
    twin's name, firm wording or true other name, in the core's order (as
    existing() reads them). Kept per core fingerprint: the step 3D seed
    view and the queue ask it once per name."""
    sha = core.get("core")
    if sha and sha in _CORE_INDEX:
        return _CORE_INDEX[sha]
    index: dict[str, dict] = {}
    for entry in _entries(core):
        texts = [entry["name"], entry.get("firm_wording"), entry.get("firm_wording_hatch")]
        texts += [a["text"] for a in entry.get("aliases") or [] if a.get("kind") != library.FILED_UNDER]
        for text in texts:
            key = normalise_item(text) if text else ""
            if key:
                index.setdefault(key, {"key": entry["key"], "name": entry["name"], "kind": entry.get("kind"),
                                       "status": "core"})
    if sha:
        _CORE_INDEX[sha] = index
    return index


def existing(name: str, core: dict | None = None) -> dict | None:
    """The library entry that already is this name (B.7): the same wording
    key (history.normalise_item) as a component's or a twin's name, firm
    wording or a true other name -- never one only filed under it.
    {key, name, kind} or None."""
    core = core or library.load_core()
    key = normalise_item(name)
    if not key:
        return None
    found = core_index(core).get(key)
    return dict(found) if found else None


def known_zones(core: dict | None = None) -> set[str]:
    """The 3D zones a component may be put on: every zone the core's
    components are drawn on (lib/vehicleZones.ts ZONE_LABELS' 31)."""
    core = core or library.load_core()
    zones: set[str] = set()
    for entry in core["components"]:
        zones |= set(entry.get("panels") or [])
        zones |= {z for z in (entry.get("zones") or {}).values() if z}
    return zones - {"any_quarter"}


def mirror(zone: str | None) -> str | None:
    """The same zone on the other side ("l_door_front" -> "r_door_front");
    a zone with no side is its own."""
    if not zone:
        return zone
    if zone.startswith("l_"):
        return "r_" + zone[2:]
    if zone.startswith("r_"):
        return "l_" + zone[2:]
    return zone


def zones_for(zone: str | None, side_rule: str) -> dict:
    """The component's zone per side, from the one picked: a sided one on
    a sided panel takes its mirror on the other side ({"left": "l_mirror",
    "right": "r_mirror"}); on a middle panel both sides are that panel; a
    side-less one {"plain": zone}. None: no panel on the map."""
    if side_rule != "sided":
        return {"plain": zone}
    if zone and zone.startswith(("l_", "r_")):
        left = zone if zone.startswith("l_") else mirror(zone)
        return {"left": left, "right": mirror(left)}
    return {"left": zone, "right": zone}


def _zone_area(zone: str | None, core: dict) -> str | None:
    """The library area (A.3) of a zone: the area of the core components
    drawn on it, the most common."""
    if not zone:
        return None
    counts: dict[str, int] = {}
    for entry in core["components"]:
        if zone in (entry.get("panels") or []) and entry.get("area"):
            counts[entry["area"]] = counts.get(entry["area"], 0) + 1
    return max(counts, key=lambda a: counts[a]) if counts else None


def _words(text: str | None) -> set[str]:
    return {library._stem(w) for w in library.norm(lift_side(text)[0]).split() if len(w) >= 3}


_GENERIC = frozenset(
    {"front", "rear", "side", "left", "right", "assy", "part", "panel", "cover", "inner", "outer", "upper", "lower"}
)


def suggestions(
    name: str, zone: str | None = None, from_key: str | None = None, core: dict | None = None
) -> list[dict]:
    """Up to three main parts it may belong to (B.4 rule 3), each with its
    reason, best first, no AI:
      (d) the part the person came from (from_key), certain;
      (a) its price-book family (history.family_of over the words: today's
          rules give 152 of the firm's 153 descriptions a main part);
      (c) the picked panel's own part;
      (b) a part on the picked panel sharing a word with it.
    [{key, name, kind, reason, zones}]."""
    core = core or library.load_core()
    comps = {c["key"]: c for c in core["components"]}
    families = {f["name"]: f for f in core["families"]}
    out: list[dict] = []

    def add(key: str | None, reason: str) -> None:
        if key and key in comps and all(o["key"] != key for o in out) and len(out) < 3:
            c = comps[key]
            out.append(
                {
                    "key": key,
                    "name": c["name"],
                    "kind": c.get("kind"),
                    "reason": reason,
                    "zones": c.get("zones") or {},
                    "side_rule": c.get("side_rule"),
                }
            )

    if from_key:
        add(from_key, "where you started")
    base = lift_side(name)[0]
    family = family_of(base) if base else None
    fam = families.get(family) if family else None
    if fam:
        add(fam.get("component") or None, f'the name says "{family.lower()}"')
    if zone:
        on_zone = [c for c in core["components"] if zone in (c.get("panels") or [])]
        for c in on_zone:
            if c.get("kind") == "panel":
                add(c["key"], "the panel you picked")
        words = _words(base) - _GENERIC
        scored = sorted(
            ((len(words & (_words(c["name"]) - _GENERIC)), c) for c in on_zone), key=lambda sc: (-sc[0], sc[1]["name"])
        )
        for score, c in scored:
            if score:
                add(c["key"], "on the same panel, a word in common")
    return out


def name_texts(typed: str | None, side: str | None = None) -> tuple[list, str, str, str | None, list[str]]:
    """(every text a name is checked as -- typed, normalised, tidied, with
    the case's side --, normalised, tidied, the side its words name, what
    normalise changed). The preview and Add check exactly these (review H1;
    review-3b-fixes L3)."""
    normalised, changed = normalise(typed)
    name, lifted = tidy(normalised)
    use_side = side if side in ("left", "right") else lifted
    texts = [typed, normalised, name, with_side(name, use_side)] if name else [typed, normalised]
    return texts, normalised, name, lifted, changed


def wording_texts(
    raw_wording: str | None, raw_hatch: str | None, name: str, kind: str, side: str | None
) -> tuple[list, str, str | None, list[str]]:
    """(every text "prints as" is checked as -- typed, saved, printed with
    the side, and the tail-gate ones --, the wording saved, the tail-gate
    wording saved, what normalise changed), for the preview and Add alike."""
    wording_typed, changed = normalise(raw_wording)
    hatch_typed, hatch_changed = normalise(raw_hatch)
    changed += [c for c in hatch_changed if c not in changed]
    typed_wording = wording_typed or wording_of(name, kind)
    typed_hatch = hatch_typed or hatch_wording(typed_wording)
    wording = lift_side(typed_wording)[0] or wording_of(name, kind)
    wording_hatch = lift_side(typed_hatch)[0] if typed_hatch else None
    use_side = side if side in ("left", "right") else None
    texts = [
        raw_wording,
        typed_wording,
        wording,
        with_side(wording, use_side),
        raw_hatch,
        typed_hatch,
        wording_hatch,
        with_side(wording_hatch, use_side) if wording_hatch else None,
    ]
    return texts, wording, wording_hatch, changed


def preview(
    name: str | None,
    *,
    zone: str | None = None,
    from_key: str | None = None,
    kind: str | None = None,
    secrets_=(),
    name_words=frozenset(),
    make=None,
    model=None,
    core: dict | None = None,
    prints_as: str | None = None,
    side: str | None = None,
) -> dict:
    """What the form shows as the person types (B.4): the name tidied and
    its side, why it can't be saved (problem) or the library entry it
    already is (existing), the main parts it may belong to (suggestions),
    the kind its words suggest, and how it prints (sedan and tail gate).
    Pure but for the core file: no database, no AI."""
    core = core or library.load_core()
    guard = dict(secrets_=secrets_, name_words=name_words, make=make, model=model)
    # The same texts Add checks (name_texts, wording_texts).
    texts, _, tidied, side_named, changed = name_texts(name, side)
    refusal = first_problem(texts, **guard)
    same = existing(tidied, core) if tidied else None
    suggested_kind = kind_of(tidied) if tidied else "part"
    use_kind = kind if kind in KINDS else suggested_kind
    edited_problem, edited_changed = None, []
    if prints_as:
        w_texts, _, _, edited_changed = wording_texts(prints_as, None, tidied, use_kind, side or side_named)
        edited_problem = first_problem(w_texts, **guard)
    wording = wording_of(tidied, use_kind) if tidied else ""
    parents = suggestions(tidied, zone, from_key, core) if tidied else []
    return {
        "name": tidied,
        "side": side_named,
        "problem": refusal,
        "existing": same,
        "kind": suggested_kind,
        "kind_reason": "its words name a small fitting (clip, seal, retainer, emblem...)"
        if suggested_kind == "fitting"
        else None,
        "parents": parents,
        "area": _zone_area(zone, core) if zone else None,
        "prints_as": wording,
        "prints_as_hatch": hatch_wording(wording),
        # The owner's "flexible" rule: what normalise() changed, said once.
        "note": change_note(changed),
        # An edited "prints as": its own check and note.
        "prints_as_problem": edited_problem,
        "prints_as_note": change_note(edited_changed),
    }


# ------------------------------------------------------------ rows


def phrase_pattern(texts) -> "re.Pattern | None":
    """These texts as whole words or phrases -- any case, spacing or
    punctuation between the words ("Aminah-Mudflap", review-3c-copies L2),
    never inside a longer word ("Side cap" is not in "Inside caption");
    None for none (review-3c-collateral M1)."""
    phrases = []
    for text in sorted({t for t in texts if t and t != REDACTED}, key=len, reverse=True):
        tokens = [re.escape(tok) for tok in re.findall(r"[^\W_]+", str(text))]
        if tokens:
            phrases.append(r"[\W_]+".join(tokens))
    if not phrases:
        return None
    return re.compile(r"(?<![^\W_])(?:" + "|".join(phrases) + r")(?![^\W_])", re.I)


def redact_in(value, pattern):
    """A JSON value with every match of `pattern` in its strings made
    "[removed]" (an AI accuracy row's metrics); unchanged without one."""
    if pattern is None:
        return value
    if isinstance(value, str):
        return pattern.sub(REDACTED, value)
    if isinstance(value, list):
        return [redact_in(v, pattern) for v in value]
    if isinstance(value, dict):
        return {k: redact_in(v, pattern) for k, v in value.items()}
    return value


def is_removed(row) -> bool:
    """Removed for privacy (step 3C): ticked texts "[removed]", the part
    out of search, the queue and rollbacks for good."""
    return getattr(row, "removed_at", None) is not None or row.name == REDACTED


def hidden_texts(db, data: dict | None) -> list[str]:
    """What the case's rows on a hidden component (hidden_keys) say: their
    typed names and the Annex A lines they print. A sign-off's AI accuracy
    row leaves them out (review-3c-collateral L2)."""
    hidden = hidden_keys(db, data)
    if not hidden:
        return []
    items = [it for it in (data or {}).get("damage_summary") or [] if isinstance(it, dict)]
    lines = [ln for ln in ((data or {}).get("annex_a") or {}).get("items") or [] if isinstance(ln, dict)]
    texts = [it.get("other_part_name") for it in items if it.get("component_key") in hidden]
    texts += [ln.get("part_name") for ln in lines if ln.get("component_key") in hidden]
    return [str(t) for t in texts if t]


def hidden_keys(db, data: dict | None) -> set[str]:
    """Review-3c-privacy M2: the components on a case's rows whose text, as
    the row saved it, was removed for privacy -- the part removed whole, or
    the revision the row is on. A sign-off learns no price-book line and no
    observed name from those rows (the case itself still prints what it
    saved until someone edits the row)."""
    from app.reports.models import Component

    items = [it for it in (data or {}).get("damage_summary") or [] if isinstance(it, dict) and it.get("component_key")]
    if not items:
        return set()
    rows = {r.key: r for r in db.query(Component).filter(Component.key.in_({it["component_key"] for it in items}))}
    out = set()
    for it in items:
        row = rows.get(it["component_key"])
        if row is None:
            continue
        texts, _ = texts_of(row)
        if row.name == REDACTED or texts[min(row_rev(it), len(texts) - 1)].get("name") == REDACTED:
            out.add(row.key)
    return out


def texts_of(row) -> tuple[list[dict], int]:
    """(the component's texts per revision -- {name, firm_wording,
    firm_wording_hatch}, oldest first, as an admin's edits made them --,
    the revision it has now). Read only: a component never edited has one
    revision, 0 (step 3C; component_queue keeps text_history)."""
    history = [dict(t) for t in (row.text_history or [])]
    current = {
        "name": row.name,
        "firm_wording": row.firm_wording,
        "firm_wording_hatch": row.firm_wording_hatch,
        "wording_key": row.wording_key,
    }
    for i, texts in enumerate(history):
        if texts == current:
            return history, i
    return history + [current], len(history)


def info(row, *, on_case: bool = False) -> dict:
    """A component as the API and the dashboard read it: the library
    entry's own fields (library.get's shape, A.4), with its status. On a
    case read (on_case) without the case it was made on: that can be
    another case (review L3); with its texts per revision instead (rev,
    texts), so a row keeps printing the wording it was picked with until
    its person takes an admin's edit (review-3c H1, M2)."""
    out = {
        "key": row.key,
        "name": row.name,
        "kind": row.kind,
        "side_rule": row.side_rule,
        "firm_wording": row.firm_wording,
        "firm_wording_hatch": row.firm_wording_hatch,
        "area": row.area,
        "zones": dict(row.zones or {}),
        "parent_key": row.parent_key,
        "status": row.status,
        "source": row.source,
        "ai_use": "none",
        "created_case_id": row.created_case_id,
        "version_added": row.version_added,
    }
    texts, rev = texts_of(row)
    out["rev"] = rev
    if on_case:
        # Nor where it came from (review-3d H1): only the admins' queue
        # tells a seed apart.
        del out["created_case_id"], out["source"]
    return out


def row_rev(item: dict) -> int:
    """The revision a damage item prints: its component_rev, or 0 for a row
    saved before 3C, when there were no edits (review-3c-fixes L1: it gets
    the note instead of following an edit silently)."""
    rev = item.get("component_rev")
    return rev if isinstance(rev, int) and not isinstance(rev, bool) and rev >= 0 else 0


def _case_texts(row, revs: set[int]) -> list:
    """The component's texts for a case read: only the revisions this case's
    rows print and the current one; null in the place of every other
    (review-3c-fixes M1: an old text goes to nobody who doesn't hold it)."""
    texts, current = texts_of(row)
    keep = set(revs) | {current}
    return [
        {k: t.get(k) for k in ("name", "firm_wording", "firm_wording_hatch")} if i in keep else None
        for i, t in enumerate(texts)
    ]


def prints_as(
    entry: dict | None, side: str | None = None, body_type: str | None = None, rev: int | None = None
) -> str | None:
    """How a learned component prints on Annex A for this side and body:
    its wording for the body class, LH / RH last (as library.prints_as for
    the core) -- the wording of revision `rev` when the row is pinned to
    one (step 3C, info's texts). None for a text removed for privacy: the
    row then prints its own name."""
    if not entry:
        return None
    texts = entry.get("texts") or []
    if isinstance(rev, int) and 0 <= rev < len(texts) and texts[rev]:
        entry = {**entry, **texts[rev]}
    if entry.get("firm_wording") == REDACTED or entry.get("name") == REDACTED:
        return None
    hatch = body_class(body_type) == "hatch"
    wording = (entry.get("firm_wording_hatch") if hatch else None) or entry.get("firm_wording")
    if wording and side in ("left", "right") and entry.get("side_rule") == "sided":
        return f"{wording} {SIDE_CODES[side.capitalize()]}"
    return wording


def _key_for() -> str:
    """A new component's key: random, never made from its name (review L1),
    so the key copied into cases, Annex A lines, observations, the version
    log and the history holds nothing of what was typed."""
    return f"c-{secrets.token_hex(8)}"


def _write_lock(db, report_id: str) -> None:
    """SQLite's write lock for the rest of the caller's transaction, with a
    write that changes nothing (as api/intake.hold_write_lock): the day's
    count, the one-per-name check and a deleted case's components are then
    read and written with no other save in between (review M2, L2, L5)."""
    from sqlalchemy import update

    from app.reports.models import Component

    db.execute(
        update(Component)
        .where(Component.created_case_id == report_id)
        .values(status=Component.status)
        .execution_options(synchronize_session=False)
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create(
    db, report, user_id: str, fields: dict, *, secrets_=(), name_words=frozenset(), seeds: bool = True
) -> tuple[object, bool, list[str]]:
    """Saves a pending component made on `report` by `user_id` (B.5), with
    its "added" decision (the next library version), in the caller's
    transaction. (row, reused, what normalise() changed): the same name
    already pending on this case is that component (B.7: one pending per
    name per case). Every text is saved normalised. Refused (with
    its message) for a name problem() refuses, a name the library has, an
    unknown kind / zone / main part, or the day's limit."""
    from app.reports.models import AuditEntry, Component, QueueDecision

    core = library.load_core()
    data = report.data if isinstance(report.data, dict) else {}
    vehicle = data.get("vehicle_info") or {}
    guard = dict(secrets_=secrets_, name_words=name_words, make=vehicle.get("make"), model=vehicle.get("model"))
    typed = fields.get("name")
    case_side = fields.get("side") if fields.get("side") in ("left", "right") else None
    # Exactly what is saved, and what goes on the case (review H1): the name
    # as typed, as saved, and with this case's side -- as the preview does.
    texts, _, name, typed_side, changed = name_texts(typed, case_side)
    why = first_problem(texts, **guard)
    if why:
        raise Refused(why, "bad_name")
    if not name:
        raise Refused("Type the component's name.", "bad_name")
    # seeds=False (review-3d H1): a seed isn't in this person's search, so
    # their own part of that name is made (an admin merges it later).
    same = existing(name, core) or existing_learned(db, name, seeds=seeds)
    if same:
        raise Refused(
            f'The library already has "{same["name"]}": use it from the search instead.',
            "component_exists",
            409,
            existing=same,
        )
    kind = fields.get("kind") or kind_of(name)
    if kind not in KINDS:
        raise Refused("Choose what kind of component it is.", "bad_kind")
    side_rule = fields.get("side_rule") or ("sided" if typed_side else "none")
    if side_rule not in SIDE_RULES:
        raise Refused("Say whether it has an LH and an RH.", "bad_side_rule")
    zone = fields.get("zone") or None
    if zone and zone not in known_zones(core):
        raise Refused('That isn\'t a panel on the 3D map: tap one, or tick "no panel on the map".', "bad_zone")
    parent_key = fields.get("parent_key") or None
    comps = {c["key"]: c for c in core["components"]}
    if parent_key and parent_key not in comps:
        raise Refused('Choose the main part it belongs to from the list, or "none".', "bad_parent")
    w_texts, wording, wording_hatch, w_changed = wording_texts(
        fields.get("prints_as"), fields.get("prints_as_hatch"), name, kind, case_side
    )
    changed += [c for c in w_changed if c not in changed]
    # As typed, as saved and as printed on this case (review H1).
    why = first_problem(w_texts, **guard)
    if why:
        raise Refused("How it prints: " + why[0].lower() + why[1:], "bad_wording")

    # Under the write lock: the same name twice at once is one component,
    # and two adds at once can't both pass the day's limit.
    _write_lock(db, report.id)
    wording_key = normalise_item(name)
    again = (
        db.query(Component)
        .filter(
            Component.created_case_id == report.id, Component.status == PENDING, Component.wording_key == wording_key
        )
        .first()
    )
    if again is not None:
        return again, True, changed
    # By its maker over 24 hours, counted from the history (review L2): a
    # deleted draft takes its components with it, not its history entries.
    since = _utc_now() - timedelta(days=1)
    made = (
        db.query(AuditEntry)
        .filter(AuditEntry.user_id == user_id, AuditEntry.action == ADDED_ACTION, AuditEntry.created_at >= since)
        .count()
    )
    if made >= DAILY_LIMIT:
        raise Refused(
            f'You have added {DAILY_LIMIT} new components today, the most for one day. Use "Other / '
            'Not Listed" for now, or ask an admin.',
            "component_limit",
            429,
        )

    zones = zones_for(zone, side_rule)
    parent = comps.get(parent_key) if parent_key else None
    row = Component(
        key=_key_for(),
        name=name,
        wording_key=wording_key,
        firm_wording=wording,
        firm_wording_hatch=wording_hatch if wording_hatch and wording_hatch != wording else None,
        side_rule=side_rule,
        kind=kind,
        area=_zone_area(zone, core) or (parent or {}).get("area"),
        zones=zones,
        parent_key=parent_key,
        status=PENDING,
        source=PERSON,
        created_case_id=report.id,
        created_by=user_id,
        created_at=_utc_now(),
    )
    db.add(row)
    decision = QueueDecision(
        component_key=row.key,
        action=ADDED,
        decided_by=user_id,
        report_id=report.id,
        decided_at=_utc_now(),
        detail={"status": PENDING, "kind": kind},
    )
    db.add(decision)
    db.flush()
    row.version_added = decision.version
    return row, False, changed


def pick_for(row, side: str | None) -> dict:
    """What "Add to this case" puts on the damaged-parts list (A.6 step 2):
    a named Other carrying the component's key."""
    return {
        "part": OTHER_PART,
        "other_part_name": with_side(row.name, side if row.side_rule == "sided" else None),
        "component_key": row.key,
        "component_rev": texts_of(row)[1],
    }


# ------------------------------------------------------------ on a case


def keys_on(data: dict | None) -> list[str]:
    """The component keys a case's damage items and Annex A lines carry,
    each once, in order."""
    data = data if isinstance(data, dict) else {}
    keys: list[str] = []
    rows = list(data.get("damage_summary") or []) + list(((data.get("annex_a") or {}).get("items")) or [])
    for item in rows:
        key = item.get("component_key") if isinstance(item, dict) else None
        if isinstance(key, str) and key and key not in keys:
            keys.append(key)
    return keys


def case_components(db, data: dict | None, *, seeds: bool = True) -> dict[str, dict]:
    """{key: info} for the learned components a case uses: what the case
    read adds (B.5: its 3D zone and wording for the map and "prints as"),
    without the case each was made on (review L3). A key whose component
    has gone (its case deleted) is left out. One an admin merged into
    another (step 3C) carries "merged_into": that entry, for the open
    case's note "An admin merged this into X. [Use X] [Keep mine]" (B.6).
    seeds=False (review-3d H1: the case's owner never sees a seed,
    owner_sees_seeds): no note points at a seed -- the row keeps its own
    name."""
    from app.reports.models import Component

    keys = keys_on(data)
    if not keys:
        return {}
    used: dict[str, set[int]] = {}
    for item in (data or {}).get("damage_summary") or []:
        if isinstance(item, dict) and item.get("component_key"):
            used.setdefault(item["component_key"], set()).add(row_rev(item))
    out = {}
    for row in db.query(Component).filter(Component.key.in_(keys)):
        out[row.key] = {**info(row, on_case=True), "texts": _case_texts(row, used.get(row.key, set()))}
    merged = [k for k, c in out.items() if c["status"] == MERGED]
    if merged:
        from app.parts.component_queue import merged_targets

        hidden = set() if seeds else seed_keys(db)
        for key, target in merged_targets(db, merged).items():
            if target.get("key") not in hidden:
                out[key]["merged_into"] = target
    return out


def live_alias_query(db):
    """The other names search shows: active, not removed for privacy, and
    naming a core part or an approved learned one (review-3c M4: a retired
    part's other names lead nowhere)."""
    from sqlalchemy import or_

    from app.reports.models import Component, ComponentAlias

    approved = db.query(Component.key).filter(
        Component.status == APPROVED, Component.name != REDACTED, Component.removed_at.is_(None)
    )
    core_keys = [c["key"] for c in library.load_core()["components"]]
    return db.query(ComponentAlias).filter(
        ComponentAlias.active.is_(True),
        ComponentAlias.text != REDACTED,
        or_(ComponentAlias.target_key.in_(core_keys), ComponentAlias.target_key.in_(approved)),
    )


def existing_learned(db, name: str, *, seeds: bool = True) -> dict | None:
    """The approved learned component, or the live other name, that
    already is this name (the same wording key; step 3C), as existing()
    gives a core entry; None. seeds=False (review-3d H1: someone who never
    sees a seed): a seed and the other names of one are not the library's."""
    from app.reports.models import Component, ComponentAlias

    key = normalise_item(name)
    if not key or db is None:
        return None
    q = db.query(Component).filter(
        Component.status == APPROVED,
        Component.wording_key == key,
        Component.name != REDACTED,
        Component.removed_at.is_(None),
    )
    if not seeds:
        q = q.filter(Component.source != SEED)
    row = q.first()
    if row is not None:
        return {"key": row.key, "name": row.name, "kind": row.kind, "status": APPROVED}
    aliases = live_alias_query(db).filter(ComponentAlias.wording_key == key)
    if not seeds:
        aliases = aliases.filter(ComponentAlias.target_key.notin_(db.query(Component.key).filter(Component.source == SEED)))
    alias = aliases.first()
    if alias is None:
        return None
    from app.parts.component_queue import target_info

    target = target_info(db, alias.target_key) or {}
    return {
        "key": alias.target_key,
        "name": target.get("name") or alias.text,
        "kind": target.get("kind"),
        "status": "alias",
    }


def library_learned(db, *, staff: bool = True) -> dict:
    """What GET /library adds for everyone (step 3C): the approved learned
    components (without the case each was made on, none removed for
    privacy) and the live other names [{text, target_key, kind}]. Never the
    AI's: no prompt or list reads this. staff=False (review-3d H1: a plain
    account or a self-signup, sees_price_book_words): no seed and no other
    name of one -- they are the price book's wordings."""
    from app.reports.models import Component, ComponentAlias

    q = db.query(Component).filter(
        Component.status == APPROVED, Component.name != REDACTED, Component.removed_at.is_(None)
    )
    aliases_q = live_alias_query(db)
    if not staff:
        q = q.filter(Component.source != SEED)
        aliases_q = aliases_q.filter(
            ComponentAlias.target_key.notin_(db.query(Component.key).filter(Component.source == SEED))
        )
    rows = q.order_by(Component.name).all()
    aliases = aliases_q.order_by(ComponentAlias.id).all()
    return {
        "learned": [info(row, on_case=True) for row in rows],
        "aliases": [{"text": a.text, "target_key": a.target_key, "kind": a.kind} for a in aliases],
    }


def allowed_keys(db, report_id: str, user_id: str | None, keys, stored: dict | None = None) -> dict[str, dict]:
    """Which of `keys` a save of this case may carry, with each one's names
    per revision and its revision now ({key: {"names", "rev"}}): an
    approved one (in everyone's search, 3C), one made on this case, a
    pending one its saver made (their own search offers it), or one the
    case carries already (someone else keeps editing the case). A merged,
    rejected or retired one only where it is already (or was made): it is
    offered to nobody any more. A key with no component (made up, or its
    case deleted) is never one. A seed (step 3D) newly on the case only
    where the saver and the case's owner see the price book's wordings
    (seeds_on_case, review-3d H1)."""
    from app.reports.models import Component

    keys = {k for k in keys if isinstance(k, str) and k}
    if not keys:
        return {}
    already = set(keys_on(stored))
    out = {}
    may_seed: list[bool] = []

    def seeds_here() -> bool:
        # Review-3d H1: a seed only where the saver and the case's owner see
        # the price book's wordings (asked once, only when one is new here).
        if not may_seed:
            may_seed.append(seeds_on_case(db, report_id, user_id))
        return may_seed[0]

    for row in db.query(Component).filter(Component.key.in_(keys)):
        if (
            (row.status == APPROVED and (row.source != SEED or row.key in already or seeds_here()))
            or row.created_case_id == report_id
            or row.key in already
            or (row.status == PENDING and row.created_by == user_id)
        ):
            texts, rev = texts_of(row)
            out[row.key] = {"names": [t.get("name") for t in texts], "rev": rev, "removed": is_removed(row)}
    return out


def same_name(other_part_name: str | None, name: str | None) -> bool:
    """An Other's name, without its side, is the component's (review L4):
    retyped the same way it keeps its key, renamed it doesn't. A text
    removed for privacy is nobody's name."""
    return bool(name) and name != REDACTED and tidy(other_part_name)[0].lower() == str(name).lower()


_ITEM_COMPONENT_FIELDS = ("component_key", "component_kept", "component_rev", "component_seen")


def check_keys(db, report_id: str, user_id: str | None, data: dict, stored: dict | None = None) -> None:
    """In place, on every save path: a damage item's or Annex A line's
    component_key that this save may not carry (allowed_keys) is taken off,
    and so is one on an item that is no longer a named Other or whose name
    is none of the component's names -- the key goes with its name (L4).

    Step 3C (review-3c H1): any name the component ever had counts, so an
    admin's rename (or a rollback) never unlinks a case. The item keeps the
    revision it prints (component_rev): the one its name matches, the
    newest such; stamped on an item without one. The person takes an
    admin's edit with the note's "Use new" (a newer component_rev) or keeps
    theirs ("Keep mine": component_seen, the revision they saw)."""
    items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    lines = [it for it in ((data.get("annex_a") or {}).get("items") or []) if isinstance(it, dict)]
    ok = allowed_keys(db, report_id, user_id, keys_on(data), stored)
    # The revisions the stored case's rows already print, per key (a row
    # saved before 3C: 0). Only those may stay on an older name
    # (review-3c-fixes M1): a new row, or one retyped to an old name, takes
    # the current revision or loses the key.
    held: dict[str, set[int]] = {}
    held_names: dict[str, set[str]] = {}
    for old in (stored or {}).get("damage_summary") or []:
        if isinstance(old, dict) and old.get("component_key"):
            held.setdefault(old["component_key"], set()).add(row_rev(old))
            held_names.setdefault(old["component_key"], set()).add(tidy(old.get("other_part_name"))[0].lower())
    for item in items:
        key = item.get("component_key")
        if not key:
            continue
        meta = ok.get(key)
        if (
            meta
            and item.get("part") == OTHER_PART
            and key in held
            and (meta["removed"] or meta["names"][min(row_rev(item), len(meta["names"]) - 1)] == REDACTED)
        ):
            # Removed for privacy (review-3c-fixes M3): the link stays while the
            # row still has the name it saved, so the admin finds every case
            # still printing the old text. Renamed, the row is fixed: it is
            # checked as any other (review-3c-privacy L1) -- the part's
            # current name keeps it, on that revision; any other name drops
            # the key, as on the Review step.
            if tidy(item.get("other_part_name"))[0].lower() in held_names.get(key, set()):
                if row_rev(item) not in held[key]:
                    item["component_rev"] = max(held[key])
                continue
        revs = (
            [
                i
                for i, n in enumerate(meta["names"])
                if same_name(item.get("other_part_name"), n) and (i == meta["rev"] or i in held.get(key, set()))
            ]
            if meta and item.get("part") == OTHER_PART
            else []
        )
        if not revs:
            for field in _ITEM_COMPONENT_FIELDS:
                item.pop(field, None)
            continue
        rev = item.get("component_rev")
        if not (isinstance(rev, int) and not isinstance(rev, bool) and rev in revs):
            # No revision yet: the one the stored row has (a row saved before
            # 3C: 0), else the current one.
            stored_rev = min(held.get(key, set()) & set(revs), default=None) if rev is None else None
            item["component_rev"] = (
                stored_rev if stored_rev is not None else (meta["rev"] if meta["rev"] in revs else revs[-1])
            )
        seen = item.get("component_seen")
        if seen is not None and not (
            isinstance(seen, int) and not isinstance(seen, bool) and 0 <= seen <= len(meta["names"])
        ):
            item.pop("component_seen", None)
    for line in lines:
        if line.get("component_key") and line["component_key"] not in ok:
            del line["component_key"]


def own_pending(db, user_id: str) -> list[dict]:
    """The pending components this person made (G3: in their own search,
    marked "pending"), newest first."""
    from app.reports.models import Component

    rows = (
        db.query(Component)
        .filter(
            Component.created_by == user_id,
            Component.status == PENDING,
            Component.name != REDACTED,
            Component.removed_at.is_(None),
        )
        .order_by(Component.created_at.desc(), Component.id.desc())
        .limit(200)
    )
    return [info(row) for row in rows]


def _ever_approved(db, key: str) -> bool:
    from app.reports.models import QueueDecision

    return (
        db.query(QueueDecision.version)
        .filter(QueueDecision.component_key == key, QueueDecision.action == "approved")
        .first()
        is not None
    )


def _case_using(db, row, report_id: str) -> str | None:
    """Another case that really uses the component -- its key in a damage
    item's or Annex A line's component_key (keys_on), never a text that
    merely contains it (review M2) -- of the same maker; of anyone, for one
    that was ever approved (review-3c L1: others picked it then). Or None."""
    from app.reports.models import Report

    query = db.query(Report.id, Report.data).filter(
        Report.id != report_id,
        cast(Report.data, String).like(f'%"{row.key}"%'),
    )
    if not _ever_approved(db, row.key):
        query = query.filter(Report.owner_id == row.created_by)
    for case_id, data in query:
        if row.key in keys_on(data):
            return case_id
    return None


def settle(db, row, gone_case: str) -> bool:
    """A pending or rejected component whose case `gone_case` went: moved
    to another case that uses it (the log says so), else deleted with its
    other names (their text is its text; PDPA). Its decisions stay: they
    hold no text, and a rollback needs every version (review-3c M1); they
    no longer name the deleted case. True when deleted."""
    from app.reports.models import ComponentAlias, QueueDecision

    db.query(QueueDecision).filter(QueueDecision.component_key == row.key, QueueDecision.report_id == gone_case).update(
        {QueueDecision.report_id: None}, synchronize_session=False
    )
    target = _case_using(db, row, gone_case)
    if target is not None:
        row.created_case_id = target
        db.add(
            QueueDecision(
                component_key=row.key,
                action=MOVED,
                decided_by=None,
                report_id=target,
                decided_at=_utc_now(),
                detail={"status": row.status, "why": "its case was deleted"},
            )
        )
        return False
    db.query(ComponentAlias).filter(ComponentAlias.source_key == row.key).delete(synchronize_session=False)
    db.delete(row)
    return True


def forget_case(db, report_id: str) -> int:
    """A deleted case's pending components go with it (B.5; PDPA, as
    agreed) -- unless another case uses one (settle): it then moves there.
    Rejected ones too (step 3C: "stays on its case only"); approved, retired
    and merged ones are the library's. Under the write lock, in the
    caller's transaction (all delete paths: reports/case_delete.
    forget_case_rows). The number removed."""
    from app.reports.models import Component

    _write_lock(db, report_id)
    stays = db.query(Component).filter(
        Component.created_case_id == report_id, Component.status.in_((PENDING, REJECTED))
    )
    return sum(1 for row in stays.all() if settle(db, row, report_id))
