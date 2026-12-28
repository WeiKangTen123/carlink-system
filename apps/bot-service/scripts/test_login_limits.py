"""Sign-in limits on wrong passwords (S-L4 / QA-G6-10, 28 Dec 2026;
app/api/auth.py): per account AND network, per network, per account across
networks -- and the address they count against.

    python scripts/test_login_limits.py

In-process (TestClient), a temporary database, no AI, made-up people and
addresses from the documentation ranges. A "network" is the X-Real-IP that
infra/nginx.conf sets; requests come from 172.18.0.5 unless said otherwise,
an address on Docker's compose network, as nginx's do in production.

1. client_ip: X-Real-IP is believed only from a proxy (loopback, a private
   address, in-process); a request straight from a public address counts
   against that address. X-Forwarded-For is never read.
2. S-L4: 5 wrong passwords from one network lock the account THERE only;
   its owner on another network signs in; the lock lifts after 15 minutes.
3. Per network: 30 wrong (on any names) block that network, the right
   password included; another network is unaffected. Signing in never
   counts. A forged X-Real-IP sent straight from outside can't dodge it or
   block someone else. (X-Forwarded-For: the api never reads it, so its
   checks here only guard against starting to; that nginx skips the entries
   a visitor wrote themselves is proven against the real nginx by
   infra/tests/test_nginx_live.py part 3, in CI, as it needs Docker.)
4. Per account across networks: 50 wrong in 15 minutes, ten networks or
   more, lock the account everywhere (written to it: the users list shows
   it); a name with no account answers exactly as a real one, every step.
5. A new password starts the counts afresh (review of PR #162, M1): locked
   out on the office network by their own 5 wrong, a person signs in there
   with the new password from an admin's reset, a reset link or the server
   command line; and the account-wide count starts again after a reset or
   a sign-in.
"""
import io
import os
import sys
import tempfile
from argparse import Namespace
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="login-limits-")
os.environ.setdefault("STORAGE_DIR", _tmp)
os.environ.setdefault("SECRETS_DIR", tempfile.mkdtemp(prefix="secrets-"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(_tmp, 'test.db').as_posix()}")
os.environ.setdefault("GEMINI_API_KEY", "fake")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request  # noqa: E402

from app.api import auth as auth_api  # noqa: E402
from app.api.main import app  # noqa: E402
from app.auth import manage  # noqa: E402
from app.auth.core import LOCKOUT, MAX_FAILED_LOGINS, utc_now  # noqa: E402
from app.auth.passwords import hash_password  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import AuditEntry, User  # noqa: E402

BASE = "https://carlink.test"
NGINX = ("172.18.0.5", 50000)  # nginx's container, as the api sees it
PASSWORD = "quiet violet harbour lantern"
FAILURES: list[str] = []
PASSED = [0]
_net = iter(range(1, 250))


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


def fresh_net() -> str:
    return f"198.51.100.{next(_net)}"


def client(peer=NGINX) -> TestClient:
    return TestClient(app, base_url=BASE, client=peer)


def login(who: str, password: str, net: str | None = None, peer=NGINX, **headers) -> int:
    h = {k.replace("_", "-"): v for k, v in headers.items()}
    if net:
        h["X-Real-IP"] = net
    return client(peer).post("/auth/login", json={"email": who, "password": password}, headers=h).status_code


def add_user(username: str, role: str = "user") -> str:
    db = SessionLocal()
    try:
        email = f"{username}@example.com"
        db.add(User(email=email, username=username, name=username, role=role,
                    password_hash=hash_password(PASSWORD), must_change_password=False))
        db.commit()
        return email
    finally:
        db.close()


def scope(peer, headers: dict) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/auth/login", "query_string": b"",
                    "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                    "client": peer})


class Later:
    """The limits' clock, moved on (instead of waiting a quarter-hour)."""

    def __init__(self, seconds: float):
        self.seconds, self.real = seconds, auth_api._clock

    def __enter__(self):
        auth_api._clock = lambda: self.real() + self.seconds

    def __exit__(self, *exc):
        auth_api._clock = self.real


def addresses() -> None:
    print("\n1. the address the limits count against (client_ip)")
    real = {"X-Real-IP": "198.51.100.7"}
    for peer, why in ((("172.18.0.5", 1), "nginx on the compose network"), (("127.0.0.1", 1), "this machine"),
                      (("10.4.0.9", 1), "a 10.x Docker network"), (("192.168.80.3", 1), "a 192.168.x Docker network"),
                      (("::1", 1), "IPv6 loopback"), (("::ffff:172.18.0.5", 1), "an IPv4 proxy written as IPv6"),
                      (("testclient", 50000), "in-process (Starlette's test client)")):
        got = auth_api.client_ip(scope(peer, real))
        check(got == "198.51.100.7", f"from {peer[0]} ({why}): X-Real-IP believed", got)
    for peer in (("203.0.113.50", 1), ("8.8.8.8", 1), ("2001:db8::5", 1)):
        got = auth_api.client_ip(scope(peer, real))
        check(got == peer[0], f"straight from the public {peer[0]}: its own address, X-Real-IP ignored", got)
    got = auth_api.client_ip(scope(("172.18.0.5", 1), {"X-Forwarded-For": "198.51.100.7"}))
    check(got == "172.18.0.5", "X-Forwarded-For alone is never read (nginx's X-Real-IP is the one answer)", got)
    got = auth_api.client_ip(scope(("172.18.0.5", 1), {"X-Real-IP": "not an address"}))
    check(got == "172.18.0.5", "an X-Real-IP that isn't an address: the connecting one", got)
    got = auth_api.client_ip(scope(("172.18.0.5", 1), {"X-Real-IP": " 2001:DB8:0:0::7 "}))
    check(got == "2001:db8::7", "an IPv6 X-Real-IP in its one written form (one key per address)", got)
    got = auth_api.client_ip(scope(None, {}))
    check(got == "", "no peer and no header: empty (counted together, as before)", repr(got))


def per_account_and_network() -> None:
    print("\n2. S-L4: the lock is per account AND network")
    d = add_user("qa-delta")
    x, y = fresh_net(), fresh_net()
    codes = [login(d, f"wrong guess {i}", x) for i in range(MAX_FAILED_LOGINS)]
    check(codes == [401] * 4 + [429], "5 wrong passwords for D from network X: 401 x4, then 429", repr(codes))
    check(login(d, PASSWORD, x) == 429, "on X, D's right password is refused too (a guess there says nothing)")
    check(login(d, PASSWORD, y) == 200, "D's right password from network Y: signed in (a stranger can't lock D out)")
    check(login(d, "wrong again", y) == 401, "on Y a wrong one is a plain 401: Y has its own count")
    with Later(LOCKOUT.total_seconds() + 1):
        check(login(d, PASSWORD, x) == 200, "15 minutes later, D signs in from X again")
    e = add_user("qa-echo")
    codes = [login(e, "wrong", x) for _ in range(4)] + [login(e, PASSWORD, x)] + [login(e, "wrong", x) for _ in range(4)]
    check(codes == [401] * 4 + [200] + [401] * 4, "signing in starts that network's count again (4 wrong, in, 4 wrong:"
          " no lock)", repr(codes))
    db = SessionLocal()
    try:
        row = db.query(User).filter(User.email == d).one()
        check(row.locked_until is None and not row.failed_logins,
              "the account itself isn't locked by one network's 5 (the users list shows no lock)",
              f"{row.locked_until} {row.failed_logins}")
    finally:
        db.close()


def per_network() -> None:
    print("\n3. per network: 30 wrong block that network; only wrong passwords count")
    limit = auth_api._IP_MAX_FAILURES
    check(limit == 30, f"the limit is 30 in {auth_api._IP_WINDOW_SECONDS // 60} minutes", repr(limit))
    f = add_user("qa-foxtrot")
    a, b = fresh_net(), fresh_net()
    codes = [login(f"qa-spray-{i}", "guess", a) for i in range(limit)]
    check(codes == [401] * limit, f"{limit} wrong passwords from network A, on {limit} names: 401 each",
          repr(sorted(set(codes))))
    check(login(f, PASSWORD, a) == 429, "then A is refused, the right password included (it would tell which was right)")
    check(login(f, PASSWORD, b) == 200, "network B is unaffected: F signs in")
    check(login(f, "wrong", b) == 401, "...and B's wrong password is a plain 401")

    ok_net = fresh_net()
    codes = [login(f, PASSWORD, ok_net) for _ in range(limit + 1)]
    check(codes == [200] * (limit + 1), f"{limit + 1} sign-ins from one network: all 200 (signing in never counts)",
          repr(sorted(set(codes))))
    check(login(f, "wrong", ok_net) == 401, "...and its first wrong password is a plain 401")

    # The api never reads X-Forwarded-For: these two only fail if it starts
    # to. The real proof (nginx skips a visitor's own entries) is
    # infra/tests/test_nginx_live.py part 3, in CI.
    c, victim = fresh_net(), fresh_net()
    codes = [login(f"qa-dodge-{i}", "guess", c, X_Forwarded_For=f"203.0.113.{i}") for i in range(limit)]
    check(codes == [401] * limit, f"network C: {limit} wrong, each with a different made-up X-Forwarded-For")
    check(login(f, PASSWORD, c, X_Forwarded_For="203.0.113.200") == 429,
          "api only: C is still refused, the api doesn't read X-Forwarded-For (nginx: test_nginx_live part 3)")
    codes = [login(f"qa-frame-{i}", "guess", fresh_net(), X_Forwarded_For=victim) for i in range(limit)]
    check(codes == [401] * limit and login(f, PASSWORD, victim) == 200 and login(f, "wrong", victim) == 401,
          f"api only: {limit} wrong naming V in X-Forwarded-For don't block V (nginx: test_nginx_live part 3)")

    outsider = ("203.0.113.50", 40000)
    codes = [login(f"qa-out-{i}", "guess", fresh_net(), peer=outsider) for i in range(limit)]
    check(codes == [401] * limit, f"straight from the public 203.0.113.50: {limit} wrong, each claiming another"
          " X-Real-IP")
    check(login(f, PASSWORD, fresh_net(), peer=outsider) == 429,
          "...then refused whatever X-Real-IP it claims (they all counted against 203.0.113.50)")
    w = fresh_net()
    codes = [login(f"qa-claim-{i}", "guess", w, peer=("203.0.113.51", 40000)) for i in range(limit)]
    check(codes == [401] * limit and login(f, PASSWORD, w) == 200,
          f"{limit} wrong straight from outside claiming network W's address: W isn't blocked")


def per_account_everywhere() -> None:
    print("\n4. per account across networks: 50 wrong in 15 minutes lock it everywhere")
    limit = auth_api._ACCOUNT_MAX_FAILURES
    check(limit == 50 and limit // MAX_FAILED_LOGINS >= 10,
          f"the limit is {limit}: with 5 a network, that takes {limit // MAX_FAILED_LOGINS} networks at once")
    g = add_user("qa-golf")
    unknown = "qa-nobody@example.com"
    runs = {}
    for who in (g, unknown):
        nets = [fresh_net() for _ in range(limit // MAX_FAILED_LOGINS)]
        codes = [login(who, f"wrong {i}", net) for net in nets for i in range(MAX_FAILED_LOGINS)]
        runs[who] = codes
        check(codes[-1] == 429 and codes.count(429) == len(nets),
              f"{who}: 5 wrong from each of {len(nets)} networks: each network's 5th is 429",
              repr(codes))
        check(login(who, PASSWORD if who == g else "anything", fresh_net()) == 429,
              f"{who}: then an 11th network is refused too, the right password included")
    check(runs[g] == runs[unknown], "a name with no account answered exactly as the real one, every step"
          " (the answers don't tell which exist)")
    single = [login(unknown, "wrong", fresh_net()) for _ in range(3)]
    check(single == [429] * 3, "the unknown name stays locked on every network for the 15 minutes", repr(single))

    db = SessionLocal()
    try:
        row = db.query(User).filter(User.email == g).one()
        check(row.locked_until is not None, "the lock is written to the account (survives a restart)")
        logged = db.query(AuditEntry).filter(AuditEntry.action == "account_locked", AuditEntry.detail == g).count()
        check(logged == 1, "one 'account_locked' entry in the history", repr(logged))
    finally:
        db.close()
    admin = client()
    add_user("qa-admin", role="admin")
    r = admin.post("/auth/login", json={"email": "qa-admin@example.com", "password": PASSWORD},
                   headers={"X-Real-IP": fresh_net()})
    users = admin.get("/users").json() if r.status_code == 200 else []
    shown = [u.get("locked") for u in users if u.get("email") == g]
    check(shown == [True], "the users list shows it locked", repr(shown))
    db = SessionLocal()
    try:  # the account's written lock runs on the wall clock: it ends now
        db.query(User).filter(User.email == g).update({"locked_until": utc_now() - timedelta(seconds=1)})
        db.commit()
    finally:
        db.close()
    with Later(LOCKOUT.total_seconds() + 1):
        check(login(g, PASSWORD, fresh_net()) == 200, "15 minutes later G signs in")
        check(login(unknown, "wrong", fresh_net()) == 401, "...and the unknown name is a plain 401 again")


def user_id(email: str) -> str:
    db = SessionLocal()
    try:
        return db.query(User).filter(User.email == email).one().id
    finally:
        db.close()


def lock_out(who: str, net: str) -> bool:
    """Their own 5 wrong passwords on `net`: locked out there."""
    codes = [login(who, f"forgot it {i}", net) for i in range(MAX_FAILED_LOGINS)]
    return codes == [401] * 4 + [429] and login(who, PASSWORD, net) == 429


def new_password_starts_afresh() -> None:
    print("\n5. a new password starts the counts afresh (review of PR #162, M1)")
    new_password = "amber meadow copper falcon"
    add_user("qa-admin-2", role="admin")
    admin = client()
    r = admin.post("/auth/login", json={"email": "qa-admin-2@example.com", "password": PASSWORD},
                   headers={"X-Real-IP": fresh_net()})
    check(r.status_code == 200, "the admin signs in", repr(r.status_code))

    h, office = add_user("qa-hotel"), fresh_net()
    check(lock_out(h, office), "H types a forgotten password 5 times at the office: locked out there")
    r = admin.post(f"/users/{user_id(h)}/reset-password")
    temp = r.json().get("temporary_password", "") if r.status_code == 200 else ""
    check(r.status_code == 200 and temp, "the admin resets H's password (a temporary one)", repr(r.status_code))
    check(login(h, temp, office) == 200, "H signs in at the office with it: 200 (was 429 before this fix)")

    i, office = add_user("qa-india"), fresh_net()
    check(lock_out(i, office), "I is locked out at the office the same way")
    r = admin.post(f"/users/{user_id(i)}/reset-link")
    token = r.json().get("token", "") if r.status_code == 200 else ""
    check(r.status_code == 200 and token, "the admin makes I a reset link", repr(r.status_code))
    r = client().post("/auth/links/accept", json={"token": token, "password": new_password},
                      headers={"X-Real-IP": office})
    check(r.status_code == 200, "I sets a new password with the link at the office", repr(r.status_code))
    check(login(i, new_password, office) == 200, "...and signs in there with it later: 200")

    j, office = add_user("qa-juliet"), fresh_net()
    check(lock_out(j, office), "J is locked out at the office the same way")
    stdin, stdout, out = sys.stdin, sys.stdout, io.StringIO()
    sys.stdin, sys.stdout = io.StringIO(new_password + "\n"), out
    try:
        manage.reset_password(Namespace(email=j, password_stdin=True))
    finally:
        sys.stdin, sys.stdout = stdin, stdout
    check("the account is unlocked" in out.getvalue(), "the server command line resets J's password and says"
          " the account is unlocked", out.getvalue().strip())
    check(login(j, new_password, office) == 200, "...which is true: J signs in at the office (another process"
          " wrote the password; the count is per password)")

    per = MAX_FAILED_LOGINS
    nine = (auth_api._ACCOUNT_MAX_FAILURES - per) // per
    k = add_user("qa-kilo")
    for net in [fresh_net() for _ in range(nine)]:
        [login(k, f"wrong {n}", net) for n in range(per)]
    r = admin.post(f"/users/{user_id(k)}/reset-password")
    temp = r.json().get("temporary_password", "") if r.status_code == 200 else ""
    codes = [login(k, f"wrong again {n}", fresh_net()) for n in range(per)]
    check(codes == [401] * per, f"...K's {per} wrong tries after the reset are each a plain 401", repr(codes))
    check(temp and login(k, temp, fresh_net()) == 200,
          f"{nine * per} wrong for K over {nine} networks, an admin's reset, {per} more wrong: the account isn't"
          " locked (its count started afresh)", repr(codes))

    m = add_user("qa-mike")
    for net in [fresh_net() for _ in range(nine)]:
        [login(m, f"wrong {n}", net) for n in range(per)]
    check(login(m, PASSWORD, fresh_net()) == 200, f"{nine * per} wrong for M over {nine} networks; M signs in")
    [login(m, f"wrong again {n}", fresh_net()) for n in range(per)]
    check(login(m, PASSWORD, fresh_net()) == 200,
          f"...then {per} more wrong: not locked (signing in started the account's count again)")


def main() -> int:
    with client():  # start-up: the database
        addresses()
        for section in (per_account_and_network, per_network, per_account_everywhere, new_password_starts_afresh):
            try:
                section()
            except Exception as exc:  # a crash is a failure, not a pass
                import traceback
                traceback.print_exc()
                FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
