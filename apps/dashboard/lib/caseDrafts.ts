/** Unsaved case drafts kept in the browser tab (review M2, 29 Nov 2026).
 *
 * The browser's Back / Forward (mouse button, swipe, Alt+Left) changes page
 * inside the app without an unload or a click, so the leave guard
 * (lib/leaveGuard.ts) can't ask, and the case page's drafts went with the
 * page. Now each section with unsaved changes is also kept in
 * sessionStorage -- this tab only, gone when the tab closes -- keyed by
 * the case and the section, and removed as soon as it is saved or
 * discarded. Coming back to the case offers "Restore your unsaved changes
 * from 14:32?" (components/DraftRestoreOffer.tsx). Only what is already on
 * the person's screen is kept, in their own browser tab; nothing is sent
 * anywhere.
 *
 * Plain functions over a Storage-like object, so scripts/check-friction.mjs
 * runs them with a fake. */

export type DraftSection = "cover" | "annexA" | "annexB" | "annexC";

/** One section's draft as kept: when, the baseline it was typed over (a
 * signature: a restore over a case saved since says so), and the draft. */
export type StoredDraft = { v: 1; at: number; base: string; draft: unknown };

export type DraftStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export const DRAFT_SECTIONS: DraftSection[] = ["cover", "annexA", "annexB", "annexC"];

export function draftKey(caseId: string, section: DraftSection): string {
  return `carlink:case-draft:${caseId}:${section}`;
}

/** This tab's sessionStorage, or null where there is none (a private
 * window that refuses it, the server). */
export function sessionDrafts(): DraftStorage | null {
  try {
    return typeof window !== "undefined" && window.sessionStorage ? window.sessionStorage : null;
  } catch {
    return null;
  }
}

export function writeDraft(storage: DraftStorage | null, caseId: string, section: DraftSection, base: string, draft: unknown, at: number = Date.now()): void {
  if (!storage) return;
  try {
    storage.setItem(draftKey(caseId, section), JSON.stringify({ v: 1, at, base, draft } satisfies StoredDraft));
  } catch {
    // Full or refused: the page works on without it.
  }
}

export function clearDraft(storage: DraftStorage | null, caseId: string, section: DraftSection): void {
  if (!storage) return;
  try {
    storage.removeItem(draftKey(caseId, section));
  } catch {
    // nothing to do
  }
}

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

/** Whether a kept draft still has the shape its section's store takes:
 * anything else (an older page's, a hand-edited one) is ignored. */
function validDraft(section: DraftSection, draft: unknown): boolean {
  switch (section) {
    case "cover":
      return isObject(draft) && Object.values(draft).every((v) => typeof v === "string");
    case "annexA":
      return Array.isArray(draft) && draft.length <= 300 && draft.every((r) => isObject(r) && typeof r._key === "string" && typeof r.part_name === "string");
    case "annexB":
      return Array.isArray(draft) && draft.length <= 300 && draft.every((r) => isObject(r) && typeof r._key === "string" && typeof r.description === "string");
    case "annexC":
      return isObject(draft) && typeof draft.lumpText === "string" && typeof draft.daysText === "string";
  }
}

/** The drafts kept for this case, by section; a broken entry is dropped. */
export function readDrafts(storage: DraftStorage | null, caseId: string): Partial<Record<DraftSection, StoredDraft>> {
  const out: Partial<Record<DraftSection, StoredDraft>> = {};
  if (!storage) return out;
  for (const section of DRAFT_SECTIONS) {
    let raw: string | null = null;
    try {
      raw = storage.getItem(draftKey(caseId, section));
    } catch {
      raw = null;
    }
    if (!raw) continue;
    try {
      const parsed: unknown = JSON.parse(raw);
      if (isObject(parsed) && parsed.v === 1 && typeof parsed.at === "number" && typeof parsed.base === "string" && validDraft(section, parsed.draft)) {
        out[section] = parsed as StoredDraft;
      } else {
        clearDraft(storage, caseId, section);
      }
    } catch {
      clearDraft(storage, caseId, section);
    }
  }
  return out;
}

/** Every case's kept drafts gone from this tab: on signing out, so the
 * next person to sign in here is never offered someone else's typing. */
export function clearAllDrafts(storage: DraftStorage | null): void {
  if (!storage) return;
  try {
    const all = storage as DraftStorage & { length?: number; key?: (i: number) => string | null };
    const keys: string[] = [];
    for (let i = 0; i < (all.length ?? 0); i += 1) {
      const k = all.key?.(i);
      if (k && k.startsWith("carlink:case-draft:")) keys.push(k);
    }
    for (const k of keys) storage.removeItem(k);
  } catch {
    // nothing to do
  }
}

/** "14:32", or "28 Nov, 14:32" on another day: when the newest kept draft
 * was written. */
export function draftTime(at: number, now: Date = new Date()): string {
  const d = new Date(at);
  const time = d.toLocaleTimeString("en-SG", { hour: "2-digit", minute: "2-digit", hour12: false });
  return d.toDateString() === now.toDateString() ? time : `${d.toLocaleDateString("en-SG", { day: "numeric", month: "short" })}, ${time}`;
}
