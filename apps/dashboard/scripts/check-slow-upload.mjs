#!/usr/bin/env node
/**
 * QA-G12-10: phone-camera photos on a slow mobile link (DevTools "Slow
 * 4G": 84 kB/s up) never uploaded on New case. Three went up at once and
 * shared the link (about 28 kB/s each, so a 4.1 MB photo needs about 147 s),
 * but every try was cut off at a flat 120 s and started again from zero:
 * 0 of 6 arrived in 16 minutes (results/Q3.md).
 *
 * Now (lib/uploadPacing.ts, lib/intake.ts uploadIntakePhoto, the wizard's
 * pump):
 *   - a try is given up only when no byte has gone for 60 s, when the
 *     server has not answered 120 s after the last byte, or when the link
 *     as a whole (every photo together) has averaged, over at least 3 min,
 *     too little for the photo (a 4 MB photo: under 4 KB/s). Sharing the
 *     link never makes a photo "too slow" (review M1);
 *   - a too-slow photo, and the waiting photos the link can't carry either,
 *     pause: kept, no data spent on them, still counted as not uploaded for
 *     the leave warning; smaller photos go on; paused photos are tried
 *     again by themselves, one first, the rest once it is in (review M2,
 *     R2-M1, R2-L2);
 *   - one photo sending at a time until the link is measured, and while it
 *     is too slow for the next photo (over 20 s alone), the next starting
 *     when the last byte of the current one has gone (review L5, R2-L1);
 *     else three as before;
 *   - the progress bar moves with the bytes sent, and says when it is
 *     waiting for the server (review L6).
 * The photo itself is sent exactly as before (no resizing or re-encoding).
 *
 *   node apps/dashboard/scripts/check-slow-upload.mjs
 *
 * Unit checks on the pacing helpers; a simulation of the upload queue on a
 * shared slow link, driven by the real queue rule (mayStartUpload), the
 * real watch and the real error mapping (uploadGivenUp, isTransientFailure,
 * isTooSlow), against master's flat time box; the real uploadIntakePhoto
 * against a fake XMLHttpRequest (review L4); then static checks on the
 * source. Prints one line per check and exits 1 if any fails. Needs Node
 * with built-in type stripping (22.18+ / 24).
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
// lib/intake.ts imports lib/api.ts, which imports React's cache and Next's
// redirect: neither runs here, so small stand-ins take their place.
const STUBS = {
  "next/navigation": "export const redirect = () => { throw new Error('redirect'); }; export const unstable_rethrow = () => {};",
  react: "export const cache = (f) => f;",
};
registerHooks({
  resolve(specifier, context, next) {
    if (STUBS[specifier]) return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});
// The browser side of lib/api.ts: a window to send "signed out" to, and the
// same-origin /api base production builds with.
globalThis.window = new EventTarget();
process.env.NEXT_PUBLIC_API_BASE_URL = "/api";

let failed = 0;
async function check(name, fn) {
  try {
    const said = await fn();
    console.log(`ok   ${name}${typeof said === "string" ? `\n     ${said}` : ""}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${err.message}`);
  }
}

async function load(rel) {
  try {
    return await import(rel);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${rel} loads\n     ${err.message}`);
    return null;
  }
}
const U = await load("../lib/uploadPacing.ts");
const I = await load("../lib/intake.ts");
const pacing = (name, fn) =>
  check(name, async () => {
    assert.ok(U && I && U.mayStartUpload && I.uploadGivenUp && I.isTooSlow, "the new pacing code is missing");
    return fn();
  });

const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "");

// Made-up sizes only. Slow 4G's upload speed, as measure_speed.py sets it:
// 750 kbit/s x 0.9, in bytes a second.
const SLOW_4G_UP = (750e3 / 8) * 0.9;
const KB = 1024;
const PHONE_PHOTO = 4_130_000; // a 4000x3000 camera JPEG, as Q3 sent
const NORMAL_PHOTO = 450_000; // a "standard size" share, as Q3's 40-photo set

/** Calls w.check every second, as the page does, from `from` to `to` ms;
 * the first verdict, with when, or null. progress(t) may report bytes. */
function run(w, from, to, { progress, link } = {}) {
  for (let t = from + 1000; t <= to; t += 1000) {
    progress?.(t);
    const v = w.check(t, link ? link() : null);
    if (v) return { v, t };
  }
  return null;
}

// ---- the time box of one try ------------------------------------------------------------------

await pacing("a try still sending at a shared 28 kB/s is not given up (master cut it at 120 s)", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  const rate = SLOW_4G_UP / 3;
  let sent = 0;
  let t = 0;
  for (; sent < PHONE_PHOTO; t += 1000) {
    sent = Math.min(PHONE_PHOTO, sent + rate);
    w.progress(t + 1000, sent);
    assert.equal(w.check(t + 1000), null, `given up at ${(t + 1000) / 1000} s with ${Math.round(sent)} bytes sent`);
  }
  assert.ok(t > 140_000, `the photo took ${t / 1000} s, longer than master's 120 s`);
  w.allSent(t);
  assert.equal(run(w, t, t + 120_000), null, "the server has 120 s to answer");
  assert.deepEqual(run(w, t + 120_000, t + 122_000)?.v, "no_answer");
});

await pacing("a try with no byte sent for 60 s is given up as stalled; any byte restarts the wait", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  w.progress(1_000, 16_384);
  assert.equal(run(w, 0, 60_000), null);
  w.progress(60_500, 32_768);
  assert.equal(run(w, 60_000, 120_000), null, "the byte at 60.5 s restarted the 60 s");
  assert.deepEqual(run(w, 120_000, 122_000), { v: "stalled", t: 121_000 });
  assert.equal(U.UPLOAD_STALL_MS, 60_000, "nginx's own client_body_timeout default");
  const quiet = new U.UploadWatch(NORMAL_PHOTO, 0);
  assert.deepEqual(run(quiet, 0, 70_000), { v: "stalled", t: 61_000 }, "nothing at all sent in 60 s");
});

await pacing("the same progress twice, or a smaller number, is not progress", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  assert.equal(w.progress(1_000, 50_000), 50_000);
  assert.equal(w.progress(2_000, 50_000), 0);
  assert.equal(w.progress(3_000, 40_000), 0);
  assert.equal(w.progress(4_000, 70_000), 20_000);
  assert.deepEqual(run(w, 0, 70_000), { v: "stalled", t: 65_000 }, "the last real move was at 4 s");
});

await pacing("too slow is judged on the link as a whole, after 3 min: under 4 KB/s for a 4 MB photo (review M1)", () => {
  // Alone at 3 KB/s: too slow at 3 min, with about 0.5 MB sent (master's
  // time box spent 16 min and 2.9 MB on the same link for nothing).
  const alone = new U.UploadWatch(PHONE_PHOTO, 0);
  const r = run(alone, 0, 30 * 60_000, { progress: (t) => alone.progress(t, (t / 1000) * 3 * KB) });
  assert.deepEqual(r, { v: "too_slow", t: U.UPLOAD_JUDGE_MS });
  // Its share is 2 KB/s, but three photos share a 6 KB/s link: never too slow.
  let link = 0;
  const shared = new U.UploadWatch(PHONE_PHOTO, 0, link);
  const r2 = run(shared, 0, 34 * 60_000, {
    progress: (t) => {
      link += 6 * KB;
      shared.progress(t, Math.min(PHONE_PHOTO, (t / 1000) * 2 * KB));
    },
    link: () => link,
  });
  assert.equal(r2, null, "a photo sharing a 6 KB/s link is never too slow for its share");
  // The same share, no link given: judged on its own bytes (2 KB/s).
  const own = new U.UploadWatch(PHONE_PHOTO, 0);
  assert.equal(run(own, 0, 10 * 60_000, { progress: (t) => own.progress(t, (t / 1000) * 2 * KB) })?.v, "too_slow");
  // A small photo on a slow link: it can finish in its 15 min, not too slow.
  const small = new U.UploadWatch(NORMAL_PHOTO, 0);
  assert.equal(run(small, 0, 140_000, { progress: (t) => small.progress(t, Math.min(NORMAL_PHOTO, (t / 1000) * 3.5 * KB)) }), null);
  // A short dip on a good link (a lift: 30 s at almost nothing) is not too slow.
  const dip = new U.UploadWatch(PHONE_PHOTO, 0);
  let sent = 0;
  const r3 = run(dip, 0, 200_000, { // still sending at 200 s, judged from 180 s
    progress: (t) => {
      sent += t > 60_000 && t <= 90_000 ? 100 : 20 * KB;
      dip.progress(t, Math.min(PHONE_PHOTO, sent));
    },
  });
  assert.equal(r3, null);
  assert.ok(sent < PHONE_PHOTO, "still sending when judged");
  assert.equal(U.uploadCapMs(NORMAL_PHOTO), 15 * 60_000);
  assert.equal(U.uploadCapMs(PHONE_PHOTO), Math.round((PHONE_PHOTO / 4096) * 1000), "a 4.1 MB photo: about 17 min");
});

await pacing("a frozen tab that wakes up judges nothing at its first check (review L2)", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  w.progress(1_000, 64 * KB);
  assert.equal(w.check(1_000), null);
  // Frozen 10 minutes: the first check after it waits, the browser's queued
  // progress then lands, and the next check sees it moving.
  assert.equal(w.check(601_000), null, "just woken: not judged");
  w.progress(601_100, 2_000 * KB);
  assert.equal(w.check(602_000), null);
  // Woken with nothing queued: the next check judges it stalled.
  const dead = new U.UploadWatch(PHONE_PHOTO, 0);
  dead.progress(1_000, 64 * KB);
  assert.equal(dead.check(601_000), null);
  assert.equal(dead.check(602_000), "stalled");
  // Waiting for the answer: the same.
  const answer = new U.UploadWatch(NORMAL_PHOTO, 0);
  answer.allSent(1_000);
  assert.equal(answer.check(400_000), null);
  assert.equal(answer.check(401_000), "no_answer");
});

await pacing("a throttled background tab (a check a minute, bytes flowing) still judges too slow (review R2-L4)", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  let verdict = null;
  for (let t = 1_000; t <= 10 * 60_000 && !verdict; t += 1_000) {
    w.progress(t, (t / 1000) * 2 * KB); // 2 KB/s, the progress landing all along
    const v = t % 60_000 === 0 ? w.check(t) : null;
    if (v) verdict = { v, t };
  }
  assert.ok(verdict, "never judged");
  assert.equal(verdict.v, "too_slow");
  assert.ok(verdict.t <= 5 * 60_000, `judged at ${verdict.t / 1000} s`);
  assert.ok(Math.abs(w.tooSlowRate - 2 * KB) < 50, `the link's rate kept (${Math.round(w.tooSlowRate)} B/s)`);
});

await pacing("a photo nearly sent is let finish though the average falls under the floor (review R2-L1)", () => {
  // 10 KB/s for 5 min, then 1 KB/s: the average falls under 4 KB/s at about
  // 924 s, with 337 KB of the photo left (under 3 min at that average).
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  const sentBy = (t) => Math.min(PHONE_PHOTO, (Math.min(t, 300_000) / 1000) * 10 * KB + (Math.max(0, t - 300_000) / 1000) * KB);
  let t = 0;
  for (; sentBy(t) < PHONE_PHOTO; ) {
    t += 1000;
    w.progress(t, sentBy(t));
    assert.equal(w.check(t), null, `stopped at ${t / 1000} s with ${Math.round(sentBy(t) / KB)} KB sent`);
  }
  assert.ok(t > 1_200_000, `arrived at ${t / 1000} s`);
});

// ---- how many at once ---------------------------------------------------------------------------

await pacing("one at a time until the link is measured; then one sending at a time when the next photo is slow on it, else three", () => {
  assert.equal(U.uploadSlots(null, PHONE_PHOTO), 1, "unknown speed: one, until measured (R2-L1)");
  assert.equal(U.uploadSlots(0, NORMAL_PHOTO), 1);
  assert.equal(U.uploadSlots(SLOW_4G_UP, PHONE_PHOTO), 1, "4.1 MB alone on Slow 4G: about 49 s");
  assert.equal(U.uploadSlots(SLOW_4G_UP, NORMAL_PHOTO), 3, "0.45 MB on Slow 4G: about 5 s, three as before");
  assert.equal(U.uploadSlots(2_000_000, 25 * 1024 * 1024), 3, "a 25 MB photo on a 16 Mbit/s link: 13 s");
  assert.equal(U.uploadSlots(100_000, 2_000_000), 3, "exactly 20 s is not slow");
  assert.equal(U.uploadSlots(100_000, 2_000_001), 1);
  const q = (active, sending, rate, bytes = PHONE_PHOTO) => U.mayStartUpload({ active, sending, linkBytesPerSec: rate, nextBytes: bytes });
  // Unknown: one sending (the wizard pumps again once it is measured).
  assert.deepEqual([q(0, 0, null), q(1, 1, null), q(1, 0, null), q(3, 0, null)], [true, false, true, false]);
  // Fast: as before, up to 3 in flight.
  assert.deepEqual([q(0, 0, 10e6), q(2, 2, 10e6), q(3, 3, 10e6), q(2, 1, 10e6), q(3, 1, 10e6)], [true, true, false, true, false]);
  // Slow: one sending; the next may start while the current awaits its answer (L5).
  assert.deepEqual([q(1, 1, SLOW_4G_UP), q(1, 0, SLOW_4G_UP), q(2, 0, SLOW_4G_UP), q(3, 0, SLOW_4G_UP)], [false, true, true, false]);
});

await pacing("the link meter: the bytes of every upload together, over its window; and their total", () => {
  const m = new U.LinkMeter();
  assert.equal(m.bytesPerSec(0), null, "nothing measured yet");
  let t = 0;
  for (; t < 2_000; t += 200) for (let i = 0; i < 3; i++) m.add(t + 200, (SLOW_4G_UP / 3) * 0.2);
  assert.equal(m.bytesPerSec(2_000), null, "under 3 s of sending measures nothing yet");
  for (; t < 30_000; t += 200) for (let i = 0; i < 3; i++) m.add(t + 200, (SLOW_4G_UP / 3) * 0.2);
  const rate = m.bytesPerSec(30_000);
  assert.ok(Math.abs(rate - SLOW_4G_UP) / SLOW_4G_UP < 0.05, `about the link's speed (${Math.round(rate)})`);
  assert.ok(Math.abs(m.total - SLOW_4G_UP * 30) < 1, "total: every byte added");
  assert.equal(m.bytesPerSec(600_000), rate, "nothing sent for a while: the last estimate stays");
  m.add(600_100, 10_000);
  assert.equal(m.bytesPerSec(601_000), rate, "a new batch starts from the last estimate");
  m.add(604_100, 10_000);
  assert.ok(m.bytesPerSec(604_200) < rate / 10, "then measures afresh");
  const before = m.total;
  m.add(605_000, 0);
  m.add(605_000, -5);
  assert.equal(m.total, before);
});

await pacing("the link's average: over a spell of sending of at least 3 min; a stall or Retry starts a new one", () => {
  const m = new U.LinkMeter();
  for (let t = 1_000; t <= 120_000; t += 1_000) m.add(t, 3 * KB);
  assert.equal(m.averageBytesPerSec(120_000), null, "2 min: not judged yet");
  for (let t = 121_000; t <= 200_000; t += 1_000) m.add(t, 3 * KB);
  const avg = m.averageBytesPerSec(200_000);
  assert.ok(Math.abs(avg - 3 * KB) < 50, `about 3 KB/s (${Math.round(avg)})`);
  assert.equal(U.linkTooSlowFor(avg, PHONE_PHOTO), true, "too slow for a 4 MB photo");
  assert.equal(U.linkTooSlowFor(avg, NORMAL_PHOTO), false, "not for a 0.45 MB one (15 min at 3 KB/s: 2.7 MB)");
  assert.equal(U.linkTooSlowFor(null, PHONE_PHOTO), false, "unknown: not too slow");
  assert.equal(U.linkTooSlowFor(4 * KB, PHONE_PHOTO), false, "4 KB/s: the floor itself is enough");
  assert.equal(m.averageBytesPerSec(261_000), null, "nothing sent for over 60 s: the spell is over");
  m.add(262_000, 50 * KB);
  assert.equal(m.averageBytesPerSec(262_000), null, "a new spell, judged afresh");
  for (let t = 263_000; t <= 500_000; t += 1_000) m.add(t, 50 * KB);
  assert.equal(U.linkTooSlowFor(m.averageBytesPerSec(500_000), PHONE_PHOTO), false);
  m.restartAverage();
  assert.equal(m.averageBytesPerSec(500_000), null, "Retry: forgotten");
});

await pacing("paused photos count as not uploaded: the leave warning and Save & exit stay on (review R2-M1)", () => {
  for (const s of ["queued", "uploading", "retrying", "paused"]) assert.equal(U.isUnsent(s), true, s);
  for (const s of ["done", "duplicate", "failed", "rejected"]) assert.equal(U.isUnsent(s), false, s);
  assert.equal(U.AUTO_RESUME_MS, 5 * 60_000);
  assert.equal(U.AUTO_RESUME_GAP_MS, 60_000);
});

await pacing("wakes back off after each probe in a row that fails: 1, 2, 4, 8, at most 15 min (review R3-L2)", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 20].map((n) => U.wakeGapMs(n) / 60_000), [1, 2, 4, 8, 15, 15, 15]);
});

await pacing("a probe is judged at 45 s on the link's rate after its first 10 s; a link that is better is not (review R3-L2)", () => {
  // 3 KB/s, after a 300 KB burst at the start (the socket's buffer).
  const sentBy = (t, kbps) => Math.min(PHONE_PHOTO, 300 * KB + (t / 1000) * kbps * KB);
  const probeAt = (kbps, probe) => {
    const w = new U.UploadWatch(PHONE_PHOTO, 0, 0, probe);
    for (let t = 1000; t <= 10 * 60_000; t += 1000) {
      w.progress(t, sentBy(t, kbps));
      const v = w.check(t, sentBy(t, kbps));
      if (v) return { v, t };
    }
    return null;
  };
  assert.deepEqual(probeAt(3, true), { v: "too_slow", t: U.UPLOAD_PROBE_JUDGE_MS }, "a probe on a hopeless link: told at 45 s");
  const ordinary = probeAt(3, false);
  assert.equal(ordinary?.v, "too_slow");
  assert.ok(ordinary.t >= U.UPLOAD_JUDGE_MS, `an ordinary try: not before 3 min, as before (${ordinary.t / 1000} s; the burst counts in its average)`);
  assert.equal(probeAt(5, true), null, "5 KB/s carries a 4 MB photo: the probe goes on");
});

// ---- the progress bar ---------------------------------------------------------------------------

await pacing("the bar counts bytes: finished photos whole, the current try's bytes, nothing for a retry", () => {
  const MB = 1_000_000;
  const t = U.uploadTotals([
    { status: "done", size: 4 * MB },
    { status: "duplicate", size: 1 * MB },
    { status: "uploading", size: 4 * MB, sent: 1 * MB },
    { status: "uploading", size: 2 * MB, sent: 5 * MB, waiting: true }, // the form's own bytes: capped
    { status: "retrying", size: 4 * MB, sent: 3 * MB },
    { status: "queued", size: 4 * MB },
    { status: "failed", size: 1 * MB },
    { status: "rejected", size: 30 * MB },
  ]);
  assert.deepEqual(t, { finished: 2, count: 7, sentBytes: 8 * MB - 1, totalBytes: 20 * MB, pct: 39, sending: 1, waiting: 1 });
  // L6: all sent but the answer not back yet: 99%, not 100%.
  assert.equal(U.uploadTotals([{ status: "uploading", size: 1000, sent: 1300, waiting: true }]).pct, 99);
  assert.equal(U.uploadTotals([{ status: "done", size: 1000 }]).pct, 100);
  assert.equal(U.uploadTotals([]).pct, 0);
  assert.equal(U.uploadTotals([{ status: "done", size: 0 }, { status: "queued", size: 0 }]).pct, 50, "empty files: by count");
  const one = U.uploadTotals([
    { status: "uploading", size: PHONE_PHOTO, sent: SLOW_4G_UP * 30 },
    ...Array.from({ length: 5 }, () => ({ status: "queued", size: PHONE_PHOTO })),
  ]);
  assert.equal(one.finished, 0);
  assert.ok(one.pct >= 10, `moved to ${one.pct}% before the first photo is in`);
});

// ---- the queue on a slow shared link: a simulation ---------------------------------------------
//
// The wizard's queue (components/intake/IntakeWizard.tsx pump, pauseAt,
// holdQueue, resumePaused) with the real rule for starting a photo
// (mayStartUpload, linkTooSlowFor), the real watch fed with the link's total
// (UploadWatch, LinkMeter), checks every second, and the real error mapping
// (uploadGivenUp, isTransientFailure, isTooSlow): transient failures retried
// after 2, 5 and 12 s, at most 3 retries; a too-slow photo pauses, with the
// waiting photos the link can't carry; paused photos are tried again by
// themselves AUTO_RESUME_MS after a pause (once, until a photo is in), and
// on wake events (wakeEveryMs: online, a new connection, the tab shown) at
// least wakeGapMs after the pause, backing off after each probe that fails:
// one first (a probe, judged sooner), the rest once it is in. The link's
// upload speed (a number, or a function of the time) is shared evenly by the
// photos sending; the answer comes back a round trip plus a moment after the
// last byte. No button is ever pressed.

const RETRY_DELAYS = [2000, 5000, 12000];
const ANSWER_MS = 1200; // Slow 4G's 562.5 ms each way, plus the server's work
const STEP = 100;

function simulate({ sizes, rate, pacingNew, dead = null, wakeEveryMs = null, limitMs = 4 * 60 * 60_000 }) {
  const rateAt = typeof rate === "function" ? rate : () => rate;
  const items = sizes.map((size) => ({ size, status: "queued", attempts: 0, sent: 0, try: null, retryAt: 0 }));
  const meter = pacingNew ? new U.LinkMeter() : null;
  const masterTimeout = (bytes) => Math.max(120_000, Math.round(bytes / 64)); // master's lib/intake.ts
  const sending = new Set();
  let active = 0;
  let sentTotal = 0;
  let measured = false;
  let pausedRate = null;
  let resumeAt = null;
  let timedUsed = false;
  let probe = null;
  let probeByItself = false;
  let failedProbes = 0;
  let pausedAt = 0;
  let wakes = 0;
  let probes = 0;
  let tooSlow = 0;
  let firstTooSlowAt = null;

  function pauseAt(r, t) {
    const was = pausedRate;
    pausedRate = was === null ? r : Math.min(was, r);
    if (was !== null) return;
    pausedAt = t;
    if (!timedUsed && resumeAt === null) resumeAt = t + U.AUTO_RESUME_MS;
  }
  function hold() {
    if (pausedRate === null) return;
    for (const u of items) {
      if (u.status !== "queued" || !U.linkTooSlowFor(pausedRate, u.size)) continue;
      u.status = "paused";
      if (probe === u) {
        probe = null; // a probe held before it started has failed (R3-L1)
        failedProbes += 1;
      }
    }
  }
  function resume(mode, t) {
    const paused = items.filter((u) => u.status === "paused");
    if (probe && !["queued", "uploading", "retrying"].includes(probe.status)) probe = null; // R3-L1
    if (mode === "probe" && (!paused.length || probe)) return;
    resumeAt = null;
    pausedRate = null;
    meter.restartAverage();
    timedUsed = mode === "probe";
    if (mode === "all") failedProbes = 0;
    probe = mode === "probe" ? paused[0] : null;
    probeByItself = mode === "probe";
    if (mode === "probe") probes += 1;
    for (const u of mode === "probe" ? paused.slice(0, 1) : paused) {
      u.status = "queued";
      u.attempts = 0;
    }
    pump(t);
  }
  function start(u, t) {
    active += 1;
    sending.add(u);
    u.status = "uploading";
    u.sent = 0;
    u.try = { started: t, sentAt: null, watch: pacingNew ? new U.UploadWatch(u.size, t, meter.total, probe === u && probeByItself) : null };
  }
  function pump(t) {
    for (;;) {
      if (pacingNew) {
        const avg = meter.averageBytesPerSec(t);
        if (avg !== null && items.some((u) => u.status === "queued" && U.linkTooSlowFor(avg, u.size))) pauseAt(avg, t);
        hold();
      }
      const next = items.find((u) => u.status === "queued");
      if (!next) break;
      const ok = pacingNew
        ? U.mayStartUpload({ active, sending: sending.size, linkBytesPerSec: meter.bytesPerSec(t), nextBytes: next.size })
        : active < 3;
      if (!ok) break;
      start(next, t);
    }
  }
  function finish(u, err, t) {
    active -= 1;
    sending.delete(u);
    if (!err) {
      u.status = "done";
      u.doneAt = t;
      failedProbes = 0;
      if (pacingNew && probe === u) resume("all", t);
    } else if (pacingNew && I.isTooSlow(err)) {
      tooSlow += 1;
      firstTooSlowAt ??= t;
      if (probe === u) {
        probe = null;
        failedProbes += 1;
      }
      u.status = "paused";
      u.reason = I.uploadFailureReason(err);
      pauseAt(err.linkBytesPerSec ?? 0, t);
    } else {
      const transient = pacingNew ? I.isTransientFailure(err) : true; // master: every time-out was retried
      if (transient && u.attempts < RETRY_DELAYS.length) {
        u.status = "retrying";
        u.retryAt = t + RETRY_DELAYS[u.attempts];
        u.attempts += 1;
      } else {
        if (probe === u) {
          probe = null;
          failedProbes += 1;
        }
        u.status = "failed";
        u.reason = pacingNew ? I.uploadFailureReason(err) : "Timed out";
      }
    }
    pump(t);
  }

  let t = 0;
  let mostAtOnce = 0;
  pump(t);
  const over = () =>
    resumeAt === null &&
    items.every((u) => ["done", "failed", "paused"].includes(u.status)) &&
    !(wakeEveryMs && items.some((u) => u.status === "paused"));
  while (t < limitMs && !over()) {
    const linkUp = !(dead && t >= dead[0] && t < dead[1]);
    t += STEP;
    const flowing = items.filter((u) => u.status === "uploading" && u.try.sentAt === null);
    mostAtOnce = Math.max(mostAtOnce, flowing.length);
    const share = linkUp && flowing.length ? (rateAt(t) * STEP) / 1000 / flowing.length : 0;
    for (const u of flowing) {
      const moved = Math.min(share, u.size - u.sent);
      u.sent += moved;
      sentTotal += moved;
      if (pacingNew && moved > 0) {
        u.try.watch.progress(t, u.sent);
        meter.add(t, moved);
      }
      if (u.sent >= u.size) {
        u.try.sentAt = t;
        if (pacingNew) {
          u.try.watch.allSent(t);
          sending.delete(u); // onSent: the next may start (L5)
          pump(t);
        }
      }
    }
    if (pacingNew && !measured && meter.bytesPerSec(t) !== null) {
      measured = true; // the speed just measured: the wizard pumps again (R2-L1)
      pump(t);
    }
    for (const u of items.filter((x) => x.status === "uploading")) {
      if (u.try.sentAt !== null && t - u.try.sentAt >= ANSWER_MS) {
        finish(u, null, t);
        continue;
      }
      if (pacingNew) {
        if ((t - u.try.started) % 1000 !== 0) continue; // the page checks every second
        const verdict = u.try.watch.check(t, meter.total);
        if (verdict) finish(u, I.uploadGivenUp(verdict, u.size, u.try.watch.tooSlowRate), t);
      } else if (t - u.try.started > masterTimeout(u.size)) {
        finish(u, "timeout", t);
      }
    }
    for (const u of items.filter((x) => x.status === "retrying" && x.retryAt <= t)) {
      u.status = "queued";
      pump(t);
    }
    if (pacingNew && resumeAt !== null && t >= resumeAt) {
      resumeAt = null;
      timedUsed = true;
      resume("probe", t);
    }
    if (pacingNew && wakeEveryMs && t % wakeEveryMs === 0) {
      wakes += 1;
      if (t - pausedAt >= U.wakeGapMs(failedProbes)) resume("probe", t);
    }
  }
  const done = items.filter((u) => u.status === "done");
  return {
    n: items.length,
    done: done.length,
    failed: items.filter((u) => u.status === "failed").length,
    paused: items.filter((u) => u.status === "paused").length,
    reasons: [...new Set(items.map((u) => u.reason).filter(Boolean))],
    endS: t / 1000,
    lastDoneS: done.length ? Math.max(...done.map((u) => u.doneAt)) / 1000 : null,
    arrivedS: done.map((u) => u.doneAt / 1000).sort((a, b) => a - b),
    sentMB: sentTotal / 1e6,
    tooSlow,
    probes,
    wakes,
    firstTooSlowS: firstTooSlowAt === null ? null : firstTooSlowAt / 1000,
    mostAtOnce,
    retries: items.reduce((a, u) => a + u.attempts, 0),
  };
}

const said = (r) =>
  `${r.done}/${r.n} arrived, ${r.failed} failed, ${r.paused} paused, ${r.retries} retries, ${r.tooSlow} too slow, ${r.probes} tries by itself, ` +
  `${r.sentMB.toFixed(2)} MB sent, ${r.lastDoneS ?? r.endS} s`;
const PHONE_SET = Array.from({ length: 6 }, () => PHONE_PHOTO);
const SMALL_PHOTO = 300_000;
const MIXED_SET = [SMALL_PHOTO, SMALL_PHOTO, SMALL_PHOTO, PHONE_PHOTO, PHONE_PHOTO, PHONE_PHOTO];
const MAIN_SET = Array.from({ length: 40 }, () => NORMAL_PHOTO);
const NEEDED_MB = (6 * PHONE_PHOTO) / 1e6;

await check("simulated master: 6 phone photos on Slow 4G -- none arrives, every try cut off (Q3's 0 / 6)", () => {
  const r = simulate({ sizes: PHONE_SET, rate: SLOW_4G_UP, pacingNew: false });
  assert.equal(r.done, 0, `master's flat 120 s: ${r.done} arrived`);
  assert.equal(r.failed, 6);
  assert.ok(r.sentMB > 60, `and about ${Math.round(r.sentMB)} MB of mobile data spent for nothing`);
  return said(r);
});

await pacing("simulated now: all 6 phone photos arrive on Slow 4G within 8 minutes, each sent once", () => {
  const r = simulate({ sizes: PHONE_SET, rate: SLOW_4G_UP, pacingNew: true });
  assert.equal(r.done, 6, `${r.done} of 6 arrived`);
  assert.equal(r.retries, 0);
  assert.ok(r.lastDoneS < 8 * 60, `all in by ${r.lastDoneS} s`);
  const ideal = (6 * PHONE_PHOTO) / SLOW_4G_UP;
  assert.ok(r.lastDoneS < ideal * 1.05, `within 5% of the link's own ${Math.round(ideal)} s (${r.lastDoneS} s)`);
  assert.ok(Math.abs(r.sentMB - NEEDED_MB) < 0.01, `${r.sentMB.toFixed(2)} MB sent: each photo once`);
  assert.equal(r.mostAtOnce, 1, "one at a time: each arrives in turn");
  return `${said(r)}; arrived at ${r.arrivedS.join(", ")} s`;
});

await pacing("simulated now: fast links finish as on master (Slow 4G 40 x 0.45 MB; 300 KB/s and 1 MB/s)", () => {
  const lines = [];
  for (const [label, sizes, rate] of [
    ["Slow 4G, 40 x 0.45 MB", MAIN_SET, SLOW_4G_UP],
    ["300 KB/s, 40 x 0.45 MB", MAIN_SET, 300 * KB],
    ["1 MB/s, 40 x 0.45 MB", MAIN_SET, 1024 * KB],
    ["1 MB/s, 20 x 4.13 MB", Array.from({ length: 20 }, () => PHONE_PHOTO), 1024 * KB],
    ["1 MB/s, 6 x 25 MB", Array.from({ length: 6 }, () => 25 * 1024 * 1024), 1024 * KB],
  ]) {
    const before = simulate({ sizes, rate, pacingNew: false });
    const after = simulate({ sizes, rate, pacingNew: true });
    assert.equal(before.done, sizes.length, `${label}: master ${before.done}`);
    assert.equal(after.done, sizes.length, `${label}: now ${after.done}`);
    assert.ok(after.lastDoneS <= before.lastDoneS * 1.02, `${label}: ${after.lastDoneS} s now, ${before.lastDoneS} s before`);
    lines.push(`${label}: ${after.lastDoneS} s now, ${before.lastDoneS} s master`);
  }
  return lines.join("; ");
});

for (const kbps of [6, 10, 12]) {
  await pacing(`simulated now: a ${kbps} KB/s link (EDGE, weak 3G) -- all 6 arrive, each sent once (review M1)`, () => {
    const r = simulate({ sizes: PHONE_SET, rate: kbps * KB, pacingNew: true });
    assert.equal(r.done, 6, `${r.done} of 6 arrived (${JSON.stringify(r.reasons)})`);
    assert.equal(r.retries, 0);
    assert.ok(Math.abs(r.sentMB - NEEDED_MB) < 0.01, `${r.sentMB.toFixed(2)} MB sent; ${NEEDED_MB.toFixed(2)} needed`);
    const ideal = (6 * PHONE_PHOTO) / (kbps * KB);
    assert.ok(r.lastDoneS < ideal * 1.05, `${r.lastDoneS} s, the link's own ${Math.round(ideal)} s`);
    return `${said(r)}; master: ${said(simulate({ sizes: PHONE_SET, rate: kbps * KB, pacingNew: false }))}`;
  });
}

for (const kbps of [2, 3]) {
  await pacing(`simulated now: a ${kbps} KB/s link (under the floor) -- told at 3 min, photos paused, one try by itself, less data than master (review M2, R2-M1)`, () => {
    const before = simulate({ sizes: PHONE_SET, rate: kbps * KB, pacingNew: false });
    const r = simulate({ sizes: PHONE_SET, rate: kbps * KB, pacingNew: true });
    assert.equal(r.done, 0);
    assert.equal(r.retries, 0, "too slow: not sent again at once");
    assert.equal(r.paused, 6, "all kept, paused (not failed): the leave warning stays on");
    assert.equal(r.failed, 0);
    assert.equal(r.firstTooSlowS, U.UPLOAD_JUDGE_MS / 1000, `told after ${r.firstTooSlowS} s`);
    assert.equal(r.probes, 1, "one timed try by itself, then it waits for a better connection");
    assert.equal(r.mostAtOnce, 1);
    assert.ok(r.sentMB <= before.sentMB, `${r.sentMB.toFixed(2)} MB sent now, ${before.sentMB.toFixed(2)} MB by master`);
    return `${said(r)}; master: ${said(before)}`;
  });
}

await pacing("simulated now: 3 small then 3 phone photos on 3 KB/s -- the small ones arrive, the phone ones pause unsent (review M2, R2-L2)", () => {
  const before = simulate({ sizes: MIXED_SET, rate: 3 * KB, pacingNew: false });
  const r = simulate({ sizes: MIXED_SET, rate: 3 * KB, pacingNew: true });
  assert.equal(r.done, 3, "the three small photos can make it on 3 KB/s");
  assert.equal(r.paused, 3, "the phone photos wait, paused");
  assert.equal(r.failed, 0);
  assert.equal(r.probes, 1);
  assert.ok(r.sentMB <= before.sentMB, `${r.sentMB.toFixed(2)} MB now, ${before.sentMB.toFixed(2)} MB master`);
  return `${said(r)}; master: ${said(before)}`;
});

await pacing("simulated now: a phone photo then 2 small ones on 3 KB/s -- the phone photo pauses, the small ones still go (review R2-L2)", () => {
  const r = simulate({ sizes: [PHONE_PHOTO, SMALL_PHOTO, SMALL_PHOTO], rate: 3 * KB, pacingNew: true });
  assert.equal(r.done, 2, "both small photos arrive");
  assert.equal(r.paused, 1);
  assert.equal(r.failed, 0);
  return said(r);
});

await pacing("simulated now: Slow 4G with a 3.5 min dip to 2 KB/s, then back -- every photo arrives, no button pressed (review R2-M1)", () => {
  for (const n of [6, 12]) {
    const dip = (t) => (t > 100_000 && t <= 310_000 ? 2 * KB : SLOW_4G_UP);
    const r = simulate({ sizes: Array.from({ length: n }, () => PHONE_PHOTO), rate: dip, pacingNew: true });
    assert.ok(r.tooSlow >= 1, `${n} photos: the photo started in the dip is stopped (${r.tooSlow})`);
    assert.equal(r.done, n, `${n} photos: ${r.done} arrived (${said(r)})`);
    assert.ok(r.probes >= 1, "tried again by itself");
    assert.ok(r.lastDoneS < 20 * 60, `all in by ${r.lastDoneS} s`);
  }
  return said(simulate({ sizes: Array.from({ length: 12 }, () => PHONE_PHOTO), rate: (t) => (t > 100_000 && t <= 310_000 ? 2 * KB : SLOW_4G_UP), pacingNew: true })).replace("/6", "/12");
});

await pacing("simulated now: 5 KB/s for 12 min, then 1.5 KB/s -- the first photo still arrives; little data spent on the rest (review R2-L1)", () => {
  const worse = (t) => (t <= 12 * 60_000 ? 5 * KB : 1.5 * KB);
  const r = simulate({ sizes: PHONE_SET, rate: worse, pacingNew: true });
  assert.equal(r.done, 1, `${r.done} arrived`);
  assert.equal(r.mostAtOnce, 1, "never three sharing the link");
  const wasted = r.sentMB - (r.done * PHONE_PHOTO) / 1e6;
  assert.ok(wasted < 1, `${wasted.toFixed(2)} MB spent on photos that did not arrive`);
  assert.equal(r.paused, 5);
  return said(r);
});

await pacing("simulated now: the probe photo paused again before it starts -- later wakes still try (review R3-L1)", () => {
  // 3 KB/s, then 1.5 KB/s from minute 9; photos of 4.1, 2, 2 and 4.1 MB; a
  // wake every 61 s for 2 h. Before the fix: 1 probe, then every wake ignored.
  const worse = (t) => (t <= 9 * 60_000 ? 3 * KB : 1.5 * KB);
  const r = simulate({ sizes: [4_130_000, 2_000_000, 2_000_000, 4_130_000], rate: worse, pacingNew: true, wakeEveryMs: 61_000, limitMs: 2 * 60 * 60_000 });
  assert.ok(r.probes >= 5, `${r.probes} probes in 2 h (${r.wakes} wakes)`);
  assert.equal(r.failed, 0);
  return `${said(r)}; ${r.wakes} wakes`;
});

await pacing("simulated now: a hopeless link with a wake every minute for 1 h stays near the no-wake figure (review R3-L2)", () => {
  const lines = [];
  const twenty = Array.from({ length: 20 }, () => PHONE_PHOTO);
  for (const kbps of [1, 2, 3]) {
    const quiet = simulate({ sizes: twenty, rate: kbps * KB, pacingNew: true, limitMs: 60 * 60_000 });
    const busy = simulate({ sizes: twenty, rate: kbps * KB, pacingNew: true, wakeEveryMs: 60_000, limitMs: 60 * 60_000 });
    const master = simulate({ sizes: twenty, rate: kbps * KB, pacingNew: false, limitMs: 60 * 60_000 });
    assert.equal(busy.done, 0);
    assert.ok(busy.sentMB <= 2 * quiet.sentMB + 0.05, `${kbps} KB/s: ${busy.sentMB.toFixed(2)} MB with wakes, ${quiet.sentMB.toFixed(2)} MB without`);
    assert.ok(busy.sentMB < master.sentMB / 5, `${kbps} KB/s: ${busy.sentMB.toFixed(2)} MB, master ${master.sentMB.toFixed(2)} MB`);
    assert.ok(busy.probes <= 7, `${busy.probes} probes in the hour`);
    lines.push(`${kbps} KB/s: ${busy.sentMB.toFixed(2)} MB with a wake a minute (${busy.probes} probes), ${quiet.sentMB.toFixed(2)} MB without, master ${master.sentMB.toFixed(2)} MB`);
  }
  return lines.join("; ");
});

await pacing("simulated now: 3 KB/s for 4 min, then Slow 4G, a wake every 61 s -- every photo arrives by itself, soon (review R2-M1, R3-L2)", () => {
  const better = (t) => (t <= 4 * 60_000 ? 3 * KB : SLOW_4G_UP);
  const r = simulate({ sizes: PHONE_SET, rate: better, pacingNew: true, wakeEveryMs: 61_000, limitMs: 60 * 60_000 });
  assert.equal(r.done, 6);
  assert.ok(r.lastDoneS < 12 * 60, `all in by ${r.lastDoneS} s`);
  return said(r);
});

await pacing("simulated now: a 70 s dead spell mid-way -- the stalled try is sent again and every photo arrives", () => {
  const r = simulate({ sizes: PHONE_SET, rate: SLOW_4G_UP, pacingNew: true, dead: [100_000, 170_000] });
  assert.equal(r.done, 6);
  assert.ok(r.retries >= 1 && r.retries <= 3, `${r.retries} retries`);
  return said(r);
});

// ---- the real upload function, against a fake XMLHttpRequest (review L4) -------------------------

class FakeXHR {
  static last = null;
  static failOpen = false;
  constructor() {
    this.upload = {};
    this.status = 0;
    this.statusText = "";
    this.responseText = "";
    this.rawHeaders = "";
    this.aborted = false;
    FakeXHR.last = this;
  }
  open(method, url) {
    if (FakeXHR.failOpen) throw new Error("open refused");
    this.method = method;
    this.url = url;
  }
  send(body) {
    this.body = body;
  }
  abort() {
    this.aborted = true;
    this.onabort?.();
  }
  getAllResponseHeaders() {
    return this.rawHeaders;
  }
  // what the browser would do
  progress(loaded) {
    this.upload.onprogress?.({ loaded, lengthComputable: true });
  }
  sentAll() {
    this.upload.onload?.();
  }
  respond(status, body = "", headers = "content-type: application/json\r\n") {
    this.status = status;
    this.responseText = body;
    this.rawHeaders = headers;
    this.onload?.();
  }
  fail() {
    this.onerror?.();
  }
}

const real = { now: Date.now, setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval, XHR: globalThis.XMLHttpRequest };
let clock = 1_000_000;
const intervals = new Map();
let nextTimer = 1;
Date.now = () => clock;
globalThis.setInterval = (fn) => {
  intervals.set(nextTimer, fn);
  return nextTimer++;
};
globalThis.clearInterval = (id) => intervals.delete(id);
globalThis.XMLHttpRequest = FakeXHR;
/** The page's 1 s checks over `ms`; progress(t) may report bytes first. */
function tick(ms, progress) {
  for (let i = 0; i < ms; i += 1000) {
    clock += 1000;
    progress?.(clock);
    for (const fn of [...intervals.values()]) fn();
  }
}
const settle = (p) => p.then((v) => ({ ok: true, v }), (e) => ({ ok: false, e }));
const photo = (size, name = "IMG_0001.jpg") => new File([new Uint8Array(size).map((_, i) => i % 251)], name, { type: "image/jpeg" });

await pacing("upload: the same multipart form to the same URL, the file's own bytes; progress, sent, answer", async () => {
  const file = photo(5000);
  const link = new U.LinkMeter();
  const seen = [];
  let sentCalls = 0;
  const p = settle(I.uploadIntakePhoto("d1", file, 3, { link, onProgress: (n) => seen.push(n), onSent: () => sentCalls++ }));
  const x = FakeXHR.last;
  assert.equal(x.method, "POST");
  assert.equal(x.url, "/api/intake/d1/photos");
  assert.equal(x.withCredentials, true);
  assert.ok(x.body instanceof FormData);
  assert.deepEqual([...x.body.keys()], ["file", "position"]);
  assert.equal(x.body.get("position"), "3");
  const sent = x.body.get("file");
  assert.equal(sent.name, "IMG_0001.jpg");
  assert.equal(sent.type, "image/jpeg");
  assert.deepEqual(new Uint8Array(await sent.arrayBuffer()), new Uint8Array(await file.arrayBuffer()), "byte for byte the file");
  assert.equal(intervals.size, 1, "the 1 s check runs while it uploads");
  x.progress(2000);
  x.progress(2000);
  x.progress(5200);
  assert.deepEqual(seen, [2000, 5200]);
  assert.equal(link.total, 5200, "its bytes feed the shared link meter");
  x.sentAll();
  assert.equal(sentCalls, 1);
  x.respond(200, JSON.stringify({ photo: { id: "p1", label: "" } }));
  const r = await p;
  assert.ok(r.ok, r.e?.message);
  assert.deepEqual(r.v, { photo: { id: "p1", label: "" } });
  assert.equal(intervals.size, 0, "the check stops with the answer");
});

await pacing("upload: 401 tells SessionGuard and says Signed out; 413 and 422 are refusals; 503 with Retry-After is retried", async () => {
  const told = [];
  const listen = (e) => told.push(e.detail);
  window.addEventListener("carlink:signed-out", listen);
  let p = settle(I.uploadIntakePhoto("d1", photo(100), 0));
  FakeXHR.last.respond(401, JSON.stringify({ detail: "Not signed in" }));
  let r = await p;
  window.removeEventListener("carlink:signed-out", listen);
  assert.equal(r.e.status, 401);
  assert.deepEqual(told, ["signed_out"]);
  assert.equal(I.uploadFailureReason(r.e), "Signed out");
  assert.equal(I.isTransientFailure(r.e), false);
  for (const [status, words] of [[413, "Too large"], [422, null]]) {
    p = settle(I.uploadIntakePhoto("d1", photo(100), 0));
    FakeXHR.last.respond(status, JSON.stringify({ detail: "refused" }));
    r = await p;
    assert.equal(r.e.status, status);
    assert.equal(I.isPermanentFailure(r.e), true, `${status} is permanent`);
    assert.equal(I.isTransientFailure(r.e), false);
    if (words) assert.equal(I.uploadFailureReason(r.e), words);
  }
  p = settle(I.uploadIntakePhoto("d1", photo(100), 0));
  FakeXHR.last.respond(503, JSON.stringify({ detail: "Busy, try again" }), "content-type: application/json\r\nretry-after: 7\r\n");
  r = await p;
  assert.equal(I.isTransientFailure(r.e), true);
  assert.equal(r.e.retryAfterMs, 7000, "Retry-After read from the answer's headers");
  assert.equal(intervals.size, 0);
});

await pacing("upload: no connection, stalled and too slow give the right words, and only too slow is not retried", async () => {
  let p = settle(I.uploadIntakePhoto("d1", photo(100), 0));
  FakeXHR.last.fail();
  let r = await p;
  assert.equal(r.e.status, null);
  assert.equal(I.uploadFailureReason(r.e), "No connection");
  assert.equal(I.isTransientFailure(r.e), true);

  p = settle(I.uploadIntakePhoto("d1", photo(100_000), 0));
  let x = FakeXHR.last;
  x.progress(16_384);
  tick(62_000);
  r = await p;
  assert.ok(x.aborted, "the request is stopped");
  assert.equal(I.uploadFailureReason(r.e), "Connection stalled");
  assert.equal(I.isTransientFailure(r.e), true);
  assert.equal(I.isTooSlow(r.e), false);

  const big = photo(PHONE_PHOTO, "IMG_0002.jpg");
  p = settle(I.uploadIntakePhoto("d1", big, 0)); // no link given: its own bytes
  x = FakeXHR.last;
  let n = 0;
  tick(U.UPLOAD_JUDGE_MS + 2000, () => x.progress((n += 2 * KB)));
  r = await p;
  assert.ok(x.aborted);
  assert.equal(I.uploadFailureReason(r.e), "Connection too slow");
  assert.match(r.e.message, /too slow for this photo .*under 4 KB\/s.*Retry on a better connection/);
  assert.equal(I.isTooSlow(r.e), true);
  assert.equal(I.isTransientFailure(r.e), false, "not sent again by itself");
  assert.equal(I.isPermanentFailure(r.e), false, "the person may still press Retry");
  assert.ok(Math.abs(r.e.linkBytesPerSec - 2 * KB) < 50, `the rate it was judged at goes with it (${Math.round(r.e.linkBytesPerSec)} B/s)`);
  assert.ok(n < 400 * KB, `stopped after ${Math.round(n / KB)} KB, not most of the photo`);
  assert.equal(intervals.size, 0);
});

await pacing("upload: sharing a link that is fast enough is never too slow (review M1)", async () => {
  const link = new U.LinkMeter();
  const p = settle(I.uploadIntakePhoto("d1", photo(PHONE_PHOTO), 0, { link }));
  const x = FakeXHR.last;
  let mine = 0;
  tick(10 * 60_000, (t) => {
    x.progress((mine += 2 * KB)); // its share: 2 KB/s
    link.add(t, 4 * KB); // two other photos on the same 6 KB/s link
  });
  assert.equal(x.aborted, false);
  x.sentAll();
  x.respond(200, "{}");
  assert.ok((await p).ok);
});

await pacing("upload: a frozen tab's first check after waking judges nothing (review L2)", async () => {
  const p = settle(I.uploadIntakePhoto("d1", photo(PHONE_PHOTO), 0));
  const x = FakeXHR.last;
  x.progress(64 * KB);
  clock += 10 * 60_000; // frozen 10 minutes
  for (const fn of [...intervals.values()]) fn();
  assert.equal(x.aborted, false, "not stalled on waking");
  x.progress(2_000 * KB); // the progress the browser queued meanwhile
  tick(1000);
  assert.equal(x.aborted, false);
  x.sentAll();
  x.respond(200, "{}");
  assert.ok((await p).ok);
});

await pacing("upload: the promise always settles -- 204, an answer Response refuses, open failing (review L1)", async () => {
  let p = settle(I.uploadIntakePhoto("d1", photo(100), 0));
  FakeXHR.last.respond(204, "", "");
  let r = await p;
  assert.equal(r.ok, false, "no JSON in a 204: rejected (as fetch's json() would), not left hanging");
  assert.equal(intervals.size, 0);
  for (const status of [999, 0]) {
    p = settle(I.uploadIntakePhoto("d1", photo(100), 0));
    FakeXHR.last.respond(status, "x");
    r = await p;
    assert.ok(r.e instanceof I.IntakeRequestError, `${status}: ${r.e}`);
    assert.equal(r.e.status, status >= 100 ? status : null);
    assert.equal(intervals.size, 0);
  }
  FakeXHR.failOpen = true;
  r = await settle(I.uploadIntakePhoto("d1", photo(100), 0));
  FakeXHR.failOpen = false;
  assert.ok(r.e instanceof I.IntakeRequestError);
  assert.equal(I.isTransientFailure(r.e), true);
  assert.equal(intervals.size, 0, "no check left running");
});

Date.now = real.now;
globalThis.setInterval = real.setInterval;
globalThis.clearInterval = real.clearInterval;
globalThis.XMLHttpRequest = real.XHR;

// ---- the source -------------------------------------------------------------------------------

await check("the photo goes as it is: the same form, its own bytes, nothing redrawn or re-encoded", () => {
  const intake = code("../lib/intake.ts");
  const fn = intake.slice(intake.indexOf("export function uploadIntakePhoto("));
  const body = fn.slice(0, fn.indexOf("\n}\n"));
  assert.match(body, /const form = new FormData\(\);\s*form\.append\("file", file, file\.name\);\s*form\.append\("position", String\(position\)\);/);
  assert.match(body, /xhr\.send\(form\);/);
  for (const rel of ["../lib/intake.ts", "../lib/uploadPacing.ts", "../components/intake/IntakeWizard.tsx", "../components/intake/UploadStep.tsx"]) {
    assert.doesNotMatch(code(rel), /canvas|toBlob|createImageBitmap|OffscreenCanvas|file\.slice|imageSmoothing|compress|FileReader|arrayBuffer/i, rel);
  }
});

await check("no flat time box left on the photo upload; signed out still tells SessionGuard", () => {
  const intake = code("../lib/intake.ts");
  assert.doesNotMatch(intake, /uploadTimeoutMs|Math\.max\(120_000/);
  assert.match(intake, /noteSignedOut\(res\)/);
  assert.match(code("../lib/api.ts"), /export async function noteSignedOut\(res: Response\)[\s\S]*?handleSignInProblem\(res, \{\}\)/);
});

await check("the wizard: the shared rule and meter, and a fast link opens to 3 once measured", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  assert.doesNotMatch(wizard, /UPLOAD_CONCURRENCY/);
  assert.match(wizard, /!mayStartUpload\(\{\s*active: activeRef\.current,\s*sending: sendingRef\.current\.size,\s*linkBytesPerSec: linkMeter\.bytesPerSec\(Date\.now\(\)\),\s*nextBytes: next\.size,\s*\}\)/);
  assert.match(wizard, /link: linkMeter,/);
  // L5: a photo stops counting as sending once its last byte has gone.
  assert.match(wizard, /onSent: \(\) => \{\s*sendingRef\.current\.delete\(next\.key\);[\s\S]*?pump\(\);\s*\},/);
  assert.match(wizard, /activeRef\.current -= 1;\s*sendingRef\.current\.delete\(next\.key\);\s*pump\(\);/);
  // R2-L1: one at a time until measured, then the queue looks again.
  assert.match(wizard, /if \(!measuredRef\.current && linkMeter\.bytesPerSec\(Date\.now\(\)\) !== null\) \{\s*measuredRef\.current = true;\s*pump\(\);\s*\}/);
  assert.match(wizard, /patchUpload\(next\.key, \{ status: "uploading", sent: 0, waiting: false \}\)/);
  assert.match(wizard, /if \(progressPaintRef\.current\) return;/);
});

await check("the wizard: too slow pauses the photos the link can't carry; paused ones keep the leave warning and Save & exit off (review M2, R2-M1, R2-L2)", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  // A too-slow photo is paused, at the rate its try measured.
  assert.match(wizard, /if \(isTooSlow\(e\)\) \{[\s\S]*?patchUpload\(next\.key, \{ status: "paused", error, reason \}\);\s*pauseAt\(e instanceof IntakeRequestError && e\.linkBytesPerSec !== null \? e\.linkBytesPerSec : 0\);/);
  // The link's average too low for a waiting photo: pause at it; then hold.
  assert.match(wizard, /const avg = linkMeter\.averageBytesPerSec\(Date\.now\(\)\);\s*if \(avg !== null && uploadsRef\.current\.some\(\(u\) => u\.status === "queued" && linkTooSlowFor\(avg, u\.size\)\)\) pauseAt\(avg\);\s*holdQueue\(\);/);
  // Only the photos the link can't carry pause; they are kept, not failed.
  assert.match(wizard, /const held = \(u: UploadItem\) => rate !== null && u\.status === "queued" && linkTooSlowFor\(rate, u\.size\);/);
  assert.match(wizard, /held\(u\) \? \{ \.\.\.u, status: "paused", reason: PAUSED_REASON, error: PAUSED_MESSAGE \} : u/);
  assert.doesNotMatch(wizard, /status: "failed", permanent: false, reason: PAUSED_REASON/);
  // Paused photos are not uploaded yet: the leave warning stays on and Save & exit stays off.
  assert.match(wizard, /const uploading = uploads\.some\(\(u\) => isUnsent\(u\.status\)\);\s*const unsafeToLeave = uploading \|\| dirty;\s*useLeaveGuard\(unsafeToLeave,/);
  assert.match(wizard, /onClick=\{saveAndExit\} disabled=\{Boolean\(busy\) \|\| uploading \|\| filing\}/);
  assert.match(wizard, /const pending = uploadsRef\.current\.filter\(\(u\) => isUnsent\(u\.status\)\)\.length;/);
});

await check("the wizard: paused photos are tried again by themselves -- online, a new connection, the tab shown, 5 min after a pause -- one first (review R2-M1)", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  assert.match(wizard, /window\.addEventListener\("online", wake\);/);
  assert.match(wizard, /document\.addEventListener\("visibilitychange", shown\);/);
  assert.match(wizard, /conn\?\.addEventListener\("change", changed\);/);
  assert.match(wizard, /if \(connectionKind\(\) !== connAtPauseRef\.current\) wake\(\);/);
  // R3-L2: wakes back off after probes that fail; a by-itself probe is judged sooner.
  assert.match(wizard, /if \(Date\.now\(\) - pausedAtRef\.current >= wakeGapMs\(failedProbesRef\.current\)\) resumeRef\.current\("probe"\);/);
  assert.match(wizard, /probe: probeKeyRef\.current === next\.key && probeByItselfRef\.current,/);
  assert.equal((wizard.match(/failedProbesRef\.current \+= 1;/g) || []).length, 3, "a probe held, too slow, or failed");
  assert.match(wizard, /failedProbesRef\.current = 0;\s*if \(probeKeyRef\.current === next\.key\) resumePaused\("all"\);/);
  assert.match(wizard, /resumeTimerRef\.current = setTimeout\(\(\) => \{\s*resumeTimerRef\.current = null;\s*timedResumeUsedRef\.current = true;\s*resumeRef\.current\("probe"\);\s*\}, AUTO_RESUME_MS\);/);
  assert.match(wizard, /if \(timedResumeUsedRef\.current \|\| resumeTimerRef\.current\) return;/);
  // One photo first; the rest once it is in.
  assert.match(wizard, /if \(mode === "probe" && \(!paused\.length \|\| probeKeyRef\.current\)\) return;/);
  // R3-L1: a probe paused before it starts, or no longer on its way, is over.
  assert.match(wizard, /if \(uploadsRef\.current\.some\(\(u\) => u\.key === probeKeyRef\.current && held\(u\)\)\) \{\s*probeKeyRef\.current = null;\s*failedProbesRef\.current \+= 1;\s*\}/);
  assert.match(wizard, /if \(probe && !uploadsRef\.current\.some\(\(u\) => u\.key === probe && \(u\.status === "queued" \|\| u\.status === "uploading" \|\| u\.status === "retrying"\)\)\) \{\s*probeKeyRef\.current = null;\s*\}/);
  assert.match(wizard, /const back = new Set\(\(mode === "probe" \? paused\.slice\(0, 1\) : paused\)\.map\(\(u\) => u\.key\)\);/);
  assert.match(wizard, /if \(probeKeyRef\.current === next\.key\) resumePaused\("all"\);/);
  // Each try starts from a fresh average.
  assert.match(wizard, /pausedRateRef\.current = null;\s*linkMeter\.restartAverage\(\);/);
  assert.match(wizard, /resumeRef\.current = resumePaused;/);
  // Resume, Retry, Retry all and new photos send them now.
  assert.match(wizard, /onResume=\{\(\) => resumePaused\("all"\)\}/);
  assert.match(wizard, /\(\(u\.status === "failed" && !u\.permanent\) \|\| u\.status === "paused"\)/);
  assert.match(wizard, /resumePaused\("all"\);\s*pump\(\);/);
});

await check("the wizard: once the page is left, a running upload starts, pauses or resumes nothing (review R3-L3)", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  // Cleared on mount (React's dev double mount runs the cleanup once), set on unmount.
  assert.match(wizard, /useEffect\(\(\) => \{\s*unmountedRef\.current = false;/);
  assert.match(wizard, /const gone = unmountedRef;\s*return \(\) => \{\s*gone\.current = true;/);
  assert.match(wizard, /function pauseAt\(rate: number\) \{\s*if \(unmountedRef\.current\) return;/);
  assert.match(wizard, /function resumePaused\(mode: "probe" \| "all"\) \{\s*if \(unmountedRef\.current\) return;/);
  assert.match(wizard, /function pump\(\) \{\s*const id = draftIdRef\.current;\s*if \(!id \|\| unmountedRef\.current\) return;/);
  // And the timer still pending then is cleared.
  assert.match(wizard, /if \(timers\.current\) clearTimeout\(timers\.current\);/);
});

await check("the upload step: bytes, waiting for the server, paused photos, and the line measure_speed.py reads", () => {
  const step = code("../components/intake/UploadStep.tsx");
  assert.match(step, /const totals = uploadTotals\(uploads\);/);
  assert.match(step, /const pct = totals\.pct;/);
  assert.match(step, /\$\{totals\.sentBytes > 0 \? formatBytes\(totals\.sentBytes\) : "0 KB"\} of \$\{formatBytes\(totals\.totalBytes\)\} sent/);
  assert.match(step, /"All sent · waiting for the server…"/);
  assert.match(step, /u\.waiting && <span className="intake-tile-name">Sent · saving…<\/span>/);
  assert.match(step, /\{inFlight\.length > 0 \|\| paused\.length > 0 \? "Uploading" : "Uploaded"\} \{finished\} \/ \{totals\.count\}/);
  // R2-L3: "N paused · Resume", not "failed".
  assert.match(step, /\{paused\.length\} paused ·\s*<button type="button" className="intake-link" onClick=\{onResume\}>\s*Resume\s*<\/button>/);
  assert.match(step, /\[\.\.\.inFlight, \.\.\.paused, \.\.\.failed\]\.map/);
  assert.match(step, /const canStart = !busy && inFlight\.length === 0 && paused\.length === 0 &&/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall slow-upload checks passed");
