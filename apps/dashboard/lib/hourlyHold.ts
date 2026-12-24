/** New Intake and the hourly photo limit of an account without staff access
 * (429 rate_limited: apps/bot-service app/api/intake.py upload_intake_photo,
 * system check S-M2).
 *
 * Once one photo is refused for the hour, the wizard sends nothing more
 * (review M2 of PR #148): every photo still waiting is held -- kept, with
 * the status "paused" so the leave warning and Save & exit stay on, and
 * marked `hourly` so the slow-link wakes and probes (lib/uploadPacing.ts)
 * never send it. The hold ends when the person presses Retry, or by itself
 * after HOURLY_HOLD_MS; then one photo goes first, and the rest once it is
 * in. A second refusal holds them all again. The person can also remove the
 * held photos at once and carry on with the photos already in (review
 * R2-M1 of PR #148). */

import { isUnsent } from "./uploadPacing";

/** On the tile (a few words). */
export const HOURLY_REASON = "Hourly limit";
/** On the upload chip, readable on a phone (review L4 of PR #148). */
export const HOURLY_LINE = "Hourly limit: try again later";
/** In the tile's tooltip. */
export const HOURLY_MESSAGE =
  "Not sent yet: your account has added the most photos allowed in an hour. Try again later: press Retry, or it is sent by itself after an hour";
/** Under the photos, readable on a phone. */
export const HOURLY_FOOTER =
  "Some photos are waiting: your account has added the most photos allowed in an hour. Try again later: press Retry, or they are sent by themselves after an hour. Or remove them to carry on with the photos already in.";

/** On the last step (File case), while only held photos are not in yet. */
export function hourlyStepLine(n: number): string {
  const photos = n === 1 ? "1 photo is" : `${n} photos are`;
  return `Hourly limit: ${photos} waiting. Try again later, or go back to Photos and remove ${n === 1 ? "it" : "them"} to file the case now.`;
}

/** How long the hold lasts by itself. The server counts each photo for an
 * hour, and every photo it counted was before the refusal; a minute's
 * margin for the clocks. */
export const HOURLY_HOLD_MS = 61 * 60_000;

type Item = { key: string; status: string; hourly?: boolean; attempts: number; error?: string; reason?: string };

/** Held for the hour (not sent until Retry or the hour is over). */
export function isHeldForHour(u: { status: string; hourly?: boolean }): boolean {
  return u.status === "paused" && Boolean(u.hourly);
}

function held<T extends Item>(u: T): T {
  return { ...u, status: "paused", hourly: true, attempts: 0, reason: HOURLY_REASON, error: HOURLY_MESSAGE } as T;
}

/** Every photo still waiting -- queued, waiting out an automatic retry, or
 * paused for a slow link -- held for the hour. Photos on their way, in,
 * refused or failed are left as they are. */
export function holdForHour<T extends Item>(items: T[]): T[] {
  return items.map((u) => (u.status === "queued" || u.status === "retrying" || (u.status === "paused" && !u.hourly) ? held(u) : u));
}

/** These photos (failed or paused ones the person retried while the hour's
 * hold is on) wait with the held ones, so one photo still goes first
 * (review R2-L2 of PR #148). */
export function holdThese<T extends Item>(items: T[], keys: Set<string>): T[] {
  return items.map((u) => (keys.has(u.key) ? held(u) : u));
}

/** How many photos are held for the hour when they are the only photos
 * not in yet, else 0: then step 4 says why it can't file the case (review
 * R2-M1 of PR #148). */
export function heldOnlyCount(items: { status: string; hourly?: boolean }[]): number {
  const unsent = items.filter((u) => isUnsent(u.status));
  return unsent.length > 0 && unsent.every(isHeldForHour) ? unsent.length : 0;
}

/** "Remove these": every held photo dropped, so the person can carry on
 * with the photos already in (review R2-M1 of PR #148). Others are left as
 * they are. */
export function dropHeld<T extends Item>(items: T[]): T[] {
  return items.filter((u) => !isHeldForHour(u));
}

function back<T extends Item>(u: T): T {
  return { ...u, status: "queued", hourly: false, attempts: 0, error: undefined, reason: undefined } as T;
}

/** The hold lifted: one held photo goes first -- `key`, the one the person
 * pressed Retry on, else the first held -- and the others stay held until
 * it is in. `first` is that photo's key, null when none is held. */
export function releaseOne<T extends Item>(items: T[], key?: string): { items: T[]; first: string | null } {
  const pick = items.find((u) => isHeldForHour(u) && (key === undefined || u.key === key)) ?? items.find(isHeldForHour);
  if (!pick) return { items, first: null };
  return { items: items.map((u) => (u.key === pick.key ? back(u) : u)), first: pick.key };
}

/** The photo sent first is in (or was answered for another reason than the
 * hour): the others go too. */
export function releaseAll<T extends Item>(items: T[]): T[] {
  return items.map((u) => (isHeldForHour(u) ? back(u) : u));
}
