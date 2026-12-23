#!/usr/bin/env node
/**
 * QA-G12-10: phone-camera photos on a slow mobile link (DevTools "Slow
 * 4G": 84 kB/s up) never uploaded on New case. Three went up at once and
 * shared the link (about 28 kB/s each, so a 4.1 MB photo needs about 147 s),
 * but every try was cut off at a flat 120 s and started again from zero:
 * 0 of 6 arrived in 16 minutes (results/Q3.md).
 *
 * Now (lib/uploadPacing.ts, lib/intake.ts uploadIntakePhoto):
 *   - a try is given up only when no byte has gone for 60 s, when the
 *     server has not answered 120 s after the last byte, or when it is still
 *     sending after uploadCapMs (under 4 KB/s; not sent again by itself);
 *   - one photo at a time once the link is measured too slow for the next
 *     photo (over 20 s alone), else three as before;
 *   - the progress bar moves with the bytes sent.
 * The photo itself is sent exactly as before (no resizing or re-encoding).
 *
 *   node apps/dashboard/scripts/check-slow-upload.mjs
 *
 * Unit checks on the pacing helpers, a simulation of the upload queue on a
 * shared slow link (the new pacing against master's flat time box), then
 * static checks on the source. Prints one line per check and exits 1 if any
 * fails. Needs Node with built-in type stripping (22.18+ / 24).
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${err.message}`);
  }
}

let U = null;
try {
  U = await import("../lib/uploadPacing.ts");
} catch (err) {
  failed += 1;
  console.log(`FAIL lib/uploadPacing.ts loads\n     ${err.message}`);
}
const pacing = (name, fn) => check(name, () => {
  assert.ok(U, "lib/uploadPacing.ts is missing");
  fn();
});

const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "");

// Made-up sizes only. Slow 4G's upload speed, as measure_speed.py sets it:
// 750 kbit/s x 0.9, in bytes a second.
const SLOW_4G_UP = (750e3 / 8) * 0.9;
const PHONE_PHOTO = 4_130_000; // a 4000x3000 camera JPEG, as Q3 sent
const NORMAL_PHOTO = 450_000; // a "standard size" share, as Q3's 40-photo set

// ---- the time box of one try ------------------------------------------------------------------

pacing("a try still sending at a shared 28 kB/s is not given up (master cut it at 120 s)", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  const rate = SLOW_4G_UP / 3;
  let t = 0;
  let sent = 0;
  while (sent < PHONE_PHOTO) {
    t += 200;
    sent = Math.min(PHONE_PHOTO, sent + (rate * 200) / 1000);
    w.progress(t, sent);
    assert.equal(w.check(t), null, `given up at ${t / 1000} s with ${Math.round(sent)} bytes sent`);
  }
  assert.ok(t > 140_000, `the photo took ${t / 1000} s, longer than master's 120 s`);
  w.allSent(t);
  assert.equal(w.check(t + 119_000), null, "the server has 120 s to answer");
  assert.equal(w.check(t + 121_000), "no_answer");
});

pacing("a try with no byte sent for 60 s is given up as stalled; any byte restarts the wait", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  w.progress(1_000, 16_384);
  assert.equal(w.check(60_000), null);
  w.progress(60_500, 32_768);
  assert.equal(w.check(120_000), null, "the byte at 60.5 s restarted the 60 s");
  assert.equal(w.check(120_600), "stalled");
  assert.equal(U.UPLOAD_STALL_MS, 60_000, "nginx's own client_body_timeout default");
  const quiet = new U.UploadWatch(NORMAL_PHOTO, 0);
  assert.equal(quiet.check(60_001), "stalled", "nothing at all sent in 60 s");
});

pacing("the same progress twice, or a smaller number, is not progress", () => {
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  assert.equal(w.progress(1_000, 50_000), 50_000);
  assert.equal(w.progress(2_000, 50_000), 0);
  assert.equal(w.progress(3_000, 40_000), 0);
  assert.equal(w.progress(4_000, 70_000), 20_000);
  assert.equal(w.check(63_999), null);
  assert.equal(w.check(64_001), "stalled", "the last real move was at 4 s");
});

pacing("a try trickling under 4 KB/s is stopped at its cap (15 min, longer for big photos)", () => {
  assert.equal(U.uploadCapMs(NORMAL_PHOTO), 15 * 60_000);
  assert.equal(U.uploadCapMs(PHONE_PHOTO), Math.round((PHONE_PHOTO / 4096) * 1000), "a 4.1 MB photo: about 17 min");
  assert.ok(U.uploadCapMs(25 * 1024 * 1024) > 100 * 60_000, "a 25 MB photo: over 100 min");
  const w = new U.UploadWatch(PHONE_PHOTO, 0);
  const cap = U.uploadCapMs(PHONE_PHOTO);
  let t = 0;
  for (let sent = 0; t <= cap; t += 1_000) {
    sent += 2_000; // 2 kB/s: moving, but slower than the floor
    w.progress(t, sent);
    if (t < cap) assert.equal(w.check(t), null, `stopped early, at ${t / 1000} s`);
  }
  assert.equal(w.check(t), "too_slow");
  // The cap is far above what a shared Slow 4G link needs (147 s).
  assert.ok(cap > 5 * ((PHONE_PHOTO / (SLOW_4G_UP / 3)) * 1000));
});

// ---- how many at once ---------------------------------------------------------------------------

pacing("three at once until the link is measured; one at a time when the next photo is slow on it", () => {
  assert.equal(U.uploadSlots(null, PHONE_PHOTO), 3, "unknown speed: as before");
  assert.equal(U.uploadSlots(0, PHONE_PHOTO), 3);
  assert.equal(U.uploadSlots(SLOW_4G_UP, PHONE_PHOTO), 1, "4.1 MB alone on Slow 4G: about 49 s");
  assert.equal(U.uploadSlots(SLOW_4G_UP, NORMAL_PHOTO), 3, "0.45 MB on Slow 4G: about 5 s, three as before");
  assert.equal(U.uploadSlots(2_000_000, 25 * 1024 * 1024), 3, "a 25 MB photo on a 16 Mbit/s link: 13 s");
  assert.equal(U.uploadSlots(100_000, 2_000_000), 3, "exactly 20 s is not slow");
  assert.equal(U.uploadSlots(100_000, 2_000_001), 1);
});

pacing("the link meter: the bytes of every upload together, over its window", () => {
  const m = new U.LinkMeter();
  assert.equal(m.bytesPerSec(0), null, "nothing measured yet");
  // Three uploads sharing Slow 4G, each reporting every 200 ms.
  let t = 0;
  for (; t < 2_000; t += 200) for (let i = 0; i < 3; i++) m.add(t + 200, (SLOW_4G_UP / 3) * 0.2);
  assert.equal(m.bytesPerSec(2_000), null, "under 3 s of sending measures nothing yet");
  for (; t < 30_000; t += 200) for (let i = 0; i < 3; i++) m.add(t + 200, (SLOW_4G_UP / 3) * 0.2);
  const rate = m.bytesPerSec(30_000);
  assert.ok(Math.abs(rate - SLOW_4G_UP) / SLOW_4G_UP < 0.05, `about the link's speed (${Math.round(rate)})`);
  // Nothing sent for a while (no photos queued): the last estimate stays.
  assert.equal(m.bytesPerSec(600_000), rate);
  m.add(600_100, 10_000);
  assert.equal(m.bytesPerSec(601_000), rate, "a new batch starts from the last estimate");
  m.add(604_100, 10_000);
  assert.ok(m.bytesPerSec(604_200) < rate / 10, "then measures afresh");
  m.add(605_000, 0);
  m.add(605_000, -5);
});

// ---- the progress bar ---------------------------------------------------------------------------

pacing("the bar counts bytes: finished photos whole, the current try's bytes, nothing for a retry", () => {
  const MB = 1_000_000;
  const t = U.uploadTotals([
    { status: "done", size: 4 * MB },
    { status: "duplicate", size: 1 * MB },
    { status: "uploading", size: 4 * MB, sent: 1 * MB },
    { status: "uploading", size: 2 * MB, sent: 5 * MB }, // the form's own bytes: capped at the photo
    { status: "retrying", size: 4 * MB, sent: 3 * MB },
    { status: "queued", size: 4 * MB },
    { status: "failed", size: 1 * MB },
    { status: "rejected", size: 30 * MB },
  ]);
  assert.deepEqual(t, { finished: 2, count: 7, sentBytes: 8 * MB, totalBytes: 20 * MB, pct: 40 });
  assert.equal(U.uploadTotals([{ status: "uploading", size: 1000, sent: 999 }]).pct, 99, "100% only when every byte is in");
  assert.equal(U.uploadTotals([{ status: "done", size: 1000 }]).pct, 100);
  assert.equal(U.uploadTotals([]).pct, 0);
  assert.equal(U.uploadTotals([{ status: "done", size: 0 }, { status: "queued", size: 0 }]).pct, 50, "empty files: by count");
  // One phone photo a minute into Slow 4G: the bar moves, the count does not.
  const one = U.uploadTotals([
    { status: "uploading", size: PHONE_PHOTO, sent: SLOW_4G_UP * 30 },
    ...Array.from({ length: 5 }, () => ({ status: "queued", size: PHONE_PHOTO })),
  ]);
  assert.equal(one.finished, 0);
  assert.ok(one.pct >= 10, `moved to ${one.pct}% before the first photo is in`);
});

// ---- the queue on a slow shared link: a simulation ---------------------------------------------
//
// The wizard's queue (components/intake/IntakeWizard.tsx pump): a photo
// starts when one finishes or a retry is due, transient failures retried
// after 2, 5 and 12 s (lib/intake.ts UPLOAD_RETRY_DELAYS_MS), at most 3
// retries. The link's upload speed is shared evenly by the photos sending;
// the answer comes back a round trip plus a moment after the last byte.

const RETRY_DELAYS = [2000, 5000, 12000];
const ANSWER_MS = 1200; // Slow 4G's 562.5 ms each way, plus the server's work

function simulate({ sizes, rate, pacingNew, dead = null, limitMs = 60 * 60_000 }) {
  const items = sizes.map((size) => ({ size, status: "queued", attempts: 0, sent: 0, try: null, retryAt: 0 }));
  const meter = pacingNew ? new U.LinkMeter() : null;
  const masterTimeout = (bytes) => Math.max(120_000, Math.round(bytes / 64)); // master's lib/intake.ts
  const STEP = 100;
  let active = 0;
  let sentTotal = 0;

  function pump(t) {
    for (;;) {
      const next = items.find((u) => u.status === "queued");
      if (!next) break;
      const slots = pacingNew ? U.uploadSlots(meter.bytesPerSec(t), next.size) : 3;
      if (active >= slots) break;
      active += 1;
      next.status = "uploading";
      next.sent = 0;
      next.try = { started: t, sentAt: null, watch: pacingNew ? new U.UploadWatch(next.size, t) : null };
    }
  }
  function finish(u, verdict, t) {
    active -= 1;
    if (!verdict) {
      u.status = "done";
      u.doneAt = t;
    } else if (u.attempts < RETRY_DELAYS.length && verdict !== "too_slow") {
      u.status = "retrying";
      u.retryAt = t + RETRY_DELAYS[u.attempts];
      u.attempts += 1;
    } else {
      u.status = "failed";
    }
    pump(t);
  }

  let t = 0;
  pump(t);
  while (t < limitMs && !items.every((u) => u.status === "done" || u.status === "failed")) {
    const linkUp = !(dead && t >= dead[0] && t < dead[1]);
    t += STEP;
    // The link's speed, shared evenly by the photos still sending.
    const sending = items.filter((u) => u.status === "uploading" && u.try.sentAt === null);
    const share = linkUp && sending.length ? (rate * STEP) / 1000 / sending.length : 0;
    for (const u of sending) {
      const moved = Math.min(share, u.size - u.sent);
      u.sent += moved;
      sentTotal += moved;
      if (pacingNew && moved > 0) {
        u.try.watch.progress(t, u.sent);
        meter.add(t, moved);
      }
      if (u.sent >= u.size) {
        u.try.sentAt = t;
        if (pacingNew) u.try.watch.allSent(t);
      }
    }
    for (const u of items.filter((x) => x.status === "uploading")) {
      if (u.try.sentAt !== null && t - u.try.sentAt >= ANSWER_MS) {
        finish(u, null, t);
        continue;
      }
      const verdict = pacingNew ? u.try.watch.check(t) : t - u.try.started > masterTimeout(u.size) ? "timeout" : null;
      if (verdict) finish(u, verdict, t);
    }
    for (const u of items.filter((x) => x.status === "retrying" && x.retryAt <= t)) {
      u.status = "queued";
      pump(t);
    }
  }
  const done = items.filter((u) => u.status === "done");
  return {
    done: done.length,
    failed: items.filter((u) => u.status === "failed").length,
    endS: t / 1000,
    lastDoneS: done.length ? Math.max(...done.map((u) => u.doneAt)) / 1000 : null,
    sentMB: sentTotal / 1e6,
    retries: items.reduce((a, u) => a + u.attempts, 0),
  };
}

const PHONE_SET = Array.from({ length: 6 }, () => PHONE_PHOTO);
const MAIN_SET = Array.from({ length: 40 }, () => NORMAL_PHOTO);

check("simulated master: 6 phone photos on Slow 4G -- none arrives, every try cut off (Q3's 0 / 6)", () => {
  assert.ok(U, "lib/uploadPacing.ts is missing (needed by the simulation)");
  const r = simulate({ sizes: PHONE_SET, rate: SLOW_4G_UP, pacingNew: false });
  assert.equal(r.done, 0, `master's flat 120 s: ${r.done} arrived`);
  assert.equal(r.failed, 6);
  assert.ok(r.sentMB > 60, `and about ${Math.round(r.sentMB)} MB of mobile data spent for nothing`);
});

pacing("simulated now: all 6 phone photos arrive on Slow 4G within 8 minutes, nothing sent twice", () => {
  const r = simulate({ sizes: PHONE_SET, rate: SLOW_4G_UP, pacingNew: true });
  assert.equal(r.done, 6, `${r.done} of 6 arrived`);
  assert.equal(r.retries, 0);
  assert.ok(r.lastDoneS < 8 * 60, `all in by ${r.lastDoneS} s`);
  const ideal = (6 * PHONE_PHOTO) / SLOW_4G_UP;
  assert.ok(r.lastDoneS < ideal * 1.1, `within 10% of the link's own ${Math.round(ideal)} s (${r.lastDoneS} s)`);
  assert.ok(Math.abs(r.sentMB - (6 * PHONE_PHOTO) / 1e6) < 0.01, `${r.sentMB.toFixed(2)} MB sent: each photo once`);
});

pacing("simulated now: the 40 normal photos are no slower than master's three at a time", () => {
  const before = simulate({ sizes: MAIN_SET, rate: SLOW_4G_UP, pacingNew: false });
  const after = simulate({ sizes: MAIN_SET, rate: SLOW_4G_UP, pacingNew: true });
  assert.equal(before.done, 40);
  assert.equal(after.done, 40);
  assert.ok(after.lastDoneS <= before.lastDoneS * 1.02, `${after.lastDoneS} s now, ${before.lastDoneS} s before`);
});

pacing("simulated now: a 70 s dead spell mid-way -- the stalled try is sent again and every photo arrives", () => {
  const r = simulate({ sizes: PHONE_SET, rate: SLOW_4G_UP, pacingNew: true, dead: [100_000, 170_000] });
  assert.equal(r.done, 6);
  assert.ok(r.retries >= 1 && r.retries <= 3, `${r.retries} retries`);
});

pacing("simulated now: a link at 2 kB/s -- photos stop at their cap, not sent again by themselves", () => {
  const r = simulate({ sizes: [PHONE_PHOTO], rate: 2_000, pacingNew: true, limitMs: 3 * 60 * 60_000 });
  assert.equal(r.done, 0);
  assert.equal(r.failed, 1);
  assert.equal(r.retries, 0, "too slow: left for the person to Retry");
  assert.ok(r.endS < U.uploadCapMs(PHONE_PHOTO) / 1000 + 5);
});

// ---- the source -------------------------------------------------------------------------------

check("the photo goes as it is: the same form, its own bytes, nothing redrawn or re-encoded", () => {
  const intake = code("../lib/intake.ts");
  const fn = intake.slice(intake.indexOf("export function uploadIntakePhoto("));
  const body = fn.slice(0, fn.indexOf("\n}\n"));
  assert.match(body, /const form = new FormData\(\);\s*form\.append\("file", file, file\.name\);\s*form\.append\("position", String\(position\)\);/);
  assert.match(body, /xhr\.send\(form\);/);
  assert.match(body, /xhr\.open\("POST", `\$\{API_BASE_URL\}\/intake\/\$\{id\}\/photos`\);/);
  assert.match(body, /xhr\.withCredentials = true;/);
  for (const rel of ["../lib/intake.ts", "../lib/uploadPacing.ts", "../components/intake/IntakeWizard.tsx", "../components/intake/UploadStep.tsx"]) {
    assert.doesNotMatch(code(rel), /canvas|toBlob|createImageBitmap|OffscreenCanvas|file\.slice|imageSmoothing|compress/i, rel);
  }
});

check("no flat time box left on the photo upload", () => {
  const intake = code("../lib/intake.ts");
  assert.doesNotMatch(intake, /uploadTimeoutMs|Math\.max\(120_000/);
  assert.match(intake, /new UploadWatch\(file\.size, Date\.now\(\)\)/);
  assert.match(intake, /verdict = watch\.check\(Date\.now\(\)\);\s*if \(verdict\) xhr\.abort\(\);/);
  assert.match(intake, /xhr\.upload\.onprogress = /);
  assert.match(intake, /xhr\.upload\.onload = \(\) => watch\.allSent\(Date\.now\(\)\);/);
  // Signed out mid-upload still tells SessionGuard, as apiFetch does.
  assert.match(intake, /noteSignedOut\(res\)/);
  assert.match(code("../lib/api.ts"), /export async function noteSignedOut\(res: Response\)[\s\S]*?handleSignInProblem\(res, \{\}\)/);
});

check("too slow is not sent again by itself; stalled is, and says so", () => {
  const intake = code("../lib/intake.ts");
  assert.match(intake, /e\.code !== UPLOAD_TOO_SLOW &&/);
  assert.match(intake, /if \(e\.code === UPLOAD_STALLED\) return "Connection stalled";/);
  assert.match(intake, /if \(e\.code === UPLOAD_TOO_SLOW\) return "Connection too slow";/);
});

check("the wizard paces by the measured link and feeds the bar with bytes", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  assert.doesNotMatch(wizard, /UPLOAD_CONCURRENCY/);
  assert.match(wizard, /activeRef\.current >= uploadSlots\(linkMeter\.bytesPerSec\(Date\.now\(\)\), next\.size\)/);
  assert.match(wizard, /onProgress: \(sent, moved\) => \{\s*linkMeter\.add\(Date\.now\(\), moved\);\s*noteSent\(next\.key, sent\);/);
  assert.match(wizard, /patchUpload\(next\.key, \{ status: "uploading", sent: 0 \}\)/);
  // Repainted at most every PROGRESS_PAINT_MS, not on every progress event.
  assert.match(wizard, /if \(progressPaintRef\.current\) return;/);
  const step = code("../components/intake/UploadStep.tsx");
  assert.match(step, /const totals = uploadTotals\(uploads\);/);
  assert.match(step, /const pct = totals\.pct;/);
  // formatBytes never says under 1 KB: nothing sent yet reads "0 KB".
  assert.match(step, /\{totals\.sentBytes > 0 \? formatBytes\(totals\.sentBytes\) : "0 KB"\} of \{formatBytes\(totals\.totalBytes\)\} sent/);
  // measure_speed.py reads this line: "Uploading N / M".
  assert.match(step, /\{inFlight\.length > 0 \? "Uploading" : "Uploaded"\} \{finished\} \/ \{totals\.count\}/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall slow-upload checks passed");
