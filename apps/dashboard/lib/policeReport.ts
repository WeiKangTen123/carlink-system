/** "Reported to police": Yes, No or Not known (owner decision c9, 20 Dec
 * 2026), Not known by default. The same rules as the API's
 * app/reports/schema.py police_answer / police_answer_of / police_fields:
 *  - reported_to_police stays the boolean it always was, meaning Yes: true
 *    is Yes, and false (the default, what a case holds when nobody said)
 *    is Not known -- a default false was never a recorded "No";
 *  - a person's No is false plus said_no: true. Code from before it reads
 *    that as Not known, never as Yes (a rollback is safe);
 *  - a Yes wins over a said_no left beside it.
 * Read a case's answer with policeSectionAnswer / casePoliceAnswer, and
 * save one with policeFields (it sends said_no false for Yes and Not
 * known, so a stored No is cleared). */

export const POLICE_YES = "Yes";
export const POLICE_NO = "No";
export const POLICE_NOT_KNOWN = "Not known";
export type PoliceAnswer = typeof POLICE_YES | typeof POLICE_NO | typeof POLICE_NOT_KNOWN;
/** The answers in the order a form offers them: the default first. */
export const POLICE_ANSWERS: readonly PoliceAnswer[] = [POLICE_NOT_KNOWN, POLICE_YES, POLICE_NO];

// What the API's bool took as true before ("on", "1", "t"), "ya" too.
const YES_WORDS = new Set(["yes", "y", "true", "ya", "on", "1", "t"]);
const NO_WORDS = new Set(["no", "n", "tidak"]);

/** One sent value (a form's choice, a tick box) as Yes / No / Not known:
 * true, 1 and "yes" -> Yes, "no" -> No, false, 0, null, missing or
 * anything else -> Not known. */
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

type PoliceSection = { reported_to_police?: unknown; said_no?: unknown } | null | undefined;

/** A stored police_report's answer: Yes when reported_to_police says so;
 * a word stored there ("No", "Not known") is the answer itself; else No
 * when said_no is true, else Not known. */
export function policeSectionAnswer(police: PoliceSection): PoliceAnswer {
  const value = police?.reported_to_police;
  const answer = policeAnswer(value);
  if (answer === POLICE_YES || typeof value === "string") return answer;
  return police?.said_no === true ? POLICE_NO : POLICE_NOT_KNOWN;
}

/** The fields to save for an answer (or anything policeAnswer reads):
 * Yes {true, said_no false}, No {false, said_no true}, Not known {false,
 * said_no false}. */
export function policeFields(value: unknown): { reported_to_police: boolean; said_no: boolean } {
  const answer = value === POLICE_YES || value === POLICE_NO || value === POLICE_NOT_KNOWN ? value : policeAnswer(value);
  return { reported_to_police: answer === POLICE_YES, said_no: answer === POLICE_NO };
}

/** A case's answer as the Case record has always shown it: Yes when the
 * police section says so or the older flat reported_to_authorities flag
 * is set (cases from before the police section was filled in), else the
 * police section's own answer. */
export function casePoliceAnswer(data: {
  police_report?: PoliceSection;
  reported_to_authorities?: unknown;
} | null | undefined): PoliceAnswer {
  const answer = policeSectionAnswer(data?.police_report);
  return answer === POLICE_NOT_KNOWN && data?.reported_to_authorities === true ? POLICE_YES : answer;
}
