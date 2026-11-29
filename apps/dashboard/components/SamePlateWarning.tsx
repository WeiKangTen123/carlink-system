"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, ExternalLink } from "lucide-react";
import { ownerLabel, samePlateCases, type SamePlateCase } from "@/lib/api";
import { MIN_PLATE_CHARS, plateKey, samePlateStatus } from "@/lib/samePlate";

/** How long typing must pause before the plate is checked. */
const CHECK_AFTER_MS = 600;

/** "There's already a case for SLK3063Z" (owner, 26 Nov 2026): the same
 * accident can come in through the public bot, a surveyor's Telegram and
 * the website, and a second case for one plate means double work or two
 * different reports. Shown on the New case wizard (before filing) and the
 * Cover page while the plate matches another case this person may see. A
 * warning, never a block: nothing here stops filing or saving. Each case
 * opens in a new tab, so nothing typed here is left. A failed check shows
 * nothing. */
export function SamePlateWarning({ plate, exclude }: { plate: string | null | undefined; exclude?: string | null }) {
  const key = plateKey(plate);
  const [found, setFound] = useState<{ key: string; matches: SamePlateCase[] } | null>(null);

  useEffect(() => {
    if (key.length < MIN_PLATE_CHARS) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      samePlateCases(key, exclude, controller.signal)
        .then((matches) => setFound({ key, matches }))
        .catch(() => {
          // A warning only: a failed check says nothing.
        });
    }, CHECK_AFTER_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [key, exclude]);

  // Only the answer for the plate as it is now.
  const matches = found && found.key === key && key.length >= MIN_PLATE_CHARS ? found.matches : [];
  if (matches.length === 0) return null;
  const shownPlate = (plate || "").trim();

  return (
    <div className="same-plate-warning" role="status">
      <AlertTriangle aria-hidden="true" style={{ width: 16, height: 16, flexShrink: 0 }} />
      <div style={{ minWidth: 0, flex: 1 }}>
        <div className="same-plate-head">
          {matches.length === 1 ? "There's already a case" : "There are already cases"} for {shownPlate || key}.
        </div>
        <ul className="same-plate-list">
          {matches.map((c) => (
            <li key={c.id}>
              <span>
                {c.report_id ? <strong>{c.report_id}</strong> : <span>No Our Ref yet</span>}
                {" · "}
                {c.status === "intake" ? "started" : "filed"}{" "}
                {new Date(c.created_at).toLocaleDateString("en-SG", { day: "numeric", month: "short", year: "numeric" })}
                {" · "}
                {samePlateStatus(c)}
                {c.owner ? ` · ${ownerLabel(c.owner)}` : ""}
              </span>
              <a href={`/reports/${encodeURIComponent(c.id)}`} target="_blank" rel="noopener noreferrer" className="setup-help-link">
                Open it <ExternalLink aria-hidden="true" style={{ width: 11, height: 11 }} />
              </a>
            </li>
          ))}
        </ul>
        <div className="same-plate-foot">Check it isn&apos;t the same accident. This is only a warning: you can still go ahead.</div>
      </div>
    </div>
  );
}
