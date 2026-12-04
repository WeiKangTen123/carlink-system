"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2, RefreshCw, TrendingUp } from "lucide-react";
import { contextLabel, hitLabel, percent, plural, weight } from "@/lib/learnedLinks";
import {
  barsText,
  emptyComponentsText,
  FIRST_RELEASE_NOTE,
  kindText,
  learnedText,
  rungNotes,
  stateText,
  statusChip,
  statusText,
  type Missing,
  type Promotion,
  type RungStatus,
} from "@/lib/promotion";
import { getPromotionCandidatesAction } from "./actions";

const OFFLINE = "Couldn't reach the server. Check the connection and try again.";

/** One rung's cell: its status chip and what it still needs, one line each. */
function RungCell({ rung, extra }: { rung: { status: RungStatus; missing: Missing[]; waiting?: Missing[] }; extra?: React.ReactNode }) {
  const notes = rungNotes(rung);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 150 }}>
      <span>
        <span className={`chip-severity ${statusChip(rung.status)}`} style={{ fontSize: 10 }}>
          {statusText(rung.status)}
        </span>
        {extra}
      </span>
      {notes.map((n, i) => (
        <div key={i} style={{ fontSize: 11, color: "var(--text-muted)" }}>
          {n}
        </div>
      ))}
    </div>
  );
}

/** Knowledge > Promotion candidates (step 4D; admins only -- the page shows
 * the tab to admins only and the API refuses anyone else): which learned
 * links and approved new components already have the evidence for the next
 * step up -- P2 learned suggestions, P3 the link table, P4 the AI's lists --
 * and what each still needs (GET /admin/promotion-candidates through
 * getPromotionCandidatesAction). Read only: it promotes nothing. Counts and
 * the library's own names only: no case, no name. Loads when shown. */
export function PromotionTab() {
  const [view, setView] = useState<Promotion | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getPromotionCandidatesAction();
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
    void getPromotionCandidatesAction()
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

  const said = view ? stateText(view) : null;
  const bars = view ? barsText(view.thresholds) : null;
  const so = view?.sign_offs;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      <div className="card-glass setup-card">
        <div className="setup-card-head">
          <div style={{ display: "flex", alignItems: "flex-start", gap: 12, minWidth: 0 }}>
            <div className="setup-card-icon" style={{ display: "flex", alignItems: "center", justifyContent: "center" }}>
              <TrendingUp style={{ width: 22, height: 22, color: "var(--accent-primary)" }} />
            </div>
            <div style={{ minWidth: 0 }}>
              <div className="card-title" style={{ marginBottom: 2 }}>
                Promotion candidates <span className="chip-severity unrated" style={{ fontSize: 10, marginLeft: 6 }}>read only</span>
              </div>
              <div className="card-subtitle" style={{ marginBottom: 0 }}>
                Which learned links and new components already have the evidence to move up a step – P2 learned suggestions, P3
                the link table, P4 the AI&apos;s lists – and what each still needs. Counts only. Nothing here promotes anything.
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
          <div style={{ fontSize: 13, color: "var(--text-muted)", marginBottom: 12 }}>
            <div style={{ fontWeight: 700, color: "var(--text-secondary)", marginBottom: 4 }}>{said.title}</div>
            {said.body}
          </div>
        )}

        {view && so && bars && (
          <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 12, color: "var(--text-secondary)" }}>
            <div>
              {plural(so.signed_off, "signed-off case")}: <strong>{so.counted}</strong> counted as real sign-offs; left out:{" "}
              {so.left_out.not_confirmed} not confirmed by a person, {so.left_out.practice} practice.
            </div>
            <div>{learnedText(view)}</div>
            <div>
              <strong>P2</strong> {view.summary.P2.links} links and {view.summary.P2.components} components qualify ·{" "}
              <strong>P3</strong> {view.summary.P3.waiting} meet the counts, waiting on the dismiss rate ·{" "}
              <strong>P4</strong> {view.summary.P4.qualify} qualify
              {view.summary.P4.qualify ? ` (${view.summary.P4.first_release} marked for a first release)` : ""},{" "}
              {view.summary.P4.waiting} meet the counts, waiting (on the sign-offs, or an admin confirming the part is seen
              without taking a panel off)
            </div>
            <ul style={{ margin: "4px 0 0", paddingLeft: 18, color: "var(--text-muted)" }}>
              <li>P2 needs {bars.P2}.</li>
              <li>P3 needs {bars.P3}.</li>
              <li>P4 needs {bars.P4}.</li>
            </ul>
            <div style={{ color: "var(--text-muted)" }}>
              A part climbs one step at a time: P2 is the owner&apos;s switch; P3 and P4 are code releases, each tested first.{" "}
              {FIRST_RELEASE_NOTE}
            </div>
          </div>
        )}
      </div>

      {view && (
        <div className="card-glass setup-card">
          <div className="record-section-title" style={{ marginBottom: 12 }}>
            New components people used ({view.components_total})
          </div>
          {view.components.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>{emptyComponentsText(view)}</div>
          ) : (
            <div className="ai-usage-table-wrap">
              <table className="users-table">
                <thead>
                  <tr>
                    <th>Component</th>
                    <th style={{ textAlign: "right" }} title="Counted cases where people added it themselves (older cases count half)">
                      Added on
                    </th>
                    <th title="Learned suggestions">P2</th>
                    <th title="The link table (proposed bars)">P3</th>
                    <th title="The AI's lists (proposed bars)">P4</th>
                  </tr>
                </thead>
                <tbody>
                  {view.components.map((c) => (
                    <tr key={c.key}>
                      <td>
                        {c.name}
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                          {kindText(c.kind)}
                          {c.parent ? ` · under ${c.parent}` : " · no main part"} · now {c.now}
                          {c.merged_in ? ` · ${plural(c.merged_in, "part")} merged in` : ""}
                        </div>
                      </td>
                      <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>
                        {weight(c.added.weight)}
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{plural(c.added.signers, "signer")}</div>
                      </td>
                      <td>
                        <RungCell rung={c.P2} />
                        {c.P2.link && (
                          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                            with {c.P2.link.trigger}
                            {c.P2.link.hit !== "any" ? ` (${hitLabel(c.P2.link.hit)})` : ""}: {weight(c.P2.link.companion_weight)} of{" "}
                            {weight(c.P2.link.trigger_weight)}, sure at least {percent(c.P2.link.wilson_low)} ({contextLabel(c.P2.link)})
                          </div>
                        )}
                      </td>
                      <td>
                        <RungCell rung={c.P3} />
                        <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                          {weight(c.P3.weight)} next to its main part · {plural(c.P3.signers, "signer")}
                        </div>
                      </td>
                      <td>
                        <RungCell
                          rung={c.P4}
                          extra={
                            c.P4.first_release ? (
                              <span className="chip-severity minor" style={{ fontSize: 10, marginLeft: 4 }}>
                                first release
                              </span>
                            ) : null
                          }
                        />
                        {c.P4.status !== "never" && (
                          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                            {weight(c.P4.weight)} with the AI reading its area · {plural(c.P4.signers, "signer")} ·{" "}
                            {plural(c.P4.makes, "make")}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {view && view.links.length > 0 && (
        <div className="card-glass setup-card">
          <div className="record-section-title" style={{ marginBottom: 12 }}>
            Learned links for P2 ({view.links.length})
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
                  <th style={{ textAlign: "right" }} title="The Wilson 95% lower bound of the rate: how sure the rate is">
                    Sure at least
                  </th>
                  <th style={{ textAlign: "right" }} title="Different people who signed off the cases with both">
                    Signers
                  </th>
                  <th>P2</th>
                </tr>
              </thead>
              <tbody>
                {view.links.map((l, i) => (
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
                    </td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{percent(l.wilson_low)}</td>
                    <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{l.signers}</td>
                    <td>
                      <RungCell rung={l} />
                    </td>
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
