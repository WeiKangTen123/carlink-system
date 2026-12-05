"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Gauge, Loader2, RefreshCw } from "lucide-react";
import {
  autoPauseText,
  byLabel,
  levelLabel,
  libraryLabel,
  linksStateText,
  percent,
  plural,
  reasonChoices,
  reasonLabel,
  releasesLabel,
  switchOffer,
  versionLabel,
  type Measure,
  type MeasuredLinks,
  type SwitchState,
} from "@/lib/measure";
import { getMeasureAction, setLinkSwitchAction } from "./ai-accuracy/actions";

const OFFLINE = "Couldn't reach the server. Check the connection and try again.";
const HITS: Record<string, string> = { any: "", medium: "medium hit or harder", heavy: "heavy hit or harder", crush: "crush" };

const num = (n: number) => n.toLocaleString("en-SG");
const right = { textAlign: "right" as const, fontFamily: "var(--font-mono)" };
const muted = { fontSize: 11, color: "var(--text-muted)" };

/** One switch button with its reason picker: the admin picks why, then
 * confirms. Nothing changes until "Switch off" / "Switch on" is pressed. */
function SwitchControl({
  to,
  reasons,
  reasonsFor,
  busy,
  onSwitch,
}: {
  to: SwitchState;
  reasons: Record<string, string>;
  reasonsFor: Record<SwitchState, string[]>;
  busy: boolean;
  onSwitch: (reason: string) => void;
}) {
  const choices = reasonChoices(to, reasons, reasonsFor);
  const [reason, setReason] = useState("");
  return (
    <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
      <select value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Why" style={{ fontSize: 11, maxWidth: 170 }}>
        <option value="">Why…</option>
        {choices.map(([code, label]) => (
          <option key={code} value={code}>
            {label}
          </option>
        ))}
      </select>
      <button
        type="button"
        className="btn-secondary-modern"
        style={{ fontSize: 11, padding: "4px 8px" }}
        disabled={busy || !reason}
        onClick={() => onSwitch(reason)}
      >
        {to === "off" ? "Switch off" : "Switch on"}
      </button>
    </div>
  );
}

function LearnedLinksCard({
  ll,
  busy,
  onSwitch,
}: {
  ll: MeasuredLinks;
  busy: boolean;
  onSwitch: (trigger: string, companion: string, state: SwitchState, reason: string) => void;
}) {
  const said = linksStateText(ll);
  return (
    <div className="card-glass setup-card">
      <div className="record-section-title" style={{ marginBottom: 8 }}>
        Learned links (shadow): hit rates and switches
      </div>
      <div style={{ fontSize: 13, color: "var(--text-muted)", marginBottom: 8 }}>
        <div style={{ fontWeight: 700, color: "var(--text-secondary)", marginBottom: 4 }}>{said.title}</div>
        {said.body}
      </div>
      <div style={{ fontSize: 12, color: "var(--text-secondary)", marginBottom: 12 }}>{autoPauseText(ll.auto_pause)}</div>

      {ll.links.length > 0 && (
        <div className="ai-usage-table-wrap">
          <table className="users-table">
            <thead>
              <tr>
                <th>When this part is on the list</th>
                <th>…this one too</th>
                <th>Counted in</th>
                <th style={{ textAlign: "right" }} title="Signed-off cases with the first part: the link would have been shown">
                  Showings
                </th>
                <th style={{ textAlign: "right" }} title="Of those, cases with both">
                  Hits
                </th>
                <th style={{ textAlign: "right" }}>Hit rate</th>
                <th>Switch</th>
              </tr>
            </thead>
            <tbody>
              {ll.links.map((l, i) => {
                const offer = switchOffer(l);
                return (
                  <tr key={`${l.pair ?? "x"}|${l.level}|${l.hit}|${i}`}>
                    <td>
                      {l.trigger}
                      {HITS[l.hit] ? <div style={muted}>{HITS[l.hit]}</div> : null}
                    </td>
                    <td>{l.companion}</td>
                    <td style={{ fontSize: 12 }}>{levelLabel(l.level)}</td>
                    <td style={right}>{num(l.showings)}</td>
                    <td style={right}>{num(l.hits)}</td>
                    <td style={{ ...right, color: l.weak ? "var(--badge-red-text)" : undefined }}>
                      {percent(l.hit_rate)}
                      {l.weak && <div style={muted}>{l.passing_elsewhere ? "weak here; passes in Learned links, left on" : "weak"}</div>}
                    </td>
                    <td>
                      {l.switch === "off" ? (
                        <div style={{ ...muted, marginBottom: 4 }}>off ({byLabel(l.switched_by ?? "admin")})</div>
                      ) : null}
                      {offer && l.trigger_key && l.companion_key ? (
                        <SwitchControl
                          to={offer}
                          reasons={ll.reasons}
                          reasonsFor={ll.reasons_for}
                          busy={busy}
                          onSwitch={(reason) => onSwitch(l.trigger_key!, l.companion_key!, offer, reason)}
                        />
                      ) : (
                        <span style={muted} title="A typed name or a fitting's wording can't be switched">
                          can&apos;t be switched
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {ll.off.length > 0 && (
        <>
          <div className="record-section-title" style={{ margin: "16px 0 8px" }}>
            Switched off now ({ll.off.length})
          </div>
          <div className="ai-usage-table-wrap">
            <table className="users-table">
              <thead>
                <tr>
                  <th>Link</th>
                  <th>By</th>
                  <th title="The day it was switched, in Malaysia time">Day (MYT)</th>
                  <th>Why</th>
                  <th>Switch</th>
                </tr>
              </thead>
              <tbody>
                {ll.off.map((c) => (
                  <tr key={c.pair}>
                    <td>
                      {c.trigger} → {c.companion}
                      {!c.in_build && <div style={muted}>not in today&apos;s counts</div>}
                    </td>
                    <td>{byLabel(c.by)}</td>
                    <td style={{ fontSize: 12 }}>{c.on ?? "—"}</td>
                    <td style={{ fontSize: 12 }}>{reasonLabel(c.reason, ll.reasons)}</td>
                    <td>
                      <SwitchControl
                        to="on"
                        reasons={ll.reasons}
                        reasonsFor={ll.reasons_for}
                        busy={busy}
                        onSwitch={(reason) => onSwitch(c.trigger_key, c.companion_key, "on", reason)}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {ll.history.length > 0 && (
        <details style={{ marginTop: 12, fontSize: 12 }}>
          <summary style={{ cursor: "pointer", color: "var(--text-secondary)" }}>
            Switch history ({ll.history.length} newest; days in Malaysia time)
          </summary>
          <ul style={{ margin: "8px 0 0", paddingLeft: 18 }}>
            {ll.history.map((c, i) => (
              <li key={`${c.pair}|${i}`}>
                {c.on ?? "—"}: {c.trigger} → {c.companion} switched <strong>{c.state}</strong> by {byLabel(c.by)} (
                {reasonLabel(c.reason, ll.reasons)})
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function ComponentsCard({ data }: { data: Measure["components"] }) {
  return (
    <div className="card-glass setup-card">
      <div className="record-section-title" style={{ marginBottom: 8 }}>
        Per component
      </div>
      {data.rows.length === 0 ? (
        <div style={{ fontSize: 12, color: "var(--text-muted)" }}>No signed-off case the AI drafted has been recorded yet.</div>
      ) : (
        <>
          <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 8 }}>
            From {plural(data.cases, "signed-off case")} the AI drafted
            {data.total > data.rows.length ? `; the ${data.rows.length} most decided of ${data.total}` : ""}.
          </div>
          <div className="ai-usage-table-wrap">
            <table className="users-table">
              <thead>
                <tr>
                  <th>Part</th>
                  <th style={{ textAlign: "right" }} title="Kept of the times the AI listed it (kept + removed)">
                    AI right
                  </th>
                  <th style={{ textAlign: "right" }} title="Of the times it was on the signed-off list, how often the AI had found it">
                    AI found
                  </th>
                  <th style={{ textAlign: "right" }} title="Of the times it was suggested, how often people added it">
                    Suggestion taken
                  </th>
                  <th style={{ textAlign: "right" }}>Cases</th>
                </tr>
              </thead>
              <tbody>
                {data.rows.map((r) => (
                  <tr key={r.key}>
                    <td>{r.component}</td>
                    <td style={right}>
                      {percent(r.hit_rate)}
                      <div style={muted}>
                        {num(r.kept)} of {num(r.ai_found)}
                      </div>
                    </td>
                    <td style={right}>
                      {percent(r.found_rate)}
                      <div style={muted}>{num(r.missed)} missed</div>
                    </td>
                    <td style={right}>
                      {percent(r.suggestion_rate)}
                      <div style={muted}>
                        {num(r.from_suggestion)} of {num(r.suggested)}
                      </div>
                    </td>
                    <td style={{ ...right, color: "var(--text-muted)" }}>{num(r.cases)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

function VersionsCard({ data }: { data: Measure["versions"] }) {
  return (
    <div className="card-glass setup-card">
      <div className="record-section-title" style={{ marginBottom: 8 }}>
        Versions side by side
      </div>
      {data.groups.length === 0 ? (
        <div style={{ fontSize: 12, color: "var(--text-muted)" }}>No signed-off case has an accuracy record yet.</div>
      ) : (
        <>
          <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 8 }}>
            {plural(data.cases, "signed-off case")}, grouped by the knowledge they were read with (the newest first).
          </div>
          <div className="ai-usage-table-wrap">
            <table className="users-table">
              <thead>
                <tr>
                  <th>Knowledge</th>
                  <th>Months</th>
                  <th style={{ textAlign: "right" }}>Cases</th>
                  <th style={{ textAlign: "right" }} title="Parts the AI listed that people kept, of every part on either list">
                    Kept
                  </th>
                  <th style={{ textAlign: "right" }} title="Parts people added: the AI missed them">
                    Missed
                  </th>
                  <th style={{ textAlign: "right" }} title="Suggestions people added, of those shown">
                    Suggestions taken
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.groups.map((g, i) => (
                  <tr key={`${versionLabel(g)}|${i}`}>
                    <td style={{ fontSize: 12 }}>
                      {versionLabel(g)}
                      {g.library && <div style={muted}>{libraryLabel(g.library)}</div>}
                      {g.releases.length > 0 && <div style={muted}>{releasesLabel(g.releases)}</div>}
                    </td>
                    <td style={{ fontSize: 12 }}>
                      {g.first_month === g.last_month ? g.first_month ?? "—" : `${g.first_month ?? "—"} to ${g.last_month ?? "—"}`}
                    </td>
                    <td style={right}>{num(g.cases)}</td>
                    <td style={right}>{percent(g.rates.parts_kept)}</td>
                    <td style={right}>{percent(g.rates.parts_added)}</td>
                    <td style={right}>{percent(g.suggestions.hit_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

/** Settings -> AI accuracy, "Measure" (step 4C; admins -- the page shows the
 * tab to admins only and the API refuses anyone else): the learned links'
 * hit rates in shadow with their off switches and the auto-pause, hit rates
 * per component, and the accuracy grouped by knowledge stamp. Counts and
 * keys only: no case, no name. Loads when shown; a switch reloads its card. */
export function MeasureSection() {
  const [data, setData] = useState<Measure | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getMeasureAction();
      if ("error" in res) setError(res.error);
      else setData(res);
    } catch {
      setError(OFFLINE);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void getMeasureAction()
      .then((res) => {
        if (cancelled) return;
        if ("error" in res) setError(res.error);
        else setData(res);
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

  const onSwitch = useCallback(async (trigger: string, companion: string, state: SwitchState, reason: string) => {
    setBusy(true);
    setError(null);
    try {
      const res = await setLinkSwitchAction(trigger, companion, state, reason);
      if ("error" in res) setError(res.error);
      else setData((d) => (d ? { ...d, learned_links: res.learned_links } : d));
    } catch {
      setError(OFFLINE);
    } finally {
      setBusy(false);
    }
  }, []);

  return (
    <>
      <div className="card-glass setup-card">
        <div className="setup-card-head">
          <div style={{ display: "flex", alignItems: "flex-start", gap: 12, minWidth: 0 }}>
            <div className="setup-card-icon" style={{ display: "flex", alignItems: "center", justifyContent: "center" }}>
              <Gauge style={{ width: 22, height: 22, color: "var(--accent-primary)" }} />
            </div>
            <div style={{ minWidth: 0 }}>
              <div className="card-title" style={{ marginBottom: 2 }}>
                Measure
              </div>
              <div className="card-subtitle" style={{ marginBottom: 0 }}>
                Hit rates per learned link and per part, the learned links&apos; off switches, and accuracy by knowledge version – counts only
              </div>
            </div>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="btn-secondary-modern"
              style={{ fontSize: 11, padding: "5px 10px", display: "inline-flex", alignItems: "center", gap: 6 }}
              disabled={loading || busy}
              onClick={() => void load()}
            >
              <RefreshCw style={{ width: 12, height: 12 }} /> Reload
            </button>
            {(loading || busy) && <Loader2 className="spin" style={{ width: 14, height: 14, color: "var(--text-muted)" }} />}
          </div>
        </div>
        {error && (
          <>
            <div className="setup-card-divider" />
            <div className="setup-error" style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <AlertTriangle style={{ width: 14, height: 14, flexShrink: 0 }} />
              <span style={{ flex: 1 }}>{error}</span>
              <button type="button" className="btn-secondary-modern" style={{ fontSize: 11, padding: "4px 10px" }} onClick={() => void load()} disabled={loading}>
                Try again
              </button>
            </div>
          </>
        )}
      </div>

      {data && (
        <>
          <LearnedLinksCard ll={data.learned_links} busy={busy} onSwitch={(t, c, s, r) => void onSwitch(t, c, s, r)} />
          <div className="ai-usage-grid">
            <ComponentsCard data={data.components} />
            <VersionsCard data={data.versions} />
          </div>
        </>
      )}
    </>
  );
}
