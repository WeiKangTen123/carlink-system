"""GEMINI_SEED (app/config.py gemini_seed; app/ai/structured.py call_seed,
request_settings; detection map 13 Dec 2026, 6a): a fixed decoding seed in
generation_config, so repeat reads of the same photos can give the same
answer. Default OFF.

    python scripts/test_gemini_seed.py

Checked:
  0. the switch: unset, blank and "off" are off (None); a whole number 0 to
     2147483647 is kept ("0042" as "42"); "photos" is kept; anything else
     (text, a sign, a decimal, out of the int32 range) is off with a warning
     in the log -- never a stopped start, also through the real environment
     variable in a fresh process -- and a long value is never echoed. The
     production compose file passes it with a blank default.
  1. OFF is byte for byte: each kind of call (every purpose in CALL_KINDS,
     and one outside it) sends exactly today's keyword arguments; through
     the real google-genai client on a mock transport, the JSON body is
     byte for byte the one made with today's arguments.
  2. a number: every purpose in CALL_KINDS sends generation_config.seed --
     beside its thinking level, or in a generation_config of its own when it
     has none -- on every try of the chain; 0 is sent (not dropped); a
     purpose outside CALL_KINDS sends none; the seed is the only change.
  3. "photos": the same photos give the same seed (other text, another
     resolution, another call kind, fresh part objects); another photo, one
     more, or the same photos in another order give another; the seed is
     the sha256 derivation recomputed here, inside 0..2147483647.
  4. a bad value set past the check (the benchmark sets `settings` directly)
     sends no seed, warns once, never fails the call.
  5. the run log: each try sent keeps "seed" (a failed try and the answer),
     the photos seed as sent; off, no try has the key.
  6. the detection profile: off (unset, "off", a bad value) the id and the
     values as before (not in them); on, a new id whose values gain only
     gemini_seed, after INCLUDED's; a number and "photos" are two profiles.
  7. the real SDK on a mock transport carries generation_config.seed in the
     request JSON (google-genai 2.22.0, as production).

Offline: a fake client and a mock transport answer; every outside connection
is refused. The key is made up (scripts/fake_secrets.py).
"""
import base64
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from fake_secrets import fake_google_key  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="gemini-seed-test-"))
(_tmp / "storage").mkdir()
COMPANY_KEY = fake_google_key("FAKEgeminiSEEDtestKEY0000000000001")
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_")):
        os.environ.pop(_name, None)
os.environ["STORAGE_DIR"] = str(_tmp / "storage")
os.environ["SECRETS_DIR"] = str(_tmp / "secrets")
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = COMPANY_KEY
os.environ["GEMINI_MIN_CALL_INTERVAL_SECONDS"] = "0"
os.environ["GEMINI_MAX_REQUESTS_PER_MINUTE"] = "100000"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

# ------------------------------------------------------------ every log line
LOG: list[logging.LogRecord] = []


class _Keep(logging.Handler):
    def emit(self, record):
        LOG.append(record)


logging.getLogger().addHandler(_Keep(level=logging.DEBUG))
logging.getLogger().setLevel(logging.INFO)

import google.genai as _genai  # noqa: E402


class _NoGoogle:
    def __init__(self, *args, **kwargs):
        raise AssertionError("a real Gemini client was built outside the mock transport")


# The real one, for section 7: it runs on a mock transport.
_REAL_GENAI_CLIENT = _genai.Client
_genai.Client = _NoGoogle

import app.ai.structured as structured  # noqa: E402
import httpx  # noqa: E402
from google.genai import types as genai_types  # noqa: E402
from PIL import Image  # noqa: E402

from app import config  # noqa: E402
from app.ai import client as ai_client  # noqa: E402
from app.ai import keys, profile, runs  # noqa: E402
from app.ai.keys import AiActor  # noqa: E402
from app.config import settings  # noqa: E402
from app.reports.db import init_db  # noqa: E402

LITE = "gemini-3.5-flash-lite"  # reads at "high" by default (config.py)
PLAIN = "model-x"  # no level for it anywhere
OUTSIDE = "annex suggestions"  # a purpose not in CALL_KINDS
SCHEMA = {"type": "object"}
FORMAT = {"type": "text", "mime_type": "application/json", "schema": SCHEMA}

# ------------------------------------------------------------ the fake SDK
SENT: list[dict] = []
FAIL_MODELS: set[str] = set()


class _FakeInteractions:
    def create(self, **kwargs):
        SENT.append(kwargs)
        if kwargs.get("model") in FAIL_MODELS:
            raise RuntimeError("made-up failure for the test")
        return SimpleNamespace(output_text=json.dumps({"ok": True}))


_fake_client = SimpleNamespace(interactions=_FakeInteractions())
structured.get_client = lambda key: _fake_client
structured.acquire = lambda rate_limit_id, **_kw: 0.0

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {why}" if why else ""))
    return bool(cond)


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n{name}")
    settings.gemini_seed = None
    SENT.clear()
    FAIL_MODELS.clear()
    try:
        fn()
    except Exception as exc:
        FAILURES.append((name, f"crashed: {type(exc).__name__}"))
        print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()
    finally:
        settings.gemini_seed = None
        FAIL_MODELS.clear()


def photo(name: str, colour: str) -> str:
    path = _tmp / name
    Image.new("RGB", (40, 30), colour).save(path, "JPEG")
    return str(path)


def call(purpose: str, models=(LITE,), inputs=None):
    return structured.call_structured(
        purpose=purpose, system_instruction="test", input_parts=inputs or [{"type": "text", "text": "hi"}],
        schema=SCHEMA, parse=json.loads, models=list(models), actor=AiActor.cli(), timeout=5.0,
    )


def sent_one(purpose: str, models=(LITE,), inputs=None) -> list[dict]:
    SENT.clear()
    got = call(purpose, models=models, inputs=inputs)
    assert got == {"ok": True}, got
    return list(SENT)


def today(purpose: str, model: str, inputs: list[dict]) -> dict:
    """The keyword arguments call_structured sent for this call before the
    seed existed (master a8e6cd8): the thinking level of the call kind for
    the model, store=False (gemini_store_off's default), no seed anywhere."""
    want = {"model": model, "system_instruction": "test", "input": inputs, "response_format": FORMAT,
            "timeout": 5.0, "store": False}
    level = {("draft", LITE): "high", ("draft_zone", LITE): "high", ("photo rescue", LITE): "low",
             ("photo rescue", PLAIN): "low"}.get((purpose, model))
    if level:
        want["generation_config"] = {"thinking_level": level}
    return want


def warnings_since(start: int) -> list[str]:
    return [r.getMessage() for r in LOG[start:] if r.levelno >= logging.WARNING and "seed" in r.getMessage().lower()]


def expected_photos_seed(images: list[bytes]) -> int:
    """The derivation, written out again here: sha256 of each image's bytes,
    those digests in order hashed again, the first 4 bytes, int32-positive."""
    whole = hashlib.sha256(b"".join(hashlib.sha256(raw).digest() for raw in images)).digest()
    return int.from_bytes(whole[:4], "big") & (2**31 - 1)


def setup() -> None:
    init_db()
    check(settings.gemini_seed is None, "GEMINI_SEED is unset (off) by default")
    check(set(structured.CALL_KINDS) == {"draft", "photo sort", "draft_zone", "link", "photo rescue"},
          "the call kinds are the five this test covers (a new one is covered too: the loops read CALL_KINDS)",
          repr(sorted(structured.CALL_KINDS)))


# ============================== 0. the switch
def the_switch() -> None:
    Settings = config.Settings
    check(Settings().gemini_seed is None, "Settings(): off (None)")
    for value in (None, "", "  ", "off", " OFF "):
        check(Settings(gemini_seed=value).gemini_seed is None, f"{value!r}: off")
    for value, want in (("1234", "1234"), (" 77 ", "77"), ("0042", "42"), ("0", "0"), (2147483647, "2147483647"),
                        ("photos", "photos"), (" Photos ", "photos"), (5, "5")):
        check(Settings(gemini_seed=value).gemini_seed == want, f"{value!r}: kept as {want!r}")
    check(config.seed_setting("1234") == 1234 and config.seed_setting("photos") == "photos"
          and config.seed_setting("off") is None, "seed_setting: a number as an int, 'photos', off as None")
    for bad in ("abc", "-1", "+5", "1.5", "1e3", "2147483648", "99999999999", "on", "true", "12 34", "photo"):
        start = len(LOG)
        try:
            got = Settings(gemini_seed=bad).gemini_seed
            crashed = None
        except Exception as exc:  # never: a bad seed must not stop the app
            got, crashed = None, exc
        said = warnings_since(start)
        check(crashed is None and got is None and len(said) == 1 and "GEMINI_SEED is off" in said[0],
              f"{bad!r}: off, one warning in the log, no error", f"{got!r} {crashed!r} {said}")
        try:
            config.seed_setting(bad)
            check(False, f"seed_setting({bad!r}) raises ValueError")
        except ValueError:
            pass
    long_value = "x" * 40
    start = len(LOG)
    check(Settings(gemini_seed=long_value).gemini_seed is None
          and all(long_value not in m for m in warnings_since(start)) and warnings_since(start)
          and "40 characters" in warnings_since(start)[0],
          "a long bad value: off, warned by its length only (never echoed)", repr(warnings_since(start)))

    # The real environment variable, in a fresh process: a typo never stops the start.
    env = {k: v for k, v in os.environ.items() if k != "GEMINI_SEED"}
    seen = {}
    for value in ("abc", " 77 ", "photos", "off", ""):
        r = subprocess.run([sys.executable, "-c", "from app.config import settings; print(repr(settings.gemini_seed))"],
                           cwd=str(ROOT), env=dict(env, GEMINI_SEED=value), capture_output=True, text=True, timeout=120)
        seen[value] = (r.returncode, r.stdout.strip(), "GEMINI_SEED is off" in r.stderr)
    check(seen == {"abc": (0, "None", True), " 77 ": (0, "'77'", False), "photos": (0, "'photos'", False),
                   "off": (0, "None", False), "": (0, "None", False)},
          "GEMINI_SEED in the environment: a typo starts the app with the seed off and a warning on stderr; "
          "a number and photos are read; off and blank are off", repr(seen))

    compose = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    check("    - GEMINI_SEED=${GEMINI_SEED:-}\n" in compose,
          "the production compose file passes GEMINI_SEED with a blank default (= config.py's off)")
    check(config.Settings(gemini_seed="").gemini_seed == config.Settings().gemini_seed is None,
          "... and blank is config.py's default")


# ============================== 1. off is byte for byte
def off_is_today() -> None:
    image = photo("off.jpg", "grey")
    inputs = [{"type": "text", "text": "Photo P01:"}, structured.image_part(image)]
    for purpose in list(structured.CALL_KINDS) + [OUTSIDE]:
        for model in (LITE, PLAIN):
            got = sent_one(purpose, models=(model,), inputs=inputs)
            want = today(purpose, model, inputs) if purpose in structured.CALL_KINDS else {
                k: v for k, v in today(purpose, model, inputs).items() if k != "generation_config"}
            check(len(got) == 1 and got[0] == want, f"off: {purpose} on {model}: today's request exactly",
                  repr({k: v for k, v in (got[0] if got else {}).items() if k != "input"}))
    check(structured.call_seed("draft", inputs) is None and structured.request_settings("photo sort", PLAIN) == {}
          and structured.request_settings("draft", LITE) == {"generation_config": {"thinking_level": "high"}},
          "off: no seed worked out; request_settings as before ({} with no level)")
    settings.gemini_seed = "off"
    check(sent_one("draft", inputs=inputs)[0] == today("draft", LITE, inputs), "'off' assigned directly: the same")


# ============================== 2. a number
def a_number() -> None:
    settings.gemini_seed = "1234"
    inputs = [{"type": "text", "text": "hi"}]
    for purpose in structured.CALL_KINDS:
        for model in (LITE, PLAIN):
            got = sent_one(purpose, models=(model,), inputs=inputs)
            before = today(purpose, model, inputs)
            level = (before.get("generation_config") or {}).get("thinking_level")
            want_config = {"thinking_level": level, "seed": 1234} if level else {"seed": 1234}
            rest = {k: v for k, v in got[0].items() if k != "generation_config"} if got else None
            check(got and got[0].get("generation_config") == want_config
                  and rest == {k: v for k, v in before.items() if k != "generation_config"},
                  f"{purpose} on {model}: generation_config {want_config}, nothing else changed",
                  repr(got[0].get("generation_config") if got else None))
    got = sent_one(OUTSIDE, inputs=inputs)
    check(got and "generation_config" not in got[0], f"{OUTSIDE} (not in CALL_KINDS): no seed, sent as always")

    FAIL_MODELS.add(PLAIN)
    got = sent_one("photo sort", models=(PLAIN, LITE), inputs=inputs)
    check([s["model"] for s in got] == [PLAIN, LITE] and all(s.get("generation_config") == {"seed": 1234} for s in got),
          "every try of the chain carries the same seed (the first model failed, the next answered)",
          repr([s.get("generation_config") for s in got]))
    FAIL_MODELS.clear()

    settings.gemini_seed = "0"
    got = sent_one("link", models=(PLAIN,), inputs=inputs)
    check(got and got[0].get("generation_config") == {"seed": 0}, "seed 0 is sent (never dropped as 'nothing')",
          repr(got[0].get("generation_config") if got else None))
    settings.gemini_seed = "2147483647"
    got = sent_one("draft", inputs=inputs)
    check(got and got[0]["generation_config"] == {"thinking_level": "high", "seed": 2147483647},
          "the int32 top, 2147483647, is sent as is")


# ============================== 3. photos
def photos() -> None:
    settings.gemini_seed = "photos"
    a, b, c = photo("a.jpg", "red"), photo("b.jpg", "blue"), photo("c.jpg", "green")
    raw = {p: Path(p).read_bytes() for p in (a, b, c)}

    def parts(*paths, label="Photo", kind=None):
        out = []
        for i, p in enumerate(paths, 1):
            out += [{"type": "text", "text": f"{label} P{i:02d}:"}, structured.image_part(p, kind=kind)]
        return out

    def seed_of(purpose, inputs, models=(LITE,)):
        got = sent_one(purpose, models=models, inputs=inputs)
        return (got[0].get("generation_config") or {}).get("seed") if got else None

    ab = seed_of("draft", parts(a, b))
    check(isinstance(ab, int) and 0 <= ab <= 2**31 - 1, "a seed in 0..2147483647", repr(ab))
    check(ab == expected_photos_seed([raw[a], raw[b]]),
          "it is the sha256 derivation (each image's bytes, the digests in order, the first 4 bytes)", repr(ab))
    check(seed_of("draft", parts(a, b)) == ab, "the same photos again (fresh parts): the same seed")
    check(seed_of("draft", parts(a, b, label="Close-up")) == ab, "other text beside them: the same seed")
    settings.gemini_image_resolution = "*=ultra_high"
    try:
        check(seed_of("draft", parts(a, b, kind="damage")) == ab, "another resolution on the images: the same seed")
    finally:
        settings.gemini_image_resolution = None
    check(seed_of("photo sort", parts(a, b), models=(PLAIN,)) == ab and seed_of("link", parts(a, b)) == ab,
          "another call kind, the same photos: the same seed")
    others = {"the order swapped": seed_of("draft", parts(b, a)), "another photo": seed_of("draft", parts(a, c)),
              "one photo fewer": seed_of("draft", parts(a)), "one photo more": seed_of("draft", parts(a, b, c)),
              "a photo twice": seed_of("draft", parts(a, b, b))}
    check(all(s is not None and s != ab for s in others.values()) and len(set(others.values())) == len(others),
          "the order swapped, another photo, one fewer, one more, a photo twice: each another seed", repr(others))
    none = seed_of("draft", [{"type": "text", "text": "no photo"}])
    check(none == expected_photos_seed([]) and none == seed_of("link", [{"type": "text", "text": "other"}]),
          "a call with no image: the one fixed seed of no photos", repr(none))
    check(structured.call_seed(OUTSIDE, parts(a, b)) is None, f"{OUTSIDE}: none, photos or not")
    raw_part = {"type": "image", "data": base64.b64encode(raw[a]).decode("ascii"), "mime_type": "image/jpeg"}
    check(structured.photos_seed([raw_part]) == expected_photos_seed([raw[a]]),
          "photos_seed reads the image bytes (base64 decoded), not the text")


# ============================== 4. a bad value set past the check
def bad_assigned() -> None:
    inputs = [{"type": "text", "text": "hi"}]
    for bad in ("abc", "-5", "2147483648"):
        settings.gemini_seed = bad
        start = len(LOG)
        try:
            first = sent_one("draft", inputs=inputs)
            second = sent_one("photo sort", models=(PLAIN,), inputs=inputs)
            crashed = None
        except Exception as exc:
            first, second, crashed = [], [], exc
        said = warnings_since(start)
        check(crashed is None and first and first[0] == today("draft", LITE, inputs)
              and second and second[0] == today("photo sort", PLAIN, inputs),
              f"{bad!r} assigned directly: no seed, today's requests, the calls answered", repr(crashed))
        check(len(said) == 1 and "no seed sent" in said[0], f"... one warning for {bad!r}, not one a call", repr(said))


# ============================== 5. the run log
def run_log() -> None:
    inputs = [{"type": "text", "text": "hi"}]
    settings.gemini_seed = "4321"
    FAIL_MODELS.add(PLAIN)
    attempts = runs.Attempts()
    with runs.collecting(attempts):
        call("draft", models=(PLAIN, LITE), inputs=inputs)
    items, _ = attempts.drain()
    check([(a["model"], a["outcome"], a.get("seed")) for a in items] == [(PLAIN, "error", 4321), (LITE, "ok", 4321)],
          "each try sent keeps \"seed\": the failed try and the answer", repr(items))
    FAIL_MODELS.clear()

    settings.gemini_seed = "photos"
    image = photo("log.jpg", "yellow")
    pics = [{"type": "text", "text": "Photo P01:"}, structured.image_part(image)]
    with runs.collecting(attempts):
        call("draft_zone", inputs=pics)
    items, _ = attempts.drain()
    check(len(items) == 1 and items[0].get("seed") == expected_photos_seed([Path(image).read_bytes()])
          == SENT[-1]["generation_config"]["seed"], "photos: the seed kept is the one sent", repr(items))

    settings.gemini_seed = None
    with runs.collecting(attempts):
        call("draft", inputs=inputs)
        call(OUTSIDE, inputs=inputs)
    items, _ = attempts.drain()
    check(len(items) == 2 and all("seed" not in a for a in items), "off: no try has a \"seed\" key (as before)",
          repr(items))
    settings.gemini_seed = "99"
    with runs.collecting(attempts):
        call(OUTSIDE, inputs=inputs)
    items, _ = attempts.drain()
    check(len(items) == 1 and "seed" not in items[0], f"{OUTSIDE}: no seed sent, none kept", repr(items))


# ============================== 6. the detection profile
def the_profile() -> None:
    Settings = config.Settings
    check("gemini_seed" in profile.INCLUDED_WHEN_ON and profile.INCLUDED_WHEN_ON["gemini_seed"] is None
          and "gemini_seed" not in profile.INCLUDED and "gemini_seed" not in profile.EXCLUDED,
          "gemini_seed is INCLUDED_WHEN_ON (off: None), in neither INCLUDED nor EXCLUDED")
    plain = Settings()
    base_values = profile.values(plain)
    check("gemini_seed" not in base_values and list(base_values) == list(profile.INCLUDED)
          and profile.profile_id(plain) == profile.id_of({n: base_values[n] for n in profile.INCLUDED}),
          "off: not in the values; the id is the one of INCLUDED alone (made before the seed)")
    check(profile.profile_id(Settings(gemini_seed="off")) == profile.profile_id(Settings(gemini_seed="abc"))
          == profile.profile_id(plain), "'off' and a bad value: the same id as unset")
    seven, photos_on = Settings(gemini_seed="7"), Settings(gemini_seed="photos")
    v7 = profile.values(seven)
    check(profile.profile_id(seven) != profile.profile_id(plain)
          and {k: v for k, v in v7.items() if k != "gemini_seed"} == base_values
          and v7.get("gemini_seed") == "7" and list(v7)[-1] == "gemini_seed",
          "on: a new id; its values gain only gemini_seed, after INCLUDED's", repr(v7.get("gemini_seed")))
    check(len({profile.profile_id(seven), profile.profile_id(photos_on), profile.profile_id(Settings(gemini_seed="8"))})
          == 3, "7, 8 and photos: three profiles")


# ============================== 7. the real SDK
BODIES: list[dict] = []
RAW: list[bytes] = []
_sdk_lock = threading.Lock()


def _handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content or b"{}")
    with _sdk_lock:
        BODIES.append(body)
        RAW.append(bytes(request.content))
    return httpx.Response(200, json={"id": "int-1", "status": "completed", "model": body.get("model", ""), "steps": [
        {"type": "model_output", "content": [{"type": "text", "text": json.dumps({"ok": True})}]}]})


def real_sdk() -> None:
    saved = (ai_client.genai.Client, ai_client._HTTP_OPTIONS)
    ai_client.genai.Client = _REAL_GENAI_CLIENT
    ai_client._HTTP_OPTIONS = genai_types.HttpOptions(
        retry_options=saved[1].retry_options, httpx_client=httpx.Client(transport=httpx.MockTransport(_handler)))
    ai_client.reset_client_cache()
    structured.get_client = ai_client.get_client
    image = photo("sdk.jpg", "purple")
    inputs = [{"type": "text", "text": "Photo P01:"}, structured.image_part(image)]
    try:
        direct = ai_client.get_client(keys.company_keys()[0])
        for purpose, model, old in (("photo sort", PLAIN, {}),
                                    ("draft", LITE, {"generation_config": {"thinking_level": "high"}})):
            RAW.clear()
            call(purpose, models=(model,), inputs=inputs)
            direct.interactions.create(model=model, system_instruction="test", input=inputs, response_format=FORMAT,
                                       timeout=5.0, store=False, **old)
            check(len(RAW) == 2 and RAW[0] == RAW[1],
                  f"off, {purpose}: the JSON body byte for byte the one made with today's arguments")

        settings.gemini_seed = "1234"
        for purpose, model, want in (("draft", LITE, {"thinking_level": "high", "seed": 1234}),
                                     ("photo sort", PLAIN, {"seed": 1234}),
                                     ("photo rescue", PLAIN, {"thinking_level": "low", "seed": 1234})):
            BODIES.clear()
            got = call(purpose, models=(model,), inputs=inputs)
            check(got == {"ok": True} and len(BODIES) == 1 and BODIES[0].get("generation_config") == want,
                  f"{purpose}: the SDK sends generation_config {want} in the request JSON",
                  repr(BODIES[0].get("generation_config") if BODIES else None))
        settings.gemini_seed = "photos"
        BODIES.clear()
        call("draft_zone", inputs=inputs)
        check(BODIES and BODIES[0].get("generation_config", {}).get("seed")
              == expected_photos_seed([Path(image).read_bytes()]), "photos: the derived seed in the request JSON")
    finally:
        ai_client.genai.Client, ai_client._HTTP_OPTIONS = saved
        ai_client.reset_client_cache()
        structured.get_client = lambda key: _fake_client


def main() -> int:
    for name, fn in (
        ("setup", setup),
        ("0. the switch", the_switch),
        ("1. off: today's request, byte for byte", off_is_today),
        ("2. a number: the seed on every call kind", a_number),
        ("3. photos: the same photos, the same seed", photos),
        ("4. a bad value set past the check", bad_assigned),
        ("5. the run log", run_log),
        ("6. the detection profile", the_profile),
        ("7. the real SDK on a mock transport", real_sdk),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
