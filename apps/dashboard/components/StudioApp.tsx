"use client";

import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { AlertTriangle, CheckCircle2, ChevronDown, Eye, FileSpreadsheet, FileText, FolderOpen, Loader2, Trash2, UserRound } from "lucide-react";
import { channelLabel, ownerLabel, pdfDownloadUrl, personLabel, xlsxDownloadUrl, type DamageSummaryItem, type Owner, type ReportDetail } from "@/lib/api";
import { deleteReportAction } from "@/app/reports/actions";
import { Breadcrumb } from "@/components/Breadcrumb";
import { DamageDetectionTab } from "@/components/DamageDetectionTab";
import { ReopenCaseButton } from "@/components/ReopenCaseButton";
import { afterPageSettles } from "@/components/LazyThumb";
import { lazyPart, PartLoading } from "@/components/lazyPart";
import { SaveAllBar } from "@/components/SaveAllBar";
import { PREPARING, useReportDownload, type DownloadKind } from "@/components/useReportDownload";
import { useCurrentUser } from "@/components/CurrentUser";
import { ReviewProgress, ReviewTabCount, type ReviewSection } from "@/components/ReviewProgress";
import { useCaseReview } from "@/lib/fieldReview";
import { useCaseState, type CaseSection } from "@/lib/caseState";
import { formatSgtDateTime } from "@/lib/caseFields";
import { openingTab, type CaseTab } from "@/lib/caseTabs";

export { severityClass } from "@/lib/caseFields";

// The page opens on Damage detection: the other four tabs load their code
// when first opened (server-drawn as before when a ?tab= link opens on
// one), and once the page has settled (below), so the page's first script
// is smaller (QA-G12 speed). Once fetched, a tab opens at once, with no
// "Loading…" in between; one whose code can't be fetched says so in its
// place and the rest of the case stays (lazyPart). The drawer and dialogs
// open on a click.
const CoverTab = lazyPart(
  dynamic(() => import("@/components/CoverTab").then((m) => m.CoverTab), { loading: () => <PartLoading /> }),
  () => import("@/components/CoverTab").then((m) => m.CoverTab),
);
const AnnexATab = lazyPart(
  dynamic(() => import("@/components/AnnexATab").then((m) => m.AnnexATab), { loading: () => <PartLoading /> }),
  () => import("@/components/AnnexATab").then((m) => m.AnnexATab),
);
const AnnexBTab = lazyPart(
  dynamic(() => import("@/components/AnnexBTab").then((m) => m.AnnexBTab), { loading: () => <PartLoading /> }),
  () => import("@/components/AnnexBTab").then((m) => m.AnnexBTab),
);
const AnnexCTab = lazyPart(
  dynamic(() => import("@/components/AnnexCTab").then((m) => m.AnnexCTab), { loading: () => <PartLoading /> }),
  () => import("@/components/AnnexCTab").then((m) => m.AnnexCTab),
);
const CaseRecordDrawer = lazyPart(
  dynamic(() => import("@/components/CaseRecordDrawer").then((m) => m.CaseRecordDrawer), { ssr: false, loading: () => <PartLoading floating /> }),
  () => import("@/components/CaseRecordDrawer").then((m) => m.CaseRecordDrawer),
  { floating: true },
);
const AssignOwnerDialog = lazyPart(
  dynamic(() => import("@/components/AssignOwnerDialog").then((m) => m.AssignOwnerDialog), { ssr: false, loading: () => <PartLoading floating /> }),
  () => import("@/components/AssignOwnerDialog").then((m) => m.AssignOwnerDialog),
  { floating: true },
);
const PdfPreviewModal = lazyPart(
  dynamic(() => import("@/components/PdfPreviewModal").then((m) => m.PdfPreviewModal), { ssr: false, loading: () => <PartLoading floating /> }),
  () => import("@/components/PdfPreviewModal").then((m) => m.PdfPreviewModal),
  { floating: true },
);

/** The code of the tabs, drawer and preview, fetched once the page has
 * settled (its 3D model in), so a tab opened later is ready at once. */
function prefetchCaseParts() {
  void CoverTab.prefetch();
  void AnnexATab.prefetch();
  void AnnexBTab.prefetch();
  void AnnexCTab.prefetch();
  void CaseRecordDrawer.prefetch();
  void PdfPreviewModal.prefetch();
}

/** Damage detection, re-drawn only when its own props change (QA-G12-7).
 * It stays mounted (hidden) when another tab is open, and it is most of
 * the page: the map, its photo strip, the parts table. Without this, each
 * key typed on the Cover page re-rendered all of it (about 530 components
 * a key, 9 in 10 of the page's work). Its props below are all stable while
 * someone types elsewhere: the store's data and Annex A baseline only move
 * on a save or a refresh, and the callbacks are memoised. */
const DetectionPanel = memo(DamageDetectionTab);

const NO_PHOTOS: string[] = [];

/** The case page's five tabs mirror the firm's workbook (Cover Page, Annex
 * A, Annex B, Annex C) plus the detection that feeds them. What the report
 * never prints lives in the Case record drawer, not a sixth tab. Their ids
 * and which one a ?tab= opens: lib/caseTabs.ts (the server page needs it). */
const TABS: { id: CaseTab; no: number; label: string; section?: CaseSection; review: ReviewSection }[] = [
  { id: "detection", no: 1, label: "Damage detection", review: "damage" },
  { id: "cover", no: 2, label: "Cover page", section: "cover", review: "cover" },
  { id: "annexA", no: 3, label: "Annex A", section: "annexA", review: "annex_a" },
  { id: "annexB", no: 4, label: "Annex B", section: "annexB", review: "annex_b" },
  { id: "annexC", no: 5, label: "Annex C", section: "annexC", review: "annex_c" },
];

export function StudioApp({ report, initialTab }: { report: ReportDetail; initialTab?: string }) {
  const router = useRouter();
  // What this account may do here, as the API worked it out. The buttons
  // follow it; the API checks again on every call.
  const perms = report.permissions;
  const isSignedOff = report.status === "Signed Off" || report.data.sign_off?.status === "Signed Off";
  // Nothing can be changed once signed off, nor by someone who may only
  // look at the case.
  const readOnly = isSignedOff || !perms.edit;

  // One store for the page: server truth plus the drafts of the four
  // editable tabs (lib/caseState.ts). Save all fetches the case again after
  // its last save (each save's own server action also refreshes the page).
  const store = useCaseState(report, readOnly, () => router.refresh());
  const d = store.data;
  // Field review (contract 7): what the AI filled, what to check, what only
  // a person knows; Confirm / N/A save at once and refresh the page.
  const user = useCurrentUser();
  const fieldReview = useCaseReview(report, user, () => router.refresh());
  const v = d.vehicle_info;

  // Set by Assign, so the header shows the new owner before the refreshed
  // page arrives with it.
  const [assignedOwner, setAssignedOwner] = useState<Owner | null | undefined>(undefined);
  const owner = assignedOwner !== undefined ? assignedOwner : report.owner;
  const [assigning, setAssigning] = useState(false);
  const [recordOpen, setRecordOpen] = useState(false);
  const [reportMenuOpen, setReportMenuOpen] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  // Mounted from the first Preview on, so a second one reuses what it fetched.
  const [previewMounted, setPreviewMounted] = useState(false);
  useEffect(() => afterPageSettles(prefetchCaseParts), []);

  // Damage detection, unless the link asked for another tab (?tab=annexA).
  const [activeTab, setActiveTab] = useState<CaseTab>(() => openingTab(initialTab));
  // A tab is mounted on first open and then kept (display: none), so what
  // was fetched there (suggested lines) or typed stays on coming back.
  const [opened, setOpened] = useState<Record<CaseTab, boolean>>(() => ({
    detection: false,
    cover: false,
    annexA: false,
    annexB: false,
    annexC: false,
    [openingTab(initialTab)]: true,
  }));
  // Memoised (only state setters inside), so the props handed to the
  // memoised Damage detection panel stay the same between keystrokes.
  const showTab = useCallback((tab: CaseTab) => {
    setActiveTab(tab);
    setOpened((o) => (o[tab] ? o : { ...o, [tab]: true }));
  }, []);
  const goToAnnexA = useCallback(() => showTab("annexA"), [showTab]);

  // Same fallback the original detail page used: real damage_summary items
  // when they exist, otherwise the plain damaged_parts list with everything
  // else honestly left unknown -- never invented from the description text.
  const damageSummary = d.damage_summary;
  const damagedParts = d.damaged_parts;
  const severityLevel = d.severity_level;
  // The fallback only when there is no damage_summary at all: an empty list
  // is a real answer (every part removed), not a reason to fall back.
  const damageEntries = useMemo<DamageSummaryItem[]>(
    () =>
      Array.isArray(damageSummary)
        ? damageSummary
        : (damagedParts || []).map((p) => ({ part: p, severity: severityLevel || null, human_verified: false })),
    [damageSummary, damagedParts, severityLevel]
  );

  const photos = report.photo_urls || NO_PHOTOS;
  const photoThumbs = report.photo_thumb_urls;

  const plate = v?.plate_number || d.vehicle_details || null;
  const vehicleName = [v?.make, v?.model].filter(Boolean).join(" ") || d.vehicle_details || "Vehicle not recorded";
  // Our Ref is the firm's file number; until issued the report prints "(to
  // be issued)" and nothing here makes one up.
  const ourRef = d.report_id?.trim() || null;
  // The preview's file name, as the API names the download: "<Our Ref>
  // <plate>", else the plate, else plain "report" (PdfPreviewModal's own
  // fallback) -- never an id fragment.
  const previewCode = [ourRef, plate].filter(Boolean).join(" ");
  const signOff = d.sign_off;

  // The Report menu's downloads: fetched, with "Preparing PDF…" on the item
  // and a readable error with Try again (components/useReportDownload.ts).
  const downloads = useReportDownload(previewCode);
  const startDownload = async (kind: DownloadKind, url: string) => {
    const ok = await downloads.download(kind, url);
    if (ok) setReportMenuOpen(false);
    // A refusal shows in the menu, so it opens again if it was closed.
    else setReportMenuOpen(true);
  };
  const downloadItem = (kind: DownloadKind, url: string, label: string, title: string, Icon: typeof FileText) => (
    <button
      type="button"
      className="report-menu-item"
      role="menuitem"
      title={title}
      disabled={downloads.busy !== null}
      aria-busy={downloads.busy === kind || undefined}
      onClick={() => void startDownload(kind, url)}
    >
      {downloads.busy === kind ? (
        <Loader2 className="fr-spin" style={{ width: 13, height: 13 }} />
      ) : (
        <Icon style={{ width: 13, height: 13 }} />
      )}{" "}
      {downloads.busy === kind ? PREPARING[kind] : label}
    </button>
  );

  // The Report menu closes on a click anywhere else.
  const menuRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!reportMenuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setReportMenuOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [reportMenuOpen]);

  const tabPanelStyle = (tab: CaseTab): React.CSSProperties | undefined => (activeTab === tab ? undefined : { display: "none" });

  return (
    <div>
      <Breadcrumb items={[{ label: "Home", href: "/" }, { label: "Cases", href: "/reports" }, { label: plate || vehicleName }]} />

      {/* Header: the case as the report names it. The stepper, severity
          chip, case uuid, weather / road / traffic chips, "Authorities"
          chip and AI confidence pill went on 2026-11-04: none of them is on
          the firm's report, and the last two printed default values as
          facts. */}
      <div className="card-header case-head">
        <div style={{ minWidth: 0 }}>
          <div className="case-head-title">
            {plate && <span className="badge-plate-glow">{plate}</span>}
            <h1 style={{ fontSize: 22, fontWeight: 800, letterSpacing: "-0.02em", margin: 0 }}>{vehicleName}</h1>
            {isSignedOff ? (
              <span className="case-status-chip signed">
                <CheckCircle2 style={{ width: 12, height: 12 }} /> Signed off
                {signOff?.signature_date && <span suppressHydrationWarning> {new Date(signOff.signature_date).toLocaleDateString("en-SG")}</span>}
                {signOff?.surveyor_name ? ` by ${signOff.surveyor_name}` : ""}
              </span>
            ) : (
              <span className="case-status-chip">Draft — awaiting sign-off</span>
            )}
          </div>
          <div className="case-head-ref" style={{ marginTop: 6 }}>
            Our Ref: {ourRef ? <strong>{ourRef}</strong> : <span className="unissued">Ref to be issued</span>}
          </div>
          <div className="case-head-meta">
            <span suppressHydrationWarning>
              Filed {formatSgtDateTime(report.created_at)} via {channelLabel(report.channel)}
            </span>
            {report.public_submission?.reference && (
              <span className="case-public-chip" title="Sent by a member of the public through the Telegram bot">
                Public {report.public_submission.reference}
              </span>
            )}
          </div>
          <div className="case-owner-line">
            <UserRound style={{ width: 13, height: 13, color: "var(--text-muted)" }} />
            <span>
              Owner: <strong className={owner && !owner.active ? "case-owner-disabled" : undefined}>{ownerLabel(owner)}</strong>
            </span>
            {!owner && report.suggested_owner && <span className="case-owner-hint">Suggested: {personLabel(report.suggested_owner)}</span>}
            {perms.assign && (
              <button type="button" className="btn-secondary-modern case-owner-assign" onClick={() => setAssigning(true)}>
                Assign
              </button>
            )}
          </div>
        </div>

        <div className="case-head-actions">
          <button type="button" className="btn-secondary-modern" onClick={() => setRecordOpen(true)} title="Intake facts, police, insurer, other party, people, witnesses and the case history">
            <FolderOpen style={{ width: 13, height: 13 }} /> Case record
            {!isSignedOff && <ReviewTabCount review={fieldReview.review} section="parties" />}
          </button>

          {/* The report as the firm sends it. Unsigned, it prints as a draft. */}
          <div className="report-menu" ref={menuRef}>
            <button type="button" className="btn-secondary-modern" onClick={() => setReportMenuOpen((o) => !o)} aria-haspopup="menu" aria-expanded={reportMenuOpen}>
              <FileText style={{ width: 13, height: 13 }} /> {downloads.busy ? PREPARING[downloads.busy] : "Report"} <ChevronDown style={{ width: 12, height: 12 }} />
            </button>
            {reportMenuOpen && (
              <div className="report-menu-list" role="menu">
                {store.anyDirty && <div className="report-menu-note">Save first: downloads use what is saved.</div>}
                {downloadItem("pdf", pdfDownloadUrl(report.id), "PDF", "The report with the photo pages", FileText)}
                {downloadItem("pdfNoPhotos", pdfDownloadUrl(report.id, { photos: false }), "PDF without photos", "The four pages only", FileText)}
                {downloadItem("xlsx", xlsxDownloadUrl(report.id), "Excel", "Cover Page, Annex A, Annex B and Annex C as a workbook", FileSpreadsheet)}
                {downloads.error && (
                  <div className="report-menu-error" role="alert">
                    <AlertTriangle aria-hidden="true" style={{ width: 13, height: 13, flexShrink: 0 }} />
                    <span>{downloads.error.message}</span>
                    <button type="button" className="link-button" onClick={() => void startDownload(downloads.error!.kind, downloads.error!.url)}>
                      Try again
                    </button>
                  </div>
                )}
                <button
                  type="button"
                  className="report-menu-item"
                  role="menuitem"
                  onClick={() => {
                    setReportMenuOpen(false);
                    setPreviewOpen(true);
                    setPreviewMounted(true);
                  }}
                >
                  <Eye style={{ width: 13, height: 13 }} /> Preview PDF
                </button>
              </div>
            )}
          </div>

          {/* Goes to Annex C rather than signing here: a sign-off from this
              button used to record only the declaration tick, so the Annex C
              letter printed "(to be agreed)" for the lump sum and working
              days on a signed report. */}
          {!isSignedOff && perms.sign_off && (
            <button type="button" className="btn-primary-modern" onClick={() => showTab("annexC")}>
              <CheckCircle2 style={{ width: 14, height: 14 }} /> Sign off →
            </button>
          )}
          {/* A signed-off case is reopened by the signer or an admin. */}
          {isSignedOff && perms.reopen && <ReopenCaseButton reportId={report.id} />}

          {/* Admins only for a filed case; the API refuses anyone else. */}
          {perms.delete && (
            <form
              action={deleteReportAction}
              onSubmit={(e) => {
                if (!confirm("Delete this report? This deletes its photos and PDF too, and can't be undone.")) {
                  e.preventDefault();
                }
              }}
            >
              <input type="hidden" name="id" value={report.id} />
              <button type="submit" className="btn-secondary-modern" style={{ color: "var(--danger, #ef4444)" }}>
                <Trash2 style={{ width: 13, height: 13 }} /> Delete
              </button>
            </form>
          )}
        </div>
      </div>

      {/* The review in one line; a section opens its tab. Nothing once
          signed off, or from an older API. */}
      {!isSignedOff && (
        <ReviewProgress
          review={fieldReview.review}
          style={{ margin: "-6px 0 14px" }}
          onSelect={(section) => {
            if (section === "parties") setRecordOpen(true);
            else showTab(TABS.find((t) => t.review === section)?.id ?? "detection");
          }}
        />
      )}

      {previewMounted && (
        <PdfPreviewModal reportId={report.id} pdfUrl={report.pdf_url} reportCode={previewCode} isOpen={previewOpen} onClose={() => setPreviewOpen(false)} trigger={null} />
      )}

      {/* The five tabs; a dot marks a tab with unsaved changes. */}
      <div className="case-tab-bar" role="tablist">
        {TABS.map((tab) => {
          const dirty = tab.section ? store.dirty[tab.section] : false;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={`case-tab ${activeTab === tab.id ? "active" : ""}`}
              onClick={() => showTab(tab.id)}
              title={dirty ? `${tab.label}: unsaved changes` : undefined}
            >
              <span className="case-tab-no">{tab.no}</span> {tab.label}
              {!isSignedOff && <ReviewTabCount review={fieldReview.review} section={tab.review} />}
              {dirty && <span className="case-tab-dirty-dot" aria-label="unsaved changes" />}
            </button>
          );
        })}
      </div>

      {opened.detection && (
        <div data-case-panel="detection" style={tabPanelStyle("detection")}>
          {/* The selection the map, the suggestions and the parts table
              share lives in the tab (useDamageSelection). */}
          <DetectionPanel
            report={report}
            data={d}
            isSignedOff={isSignedOff}
            canEdit={perms.edit}
            damageEntries={damageEntries}
            vehicleName={vehicleName}
            photos={photos}
            photoThumbs={photoThumbs}
            photoPreviews={report.photo_preview_urls}
            annexAItems={store.annexABaseline}
            onDamageItemsApplied={store.applyDamageItems}
            onGoToAnnexA={goToAnnexA}
          />
        </div>
      )}
      {opened.cover && (
        <div data-case-panel="cover" style={tabPanelStyle("cover")}>
          <CoverTab report={report} store={store} canEdit={perms.edit} isSignedOff={isSignedOff} damageEntries={damageEntries} fieldReview={fieldReview} />
        </div>
      )}
      {opened.annexA && (
        <div data-case-panel="annexA" style={tabPanelStyle("annexA")}>
          <AnnexATab report={report} store={store} canEdit={perms.edit} isSignedOff={isSignedOff} onOpenCover={() => showTab("cover")} />
        </div>
      )}
      {opened.annexB && (
        <div data-case-panel="annexB" style={tabPanelStyle("annexB")}>
          <AnnexBTab report={report} store={store} canEdit={perms.edit} isSignedOff={isSignedOff} active={opened.annexB} />
        </div>
      )}
      {opened.annexC && (
        <div data-case-panel="annexC" style={tabPanelStyle("annexC")}>
          <AnnexCTab
            report={report}
            store={store}
            canEdit={perms.edit}
            canSignOff={perms.sign_off}
            canReopen={perms.reopen}
            isSignedOff={isSignedOff}
            onOpenTab={showTab}
            onOpenRecord={() => setRecordOpen(true)}
          />
        </div>
      )}

      {/* Sticky at the bottom while any tab has unsaved changes; Ctrl+S. */}
      <SaveAllBar store={store} onOpenSection={showTab} />

      {/* Draws nothing while closed, so it is only mounted while open. */}
      {recordOpen && (
        <CaseRecordDrawer
          report={report}
          open={recordOpen}
          onClose={() => setRecordOpen(false)}
          isSignedOff={isSignedOff}
          canEdit={perms.edit}
          fieldReview={fieldReview}
        />
      )}

      {assigning && (
        <AssignOwnerDialog
          reportId={report.id}
          owner={owner}
          suggested={report.suggested_owner}
          onClose={() => setAssigning(false)}
          onAssigned={(next) => {
            setAssignedOwner(next);
            setAssigning(false);
            // Brings in the "assigned" line in the case history.
            router.refresh();
          }}
        />
      )}
    </div>
  );
}
