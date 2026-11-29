/** The duplicate-plate warning's rules (components/SamePlateWarning.tsx),
 * kept apart so scripts/check-friction.mjs can test them. */

/** The plate as compared (upper case, no spaces or hyphens), as the API's
 * GET /reports/same-plate does ("slk 3063-z" is SLK3063Z). */
export function plateKey(plate: string | null | undefined): string {
  return (plate || "").replace(/[\s-]+/g, "").toUpperCase();
}

/** Fewer characters than this: not checked (the API answers none too). */
export const MIN_PLATE_CHARS = 3;

/** "Draft, not filed yet", "Not signed off", "Signed off". */
export function samePlateStatus(c: { status: string; signed_off: boolean }): string {
  if (c.signed_off) return "Signed off";
  if (c.status === "intake") return "Draft, not filed yet";
  return "Not signed off";
}
