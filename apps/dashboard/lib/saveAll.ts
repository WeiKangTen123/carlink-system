/** Save all's loop (lib/caseState.ts saveAll; owner 26 Nov 2026), kept
 * apart from React so scripts/check-friction.mjs can run it with fake
 * savers: the order, a refusal, a throw, a missing saver, a busy tab and
 * a section Save all must not save (review H1, 29 Nov 2026). */

/** What a tab's own Save answers: true saved, false refused (the tab's
 * status carries why), "busy" another save, Fill prices or Confirm prices
 * of that tab is running (nothing was sent). */
export type SaveOutcome = boolean | "busy";

/** A tab's own Save, as Save all runs it. refresh: false while Save all
 * saves several. */
export type SectionSaver = (opts?: { refresh?: boolean }) => Promise<SaveOutcome>;

/** What Save all did: the sections that weren't saved. */
export type SaveAllResult<S extends string = string> = { ok: boolean; failed: S[] };

/** Said when Annex A has unsaved lines and the server rebuilt it under
 * them (a part changed on tab 1): Save all leaves it, and so does the
 * Annex A save when the server says the same (409 annex_a_changed; the API
 * words it the same in api/parts.py). */
export const ANNEX_A_CHANGED =
  "Annex A changed after a part change (or elsewhere) while you had unsaved lines, so it wasn't saved: open Annex A to review. Save again to keep your lines, or discard them to see the new rows.";

/** Said when a section with changes has no Save to run (its tab was never
 * opened, which typing there would have done). */
export const NO_SAVER = "This tab couldn't be saved from here: open it and use its Save button.";

/** Said when a tab was busy with something of its own. */
export function busyText(title: string): string {
  return `${title} was busy (a save, Fill prices or Confirm prices was running), so it wasn't saved. Try again in a moment.`;
}

/** Said when a tab's Save threw (the connection dropped mid-way). */
export const SAVE_THREW = "Couldn't reach the server. Check the connection and try again.";

export type SaveAllDeps<S extends string> = {
  /** The tab's own Save, looked up each time: a save re-renders the tabs,
   * which hand theirs in again with the latest draft. */
  saverOf: (section: S) => SectionSaver | undefined;
  /** Why this section must not be saved by Save all, or null. */
  blocked: (section: S) => string | null;
  /** Puts a reason on the section (its tab and the bar show it). */
  setError: (section: S, message: string) => void;
  /** "Cover page", "Annex A": for the busy line. */
  titleOf: (section: S) => string;
};

/** Saves each section of `todo` in that order with its own Save, never
 * stopping at a refusal: each keeps its own reason. Nothing is sent for a
 * blocked section, one without a Save, or one whose Save says busy. */
export async function runSaveAll<S extends string>(todo: readonly S[], deps: SaveAllDeps<S>): Promise<SaveAllResult<S>> {
  const failed: S[] = [];
  for (const section of todo) {
    const why = deps.blocked(section);
    if (why) {
      deps.setError(section, why);
      failed.push(section);
      continue;
    }
    const save = deps.saverOf(section);
    if (!save) {
      deps.setError(section, NO_SAVER);
      failed.push(section);
      continue;
    }
    let outcome: SaveOutcome = false;
    try {
      outcome = await save({ refresh: false });
    } catch {
      deps.setError(section, SAVE_THREW);
      failed.push(section);
      continue;
    }
    if (outcome === "busy") deps.setError(section, busyText(deps.titleOf(section)));
    if (outcome !== true) failed.push(section);
  }
  return { ok: failed.length === 0, failed };
}
