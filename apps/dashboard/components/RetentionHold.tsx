"use client";

import { useState } from "react";
import { Archive } from "lucide-react";
import { setRetentionHoldAction } from "@/app/reports/actions";
import type { CaseRetention } from "@/lib/api";
import { formatSgtDateTime } from "@/lib/caseFields";

/** The Case record's "Data retention" section (admins, while the clean-up
 * isn't off -- the API sends report.retention only then): when the case,
 * and a public reporter's name, phone and pin, are due to go, and the hold
 * that keeps the clean-up away from it. app/reports/retention.py. */
export function RetentionHold({ reportId, initial }: { reportId: string; initial: CaseRetention }) {
  const [retention, setRetention] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function toggle(hold: boolean) {
    setSaving(true);
    setError(null);
    const result = await setRetentionHoldAction(reportId, hold);
    setSaving(false);
    if ("error" in result) {
      setError(result.error);
      return;
    }
    setRetention(result.retention ?? { ...retention, hold });
  }

  const due = (at: string | null) => (at ? formatSgtDateTime(at) : null);
  const caseDue = due(retention.case_due_at);
  const reporterDue = due(retention.reporter_due_at);

  return (
    <section aria-label="Data retention">
      <div className="record-section-title">
        <Archive style={{ width: 12, height: 12 }} /> Data retention
      </div>
      <div style={{ fontSize: 12, color: "var(--text-secondary)", display: "flex", flexDirection: "column", gap: 4 }}>
        {retention.hold ? (
          <span>Held: the clean-up leaves this case and its reporter&apos;s details as they are.</span>
        ) : (
          <>
            <span suppressHydrationWarning>
              {caseDue
                ? <>Case deleted with its photos and files from {caseDue} (after sign-off).</>
                : "Not due: it isn't signed off (or its sign-off date can't be read)."}
            </span>
            {reporterDue && (
              <span suppressHydrationWarning>Reporter&apos;s name, phone and location pin removed from {reporterDue}.</span>
            )}
          </>
        )}
        {retention.mode === "dry_run" && <span style={{ color: "var(--text-muted)" }}>The clean-up is in dry run: it only counts, nothing is removed yet.</span>}
      </div>
      <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 8, fontSize: 12, fontWeight: 600 }}>
        <input type="checkbox" checked={retention.hold} disabled={saving} onChange={(e) => void toggle(e.target.checked)} />
        Hold: never delete or anonymise this case automatically
      </label>
      {error && (
        <div className="setup-error" role="alert" style={{ marginTop: 6 }}>
          {error}
        </div>
      )}
    </section>
  );
}
