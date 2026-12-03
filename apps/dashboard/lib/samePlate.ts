/** The duplicate-plate warning's rules (components/SamePlateWarning.tsx),
 * kept apart so scripts/check-friction.mjs can test them. */

/** The plate as compared: its letters and digits only, upper case --
 * the API's one rule (main.py _plate_key, review L1): "tst 1001-a",
 * "TST.1001A" and "TST 1001-A" with a non-breaking space or an en dash
 * are all TST1001A. */
export function plateKey(plate: string | null | undefined): string {
  return (plate || "").toUpperCase().replace(/[^\p{L}\p{N}]/gu, "");
}

/** Fewer characters than this: not checked (the API answers none too). */
export const MIN_PLATE_CHARS = 3;

/** "Draft, not filed yet", "Not signed off", "Signed off". */
export function samePlateStatus(c: { status: string; signed_off: boolean }): string {
  if (c.signed_off) return "Signed off";
  if (c.status === "intake") return "Draft, not filed yet";
  return "Not signed off";
}
