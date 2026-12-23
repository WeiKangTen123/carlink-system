/** Pacing of the New case page's photo uploads (QA-G12-10): when a try is
 * given up, how many photos go up at once, and how far along the bytes are.
 *
 * Before, each try had a flat two minutes (stretched only for files over
 * 7.5 MB) and three went up at once. On a slow phone link (DevTools "Slow
 * 4G": 84 kB/s up) three 4 MB camera photos sharing it need about 147 s
 * each, so every try was cut off at 120 s and started again from zero: 0 of
 * 6 arrived in 16 minutes. Now a try that is still sending bytes is never
 * cut off, and a slow link takes one photo at a time.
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

/** The slowest average a try may keep up: one that is still sending, but
 * slower than this over the whole try, is stopped after uploadCapMs and not
 * sent again by itself (it would only spend more mobile data). */
export const UPLOAD_FLOOR_BYTES_PER_S = 4 * 1024;
/** uploadCapMs is never under this. */
export const UPLOAD_MIN_CAP_MS = 15 * 60_000;

/** The longest one try of a photo this size may take: 15 min, or longer for
 * a big photo (a 4 MB photo: 17 min; 25 MB: 1 h 46 min). */
export function uploadCapMs(bytes: number): number {
  return Math.max(UPLOAD_MIN_CAP_MS, Math.round((bytes / UPLOAD_FLOOR_BYTES_PER_S) * 1000));
}

/** Why a try was given up: no byte for UPLOAD_STALL_MS ("stalled"), no
 * answer UPLOAD_ANSWER_MS after the last byte ("no_answer"), or still
 * sending after uploadCapMs ("too_slow"). */
export type WatchVerdict = "stalled" | "no_answer" | "too_slow";

/** One try of one photo, timed by its bytes rather than by a flat clock.
 * Times are ms (Date.now() in the browser; any clock in the tests). */
export class UploadWatch {
  readonly bytes: number;
  private readonly startedAt: number;
  private lastMoveAt: number;
  private loaded = 0;
  private sentAt: number | null = null;

  constructor(bytes: number, now: number) {
    this.bytes = bytes;
    this.startedAt = now;
    this.lastMoveAt = now;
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
  check(now: number): WatchVerdict | null {
    if (this.sentAt !== null) return now - this.sentAt > UPLOAD_ANSWER_MS ? "no_answer" : null;
    if (now - this.lastMoveAt > UPLOAD_STALL_MS) return "stalled";
    if (now - this.startedAt > uploadCapMs(this.bytes)) return "too_slow";
    return null;
  }
}

/** Photos sent at once on a link fast enough: as many as before, which
 * keeps a case of normal-size photos moving. */
export const UPLOAD_SLOTS_FAST = 3;
/** On a slow link: one at a time, so each photo arrives in turn (and a
 * dropped connection loses one half-sent photo, not three). */
export const UPLOAD_SLOTS_SLOW = 1;
/** "Slow": the next photo would take longer than this with the whole link
 * to itself. A 4 MB camera photo on Slow 4G: about 49 s (slow); a 0.45 MB
 * photo there: about 5 s (fast). */
export const SLOW_PHOTO_MS = 20_000;

/** How many uploads may run at once before the next one, of nextBytes,
 * starts. The link's speed unknown (nothing measured yet): as before, 3. */
export function uploadSlots(linkBytesPerSec: number | null, nextBytes: number): number {
  if (!linkBytesPerSec || linkBytesPerSec <= 0) return UPLOAD_SLOTS_FAST;
  return (nextBytes / linkBytesPerSec) * 1000 > SLOW_PHOTO_MS ? UPLOAD_SLOTS_SLOW : UPLOAD_SLOTS_FAST;
}

/** The upload link's speed: bytes sent by every upload together over the
 * last windowMs. Keeps its last estimate while nothing is being sent (the
 * next batch of photos starts from it). */
export class LinkMeter {
  private readonly windowMs: number;
  /** Fewer ms of sending than this measure nothing yet. */
  private readonly minSpanMs: number;
  private samples: { at: number; bytes: number }[] = [];
  private since: number | null = null;
  private last: number | null = null;

  constructor(windowMs = 10_000, minSpanMs = 3_000) {
    this.windowMs = windowMs;
    this.minSpanMs = minSpanMs;
  }

  add(now: number, bytes: number): void {
    if (bytes <= 0) return;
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

  private drop(now: number): void {
    const from = now - this.windowMs;
    while (this.samples.length && this.samples[0].at <= from) this.samples.shift();
  }
}

/** What the progress bar shows: photos finished, and bytes sent of all the
 * photos taken (refused files left out). A photo now uploading counts the
 * bytes of its current try; one waiting to retry, none (it starts again). */
export function uploadTotals(items: { status: string; size: number; sent?: number }[]): {
  finished: number;
  count: number;
  sentBytes: number;
  totalBytes: number;
  pct: number;
} {
  let finished = 0;
  let count = 0;
  let sentBytes = 0;
  let totalBytes = 0;
  for (const u of items) {
    if (u.status === "rejected") continue;
    count += 1;
    totalBytes += u.size;
    if (u.status === "done" || u.status === "duplicate") {
      finished += 1;
      sentBytes += u.size;
    } else if (u.status === "uploading") {
      sentBytes += Math.min(u.size, Math.max(0, u.sent ?? 0));
    }
  }
  // Floor: 100% only once every byte is in; by count if every file is empty.
  const pct = totalBytes > 0 ? Math.floor((100 * sentBytes) / totalBytes) : count ? Math.floor((100 * finished) / count) : 0;
  return { finished, count, sentBytes, totalBytes, pct };
}
