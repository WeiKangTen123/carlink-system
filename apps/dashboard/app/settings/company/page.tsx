import {
  BACKUP_STALE_HOURS,
  getAppSettings,
  getRetentionStatus,
  getSystemInfo,
  type DetectionProfile,
  type DetectionProfileValue,
  type LastBackup,
  type SystemInfo,
} from "@/lib/api";
import type { AiKeyStorageView } from "../AiKeyStorageStatus";
import { AdminOnly } from "../AdminOnly";
import { CompanyClient } from "../CompanyClient";
import { isAdminUser, settingsUser } from "../gate";

/** ai_key_storage as the page shows it, or null when the API didn't send
 * a usable one (older APIs don't send it at all). */
function aiKeyStorageOf(system: SystemInfo): AiKeyStorageView | null {
  const s = system.ai_key_storage;
  if (!s || typeof s.state !== "string" || !s.state) return null;
  return { state: s.state, detail: typeof s.detail === "string" && s.detail.trim() ? s.detail : null };
}

/** A lane or release as the card shows it: a short word, else null. */
function stampWord(value: unknown): string | null {
  return typeof value === "string" && /^[0-9A-Za-z][0-9A-Za-z._-]{0,39}$/.test(value) ? value : null;
}

/** detection_profile as the page shows it (C1), or null when the API didn't
 * send a usable one: an id, plain values, and the lane and release beside
 * it (null when an older API doesn't send them). */
function detectionProfileOf(system: SystemInfo): DetectionProfile | null {
  const p = system.detection_profile;
  if (!p || typeof p.id !== "string" || !/^[0-9a-f]{6,40}$/.test(p.id) || !p.values || typeof p.values !== "object") {
    return null;
  }
  const values: Record<string, DetectionProfileValue> = {};
  for (const [name, value] of Object.entries(p.values)) {
    if (value === null || ["string", "number", "boolean"].includes(typeof value)) values[name] = value;
  }
  return { id: p.id, values, lane: stampWord(p.lane), release: stampWord(p.release) };
}

/** Whether the last recorded backup is older than BACKUP_STALE_HOURS.
 * Worked out here on the server, so the red/green of the Backups card can't
 * differ between the server's render and the browser's (hydration). A date
 * that can't be read counts as too old: the screen can't vouch for it. */
function backupTooOld(backup: LastBackup | null | undefined): boolean {
  if (!backup) return false;
  const at = Date.parse(backup.at);
  if (Number.isNaN(at)) return true;
  return Date.now() - at > BACKUP_STALE_HOURS * 3600 * 1000;
}

/** Settings -> Company (admins). The role is checked here, before any
 * admin-only call: everyone else gets the lock card and nothing loads. */
export default async function CompanySettingsPage() {
  const me = await settingsUser();
  if (!isAdminUser(me)) return <AdminOnly />;

  // Real, live reads: the company name from the app_settings table, system
  // info read from the running config.
  // And the data retention periods with the last run's counts (null: not readable).
  const [settings, system, retention] = await Promise.all([getAppSettings(), getSystemInfo(), getRetentionStatus()]);

  // Narrowed deliberately: passing the whole system object would serialize
  // the rate-limit interval, storage paths and other internals into the
  // page payload, where they'd be readable in the HTML source even though
  // nothing renders them. This page only receives the facts it shows. The
  // model chains are among them now, on purpose: the Detection profile card
  // (C1) lists every AI switch by name and value, admins only, with no key,
  // token, URL or folder in it.
  const setup = {
    geminiEnvKeyConfigured: system.ai.api_key_configured,
    telegramConfigured: system.channels.telegram_configured,
    whatsappConfigured: system.channels.whatsapp_configured,
    telegramReports: system.channels.reports_by_channel.telegram ?? 0,
    whatsappReports: system.channels.reports_by_channel.whatsapp ?? 0,
    aiKeyStorage: aiKeyStorageOf(system),
    // Release P5. Null when the API doesn't say (older than P5).
    telegramBotUsername: system.telegram?.bot_username || null,
    telegramAccountsConnected:
      typeof system.telegram?.accounts_connected === "number" ? system.telegram.accounts_connected : null,
    // Round 3 B1b. Null: no backup recorded -- also when the API is older
    // than round 3 or couldn't be reached, which is equally "can't vouch
    // for a backup".
    lastBackup: system.last_backup ?? null,
    backupTooOld: backupTooOld(system.last_backup),
    // C1: the AI switches and their id, with the lane and release -- names
    // and values only (the API never puts a key, token, URL or folder in it).
    detectionProfile: detectionProfileOf(system),
  };

  return <CompanyClient settings={settings} setup={setup} retention={retention} />;
}
