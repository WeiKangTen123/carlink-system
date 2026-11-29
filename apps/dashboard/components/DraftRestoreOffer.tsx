"use client";

import { useState, useSyncExternalStore } from "react";
import { History } from "lucide-react";
import { SECTIONS, SECTION_TITLES, sectionBase, type CaseSection, type CaseStore } from "@/lib/caseState";
import { draftTime, readDrafts, sessionDrafts } from "@/lib/caseDrafts";

const noSubscribe = () => () => {};

/** "Restore your unsaved changes from 14:32?" (review M2, 29 Nov 2026):
 * on arriving at a case whose unsaved changes this browser tab kept when
 * the page was left (browser Back / Forward, a crash, a reload -- see
 * lib/caseDrafts.ts). Restore puts them back as unsaved changes (Save all
 * then saves them; Annex A typed over a table that changed since waits for
 * a person on its tab); Discard throws them away. Only in the browser, and
 * never on a case that can't be edited. */
export function DraftRestoreOffer({ store, caseId, onRestored }: { store: CaseStore; caseId: string; onRestored: (sections: CaseSection[]) => void }) {
  const inBrowser = useSyncExternalStore(noSubscribe, () => true, () => false);
  if (!inBrowser || store.readOnly) return null;
  return <Offer store={store} caseId={caseId} onRestored={onRestored} />;
}

function Offer({ store, caseId, onRestored }: { store: CaseStore; caseId: string; onRestored: (sections: CaseSection[]) => void }) {
  // What this tab kept for the case, read once on arrival.
  const [found] = useState(() => readDrafts(sessionDrafts(), caseId));
  const [answered, setAnswered] = useState(false);
  // A section typed in since arriving is the person's newer work: left as it is.
  const offered = SECTIONS.filter((k) => found[k] && !store.dirty[k]);
  if (answered || offered.length === 0) return null;
  const newest = Math.max(...offered.map((k) => found[k]?.at ?? 0));
  const changedSince = offered.some((k) => found[k]?.base !== sectionBase(store, k));

  return (
    <div className="draft-restore-offer" role="status">
      <History aria-hidden="true" style={{ width: 16, height: 16, flexShrink: 0 }} />
      <span style={{ flex: "1 1 280px", minWidth: 0 }}>
        <strong>Restore your unsaved changes from {draftTime(newest)}?</strong> This browser tab kept your changes to{" "}
        {offered.map((k) => SECTION_TITLES[k]).join(", ")} when you left the case without saving.
        {changedSince ? " The case was saved since then: check them before you save." : ""}
      </span>
      <span style={{ display: "inline-flex", gap: 8 }}>
        <button
          type="button"
          className="btn-secondary-modern"
          style={{ fontSize: 12, padding: "5px 12px" }}
          onClick={() => {
            store.forgetDrafts(offered);
            setAnswered(true);
          }}
        >
          Discard
        </button>
        <button
          type="button"
          className="btn-primary-modern"
          style={{ fontSize: 12, padding: "5px 14px" }}
          onClick={() => {
            store.restoreDrafts(Object.fromEntries(offered.map((k) => [k, found[k]])));
            onRestored(offered);
            setAnswered(true);
          }}
        >
          Restore
        </button>
      </span>
    </div>
  );
}
