"""Browser smoke for the Carlink website (QA plan 2026-12-20, groups G1, G6
sign-up, G8): a real browser (Playwright's Chromium, headless) drives the
dashboard's production build against a local api whose AI is FAKE.

    python tools/browser_smoke/smoke.py --build      # build the dashboard first (as CI builds it), then run
    python tools/browser_smoke/smoke.py              # run on the build already in apps/dashboard/.next
    python tools/browser_smoke/smoke.py --json out.json --shots DIR   # results file; screenshots on failure

Needs: the api's lock installed (apps/bot-service/requirements.txt: Playwright,
uvicorn, Pillow, openpyxl), `python -m playwright install chromium`, and
`npm ci` in apps/dashboard. Ports 28080 (api), 23000 (the browser's address,
an nginx stand-in: front_proxy.py) and 23001 (next start); --api-port etc.
change them.

Sandbox only, and made-up only: a throwaway database and storage (stack.py),
three made-up accounts with random passwords kept in memory, synthetic photos
drawn here (seed_staging.placeholder_photo: "SYNTHETIC TEST PHOTO -- not a
real vehicle"), the made-up plate TST 2412, "Leakville". No AI call leaves
the machine (fake_gemini answers them all); the api's outside traffic goes to
a dead proxy; the browser's requests to any other site are blocked and listed.

What it checks (IDs as in plans/2026-12-20-qa/results/Q2.md):
  QA-G6-1  sign-up open: a visitor makes an account and is signed in as a User
  QA-G6-2  sign-up closed: the admin turns sign-ups off on Settings > Users;
           the sign-up page says so and the API refuses a sign-up
  QA-G1-2  a made-up case: upload 6 photos -> AI sort and read (fake) -> review
           -> parties -> File case -> prices, labour, lump sum -> sign off ->
           PDF and Excel download (valid files; the Excel's 4 sheets)
  QA-G1-3  the 3D damage map on all 5 body types (each model fetched, drawn);
           a case page preloads its own model only, fetched once (QA-G12-5)
  QA-G1-4  the leave guard keeps unsaved typing (in-app link, Back, reload)
  QA-G1-1  every page opens with 0 console errors (admin; case tabs; inbox)
  QA-G8-1  every Settings page opens as an admin
  QA-G8-2  as a plain user: admin-only Settings pages show the lock card,
           the admin API routes answer 403
  QA-G1-6  case actions: the Cases list's stage tab and search (worked out
           on the server, QA-G12-3), Preview PDF, Reopen, Delete (a seeded case)
  QA-G12-7 typing on the Cover page re-renders nothing in Damage detection
           (a React DevTools-style commit hook counts what rendered per key)
  QA-G12-3 the Cases list after a full load: "Claim type not recorded"
           filters (its option value survives the HTML parser), and a Delete
           on the list comes back to the same tab, filters and search
  SPEED2-LAZY a tab whose code can't be fetched says so in its place; the
           case and its unsaved typing stay, and Try again loads it
  SPEED2B-THUMB the Cases list's photos: none in the page as the server
           sends it, none asked for before the page has loaded, each in a
           48x36 box that doesn't change when the photo arrives
  SPEED2B-BACK the Cases list's photos after in-app moves: in within a few
           seconds while a case page's 3D model is still coming (not held
           for it), and drawn at once on Back from a case
  SPEED2B-ERR the error screen (app/error.tsx, in the shell's first scripts
           since 2b) still draws in a page's place, inside the app's frame,
           when the next page's scripts can't be fetched
  QA-G13-9 the hourly photo limit (S-M2; review M2/L4 of PR #148), local
           only: a plain account drops 78 photos at phone width; 60 go in, at
           most 3 are sent and refused, the rest wait ("Hourly limit: try
           again later" on screen), Save & exit stays off, Retry sends one
  QA-G1-5  a clean run: no ERROR in the api's log or next start's, every AI
           call answered by the fake
  QA-G12-12 no request to any other site on any page (the web fonts are
           self-hosted: no visitor's address goes to Google; QA-G1-8)

On STAGING (the QA plan's 28 Dec walkthrough, run by the lead; never
production -- refused):

    # typed (not echoed, not in the shell's history) from the password manager:
    read -rs CARLINK_SMOKE_ADMIN_PASSWORD; read -rs CARLINK_SMOKE_STAFF_PASSWORD; read -rs CARLINK_SMOKE_USER_PASSWORD
    export CARLINK_SMOKE_ADMIN_PASSWORD CARLINK_SMOKE_STAFF_PASSWORD CARLINK_SMOKE_USER_PASSWORD
    python tools/browser_smoke/smoke.py --target https://carlink-staging.34-16-92-98.sslip.io

as staging-admin, -staff and -user (Remote says how). Changes nothing but
one made-up case (TST 2412, synthetic photos) by staging-staff; one AI run
(that case's sort and read, in staging's lane); sign-up checks read-only.

Exit code 0 when no check failed; 1 otherwise (each FAIL is listed with its
evidence; SKIP says why).
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from stack import BOT_SERVICE, DASHBOARD, Account, Stack, build_dashboard  # noqa: E402

PROD_HOST = "carlink.34-16-92-98.sslip.io"

BODY_TYPES = ["Sedan", "Hatchback", "SUV", "MPV", "Van"]
GLB = {"Sedan": "sedan", "Hatchback": "hatchback", "SUV": "suv", "MPV": "mpv", "Van": "van"}
# The 3D map's "drawn" signal: its canvas is there and no "Loading" placeholder
# or overlay is left on the stage (DamageMapPanel MapStage, VehicleBlueprint3D
# ModelReady; scripts/measure_speed.py waits on the same).
MODEL_SHOWN_JS = """() => { const s = document.querySelector(".dmap-stage-slot");
  return !!s && !!s.querySelector("canvas") && !s.querySelector(".blueprint-3d-loading"); }"""
ADMIN_PAGES = ["/settings/company", "/settings/users", "/settings/ai-usage", "/settings/ai-accuracy"]
SETTINGS_PAGES = ["/settings", *ADMIN_PAGES, "/settings/my-prices"]
# Admin-only API routes (require_admin) a plain user must get 403 from.
ADMIN_API = ["/users", "/account-links", "/ai-usage", "/admin/ai-accuracy", "/system/info", "/setup/llm-keys",
             "/admin/retention", "/admin/components", "/admin/user-prices", "/admin/l1-rules"]
CRASH_WORDS = ("Application error", "This page could not be found", "Internal Server Error",
               "Something went wrong", "Unhandled Runtime Error")
PLATE = "TST 2412"  # fake_gemini.PLATE: the made-up car the fake AI "reads"
# QA-G12-7: a stand-in for React DevTools' global hook, installed before the
# page's scripts. React (production builds too) calls onCommitFiberRoot after
# each commit; this counts the components that rendered in it, by the case
# page panel they sit in (data-case-panel), the way DevTools decides "did it
# render": a new mount, or the PerformedWork flag, walking only the subtrees
# that changed.
RENDER_COUNT_JS = """(() => {
  const PERFORMED_WORK = 1, COMPONENTS = new Set([0, 1, 11, 14, 15]);
  let counts = {}, commits = 0, id = 0;
  const panelOf = (f) => { for (let p = f.return; p; p = p.return)
    if (p.tag === 5 && p.stateNode && p.stateNode.getAttribute) { const v = p.stateNode.getAttribute("data-case-panel"); if (v) return v; }
    return "shell"; };
  const walk = (next, prev) => {
    if (COMPONENTS.has(next.tag) && (!prev || (next.flags & PERFORMED_WORK))) { const k = panelOf(next); counts[k] = (counts[k] || 0) + 1; }
    if (prev && next.child === prev.child) return;
    for (let c = next.child; c; c = c.sibling) walk(c, c.alternate);
  };
  window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = { renderers: new Map(), supportsFiber: true, isDisabled: false,
    inject(r) { id += 1; this.renderers.set(id, r); return id; }, checkDCE() {}, onScheduleFiberRoot() {},
    onCommitFiberUnmount() {}, onPostCommitFiberRoot() {},
    onCommitFiberRoot(_id, root) { if (!window.__countRenders) return; commits += 1; walk(root.current, root.current.alternate); } };
  window.__renders = { reset() { counts = {}; commits = 0; }, snapshot() { return { commits, ...counts }; } };
})();"""
# The made-up cover facts sign-off needs (app/reports/review.MUST_HAVE).
COVER = {"Our Ref": "CL 90001 TST 2412", "Date of request": "1st December 2026",
         "Requested by": "Test Insurer Leakville", "Type of claim": "Own damage",
         "Workshop": "M/S Leakville Test Workshop", "Date of survey": "2nd December 2026",
         "Point of impact": "Rear centre"}


@dataclass
class Result:
    id: str
    what: str
    status: str = "FAIL"
    evidence: list[str] = field(default_factory=list)
    seconds: float = 0.0


class Run:
    def __init__(self, stack, shots: Path | None, remote: bool = False):
        self.st = stack
        self.base = stack.base_url
        # Against a staging stack (--target): nothing is seeded or switched,
        # the AI is the stack's own, and a check that would change a setting
        # there is skipped (staging sign-ups stay closed: owner, 23 Dec 2026).
        self.remote = remote
        self.shots = shots
        self.results: list[Result] = []
        self.external: set[str] = set()
        self.case_id: str | None = None
        self.glb: dict[str, int] = {}
        # How many times each model file came over the network (a preload
        # three's fetch didn't take would show as 2).
        self.glb_hits: dict[str, int] = {}
        self.seeded: dict[str, str] = {}

    # ------------------------------------------------------------ browser

    def context(self, browser, role: str | None):
        ctx = browser.new_context(viewport={"width": 1642, "height": 844}, accept_downloads=True)

        def block(route):
            self.external.add(re.sub(r"^(https?://[^/]+).*$", r"\1", route.request.url))
            route.abort()

        # A regex, matched in the browser: a Python predicate would stall
        # every request while this script waits.
        ctx.route(re.compile(r"^(?!" + re.escape(self.base) + r"/)(https?|wss?)://"), block)
        page = ctx.new_page()
        page.watch = Watch(page, self.base)  # type: ignore[attr-defined]
        page.on("response", self._note_glb)
        if role:
            self.sign_in(page, role)
        return ctx, page

    def _note_glb(self, response):
        m = re.search(r"/assets/vehicles/(\w+)\.v\d+\.glb", response.url)
        if m:
            self.glb[m.group(1)] = response.status
            self.glb_hits[m.group(1)] = self.glb_hits.get(m.group(1), 0) + 1

    def sign_in(self, page, role: str) -> None:
        acct = self.st.accounts[role]
        page.goto(self.base + "/login")
        page.get_by_label("Email or username").fill(acct.username)
        page.get_by_label("Password", exact=True).fill(acct.password)
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url(lambda u: "/login" not in u, timeout=30000)

    def shot(self, page, name: str) -> None:
        if self.shots is None:
            return
        self.shots.mkdir(parents=True, exist_ok=True)
        try:
            page.screenshot(path=str(self.shots / f"{name}.png"), full_page=True)
        except Exception:
            pass

    def visit(self, page, path: str, *, settle_ms: int = 700) -> dict:
        """Opens `path`; what went wrong on the way (console errors, page
        errors, 5xx answers, a crash page), and the time to settle."""
        mark = page.watch.mark()
        t0 = time.time()
        resp = page.goto(self.base + path, wait_until="load", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass  # a page that polls; the console and answers still count
        page.wait_for_timeout(settle_ms)
        secs = time.time() - t0
        body = page.locator("body").inner_text(timeout=10000)
        problems = page.watch.since(mark)
        crash = [w for w in CRASH_WORDS if w in body]
        if crash:
            problems.append(f"crash text: {crash}")
        if resp is not None and resp.status >= 400:
            problems.append(f"HTTP {resp.status}")
        return {"path": path, "seconds": round(secs, 1), "problems": problems, "body": body, "url": page.url}

    # ------------------------------------------------------------ checks

    def check(self, rid: str, what: str):
        result = Result(rid, what)
        self.results.append(result)
        return _Check(self, result)

    def skip(self, rid: str, what: str, why: str) -> None:
        self.results.append(Result(rid, what, "SKIP", [why]))

    def click_until(self, page, button, done, tries: int = 3, wait_ms: int = 6000) -> bool:
        """Clicks `button` until `done` (a locator) shows: a click that lands
        before the page has hydrated does nothing, and Playwright's own
        waiting can't see hydration."""
        for _ in range(tries):
            button.click()
            try:
                done.wait_for(timeout=wait_ms)
                return True
            except Exception:
                continue
        return False

    def signup_open(self, browser) -> None:
        if self.remote:
            self.skip("QA-G6-1", "Sign-up open", "not on staging: its sign-ups stay closed (owner, 23 Dec 2026)")
            return
        with self.check("QA-G6-1", "Sign-up open: a visitor makes an account and is signed in as a User") as r:
            ctx, page = self.context(browser, None)
            try:
                v = self.visit(page, "/signup")
                r.need(not v["problems"], f"/signup opened cleanly ({v['seconds']}s)", f"/signup: {v['problems']}")
                r.need("Create account" in v["body"], "the form is shown", "no sign-up form on /signup")
                page.locator("#signup-username").fill("smoke-newcomer")
                page.locator("#signup-email").fill("smoke-newcomer@example.com")
                page.locator("#signup-password").fill(secrets.token_urlsafe(18))
                page.get_by_role("button", name="Create account").click()
                page.wait_for_url(lambda u: "/signup" not in u and "/login" not in u, timeout=30000)
                me = page.request.get(self.base + "/api/auth/me")
                role = me.json().get("role") if me.ok else None
                r.need(role == "user", f"signed in at once, role {role!r}", f"after sign-up /auth/me said {me.status} role {role!r}")
                r.need(not page.watch.since(0), "0 console errors", f"console: {page.watch.since(0)}")
            finally:
                ctx.close()

    def signup_closed(self, browser) -> None:
        with self.check("QA-G6-2", "Sign-up closed: admin turns it off (local only); /signup says closed; the API refuses") as r:
            ctx, page = self.context(browser, "admin")
            try:
                v = self.visit(page, "/settings/users")
                if self.remote:
                    r.need("New signups: off" in v["body"], "Settings > Users shows 'New signups: off' (not changed here)",
                           "Settings > Users does not show 'New signups: off'")
                else:
                    r.need("New signups: on" in v["body"], "Settings > Users shows 'New signups: on'",
                           "no 'New signups: on' switch")
                    page.on("dialog", lambda d: d.accept())
                    switch = page.locator(".signup-switch")
                    off = self.click_until(page, switch.get_by_role("button", name="Turn off"),
                                           page.locator(".signup-switch.off"))
                    r.need(off, "turned off (confirm accepted); the switch shows 'off'",
                           f"the switch did not turn off: {switch.inner_text()[:200]!r}")
            finally:
                ctx.close()
            ctx, page = self.context(browser, None)
            try:
                v = self.visit(page, "/signup")
                r.need("Signups are closed" in v["body"], "/signup says 'Signups are closed'", "/signup does not say closed")
                r.need(page.get_by_role("button", name="Create account").count() == 0, "no Create account button",
                       "the Create account button is still there")
                res = page.request.post(self.base + "/api/auth/signup", headers={"Origin": self.base},
                                        data={"username": "smoke-late", "email": "smoke-late@example.com",
                                              "password": secrets.token_urlsafe(18)})
                r.need(res.status in (403, 409, 423), f"POST /api/auth/signup refused ({res.status})",
                       f"POST /api/auth/signup answered {res.status} while closed")
                r.need(not v["problems"], "0 console errors", f"console: {v['problems']}")
            finally:
                ctx.close()

    def case_flow(self, browser) -> None:
        from seed_staging import placeholder_photo

        photos = []
        for i in range(1, 7):
            f = self.st.tmp / f"smoke-photo-{i}.jpg"
            f.write_bytes(placeholder_photo(i, 24, damage=i % 2 == 0))
            photos.append(str(f))
        ctx, page = self.context(browser, "staff")
        try:
            ai = "the stack's own AI" if self.remote else "fake"
            with self.check("QA-G1-2a", f"New case: upload 6 synthetic photos, AI sort + read ({ai}), review, parties, File case") as r:
                v = self.visit(page, "/reports/new")
                r.need(not v["problems"], "/reports/new opened cleanly", f"/reports/new: {v['problems']}")
                page.locator("input[type=file]").first.set_input_files(photos)
                t0 = time.time()
                # The one AI run of the walkthrough (on staging: its sort and read).
                page.get_by_role("button", name="Start AI processing").click(timeout=60000)
                page.get_by_role("button", name=re.compile(r"Looks right")).click(timeout=300000 if self.remote else 90000)
                r.ok(f"uploaded, sorted and read in {time.time() - t0:.1f}s")
                review_body = page.locator("main").inner_text()
                values = page.locator("main input").evaluate_all("els => els.map(e => e.value)")
                parts = re.search(r"Damaged parts \((\d+)\)", review_body)
                if self.remote:
                    r.ok(f"review step: the AI read {parts.group(1) if parts else '?'} damaged part(s)")
                    # The made-up plate, whatever the AI read off the synthetic photos.
                    page.get_by_label("Registration No.", exact=True).fill(PLATE)
                else:
                    r.need(PLATE in values and parts and parts.group(1) == "2",
                           "review step: the fake reading's plate and 2 damaged parts shown",
                           "review step lacks the read plate or the 2 parts")
                with self.check("QA-G1-3a", "3D damage map: the Body type picker draws all 5 models (New case, review step)") as r3:
                    self.three_d_picker(page, r3)
                page.get_by_role("button", name="Next: parties").click(timeout=30000)
                page.get_by_role("button", name="File case").click(timeout=30000)
                page.wait_for_url(re.compile(r"/reports/[0-9a-f]+(\?|$)"), timeout=120000)
                self.case_id = page.url.split("?")[0].rstrip("/").split("/")[-1]
                page.get_by_text("Draft — awaiting sign-off").first.wait_for(timeout=60000)
                body = page.locator("main").inner_text()
                r.need(PLATE in body, f"filed: the case page shows {PLATE}, a draft awaiting sign-off",
                       "the case page after filing lacks the plate")
                r.need(not page.watch.since(0), "0 console errors in the wizard", f"console: {page.watch.since(0)}")

            if not self.case_id:
                return
            with self.check("QA-G1-4", "Leave guard keeps unsaved typing (in-app link, Back, reload)") as r:
                self.leave_guard(page, r)
            with self.check("QA-G1-2b", "The filed case: save cover, Annex A prices, Annex B labour, Annex C, sign off") as r:
                self.finish_case(page, r)
            with self.check("QA-G1-2c", "Signed case: PDF and Excel download from the case page") as r:
                self.downloads(page, r)
        finally:
            ctx.close()

    def canvas_drawn(self, page, body: str, mark: int, r) -> list[int]:
        """Waits for `body`'s model, then for the map's own "drawn" signal,
        lets software WebGL draw, and checks the 3D canvas: the model
        answered 200, the drawing has the car's light pixels, no console
        error. Returns the small grey picture."""
        from PIL import Image
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        end = time.time() + 30
        while GLB[body] not in self.glb and time.time() < end:
            page.wait_for_timeout(250)
        # The model is showing: the stage's "Loading 3D asset…" overlay is
        # gone (it goes when ModelReady, inside the model's Suspense, mounts).
        # Before, a fixed 2.5 s after the file arrived: on GitHub's slower
        # runner the parse could still be going (the CI flake of 23-24 Dec).
        try:
            page.wait_for_function(MODEL_SHOWN_JS, polling=100, timeout=60000)
        except PlaywrightTimeout:
            r.need(False, "", f"{body}: the map still says it is loading the model after 60 s")
        page.wait_for_timeout(2500)  # software WebGL's first frames (as before)
        canvas = page.locator(".dmap-stage-slot canvas").first
        try:
            png = canvas.screenshot(timeout=45000)
        except PlaywrightTimeout:
            # Seen on GitHub's runner only: Playwright waited 30 s for the
            # canvas to be "stable" (the same box two animation frames
            # running) while software WebGL was drawing. The same picture,
            # taken once more as a clip of the page (no stability wait); the
            # pixels are judged exactly as before.
            r.info(f"{body}: the canvas screenshot waited 45 s for the element to settle; taken again as a page clip")
            canvas.evaluate("el => el.scrollIntoView({ block: 'center' })")
            page.wait_for_timeout(1000)
            box = canvas.bounding_box()
            if not box:
                raise
            png = page.screenshot(clip=box, timeout=45000)
        img = Image.open(io.BytesIO(png)).convert("L").resize((160, 90))
        pixels = list(img.getdata())
        bright = sum(1 for p in pixels if p > 110) / len(pixels)
        status = self.glb.get(GLB[body])
        errs = page.watch.since(mark)
        r.need(status == 200 and bright > 0.01 and not errs,
               f"{body}: model {GLB[body]}.v2.glb HTTP {status}, drawn ({bright:.1%} light pixels), 0 console errors",
               f"{body}: model HTTP {status}, light pixels {bright:.1%}, console {errs}")
        return pixels

    def three_d_picker(self, page, r) -> None:
        select = page.get_by_label("Body type (picks the 3D model)")
        r.need(select.count() == 1, "the Body type picker is on the review step", "no Body type picker on the review step")
        pictures = {}
        try:
            for body in BODY_TYPES:
                mark = page.watch.mark()
                select.select_option(label=body)
                pictures[body] = self.canvas_drawn(page, body, mark, r)
        finally:
            # Back to Sedan even when a model above failed: the case is filed
            # next, and QA-G1-3b opens it as the sedan (a failure here used to
            # fail that check too). If the page itself died, this reset fails
            # as well: noted, so the error above stays the one reported.
            try:
                select.select_option(label="Sedan")
                page.wait_for_timeout(1500)  # the wizard saves the choice
            except Exception as exc:  # any failure here is secondary
                r.info(f"could not set the Body type back to Sedan: {type(exc).__name__}: {str(exc)[:200]}")
        names = list(pictures)
        same = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]
                if sum(abs(x - y) for x, y in zip(pictures[a], pictures[b])) / len(pictures[a]) < 1.0]
        r.need(not same, "each body type draws a different car", f"identical drawings: {same}")

    def three_d_cases(self, browser) -> None:
        """The case page of five filed cases, one per body type (the main
        case a sedan; four made here through the app's own API)."""
        with self.check("QA-G1-3b", "3D damage map on the case page: one filed case per body type (5)") as r:
            cases = {"Sedan": self.case_id} if self.case_id else {}
            if self.remote:
                r.info("on staging: only this run's case (a sedan); the picker check QA-G1-3a drew all 5 models")
            else:
                cases.update(self.seed_cases([b for b in BODY_TYPES if b not in cases]))
            self.glb.clear()  # a new browser context: each model must load again
            self.glb_hits.clear()
            ctx, page = self.context(browser, "admin")
            try:
                for body in BODY_TYPES:
                    cid = cases.get(body)
                    if not cid and self.remote:
                        continue
                    if not cid:
                        r.need(False, "", f"{body}: no case to open")
                        continue
                    mark = page.watch.mark()
                    v = self.visit(page, f"/reports/{cid}")
                    shown = page.locator("strong", has_text=re.compile(rf"^{body}$")).count() > 0
                    r.need(shown and not v["problems"], f"{body} case: the map says {body} ({v['seconds']}s)",
                           f"{body} case: body shown {shown}, problems {v['problems']}")
                    self.canvas_drawn(page, body, mark, r)
                    # QA-G12-5: the page asked for this case's model (and only
                    # this one) early, with its first data; three's own fetch
                    # then took that download instead of making a second.
                    want = f"/assets/vehicles/{GLB[body]}.v2.glb"
                    preloads = page.locator('link[rel="preload"][as="fetch"]').evaluate_all(
                        "els => els.map(e => e.getAttribute('href'))")
                    r.need(preloads == [want], f"{body} case: the page preloads its own model only ({want})",
                           f"{body} case: model preloads {preloads}, want [{want!r}]")
                    hits = self.glb_hits.get(GLB[body], 0)
                    r.need(hits == 1, f"{body} case: the model came over the network once (the preload was used)",
                           f"{body} case: {GLB[body]}.v2.glb fetched {hits} times")
            finally:
                ctx.close()

    def case_actions(self, browser) -> None:
        """The signed case's other actions, as an admin: the Cases list's
        stage tab, Preview PDF, Reopen; and Delete (a seeded case; local only)."""
        if not self.case_id:
            self.skip("QA-G1-6", "Case actions", "no case was filed (QA-G1-2a failed)")
            return
        with self.check("QA-G1-6", "Case actions: Cases list stage tab, Preview PDF, Reopen, Delete") as r:
            ctx, page = self.context(browser, "admin")
            dialogs: list[str] = []

            def accept(d):
                dialogs.append(d.message[:60])
                d.accept()

            page.on("dialog", accept)
            try:
                self.visit(page, "/reports")
                tab = page.get_by_role("tab", name=re.compile(r"^Signed off \(\d+\)"))
                tab.click()
                # The tab is worked out on the server (QA-G12-3): its rows
                # arrive with the new address, then the table is no longer busy.
                page.wait_for_url(re.compile(r"[?&]stage=signed"), timeout=30000)
                page.wait_for_function("() => !document.querySelector('[aria-busy=\"true\"]')", timeout=30000)
                rows = page.locator("table tbody tr")
                listed = [rows.nth(i).inner_text() for i in range(rows.count())]
                r.need(any(PLATE in t for t in listed) and all("Signed off" in t for t in listed),
                       f"Cases list, '{tab.inner_text()}': the signed case is listed, and only signed-off cases",
                       f"Signed off tab: {tab.inner_text()!r}, rows {[t[:40] for t in listed]}")
                # The search box searches every case on the server, 300 ms
                # after the last key.
                page.get_by_role("tab", name=re.compile(r"^All \(\d+\)")).click()
                page.wait_for_url(lambda u: "stage=" not in u, timeout=30000)
                page.get_by_label("Search cases").fill(PLATE.lower())
                page.wait_for_url(re.compile(r"[?&]q=tst"), timeout=30000)
                page.wait_for_function("() => !document.querySelector('[aria-busy=\"true\"]')", timeout=30000)
                found = [rows.nth(i).inner_text() for i in range(rows.count())]
                r.need(bool(found) and all(PLATE in t for t in found), f"Cases list search '{PLATE.lower()}': {len(found)} row(s), each {PLATE}",
                       f"search: rows {[t[:40] for t in found]}")

                self.visit(page, f"/reports/{self.case_id}")
                page.get_by_role("button", name="Report").click()
                page.get_by_role("menuitem", name="Preview PDF").click()
                frame = page.locator("iframe[title^='PDF Preview']")
                frame.wait_for(timeout=120000)
                src = frame.get_attribute("src") or ""
                r.need(src.startswith(("blob:", "/", "http")), "Preview PDF: the preview frame opens with the PDF",
                       f"Preview PDF: iframe src {src[:40]!r}")
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)

                page.get_by_role("button", name="Reopen").first.click()
                end = time.time() + 60
                status = None
                while time.time() < end:
                    status = page.request.get(f"{self.base}/api/reports/{self.case_id}").json().get("status")
                    if status != "Signed Off":
                        break
                    page.wait_for_timeout(500)
                r.need(status not in (None, "Signed Off") and any("Reopen" in d for d in dialogs),
                       f"Reopen: asked first, then the case is a draft again (status {status!r})",
                       f"Reopen: status {status!r}, dialogs {dialogs}")

                if self.remote or not self.seeded.get("Van"):
                    r.info("Delete not tried (staging, or no seeded case)")
                else:
                    victim = self.seeded["Van"]
                    self.visit(page, f"/reports/{victim}")
                    page.get_by_role("button", name="Delete").click()
                    page.wait_for_url(lambda u: f"/reports/{victim}" not in u, timeout=60000)
                    gone = page.request.get(f"{self.base}/api/reports/{victim}").status
                    r.need(gone == 404 and any("Delete this report" in d for d in dialogs),
                           f"Delete (a seeded case): asked first, left the page, the case answers {gone}",
                           f"Delete: the case answers {gone}, dialogs {dialogs}")
                r.need(not page.watch.since(0), "0 console errors", f"console: {page.watch.since(0)}")
            finally:
                ctx.close()

    def typing_renders(self, browser) -> None:
        """QA-G12-7: a key typed on the Cover page re-renders the Cover tab
        and the page's header, never Damage detection (it stays mounted,
        hidden, and was 9 in 10 of the work per key). Counted in the real
        page by RENDER_COUNT_JS; nothing is saved."""
        case = self.case_id or self.seeded.get("Sedan")
        if not case:
            self.skip("QA-G12-7", "Typing on the Cover page", "no case was filed or seeded")
            return
        with self.check("QA-G12-7", "Typing on the Cover page re-renders nothing in Damage detection") as r:
            ctx, page = self.context(browser, "admin")
            ctx.add_init_script(RENDER_COUNT_JS)
            try:
                self.visit(page, f"/reports/{case}")
                # The 3D model drawn first: its arrival re-renders Damage
                # detection, which must not land in the count below.
                try:
                    page.wait_for_function(MODEL_SHOWN_JS, polling=100, timeout=60000)
                except Exception:
                    r.info("the 3D map had not drawn its model after 60 s; counting anyway")
                page.locator(".case-tab-bar .case-tab", has_text="Cover page").first.click()
                field_ = page.locator("label.cover-field", has_text=re.compile(r"^\s*Requested by")).locator("input").first
                field_.wait_for(timeout=30000)
                if not field_.is_editable():
                    r.need(False, "the Cover page can be typed in", "Requested by is read-only (the case is still signed off?)")
                    return
                field_.click()
                before = field_.input_value()
                page.wait_for_timeout(500)
                page.evaluate("() => { window.__renders.reset(); window.__countRenders = true; }")
                page.keyboard.type("Leakvil", delay=120)
                page.wait_for_timeout(600)
                got = page.evaluate("() => window.__renders.snapshot()")
                r.need(field_.input_value() == before + "Leakvil", "the 7 keys are in the field", f"field reads {field_.input_value()!r}")
                r.need(got.get("commits", 0) >= 7 and got.get("cover", 0) > 0,
                       f"counted: {got.get('commits', 0)} commits, {got.get('cover', 0)} Cover tab renders, {got.get('shell', 0)} header/tab bar",
                       f"the counter saw nothing: {got}")
                r.need(got.get("detection", 0) == 0, "Damage detection rendered 0 components while typing",
                       f"Damage detection re-rendered {got.get('detection')} components over 7 keys: {got}")
                r.need(not page.watch.since(0), "0 console errors", f"console: {page.watch.since(0)}")
            finally:
                ctx.close()  # never saved

    def list_after_full_load(self, browser) -> None:
        """QA-G12-3 (review of PR #163, M1 and M3): the Cases list keeps its
        state in the address, so a full load must work as well as a click.
        Two made-up cases with no claim type are seeded for it; one of them
        is deleted from the list."""
        if self.remote:
            self.skip("QA-G12-3", "Cases list after a full load", "seeds and deletes cases: local only")
            return
        with self.check("QA-G12-3", "Cases list after a full load: 'Claim type not recorded' filters; Delete keeps the tab, filters and search") as r:
            made = self.seed_cases(["Sedan", "Hatchback"], first=91, remember=False,
                                   edit=lambda d: d["insurance_details"].update(claim_type=None))
            keep, victim = made["Sedan"], made["Hatchback"]  # TST 2591, TST 2592
            ctx, page = self.context(browser, "admin")
            dialogs: list[str] = []

            def accept(d):
                dialogs.append(d.message[:60])
                d.accept()

            page.on("dialog", accept)
            idle = "() => !document.querySelector('[aria-busy=\"true\"]')"
            rows = page.locator("table tbody tr")
            claim = page.get_by_label("Claim type", exact=True)
            try:
                self.visit(page, "/reports")  # a full load: the options come from the server's HTML
                values = claim.locator("option").evaluate_all("os => os.map(o => o.value)")
                r.need(all(v.isprintable() for v in values), f"the claim-type options' values, as the browser parsed them, are printable: {values}",
                       f"an option value the HTML parser changed: {values!r}")
                claim.select_option(label="Claim type not recorded")
                page.wait_for_url(re.compile(r"[?&]noclaim=1"), timeout=30000)
                page.wait_for_function(idle, timeout=30000)
                listed = [rows.nth(i).inner_text() for i in range(rows.count())]
                r.need(any("TST 2591" in t for t in listed) and all("Not recorded" in t for t in listed),
                       f"'Claim type not recorded' after a full load: noclaim=1, {len(listed)} row(s), each 'Not recorded'",
                       f"noclaim: rows {[t[:60] for t in listed]}")
                # A refresh on that address, then a search: the dropdown
                # still says what the list is filtered by.
                self.visit(page, "/reports?noclaim=1")
                page.get_by_label("Search cases").fill("tst 259")
                page.wait_for_url(re.compile(r"[?&]q=tst"), timeout=30000)
                page.wait_for_function(idle, timeout=30000)
                shown = claim.evaluate("s => s.selectedOptions[0] ? s.selectedOptions[0].textContent : ''")
                r.need(shown == "Claim type not recorded" and "noclaim=1" in page.url,
                       "after a refresh and a search the dropdown still reads 'Claim type not recorded'",
                       f"the dropdown reads {shown!r} at {page.url}")
                # Delete on the list: back to the same address, not to page 1 of everything.
                before = page.url
                row = page.locator("tr", has_text="TST 2592")
                row.get_by_role("button", name="Delete").click()
                row.wait_for(state="detached", timeout=60000)
                page.wait_for_function(idle, timeout=30000)
                gone = page.request.get(f"{self.base}/api/reports/{victim}").status
                still = [rows.nth(i).inner_text() for i in range(rows.count())]
                r.need(gone == 404 and any("Delete this report" in d for d in dialogs), "Delete from the list: asked first, the case answers 404",
                       f"Delete: the case answers {gone}, dialogs {dialogs}")
                r.need(page.url == before and page.get_by_label("Search cases").input_value() == "tst 259"
                       and any("TST 2591" in t for t in still),
                       "...and the list comes back as it was: same address (search, noclaim), the search box, the other case",
                       f"after Delete: {page.url} (was {before}), box {page.get_by_label('Search cases').input_value()!r}, rows {[t[:40] for t in still]}")
                r.need(not page.watch.since(0), "0 console errors", f"console: {page.watch.since(0)}")
            finally:
                ctx.close()
            self.delete_case(keep)

    def list_photos_wait(self, browser) -> None:
        """SPEED2B-THUMB (staging, Dec 2026): the Cases list's photos used to
        start with the page and take all 6 connections of a slow link while a
        small script React needed waited behind them (a click answered at
        9.1 s instead of about 4.5 s on Slow 4G). Now the page as the server
        sends it has an empty 48x36 box in each photo's place (seen with the
        app's scripts held back), no photo is asked for before the window's
        load, and the photo, once in, takes exactly the box's place.
        Read-only."""
        with self.check("SPEED2B-THUMB", "Cases list photos: none before the page has loaded; a 48x36 box holds each one's place") as r:
            ctx, page = self.context(browser, "admin")
            bare = None
            boxes = """() => [...document.querySelectorAll('table.triage-table tbody tr')].slice(0, 8).map(tr => {
                const c = tr.querySelector('.cases-thumb'); const b = c && c.getBoundingClientRect();
                return { thumb: !!c, w: b ? Math.round(b.width) : 0, h: b ? Math.round(b.height) : 0,
                         row: Math.round(tr.getBoundingClientRect().height), img: !!tr.querySelector('.cases-thumb img') }; })"""
            try:
                # The page as the server sends it: the app's scripts held
                # back (the HTML's own inline ones still run), so nothing
                # hydrates and every row stays as it came.
                bare = browser.new_context(viewport={"width": 1642, "height": 844}, storage_state=ctx.storage_state())
                bare.route(re.compile(r"/_next/static/chunks/.*\.js(\?|$)"), lambda route: route.abort())
                still = bare.new_page()
                still.goto(self.base + "/reports", wait_until="load", timeout=60000)
                before = still.evaluate(boxes)
                srcs = still.evaluate("() => [...document.querySelectorAll('img')].map(i => i.getAttribute('src') || '')")
                r.need(any(b["thumb"] for b in before) and not any(b["img"] for b in before)
                       and not any("_thumb" in u or "/photos/" in u for u in srcs),
                       f"as the server sends it: {sum(b['thumb'] for b in before)} photo box(es), no photo in the page",
                       f"server HTML: boxes {before}, img srcs {srcs[:5]}")
                self.visit(page, "/reports")
                page.wait_for_function("""() => { const i = [...document.querySelectorAll('.cases-thumb img')];
                    return i.length > 0 && i.every(x => x.complete && x.naturalWidth > 0); }""", timeout=60000)
                timing = page.evaluate("""() => { const nav = performance.getEntriesByType('navigation')[0];
                    const t = performance.getEntriesByType('resource').filter(e => e.name.includes('_thumb.jpg'));
                    return { load: Math.round(nav.loadEventStart), starts: t.map(e => Math.round(e.startTime)),
                             low: [...document.querySelectorAll('.cases-thumb img')].every(i => i.getAttribute('fetchpriority') === 'low') }; }""")
                r.need(timing["starts"] and min(timing["starts"]) >= timing["load"] and timing["low"],
                       f"{len(timing['starts'])} photo(s) asked for at low priority, the first at {min(timing['starts'] or [0])} ms, "
                       f"after the window's load ({timing['load']} ms)",
                       f"photos asked for at {timing['starts']} ms, the window's load at {timing['load']} ms, low priority {timing['low']}")
                after = page.evaluate(boxes)
                same = [(a["w"], a["h"], a["row"]) == (b["w"], b["h"], b["row"]) for a, b in zip(after, before) if a["thumb"]]
                r.need(same and all(same) and all((a["w"], a["h"]) == (48, 36) for a in after if a["thumb"]),
                       f"each photo fills its 48x36 box; {len(same)} row(s) the same height as before it came",
                       f"boxes before {before}, after {after}")
                r.need(not page.watch.since(0), "0 console errors", f"console: {page.watch.since(0)}")
            finally:
                if bare is not None:
                    bare.close()
                ctx.close()

    def list_photos_after_moves(self, browser) -> None:
        """SPEED2B-BACK (review of PR #167, M1 and L2): a case page's 3D model
        preload stays in the page's <head> after an in-app move. The Cases
        list waited for every preload before asking for its photos, so back
        on the list from a case whose model was still coming (a slow link)
        the photos waited for the model, up to the 30 s cap. Here the model
        is held back the whole time: the list's photos must still come
        within a few seconds. Then a case and Back: the photos already shown
        are drawn at once, with no empty box. Read-only."""
        case = self.case_id or self.seeded.get("Sedan")
        if not case:
            self.skip("SPEED2B-BACK", "Cases list photos after in-app moves", "no case was filed or seeded")
            return
        with self.check("SPEED2B-BACK", "Cases list photos after in-app moves: not held for a case page's 3D model; drawn at once on Back") as r:
            ctx, page = self.context(browser, "admin")
            held: list = []
            page.route(re.compile(r"/assets/vehicles/.*\.glb(\?|$)"), lambda route: held.append(route))  # never answered while this runs
            shown_js = """() => [...document.querySelectorAll('table.triage-table tbody tr')]
                .filter(tr => { const i = tr.querySelector('.cases-thumb img'); return i && i.complete && i.naturalWidth > 0; })
                .map(tr => tr.querySelector('a[href^="/reports/"]').getAttribute('href'))"""
            try:
                page.goto(f"{self.base}/reports/{case}", wait_until="load", timeout=60000)
                page.locator(".case-tab-bar .case-tab").first.wait_for(timeout=30000)
                page.wait_for_timeout(1500)  # hydrated; its model asked for (and held)
                pending = page.evaluate("""() => [...document.querySelectorAll('link[rel="preload"]')]
                    .filter(l => l.href.includes('.glb') && !performance.getEntriesByName(l.href).length).length""")
                r.need(pending >= 1 and held, f"a case page whose 3D model is still coming ({pending} preload held back)",
                       f"the model's preload: {pending} pending, {len(held)} request(s) held")
                t0 = time.time()
                page.locator('a[href="/reports"]').first.click()
                page.wait_for_url(re.compile(r"/reports$"), timeout=30000)
                try:
                    page.wait_for_function(f"() => ({shown_js})().length > 0", timeout=8000)
                    came = time.time() - t0
                except Exception:
                    came = None
                r.need(came is not None, f"in-app to Cases: photos in after {came or 0:.1f} s, with the model still held back",
                       "in-app to Cases: no photo within 8 s while the case page's model was still coming (held for its preload)")
                page.wait_for_timeout(1500)  # the rest of the photos in view
                before = page.evaluate(shown_js)
                if not r.need(before, f"{len(before)} photo(s) shown on the list", "no photo shown on the list to come Back to"):
                    return
                page.locator(f'table.triage-table tbody tr a[href="{before[0]}"]').first.click()
                page.wait_for_url(re.compile(r"/reports/[0-9a-f]+"), timeout=30000)
                page.locator(".case-tab-bar .case-tab").first.wait_for(timeout=30000)
                page.go_back()
                first = page.wait_for_function("""(hrefs) => { const rows = [...document.querySelectorAll('table.triage-table tbody tr')];
                    if (!rows.length) return false;
                    return hrefs.map(h => { const tr = rows.find(t => t.querySelector(`a[href="${h}"]`));
                                            return !!(tr && tr.querySelector('.cases-thumb img')); }); }""",
                                               arg=before, polling="raf", timeout=30000).json_value()
                r.need(before and all(first), f"Back from a case: the {len(before)} photo(s) already shown are there in the list's first frame",
                       f"Back from a case: first frame {first} for rows {before}")
            finally:
                for route in held:
                    try:
                        route.abort()
                    except Exception:
                        pass
                ctx.close()

    def error_screen_draws(self, browser) -> None:
        """SPEED2B-ERR (review of PR #167, L3): AppShell imports app/error.tsx
        so its code comes with the first scripts. A move to a case whose
        page scripts can't be fetched (a dropped link, or a newer release
        than the page) must still show that screen in the page's place,
        inside the app's frame, with Try again. Read-only."""
        with self.check("SPEED2B-ERR", "The error screen still draws in a page's place when its scripts can't be fetched") as r:
            ctx, page = self.context(browser, "admin")
            try:
                self.visit(page, "/reports")
                have = set(page.evaluate("() => performance.getEntriesByType('resource').map(e => e.name).filter(n => n.endsWith('.js'))"))
                blocked: list[str] = []

                def chunks(route):
                    if route.request.url in have:
                        return route.continue_()
                    blocked.append(route.request.url.rsplit("/", 1)[-1])
                    return route.abort("connectionfailed")

                page.route(re.compile(r"/_next/static/chunks/.*\.js(\?|$)"), chunks)
                page.locator('table.triage-table tbody tr a[href^="/reports/"]').first.click()
                screen = page.get_by_text("Something went wrong while loading this page")
                try:
                    screen.wait_for(timeout=30000)
                    drawn = True
                except Exception:
                    drawn = False
                r.need(blocked and drawn and page.get_by_role("button", name="Try again").count() > 0,
                       f"{len(blocked)} script(s) of the case page held back: the error screen is drawn, with Try again",
                       f"held back {blocked[:5]}; error screen drawn: {drawn}")
                r.need(page.locator('a[href="/reports"]').first.is_visible() and page.locator(".case-tab-bar").count() == 0,
                       "...in the page's place: the side menu is still there (the app's frame), no half-drawn case",
                       "the side menu is gone, or a case tab bar is drawn under the error")
            finally:
                ctx.close()

    def lazy_part_fails(self, browser) -> None:
        """SPEED2-LAZY (review of PR #163, M2): Annex A's code is held back,
        as on a dropped link or after a newer release. Opening the tab says
        so in its place; the case, its header and the unsaved Cover typing
        stay; once the code comes, Try again draws Annex A. Nothing saved."""
        case = self.case_id or self.seeded.get("Sedan")
        if not case:
            self.skip("SPEED2-LAZY", "A tab whose code can't be fetched", "no case was filed or seeded")
            return
        mark_text = "Annex A : Assessment / Adjustment on Spare Parts"
        with self.check("SPEED2-LAZY", "A tab whose code can't be fetched says so in its place; the case and its unsaved typing stay; Try again loads it") as r:
            ctx, page = self.context(browser, "admin")
            hold = {"on": True, "held": 0}

            def chunks(route):
                if not hold["on"]:
                    return route.continue_()
                res = route.fetch()
                if mark_text in res.text():
                    hold["held"] += 1
                    return route.abort("connectionfailed")
                return route.fulfill(response=res)

            page.route(re.compile(r"/_next/static/chunks/.*\.js(\?|$)"), chunks)
            try:
                self.visit(page, f"/reports/{case}")
                page.locator(".case-tab-bar .case-tab", has_text="Cover page").first.click()
                field_ = page.locator("label.cover-field", has_text=re.compile(r"^\s*Requested by")).locator("input").first
                field_.wait_for(timeout=30000)
                field_.click()
                page.keyboard.press("End")
                page.keyboard.type(" Leakvil")
                typed = field_.input_value()
                page.locator(".case-tab-bar .case-tab", has_text="Annex A").first.click()
                note = page.get_by_role("alert").filter(has_text="Couldn't load this part")
                note.wait_for(timeout=30000)
                r.need(hold["held"] > 0, f"Annex A's code held back ({hold['held']} request(s)); the tab says 'Couldn't load this part' in its place",
                       "Annex A's code was never asked for")
                page.locator(".case-tab-bar .case-tab", has_text="Cover page").first.click()
                r.need(page.locator("h1").count() > 0 and page.locator(".case-tab-bar .case-tab-dirty-dot").count() > 0
                       and field_.input_value() == typed and "Something went wrong" not in page.locator("body").inner_text(),
                       "the case stays: header, tab bar, the Cover tab's unsaved dot and the typed text (no error page)",
                       f"after the failure: field {field_.input_value()!r} (typed {typed!r}), dots {page.locator('.case-tab-dirty-dot').count()}")
                hold["on"] = False
                page.locator(".case-tab-bar .case-tab", has_text="Annex A").first.click()
                note.get_by_role("button", name="Try again").click()
                try:
                    page.get_by_text(mark_text).first.wait_for(timeout=30000)
                    back = True
                except Exception:
                    back = False
                r.need(back and field_.input_value() == typed, "Try again, with the code reachable: Annex A is drawn, the Cover typing still there",
                       "Try again did not bring Annex A")
            finally:
                ctx.close()  # nothing saved

    def delete_case(self, rid: str) -> None:
        """Deletes a made-up case through the api (as the seeding made it)."""
        from fastapi.testclient import TestClient

        import app.api.main as main
        from app.auth.core import SESSION_COOKIE, create_session
        from app.reports.db import SessionLocal
        from app.reports.models import User

        client = TestClient(main.app, base_url="http://localhost")
        db = SessionLocal()
        try:
            token = create_session(db, db.get(User, self.st.accounts["admin"].id))
            db.commit()
        finally:
            db.close()
        client.cookies.set(SESSION_COOKIE, token)
        client.delete(f"/reports/{rid}")

    def seed_cases(self, bodies: list[str], *, first: int = 1, remember: bool = True, edit=None) -> dict[str, str]:
        """Filed made-up cases, one per body type, through the app's own
        routes in this process (as scripts/seed_staging.py makes its cases)."""
        from fastapi.testclient import TestClient

        import app.api.main as main
        from app.auth.core import SESSION_COOKIE, create_session
        from app.reports.db import SessionLocal
        from app.reports.models import User
        from seed_staging import draft_data, placeholder_photo

        client = TestClient(main.app, base_url="http://localhost")
        db = SessionLocal()
        try:
            token = create_session(db, db.get(User, self.st.accounts["staff"].id))
            db.commit()
        finally:
            db.close()
        client.cookies.set(SESSION_COOKIE, token)
        out = {}
        for n, body in enumerate(bodies, first):
            rid = client.post("/intake").json()["id"]
            for i in range(1, 3):
                r = client.post(f"/intake/{rid}/photos", data={"position": str(i)},
                                files={"file": (f"smoke-{n}-{i}.jpg", placeholder_photo(i, 40 + n, damage=True), "image/jpeg")})
                r.raise_for_status()
            draft = draft_data(40 + n, f"{body} case", [("Rear Bumper", "Dent", "Moderate", "Replace")], "smoke")
            draft["description"] = f"Made-up smoke case: a {body} hit from behind in Leakville."
            draft["vehicle_info"].update({"plate_number": f"TST 25{n:02d}", "body_type": body})
            if edit:
                edit(draft)
            client.put(f"/intake/{rid}/data", json={"data": draft}).raise_for_status()
            client.post(f"/intake/{rid}/finalize", json={"data": draft}).raise_for_status()
            out[body] = rid
        if remember:
            self.seeded.update(out)
        return out

    def leave_guard(self, page, r) -> None:
        self.visit(page, f"/reports/{self.case_id}?tab=cover")
        field_ = page.get_by_label("Our Ref", exact=True)
        field_.click()
        page.keyboard.type(COVER["Our Ref"])
        page.wait_for_timeout(500)
        dialogs: list[tuple[str, str]] = []

        def dismiss(d):
            dialogs.append((d.type, d.message))
            d.dismiss()

        page.on("dialog", dismiss)
        try:
            page.get_by_role("link", name="Cases").first.click()
            page.wait_for_timeout(1200)
            r.need(bool(dialogs) and dialogs[-1][0] == "confirm" and "/reports/" + self.case_id in page.url
                   and field_.input_value() == COVER["Our Ref"],
                   f"in-app link: asked ({dialogs[-1][1][:60] if dialogs else ''}...), stayed, typing kept",
                   f"in-app link: dialogs {dialogs}, url {page.url}, value {field_.input_value()!r}")
            n = len(dialogs)
            page.go_back()
            page.wait_for_timeout(1200)
            r.need(len(dialogs) > n and "/reports/" + self.case_id in page.url and field_.input_value() == COVER["Our Ref"],
                   "browser Back: asked, stayed, typing kept",
                   f"Back: dialogs {dialogs[n:]}, url {page.url}, value {field_.input_value()!r}")
            n = len(dialogs)
            try:
                page.reload(timeout=4000)
            except Exception:
                pass  # the reload was refused by the dismissed prompt: expected
            page.wait_for_timeout(800)
            r.need(any(t == "beforeunload" for t, _ in dialogs[n:]) and field_.input_value() == COVER["Our Ref"],
                   "reload: the browser's leave prompt, typing kept",
                   f"reload: dialogs {dialogs[n:]}, value {field_.input_value()!r}")
        finally:
            page.remove_listener("dialog", dismiss)

    def finish_case(self, page, r) -> None:
        cid = self.case_id
        for label, value in COVER.items():
            page.get_by_label(label, exact=True).fill(value)
        page.get_by_role("button", name="Save all").click()
        page.get_by_role("button", name="Save all").wait_for(state="detached", timeout=30000)
        # The button can leave the page before the save request lands: read back for up to 15 s.
        for _ in range(30):
            data = page.request.get(f"{self.base}/api/reports/{cid}").json()["data"]
            cover = data.get("cover_page") or {}
            if data.get("report_id") == COVER["Our Ref"] and cover.get("requested_by") == COVER["Requested by"]:
                break
            page.wait_for_timeout(500)
        r.need(data.get("report_id") == COVER["Our Ref"] and cover.get("requested_by") == COVER["Requested by"],
               "cover page saved with Save all (Our Ref, Requested by read back from the API)",
               f"after Save all: Our Ref {data.get('report_id')!r}, requested_by {cover.get('requested_by')!r}")

        # Damage detection drawn before Annex A is priced (it stays mounted):
        # its parts table must follow the save below. It is memoised
        # (QA-G12-7), so a prop it no longer got would leave it stale.
        parts_cells = page.locator(".detected-parts-table")
        page.get_by_role("tab", name=re.compile("Damage detection")).click()
        parts_cells.first.wait_for(timeout=30000)
        before_prices = parts_cells.first.inner_text()
        page.get_by_role("tab", name=re.compile("Annex A")).click()
        prices = [("800", "20%"), ("300", "10%")]
        lines = 0
        while page.get_by_label(f"Line {lines + 1}: remarks").count():
            lines += 1
        for n in range(1, lines + 1):
            est, disc = prices[(n - 1) % len(prices)]
            page.get_by_label(f"Line {n}: remarks").select_option(label="Replace")
            page.get_by_label(f"Line {n}: workshop estimate (line total)").fill(est)
            page.get_by_label(f"Line {n}: discount").select_option(label=disc)
        if lines:
            page.get_by_role("button", name="Save Annex A").click()
            page.get_by_role("button", name=re.compile(r"Annex A: done")).wait_for(timeout=30000)
            total = page.locator("tr", has_text="Total for Spare Parts").inner_text()
            if self.remote:
                r.ok(f"Annex A: {lines} line(s) priced and saved; total row {total.split(':', 1)[-1].split()}")
            else:
                r.need(lines == 2 and "1,100.00" in total and "910.00" in total,
                       "Annex A priced and saved: 1,100.00 quoted, 910.00 adjusted",
                       f"Annex A: {lines} lines, total row {total!r}")
            page.get_by_role("tab", name=re.compile("Damage detection")).click()
            after_prices = parts_cells.first.inner_text()
            r.need("unpriced" in before_prices and "all priced" in after_prices and "unpriced" not in after_prices,
                   "Damage detection (open since before) follows the Annex A save: its parts went from 'unpriced' to 'all priced'",
                   f"Damage detection's parts table did not follow Annex A: before {before_prices[-200:]!r}, after {after_prices[-200:]!r}")
            page.get_by_role("tab", name=re.compile("Annex A")).click()
        else:
            r.need(self.remote, "Annex A has no line to price (the AI read no part)", "Annex A has no line to price")

        page.get_by_role("tab", name=re.compile("Annex B")).click()
        page.get_by_role("button", name="Add line").click()
        page.get_by_label("Labour line 1: job description").fill("Made-up repair and respray of the rear bumper")
        page.get_by_label("Labour line 1: workshop estimate").fill("450")
        page.get_by_label("Labour line 1: adjusted cost").fill("400")
        page.get_by_role("button", name="Save Annex B").click()
        page.get_by_role("button", name=re.compile(r"Annex B: done")).wait_for(timeout=30000)
        r.ok("Annex B line saved")

        page.get_by_role("tab", name=re.compile("Annex C")).click()
        page.get_by_label("Contract lump sum", exact=False).first.fill("1250")
        page.get_by_label("Working days", exact=False).first.fill("7")
        page.get_by_role("button", name="Save Annex C").click()
        page.get_by_role("button", name=re.compile(r"Annex C: done")).wait_for(timeout=30000)
        r.ok("Annex C lump sum and working days saved")

        canvas = page.locator("canvas").last
        canvas.scroll_into_view_if_needed()
        bb = canvas.bounding_box()
        page.mouse.move(bb["x"] + 30, bb["y"] + 100)
        page.mouse.down()
        for k in range(12):
            page.mouse.move(bb["x"] + 40 + k * 20, bb["y"] + 60 + (k % 3) * 30)
        page.mouse.up()
        for _ in range(2):  # the "sign off with N open" tick can appear after the first
            boxes = page.get_by_role("checkbox")
            for i in range(boxes.count()):
                boxes.nth(i).check()
            page.wait_for_timeout(300)
        t0 = time.time()
        page.get_by_role("button", name="Sign off", exact=True).click()
        page.get_by_role("button", name="Reopen").first.wait_for(timeout=180000)
        secs = time.time() - t0
        status = page.request.get(f"{self.base}/api/reports/{cid}").json()["status"]
        body = page.locator("main").inner_text()
        r.need(status == "Signed Off" and "NOT SIGNED OFF" not in body,
               f"signed off ({secs:.1f}s, signature drawn); the page reloads as signed off",
               f"after sign-off: API status {status!r}, page still says NOT SIGNED OFF: {'NOT SIGNED OFF' in body}")
        r.need(not page.watch.since(0), "0 console errors on the case page", f"console: {page.watch.since(0)}")

    def downloads(self, page, r) -> None:
        import openpyxl

        # Signing off reloads the page on its first tab; the buttons are on Annex C's.
        self.visit(page, f"/reports/{self.case_id}?tab=annexC")
        for name in ("PDF", "Excel"):
            t0 = time.time()
            with page.expect_download(timeout=180000) as dl:
                page.get_by_role("button", name=name, exact=True).first.click()
            d = dl.value
            path = self.st.tmp / f"download-{name.lower()}{Path(d.suggested_filename).suffix}"
            d.save_as(path)
            data = path.read_bytes()
            secs = time.time() - t0
            if name == "PDF":
                r.need(data.startswith(b"%PDF-") and len(data) > 10000,
                       f"PDF: a real PDF, {len(data) // 1024} KB, {secs:.1f}s", f"PDF: {len(data)} bytes, starts {data[:8]!r}")
            else:
                wb = openpyxl.load_workbook(path, data_only=True)
                sheets = wb.sheetnames
                cells = [str(c) for ws in wb for row in ws.iter_rows(values_only=True) for c in row if c is not None]
                r.need(sheets == ["Cover Page", "Annex A", "Annex B", "Annex C"],
                       f"Excel: opens, sheets {sheets}, {secs:.1f}s", f"Excel sheets {sheets}")
                r.need(any(PLATE in c for c in cells), "Excel holds the plate", "Excel lacks the plate")
                if not self.remote:
                    r.need(any(c in ("910", "910.0") for c in cells), "Excel holds the Annex A adjusted total 910",
                           f"Excel lacks the 910 total (numbers in it: {[c for c in cells if c[:1].isdigit()][:12]})")
            r.need(PLATE in d.suggested_filename,
                   f"{name} file named after the case ({d.suggested_filename})", f"{name} file name {d.suggested_filename!r}")

    def seed_inbox(self) -> str | None:
        """One made-up public report in the Inbox (the bot's own save path)."""
        try:
            from datetime import datetime, timezone

            from app.intake import public
            from seed_staging import placeholder_photo

            src = self.st.tmp / "public-photo.jpg"
            src.write_bytes(placeholder_photo(1, 31, damage=True))
            form = public.Form(telegram_user_id="770000777", name="Leakville Tester", role="owner",
                               phone="+6580001234", statement="Made-up public report for the browser smoke.",
                               consent_at=datetime.now(timezone.utc), plate="TST 3101",
                               when_where="Leakville test road", photo_count_sent=1)
            rid, _ref = public.save_submission(form, [str(src)])
            return rid
        except Exception as exc:
            print(f"(could not seed a public report: {type(exc).__name__}: {exc})")
            return None

    def all_pages(self, browser) -> None:
        inbox_id = None if self.remote else self.seed_inbox()
        with self.check("QA-G1-1", "Every page opens with 0 console errors (as an admin; signed-out pages too)") as r:
            ctx, page = self.context(browser, None)
            try:
                for path in ("/login", "/signup", "/privacy", "/invite"):
                    v = self.visit(page, path)
                    r.need(not v["problems"], f"{path} ({v['seconds']}s)", f"{path}: {v['problems']}")
            finally:
                ctx.close()
            ctx, page = self.context(browser, "admin")
            try:
                paths = ["/", "/reports", "/reports/new", "/analytics", "/knowledge", "/inbox", "/account"]
                if self.case_id:
                    paths += [f"/reports/{self.case_id}" + t for t in
                              ("", "?tab=cover", "?tab=annexA", "?tab=annexB", "?tab=annexC")]
                    paths.append(f"/reports/{self.case_id}/edit")
                if self.remote:
                    v = self.visit(page, "/inbox")
                    link = page.locator("a[href^='/inbox/']").first
                    href = link.get_attribute("href") if link.count() else None
                    inbox_id = href.rstrip("/").split("/")[-1] if href else None
                    if not inbox_id:
                        r.info("/inbox/<report> not opened: the Inbox is empty")
                if inbox_id:
                    paths.append(f"/inbox/{inbox_id}")
                elif not self.remote:
                    r.info("BLOCKED: /inbox/<id> not opened (no public report could be seeded)")
                for path in paths:
                    v = self.visit(page, path)
                    shown = path.replace(self.case_id or "#", "<case>").replace(inbox_id or "#", "<report>")
                    r.need(not v["problems"], f"{shown} ({v['seconds']}s)", f"{shown}: {v['problems']}")
                    if v["problems"]:
                        self.shot(page, "page-" + re.sub(r"\W+", "_", shown))
            finally:
                ctx.close()

    def settings_pages(self, browser) -> None:
        with self.check("QA-G8-1", "Every Settings page opens as an admin (no lock card, 0 console errors)") as r:
            ctx, page = self.context(browser, "admin")
            try:
                for path in SETTINGS_PAGES:
                    v = self.visit(page, path)
                    locked = "Only admins can open this part of Settings" in v["body"]
                    r.need(not v["problems"] and not locked, f"{path} ({v['seconds']}s)",
                           f"{path}: {v['problems']}{' lock card shown' if locked else ''}")
                t0 = time.time()
                res = page.request.get(self.base + "/api/system/info")
                r.need(res.status == 200, f"System info answers in {time.time() - t0:.2f}s",
                       f"System info: HTTP {res.status}")
            finally:
                ctx.close()
        with self.check("QA-G8-2", "As a plain user: admin Settings pages show the lock card; admin API routes 403") as r:
            ctx, page = self.context(browser, "user")
            try:
                for path in SETTINGS_PAGES:
                    v = self.visit(page, path)
                    locked = "Only admins can open this part of Settings" in v["body"]
                    should_lock = path in ADMIN_PAGES
                    r.need(not v["problems"] and locked == should_lock,
                           f"{path}: {'lock card' if locked else 'opens'} ({v['seconds']}s)",
                           f"{path}: lock card {locked} (expected {should_lock}), problems {v['problems']}")
                for path in ADMIN_API:
                    res = page.request.get(self.base + "/api" + path)
                    r.need(res.status == 403, f"GET /api{path} -> 403", f"GET /api{path} -> {res.status} (expected 403)")
                res = page.request.put(self.base + "/api/signup-settings", headers={"Origin": self.base},
                                       data={"open": True})
                r.need(res.status == 403, "PUT /api/signup-settings -> 403", f"PUT /api/signup-settings -> {res.status}")
            finally:
                ctx.close()

    def hourly_limit(self, browser) -> None:
        """S-M2 (app/api/intake.py upload_intake_photo: 60 photos an hour for
        an account without staff access) and the wizard's side (review M2,
        L4 of PR #148: lib/hourlyHold.ts): after the first refusal nothing
        more is sent, the rest wait, readably on a phone; "Remove these 18"
        lets the person carry on with the photos already in (review R2-M1).
        Local only: on staging it would use up staging-user's photo hour."""
        rid = "QA-G13-9"
        what = ("Hourly photo limit, plain account at phone width: 78 photos -> 60 in, at most 3 refused, 18 wait; "
                "Remove these 18 -> carry on")
        if self.remote:
            self.skip(rid, what, "local only: on staging it would use up staging-user's photo hour")
            return
        from PIL import Image
        from seed_staging import placeholder_photo

        photos = []
        for i in range(1, 79):
            small = io.BytesIO()
            Image.open(io.BytesIO(placeholder_photo(i, 31, damage=i % 2 == 0))).resize((400, 300)).save(small, "JPEG")
            f = self.st.tmp / f"smoke-hourly-{i:02d}.jpg"
            f.write_bytes(small.getvalue())
            photos.append(str(f))
        ctx, page = self.context(browser, "user")
        answers: list[int] = []

        def note(res):
            if res.request.method == "POST" and re.search(r"/intake/[^/?]+/photos$", res.url):
                answers.append(res.status)

        page.on("response", note)
        try:
            with self.check(rid, what) as r:
                page.set_viewport_size({"width": 390, "height": 844})
                v = self.visit(page, "/reports/new")
                r.need(not v["problems"], "/reports/new opened cleanly at 390 px", f"/reports/new: {v['problems']}")
                page.locator("input[type=file]").first.set_input_files(photos)
                chip = page.locator(".intake-chip", has_text="Hourly limit: try again later")
                chip.wait_for(timeout=180000)
                # The photos already on their way when the first refusal came are answered too.
                seen = -1
                for _ in range(20):
                    if len(answers) == seen:
                        break
                    seen = len(answers)
                    page.wait_for_timeout(1000)
                kept, refused = answers.count(200), answers.count(429)
                r.need(kept == 60 and 1 <= refused <= 3 and len(answers) == kept + refused,
                       f"{kept} kept, {refused} refused: {len(answers)} of 78 sent",
                       f"answers: {kept} x 200, {refused} x 429, {len(answers)} in all")
                text = chip.inner_text()
                r.need(text.startswith("18 waiting"), f"chip: {text!r}", f"chip says {text!r}")
                chip.scroll_into_view_if_needed()
                box = chip.bounding_box()
                r.need(chip.is_visible() and box is not None and box["x"] >= 0 and box["x"] + box["width"] <= 391,
                       "the words are on screen within the phone's width", f"chip box {box}")
                r.need(page.locator(".intake-tile", has_text="Hourly limit").count() == 18,
                       "18 tiles say \"Hourly limit\"", "the held tiles don't say Hourly limit")
                save_exit = page.get_by_role("button", name=re.compile(r"Save & exit"))
                r.need(save_exit.count() == 0 or save_exit.first.is_disabled(),
                       "Save & exit stays off while photos wait", "Save & exit is on with photos waiting")
                before = len(answers)
                chip.get_by_role("button", name="Retry").click()
                for _ in range(20):
                    page.wait_for_timeout(500)
                    if len(answers) > before:
                        break
                page.wait_for_timeout(2000)
                r.need(len(answers) == before + 1 and answers[-1] == 429 and chip.inner_text().startswith("18 waiting"),
                       "Retry within the hour: one photo sent, refused, all 18 wait again",
                       f"after Retry: {len(answers) - before} sent ({answers[before:]}), chip {chip.inner_text()!r}")
                sent = len(answers)
                chip.get_by_role("button", name=re.compile(r"^Remove these 18")).click()
                page.wait_for_timeout(1000)
                r.need(chip.count() == 0 and page.locator(".intake-tile.pending").count() == 0,
                       "Remove these 18: the waiting photos and the chip are gone",
                       f"after Remove: chip {chip.count()}, waiting tiles {page.locator('.intake-tile.pending').count()}")
                done = page.locator(".intake-tile:not(.pending)").count()
                r.need(done == 60 and len(answers) == sent and save_exit.count() > 0 and save_exit.first.is_enabled(),
                       "...the 60 in are kept, nothing more sent, and Save & exit is on: the person can carry on",
                       f"after Remove: {done} photos shown, {len(answers) - sent} more sent, "
                       f"Save & exit {'on' if save_exit.count() and save_exit.first.is_enabled() else 'off'}")
        finally:
            ctx.close()

    def clean_run(self) -> None:
        if self.remote:
            self.skip("QA-G1-5", "Clean run (logs, AI calls)",
                      "on staging the lead reads the logs and the AI usage page (results/Q2.md, staging slot request)")
            return
        with self.check("QA-G1-5", "Clean run: no ERROR in the api or next logs; every AI call answered by the fake") as r:
            app_errors = self.st.logs.errors()
            r.need(not app_errors, "api log: 0 ERROR lines", f"api log ERROR lines: {app_errors[:5]}")
            next_errors = self.st.next_errors()
            r.need(not next_errors, "next start log: 0 error lines", f"next start log: {next_errors[:5]}")
            calls = self.st.fake_calls()
            r.need(calls.get("photo sort", 0) >= 1 and calls.get("draft", 0) >= 1,
                   f"fake AI answered {sum(calls.values())} calls {calls}; 0 real", f"fake AI calls: {calls}")
            warnings = [w for w in self.st.logs.warnings() if w.startswith("WARNING app")]
            r.info(f"info: {len(warnings)} WARNING lines from the app in the api log {warnings[:3]}")

    def own_site_only(self) -> None:
        """QA-G12-12 / QA-G1-8: every page visited above asked only this site
        for its files. Each request to another site was blocked and noted
        (context()); the web fonts used to come from Google Fonts, which sent
        each visitor's address to Google and held up every first paint."""
        with self.check("QA-G12-12", "No request to another site on any page (web fonts self-hosted)") as r:
            r.need(not self.external, "the browser asked no other site for anything (fonts from this site)",
                   f"requests to other sites (blocked here): {sorted(self.external)}")


class Remote:
    """A staging stack that is already running (--target URL): signed in as
    its three seeded accounts (scripts/seed_staging.py). Usernames from
    CARLINK_SMOKE_{ADMIN,STAFF,USER}_USER (default staging-admin, -staff,
    -user), passwords from CARLINK_SMOKE_{ADMIN,STAFF,USER}_PASSWORD -- set
    in the shell from the password manager, never on the command line, never
    printed. Refuses production's address and any host without "staging"."""

    def __init__(self, url: str):
        host = (urlsplit(url).hostname or "").lower()
        if host == PROD_HOST or "staging" not in host:
            sys.exit(f"browser smoke: refused -- {host!r} is not a staging address (production is never a target).")
        self.base_url = url.rstrip("/")
        self.tmp = Path(tempfile.mkdtemp(prefix="carlink-browser-smoke-"))
        sys.path.insert(0, str(BOT_SERVICE / "scripts"))  # seed_staging.placeholder_photo: the synthetic photos
        self.accounts: dict[str, Account] = {}
        missing = []
        for role in ("admin", "staff", "user"):
            username = os.environ.get(f"CARLINK_SMOKE_{role.upper()}_USER", f"staging-{role}")
            password = os.environ.get(f"CARLINK_SMOKE_{role.upper()}_PASSWORD", "")
            if not password:
                missing.append(f"CARLINK_SMOKE_{role.upper()}_PASSWORD")
            self.accounts[role] = Account(username, "", "", (False, False, False), password=password)
        if missing:
            sys.exit(f"browser smoke: set {', '.join(missing)} in the environment first (never on the command line).")

    def __enter__(self) -> "Remote":
        return self

    def __exit__(self, *exc) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class Watch:
    """Console errors, page errors and 5xx answers on one page, as they come."""

    def __init__(self, page, base: str):
        self.base = base
        self.items: list[str] = []
        page.on("console", self._console)
        page.on("pageerror", lambda e: self.items.append(f"page error: {str(e)[:200]}"))
        page.on("response", self._response)

    def _console(self, msg):
        if msg.type != "error":
            return
        where = (msg.location or {}).get("url", "")
        # A request to another site that this run blocked (Google Fonts):
        # listed in QA-G1-5, not an error of the page itself.
        if "net::ERR_FAILED" in msg.text and where and not where.startswith(self.base):
            return
        self.items.append(f"console error: {msg.text[:200]}")

    def _response(self, response):
        if response.status >= 500 and response.url.startswith(self.base):
            self.items.append(f"HTTP {response.status} {response.request.method} {response.url[len(self.base):][:80]}")

    def mark(self) -> int:
        return len(self.items)

    def since(self, mark: int) -> list[str]:
        return self.items[mark:]


class _Check:
    """with run.check(id, what) as r: r.need(cond, pass words, fail words) ...
    Any FAIL, or an exception, fails the check; the evidence keeps both."""

    def __init__(self, run: Run, result: Result):
        self.run, self.result = run, result
        self.failed = False

    def __enter__(self):
        self.t0 = time.time()
        return self

    def ok(self, words: str) -> None:
        self.result.evidence.append(words)

    info = ok

    def need(self, cond, pass_words: str, fail_words: str) -> bool:
        if cond:
            self.result.evidence.append(pass_words)
        else:
            self.failed = True
            self.result.evidence.append("FAIL: " + fail_words)
        return bool(cond)

    def __exit__(self, exc_type, exc, tb):
        self.result.seconds = round(time.time() - self.t0, 1)
        if exc is not None:
            self.failed = True
            last = traceback.format_exception_only(exc_type, exc)[-1].strip()
            self.result.evidence.append(f"FAIL: stopped by {last[:300]}")
        self.result.status = "FAIL" if self.failed else "PASS"
        return True  # the next check still runs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--build", action="store_true", help="next build first (production's build args)")
    ap.add_argument("--dashboard", type=Path, default=DASHBOARD)
    ap.add_argument("--api-port", type=int, default=28080)
    ap.add_argument("--port", type=int, default=23000, help="the browser's address (the nginx stand-in)")
    ap.add_argument("--next-port", type=int, default=23001)
    ap.add_argument("--json", type=Path, help="write the results here")
    ap.add_argument("--shots", type=Path, help="screenshots of failing pages here (synthetic data only)")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the throwaway folder (database, logs)")
    ap.add_argument("--target", help="a running STAGING stack's address instead of the local one (see Remote)")
    ap.add_argument("--as-remote", action="store_true", help=argparse.SUPPRESS)  # the --target path, on the local stack
    args = ap.parse_args(argv)

    if args.build and not args.target:
        build_dashboard(args.dashboard)
    t0 = time.time()
    if args.target:
        st_cm = Remote(args.target)
    else:
        st_cm = Stack(api_port=args.api_port, front_port=args.port, next_port=args.next_port,
                      dashboard=args.dashboard, keep=args.keep)
    remote = bool(args.target) or args.as_remote
    with st_cm as st:
        from playwright.sync_api import sync_playwright

        if args.as_remote:
            close_signups()  # as staging keeps them
        run = Run(st, args.shots, remote=remote)
        with sync_playwright() as p:
            # Software WebGL (SwiftShader) for the 3D map in a headless browser.
            browser = p.chromium.launch(headless=not args.headed,
                                        args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader"])
            try:
                run.signup_open(browser)
                run.case_flow(browser)
                run.three_d_cases(browser)
                run.all_pages(browser)
                run.case_actions(browser)
                run.typing_renders(browser)
                run.list_after_full_load(browser)
                run.list_photos_wait(browser)
                run.list_photos_after_moves(browser)
                run.error_screen_draws(browser)
                run.lazy_part_fails(browser)
                run.settings_pages(browser)
                run.hourly_limit(browser)
                run.signup_closed(browser)
                run.own_site_only()
            finally:
                browser.close()
        run.clean_run()

    failed = [r for r in run.results if r.status == "FAIL"]
    passed = [r for r in run.results if r.status == "PASS"]
    where = run.base if remote and args.target else "the local stack"
    print(f"\nBrowser smoke on {where}: {len(passed)} passed, {len(failed)} failed, "
          f"{len(run.results) - len(passed) - len(failed)} skipped ({time.time() - t0:.0f}s)\n")
    for r in run.results:
        print(f"{r.status:5} {r.id:9} {r.what} ({r.seconds}s)")
        for e in r.evidence:
            print(f"        {e}")
    if args.json:
        args.json.write_text(json.dumps([r.__dict__ for r in run.results], indent=2), encoding="utf-8")
    return 1 if failed else 0


def close_signups() -> None:
    from app.api.signup import SIGNUPS_OPEN_KEY
    from app.reports.db import SessionLocal
    from app.reports.models import AppSetting

    db = SessionLocal()
    try:
        row = db.get(AppSetting, SIGNUPS_OPEN_KEY)
        if row:
            row.value = "false"
        else:
            db.add(AppSetting(key=SIGNUPS_OPEN_KEY, value="false"))
        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
