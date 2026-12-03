import type { AiLastRead } from "./api";

/**
 * Tab 1's line about the last AI read (GET /reports/{id}'s ai_last_read),
 * before the parts counts: "AI read 14 of 41 photos on 27 Feb 10:16 (48 s)."
 *
 * C3: a reading whose overall read failed because Google was busy, its parts
 * list from the area reads alone (`fallback`: bot-service runs.last_read).
 * That reading sent no photo to the overall read, so "AI read 0 of 41 photos"
 * would look like nothing was read: the line says what happened instead, in
 * the review step's words (the vehicle facts and the description were not
 * read this time).
 *
 * `when` is the reading's time as the page shows it.
 */
export function lastReadText(lastRead: AiLastRead, when: string): string {
  const took = typeof lastRead.seconds === "number" ? ` (${Math.round(lastRead.seconds)} s)` : "";
  if (lastRead.fallback) {
    return (
      `AI read on ${when}${took} from the area reads only: Google was busy for the overall read, ` +
      "so the vehicle facts and the description were not read this time."
    );
  }
  const total = `${lastRead.photos_total} photo${lastRead.photos_total === 1 ? "" : "s"}`;
  return `AI read ${lastRead.photos_read} of ${total} on ${when}${took}.`;
}
