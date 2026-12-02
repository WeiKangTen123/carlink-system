"use client";

import type { MergeTarget } from "@/lib/componentQueue";

/** Step 3C (L-library-cycle.md B.6): on an open case's row whose new
 * component an admin merged into a library part -- "An admin merged this
 * into X. [Use X] [Keep mine]". Use X puts X on the row; Keep mine keeps
 * the row as it is and the note goes. A signed-off case never shows it
 * (lib/componentQueue mergedNote). */
export function MergedNote({ target, disabled, onUse, onKeep }: { target: MergeTarget; disabled?: boolean; onUse: () => void; onKeep: () => void }) {
  return (
    <span className="cq-note" role="note">
      An admin merged this into {target.name}.
      <button type="button" className="intake-link" disabled={disabled} onClick={onUse}>
        Use {target.name}
      </button>
      <button type="button" className="intake-link" disabled={disabled} onClick={onKeep}>
        Keep mine
      </button>
    </span>
  );
}
