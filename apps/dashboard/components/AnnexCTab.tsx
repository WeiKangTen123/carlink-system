"use client";

import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { AlertTriangle, CheckCheck, CheckCircle2, Eraser, FileSpreadsheet, FileText, ListChecks, Loader2, Lock, PenLine, RotateCcw, Save, Unlock } from "lucide-react";
import { pdfDownloadUrl, xlsxDownloadUrl, type AnnexAPartItem, type ReportDetail, type SignOffRequest, type UnconfirmedPriceLine } from "@/lib/api";
import { reopenReportAction, saveAnnexCAction, signOffReportAction } from "@/app/reports/actions";
import { useCurrentUser } from "@/components/CurrentUser";
import { formatSgd } from "@/lib/pastReports";
import { SECTIONS, SECTION_TITLES, annexCValues, type CaseStore } from "@/lib/caseState";
import type { SaveOutcome } from "@/lib/saveAll";
import { inSections, isBadAmount, sumRows } from "@/lib/annexRows";
import { LockedNote, Missing, SavedNote, UnsavedNote, Var, fieldInputStyle } from "./SaveNotes";
import { ReviewBadge } from "./ReviewBadge";
import { ANNEX_C_KEYS, annexCFieldState, openItemsLabel, openSections, openTotal, type OpenSection, type OpenTarget } from "@/lib/reviewRows";
import { undecidedCount } from "@/lib/findings";
import { beforeSignOff, labourMissing, type MustHaveItem } from "@/lib/review";
import { isPriceUnconfirmed, priceText, sourceWord, unconfirmedPriceLines } from "@/lib/prices";
import { ConfirmPricesDialog, shownLine, useConfirmAllPrices, type ConfirmPriceLine } from "./PriceSource";
import { PREPARING, useReportDownload, type DownloadKind } from "./useReportDownload";

const DEFAULT_TITLE = "Automotive Engineer Assessor";

/** A case tab an open item links to (components/StudioApp.tsx CaseTab). */
type OpenTab = Exclude<OpenTarget, "record">;

/** The sign-off box's "Open items" list (contract 7): each section with
 * fields still needing a person or a check, linked to where it is fixed --
 * its tab (?tab=, switched in place when the page passes onOpenTab), or the
 * Case record drawer for the parties. */
function OpenItemsList({
  reportId,
  sections,
  total,
  onOpenTab,
  onOpenRecord,
}: {
  reportId: string;
  sections: OpenSection[];
  total: number;
  onOpenTab?: (tab: OpenTab) => void;
  onOpenRecord?: () => void;
}) {
  const link = (s: OpenSection) => {
    if (s.target === "record") {
      return onOpenRecord ? (
        <button type="button" className="link-button" style={{ fontSize: 12 }} onClick={onOpenRecord}>
          {s.label}
        </button>
      ) : (
        <span>{s.label}</span>
      );
    }
    // Annex C's own figures are on this tab, just above.
    if (s.target === "annexC") return <span>{s.label}</span>;
    const tab = s.target;
    return (
      <a
        href={`/reports/${reportId}?tab=${tab}`}
        className="setup-help-link"
        onClick={(e) => {
          if (!onOpenTab || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
          e.preventDefault();
          onOpenTab(tab);
        }}
      >
        {s.label}
      </a>
    );
  };
  return (
    <div style={{ border: "1px solid var(--border-color)", borderRadius: 8, padding: "10px 12px", marginBottom: 12 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 700 }}>
        <ListChecks aria-hidden style={{ width: 14, height: 14, color: total ? "var(--badge-amber-text)" : "var(--badge-green-text)" }} />
        {total ? `Open items (${total})` : "Nothing open: every field is filled in or confirmed"}
      </div>
      {sections.length > 0 && (
        <ul style={{ listStyle: "none", margin: "6px 0 0", padding: 0, display: "flex", flexDirection: "column", gap: 4 }}>
          {sections.map((s) => {
            const Icon = s.needs ? PenLine : AlertTriangle;
            return (
              <li key={s.id} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, color: "var(--text-secondary)" }}>
                <Icon
                  aria-label={s.needs ? "Needs you" : "Check"}
                  style={{ width: 12, height: 12, flexShrink: 0, color: s.needs ? "var(--badge-red-text)" : "var(--badge-amber-text)" }}
                />
                <span style={{ fontWeight: 600 }}>{link(s)}</span>
                <span>{s.text}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Takes the person to a Cover page field: the Cover tab, then the field
 * (CoverPageFields marks each with data-review-key), scrolled to and
 * focused. Without onOpenTab, the Cover tab's address. */
function goToCoverField(reportId: string, key: string, onOpenTab?: (tab: OpenTab) => void) {
  if (!onOpenTab) {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- the fallback when no onOpenTab is passed (StudioApp passes one); a plain function outside any component, so no useRouter here
    window.location.assign(`/reports/${reportId}?tab=cover`);
    return;
  }
  onOpenTab("cover");
  // The tab may only mount now, and a slow render takes longer than one
  // look: look for the field on each frame, for up to about a second.
  const selector = `[data-review-key="${key.replace(/"/g, "")}"]`;
  let frames = 0;
  const look = () => {
    const field = document.querySelector<HTMLElement>(selector);
    if (!field) {
      frames += 1;
      if (frames < 60) window.requestAnimationFrame(look);
      return;
    }
    const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    field.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "center" });
    field.querySelector<HTMLInputElement>("input")?.focus({ preventScroll: true });
  };
  window.requestAnimationFrame(look);
}

/** The sign-off's must-have list (owner, 23 Nov 2026): the facts every
 * report must state that are neither filled in nor marked N/A, each with
 * a way to its field. The API refuses the sign-off until it is empty --
 * for every account, admins too; filing a draft never asks. */
function MustHaveList({ reportId, missing, onOpenTab }: { reportId: string; missing: MustHaveItem[]; onOpenTab?: (tab: OpenTab) => void }) {
  const n = missing.length;
  const first = missing[0]?.keys[0];
  return (
    <div className="p1b-musthave" role="status">
      <div className="p1b-musthave-head">
        <Lock aria-hidden style={{ width: 14, height: 14, flexShrink: 0 }} />
        <span>
          {n} thing{n === 1 ? "" : "s"} before sign-off: {missing.map((m) => m.label).join(", ")}
        </span>
        {first && (
          <button type="button" className="p1b-goto" onClick={() => goToCoverField(reportId, first, onOpenTab)}>
            Go to it
          </button>
        )}
      </div>
      {n > 1 && (
        <ul className="p1b-musthave-list">
          {missing.map((m) => (
            <li key={m.label}>
              <button type="button" className="p1b-goto-chip" onClick={() => goToCoverField(reportId, m.keys[0], onOpenTab)}>
                {m.label}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="p1b-musthave-foot">
        Fill each in on the Cover page, or mark it N/A there if it doesn&apos;t apply. Every account needs these before signing off, admins too.
      </div>
    </div>
  );
}

/** The most price lines the list names; the rest are counted. */
const PRICE_LINES_SHOWN = 12;

/** Stage 1, beside the must-have list: Annex A prices filled in for the
 * person (their own, an approved one, the book's) that nobody confirmed.
 * The API refuses the sign-off until they are (409 prices_unconfirmed):
 * [Confirm all prices] does it in one click, or a typed price replaces one
 * on Annex A. */
function PricesToConfirmList({
  reportId,
  lines,
  busy,
  error,
  onConfirm,
  onOpenTab,
}: {
  reportId: string;
  lines: UnconfirmedPriceLine[];
  busy: boolean;
  error: string | null;
  onConfirm: () => void;
  onOpenTab?: (tab: OpenTab) => void;
}) {
  const n = lines.length;
  return (
    <div className="p1b-musthave s1-prices-confirm" role="status">
      <div className="p1b-musthave-head">
        <Lock aria-hidden style={{ width: 14, height: 14, flexShrink: 0 }} />
        <span>
          {n} price{n === 1 ? "" : "s"} to confirm before sign-off
        </span>
        <button type="button" className="btn-primary-modern s1-confirm-btn" disabled={busy} onClick={onConfirm}>
          <CheckCheck aria-hidden style={{ width: 13, height: 13 }} /> {busy ? "Confirming…" : "Confirm all prices"}
        </button>
        <a
          href={`/reports/${reportId}?tab=annexA`}
          className="p1b-goto"
          onClick={(e) => {
            if (!onOpenTab || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
            e.preventDefault();
            onOpenTab("annexA");
          }}
        >
          Go to Annex A
        </a>
      </div>
      <ul className="p1b-musthave-list">
        {lines.slice(0, PRICE_LINES_SHOWN).map((l, i) => (
          <li key={`${l.index}-${i}`} className="s1-price-chip">
            <span>{l.wording || (l.index >= 0 ? `Line ${l.index + 1}` : "A line")}</span>
            <span className="s1-price-chip-meta">
              {[sourceWord(l.price_source), l.unit_price != null ? `${priceText(l.unit_price)}/unit` : ""].filter(Boolean).join(" · ")}
            </span>
          </li>
        ))}
        {n > PRICE_LINES_SHOWN && <li className="s1-price-chip">and {n - PRICE_LINES_SHOWN} more</li>}
      </ul>
      {error && (
        <div className="setup-error" style={{ margin: "8px 0 0" }}>
          {error}
        </div>
      )}
      <div className="p1b-musthave-foot">
        These prices were filled in for you, not typed. Check them against the workshop&apos;s quote and confirm them, or type the quoted price on Annex A.
      </div>
    </div>
  );
}

/** Beside the must-have list (owner, 10 Dec 2026): Annex B as saved has no
 * lines and nobody pressed "No labour". The API refuses the sign-off until
 * one or the other (409 labour_missing) -- for every account, admins too;
 * no tick gets past it. With Annex B changes not saved yet it says "as last
 * saved": "Save all and sign off" saves them first, and the API decides. */
function AnnexBEmptyBox({ reportId, unsaved, onOpenTab }: { reportId: string; unsaved: boolean; onOpenTab?: (tab: OpenTab) => void }) {
  return (
    <div className="p1b-musthave" role="status">
      <div className="p1b-musthave-head">
        <Lock aria-hidden style={{ width: 14, height: 14, flexShrink: 0 }} />
        <span>{unsaved ? "Annex B is empty as last saved" : "Annex B is empty"}</span>
        <a
          href={`/reports/${reportId}?tab=annexB`}
          className="p1b-goto"
          onClick={(e) => {
            if (!onOpenTab || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
            e.preventDefault();
            onOpenTab("annexB");
          }}
        >
          Go to Annex B
        </a>
      </div>
      <div className="p1b-musthave-foot">
        Add the labour and spray-painting lines, or press No labour there if this case has none. Every account needs this before signing off, admins too.
        {unsaved && " Your unsaved Annex B changes are saved first when you sign off."}
      </div>
    </div>
  );
}

/** The refusal's price lines, kept against the Annex A they were refused
 * under: a newer table (saved, confirmed) drops them. */
type RefusedPrices = { base: AnnexAPartItem[]; lines: UnconfirmedPriceLine[] };

/** [Reopen]: a signed-off case back to editable, which only the signer or
 * an admin may do (the API refuses anyone else). Shown in the header and
 * under the sign-off box. */
export function ReopenCaseButton({ reportId, style }: { reportId: string; style?: React.CSSProperties }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const handle = async () => {
    if (busy || !confirm("Reopen this case? It goes back to a draft until it is signed off again.")) return;
    setBusy(true);
    setError(null);
    const res = await reopenReportAction(reportId);
    setBusy(false);
    if ("error" in res) {
      setError(res.error);
      return;
    }
    // The page's report prop refreshes; the store re-bases on it.
    router.refresh();
  };
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
      <button type="button" className="btn-secondary-modern" style={style} disabled={busy} onClick={() => void handle()}>
        <Unlock style={{ width: 13, height: 13 }} /> {busy ? "Reopening…" : "Reopen"}
      </button>
      {error && <span style={{ color: "var(--danger, #ef4444)", fontSize: 12 }}>{error}</span>}
    </span>
  );
}

/** The report as the firm sends it. Unsigned, it prints as a draft.
 * Fetched, not plain links (components/useReportDownload.ts): "Preparing
 * PDF..." while it is made, and a readable error with Try again. */
export function ReportDownloads({ reportId, anyDirty, fileBase = "" }: { reportId: string; anyDirty: boolean; fileBase?: string }) {
  const downloads = useReportDownload(fileBase);
  const button = (kind: DownloadKind, url: string, label: string, title: string, Icon: typeof FileText) => (
    <button
      type="button"
      className="btn-secondary-modern"
      style={{ fontSize: 11, padding: "5px 12px" }}
      title={title}
      disabled={downloads.busy !== null}
      aria-busy={downloads.busy === kind || undefined}
      onClick={() => void downloads.download(kind, url)}
    >
      {downloads.busy === kind ? <Loader2 className="fr-spin" style={{ width: 13, height: 13 }} /> : <Icon style={{ width: 13, height: 13 }} />}{" "}
      {downloads.busy === kind ? PREPARING[kind] : label}
    </button>
  );
  return (
    <div className="report-downloads">
      {anyDirty && <span style={{ fontSize: 11, color: "var(--badge-amber-text)" }}>Save first: downloads use what is saved.</span>}
      {button("pdf", pdfDownloadUrl(reportId), "PDF", "The report with the photo pages", FileText)}
      {button("pdfNoPhotos", pdfDownloadUrl(reportId, { photos: false }), "PDF without photos", "The four pages only", FileText)}
      {button("xlsx", xlsxDownloadUrl(reportId), "Excel", "Cover Page, Annex A, Annex B and Annex C as a workbook", FileSpreadsheet)}
      {downloads.error && (
        <span className="report-download-error" role="alert">
          <AlertTriangle aria-hidden="true" style={{ width: 13, height: 13, flexShrink: 0 }} />
          {downloads.error.message}
          <button type="button" className="link-button" onClick={() => void downloads.retry()}>
            Try again
          </button>
        </span>
      )}
    </div>
  );
}

/** Tab 5, Annex C: the recommendation letter with the live figures, the
 * contract lump sum and working days (PUT /reports/{id}/annex-c), the
 * sign-off box (POST /reports/{id}/sign-off), Reopen once signed, and the
 * download links. Moved from CaseAssessmentTab.tsx on 2026-11-04. */
export function AnnexCTab({
  report,
  store,
  canEdit,
  canSignOff,
  canReopen,
  isSignedOff,
  onOpenTab,
  onOpenRecord,
}: {
  report: ReportDetail;
  store: CaseStore;
  /** The case's permissions.edit, sign_off and reopen from the API. */
  canEdit: boolean;
  canSignOff: boolean;
  canReopen: boolean;
  isSignedOff: boolean;
  /** Opens another tab of the case in place (an open item's link). */
  onOpenTab?: (tab: OpenTab) => void;
  /** Opens the Case record drawer (the parties' open items). */
  onOpenRecord?: () => void;
}) {
  const router = useRouter();
  const { readOnly } = store;
  const d = store.data;
  const signOff = d.sign_off;
  const plate = d.vehicle_info?.plate_number || "";
  // The sign-off box only by someone who may sign off.
  const signOffLocked = isSignedOff || !canSignOff;

  // ---- Annex C --------------------------------------------------------------
  // The letter's two figures from the surveyor: contract lump sum and
  // working days. Empty until entered -- they used to default to S$8,700
  // and 11 days.
  const { lumpText, daysText } = store.annexC;
  const status = store.status.annexC;
  const { lumpValue, daysValue, badDays } = annexCValues(store.annexC);
  const annexCDirty = store.dirty.annexC;
  // Its own save running: Save all asking now is told "busy" (review L6).
  const annexCBusy = readOnly || status.save === "saving";
  // Off too while Save all or "Save all and sign off" runs (review M1).
  const annexCLocked = annexCBusy || store.lockAll;

  /** Saves the lump sum and days; false when it couldn't (the error shows
   * under the inputs and on the Save all bar). */
  const handleSaveAnnexC = async ({ refresh = true }: { refresh?: boolean } = {}): Promise<SaveOutcome> => {
    if (annexCBusy) return "busy";
    if (isBadAmount(lumpText) || badDays) {
      // Only Save all gets here: the button is off while either is bad.
      store.setStatus("annexC", "error", "The lump sum and working days must be numbers (or left blank).");
      return false;
    }
    store.setStatus("annexC", "saving");
    const res = await saveAnnexCAction(report.id, { agreed_lump_sum: lumpValue, repair_days: daysValue });
    if ("error" in res) {
      store.setStatus("annexC", "error", res.error);
      return false;
    }
    store.applySaved("annexC", res);
    if (refresh) router.refresh();
    return true;
  };
  // The Save all bar and "Save all and sign off" run this same Save.
  const { registerSaver } = store;
  useEffect(() => {
    registerSaver("annexC", handleSaveAnnexC);
    return () => registerSaver("annexC", null);
  });

  const handleDiscardAnnexC = () => {
    if (annexCLocked) return;
    store.discard("annexC");
  };

  // The letter uses the tables as last saved -- what the PDF prints.
  const savedParts = sumRows(store.annexABaseline);
  const savedLabour = sumRows(store.annexBBaseline);
  const savedTotal = { est: Math.round((savedParts.est + savedLabour.est) * 100) / 100, adj: Math.round((savedParts.adj + savedLabour.adj) * 100) / 100 };
  const anyPriced = savedTotal.est > 0 || savedTotal.adj > 0;

  // ---- Sign-off -------------------------------------------------------------
  // Who signs is the signed-in user, with their own profile (Settings -> My
  // settings) -- the API takes it from the account. This defaulted to one
  // fixed surveyor's name, qualifications and licence, so every case read
  // as signed by them.
  const user = useCurrentUser();
  const signer = isSignedOff
    ? { name: signOff?.surveyor_name, qualifications: signOff?.qualifications, license: signOff?.license_number, firm: signOff?.firm_name }
    : { name: user?.name, qualifications: user?.qualifications, license: user?.license_number, firm: user?.firm_name };
  const surveyorName = signer.name || "";
  const qualifications = signer.qualifications || "";
  const licenseNumber = signer.license || "";
  const firmName = signer.firm || "";
  const noFullName = !isSignedOff && canSignOff && Boolean(user) && (!user?.name || user.name === user.username);
  const profileIncomplete = !isSignedOff && canSignOff && Boolean(user) && (!user?.license_number || noFullName);

  const [signatoryTitle, setSignatoryTitle] = useState<string>(signOff?.signatory_title || DEFAULT_TITLE);
  const [remarks, setRemarks] = useState<string>(signOff?.remarks || "");
  // Starts unticked -- the surveyor makes the declaration. A signed-off
  // case shows what was accepted.
  const [declared, setDeclared] = useState<boolean>(isSignedOff && signOff?.terms_accepted === true);
  const [isSigningOff, setIsSigningOff] = useState(false);
  const [signOffError, setSignOffError] = useState<string | null>(null);

  // ---- Open items (field review, contract 7) --------------------------------
  // What still needs a person or a check, from the case as saved (sign-off
  // takes it as saved). Owner decision 1: never a hard block -- a warning
  // and an extra tick, sent as open_items_ack. An older API sends no
  // review: then none of this shows and nothing new is sent.
  const review = isSignedOff ? null : report.review;
  const openList = review
    ? openSections(review, { damage: d.damage_summary || [], annexA: store.annexABaseline, annexB: store.annexBBaseline, annexC: store.annexCBaseline })
    : [];
  const localOpen = openTotal(openList);
  // The API's count when it refused a sign-off for open items (409), until
  // the case is fetched again.
  const [refusedOpen, setRefusedOpen] = useState<number | null>(null);
  useEffect(() => setRefusedOpen(null), [report.review]);
  const openN = refusedOpen ?? localOpen;
  const needAck = (Boolean(review) && openN > 0) || refusedOpen !== null;
  // AI suggestions nobody decided: a warning only (owner decision 3) -- they
  // never print, and the AI-accuracy page counts them as "left".
  const undecided = isSignedOff ? 0 : undecidedCount(d);
  const [ackOpen, setAckOpen] = useState(false);
  // The tick is for a number of open items: a new number asks again.
  useEffect(() => setAckOpen(false), [openN]);

  // ---- Before sign-off (owner, 23 Nov 2026) -----------------------------------
  // The must-have facts still missing, from the case as saved: a block, no
  // tick gets past it. The API's list when it refused a sign-off for them
  // (409 must_have), until the case is fetched again.
  // Kept against the review it was refused under: a refreshed one drops it.
  const [refusedMissing, setRefusedMissing] = useState<{ base: ReportDetail["review"]; list: MustHaveItem[] } | null>(null);
  const refusedList = refusedMissing && refusedMissing.base === report.review ? refusedMissing.list : null;
  const missing = isSignedOff ? [] : (refusedList ?? beforeSignOff(report.review));

  // ---- Prices to confirm (Stage 1, owner 24 Nov 2026) -------------------------
  // Annex A prices filled in for the person and not yet confirmed, from the
  // table as saved: a block like the must-haves. The API's list when it
  // refused a sign-off for them, until Annex A changes. Old cases and an
  // older server have none.
  const [refusedPrices, setRefusedPrices] = useState<RefusedPrices | null>(null);
  const refusedPriceLines = refusedPrices && refusedPrices.base === store.annexABaseline ? refusedPrices.lines : null;
  const pricesToConfirm = isSignedOff ? [] : (refusedPriceLines ?? unconfirmedPriceLines(store.annexABaseline));
  const confirmPrices = useConfirmAllPrices(report.id, store);
  const [confirmPricesError, setConfirmPricesError] = useState<string | null>(null);
  // "Confirm all prices" here goes through the same list as Annex A's
  // (review M3): every waiting line of Annex A as saved, with its amount,
  // numbered as Annex A shows it; only those are confirmed.
  const [confirmListOpen, setConfirmListOpen] = useState(false);
  const savedWaiting: ConfirmPriceLine[] = inSections(store.annexABaseline).flatMap((r, i) =>
    (r.part_name || "").trim() && isPriceUnconfirmed(r)
      ? [shownLine(r, i + 1, `${r.line_id ?? "line"}-${i}`)]
      : []
  );
  const openConfirmList = () => {
    if (confirmPrices.busy) return;
    if (store.dirty.annexA || store.status.annexA.save === "saving") {
      setConfirmPricesError("Save or discard your Annex A changes first: Confirm all prices works on Annex A as saved.");
      return;
    }
    setConfirmPricesError(null);
    setConfirmListOpen(true);
  };
  const handleConfirmPrices = async (shown: ConfirmPriceLine[]) => {
    if (confirmPrices.busy) return;
    setConfirmPricesError(null);
    const res = await confirmPrices.confirmAll(shown);
    if ("error" in res) {
      setConfirmPricesError(res.error);
      return;
    }
    setRefusedPrices(null);
    setSignOffError(null);
  };

  // ---- Annex B empty (owner, 10 Dec 2026) ---------------------------------------
  // No Annex B lines and no "No labour", from the case as saved: a block
  // like the must-haves, for every account, admins too. The API's answer
  // when it refused a sign-off (409, labour_missing), kept against the
  // review it was refused under: a refreshed one drops it. An older API
  // sends neither: nothing shows.
  const [refusedLabour, setRefusedLabour] = useState<{ base: ReportDetail["review"]; missing: boolean } | null>(null);
  const refusedLabourMissing = refusedLabour && refusedLabour.base === report.review ? refusedLabour.missing : null;
  const annexBEmpty = !isSignedOff && (refusedLabourMissing ?? labourMissing(report.review));

  const blockedReasons = [
    missing.length ? missing.map((m) => m.label).join(", ") + " (fill in or mark N/A)" : "",
    pricesToConfirm.length ? `confirm ${pricesToConfirm.length} Annex A price${pricesToConfirm.length === 1 ? "" : "s"}` : "",
    annexBEmpty ? "add the Annex B lines, or press No labour there" : "",
  ].filter(Boolean);

  // The signature pad. Only what was actually drawn is sent: an untouched
  // pad used to go out as a blank image.
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [isDrawing, setIsDrawing] = useState(false);
  // The one pointer drawing (review L8): a second finger or a palm resting
  // beside the pen draws nothing.
  const drawingPointer = useRef<number | null>(null);
  const [hasSignature, setHasSignature] = useState(false);

  useEffect(() => {
    const ctx = canvasRef.current?.getContext("2d");
    if (ctx) {
      ctx.strokeStyle = "#1e3a8a";
      ctx.lineWidth = 2.5;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
    }
  }, [signOffLocked]);

  const padPoint = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    // The canvas may be shown narrower than its drawing size.
    const sx = e.currentTarget.width / rect.width;
    const sy = e.currentTarget.height / rect.height;
    return { x: (e.clientX - rect.left) * sx, y: (e.clientY - rect.top) * sy };
  };

  // Pointer events, so a finger and a pen draw as the mouse does (the pad
  // used to take mouse events only: nothing could be drawn on a tablet).
  // The canvas has touch-action: none, so a stroke doesn't scroll the page;
  // the pointer is captured, so a stroke that leaves the pad keeps going.
  const handlePadDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    // Nothing more is drawn once the sign-off is on its way.
    if (isSigningOff || drawingPointer.current !== null) return;
    const ctx = canvasRef.current?.getContext("2d");
    if (!ctx) return;
    e.preventDefault();
    drawingPointer.current = e.pointerId;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const { x, y } = padPoint(e);
    // A new stroke starts where the pen lands (strokes used to join up).
    ctx.beginPath();
    ctx.moveTo(x, y);
    setIsDrawing(true);
  };

  const handlePadUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.pointerId !== drawingPointer.current) return;
    drawingPointer.current = null;
    if (e.currentTarget.hasPointerCapture?.(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    setIsDrawing(false);
  };

  const handlePadMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!isDrawing || e.pointerId !== drawingPointer.current) return;
    const ctx = canvasRef.current?.getContext("2d");
    if (!ctx) return;
    const { x, y } = padPoint(e);
    ctx.lineTo(x, y);
    ctx.stroke();
    setHasSignature(true);
  };

  const handleClearSignature = () => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (canvas && ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
    setHasSignature(false);
  };

  // Reopened (signed off -> draft again): the declaration and the signature
  // start blank, not with the previous signer's tick and drawing.
  useEffect(() => {
    if (isSignedOff) return;
    setDeclared(false);
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (canvas && ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
    setHasSignature(false);
  }, [isSignedOff]);

  const handleSignOffSubmit = async () => {
    // Unsaved changes are saved first ("Save all and sign off", owner 26 Nov
    // 2026) instead of a refusal. They may be what fills a must-have,
    // confirms a price or adds the Annex B lines, so with changes to save
    // those checks are the API's (its 409 lists them, shown above as before).
    const saveFirst = store.anyDirty;
    if (!saveFirst && missing.length > 0) {
      setSignOffError(`Not signed off: ${missing.length} thing${missing.length === 1 ? "" : "s"} before sign-off (above).`);
      return;
    }
    if (!saveFirst && pricesToConfirm.length > 0) {
      setSignOffError(`Not signed off: ${pricesToConfirm.length} Annex A price${pricesToConfirm.length === 1 ? "" : "s"} to confirm (above).`);
      return;
    }
    if (!saveFirst && annexBEmpty) {
      setSignOffError("Not signed off: Annex B is empty (above).");
      return;
    }
    if (!declared) {
      setSignOffError("Tick the declaration before signing off.");
      return;
    }
    if (needAck && !ackOpen) {
      setSignOffError(`${openN === 1 ? "1 item is" : `${openN} items are`} still open. Finish ${openN === 1 ? "it" : "them"}, or tick "${openItemsLabel(openN)}".`);
      return;
    }
    if (store.anySaving || store.savingAll) {
      setSignOffError("Wait for the save to finish before signing off.");
      return;
    }

    setIsSigningOff(true);
    setSignOffError(null);
    // Every tab's inputs are off from here until the sign-off answers
    // (review M1): nothing typed meanwhile could be left out of the signed
    // report. The edits counted now must still be the count at the end.
    store.setSigningLock(true);
    const editsAtStart = store.editCount();
    // Unlocked again on every way out but a signed case (which reloads),
    // a throw included (second review L1: a dropped connection or a restart
    // mid-way used to leave every tab read-only until a reload).
    let signed = false;
    try {
      // Sign-off locks the case with the tables as saved: every tab with
      // changes is saved first, with its own Save, and nothing is signed if
      // one of them refused (its error shows on the tab and the Save all bar).
      if (saveFirst) {
        const saved = await store.saveAll();
        if (!saved.ok) {
          const names = saved.failed.map((k) => SECTION_TITLES[k]).join(", ");
          setSignOffError(
            saved.failed.length
              ? `Not signed off: ${names} couldn't be saved (see the bar at the bottom). Your changes are still on the page.`
              : "Not signed off: the changes couldn't be saved. Try again."
          );
          return;
        }
      }
      // Belt and braces (review M1): anything typed since the sign-off began
      // was not saved, so it would be missing from the signed report.
      if (store.editCount() !== editsAtStart) {
        setSignOffError("Not signed off: something was changed while saving. Save again, then sign off.");
        return;
      }

      const payload: SignOffRequest = {
        // Only what was drawn or typed here. The lump sum and working days
        // are not sent: Annex C saves them itself and the API keeps them.
        signature_data_url: hasSignature && canvasRef.current ? canvasRef.current.toDataURL("image/png") : undefined,
        signatory_title: signatoryTitle.trim() || DEFAULT_TITLE,
        remarks: remarks.trim() || undefined,
        // True only because the surveyor ticked it (checked above).
        terms_accepted: true,
        // Only when they ticked "Sign off with N items open" (never sent to
        // an older API, which shows no such tick).
        ...(needAck && ackOpen ? { open_items_ack: true } : {}),
      };

      const res = await signOffReportAction(report.id, payload);
      if ("error" in res) {
        if (res.mustHave || res.unconfirmedPrices || res.labourMissing) {
          // Refused for must-have facts, unconfirmed prices and/or an empty
          // Annex B (saved since this page loaded, or someone else's
          // change): the API's lists replace ours -- all come in one answer.
          setRefusedMissing({ base: report.review, list: res.mustHave ?? [] });
          setRefusedPrices({ base: store.annexABaseline, lines: res.unconfirmedPrices ?? [] });
          setRefusedLabour({ base: report.review, missing: res.labourMissing === true });
          setSignOffError(`Not signed off: ${res.error}`);
        } else if (res.openItems) {
          // Refused for open items: say how many, and offer the extra tick.
          const n = res.openItems.open;
          setRefusedOpen(n);
          setAckOpen(false);
          setSignOffError(`Not signed off: ${res.error} Finish ${n === 1 ? "it" : "them"} (see Open items), or tick "${openItemsLabel(n)}" and sign off again.`);
        } else {
          setSignOffError(res.error);
        }
        return;
      }
      signed = true;
      window.location.reload();
    } catch {
      setSignOffError("Not signed off: Carlink's server didn't answer. Check the connection and try again.");
    } finally {
      if (!signed) {
        setIsSigningOff(false);
        store.setSigningLock(false);
      }
    }
  };

  // ---- Letter values --------------------------------------------------------
  const workshopName = d.insurance_details?.workshop_assigned?.trim() || "";
  const letterLump = lumpValue;
  const letterDays = daysValue;

  return (
    <div className="card-glass" style={{ padding: 20 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
        <div>
          <h4 style={{ fontSize: 14, fontWeight: 700, margin: 0 }}>Annex C : Recommendation</h4>
          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
            {plate ? `${plate} — ` : ""}The letter as the report prints it. Only the lump sum and the working days are typed here; the rest comes from the cover page and the
            annexes as saved.
          </div>
          <LockedNote isSignedOff={isSignedOff} canEdit={canEdit} />
        </div>
        <ReportDownloads reportId={report.id} anyDirty={store.anyDirty} fileBase={[d.report_id?.trim(), plate].filter(Boolean).join(" ")} />
      </div>

      <div className="annex-letter">
        <p>
          We have inspected thoroughly the actual damages found on the vehicle and our assessment is appended in the Annex(es) attached. The condition and age of the vehicle was
          considered before we reached our recommendation as to whether the parts need replacement or repair.
        </p>
        <p>
          {workshopName ? <Var>{workshopName}</Var> : <Missing>(Workshop not recorded — see the cover page)</Missing>} estimated repair cost is{" "}
          {anyPriced ? <Var>{formatSgd(savedTotal.est)}</Var> : <Missing>(not yet priced)</Missing>} and we have adjusted it to{" "}
          {anyPriced ? <Var>{formatSgd(savedTotal.adj)}</Var> : <Missing>(not yet priced)</Missing>} on a part by part basis. However, taking into consideration the age of the
          vehicle and the availability of used/recondition components. We, therefore recommend a contract lump sum repair cost.
        </p>
        <p>
          The repairer have agreed to undertake the repairs on a contract lump sum of {letterLump != null ? <Var>{formatSgd(letterLump)}</Var> : <Missing>(to be agreed)</Missing>},
          according to acceptable quality and standard. (Repairer discretion to repair parts, to replace with old parts, or to replace with OEM or genuine parts).
        </p>
        <p>
          The entire repair of the damaged vehicle should be completed within a reasonable period of {letterDays != null ? <Var>{letterDays}</Var> : <Missing>(to be agreed)</Missing>}{" "}
          working days.
        </p>
        <p>
          We have advised the repairer that the inspection was conducted strictly on a WITHOUT PREJUDICE basis and we have not given any instruction and authorisation to proceed
          with the repair of the vehicle.
        </p>
        <p>We are reverting the matter to you for your discretion and enclosed is our invoice for service rendered.</p>

        <div className="letter-closing">
          <p style={{ marginBottom: 4 }}>Yours faithfully,</p>
          {firmName && <p style={{ marginBottom: 4, fontWeight: 700, textTransform: "uppercase" }}>{firmName}</p>}
          {isSignedOff ? (
            <>
              {signOff?.signature_data_url ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={signOff.signature_data_url} alt="Signature" style={{ height: 60, display: "block", margin: "8px 0" }} />
              ) : (
                <div style={{ height: 40 }} />
              )}
              <p style={{ marginBottom: 2, fontWeight: 700, textTransform: "uppercase" }}>{surveyorName || "Not recorded"}</p>
              <p style={{ marginBottom: 2 }}>{signOff?.signatory_title || DEFAULT_TITLE}</p>
              {qualifications && <p style={{ marginBottom: 0 }}>{qualifications}</p>}
            </>
          ) : (
            <div className="letter-draft">DRAFT — not signed off</div>
          )}
        </div>
      </div>

      <div className="annex-c-inputs">
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11, color: "var(--text-muted)" }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            Contract lump sum (S$)
            {review && <ReviewBadge state={annexCFieldState(lumpValue, review.fields?.[ANNEX_C_KEYS.lump])} review={review.fields?.[ANNEX_C_KEYS.lump]} label="Contract lump sum" />}
          </span>
          <input
            type="text"
            inputMode="decimal"
            value={lumpText}
            placeholder="Not recorded"
            aria-invalid={isBadAmount(lumpText) ? true : undefined}
            disabled={annexCLocked}
            onChange={(e) => store.setAnnexC({ lumpText: e.target.value })}
            style={{ ...fieldInputStyle, fontFamily: "var(--font-mono)", width: 160 }}
          />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11, color: "var(--text-muted)" }}>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            Working days
            {review && <ReviewBadge state={annexCFieldState(daysValue, review.fields?.[ANNEX_C_KEYS.days])} review={review.fields?.[ANNEX_C_KEYS.days]} label="Working days" />}
          </span>
          <input
            type="text"
            inputMode="numeric"
            value={daysText}
            placeholder="Not recorded"
            aria-invalid={badDays ? true : undefined}
            disabled={annexCLocked}
            onChange={(e) => store.setAnnexC({ daysText: e.target.value })}
            style={{ ...fieldInputStyle, fontFamily: "var(--font-mono)", width: 100 }}
          />
        </label>
        {!readOnly && (
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", marginLeft: "auto" }}>
            <UnsavedNote state={status.save} dirty={annexCDirty} />
            <SavedNote state={status.save} dirty={annexCDirty} />
            <button type="button" className="btn-secondary-modern" style={{ fontSize: 11, padding: "6px 12px" }} disabled={!annexCDirty || annexCLocked} onClick={handleDiscardAnnexC}>
              <RotateCcw style={{ width: 13, height: 13 }} /> Discard changes
            </button>
            <button
              type="button"
              className="btn-primary-modern"
              style={{ fontSize: 11, padding: "6px 14px" }}
              disabled={!annexCDirty || annexCLocked || isBadAmount(lumpText) || badDays}
              onClick={() => void handleSaveAnnexC()}
            >
              <Save style={{ width: 13, height: 13 }} /> {status.save === "saving" ? "Saving…" : "Save Annex C"}
            </button>
          </div>
        )}
      </div>
      {status.save === "error" && status.error && (
        <div className="setup-error" style={{ marginTop: 10, marginBottom: 0 }}>
          {status.error}
        </div>
      )}

      {/* ---- Sign-off ------------------------------------------------- */}
      <div className="signoff-box">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
          <div>
            <h4 style={{ fontSize: 14, fontWeight: 800, margin: 0 }}>Sign-off</h4>
            <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
              {isSignedOff
                ? "Signed off. The report prints with the signature below."
                : "Signing off locks the case with the cover page and Annexes A to C as last saved, and prints the signature on Annex C."}
            </div>
          </div>
          {isSignedOff ? (
            <span className="chip-severity minor" style={{ fontSize: 11, display: "inline-flex", alignItems: "center", gap: 6 }}>
              <CheckCircle2 style={{ width: 14, height: 14 }} /> Signed off
              {signOff?.signature_date && <span suppressHydrationWarning>on {new Date(signOff.signature_date).toLocaleDateString("en-SG")}</span>}
            </span>
          ) : (
            <span className="chip-severity moderate" style={{ fontSize: 11 }}>
              Not signed off
            </span>
          )}
        </div>

        <div className="signoff-grid">
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div>
              <div className="detail-field-label">Signed by</div>
              <div style={{ fontSize: 14, fontWeight: 800, color: surveyorName ? "var(--text-primary)" : "var(--text-muted)" }}>{surveyorName || "Not recorded"}</div>
              <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                {qualifications || "No qualifications on the profile"}
                {licenseNumber ? ` · Licence ${licenseNumber}` : ""}
              </div>
            </div>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11, color: "var(--text-muted)" }}>
              Title printed under the name
              <input
                type="text"
                value={isSignedOff ? signOff?.signatory_title || DEFAULT_TITLE : signatoryTitle}
                disabled={signOffLocked || isSigningOff}
                onChange={(e) => setSignatoryTitle(e.target.value)}
                style={fieldInputStyle}
              />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 11, color: "var(--text-muted)" }}>
              Remarks (kept on the case, not printed)
              <textarea
                value={isSignedOff ? signOff?.remarks || "" : remarks}
                placeholder={isSignedOff ? "None" : "Anything the next person should know"}
                rows={3}
                disabled={signOffLocked || isSigningOff}
                onChange={(e) => setRemarks(e.target.value)}
                style={{ ...fieldInputStyle, resize: "vertical" }}
              />
            </label>
          </div>

          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <div className="detail-field-label">Signature</div>
              {!signOffLocked && (
                <button
                  type="button"
                  style={{ fontSize: 11, background: "none", border: "none", color: "var(--text-muted)", cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 4 }}
                  onClick={handleClearSignature}
                >
                  <Eraser style={{ width: 12, height: 12 }} /> Clear
                </button>
              )}
            </div>
            {!signOffLocked ? (
              <canvas
                ref={canvasRef}
                width={360}
                height={160}
                className="signature-canvas-pad"
                style={{ width: "100%", maxWidth: 360, background: "#ffffff", touchAction: "none" }}
                aria-label="Draw your signature"
                onPointerDown={handlePadDown}
                onPointerMove={handlePadMove}
                onPointerUp={handlePadUp}
                onPointerCancel={handlePadUp}
              />
            ) : (
              <div className="signature-canvas-pad" style={{ cursor: "default" }}>
                {/* A signature only once signed off -- this used to
                    render the surveyor's name as a cursive signature
                    on unsigned cases. */}
                {isSignedOff ? (
                  signOff?.signature_data_url ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={signOff.signature_data_url} alt="Signature" style={{ maxHeight: 120, maxWidth: "100%" }} />
                  ) : (
                    <div style={{ fontFamily: "Georgia, serif", fontStyle: "italic", fontSize: 22, color: "var(--text-primary)" }}>{surveyorName || "Signed"}</div>
                  )
                ) : (
                  <div style={{ fontSize: 12, color: "var(--text-muted)" }}>Not signed.</div>
                )}
              </div>
            )}
            {!signOffLocked && (
              <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                Draw with the mouse, a finger or a pen. Left blank, the report prints the name and title without a signature image.
              </div>
            )}
          </div>
        </div>

        {missing.length > 0 && !signOffLocked && <MustHaveList reportId={report.id} missing={missing} onOpenTab={onOpenTab} />}

        {pricesToConfirm.length > 0 && !signOffLocked && (
          <PricesToConfirmList
            reportId={report.id}
            lines={pricesToConfirm}
            busy={confirmPrices.busy}
            error={confirmPricesError}
            onConfirm={openConfirmList}
            onOpenTab={onOpenTab}
          />
        )}

        {annexBEmpty && !signOffLocked && <AnnexBEmptyBox reportId={report.id} unsaved={store.dirty.annexB} onOpenTab={onOpenTab} />}

        {confirmListOpen && (
          <ConfirmPricesDialog
            lines={savedWaiting}
            busy={confirmPrices.busy}
            savesFirst={false}
            onCancel={() => setConfirmListOpen(false)}
            onConfirm={(shown) =>
              void handleConfirmPrices(shown).finally(() => {
                setConfirmListOpen(false);
              })
            }
          />
        )}

        {review && <OpenItemsList reportId={report.id} sections={openList} total={localOpen} onOpenTab={onOpenTab} onOpenRecord={onOpenRecord} />}

        {undecided > 0 && !signOffLocked && (
          <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--badge-amber-text)", marginBottom: 6 }}>
            <AlertTriangle style={{ width: 14, height: 14, flexShrink: 0 }} aria-hidden="true" />
            <span>
              {undecided === 1 ? "1 AI suggestion is" : `${undecided} AI suggestions are`} not decided. They don&apos;t print; decide them on the
              Damage detection tab, or sign off as it is.
            </span>
          </div>
        )}

        <label className="compliance-check-item">
          <input type="checkbox" checked={declared} disabled={signOffLocked || isSigningOff} onChange={(e) => setDeclared(e.target.checked)} />
          <span>I inspected the vehicle, and Annexes A to C are my assessment of the actual damage found, made strictly on a WITHOUT PREJUDICE basis; no repair was authorised.</span>
        </label>

        {needAck && !signOffLocked && (
          <label className="compliance-check-item" style={{ marginTop: 6 }}>
            <input type="checkbox" checked={ackOpen} disabled={isSigningOff} onChange={(e) => setAckOpen(e.target.checked)} />
            <span>
              <strong>{openItemsLabel(openN)}</strong>: blank fields print as &quot;Not recorded&quot;, and values nobody checked print as they stand.
            </span>
          </label>
        )}

        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", paddingTop: 10, borderTop: "1px solid var(--border-color)", flexWrap: "wrap", gap: 10 }}>
          <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
            {isSignedOff
              ? "This case is locked. Reopen it to change anything."
              : store.anyDirty
                ? `Unsaved changes to ${SECTIONS.filter((k) => store.dirty[k])
                    .map((k) => SECTION_TITLES[k])
                    .join(", ")} are saved first: sign-off takes the case as saved.`
                : "Save every tab first: sign-off takes the case as saved."}
          </div>

          {signOffError && <div style={{ color: "var(--danger, #ef4444)", fontSize: 12 }}>{signOffError}</div>}

          {profileIncomplete && (
            <div style={{ color: "var(--badge-amber-text)", fontSize: 12 }}>
              {noFullName ? "Your profile has no full name yet, so the report will print your username." : "Your profile has no licence number, so the report will print without one."}{" "}
              <a href="/settings#my-profile" className="setup-help-link">
                Add it in Settings
              </a>
            </div>
          )}

          {isSignedOff ? (
            canReopen ? (
              <ReopenCaseButton reportId={report.id} />
            ) : (
              <div style={{ color: "var(--text-muted)", fontSize: 12 }}>Only the signer or an admin can reopen it.</div>
            )
          ) : !canSignOff ? (
            <div style={{ color: "var(--badge-amber-text)", fontSize: 12 }}>Your account can&apos;t sign off reports yet. Ask an admin to sign it off, or to allow you.</div>
          ) : (
            <button
              type="button"
              className="btn-primary-modern"
              style={{ padding: "10px 24px", fontSize: 13 }}
              disabled={isSigningOff || store.savingAll || (!store.anyDirty && (missing.length > 0 || pricesToConfirm.length > 0 || annexBEmpty))}
              title={
                store.anyDirty
                  ? "Saves every tab with changes, then signs off"
                  : blockedReasons.length > 0
                    ? `First: ${blockedReasons.join("; ")}`
                    : undefined
              }
              onClick={() => void handleSignOffSubmit()}
            >
              <CheckCircle2 style={{ width: 16, height: 16 }} />
              {isSigningOff ? (store.savingAll ? "Saving…" : "Signing off…") : store.anyDirty ? "Save all and sign off" : "Sign off"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
