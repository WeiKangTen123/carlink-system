"use client";

import { useCallback, useEffect, useRef } from "react";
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

  // The field last typed in, outside the bar: Save all turns every input
  // off while it runs, which drops the focus, so it goes back there after
  // (second review L8).
  const lastField = useRef<HTMLElement | null>(null);
  const barRef = useRef<HTMLDivElement | null>(null);
  const saveAllKeepingFocus = useCallback(async () => {
    // The field in focus now (Ctrl+S while typing), else the last one typed
    // in before the bar's button took the focus.
    const active = document.activeElement;
    const field = active instanceof HTMLElement && active.matches("input, textarea, select") ? active : lastField.current;
    const label = field?.getAttribute("aria-label") ?? null;
    // The tab it is on (StudioApp's data-case-panel): two tabs may share a
    // label, and a hidden tab's field takes no focus (third review L5).
    const panel = field?.closest<HTMLElement>("[data-case-panel]")?.dataset.casePanel ?? null;
    await saveAll();
    // After the inputs are on again. A saved table's rows are drawn anew, so
    // the same field is found again by its label ("Line 4: condition"),
    // within its own tab.
    window.setTimeout(() => {
      const scope = panel ? document.querySelector<HTMLElement>(`[data-case-panel="${CSS.escape(panel)}"]`) : null;
      const again =
        field && field.isConnected ? field : label && scope ? scope.querySelector<HTMLElement>(`[aria-label="${CSS.escape(label)}"]`) : null;
      if (again && !(again as HTMLInputElement).disabled) again.focus({ preventScroll: true });
    }, 150);
  }, [saveAll]);

  // The last field of the page focused (not the bar's, not a dialog's),
  // whether or not anything was unsaved yet.
  useEffect(() => {
    if (readOnly) return;
    const onFocus = (e: FocusEvent) => {
      const field = e.target;
      if (!(field instanceof HTMLElement) || !field.matches("input, textarea, select")) return;
      if (barRef.current?.contains(field) || field.closest('[role="dialog"], [aria-modal="true"], .record-drawer')) return;
      lastField.current = field;
    };
    document.addEventListener("focusin", onFocus);
    return () => document.removeEventListener("focusin", onFocus);
  }, [readOnly]);

  // Ctrl+S / Cmd+S: Save all, never the browser's "Save page as".
  useEffect(() => {
    if (readOnly) return;
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "s") return;
      e.preventDefault();
      if (anyDirty && !busy) void saveAllKeepingFocus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [readOnly, anyDirty, busy, saveAllKeepingFocus]);

  // A field that takes the focus under the bar (Tab, a click near the
  // bottom of the screen) is scrolled up above it (review L9) -- not one in
  // a dialog or drawer, which sits over the page, not under the bar.
  useEffect(() => {
    if (readOnly || !anyDirty) return;
    const onFocus = (e: FocusEvent) => {
      const bar = barRef.current;
      const field = e.target;
      if (!bar || !(field instanceof HTMLElement) || bar.contains(field)) return;
      if (field.closest('[role="dialog"], [aria-modal="true"], .record-drawer')) return;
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
          <button type="button" className="btn-primary-modern save-all-btn" disabled={busy} onClick={() => void saveAllKeepingFocus()}>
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
