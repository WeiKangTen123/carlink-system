#!/usr/bin/env node
/**
 * New Intake and the hourly photo budget (system check S-M2): the API now
 * answers an upload past an unvetted account's 60 photos an hour with 429
 * rate_limited and its own words (apps/bot-service/app/api/intake.py
 * upload_intake_photo; scripts/test_intake_photo_budget.py there). The
 * wizard's side (lib/intake.ts):
 *
 *   - a 429 rate_limited is not sent again by itself (it won't clear in
 *     seconds), but stays retryable by hand ("Retry" later), and its tile
 *     says "Hourly limit", not "Server busy";
 *   - a 429 without that code (nginx's own) and the other busy answers are
 *     still sent again as before;
 *   - the API's words are what the tile's tooltip shows (lib/api.ts
 *     DETAIL_FIRST_CODES has rate_limited).
 *
 *   node apps/dashboard/scripts/check-intake-photo-budget.mjs
 *
 * lib/intake.ts is imported with lib/api.ts replaced by a stub (the real one
 * reaches next/navigation, which Node can't load); made-up values only.
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

const API_STUB = `data:text/javascript,${encodeURIComponent(`
export const AI_OFF_CODES = ["ai_key_missing", "ai_quota_used", "ai_key_unreadable", "ai_account_off", "ai_key_invalid"];
export const API_BASE_URL = "/api";
export async function apiFetch() { throw new Error("no network in this check"); }
export function refusalMessage(_code, detail) { return typeof detail === "string" ? detail : null; }
// PR #147's lib/intake.ts imports it too (review M1 of PR #148).
export async function noteSignedOut() {}
`)}`;

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === "./api" && context.parentURL?.endsWith("/lib/intake.ts")) {
      return { url: API_STUB, shortCircuit: true };
    }
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const I = await import("../lib/intake.ts");

const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "");

let failed = 0;
function check(name, fn) {
  try {
    const said = fn();
    console.log(`ok   ${name}${typeof said === "string" ? `\n     ${said}` : ""}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${err.message}`);
  }
}

// The API's words for it (app/api/limits.PHOTO_LIMIT), as the wizard gets them.
const WORDS = "You've added a lot of photos in the last hour. Wait a while and try again.";
const hourly = new I.IntakeRequestError(WORDS, 429, { code: "rate_limited" });

check("429 rate_limited: not sent again by itself", () => {
  assert.equal(I.isTransientFailure(hourly), false);
});
check("...but not refused for good: Retry stays on its tile", () => {
  assert.equal(I.isPermanentFailure(hourly), false);
});
check("...and its tile says \"Hourly limit\", the API's words in the tooltip", () => {
  assert.equal(I.uploadFailureReason(hourly), "Hourly limit");
  assert.equal(hourly.message, WORDS);
});

check("a 429 without that code (nginx's own) is still sent again, \"Server busy\"", () => {
  const nginx = new I.IntakeRequestError("Too many requests at once -- the server asked to slow down (429)", 429);
  assert.equal(I.isTransientFailure(nginx), true);
  assert.equal(I.uploadFailureReason(nginx), "Server busy");
});
check("no answer, 503 and 504 are still sent again; 409 and 413 still never", () => {
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", null)), true);
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", 503)), true);
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", 504)), true);
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", 409)), false);
  assert.equal(I.isPermanentFailure(new I.IntakeRequestError("x", 413)), true);
  assert.equal(I.isPermanentFailure(new I.IntakeRequestError("x", 507, { code: "disk_full" })), true);
});

check("the API's own words win for rate_limited (lib/api.ts DETAIL_FIRST_CODES)", () => {
  const api = code("../lib/api.ts");
  const set = api.match(/const DETAIL_FIRST_CODES = new Set\(\[([\s\S]*?)\]\);/);
  assert.ok(set, "DETAIL_FIRST_CODES not found");
  assert.match(set[1], /"rate_limited"/);
});
check("the wizard retries only what isTransientFailure allows, and marks Retry by isPermanentFailure", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  assert.match(wizard, /if \(isTransientFailure\(e\) && next\.attempts < UPLOAD_RETRY_DELAYS_MS\.length\)/);
  assert.match(wizard, /status: "failed", error, reason, permanent: isPermanentFailure\(e\)/);
});

// ---- Review round 1 of PR #148: M2 (after one "Hourly limit", nothing more is sent) ----------

const H = await import("../lib/hourlyHold.ts");
const P = await import("../lib/uploadPacing.ts");

check("hourlyHold: waiting photos are held (queued, retrying, paused for a slow link); others left alone", () => {
  const items = ["queued", "retrying", "paused", "uploading", "done", "failed", "duplicate", "rejected"].map((status, i) => ({
    key: `k${i}`, status, attempts: 1,
  }));
  const held = H.holdForHour(items);
  assert.deepEqual(held.map((u) => u.status), ["paused", "paused", "paused", "uploading", "done", "failed", "duplicate", "rejected"]);
  assert.deepEqual(held.map((u) => Boolean(u.hourly)), [true, true, true, false, false, false, false, false]);
  assert.equal(held[0].reason, H.HOURLY_REASON);
  assert.equal(held.filter(H.isHeldForHour).length, 3);
  // Held photos are not uploaded yet: the leave warning stays on, Save & exit off.
  assert.ok(held.filter(H.isHeldForHour).every((u) => P.isUnsent(u.status)));
});
check("hourlyHold: Retry sends one first (the tile pressed, else the first), the rest once it is in", () => {
  const items = H.holdForHour([{ key: "a", status: "queued", attempts: 0 }, { key: "b", status: "queued", attempts: 2 }, { key: "c", status: "done", attempts: 0 }]);
  const one = H.releaseOne(items);
  assert.equal(one.first, "a");
  assert.deepEqual(one.items.map((u) => u.status), ["queued", "paused", "done"]);
  assert.equal(one.items[0].hourly, false);
  assert.equal(H.releaseOne(items, "b").first, "b");
  assert.equal(H.releaseOne([{ key: "x", status: "done", attempts: 0 }]).first, null);
  const all = H.releaseAll(one.items);
  assert.deepEqual(all.map((u) => u.status), ["queued", "queued", "done"]);
  assert.deepEqual(all.map((u) => u.attempts), [0, 0, 0]);
  assert.equal(all.filter(H.isHeldForHour).length, 0);
});

const refusal = () => new I.IntakeRequestError(WORDS, 429, { code: "rate_limited" });

/** The wizard's upload queue (components/intake/IntakeWizard.tsx: pump's
 * hold gate, the answer's then/catch, holdHourly, releaseHourly,
 * hourlyFirstAnswered, resumePaused's list), driven by the real helpers and
 * error mapping (lib/hourlyHold.ts, isHourlyLimit, isTransientFailure,
 * isPermanentFailure, uploadFailureReason). A fast link: 3 at once, answered
 * in the order sent. The server keeps a photo while its hour has room and
 * refuses the rest with the API's 429 rate_limited. hold false: the rule
 * before review M2 (the refusal fails that photo; the queue goes on). The
 * static check after it ties each step to the wizard's source. */
function queue(n, { room, hold = true }) {
  const st = { items: [], flight: [], room, sent: 0, refused: 0, holdOn: false, first: null, timer: false };
  const patch = (key, p) => (st.items = st.items.map((u) => (u.key === key ? { ...u, ...p } : u)));
  function pump() {
    for (;;) {
      if (hold && st.holdOn) {
        if (st.items.some((u) => u.status === "queued")) st.items = H.holdForHour(st.items);
        break;
      }
      const next = st.items.find((u) => u.status === "queued");
      if (!next || st.flight.length >= 3) break;
      patch(next.key, { status: "uploading" });
      st.flight.push(next.key);
      st.sent += 1;
    }
  }
  function holdHourly() {
    st.holdOn = true;
    st.first = null;
    st.items = H.holdForHour(st.items);
    st.timer = true;
  }
  function releaseHourly(key) {
    st.timer = false;
    st.holdOn = false;
    const { items, first } = H.releaseOne(st.items, key);
    st.items = items;
    st.first = first;
    pump();
  }
  function firstAnswered(key) {
    if (st.first !== key) return;
    st.first = null;
    st.items = H.releaseAll(st.items);
  }
  function settle() {
    while (st.flight.length) {
      const key = st.flight.shift();
      if (st.room > 0) {
        st.room -= 1;
        patch(key, { status: "done" });
        firstAnswered(key);
      } else {
        const e = refusal();
        st.refused += 1;
        const error = e.message;
        const reason = I.uploadFailureReason(e);
        if (hold && I.isHourlyLimit(e)) {
          patch(key, { status: "paused", hourly: true, error, reason });
          holdHourly();
        } else if (I.isTransientFailure(e)) {
          throw new Error("a 429 rate_limited must not be sent again by itself");
        } else {
          patch(key, { status: "failed", error, reason, permanent: I.isPermanentFailure(e) });
          firstAnswered(key);
        }
      }
      pump();
    }
  }
  /** #147's wakes and timed try (online, a new connection, the tab shown,
   * 5 minutes): resumePaused("probe") takes the first of these only. */
  function wake() {
    const paused = st.items.filter((u) => u.status === "paused" && !u.hourly);
    if (paused.length) patch(paused[0].key, { status: "queued" });
    pump();
    settle();
  }
  function add(count) {
    const from = st.items.length;
    for (let i = 0; i < count; i++) st.items.push({ key: `p${from + i + 1}`, status: "queued", attempts: 0 });
    pump();
    settle();
  }
  add(n);
  return { st, wake, add, releaseHourly, settle, count: (s) => st.items.filter((u) => u.status === s).length };
}

check("before (no hold): 78 photos, the server full from #61 -> all 18 left are sent in full and refused", () => {
  const q = queue(78, { room: 60, hold: false });
  assert.equal(q.st.sent, 78);
  assert.equal(q.st.refused, 18);
  return `sent ${q.st.sent}, refused ${q.st.refused}`;
});
check("now: 78 photos, the server full from #61 -> at most 3 refused (those already on their way), all 18 held", () => {
  const q = queue(78, { room: 60 });
  assert.equal(q.count("done"), 60);
  assert.ok(q.st.refused <= 3, `refused ${q.st.refused}`);
  assert.equal(q.st.sent, 60 + q.st.refused);
  const held = q.st.items.filter(H.isHeldForHour);
  assert.equal(held.length, 18);
  assert.ok(held.every((u) => P.isUnsent(u.status) && u.reason === "Hourly limit"), "held: unsent, \"Hourly limit\"");
  assert.equal(P.uploadTotals(q.st.items).finished, 60);
  assert.ok(q.st.timer, "the hour's own release is set");
  return `sent ${q.st.sent} (60 kept, ${q.st.refused} refused), 18 held`;
});
check("held photos are never sent by #147's wakes or timed try, nor when photos are added (those wait too)", () => {
  const q = queue(78, { room: 60 });
  const sent = q.st.sent;
  for (let i = 0; i < 5; i++) q.wake();
  q.add(4);
  assert.equal(q.st.sent, sent);
  assert.equal(q.st.items.filter(H.isHeldForHour).length, 22);
});
check("Retry within the hour: one photo goes, is refused, and all are held again (not 18 more)", () => {
  const q = queue(78, { room: 60 });
  const { sent, refused } = q.st;
  q.releaseHourly();
  q.settle();
  assert.equal(q.st.sent, sent + 1);
  assert.equal(q.st.refused, refused + 1);
  assert.equal(q.st.items.filter(H.isHeldForHour).length, 18);
  assert.ok(q.st.holdOn && q.st.timer);
});
check("after the hour (or Retry once there is room): one goes first, then the rest -- all 78 in", () => {
  const q = queue(78, { room: 60 });
  q.st.room = 100;
  q.releaseHourly();
  q.settle();
  assert.equal(q.count("done"), 78);
  assert.equal(q.st.items.filter(H.isHeldForHour).length, 0);
  assert.ok(!q.st.holdOn);
});

check("the wizard is wired as that queue: the gate, the catch, the release paths (review M2)", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  // pump: while the hold is on, photos added are held and nothing starts.
  assert.match(wizard, /for \(;;\) \{\s*if \(hourlyHoldRef\.current\) \{\s*if \(uploadsRef\.current\.some\(\(u\) => u\.status === "queued"\)\) \{\s*uploadsRef\.current = holdForHour\(uploadsRef\.current\);\s*syncUploads\(\);\s*\}\s*break;\s*\}/);
  // The answer: refused for the hour -> held, hold everything; before the slow-link rule.
  assert.match(wizard, /if \(isHourlyLimit\(e\)\) \{\s*if \(probeKeyRef\.current === next\.key\) probeKeyRef\.current = null;\s*patchUpload\(next\.key, \{ status: "paused", hourly: true, error, reason \}\);\s*holdHourly\(\);\s*\} else if \(isTooSlow\(e\)\) \{/);
  assert.match(wizard, /function holdHourly\(\) \{\s*if \(unmountedRef\.current\) return;\s*hourlyHoldRef\.current = true;\s*hourlyFirstRef\.current = null;\s*uploadsRef\.current = holdForHour\(uploadsRef\.current\);/);
  assert.match(wizard, /hourlyTimerRef\.current = setTimeout\(\(\) => \{\s*hourlyTimerRef\.current = null;\s*releaseHourly\(\);\s*\}, HOURLY_HOLD_MS\);/);
  assert.match(wizard, /function releaseHourly\(key\?: string\) \{\s*if \(unmountedRef\.current\) return;[\s\S]*?hourlyHoldRef\.current = false;\s*const \{ items, first \} = releaseOne\(uploadsRef\.current, key\);/);
  assert.match(wizard, /function hourlyFirstAnswered\(key: string\) \{\s*if \(hourlyFirstRef\.current !== key\) return;\s*hourlyFirstRef\.current = null;\s*uploadsRef\.current = releaseAll\(uploadsRef\.current\);/);
  // The first photo answered: in, paused for a slow link, or failed -> the rest go.
  assert.equal((wizard.match(/hourlyFirstAnswered\(next\.key\);/g) || []).length, 3);
  // #147's wakes, timed try, Resume and new photos never take held photos.
  assert.match(wizard, /const paused = uploadsRef\.current\.filter\(\(u\) => u\.status === "paused" && !u\.hourly\);/);
  const wakeEffect = wizard.slice(wizard.indexOf("const wake = () => {"), wizard.indexOf("async function ensureDraft("));
  assert.ok(wakeEffect.length > 100, "the wake effect not found");
  assert.doesNotMatch(wakeEffect, /releaseHourly\(|releaseAll\(|hourlyHoldRef\.current = false/);
  // Only Retry (a tile, Retry all, the chip's Retry) and the hour release them.
  assert.equal((wizard.match(/releaseHourly\(/g) || []).length, 5,
    "the function, the hour's timer, retryUploads, the chip, and removing the photo that was to go first");
  assert.match(wizard, /if \(wasHourlyFirst\) \{\s*hourlyFirstRef\.current = null;\s*if \(uploadsRef\.current\.some\(isHeldForHour\)\) releaseHourly\(\);\s*\}/);
  assert.match(wizard, /\.filter\(\(u\) => \(\(u\.status === "failed" && !u\.permanent\) \|\| u\.status === "paused"\) && !u\.hourly && \(key === undefined \|\| u\.key === key\)\)/);
  assert.match(wizard, /if \(hourly\) releaseHourly\(key\);\s*if \(!retried\.size\) return;/);
  assert.match(wizard, /onRetryHourly=\{\(\) => releaseHourly\(\)\}/);
  // Leaving the page clears the hour's timer.
  assert.match(wizard, /const hourly = hourlyTimerRef;\s*return \(\) => \{\s*if \(hourly\.current\) clearTimeout\(hourly\.current\);/);
});

// ---- L4: the words readable on a phone, not only in a tooltip ----------------------------------

check("L4: the chip says \"N waiting · Hourly limit: try again later · Retry\" in its text, and the footer says why", () => {
  assert.equal(H.HOURLY_LINE, "Hourly limit: try again later");
  assert.match(H.HOURLY_FOOTER, /Try again later: press Retry, or they are sent by themselves after an hour\./);
  const step = code("../components/intake/UploadStep.tsx");
  // Text content of the chip (not a title attribute), with its own Retry.
  assert.match(step, /\{held\.length > 0 && \(\s*<span className="intake-chip warn" role="status">\s*\{held\.length\} waiting · \{HOURLY_LINE\} ·\s*<button type="button" className="intake-link" onClick=\{onRetryHourly\}>\s*Retry\s*<\/button>/);
  assert.doesNotMatch(step, /title=\{[^}]*HOURLY/);
  assert.match(step, /: held\.length > 0\s*\? HOURLY_FOOTER/);
  // The held photos' tiles are shown (their reason "Hourly limit" on the tile, a Retry each).
  assert.match(step, /const held = uploads\.filter\(\(u\) => u\.status === "paused" && u\.hourly\);/);
  assert.match(step, /\{held\.map\(pendingTile\)\}/);
  assert.match(step, /<span>\{u\.reason \|\| "Upload failed"\}<\/span>/);
  // AI can't start while photos wait for the hour (as for paused ones).
  assert.match(step, /paused\.length === 0 && held\.length === 0 &&/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall intake photo budget checks passed");
