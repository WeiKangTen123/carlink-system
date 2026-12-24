/** Pacing of the New case page's photo uploads (QA-G12-10): when a try is
 * given up, how many photos go up at once, and how far along the bytes are.
 *
 * Before, each try had a flat two minutes (stretched only for files over
 * 7.5 MB) and three went up at once. On a slow phone link (DevTools "Slow
 * 4G": 84 kB/s up) three 4 MB camera photos sharing it need about 147 s
 * each, so every try was cut off at 120 s and started again from zero: 0 of
 * 6 arrived in 16 minutes. Now a try that is still sending bytes is never
 * cut off for being slow while the link itself is fast enough, and a slow
 * link takes one photo at a time.
 *
 * Pure (no browser APIs, no imports) so scripts/check-slow-upload.mjs can
 * test it. Nothing here touches the photo: it is sent as it is. */

/** A try is given up when no byte has gone for this long. nginx closes a
 * request whose body pauses for 60 s too (client_body_timeout, default), so
 * waiting longer could not help. */
export const UPLOAD_STALL_MS = 60_000;

/** Once every byte is sent, how long the server may take to answer (it
 * checks the photo and makes its thumbnail): the two minutes the whole try
 * had before. */
export const UPLOAD_ANSWER_MS = 120_000;

/** The slowest link a photo is sent over: under this (all photos together),
 * a 4 MB photo would take over 17 minutes even with the link to itself. */
export const UPLOAD_FLOOR_BYTES_PER_S = 4 * 1024;
/** uploadCapMs is never under this. */
export const UPLOAD_MIN_CAP_MS = 15 * 60_000;

/** The longest a photo this size may take with the whole link to itself: 15
 * min, or longer for a big photo (4 MB: 17 min; 25 MB: 1 h 46 min). */
export function uploadCapMs(bytes: number): number {
  return Math.max(UPLOAD_MIN_CAP_MS, Math.round((bytes / UPLOAD_FLOOR_BYTES_PER_S) * 1000));
}

/** "Too slow" is judged only once a try has run this long, from the link's
 * average over the whole try: long enough that a dip (a lift, a tunnel)
 * doesn't count, short enough that a hopeless link spends little data. */
export const UPLOAD_JUDGE_MS = 3 * 60_000;

/** A probe (a paused photo tried by itself, to see whether the link is
 * better) is judged sooner: from UPLOAD_PROBE_JUDGE_MS, on the link's
 * average since UPLOAD_PROBE_BASE_MS into the try (after the first burst the
 * browser hands to the socket at once). A link still hopeless then costs
 * well under a minute of it, not three (review R3-L2). */
export const UPLOAD_PROBE_JUDGE_MS = 45_000;
export const UPLOAD_PROBE_BASE_MS = 10_000;

/** Checks run about every second. A gap longer than this between two means
 * the tab was frozen or throttled (a phone's screen locked, another app in
 * front): the first check after it judges nothing, so progress the browser
 * queued meanwhile lands first. If no progress landed during the gap (a
 * frozen tab), the gap is also left out of the link's average; a throttled
 * tab whose bytes kept flowing keeps it in (review R2-L4). */
export const UPLOAD_WAKE_GAP_MS = 5_000;

/** Why a try was given up: no byte for UPLOAD_STALL_MS ("stalled"), no
 * answer UPLOAD_ANSWER_MS after the last byte ("no_answer"), or the link
 * itself (every photo together) too slow for this photo ("too_slow"). */
export type WatchVerdict = "stalled" | "no_answer" | "too_slow";

/** One try of one photo, timed by its bytes rather than by a flat clock.
 * Times are ms (Date.now() in the browser; any clock in the tests).
 *
 * linkTotal (constructor and check): LinkMeter.total, the bytes every
 * upload has sent. Given, "too slow" is judged on the link as a whole, so
 * photos sharing it are never dropped for their share (review M1); left
 * out, on this try's own bytes. */
export class UploadWatch {
  readonly bytes: number;
  private readonly startedAt: number;
  private readonly linkAtStart: number | null;
  private lastMoveAt: number;
  private lastCheckAt: number;
  private skippedCheck = false;
  private frozenMs = 0;
  private loaded = 0;
  private sentAt: number | null = null;
  private readonly probe: boolean;
  private base: { ran: number; sent: number } | null = null;
  /** The link's average (bytes a second) when the try was judged too slow. */
  tooSlowRate: number | null = null;

  constructor(bytes: number, now: number, linkTotal: number | null = null, probe = false) {
    this.bytes = bytes;
    this.startedAt = now;
    this.lastMoveAt = now;
    this.lastCheckAt = now;
    this.linkAtStart = linkTotal;
    this.probe = probe;
  }

  /** Bytes sent so far (the browser's upload progress, `loaded`). Returns
   * how many are new since the last call (0 if none). */
  progress(now: number, loaded: number): number {
    const moved = loaded - this.loaded;
    if (moved <= 0) return 0;
    this.loaded = loaded;
    this.lastMoveAt = now;
    return moved;
  }

  /** Every byte is sent; now the server's answer is awaited. */
  allSent(now: number): void {
    this.sentAt ??= now;
    this.lastMoveAt = now;
  }

  /** Null while the try may go on, else why it should be given up. */
  check(now: number, linkTotal: number | null = null): WatchVerdict | null {
    const previous = this.lastCheckAt;
    const gap = now - previous;
    this.lastCheckAt = now;
    if (gap > UPLOAD_WAKE_GAP_MS && !this.skippedCheck) {
      this.skippedCheck = true; // just woken: judge at the next check (review L2)
      if (this.lastMoveAt <= previous) this.frozenMs += gap;
      return null;
    }
    this.skippedCheck = false;
    if (this.sentAt !== null) return now - this.sentAt > UPLOAD_ANSWER_MS ? "no_answer" : null;
    if (now - this.lastMoveAt > UPLOAD_STALL_MS) return "stalled";
    const ran = now - this.startedAt - this.frozenMs;
    const sent = this.linkAtStart !== null && linkTotal !== null ? linkTotal - this.linkAtStart : this.loaded;
    if (this.probe) {
      if (this.base === null && ran >= UPLOAD_PROBE_BASE_MS) this.base = { ran, sent };
      if (this.base !== null && ran >= UPLOAD_PROBE_JUDGE_MS && this.tooSlowAt((sent - this.base.sent) / (ran - this.base.ran))) {
        return "too_slow";
      }
    }
    if (ran >= UPLOAD_JUDGE_MS && this.tooSlowAt(sent / ran)) return "too_slow";
    return null;
  }

  /** At this link rate (bytes a ms), this photo alone would take longer
   * than its cap (for a 4 MB photo, under UPLOAD_FLOOR_BYTES_PER_S), and the
   * rest of it would not arrive within UPLOAD_JUDGE_MS even so: a photo
   * nearly sent is let finish (review R2-L1). */
  private tooSlowAt(perMs: number): boolean {
    const restMs = perMs > 0 ? (this.bytes - this.loaded) / perMs : Infinity;
    if (perMs * uploadCapMs(this.bytes) >= this.bytes || restMs <= UPLOAD_JUDGE_MS) return false;
    this.tooSlowRate = perMs * 1000;
    return true;
  }
}

/** Photos sent at once on a link fast enough: as many as before, which
 * keeps a case of normal-size photos moving. Never more in flight. */
export const UPLOAD_SLOTS_FAST = 3;
/** On a slow link: one at a time, so each photo arrives in turn (and a
 * dropped connection loses one half-sent photo, not three). */
export const UPLOAD_SLOTS_SLOW = 1;
/** "Slow": the next photo would take longer than this with the whole link
 * to itself. A 4 MB camera photo on Slow 4G: about 49 s (slow); a 0.45 MB
 * photo there: about 5 s (fast). */
export const SLOW_PHOTO_MS = 20_000;

/** How many photos may be sending at once before the next one, of
 * nextBytes, starts. The link's speed unknown (nothing measured yet, the
 * first 3 s of a page's uploads): 1, so a link that is slow, or turns slow,
 * is never shared by photos started together (review R2-L1); the wizard
 * looks again as soon as the speed is measured, and a fast link then takes
 * 3 as before. */
export function uploadSlots(linkBytesPerSec: number | null, nextBytes: number): number {
  if (!linkBytesPerSec || linkBytesPerSec <= 0) return UPLOAD_SLOTS_SLOW;
  return (nextBytes / linkBytesPerSec) * 1000 > SLOW_PHOTO_MS ? UPLOAD_SLOTS_SLOW : UPLOAD_SLOTS_FAST;
}

/** Whether the upload queue may start its next photo now (the wizard's
 * pump, and the queue simulation in check-slow-upload.mjs). active: tries in
 * flight; sending: those still sending bytes (the rest wait for the
 * server's answer). One at a time counts only the photos still sending, so
 * the next starts as soon as the last byte of the current one has gone
 * (review L5). Three at a time is as before: at most 3 in flight. */
export function mayStartUpload(q: { active: number; sending: number; linkBytesPerSec: number | null; nextBytes: number }): boolean {
  if (q.active >= UPLOAD_SLOTS_FAST) return false;
  return q.sending < uploadSlots(q.linkBytesPerSec, q.nextBytes);
}

/** Upload statuses of photos not yet in: the page must not be left, and
 * the case not processed, while any photo is in one (paused included:
 * review R2-M1). */
const UNSENT = new Set(["queued", "uploading", "retrying", "paused"]);
export function isUnsent(status: string): boolean {
  return UNSENT.has(status);
}

/** Paused photos (the link too slow for them) are tried again by
 * themselves: one photo first (a probe), the rest once it is in. When: the
 * browser goes online, the connection type changes, the tab is shown again
 * (each not within wakeGapMs of the pause), and once AUTO_RESUME_MS after a
 * pause unless a wake came first (review R2-M1). A probe on a link still
 * under 4 KB/s costs under a minute of it (UPLOAD_PROBE_JUDGE_MS). */
export const AUTO_RESUME_MS = 5 * 60_000;
export const AUTO_RESUME_GAP_MS = 60_000;
export const AUTO_RESUME_MAX_GAP_MS = 15 * 60_000;

/** How long after a pause a wake may start a probe: 1 min, then 2, 4, 8
 * and at most 15 min after each probe in a row that did not get its photo
 * in, so frequent wakes on a hopeless link spend little data (review
 * R3-L2). Back to 1 min once a photo arrives or the person presses Resume,
 * Retry or adds photos. */
export function wakeGapMs(failedProbes: number): number {
  return Math.min(AUTO_RESUME_MAX_GAP_MS, AUTO_RESUME_GAP_MS * 2 ** Math.max(0, failedProbes));
}

/** Whether the link's average (LinkMeter.averageBytesPerSec) is too slow for
 * a photo of nextBytes: what UploadWatch would give up as "too slow" (for a 4
 * MB photo, under UPLOAD_FLOOR_BYTES_PER_S). The queue then starts no more
 * photos, rather than spend data on each to find out (review M2). Unknown
 * (null): not too slow. */
export function linkTooSlowFor(avgBytesPerSec: number | null, nextBytes: number): boolean {
  return avgBytesPerSec !== null && (avgBytesPerSec * uploadCapMs(nextBytes)) / 1000 < nextBytes;
}

/** The upload link's speed: bytes sent by every upload together over the
 * last windowMs. Keeps its last estimate while nothing is being sent (the
 * next batch of photos starts from it). `total`: every byte ever added.
 * averageBytesPerSec: the average over the current spell of sending, judged
 * like a try's "too slow". */
export class LinkMeter {
  private readonly windowMs: number;
  /** Fewer ms of sending than this measure nothing yet. */
  private readonly minSpanMs: number;
  private samples: { at: number; bytes: number }[] = [];
  private since: number | null = null;
  private last: number | null = null;
  private sum = 0;
  private spellStart: number | null = null;
  private spellBytes = 0;
  private lastAt: number | null = null;

  constructor(windowMs = 10_000, minSpanMs = 3_000) {
    this.windowMs = windowMs;
    this.minSpanMs = minSpanMs;
  }

  get total(): number {
    return this.sum;
  }

  add(now: number, bytes: number): void {
    if (bytes <= 0) return;
    this.sum += bytes;
    if (this.spellStart === null || this.lastAt === null || now - this.lastAt > UPLOAD_STALL_MS) {
      this.spellStart = now; // a new spell: the first byte, or after a stall
      this.spellBytes = 0;
    }
    this.spellBytes += bytes;
    this.lastAt = now;
    this.drop(now);
    if (!this.samples.length) this.since = now; // sending (again) after a pause
    this.samples.push({ at: now, bytes });
  }

  /** Bytes a second, or null before anything has been measured. */
  bytesPerSec(now: number): number | null {
    this.drop(now);
    if (!this.samples.length || this.since === null) return this.last;
    const span = now - Math.max(this.since, now - this.windowMs);
    if (span < this.minSpanMs) return this.last;
    this.last = (this.samples.reduce((sum, s) => sum + s.bytes, 0) * 1000) / span;
    return this.last;
  }

  /** Bytes a second over the current spell of sending (since the first
   * byte, a stall of UPLOAD_STALL_MS or restartAverage), once that spell is
   * UPLOAD_JUDGE_MS long and still going; else null. */
  averageBytesPerSec(now: number): number | null {
    if (this.spellStart === null || this.lastAt === null || now - this.lastAt > UPLOAD_STALL_MS) return null;
    const span = this.lastAt - this.spellStart;
    return span >= UPLOAD_JUDGE_MS ? (this.spellBytes * 1000) / span : null;
  }

  /** Forget the spell's average (the person pressed Retry, perhaps on a
   * better connection): the next bytes start a new one. */
  restartAverage(): void {
    this.spellStart = null;
    this.spellBytes = 0;
  }

  private drop(now: number): void {
    const from = now - this.windowMs;
    while (this.samples.length && this.samples[0].at <= from) this.samples.shift();
  }
}

/** What the progress bar shows: photos finished, and bytes sent of all the
 * photos taken (refused files left out). A photo now uploading counts the
 * bytes of its current try, at most all but one until the server has
 * answered (the browser counts the form's own bytes too, review L6); one
 * waiting to retry, none (it starts again). waiting: photos fully sent whose
 * answer is awaited; sending: photos still sending. A paused photo counts
 * in `count`, with no bytes. */
export function uploadTotals(items: { status: string; size: number; sent?: number; waiting?: boolean }[]): {
  finished: number;
  count: number;
  sentBytes: number;
  totalBytes: number;
  pct: number;
  sending: number;
  waiting: number;
} {
  let finished = 0;
  let count = 0;
  let sentBytes = 0;
  let totalBytes = 0;
  let sending = 0;
  let waiting = 0;
  for (const u of items) {
    if (u.status === "rejected") continue;
    count += 1;
    totalBytes += u.size;
    if (u.status === "done" || u.status === "duplicate") {
      finished += 1;
      sentBytes += u.size;
    } else if (u.status === "uploading") {
      sentBytes += Math.min(Math.max(0, u.size - 1), Math.max(0, u.sent ?? 0));
      if (u.waiting) waiting += 1;
      else sending += 1;
    }
  }
  // Floor: 100% only once every photo is in; by count if every file is empty.
  const pct = totalBytes > 0 ? Math.floor((100 * sentBytes) / totalBytes) : count ? Math.floor((100 * finished) / count) : 0;
  return { finished, count, sentBytes, totalBytes, pct, sending, waiting };
}
