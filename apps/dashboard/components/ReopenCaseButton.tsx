"use client";

import React, { useState } from "react";
import { useRouter } from "next/navigation";
import { Unlock } from "lucide-react";
import { reopenReportAction } from "@/app/reports/actions";

/** [Reopen]: a signed-off case back to editable, which only the signer or
 * an admin may do (the API refuses anyone else). Shown in the header and
 * under the sign-off box. Its own file, so the header of a signed-off case
 * doesn't need the rest of Annex C's code to start (it loads on opening). */
export function ReopenCaseButton({ reportId, style }: { reportId: string; style?: React.CSSProperties }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const handle = async () => {
    if (busy || !confirm("Reopen this case? It goes back to a draft until it is signed off again.")) return;
    setBusy(true);
    setError(null);
    const res = await reopenReportAction(reportId);
    setBusy(false);
    if ("error" in res) {
      setError(res.error);
      return;
    }
    // The page's report prop refreshes; the store re-bases on it.
    router.refresh();
  };
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
      <button type="button" className="btn-secondary-modern" style={style} disabled={busy} onClick={() => void handle()}>
        <Unlock style={{ width: 13, height: 13 }} /> {busy ? "Reopening…" : "Reopen"}
      </button>
      {error && <span style={{ color: "var(--danger, #ef4444)", fontSize: 12 }}>{error}</span>}
    </span>
  );
}
