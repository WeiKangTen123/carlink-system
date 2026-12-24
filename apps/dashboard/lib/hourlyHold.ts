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
 * in. A second refusal holds them all again. */

/** On the tile (a few words). */
export const HOURLY_REASON = "Hourly limit";
/** On the upload chip, readable on a phone (review L4 of PR #148). */
export const HOURLY_LINE = "Hourly limit: try again later";
/** In the tile's tooltip. */
export const HOURLY_MESSAGE =
  "Not sent yet: your account has added the most photos allowed in an hour. Try again later: press Retry, or it is sent by itself after an hour";
/** Under the photos, readable on a phone. */
export const HOURLY_FOOTER =
  "Some photos are waiting: your account has added the most photos allowed in an hour. Try again later: press Retry, or they are sent by themselves after an hour.";
/** How long the hold lasts by itself. The server counts each photo for an
 * hour, and every photo it counted was before the refusal; a minute's
 * margin for the clocks. */
export const HOURLY_HOLD_MS = 61 * 60_000;

type Item = { key: string; status: string; hourly?: boolean; attempts: number; error?: string; reason?: string };

/** Held for the hour (not sent until Retry or the hour is over). */
export function isHeldForHour(u: { status: string; hourly?: boolean }): boolean {
  return u.status === "paused" && Boolean(u.hourly);
}

/** Every photo still waiting -- queued, waiting out an automatic retry, or
 * paused for a slow link -- held for the hour. Photos on their way, in,
 * refused or failed are left as they are. */
export function holdForHour<T extends Item>(items: T[]): T[] {
  return items.map((u) =>
    u.status === "queued" || u.status === "retrying" || (u.status === "paused" && !u.hourly)
      ? ({ ...u, status: "paused", hourly: true, reason: HOURLY_REASON, error: HOURLY_MESSAGE } as T)
      : u
  );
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
