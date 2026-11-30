"""Company AI keys sealed at rest (security review L2; app/ai/company_seal.py,
the /setup/llm-keys routes in app/api/main.py, app/ai/keys.py's readers).

    python scripts/test_company_key_seal.py

  0. the switch: SEAL_COMPANY_KEYS defaults to "off" in config.py and in
     production's compose file, and takes only off / on;
  1. rows from before (plain) are read as before: the AI, Settings, the
     "someone's own key" check;
  2. a key added in Settings is stored sealed; nothing but its last 4 comes
     back; it works for the AI at once; the same key again is refused;
  3. adding a plain row's key again seals that row (same id), once;
  4. the start-up step: off leaves plain rows alone; on seals them (the real
     start-up too), idempotent, counts only in the log, with a history
     entry; the plain bytes are zeroed, not left in the database file;
     the command line's status / dry run / unseal --confirm / seal --confirm;
  5. a wrong or missing secret fails soft: sealed rows are skipped by the AI
     (no error, warned once per row), Settings says "needs re-entering", the
     LLM test says so, a key can still be added (plain), a lost secret is
     never re-made over sealed company keys alone, and the right secret put
     back mends every row;
  6. no key in any log line or API response; none of the sealed keys in the
     SQLite files.

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, Google replaced by a fake, every outside connection refused. The
keys are made up at run time; none is ever printed.
"""
import hashlib
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="company-seal-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
SECRETS = (_tmp / "secrets").resolve()
DB_FILE = (_tmp / "test.db").resolve()


def make_key(label: str) -> str:
    """A made-up key shaped like a Gemini one, the last 4 different for each
    label. Built at run time: no key-shaped text in this file."""
    return ("AIza" + "Sy" + label + "x" * 40)[:35] + hashlib.md5(label.encode()).hexdigest()[:4]


ENV_KEY = make_key("SealEnv")
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str(SECRETS)
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE.as_posix()}"
os.environ["GEMINI_API_KEY"] = ENV_KEY
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ.pop("SEAL_COMPANY_KEYS", None)

LOG_LINES: list[str] = []


class _Keep(logging.Handler):
    def emit(self, record):
        try:
            LOG_LINES.append(self.format(record))
        except Exception:
            LOG_LINES.append(str(record.msg))


_keep = _Keep(level=logging.DEBUG)
_keep.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
logging.getLogger().addHandler(_keep)
logging.getLogger().setLevel(logging.DEBUG)

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

from cryptography.fernet import Fernet  # noqa: E402

# Google: models.list answers for every key; the keys it was asked about.
PROBED: list[str] = []


class _FakeModels:
    def __init__(self, key):
        self.key = key

    def list(self, *args, **kwargs):
        PROBED.append(self.key)
        return iter([])


class FakeGenaiClient:
    def __init__(self, *args, api_key=None, **kwargs):
        self.models = _FakeModels(api_key)
        self.interactions = None

    def close(self):
        pass


import google.genai as _genai  # noqa: E402

_genai.Client = FakeGenaiClient

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.ai import company_seal, keys, secretbox  # noqa: E402
from app.ai.keys import AiActor  # noqa: E402
from app.api.main import app  # noqa: E402
from app.config import Settings, settings  # noqa: E402
from app.reports.db import SessionLocal, engine  # noqa: E402
from app.reports.models import ApiKey, AppSetting, AuditEntry  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

BASE = "https://carlink.test"
SENT_KEYS: set[str] = {ENV_KEY}
RESPONSES: list[str] = []
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
W = type("World", (), {})()


class Stop(Exception):
    pass


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
        return True
    FAILURES.append((_section["name"], label + (f"  [{why}]" if why else "")))
    print(f"    FAIL {label}" + (f"\n           got: {why}" if why else ""))
    return False


def need(cond, label: str, why: str = "") -> None:
    if not check(cond, label, why):
        raise Stop(label)


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n[{name}]")
    try:
        fn()
    except Stop as exc:
        print(f"    ---  rest of this section skipped: {exc}")
    except Exception as exc:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).resolve() == Path(__file__).resolve()]
        msg = f"section stopped by {type(exc).__name__}: {exc} (test line {frames[-1].lineno if frames else -1})"
        FAILURES.append((name, msg))
        print(f"    FAIL {msg}")


def mask(text_: str) -> str:
    for k in sorted(SENT_KEYS, key=len, reverse=True):
        text_ = text_.replace(k, "<KEY>")
    return text_


class Browser(TestClient):
    def request(self, *args, **kwargs):
        r = super().request(*args, **kwargs)
        RESPONSES.append(r.text)
        return r


def browser() -> Browser:
    return Browser(app, base_url=BASE, raise_server_exceptions=False)


def brief(r) -> str:
    return f"{r.status_code} {mask((r.text or '').replace(chr(10), ' ')[:240])}"


def new_key(label: str) -> str:
    key = make_key(label)
    SENT_KEYS.add(key)
    return key


def add_plain_row(key: str, label: str) -> str:
    """A row as a release before this one stored it: the key as it is."""
    db = SessionLocal()
    try:
        row = ApiKey(provider="gemini", key=key, label=label)
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def stored(row_id: str) -> str | None:
    db = SessionLocal()
    try:
        row = db.get(ApiKey, row_id)
        return row.key if row else None
    finally:
        db.close()


def row_id_of_label(label: str) -> str | None:
    db = SessionLocal()
    try:
        row = db.query(ApiKey).filter(ApiKey.label == label).first()
        return row.id if row else None
    finally:
        db.close()


def company_values() -> list[str]:
    return [k.value for k in keys.company_keys()]


def listing() -> dict:
    r = W.admin.get("/setup/llm-keys")
    return {k["id"]: k for k in r.json()["keys"]} if r.status_code == 200 else {}


def audits(action: str) -> list[AuditEntry]:
    db = SessionLocal()
    try:
        return db.query(AuditEntry).filter(AuditEntry.action == action).order_by(AuditEntry.id).all()
    finally:
        db.close()


def reload_box(create: bool = True) -> str:
    secretbox.forget()
    return secretbox.startup(create=create)


def matches(key: str) -> bool:
    db = SessionLocal()
    try:
        return keys.company_key_matches(db, key)
    finally:
        db.close()


_READ_DB_FILES = (
    "import pathlib, sys\n"
    "folder = pathlib.Path(sys.argv[1])\n"
    "sys.stdout.buffer.write(b''.join(p.read_bytes() for p in sorted(folder.iterdir())\n"
    "                                  if p.is_file() and p.name.startswith('test.db')))\n"
)


def sqlite_file_bytes() -> bytes:
    """test.db (and any -wal / -shm) as raw bytes, read by a CHILD process:
    opening them here would drop this process's POSIX locks on Linux (see
    scripts/test_ai_keys.py). The WAL is checkpointed and truncated first,
    so this is the file a backup copies."""
    with engine.begin() as conn:
        conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    out = subprocess.run([sys.executable, "-c", _READ_DB_FILES, str(_tmp)], capture_output=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"reading the SQLite files failed: {out.stderr.decode(errors='replace')[-300:]}")
    if b"api_keys" not in out.stdout:
        raise RuntimeError(f"the SQLite files read back without the api_keys table ({len(out.stdout)} bytes)")
    return out.stdout


def cli(*args) -> tuple[int, str]:
    """python -m app.ai.company_seal ..., as on the server (its own process)."""
    env = dict(os.environ)
    out = subprocess.run([sys.executable, "-m", "app.ai.company_seal", *args], cwd=str(ROOT), env=env,
                         capture_output=True, timeout=120)
    text_ = (out.stdout + out.stderr).decode("utf-8", errors="replace")
    RESPONSES.append(text_)
    return out.returncode, text_


# ================================================================= sections
def switch() -> None:
    check(Settings.model_fields["seal_company_keys"].default == "off", "config.py: SEAL_COMPANY_KEYS defaults to off")
    check(settings.seal_company_keys == "off", "...and is off here")
    compose = (ROOT.parent.parent / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    check("- SEAL_COMPANY_KEYS=${SEAL_COMPANY_KEYS:-off}" in compose,
          "production's compose passes it at config.py's default (off)")
    for value, want in (("ON", "on"), (" off ", "off"), ("", "off")):
        check(Settings(seal_company_keys=value).seal_company_keys == want, f"{value!r} -> {want}")
    try:
        Settings(seal_company_keys="maybe")
        check(False, "'maybe' is refused")
    except Exception:
        check(True, "'maybe' is refused")


def setup() -> None:
    # Two rows a release before this one stored, before the api starts.
    from app.reports.db import init_db

    init_db()
    W.old_a, W.old_b = new_key("OldPlainA"), new_key("OldPlainB")
    W.old_a_id = add_plain_row(W.old_a, "Old A")
    W.old_b_id = add_plain_row(W.old_b, "Old B")
    # The real start-up (lifespan), the switch off.
    W.boot = browser()
    W.boot.__enter__()
    need(secretbox.state() == "ok", "the api starts: the AI key secret is ok", secretbox.state())
    W.admin = browser()
    W.admin_id = sign_in(W.admin, role="admin", name="Ada", username="ada")
    W.good_box_file = (SECRETS / secretbox.SECRET_FILE).read_bytes()
    W.secure_delete = _secure_delete_now()
    check(W.secure_delete == 2, "the engine zeroes rewritten content in-page (secure_delete FAST)", str(W.secure_delete))


def old_rows() -> None:
    check(stored(W.old_a_id) == W.old_a and stored(W.old_b_id) == W.old_b,
          "switch off: the start-up left the plain rows as they were")
    check(company_values() == [W.old_a, W.old_b, ENV_KEY], "the AI reads them: Settings rows (oldest first), then GEMINI_API_KEY")
    resolved = keys.resolve_keys(AiActor.for_user(W.admin_id, "web"))
    check([k.value for k in resolved] == [W.old_a, W.old_b, ENV_KEY], "an admin's AI call gets them, in that order")
    check(matches(W.old_a) and matches(W.old_b), "a plain row is still found as a company key (own keys can't take it)")
    rows = listing()
    a = rows.get(W.old_a_id, {})
    check(a.get("last4") == W.old_a[-4:] and a.get("sealed") is False and a.get("readable") is True
          and a.get("problem") is None, "Settings lists it: last 4, sealed false, readable", repr(a))
    check(set(a) == {"id", "label", "last4", "created_at", "sealed", "readable", "problem"},
          "...and nothing else (no key)", repr(sorted(a)))


def seal_on_save() -> None:
    W.new = new_key("NewSealed")
    r = W.admin.post("/setup/llm-keys", json={"apiKey": f"  {W.new} ", "label": "New"})
    need(r.status_code == 200, "an admin adds a key in Settings", brief(r))
    body = r.json()
    check(body.get("last4") == W.new[-4:] and body.get("sealed") is True, "the answer: its last 4, sealed", brief(r))
    W.new_id = body.get("id")
    value = stored(W.new_id) or ""
    check(value.startswith(company_seal.PREFIX), "stored sealed (sealed:v1:...)", value[:12])
    check(W.new not in value and W.new[:20] not in value, "the key itself isn't in the row")
    check(value[len(company_seal.PREFIX):len(company_seal.PREFIX) + 5] == W.new[-4:] + ":",
          "the row keeps only its last 4 readable")
    check(company_seal.open_stored(value) == W.new, "it opens with the secret")
    check(company_values() == [W.old_a, W.old_b, W.new, ENV_KEY], "the AI uses it at once, in its place")
    fingerprint = {k.value: k.fingerprint for k in keys.company_keys()}.get(W.new)
    check(fingerprint == hashlib.sha256(W.new.encode()).hexdigest(),
          "its fingerprint (the AI's quota windows) is the key's, as for a plain row")
    check(matches(W.new), "a sealed row is found as a company key (own keys can't take it)")
    rows = listing()
    n = rows.get(W.new_id, {})
    check(n.get("sealed") is True and n.get("readable") is True and n.get("last4") == W.new[-4:]
          and n.get("label") == "New", "Settings lists it: sealed, readable, last 4, label", repr(n))
    r = W.admin.post("/setup/llm-keys", json={"apiKey": W.new})
    check(r.status_code == 409, "the same key again -> 409 already added", brief(r))
    r = W.admin.post("/setup/test/llm")
    check(r.status_code == 200 and r.json().get("ok") is True and "4 of 4" in r.json().get("message", ""),
          "Settings' test reaches every company key", brief(r))
    check(set(PROBED[-4:]) == {W.old_a, W.old_b, W.new, ENV_KEY}, "...each opened for Google (the fake)")


def resave_seals() -> None:
    before = len(audits("company_key_sealed"))
    r = W.admin.post("/setup/llm-keys", json={"apiKey": W.old_a, "label": "Old A, sealed"})
    need(r.status_code == 200, "adding a plain row's key again -> 200", brief(r))
    body = r.json()
    check(body.get("id") == W.old_a_id and body.get("resealed") is True and body.get("sealed") is True,
          "...the same row, now sealed (resealed: true)", brief(r))
    value = stored(W.old_a_id) or ""
    check(value.startswith(company_seal.PREFIX) and W.old_a not in value, "the row holds it sealed")
    check(company_seal.open_stored(value) == W.old_a, "...and it opens to the same key")
    check(listing().get(W.old_a_id, {}).get("label") == "Old A, sealed", "the new label is kept")
    check(company_values() == [W.old_a, W.old_b, W.new, ENV_KEY], "the AI's keys and order are unchanged")
    entries = audits("company_key_sealed")[before:]
    check(len(entries) == 1 and W.old_a[-4:] in entries[0].detail and W.old_a not in entries[0].detail,
          "a history entry names its last 4, not the key", entries[0].detail if entries else "none")
    r = W.admin.post("/setup/llm-keys", json={"apiKey": W.old_a})
    check(r.status_code == 409, "once sealed, the same key again -> 409", brief(r))
    check(stored(W.old_a_id) == value, "...and the row is left as it was")


def startup_step() -> None:
    check(company_seal.startup() is None and stored(W.old_b_id) == W.old_b, "switch off: the step does nothing")
    mark = len(LOG_LINES)
    settings.seal_company_keys = "on"
    try:
        sealed_before = {i: stored(i) for i in (W.old_a_id, W.new_id)}
        result = company_seal.startup()
        check(result is not None and (result["done"], result["already"], result["left"]) == (1, 2, 0),
              "switch on: 1 sealed (Old B), 2 already sealed, none left", repr(result))
        value = stored(W.old_b_id) or ""
        check(value.startswith(company_seal.PREFIX) and company_seal.open_stored(value) == W.old_b,
              "Old B is sealed, and opens to the same key")
        check({i: stored(i) for i in (W.old_a_id, W.new_id)} == sealed_before, "rows already sealed aren't touched")
        lines = [line for line in LOG_LINES[mark:] if "company_seal" in line]
        check(any("1 sealed now, 2 already sealed" in line for line in lines), "the log says the counts",
              mask(" | ".join(lines))[:300])
        entries = audits("company_keys_sealed")
        check(len(entries) == 1 and entries[0].detail == "1 company AI key(s) sealed",
              "one history entry, counts only", entries[0].detail if entries else "none")
        again = company_seal.startup()
        check(again is not None and (again["done"], again["already"]) == (0, 3), "run again: nothing to do (idempotent)",
              repr(again))
        check(stored(W.old_b_id) == value and len(audits("company_keys_sealed")) == 1,
              "...the row unchanged, no second history entry")
        check(company_values() == [W.old_a, W.old_b, W.new, ENV_KEY], "the AI still has every key, in order")

        print("  the real start-up, with the switch on")
        W.old_c = new_key("OldPlainC")
        W.old_c_id = add_plain_row(W.old_c, "Old C")
        with browser():
            pass
        value_c = stored(W.old_c_id) or ""
        check(value_c.startswith(company_seal.PREFIX) and company_seal.open_stored(value_c) == W.old_c,
              "a plain row is sealed when the api starts")
    finally:
        settings.seal_company_keys = "off"

    print("  the plain bytes are gone from the database file")
    blobs = sqlite_file_bytes()
    found = [label for label, k in (("Old A", W.old_a), ("Old B", W.old_b), ("Old C", W.old_c), ("New", W.new))
             if k.encode() in blobs]
    check(not found, "none of the sealed keys is in the SQLite file (rewritten rows zeroed: secure_delete)",
          ", ".join(found))
    check(_secure_delete_now() == W.secure_delete, "secure_delete is set back afterwards",
          f"{_secure_delete_now()} vs {W.secure_delete}")

    print("  the command line (python -m app.ai.company_seal)")
    code, out = cli("status")
    check(code == 0 and "0 plain, 4 sealed (0 of them can't be opened here)" in out, "status: the counts", mask(out)[-200:])
    code, out = cli("unseal")
    check(code == 1 and "would rewrite 4 row(s)" in out and "Nothing was changed" in out,
          "unseal without --confirm only says what it would do", mask(out)[-200:])
    check(all((stored(i) or "").startswith(company_seal.PREFIX) for i in (W.old_a_id, W.old_b_id, W.old_c_id, W.new_id)),
          "...and changes nothing")
    code, out = cli("unseal", "--confirm")
    check(code == 0 and "Done: 4 rewritten" in out, "unseal --confirm (before a rollback): 4 rewritten", mask(out)[-200:])
    check([stored(i) for i in (W.old_a_id, W.old_b_id, W.old_c_id, W.new_id)] == [W.old_a, W.old_b, W.old_c, W.new],
          "the rows hold the keys plain again, as an older release reads them")
    check(company_values() == [W.old_a, W.old_b, W.new, W.old_c, ENV_KEY], "the AI reads them all the same")
    code, out = cli("seal", "--confirm")
    check(code == 0 and "Done: 4 rewritten" in out, "seal --confirm: 4 sealed again", mask(out)[-200:])
    check(all((stored(i) or "").startswith(company_seal.PREFIX) for i in (W.old_a_id, W.old_b_id, W.old_c_id, W.new_id)),
          "...every row sealed")
    check(not any(k in out for k in SENT_KEYS), "the command never prints a key")


def _secure_delete_now() -> int:
    with engine.connect() as conn:
        return conn.exec_driver_sql("PRAGMA secure_delete").scalar()


def wrong_secret() -> None:
    path = SECRETS / secretbox.SECRET_FILE
    every = [W.old_a, W.old_b, W.new, W.old_c, ENV_KEY]
    try:
        path.write_bytes(Fernet.generate_key())  # a valid secret, but the wrong one
        state = reload_box()
        need(state == "canary_failed", "the secret swapped for a wrong one: canary_failed", state)
        company_seal.forget_warnings()
        mark = len(LOG_LINES)
        values = company_values()
        check(values == [ENV_KEY], "the AI skips the sealed rows (no error): GEMINI_API_KEY still works", repr(len(values)))
        warned = [line for line in LOG_LINES[mark:] if "can't be opened here" in line]
        check(len(warned) == 4 and all("WARNING" in line for line in warned),
              "one warning per sealed row, naming the fix", str(len(warned)))
        check(not any(re.search(r"\bERROR\b", line) for line in LOG_LINES[mark:]),
              "...no ERROR line (deploy.sh's smoke check)")
        company_values()
        check(len([line for line in LOG_LINES[mark:] if "can't be opened here" in line]) == 4,
              "...once per row: the next AI call adds none")
        resolved = keys.resolve_keys(AiActor.for_user(W.admin_id, "web"))
        check([k.value for k in resolved] == [ENV_KEY], "an admin's AI call resolves to GEMINI_API_KEY, no crash")
        rows = listing()
        stuck = [rows.get(i, {}) for i in (W.old_a_id, W.old_b_id, W.new_id, W.old_c_id)]
        check(all(k.get("readable") is False and k.get("problem") == company_seal.NEEDS_REENTRY for k in stuck),
              "Settings lists each as needing re-entering", repr([k.get("problem") for k in stuck])[:200])
        check([k.get("last4") for k in stuck] == [W.old_a[-4:], W.old_b[-4:], W.new[-4:], W.old_c[-4:]],
              "...still with its last 4, so the admin knows which")
        check("re-entering" in company_seal.NEEDS_REENTRY, "the words say it needs re-entering")
        r = W.admin.post("/setup/test/llm")
        check(r.status_code == 200 and "4 company key(s) need re-entering" in r.json().get("message", ""),
              "Settings' test says so too", brief(r))
        check(not matches(W.new), "a row that can't be opened isn't matched (and nothing crashes)")
        W.backup = new_key("AddedWhileBroken")
        r = W.admin.post("/setup/llm-keys", json={"apiKey": W.backup, "label": "Backup"})
        check(r.status_code == 200 and r.json().get("sealed") is False,
              "a company key can still be added meanwhile (stored plain, sealed later)", brief(r))
        W.backup_id = r.json().get("id") if r.status_code == 200 else None
        check(stored(W.backup_id) == W.backup, "...plain in the row")
        check(company_values() == [W.backup, ENV_KEY], "...and the AI uses it at once")
        r = W.admin.get("/system/info")
        check(r.status_code == 200, "System info still answers", brief(r))

        print("  the secret file gone (a restore onto a new server)")
        path.unlink()
        state = reload_box()
        check(state == "lost", "lost: the canary says keys were sealed; no new secret is made", state)
        check(not path.exists(), "no file was made")
        check(company_values() == [W.backup, ENV_KEY] and listing().get(W.new_id, {}).get("readable") is False,
              "the same soft answers")
        print("  ...and the canary gone too: the sealed company keys alone still stop a new secret")
        db = SessionLocal()
        try:
            canary = db.get(AppSetting, secretbox.CANARY_KEY)
            saved_canary = canary.value
            db.delete(canary)
            db.commit()
        finally:
            db.close()
        state = reload_box()
        check(state == "lost" and not path.exists(), "lost, and no new secret (it would strand them for good)", state)
        db = SessionLocal()
        try:
            db.add(AppSetting(key=secretbox.CANARY_KEY, value=saved_canary))
            db.commit()
        finally:
            db.close()
        print("  a wrong secret with no canary is never blessed with one")
        db = SessionLocal()
        try:
            db.delete(db.get(AppSetting, secretbox.CANARY_KEY))
            db.commit()
        finally:
            db.close()
        path.write_bytes(Fernet.generate_key())
        state = reload_box()
        db = SessionLocal()
        try:
            no_canary = db.get(AppSetting, secretbox.CANARY_KEY) is None
            db.add(AppSetting(key=secretbox.CANARY_KEY, value=saved_canary))
            db.commit()
        finally:
            db.close()
        check(state == "canary_failed" and no_canary,
              "canary_failed: a sealed company key doesn't open with it, so no canary is sealed", state)
    finally:
        path.write_bytes(W.good_box_file)
        state = reload_box()
    check(state == "ok", "the right secret put back: ok", state)
    check(company_values() == [W.old_a, W.old_b, W.new, W.old_c, W.backup, ENV_KEY],
          "every sealed row works again, in order", str(len(company_values())))
    check(all(k.get("readable") for k in listing().values()), "Settings: every key readable again")
    check(set(every) <= set(company_values()), "nothing lost")


def _other_canary(db=None):
    """secretbox._canary_now as after a reset or a restore by another process."""
    return "a canary from another secret"


def guards() -> None:
    from unittest import mock

    W.backup_before = stored(W.backup_id)
    print("  the secret changes while the start-up step runs: nothing is written")
    with mock.patch.object(secretbox, "_canary_now", _other_canary):
        result = company_seal.seal_existing()
    check(result["done"] == 0 and result["secret_state"] == "changed" and stored(W.backup_id) == W.backup,
          "done 0, secret_state 'changed', the plain row left plain", repr(result))
    check(reload_box() == "ok", "...and the next use reads the secret again: ok")

    print("  the secret changes while a key is added in Settings")
    W.k7 = new_key("RaceAdd")
    with mock.patch.object(secretbox, "_canary_now", _other_canary):
        r = W.admin.post("/setup/llm-keys", json={"apiKey": W.k7, "label": "Race"})
    check(r.status_code == 200 and r.json().get("sealed") is False, "added, but kept plain (sealed later)", brief(r))
    W.k7_id = r.json().get("id") if r.status_code == 200 else None
    check(stored(W.k7_id) == W.k7, "...plain in the row")
    reload_box()
    with mock.patch.object(secretbox, "_canary_now", _other_canary):
        r = W.admin.post("/setup/llm-keys", json={"apiKey": W.k7})
    check(r.status_code == 409 and stored(W.k7_id) == W.k7, "adding it again meanwhile: 409, the row left plain", brief(r))
    reload_box()
    r = W.admin.post("/setup/llm-keys", json={"apiKey": W.k7})
    check(r.status_code == 200 and r.json().get("resealed") is True, "once the secret holds: re-adding seals it", brief(r))
    check(W.k7.encode() not in sqlite_file_bytes(), "...and its plain bytes are gone from the database file")

    print("  a row changed by another process between the step's read and its write is left alone")
    W.k8 = new_key("RaceOther")
    real_seal = company_seal.seal

    def racing_seal(key, snap=None):
        if key == W.backup:
            db = SessionLocal()
            try:
                db.query(ApiKey).filter(ApiKey.id == W.backup_id).update({"key": W.k8})
                db.commit()
            finally:
                db.close()
        return real_seal(key, snap)

    with mock.patch.object(company_seal, "seal", racing_seal):
        result = company_seal.seal_existing()
    check(result["done"] == 0 and stored(W.backup_id) == W.k8,
          "the other process's value is kept (the UPDATE matches only the value read)", repr(result))

    print("  a value that would read as a sealed row is never stored")
    for text_ in ("sealed:v1:abcd:" + "x" * 30, "SEALED:V1:abcd:" + "y" * 30):
        r = W.admin.post("/setup/llm-keys", json={"apiKey": text_})
        check(r.status_code == 400, f"{text_[:10]}... -> 400", brief(r))


def busy_database() -> None:
    import contextlib
    import io
    import sqlite3
    from unittest import mock

    W.k9 = new_key("BusyPlain")
    k9_id = add_plain_row(W.k9, "Busy")
    holder = sqlite3.connect(str(DB_FILE), timeout=0)
    try:
        holder.execute("BEGIN IMMEDIATE")  # another process holding the write lock
        try:
            company_seal.seal_existing()
            check(False, "the step fails while the database is locked")
        except Exception as exc:  # noqa: BLE001
            text_ = f"{exc!r} {exc}"
            check("locked" in text_.lower(), "the step fails: database is locked", type(exc).__name__)
            check(W.k9 not in text_ and "[parameters:" not in text_,
                  "the error's text holds no key and no parameters (engine hide_parameters)")
        out = io.StringIO()
        level = logging.getLogger("app.ai.company_seal").level
        try:
            with mock.patch("app.reports.db.init_db", lambda: None), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                code = company_seal._main(["seal", "--confirm"])
        finally:
            logging.getLogger("app.ai.company_seal").setLevel(level)
        text_ = out.getvalue()
        RESPONSES.append(text_)
        check(code == 1 and "Stopped: OperationalError" in text_, "the command stops with the error's type only",
              mask(text_)[-200:])
        check(W.k9 not in text_ and "Traceback" not in text_, "...no key and no traceback in its output")
    finally:
        holder.rollback()
        holder.close()
    check(stored(k9_id) == W.k9, "nothing was changed")


def reset_keeps_company_keys() -> None:
    before = [k for k in company_values() if k != ENV_KEY]
    sealed_ids = [i for i in (W.old_a_id, W.old_b_id, W.new_id, W.old_c_id, W.k7_id)]
    tokens_before = {i: stored(i) for i in sealed_ids}
    # One sealed with a secret that no longer exists anywhere: it can't move.
    lost = Fernet(Fernet.generate_key()).encrypt(b"made-up").decode()
    lost_id = add_plain_row(company_seal.PREFIX + "lost:" + lost, "Lost")
    secretbox.reset()
    check(reload_box() == "ok", "secretbox reset: a new secret, ok")
    check([k for k in company_values() if k != ENV_KEY] == before,
          "every company key the old secret opened still works (sealed again with the new one)")
    check(all(stored(i) != tokens_before[i] and (stored(i) or "").startswith(company_seal.PREFIX) for i in sealed_ids),
          "...each row rewritten, still sealed")
    entry = audits("ai_keys_reset")
    check(entry and "5 company key(s) sealed again with it, 1 left to re-enter" in entry[-1].detail,
          "the history says how many moved and how many need re-entering", entry[-1].detail if entry else "none")
    check(listing().get(lost_id, {}).get("problem") == company_seal.NEEDS_REENTRY, "the one it couldn't open: needs re-entering")


def nothing_leaked() -> None:
    leaks = [k for k in SENT_KEYS if any(k in line for line in LOG_LINES)]
    check(not leaks, f"none of the {len(SENT_KEYS)} keys is in any of the {len(LOG_LINES)} log lines", f"{len(leaks)} leaked")
    leaks = [k for k in SENT_KEYS if any(k in body for body in RESPONSES)]
    check(not leaks, f"none of them is in any of the {len(RESPONSES)} API responses / command outputs", f"{len(leaks)} leaked")
    check(not any(body.startswith("Internal Server Error") for body in RESPONSES), "no response was a 500")
    blobs = sqlite_file_bytes()
    sealed = [k for k in (W.old_a, W.old_b, W.old_c, W.new) if k.encode() in blobs]
    check(not sealed, "no sealed key is in the SQLite files", f"{len(sealed)} found")


def main() -> int:
    for name, fn in (
        ("0. the switch", switch),
        ("setup: two plain rows from before, then the api starts", setup),
        ("1. plain rows are read as before", old_rows),
        ("2. a key added in Settings is sealed", seal_on_save),
        ("3. adding a plain row's key again seals it", resave_seals),
        ("4. SEAL_COMPANY_KEYS: the start-up step and the command line", startup_step),
        ("5. a wrong or missing secret fails soft", wrong_secret),
        ("7. the guards: the secret changing meanwhile, a row changed meanwhile, a sealed-looking value", guards),
        ("8. a busy database: no key in an error or the command's output", busy_database),
        ("9. secretbox reset seals company keys again with the new secret", reset_keeps_company_keys),
        ("6. no key in logs, responses or the database", nothing_leaked),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    code = main()
    try:
        W.boot.__exit__(None, None, None)
    except Exception:
        pass
    sys.exit(code)
