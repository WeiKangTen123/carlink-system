"use client";

import { useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Clock, FolderOpen, ImagePlus, Lightbulb, Loader2, Pause, PencilLine, RotateCcw, Sparkles, UploadCloud, X } from "lucide-react";
import { fileUrl } from "@/lib/api";
import { HOURLY_FOOTER, HOURLY_LINE } from "@/lib/hourlyHold";
import { formatBytes, UPLOAD_RETRY_DELAYS_MS, type IntakePhoto, type IntakeStage } from "@/lib/intake";
import { uploadTotals } from "@/lib/uploadPacing";
import { uploadTip } from "@/lib/uploadTip";

/** retrying: a transient failure, waiting out its backoff before the next try.
 * paused: the link is too slow for this photo right now; kept, not sent yet,
 * tried again by itself (lib/uploadPacing.ts) -- or, with `hourly`, held for
 * the account's hourly photo limit until Retry or the hour is over
 * (lib/hourlyHold.ts). */
export type UploadStatus = "queued" | "uploading" | "retrying" | "paused" | "done" | "duplicate" | "failed" | "rejected";

export type UploadItem = {
  key: string;
  file: File;
  name: string;
  size: number;
  position: number;
  status: UploadStatus;
  /** Automatic retries used so far (transient failures only). */
  attempts: number;
  /** Bytes sent of the current try, while uploading (each try starts at 0). */
  sent?: number;
  /** Every byte of the current try is sent; the server's answer is awaited. */
  waiting?: boolean;
  /** The full message, shown in the tile's tooltip. */
  error?: string;
  /** A few words shown on the tile itself. */
  reason?: string;
  /** The server refused the file itself (unreadable, too big, case full):
   * no Retry, only Remove. */
  permanent?: boolean;
  /** Paused for the account's hourly photo limit (lib/hourlyHold.ts), not
   * for a slow link: only Retry or the hour sends it. */
  hourly?: boolean;
};

/** Every file in a drop, including the contents of dropped folders.
 *
 * The entries are taken synchronously, before the first await: a
 * DataTransfer's items are only readable during the drop event itself. */
async function filesFromDrop(dt: DataTransfer): Promise<File[]> {
  const entries = Array.from(dt.items)
    .map((item) => (item.kind === "file" ? item.webkitGetAsEntry?.() : null))
    .filter((e): e is FileSystemEntry => Boolean(e));
  if (entries.length === 0) return Array.from(dt.files);

  const files: File[] = [];
  async function walk(entry: FileSystemEntry): Promise<void> {
    if (entry.isFile) {
      files.push(await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject)));
    } else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader();
      // readEntries returns at most ~100 entries per call; keep reading
      // until it returns an empty batch.
      for (;;) {
        const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
        if (batch.length === 0) break;
        for (const child of batch) await walk(child);
      }
    }
  }
  for (const entry of entries) await walk(entry);
  return files;
}

type Props = {
  photos: IntakePhoto[];
  uploads: UploadItem[];
  stage: IntakeStage | null;
  /** Free text for the AI's read (IntakeSession.reporter_notes): deleted
   * when the case is filed, never printed. */
  notes: string;
  onNotesChange: (notes: string) => void;
  /** The AI is reading the case: its result is merged into this form when
   * it finishes, so the form can't change meanwhile. */
  locked: boolean;
  maxPhotos: number;
  maxPhotoBytes: number;
  busy: boolean;
  onFiles: (files: File[]) => void;
  /** Retries every failed upload that may still work (not the refused ones). */
  onRetryFailed: () => void;
  /** Paused photos (the link too slow for them) go again now. */
  onResume: () => void;
  /** Photos held for the hourly limit: one goes now, the rest once it is in. */
  onRetryHourly: () => void;
  /** Photos held for the hourly limit: all removed, to carry on with the
   * photos already in. */
  onRemoveHeld: () => void;
  onRetryUpload: (key: string) => void;
  /** Drops a failed or waiting upload from the queue. */
  onRemoveUpload: (key: string) => void;
  onDismissRejected: () => void;
  onRemovePhoto: (photoId: string) => void;
  onStart: () => void;
  onContinue: () => void;
  /** AI is off for this account: the main button goes to the facts step
   * instead of offering an AI run the API would refuse. */
  aiOff?: boolean;
  onFillByHand?: () => void;
  /** Set when a filing was cut off (filing_interrupted): the main button
   * goes to File case, not to a fresh (paid) AI run. */
  onFileCase?: () => void;
  /** INTAKE_USER_FIELDS on (lib/uploadTip.userFieldsOn: GET /auth/me, or
   * GET /intake/{id} once there is a draft): the odometer reading is the
   * user's to type in, so the tip asks for the photo without saying the AI
   * reads it. */
  userFields?: boolean;
};

export function UploadStep({
  photos,
  uploads,
  stage,
  notes,
  onNotesChange,
  locked,
  maxPhotos,
  maxPhotoBytes,
  busy,
  onFiles,
  onRetryFailed,
  onResume,
  onRetryHourly,
  onRemoveHeld,
  onRetryUpload,
  onRemoveUpload,
  onDismissRejected,
  onRemovePhoto,
  onStart,
  onContinue,
  aiOff = false,
  onFillByHand,
  onFileCase,
  userFields = false,
}: Props) {
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);

  // The bar moves with the bytes sent, not only with finished photos: one
  // phone-camera photo on a slow link takes about a minute (QA-G12-10).
  const totals = uploadTotals(uploads);
  const finished = totals.finished;
  const inFlight = uploads.filter((u) => u.status === "queued" || u.status === "uploading" || u.status === "retrying");
  // Paused for a slow link; held for the hourly photo limit (both unsent).
  const paused = uploads.filter((u) => u.status === "paused" && !u.hourly);
  const held = uploads.filter((u) => u.status === "paused" && u.hourly);
  const removeHeldText = held.length === 1 ? "Remove it" : `Remove these ${held.length}`;
  const failed = uploads.filter((u) => u.status === "failed");
  const retryable = failed.filter((u) => !u.permanent);
  const refused = failed.length - retryable.length;
  const duplicates = uploads.filter((u) => u.status === "duplicate").length;
  const rejected = uploads.filter((u) => u.status === "rejected");
  const pct = totals.pct;
  const unsorted = photos.filter((p) => !p.kind).length;
  const running = stage === "sorting" || stage === "reading";

  function handleInput(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files || []);
    // Reset so choosing the same files again still fires onChange.
    e.target.value = "";
    if (files.length) onFiles(files);
  }

  async function handleDrop(e: React.DragEvent) {
    e.preventDefault();
    setDragging(false);
    const files = await filesFromDrop(e.dataTransfer);
    if (files.length) onFiles(files);
  }

  let primary: { label: string; action: () => void; icon: React.ReactNode };
  if (running) {
    primary = { label: "View AI progress", action: onContinue, icon: <Loader2 className="spin" style={{ width: 15, height: 15 }} /> };
  } else if (onFileCase) {
    primary = { label: "Next: file the case", action: onFileCase, icon: <CheckCircle2 style={{ width: 15, height: 15 }} /> };
  } else if (aiOff && onFillByHand) {
    primary = { label: "Next: fill in the cover page", action: onFillByHand, icon: <PencilLine style={{ width: 15, height: 15 }} /> };
  } else if (stage === "ready" && unsorted === 0) {
    primary = { label: "Next: check the photo sort", action: onContinue, icon: <CheckCircle2 style={{ width: 15, height: 15 }} /> };
  } else if (stage === "ready") {
    primary = { label: `Sort ${unsorted} new photo${unsorted === 1 ? "" : "s"} & re-read`, action: onStart, icon: <Sparkles style={{ width: 15, height: 15 }} /> };
  } else if (stage === "failed") {
    primary = { label: "Retry AI processing", action: onStart, icon: <RotateCcw style={{ width: 15, height: 15 }} /> };
  } else {
    primary = { label: "Start AI processing", action: onStart, icon: <Sparkles style={{ width: 15, height: 15 }} /> };
  }
  const canStart = !busy && inFlight.length === 0 && paused.length === 0 && held.length === 0 && (photos.length > 0 || notes.trim().length > 0);

  /** A tile for a photo not in yet: on its way, paused, held or failed. */
  const pendingTile = (u: UploadItem) => (
    <div
      key={u.key}
      className={`intake-tile pending ${u.status} ${u.permanent ? "permanent" : ""}`}
      title={u.error ? `${u.name}: ${u.error}` : u.name}
    >
      {u.status === "failed" || u.status === "retrying" || u.status === "paused" ? (
        <>
          <span className="intake-tile-reason">
            {u.status === "failed" ? (
              <AlertTriangle style={{ width: 11, height: 11, flexShrink: 0 }} />
            ) : u.status === "paused" && u.hourly ? (
              <Clock style={{ width: 11, height: 11, flexShrink: 0 }} />
            ) : u.status === "paused" ? (
              <Pause style={{ width: 11, height: 11, flexShrink: 0 }} />
            ) : (
              <RotateCcw style={{ width: 11, height: 11, flexShrink: 0 }} />
            )}
            <span>{u.reason || "Upload failed"}</span>
          </span>
          <span className="intake-tile-name">{u.name}</span>
          <span className="intake-tile-actions">
            {u.status === "retrying" ? (
              <span className="intake-muted">
                Retry {u.attempts} of {UPLOAD_RETRY_DELAYS_MS.length}…
              </span>
            ) : (
              !u.permanent && (
                <button type="button" className="intake-link" onClick={() => onRetryUpload(u.key)} aria-label={`Retry ${u.name}`}>
                  Retry
                </button>
              )
            )}
            <button type="button" className="intake-link" onClick={() => onRemoveUpload(u.key)} aria-label={`Remove ${u.name} from the upload queue`}>
              Remove
            </button>
          </span>
        </>
      ) : (
        <>
          <Loader2 className={u.status === "uploading" ? "spin" : ""} style={{ width: 18, height: 18, color: "var(--text-muted)" }} />
          <span className="intake-tile-name">{u.name}</span>
          {u.status === "uploading" && u.waiting && <span className="intake-tile-name">Sent · saving…</span>}
          {u.status === "uploading" && !u.waiting && u.size > 0 && (
            <span className="intake-tile-name">{Math.floor((100 * Math.min(u.size - 1, u.sent ?? 0)) / u.size)}%</span>
          )}
        </>
      )}
    </div>
  );

  return (
    <section className="card intake-panel">
      <div className="intake-panel-head">
        <h2>Photos</h2>
        <span className="intake-muted">
          {photos.length} / {maxPhotos} photos
        </span>
      </div>

      <div
        className={`intake-dropzone ${dragging ? "dragging" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={(e) => {
          // Moving onto the buttons or text inside still counts as over the zone.
          if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
          setDragging(false);
        }}
        onDrop={handleDrop}
      >
        <UploadCloud style={{ width: 30, height: 30, color: "var(--accent-primary)" }} />
        <div className="intake-dropzone-title">Drop photos or a whole case folder here</div>
        <div className="intake-muted">
          JPG · PNG · WEBP · HEIC · up to {formatBytes(maxPhotoBytes)} each · up to {maxPhotos} photos per case
        </div>
        <div className="intake-dropzone-actions">
          <button type="button" className="btn-secondary-modern" onClick={() => fileInput.current?.click()}>
            <ImagePlus style={{ width: 14, height: 14 }} /> Browse photos
          </button>
          <button type="button" className="btn-secondary-modern" onClick={() => folderInput.current?.click()}>
            <FolderOpen style={{ width: 14, height: 14 }} /> Choose folder
          </button>
        </div>
        <input ref={fileInput} type="file" accept="image/*,.heic" multiple hidden onChange={handleInput} />
        <input
          ref={folderInput}
          type="file"
          multiple
          hidden
          onChange={handleInput}
          {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
        />
      </div>
      {/* Field review (contract 7): with these the AI can read the vehicle
          details; without them every one is left for a person. */}
      <div className="intake-photo-tip">
        <Lightbulb aria-hidden style={{ width: 14, height: 14, flexShrink: 0, marginTop: 1, color: "var(--badge-amber-text)" }} />
        <span>{uploadTip(userFields)}</span>
      </div>

      {totals.count > 0 && (
        <div className="intake-upload-status">
          <div className="intake-progress-row">
            <span>
              {inFlight.length > 0 || paused.length > 0 ? "Uploading" : "Uploaded"} {finished} / {totals.count}
            </span>
            <div className="intake-progress">
              <div className="intake-progress-fill" style={{ width: `${pct}%` }} />
            </div>
            <span className="intake-muted">{pct}%</span>
          </div>
          <div className="intake-upload-notes">
            {inFlight.length > 0 && (
              <span className="intake-muted">
                {totals.waiting > 0 && totals.sending === 0 && inFlight.length === totals.waiting
                  ? "All sent · waiting for the server…"
                  : `${totals.sentBytes > 0 ? formatBytes(totals.sentBytes) : "0 KB"} of ${formatBytes(totals.totalBytes)} sent`}
              </span>
            )}
            {paused.length > 0 && (
              <span className="intake-chip warn">
                {paused.length} paused ·
                <button type="button" className="intake-link" onClick={onResume}>
                  Resume
                </button>
              </span>
            )}
            {held.length > 0 && (
              <span className="intake-chip warn" role="status">
                {held.length} waiting · {HOURLY_LINE} ·
                <button type="button" className="intake-link" onClick={onRetryHourly}>
                  Retry
                </button>
                {" · "}
                <button
                  type="button"
                  className="intake-link"
                  onClick={onRemoveHeld}
                  aria-label={`${removeHeldText}: the photo${held.length === 1 ? "" : "s"} waiting for the hourly limit`}
                >
                  {removeHeldText}
                </button>
              </span>
            )}
            {retryable.length > 0 && (
              <span className="intake-chip danger">
                {retryable.length} failed ·
                <button type="button" className="intake-link" onClick={onRetryFailed}>
                  Retry all
                </button>
              </span>
            )}
            {refused > 0 && (
              <span className="intake-chip danger">
                {refused} refused by the server
              </span>
            )}
            {duplicates > 0 && <span className="intake-chip">{duplicates} duplicate{duplicates === 1 ? "" : "s"} skipped</span>}
          </div>
        </div>
      )}

      {rejected.length > 0 && (
        <div className="intake-rejected" role="status">
          <div className="intake-rejected-head">
            <AlertTriangle style={{ width: 14, height: 14, flexShrink: 0 }} />
            <span>
              {rejected.length} file{rejected.length === 1 ? " was" : "s were"} not added
            </span>
            <button type="button" className="intake-icon-btn" onClick={onDismissRejected} aria-label="Dismiss the list of files not added">
              <X style={{ width: 13, height: 13 }} />
            </button>
          </div>
          <ul>
            {rejected.map((r) => (
              <li key={r.key}>
                <span className="intake-rejected-name" title={r.name}>
                  {r.name}
                </span>
                <span className="intake-rejected-why">{r.error}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {(photos.length > 0 || inFlight.length > 0 || paused.length > 0 || held.length > 0 || failed.length > 0) && (
        <div className="intake-tile-grid">
          {photos.map((p) => (
            <div key={p.id} className="intake-tile" title={p.name}>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={fileUrl(p.thumb_url)} alt={p.label || p.name} loading="lazy" />
              {p.label && <span className="intake-tile-label">{p.label}</span>}
              <button
                type="button"
                className="intake-tile-remove"
                onClick={() => onRemovePhoto(p.id)}
                aria-label={`Remove ${p.name}`}
                disabled={running}
              >
                <X style={{ width: 12, height: 12 }} />
              </button>
            </div>
          ))}
          {[...inFlight, ...paused, ...failed].map(pendingTile)}
          {held.map(pendingTile)}
        </div>
      )}

      <label className="intake-field-wide">
        Notes for the AI <span className="intake-optional">(optional; helps the AI read the case, not kept on the case)</span>
        <textarea
          rows={3}
          placeholder="e.g. Rear-ended at PIE exit 12 while stationary in traffic..."
          value={notes}
          onChange={(e) => onNotesChange(e.target.value)}
          disabled={locked}
        />
      </label>

      <div className="intake-footer">
        <span className="intake-muted">
          {inFlight.length > 0
            ? "Waiting for uploads to finish…"
            : held.length > 0
              ? HOURLY_FOOTER
              : paused.length > 0
              ? "Some photos are paused: the connection is too slow for them. They are sent by themselves when it is better, or press Resume."
              : photos.length === 0
              ? "Add photos to start. Your draft saves automatically."
              : aiOff
                ? "AI is off for your account, so you'll fill in the cover page yourself."
                : "The AI sorts every photo, then reads the vehicle facts and damage."}
        </span>
        <button type="button" className="btn-primary-modern" onClick={primary.action} disabled={!running && !canStart}>
          {primary.icon} {primary.label}
        </button>
      </div>
    </section>
  );
}
