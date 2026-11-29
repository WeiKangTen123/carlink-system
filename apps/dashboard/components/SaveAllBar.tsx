"use client";

import { useEffect, useRef } from "react";
import { AlertTriangle, Save } from "lucide-react";
import { SECTIONS, SECTION_TITLES, type CaseSection, type CaseStore } from "@/lib/caseState";

/** The sticky bar at the bottom of the case page whenever a tab (cover
 * page, Annex A, B, C) has unsaved changes (owner, 26 Nov 2026):
 * "Unsaved: Cover page, Annex A · [Save all]". Save all runs each tab's
 * own Save in the tabs' order (lib/caseState.ts saveAll); a tab that
 * refused keeps its changes and its error, named here with a way to it.
 * Ctrl+S / Cmd+S does the same from anywhere on the page. The tabs' own
 * Save buttons still work. Nothing shows on a case that can't be edited. */
export function SaveAllBar({ store, onOpenSection }: { store: CaseStore; onOpenSection: (section: CaseSection) => void }) {
  const { readOnly, dirty, anyDirty, anySaving, savingAll, saveAll, lockAll } = store;
  // Also while "Save all and sign off" holds every tab (review M1).
  const busy = anySaving || savingAll || lockAll;

  // Ctrl+S / Cmd+S: Save all, never the browser's "Save page as".
  useEffect(() => {
    if (readOnly) return;
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "s") return;
      e.preventDefault();
      if (anyDirty && !busy) void saveAll();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [readOnly, anyDirty, busy, saveAll]);

  // A field that takes the focus under the bar (Tab, a click near the
  // bottom of the screen) is scrolled up above it (review L9).
  const barRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (readOnly || !anyDirty) return;
    const onFocus = (e: FocusEvent) => {
      const bar = barRef.current;
      const field = e.target;
      if (!bar || !(field instanceof HTMLElement) || bar.contains(field)) return;
      const barBox = bar.getBoundingClientRect();
      const box = field.getBoundingClientRect();
      if (box.bottom > barBox.top - 8 && box.top < barBox.bottom) window.scrollBy({ top: box.bottom - barBox.top + 16 });
    };
    document.addEventListener("focusin", onFocus);
    return () => document.removeEventListener("focusin", onFocus);
  }, [readOnly, anyDirty]);

  if (readOnly || !anyDirty) return null;
  const unsaved = SECTIONS.filter((k) => dirty[k]);
  // Errors of the sections still unsaved: a refused save keeps its changes.
  const errors = unsaved.filter((k) => store.status[k].save === "error" && store.status[k].error);

  return (
    <div ref={barRef} className="save-all-bar" role="region" aria-label="Unsaved changes">
      <div className="save-all-row">
        <span className="save-all-what">
          <span className="save-all-dot" aria-hidden="true" />
          Unsaved:{" "}
          {unsaved.map((k, i) => (
            <span key={k}>
              {i > 0 && ", "}
              <button type="button" className="save-all-tab" onClick={() => onOpenSection(k)} title={`Open ${SECTION_TITLES[k]}`}>
                {SECTION_TITLES[k]}
              </button>
            </span>
          ))}
        </span>
        <span className="save-all-actions">
          <kbd className="save-all-kbd" title="Ctrl+S (Cmd+S on a Mac) saves all">
            Ctrl+S
          </kbd>
          <button type="button" className="btn-primary-modern save-all-btn" disabled={busy} onClick={() => void saveAll()}>
            <Save aria-hidden="true" style={{ width: 14, height: 14 }} /> {busy ? "Saving…" : unsaved.length > 1 ? `Save all (${unsaved.length})` : "Save all"}
          </button>
        </span>
      </div>
      {errors.length > 0 && (
        <ul className="save-all-errors" role="alert">
          {errors.map((k) => (
            <li key={k}>
              <AlertTriangle aria-hidden="true" style={{ width: 13, height: 13, flexShrink: 0 }} />
              <span>
                <button type="button" className="save-all-tab" onClick={() => onOpenSection(k)}>
                  {SECTION_TITLES[k]}
                </button>{" "}
                not saved: {store.status[k].error}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
