"use client";

import type { ComponentNote as Note } from "@/lib/componentQueue";

/** Step 3C (L-library-cycle.md B.6; review-3c H1, M2): on an open case's
 * row whose new component an admin merged into a library part, renamed,
 * or gave a new wording -- "An admin merged this into X. [Use X] [Keep
 * mine]". Use puts the change on the row; Keep mine keeps the row as it is
 * and the note goes. Nothing changes by itself; a signed-off case never
 * shows one (lib/componentQueue componentNote). */
export function ComponentNote({ note, disabled, onUse, onKeep }: { note: Note; disabled?: boolean; onUse: () => void; onKeep: () => void }) {
  return (
    <span className="cq-note" role="note">
      {note.message}
      <button type="button" className="intake-link" disabled={disabled} onClick={onUse}>
        {note.useLabel}
      </button>
      <button type="button" className="intake-link" disabled={disabled} onClick={onKeep}>
        Keep mine
      </button>
    </span>
  );
}
