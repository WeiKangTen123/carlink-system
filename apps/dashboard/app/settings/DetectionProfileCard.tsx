import { SlidersHorizontal } from "lucide-react";
import type { DetectionProfile, DetectionProfileValue } from "@/lib/api";
import { SetupCard } from "./SetupCard";

/** A setting's value as the server holds it: "not set" for none. */
function shown(value: DetectionProfileValue): string {
  if (value === null || value === "") return "not set";
  if (typeof value === "boolean") return value ? "on (true)" : "off (false)";
  return String(value);
}

/** Settings -> Company: the detection profile this server runs (C1,
 * GET /system/info): the short id every AI run, case, accuracy record and
 * deploy now carries, and the settings behind it -- names and values only,
 * never a key or token (bot-service app/ai/profile.py leaves those out).
 * Read-only: the switches live in the server's infra/.env. */
export function DetectionProfileCard({ profile }: { profile: DetectionProfile | null }) {
  const entries = profile ? Object.entries(profile.values) : [];
  return (
    <SetupCard
      id="detection-profile"
      icon={<SlidersHorizontal style={{ width: 22, height: 22, color: "var(--accent-primary)" }} />}
      title="Detection profile"
      subtitle="The AI switches this server runs with. Each AI run, case and accuracy record names its profile"
      status={{ ok: !!profile, label: profile ? "Recorded" : "Unknown" }}
    >
      {profile ? (
        <>
          <div className="settings-info-row">
            <span className="settings-info-label">Profile</span>
            <span style={{ fontFamily: "var(--font-mono)", fontSize: 13, fontWeight: 700 }}>{profile.id}</span>
          </div>
          <details style={{ marginTop: 8 }}>
            <summary style={{ cursor: "pointer", fontSize: 13, fontWeight: 600 }}>
              The {entries.length} settings behind it
            </summary>
            <div className="ai-usage-table-wrap" style={{ marginTop: 8 }}>
              <table className="users-table">
                <thead>
                  <tr>
                    <th>Setting</th>
                    <th>Value</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map(([name, value]) => (
                    <tr key={name}>
                      <td style={{ fontFamily: "var(--font-mono)", fontSize: 12 }}>{name.toUpperCase()}</td>
                      <td style={{ fontFamily: "var(--font-mono)", fontSize: 12, wordBreak: "break-all" }}>{shown(value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
          <p className="setup-note" style={{ margin: "10px 0 0" }}>
            The same switches give the same id, on staging and production alike. Settings &gt; AI accuracy groups the
            signed-off cases by it; the deploy record names the profile of each release.
          </p>
        </>
      ) : (
        <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
          This server didn&apos;t say which profile it runs (an older version, or it couldn&apos;t be worked out).
        </div>
      )}
    </SetupCard>
  );
}
