"""The price book's family rules searched in one pass (app/parts/
chain_rules.py; small batch 11, item 6).

    python scripts/test_family_rules_linear.py

Offline, no AI, no database. History's rules with ".*" (parts/history.
_FAMILY_RULES) were searched by re, which is quadratic or worse on a long
text: Telegram words reach them (intake/sorter_hints._RULES, conversation/
flow._named_any), and 4,000 characters of "front arch ..." took about 5 s
per part checked, the whole bot stalled meanwhile. chain_rules gives the
same answers in linear time:

  1. every rule with ".*", as history reads it (lowercased) and as
     sorter_hints reads it (whole words, any case): the same match as
     re.search -- none, or the same start and end -- on thousands of
     seeded random wordings built from the rules' own words (and near
     misses: "fronts", "frontarch", "mud  flap", newlines, "\\r") and on
     made-up realistic ones;
  2. family_of, sorter_hints.note_parts and flow._named_any give what the
     old re rules gave on them;
  3. long texts (10,000 and 50,000+ characters of the worst wordings):
     each rule well under a second, family_of and _named_any too;
  4. a rule outside the grammar is refused at import, not searched wrong.

All wordings are made up.
"""
import os
import random
import re
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="family-rules-test-")
os.environ.setdefault("STORAGE_DIR", _tmp)
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(_tmp, 'test.db').as_posix()}")
os.environ.setdefault("GEMINI_API_KEY", "fake")

from app.conversation import flow  # noqa: E402
from app.intake import sorter_hints  # noqa: E402
from app.parts import history  # noqa: E402
from app.parts.chain_rules import ChainRule, compile_rule  # noqa: E402

FAILURES: list[str] = []

# The rules' own words, as one piece each ("tail gate" both ways), and near
# misses around them: a word glued to the next ("frontarch"), a longer word
# ("fronts", "archer"), a shorter one, plural, other spacing.
WORDS = [
    "front", "rear", "quarter", "tail gate", "tailgate", "tail", "gate", "boot lid", "bootlid", "boot", "lid",
    "back door", "backdoor", "back", "door", "lock", "locks", "striker", "catch", "key lock", "key", "hinge",
    "weather strip", "weatherstrip", "weather", "inner trim", "insulator", "trim board", "trim", "board",
    "reflector", "lamp", "rear bumper", "bumper", "beam", "reinforcement", "arch", "arches", "garnish",
    "ganrish", "moulding", "molding", "flare", "cladding", "mud flap", "mudflap", "mud", "flap", "rear fender",
    "fender", "wheel arch", "wheel", "arch protector", "protector", "air vent", "air", "vent", "outlet",
    "extractor", "front bumper", "splash", "liner", "window", "glass", "regulator", "regulators",
    "cross member", "subframe", "lower arm", "trailing arm", "anti roll", "stabiliser", "stabilizer",
    "shock absorber", "strut", "axle beam", "torsion beam", "arch liner", "splash shield", "spare tyre",
    "spare wheel", "spare", "tyre", "tire", "tyres", "tires", "nut", "bolt", "clamp", "rim", "rims",
    "front fender", "fronts", "xfront", "frontal", "archer", "march", "garnishes", "lockstep", "door mirror",
    "mud  flap", "mud-flap", "tail  gate", "tail-gate", "rear-bumper", "lh", "rh", "x2", "the", "and", "&",
    "nsf", "assy", "1", "07", "é", "_", "qtr", "panel", "sensor", "parking sensor", "bonnet", "roof",
]
SEPARATORS = [" ", " ", " ", " ", "", "\n", ",", ", ", "-", "/", "  ", "\t", "\r\n", " & ", ". ", "(", ")"]
# The words the rules chain, often: most of these wordings hold a rule's
# pieces in order, with repeats and line breaks between them.
HOT = ["front", "rear", "quarter", "arch", "garnish", "trim", "moulding", "mud flap", "mudflap", "door", "window",
       "glass", "regulator", "tail gate", "tailgate", "back door", "boot lid", "lock", "key lock", "hinge", "tyre",
       "tyres", "rim", "wheel", "wheel arch", "rear bumper", "front bumper", "front fender", "liner", "beam",
       "reflector", "air vent", "subframe", "lower arm", "spare tyre", "nut", "fronts", "arches", "x"]

# Made up, as the firm writes Annex A lines and reporters write on Telegram.
REALISTIC = [
    "Front door glass regulator motor", "Rear door window regulator LH", "Tail gate lock striker",
    "Tail gate hinge RH", "Boot lid weatherstrip", "Back door inner trim board", "Tailgate reflector lamp",
    "Rear bumper reinforcement beam", "Rear bumper reflector RH", "Front wheel arch moulding LH",
    "Rear wheel arch protector ganrish RH", "Quarter arch flare", "Mud flap front LH", "front & rear arch trim\nmud flap",
    "Rear fender wheel arch liner", "Rear air vent", "Front bumper reinforcement", "Front fender splash shield",
    "Rear lower arm LH", "Rear cross member", "Spare tyre clamp bolt", "Front tyre 205/55 R16",
    "Rear rim 16 inch", "Front wheel arch liner RH", "Key lock cylinder", "front arch garnish front arch garnish",
    "the front of my car hit the wheel arch trim", "rear bumper dented, tailgate cannot lock",
    "Front Door Glass Regulator", "REAR WHEEL ARCH MOULDING", "Front\nwheel arch moulding", "front arch\ntrim",
    "rear bumper front fender liner", "mud flap front arch trim", "fronts arch trim", "front arch trims",
    "boot lid key lock", "back door hinge and lock", "front door regulator\nrear door regulator",
    "front tyre, rear rim and spare wheel nut", "steering wheel", "front & rear parking sensor",
]


def check(cond: bool, label: str) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        print(f"    FAIL {label}")
        FAILURES.append(label)


def random_texts(rng: random.Random, count: int, words: list[str], most: int) -> list[str]:
    out = []
    for _ in range(count):
        n = rng.randint(1, most)
        bits = []
        for i in range(n):
            if i:
                bits.append(rng.choice(SEPARATORS))
            bits.append(rng.choice(words))
        out.append("".join(bits))
    return out


def mixed_case(rng: random.Random, text: str) -> str:
    style = rng.randrange(4)
    if style == 0:
        return text.upper()
    if style == 1:
        return text.title()
    if style == 2:
        return "".join(c.upper() if rng.random() < 0.3 else c for c in text)
    return text


def span(m) -> tuple[int, int] | None:
    return m.span() if m is not None else None


def chain_patterns() -> list[tuple[str, str]]:
    return [(p, family) for p, family in history._FAMILY_RULES if ".*" in p]


def old_family_of(item: str) -> str | None:
    text = item.lower()
    for pattern, family in history._FAMILY_RULES:
        if re.search(pattern, text):
            return family
    return None


def test_equivalence() -> list[str]:
    print("\n1. Every rule with \".*\": the same match as re.search")
    rng = random.Random(20261220)
    texts = REALISTIC + random_texts(rng, 6000, WORDS, 14) + random_texts(rng, 4000, HOT, 10)
    lowered = [t.lower() for t in texts]
    cased = [mixed_case(rng, t) for t in texts]
    rules = chain_patterns()
    check(len(rules) >= 20, f"{len(rules)} rules with \".*\" in history._FAMILY_RULES")
    compared = mismatched = hits = 0
    shown = 0
    for pattern, family in rules:
        variants = (
            (re.compile(pattern), compile_rule(pattern), lowered, "history"),
            (re.compile(sorter_hints._whole_words(pattern), re.I),
             compile_rule(sorter_hints._whole_words(pattern), re.I), cased, "sorter_hints"),
        )
        for old, new, corpus, where in variants:
            if not isinstance(new, ChainRule):
                FAILURES.append(f"{family}: not compiled to a ChainRule ({where})")
                continue
            for text in corpus:
                want, got = span(old.search(text)), span(new.search(text))
                compared += 1
                hits += want is not None
                if want != got:
                    mismatched += 1
                    if shown < 10:
                        shown += 1
                        print(f"    MISMATCH {family} ({where}) {text!r}: re {want}, chain_rules {got}")
    check(mismatched == 0, f"{compared} searches ({len(texts)} wordings x {len(rules)} rules x 2 readings), "
                           f"{hits} of them matches: {mismatched} differ")
    # The rules in use are these: history's and sorter_hints' own lists.
    in_history = [rule for rule, _ in history._COMPILED_RULES]
    check(all(isinstance(r, ChainRule) == (".*" in p) for r, (p, _) in zip(in_history, history._FAMILY_RULES))
          and len(in_history) == len(history._FAMILY_RULES),
          "history._COMPILED_RULES: a ChainRule for each rule with \".*\", re for the rest, in order")
    first = len(sorter_hints._EXTRA_RULES)
    in_sorter = sorter_hints._RULES[first:first + len(history._FAMILY_RULES)]
    check([family for _, family in in_sorter] == [family for _, family in history._FAMILY_RULES]
          and all(rule.pattern == sorter_hints._whole_words(p) and rule.flags & re.I
                  for (rule, _), (p, _) in zip(in_sorter, history._FAMILY_RULES)),
          "sorter_hints._RULES: history's rules, whole words, any case, in order")
    return texts


def test_readers(texts: list[str]) -> None:
    print("\n2. family_of, note_parts and _named_any as with the old re rules")
    differ = [t for t in texts if history.family_of(t) != old_family_of(t)]
    check(not differ, f"family_of: {len(texts)} wordings, {len(differ)} differ {differ[:3]}")
    check(history.family_of("Front door glass regulator motor") == "Front Window Regulator"
          and history.family_of("Rear wheel arch protector ganrish RH") == "Rear Wheel Arch Trim"
          and history.family_of("Tail gate lock striker") == "Boot Lid Lock"
          and history.family_of("Mud flap front LH") == "Wheel Arch Trim"
          and history.family_of("front\nwheel arch moulding") == "Wheel Arch Trim",
          "family_of: a few by name (a newline parts an end word from its part, as before)")

    old_rules = [(re.compile(p, re.I), family) for p, family in sorter_hints._EXTRA_RULES] \
        + [(re.compile(sorter_hints._whole_words(p), re.I), family) for p, family in history._FAMILY_RULES] \
        + sorter_hints._RULES[len(sorter_hints._EXTRA_RULES) + len(history._FAMILY_RULES):]
    check(len(old_rules) == len(sorter_hints._RULES), "the old rule list rebuilt beside the new one")
    notes = REALISTIC + texts[len(REALISTIC):len(REALISTIC) + 2500]
    areas = ("", "front_left", "rear", "left")
    keys = ("Left Front Window Regulator", "Boot Lid Lock", "Right Rear Wheel Arch Trim", "Front Tyre", "Bonnet")
    new_parts = [sorter_hints.note_parts(n, areas[i % 4]) for i, n in enumerate(notes)]
    new_named = [flow._named_any(keys[i % 5], n) for i, n in enumerate(notes)]
    with mock.patch.object(sorter_hints, "_RULES", old_rules):
        old_parts = [sorter_hints.note_parts(n, areas[i % 4]) for i, n in enumerate(notes)]
        old_named = [flow._named_any(keys[i % 5], n) for i, n in enumerate(notes)]
    differ = sum(a != b for a, b in zip(new_parts, old_parts))
    check(differ == 0 and any(new_parts), f"note_parts: {len(notes)} notes, {differ} differ")
    differ = sum(a != b for a, b in zip(new_named, old_named))
    check(differ == 0 and any(new_named) and not all(new_named), f"flow._named_any: {len(notes)} messages, {differ} differ")


def timed(fn, *args) -> float:
    t0 = time.perf_counter()
    fn(*args)
    return time.perf_counter() - t0


def test_long_texts() -> None:
    print("\n3. Long texts: well under a second")
    long_texts = {
        "front arch x1000": "front arch " * 1000,
        "front door x1000": "front door " * 1000,
        "tail gate x1000": "tail gate " * 1000,
        "rear x2500": "rear " * 2500,
        "front wheel x1000": "Front Wheel " * 1000,
        "front arch lines": ("front arch " * 40 + "\n") * 120,
        "front arch x5000 (55,000)": "front arch " * 5000,
        "frontarch glued x5000": "frontarch" * 5000 + " garnish",
        "spare tyre x4000": "spare tyre " * 4000,
    }
    rules = [(rule, family) for rule, family in history._COMPILED_RULES if isinstance(rule, ChainRule)]
    rules += [(rule, family) for rule, family in sorter_hints._RULES if isinstance(rule, ChainRule)]
    for name, text in long_texts.items():
        worst = max(timed(rule.search, text) for rule, _ in rules)
        check(worst < 0.25, f"{name} ({len(text):,} chars): the slowest rule {worst:.4f} s")
        history.family_of.cache_clear()
        took = timed(history.family_of, text)
        check(took < 0.5, f"{name}: family_of {took:.4f} s")
    message = ("the front arch near the front door, " * 300)[:10_500]
    for key in ("Bonnet", "Left Front Wheel Arch Trim", "Right Rear Door"):
        took = timed(flow._named_any, key, message)
        check(took < 1.0, f"flow._named_any({key!r}) on a {len(message):,}-char message: {took:.4f} s")
    # The answer on a long text is still re's: one match far in, at the end.
    text = "front arch " * 3000 + "garnish"
    got = history._COMPILED_RULES[[f for _, f in history._FAMILY_RULES].index("Front Wheel Arch Trim")][0].search(text)
    check(got is not None and got.span() == (0, len(text)), "a match at the end of 33,000 chars: the whole text")


def test_refused() -> None:
    print("\n4. A rule outside the grammar is refused")
    for bad in (r"front.*arch.*(garnish|tr.*im)x", r"front\s+.*arch", r"(front.*arch)|x.*(y.*z)w", r"^front.*arch",
                r"front.*?arch", r"front.*(?=arch)"):
        try:
            compile_rule(bad)
        except ValueError:
            check(True, f"refused: {bad!r}")
        else:
            check(False, f"refused: {bad!r}")
    check(isinstance(compile_rule(r"rear bumper|front bumper"), re.Pattern), "a rule with no \".*\" stays re's own")


def main() -> int:
    texts = test_equivalence()
    test_readers(texts)
    test_long_texts()
    test_refused()
    print()
    if FAILURES:
        print(f"FAILED: {len(FAILURES)}")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("All family-rule checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
