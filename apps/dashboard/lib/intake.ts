/** Browser-side client for the New Intake wizard (apps/bot-service/app/api/intake.py).
 *
 * Unlike the rest of lib/api.ts this is called straight from the browser,
 * not through Server Actions: a real case is 40-80 photos uploaded a few at a
 * time in parallel, and Server Actions run one at a time with a 25MB body cap.
 * In prod API_BASE_URL is the same-origin /api path nginx proxies to FastAPI
 * (nginx allows 30MB per request; the API caps a photo at 25MB); in local
 * dev it's the API port, which CORS allows.
 * apiFetch sends the sign-in cookie, and if the session has ended mid-intake
 * it tells SessionGuard, which offers to sign in again without leaving the
 * page -- everything on screen is kept and the failed step can be retried. */
import {
  AI_OFF_CODES,
  API_BASE_URL,
  apiFetch,
  noteSignedOut,
  refusalMessage,
  type CasePermissions,
  type DamageSummaryItem,
  type DecideRequest,
  type DecideResult,
  type Owner,
  type PublicSubmissionInfo,
  type ReportData,
  type SecondLook,
  type SecondLookItem,
} from "./api";
import type { ComponentsMap } from "./addComponent";
import type { AiRead } from "./coverForm";
import { POLICE_YES, policeFields, policeSectionAnswer } from "./policeReport";
import type { Review } from "./review";
import {
  UPLOAD_ANSWER_MS,
  UPLOAD_FLOOR_BYTES_PER_S,
  UPLOAD_STALL_MS,
  UploadWatch,
  uploadCapMs,
  type LinkMeter,
  type WatchVerdict,
} from "./uploadPacing";

/** "finalizing": File case was pressed and the server is turning the draft
 * into a case (round 3, B1a). It normally lasts a second or two; a draft
 * left in it for over 10 minutes (the server restarted mid-filing) reads as
 * "failed" with error_code FILING_INTERRUPTED, and File case works again. */
export type IntakeStage = "uploading" | "sorting" | "reading" | "finalizing" | "ready" | "failed";

/** Each stage in a few words, for a status line. */
export const STAGE_LABELS: Record<IntakeStage, string> = {
  uploading: "Adding photos",
  sorting: "Sorting photos...",
  reading: "Reading key photos...",
  finalizing: "Filing the case...",
  ready: "Ready",
  failed: "Stopped",
};

/** error_code of a draft whose filing was cut short (see IntakeStage). Not
 * an AI refusal -- nothing is wrong with anyone's key, so no AI-off banner:
 * the person just presses File case again. */
export const FILING_INTERRUPTED = "filing_interrupted";

/** The API's words for FILING_INTERRUPTED, for a draft whose `error` came
 * back empty. */
export const FILING_INTERRUPTED_MESSAGE = "Filing stopped before it finished (the server restarted). Press File case again.";

export function isFilingInterrupted(state: { stage: IntakeStage; error_code?: string | null } | null | undefined): boolean {
  return Boolean(state && state.stage === "failed" && state.error_code === FILING_INTERRUPTED);
}

/** Mirrors PHOTO_KINDS in apps/bot-service/app/ai/triage.py. */
export const PHOTO_KINDS = [
  "damage",
  "overview",
  "log_card",
  "vin_plate",
  "police_report",
  "document",
  "odometer",
  "tyre",
  "interior",
  "scene",
  "third_party",
  "other",
] as const;
export type PhotoKind = (typeof PHOTO_KINDS)[number];

export const PHOTO_KIND_LABELS: Record<PhotoKind, string> = {
  damage: "Damage close-ups",
  overview: "Overall / corners",
  log_card: "Log card",
  vin_plate: "Chassis / VIN plate",
  police_report: "Police report",
  document: "Other documents",
  odometer: "Odometer",
  tyre: "Tyres",
  interior: "Interior",
  scene: "Scene / road",
  third_party: "Third-party vehicle",
  other: "Other",
};

/** Photo kinds whose content is vehicle/claim facts rather than damage --
 * the review screen lists these as where the facts were read from. */
export const DOCUMENT_KINDS: PhotoKind[] = ["log_card", "vin_plate", "police_report", "document", "odometer"];

export type IntakePhoto = {
  id: string;
  /** P01, P02... in case order -- shifts if an earlier photo is deleted. */
  label: string;
  position: number;
  name: string;
  size_bytes: number;
  url: string;
  thumb_url: string;
  preview_url: string;
  kind: PhotoKind | null;
  area: string | null;
  quality: "good" | "blurry" | "unusable" | null;
  shows_damage: boolean;
  /** The one damaged part the sorter says this photo shows best (a
   * canonical part name), or null. Set by sorting only; regrouping a photo
   * doesn't change it. */
  part: string | null;
  note: string | null;
  kind_source: "ai" | "surveyor";
  excluded: boolean;
};

export type IntakeState = {
  id: string;
  status: string;
  created_at: string;
  /** Step 3B: the learned components the draft uses (lib/addComponent.ts);
   * absent when it uses none. */
  components?: ComponentsMap;
  /** What the AI filled, what to check, what only a person knows (lib/review.ts); absent from an older API. */
  review?: Review | null;
  stage: IntakeStage;
  progress: { done: number; total: number };
  /** When the current stage began (ISO with offset), for elapsed time and
   * the estimate of time left. Null on drafts from before it was recorded. */
  stage_started_at: string | null;
  error: string | null;
  /** Why the last run stopped, when the AI was refused for the person who
   * started it (one of AI_OFF_CODES in lib/api.ts); null otherwise, and
   * cleared on the next start. Absent from an API before release P4. */
  error_code?: string | null;
  /** Who started the run that stopped, and whether that was the signed-in
   * user. The AI runs on the key of whoever presses Start or Retry, so a
   * stop because of someone else's key is theirs to fix, not the viewer's.
   * Absent from an API before they were added: read as the viewer's own. */
  error_by?: { id: string; name: string; username: string } | null;
  error_mine?: boolean;
  reporter_notes: string;
  read_photo_ids: string[];
  /** F1 (INTAKE_MAIN_READ_FALLBACK): set when the newest reading's main read
   * failed and the list comes from the area reads ("The overall read
   * failed because Google was busy..."), and (A5) a line "Areas not
   * checked: rear (Google was busy), close-ups (time ran out). ..." when an
   * area read gave no answer -- a line each; null otherwise, absent from an
   * older API. The review step shows it as a banner. */
  read_notice?: string | null;
  photos: IntakePhoto[];
  data: ReportData;
  limits: { max_photos: number; max_photo_bytes: number };
  /** True while INTAKE_USER_FIELDS is on (app/reports/user_fields.py): the
   * workshop and the odometer reading are the user's to type in, never
   * the AI's. Absent while it is off, and from an older API. */
  user_fields?: boolean;
  /** Null when the draft is Unassigned. */
  owner: Owner | null;
  /** What the signed-in user may do with this draft; the API checks again. */
  permissions: CasePermissions;
  /** Who sent it, on a report from the public (release P6); null or absent
   * otherwise. With no owner it is still in the Public Inbox, and the
   * wizard sends the browser there (/inbox/{id}). */
  public_submission?: PublicSubmissionInfo | null;
  /** What the AI last read for the cover fields, and the photo each came
   * from ("P03"): GET /intake/{id} sends them like GET /reports/{id} does
   * (filing.ai_read_for). The review step shows them as "(P03)" tags beside
   * a field that still says what the AI said. Absent on an older API: no
   * tags. Never printed. */
  ai_read?: AiRead;
  ai_read_photos?: Record<string, string> | null;
};

export const ALLOWED_PHOTO_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp", ".heic"];

/** A failed intake API call. `status` is null when no answer came back at
 * all (offline, connection dropped, or the request timed out). `code` is the
 * API's error code (AI_OFF_CODES, draft_limit, case_limit, disk_full, not_allowed...),
 * when it sent one; the message is then already in plain words. */
export class IntakeRequestError extends Error {
  readonly status: number | null;
  readonly code: string | null;
  readonly timedOut: boolean;
  /** How long the server asked us to wait (Retry-After), in ms. */
  readonly retryAfterMs: number | null;
  /** A photo upload stopped as too slow: the link's average then (bytes a
   * second), which photos may still go at (review R2-L2). */
  readonly linkBytesPerSec: number | null;

  constructor(
    message: string,
    status: number | null,
    opts: { timedOut?: boolean; retryAfterMs?: number | null; code?: string | null; linkBytesPerSec?: number | null } = {}
  ) {
    super(message);
    this.name = "IntakeRequestError";
    this.status = status;
    this.code = opts.code ?? null;
    this.timedOut = Boolean(opts.timedOut);
    this.retryAfterMs = opts.retryAfterMs ?? null;
    this.linkBytesPerSec = opts.linkBytesPerSec ?? null;
  }
}

// Worth sending again unchanged: the request was fine, the connection or the
// server wasn't (nginx answers 502/504 while the API restarts).
const TRANSIENT_STATUSES = new Set([408, 429, 500, 502, 503, 504]);
// Sending the same request again can't help: an unreadable or unsupported
// file, one over the size cap, a full or already-finalized case.
const PERMANENT_STATUSES = new Set([400, 404, 409, 413, 415, 422]);
// Refusals that sending again won't fix, whatever their status (disk_full
// is 507, not_allowed 403).
const PERMANENT_CODES = new Set<string>([...AI_OFF_CODES, "draft_limit", "case_limit", "disk_full", "not_allowed"]);
// The hourly photo budget of an account without staff access (429
// rate_limited, the API's words in the tooltip; system check S-M2): not
// sent again by itself -- it won't clear in seconds -- but not permanent
// either, so the person can press Retry later.
const HOURLY_LIMIT_CODE = "rate_limited";

/** IntakeRequestError codes of a photo upload the page gave up
 * (uploadIntakePhoto): nothing sent for UPLOAD_STALL_MS, or the link too
 * slow for the photo (lib/uploadPacing.ts). Never the API's own codes. */
const UPLOAD_STALLED = "upload_stalled";
const UPLOAD_TOO_SLOW = "upload_too_slow";

/** The upload was stopped because the link is too slow for the photo: the
 * wizard then pauses it, and the waiting photos the link can't carry either
 * (review M2, R2-M1). */
export function isTooSlow(e: unknown): boolean {
  return e instanceof IntakeRequestError && e.code === UPLOAD_TOO_SLOW;
}

/** The photo was refused for the account's hourly photo limit: the wizard
 * then holds every photo still waiting (lib/hourlyHold.ts; review M2 of
 * PR #148). */
export function isHourlyLimit(e: unknown): boolean {
  return e instanceof IntakeRequestError && e.code === HOURLY_LIMIT_CODE;
}

/** No answer, or an answer that says "try again later". Not a photo that
 * went too slowly to finish (UPLOAD_TOO_SLOW): sending it again by itself
 * would only spend more mobile data; the person may press Retry. */
export function isTransientFailure(e: unknown): boolean {
  return (
    e instanceof IntakeRequestError &&
    e.code !== HOURLY_LIMIT_CODE &&
    e.code !== UPLOAD_TOO_SLOW &&
    (e.status === null || TRANSIENT_STATUSES.has(e.status))
  );
}

/** The server refused the request itself; retrying it won't change that. */
export function isPermanentFailure(e: unknown): boolean {
  if (!(e instanceof IntakeRequestError)) return false;
  return (e.code !== null && PERMANENT_CODES.has(e.code)) || (e.status !== null && PERMANENT_STATUSES.has(e.status));
}

/** A few words for a failed upload's tile; the full message goes in its tooltip. */
export function uploadFailureReason(e: unknown): string {
  if (!(e instanceof IntakeRequestError)) return "Upload failed";
  if (e.code === UPLOAD_STALLED) return "Connection stalled";
  if (e.code === UPLOAD_TOO_SLOW) return "Connection too slow";
  if (e.timedOut) return "Timed out";
  if (e.code === "disk_full") return "Server full";
  if (e.code === "not_allowed") return "Not allowed";
  if (e.code === HOURLY_LIMIT_CODE) return "Hourly limit";
  switch (e.status) {
    case null:
      return "No connection";
    case 400:
      return /unsupported/i.test(e.message) ? "Unsupported type" : "Not a readable photo";
    case 401:
    case 403:
      return "Signed out";
    case 404:
      return "Draft not found";
    case 408:
    case 504:
      return "Timed out";
    case 409:
      if (/limit|at most/i.test(e.message)) return "Case is full";
      return /being turned/i.test(e.message) ? "Case is being created" : "Case already created";
    case 413:
      return "Too large";
    case 415:
      return "Unsupported type";
    case 429:
      return "Server busy";
    case 502:
    case 503:
      return "Server unavailable";
    default:
      return e.status >= 500 ? "Server error" : `Failed (${e.status})`;
  }
}

/** Plain words for an error page with no JSON detail (nginx's own pages). */
function statusMessage(res: Response): string {
  switch (res.status) {
    case 408:
    case 504:
      return `The server took too long to answer (${res.status})`;
    case 413:
      return "Too large for the server (413)";
    case 429:
      return "Too many requests at once -- the server asked to slow down (429)";
    case 502:
    case 503:
      return `The server is restarting or unavailable (${res.status}). Try again in a moment`;
    default:
      return `Request failed (${res.status} ${res.statusText})`;
  }
}

function retryAfterMs(res: Response): number | null {
  const value = res.headers.get("Retry-After");
  if (!value) return null;
  const seconds = Number(value);
  if (Number.isFinite(seconds)) return Math.max(0, seconds * 1000);
  const at = Date.parse(value);
  return Number.isNaN(at) ? null : Math.max(0, at - Date.now());
}

/** timeoutMs: give up (and throw a timed-out IntakeRequestError) if no
 * answer has started arriving by then. No limit if unset. */
async function call<T>(path: string, init: RequestInit = {}, opts: { timeoutMs?: number } = {}): Promise<T> {
  const controller = opts.timeoutMs ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), opts.timeoutMs) : undefined;
  let res: Response;
  try {
    res = await apiFetch(`${API_BASE_URL}/intake${path}`, {
      cache: "no-store",
      ...init,
      ...(controller ? { signal: controller.signal } : {}),
    });
  } catch {
    if (controller?.signal.aborted)
      throw new IntakeRequestError(`No answer from the server after ${Math.round((opts.timeoutMs ?? 0) / 1000)}s`, null, { timedOut: true });
    throw new IntakeRequestError("Couldn't reach the server. Check the connection", null);
  } finally {
    clearTimeout(timer);
  }
  return readAnswer<T>(res);
}

/** The JSON of an answer, or the IntakeRequestError a refusal is. */
async function readAnswer<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail: unknown;
    let code: string | null = null;
    try {
      const body = await res.json();
      detail = body?.detail;
      code = typeof body?.code === "string" ? body.code : null;
    } catch {
      // not JSON -- fall through to the status text
    }
    // A detail that is not a sentence (FastAPI's validation errors put a
    // list there) falls through to the status text.
    const message = refusalMessage(code, detail) || statusMessage(res);
    throw new IntakeRequestError(message, res.status, { retryAfterMs: retryAfterMs(res), code });
  }
  return res.json();
}

const jsonInit = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const createIntake = () => call<{ id: string }>("", { method: "POST" });

export const getIntake = (id: string) => call<IntakeState>(`/${id}`);

/** Whether the AI runs for the signed-in user right now (GET /auth/me
 * `ai_allowed`), asked fresh: the wizard checks again when its tab comes
 * back into view, as the person may have fixed their AI key in Settings
 * meanwhile. Null when it couldn't be told. */
export async function fetchAiAllowed(): Promise<boolean | null> {
  try {
    const res = await apiFetch(`${API_BASE_URL}/auth/me`, { cache: "no-store" }, { timeoutMs: 8000 });
    if (!res.ok) return null;
    const me = await res.json();
    return typeof me?.ai_allowed === "boolean" ? me.ai_allowed : null;
  } catch {
    return null;
  }
}

/** Waits before each automatic retry of an upload that failed transiently
 * (see isTransientFailure): three retries after the first try. */
export const UPLOAD_RETRY_DELAYS_MS = [2000, 5000, 12000];

/** The error a photo upload the page gave up is (uploadIntakePhoto): its
 * tile's words come from uploadFailureReason. */
export function uploadGivenUp(verdict: WatchVerdict | null, bytes: number, linkBytesPerSec: number | null = null): IntakeRequestError {
  switch (verdict) {
    case "stalled":
      return new IntakeRequestError(`Nothing sent for ${UPLOAD_STALL_MS / 1000}s: the connection stalled`, null, {
        timedOut: true,
        code: UPLOAD_STALLED,
      });
    case "no_answer":
      return new IntakeRequestError(`Sent, but no answer from the server after ${UPLOAD_ANSWER_MS / 1000}s`, null, {
        timedOut: true,
      });
    case "too_slow":
      return new IntakeRequestError(
        `The connection is too slow for this photo (under ${UPLOAD_FLOOR_BYTES_PER_S / 1024} KB/s on average; ` +
          `it would take over ${Math.round(uploadCapMs(bytes) / 60_000)} min). Retry on a better connection (Wi-Fi)`,
        null,
        { timedOut: true, code: UPLOAD_TOO_SLOW, linkBytesPerSec }
      );
    default:
      return new IntakeRequestError("The upload was stopped", null);
  }
}

/** An XMLHttpRequest's answer as a fetch Response, so it is read the way
 * every other call's is (readAnswer, the sign-in check). Throws for a
 * status or status text the Response class refuses (the caller catches). */
function responseOf(xhr: XMLHttpRequest): Response {
  const headers = new Headers();
  for (const line of xhr.getAllResponseHeaders().split(/\r?\n/)) {
    const at = line.indexOf(":");
    if (at <= 0) continue;
    try {
      headers.append(line.slice(0, at).trim(), line.slice(at + 1).trim());
    } catch {
      // a header the Headers class won't take: not one read here
    }
  }
  // These statuses carry no body (the Response constructor refuses one).
  const body = [204, 205, 304].includes(xhr.status) ? null : xhr.responseText;
  return new Response(body, { status: xhr.status, statusText: xhr.statusText, headers });
}

export type UploadOptions = {
  /** Bytes of this try sent so far (the form's own bytes included). */
  onProgress?: (sent: number) => void;
  /** Every byte of this try is sent; the server's answer is awaited. */
  onSent?: () => void;
  /** The link's meter, shared by every upload of the page: this try adds
   * its bytes to it, and is judged "too slow" on the link as a whole. */
  link?: LinkMeter;
  /** A paused photo tried by itself to see whether the link is better:
   * judged sooner (UploadWatch, review R3-L2). */
  probe?: boolean;
};

/** POST /intake/{id}/photos: one photo, sent exactly as it is (the file's
 * own bytes, in the same multipart form as before; never resized or
 * re-encoded, so what is stored and what the AI later reads are unchanged).
 *
 * XMLHttpRequest rather than fetch, because only it tells how many bytes
 * have gone. A try is given up when it stops moving, not after a flat two
 * minutes (lib/uploadPacing.ts UploadWatch); the bytes feed the progress
 * bar (QA-G12-10). The promise always settles, once. */
export function uploadIntakePhoto(
  id: string,
  file: File,
  position: number,
  opts: UploadOptions = {}
): Promise<{ photo?: IntakePhoto; duplicate_of?: string }> {
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("position", String(position));
  return new Promise((resolve, reject) => {
    const link = opts.link;
    const xhr = new XMLHttpRequest();
    const watch = new UploadWatch(file.size, Date.now(), link ? link.total : null, Boolean(opts.probe));
    let verdict: WatchVerdict | null = null;
    const checks: { timer?: ReturnType<typeof setInterval> } = {};
    const stop = () => clearInterval(checks.timer);
    xhr.upload.onprogress = (e) => {
      const now = Date.now();
      const moved = watch.progress(now, e.loaded);
      if (moved <= 0) return;
      link?.add(now, moved);
      opts.onProgress?.(e.loaded);
    };
    xhr.upload.onload = () => {
      watch.allSent(Date.now());
      opts.onSent?.();
    };
    xhr.onload = () => {
      stop();
      let res: Response;
      try {
        res = responseOf(xhr);
      } catch {
        // A status or status text the Response class refuses (review L1).
        reject(new IntakeRequestError(`The server's answer could not be read (${xhr.status})`, xhr.status >= 100 ? xhr.status : null));
        return;
      }
      // As apiFetch does: a signed-out answer tells SessionGuard.
      noteSignedOut(res)
        .then(() => readAnswer<{ photo?: IntakePhoto; duplicate_of?: string }>(res))
        .then(resolve, reject);
    };
    xhr.onerror = () => {
      stop();
      reject(new IntakeRequestError("Couldn't reach the server. Check the connection", null));
    };
    xhr.onabort = () => {
      stop();
      reject(uploadGivenUp(verdict, file.size, watch.tooSlowRate));
    };
    try {
      xhr.open("POST", `${API_BASE_URL}/intake/${id}/photos`);
      // As apiFetch's credentials "include" (local dev serves the API from
      // another port; in production it is same-origin either way).
      xhr.withCredentials = true;
      xhr.send(form);
    } catch {
      reject(new IntakeRequestError("Couldn't start the upload. Check the connection", null));
      return;
    }
    // Started only once the request is under way (review L1).
    checks.timer = setInterval(() => {
      verdict = watch.check(Date.now(), link ? link.total : null);
      if (verdict) xhr.abort();
    }, 1000);
  });
}

export const updateIntakePhoto = (id: string, photoId: string, patch: { kind?: PhotoKind; excluded?: boolean }) =>
  call<{ ok: boolean }>(`/${id}/photos/${photoId}`, jsonInit("PATCH", patch));

/** keepalive: sent as the page is hidden or closed (a delete still inside
 * its undo window). */
export const deleteIntakePhoto = (id: string, photoId: string, opts: { keepalive?: boolean } = {}) =>
  call<{ deleted: string }>(`/${id}/photos/${photoId}`, { method: "DELETE", keepalive: opts.keepalive });

/** keepalive lets the save outlive the page -- used when the tab is being
 * hidden or closed (the browser caps such bodies at 64KB, ample for a form). */
/** Answers second_look too (contract 10) when a part put on the list by
 * hand brought its own linked parts: the suggestions as stored now, and
 * (since the review, L7) "linked", those new ones alone -- what the wizard
 * adds to its own copy (lib/findings withSavedLook takes either shape). */
export const saveIntakeData = (id: string, data: ReportData, reporterNotes?: string, opts: { keepalive?: boolean } = {}) =>
  call<{ ok: boolean; second_look?: SecondLook | null; linked?: SecondLookItem[] | null }>(`/${id}/data`, {
    ...jsonInit("PUT", { data: prepareForSave(data), reporter_notes: reporterNotes }),
    keepalive: opts.keepalive,
  });

export const processIntake = (id: string, mode: "all" | "read") =>
  call<IntakeState>(`/${id}/process`, jsonInit("POST", { mode }));

export const finalizeIntake = (id: string, data: ReportData) =>
  call<{ id: string }>(`/${id}/finalize`, jsonInit("POST", { data: prepareForSave(data) }));

/** Add / Not damaged / Undo on a draft's suggestion (contract9.md section
 * 4.4): POST /intake/{id}/suggestions. The server stamps who and when and
 * keeps second_look itself (a whole-draft save never changes it); an add
 * answers with the item it appended, for the wizard's local draft. 409
 * "running" while the AI reads the case. */
export const decideIntakeSuggestion = (id: string, body: DecideRequest) =>
  call<DecideResult>(`/${id}/suggestions`, jsonInit("POST", body));

/** The draft as PUT /intake/{id}/data and finalize take it (without
 * second_look, which the server keeps itself): blank people
 * rows dropped, the police flags mirrored into the flat fields older readers
 * use, damaged_parts kept in step with damage_summary. The whole draft goes,
 * cover_page included (the server protects it on a re-read). The old
 * vehicle_details summary string is no longer built: nothing printed reads
 * it, and the case page falls back to it only when vehicle_info has no
 * plate, make or model -- which the cover page on step 3 asks for. */
export function prepareForSave(data: ReportData): ReportData {
  // second_look is the server's (contract 9): it is never sent back, so a
  // stale copy can't be taken for a decision, and the keepalive save stays
  // small.
  const { second_look: _serverOwned, ...rest } = data;
  void _serverOwned;
  data = rest;
  const police = data.police_report || { reported_to_police: false };
  // Yes / No / Not known (c9): reported_to_police (Yes) and said_no (No),
  // sent both ways so a changed answer clears the other. The flat flag is
  // set for a Yes only.
  const answer = policeSectionAnswer(police);
  const damage: DamageSummaryItem[] = (data.damage_summary || []).filter((d) => d.part && d.part.trim());
  return {
    ...data,
    description: data.description || "",
    category: data.category?.length ? data.category : ["Vehicle Collision or Damage"],
    people_involved: (data.people_involved || []).filter((p) => p.name && p.name.trim()),
    witnesses: (data.witnesses || []).filter((w) => w.name && w.name.trim()),
    damage_summary: damage,
    damaged_parts: damage.map((d) => d.part),
    reported_to_authorities: answer === POLICE_YES,
    authority_reference: police.report_number || null,
    police_report: { ...police, ...policeFields(answer) },
  };
}

/** Damage items point at a photo as "@<photo id>" until the case is created
 * (P-numbers shift while photos can still be added or deleted). */
export function photoForReference(ref: string | null | undefined, photos: IntakePhoto[]): IntakePhoto | undefined {
  if (!ref || !ref.startsWith("@")) return undefined;
  return photos.find((p) => p.id === ref.slice(1));
}

export function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}
