"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2, RefreshCw, Waypoints } from "lucide-react";
import {
  contextLabel,
  hitLabel,
  percent,
  plural,
  reasonText,
  stateText,
  weight,
  type LearnedLinks,
} from "@/lib/learnedLinks";
import { getLearnedLinksAction } from "./actions";

const OFFLINE = "Couldn't reach the server. Check the connection and try again.";

/** "2026-11-30T12:00:00+00:00" -> "30 Nov 2026, 20:00" (Singapore time). */
function when(iso: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("en-SG", {
    timeZone: "Asia/Singapore",
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Knowledge > Learned links (step 4B, shadow; admins only -- the page shows
 * the tab to admins only and the API refuses anyone else): the last daily
 * build of which parts and fittings went together on signed-off cases a
 * person confirmed (GET /admin/learned-links through getLearnedLinksAction).
 * Its date, fingerprint and case counts, then the top links with their
 * counts, rate, Wilson bound and pass / not pass. Counts and part names
 * only: no case, no name. Nothing here changes the AI or the suggestions.
 * Loads when shown. */
export function LearnedLinksTab() {
  const [view, setView] = useState<LearnedLinks | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getLearnedLinksAction();
      if ("error" in res) setError(res.error);
      else setView(res);
    } catch {
      setError(OFFLINE);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void getLearnedLinksAction()
      .then((res) => {
        if (cancelled) return;
        if ("error" in res) setError(res.error);
        else setView(res);
      })
      .catch(() => {
        if (!cancelled) setError(OFFLINE);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const build = view?.build ?? null;
  const said = view ? stateText(view) : null;
  const left = build?.cases.left_out;
  const th = build?.thresholds;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      <div className="card-glass setup-card">
        <div className="setup-card-head">
          <div style={{ display: "flex", alignItems: "flex-start", gap: 12, minWidth: 0 }}>
            <div className="setup-card-icon" style={{ display: "flex", alignItems: "center", justifyContent: "center" }}>
              <Waypoints style={{ width: 22, height: 22, color: "var(--accent-primary)" }} />
            </div>
            <div style={{ minWidth: 0 }}>
              <div className="card-title" style={{ marginBottom: 2 }}>
                Learned links <span className="chip-severity unrated" style={{ fontSize: 10, marginLeft: 6 }}>shadow</span>
              </div>
              <div className="card-subtitle" style={{ marginBottom: 0 }}>
                Which parts went together on signed-off cases a person confirmed – counts only. Nobody else sees this, and
                nothing uses it yet: not the AI, not the suggestions.
              </div>
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="btn-secondary-modern"
              style={{ fontSize: 11, padding: "5px 10px", display: "inline-flex", alignItems: "center", gap: 6 }}
              disabled={loading}
              onClick={() => void load()}
            >
              <RefreshCw style={{ width: 12, height: 12 }} /> Reload
            </button>
            {loading && <Loader2 className="spin" style={{ width: 14, height: 14, color: "var(--text-muted)" }} />}
          </div>
        </div>

        <div className="setup-card-divider" />

        {error && (
          <div className="setup-error" style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <AlertTriangle style={{ width: 14, height: 14, flexShrink: 0 }} />
            <span style={{ flex: 1 }}>{error}</span>
            <button type="button" className="btn-secondary-modern" style={{ fontSize: 11, padding: "4px 10px" }} onClick={() => void load()} disabled={loading}>
              Try again
            </button>
          </div>
        )}

        {said && (
          <div style={{ fontSize: 13, color: "var(--text-muted)", marginBottom: build ? 12 : 0 }}>
            <div style={{ fontWeight: 700, color: "var(--text-secondary)", marginBottom: 4 }}>{said.title}</div>
            {said.body}
          </div>
        )}

        {build && left && th && (
          <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 12, color: "var(--text-secondary)" }}>
            <div>
              Built <strong>{when(build.built_at)}</strong>
              {build.as_of ? <> (a test build as of {when(build.as_of)})</> : null} · fingerprint{" "}
              <code style={{ fontFamily: "var(--font-mono)" }}>{build.fingerprint || "—"}</code>
            </div>
            <div>
              {plural(build.cases.signed_off, "signed-off case")}: <strong>{build.cases.counted}</strong> counted
              {build.cases.decayed ? ` (${build.cases.decayed} older than ${th.decay_after_months} months count half)` : ""}; left out:{" "}
              {left.not_confirmed} not confirmed by a person, {left.practice} practice
              {left.asked ? `, ${left.asked} on request` : ""}
              {left.after_as_of ? `, ${left.after_as_of} after the as-of date` : ""}.
            </div>
            <div>
              {plural(build.links, "link")} kept (only those near the bar), <strong>{view?.passing ?? build.passing}</strong> passing at the
              level used for each car{view?.switched_off ? ` (${view.switched_off} more switched off)` : ""}. A link passes with at least{" "}
              {th.min_trigger_cases} cases with the first part, {th.min_companion_cases} with both, {th.min_signers} different
              people signing, and a 95% lower bound of {percent(th.min_wilson)} or more.
            </div>
          </div>
        )}
      </div>

      {view && view.top.length > 0 && (
        <div className="card-glass setup-card">
          <div className="record-section-title" style={{ marginBottom: 12 }}>
            Top links ({view.top.length})
          </div>
          <div className="ai-usage-table-wrap">
            <table className="users-table">
              <thead>
                <tr>
                  <th>When this part is on the list</th>
                  <th>…this was there too</th>
                  <th>Counted in</th>
                  <th style={{ textAlign: "right" }} title="Cases with both / cases with the first part (weighted: older cases count half)">
                    Cases
                  </th>
                  <th style={{ textAlign: "right" }} title="How often both were there">
                    Rate
                  </th>
                  <th style={{ textAlign: "right" }} title="The Wilson 95% lower bound of the rate: how sure the rate is">
                    Sure at least
                  </th>
                  <th style={{ textAlign: "right" }} title="Different people who signed off the cases with both">
                    Signers
                  </th>
                  <th style={{ textAlign: "right" }} title="A linked suggestion people marked Not damaged">
                    Dismissed
                  </th>
                  <th>Result</th>
                  <th>Last seen</th>
                </tr>
              </thead>
              <tbody>
                {view.top.map((l, i) => (
                  <tr key={`${l.level}|${contextLabel(l)}|${l.trigger}|${l.hit}|${l.companion}|${i}`}>
                    <td>
                      {l.trigger}
                      {l.hit !== "any" && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{hitLabel(l.hit)}</div>}
                    </td>
                    <td>
                      {l.companion}
                      {l.kind === "fitting" && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>fitting</div>}
                    </td>
                    <td style={{ fontSize: 12 }}>{contextLabel(l)}</td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>
                      {weight(l.companion_weight)} / {weight(l.trigger_weight)}
                      {l.prompted_cases ? (
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }} title="Added from a suggestion: left out of this link">
                          {l.prompted_cases} suggested
                        </div>
                      ) : null}
                    </td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{percent(l.rate)}</td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{percent(l.wilson_low)}</td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{l.signers}</td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)", color: l.dismissed_cases ? "var(--badge-amber-text)" : undefined }}>
                      {l.dismissed_cases}
                    </td>
                    <td>
                      {l.switched_off ? (
                        <span
                          className="chip-severity unrated"
                          style={{ fontSize: 10 }}
                          title="Switched off on Settings > AI accuracy > Measure: it would not be suggested"
                        >
                          switched off
                        </span>
                      ) : l.passes ? (
                        <span className="chip-severity minor" style={{ fontSize: 10 }}>passes</span>
                      ) : (
                        <>
                          <span className="chip-severity unrated" style={{ fontSize: 10 }}>not yet</span>
                          <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{l.why_not.map(reasonText).join("; ")}</div>
                        </>
                      )}
                    </td>
                    <td style={{ fontSize: 12, color: "var(--text-muted)" }}>{l.last_seen ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
