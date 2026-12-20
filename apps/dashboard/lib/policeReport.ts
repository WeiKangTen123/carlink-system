/** "Reported to police": Yes, No or Not known (owner decision c9, 20 Dec
 * 2026), Not known by default. Read the stored value only through these
 * helpers -- the same rules as the API's app/reports/schema.py
 * police_answer / police_value:
 *  - stored as it always was, so every case on file reads as before: true
 *    is Yes, and false (the default, what a case holds when nobody said)
 *    is Not known -- a default false was never a recorded "No";
 *  - a person's No is the one new stored value, the string "No";
 *  - anything else sent or stored ("yes", null, missing...) is read the
 *    tolerant way below, never a failed save.
 * Careful: "No" is a non-empty string, so never test the stored value for
 * truth (`if (police.reported_to_police)`): ask policeAnswer(). */

export const POLICE_YES = "Yes";
export const POLICE_NO = "No";
export const POLICE_NOT_KNOWN = "Not known";
export type PoliceAnswer = typeof POLICE_YES | typeof POLICE_NO | typeof POLICE_NOT_KNOWN;
/** The answers in the order a form offers them: the default first. */
export const POLICE_ANSWERS: readonly PoliceAnswer[] = [POLICE_NOT_KNOWN, POLICE_YES, POLICE_NO];
/** How it is stored: true (Yes), "No" (No), false (Not known). */
export type PoliceStored = boolean | typeof POLICE_NO;

// What the API's bool took as true before ("on", "1", "t"), "ya" too.
const YES_WORDS = new Set(["yes", "y", "true", "ya", "on", "1", "t"]);
const NO_WORDS = new Set(["no", "n", "tidak"]);

/** A stored or sent value as Yes / No / Not known: true, 1 and "yes" ->
 * Yes, "no" -> No, false, 0, null, missing or anything else -> Not known. */
export function policeAnswer(value: unknown): PoliceAnswer {
  if (typeof value === "boolean") return value ? POLICE_YES : POLICE_NOT_KNOWN;
  if (typeof value === "number") return value === 1 ? POLICE_YES : POLICE_NOT_KNOWN;
  if (typeof value === "string") {
    const word = value.trim().replace(/\s+/g, " ").toLowerCase();
    if (YES_WORDS.has(word)) return POLICE_YES;
    if (NO_WORDS.has(word)) return POLICE_NO;
  }
  return POLICE_NOT_KNOWN;
}

/** The value to store for an answer (or anything policeAnswer reads). */
export function policeStored(value: unknown): PoliceStored {
  const answer = policeAnswer(value);
  return answer === POLICE_YES ? true : answer === POLICE_NO ? POLICE_NO : false;
}

/** A case's answer as the Case record has always shown it: Yes when the
 * police section says so or the older flat reported_to_authorities flag
 * is set (cases from before the police section was filled in), else the
 * police section's own answer. */
export function casePoliceAnswer(data: {
  police_report?: { reported_to_police?: unknown } | null;
  reported_to_authorities?: unknown;
} | null | undefined): PoliceAnswer {
  const answer = policeAnswer(data?.police_report?.reported_to_police);
  return answer === POLICE_NOT_KNOWN && data?.reported_to_authorities === true ? POLICE_YES : answer;
}
