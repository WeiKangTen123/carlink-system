/** Annex A's draft and the server table it was started on (reviews of 29
 * Nov 2026, H1), kept apart from React so scripts/check-friction.mjs can
 * run the rules with fakes.
 *
 * - The draft's OWN starting table (annexADraftBase): the server's table at
 *   the moment the person first edited Annex A. Kept until the draft is
 *   saved, discarded, or the person keeps their lines over a newer table.
 *   Every Annex A save sends it as `base`, so ANY server change since they
 *   started -- a part change on tab 1, Fill prices, someone else -- is
 *   refused by the API (409 annex_a_changed) rather than written over.
 * - The "changed under your draft" flag is sticky: set when the server's
 *   table moves away from the draft's starting table (or the API says it
 *   did), and cleared only by the person on the Annex A tab -- "Keep my
 *   lines" or "Take the new table" -- or by a save; never by a later
 *   answer from tab 1 (a tick, a severity) that happens to carry the same
 *   table. */
import { annexSignature, fromAnnexRow, toAnnexRow, type AnnexRow } from "./annexRows";
import type { AnnexAPartItem } from "./api";

export type AnnexADraftState = {
  /** The draft, as typed. */
  annexA: AnnexRow[];
  /** The server's table as this page last heard it. */
  annexABaseline: AnnexAPartItem[];
  /** The server's table when this draft was started; null with no draft. */
  annexADraftBase: AnnexAPartItem[] | null;
  /** Sticky: the server's table changed under the draft. */
  annexAChangedUnderDraft: boolean;
};

/** Whether the draft differs from the server's table. */
export function annexADirty(s: AnnexADraftState): boolean {
  return annexSignature(s.annexA.map(fromAnnexRow)) !== annexSignature(s.annexABaseline);
}

/** A person's edit. The first one starts the draft on the server's table
 * as it is now; an edit that leaves nothing unsaved ends the draft. */
export function editAnnexA<S extends AnnexADraftState>(s: S, update: (rows: AnnexRow[]) => AnnexRow[]): S {
  const next: S = { ...s, annexA: update(s.annexA), annexADraftBase: s.annexADraftBase ?? s.annexABaseline };
  return annexADirty(next) ? next : { ...next, annexADraftBase: null, annexAChangedUnderDraft: false };
}

/** The server's table, from any answer or fetch (tab 1's part changes, a
 * refresh, a 409): with a draft, the draft and its starting table stay and
 * the flag goes on if the table moved away from that start -- and stays
 * on; without one, the page follows the server (rows that didn't change
 * keep their keys, so inputs don't remount). */
export function serverAnnexA<S extends AnnexADraftState>(s: S, items: AnnexAPartItem[], readOnly = false): S {
  if (!readOnly && annexADirty(s)) {
    const start = s.annexADraftBase ?? s.annexABaseline;
    return {
      ...s,
      annexABaseline: items,
      annexADraftBase: start,
      annexAChangedUnderDraft: s.annexAChangedUnderDraft || annexSignature(items) !== annexSignature(start),
    };
  }
  const same = annexSignature(items) === annexSignature(s.annexABaseline);
  return {
    ...s,
    annexA: same ? s.annexA : items.map(toAnnexRow),
    annexABaseline: same ? s.annexABaseline : items,
    annexADraftBase: null,
    annexAChangedUnderDraft: false,
  };
}

/** The API refused a save because its table changed (409 annex_a_changed):
 * the table as it is now, flagged whatever the page's own comparison says
 * (the API compares more than the page shows). */
export function refusedAnnexA<S extends AnnexADraftState>(s: S, items: AnnexAPartItem[] | null | undefined): S {
  const next = items ? serverAnnexA(s, items) : s;
  return annexADirty(next) ? { ...next, annexAChangedUnderDraft: true } : next;
}

/** Saved by the person (their Save, Fill prices, Confirm prices): the
 * answer's table is the draft and the server's; no draft any more. */
export function savedAnnexA<S extends AnnexADraftState>(s: S, items: AnnexAPartItem[]): S {
  return { ...s, annexA: items.map(toAnnexRow), annexABaseline: items, annexADraftBase: null, annexAChangedUnderDraft: false };
}

/** Discard, or "Take the new table": the server's table as it is now. */
export function discardAnnexA<S extends AnnexADraftState>(s: S): S {
  return { ...s, annexA: s.annexABaseline.map(toAnnexRow), annexADraftBase: null, annexAChangedUnderDraft: false };
}

/** "Keep my lines": the person has seen the new table and keeps theirs over
 * it. Their next save is checked against that table, so a further change
 * is caught again. */
export function keepMyAnnexALines<S extends AnnexADraftState>(s: S): S {
  return { ...s, annexADraftBase: s.annexABaseline, annexAChangedUnderDraft: false };
}

/** What an Annex A save sends as `base`: the draft's own starting table. */
export function annexASaveBase(s: AnnexADraftState): AnnexAPartItem[] {
  return s.annexADraftBase ?? s.annexABaseline;
}
