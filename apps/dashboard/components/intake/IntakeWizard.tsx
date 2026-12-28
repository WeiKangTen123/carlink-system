"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle, ArrowLeft, Bot, Check, Lightbulb, Loader2, Lock, Save, Send, X } from "lucide-react";
import { aiOffMessage, isAiOffCode, ownerLabel, type AiOffCode, type ReportData, type Taxonomy } from "@/lib/api";
import { AiFixLink } from "@/components/AiFixLink";
import { CaseNotFound } from "@/components/CaseNotFound";
import { canViewAllCases, useCurrentUser } from "@/components/CurrentUser";
import { SamePlateWarning } from "@/components/SamePlateWarning";
import { undecidedCount, withSavedLook } from "@/lib/findings";
import { filingProblems, focusFor, type FilingProblem } from "@/lib/reviewChecks";
import { useLeaveGuard } from "@/lib/leaveGuard";
import { AUTO_RESUME_MS, LinkMeter, isUnsent, linkTooSlowFor, mayStartUpload, wakeGapMs } from "@/lib/uploadPacing";
import { HOURLY_HOLD_MS, dropHeld, heldOnlyCount, holdForHour, holdThese, isHeldForHour, releaseAll, releaseOne } from "@/lib/hourlyHold";
import { userFieldsOn } from "@/lib/uploadTip";
import {
  ALLOWED_PHOTO_EXTENSIONS,
  FILING_INTERRUPTED_MESSAGE,
  IntakeRequestError,
  STAGE_LABELS,
  createIntake,
  deleteIntakePhoto,
  fetchAiAllowed,
  finalizeIntake,
  formatBytes,
  getIntake,
  isFilingInterrupted,
  isHourlyLimit,
  isPermanentFailure,
  isTooSlow,
  isTransientFailure,
  processIntake,
  saveIntakeData,
  updateIntakePhoto,
  uploadFailureReason,
  uploadIntakePhoto,
  UPLOAD_RETRY_DELAYS_MS,
  type IntakePhoto,
  type IntakeStage,
  type IntakeState,
  type PhotoKind,
} from "@/lib/intake";
import { afterPageSettles } from "@/components/LazyThumb";
import { lazyPart, PartLoading } from "@/components/lazyPart";
import type { RevealRequest } from "./ReviewStep";
import { UndoToast } from "./UndoToast";
import { UploadStep, type UploadItem } from "./UploadStep";

// New case opens on step 1 (photos): the later steps, the filing check and
// a public sender's card load their code when first needed, and once the
// page has settled (prefetchLaterSteps), so the first script is smaller
// (QA-G12 speed). Once fetched, a step opens at once, with no "Loading…" in
// between; one whose code can't be fetched says so in its place and the
// draft on screen stays (lazyPart). None of them is drawn on the server:
// they need the draft, which the browser loads.
const SortStep = lazyPart(
  dynamic(() => import("./SortStep").then((m) => m.SortStep), { ssr: false, loading: () => <PartLoading /> }),
  () => import("./SortStep").then((m) => m.SortStep),
);
const ReviewStep = lazyPart(
  dynamic(() => import("./ReviewStep").then((m) => m.ReviewStep), { ssr: false, loading: () => <PartLoading /> }),
  () => import("./ReviewStep").then((m) => m.ReviewStep),
);
const PartiesStep = lazyPart(
  dynamic(() => import("./PartiesStep").then((m) => m.PartiesStep), { ssr: false, loading: () => <PartLoading /> }),
  () => import("./PartiesStep").then((m) => m.PartiesStep),
);
const FilingCheckDialog = lazyPart(
  dynamic(() => import("./ReviewCheckDialogs").then((m) => m.FilingCheckDialog), { ssr: false, loading: () => <PartLoading floating /> }),
  () => import("./ReviewCheckDialogs").then((m) => m.FilingCheckDialog),
  { floating: true },
);
const PublicSenderCard = lazyPart(
  dynamic(() => import("@/components/inbox/PublicSenderCard").then((m) => m.PublicSenderCard), { ssr: false }),
  () => import("@/components/inbox/PublicSenderCard").then((m) => m.PublicSenderCard),
);

function prefetchLaterSteps() {
  void SortStep.prefetch();
  void ReviewStep.prefetch();
  void PartiesStep.prefetch();
  void FilingCheckDialog.prefetch();
}

type Step = 1 | 2 | 3 | 4;

const STEPS: { n: Step; label: string }[] = [
  { n: 1, label: "Photos" },
  { n: 2, label: "Sort photos" },
  { n: 3, label: "Cover page & damage" },
  { n: 4, label: "Parties" },
];

// Photos the link is too slow for wait, paused (review M2, R2-M1): kept, not
// tried, still "uploading" for the leave warning, and tried again by
// themselves when the connection may be better.
const PAUSED_REASON = "Paused: too slow";
const PAUSED_MESSAGE =
  "Not sent yet: the connection is too slow for this photo right now (under 4 KB/s). It is sent by itself when the connection is better, or press Resume";

type NetInfo = EventTarget & { type?: string; effectiveType?: string };
/** The connection's kind (Chrome on Android: cellular or wifi, and 2g..4g),
 * to tell a real change from a passing one. */
function connectionKind(): string {
  const c = typeof navigator === "undefined" ? undefined : (navigator as unknown as { connection?: NetInfo }).connection;
  return c ? `${c.type ?? ""}/${c.effectiveType ?? ""}` : "";
}
// Repaint the bytes-sent progress at most this often (the browser reports
// it many times a second, and each repaint renders the wizard).
const PROGRESS_PAINT_MS = 500;
// A server's Retry-After can ask for a longer wait before an automatic
// upload retry than UPLOAD_RETRY_DELAYS_MS, up to this.
const MAX_RETRY_AFTER_MS = 60_000;
// How long "Photo deleted · Undo" stays up before the delete is sent.
const DELETE_UNDO_MS = 8000;
const POLL_MS = 2000;
const AUTOSAVE_MS = 1500;
const DEFAULT_MAX_PHOTOS = 150;
const DEFAULT_MAX_BYTES = 25 * 1024 * 1024;
const FALLBACK_SEVERITIES = ["Minor", "Moderate", "Severe"];

const EMPTY_DATA: ReportData = {
  description: "",
  category: ["Vehicle Collision or Damage"],
  people_involved: [],
  witnesses: [],
  reported_to_authorities: false,
};

const isRunning = (stage: IntakeStage | null | undefined) => stage === "sorting" || stage === "reading";

/** The API's answer once a draft has become a case (GET /intake/{id} and
 * POST /intake/{id}/finalize both say so): the case page is where to go. */
const isCaseNow = (e: unknown) => e instanceof Error && e.message.includes("already been turned into a case");

function stepFor(state: IntakeState): Step {
  // Being filed, or a filing cut short by a restart (round 3, B1a): back
  // to Parties, where File case is, not to the photos.
  if (state.stage === "finalizing" || isFilingInterrupted(state)) return 4;
  if (state.stage === "ready") return 3;
  if (state.stage === "uploading" || state.photos.length === 0) return 1;
  return 2;
}

const byPosition = (a: IntakePhoto, b: IntakePhoto) => a.position - b.position;

// How often the wizard may ask GET /auth/me again while AI is off (the tab's
// focus and visibility events often come in pairs).
const AI_RECHECK_MIN_MS = 3000;

/** The freshest word on whether the AI runs for this person, newer than the
 * signed-in user loaded with the page: from a Start or Retry the API took or
 * refused, a run that stopped, or a check when the tab came back into view.
 * `code` and `said`: why it's off, when known (AI_OFF_CODES, and the API's
 * words for it). */
type AiNow = { allowed: boolean; code: AiOffCode | null; said: string | null };

type Props = {
  initialDraftId: string | null;
  taxonomy: Taxonomy;
};

export function IntakeWizard({ initialDraftId, taxonomy }: Props) {
  const router = useRouter();
  const user = useCurrentUser();
  const [draftId, setDraftId] = useState<string | null>(initialDraftId);
  const [state, setState] = useState<IntakeState | null>(null);
  const [data, setData] = useState<ReportData>(EMPTY_DATA);
  const [notes, setNotes] = useState("");
  const [step, setStep] = useState<Step>(1);
  useEffect(() => afterPageSettles(prefetchLaterSteps), []);
  const [loading, setLoading] = useState(Boolean(initialDraftId));
  // Set when an existing draft couldn't be loaded. Nothing may be saved
  // then: the form is empty, and saving it would wipe the draft on the
  // server (the "Save & exit" button used to do exactly that).
  const [loadError, setLoadError] = useState<string | null>(null);
  // The API said 404: no such draft, or not one this account may open.
  const [missing, setMissing] = useState(false);
  // A report from the public nobody has taken yet (release P6): it opens in
  // the Public Inbox, read-only, until someone takes it.
  const [toInbox, setToInbox] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Null until something newer than the page's signed-in user says whether
  // the AI runs for this person (see AiNow). Off: offer to fill the case in
  // by hand instead, and say why and what to do about it.
  const [aiNow, setAiNow] = useState<AiNow | null>(null);
  const lastAiCheckRef = useRef(0);
  const [savedAt, setSavedAt] = useState<Date | null>(null);
  const [busy, setBusy] = useState<null | "saving" | "starting" | "finalizing">(null);
  // Edits not yet on the server. Saved automatically shortly after the
  // last change (previously only on a step change, so leaving the page
  // from step 3 silently lost everything typed there).
  const [dirty, setDirty] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  // Photos regrouped/excluded/deleted since the AI last read the case.
  const [regrouped, setRegrouped] = useState(false);
  const [aiSkipped, setAiSkipped] = useState(false);
  // When each photo was last uploaded, regrouped or (un)excluded here, and
  // when the last AI run began -- so step 2 can tell which unread photos the
  // read never saw. Client-side only, like `regrouped`: lost on reload.
  const [changedAt, setChangedAt] = useState<ReadonlyMap<string, number>>(() => new Map());
  const [readStartedAt, setReadStartedAt] = useState(0);
  // The "Photo deleted · Undo" toast; version restarts its countdown bar.
  const [deleteToast, setDeleteToast] = useState<{ count: number; version: number } | null>(null);
  // Phase 1 F (P-parts 5.2): the damaged-parts rows the check before
  // filing found, while its dialog is open; and the row its [Go to it]
  // asks the Review step to bring into view.
  const [filingCheck, setFilingCheck] = useState<FilingProblem[] | null>(null);
  const [reveal, setReveal] = useState<RevealRequest | null>(null);

  // The upload queue lives in refs: uploads finish out of order and each
  // completion schedules the next, so reading it through React state would
  // see stale snapshots. `uploads` is just the rendered copy.
  const uploadsRef = useRef<UploadItem[]>([]);
  const activeRef = useRef(0);
  // The upload link's measured speed, which sets how many go up at once.
  const [linkMeter] = useState(() => new LinkMeter());
  const progressPaintRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Uploads still sending bytes (the others in flight await the answer).
  const sendingRef = useRef<Set<string>>(new Set());
  // The link's average (bytes a second) photos are paused at: set when a
  // photo is stopped as too slow, or the link averaged too little for one.
  // Photos it can't carry wait, smaller ones go on (review M2, R2-L2).
  const pausedRateRef = useRef<number | null>(null);
  const pausedAtRef = useRef(0);
  const connAtPauseRef = useRef("");
  // The one try after AUTO_RESUME_MS (once per pause, until a photo is in).
  const resumeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const timedResumeUsedRef = useRef(false);
  // The paused photo tried by itself; the rest follow once it is in.
  const probeKeyRef = useRef<string | null>(null);
  // The probe was started by a wake or the timer (not a Retry press): it is
  // judged sooner (R3-L2).
  const probeByItselfRef = useRef(false);
  // Probes in a row that did not get their photo in: wakes back off (R3-L2).
  const failedProbesRef = useRef(0);
  // The page is gone (an in-app link after the leave warning): an upload
  // still running then starts, pauses or resumes nothing (review R3-L3).
  const unmountedRef = useRef(false);
  const resumeRef = useRef<(mode: "probe" | "all") => void>(() => {});
  // The account's hourly photo limit reached (429 rate_limited): nothing
  // more is sent until the person presses Retry or the hour is over
  // (lib/hourlyHold.ts; review M2 of PR #148). The photo sent first after
  // the hold; the rest follow once it is in.
  const hourlyHoldRef = useRef(false);
  const hourlyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hourlyFirstRef = useRef<string | null>(null);
  // The link's speed measured once: then a fast link takes 3 at once.
  const measuredRef = useRef(false);
  const draftIdRef = useRef<string | null>(initialDraftId);
  const creatingRef = useRef<Promise<string> | null>(null);
  const stageRef = useRef<IntakeStage | null>(null);
  // Latest values for the save paths that run outside React's render cycle
  // (tab hidden/closed), where state would be a stale snapshot.
  const loadedRef = useRef(!initialDraftId);
  const dataRef = useRef<ReportData>(EMPTY_DATA);
  const notesRef = useRef("");
  const dirtyRef = useRef(false);
  // Bumped on every edit, so a save that finishes after further typing
  // doesn't mark those newer edits as saved.
  const editVersionRef = useRef(0);
  // Deleted photos inside their undo window: gone from the screen, not yet
  // from the server. The DELETE goes out when the window ends, or sooner
  // whenever the wizard moves on (see flushDeletes).
  const pendingDeletesRef = useRef<Map<string, IntakePhoto>>(new Map());
  const deleteTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Deletes sent and not yet answered; true if they all went through.
  const flushingRef = useRef<Promise<boolean> | null>(null);
  // `regrouped` as it was before this batch of deletes, for Undo to put back.
  const regroupedBeforeDeleteRef = useRef<boolean | null>(null);
  // The latest flushDeletes, for timers and page-hide listeners set up once.
  const flushDeletesRef = useRef<(opts?: { keepalive?: boolean }) => Promise<boolean>>(async () => true);
  dataRef.current = data;
  notesRef.current = notes;
  dirtyRef.current = dirty;

  function editData(update: (d: ReportData) => ReportData) {
    setData(update);
    editVersionRef.current += 1;
    setDirty(true);
  }

  function editNotes(value: string) {
    setNotes(value);
    editVersionRef.current += 1;
    setDirty(true);
  }

  const reviewTaxonomy: Taxonomy = {
    ...taxonomy,
    severities: taxonomy.severities.length ? taxonomy.severities : FALLBACK_SEVERITIES,
  };

  const applyState = useCallback((s: IntakeState, initial: boolean) => {
    const wasRunning = isRunning(stageRef.current);
    const finishedReading = wasRunning && s.stage === "ready";
    // A run this person started that stopped because the AI was refused for
    // them (their key stopped working mid-run, say): AI is off for them now.
    // Someone else's run stopping says nothing about this person's AI.
    if (wasRunning && s.stage === "failed" && isAiOffCode(s.error_code) && s.error_mine !== false) {
      setAiNow({ allowed: false, code: s.error_code, said: s.error });
    }
    stageRef.current = s.stage;
    // Photos waiting out their undo window are still on the server; keep
    // them off the screen.
    const hidden = pendingDeletesRef.current;
    setState(hidden.size ? { ...s, photos: s.photos.filter((p) => !hidden.has(p.id)) } : s);
    if (initial || finishedReading) {
      // The server's form replaces the local one -- only ever at these two
      // moments, never on routine polls, so typing isn't overwritten. After
      // a read the server has already merged the AI's facts with
      // everything the surveyor had saved (pipeline.merge_redraft), and
      // editing is locked while the AI runs, so nothing local is lost.
      setData({ ...EMPTY_DATA, ...s.data });
      setRegrouped(false);
      setDirty(false);
    }
    if (initial) {
      setNotes(s.reporter_notes || "");
      loadedRef.current = true;
    }
  }, []);

  const refresh = useCallback(async () => {
    const id = draftIdRef.current;
    if (!id) return;
    try {
      applyState(await getIntake(id), false);
    } catch (e) {
      // A File case whose answer was lost (502/504) may have finished on
      // the server: open the case rather than show its 409 as an error.
      if (isCaseNow(e)) {
        router.push(`/reports/${id}`);
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [applyState, router]);

  // Resume an existing draft (?draft=<id>).
  const [loadAttempt, setLoadAttempt] = useState(0);
  useEffect(() => {
    if (!initialDraftId) return;
    let cancelled = false;
    setLoading(true);
    setLoadError(null);
    getIntake(initialDraftId)
      .then((s) => {
        if (cancelled) return;
        if (s.public_submission && !s.owner) {
          // Never loaded into the form: nothing here may autosave it.
          setToInbox(true);
          router.replace(`/inbox/${initialDraftId}`);
          return;
        }
        applyState(s, true);
        setStep(stepFor(s));
      })
      .catch((e: Error) => {
        if (cancelled) return;
        if (isCaseNow(e)) {
          router.replace(`/reports/${initialDraftId}`);
          return;
        }
        if (e instanceof IntakeRequestError && e.status === 404) {
          setMissing(true);
          return;
        }
        setLoadError(e.message);
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [initialDraftId, applyState, router, loadAttempt]);

  // AI is off for this person: as the API last said, else as GET /auth/me
  // said when the page loaded. Unknown counts as on; the API decides.
  const aiOff = aiNow ? !aiNow.allowed : user?.ai_allowed === false;
  // Ask again whenever this tab comes back into view while AI is off: the
  // person may have fixed it in Settings, in the tab "Fix in Settings"
  // opened. Starting the AI is offered again as soon as it's on.
  useEffect(() => {
    if (!aiOff) return;
    const recheck = () => {
      if (document.visibilityState !== "visible") return;
      const now = Date.now();
      if (now - lastAiCheckRef.current < AI_RECHECK_MIN_MS) return;
      lastAiCheckRef.current = now;
      void fetchAiAllowed().then((allowed) => {
        if (allowed === null) return;
        setAiNow((prev) => (allowed ? { allowed: true, code: null, said: null } : { allowed: false, code: prev?.code ?? null, said: prev?.said ?? null }));
      });
    };
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("focus", recheck);
    return () => {
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("focus", recheck);
    };
  }, [aiOff]);

  // Poll while the AI works in the background, and while the server files
  // the case (stage "finalizing", round 3 B1a): a filing that finished
  // answers "already a case" (go there); one cut short by a restart reads
  // as failed / filing_interrupted after 10 minutes, with File case back.
  const running = isRunning(state?.stage);
  const filing = state?.stage === "finalizing";
  useEffect(() => {
    if ((!running && !filing) || !draftId) return;
    const timer = setInterval(() => {
      getIntake(draftId)
        .then((s) => applyState(s, false))
        .catch((e: unknown) => {
          if (filing && isCaseNow(e)) {
            router.replace(`/reports/${draftId}`);
            return;
          }
          // transient -- the next tick retries
        });
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [running, filing, draftId, applyState, router]);

  // Leaving mid-upload loses the rest of the queue (the File objects only
  // exist in this page), and leaving with unsaved edits loses those. The
  // browser's own prompt covers closing the tab and reloading; in-app links
  // (sidebar, breadcrumbs, "Back to cases") never fire beforeunload, so
  // those clicks are caught too (lib/leaveGuard.ts, shared with the case
  // page).
  // Paused photos count: not sent yet (review R2-M1).
  const uploading = uploads.some((u) => isUnsent(u.status));
  const unsafeToLeave = uploading || dirty;
  useLeaveGuard(unsafeToLeave, `${uploading ? "Photos are still uploading" : "You have unsaved changes"}. Leave this page anyway?`);
  // Only photos held for the hour are not in yet: step 4 says so, not
  // "Waiting for photos to finish uploading" (review R2-M1 of PR #148).
  const heldOnly = heldOnlyCount(uploads);

  // A hidden tab may be discarded or closed without warning; push unsaved
  // edits and deletes still inside their undo window out first. keepalive
  // lets the requests finish after the page goes.
  useEffect(() => {
    const flush = () => {
      if (document.visibilityState !== "hidden") return;
      void flushDeletesRef.current({ keepalive: true });
      const id = draftIdRef.current;
      if (!id || !dirtyRef.current || !loadedRef.current) return;
      if (isRunning(stageRef.current)) return;
      saveIntakeData(id, dataRef.current, notesRef.current, { keepalive: true })
        .then(() => setDirty(false))
        .catch(() => {
          // stays dirty; the next autosave retries
        });
    };
    const pageHide = () => void flushDeletesRef.current({ keepalive: true });
    document.addEventListener("visibilitychange", flush);
    window.addEventListener("pagehide", pageHide);
    return () => {
      document.removeEventListener("visibilitychange", flush);
      window.removeEventListener("pagehide", pageHide);
      // Leaving the wizard (an in-app link, Save & exit): the undo window
      // ends here too.
      void flushDeletesRef.current({ keepalive: true });
    };
  }, []);

  // Paused photos are tried again by themselves when the connection may be
  // better: back online, a new kind of connection, the tab shown again
  // (review R2-M1). Not within wakeGapMs of the pause (1 min, backing off to
  // 15 min after probes that fail), so a flapping connection can't burn data
  // try after try (R3-L2).
  useEffect(() => {
    unmountedRef.current = false;
    const wake = () => {
      if (Date.now() - pausedAtRef.current >= wakeGapMs(failedProbesRef.current)) resumeRef.current("probe");
    };
    const shown = () => {
      if (document.visibilityState === "visible") wake();
    };
    const changed = () => {
      if (connectionKind() !== connAtPauseRef.current) wake();
    };
    const conn = (navigator as unknown as { connection?: NetInfo }).connection;
    window.addEventListener("online", wake);
    document.addEventListener("visibilitychange", shown);
    conn?.addEventListener("change", changed);
    const timers = resumeTimerRef;
    const gone = unmountedRef;
    return () => {
      gone.current = true;
      window.removeEventListener("online", wake);
      document.removeEventListener("visibilitychange", shown);
      conn?.removeEventListener("change", changed);
      if (timers.current) clearTimeout(timers.current);
    };
  }, []);

  useEffect(() => {
    const hourly = hourlyTimerRef;
    return () => {
      if (hourly.current) clearTimeout(hourly.current);
    };
  }, []);

  async function ensureDraft(): Promise<string> {
    if (draftIdRef.current) return draftIdRef.current;
    if (!creatingRef.current) {
      creatingRef.current = createIntake()
        .then(({ id }) => {
          draftIdRef.current = id;
          setDraftId(id);
          // So a refresh, or coming back from the Drafts lane, resumes here.
          window.history.replaceState(null, "", `/reports/new?draft=${id}`);
          return id;
        })
        .catch((e) => {
          creatingRef.current = null;
          throw e;
        });
    }
    return creatingRef.current;
  }

  function syncUploads() {
    setUploads([...uploadsRef.current]);
  }

  function patchUpload(key: string, patch: Partial<UploadItem>) {
    uploadsRef.current = uploadsRef.current.map((u) => (u.key === key ? { ...u, ...patch } : u));
    syncUploads();
  }

  /** Bytes sent of an upload's current try: kept now, painted soon. */
  function noteSent(key: string, sent: number) {
    uploadsRef.current = uploadsRef.current.map((u) => (u.key === key && u.status === "uploading" ? { ...u, sent } : u));
    if (progressPaintRef.current) return;
    progressPaintRef.current = setTimeout(() => {
      progressPaintRef.current = null;
      syncUploads();
    }, PROGRESS_PAINT_MS);
  }

  function noteChanged(photoId: string) {
    const at = Date.now();
    setChangedAt((prev) => new Map(prev).set(photoId, at));
  }

  /** The link proved too slow at `rate` (bytes a second): photos it can't
   * carry wait, paused. The first pause also sets up the one timed try. */
  function pauseAt(rate: number) {
    if (unmountedRef.current) return;
    const was = pausedRateRef.current;
    pausedRateRef.current = was === null ? rate : Math.min(was, rate);
    if (was !== null) return;
    pausedAtRef.current = Date.now();
    connAtPauseRef.current = connectionKind();
    if (timedResumeUsedRef.current || resumeTimerRef.current) return;
    resumeTimerRef.current = setTimeout(() => {
      resumeTimerRef.current = null;
      timedResumeUsedRef.current = true;
      resumeRef.current("probe");
    }, AUTO_RESUME_MS);
  }

  /** Photos waiting to start that the link can't carry at the paused rate
   * become "paused": kept, no data spent on them; smaller ones go on
   * (review R2-L2). A probe held before it started has failed (R3-L1). */
  function holdQueue() {
    const rate = pausedRateRef.current;
    const held = (u: UploadItem) => rate !== null && u.status === "queued" && linkTooSlowFor(rate, u.size);
    if (!uploadsRef.current.some(held)) return;
    if (uploadsRef.current.some((u) => u.key === probeKeyRef.current && held(u))) {
      probeKeyRef.current = null;
      failedProbesRef.current += 1;
    }
    uploadsRef.current = uploadsRef.current.map((u) =>
      held(u) ? { ...u, status: "paused", reason: PAUSED_REASON, error: PAUSED_MESSAGE } : u
    );
    syncUploads();
  }

  /** Paused photos go back in the queue. "all": Resume, Retry, new photos.
   * "probe": by themselves (the connection may be better): one photo first,
   * the rest once it is in. Either way the old average is forgotten. */
  function resumePaused(mode: "probe" | "all") {
    if (unmountedRef.current) return;
    // Not the photos held for the hour: only Retry or the hour sends them.
    const paused = uploadsRef.current.filter((u) => u.status === "paused" && !u.hourly);
    // A probe whose photo is no longer on its way is over (review R3-L1).
    const probe = probeKeyRef.current;
    if (probe && !uploadsRef.current.some((u) => u.key === probe && (u.status === "queued" || u.status === "uploading" || u.status === "retrying"))) {
      probeKeyRef.current = null;
    }
    if (mode === "probe" && (!paused.length || probeKeyRef.current)) return;
    if (resumeTimerRef.current) clearTimeout(resumeTimerRef.current);
    resumeTimerRef.current = null;
    pausedRateRef.current = null;
    linkMeter.restartAverage();
    // One timed try per pause, whatever started the probe; it comes back
    // once a photo is in or the person presses something.
    timedResumeUsedRef.current = mode === "probe";
    if (mode === "all") failedProbesRef.current = 0;
    probeKeyRef.current = mode === "probe" ? paused[0].key : null;
    probeByItselfRef.current = mode === "probe";
    const back = new Set((mode === "probe" ? paused.slice(0, 1) : paused).map((u) => u.key));
    if (!back.size) return;
    uploadsRef.current = uploadsRef.current.map((u) =>
      back.has(u.key) ? { ...u, status: "queued", attempts: 0, error: undefined, reason: undefined } : u
    );
    syncUploads();
    pump();
  }
  resumeRef.current = resumePaused;

  /** A photo refused for the hour: every photo still waiting is held, and
   * the hold ends by itself after HOURLY_HOLD_MS (review M2 of PR #148). */
  function holdHourly() {
    if (unmountedRef.current) return;
    hourlyHoldRef.current = true;
    hourlyFirstRef.current = null;
    uploadsRef.current = holdForHour(uploadsRef.current);
    // A slow-link probe now held is simply over: the hour, not the link,
    // stopped it.
    if (uploadsRef.current.some((u) => u.key === probeKeyRef.current && isHeldForHour(u))) probeKeyRef.current = null;
    if (!hourlyTimerRef.current) {
      hourlyTimerRef.current = setTimeout(() => {
        hourlyTimerRef.current = null;
        releaseHourly();
      }, HOURLY_HOLD_MS);
    }
    syncUploads();
  }

  /** Retry pressed, or the hour over: one held photo goes first (`key`, the
   * tile pressed, else the first), the rest once it is in. */
  function releaseHourly(key?: string) {
    if (unmountedRef.current) return;
    if (hourlyTimerRef.current) clearTimeout(hourlyTimerRef.current);
    hourlyTimerRef.current = null;
    hourlyHoldRef.current = false;
    // A reading of the link from before the hold (up to an hour old) is
    // forgotten, as Retry does: otherwise the first photo could be paused as
    // too slow without being sent, and the rest wait on it (review R2-L1 of
    // PR #148).
    pausedRateRef.current = null;
    linkMeter.restartAverage();
    timedResumeUsedRef.current = false;
    failedProbesRef.current = 0;
    const { items, first } = releaseOne(uploadsRef.current, key);
    uploadsRef.current = items;
    hourlyFirstRef.current = first;
    syncUploads();
    pump();
  }

  /** The photo sent first after the hold was answered (in, or for another
   * reason than the hour): the photos still held go too. */
  function hourlyFirstAnswered(key: string) {
    if (hourlyFirstRef.current !== key) return;
    hourlyFirstRef.current = null;
    uploadsRef.current = releaseAll(uploadsRef.current);
    syncUploads();
  }

  function pump() {
    const id = draftIdRef.current;
    if (!id || unmountedRef.current) return;
    // How many go up at once: three keeps a 70-photo case moving (the server
    // does thumbnail work per upload); one at a time until the link is
    // measured, and while it is too slow for the next photo
    // (lib/uploadPacing.ts, QA-G12-10).
    for (;;) {
      // The hour's photo limit reached: photos added meanwhile are held
      // too, and nothing is sent (review M2 of PR #148).
      if (hourlyHoldRef.current) {
        if (uploadsRef.current.some((u) => u.status === "queued")) {
          uploadsRef.current = holdForHour(uploadsRef.current);
          // A slow-link probe held here is over too, as in holdHourly.
          if (uploadsRef.current.some((u) => u.key === probeKeyRef.current && isHeldForHour(u))) probeKeyRef.current = null;
          syncUploads();
        }
        break;
      }
      // The link has averaged too little over minutes for a waiting photo:
      // photos it can't carry pause (review M2).
      const avg = linkMeter.averageBytesPerSec(Date.now());
      if (avg !== null && uploadsRef.current.some((u) => u.status === "queued" && linkTooSlowFor(avg, u.size))) pauseAt(avg);
      holdQueue();
      const next = uploadsRef.current.find((u) => u.status === "queued");
      if (
        !next ||
        !mayStartUpload({
          active: activeRef.current,
          sending: sendingRef.current.size,
          linkBytesPerSec: linkMeter.bytesPerSec(Date.now()),
          nextBytes: next.size,
        })
      )
        break;
      activeRef.current += 1;
      sendingRef.current.add(next.key);
      patchUpload(next.key, { status: "uploading", sent: 0, waiting: false });
      uploadIntakePhoto(id, next.file, next.position, {
        link: linkMeter,
        probe: probeKeyRef.current === next.key && probeByItselfRef.current,
        onProgress: (sent) => {
          noteSent(next.key, sent);
          // The link's speed just measured: a fast one takes 3 at once (R2-L1).
          if (!measuredRef.current && linkMeter.bytesPerSec(Date.now()) !== null) {
            measuredRef.current = true;
            pump();
          }
        },
        onSent: () => {
          // Every byte gone: the answer is awaited, and in one-at-a-time
          // mode the next photo may start (review L5).
          sendingRef.current.delete(next.key);
          uploadsRef.current = uploadsRef.current.map((u) =>
            u.key === next.key && u.status === "uploading" ? { ...u, waiting: true } : u
          );
          syncUploads();
          pump();
        },
      })
        .then((res) => {
          // On a retry, "duplicate" almost always means the earlier try that
          // timed out did land after all -- it's this photo, not a repeat.
          patchUpload(next.key, {
            status: res.duplicate_of && next.attempts === 0 ? "duplicate" : "done",
            error: undefined,
            reason: undefined,
          });
          const photo = res.photo;
          if (photo) {
            noteChanged(photo.id);
            // The server numbers photos (P01, P02...) only when the case is
            // reloaded below; until then a placeholder, not a blank tile label.
            const shown = { ...photo, label: photo.label || "…" };
            // A poll or refresh may already have brought this photo in; adding
            // it again gave a duplicate tile (and a duplicate React key).
            setState((prev) =>
              prev && !prev.photos.some((p) => p.id === shown.id) ? { ...prev, photos: [...prev.photos, shown].sort(byPosition) } : prev
            );
          }
          // A photo is in: wakes stop backing off. The paused photo tried by
          // itself is in: the link carries photos again, so the rest go too.
          failedProbesRef.current = 0;
          if (probeKeyRef.current === next.key) resumePaused("all");
          hourlyFirstAnswered(next.key);
        })
        .catch((e: unknown) => {
          const error = e instanceof Error ? e.message : String(e);
          const reason = uploadFailureReason(e);
          if (isHourlyLimit(e)) {
            // Refused for the account's hourly limit: this photo and every
            // one still waiting are held, and nothing more is sent until
            // Retry or the hour is over (review M2 of PR #148).
            if (probeKeyRef.current === next.key) probeKeyRef.current = null;
            patchUpload(next.key, { status: "paused", hourly: true, error, reason });
            holdHourly();
          } else if (isTooSlow(e)) {
            // The link can't carry this photo now: it waits, paused, with the
            // waiting photos too big for the link (review M2, R2-M1).
            if (probeKeyRef.current === next.key) {
              probeKeyRef.current = null;
              failedProbesRef.current += 1;
            }
            patchUpload(next.key, { status: "paused", error, reason });
            pauseAt(e instanceof IntakeRequestError && e.linkBytesPerSec !== null ? e.linkBytesPerSec : 0);
            hourlyFirstAnswered(next.key);
          } else if (isTransientFailure(e) && next.attempts < UPLOAD_RETRY_DELAYS_MS.length) {
            const asked = e instanceof IntakeRequestError ? (e.retryAfterMs ?? 0) : 0;
            const wait = Math.min(MAX_RETRY_AFTER_MS, Math.max(UPLOAD_RETRY_DELAYS_MS[next.attempts], asked));
            patchUpload(next.key, { status: "retrying", attempts: next.attempts + 1, error, reason });
            setTimeout(() => {
              // Removed from the queue while it waited.
              if (!uploadsRef.current.some((u) => u.key === next.key && u.status === "retrying")) return;
              patchUpload(next.key, { status: "queued" });
              pump();
            }, wait);
          } else {
            if (probeKeyRef.current === next.key) {
              probeKeyRef.current = null;
              failedProbesRef.current += 1;
            }
            patchUpload(next.key, { status: "failed", error, reason, permanent: isPermanentFailure(e) });
            hourlyFirstAnswered(next.key);
          }
        })
        .finally(() => {
          activeRef.current -= 1;
          sendingRef.current.delete(next.key);
          pump();
          // Queue drained: reload once for the server's P-number labels.
          if (activeRef.current === 0 && !uploadsRef.current.some((u) => u.status === "queued" || u.status === "retrying")) refresh();
        });
    }
  }

  async function addFiles(files: File[]) {
    setError(null);
    const maxBytes = state?.limits.max_photo_bytes ?? DEFAULT_MAX_BYTES;
    const maxPhotos = state?.limits.max_photos ?? DEFAULT_MAX_PHOTOS;
    // Name order is camera order (IMG_0001.JPG, IMG_0002.JPG...), which is
    // the order a surveyor expects P01, P02... to follow.
    const sorted = [...files].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" }));
    let position =
      Math.max(-1, ...(state?.photos.map((p) => p.position) ?? []), ...uploadsRef.current.map((u) => u.position)) + 1;
    const pending = uploadsRef.current.filter((u) => isUnsent(u.status)).length;
    let room = maxPhotos - (state?.photos.length ?? 0) - pending;

    const items: UploadItem[] = [];
    for (const file of sorted) {
      // OS clutter from dropped folders (.DS_Store, Thumbs.db) isn't worth
      // reporting as a rejected file.
      if (file.name.startsWith(".") || /^(thumbs\.db|desktop\.ini)$/i.test(file.name)) continue;
      const ext = file.name.includes(".") ? file.name.slice(file.name.lastIndexOf(".")).toLowerCase() : "";
      let rejection: string | undefined;
      if (!ALLOWED_PHOTO_EXTENSIONS.includes(ext)) rejection = "Not a supported photo type";
      else if (file.size > maxBytes) rejection = `${formatBytes(file.size)} -- over the ${formatBytes(maxBytes)} limit`;
      else if (room <= 0) rejection = `Case limit of ${maxPhotos} photos reached`;
      else room -= 1;
      items.push({
        key: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
        file,
        name: file.name,
        size: file.size,
        position: rejection ? -1 : position++,
        status: rejection ? "rejected" : "queued",
        attempts: 0,
        error: rejection,
      });
    }
    uploadsRef.current = [...uploadsRef.current, ...items];
    syncUploads();
    if (!items.some((u) => u.status === "queued")) return;

    try {
      await ensureDraft();
      if (!state) await refresh();
      // New photos: the person wants them sent, so paused ones go again too.
      resumePaused("all");
      pump();
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      setError(`Couldn't start the draft: ${message}`);
      uploadsRef.current = uploadsRef.current.map((u) =>
        u.status === "queued" ? { ...u, status: "failed", error: message, reason: "Draft not started" } : u
      );
      syncUploads();
    }
  }

  /** Retries failed and paused uploads that may still work -- `key` for one
   * tile, or every one. Uploads the server refused (unreadable, too big, case
   * full) are left alone: sending them again can't help. */
  function retryUploads(key?: string) {
    // Held for the hour: Retry lifts the hold, one photo first (review M2
    // of PR #148).
    const hourly = uploadsRef.current.some((u) => isHeldForHour(u) && (key === undefined || u.key === key));
    const retried = new Set(
      uploadsRef.current
        .filter((u) => ((u.status === "failed" && !u.permanent) || u.status === "paused") && !u.hourly && (key === undefined || u.key === key))
        .map((u) => u.key)
    );
    if (uploadsRef.current.some(isHeldForHour)) {
      // Photos are held for the hour: the failed and paused photos retried
      // wait with them, so one photo still goes first -- the tile pressed,
      // else the first held -- and the rest once it is in (review R2-L2 of
      // PR #148).
      if (retried.size) {
        uploadsRef.current = holdThese(uploadsRef.current, retried);
        syncUploads();
      }
      if (hourly || retried.size) releaseHourly(key);
      return;
    }
    if (!retried.size) return;
    // Retry lifts a pause (too slow, review M2): the old average is forgotten.
    // One paused photo retried is tried as the probe: once it is in, the
    // other paused ones follow.
    if (resumeTimerRef.current) clearTimeout(resumeTimerRef.current);
    resumeTimerRef.current = null;
    pausedRateRef.current = null;
    probeKeyRef.current = key !== undefined && uploadsRef.current.some((u) => u.key === key && u.status === "paused") ? key : null;
    probeByItselfRef.current = false;
    timedResumeUsedRef.current = false;
    failedProbesRef.current = 0;
    linkMeter.restartAverage();
    uploadsRef.current = uploadsRef.current.map((u) =>
      retried.has(u.key) ? { ...u, status: "queued", attempts: 0, error: undefined, reason: undefined } : u
    );
    syncUploads();
    ensureDraft()
      .then(() => pump())
      .catch((e: Error) => {
        // Put them back to failed: left "queued" with no draft to upload
        // into, they would spin forever and keep Save & exit disabled.
        setError(e.message);
        uploadsRef.current = uploadsRef.current.map((u) =>
          retried.has(u.key) ? { ...u, status: "failed", error: e.message, reason: "Draft not started" } : u
        );
        syncUploads();
      });
  }

  /** Drops a failed, paused (or waiting-to-retry) upload from the queue. One mid-upload
   * can't be called back, so it stays. */
  function removeUpload(key: string) {
    if (probeKeyRef.current === key && !uploadsRef.current.some((u) => u.key === key && u.status === "uploading")) probeKeyRef.current = null;
    const wasHourlyFirst = hourlyFirstRef.current === key && !uploadsRef.current.some((u) => u.key === key && u.status === "uploading");
    uploadsRef.current = uploadsRef.current.filter((u) => u.key !== key || u.status === "uploading");
    syncUploads();
    // The photo to go first after the hour's hold removed before it was
    // answered: the next held photo goes first instead.
    if (wasHourlyFirst) {
      hourlyFirstRef.current = null;
      if (uploadsRef.current.some(isHeldForHour)) releaseHourly();
    }
  }

  /** "Remove these" on the hourly chip: the photos held for the hour are
   * dropped, so the person can carry on with the photos already in (review
   * R2-M1 of PR #148). The hold and its timer stay: a photo added within
   * the hour waits too. */
  function removeHeld() {
    if (unmountedRef.current) return;
    const gone = new Set(uploadsRef.current.filter(isHeldForHour).map((u) => u.key));
    if (!gone.size) return;
    if (probeKeyRef.current && gone.has(probeKeyRef.current)) probeKeyRef.current = null;
    uploadsRef.current = dropHeld(uploadsRef.current);
    syncUploads();
  }

  function dismissRejected() {
    uploadsRef.current = uploadsRef.current.filter((u) => u.status !== "rejected");
    syncUploads();
  }

  /** quiet: an autosave -- no busy state, no error banner (it retries). */
  async function save(opts: { quiet?: boolean } = {}): Promise<boolean> {
    const id = draftIdRef.current;
    if (!id) return true;
    // Never save a form that didn't load from the server: it is empty, and
    // saving it would wipe the draft.
    if (!loadedRef.current) return false;
    if (!dirtyRef.current) return true;
    const version = editVersionRef.current;
    if (!opts.quiet) setBusy("saving");
    try {
      const saved = await saveIntakeData(id, dataRef.current, notesRef.current);
      // Contract 10: a part put on the list by hand brought its own linked
      // parts. second_look is the server's (never sent back), so taking it
      // in is no edit of the form's. Review L7: a decision answered
      // meanwhile may be newer than this save's second_look, so only the
      // new linked parts are added to ours ("linked"), or -- an older api
      // -- its second_look is taken only when it isn't older than ours.
      if (saved.second_look || saved.linked) {
        setData((d) => {
          const look = withSavedLook(d.second_look, saved);
          return look === (d.second_look ?? null) ? d : { ...d, second_look: look };
        });
      }
      setSavedAt(new Date());
      setSaveFailed(false);
      if (editVersionRef.current === version) setDirty(false);
      return true;
    } catch (e) {
      setSaveFailed(true);
      if (!opts.quiet) setError(`Couldn't save: ${e instanceof Error ? e.message : String(e)}`);
      return false;
    } finally {
      if (!opts.quiet) setBusy(null);
    }
  }

  // Autosave shortly after the last change. Paused while the AI runs (the
  // server refuses edits then, and the form is locked anyway).
  useEffect(() => {
    if (!dirty || !draftId || running || busy || loading || loadError) return;
    const timer = setTimeout(() => {
      void save({ quiet: true });
    }, AUTOSAVE_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dirty, data, notes, draftId, running, busy, loading, loadError]);

  /** keepScroll: the step brings a row of its own into view (reveal). */
  async function goTo(next: Step, opts: { keepScroll?: boolean } = {}): Promise<boolean> {
    if (next === step) return true;
    // A failed delete puts its photo back and says so; it doesn't hold up
    // the step change.
    await flushDeletes();
    if (draftIdRef.current && !(await save())) return false;
    setStep(next);
    if (!opts.keepScroll) window.scrollTo({ top: 0, behavior: "smooth" });
    return true;
  }

  async function startProcessing(mode: "all" | "read") {
    const id = draftIdRef.current;
    if (!id) return;
    setBusy("starting");
    setError(null);
    try {
      // The AI must not read a photo that is on its way out (and the server
      // refuses deletes once it has started).
      if (!(await flushDeletes())) return;
      await saveIntakeData(id, dataRef.current, notesRef.current);
      setSavedAt(new Date());
      setDirty(false);
      const started = Date.now();
      applyState(await processIntake(id, mode), false);
      // The API let the AI run for this person, so it's on for them now.
      setAiNow({ allowed: true, code: null, said: null });
      setReadStartedAt(started);
      setAiSkipped(false);
      setStep(2);
    } catch (e) {
      // Refused for this person (release P4): the AI-off banner says why
      // and what to do, and offers to fill the case in by hand.
      if (e instanceof IntakeRequestError && isAiOffCode(e.code)) setAiNow({ allowed: false, code: e.code, said: e.message });
      else setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  /** No AI for this account: straight to entering the facts by hand. */
  function fillByHand() {
    setError(null);
    setAiSkipped(true);
    void goTo(3);
  }

  /** A change the AI's last read didn't see: offer a re-read. */
  function markRegrouped(photoId: string) {
    noteChanged(photoId);
    if (!state?.read_photo_ids.length) return;
    setRegrouped(true);
    // Undoing a delete must not clear the flag this change set.
    if (regroupedBeforeDeleteRef.current === false) regroupedBeforeDeleteRef.current = true;
  }

  async function regroup(photoId: string, kind: PhotoKind) {
    const id = draftIdRef.current;
    if (!id) return;
    setState((prev) =>
      prev ? { ...prev, photos: prev.photos.map((p) => (p.id === photoId ? { ...p, kind, kind_source: "surveyor" as const } : p)) } : prev
    );
    markRegrouped(photoId);
    try {
      await updateIntakePhoto(id, photoId, { kind });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      refresh();
    }
  }

  async function toggleExclude(photoId: string, excluded: boolean) {
    const id = draftIdRef.current;
    if (!id) return;
    setState((prev) => (prev ? { ...prev, photos: prev.photos.map((p) => (p.id === photoId ? { ...p, excluded } : p)) } : prev));
    markRegrouped(photoId);
    try {
      await updateIntakePhoto(id, photoId, { excluded });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      refresh();
    }
  }

  /** Takes the photo off the screen at once; the DELETE waits out the undo
   * window. Deleting more photos meanwhile adds them to the same toast and
   * restarts its countdown. */
  function deletePhoto(photoId: string) {
    const photo = state?.photos.find((p) => p.id === photoId);
    if (!photo || !draftIdRef.current) return;
    const pending = pendingDeletesRef.current;
    if (pending.size === 0) regroupedBeforeDeleteRef.current = regrouped;
    pending.set(photoId, photo);
    setState((prev) => (prev ? { ...prev, photos: prev.photos.filter((p) => p.id !== photoId) } : prev));
    if (state?.read_photo_ids.includes(photoId)) setRegrouped(true);
    if (deleteTimerRef.current) clearTimeout(deleteTimerRef.current);
    deleteTimerRef.current = setTimeout(() => void flushDeletesRef.current(), DELETE_UNDO_MS);
    const count = pending.size;
    setDeleteToast((t) => ({ count, version: (t?.version ?? 0) + 1 }));
  }

  function undoDelete() {
    const pending = pendingDeletesRef.current;
    if (deleteTimerRef.current) clearTimeout(deleteTimerRef.current);
    deleteTimerRef.current = null;
    setDeleteToast(null);
    if (!pending.size) return;
    pendingDeletesRef.current = new Map();
    const restored = [...pending.values()];
    setState((prev) =>
      prev ? { ...prev, photos: [...prev.photos.filter((p) => !pending.has(p.id)), ...restored].sort(byPosition) } : prev
    );
    if (regroupedBeforeDeleteRef.current === false) setRegrouped(false);
    regroupedBeforeDeleteRef.current = null;
  }

  /** Sends the deletes still inside their undo window, now, and waits for
   * any already on their way (the toast's own timer may have just sent
   * some -- finalize mustn't overtake them). A delete that fails puts its
   * photo back and shows why. True if all went through.
   * keepalive: the page is being hidden or left. */
  async function flushDeletes(opts: { keepalive?: boolean } = {}): Promise<boolean> {
    if (deleteTimerRef.current) clearTimeout(deleteTimerRef.current);
    deleteTimerRef.current = null;
    const batch = pendingDeletesRef.current;
    const id = draftIdRef.current;
    if (batch.size && id) {
      pendingDeletesRef.current = new Map();
      regroupedBeforeDeleteRef.current = null;
      setDeleteToast(null);
      const sent = sendDeletes(id, [...batch.values()], opts);
      const earlier = flushingRef.current;
      flushingRef.current = earlier ? Promise.all([earlier, sent]).then(([a, b]) => a && b) : sent;
    }
    const inFlight = flushingRef.current;
    if (!inFlight) return true;
    const ok = await inFlight;
    if (flushingRef.current === inFlight) flushingRef.current = null;
    return ok;
  }
  flushDeletesRef.current = flushDeletes;

  async function sendDeletes(id: string, photos: IntakePhoto[], opts: { keepalive?: boolean }): Promise<boolean> {
    const results = await Promise.allSettled(photos.map((p) => deleteIntakePhoto(id, p.id, opts)));
    const failed: IntakePhoto[] = [];
    let message = "";
    results.forEach((r, i) => {
      if (r.status === "fulfilled") return;
      // Already gone (deleted from another tab): that's what was wanted.
      if (r.reason instanceof IntakeRequestError && r.reason.status === 404) return;
      failed.push(photos[i]);
      message ||= r.reason instanceof Error ? r.reason.message : String(r.reason);
    });
    if (failed.length) {
      const back = new Set(failed.map((p) => p.id));
      setState((prev) => (prev ? { ...prev, photos: [...prev.photos.filter((p) => !back.has(p.id)), ...failed].sort(byPosition) } : prev));
      const what = failed.length === 1 ? `photo ${failed[0].label || failed[0].name}, so it's` : `${failed.length} photos, so they're`;
      setError(`Couldn't delete ${what} back in the case: ${message}`);
    }
    // Later photos' P-numbers shift down. Not while the page is going away.
    if (!opts.keepalive) void refresh();
    return failed.length === 0;
  }

  async function finalize() {
    const id = draftIdRef.current;
    if (!id) return;
    setBusy("finalizing");
    setError(null);
    try {
      // A photo deleted moments ago must not end up in the case.
      if (!(await flushDeletes())) {
        setBusy(null);
        return;
      }
      await finalizeIntake(id, data);
      setDirty(false);
      router.push(`/reports/${id}`);
      router.refresh();
    } catch (e) {
      // Filed after all -- an earlier press got through, or the server
      // finished while this answer was lost: the case page is where it is.
      if (isCaseNow(e)) {
        setDirty(false);
        router.push(`/reports/${id}`);
        router.refresh();
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
      setBusy(null);
      // No answer (the server restarted mid-request): the draft may be
      // "finalizing" on the server. Ask, so the poll takes it from there --
      // to the case, or to filing_interrupted with File case enabled again.
      if (isTransientFailure(e)) void refresh();
    }
  }

  /** "File case": first the check of the damaged parts (P-parts 5.2) --
   * rows with no condition, an unnamed Other, no part, or a part twice. A
   * clean list files as before; otherwise the dialog lists them, never a
   * block ([File anyway]). */
  function requestFinalize() {
    const problems = filingProblems(data.damage_summary);
    if (problems.length) setFilingCheck(problems);
    else void finalize();
  }

  /** The dialog's [Go to it]: back to the Review step, at that row. */
  async function goToProblem(problem: FilingProblem) {
    setFilingCheck(null);
    setReveal({ index: problem.index, focus: focusFor(problem), nonce: Date.now() });
    if (!(await goTo(3, { keepScroll: true }))) setReveal(null);
  }

  /** Before a public report goes back to the inbox (release P6): what is on
   * screen is saved first, so it stays with the report. */
  async function releaseSave(): Promise<boolean> {
    if (!(await flushDeletes())) return false;
    return save();
  }

  async function saveAndExit() {
    if (!(await flushDeletes())) return;
    if (await save()) router.push("/reports");
  }

  const stage = state?.stage ?? null;
  const reachable = (n: Step): boolean => {
    if (n === 1) return true;
    if (!draftId || !state) return false;
    if (n === 2) return stage !== "uploading" || state.photos.some((p) => p.kind);
    // A failed AI never blocks filling in the facts by hand. A draft being
    // filed got here already (the stepper is locked meanwhile, below).
    return stage === "ready" || stage === "failed" || stage === "finalizing" || aiSkipped;
  };
  // A filing cut short by a restart (round 3, B1a): say so, with File case
  // enabled again. Not an AI refusal, so none of the AI-off words below.
  const filingInterrupted = isFilingInterrupted(state);

  const changedSinceRead = useMemo(
    () => new Set([...changedAt].filter(([, at]) => at > readStartedAt).map(([photoId]) => photoId)),
    [changedAt, readStartedAt]
  );

  // Suggestions nobody decided (contract 9): a soft warning beside File
  // case, never a block -- they stay on the case page until sign-off.
  const undecided = useMemo(() => undecidedCount(data), [data]);

  if (toInbox) {
    return <div className="intake-shell"><div className="card intake-panel intake-muted">Opening it in the Public Inbox…</div></div>;
  }

  if (loading) {
    return <div className="intake-shell"><div className="card intake-panel intake-muted">Loading draft…</div></div>;
  }

  if (missing) return <CaseNotFound />;

  if (loadError) {
    return (
      <div className="intake-shell">
        <div className="intake-alert danger" role="alert">
          <AlertTriangle style={{ width: 16, height: 16, flexShrink: 0 }} />
          <div style={{ flex: 1 }}>
            Couldn&apos;t load this draft: {loadError}. Nothing has been changed -- try again in a moment.
          </div>
          <button type="button" className="btn-secondary-modern" onClick={() => setLoadAttempt((n) => n + 1)}>
            Try again
          </button>
        </div>
      </div>
    );
  }

  // A report from the public (release P6), when there is one.
  const publicInfo = state?.public_submission ?? null;

  // Someone else's unfinished draft: staff who see all cases can open it,
  // but only its owner or an admin may work on it.
  if (state && !state.permissions.edit) {
    return (
      <div className="intake-shell">
        <div className="card intake-panel intake-view-only">
          <Lock style={{ width: 20, height: 20, color: "var(--text-muted)", flexShrink: 0 }} />
          <div style={{ minWidth: 0 }}>
            <h1 style={{ fontSize: 18, fontWeight: 800, margin: "0 0 6px" }}>
              {publicInfo ? <>Public report {publicInfo.reference}</> : "Unfinished draft"}
            </h1>
            <p className="form-hint" style={{ margin: "0 0 12px" }}>
              {publicInfo ? "Taken from the Public Inbox by" : "Owner:"} <strong>{ownerLabel(state.owner)}</strong>. Only its
              owner or an admin can work on a draft. You can open it once it is filed as a case.
            </p>
            <Link
              href={publicInfo ? `/inbox/${state.id}` : "/reports"}
              prefetch={false}
              className="btn-secondary-modern"
              style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
            >
              <ArrowLeft style={{ width: 13, height: 13 }} /> {publicInfo ? "See it in the Public Inbox" : "Back to cases"}
            </Link>
          </div>
        </div>
      </div>
    );
  }

  // Step 2 says why the last run stopped itself (SortStep), with what to do.
  const failedAiOff = state?.stage === "failed" && isAiOffCode(state.error_code) ? state.error_code : null;
  // Why AI is off, when known: what the API last said, else the last run's
  // stop if this person started it. Null: off for a reason not known here
  // (My AI key says which).
  const aiOffCode = aiNow?.code ?? (state?.error_mine === false ? null : failedAiOff);
  const aiOffSaid = aiNow?.code ? aiNow.said : state?.error;
  // Step 1 as before (P1). Step 2 only when a Retry or Re-read there was
  // just refused, and not beside SortStep's own word on a stopped run.
  const showAiOff = aiOff && (step === 1 || (step === 2 && !failedAiOff && aiNow?.code != null));
  // A Re-read refused on a case the AI read before: nothing to fill by hand.
  const aiOffReadEarlier = step === 2 && stage === "ready";
  // Public reports (release P6) may be kept off the company AI key; the AI-off
  // words say so when the API's own didn't come with the refusal.
  const publicCase = Boolean(publicInfo);

  let saveStatus: React.ReactNode = null;
  if (filing)
    saveStatus = (
      <span className="intake-muted">
        <Loader2 className="spin" style={{ width: 12, height: 12, verticalAlign: "-2px" }} /> {STAGE_LABELS.finalizing}
      </span>
    );
  else if (running) saveStatus = <span className="intake-muted">Editing locked while the AI reads</span>;
  else if (saveFailed && dirty) saveStatus = <span className="intake-chip warn">Not saved -- retrying</span>;
  else if (dirty) saveStatus = <span className="intake-muted">Unsaved changes…</span>;
  else if (savedAt)
    saveStatus = (
      <span className="intake-muted">
        <Check style={{ width: 12, height: 12, verticalAlign: "-2px" }} /> Saved {savedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
      </span>
    );

  return (
    <div className="intake-shell new-report-form">
      <header className="intake-header">
        <div>
          <h1>New case</h1>
          <p className="form-hint">
            Drop the case folder; the AI sorts the photos and reads the facts; you check them against the cover page and Annex A.
          </p>
        </div>
        <div className="intake-header-actions">
          {publicInfo && (
            <span className="intake-chip public-chip" title="Sent by a member of the public through the Telegram bot">
              <Send style={{ width: 11, height: 11 }} /> Public · {publicInfo.reference}
            </span>
          )}
          {/* Only someone who sees other people's cases needs telling whose
              draft this is. Drafts can't be reassigned (owner_draft). */}
          {state && canViewAllCases(user) && (
            <span className={`intake-chip ${state.owner ? "" : "warn"}`}>Owner: {ownerLabel(state.owner)}</span>
          )}
          <span role="status">{saveStatus}</span>
          {draftId && (
            <button type="button" className="btn-secondary-modern" onClick={saveAndExit} disabled={Boolean(busy) || uploading || filing}>
              <Save style={{ width: 14, height: 14 }} /> Save &amp; exit
            </button>
          )}
        </div>
      </header>

      <ol className="intake-stepper">
        {STEPS.map((s, i) => {
          const done = s.n < step;
          // Locked while the server files the case: a save then would race
          // the session row being deleted.
          const can = reachable(s.n) && !busy && !filing;
          return (
            <li key={s.n} className={`intake-step ${s.n === step ? "active" : ""} ${done ? "done" : ""}`}>
              <button type="button" onClick={() => can && goTo(s.n)} disabled={!can}>
                <span className="intake-step-num">{done ? <Check style={{ width: 13, height: 13 }} /> : s.n}</span>
                <span>{s.label}</span>
              </button>
              {i < STEPS.length - 1 && <span className="intake-step-line" />}
            </li>
          );
        })}
      </ol>

      {error && (
        <div className="intake-alert danger" role="alert">
          <AlertTriangle style={{ width: 16, height: 16, flexShrink: 0 }} />
          <div style={{ flex: 1 }}>{error}</div>
          <button type="button" className="intake-icon-btn" onClick={() => setError(null)} aria-label="Dismiss">
            <X style={{ width: 14, height: 14 }} />
          </button>
        </div>
      )}

      {/* The server is turning the draft into a case (stage "finalizing"):
          the poll above moves to the case page when it has. */}
      {filing && (
        <div className="intake-alert info" role="status">
          <Loader2 className="spin" style={{ width: 16, height: 16, flexShrink: 0 }} />
          <div style={{ flex: 1 }}>{STAGE_LABELS.finalizing} The case opens as soon as the server has filed it.</div>
        </div>
      )}

      {/* Filing stopped partway (the server restarted; round 3 B1a). The
          same words as the API's, and File case works again on step 4 --
          PartiesStep only disables it while a filing is in progress. */}
      {filingInterrupted && (
        <div className="intake-alert danger" role="alert">
          <AlertTriangle style={{ width: 16, height: 16, flexShrink: 0 }} />
          <div style={{ flex: "1 1 260px", minWidth: 0 }}>{state?.error || FILING_INTERRUPTED_MESSAGE}</div>
          {step !== 4 && (
            <button type="button" className="btn-secondary-modern" onClick={() => void goTo(4)} disabled={Boolean(busy)}>
              Go to File case
            </button>
          )}
        </div>
      )}

      {showAiOff && (
        <div className="intake-alert info" role="status">
          <Bot style={{ width: 16, height: 16, flexShrink: 0 }} />
          <div style={{ flex: "1 1 260px", minWidth: 0 }}>
            {!aiOffCode ? (
              <>
                AI is off for your account, so the photos won&apos;t be sorted or read for you. To turn it on, set up your
                own AI key in Settings → My AI key (get one free from Google AI Studio). Until then you can fill the case in
                by hand.
              </>
            ) : aiOffReadEarlier ? (
              <>{aiOffMessage(aiOffCode, aiOffSaid, { publicCase })} The facts the AI read earlier are kept.</>
            ) : (
              <>
                {aiOffMessage(aiOffCode, aiOffSaid, { publicCase })} The photos won&apos;t be sorted or read for you; you
                can fill the case in by hand.
              </>
            )}{" "}
            <AiFixLink code={aiOffCode} />
          </div>
          {!aiOffReadEarlier && (
            <button
              type="button"
              className="btn-secondary-modern"
              onClick={fillByHand}
              disabled={!draftId || !state || uploading || Boolean(busy)}
              title={!draftId ? "Add the photos first" : undefined}
            >
              Fill in by hand
            </button>
          )}
        </div>
      )}

      {publicInfo && state && (step === 1 || step === 4) && (
        <PublicSenderCard
          reportId={state.id}
          info={publicInfo}
          canRelease={Boolean(state.permissions.release)}
          releaseBlocked={
            uploading
              ? "Wait for the photos to finish uploading"
              : running
                ? "Wait for the AI to finish reading"
                : busy
                  ? "Wait a moment"
                  : null
          }
          beforeRelease={releaseSave}
        />
      )}

      {step === 1 && (
        <UploadStep
          photos={state?.photos ?? []}
          uploads={uploads}
          stage={stage}
          notes={notes}
          onNotesChange={editNotes}
          locked={running}
          maxPhotos={state?.limits.max_photos ?? DEFAULT_MAX_PHOTOS}
          maxPhotoBytes={state?.limits.max_photo_bytes ?? DEFAULT_MAX_BYTES}
          busy={Boolean(busy)}
          onFiles={addFiles}
          onRetryFailed={() => retryUploads()}
          onResume={() => resumePaused("all")}
          onRetryHourly={() => releaseHourly()}
          onRemoveHeld={removeHeld}
          onRetryUpload={retryUploads}
          onRemoveUpload={removeUpload}
          onDismissRejected={dismissRejected}
          onRemovePhoto={deletePhoto}
          onStart={() => startProcessing("all")}
          onContinue={() => goTo(2)}
          aiOff={aiOff}
          onFillByHand={fillByHand}
          onFileCase={filingInterrupted ? () => void goTo(4) : undefined}
          userFields={userFieldsOn(state, user)}
        />
      )}

      {step === 2 && state && (
        <SortStep
          state={state}
          regrouped={regrouped}
          changedSinceRead={changedSinceRead}
          aiSkipped={aiSkipped}
          busy={Boolean(busy)}
          onRegroup={regroup}
          onToggleExclude={toggleExclude}
          onRemove={deletePhoto}
          onReread={() => startProcessing("read")}
          onRetry={() => startProcessing("all")}
          onSkipAi={() => {
            setAiSkipped(true);
            goTo(3);
          }}
          onBack={() => goTo(1)}
          onNext={() => goTo(3)}
          aiRefused={aiNow && !aiNow.allowed ? aiNow : null}
          publicCase={publicCase}
        />
      )}

      {step === 3 && state && draftId && (
        <ReviewStep
          draftId={draftId}
          data={data}
          onChange={editData}
          photos={state.photos}
          readPhotoIds={state.read_photo_ids}
          readNotice={state.read_notice ?? null}
          taxonomy={reviewTaxonomy}
          aiSkipped={aiSkipped}
          aiRead={state.ai_read}
          aiReadPhotos={state.ai_read_photos}
          review={state.review}
          savedData={state.data}
          components={state.components}
          reveal={reveal}
          onRevealed={() => setReveal(null)}
          onBack={() => goTo(2)}
          onNext={() => goTo(4)}
        />
      )}

      {step === 4 && state && undecided > 0 && !filing && (
        <div className="intake-alert info" role="status">
          <Lightbulb style={{ width: 16, height: 16, flexShrink: 0 }} />
          <div style={{ flex: "1 1 260px", minWidth: 0 }}>
            {undecided === 1 ? "1 suggestion not decided" : `${undecided} suggestions not decided`} — {undecided === 1 ? "it stays" : "they stay"} on the case
            page. You can file the case now and decide there.
          </div>
          <button type="button" className="btn-secondary-modern" onClick={() => void goTo(3)} disabled={Boolean(busy)}>
            Decide now
          </button>
        </div>
      )}

      {/* Before File case: another case with this plate is a warning,
          never a block. */}
      {step === 4 && state && !filing && <SamePlateWarning plate={data.vehicle_info?.plate_number} exclude={draftId} />}

      {step === 4 && state && (
        <PartiesStep
          data={data}
          onChange={editData}
          review={state.review}
          savedData={state.data}
          // Also while the server is still filing it (after a reload
          // mid-filing): File case stays disabled until the poll settles it.
          finalizing={busy === "finalizing" || filing}
          uploading={uploading}
          heldForHour={heldOnly}
          onBack={() => goTo(3)}
          onFinalize={requestFinalize}
        />
      )}

      {filingCheck && step === 4 && (
        <FilingCheckDialog
          problems={filingCheck}
          onGoTo={(p) => void goToProblem(p)}
          onBack={() => {
            setFilingCheck(null);
            void goTo(3);
          }}
          onFileAnyway={() => {
            setFilingCheck(null);
            void finalize();
          }}
          onClose={() => setFilingCheck(null)}
        />
      )}

      {deleteToast && (
        <UndoToast
          message={deleteToast.count === 1 ? "Photo deleted" : `${deleteToast.count} photos deleted`}
          durationMs={DELETE_UNDO_MS}
          timerKey={deleteToast.version}
          onUndo={undoDelete}
          onDismiss={() => void flushDeletes()}
        />
      )}
    </div>
  );
}
