"""The one piece of conversation logic every channel adapter calls into.

Keeping this channel-agnostic is the point of the adapter architecture in
docs/proposal.md section D: Telegram and WhatsApp both normalize down to
"chat id, free text, list of local photo file paths" and share everything
from here on -- drafting, summarizing, and (in the channel adapters)
rendering and confirming.
"""
import re
import secrets
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

from app.ai.extraction import draft_report
from app.ai.keys import AiActor
from app.config import settings
from app.parts.prefill import item_key, item_source
from app.reports.schema import (
    CoverPageInfo,
    DamageSummaryItem,
    InsuranceDetails,
    SecurityIncidentDraft,
    VehicleInfo,
)
from app.reports.taxonomy import (
    BODY_TYPES,
    CANONICAL_DAMAGE_TYPES,
    CANONICAL_PARTS,
    CANONICAL_SEVERITIES,
    OTHER_PART,
    UNDETERMINED_SUFFIX,
    body_type_for,
    split_side,
    unsided_part,
)


@dataclass
class DraftResult:
    draft: SecurityIncidentDraft
    summary_text: str
    # What the AI itself said, as a dict, before the template's typed facts
    # were merged in: kept on the case as Report.ai_draft, so a typed plate
    # or date is never shown as "AI-read" (GET /reports/{id} ai_read).
    ai_draft: Optional[dict] = None
    # The parts this redraft added from photos sent in review, as the
    # summary's "New from your photos" line names them (summarize): Telegram
    # keeps the line when it edits the summary after a tap.
    new_from_photos: list = field(default_factory=list)
    # settings.telegram_plate_from_words on (F4): the plate the reporter's
    # own typed messages give by F4's rules alone (build_draft: not the
    # AI's value, not a caption), else None -- the Telegram plate check's
    # (check_plate) and the chat's "Plate set to" line (review of #139).
    words_plate: Optional[str] = None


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


_OTHER_KEY = f"{OTHER_PART}: "
# Words of a part's name that don't say which part it is ("Left Front
# Door" is named by "door"), for _named.
_PLACE_WORDS = {"left", "right", "front", "rear", "side", "undetermined", "other", "not", "listed", "and", "the", "of"}
# Where on the car, and the opposite place: "the rear bumper" doesn't name
# the Front Bumper (_named).
_OPPOSITE = {"front": "rear", "rear": "front", "left": "right", "right": "left"}
# Not part of an unlisted part's name for comparing two of them: "cover of
# the tow hook" is the "tow hook cover".
_FILLER = {"the", "a", "an", "of"}
# The reporter SETTING the overall severity (second review L2), not a
# question about it ("what does the severity mean?") nor a part's own ("the
# door severity is minor"): "severity should be minor", "Severity: moderate",
# "the overall severity is minor", "change the severity to minor", "it's
# severe", or a message that is only a level ("Moderate").
_LEVEL = r"(?:minor|moderate|severe)\b"
_LEVEL_SET = re.compile(
    r"(?:^|[.;,!?])\s*(?:the\s+)?(?:overall\s+)?severity(?:\s+level)?\s*(?:is|should\s+be|must\s+be|=|:)\s*" + _LEVEL
    + r"|\boverall\s+severity(?:\s+level)?\s*(?:is|should\s+be|must\s+be|=|:)\s*" + _LEVEL
    + r"|\b(?:change|set|make|put)\s+(?:the\s+)?(?:overall\s+)?severity(?:\s+level)?\s+(?:to|as)\s+(?:be\s+)?" + _LEVEL
    + r"|\b(?:it(?:'|\u2019)?s|it\s+is|make\s+it|set\s+it\s+to|change\s+it\s+to)\s+" + _LEVEL
    + r"|^\W*(?:minor|moderate|severe)\W*$",
    re.IGNORECASE | re.MULTILINE,
)
# Words that take a part off the list, in the clause that names it (_said_out,
# second review M2, third review M2/L1, round 4 L2): "not hit", "no dent", "the
# scratch is old", "already like that", "from before", "ignore the bonnet",
# "wrong part", "remove it from the report"; Malay "tak rosak", "tak kena",
# "xde/takde/tiada", "takpe", "lama", "sedia ada", "buang", "bukan". Not
# workshop talk ("needs to be removed for repair", "take it off to
# check"), "bukan sahaja" (not only), or a word merely ending in "nt"
# ("paint damaged", "mount broken"). A message that only mentions a part
# ("same as the bumper") never took it out, whatever the re-read did.
_HURT = r"(?:damage[ds]?|dent(?:s|ed)?|scratch(?:es|ed)?|crack(?:s|ed)?|marks?|scuffs?|kemek|calar|rosak|retak|pecah|remuk)"
_NOT = r"\b(?:not|never|(?:is|was|are|were|has|have|had|do|does|did)n['\u2019]?t)\s+(?:been\s+|really\s+|even\s+)?"
_OUT_WORDS = re.compile(
    _NOT + r"(?:hit|affected|involved|touched|part\s+of)\b"
    r"|\bundamaged\b|\bno\s+(?:\w+\s+){0,2}" + _HURT + r"\b|\bnothing\s+wrong\b"
    r"|\b(?:is|was|are|were)\s+(?:\w+\s+)?old\b(?!\s+(?:model|car|type|version|make)\b)|\bold\s+" + _HURT + r"\b"
    r"|(?<!not )\bfrom\s+before\b|\balready\s+(?:there|like\s+(?:that|this)|damaged|before)\b"
    r"|\bpre-?existing\b|\bexisting\s+" + _HURT + r"\b"
    r"|\bignore\b(?!\s+(?:my|that|this|the\s+(?:last|previous))\b)|\bwrong\s+part\b(?!\s+(?:number|no|code)\b)"
    r"|\b(?:remove|delete)\b(?!\s+(?:\w+\s+){0,4}(?:to|for)\s+(?:repair|check|fix|paint|replace|access|inspect))"
    r"|\b(?:removed|deleted|taken\s+(?:out|off))\s+(?:from|off)\s+(?:the\s+)?(?:list|report|draft)\b"
    r"|\btake\s+(?:\w+\s+){0,3}(?:out|off)\s+(?:of\s+)?(?:the\s+)?(?:list|report|draft)\b"
    r"|\b(?:tak|tidak|x)\s+(?:kena|apa)\b|\b(?:takpe|takpa|xpe|xpa)\b"
    r"|\b(?:tiada|takde|takda|xde|xda|tade|tak\s+de|tak\s+da|(?:tak|tidak|x)\s+ada)\s+(?:\w+\s+)?"
    r"(?:rosak|calar|kemek|kesan|kerosakan|masalah|apa)\b"
    r"|\b(?:kerosakan|rosak|calar|kemek|retak|pecah|kesan)\s+lama\b"
    r"|\b(?:dah\s+)?lama\s+(?:dah\s+)?(?:rosak|calar|kemek|retak|pecah)\b"
    r"|\bsedia\s+ada\b|\b(?:buang|keluarkan|padam)\b",
    re.IGNORECASE,
)
# "Not damaged", "not broken", Malay "tak rosak", "bukan calar", a bare
# "bukan": out only when the clause has no other damage word -- "the mirror
# is cracked not broken", "bumper kemek bukan calar" say what the damage IS
# (round 4 L2). Not "bukan sahaja/saja/hanya" (not only), nor "bukan ok"
# (not ok: damaged, PR #122 round 4 L2).
_NEGATED_HURT = re.compile(
    _NOT + r"(?:damaged|broken)\b"
    r"|\b(?:tak|tidak|x|bukan)\s+(?:rosak|calar|kemek|pecah|retak)\b"
    r"|\bbukan\b(?!\s+(?:sahaja|saja|hanya|setakat|sekadar|ok|okay|fine|elok|baik)\b)",
    re.IGNORECASE,
)
# "Buang bumper lama, ganti baru" (take the old one off, fit a new one) is a
# replacement; "plate tak kena, patut ..." (not right, should be) a
# correction of something else: read with the whole message (round 4 L2).
_REPLACING = re.compile(r"\b(?:ganti|tukar|replace[sd]?|baru)\b", re.IGNORECASE)
_SHOULD_BE = re.compile(r"\b(?:patut|sepatutnya|should)\b", re.IGNORECASE)
# "Fine", "ok", "intact", Malay "elok": out only in a clause with no damage
# word ("bumper dented ok", "the bumper is ok and the bonnet is dented" are
# not), and not "ok to repair", "lebih elok tukar" (better to replace), nor
# negated (_fine_said).
_FINE_WORDS = re.compile(r"\b(?:fine|ok|okay|alright|intact|elok)\b"
                         r"(?!\s+(?:to\b|tukar|ganti|repair|replace|baiki))", re.IGNORECASE)
# A negation (or "lebih", better) right before a fine word, one word between
# at most: "not fine", "not really fine", "never fine", "tak berapa ok",
# "bukan ok", "x ok", "isn't fine" (PR #122 rounds 3 and 4: "the rear bumper
# is not fine, it is dented" said it was out).
_FINE_NEGATED = re.compile(r"(?:\b(?:not|never|tak|tidak|bukan|x|lebih|kurang)|n['’]t)\s+(?:[\w'’]+\s+)?$",
                           re.IGNORECASE)
_HURT_WORD = re.compile(r"\b" + _HURT + r"\b|\b(?:broken|bent|torn|hit)\b", re.IGNORECASE)


def _fine_said(clause: str) -> bool:
    """Whether the clause has a fine word (_FINE_WORDS) not negated
    (_FINE_NEGATED), spaces run together first ("not  fine")."""
    clause = re.sub(r"[ \t]+", " ", clause or "")
    return any(not _FINE_NEGATED.search(clause[:match.start()]) for match in _FINE_WORDS.finditer(clause))


def _says_out(clause: str, words: str) -> bool:
    """Whether a clause carries a removal cue (_OUT_WORDS, _NEGATED_HURT,
    _FINE_WORDS, as their notes say); words: the whole message."""
    for match in _OUT_WORDS.finditer(clause):
        cue = match.group(0).lower()
        if cue.split()[0] in ("buang", "keluarkan", "padam") and _REPLACING.search(words):
            continue
        if re.match(r"(?:tak|tidak|x)\s+kena", cue) and _SHOULD_BE.search(words):
            continue
        return True
    for match in _NEGATED_HURT.finditer(clause):
        if not _HURT_WORD.search(clause[:match.start()] + " " + clause[match.end():]):
            return True
    return bool(_fine_said(clause) and not _HURT_WORD.search(clause))


_CLAUSES = re.compile(r"[.;,!?\n]|\b(?:but|however|tapi|tetapi|cuma|manakala)\b", re.IGNORECASE)
# "ok, ..." / "ok the bumper is dented": an "ok" that starts a clause is the
# reporter's, not the part's.
_LEADING_OK = re.compile(r"^\W*(?:ok|okay|alright)\b", re.IGNORECASE)
# A side the reporter stated, read as left or right (second review L3): the
# side words the code already maps (parts/history.side_of,
# parts/library._SIDE_TOKEN): left/right, LH/RH, LHS/RHS, L/H, R/H,
# nearside/offside (Malaysia drives on the left: the near side is the left);
# and, for this reader only, Malay kiri (left) and kanan (right) as whole
# words, after a place word too ("sebelah kiri", "pintu kiri", "depan
# kanan") -- not in side_of/_SIDE_TOKEN, which other features match parts by.
# Not "driver side"/"passenger side": an imported left-hand-drive car's
# driver side is the left, so they're ambiguous. Both sides named ("Left/
# Right", "kiri/kanan") is no side stated (third review L2).
_LEFT_SIDE = re.compile(r"\b(?:left|l\.?h\.?s?\.?|l/h|near-?side|n/s|kiri)(?!\w)", re.IGNORECASE)
_RIGHT_SIDE = re.compile(r"\b(?:right|r\.?h\.?s?\.?|r/h|off-?side|o/s|kanan)(?!\w)", re.IGNORECASE)


def _stated_side(side: Optional[str]) -> Optional[str]:
    """The reporter's stated side as "left" / "right" ("Right side", "RHS",
    "L/H", "sebelah kiri" ...); None for front, rear, both, none, or a word
    with no mapping ("driver side")."""
    left, right = bool(_LEFT_SIDE.search(side or "")), bool(_RIGHT_SIDE.search(side or ""))
    if left == right:
        return None
    return "left" if left else "right"


def _words(text: Optional[str]) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _other_words(name: str) -> list[str]:
    """An unlisted part's name for comparing: its words without the/of, each
    a crude singular ("mud flaps" -> mud flap)."""
    words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in _FILLER]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words]


def _same_other(a: str, b: str) -> bool:
    """Two unlisted parts' names are one part (second review L1): the same
    words (a plural or a joining space apart too: "mud flap" / "mud flaps",
    "mudguard" / "mud guard", third review L5), or one name's words all in
    the other's, ending in the same word ("rear air vent" / "rear bumper air
    vent"). Not two names a word apart: "rear wiper arm" / "rear wiper
    blade", "front" / "rear tow hook cover", "bumper" / "bumper lip" (a
    different last word: a different thing)."""
    wa, wb = _other_words(a), _other_words(b)
    if not wa or not wb:
        return False
    if set(wa) == set(wb) or "".join(wa) == "".join(wb):
        return True
    small, big = sorted((wa, wb), key=lambda words: len(set(words)))
    return set(small) <= set(big) and small[-1] == big[-1]


def _other_side(key: Optional[str]) -> Optional[str]:
    """"Right Front Door" -> "Left Front Door"; None for a part with no side."""
    base, side = split_side(key or "")
    flip = {"Left": "Right", "Right": "Left"}.get(side or "")
    return f"{flip} {base}" if flip else None


def _same_part(a: Optional[str], b: Optional[str], *, one_side: bool = False) -> bool:
    """Whether two damage items' keys (prefill.item_key) are one part of
    the car, as a redraft for new photos sees it: the same name; a sided
    part and its "(side undetermined)" twin; two unlisted parts by their
    names (_same_other); and, only when one_side (the reporter stated Left
    or Right: the photo can't be trusted for the side), the same part on
    the other side ("Left Front Door" / "Right Front Door"). With no side
    stated, or Front or Rear, a left and a right part are two parts: a
    front impact's two headlamps (second review M1)."""
    if not a or not b:
        return False
    if a == b:
        return True
    if a.startswith(_OTHER_KEY) or b.startswith(_OTHER_KEY):
        if not (a.startswith(_OTHER_KEY) and b.startswith(_OTHER_KEY)):
            return False
        return _same_other(a[len(_OTHER_KEY):], b[len(_OTHER_KEY):])
    if a.endswith(UNDETERMINED_SUFFIX) or b.endswith(UNDETERMINED_SUFFIX):
        twin = unsided_part(a)
        return twin is not None and twin == unsided_part(b)
    return one_side and split_side(a)[0] == split_side(b)[0]


# The reporter's Malay words for _named, as the English a part's name has:
# "bonet", "pintu depan kiri" (the place words come after the part).
_MALAY_WORDS = {"bonet": "bonnet", "pintu": "door", "depan": "front", "hadapan": "front", "belakang": "rear",
                "kiri": "left", "kanan": "right"}
# Words between a part and the place words after it: "the door on the right".
_PLACE_JOINS = {"on", "the", "at", "sebelah", "side", "hand", "a"}
# Words between "not"/"no"/"bukan" and the part it takes out: "not the bonnet".
_NOT_JOINS = {"the", "a", "an", "this", "that", "my", "any", "side"}


# The words that make a "bonnet" the boot lid (_tokens): "rear bonnet",
# "back bonnet", "bonet belakang".
_REAR_WORDS = {"rear", "back"}
# A place word followed by one of these is not where the part is: "the door
# right after the crash".
_NOT_A_PLACE_AFTER = {"after", "away", "now", "there", "here", "before", "behind", "into", "through"}


def _tokens(words: Optional[str]) -> list[str]:
    """The words, lower case and Malay ones in English, with punctuation
    kept as its own token: it ends a place word's reach. A hyphenated word
    is split when its pieces are all place words ("front-left",
    "kiri-depan") or none are ("wing-mirror", "tail-lamp" name the part:
    round 5 L2); one that mixes them stays one word ("rear-ended" is no
    place). A "rear bonnet" / "bonet belakang" (Malaysian for the boot lid)
    is the boot lid, never the Bonnet (PR #122 round 2, M4)."""
    out: list[str] = []
    for found in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*|[.,;:!?()]", (words or "").lower()):
        pieces = [_MALAY_WORDS.get(piece, piece) for piece in found.split("-")]
        places = [piece in _OPPOSITE for piece in pieces]
        out.extend(pieces if all(places) or not any(places) else [found])
    for i, token in enumerate(out):
        if token != "bonnet":
            continue
        if i > 0 and out[i - 1] in _REAR_WORDS:
            out[i - 1:i + 1] = ["boot", "lid"]
        elif i + 1 < len(out) and out[i + 1] in _REAR_WORDS \
                and not (i + 2 < len(out) and out[i + 2] in _PART_WORDS):  # not "bonnet rear bumper"
            out[i:i + 2] = ["boot", "lid"]
    return out


def _mentions(key: Optional[str], tokens: list[str]) -> list[int]:
    """Where the words name the part: a word of its name other than where
    it is ("the bonnet", "the door") -- not where the place words around it
    are the opposite of the part's own ("the rear bumper", "the door on the
    right", "bumper belakang" are not the Front Bumper / Left door: second
    review L5, third review L1)."""
    if not key:
        return []
    name = key[len(_OTHER_KEY):] if key.startswith(_OTHER_KEY) else key
    own = _words(name)
    core = own - _PLACE_WORDS
    found = []
    for i, token in enumerate(tokens):
        if token not in core:
            continue
        said = set()
        j = i - 1
        while j >= 0 and (tokens[j] in _OPPOSITE or tokens[j] in core or tokens[j] == "side"):
            said.add(tokens[j])
            j -= 1
        k = i + 1
        while k < len(tokens) and k <= i + 4 and (tokens[k] in _OPPOSITE or tokens[k] in core
                                                   or tokens[k] in _PLACE_JOINS):
            if k + 1 < len(tokens) and tokens[k + 1] in _NOT_A_PLACE_AFTER:
                break
            said.add(tokens[k])
            k += 1
        if not any(_OPPOSITE.get(word) in own for word in said):
            found.append(i)
    return found


def _named(key: Optional[str], words: str) -> bool:
    """Whether the reporter's words name the part (_mentions)."""
    return bool(_mentions(key, _tokens(words)))


def _said_out(key: Optional[str], words: str) -> bool:
    """Whether the reporter's words take the part off the list: a clause of
    them that names it (_mentions) says it's out (_OUT_WORDS; "fine"/"ok"
    only with no damage word in the clause), or puts "not"/"no"/"bukan"
    right before its name ("not the bonnet", "no bonnet"). "The bumper is
    fine now, door also scratched" takes the bumper out; "door also
    scratched, same as the bumper" doesn't."""
    for clause in _CLAUSES.split(words or ""):
        clause = _LEADING_OK.sub("", clause)
        tokens = _tokens(clause)
        at = _mentions(key, tokens)
        if not at:
            continue
        if _says_out(clause, words):
            return True
        # "not the bonnet", "no bonnet" -- not "no the bumper is dented"
        # (a "no," with no comma: the clause says it IS damaged).
        for i in at:
            j = i - 1
            while j >= 0 and tokens[j] in _NOT_JOINS | set(_OPPOSITE):
                j -= 1
            if j >= 0 and tokens[j] in ("not", "no", "bukan") and not _HURT_WORD.search(clause):
                return True
    return False


def _photo_numbers(reference: Optional[str]) -> list[int]:
    """The photos a photo_reference names: "P04" -> [4], "P02, P05" -> [2, 5]."""
    return [int(n) for n in re.findall(r"\bP(\d+)\b", reference or "", re.IGNORECASE)]


def _carry_over_damage(
    draft: SecurityIncidentDraft, previous: SecurityIncidentDraft, new_words: str,
    new_photos_from: Optional[int] = None, taken_out: frozenset | set = frozenset(), *,
    reporter_side: Optional[str] = None, level_said: bool = False, gone: frozenset | set = frozenset(),
    added_out: Optional[list] = None, tapped: dict | frozenset | set = frozenset(), keep_unnamed: bool = False,
) -> SecurityIncidentDraft:
    """Keeps the photo-derived findings, and the reporter's own edits to
    them, stable across a redraft.

    Every redraft is a fresh model call, and on a real filing a time-only
    correction ("16:45 not 08:00") turned two parts with photo references,
    bounding boxes and confidence into one part with none of them, and
    moved the severity from Moderate to Severe. Reproduced 3 of 3 locally.

    The rule, by what is new since the draft under review was made
    (new_words: the reporter's messages since then; new_photos_from: how
    many photos it was made from, when photos were added since -- an
    album, a photo or image files in review; None when none were):

    * a part the reporter's damage words took off the list (taken_out)
      stays off whatever a re-read says -- on any redraft, a side tap's
      included -- unless these words name it again ("also the bonnet is
      scratched after all"), their latest word on it not that it's out
      ("the rear bumper is fine" again keeps it off: PR #122 round 2, now
      that words alone no longer take off a part the re-read lists); one
      the reporter took off with a tap (tapped: a Yes to "Take ... off the
      list?") never comes back on words: words that seem to put it back
      make the chat ask (build_draft's return asks), and only a Yes or an
      Undo puts it back (put_back: PR #122 round 4, H1). A part held off
      (one the re-read names only in damaged_parts too: round 6 L3) leaves
      damaged_parts too, and unless the reporter set a level the overall
      severity no longer counts it -- with no part left it stays the draft
      under review's (round 6 L1); otherwise it comes down to the most
      severe part left, never up, only when a held part was at or above it
      (round 6 L2) -- on every path below (round 5 M1);
    * words about the damage: the model's revised list stands, and only
      metadata it left blank is filled from the matching previous item --
      with keep_unnamed (settings.telegram_keep_unnamed_parts on: F6), a
      part the words don't name never disappears (_keep_unnamed_parts);
    * otherwise the previous findings are carried over whole -- they hold
      the reporter's own damage edits -- and, when photos were added, a part
      the read saw in one of the NEW photos (its photo_reference) is added:
      what the new photos show. Not one seen only in the old photos (a
      re-read's noise), not one that was on the list and went after the
      reporter's words named it or swapped its side (gone: whatever the
      words were -- "the scratch is old", "it's the left door, not the
      right one" -- only words put it back; third review M2/M3, round 4
      L1), and not one the list already has under another
      name (_same_part): a "(side undetermined)" part the new photo places
      on a side is placed in place, unless that contradicts the side the
      reporter stated (a second side the photo shows is then a part of its
      own); the other side of a listed part is added only when the reporter
      stated no side, or Front or Rear (a front impact's two headlamps) --
      once they stated Left or Right, a part on the other side is the photo
      misread. A part the read gives no photo for is not added (second
      review L4, decided: the prompt asks for a reference only when the
      model can tell, and it may be an old photo's). When parts are added,
      the overall severity rises to the most severe part on the list, never
      past it (the read's own overall label is not used) -- or, once the
      reporter set a level themselves (level_said), to the most severe part
      added: their level stands for the parts they had seen, and never ends
      below a new one. The parts added go in added_out, for the chat to say
      ("New from your photos: ...").

    Until 2026-12-11 only the reporter's LAST message counted and new
    photos didn't: once a correction had been typed, the damage only the
    photos added after it showed never reached the draft, and a damage edit
    whose redraft failed was lost to the next correction.
    """
    taken = [key for key in taken_out if key]

    def held_off(key: Optional[str]) -> bool:
        # A removal is of that part only: the left headlamp taken out doesn't
        # keep the right one off (_same_part without one_side).
        if not any(_same_part(key, out) for out in taken):
            return False
        if any(_same_part(key, out) for out in tapped):
            return True
        return not (_named(key, new_words) and not _last_said_out(key, new_words.split("\n")))

    held = [item for item in draft.damage_summary or [] if held_off(item_key(item.model_dump()))]
    draft.damage_summary = [item for item in draft.damage_summary or [] if not any(item is out for out in held)]
    held_parts = {item.part for item in held}
    # A held part the re-read names only in damaged_parts is held too (round
    # 6 L3); its severity is the one it had when a tap took it off, if one
    # did (unknown otherwise).
    listed_names = {item.part for item in draft.damage_summary}
    named_only = [part for part in draft.damaged_parts or []
                  if part not in listed_names and part not in held_parts and held_off(part)]
    records = tapped if isinstance(tapped, dict) else {}

    def tap_rank(part: Optional[str]) -> int:
        # The severity the part had when a tap took it off; -1 if none did.
        return max((_severity_rank((record.get("item") or {}).get("severity")) for key, record in records.items()
                    if _same_part(part, key)), default=-1)

    # A held part ranks by the higher of the re-read's severity and its tap
    # record's (round 7 L1): a re-read that rates a tapped-off part lower, or
    # not at all, but keeps a high overall must not leave the overall above
    # every part still listed.
    held_ranks = [max(_severity_rank(item.severity), tap_rank(item_key(item.model_dump()))) for item in held] + [
        tap_rank(part) for part in named_only
    ]

    def clear_held(result: SecurityIncidentDraft) -> SecurityIncidentDraft:
        # A part held off is out of the names too (PR #122 round 5 M1), and
        # unless the reporter set a level, the overall severity no longer
        # counts it: with no part left, it stays the draft under review's,
        # never the re-read's (round 6 L1); otherwise down to the most severe
        # part left, never up, as take_off -- only when a held part could
        # have set it (its severity at or above the overall: round 6 L2), so
        # a re-read listing a removed, lesser part again leaves the AI's own
        # overall alone.
        if not (held or named_only):
            return result
        left = {item.part for item in result.damage_summary or []}
        result.damaged_parts = [part for part in result.damaged_parts or []
                                if part in left or not (part in held_parts or held_off(part))]
        if level_said:
            return result
        if not result.damage_summary:
            result.severity_level = previous.severity_level
        elif max(held_ranks) >= _severity_rank(result.severity_level):
            _lower_severity(result)
        return result

    if not previous.damage_summary:
        return clear_held(draft)
    if not edit_mentions_damage(new_words):
        kept = [item.model_copy(deep=True) for item in previous.damage_summary]
        parts = list(previous.damaged_parts or []) or [i.part for i in previous.damage_summary]
        added = []
        stated = _stated_side(reporter_side)
        for item in draft.damage_summary if new_photos_from is not None else []:
            if not any(n > new_photos_from for n in _photo_numbers(item.photo_reference)):
                continue
            key = item_key(item.model_dump())
            if any(_same_part(key, was) for was in gone):
                continue
            twin = next((k for k in kept if _same_part(item_key(k.model_dump()), key, one_side=stated is not None)),
                        None)
            if twin is None:
                if key is not None:
                    added.append(item)
                    kept.append(item)
                    if item.part not in parts:
                        parts.append(item.part)
                continue
            side = split_side(item.part or "")[1]
            if (twin.part or "").endswith(UNDETERMINED_SUFFIX) and side \
                    and not (stated is not None and stated != side.lower()):
                was = twin.part
                twin.part = item.part
                twin.side_inferred = item.side_inferred
                for field_name in ("damage_type", "severity", "ai_confidence", "remarks"):
                    if getattr(twin, field_name) in (None, "", []):
                        setattr(twin, field_name, getattr(item, field_name))
                if not twin.photo_reference:  # a box goes with its own photo
                    twin.photo_reference, twin.bbox_2d = item.photo_reference, item.bbox_2d
                parts = [item.part if p == was else p for p in parts]
        draft.damage_summary = kept
        draft.damaged_parts = parts
        if previous.severity_level:
            draft.severity_level = previous.severity_level
        if added:
            top = max(_severity_rank(i.severity) for i in (added if level_said else kept))
            if top > _severity_rank(draft.severity_level):
                draft.severity_level = CANONICAL_SEVERITIES[top]
        if added_out is not None:
            added_out.extend(added)
        return clear_held(draft)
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
    if keep_unnamed:
        _keep_unnamed_parts(draft, previous, new_words, held_off=held_off, gone=gone, level_said=level_said)
    return clear_held(draft)


# Words that may say the parts they name are the only ones, or speak of the
# other parts at all (round 1 M2, round 2 M3): "only the boot lid", "nothing
# else", "the rest are old damage", "the other parts are not damaged", "the
# others are fine", "other damage is old", "boot lid dented, that's all",
# "lain-lain ok", "semua lain tak rosak", "selain tu ok", "kecuali", "bonet
# je", "sahaja". Any "other(s)", "rest", "lain" counts: with them, no part
# the re-read left out comes back (_keep_unnamed_parts) -- its list stands,
# as with the switch off -- the safe side when in doubt.
_ONLY_THOSE = re.compile(
    r"\b(?:only|solely|just\s+(?:the|this|that|my|a|an)|nothing\s+(?:else|more)|no\s+more|none\s+of\s+the"
    r"|others?|rest|remaining|everything\s+else|anything\s+else|apart\s+from|except|besides"
    r"|that['’]?s\s+(?:all|it)|that\s+is\s+(?:all|it)|all\s+(?:good|fine|ok|okay)"
    r"|selain|kecuali|sahaja|saja|aje|je|jer|hanya|cuma|lain(?:-lain|2)?|semua\s+(?:ok|okay|elok|baik|tak|tidak))\b",
    re.IGNORECASE,
)
# Names reporters use for a part that the price book's wording rules
# (parts/history._FAMILY_RULES, read as intake/sorter_hints reads a note:
# "tailgate", "back door" -> Boot Lid, "hood" -> Bonnet) don't have, for
# _named_any only (round 1 M2).
_MORE_PART_NAMES = (
    (re.compile(r"\bhead\s?-?lights?\b|\blampu\s+(?:depan|hadapan|besar)\b", re.IGNORECASE), "Headlamp"),
    (re.compile(r"\btail\s?-?lights?\b|\brear\s+lights?\b|\blampu\s+belakang\b", re.IGNORECASE), "Tail Lamp"),
    (re.compile(r"\bfog\s?-?lights?\b|\blampu\s+kabus\b", re.IGNORECASE), "Fog Lamp"),
    # Trial prep M3: "cermin sisi", "spion" ("side mirror" is the price
    # book's own); not "cermin depan" / "belakang" (a windscreen), "cermin
    # tingkap" / "pintu" (a window: review of #126 L1).
    (re.compile(r"\bcermin\b(?!\s+(?:depan|hadapan|belakang|tingkap|pintu)\b)(?:\s+sisi\b)?|\bspion\b"
                r"|\bside\s+mirrors?\b", re.IGNORECASE), "Wing Mirror"),
)
# Words pointing to parts by a photo, a side or an area -- "photo 3", "P04",
# "the left side", "kiri", "belakang" -- in a clause that calls what they
# point to old, fine or not damaged (trial prep M3: "photo 3 damage is old,
# not from this accident", "the damage on the left side is old", "the
# reflector thing on the left is fine", "cermin sisi tak rosak"). With one,
# no part the re-read left out comes back (_keep_unnamed_parts): which
# parts the words mean is unclear, so the re-read's list stands.
_PHOTO_NUMBER = r"\b(?:photos?|pics?|pictures?|gambar|foto|images?|img)\s*(?:no\.?\s*|#\s*)?\d+\b|\bP\d{1,2}\b"
_POINTED_AT = re.compile(
    _PHOTO_NUMBER + r"|\b(?:left|right|kiri|kanan|front|rear|depan|belakang|hadapan|side|sides|sisi|area|bahagian)\b",
    re.IGNORECASE,
)
_SAID_FINE_OR_OLD = re.compile(
    r"\b(?:old|lama|ok|okay|fine|good|alright|undamaged|intact|elok|baik|existing|previous|pre-?existing"
    r"|not\s+(?:damaged|from\s+this|new)|no\s+damage|(?:tak|tidak|x|takde|tiada)\s+(?:rosak|apa)"
    r"|bukan\s+(?:baru|dari))\b",
    re.IGNORECASE,
)
_CLAUSE_MARK = re.compile(r"[.,;!?\n]|\b(?:and|but|dan|tapi|tetapi)\b", re.IGNORECASE)
# A side word that is part of a part's name ("rear bumper", "left door",
# "cermin sisi") points to no side (review of #126 L1) -- only a name the
# naming rules know (_without_known_part_names): "cermin depan", "tayar
# depan", "front glass", "left mudguard" still point to a side, so after
# "ok" or "old" nothing comes back (second review of #126).
_PART_WITH_SIDE = re.compile(
    r"\b(?:left|right|front|rear|side)(?:[\s-]+(?:hand|front|rear|side))?\s+(?:bumper|door|fender|wing|mirror"
    r"|head\s?-?(?:lamp|light)|tail\s?-?(?:lamp|light)|fog\s?-?(?:lamp|light)|lamp|light|quarter|panel|windscreen"
    r"|windshield|glass|window|wheel|tyre|tire|rim|skirt|sill|grille|bonnet|hood|pillar|spoiler|guard|mudguard"
    r"|arch|garnish|handle|reflector|apron|valance|absorber|cover|step|bar|bracket|member)s?\b"
    r"|\b(?:bumper|pintu|lampu|cermin|tayar|rim|fender|spakbor|kaca|tingkap|roda|bonet|panel)"
    r"\s+(?:depan|hadapan|belakang|kiri|kanan|sisi)\b",
    re.IGNORECASE,
)
# Courtesy words opening a message ("ok the rear bumper crack is longer",
# "good morning ...", "ok boss ...") or closing it: not what it says of the
# parts (review of #126 L1). A closing one counts unless its clause speaks
# of damage (_DAMAGE_SAID) and no "is" / "looks" / "masih" comes before it:
# "the left side ok", "the left side is ok" still call the side fine.
_OPENING_COURTESY = re.compile(
    r"^\W*(?:(?:ok(?:ay|ey)?|good(?:\s+(?:morning|afternoon|evening|day))?|morning|boss|bro|sir|hi|hello)\b\W*)+",
    re.IGNORECASE,
)
_CLOSING_COURTESY = re.compile(r"(?:\W+(?:ok(?:ay|ey)?|good|boss|bro|sir|tq|thanks))+\W*$", re.IGNORECASE)
_DAMAGE_SAID = re.compile(
    r"\b(?:dent(?:s|ed)?|crack(?:s|ed)?|scratch(?:es|ed)?|scrap(?:e|es|ed)|broken|bent|torn|chipped|deep(?:er)?"
    r"|bigger|longer|larger|wider|worse|kemek|pecah|calar|retak|remuk|teruk|bengkok|koyak)\b",
    re.IGNORECASE,
)
_LINKING_BEFORE = re.compile(r"\b(?:is|are|was|were|be|been|looks?|seems?|still|all|semua|nampak|masih|dah"
                             r"|memang|tetap)\W*$", re.IGNORECASE)


def _without_courtesy(line: str) -> str:
    """The line without the courtesy words opening it, nor those closing it
    after words about the damage (_OPENING_COURTESY, _CLOSING_COURTESY)."""
    line = _OPENING_COURTESY.sub("", line)
    closing = _CLOSING_COURTESY.search(line)
    if closing:
        head = line[:closing.start()]
        if _DAMAGE_SAID.search(_CLAUSE_MARK.split(head)[-1]) and not _LINKING_BEFORE.search(head):
            return head
    return line


def _without_known_part_names(clause: str) -> str:
    """The clause without the parts' names with a side word in them
    (_PART_WITH_SIDE) that _named_any's rules know as a part ("rear
    bumper", "left door"); a name they don't know stays ("cermin depan",
    "front glass": second review of #126)."""
    from app.intake.sorter_hints import _RULES

    def known(found: re.Match) -> str:
        return " " if any(rule.search(found.group(0)) for rule, _family in (*_RULES, *_MORE_PART_NAMES)) \
            else found.group(0)

    return _PART_WITH_SIDE.sub(known, clause)


def _points_at_fine(words: str) -> bool:
    """Whether a clause of the words points to parts by a photo, a side or
    an area and calls them old, fine or not damaged (_POINTED_AT,
    _SAID_FINE_OR_OLD: trial prep M3) -- not by the courtesy words opening
    or closing a message (_without_courtesy), nor by a side word in a
    part's name the naming rules know (_without_known_part_names: review of
    #126 L1)."""
    return any(_POINTED_AT.search(_without_known_part_names(clause)) and _SAID_FINE_OR_OLD.search(clause)
               for line in (words or "").split("\n") for clause in _CLAUSE_MARK.split(_without_courtesy(line)))


def _named_any(key: Optional[str], words: str) -> bool:
    """Whether the reporter's words name the part (_named), or name its
    family under another name (round 1 M2: "the tailgate", "the hood", "the
    headlight", "lampu depan kiri"): the price book's wording rules as
    intake/sorter_hints reads a note (its _RULES), and _MORE_PART_NAMES.
    Either side of a sided part's family counts: the safe way for
    _keep_unnamed_parts, which then leaves the part to the re-read."""
    if _named(key, words):
        return True
    if not key or key.startswith(_OTHER_KEY) or not (words or "").strip():
        return False
    from app.intake.sorter_hints import _RULES, same_component

    return any(rule.search(words) and same_component(family, key) for rule, family in (*_RULES, *_MORE_PART_NAMES))


def _keep_unnamed_parts(
    draft: SecurityIncidentDraft, previous: SecurityIncidentDraft, new_words: str,
    *, held_off, gone: frozenset | set = frozenset(), level_said: bool = False,
) -> None:
    """settings.telegram_keep_unnamed_parts on (F6, 14 Dec 2026): on a
    redraft after words about the damage, a part the words don't name never
    disappears. Every redraft is a fresh read, and on a real-case test
    (staging) a part the reporter never named went from the list on one
    damage message and came back two later (the engine undercover).

    A part on the draft under review that the re-read left out comes back,
    as it was and about where it was, unless the words name it under any of
    its names (_named_any: "the bonnet is not damaged", "the hood is fine",
    "the tailgate is not damaged"), speak of the parts they name as the only
    ones or of the other parts at all (_ONLY_THOSE: "only the boot lid is
    damaged, nothing else", "the others are fine" -- round 1 M2, round 2
    M3) or point to parts by a photo, side or area as old or fine
    (_points_at_fine: "photo 3 damage is old", "the left side is fine" --
    trial prep M3), it is held off (held_off: taken out by words or a tap), it went
    after earlier words (gone), or the re-read lists it under its other
    side, newly ("it's the left door, not the right one"). In doubt, the
    re-read's list stands, as with the switch off: a part never comes back
    unasked against the words.

    Only ever puts parts back (round 2 M3): a part the re-read adds stays,
    as with the switch off ("the trunk is dented too", a name this code
    doesn't know). Unless the reporter set a level (level_said), the overall
    severity goes up to a part put back above it. The Yes/No questions are
    as before: a part the words name is the re-read's, whatever this switch
    says."""
    if _ONLY_THOSE.search(new_words or "") or _points_at_fine(new_words):
        return
    before = [item_key(item.model_dump()) for item in previous.damage_summary or []]
    listed = [item_key(item.model_dump()) for item in draft.damage_summary or []]
    back = []
    for at, item in enumerate(previous.damage_summary or []):
        key = item_key(item.model_dump())
        if not key or any(_same_part(key, now) for now in listed) or _named_any(key, new_words) or held_off(key) \
                or any(_same_part(key, was) for was in gone) \
                or (_other_side(key) in listed and _other_side(key) not in before):
            continue
        back.append((at, item.model_copy(deep=True)))
    if not back:
        return
    kept = list(draft.damage_summary or [])
    for at, item in back:
        kept.insert(min(at, len(kept)), item)
    parts = list(draft.damaged_parts or [])
    parts += [item.part for _, item in back if item.part not in parts]
    draft.damage_summary = kept
    draft.damaged_parts = parts
    if level_said:
        return
    top = max(_severity_rank(item.severity) for _, item in back)
    if top > _severity_rank(draft.severity_level):
        draft.severity_level = CANONICAL_SEVERITIES[top]


def _last_said_out(key: Optional[str], messages: list[str]) -> bool:
    """Whether the reporter's latest word on the part takes it off the list:
    of the messages (oldest first), the last one that says it's out
    (_said_out) or names it (_named) decides. "The rear bumper is not
    damaged" takes it out; "actually the rear bumper is damaged" after it
    puts it back."""
    for words in reversed(messages):
        if _said_out(key, words):
            return True
        if _named(key, words):
            return False
    return False


# --- a part the model KEPT that the reporter's words say is out (_removal_asks)
#
# _said_out was written to confirm that a part the model dropped went
# because of the reporter's words; a misread there cost nothing while the
# model had to agree. A part the model KEPT is never taken off on words
# alone (PR #122 round 2, H1: "don't remove the rear bumper", "why remove
# the rear bumper", "the workshop will remove the rear bumper" each took it
# off). When the words FIRMLY say it's out (_firmly_out), the chat asks
# instead (channels/telegram.py: "Take Rear Bumper off the list?", Yes /
# No), and only a Yes takes it off (take_off). WhatsApp has no buttons:
# there the model's list stands, as before 2026-12-13.
#
# Not firmly out: a sentence that only corrects the kind of damage ("not
# damaged, just scratched", "bukan kemek, calar je"), qualifies it ("tak
# rosak teruk"), sets old damage beside new, makes an exception ("nothing
# wrong except the bumper"), asks ("is the bumper ok", "ok ke", "or not"),
# talks about a photo of it ("no rear bumper photo yet"), or says not to
# remove it, or that someone will ("don't remove", "jangan buang", "the
# workshop will remove"); and a part is named only by every word of its
# name ("the rear bumper" doesn't name the Rear Bumper Beam).

# Clauses for _firmly_out: _CLAUSES' and "and", "dan", "&", "tp" (Malay
# chat for "tapi"), so "the bumper was not hit and the bonnet is dented"
# is two.
_SEGMENTS = re.compile(r"[.;,!?\n&]|\b(?:but|however|tapi|tetapi|tp|cuma|manakala|and|dan)\b", re.IGNORECASE)
_EXCEPT = re.compile(r"\b(?:except|besides|apart\s+from|other\s+than|no\s+other|selain|kecuali)\b", re.IGNORECASE)
# Words that make "not damaged" a matter of degree or kind, not "out".
_QUALIFIER = re.compile(r"\b(?:much|badly|hard|too|as|very|teruk|sangat|just|only|je|jer|sahaja|saja|cuma|hanya"
                        r"|sikit|sedikit|slightly|little|bit)\b", re.IGNORECASE)
_OLD = re.compile(r"\b(?:old|lama|pre-?existing|from\s+before|sedia\s+ada|already)\b", re.IGNORECASE)
_NOW = re.compile(r"\b(?:now|new|baru|sekarang|latest)\b", re.IGNORECASE)
# Damage said about something, outside a negation of it: a fit problem too
# ("misaligned", "loose", "senget": round 2 L2).
_POSITIVE = re.compile(
    _HURT_WORD.pattern + r"|\b(?:paint|scrape[sd]?|scraping|chip(?:s|ped)?|grazed?|buckled|deformed|crumpled"
    r"|warped|bengkok|kopak|tercalar|terkemek|gores|lekuk|severe|moderate|minor|misaligned|misalignment|loose"
    r"|gaps?|senget|tercabut|pushed|shifted|dislodged|out\s+of\s+(?:line|place|shape))\b",
    re.IGNORECASE,
)
# A question with no "?" (round 2 H1/L2): "or not", a "-kah" word, "ke",
# "ah", "meh" or "kan" ending a clause ("rear bumper ok ke"), "ok tak",
# "rosak ke tak"; or a clause that opens with why / how / kenapa, or with
# is, can, should, do... and who or what ("is the rear bumper ok", "should
# I remove ...") -- not "can you remove ..." / "could you please delete
# ...", a request, nor "... and is not damaged".
_QUESTION = re.compile(
    r"\?|\bor\s+not\b|\b\w+kah\b|\b(?:ke|ah|meh|kan)\s*(?=[.,;!\n]|$)|\bke\s+(?:tak|tidak|x|belum)\b"
    r"|\b(?:ok|okay|fine|rosak|betul|elok|boleh|correct)\s+(?:tak|tidak|x)\s*(?=[.,;!\n]|$)",
    re.IGNORECASE,
)
_QUESTION_OPENER = re.compile(
    r"^\W*(?:why|how|adakah|kenapa|mengapa|apakah|(?:is|are|was|were|isn['’]?t|aren['’]?t|can|could|should|shall"
    r"|do|does|did|will|would)\s+(?:(?:you|u)\b(?!\s+(?:please\s+|pls\s+|kindly\s+)?(?:remove|delete|buang|take"
    r"|ignore)\b)|(?:i|we|it|this|that|these|those|the|there|they|my|our|your|a|an)\b))",
    re.IGNORECASE,
)
# Talk about a photo or a sticker of the part, not the part (round 2 L2):
# "no rear bumper photo yet", "ignore the rear bumper photo, it's blurry".
_PHOTO_TALK = re.compile(r"\b(?:photos?|pics?|pictures?|images?|gambar|foto|stickers?|videos?|screenshots?)\b",
                         re.IGNORECASE)
# The vehicle's plate number (the Vehicle Plate field), not the Front or
# Rear Number Plate part: "plate number ok, the time is wrong" (round 2 L3).
_PLATE_FIELD = re.compile(r"\bplate\s+(?:number|no)\b|\b(?:nombor|no)\.?\s+plat\b|\bregistration\b", re.IGNORECASE)
# The cue words that are a verb whose object must be the part: "remove the
# rear bumper", not "remove the sticker on the rear bumper photo".
_VERB_CUES = {"remove", "delete", "ignore", "buang", "keluarkan", "padam"}
_OBJECT_JOINS = _NOT_JOINS | set(_OPPOSITE) | {"please", "pls", "also", "juga", "tu", "itu", "ni", "ini"}
# A removal cue that is an instruction (remove, delete, take ... off the
# list, buang...), and the words that can come before it in a request: it
# opens its clause, after these or the part's own words ("please remove the
# rear bumper", "tolong buang bumper", "bumper belakang tu buang"), or says
# where from ("remove the rear bumper from the list").
_ORDER_CUES = _VERB_CUES | {"removed", "deleted", "taken", "take"}
# "take out the rear bumper", "take the rear bumper off" (round 3 L3): an
# order cue too, not one to repair or check something.
_TAKE_OUT = re.compile(r"\btake\s+(?:(?:out|off)\b|(?:\w+\s+){1,3}(?:out|off)\b)"
                       r"(?!.*\b(?:to|for)\s+(?:the\s+|a\s+)?(?:re)?(?:repair|check|fix|paint|spray|replace|access"
                       r"|inspect|servic|weld|straighten)\w*)", re.IGNORECASE)
# Clause separators kept (_shared_cue): "the rear bumper and boot lid are
# not damaged" says it of both (round 3 L3).
_SEGMENTS_KEPT = re.compile(r"([.;,!?\n&]|\b(?:but|however|tapi|tetapi|tp|cuma|manakala|and|dan)\b)", re.IGNORECASE)
_LIST_JOINS = {"and", "dan", "&", ","}
_MENTION_FILLER = _PLACE_WORDS | set(_OPPOSITE) | {"the", "a", "an", "my", "our", "also", "juga", "both", "tu", "ni"}
# Words that seem to put a part taken off by a tap back (_puts_back), so
# the chat asks: "put back / add back / bring back / keep the rear bumper",
# "masukkan balik", "undo" (_PUT_BACK, not after a negation in the clause,
# _NO_PUT_BACK: "don't put the rear bumper back", "jangan masukkan balik";
# "keep" not with off/out after it: "keep the rear bumper off the list");
# "don't remove / jangan buang it" (_DONT_REMOVE).
_PUT_BACK = re.compile(
    r"\b(?:put|add|bring|letak|masukkan|tambah)\s+(?:[\w'’]+\s+){0,3}?(?:back|balik|semula)\b"
    r"|\b(?:keep|kekalkan|restore|undo)\b(?!\s+in\s+mind)"
    r"(?!(?:\s+[\w'’]+){0,4}?\s+(?:off|out|away|removed|deleted|gone|dibuang|keluar)\b)",
    re.IGNORECASE,
)
_NO_PUT_BACK = re.compile(r"\b(?:don['’]?t|dont|do\s+not|does\s+not|doesn['’]?t|never|no\s+need|not|jangan|jgn|usah"
                          r"|(?:tak|tidak|x)\s+(?:payah|perlu|usah|nak|mahu|mau))\b", re.IGNORECASE)
_KEEP_OFF = re.compile(r"\b(?:keep|kekalkan|leave|biar(?:kan)?)\b(?:\s+[\w'’]+){0,4}?\s+(?:off|out|away|removed"
                       r"|deleted|gone|dibuang|keluar)\b", re.IGNORECASE)
_DONT_REMOVE = re.compile(
    r"\b(?:don['’]?t|do\s+not|dont|no\s+need\s+to|jangan|jgn|(?:tak|x)\s+(?:payah|perlu|usah)|usah)\s+(?:\w+\s+){0,2}?"
    r"(?:remove|delete|buang|take|padam|keluarkan)\b",
    re.IGNORECASE,
)
# Damage that was there before, not this accident's (_puts_back): "the
# rear bumper scratch was there before", "dented last year, not this
# accident", "calar lama", "dah ada dulu".
_OLD_DAMAGE = re.compile(
    r"\b(?:before|previous(?:ly)?|earlier|last\s+(?:year|month|week|time)|dulu|dahulu|sebelum(?:\s+ni|\s+ini)?"
    r"|dah\s+ada|memang\s+ada|not\s+(?:from\s+|in\s+|during\s+)?(?:this|the)\s+(?:accident|incident|case|claim))\b",
    re.IGNORECASE,
)
_COMMAND_OPENERS = {"please", "pls", "plz", "kindly", "can", "could", "you", "u", "tolong", "boleh", "also", "juga",
                    "then", "so", "ok", "okay", "sorry", "oh", "pun"}
_FROM_THE_LIST = re.compile(r"\b(?:from|off|out\s+of|dari|daripada)\s+(?:the\s+|this\s+)?(?:list|report|draft|senarai"
                            r"|laporan)\b", re.IGNORECASE)
# A word among the 3 before a removal cue that makes it no instruction of
# the reporter's (round 2 H1): don't (don, t) / do not / never / no need /
# jangan / tak payah / tak perlu remove; why (did you) remove; should /
# need to / have to / must / will / going to remove (workshop talk).
_NOT_AN_ORDER = {"don", "dont", "t", "not", "never", "no", "need", "needs", "jangan", "payah", "perlu", "usah",
                 "tak", "tidak", "why", "should", "shall", "have", "has", "had", "must", "will", "would", "going",
                 "gonna", "cannot", "won", "wont", "kena", "akan", "mesti", "if", "when", "before", "after", "later"}


def _core(key: Optional[str]) -> frozenset:
    """The words of a part's name that say which part it is (not where):
    "Left Rear Bumper Reflector" -> bumper, reflector."""
    name = (key or "")[len(_OTHER_KEY):] if (key or "").startswith(_OTHER_KEY) else (key or "")
    return frozenset(_words(name) - _PLACE_WORDS)


def _canonical_cores() -> list[frozenset]:
    from app.reports.taxonomy import CAR_MAP_PARTS

    return [core for core in {_core(name) for name in (*CANONICAL_PARTS, *CAR_MAP_PARTS)} if core]


_CANONICAL_CORES = _canonical_cores()
# Every word that names a part (_tokens: "bonnet rear bumper" is two parts,
# not a rear bonnet).
_PART_WORDS = frozenset().union(*_CANONICAL_CORES)


def _parts_named(listed: list[str], tokens: list[str]) -> list[str]:
    """The listed parts (keys) the words name for a removal: by every word
    of the name, on no opposite side (_mentions), and not when the words
    name a longer part that holds those words -- "the rear bumper beam" names
    the beam, not the Rear Bumper, listed or not (review H2). The loose
    _named still puts a part back."""
    said = set(tokens)
    named = [key for key in listed if _core(key) and _core(key) <= said and _mentions(key, tokens)]
    bigger = [core for core in (*_CANONICAL_CORES, *map(_core, listed)) if core and core <= said]
    return [key for key in named if not any(_core(key) < core for core in bigger)]


def _object_is_part(tokens: list[str], at: int, key: str) -> bool:
    """Whether the word next to the verb at tokens[at] (after it, or before:
    "bumper tu buang"), past "the", "this", place words..., is the part's."""
    core = _core(key)
    for step in (1, -1):
        i = at + step
        while 0 <= i < len(tokens) and tokens[i] in _OBJECT_JOINS:
            i += step
        if 0 <= i < len(tokens) and tokens[i] in core:
            return True
    return False


def _an_order(segment: str, at: int, key: str) -> bool:
    """Whether the removal cue at segment[at:] is the reporter's instruction
    (_ORDER_CUES' notes): none of the 3 words before it is _NOT_AN_ORDER,
    and it opens the clause (after "please", "can you", "tolong"... or the
    part's own words) or says from the list."""
    before = [token for token in _tokens(segment[:at]) if token[0].isalnum()]
    if set(before[-3:]) & _NOT_AN_ORDER:
        return False
    if _FROM_THE_LIST.search(segment[at:]):
        return True
    core = _core(key)
    return all(token in _COMMAND_OPENERS or token in core or token in _OBJECT_JOINS for token in before)


def _firm_cue(segment: str, message: str, key: str) -> bool:
    """_says_out's cues (and "not the bonnet") in a clause naming the part:
    a removal word only as the reporter's instruction (_an_order) whose
    object is the part itself (_VERB_CUES), and not with "replace", "ganti"
    in the message; "ok"/"fine" never for a number plate (round 2 L3)."""
    tokens = _tokens(segment)
    for match in _OUT_WORDS.finditer(segment):
        cue = match.group(0).lower()
        words = cue.split()
        if words[0] in _ORDER_CUES:
            if _REPLACING.search(message) or not _an_order(segment, match.start(), key):
                continue
        if re.match(r"(?:tak|tidak|x)\s+kena", cue) and _SHOULD_BE.search(message):
            continue
        if len(words) == 1 and words[0] in _VERB_CUES:
            verb_at = len(_tokens(segment[:match.start()]))
            if not _object_is_part(tokens, verb_at, key):
                continue
        return True
    for match in _TAKE_OUT.finditer(segment):
        if not _REPLACING.search(message) and _an_order(segment, match.start(), key):
            return True
    for match in _NEGATED_HURT.finditer(segment):
        if not _HURT_WORD.search(segment[:match.start()] + " " + segment[match.end():]):
            return True
    if "plate" not in _core(key) and _fine_said(segment) and not _HURT_WORD.search(segment):
        return True
    for i in _mentions(key, tokens):
        j = i - 1
        while j >= 0 and tokens[j] in _NOT_JOINS | set(_OPPOSITE):
            j -= 1
        if j >= 0 and tokens[j] in ("not", "no", "bukan") and not _HURT_WORD.search(segment):
            return True
    return False


def _bare_mention(segment: str, key: str) -> bool:
    """Whether the clause only names the part ("the rear bumper")."""
    words = [token for token in _tokens(segment) if token[0].isalnum()]
    return bool(words) and all(token in _core(key) or token in _MENTION_FILLER for token in words)


def _shared_cue(segments: list[str], joins: list[str], at: int, key: str, message: str, listed: list[str]) -> bool:
    """Whether a clause that only names the part (segments[at]) is joined
    by "and", "dan", "&" or "," to the clause that says it's out of another
    listed part: "the rear bumper and boot lid are not damaged", "bumper
    belakang dan bonet tak rosak", "the rear bumper, boot lid and bonnet
    are fine" (round 3 L3)."""
    if not _bare_mention(segments[at], key):
        return False
    for step in range(at, len(segments) - 1):
        if joins[step] not in _LIST_JOINS:
            return False
        following = segments[step + 1]
        named = _parts_named(listed, _tokens(following))
        if len(named) != 1 or named[0] == key:
            return False
        if not _bare_mention(following, named[0]):
            return not _PHOTO_TALK.search(following) and _firm_cue(following, message, named[0])
    return False


def _firmly_out(key: Optional[str], message: str, listed: list[str]) -> bool:
    """Whether one message firmly says the part (key) is out though the
    model kept it -- so the chat asks (_removal_asks). All of:

    * no question ("?", or one with no "?": _QUESTION, _QUESTION_OPENER),
      no exception ("except", "besides", "no other", "selain"), no
      qualifier ("just", "only", "much", "badly", "hard", "too", "as", "je",
      "cuma", "teruk", "sikit"...), no old damage ("old", "lama",
      "pre-existing", "from before") beside new ("now", "new", "baru"), and
      for a number plate, no talk of the plate number (_PLATE_FIELD);
    * a clause of it (split at ",", "but", "and", "dan"...) names the part
      (_parts_named: by every word of its name), names no other listed part,
      isn't about a photo of it (_PHOTO_TALK), and says it's out (_firm_cue);
    * no damage said anywhere else in it (_POSITIVE, outside the cue words
      themselves), except in a clause about another listed part: "the rear
      bumper is not damaged, the boot lid is dented" asks about the bumper.

    A generic name that fits several listed parts ("the door" with two
    doors listed) names none of them: nothing is asked."""
    message = message or ""
    if not key or _QUESTION.search(message) or _EXCEPT.search(message) or _QUALIFIER.search(message):
        return False
    if _OLD.search(message) and _NOW.search(message):
        return False
    if "plate" in _core(key) and _PLATE_FIELD.search(message):
        return False
    pieces = _SEGMENTS_KEPT.split(message)
    segments = [_LEADING_OK.sub("", segment) for segment in pieces[0::2]]
    joins = [join.strip().lower() for join in pieces[1::2]]
    if any(_QUESTION_OPENER.match(segment) for segment in segments):
        return False
    firm = False
    for at, segment in enumerate(segments):
        named = _parts_named(listed, _tokens(segment))
        if key in named and len(named) == 1 and not _PHOTO_TALK.search(segment) \
                and (_firm_cue(segment, message, key) or _shared_cue(segments, joins, at, key, message, listed)):
            firm = True
        elif named and key not in named:
            continue  # a clause about another listed part may say it's damaged
        rest = segment
        for cues in (_OUT_WORDS, _NEGATED_HURT):
            rest = cues.sub(" ", rest)
        if _POSITIVE.search(rest):
            return False
    return firm


def _firmly_out_now(key: Optional[str], messages: list[str], listed: list[str]) -> bool:
    """_firmly_out by the reporter's latest word on the part: of the
    messages (oldest first), the last one that names it or says it's out
    (_named, _said_out) decides."""
    for words in reversed(messages):
        if _said_out(key, words) or _named(key, words):
            return _firmly_out(key, words, listed)
    return False


# At most this many "Take ... off the list?" questions after one redraft.
MAX_REMOVAL_ASKS = 3


def _removal_asks(draft: SecurityIncidentDraft, messages: list[str], listed: list[str]) -> list[str]:
    """The parts (keys, prefill.item_key) the model kept that the reporter's
    latest words firmly say are out (_firmly_out_now; listed: the parts on
    the list, this draft's and the one under review, by key), in the list's
    order, at most MAX_REMOVAL_ASKS. Nothing is taken off here: the chat
    asks about each, and a Yes takes it off (take_off).

    From 2026-12-13 to PR #122's second review these went at once: told
    "the rear bumper is not damaged", the model had kept Rear Bumper on the
    list -- its story even said the reporter had stated it wasn't damaged
    (a real-case test on staging) -- but "don't remove the rear bumper" went
    too. A part the model dropped is still taken out on _said_out's looser
    reading, as before (build_draft)."""
    return _removal_candidates(draft, messages, listed)[:MAX_REMOVAL_ASKS]


def _removal_candidates(draft: SecurityIncidentDraft, messages: list[str], listed: list[str]) -> list[str]:
    """_removal_asks before the cap: every such part. build_draft asks the
    first MAX_REMOVAL_ASKS; with more, the chat tells the reporter to send
    the rest again (session.asks_cut, small batch 11)."""
    asks: list[str] = []
    for item in draft.damage_summary or []:
        key = item_key(item.model_dump())
        if key and key not in asks and _firmly_out_now(key, messages, listed):
            asks.append(key)
    return asks


def _lower_severity(draft: SecurityIncidentDraft) -> None:
    """The overall severity down to the most severe part left (never up:
    review L1)."""
    top = max((_severity_rank(item.severity) for item in draft.damage_summary or []), default=-1)
    if 0 <= top < _severity_rank(draft.severity_level):
        draft.severity_level = CANONICAL_SEVERITIES[top]


def take_off(session, key: Optional[str]) -> bool:
    """A Yes to "Take <part> off the list?" (channels/telegram.py, after
    _removal_asks): the part (key) off the draft under review, no AI call,
    and kept off as a part the reporter's words took out is -- a re-read
    listing it again doesn't bring it back (damage_taken_out), nor do new
    photos (damage_gone); words can. The overall severity comes down to the
    parts left, unless the reporter set a level themselves (review L1).
    False when it isn't on the list (any more)."""
    draft = getattr(session, "draft", None)
    if draft is None or not key:
        return False
    items = draft.damage_summary or []
    at = next((i for i, item in enumerate(items) if item_key(item.model_dump()) == key), None)
    if at is None:
        return False
    out = [item for item in items if item_key(item.model_dump()) == key]
    kept = [item for item in items if item_key(item.model_dump()) != key]
    severity = draft.severity_level
    draft.damage_summary = kept
    left = {item.part for item in kept}
    dropped = {item.part for item in out}
    draft.damaged_parts = [p for p in draft.damaged_parts or [] if p not in dropped or p in left]
    session.damage_taken_out = set(getattr(session, "damage_taken_out", None) or ()) | {key}
    session.damage_gone = set(getattr(session, "damage_gone", None) or ()) | {key}
    # Kept apart from what words took off (round 3 M1): words put it back
    # only firmly (_puts_back_now), and Undo (put_back) restores it as it was.
    session.removed_by_tap = {**(getattr(session, "removed_by_tap", None) or {}),
                              key: {"item": out[0].model_dump(), "at": at, "severity": severity}}
    labelled = getattr(session, "labelled_edits", None) or ()
    said = [words for at, words in enumerate(getattr(session, "pending_edits", None) or []) if at not in labelled]
    if not any(_LEVEL_SET.search(words) for words in said):
        _lower_severity(draft)
    return True


def put_back(session, key: Optional[str]) -> bool:
    """An Undo of a Yes (channels/telegram.py): the part taken off by the
    tap (take_off) back on the draft under review where it was, as it was,
    no AI call; no longer taken out, gone or tapped, and the overall
    severity back up to what it was before the tap, if that was higher.
    False when it wasn't taken off by a tap, or is listed again."""
    draft = getattr(session, "draft", None)
    tapped = dict(getattr(session, "removed_by_tap", None) or {})
    record = tapped.pop(key, None) if key else None
    if draft is None or record is None:
        return False
    items = list(draft.damage_summary or [])
    if any(_same_part(item_key(item.model_dump()), key, one_side=True) for item in items):
        return False
    item = DamageSummaryItem.model_validate(record["item"])
    items.insert(min(record.get("at", len(items)), len(items)), item)
    draft.damage_summary = items
    named = list(draft.damaged_parts or [])
    if item.part and item.part not in named:
        after = {other.part for other in items[items.index(item) + 1:]}
        named.insert(next((i for i, part in enumerate(named) if part in after), len(named)), item.part)
        draft.damaged_parts = named
    # Up only as far as the part needs, never past what it was before the
    # tap: the overall is never above every listed part (round 4 M1).
    now = _severity_rank(draft.severity_level)
    want = min(_severity_rank(record.get("severity")), max(now, _severity_rank(item.severity)))
    if want > now:
        draft.severity_level = CANONICAL_SEVERITIES[want]
    session.removed_by_tap = tapped
    session.damage_taken_out = {k for k in getattr(session, "damage_taken_out", None) or () if k != key}
    session.damage_gone = {k for k in getattr(session, "damage_gone", None) or () if k != key}
    return True


def _asks_back(segment: str) -> bool:
    """Whether a clause asks for a part back: _PUT_BACK with no negation
    before it in the clause (_NO_PUT_BACK), or _DONT_REMOVE."""
    if _DONT_REMOVE.search(segment):
        return True
    return any(not _NO_PUT_BACK.search(segment[:match.start()]) for match in _PUT_BACK.finditer(segment))


def _says_leave_off(segment: str) -> bool:
    """Whether a clause says to leave a part off: "keep / leave it off
    (out of) the list" (_KEEP_OFF), or a put-back word after a negation
    ("don't put the rear bumper back", "jangan masukkan balik")."""
    if _KEEP_OFF.search(segment):
        return True
    return any(_NO_PUT_BACK.search(segment[:match.start()]) for match in _PUT_BACK.finditer(segment))


def _puts_back(key: Optional[str], words: str, listed: list[str]) -> bool:
    """Whether one message seems to put back a part a tap took off, so the
    chat asks "Put <part> back on the list?" (rounds 3 M1 and 4 H1): no
    question, and a clause naming it asks for it back (_asks_back: "put back
    the rear bumper", "don't remove the rear bumper", "jangan buang
    bumper"; not "don't put the rear bumper back", "keep the rear bumper off
    the list"), or the message names it alone among the listed parts (every
    word of its name) and says it's damaged, not out, nor old ("the rear
    bumper is damaged", "actually the bumper is dented", "the rear bumper is
    not fine, it is dented"; not "the rear bumper scratch was there
    before", "dented last year, not this accident") -- not "the boot lid
    dent is bigger than the rear bumper one", nor talk about its photo."""
    words = re.sub(r"[ \t]+", " ", words or "")
    if not key or _QUESTION.search(words) or not _named(key, words):
        return False
    segments = _SEGMENTS.split(words)
    if any(_named(key, segment) and _asks_back(segment) for segment in segments):
        return True
    if any(_named(key, segment) and _says_leave_off(segment) for segment in segments):
        return False  # "keep it off", "don't put it back": the reporter's no
    if _parts_named(list(dict.fromkeys([*listed, key])), _tokens(words)) != [key]:
        return False
    if _PHOTO_TALK.search(words) or _NEGATED_HURT.search(words) or _said_out(key, words):
        return False
    if _OLD.search(words) or _OLD_DAMAGE.search(words):
        return False
    return bool(_POSITIVE.search(words))


def _puts_back_now(key: Optional[str], new_words: str, listed: list[str]) -> bool:
    """_puts_back by the reporter's latest line that names the part."""
    for line in reversed((new_words or "").split("\n")):
        if _named(key, line):
            return _puts_back(key, line, listed)
    return False


# The typed details build_draft merges, and when the AI's value for one
# replaces the reporter's typed value (_about_field). The reporter's own
# messages typed AFTER the value (the template, or a caption or words that
# pin it) are "about" the field when one of them:
#
#  * gives the AI's value itself, any spacing or case (_words_give): "it was
#    Tampines" -> Tampines, "2026-12-02 08:00"; for the plate, only with a
#    plate word near it ("plate", "plat", "registration", "reg", or the
#    template's "Vehicle Plate:"): "the plate is actually TST 9999" -> TST
#    9999, but not "the other car WXY 1234 hit the boot lid" (review L2).
#    Never a value the words deny ("not WXY 1234", "WXY 1234 is wrong",
#    "instead of ..."), nor a plate when the message has another plate near
#    a plate word that it doesn't deny ("WXY 1234 is the courtesy car plate,
#    ours is TST 1214": unclear, so the typed plate stays; round 2 M1).
#    Never for the type of claim -- "the third party car reversed into me"
#    is a story, not a claim type (review M2). A plate, date/time or
#    location given so is kept as the reporter's (build_draft: the
#    session's value, pinned from that message), so a later redraft whose
#    AI forgets it can't undo it (review M1); so is a date/time the AI
#    changed on words with a real date or time in them ("the time was
#    16:45", "it was yesterday": _WHEN_GIVEN, round 2 M2), unless they deny
#    the AI's time ("16:45 not 08:00", the AI still saying 08:00); or
#  * has one of the field's own cue words or patterns below (English and
#    Malay), for every field but the plate:
#    - date/time: a time ("16:45", "4.45pm", "jam 3", "pukul 5"; not a
#      length: "1.50m", "12.30 inches"), a date ("2026-12-01", "on 1/12",
#      "on the 2nd", "2nd Dec", "the 2nd, not the 1st", "Disember", a
#      weekday -- not "the 2nd photo", "2/3 cracked", "photo 1/2": round 2
#      L1), a day ("yesterday", "semalam", "2 days ago", "last week",
#      "minggu lepas", "wrong day", "hari kejadian" -- not a bare "day" or
#      "hari"), or a framed "the time was", "what time", "masa kejadian",
#      "tarikh" -- not a bare "time", "today", "morning", "masa" or "jam",
#      which damage sentences have ("at the same time", "the boot lid jam")
#      (review M3);
#    - type of claim: only a statement of it -- "it was / is / should be
#      OD|TP|own damage|third party", a message that is only the kind
#      ("third party", "OD", "it's own damage"), "change to third party",
#      "make it own damage", "type of claim", "not own damage", "bukan third
#      party", "TP claim", "claim pihak ketiga" -- not a bare "claim", "TP"
#      (Malay chat for "tapi") or "third party" in a sentence, nor a kind
#      with a noun after it: "it was a third party lorry that hit us", "the
#      other car is not third party insured" (review M2, round 2 M3);
#    - insurer: "insurer", "insurance", "takaful", "policy";
#    - workshop: "workshop", "garage", "bengkel";
#    - requested by: "requested", "on behalf", "diminta";
#    - location: "location", "address", "carpark", "jalan", "lokasi".
#
# The plate has no cue words: it is the one fact the AI reads off the photos
# (a real plate on a test case, a workshop's courtesy car), so only a plate
# the reporter typed after it replaces the typed one -- "the plate is
# wrong, see the photo" leaves it as typed; the reporter types the plate.
# The AI's value when their words give it; with settings.
# telegram_plate_from_words on, otherwise the one plate their words give as
# a correction of theirs, or alone, read from the words (_plate_from_words,
# F4: a model that doesn't pick it out no longer delays it by a redraft),
# never another vehicle's.
# The damaged side is never the AI's: it stays the session's (given to the
# AI as a known fact, _carry_over_damage's reporter_side).
_CLAIM_KIND = r"(?:od|tp|own[\s-]+damage|third[\s-]+party|3rd[\s-]+party|comprehensive|special\s+case)"
# A kind with a noun after it is a story's, not the claim's (round 2 M3).
_CLAIM_KINDS = _CLAIM_KIND + (
    r"(?!\s*['’]s\b)(?!\s+(?:cars?|vehicles?|lorry|lorries|trucks?|vans?|bikes?|motor\w*|drivers?|insurance|insured"
    r"|insurers?|fault|polic(?:y|ies)|cover(?:age)?|kereta|lori|pemandu|motosikal|punya|side|party)\b)"
)
_MONTHS = (r"jan(?:uary|uari)?|feb(?:ruary|ruari)?|march|mac|april|apr|mei|june|jun|july|julai|jul|august|ogos|aug"
           r"|sept?(?:ember)?|oct(?:ober)?|oktober|nov(?:ember)?|dec(?:ember)?|disember")
_WEEKDAYS = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|isnin|selasa|rabu|khamis|jumaat|sabtu|ahad"
# A time not followed by a length's unit: "16:45", "4.45 in the morning";
# not "1.50m", "12.30 inches", "2.5 in".
_CLOCK = (r"\b\d{1,2}[:.]\d{2}(?!\d)(?!\s*(?:(?:m|cm|mm|km|kg|ft|inch(?:es)?|met(?:er|re)s?)\b|in\b(?!\s+[a-z])"
          r"|[\"”″]))")
# A real date or time in the words (round 2 M2/L1): a time, a full date, a
# day and month ("on 1/12", "date 1/12"), an ordinal date ("on the 2nd", "the
# 2nd of", "2nd Dec", "the 2nd, not the 1st" -- not "the 2nd photo"), a
# month or weekday, yesterday / semalam, "2 days ago", "malam tadi".
_WHEN_GIVEN = re.compile(
    _CLOCK + r"|\b\d{1,2}\s*(?:am|pm|a\.m\.|p\.m\.)(?!\w)|\b(?:jam|pukul)\s+\d"
    r"|\b\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\b|\b(?:on|date|dated|tarikh|pada)\s+(?:the\s+)?\d{1,2}/\d{1,2}\b"
    r"|\bon\s+the\s+\d{1,2}(?:st|nd|rd|th)\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)(?=\s*(?:$|[,.;!?\n]|of\b|not\b|(?:" + _MONTHS + r")\b))"
    r"|\b(?:" + _MONTHS + r"|" + _WEEKDAYS + r")\b|\b(?:yesterday|semalam|kelmarin)\b"
    r"|\blast\s+(?:night|" + _WEEKDAYS + r")\b|\b\d+\s+(?:days?|weeks?|hari|minggu)\s+(?:ago|lepas|lalu)\b"
    r"|\b(?:pagi|petang|malam|tengah\s+hari)\s+(?:tadi|semalam|kelmarin)\b",
    re.IGNORECASE,
)
_FIELD_CUES: dict[str, re.Pattern] = {
    "incident_datetime": re.compile(
        r"\b(?:the\s+)?(?:time|date|day|timing)\s+(?:is|was|should\s+be|of\s+(?:the\s+)?(?:accident|incident))\b"
        r"|\b(?:what|which)\s+(?:time|date|day)\b|\bwrong\s+(?:date|time|day)\b"
        r"|\b(?:masa|waktu|tarikh|hari)\s+(?:kejadian|kemalangan|accident)\b|\btarikh\b|\bo['’]?clock\b"
        r"|\bago\b|\blast\s+(?:week|month|year)\b|\bminggu\s+(?:lepas|lalu)\b"
        r"|\b\d+\s+(?:hours?|months?|years?|bulan|tahun)\s+(?:ago|lepas|lalu)\b|" + _WHEN_GIVEN.pattern,
        re.IGNORECASE,
    ),
    "location": re.compile(
        r"\b(?:location|located|place|address|happened\s+at|was\s+at|carpark|car\s+park|parking\s+lot|road|street"
        r"|highway|expressway|junction|roundabout|lokasi|tempat|alamat|kawasan|jalan|jln|lebuhraya|simpang"
        r"|bulatan|persimpangan)\b",
        re.IGNORECASE,
    ),
    "claim_type": re.compile(
        r"\b(?:it|this|that|claim|case)(?:\s+is|\s+was|['’]s|\s+should\s+be|\s+must\s+be|\s+patut|\s+sepatutnya)"
        r"\s+(?:(?:an?|actually|sebenarnya)\s+)*" + _CLAIM_KINDS + r"\b"
        r"|\b(?:should|must|patut|sepatutnya)\s+(?:be\s+)?(?:an?\s+)?" + _CLAIM_KINDS + r"\b"
        r"|\b(?:change|changed|set|make|put|switch|tukar|ubah)\s+(?:(?:it|this|the\s+claim(?:\s+type)?|claim(?:\s+type)?"
        r"|type\s+of\s+claim)\s+)?(?:(?:to|as|into|kepada|kpd|ke|jadi)\s+)?(?:an?\s+)?" + _CLAIM_KINDS + r"\b"
        r"|^\W*(?:(?:it['’]?s|its|it\s+is|this\s+is)\s+)?(?:an?\s+)?" + _CLAIM_KINDS
        + r"(?:\s+(?:claim|case|lah|la|please|pls))?\W*$"
        # A clause that is only the kind, "it was the" before it allowed:
        # "it was the third party", "not my fault, third party" (round 3 L4)
        # -- not "it was the third party that hit us", nor a bare "tp"/"od".
        r"|(?:^|[,;.]\s*)(?:(?:it['’]?s|its|it\s+(?:is|was))\s+)?(?:the\s+|an?\s+)?"
        r"(?:own[\s-]+damage|third[\s-]+party|3rd[\s-]+party|comprehensive|special\s+case)"
        r"(?:\s+(?:claim|case|lah|la))?\s*(?=[.,;!?\n]|$)"
        r"|\b(?:type\s+of\s+claim|claim\s+type|jenis\s+tuntutan)\b"
        r"|\b(?:not|bukan)\s+(?:an?\s+)?" + _CLAIM_KINDS + r"\b"
        r"|\b" + _CLAIM_KINDS + r"\s+(?:claim|tuntutan|case)\b"
        r"|\b(?:claim|tuntutan)\s+(?:" + _CLAIM_KINDS + r"|pihak\s+ketiga|kerosakan\s+sendiri)\b",
        re.IGNORECASE | re.MULTILINE,
    ),
    "insurer_name": re.compile(
        r"\b(?:insurers?|insurance|insured|insurans|takaful|polic(?:y|ies)|polisi|underwriters?)\b", re.IGNORECASE,
    ),
    "workshop_name": re.compile(
        r"\b(?:workshops?|garages?|bengkel|repairers?|body\s*shop|panel\s*shop|service\s+cent(?:re|er))\b",
        re.IGNORECASE,
    ),
    "requested_by": re.compile(
        r"\b(?:request(?:ed|er|ing|s)?|on\s+behalf|instruct(?:ed|ion|ions)?|appointed|diminta|permintaan"
        r"|bagi\s+pihak|arahan)\b",
        re.IGNORECASE,
    ),
}
# A plate word near a plate in the words (_words_give): "plate", "plat",
# "registration", "reg", "rego", "car number", "nombor kereta".
_PLATE_WORD = re.compile(r"\b(?:plates?|plat|registration|reg|rego|(?:car|vehicle)\s+(?:no|number)"
                         r"|(?:nombor|no)\.?\s+kereta)\b", re.IGNORECASE)
# The fields whose value, given in the reporter's words, becomes theirs
# (build_draft, review M1).
_KEPT_FROM_WORDS = ("vehicle_plate", "incident_datetime", "location")
# A value the words deny (round 2 M1): "not WXY 1234", "isn't the WXY
# 1234", "instead of ...", "rather than ...", "bukan ..."; "WXY 1234 is
# wrong", "WXY 1234 is not ours", "WXY 1234 salah". In its own clause only:
# "wrong plate. TST 9999", "plate salah, TST 9999", "the plate TST 4321 is
# wrong, it's TST 9999" give TST 9999 (round 3 H1).
_DENIED_BEFORE = re.compile(r"(?:\bnot|\bbukan|n['’]t|\binstead\s+of|\brather\s+than|\bwrong|\bsalah|\bincorrect)"
                            r"[^\w.,;:!?]+(?:[\w'’]+[^\w.,;:!?]+){0,2}$", re.IGNORECASE)
_DENIED_AFTER = re.compile(r"\W{0,3}(?:(?:is|was|['’]s)\s+(?:not|wrong|incorrect|salah)\b"
                           r"|(?:isn['’]?t|wasn['’]?t|salah|bukan|wrong|incorrect)\b)", re.IGNORECASE)
# Something shaped as a plate (_words_give): 1-3 letters and a number
# ("TST 1214", "wxy1234"); not a short word and a number ("at 5", "no 3",
# "RM 500", "P01"), nor a place or thing ("bay 3", "car 2", "lot 5", "blk
# 7": round 3 H1).
_PLATE_SHAPE = re.compile(r"\b([a-z]{1,3})\s?([1-9]\d{0,3})\b", re.IGNORECASE)
_NOT_PLATE_LETTERS = {
    "a", "i", "x", "m", "p", "s", "v", "q", "am", "an", "as", "at", "be", "by", "do", "go", "in", "is", "it", "me",
    "my", "no", "of", "on", "or", "so", "to", "up", "we", "pm", "rm", "km", "cm", "mm", "kg", "ft", "hr", "pg", "ke",
    "di", "and", "are", "for", "the", "was", "has", "had", "his", "her", "its", "our", "you", "jam", "pkl", "dan",
    "tak", "ada", "lot", "jln", "nos", "bil", "hrs", "min", "sec", "day", "age", "pic", "img", "ver", "rev", "no.",
    "jan", "feb", "mac", "mar", "apr", "mei", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec", "gst", "sst",
    "bay", "car", "van", "bus", "cab", "lvl", "blk", "flr", "apt", "ste", "row", "box", "tel", "ext", "hp", "ref",
    "ic", "id", "rd", "st", "jl", "ph", "pc", "pcs", "qty", "set", "zon", "pin",
}
# A plate-shaped bit right after a place word is the place ("level B2",
# "bay A12", "lot P3"), not a second plate (round 3 H1).
_AFTER_PLACE = re.compile(r"\b(?:bay|lot|level|lvl|floor|flr|basement|block|blk|unit|no\.?|zone|zon|row|lane|petak"
                          r"|tingkat|aras|parking|pillar|tiang|jalan|jln|taman|tmn|lorong|lrg|persiaran|psn|section"
                          r"|seksyen|sek)\s*$", re.IGNORECASE)
# A time said in the words, for whether they deny the AI's (_time_denied).
_TIME_SAID = re.compile(r"\b(\d{1,2})[:.](\d{2})(?!\d)\s*(am|pm|a\.m\.|p\.m\.)?|\b(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)(?!\w)",
                        re.IGNORECASE)


def _value_at(value, words: str) -> list[tuple[int, int]]:
    """Where the words have the value: its letters and digits in order, any
    spacing, hyphens or case between them, not inside a longer word or
    number ("TST 9999" in "plate is tst9999"; "W 1" not in "now 1")."""
    chars = re.findall(r"[a-z0-9]", str(value or "").lower())
    if not chars:
        return []
    pattern = r"(?<![a-z0-9])" + r"[\W_]*".join(chars) + r"(?![a-z0-9])"
    return [m.span() for m in re.finditer(pattern, words or "", re.IGNORECASE)]


def _carries(value, words: str) -> bool:
    """Whether the words have the value in them (_value_at)."""
    return bool(_value_at(value, words))


def _denied(words: str, span: tuple[int, int]) -> bool:
    """Whether the words deny what is at span (_DENIED_BEFORE/_AFTER)."""
    start, end = span
    return bool(_DENIED_BEFORE.search(words[:start]) or _DENIED_AFTER.match(words[end:]))


def _near_plate_word(words: str, span: tuple[int, int]) -> bool:
    """Whether a plate word (_PLATE_WORD) is within a few words of span."""
    return bool(_PLATE_WORD.search(words[max(0, span[0] - 30):span[1] + 25]))


def _plate_key(value) -> str:
    """A plate's letters and digits, lower case: "TST 9999" and "tst9999"
    are one plate."""
    return "".join(re.findall(r"[a-z0-9]", str(value or "").lower()))


def _words_give(name: str, words: str, ai_value) -> bool:
    """Whether one message of the reporter's gives the AI's value for the
    field (see the notes above): the value in it, not denied; for the plate,
    with a plate word within a few words of it, and no other plate near a
    plate word that it doesn't deny; never for the type of claim."""
    if not ai_value or name == "claim_type":
        return False
    words = words or ""
    spans = [span for span in _value_at(ai_value, words) if not _denied(words, span)]
    if name != "vehicle_plate":
        return bool(spans)
    if not any(_near_plate_word(words, span) for span in spans):
        return False
    own = _plate_key(ai_value)
    return not any(
        found.group(1).lower() not in _NOT_PLATE_LETTERS
        and not _AFTER_PLACE.search(words[:found.start()])
        and not own.startswith((found.group(1) + found.group(2)).lower())
        and _near_plate_word(words, found.span()) and not _denied(words, found.span())
        for found in _PLATE_SHAPE.finditer(words)
    )


# --- F4 (settings.telegram_plate_from_words on): the plate the reporter's
# own words give (_plate_from_words).
#
# A plate's last letter, after its number and one space ("SAB 1234 A"):
# a capital, not "I", and not an "A" that starts the next words ("TST 1214
# A pole was hit": round 1 L2) -- the words end there, or go on as about a
# plate ("SAB 1234 A is ours").
_PLATE_TAIL = re.compile(r"[ \t]([A-Za-z])(?![A-Za-z0-9])")
_TAIL_ENDS = re.compile(r"[ \t]*(?:$|[\n.,;:!?)\]\"'’”])")
_TAIL_GOES_ON = re.compile(r"[ \t]+(?:is|was|isn['’]?t|wasn['’]?t|not|bukan|salah|betul|correct|wrong|right|ok|okay"
                           r"|yes|ya|tu|ni|itu|ini)\b", re.IGNORECASE)
# Letters before a number that are a word, not a plate's: _NOT_PLATE_LETTERS
# and -- for the plates read here only, not _words_give's (as before) -- a
# plate word, a make's or a model's ("the car reg 2019 model", "the BMW 320
# badge", "new 2": round 1 H3).
_NOT_PLATE_WORDS = _NOT_PLATE_LETTERS | {"reg", "vin", "new", "bmw", "mdl", "yr", "gen", "mk", "vol", "amg"}
# A plate word for the part, not the car's plate: "the plate holder", "the
# number plate lamp" (round 1 H3).
_PLATE_PART_AFTER = re.compile(r"\s*(?:holder|bracket|lamp|light|frame|garnish|cover|screw|bolt|panel|area"
                               r"|surround|recess)s?\b", re.IGNORECASE)
# Talk of another vehicle, English and Malay (round 1 H1/H3/M1): a plate in
# it is that vehicle's -- never taken as the case's (F4), never rewritten in
# the story (F5). A passive "hit by ..." is another's doing; "collided
# with a pillar" is not, "collided with a car / WXY 5678" is.
_OTHER_VEHICLE_WORDS = (
    r"third[\s-]+party|3rd[\s-]+party|tp|t/p|pihak\s+ketiga|counter-?party|courtesy\s+car|kereta\s+ganti"
    r"|(?:other|another)\s+(?:[\w'’-]+\s+){0,2}?(?:vehicles?|cars?|party|parties|drivers?|motorists?|riders?|side|one)"
    r"|(?:kereta|kenderaan|pemandu|motor|lori)\s+(?:yang\s+)?lain"
    r"|lorry|lorries|lori|trucks?|trak|taxis?|teksi|cabs?|bus|buses|bas|vans?|motorcycl\w*|motosikal|motorbikes?"
    r"|motor(?!\s+(?:vehicle|insurance|claim|policy))|bikes?|bikers?|riders?|penunggang|cyclists?|trailers?|treler"
    r"|e-?hailing|(?:hit|struck|rear-?ended|rammed|knocked|bumped|side-?swiped)\s+by"
    r"|(?:collided|collision|crashed|crash)\s+(?:with|into)\s+(?:(?:a|an|the)\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:vehicles?|cars?|[a-z]{1,3}\s?[1-9]\d{0,3})"
    r"|dilanggar|dirempuh|dihentam|melanggar|langgar|rempuh"
)
_OTHER_VEHICLE = re.compile(r"\b(?:" + _OTHER_VEHICLE_WORDS + r")\b", re.IGNORECASE)
# The same in the reporter's chat, where "their" / "dia" is the other side,
# and "hit us", "the car behind", "my friend's car", "belongs to", "kereta
# tu" speak of another car (round 2 H1).
_OTHER_VEHICLE_SAID = re.compile(
    r"\b(?:" + _OTHER_VEHICLE_WORDS + r"|their|theirs|his|her|dia|mereka"
    r"|(?:hit|hits|rammed|struck|bumped|knocked|rear-?ended|crashed\s+into|langgar|rempuh|hentam)"
    r"\s+(?:us|me|our|my|kami|saya|aku)"
    r"|(?:cars?|vehicles?|kereta|kenderaan)\s+(?:in\s+front|behind|beside|next\s+to|depan|belakang|sebelah)"
    r"|in\s+front\s+of|belongs?\s+to|friend|friend['’]s|kawan|jiran|neighbou?rs?|neighbou?r['’]s"
    r"|(?:that|those)\s+(?:cars?|vehicles?)|kereta\s+(?:tu|itu))\b",
    re.IGNORECASE,
)
# Words that correct the reporter's own plate (round 2 H1): wrong / salah /
# incorrect, should be, actually, sepatutnya, betul, the correct or right
# plate, my / our plate, ours, plat saya / kami. F4 takes a plate from the
# words only in a clause with one of these -- or one that is just the plate
# after one ("plate salah, TST 9999") -- or a message that is just a plate.
_OUR_PLATE_FIX = re.compile(
    r"\b(?:salah|silap|wrong|incorrect|typo|should\s+(?:be|have\s+been)|supposed\s+to\s+be|actually|sebenarnya"
    r"|sepatutnya|patutnya|betul(?:nya)?|correct|(?:right|real|actual|proper)\s+(?:plate|plat|reg|registration)"
    r"|(?:my|our)\s+(?:(?:car|vehicle)(?:['’]s)?\s+)?(?:plates?|plat|reg|rego|registration|number|car\s+number)"
    r"|ours|mine|(?:plat|nombor\s+plat|no\.?\s+plat|nombor\s+kereta)\s+(?:(?:kereta|kenderaan)\s+)?"
    r"(?:saya|sy|kami|aku|kita|kitorang))\b",
    re.IGNORECASE,
)
# What may stand with a plate in a message that is "just a plate" (round 2
# H1): a plate word, "the", "is", "it's", a polite word, marks.
_PLATE_FILLER = re.compile(
    r"\b(?:(?:car|vehicle)\s+(?:plate|number|reg)|(?:plat|nombor|no\.?)\s+(?:kereta|kenderaan)|plates?|plat"
    r"|number|nombor|no|reg|rego|registration|the|is|it['’]?s|its|please|pls|plz|tq|tqvm|thanks|thank\s+you"
    r"|terima\s+kasih|ok|okay|ya|yes|yup|sorry|maaf|sir|boss|bro|lah|la|ye|hi|hello|dear|tuan|puan|encik)\b"
    r"|[^\w]+",
    re.IGNORECASE,
)


def _plate_shapes(text: str, plate_no: bool = False):
    """Each plate-shaped bit of the text (_PLATE_SHAPE) that can be a plate:
    not a short word or a place's number ("at 5", "bay 3", "jalan SS2"),
    nor a plate word, make or model before a number (_NOT_PLATE_WORDS).
    Yields (span, plate): the plate written one way ("tst9999" -> "TST
    9999"), with its last letter when a capital follows as a plate's
    (_PLATE_TAIL: "SAB 1234 A"); None for the plate when a lone small
    letter does ("tst 9999 a": its last letter, or a word? unclear) -- not
    an "a" that starts the next words ("tst 9999 a lorry ...").
    plate_no (the story's plates only, _plates_at): a plate after a plate
    word's "no." is one ("reg. no. ABC 1234": trial 20 Dec 2026), not a
    place's number as after a lone "no." ("no. 3")."""
    for found in _PLATE_SHAPE.finditer(text):
        before = text[:found.start()]
        if found.group(1).lower() in _NOT_PLATE_WORDS or (
                _AFTER_PLACE.search(before) and not (plate_no and _PLATE_NO_BEFORE.search(before))):
            continue
        plate = f"{found.group(1).upper()} {found.group(2)}"
        end = found.end()
        tail = _PLATE_TAIL.match(text, end)
        if tail:
            letter = tail.group(1)
            as_plate = bool(_TAIL_ENDS.match(text, tail.end()) or _TAIL_GOES_ON.match(text, tail.end()))
            if letter.isupper() and letter != "I" and (letter != "A" or as_plate):
                plate, end = f"{plate} {letter}", tail.end()
            elif letter.islower() and (letter != "a" or as_plate):
                plate = None
        yield (found.start(), end), plate


def _near_plate_name(words: str, span: tuple[int, int]) -> bool:
    """Whether a plate word (_PLATE_WORD) for the car's plate is within a
    few words of span: not the part's ("plate holder": _PLATE_PART_AFTER)."""
    start = max(0, span[0] - 30)
    return any(not _PLATE_PART_AFTER.match(words, start + found.end())
               for found in _PLATE_WORD.finditer(words[start:span[1] + 25]))


def _asked_at(words: str, span: tuple[int, int]) -> bool:
    """Whether the clause around span asks (round 1 H3: "is the plate WXY
    5678?", "should the plate be WXY 5678", "plate TST 9999 ke")."""
    start = max((words.rfind(mark, 0, span[0]) for mark in ".,;!?\n"), default=-1) + 1
    ends = [at for at in (words.find(mark, span[1]) for mark in ".,;!?\n") if at >= 0]
    clause = words[start:min(ends) + 1 if ends else len(words)]
    return bool(_QUESTION.search(clause) or _QUESTION_OPENER.match(clause))


# "Wrong" / "salah" (or "salah taip") right before a plate, with no mark
# between (trial prep L1: "PLATE SALAH TST9999", "salah taip plate TST
# 9999"): in the chat, a correction giving that plate -- unless the plate is
# the reporter's own (typed or read), which it then denies; or a denial
# word stands between ("wrong plate not WXY 5678", "salah plate bukan
# TST9999", "wrong plate isnt WXY 5678", "salah plate tk WXY 5678":
# _NOT_BETWEEN), or more than filler follows the plate in the message
# ("salah plate WXY 5678 tu bukan kereta saya", "wrong plate WXY 5678 is in
# photo 3, ignore": review of #126 H1), or the message names a photo
# ("photo 2 wrong plate WXY 5678": the photo may show a wrong plate --
# _PHOTO_SAID, second review of #126).
_WRONG_RIGHT_BEFORE = re.compile(r"(?:\bwrong|\bsalah|\bsilap|\bincorrect)(?:\s+(?:taip|type|typed|typo))?"
                                 r"[^\w.,;:!?]+(?:[\w'’]+[^\w.,;:!?]+){0,2}$", re.IGNORECASE)
_NOT_BETWEEN = re.compile(r"\b(?:not|bukan|bkn|never|no|tak|tk|tidak|tdk|x|isnt|wasnt|arent|aint)\b|n['’]t\b"
                          r"|\binstead\s+of\b|\brather\s+than\b", re.IGNORECASE)
_PHOTO_SAID = re.compile(_PHOTO_NUMBER + r"|\b(?:photos?|pics?|pictures?|gambar|foto|images?|img)\b", re.IGNORECASE)


def _denied_in_chat(words: str, span: tuple[int, int], plate, own) -> bool:
    """Whether the reporter's message denies the plate at span (_denied),
    for F4: own (keys, _plate_key) given, a plate not theirs right after
    "salah" / "wrong" (_WRONG_RIGHT_BEFORE) is a correction, not denied --
    only with no denial word between (_NOT_BETWEEN), nothing but filler
    after it to the end of the message (_just_plate: review of #126 H1) and
    no photo named in the message (_PHOTO_SAID: second review of #126)."""
    if not _denied(words, span):
        return False
    if own is None or plate is None or _plate_key(plate) in own or _DENIED_AFTER.match(words[span[1]:]):
        return True
    before = words[:span[0]]
    found = _DENIED_BEFORE.search(before)
    wrong = _WRONG_RIGHT_BEFORE.search(before)
    if not (found and wrong and wrong.start() == found.start()):
        return True
    return bool(_NOT_BETWEEN.search(wrong.group(0)) or not _just_plate(words[span[1]:], [])
                or _PHOTO_SAID.search(words))


def _plate_spans(words: str, not_plates: frozenset | set = frozenset(), *, just: bool = False,
                 own: frozenset | set | None = None) -> list:
    """Where one message of the reporter's names a plate, from its own
    words: each plate-shaped bit (_plate_shapes, "TST9999" as "TST 9999")
    with a plate word for the car's plate near it (_near_plate_name; with
    just, the message being just a plate, none needed), not denied
    (_denied_in_chat: with own, "plate salah TST9999" gives TST 9999),
    not asked (_asked_at), not one of not_plates (keys, _plate_key: the
    AI's third party's). (span, plate) pairs; None for a plate that is
    unclear (_plate_shapes)."""
    words = words or ""
    found: list = []
    for span, plate in _plate_shapes(words):
        if not (just or _near_plate_name(words, span)) or _denied_in_chat(words, span, plate, own) \
                or _asked_at(words, span):
            continue
        if plate is not None and _plate_key(plate) in not_plates:
            continue
        found.append((span, plate))
    return found


def _plates_in_words(words: str, not_plates: frozenset | set = frozenset()) -> list:
    """The plates one message of the reporter's names (_plate_spans),
    written one way, each once; None in the list for one that is unclear."""
    found: list = []
    for _span, plate in _plate_spans(words, not_plates):
        if plate not in found:
            found.append(plate)
    return found


def _clause_bounds(words: str, span: tuple[int, int]) -> tuple[int, int]:
    """The clause of the words around span: from the mark before it to the
    one after it (. , ; ! ? or a new line)."""
    start = max((words.rfind(mark, 0, span[0]) for mark in ".,;!?\n"), default=-1) + 1
    ends = [at for at in (words.find(mark, span[1]) for mark in ".,;!?\n") if at >= 0]
    return start, (min(ends) if ends else len(words))


def _just_plate(text: str, spans) -> bool:
    """Whether the text is nothing but the plate(s) at spans and filler
    (_PLATE_FILLER: a plate word, "the", "is", a polite word, marks)."""
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + " " + text[end:]
    return not _PLATE_FILLER.sub("", text).strip()


def _corrects_plate(words: str, span: tuple[int, int], own: frozenset | set = frozenset()) -> bool:
    """Whether the plate at span is given as a correction of the reporter's
    own plate (round 2 H1): its clause has words that correct it
    (_OUR_PLATE_FIX) or denies a plate of theirs (own, keys: "plate TST
    9999 not TST 4321"); or its clause is just the plate (_just_plate) and
    the clause before it corrects the plate, with a plate word ("plate
    salah, TST 9999", "wrong plate. TST 9999")."""
    start, end = _clause_bounds(words, span)
    clause = words[start:end]
    if _OUR_PLATE_FIX.search(clause):
        return True
    for (s, e), _plate in _plate_shapes(words[start:end]):
        if _plate_key(clause[s:e]) in own and _denied(clause, (s, e)):
            return True
    if start == 0 or not _just_plate(clause, [(span[0] - start, span[1] - start)]):
        return False
    before = words[_clause_bounds(words, (start - 1, start - 1))[0]:start - 1]
    return bool(_OUR_PLATE_FIX.search(before) and _PLATE_WORD.search(before))


def _plate_from_words(messages: list[str], ai_value, not_plates: frozenset | set = frozenset(),
                      own: frozenset | set = frozenset(), *, bare: bool = True) -> Optional[str]:
    """settings.telegram_plate_from_words on (F4, 14 Dec 2026): the plate
    the reporter's latest words give, read from the words themselves, only
    when they correct the reporter's own plate or are just a plate (round 2
    H1). Of the messages (oldest first), the newest that names a plate
    (_plate_spans) decides: the one plate in it, when the message is just
    that plate (_just_plate: "TST 9999", "plate TST 9999 pls") or gives it
    as a correction (_corrects_plate: "plate salah, TST 9999", "my plate is
    TST 9999", "plate TST 9999 not TST 4321" -- own: keys of the plates
    that are theirs, the typed one and the AI's read) -- unless that message
    or a newer one gives the AI's own value (_words_give: the AI read it,
    so its value stands, in its own form). None -- the plate as it was
    before this switch, the AI's way (build_draft) -- when no message names
    one, or the newest that names plates names two it doesn't deny, or one
    unclear, or doesn't correct the plate ("check plate WXY 5678", "plate
    WXY 5678 rammed us"), or is about another vehicle (_OTHER_VEHICLE_SAID:
    "the other car's plate is WXY 5678", "the car behind, plate WXY 5678":
    round 1 H3, round 2 H1). bare False (another vehicle in the reporter's
    words, or a third party claim: build_draft): a message that is just a
    plate is not taken either -- it can be the other car's ("a lorry hit
    our boot lid", then "WXY 5678": trial prep M1).

    Off, a typed plate was replaced only by the AI's value: "plate salah,
    TST 9999" kept TST 1214 on the next redraft when the model didn't pick
    TST 9999 out of the words, and showed it one redraft later (a real-case
    test on staging)."""
    for words in reversed(messages):
        words = words or ""
        about_ours = ai_value and _words_give("vehicle_plate", words, ai_value)
        if _OTHER_VEHICLE_SAID.search(words):
            if about_ours or _plate_spans(words, not_plates, just=True, own=own):
                return None
            continue
        if about_ours:
            return None
        said = _plate_spans(words, not_plates, own=own)
        if not said:
            # No plate word: only a message that is just a plate ("TST 9999").
            alone = _plate_spans(words, not_plates, just=True, own=own)
            if alone and len({plate for _span, plate in alone}) == 1 and alone[0][1] is not None \
                    and _just_plate(words, [span for span, _plate in alone]):
                return alone[0][1] if bare else None
            continue
        plates = {plate for _span, plate in said}
        if len(plates) != 1 or None in plates:
            return None
        spans = [span for span, _plate in said]
        if (bare and _just_plate(words, spans)) or any(_corrects_plate(words, span, own) for span in spans):
            return said[0][1]
        return None
    return None


# A third party's claim, typed or read (trial prep M1).
_THIRD_PARTY_CLAIM = re.compile(r"\b(?:third[\s-]*party|3rd[\s-]*party|tp|t/p|pihak\s+ketiga)\b", re.IGNORECASE)


def _bare_plate_ok(messages: list[str], claim_type) -> bool:
    """F4: whether a message that is just a plate may be taken as the
    reporter's (trial prep M1): none of the reporter's words -- the story
    and every message of this review -- speak of another vehicle
    (_OTHER_VEHICLE_SAID), and the type of claim the draft shows is not a
    third party's. Otherwise "WXY 5678" after "a lorry hit our boot lid"
    can be the lorry's: it goes to the AI, as on master."""
    if _THIRD_PARTY_CLAIM.search(str(claim_type or "")):
        return False
    return not any(_OTHER_VEHICLE_SAID.search(words or "") for words in messages)


def _said_as_others(messages: list[str], value) -> bool:
    """F4: whether the reporter's words have the AI's plate value only where
    it isn't theirs -- in a message about another vehicle
    (_OTHER_VEHICLE_SAID) or a clause that asks (_asked_at) -- so it never
    replaces the typed plate (build_draft: round 1 H3)."""
    found = [(words, span) for words in messages for span in _value_at(value, words or "")]
    return bool(found) and all(_OTHER_VEHICLE_SAID.search(words) or _asked_at(words, span) for words, span in found)


def _third_party_plates(*drafts) -> set:
    """The keys (_plate_key) of the third party's plate on these drafts (the
    AI's third_party_info): never the case's (F4), never rewritten (F5)."""
    keys = {_plate_key(getattr(getattr(draft, "third_party_info", None), "plate_number", None)) for draft in drafts}
    return keys - {""}


def _time_denied(words: str, ai_value) -> bool:
    """Whether the words deny the AI's time: they say other times and not
    its own ("16:45 not 08:00", the AI saying 08:00), or only deny it."""
    found = re.search(r"(\d{1,2}):(\d{2})", str(ai_value or ""))
    if not found:
        return False
    ai = (int(found.group(1)), int(found.group(2)))
    said, denied = [], []
    for match in _TIME_SAID.finditer(words):
        hour = int(match.group(1) or match.group(4))
        minute = int(match.group(2) or 0)
        mark = (match.group(3) or match.group(5) or "").lower().replace(".", "")
        hours = {hour % 12 + 12} if mark == "pm" else {hour % 12} if mark == "am" else {hour, (hour + 12) % 24}
        (denied if _denied(words, match.span()) else said).append({(h, minute) for h in hours})
    if said:
        return not any(ai in times for times in said)
    return any(ai in times for times in denied)


def _given_in_words(name: str, messages: list[str], ai_value) -> bool:
    """Whether the reporter's messages give the field's new value (the
    AI's), so it becomes theirs, pinned (build_draft): a plate, date/time or
    location one of them gives (_words_give); a date/time the latest one
    with a real date or time in it (_WHEN_GIVEN) doesn't deny (_time_denied)."""
    if name not in _KEPT_FROM_WORDS or not ai_value:
        return False
    if any(_words_give(name, words, ai_value) for words in messages):
        return True
    if name == "incident_datetime":
        for words in reversed(messages):
            if _WHEN_GIVEN.search(words or ""):
                return not _time_denied(words, ai_value)
    return False


# A clause that ends with "?" (_about_field, the type of claim).
_ASKED_CLAUSE = re.compile(r"[^.,;!?\n]*\?")


def _about_field(name: str, words, ai_value) -> bool:
    """Whether the reporter's words (one message, or a list of them) are
    about the typed field `name` (the session's attribute: "vehicle_plate",
    "claim_type"...), so the AI's value for it (ai_value) replaces the typed
    one: one of them gives that value (_words_give) or has the field's cue
    words (_FIELD_CUES)."""
    messages = [words] if isinstance(words, str) else list(words or [])
    messages = [message for message in messages if (message or "").strip()]
    if not messages:
        return False
    if any(_words_give(name, message, ai_value) for message in messages):
        return True
    if name == "claim_type":
        # A clause asking it never changes it: "who pays, third party?"
        # (round 4 L4).
        messages = [_ASKED_CLAUSE.sub(" ", message) for message in messages]
    cue = _FIELD_CUES.get(name)
    return bool(cue and any(cue.search(message) for message in messages))


# --- F5 (settings.telegram_story_clean on): the story ("What happened")
# the AI writes, cleaned (_clean_story)
#
# The story goes into the PDF. On a real-case test (staging, 14 Dec 2026)
# it named the plate the AI read off the photos -- not the plate the
# reporter typed, which the plate field rightly showed -- once a VIN, and
# once called the typed plate "misreported". Code over the AI's answer, no
# prompt change: the same text every time for the same answer. Only plates
# known to be this car's are touched (round 1 H1), and only where they
# stand for the insured car (round 2 M1): every other plate-shaped bit --
# another car's, a model's, a road's -- stays as written.
#
# PARKED 20 Dec 2026 after review round 4 of #129 (review-f5m4-fix.md):
# wordings of a chain or a second car hit ("... was struck from behind by
# a lorry, sending it into a stationary vehicle", "..., as was the car
# beside it": R4-M1, with R4-L1 and R4-L2) still put the reporter's plate
# on another car of the same make and model. The switch must stay off
# everywhere until that is solved. A safer design for a later try: drop
# the phrase naming the plate read off the photos ("bearing registration
# number ...", "(Plate: ...)") instead of rewriting it to the reporter's.
#
# A VIN: 17 letters and digits, both in it -- after its label ("VIN:",
# "chassis no.", "no. casis"), or, with none, written as a VIN is (capitals
# and digits, two or more of each, no I, O or Q: not "job ref
# JOB2026121600001X", round 1 L1) in a sentence that speaks of a VIN or
# chassis (_VIN_WORD: not "Policy V0123456789ABCDEF", "Part number
# 52119BZ23000A1B2C", round 2 L1).
_VIN_LABELLED = re.compile(
    r"(?P<pre>[,(]\s*)?(?P<label>\b(?:vin|chassis(?:\s+(?:no|number))?|frame\s+(?:no|number)"
    r"|(?:no|nombor)\.?\s+(?:casis|chasis|rangka))\b\.?)(?P<sep>\s*[:#-]\s*|\s+(?:(?:no|number)\.?\s*)?)"
    r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{17}(?![A-Za-z0-9])(?P<post>\s*[,)])?",
    re.IGNORECASE,
)
_VIN_BARE = re.compile(r"(?<![A-Za-z0-9])(?=(?:[A-HJ-NPR-Z]*\d){2})(?=(?:[0-9]*[A-HJ-NPR-Z]){2})"
                       r"[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])")
_VIN_WORD = re.compile(r"\b(?:vins?|chassis|chasis|casis|rangka)\b", re.IGNORECASE)
# A sentence saying the reporter's plate was given wrongly (round 1 H2):
# misreported / mistyped / a typo, or the plate (registration, plate
# number) is wrong or incorrect -- not "the bumper is incorrectly aligned",
# "a different paint shade", "inconsistent with a low-speed impact"; or
# setting another plate against it (round 2 H2): not correct, does not
# match, differs, instead, a mismatch, inconsistent with the typed /
# provided one, "while the reporter typed ...", tidak sama, berbeza,
# conflicts with (trial prep L1).
_SAYS_WRONG = re.compile(
    r"\bmis-?(?:report|typ|stat|enter|record|quot|read)\w*|\btypos?\b|\btypographical\b"
    r"|\b(?:wrong|incorrect)(?:ly)?\s+(?:typed|entered|given|stated|reported|recorded|quoted|plate|registration"
    r"|reg\b|number)"
    r"|\b(?:plate|registration|reg)\b(?:(?!\band\b)[^.;,]){0,40}?\b(?:is|was|are|were|be|been|appears?|seems?|looks?)"
    r"\s+(?:to\s+(?:be|have\s+been)\s+)?(?:wrong|incorrect)\b(?!ly)"
    r"|\bnot\s+(?:correct|right|accurate|valid|the\s+same)\b|\b(?:does|do|did)(?:\s+not|n['’]t)\s+"
    r"(?:match|correspond|agree)\b|\bdiffer(?:s|ed|ing)?\b|\bdifferent\s+(?:from|to|than)\b|\binstead\b"
    r"|\bmis-?match\w*|\binconsistent\s+with\s+(?:the\s+)?(?:typed|provided|reported|given|stated|entered)\b"
    r"|\b(?:while|whereas)\b[^.;]{0,60}?\b(?:typed|provided|reported|given|stated|entered)\b"
    r"|\b(?:tidak|tak)\s+(?:sama|sepadan|tepat|betul)\b|\bberbeza\b|\bberlainan\b"
    r"|\bconflict(?:s|ed|ing)?\s+with\b|\bin\s+conflict\b",
    re.IGNORECASE,
)
# "Wrong" / "incorrect" anywhere in a sentence that names a plate of the
# car's: the sentence calls a plate wrong (_cut_clauses, round 2 M2: "The
# plate number, recorded as TST 1214, appears to be incorrect").
_WRONG_WORD = re.compile(r"\b(?:wrong(?:ly)?|incorrect(?:ly)?)\b", re.IGNORECASE)
# A plate word as the car's identity or its number plate, for whether a
# clause setting plates against each other is about plates (round 2 H2).
_PLATE_TALK = re.compile(r"\b(?:plates?|registration|reg|plat)\b", re.IGNORECASE)
# What may stand between a name for the car and its plate, to the plate
# (_OURS_BEFORE, _named_ours): a comma or bracket, "bearing" / "with" /
# "registered as" / "dengan" / "bernombor", and a plate word ("registration
# number", "plate number", "Plate:", "reg. no.", "licence plate", "nombor
# pendaftaran") -- each optional.
_PLATE_LEAD = (
    r"(?:\s*[,(]\s*|\s+)(?:(?:bearing|with|registered\s+as|dengan|bernombor)\s+)?"
    r"(?:(?:the\s+)?(?:(?:licen[cs]e\s+|number\s+)?plates?|registration|reg\.?|plat|nombor\s+(?:plat|pendaftaran)"
    r"|no\.?\s+(?:plat|pendaftaran))(?:\s+(?:number|no\.?|plate))?\s*(?:(?:[:#]|\b(?:is|was)\b)\s*)?)?$"
)
# The insured car named right before a plate (round 2 M1): "the insured
# vehicle ABC 1234", "the insured vehicle, registration ABC 1234", "the
# reporter's car (plate ABC 1234)", "the insured vehicle's plate ABC 1234",
# "kenderaan / kereta yang diinsuranskan ABC 1234": only there is a plate
# known to be the car's rewritten (_clean_story) -- never after a plain "the
# vehicle", which can be another's ("The vehicle (ABC 1234) that rear-ended
# the insured car fled": trial prep M2). By its make and model:
# _named_ours (trial 20 Dec 2026).
_OURS_BEFORE = re.compile(
    r"(?:\b(?:insured|reporter['’]s|claimant['’]s|policy\s?holder['’]s|owner['’]s)\s+"
    r"(?:vehicle|car)(?:['’]s)?"
    r"|\b(?:kenderaan|kereta)\s+(?:yang\s+)?(?:diinsuranskan|diinsurans|pelapor))" + _PLATE_LEAD,
    re.IGNORECASE,
)
# The insured car by its make and model (trial 20 Dec 2026): on staging the
# AI named the plate it read off the photos in 5 stories of 5, each time
# right after the car's name -- "The white Honda Vezel bearing registration
# number ...", "involving a white Honda Vezel bearing plate number ...",
# "the insured white Honda Vezel bearing registration number ...", "The
# insured Honda Vezel (Plate: ...)" -- and each with the other car in the
# same clause ("struck from behind by another vehicle"), so neither
# _OURS_BEFORE nor a plate word in a clause with no other vehicle
# (_PLATE_BEFORE) took it. The words right before the plate are judged
# (_named_ours), not the whole clause: "another vehicle" elsewhere in it no
# longer stops the rewrite.
#
# Colours, English and Malay, and the words that shade one.
_COLOURS = ("white|black|silver|grey|gray|red|blue|green|yellow|orange|brown|gold|golden|beige|maroon|purple|bronze"
            "|champagne|putih|hitam|perak|kelabu|merah|biru|hijau|kuning|oren|jingga|coklat|emas|ungu")
_SHADES = "dark|light|bright|pearl|pearly|metallic|matte|matt|solid|gelap|cerah|metalik"
_COLOUR_WORDS = frozenset((_COLOURS + "|" + _SHADES).split("|"))
# A word for the car after its name ("the white Honda Vezel SUV").
_CAR_BODIES = r"vehicle|car|suv|mpv|sedan|saloon|hatchback|hatch|crossover|coupe|wagon|estate|pick-?up"
# Whose car: the insured's -- not a bare "owner's", which before a name
# can be anyone's ("the third party owner's Honda Vezel").
_OWNER_OF_OURS = r"(?:insured(?:['’]s)?|reporter['’]s|claimant['’]s|policy\s?holder['’]s)"
# After "insured", a name the draft may not have, as a story writes one:
# up to three capitalised words ("the insured Honda HR-V", "the insured
# Proton X70"). Only after "insured": there the car is ours whatever it is
# called.
_NAME_WORDS = r"(?-i:[A-Z][A-Za-z0-9-]*)(?:\s+(?-i:[A-Z][A-Za-z0-9-]*)){0,2}"
# Right before "a" / "the" and the car's name, words that make it the other
# party (_named_ours): "hit by a white Honda Vezel ...", "collided with the
# Honda Vezel ...", "a Myvi and a white Honda Vezel ...", "dilanggar oleh
# ...", and where a car stood beside ours ("parked near / beside / next to
# a white Honda Vezel ...": review of #129 H1) -- a car of the same make
# and model as the insured car.
_OTHER_PARTY_LEAD = re.compile(
    r"\b(?:by|with|into|onto|behind|against|from|and|or|nor|than|between|versus|vs\.?|hit|hits|struck|strikes"
    r"|striking|rammed|rams|ramming|bumped|bumps|knocked|knocks|rear-?ended|rear-?ending|collided|colliding|overtook"
    r"|overtaking|followed|following|chased|near|nearby|beside|next\s+to|alongside|opposite|past|oleh|dengan"
    r"|melanggar|dilanggar|merempuh|dirempuh|menghentam|dihentam|sebelah|berhampiran)"
    r"\s*$",
    re.IGNORECASE,
)
# Words before the name, anywhere in its sentence, that put another party
# in it (review of #129 H1): "The other vehicle, a white Honda Vezel ...",
# "the driver of a white Honda Vezel ...", "The culprit was a white Honda
# Vezel ...", "The at-fault party was ..." -- with _OTHER_VEHICLE's words
# ("third party", "TP", "another vehicle" ...).
_OTHER_PARTY_NOUN = re.compile(
    r"\b(?:drivers?|driver['’]s|motorists?|riders?|culprits?|offend\w*|at[\s-]fault|suspect\w*|perpetrators?"
    r"|second|pemandu|pesalah)\b",
    re.IGNORECASE,
)
# Words that, right before "insured" (or "the reporter's car"), make it
# not ours: "the third party's insured Honda Vezel ...", "the other
# insured vehicle", "the other driver's insured car", "their / his insured
# vehicle", "a second insured car", "non-insured" -- any owner's but ours
# (review of #129 round 3).
_OTHER_OWNER_END = re.compile(
    r"(?:\b(?:third[\s-]+party|3rd[\s-]+party|tp|t/p|other|another|second|both|their|his|her|its|pihak\s+ketiga)"
    r"(?:['’]s)?|['’]s|\b(?:non|un)-?)\s*$",
    re.IGNORECASE,
)
# The insured car said beside the name, as the same car: "the insured
# vehicle, a white Honda Vezel bearing ...", "... Honda Vezel (ABC 1234),
# the insured vehicle, ..." -- never "non-insured" (review of #129 H1).
# Here and in the patterns after a plate below, a run of spaces around a
# bracket or comma is read one way only ("\s*(?:\)\s*)?(?:,\s*)?", not
# "\s*\)?\s*,?\s*", which tried every split: 1.7 s for 400 spaces after a
# plate, 3 minutes for 2,000, the whole bot stopped meanwhile: review of
# #129 round 4 M2).
_OURS_SAID_BEFORE = re.compile(r"(?<![\w-])" + _OWNER_OF_OURS + r"\s+(?:vehicle|car)\s*[,(]\s*$", re.IGNORECASE)
_OURS_SAID_AFTER = re.compile(r"\s*(?:\)\s*)?,\s*(?:(?:which\s+is|being)\s+)?the\s+" + _OWNER_OF_OURS
                              + r"\s+(?:vehicle|car)\b(?!['’])(?=\s*(?:[,.)]|$))", re.IGNORECASE)
# After the plate, words that make a car named by its make and model the
# one that was hit (review of #129 H1): "... was struck / hit / rear-ended
# / damaged / stationary / stopped ...", "... sustained / suffered ...",
# "..., which was struck ...". Not "was parked" or "was travelling"
# (another car can be either), nor what a car did ("... rear-ended the
# vehicle", "... then fled", "... driven by the third party"): a car named
# so stays as written. Both cars of a collision are hit and damaged, so
# these count only with another vehicle named after them as what hit it
# (_named_ours: review of #129 round 2 M1).
_OURS_AFTER = re.compile(
    r"\s*(?:\)\s*)?(?:,\s*)?(?:(?:which|that)\s+(?:was|is|had\s+been|has\s+been)|was|is|had\s+been|has\s+been|got)\s+"
    r"(?:(?:later|allegedly|reportedly|initially)\s+)?"
    r"(?:struck|hit|rear-?ended|bumped|knocked|damaged|stationary|stopped|waiting|being\s+driven\s+by\s+the\s+insured)\b"
    r"|\s*(?:\)\s*)?(?:,\s*)?(?:sustained|suffered|incurred)\b",
    re.IGNORECASE,
)
# A sentence that ends right after the plate, after "collision / accident
# involving ..." ("Official loss assessment report for a rear-end collision
# involving a white Honda Vezel bearing plate number ...": trial 20 Dec
# 2026) -- never a hit-and-run, nor what the police look into, where the
# car named may be the one that ran (_INVOLVING_NOT: review of #129 round 2
# L1).
_INVOLVING_LEAD = re.compile(r"\b(?:collision|accident|crash)\s+involving\s*$", re.IGNORECASE)
_INVOLVING_NOT = re.compile(r"\b(?:hit[\s-]+and[\s-]+run|langgar[\s-]+lari|police|polis|investigat\w*|siasat\w*"
                            r"|fled|flee\w*|escaped|abscond\w*)\b", re.IGNORECASE)
# Before "the insured vehicle, a white Honda Vezel ...": a relative word or
# a collision verb makes the name the other car's ("The vehicle that struck
# the insured car, a white Honda Vezel (...), fled": review of #129 round
# 2 H1). "A rear-end collision involving the insured vehicle, a ..." stays
# ours.
_RELATIVE_OR_HIT = re.compile(
    r"\b(?:that|which|who|whose)\b|\b(?:struck|strikes|striking|hit|hits|hitting|rear-?ended|rear-?ending|rammed"
    r"|rams|collided|bumped|knocked|crashed|reversed|melanggar|merempuh|menghentam)\b",
    re.IGNORECASE,
)
# After the plate, our side as a person: "... was hit when the reporter
# reversed", "... was struck by the policyholder", "... by our client"
# (review of #129 round 2 M1): the car named is the one ours hit. The
# client, the complainant, the policy owner too (round 3).
_OUR_SIDE = re.compile(r"(?<![\w-])(?:reporter|policy\s?holder|policy\s?owner|claimant|assured|insured|our|ours|we"
                       r"|us|my|mine|client|customer|complainant|pelanggan|pengadu|pelapor|pemegang\s+polisi|kami"
                       r"|saya)\b", re.IGNORECASE)
# After the plate, whoever made the report or the claim ("... by another
# vehicle driven by the person who made this claim": round 3): ours.
_REPORT_WORDS = re.compile(r"\b(?:report(?!edly\b)\w*|claim\w*|lapor\w*|aduan|tuntutan)\b", re.IGNORECASE)
_SENTENCE_LEFT = re.compile(r"\s*(?:\)\s*)?$")
# What may come right after a plate that stands for the insured car (round
# 3): its bracket shut, the sentence's end, a comma, or a word going on
# about the car ("was", "sustained", "reversed" ...) -- not a word tying
# the plate to something else ("of the other car", "according to the third
# party", "on the lorry", "driver"), nor a bracket or a dash ("(the
# lorry's)").
_PLATE_THEN = re.compile(
    r"\s*(?:\)\s*)?(?:$|[.;,]|(?!(?:of|belong\w*|own\w*|according|from|on|in|at|for|to|per|as|by|with|without|via|under"
    r"|near|beside|behind|than|like|unlike|not|nor|instead|rather|driv\w*|owner\w*|rider\w*|plate\w*|milik|kepunyaan"
    r"|kepada|dari|pada|untuk|oleh|bagi|seperti|bukan|pemandu|pemilik|di)\b)[A-Za-z])",
    re.IGNORECASE,
)
# After a plate and a comma, words naming a car or what it is ("..., ABC
# 1234, the lorry's plate, ...", "..., ABC 1234, being the third party's
# ..."): only ", the insured vehicle," (_OURS_SAID_AFTER) is ours there.
_PLATE_THEN_NAMED = re.compile(r"\s*(?:\)\s*)?,\s*(?:the|a|an|its|their|his|her|this|that|being|which\s+is|i\.?e\.?)\b",
                               re.IGNORECASE)
# Right after a plate (or after ", the insured vehicle," that follows it),
# a list going on: "The insured vehicle, ABC 1234 and a lorry collided",
# "A white Honda Vezel ABC 1234, the insured vehicle, and a lorry ..."
# (round 3): the plate may be any item of it.
_LIST_AFTER = re.compile(r"\s*(?:\)\s*)?(?:,\s*)?(?:and|or|&|nor|plus|vs\.?|versus|v\.|dan|atau|serta|as\s+well\s+as"
                         r"|along\s+with|together\s+with)(?![\w-])", re.IGNORECASE)
# The words before the insured car's name leave it the subject of its
# sentence: nothing but "The", or opening phrases ending in a comma ("On
# the reported date, the insured vehicle ..."), or "collision / accident /
# crash involving (the)" (review of #129 round 3 M1). Not "The car that
# struck / The vehicle behind / following / in front of the insured car
# (...)", "The insured driver noted plate ...": the plate may be another
# car's. _ONE_OPENING: at most one opening phrase, for a car named by its
# make and model alone. Each phrase ends at its comma and the space after
# it goes to the next, so a long list of commas is matched in one pass
# (review of #129 round 4 M2: "\s*(?:[^,;()]*,\s*)*" tried every split of
# the spaces, 15.7 s for 25 commas, the whole bot stopped meanwhile).
_OPENINGS = re.compile(r"(?:[^,;()]*,)*\s*(?:the\s+)?", re.IGNORECASE)
_ONE_OPENING = re.compile(r"(?:[^,;()]*,)?\s*(?:the\s+)?", re.IGNORECASE)
_INVOLVING_THE = re.compile(r"\b(?:collision|accident|crash)\s+involving\s+(?:the\s+)?$", re.IGNORECASE)
# In an opening phrase before a car named by its make and model alone,
# words that bring in another car or a sequence of events ("Then / Also /
# Meanwhile, a white Honda Vezel ...", "In the chain collision, a ...",
# "The car in front braked, a ..."): it may be another car (round 3).
_SEQUENCE = re.compile(r"\b(?:then|meanwhile|later|subsequently|next|also|too|as\s+well|likewise|similarly|another"
                       r"|second|both|turut|juga|kemudian)\b", re.IGNORECASE)
_VEHICLE_NOUN = (r"(?:vehicles?|cars?|lorry|lorries|trucks?|bus|buses|vans?|taxis?|cabs?|motorcycl\w*|motorbikes?"
                 r"|bikes?|trailers?|pick-?ups?|suvs?|mpvs?|kenderaan|kereta|lori|motosikal|bas|teksi)")
_VEHICLE_WORD = re.compile(r"\b" + _VEHICLE_NOUN + r"\b", re.IGNORECASE)
# More than two cars in it: a car named by its make and model may be any
# of them (round 3 M3).
_MANY_CARS = re.compile(r"\b(?:chain|pile-?up|multi-?(?:vehicle|car)|(?:two|three|four|2|3|4)-?(?:vehicle|car)"
                        r"|(?:two|three|several|multiple)\s+(?:vehicles|cars))\b", re.IGNORECASE)
# What hit it, named right after the hit (review of #129 round 3 L2): "...
# struck from behind by another vehicle", "... rear-ended by a lorry", "...
# hit by the third party" -- never "the vehicle" / "the car", which may be
# ours, nor a vehicle merely near it ("... waiting behind a bus when it was
# struck").
_HIT_BY = re.compile(
    r"\b(?:struck|hit|rear-?ended|bumped|knocked|rammed|side-?swiped)\s+"
    r"(?:(?:from\s+(?:behind|the\s+(?:rear|side|back))|at\s+the\s+(?:rear|back)|in\s+the\s+(?:rear|back))\s+)?"
    r"by\s+(?:(?:another|an?|the\s+other|some)\s+(?:[\w'’-]+\s+){0,3}?" + _VEHICLE_NOUN
    + r"|(?:an?\s+|the\s+)?(?:third[\s-]+party|3rd[\s-]+party|tp)\b(?:['’]s)?)\b",
    re.IGNORECASE,
)
# After the plate, a chain or a second car: "... and pushed into the
# stationary car", "..., which then hit our car", "... then collided with
# the car in front", "... when it hit the car ahead", "... causing it to
# hit ...", "... was also struck ..." (round 3 M3): the car named may be
# any of them. Nor a car that fled ("... was struck by another vehicle and
# fled"): the insured car does not.
_CHAIN_AFTER = re.compile(
    r"\b(?:pushed|shunted|propelled|forced|thrown|spun|ploughed|careered|causing|caused)\b"
    r"|\band\s+(?:then\s+)?(?:fled|escaped|drove\s+off|sped\s+off|left\s+the\s+scene)\b"
    r"|\b(?:then|and|before|which|that|it)\s+(?:then\s+|had\s+|also\s+)?(?:hit|struck|collided|crashed|rear-?ended"
    r"|rammed|bumped|knocked|reversed)\b"
    r"|\bto\s+(?:hit|strike|collide|crash|rear-?end|ram|bump)\b"
    r"|\b(?:also|too|as\s+well|likewise|similarly|in\s+turn|turut|juga)\b"
    r"|\bthe\s+(?:car|vehicle)\s+(?:in\s+front|ahead|behind)\b",
    re.IGNORECASE,
)
# The story's other sentences, for a car named by its make and model
# alone (round 3): a driver or rider in them ("The driver was reversing
# out of a bay. The white Honda Vezel ... was struck by another vehicle"),
# and the name may be another car's; so too any vehicle in a sentence
# before it ("The vehicle was stationary. A white Honda Vezel ... was
# struck ..."), or in one after it but "the vehicle" / "the car" going back
# to it ("... involving a white Honda Vezel bearing plate number ... The
# incident occurred while the vehicle was stationary": trial 20 Dec 2026).
_STORY_DRIVING = re.compile(r"\b(?:driv\w*|rider|riding|rode|motorist|pemandu|memandu|penunggang|revers\w*"
                            r"|undur\w*)\b", re.IGNORECASE)
_BACK_TO_IT = re.compile(r"\b(?:the|this|its)\s+(?:vehicle|car|kenderaan|kereta)\b(?!['’]?\s*(?:in\s+front|ahead"
                         r"|behind|beside|next|alongside|opposite|that|which|who|depan|belakang|sebelah|yang))",
                         re.IGNORECASE)
# A collision verb before "involving ..." ("It rear-ended the car ahead in
# an accident involving a white Honda Vezel ...": round 3 L1).
_HIT_VERB = re.compile(r"\b(?:struck|strikes|hit|hits|rear-?ended|rammed|collided|bumped|knocked|crashed|reversed)\b",
                       re.IGNORECASE)
# A plate word right before a plate ("plate ABC 1234", "registration:
# ABC 1234"): the plate is rewritten when its clause is about the insured
# car (_OUR_CAR) and no other vehicle (round 2 M1), nor a car beside it
# (_BESIDE: "The insured car was parked beside a white Honda Vezel bearing
# plate ABC 1234", review of #129 H1; "struck from behind" is no car
# beside it).
_PLATE_BEFORE = re.compile(r"\b(?:(?:number\s+)?plates?|registration|reg\.?|plat|nombor\s+plat)"
                           r"(?:\s+(?:number|no\.?))?\s*(?:(?:[:#]|\b(?:is|was)\b)\s*)?(?:\(\s*)?$", re.IGNORECASE)
_OUR_CAR = re.compile(r"(?<![\w-])(?:insured|reporter['’]s|claimant['’]s|policy\s?holder['’]s|diinsuranskan"
                      r"|our\s+(?:car|vehicle))\b", re.IGNORECASE)
# Between "the insured ..." and a plate word, only the car and where on it
# ("The insured vehicle's rear plate ...", "the insured car bearing
# registration ..."): not "The insured driver noted plate ...", "The
# insured car was overtaking a car bearing plate ..." (round 3).
_OUR_PLATE_BETWEEN = re.compile(
    r"\s*(?:['’]s\s+)?(?:(?:vehicle|car|kenderaan|kereta)(?:['’]s)?\s+)?"
    r"(?:(?:rear|front|back|number|licen[cs]e|registration|bearing|with|its|yang|bernombor|dengan)\s+)*",
    re.IGNORECASE,
)
_BESIDE = re.compile(r"\b(?:near|nearby|beside|next\s+to|alongside|opposite|past|(?<!\bfrom\s)behind|in\s+front\s+of"
                     r"|sebelah|berhampiran)\b", re.IGNORECASE)
# A clause that can't stand alone once the clause before it went (round 2
# M2): it starts with "which", "that", "is", "recorded", "appears" ... or
# has no verb ("plate, tail lamp and bumper").
_DANGLING = re.compile(r"(?:which|who|whom|whose|that|is|are|was|were|recorded|registered|appears?|seems?|reads?"
                       r"|reading|shown|showing|as|being|has|have|had|differs?|instead)\b", re.IGNORECASE)
# A relative word: the clause it starts belongs to the one before it, even
# after an aside ("..., the photos show ABC 1234, which ...").
_RELATIVE = re.compile(r"(?:which|who|whom|whose|that)\b", re.IGNORECASE)
# The plate as given by the reporter: "typed TST 1214", "provided as ...".
_PLATE_GIVEN = re.compile(r"\b(?:typed|given|provided|reported|stated|entered|recorded|quoted|keyed)\b",
                          re.IGNORECASE)
_VERB = re.compile(r"\b(?:is|are|was|were|be|been|has|have|had|do|does|did|will|would|can|could|may|might|must"
                   r"|shall|should|hit|hits|ran|went|came|got|took|saw|left|struck|drove|shows?|appears?|seems?"
                   r"|reads?|sustained|ada|telah|sudah|sedang|ialah|adalah|\w{2,}ed|di\w{3,}|ter\w{3,}|ber\w{3,}"
                   r"|me[mn]\w{3,})\b", re.IGNORECASE)
# The plate as the car's identity, not the number plate part ("the rear
# number plate is cracked", "the plate holder"): "plate number",
# "registration", "reg no", "vehicle number", or a plain "plate".
_PLATE_ID = re.compile(r"\b(?:plate\s+(?:number|no)|registration|reg\.?\s*(?:no|number)|(?:vehicle|car)\s+(?:number|no)"
                       r"|nombor\s+plat|(?<!number\s)(?<!rear\s)(?<!front\s)plates?(?!\s+(?:holder|bracket|lamp|light"
                       r"|frame|garnish|panel|area)))\b", re.IGNORECASE)
# Words of the accident or the damage: a clause with one is never taken
# out (round 1 H2), whatever else it says.
_STORY_FACT = re.compile(
    _POSITIVE.pattern + r"|\b(?:accident|incident|collid\w*|collision|impact\w*|crash\w*|revers\w*|rear-?ended"
    r"|struck|knocked|bumped|parked|parking|langgar\w*|kemalangan|dent\w*|damage\w*|repair\w*|replac\w*)\b",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)|\n")
# A full stop that ends an abbreviation, not a sentence ("Reg. No. ...").
_ABBREVIATION = re.compile(r"\b(?:no|nos|reg|mr|mrs|ms|dr|e\.g|i\.e|approx|vs|jln|tmn|sdn|bhd|st|rd)\.$",
                           re.IGNORECASE)
# A sentence's clauses: split at a comma or semicolon, and at "but",
# "however", "although", "though", "whereas", "yet" (with the comma before).
_CLAUSE_JOIN = re.compile(r"(\s*[,;]\s*(?:(?:but|however|although|though|whereas|yet)\b,?\s*)?"
                          r"|\s+(?:but|however|although|though|whereas|yet)\b,?\s*)", re.IGNORECASE)
# An aside in brackets: "(shown as ABC 1234 in photo P02)".
_ASIDE = re.compile(r"\s*\(([^()]*)\)")
# A joining word left first once the clause before it went ("..., and the
# boot lid is dented" -> "The boot lid is dented").
_LEADING_JOIN = re.compile(r"^(?:and|but|however|although|though|whereas|yet|so|while)\b,?\s*", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    """The text in sentences, each with its end mark; joined, the text."""
    out, start = [], 0
    for end in _SENTENCE_END.finditer(text):
        if end.group(0) == "." and _ABBREVIATION.search(text[start:end.end()]):
            continue
        out.append(text[start:end.end()])
        start = end.end()
    if start < len(text):
        out.append(text[start:])
    return out


def _tidy(text: str) -> str:
    """What is left once words were taken out of a story: no empty
    brackets, doubled spaces or commas, or space before a mark."""
    text = re.sub(r"\(\s*[,;:]?\s*\)|\[\s*\]", "", text)
    text = re.sub(r"\(\s*[,;]\s*", "(", text)
    text = re.sub(r"\s*[,;]\s*\)", ")", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([,.;:!?)])", r"\1", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r",\s*([,.;:!?])", r"\1", text)
    text = re.sub(r"[ \t]+\n|\n[ \t]+", "\n", text)
    return text.strip()


def _drop_vins(text: str) -> str:
    """The text with no VIN (_VIN_LABELLED, _VIN_BARE). A labelled one goes
    with its label when the label is "VIN:" or the VIN is an aside ("(chassis
    no. ...)", ", VIN ...,"), its brackets or commas too; inside brackets
    with more in them, the label goes too and the brackets stay ("(chassis
    no. ..., plate ABC 1234)" -> "(plate ABC 1234)", "(TST 1214, VIN ...)"
    -> "(TST 1214)": trial prep L1); else the label stays as the noun it is
    ("The VIN PM2L... was visible" -> "The VIN was visible": round 1 L1)."""
    def labelled(found: re.Match) -> str:
        pre, post = (found.group("pre") or "").strip(), (found.group("post") or "").strip()
        at_end = not found.string[found.end():].strip()
        if (pre, post) in {("(", ")"), (",", ",")} or (pre == "," and at_end):
            return ""
        if pre == "(" or post == ")":
            return ("(" if pre == "(" else "") + (")" if post == ")" else "")
        if re.search(r"[:#-]", found.group("sep")):
            return (found.group("pre") or "") + (found.group("post") or "")
        return (found.group("pre") or "") + found.group("label") + (found.group("post") or "")

    cleaned = _VIN_LABELLED.sub(labelled, text)
    return _VIN_BARE.sub("", cleaned) if _VIN_WORD.search(text) else cleaned


# A plate as a story may write it that _plate_shapes leaves out (trial 20
# Dec 2026; the story's known plates only, _plates_at): after a plate
# word's "no." ("reg. no. ABC 1234", "registration no. ABC 1234"), and
# with its last letter joined on ("ABC1234X").
_PLATE_NO_BEFORE = re.compile(r"\b(?:reg(?:istration)?|plate|vehicle|car)\.?\s+no\.?\s*$", re.IGNORECASE)
_PLATE_JOINED = re.compile(r"\b[A-Za-z]{1,3}\s?[1-9]\d{0,3}[A-Za-z]\b")


def _plates_at(text: str, keys) -> list[tuple[int, int]]:
    """Where the text names one of these plates (keys, _plate_key), in
    order: as _plate_shapes reads plates, after a plate word's "no." too,
    or with the last letter joined on (_PLATE_NO_BEFORE, _PLATE_JOINED:
    trial 20 Dec 2026)."""
    spans = [span for span, _ in _plate_shapes(text, plate_no=True) if _plate_key(text[span[0]:span[1]]) in keys]
    for found in _PLATE_JOINED.finditer(text):
        if _plate_key(found.group(0)) in keys and not any(s < found.end() and found.start() < e for s, e in spans):
            spans.append(found.span())
    return sorted(spans)


def _clause_joins(body: str) -> list[re.Match]:
    """Where a story's sentence joins its clauses (_CLAUSE_JOIN), never
    inside brackets: "(Plate: ABC 1234 per photos; TST 1214 per reporter)
    was struck ..." is one clause (review of #129 M1, where a cut there
    left "TST 1214 per reporter) was struck ...")."""
    return [join for join in _CLAUSE_JOIN.finditer(body)
            if body.count("(", 0, join.start()) <= body.count(")", 0, join.start())]


def _clause_in_story(body: str, span: tuple[int, int]) -> str:
    """The clause of a story's sentence around span (_clause_joins)."""
    start, end = 0, len(body)
    for join in _clause_joins(body):
        if join.end() <= span[0]:
            start = join.end()
        elif join.start() >= span[1]:
            end = join.start()
            break
    return body[start:end]


def _cut_clauses(body: str, plate_key: str, not_ours) -> str:
    """One sentence (without its end mark) with the plate talk taken out
    (_clean_story step 2). The plates known: the reporter's (plate_key) and
    not_ours.

      * a sentence with no fact of the accident or the damage (_STORY_FACT),
        nor another vehicle, that names a plate and calls one wrong or sets
        plates against each other (_SAYS_WRONG; or "wrong" / "incorrect"
        with a known plate in it) goes whole: "Plate ABC 1234 is not
        correct.", "The plate in the photos (ABC 1234) does not match the
        plate provided." (round 2 H2/M2);
      * otherwise an aside in brackets or a clause that names a plate of
        not_ours where the sentence names the reporter's plate elsewhere
        ("Vehicle TST 1214, shown as ABC 1234 in photo P02, was ..."), or
        calls the plate wrong or sets plates against each other, naming a
        plate (_PLATE_ID or a known one), goes -- never one with a fact in
        it, nor one about another vehicle; once one went, a clause that only
        talks of a known plate, with a plate word or as given ("The reporter
        typed the plate as TST 1214", "the reporter typed TST 1214") goes
        too -- never one without a plate's value,
        such as a list's "plate" ("the boot lid, plate, tail lamp and
        bumper": round 2 M2);
      * clauses split only outside brackets (_clause_joins: review of #129
        M1);
      * a clause left first, or after a cut that wasn't an aside between
        commas, that can't stand alone (_DANGLING: "which differs ...",
        "recorded as ..."; or no verb), or one starting "which" / "that"
        after any cut (_RELATIVE), or what is left having no verb at all
        ("The plate": trial prep L1), or a bracket left alone (review of
        #129 M1): the sentence goes whole when it has no fact, else stays as
        it was (round 2 M2).
    The body unchanged when nothing goes, its leading space kept; "" when
    all of it goes."""
    known = set(not_ours) | {plate_key}

    def ours(text: str) -> bool:
        return plate_key in {_plate_key(text[s:e]) for (s, e), _ in _plate_shapes(text)}

    def facts(text: str) -> bool:
        return bool(_STORY_FACT.search(text) or _OTHER_VEHICLE.search(text))

    def plate_said(text: str) -> bool:
        return bool(_PLATE_ID.search(text) or _plates_at(text, known))

    def cut(piece: str, rest: str) -> bool:
        if facts(piece):
            return False
        if _plates_at(piece, not_ours) and ours(rest):
            return True
        return bool(_SAYS_WRONG.search(piece) and plate_said(piece))

    if not facts(body) and ((_SAYS_WRONG.search(body) and plate_said(body))
                            or (_WRONG_WORD.search(body) and _plates_at(body, known))):
        return ""
    whole, lead = body, body[:len(body) - len(body.lstrip())]
    gone = False
    for found in reversed(list(_ASIDE.finditer(body))):
        if cut(found.group(1), body[:found.start()] + " " + body[found.end():]):
            body, gone = body[:found.start()] + body[found.end():], True
    clauses, joins, start = [], [""], 0
    for join in _clause_joins(body):
        clauses.append(body[start:join.start()])
        joins.append(join.group(0))
        start = join.end()
    clauses.append(body[start:])
    keep = [not cut(clause, " ".join(c for j, c in enumerate(clauses) if j != i)) for i, clause in enumerate(clauses)]
    if not all(keep) or gone:
        keep = [kept and not ((_PLATE_ID.search(clause) or _PLATE_GIVEN.search(clause)) and _plates_at(clause, known)
                              and not facts(clause)) for kept, clause in zip(keep, clauses)]
        gone = True
    if not gone:
        return body
    for i, clause in enumerate(clauses):
        if not keep[i] or i == 0 or keep[i - 1]:
            continue
        last = max((j for j in range(i) if keep[j]), default=None)
        rest = _LEADING_JOIN.sub("", clause.strip())
        if last is not None and joins[last + 1].strip() == "," and joins[i].strip() == "," \
                and not _RELATIVE.match(rest):
            continue  # an aside between commas went: the clauses either side join
        if _DANGLING.match(rest) or not _VERB.search(rest):
            return whole if facts(whole) else ""
    out = ""
    for i, clause in enumerate(clauses):
        if not keep[i]:
            continue
        if not out:
            out = _LEADING_JOIN.sub("", clause.lstrip())
            out = out[:1].upper() + out[1:]
            continue
        if keep[i - 1]:
            out += joins[i] + clause
            continue
        last = max(j for j in range(i) if keep[j])
        before, after = joins[last + 1].strip(), joins[i].strip()
        out += (" " if before == "," and after == "," else joins[i]) + clause
    if out and not _VERB.search(out):
        # What is left has no verb: the first clause alone ("The plate,
        # given as TST 1214, is shown as ABC 1234" -> "The plate": trial
        # prep L1).
        return whole if facts(whole) else ""
    if out.count("(") != out.count(")") and whole.count("(") == whole.count(")"):
        # A bracket left open or shut alone: never a broken sentence
        # (review of #129 M1).
        return whole if facts(whole) else ""
    return lead + out if out else out


def _car_names(make, model) -> str:
    """The draft's car as a story may name it, as a pattern: make and model,
    the model, or the make ("Honda Vezel", "Vezel", "Honda") -- the model
    also by its first words ("Vezel" for a "Vezel 1.5 RS"), and without the
    make when it starts with it ("Honda Vezel" as the model); "HR-V" also as
    "HRV" or "HR V". A part of a name of fewer than two letters and digits,
    or with no letter ("3" of "3 Series"), names nothing. "" for none."""
    def chunks(value) -> list[str]:
        return re.findall(r"[A-Za-z0-9]+", str(value or ""))

    def pattern(words: list[str]) -> str:
        return r"[\s.-]*".join(re.escape(word) for word in words)

    def names_a_car(words: list[str]) -> bool:
        joined = "".join(words)
        return len(joined) >= 2 and bool(re.search(r"[A-Za-z]", joined))

    make_words, model_words = chunks(make), chunks(model)
    if make_words and [w.lower() for w in model_words[:len(make_words)]] == [w.lower() for w in make_words]:
        model_words = model_words[len(make_words):]
    models = [pattern(model_words[:n]) for n in range(len(model_words), 0, -1) if names_a_car(model_words[:n])]
    names = [pattern(make_words) + r"\s+" + name for name in models] if names_a_car(make_words) else []
    names += models
    if names_a_car(make_words):
        names.append(pattern(make_words))
    return "|".join(f"(?:{name})" for name in names)


@lru_cache(maxsize=64)
def _named_ours_patterns(make, model, colour) -> tuple:
    """_named_ours's patterns for a draft's make, model and colour (trial
    20 Dec 2026), the first two each to the plate (_PLATE_LEAD):

      * the insured car by name: "the insured (colour) <name>", "the
        insured Honda Vezel (Plate: ", "the insured's white Myvi, plate ",
        and in Malay "(kereta) <name> (colour) yang diinsuranskan" -- the
        name the draft's (_car_names) or up to three capitalised words
        (_NAME_WORDS), a word for the car after it ("SUV", "car") or the
        word alone ("the insured white car");
      * "a" / "an" / "the", a colour and the draft's make and/or model:
        "the white Honda Vezel bearing registration number ", "a white
        Honda Vezel bearing plate number " -- None when the draft names no
        make or model. A colour here is the draft's own (or a word that
        shades it, "pearl white") when the draft has one: "the black
        Honda Vezel" beside a white one is another car; with none, any;
      * anywhere in a story, the draft's make or model named as another
        party's ("hit by a white Honda Vezel", "the third party's Honda
        Vezel", "two white Honda Vezels", "the other Honda": review of
        #129 H1), or as the car another hit ("the insured vehicle struck a
        stationary white Honda Vezel": round 2 M1) -- None as the second
        is.

    The first two have a named group, "np", where the name starts."""
    names = _car_names(make, model)
    name = f"(?:{names}|{_NAME_WORDS})" if names else f"(?:{_NAME_WORDS})"
    any_colour = rf"(?:(?:{_COLOURS}|{_SHADES})\s+){{0,2}}"
    year = r"(?:(?:19|20)\d\d\s+)?"
    insured = re.compile(
        rf"(?P<np>(?<![\w-]){_OWNER_OF_OURS}\s+{year}{any_colour}(?:{name}(?:\s+(?:{_CAR_BODIES}))?|(?:{_CAR_BODIES}))"
        rf"|\b(?:(?:kereta|kenderaan)\s+)?{name}(?:\s+(?:{_COLOURS}|{_SHADES})){{0,2}}\s+(?:yang\s+)?"
        rf"(?:diinsuranskan|diinsurans))(?:['’]s)?" + _PLATE_LEAD,
        re.IGNORECASE,
    )
    if not names:
        return insured, None, None
    words = re.findall(r"[A-Za-z]+", str(colour or ""))
    if any(word.lower() in _COLOUR_WORDS for word in words):
        colours = "|".join(re.escape(word) for word in words) + "|" + _SHADES
    else:
        colours = _COLOURS + "|" + _SHADES
    named = re.compile(
        rf"(?P<np>\b(?:a|an|the)\s+{year}(?:(?:{colours})\s+){{0,2}}(?:{names})(?:\s+(?:{_CAR_BODIES}))?)"
        rf"(?:['’]s)?" + _PLATE_LEAD,
        re.IGNORECASE,
    )
    shade = (rf"(?:(?:{_COLOURS}|{_SHADES}|other|another|stationary|parked|stopped|moving|oncoming|(?:19|20)\d\d)"
             rf"\s+){{0,3}}")
    other = re.compile(
        r"\b(?:by|with|into|onto|against|behind|third[\s-]+party(?:['’]s)?|3rd[\s-]+party(?:['’]s)?|tp|t/p|other"
        r"|another|second|drivers?|driver['’]s|culprit|offending|at[\s-]fault|oleh|dengan|pihak\s+ketiga"
        r"|struck|strikes|hit|hits|rear-?ended|rammed|bumped|knocked|overtook|melanggar|merempuh|menghentam)"
        rf"\s+(?:(?:a|an|the|sebuah)\s+)?{shade}(?:{names})(?:e?s)?\b"
        rf"|\b(?:both|two)\s+(?:(?:vehicles?|cars?)\s+(?:were|are)\s+)?{shade}(?:{names})(?:e?s)?\b",
        re.IGNORECASE,
    )
    return insured, named, other


def _names_other_party(text: str) -> bool:
    """Whether the words name another party: another vehicle
    (_OTHER_VEHICLE) or its driver, the culprit ... (_OTHER_PARTY_NOUN)."""
    return bool(_OTHER_VEHICLE.search(text) or _OTHER_PARTY_NOUN.search(text))


def _ours_subject(text: str) -> bool:
    """Whether the words before "the insured ..." (or "the reporter's car",
    "our car") in its sentence leave the insured car the subject, owned by
    no one else: nothing but "The" or opening phrases ending in a comma, or
    "collision / accident / crash involving (the)" (_OPENINGS,
    _INVOLVING_THE, _OTHER_OWNER_END: review of #129 round 3). "The car that
    struck the insured vehicle (ABC 1234) fled", "The vehicle behind the
    insured car (ABC 1234) ...", "the other driver's insured car" -- the
    plate may be another car's, so no."""
    return bool(_OPENINGS.fullmatch(text) or _INVOLVING_THE.search(text)) and not _OTHER_OWNER_END.search(text)


def _named_ours(body: str, span: tuple[int, int], car: tuple, bare: bool = True,
                others: tuple[str, str] = ("", "")) -> bool:
    """Whether the words right before the plate at span name the insured
    car by its make and model (trial 20 Dec 2026; _named_ours_patterns).

    "the insured (white) Honda Vezel ..." as the subject of its sentence
    (_ours_subject: not "The car that struck the insured Honda Vezel (...)",
    nor after "the third party's", "the other", "their": review of #129
    round 3).

    "a / the (white) Honda Vezel ..." (car: the draft's make, model and
    colour) only when bare (the story never names that make or model as
    another party's, nor does the draft: _clean_story), nothing says it is
    another car, and something says it is the one hit (review of #129 H1,
    where it put the reporter's plate on the other car in 45 wordings of
    56, and round 2):
      * nothing before it, in its sentence, names another party
        (_names_other_party: "The other vehicle, a white Honda Vezel ...",
        "the driver of a white Honda Vezel ...", "The culprit was a ..."),
        nor the insured car or our side apart from it, nor more than two
        cars ("chain", "two-car": _MANY_CARS), nor another plate (round 3),
        and it doesn't follow "by", "with", "and", "near", "beside" ...
        (_OTHER_PARTY_LEAD);
      * and one of:
          - the sentence says it is the insured car, the insured car its
            subject ("The insured vehicle, a white Honda Vezel ...": never
            after a relative word, a collision verb or a place or role --
            "The vehicle that struck / behind / following the insured car,
            a ...": _ONE_OPENING, _RELATIVE_OR_HIT, round 2 H1 and round 3
            M1; "The white Honda Vezel (...), the insured vehicle, ..." with
            nothing before the name but an opening phrase -- not "To avoid
            a white Honda Vezel (...), the insured car braked": round 3 M2);
          - the name the subject (nothing before it but one opening phrase
            naming no car, nor "then", "also", "meanwhile" ...: _SEQUENCE),
            the car hit, and another vehicle named right after as what hit
            it ("... sustained damage when it was struck from behind by
            another vehicle", "... was rear-ended by a lorry": _OURS_AFTER,
            _HIT_BY, round 3 L2), with no chain or second car after it
            ("... and pushed into the car in front", "... which then hit our
            car", "... was also struck", "... and fled": _CHAIN_AFTER, round
            3 M3), our side or the report not named after it ("... by the
            policyholder", "... when the reporter reversed", "... driven by
            whoever made this claim": _OUR_SIDE, _REPORT_WORDS, round 2 M1
            and round 3), and the car alone in its story (others: the
            story's sentences before and after it, _clean_story): no other
            sentence names our side, a driver, a collision verb, another
            party or the car's name, none before it a vehicle, none after
            it a vehicle but "the vehicle" going back to it
            (_STORY_DRIVING, _BACK_TO_IT, round 3);
          - the sentence ends after "collision / accident involving ..."
            (never a hit-and-run, nor what the police look into, nor after a
            collision verb: _INVOLVING_NOT, _HIT_VERB, round 2 and 3 L1),
            the car alone in its story (others, as above).
    "... rear-ended the vehicle", "... then fled", "... driven by the third
    party", "... parked nearby", "... sustained front damage" or "... was
    stationary" with no other vehicle named after it (both cars of a
    collision are hit and damaged: round 2 M1) stay as written. In doubt
    the plate stays
    as written: a plate the AI read for the car, left in the story, says
    less than the reporter's plate put on another car. A later mention of
    the same plate after a plain "the vehicle" is not rewritten either
    (trial prep M2 stands)."""
    insured, named, _ = _named_ours_patterns(*car)
    before, after = body[:span[0]], body[span[1]:]
    found = insured.search(before)
    if found is not None:
        return _ours_subject(before[:found.start("np")])
    found = named.search(before) if named is not None and bare else None
    if found is None:
        return False
    lead = before[:found.start("np")]
    said = _OURS_SAID_BEFORE.search(lead)
    if said is not None:
        head = lead[:said.start()]
        return bool(_ONE_OPENING.fullmatch(head) or _INVOLVING_THE.search(head)) \
            and not (_names_other_party(head) or _RELATIVE_OR_HIT.search(head))
    if _OTHER_PARTY_LEAD.search(lead) or _names_other_party(lead) or _OUR_CAR.search(lead) \
            or _OUR_SIDE.search(lead) or _SEQUENCE.search(lead) or _MANY_CARS.search(body):
        return False
    if any(_plate_shapes(before + " " + after, plate_no=True)):
        return False  # another plate in the sentence: which is whose? (round 3)
    # Alone in its story: no other sentence names our side, a driver, a
    # collision verb ("The car struck it"), another party or the car's name
    # again, none before it a vehicle, none after it a vehicle but "the
    # vehicle" going back to it (round 3).
    earlier, later = others
    story = earlier + " " + later
    names = _car_names(car[0], car[1])
    alone = not (_OUR_SIDE.search(story) or _names_other_party(story) or _STORY_DRIVING.search(story)
                 or _HIT_VERB.search(story) or (names and re.search(rf"\b(?:{names})", story, re.IGNORECASE))
                 or _VEHICLE_WORD.search(earlier) or _VEHICLE_WORD.search(_BACK_TO_IT.sub(" ", later)))
    if _SENTENCE_LEFT.fullmatch(after):
        return bool(alone and _INVOLVING_LEAD.search(lead) and not _INVOLVING_NOT.search(lead)
                    and not _HIT_VERB.search(lead))
    if not _ONE_OPENING.fullmatch(lead) or _VEHICLE_WORD.search(lead) or _RELATIVE_OR_HIT.search(lead):
        return False
    said = _OURS_SAID_AFTER.match(after)
    if said is not None:
        return not _LIST_AFTER.match(after[said.end():])
    if not alone or _OUR_CAR.search(after) or _OUR_SIDE.search(after) or _CHAIN_AFTER.search(after) \
            or _REPORT_WORDS.search(after):
        return False
    first = re.split(r"[;:]|\s(?:but|however|whereas|although|though)\b", after, maxsplit=1)[0]
    return bool(_OURS_AFTER.match(after) and _HIT_BY.search(first))


def _stands_for_ours(body: str, span: tuple[int, int], car: tuple = (None, None, None), bare: bool = True,
                     others: tuple[str, str] = ("", "")) -> bool:
    """Whether the plate at span in a story's sentence stands for the
    insured car (round 2 M1): the insured car named right before it, the
    subject of its sentence (_OURS_BEFORE, _ours_subject: "the insured
    vehicle ABC 1234", "the reporter's car (ABC 1234)"; not "The car that
    struck the insured vehicle (ABC 1234) fled": review of #129 round 3; by
    its make and model, car the draft's make, model and colour: _named_ours,
    trial 20 Dec 2026), or a plate word right before it in a clause whose
    subject is the insured car, with only the car and where on it between
    them ("the insured vehicle's rear plate ABC 1234": _OUR_PLATE_BETWEEN),
    no other vehicle and no car beside it (not "The insured car was parked
    beside a white Honda Vezel bearing plate ...", "The insured vehicle was
    struck by a car bearing plate ...", "The insured driver noted plate
    ...": _BESIDE, review of #129 H1 and round 3). Never a plate with more
    words after it in its brackets ("(ABC 1234 per the third party)": round
    3), nor one that owns what follows it ("..., ABC 1234's victim, ...":
    round 3), nor one a list goes on after ("The insured vehicle, ABC 1234
    and a lorry ...", "..., ABC 1234, WXY 5678 and ...": _LIST_AFTER, round
    3), nor one followed by anything but its bracket shut, the sentence's
    end, a comma or a word going on about the car ("..., plate ABC 1234 of
    the other car, ...", "..., ABC 1234, the lorry's plate, ...":
    _PLATE_THEN, round 3), nor in a clause setting plates against each other
    (_SAYS_WRONG with a plate word or a second plate: round 2 H2), nor in a
    sentence that does so with a second plate in another clause, which
    _cut_clauses left as it was ("The white Honda Vezel ABC 1234, while the
    reporter typed TST 1214, was struck ...": trial 20 Dec 2026, where a
    name now reaches such a plate)."""
    clause = _clause_in_story(body, span)
    if _SAYS_WRONG.search(clause) and (_PLATE_TALK.search(clause) or len(list(_plate_shapes(clause))) > 1):
        return False
    if _SAYS_WRONG.search(body) and any(_plate_shapes(body[:span[0]] + " " + body[span[1]:])):
        return False
    before, rest = body[:span[0]], body[span[1]:]
    inside = re.match(r"([^()]*)\)", rest)
    if inside and inside.group(1).strip() and before.count("(") > before.count(")"):
        return False
    if re.match(r"['’]s\b", rest) or _LIST_AFTER.match(rest) or not _PLATE_THEN.match(rest) \
            or (_PLATE_THEN_NAMED.match(rest) and not _OURS_SAID_AFTER.match(rest)):
        return False
    listed = re.match(r"\s*(?:\)\s*)?,\s*(?:\(\s*)?", rest)
    if listed and any(found[0][0] == 0 for found in _plate_shapes(rest[listed.end():], plate_no=True)):
        return False  # a list of plates ("ABC 1234, WXY 5678 and ...": round 3)
    found = _OURS_BEFORE.search(before)
    if found is not None:
        return _ours_subject(before[:found.start()])
    if _named_ours(body, span, car, bare, others):
        return True
    word = _PLATE_BEFORE.search(before)
    if word is None or _OTHER_VEHICLE.search(clause) or _BESIDE.search(clause):
        return False
    head = _clause_in_story(before, (len(before), len(before)))
    ours = list(_OUR_CAR.finditer(head))
    if not ours:
        return False
    start = len(before) - len(head)
    return _ours_subject(head[:ours[-1].start()]) \
        and bool(_OUR_PLATE_BETWEEN.fullmatch(before[start + ours[-1].end():word.start()]))


def _tidy_sentence(sentence: str) -> str:
    """One sentence tidied (_tidy), the space around it kept: only a
    sentence words were taken out of is tidied, the rest of the story stays
    as written (review of #129 L1: a plate rewritten changes the plate
    alone)."""
    core = sentence.strip()
    if not core:
        return sentence
    start = sentence.index(core[0])
    return sentence[:start] + _tidy(core) + sentence[start + len(core):]


def _clean_story(story: Optional[str], plate: Optional[str], *, not_ours: frozenset | set = frozenset(),
                 car: tuple = (None, None, None), bare_name: bool = True) -> Optional[str]:
    """The AI's story with the reporter's plate in it, and no VIN (F5).

    plate: the reporter's plate the draft shows (typed, or given in their
    words); None when the draft's plate is not theirs -- then only a VIN
    goes, and no plate is touched (round 1 H1). not_ours: keys (_plate_key)
    of plates known to be this car's under another value -- the AI's photo
    read, plates the reporter's words replaced (_story_for) -- never a
    third party's. car: the draft's make, model and colour, for where the
    story names the car by them (_named_ours: trial 20 Dec 2026);
    bare_name False: only by "the insured <make> <model>", never by a bare
    "the <make> <model>" nor beside "the insured vehicle, ..." (_story_for:
    the third party's car shares the make or model; review of #129 round 2
    H1).

    In this order:
      1. a VIN goes (_drop_vins);
      2. with a plate, in each sentence: a sentence or clause setting a
         not_ours plate beside the reporter's, or calling a plate wrong,
         goes -- never a fact of the accident or the damage, nor talk of
         another vehicle; a sentence that would be left broken goes whole,
         or stays as it was when it holds a fact (_cut_clauses: round 1 H2,
         round 2 H2/M2);
      3. with a plate, a not_ours plate becomes the plate only where it
         stands for the insured car, never in a clause setting plates
         against each other (_stands_for_ours: round 2 M1/H2), nor in a
         sentence that names the reporter's plate too (review of #129
         H2); a car named by its make and model alone counts only as the
         subject of its sentence, alone in the story (the sentences before
         and after it: _named_ours, round 3); everywhere else, and in
         doubt, it stays as written.
    Unchanged, byte for byte, when none of these is in it; never emptied:
    the story as it was when nothing would be left. Only a sentence words
    were taken out of is tidied (_tidy_sentence); a plate rewritten
    changes the plate alone."""
    if not story:
        return story
    plate_key = _plate_key(plate)
    keys = set(not_ours) - {plate_key, ""}
    other = _named_ours_patterns(*car)[2] if plate_key and keys else None
    # The draft's make or model named as another party's anywhere in the
    # story: a bare "the white Honda Vezel ..." may be either car (review
    # of #129 H1); only "the insured ..." names ours then.
    bare = bare_name and not (other is not None and other.search(story))
    pieces = []
    for sentence in _sentences(story):
        mark = re.search(r"[.!?]*\s*$", sentence)
        body, end = sentence[:mark.start()], sentence[mark.start():]
        was, body = body, _drop_vins(body)
        if plate_key:
            body = _cut_clauses(body, plate_key, keys)
        pieces.append((was, body, end))
    out = []
    for i, (was, body, end) in enumerate(pieces):
        cut = body != was
        # The story's sentences before and after this one: where they name
        # our side ("the insured vehicle", "the reporter", "our car"), a
        # driver or another vehicle, a car named by its make and model alone
        # here may be another car (_named_ours: review of #129 round 3).
        others = (" ".join(piece[1] for piece in pieces[:i]), " ".join(piece[1] for piece in pieces[i + 1:]))
        # A sentence that names the reporter's plate already sets the two
        # plates side by side: never rewritten ("ABC 1234, not TST 1214 as
        # stated", "ABC 1234 (reported as TST 1214)": review of #129 H2).
        if plate_key and keys and not _plates_at(body, {plate_key}):
            for start, stop in reversed(_plates_at(body, keys)):
                if _stands_for_ours(body, (start, stop), car, bare, others):
                    body = body[:start] + plate + body[stop:]
        if body != was and not re.search(r"[A-Za-z0-9]", body):
            continue  # nothing but a VIN or the plate's talk was in it
        out.append(_tidy_sentence(body + end) if cut else body + end)
    text = "".join(out)
    if text == story:
        return story
    if not story[:1].isspace():
        text = text.lstrip()  # the first sentence went: not the space before the next
    return text if text.strip() else story


def _story_for(draft: SecurityIncidentDraft, ai_draft: dict, description: str, session, given: dict) -> Optional[str]:
    """The draft's story cleaned (_clean_story) for build_draft, once the
    typed details are merged (settings.telegram_story_clean on). The plate:
    the draft's, when it is the reporter's (the typed one, or one their
    words gave: given); not_ours: the plates the AI read for the car, now
    and before (session.read_plates), unless the reporter's words name them
    and don't deny them ("WXY 1234 is the courtesy car"), and the plates
    their words replaced, now or before (session.replaced_plates) -- never
    the third party's (round 1 M1); car: the draft's make, model and colour
    (trial 20 Dec 2026: the AI's stories name the car by them), never by a
    bare name when the third party's car, in this draft or the one before,
    shares its make or model (bare_name: review of #129 H1)."""
    vehicle = draft.vehicle_info
    plate = vehicle.plate_number if vehicle else None
    typed = getattr(session, "vehicle_plate", None) if session is not None else None
    replaced = given.get("vehicle_plate")
    if not _plate_key(plate) or _plate_key(plate) not in {_plate_key(typed), _plate_key(replaced)}:
        return _clean_story(draft.description, None)
    wrong = {_plate_key(old) for old in getattr(session, "replaced_plates", None) or ()}
    if replaced and _plate_key(typed) != _plate_key(replaced):
        wrong.add(_plate_key(typed))
    reads = {_plate_key(old) for old in getattr(session, "read_plates", None) or ()}
    reads.add(_plate_key(((ai_draft or {}).get("vehicle_info") or {}).get("plate_number")))
    named = set()
    for line in (description or "").splitlines():
        named |= {_plate_key(line[s:e]) for (s, e), _ in _plate_shapes(line) if not _denied(line, (s, e))}
    third = _third_party_plates(draft, getattr(session, "draft", None))
    not_ours = (wrong | (reads - named)) - third - {""}
    # The third party's car shares the make or model: a bare "the white
    # Honda Vezel ..." may be either car (review of #129 H1).
    names = _car_names(vehicle.make, vehicle.model)
    theirs = " ".join(str(getattr(getattr(d, "third_party_info", None), "make_model", None) or "")
                      for d in (draft, getattr(session, "draft", None)))
    bare = not (names and re.search(rf"\b(?:{names})\b", theirs, re.IGNORECASE))
    return _clean_story(draft.description, plate, not_ours=not_ours,
                        car=(vehicle.make, vehicle.model, vehicle.color), bare_name=bare)


# --- The car's own facts on a redraft (_carry_over_vehicle)
#
# The make, model, year and colour come only from the AI's read of the
# photos: the template never asks for them. A redraft is a fresh read, told
# the plate, the time, the place and the damage as known facts but not the
# car, and the prompt says never to guess a model it can't read -- so a
# re-read may leave one out. On staging (19 Dec 2026) a side correction's
# redraft showed "Honda (SUV)": the first draft's model was gone. The
# website's re-read keeps an earlier value the new reading leaves empty
# (intake/pipeline.merge_redraft); now the chat's does too, only when
# nothing says the car may be another one. Code over the AI's answer: what
# the AI is asked is unchanged. In doubt, nothing is put back: a blank
# model is the master behaviour, a wrong car on the PDF is worse.
_CAR_FACTS = ("make", "model", "year", "color")  # make before model: a model goes with its make
# The facts a re-read gives that, given differently, make it another car.
_CAR_READ = (*_CAR_FACTS, "body_type")
# Words about the car's facts (PR #127 review round 1, M1/M2): then nothing
# of the earlier read is put back. Not "make" alone ("make sure").
_CAR_TALK = re.compile(
    # a fact's own words, Malay "-nya" too: "the model is wrong", "warnanya salah"
    r"\b(?:models?|variants?|varian|colou?rs?|warna|years?|tahun|brands?|jenama|manufacturer|buatan)(?:nya)?\b"
    # "make" as the car's: "wrong make", "the make", "make salah", "make and model"
    r"|\b(?:wrong|the|car|vehicle|its|a)\s+make\b|\bmake\s*(?:is|was|should|salah|wrong|&|and|/)"
    # its type, a car-type tap's own words too ("vehicle body type is Sedan")
    r"|\b(?:body|car|vehicle)\s+type\b|\bjenis\s+(?:kereta|kenderaan)\b"
    r"|\b(?:sedan|hatchback|suv|mpv|van|pickup|pick-up|coupe|wagon)s?\b"
    # its details: "maklumat kereta"
    r"|\b(?:details?|particulars|maklumat)\b",
    re.IGNORECASE,
)
# Whose car it is (review round 2, R2-M1: a phrase list always missed some
# way of saying "that's not my car"). A message with a car word or a party
# word and a word that denies or points elsewhere -- "it's not the same
# car", "that's the 3rd party car", "kereta orang lain", "this is someone
# else's car", "kereta yang salah", "not mine" -- puts nothing back. Broad
# on purpose: "the other car hit my right side" and "the right side of the
# car, not the left" put nothing back too (master's behaviour), while a
# side, time, plate or insurer correction with no car word ("wrong side,
# the damage is on the RIGHT side") still keeps the car.
_CAR_WORD = re.compile(r"\b(?:cars?|vehicles?|kereta(?:nya)?|kenderaan(?:nya)?|motokar)\b", re.IGNORECASE)
# Party words: "that's the other party's" or "the other parties'" (small
# batch 11), "the other driver's", "the opponent's" too (review round 3,
# R3-M1) -- not "other side" nor a bare "driver" ("it's on the other
# side", "driver side, not passenger side" are side corrections); "the
# other driver hit me" falls back to master's
# behaviour. "TP" only beside a car word ("the TP car", "kereta TP"), or as
# another party's (_THEIRS: "the TP's", "TP punya"): a bare "tp" is Malay
# for "tapi" (but), "bukan kiri tp kanan" a side correction.
_PARTY_WORD = re.compile(
    r"\b(?:(?:third|3rd)[\s-]*part(?:y|ies)|(?:other|opposing)\s+(?:part(?:y|ies)|driver)|opponents?|pihak|orang\s+lain"
    r"|tp\s+(?:cars?|vehicles?|kereta|kenderaan)|(?:kereta|kenderaan)\s+tp"
    r"|some(?:one|body)\s+else|mine|ours|punya)\b",
    re.IGNORECASE,
)
_ELSEWHERE_WORD = re.compile(
    r"\b(?:not|bukan|wrong|incorrect|salah|silap|other|another|else|lain|same|different|belongs?)\b|n['’]t\b",
    re.IGNORECASE,
)
# Another party's, on its own: "that's the TP's", "the opponent's",
# "pihak ketiga punya" (review round 3, R3-M1) -- not "the driver's side".
_THEIRS = re.compile(
    r"\b(?:(?:third|3rd)[\s-]*part(?:y|ies)|(?:other|opposing)\s+(?:part(?:y|ies)|driver)|tp|opponents?|pihak\s+\w+)"
    r"(?:['’]s?(?!\w)|\s+punya\b)",
    re.IGNORECASE,
)


def _whose_car(message: str) -> bool:
    """Whether a message may say whose car it is (_PARTY_WORD and the rest,
    above): a car word with a party word or a word that denies or points
    elsewhere, a party word with such a word, or another party's
    (_THEIRS: "that's the TP's")."""
    car, party = _CAR_WORD.search(message), _PARTY_WORD.search(message)
    return bool((car and party) or ((car or party) and _ELSEWHERE_WORD.search(message)) or _THEIRS.search(message))


# The body types a re-read's word is compared by (review round 2, R2-L1):
# the AI's own word ("Crossover") isn't the stored one ("SUV", the
# catalogue's or a tap's), and "Other" names no type.
_KNOWN_BODIES = {_key for _key in (re.sub(r"[^a-z0-9]", "", body.lower()) for body in BODY_TYPES) if _key != "other"}


def _car_key(value) -> str:
    """A car fact by its letters and digits: "HR-V", "HRV" and "hr v" are one."""
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _names_value(words: str, value) -> bool:
    """Whether the words name the value, or part of it: words in a row that
    are its letters and digits ("not a HRV" names "HR-V"), or one of its
    words of 3 letters or more ("not a Mercedes" names "Mercedes-Benz",
    "not white" names "Pearl White": review L1) -- a whole word, never part
    of one ("covered" doesn't name "Red")."""
    key = _car_key(value)
    if not key:
        return False
    tokens = re.findall(r"[a-z0-9]+", (words or "").lower())
    parts = {word for word in re.findall(r"[a-z]+", str(value).lower()) if len(word) >= 3}
    if parts & set(tokens):
        return True
    # By index, not tokens[start:] (a copy at every start: quadratic on a
    # long message, review round 3).
    for start in range(len(tokens)):
        joined = ""
        for at in range(start, len(tokens)):
            joined += tokens[at]
            if joined == key:
                return True
            if not key.startswith(joined):
                break
    return False


def _carry_over_vehicle(draft: SecurityIncidentDraft, previous: SecurityIncidentDraft, messages: list[str],
                        typed_body: Optional[str] = None) -> None:
    """On a redraft, the car's make, model, year and colour that the draft
    under review had (previous: the earlier reads', kept from draft to
    draft) and the new read left empty are put back -- none of them when:
      * the new read gives one of them, or one of the standard body types
        (_KNOWN_BODIES), differently (by letters and digits): it may be
        another car (review L2, R2-L1);
      * a message of the reporter's this round (messages) is about the
        car's facts (_CAR_TALK: a fact's words, its type, its details), may
        say whose car it is (_whose_car: "not the same car", "kereta orang
        lain", "the other car ..."), or names a value the earlier read
        gave, or part of one (_names_value) -- in doubt, the read's answer
        stands (review M1, M2, L1, L3, R2-M1);
      * the model put back would be of another type than the one the
        reporter tapped (typed_body: the catalogue's type for it,
        taxonomy.body_type_for, would replace theirs: review M1).
    A model only beside its own make (never "Toyota HR-V"). A value the read
    gives always stands, and nothing the earlier draft didn't have is made
    up. Called before the AI's own draft is taken (build_draft): the earlier
    read's value is the AI's, not a person's."""
    before = previous.vehicle_info if previous is not None else None
    if before is None or not any(getattr(before, name) for name in _CAR_FACTS):
        return
    now = draft.vehicle_info
    for name in _CAR_READ:
        new, old = getattr(now, name, None), getattr(before, name)
        if name == "body_type" and _car_key(new) not in _KNOWN_BODIES:
            continue
        if new and old and _car_key(new) != _car_key(old):
            return
    for message in messages:
        if _CAR_TALK.search(message or "") or _whose_car(message or "") \
                or any(_names_value(message, getattr(before, name)) for name in _CAR_FACTS):
            return
    if typed_body and before.model and not getattr(now, "model", None):
        listed = body_type_for(getattr(now, "make", None) or before.make, before.model)
        if listed and listed != typed_body:
            return
    for name in _CAR_FACTS:
        old = getattr(before, name)
        if not old or getattr(now, name, None):
            continue
        if name == "model" and _car_key(getattr(now, "make", None)) != _car_key(before.make):
            continue
        if now is None:
            now = draft.vehicle_info = VehicleInfo()
        setattr(now, name, old)


def build_draft(description: str, photo_paths: list[str], session=None, *, actor: AiActor) -> DraftResult:
    """The draft and its chat summary. actor: who pays for the drafting call
    (the Telegram bot: the linked person, AiActor.for_user(id, "telegram"))."""
    # What this draft is made from, taken before the AI call: a photo or a
    # message that comes in while it runs (WhatsApp has no chat lock) is
    # new to the next redraft, never counted as drafted unread.
    photo_paths = list(photo_paths)
    edits = list(session.pending_edits) if session is not None else []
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
        if edits:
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
    gone = set(getattr(session, "damage_gone", None) or ())
    added: list = []
    drafted = getattr(session, "drafted_photos", 0)
    # Photos added since the draft under review was made carry it over too,
    # with no message typed (until 2026-12-13 only with one: 10 photos sent
    # in review made a fresh read of all 40, and a part only the first draft
    # had -- the parking sensor -- silently went). The AI's input is not
    # touched by this (known_facts above: only with messages); only what is
    # kept of its answer.
    photos_added = len(photo_paths) > drafted
    asks: list = []
    returns: list = []
    # Whether the 3-question cap left out a part the words asked about
    # (small batch 11): the chat then says to send the rest again.
    asks_cut = False
    tapped = dict(getattr(session, "removed_by_tap", None) or {})
    if session is not None and (edits or photos_added) and getattr(session, "draft", None) is not None:
        # What is new since the draft under review was made (the counts
        # below, kept on the session): every message since then, not only
        # the last, so a damage edit whose redraft failed still counts; and
        # whether photos were added (_carry_over_damage's rule). Not the
        # template details a caption in review put in the words
        # (labelled_edits, pin_caption_details): "Type of claim: Own damage"
        # is not words about the damage.
        labelled = getattr(session, "labelled_edits", None) or set()
        said = [words for at, words in enumerate(edits) if at not in labelled]
        messages = [words for at, words in enumerate(edits)
                    if at >= getattr(session, "drafted_edits", 0) and at not in labelled]
        new_words = "\n".join(messages)
        previous = session.draft
        level_said = any(_LEVEL_SET.search(words) for words in said)
        draft = _carry_over_damage(
            draft, previous, new_words, drafted if photos_added else None, taken_out,
            reporter_side=getattr(session, "damaged_side", None),
            level_said=level_said, gone=gone, added_out=added, tapped=dict(tapped),
            keep_unnamed=settings.telegram_keep_unnamed_parts == "on",
        )
        # The car's make, model, year and colour the re-read left empty
        # (_carry_over_vehicle): the earlier read's, unless the re-read or
        # this round's words say it may be another car.
        _carry_over_vehicle(draft, previous, messages, getattr(session, "vehicle_body_type", None))
        # A part the model kept that the reporter's words firmly say is out
        # stays on the list: the chat asks whether to take it off
        # (_removal_asks; a Yes: take_off). Whatever edit_mentions_damage
        # says: it doesn't know "bonet belakang tak rosak", and a question
        # takes nothing off.
        listed = list(dict.fromkeys(
            key for item in (*(draft.damage_summary or []), *(previous.damage_summary or []))
            if (key := item_key(item.model_dump()))
        ))
        wanted = _removal_candidates(draft, messages, listed)
        asks = wanted[:MAX_REMOVAL_ASKS]
        asks_cut = len(wanted) > len(asks)
        # A part a tap took off stays off (_carry_over_damage): words that
        # seem to put it back make the chat ask "Put ... back on the list?"
        # (_puts_back_now; a Yes: put_back), within the same 3 questions
        # (round 4 H1). One back on the list some other way is no longer
        # tapped. One past the 3 is not asked: asks_cut (small batch 11).
        for key in list(tapped):
            if any(_same_part(key, item_key(item.model_dump()), one_side=True) for item in draft.damage_summary or []):
                tapped.pop(key)
            elif _puts_back_now(key, new_words, listed):
                if len(asks) + len(returns) < MAX_REMOVAL_ASKS:
                    returns.append(key)
                else:
                    asks_cut = True
        # The parts the reporter's damage words took off the list stay off
        # (_carry_over_damage) until words put them back. Only a part those
        # words SAY is out (_said_out: "the bumper is fine", "not damaged"):
        # one the model dropped on its own isn't the reporter's, even when
        # the words mention it ("same as the bumper").
        after = [item_key(item.model_dump()) for item in draft.damage_summary or []]
        taken_out = {key for key in taken_out if not any(_same_part(key, a) for a in after)}
        if edit_mentions_damage(new_words):
            taken_out |= {
                key for item in previous.damage_summary or [] if (key := item_key(item.model_dump()))
                and _last_said_out(key, messages) and not any(_same_part(key, a) for a in after)
            }
        # A part that went after the reporter's words, by its name and side:
        # one those words named (_named: "the bonnet was like that when I
        # bought it", whatever the cue words make of it), or one whose side
        # they swapped (the other side now listed, not before: "it's the left
        # door, not the right one"). Never re-added from new photos
        # (_carry_over_damage's gone), only by words -- back on the list, it
        # leaves this set (third review M2/M3). Not one the AI dropped on its
        # own, the words not about it: a new photo can bring that back
        # (round 4 L1).
        gone = {key for key in gone if not any(_same_part(key, a) for a in after)}
        if new_words.strip():
            before = {item_key(item.model_dump()) for item in previous.damage_summary or []}
            gone |= {
                key for key in before if key and not any(_same_part(key, a) for a in after)
                and (_named(key, new_words) or _other_side(key) in set(after) - before)
            }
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
    # One rule covers both, field by field: a typed value wins until the
    # reporter's own words typed after it are about THAT field
    # (_about_field: they give the AI's new value, or have the field's cue
    # words -- "the time was 16:45", "it was third party" -- _FIELD_CUES);
    # after that the AI's value wins and the typed one only fills what the
    # AI left empty, so a real correction still wins while nothing the AI
    # cannot know gets silently lost. A plate, date/time or location the
    # words GIVE ("the plate is actually TST 9999") becomes the reporter's
    # typed value, pinned from then (given, below), so it is a known fact
    # for the next redraft and a later AI forgetting it can't undo it (PR
    # #122 review M1); so does a date/time the AI changed on words with a
    # real date or time in them ("the time was 16:45": round 2 M2). One
    # taken on other cue words alone is not; a value the words deny, or a
    # plate when they name two, is neither taken nor pinned (round 2 M1).
    #
    # Field by field, not "anything typed after the details" (until
    # 2026-12-13): "the rear bumper is not damaged" handed every typed
    # detail to the AI, and its redraft showed the real plate read off a
    # photo and "Third party" in place of the typed plate and Own damage (a
    # real-case test on staging).
    #
    # "After it", not "any message at all" (until 2026-12-11: "not
    # session.pending_edits"): a photo caption sent before the template
    # (an album captioned "front damage") made the very first draft count
    # as a redraft, so a plate the AI read off a photo beat the typed one.
    # edits_before_details is how many of the messages came before the
    # typed details took effect (channels/telegram.py sets it with the
    # template and the first draft's words); none of those can correct them.
    # In review, a caption with template labels pins only its own fields
    # (typed_pins, pin_caption_details): its fields' words start after it,
    # and a plate or time corrected by words before it keeps its correction
    # (second review H1).
    given: dict = {}
    words_plate = None  # F4 on: the plate the reporter's typed words give (below)
    if session is not None:
        # Only the reporter's own messages count as typed after the details:
        # a caption's fields put into the words (labelled_edits) are not, or
        # a "Workshop:" caption with nothing typed before it would hand every
        # other typed detail to the AI's photo reading (round 4 H1).
        labelled = getattr(session, "labelled_edits", None) or ()
        own = [words for at, words in enumerate(edits) if at not in labelled]
        details_at = getattr(session, "edits_before_details", 0)
        pins = getattr(session, "typed_pins", None) or {}

        def later_words(name: str) -> list[str]:
            # The reporter's own messages typed after the field's typed value.
            return own[max(details_at, pins.get(name, 0)):]

        def typed_wins(name: str, ai_value) -> bool:
            later = later_words(name)
            if not ai_value or not _about_field(name, later, ai_value):
                return True
            if ai_value != getattr(session, name, None) and _given_in_words(name, later, ai_value):
                given[name] = ai_value
            return False

        def keep(field: str, value) -> None:
            if typed_wins(field, getattr(draft, field, None)) and value:
                setattr(draft, field, value)

        keep("location", session.location)
        keep("incident_datetime", session.incident_datetime)
        # The template no longer asks who is reporting or whether the police
        # were told (2026-11-04): the report never prints them, and a
        # question the reporter skipped was being recorded as "No". The
        # template's facts are the printed ones below.

        plate_read = draft.vehicle_info.plate_number if draft.vehicle_info else None
        # settings.telegram_plate_from_words on (F4): a plate the reporter's
        # words give as a correction of theirs, or alone, is taken from the
        # words when the AI's value isn't it (_plate_from_words: own_plates,
        # the typed plate and the read, for "TST 9999 not TST 4321"; a plate
        # alone only when no other vehicle is in the reporter's words and
        # the claim isn't a third party's: _bare_plate_ok), never the AI's
        # third party's -- theirs from then on, pinned like one the AI read
        # out of them; and the AI's
        # value never replaces the typed plate when it is the AI's third
        # party's, or the words have it only about another vehicle or in a
        # question (_said_as_others: round 1 H3). Off: the plate as before.
        said_plate, others = None, False
        if settings.telegram_plate_from_words == "on":
            later = later_words("vehicle_plate")
            third = _third_party_plates(draft, getattr(session, "draft", None))
            own_plates = {_plate_key(session.vehicle_plate), _plate_key(plate_read)} - {""}
            # The type of claim the draft will show: the typed one, unless
            # the reporter's words change it (as below), else the AI's.
            read_kind = getattr(draft.insurance_details, "claim_type", None)
            typed_kind = getattr(session, "claim_type", None)
            kind = typed_kind if typed_kind and typed_wins("claim_type", read_kind) else read_kind or typed_kind
            bare = _bare_plate_ok([*own, description], kind)
            said_plate = _plate_from_words(later, plate_read, third, own_plates, bare=bare)
            others = bool(plate_read) and (_plate_key(plate_read) in third or _said_as_others(later, plate_read))
            # The plate the reporter's own typed messages give by F4's rules
            # alone -- without the AI's value, and never from a caption (a
            # photo's or an image file's: caption_edits) -- for the plate
            # check (check_plate: only such a plate can answer its question;
            # review of #139 M1, L1).
            captions = getattr(session, "caption_edits", None) or ()
            typed_at = [at for at in range(len(edits)) if at not in labelled]
            typed_at = typed_at[max(details_at, pins.get("vehicle_plate", 0)):]  # as later_words, by index
            words_plate = _plate_from_words(["" if at in captions else edits[at] for at in typed_at], None, third,
                                            own_plates, bare=bare)
        if said_plate and _plate_key(said_plate) == _plate_key(session.vehicle_plate):
            said_plate = session.vehicle_plate  # the typed plate, as typed
        elif said_plate:
            given["vehicle_plate"] = said_plate
        if said_plate or ((others or typed_wins("vehicle_plate", plate_read)) and session.vehicle_plate):
            if draft.vehicle_info is None:
                draft.vehicle_info = VehicleInfo()
            draft.vehicle_info.plate_number = said_plate or session.vehicle_plate

        insurer = getattr(session, "insurer_name", None)
        workshop = getattr(session, "workshop_name", None)
        claim_type = getattr(session, "claim_type", None)
        if insurer or workshop or claim_type:
            if draft.insurance_details is None:
                draft.insurance_details = InsuranceDetails()
            ins = draft.insurance_details
            if insurer and typed_wins("insurer_name", ins.insurer_name):
                ins.insurer_name = insurer
            if workshop and typed_wins("workshop_name", ins.workshop_assigned):
                ins.workshop_assigned = workshop
            if claim_type and typed_wins("claim_type", ins.claim_type):
                ins.claim_type = claim_type
        # Who asked for the report goes on the cover page (section 1), which
        # the AI never drafts: typed once, it stays.
        requested_by = getattr(session, "requested_by", None)
        if requested_by:
            if draft.cover_page is None:
                draft.cover_page = CoverPageInfo()
            if typed_wins("requested_by", draft.cover_page.requested_by):
                draft.cover_page.requested_by = requested_by
        if getattr(session, "vehicle_body_type", None):
            if draft.vehicle_info:
                draft.vehicle_info.body_type = session.vehicle_body_type

    if draft.vehicle_info:
        draft.vehicle_info.body_type = body_type_for(
            draft.vehicle_info.make,
            draft.vehicle_info.model,
            draft.vehicle_info.body_type
        )
    story_clean = settings.telegram_story_clean == "on"
    if story_clean:
        # The AI's story cleaned (_story_for, F5); off: as the AI wrote it.
        draft.description = _story_for(draft, ai_draft, description, session, given)

    new_from_photos = [item_source(i.model_dump()) for i in added]
    result = DraftResult(draft=draft, summary_text=summarize(draft, new_from_photos), ai_draft=ai_draft,
                         new_from_photos=new_from_photos, words_plate=words_plate)
    if session is not None:
        # What this draft was made from (counted before the AI call): the
        # next redraft's new photos and words are the ones after these. Set
        # here, last, in the one place every channel drafts through; the
        # caller keeps the draft at once.
        session.drafted_photos = len(photo_paths)
        session.drafted_edits = len(edits)
        session.damage_taken_out = taken_out
        session.damage_gone = gone
        # The parts to ask about (_removal_asks), for this draft only: a tap
        # carries this draft's round, so one on an earlier draft's question
        # changes nothing (channels/telegram.py).
        session.removal_asks = list(asks)
        session.return_asks = list(returns)
        session.asks_cut = asks_cut
        session.removal_answers = {}
        session.removal_round = secrets.token_hex(4)
        session.removed_by_tap = tapped
        if story_clean:
            # This car's plates under other values, for the story's next
            # cleaning (_story_for, F5): the one the AI read, and a typed
            # plate the reporter's words replace now.
            read = ((ai_draft or {}).get("vehicle_info") or {}).get("plate_number")
            old = getattr(session, "vehicle_plate", None)
            session.read_plates = {*(getattr(session, "read_plates", None) or ()), *([read] if read else [])}
            if "vehicle_plate" in given and _plate_key(old) and _plate_key(old) != _plate_key(given["vehicle_plate"]):
                session.replaced_plates = {*(getattr(session, "replaced_plates", None) or ()), old}
        # A plate, date/time or location the reporter's words gave is theirs
        # now, pinned from this message (as a caption's: pin_caption_details).
        if given:
            for name, value in given.items():
                setattr(session, name, value)
            session.typed_pins = {**(getattr(session, "typed_pins", None) or {}),
                                  **{name: _typed_count(edits, labelled) for name in given}}
    return result


# --- M4 (settings.telegram_plate_check on): the plate the reporter gave
# against the plate the AI read off the photos (owner decision, 20 Dec 2026)
#
# A mismatch can be a typo, or a sign of fraud. The AI's story sometimes
# said so ("the typed plate does not match the photos"); with F5 on, those
# sentences leave it (_clean_story). M4 says it instead, by code and
# neutrally: the draft carries a plate check (draft.plate_check), the PDF one
# line under the registration number (rendering/renderer.plate_check_line),
# and the chat asks the reporter once per plate given (channels/telegram.
# _ask_plate) -- never naming the plate read, never blocking Confirm & save.
# Telegram's staff chat only: it calls check_plate after each light draft;
# build_draft itself is untouched, so WhatsApp's chat is as before.
#
# Which reads count (review of #128, the coordinator's decision): every
# plate the AI read for the car, but not
#  * the plate it was told on that draft, given back (build_draft tells it
#    the reporter's plate as a known fact once there are messages: the
#    model echoes it -- what it did on staging);
#  * a plate that draft took from the reporter's words (the reporter's
#    plate changed on it, to the plate read);
#  * on a draft it was told the plate, any plate the reporter gave before
#    (round 2 L1: old words can still hold one the model may prefer).
# So a reporter who typed the plate the photos show and later gives another
# is asked once and the PDF has the line; one who fixes a typo to the plate
# the photos show is not (the plate given is then the plate read). A plate
# typed in answer to "Fix the plate" -- or sent as a photo's "Vehicle
# Plate:" caption then (caption_answers_fix, review of #129 L3) -- is the
# reporter's answer: never asked about again, confirmed in the line if the
# photos still differ (take_typed_plate, trial 20 Dec 2026). With F4 on
# (settings.telegram_plate_from_words), so is a plate the reporter's own
# typed words give by F4's rules on a redraft, after the chat asked about
# their plate and the photos differed from it ("sorry, plate salah, should
# be TST 4231" after a Yes, or the plate alone): asked and confirmed, no
# second question (_words_answer, trial 23 Dec 2026). Not a plate only the
# AI picked out of the words, a caption's, or a move away from a plate the
# photos agreed with: those are asked about, as before (review of #139 M1,
# L1, L3). F4 off: as before, byte for byte.


def plate_check_on() -> bool:
    return settings.telegram_plate_check == "on"


def _check_key(value) -> str:
    """A plate as the plate check compares it: _plate_key's letters and
    digits, lower case, with O as 0 and I as 1 (Malaysian plates have
    neither letter: a read "WXY 1O34" is WXY 1034; review L5). Only for
    comparing: the plate shown is never changed."""
    return _plate_key(value).replace("o", "0").replace("i", "1")


def _plate_differs(session, given_key: str) -> bool:
    """Whether a plate read for the car (PlateCheck.reads) differs from the
    plate given (a key)."""
    return bool(given_key) and bool(session.plate_check.reads - {given_key})


def set_plate_check(session) -> None:
    """The draft under review's plate check, by the reads so far: {"plate":
    the plate the draft shows, "confirmed": whether a "Yes, it's right"
    answered for it} when the draft shows the reporter's plate
    (session.vehicle_plate) and a plate read for the car differs from it;
    else None. Asks nothing."""
    draft = session.draft
    shown = draft.vehicle_info.plate_number if draft.vehicle_info else None
    given_key = _check_key(getattr(session, "vehicle_plate", None))
    if not given_key or _check_key(shown) != given_key or not _plate_differs(session, given_key):
        draft.plate_check = None
        return
    draft.plate_check = {"plate": shown, "confirmed": given_key in session.plate_check.confirmed}


def check_plate(session, ai_draft: Optional[dict], before=None, told: bool = False,
                words_plate=None) -> Optional[str]:
    """After a staff Telegram draft (settings.telegram_plate_check on;
    channels/telegram._light_draft_and_reply), the draft under review being
    session.draft: records the plate the AI read (ai_draft) when it counts
    -- not the plate it was told given back (told: build_draft told it
    before, the reporter's plate before this draft), nor, told, any plate
    the reporter gave before (PlateCheck.given: round 2 L1), nor the plate
    this draft took from the reporter's words (their plate changed from
    before to it) -- and sets the draft's plate check (set_plate_check).

    Returns the plate to ask about -- as the draft shows it -- when the
    draft has a check and its plate given was never asked about: it then
    counts as asked, and the question gets a new token (an older
    question's tap changes nothing). None when there is nothing to ask: no
    check, or this plate given asked about once already (on this draft or
    an earlier one, whatever the read: the question never names it).

    A plate the AI read that is another car's (a third party's) counts like
    any other: the check only asks to verify, it never says which is
    right.

    F4 on (settings.telegram_plate_from_words): a plate this draft took
    from the reporter's own typed words (words_plate: DraftResult's) that
    answers the chat's plate question is asked and confirmed when the
    photos differ from it (_words_answer) -- nothing asked about it. F4
    off: as before."""
    check = session.plate_check
    read = _check_key(((ai_draft or {}).get("vehicle_info") or {}).get("plate_number"))
    was = _check_key(before)
    given_key = _check_key(getattr(session, "vehicle_plate", None))
    if given_key != check.asked_for:
        # The plate given changed (a caption, words): a "Fix the plate"
        # waiting for one is done.
        check.fix_waiting = False
    # F4 on: by the reads before this draft's (_words_answer).
    answer = settings.telegram_plate_from_words == "on" and _words_answer(session, before, words_plate)
    echo = told and read in check.given | {was}
    from_words = was != given_key and read == given_key
    if read and not echo and not from_words:
        check.reads.add(read)
    check.given |= {was, given_key} - {""}
    if answer and _plate_differs(session, given_key):
        check.asked.add(given_key)
        check.confirmed.add(given_key)
    set_plate_check(session)
    draft = session.draft
    if draft.plate_check is None or given_key in check.asked:
        return None
    check.asked.add(given_key)
    check.round = secrets.token_hex(4)
    check.asked_for = given_key
    check.asked_plate = str(draft.plate_check["plate"])
    check.asked_in = None
    check.answer = None
    check.latest = False
    check.fix_waiting = False
    check.fix_reminded = False
    return draft.plate_check["plate"]


def words_plate_taken(session, before, words_plate) -> Optional[str]:
    """F4 on (settings.telegram_plate_from_words): the reporter's plate
    when this draft changed it (from before) to the plate their own typed
    words give by F4's rules (words_plate: DraftResult's -- not a plate
    only the AI picked out of the words, which needs no more than a plate
    word near it, nor a caption's: review of #139 M1, L1); else None. Every
    other way to set the plate (the template, a "Vehicle Plate:" caption,
    "Fix the plate") does so before the draft, under the chat lock. The
    chat says "Plate set to: <plate>" with the new draft, as after "Fix the
    plate" (review of #139 L2)."""
    if settings.telegram_plate_from_words != "on":
        return None
    plate = getattr(session, "vehicle_plate", None)
    given_key = _check_key(plate)
    if not given_key or given_key == _check_key(before) or _check_key(words_plate) != given_key:
        return None
    return plate


def _words_answer(session, before, words_plate) -> bool:
    """F4 on (check_plate, before this draft's read counts): whether the
    plate this draft took from the reporter's typed words
    (words_plate_taken) answers the chat's plate question -- their plate
    before it was asked about (or typed after "Fix the plate") and the
    photos differed from it. Then, like a plate typed after "Fix the
    plate" (take_typed_plate), it counts as asked and confirmed when the
    photos differ from it too: no second question, a later plate in words
    neither, and the PDF line "... Please verify. (reporter confirmed the
    plate given)" -- told the photos look different, the reporter stated
    the plate themselves (trial 23 Dec 2026: "sorry, plate salah, should be
    TST 4231" after a Yes asked "Is TST 4231 right?" again). Not when their
    plate before matched the photos -- no question yet (the typed plate
    the photos show), or "Fix the plate" set the photos' plate (review of
    #139 L3): the move away from it is asked about, as before."""
    if words_plate_taken(session, before, words_plate) is None:
        return False
    was = _check_key(before)
    return was in session.plate_check.asked and _plate_differs(session, was)


def plate_question_live(session, token: str) -> bool:
    """Whether a tap carrying this token answers the chat's live plate
    question: the last one asked, on a light draft under review, with the
    reporter's plate still the one it asked about."""
    check = getattr(session, "plate_check", None)
    if session is None or check is None or getattr(session, "draft", None) is None \
            or getattr(session, "full_draft_id", None):
        return False
    return bool(check.round) and token == check.round \
        and _check_key(getattr(session, "vehicle_plate", None)) == check.asked_for


def plate_question_open(session) -> bool:
    """Whether the chat's plate question is live and not yet answered: a
    typed "yes" then answers it (channels/telegram, review M1)."""
    check = getattr(session, "plate_check", None)
    return check is not None and plate_question_live(session, check.round) and check.answer is None


def confirm_plate(session) -> None:
    """A "Yes, it's right" to the live plate question (plate_question_live),
    tapped or typed: the plate given it asked about is confirmed, and the
    draft under review says so (its PDF line gets "(reporter confirmed the
    plate given)"). No AI call; the draft stays as it is otherwise."""
    check = session.plate_check
    check.answer = "y"
    check.confirmed.add(check.asked_for)
    set_plate_check(session)


def fix_plate(session) -> None:
    """A "Fix the plate" to the live plate question: the chat asks for the
    correct plate, and the reporter's next message with one plate in it is
    taken as their typed plate (plate_typed)."""
    check = session.plate_check
    check.answer = "f"
    check.fix_waiting = True
    check.fix_reminded = False


def is_plate_given(session, plate) -> bool:
    """Whether a plate is the reporter's plate as it stands (_check_key):
    after "Fix the plate", the plate given typed again is its Yes (review
    R2-L3)."""
    return bool(_check_key(plate)) and _check_key(plate) == _check_key(getattr(session, "vehicle_plate", None))


def take_typed_plate(session, plate: str) -> None:
    """After "Fix the plate": the plate typed (plate_typed) is the
    reporter's plate, pinned as a "Vehicle Plate:" caption in review is
    (pin_caption_details), and the draft under review shows it at once --
    so if the redraft after it fails, Confirm & save still files the plate
    the chat said was set (review L1) -- with its plate check by it
    (set_plate_check; nothing asked here).

    The plate typed is the reporter's answer to the question, so it counts
    as asked and confirmed (trial 20 Dec 2026: the redraft after "should be
    TST 2222" asked "Is TST 2222 right?" about the plate just typed). The
    redraft asks nothing about it; if the photos' plate still differs, the
    PDF line says "(reporter confirmed the plate given)"; if it now
    matches, there is no line, as before. A different plate given later
    some other way (a "Vehicle Plate:" caption, words) is asked about as
    any plate given is."""
    session.vehicle_plate = plate
    pin_caption_details(session, {"vehicle_plate": plate})
    draft = session.draft
    if draft.vehicle_info is None:
        draft.vehicle_info = VehicleInfo()
    draft.vehicle_info.plate_number = plate
    check = session.plate_check
    check.fix_waiting = False
    key = _check_key(plate)
    if key:
        check.asked.add(key)
        check.confirmed.add(key)
    set_plate_check(session)


# A hyphen between a plate's letters and its number ("tst-9999"), read as a
# space after "Fix the plate" (_plate_shapes reads "TST 9999", "tst9999").
_PLATE_HYPHEN = re.compile(r"(?<=[A-Za-z])-(?=\d)")


def caption_answers_fix(session, plate) -> bool:
    """After "Fix the plate" (fix_waiting): a photo's "Vehicle Plate:"
    caption is the reporter's answer, as the plate typed is
    (take_typed_plate): it counts as asked and confirmed, and the wait is
    over -- the redraft after the photo asks nothing about it (review of
    #129 L3, where it asked "Is TST 2222 right?" about the plate just
    given). Only a plate a "Vehicle Plate:" line gives after "Fix the
    plate" (plate_typed: letters and digits, not the third party's); else
    nothing changes, and the plate is asked about as any plate given. The
    caption has set the reporter's plate and pinned it already
    (channels/telegram._handle_photo); as for a typed plate, the draft
    under review shows it at once, with its plate check by it, so if the
    redraft after the photo fails, Confirm & save files this plate, not
    the old one (review of #129 round 2 L2). Whether it was taken as the
    answer."""
    check = session.plate_check
    if not check.fix_waiting:
        return False
    draft = getattr(session, "draft", None)
    value = plate_typed(f"Vehicle Plate: {plate}", (), _third_party_plates(draft))
    key = _check_key(value)
    if not key:
        return False
    check.fix_waiting = False
    check.asked.add(key)
    check.confirmed.add(key)
    if draft is not None:
        if draft.vehicle_info is None:
            draft.vehicle_info = VehicleInfo()
        draft.vehicle_info.plate_number = value
        set_plate_check(session)
    return True


def plate_typed(text: str, own: frozenset | set = frozenset(), not_plates: frozenset | set = frozenset()
                ) -> Optional[str]:
    """After "Fix the plate" (the bot has just asked for the plate): the
    plate a message gives as the reporter's typed plate, else None.

    * A "Vehicle Plate: ..." line (other template lines may come with it:
      plate_only says), as typed, when it has letters and digits (not "-"
      or "tak tahu") and isn't the third party's (not_plates).
    * Otherwise the one plate the message gives as theirs (_plate_shapes,
      a hyphen as a space), as F4 reads a plate from the words: not in a
      message about another vehicle (_OTHER_VEHICLE_SAID: "WXY 5678 hit
      us", "third party plate WXY 5678", "nombor plat lori WXY 5678":
      review R2-M2), nor the third party's (not_plates, keys), nor denied
      ("not TST 9999") or asked ("is it TST 9999?"); and given as a plate
      -- alone in its clause ("TST 9999", "tst-9999", "TST 9999, also the
      mirror is broken"), with a plate word near it ("correct plate TST
      9999", "plat betul TST 9999") or as a correction (_corrects_plate:
      "should be TST 9999"; own: keys of the reporter's plates, for "TST
      9999 not TST 4321") -- so "Honda HRV 2019" is no plate. One plate
      only: "TST 9999 or TST 9998" gives none, and so does an unclear
      one."""
    text = (text or "").strip()
    parsed = parse_template_reply(text)
    if parsed and parsed.get("vehicle_plate"):
        value = parsed["vehicle_plate"]
        key = _plate_key(value)
        plate_like = any(ch.isalpha() for ch in key) and any(ch.isdigit() for ch in key)
        return value if plate_like and key not in not_plates else None
    words = _PLATE_HYPHEN.sub(" ", text)
    if _OTHER_VEHICLE_SAID.search(words):
        return None
    plates: set = set()
    for span, plate in _plate_shapes(words):
        if _denied(words, span) or _asked_at(words, span):
            continue
        if plate is not None and _plate_key(plate) in not_plates:
            return None
        start, end = _clause_bounds(words, span)
        alone = _just_plate(words[start:end], [(span[0] - start, span[1] - start)])
        if alone or _near_plate_name(words, span) or _corrects_plate(words, span, own):
            plates.add(plate)
    if len(plates) != 1 or None in plates:
        return None
    return plates.pop()


def plate_after_fix(session, text: str) -> Optional[str]:
    """plate_typed for this chat's message after "Fix the plate": own, the
    reporter's plate; not_plates, the third party's on the draft under
    review (_third_party_plates)."""
    own = {_plate_key(getattr(session, "vehicle_plate", None))} - {""}
    return plate_typed(text, own, _third_party_plates(getattr(session, "draft", None)))


def plate_only(text: str, plate) -> bool:
    """Whether a message plate_typed took the plate from says nothing else:
    the plate with filler and words that give it ("should be", "betul",
    "correct plate": _OUR_PLATE_FIX), or a lone "Vehicle Plate:" line.
    Else the message is also words, kept as words (review R2-M3: "TST
    9999, also the left wing mirror is broken")."""
    text = (text or "").strip()
    parsed = parse_template_reply(text)
    if parsed and parsed.get("vehicle_plate"):
        others = [name for name, value in parsed.items() if value and name not in ("vehicle_plate", "description")]
        return not others and len([line for line in text.splitlines() if line.strip()]) == 1
    words = _PLATE_HYPHEN.sub(" ", text)
    for (start, end), found in sorted(_plate_shapes(words), reverse=True):
        if found is not None and _plate_key(found) == _plate_key(plate):
            words = words[:start] + " " + words[end:]
    return not _PLATE_FILLER.sub("", _OUR_PLATE_FIX.sub(" ", words)).strip()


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


# The template's fields build_draft merges, by their session attribute (as
# parse_template_reply names them), and their labels in the words.
_PINNED_FIELDS = {"location": "Location", "incident_datetime": "Date/time of accident", "vehicle_plate": "Vehicle Plate",
                  "insurer_name": "Insurer", "workshop_name": "Workshop", "claim_type": "Type of claim",
                  "requested_by": "Requested by"}


def _typed_count(edits: list, labelled) -> int:
    """How many of the messages are the reporter's own: not a caption's
    template fields put into the words (labelled_edits)."""
    labelled = labelled or ()
    return sum(1 for at in range(len(edits)) if at not in labelled)


def pin_caption_details(session, parsed: dict) -> None:
    """A photo caption with template labels (parse_template_reply), its
    fields just applied to the session: before the first draft, the typed
    details win until the reporter types something after them
    (edits_before_details); in review, only the fields this caption carries
    do (typed_pins) -- a correction typed earlier ("the plate is actually
    ...") keeps its value when a "Workshop:" caption comes with a photo
    (second review H1). Pins count the reporter's own messages only
    (_typed_count): a second labelled caption doesn't end the first one's
    pin, and a caption with nothing typed before it leaves every typed
    detail winning (round 4 H1).

    In review the caption's fields also go into the words, after the
    corrections before them ("Vehicle Plate: TST 5555"), so once the pin
    ends at the next message the AI reads the latest value, not an older
    correction still in the words (third review M1). That message is
    marked (labelled_edits): its "Type of claim: Own damage" is not words
    about the damage (build_draft)."""
    if getattr(session, "draft", None) is None:
        session.edits_before_details = len(session.pending_edits)
        return
    fields = [name for name in _PINNED_FIELDS if parsed.get(name)]
    if not fields:
        return
    session.pending_edits.append("\n".join(f"{_PINNED_FIELDS[name]}: {parsed[name]}" for name in fields))
    session.labelled_edits = {*(getattr(session, "labelled_edits", None) or ()), len(session.pending_edits) - 1}
    typed = _typed_count(session.pending_edits, session.labelled_edits)
    session.typed_pins = {**(getattr(session, "typed_pins", None) or {}), **{name: typed for name in fields}}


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


def summarize(draft: SecurityIncidentDraft, new_from_photos: Optional[list[str]] = None) -> str:
    """Draft summary for the reporter to check before confirming.

    new_from_photos: the parts this redraft added from photos sent in
    review (build_draft), named on a line of their own so a wrong one is
    easy to spot before Confirm.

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
    if new_from_photos:
        lines.append(f"🆕 New from your photos: {', '.join(new_from_photos)}")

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
