"use client";

import { useState } from "react";
import { Building2, Check, HardDrive, MessageCircle, Save, Send } from "lucide-react";
import {
  BACKUP_STALE_HOURS,
  type AppSettings,
  type DetectionProfile,
  type LastBackup,
  type RetentionStatus,
} from "@/lib/api";
import { formatSgtDateTime } from "@/lib/caseFields";
import { updateSettingsAction } from "./actions";
import { AiKeyStorageStatus, type AiKeyStorageView } from "./AiKeyStorageStatus";
import { CompanyAiKeysCard } from "./CompanyAiKeysCard";
import { DataRetentionCard } from "./DataRetentionCard";
import { DetectionProfileCard } from "./DetectionProfileCard";
import { PublicReportsCard } from "./PublicReportsCard";
import { SetupCard } from "./SetupCard";
import { botHandle, botUrl } from "./telegramWords";

/** Only the facts this page actually displays. Deliberately not the full
 * SystemInfo -- see the note in company/page.tsx about not shipping
 * deployment internals into the page payload. */
export interface SetupStatus {
  geminiEnvKeyConfigured: boolean;
  telegramConfigured: boolean;
  whatsappConfigured: boolean;
  telegramReports: number;
  whatsappReports: number;
  /** Whether people's own AI keys can be read here; null when unknown. */
  aiKeyStorage: AiKeyStorageView | null;
  /** The bot's @username (without the @), once the bot has started. */
  telegramBotUsername: string | null;
  /** How many accounts have connected their Telegram; null when unknown. */
  telegramAccountsConnected: number | null;
  /** storage/.last_backup as GET /system/info sends it (round 3, B1b);
   * null when no backup has been recorded. */
  lastBackup: LastBackup | null;
  /** Older than BACKUP_STALE_HOURS -- worked out on the server (company/page.tsx). */
  backupTooOld: boolean;
  /** C1: the AI switches this server runs with and their id (GET
   * /system/info's detection_profile; names and values only); null when
   * the API didn't send one. */
  detectionProfile: DetectionProfile | null;
}

/** Whether the last backup ran and reached the bucket (round 3, B1b). Red
 * when there is no record, the offsite copy failed, or the last one is
 * older than 36 hours: in each case there is no copy to fall back on. The
 * figures are infra/backup.sh's own, never worked out here. */
function BackupsCard({ backup, tooOld }: { backup: LastBackup | null; tooOld: boolean }) {
  const bad = !backup || !backup.uploaded || tooOld;
  let line: string;
  if (!backup) {
    line = "Last backup: none (no backup recorded)";
  } else {
    const cases = `${backup.reports} case${backup.reports === 1 ? "" : "s"}`;
    const uploaded = backup.uploaded ? "uploaded: yes" : "uploaded: no (no offsite copy)";
    const old = tooOld ? ` (more than ${BACKUP_STALE_HOURS} hours ago)` : "";
    line = `Last backup: ${formatSgtDateTime(backup.at)}, ${cases}, ${uploaded}${old}`;
  }

  return (
    <SetupCard
      id="backups"
      icon={<HardDrive style={{ width: 22, height: 22, color: bad ? "var(--badge-red-text)" : "var(--badge-green-text)" }} />}
      title="Backups"
      subtitle="The nightly copy of the database and photos (infra/backup.sh), and whether it reached the bucket"
      status={{ ok: !bad, label: bad ? "Needs attention" : "Up to date", fail: bad }}
    >
      <div className={`company-backup-line${bad ? " bad" : ""}`} suppressHydrationWarning>
        {line}
      </div>
      {backup?.bucket && (
        <div className="settings-info-row">
          <span className="settings-info-label">Bucket</span>
          <span style={{ fontFamily: "var(--font-mono)", fontSize: 12, fontWeight: 600, wordBreak: "break-all" }}>{backup.bucket}</span>
        </div>
      )}
      <p className="setup-note" style={{ margin: "10px 0 0" }}>
        {bad
          ? "Until a backup uploads, a server fault loses every case since the last offsite copy. A deploy refuses to run while the backup fails (deploy.sh --no-backup overrides that, loudly)."
          : "The local copy is kept on the server as well; a deploy runs the backup first and stops if it fails."}
      </p>
    </SetupCard>
  );
}

/** Report branding, saved on its own (there is no page-wide save bar: each
 * card saves itself). */
function BrandingCard({ initial }: { initial: AppSettings }) {
  const [stored, setStored] = useState(initial.company_name);
  const [companyName, setCompanyName] = useState(initial.company_name);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const dirty = companyName.trim() !== stored.trim();

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setSaved(false);
    const result = await updateSettingsAction({ company_name: companyName });
    setSaving(false);
    if ("error" in result) {
      setError(result.error);
      return;
    }
    setCompanyName(result.settings.company_name);
    setStored(result.settings.company_name);
    setSaved(true);
    setTimeout(() => setSaved(false), 3000);
  };

  return (
    <form onSubmit={handleSave}>
      <SetupCard
        id="report-branding"
        icon={<Building2 style={{ width: 22, height: 22, color: "var(--accent-primary)" }} />}
        title="Report branding"
        subtitle="Shown as the issuing organisation on PDF reports"
      >
        <label style={{ display: "block" }}>
          <span className="detail-field-label">Company / Consultancy Name</span>
          <input
            type="text"
            className="settings-input"
            value={companyName}
            placeholder="e.g. Carlink Consultancy"
            onChange={(e) => {
              setCompanyName(e.target.value);
              setSaved(false);
            }}
          />
        </label>
        {error && <div className="setup-error" style={{ marginTop: 12 }}>{error}</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", alignItems: "center", gap: 12, marginTop: 12 }}>
          {saved && (
            <span style={{ fontSize: 12, color: "var(--badge-green-text)", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 4 }}>
              <Check style={{ width: 13, height: 13 }} /> Saved
            </span>
          )}
          <button type="submit" className="btn-primary-modern" disabled={saving || !dirty} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <Save style={{ width: 14, height: 14 }} /> {saving ? "Saving…" : "Save branding"}
          </button>
        </div>
      </SetupCard>
    </form>
  );
}

/** Settings -> Company (admins): whether people's own AI keys can be read,
 * the last backup (round 3), the company AI key, the Telegram bot, reports
 * from the public (release P6), WhatsApp, report branding and data retention
 * (counts only, app/reports/retention.py). */
export function CompanyClient({
  settings,
  setup,
  retention = null,
}: {
  settings: AppSettings;
  setup: SetupStatus;
  retention?: RetentionStatus | null;
}) {
  const bot = botHandle(setup.telegramBotUsername);
  const botLink = botUrl(setup.telegramBotUsername);
  const connected = setup.telegramAccountsConnected;

  return (
    <>
      <AiKeyStorageStatus storage={setup.aiKeyStorage} />

      {/* First, because a missing backup is the one thing here that loses
          data; the rest are services that can be set up later. */}
      <BackupsCard backup={setup.lastBackup} tooOld={setup.backupTooOld} />

      <CompanyAiKeysCard envKeyConfigured={setup.geminiEnvKeyConfigured} />

      <DetectionProfileCard profile={setup.detectionProfile} />

      {/* The bot's name and how many accounts are connected (release P5,
          GET /system/info). */}
      <SetupCard
        id="telegram-bot"
        icon={<Send style={{ width: 22, height: 22, color: "var(--accent-cyan)" }} />}
        title="Telegram bot (company)"
        subtitle="People file cases by chat once they connect their Telegram in My settings"
        helpUrl="https://t.me/BotFather"
        helpLabel="Create a bot and get a token from @BotFather"
        testKey="telegram"
        status={{
          ok: setup.telegramConfigured,
          label: setup.telegramConfigured ? "Configured" : "Not set up",
        }}
      >
        <div className="settings-info-row">
          <span className="settings-info-label">Bot token</span>
          <span style={{ fontSize: 13, fontWeight: 600 }}>
            {setup.telegramConfigured ? "Set on the server" : "Not set"}
            {setup.telegramConfigured && (
              <span className="settings-readonly-tag" style={{ marginLeft: 8 }}>Environment</span>
            )}
          </span>
        </div>
        {setup.telegramConfigured && (
          <div className="settings-info-row">
            <span className="settings-info-label">Bot</span>
            {bot && botLink ? (
              <a href={botLink} target="_blank" rel="noopener noreferrer" className="company-tg-bot">
                {bot}
              </a>
            ) : (
              <span className="company-tg-unknown">Not known yet. It shows once the bot has started.</span>
            )}
          </div>
        )}
        {connected !== null && (
          <div className="settings-info-row">
            <span className="settings-info-label">Accounts connected</span>
            <span style={{ fontFamily: "var(--font-mono)", fontSize: 13, fontWeight: 600 }}>{connected}</span>
          </div>
        )}
        <div className="settings-info-row">
          <span className="settings-info-label">Reports filed via Telegram</span>
          <span style={{ fontFamily: "var(--font-mono)", fontSize: 13, fontWeight: 600 }}>{setup.telegramReports}</span>
        </div>
      </SetupCard>

      <PublicReportsCard initial={settings} />

      <SetupCard
        id="whatsapp"
        icon={<MessageCircle style={{ width: 22, height: 22, color: "var(--badge-green-text)" }} />}
        title="WhatsApp"
        subtitle="Optional — file reports over WhatsApp via Twilio"
        helpUrl="https://console.twilio.com/"
        helpLabel="Get your credentials from the Twilio Console"
        testKey="whatsapp"
        status={{
          ok: setup.whatsappConfigured,
          label: setup.whatsappConfigured ? "Configured" : "Not set up",
        }}
      >
        <div className="settings-info-row">
          <span className="settings-info-label">Twilio credentials</span>
          <span style={{ fontSize: 13, fontWeight: 600 }}>
            {setup.whatsappConfigured ? "Set on the server" : "Not set"}
          </span>
        </div>
        <div className="settings-info-row">
          <span className="settings-info-label">Reports filed via WhatsApp</span>
          <span style={{ fontFamily: "var(--font-mono)", fontSize: 13, fontWeight: 600 }}>{setup.whatsappReports}</span>
        </div>
        <p className="setup-note">
          Known limitation: drafting and confirmation work, but the finished PDF isn&apos;t sent back over
          WhatsApp — Twilio can only attach media it can fetch from a public URL, and reports are stored locally.
        </p>
      </SetupCard>

      <BrandingCard initial={settings} />

      <DataRetentionCard status={retention} />
    </>
  );
}
