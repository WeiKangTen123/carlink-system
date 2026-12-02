import { Archive } from "lucide-react";
import type { RetentionRun, RetentionStatus } from "@/lib/api";
import { formatSgtDateTime } from "@/lib/caseFields";
import { SetupCard } from "./SetupCard";

const MODE_LABELS: Record<string, string> = {
  off: "Off",
  dry_run: "Dry run (counts only)",
  on: "On",
};

function years(n: number): string {
  return `${n} year${n === 1 ? "" : "s"}`;
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="settings-info-row">
      <span className="settings-info-label">{label}</span>
      <span style={{ fontSize: 13, fontWeight: 600 }}>{value}</span>
    </div>
  );
}

/** "3 due (3 this run)": everything due now, and how many one run takes
 * (capped). In a dry run, what an "on" run WOULD do. */
function dueLine(due: number, thisRun: number, verb: string): string {
  if (due === 0) return "None due";
  return `${due} due, ${thisRun} ${verb}`;
}

function LastRun({ run }: { run: RetentionRun }) {
  const dry = run.mode === "dry_run";
  const verb = dry ? "in the next run" : "done in this run";
  const held = (run.held?.cases ?? 0) + (run.held?.public_reporters ?? 0);
  const skipped = (run.skipped?.reopened ?? 0) + (run.skipped?.in_progress ?? 0) + (run.skipped?.no_sign_off_date ?? 0);
  // Accounts the history shows enabled or disabled again after their
  // disable date: their year counts from that later entry
  // (app/reports/retention.changed_since_disable).
  const changed = run.skipped?.account_changed ?? 0;
  return (
    <>
      <div className="dossier-field-label" style={{ marginTop: 12 }} suppressHydrationWarning>
        Last {dry ? "dry run" : "run"}: {formatSgtDateTime(run.at)}
      </div>
      <Row label="Signed-off cases to delete" value={`${dueLine(run.cases.due, run.cases.this_run, verb)}${run.cases.files ? ` (${run.cases.files} files)` : ""}`} />
      <Row label="Public reporters to blank" value={dueLine(run.public_reporters.due, run.public_reporters.this_run, verb)} />
      <Row label="Disabled accounts to anonymise" value={dueLine(run.accounts.due, run.accounts.this_run, verb)} />
      <Row label="Old history entries to delete" value={dueLine(run.history.due, run.history.this_run, verb)} />
      <Row label="Held or skipped" value={`${held} held, ${skipped} skipped (reopened, in progress or no sign-off date)`} />
      {changed > 0 && (
        <Row label="Accounts disabled again later" value={`${changed}: counted from the later disable`} />
      )}
      {(run.failed ?? 0) > 0 && <Row label="Failed" value={`${run.failed} (see the server log)`} />}
    </>
  );
}

/** Settings -> Company: how long personal data is kept (Malaysia PDPA; the
 * owner's periods, 29 Nov 2026) and what the clean-up last found or did --
 * counts only (GET /admin/retention, app/reports/retention.py). */
export function DataRetentionCard({ status }: { status: RetentionStatus | null }) {
  if (!status) {
    return (
      <SetupCard
        id="data-retention"
        icon={<Archive style={{ width: 22, height: 22, color: "var(--text-muted)" }} />}
        title="Data retention"
        subtitle="How long personal data is kept"
      >
        <p className="setup-note" style={{ margin: 0 }}>Couldn&apos;t read the data retention settings from the server.</p>
      </SetupCard>
    );
  }
  const p = status.periods;
  const on = status.mode === "on";
  return (
    <SetupCard
      id="data-retention"
      icon={<Archive style={{ width: 22, height: 22, color: on ? "var(--badge-green-text)" : "var(--text-muted)" }} />}
      title="Data retention"
      subtitle="How long personal data is kept, and what the daily clean-up removes"
      status={{ ok: on, label: MODE_LABELS[status.mode] ?? status.mode }}
    >
      <Row label="Signed-off cases" value={`${years(p.case_years)} after sign-off, then deleted with their photos and files`} />
      <Row label="Public reporter's name, phone, pin" value={`${years(p.public_reporter_years)} after the case is closed, then blanked`} />
      <Row label="Disabled accounts" value={`${years(p.disabled_account_years)} after being disabled, then anonymised`} />
      <Row label="History not tied to a case" value={`${years(p.history_years)}`} />
      <Row label="At most per run" value={`${status.max_per_run} of each kind, ${status.max_history_per_run} history entries`} />
      {status.last_run ? (
        <LastRun run={status.last_run} />
      ) : (
        <p className="setup-note" style={{ margin: "10px 0 0" }}>No run recorded yet.</p>
      )}
      <p className="setup-note" style={{ margin: "10px 0 0" }}>
        {status.mode === "off"
          ? "The clean-up is off: nothing is removed. RETENTION_CLEANUP=dry_run on the server counts what would go."
          : status.mode === "dry_run"
            ? "Dry run: it only counts. Nothing is removed until RETENTION_CLEANUP=on. A case can be held on its Case record."
            : "Runs once a day. A case can be held on its Case record; held, reopened and open cases are never touched."}
      </p>
    </SetupCard>
  );
}
