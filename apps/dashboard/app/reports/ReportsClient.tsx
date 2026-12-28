"use client";

import { useState, useMemo, useEffect, useEffectEvent, useOptimistic, useRef, useTransition, type CSSProperties } from "react";
import Link from "next/link";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { ArrowRight, CarFront, ChevronLeft, ChevronRight, FileText, Inbox, Plus, RefreshCw, Search, UserX } from "lucide-react";
import { type ReportSummary, type CaseScope, fileUrl, ownerLabel } from "@/lib/api";
import { useInboxCount } from "@/components/inbox/useInboxCount";
import { DeleteButton } from "@/components/DeleteButton";
import { canViewAllCases, isAdmin, useCurrentUser } from "@/components/CurrentUser";
import {
  daysOpen,
  formatSgtDate,
  formatSgtDateTime,
  getOperationalStage,
  inferVehicleName,
  inferWorkshopName,
  ourRefLabel,
  REF_TO_BE_ISSUED,
  statusKind,
  statusLabel,
  type StatusKind,
  NOT_RECORDED,
} from "@/lib/caseFields";
import {
  CASES_Q_MAX,
  CLAIM_OPTION_NONE,
  casesHref,
  claimFromOption,
  claimOptionValue,
  claimTypeOf,
  type CasesPage,
  type CasesQuery,
  type DateFilter,
  type StageTab,
} from "@/lib/casesList";
import { aiEnrichAllReportsAction, countUnassignedAction } from "./actions";
import { LoadErrorBanner } from "@/components/LoadErrorBanner";
import { lazyPart, PartLoading } from "@/components/lazyPart";
import { LazyThumb } from "@/components/LazyThumb";

// Opens on a click, so its code loads then, not with the list.
const PdfPreviewModal = lazyPart(
  dynamic(() => import("@/components/PdfPreviewModal").then((m) => m.PdfPreviewModal), { ssr: false, loading: () => <PartLoading floating /> }),
  () => import("@/components/PdfPreviewModal").then((m) => m.PdfPreviewModal),
  { floating: true },
);

type Stage = ReturnType<typeof getOperationalStage>;

/** How long the search box waits after the last key before it asks the
 * server (every case is searched there, not just the page shown). */
const SEARCH_DELAY_MS = 300;

interface Props {
  /** One page of the list, with the counts and the claim types of the
   * whole list (lib/casesList.ts pageCases, run in app/reports/page.tsx). */
  page: CasesPage;
  /** The ?scope= the list was loaded with; null for the API's default. */
  scope?: CaseScope | null;
  /** Why the list isn't the one asked for (e.g. scope_not_allowed). */
  notice?: string | null;
  /** The list couldn't be fetched: a banner with Try again, and the empty
   * table says so rather than "No cases yet". */
  loadFailed?: boolean;
}

/** The My cases / All / Unassigned switch, for admins and staff who see all
 * cases. Each is its own address so the server lists just those. */
const SCOPE_TABS: { scope: CaseScope; label: string; title: string }[] = [
  { scope: "mine", label: "My cases", title: "Cases you own" },
  { scope: "all", label: "All", title: "Every case" },
  { scope: "unassigned", label: "Unassigned", title: "Cases nobody owns yet" },
];

/** The stage tabs, in the order a case moves through them. */
const STAGE_TABS: { key: StageTab; label: string; title: string }[] = [
  { key: "all", label: "All", title: "Every case in this list" },
  { key: "intake", label: "Intake drafts", title: "Unfinished intakes, and cases with no damage recorded yet" },
  { key: "in_survey", label: "Open", title: "Filed cases a surveyor has not signed off" },
  { key: "signed", label: "Signed off", title: "Cases a surveyor has signed off" },
];

const DATE_OPTIONS: { key: DateFilter; label: string }[] = [
  { key: "all_time", label: "All time" },
  { key: "today", label: "Today" },
  { key: "yesterday", label: "Yesterday" },
  { key: "this_week", label: "This week" },
  { key: "this_month", label: "This month" },
];

/** Status chip colours by the recorded status's kind. An unknown status
 * keeps the chip's neutral default. */
const STATUS_PILL: Partial<Record<StatusKind, CSSProperties>> = {
  signed: { background: "var(--badge-green-bg)", color: "var(--badge-green-text)", borderColor: "var(--badge-green-border)" },
  intake: { background: "var(--badge-blue-bg)", color: "var(--badge-blue-text)", borderColor: "var(--badge-blue-border)" },
  awaiting: { background: "var(--badge-amber-bg)", color: "var(--badge-amber-text)", borderColor: "var(--badge-amber-border)" },
};

/** One look for the filter dropdowns; lit while the filter is on. */
function selectStyle(active: boolean): CSSProperties {
  return {
    padding: "4px 8px",
    borderRadius: 6,
    border: "1px solid var(--border-color)",
    background: active ? "var(--surface-elevated)" : "var(--surface-card)",
    color: active ? "var(--accent-cyan)" : "var(--text-primary)",
    fontSize: 11,
    outline: "none",
  };
}

/** "today", "1d ago", "12d ago": time since the case was filed. */
function filedAgo(createdAt: string): string {
  const d = daysOpen(createdAt);
  return d === 0 ? "today" : `${d}d ago`;
}

/** What a row shows, worked out once per page. Every value is recorded or
 * a stated gap. (What the search box finds a case by: lib/casesList.ts.) */
type RowInfo = {
  stage: Stage;
  vehicle: string;
  /** cover_page.report_id, or "to be issued". */
  ourRef: string;
  /** Trimmed recorded claim type; null when none. */
  claimType: string | null;
  requestedBy: string | null;
  workshop: string;
  /** "Tan Ah Huat (@ahhuat)", or "Unassigned". */
  owner: string;
  filedOn: string;
  filedAt: string;
};

export function ReportsClient({ page, scope = null, notice = null, loadFailed = false }: Props) {
  const user = useCurrentUser();
  const admin = isAdmin(user);
  // Owners only matter to someone who sees other people's cases.
  const showOwner = canViewAllCases(user);
  // The API's default when no scope was asked for.
  const activeScope: CaseScope = scope ?? (admin ? "all" : "mine");
  const rows = page.rows;
  const [previewReport, setPreviewReport] = useState<ReportSummary | null>(null);

  // The tab, the dropdowns and the page are in the address; the server
  // works the page out over every case (app/reports/page.tsx). A change
  // shows on the controls at once (optimistic) and the rows follow when the
  // server answers; until then the table is marked busy.
  const [pending, startTransition] = useTransition();
  const [shown, showQuery] = useOptimistic(page.query, (cur: CasesQuery, next: CasesQuery) => next);
  // The search box as typed, and the text last sent to the server. A
  // search that arrives from elsewhere (Back) replaces the box; never while
  // one of ours is on its way, so an older answer can't undo typing.
  const [typed, setTyped] = useState(page.query.q);
  const [asked, setAsked] = useState(page.query.q);
  const [serverQ, setServerQ] = useState(page.query.q);
  if (serverQ !== page.query.q && !pending) {
    setServerQ(page.query.q);
    if (page.query.q !== asked) {
      setAsked(page.query.q);
      setTyped(page.query.q);
    }
  }

  // "Fill derived (all)" state (the /ai-enrich-all endpoint; not an AI call)
  const [isEnrichingAll, setIsEnrichingAll] = useState(false);
  const [enrichNotice, setEnrichNotice] = useState<string | null>(null);

  const router = useRouter();

  /** Shows the list with `patch` applied (and the search box's text): the
   * first page of it, unless a page is asked for. A page is its own entry
   * in the history (Back returns to it); a filter replaces the entry. */
  const go = (patch: Partial<CasesQuery>, how: "replace" | "push" = "replace") => {
    const next: CasesQuery = { ...shown, q: typed, page: 1, ...patch };
    setAsked(next.q);
    startTransition(() => {
      showQuery(next);
      if (how === "push") router.push(casesHref(scope, next));
      else router.replace(casesHref(scope, next), { scroll: false });
    });
  };
  // A short pause after the last key, then the server searches every case.
  const searchNow = useEffectEvent(() => go({ q: typed }));
  useEffect(() => {
    if (typed === asked) return;
    const timer = window.setTimeout(searchNow, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [typed, asked]);

  // Hotkey: N opens New intake unless something is being typed.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const activeEl = document.activeElement;
      const isInput =
        activeEl &&
        (activeEl.tagName === "INPUT" ||
          activeEl.tagName === "TEXTAREA" ||
          activeEl.tagName === "SELECT" ||
          (activeEl as HTMLElement).isContentEditable);
      if (isInput) return;

      if ((e.key === "n" || e.key === "N") && !e.ctrlKey && !e.altKey && !e.metaKey) {
        e.preventDefault();
        router.push("/reports/new");
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [router]);

  // Admins' Unassigned chip. The All and Unassigned lists count it over
  // the whole list (the server does); My cases doesn't have them, so it is
  // counted separately then -- again only when the list's cases change,
  // not with every page or filter.
  const [unassignedElsewhere, setUnassignedElsewhere] = useState<number | null>(null);
  // Counts the list's own refreshes (Fill derived), which ask the chips
  // again as a new list from the server always did (review L5).
  const [refreshes, setRefreshes] = useState(0);
  useEffect(() => {
    if (!admin || activeScope !== "mine") return;
    let live = true;
    countUnassignedAction().then((n) => {
      if (live) setUnassignedElsewhere(n);
    });
    return () => {
      live = false;
    };
  }, [admin, activeScope, page.listKey, refreshes]);
  // The Public Inbox chip (release P6): reports from the public nobody has
  // taken, for people who see all cases. Asked again with every new list.
  const inboxCount = useInboxCount(showOwner, { refreshKey: `${page.listKey}.${refreshes}` });

  // Another page starts at the top of the table (it scrolls on its own).
  const tableBox = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    tableBox.current?.scrollTo({ top: 0 });
  }, [page.page]);

  const unassignedCount =
    activeScope === "unassigned" ? page.total : activeScope === "all" ? page.unassignedCount : unassignedElsewhere;

  const rowInfo = useMemo(() => {
    const map = new Map<ReportSummary, RowInfo>();
    for (const r of rows) {
      // report_id and requested_by are the two fields GET /reports gained
      // this round (contract2, section 1): null until the cover page
      // records them, so the row says "to be issued" / "Not recorded".
      map.set(r, {
        stage: getOperationalStage(r),
        vehicle: inferVehicleName(r),
        ourRef: ourRefLabel(r.report_id),
        claimType: claimTypeOf(r),
        requestedBy: (r.requested_by || "").trim() || null,
        workshop: inferWorkshopName(r.workshop_assigned),
        owner: ownerLabel(r.owner),
        filedOn: formatSgtDate(r.created_at),
        filedAt: formatSgtDateTime(r.created_at),
      });
    }
    return map;
  }, [rows]);

  // The claim-type dropdown lists only values recorded on cases in this
  // list -- it used to offer fixed "archetypes" that matched nothing. A
  // claim type the list no longer has falls back to All (the server).
  const claimTypeOptions = page.claimTypes;
  const stageCounts = page.stageCounts;
  const pendingCount = page.pendingCount;

  // Filters other than the stage tab. Used for Reset and to tell "no
  // intake drafts at all" from "none matching these filters" (that one by
  // what the rows were worked out for, so it matches them).
  const narrowed = shown.date !== "all_time" || shown.claim !== "" || typed.trim() !== "";
  const hasFilters = shown.stage !== "all" || narrowed;
  const rowsNarrowed = page.query.date !== "all_time" || page.query.claim !== "" || page.query.q.trim() !== "";
  const resetFilters = () => {
    setTyped("");
    go({ q: "", stage: "all", date: "all_time", claim: "" });
  };

  // "Fill derived (all)" (POST /reports/ai-enrich-all). Despite the endpoint
  // name it is not an AI call and invents nothing: it only derives the
  // vehicle summary from make/model, the body type from the vehicle
  // catalogue, and unpriced Annex A rows from the recorded damage list.
  const handleEnrichAll = async () => {
    setIsEnrichingAll(true);
    setEnrichNotice("Filling derived fields on all cases...");
    try {
      const res = await aiEnrichAllReportsAction();
      if ("error" in res) {
        setEnrichNotice(`Fill derived fields failed: ${res.error}`);
      } else {
        setEnrichNotice(`Derived fields filled on ${res.count ?? 0} case${res.count === 1 ? "" : "s"}.`);
        // The vehicle names in the rows may have changed: ask for the list again.
        router.refresh();
        setRefreshes((n) => n + 1);
      }
    } catch {
      setEnrichNotice("Fill derived fields failed.");
    } finally {
      setIsEnrichingAll(false);
      setTimeout(() => setEnrichNotice(null), 4000);
    }
  };

  // An empty list says whether it is empty or just filtered.
  const emptyListText = loadFailed
    ? "Couldn't load the cases. Try again above."
    : page.total > 0
      ? "No cases match these filters."
      : activeScope === "unassigned"
        ? "No unassigned cases. Every case has an owner."
        : activeScope === "mine"
          ? "You have no cases yet. Cases you start, or an admin gives you, appear here."
          : "No cases yet.";
  const columnCount = showOwner ? 8 : 7;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      {/* Title, scope, counts, actions */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", minHeight: 36 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <h1 style={{ margin: 0, fontSize: 17, fontWeight: 800, letterSpacing: "-0.02em", whiteSpace: "nowrap" }}>Cases</h1>

          {showOwner && (
            <div className="view-mode-toggle case-scope-switch" style={{ padding: 2 }} role="tablist" aria-label="Which cases">
              {SCOPE_TABS.map((t) => (
                <Link
                  key={t.scope}
                  href={casesHref(t.scope, { ...shown, q: typed, page: 1 })}
                  prefetch={false}
                  role="tab"
                  aria-selected={activeScope === t.scope}
                  className={`view-mode-btn ${activeScope === t.scope ? "active" : ""}`}
                  style={{ padding: "4px 8px", fontSize: 11 }}
                  title={t.title}
                >
                  {t.label}
                </Link>
              ))}
            </div>
          )}

          <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 11, color: "var(--text-muted)" }}>
            <span>
              <strong style={{ color: "var(--text-primary)" }}>{stageCounts.all}</strong> case{stageCounts.all === 1 ? "" : "s"}
              {" · "}
              <strong style={{ color: "var(--badge-amber-text)" }}>{pendingCount}</strong> awaiting sign-off
            </span>
            {admin && (
              <Link
                href={casesHref("unassigned", { ...shown, q: typed, page: 1 })}
                prefetch={false}
                className={`kpi-chip-compact case-unassigned-chip ${unassignedCount ? "has-cases" : ""}`}
                title="Cases nobody owns yet. Open one and use Assign to give it to someone."
              >
                <UserX style={{ width: 11, height: 11 }} />
                <strong>{unassignedCount ?? "—"}</strong> Unassigned
              </Link>
            )}
            {showOwner && (
              <Link
                href="/inbox"
                prefetch={false}
                className={`kpi-chip-compact case-unassigned-chip ${inboxCount?.new ? "has-cases" : ""}`}
                title="Reports the public sent through the Telegram bot that nobody has taken yet"
              >
                <Inbox style={{ width: 11, height: 11 }} />
                Inbox <strong>{inboxCount ? inboxCount.new : "—"}</strong>
              </Link>
            )}
          </div>
        </div>

        <div style={{ display: "flex", gap: 8, alignItems: "center", flexShrink: 0 }}>
          {enrichNotice && (
            <div style={{ fontSize: 11, fontWeight: 700, color: "var(--accent-cyan)", display: "flex", alignItems: "center", gap: 4 }} role="status">
              <RefreshCw style={{ width: 12, height: 12 }} /> {enrichNotice}
            </div>
          )}

          {/* Every case at once: admins only (the API refuses others). */}
          {admin && (
            <button
              type="button"
              onClick={handleEnrichAll}
              disabled={isEnrichingAll}
              className="btn-secondary-modern"
              style={{ fontSize: 11, padding: "5px 10px", display: "inline-flex", alignItems: "center", gap: 5 }}
              title="On every case: vehicle summary from the recorded make/model, body type from the vehicle catalogue, and unpriced Annex A rows from the recorded damage list. Not AI; adds no new facts."
            >
              <RefreshCw style={{ width: 12, height: 12, color: "var(--accent-cyan)" }} />
              <span>{isEnrichingAll ? "Filling..." : "Fill derived (all)"}</span>
            </button>
          )}

          <Link
            href="/reports/new"
            className="btn-primary-modern"
            style={{ fontSize: 11, padding: "5px 12px", display: "inline-flex", alignItems: "center", gap: 5 }}
            title="Start a new intake (shortcut: N)"
          >
            <Plus style={{ width: 13, height: 13 }} />
            <span>New intake</span>
            <kbd style={{ fontSize: 9, padding: "1px 4px", background: "rgba(255,255,255,0.2)", borderRadius: 3, fontFamily: "monospace" }}>N</kbd>
          </Link>
        </div>
      </div>

      {loadFailed && <LoadErrorBanner what="your cases" />}

      {notice && (
        <div className="case-scope-notice" role="status">
          {notice}
        </div>
      )}

      {/* Stage tabs and filters */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <div className="view-mode-toggle" style={{ padding: 2, overflowX: "auto" }} role="tablist" aria-label="Stage">
          {STAGE_TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={shown.stage === t.key}
              className={`view-mode-btn ${shown.stage === t.key ? "active" : ""}`}
              onClick={() => go({ stage: t.key })}
              style={{ padding: "4px 10px", fontSize: 11, whiteSpace: "nowrap" }}
              title={t.title}
            >
              {t.label} ({stageCounts[t.key]})
            </button>
          ))}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <select
            value={shown.date}
            onChange={(e) => go({ date: e.target.value as DateFilter })}
            style={selectStyle(shown.date !== "all_time")}
            title="Filed within"
            aria-label="Filed within"
          >
            {DATE_OPTIONS.map((o) => (
              <option key={o.key} value={o.key}>
                {o.label}
              </option>
            ))}
          </select>

          <select
            value={claimOptionValue(shown.claim)}
            onChange={(e) => go({ claim: claimFromOption(e.target.value) })}
            style={selectStyle(shown.claim !== "")}
            title="Claim type, as recorded on the cases"
            aria-label="Claim type"
          >
            <option value="">All claim types</option>
            {claimTypeOptions.values.map((ct) => (
              <option key={ct} value={claimOptionValue(ct)}>
                {ct}
              </option>
            ))}
            {claimTypeOptions.unrecorded && <option value={CLAIM_OPTION_NONE}>Claim type not recorded</option>}
          </select>

          <div style={{ position: "relative", width: 220 }}>
            <Search style={{ position: "absolute", left: 8, top: "50%", transform: "translateY(-50%)", width: 12, height: 12, color: "var(--text-muted)" }} />
            <input
              type="search"
              placeholder="Search plate, ref, owner, public ref"
              aria-label="Search cases"
              maxLength={CASES_Q_MAX}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              style={{
                width: "100%",
                padding: "4px 8px 4px 26px",
                borderRadius: 6,
                border: "1px solid var(--border-color)",
                background: "var(--surface-card)",
                color: "var(--text-primary)",
                fontSize: 11,
                outline: "none",
              }}
            />
          </div>

          {hasFilters && (
            <button
              type="button"
              onClick={resetFilters}
              style={{ fontSize: 11, background: "none", border: "none", color: "var(--accent-cyan)", cursor: "pointer", textDecoration: "underline", whiteSpace: "nowrap" }}
            >
              Reset
            </button>
          )}
        </div>
      </div>

      {/* The table */}
      <div className="card-glass triage-table-card" style={{ padding: 0, opacity: pending ? 0.6 : undefined, transition: "opacity 0.15s" }} aria-busy={pending || undefined}>
        <div className="triage-table-wrapper" style={{ margin: 0 }} ref={tableBox}>
          <table className="triage-table">
            <thead>
              <tr>
                <th>Photo</th>
                <th>Plate - vehicle</th>
                <th>Our Ref</th>
                <th>Claim type</th>
                <th>Requested by / workshop</th>
                {showOwner && <th>Owner</th>}
                <th>Status - filed</th>
                <th className="col-actions">Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const info = rowInfo.get(r)!;
                const hasRef = info.ourRef !== REF_TO_BE_ISSUED;
                return (
                  <tr key={r.id}>
                    <td>
                      {r.thumbnail_url ? (
                        // Asked for only once the page has settled, so the
                        // photos don't hold up the list's own scripts
                        // (LazyThumb); the same 48x36 box until then.
                        <span className="cases-thumb">
                          <LazyThumb src={fileUrl(r.thumbnail_url)} alt="" notBeforeSettled root=".triage-table-wrapper" />
                        </span>
                      ) : (
                        <div
                          style={{ width: 48, height: 36, borderRadius: 4, background: "var(--surface-hover)", display: "flex", alignItems: "center", justifyContent: "center" }}
                          title="No photos"
                        >
                          <CarFront style={{ width: 16, height: 16, color: "var(--text-muted)" }} />
                        </div>
                      )}
                    </td>

                    <td>
                      {/* No plate: say so. An id fragment in the plate badge
                          used to read as a registration number. */}
                      {r.plate_number ? (
                        <span className="badge-plate-command">{r.plate_number}</span>
                      ) : (
                        <span style={{ fontSize: 11, color: "var(--text-muted)" }}>Plate not recorded</span>
                      )}
                      <div className="triage-cell-truncate" style={{ fontSize: 11, color: "var(--text-primary)", fontWeight: 700, marginTop: 2 }}>
                        {info.vehicle}
                      </div>
                    </td>

                    <td>
                      <span
                        style={{ fontFamily: "var(--font-mono)", fontSize: 11, fontWeight: 700, color: hasRef ? "var(--text-primary)" : "var(--text-muted)" }}
                        title={hasRef ? "The firm's file number, from the cover page" : "No file number on the cover page yet"}
                      >
                        {info.ourRef}
                      </span>
                    </td>

                    <td>
                      <span style={{ fontSize: 11, color: info.claimType ? "var(--text-primary)" : "var(--text-muted)" }}>{info.claimType ?? NOT_RECORDED}</span>
                    </td>

                    <td>
                      <div className="triage-cell-truncate" style={{ fontSize: 11, fontWeight: 700, color: info.requestedBy ? "var(--text-primary)" : "var(--text-muted)" }}>
                        {info.requestedBy ?? NOT_RECORDED}
                      </div>
                      <div className="triage-cell-truncate" style={{ fontSize: 10, color: "var(--text-muted)", marginTop: 1 }}>
                        {info.workshop}
                      </div>
                    </td>

                    {showOwner && (
                      <td title={info.owner}>
                        <div
                          className="triage-cell-truncate"
                          style={{ fontSize: 11, fontWeight: 700, color: r.owner ? "var(--text-primary)" : "var(--badge-amber-text)" }}
                        >
                          {r.owner ? r.owner.name || `@${r.owner.username}` : "Unassigned"}
                        </div>
                        {r.owner && (
                          <div className="triage-cell-truncate" style={{ fontSize: 10, color: "var(--text-muted)", marginTop: 1 }}>
                            @{r.owner.username}
                            {!r.owner.active && " (disabled)"}
                          </div>
                        )}
                      </td>
                    )}

                    <td>
                      <span className="status-pill" style={{ ...STATUS_PILL[statusKind(r.status)], fontSize: 10, whiteSpace: "nowrap" }}>
                        {statusLabel(r.status)}
                      </span>
                      <div style={{ fontSize: 10, color: "var(--text-muted)", marginTop: 3, whiteSpace: "nowrap" }} title={`Filed ${info.filedAt}`}>
                        {info.filedOn} · {filedAgo(r.created_at)}
                      </div>
                    </td>

                    <td className="col-actions">
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 6, justifyContent: "flex-end" }}>
                        {/* An unfinished intake has nothing to print yet; it
                            can only be resumed in the wizard. */}
                        {r.status === "intake" ? (
                          <Link
                            href={`/reports/new?draft=${r.id}`}
                            prefetch={false}
                            className="btn-primary-modern"
                            style={{ fontSize: 11, padding: "4px 9px", display: "inline-flex", alignItems: "center", gap: 3 }}
                            title="Continue this intake where it was left"
                          >
                            <span>Resume intake</span>
                            <ArrowRight style={{ width: 12, height: 12 }} />
                          </Link>
                        ) : (
                          <>
                            <button
                              type="button"
                              onClick={() => setPreviewReport(r)}
                              className="btn-secondary-modern"
                              style={{ fontSize: 11, padding: "4px 8px", display: "inline-flex", alignItems: "center", gap: 4 }}
                              title="Preview the report PDF"
                            >
                              <FileText style={{ width: 12, height: 12, color: "var(--accent-primary)" }} />
                              <span>PDF</span>
                            </button>

                            {/* No prefetch: one per row would queue a request
                                for every case in view. */}
                            <Link
                              href={`/reports/${r.id}`}
                              prefetch={false}
                              className="btn-primary-modern"
                              style={{ fontSize: 11, padding: "4px 9px", display: "inline-flex", alignItems: "center", gap: 3 }}
                              title="Open the case"
                            >
                              <span>Open</span>
                              <ArrowRight style={{ width: 12, height: 12 }} />
                            </Link>
                          </>
                        )}

                        <DeleteButton id={r.id} status={r.status} ownerId={r.owner?.id ?? null} back={casesHref(scope, page.query)} />
                      </div>
                    </td>
                  </tr>
                );
              })}

              {rows.length === 0 && (
                <tr>
                  <td colSpan={columnCount} style={{ textAlign: "center", padding: 36, color: "var(--text-muted)" }}>
                    {page.query.stage === "intake" && !rowsNarrowed ? (
                      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10 }}>
                        <FileText style={{ width: 28, height: 28, opacity: 0.4 }} />
                        <div>No intake drafts.</div>
                        <Link href="/reports/new" className="btn-primary-modern" style={{ fontSize: 12, padding: "6px 14px", display: "inline-flex", alignItems: "center", gap: 6 }}>
                          <Plus style={{ width: 13, height: 13 }} /> Start a new intake
                        </Link>
                      </div>
                    ) : (
                      emptyListText
                    )}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Pages: only when the cases don't fit on one. Search and filters
          above cover every case, not just this page. */}
      {page.pageCount > 1 && (
        <nav className="cases-pager" aria-label="Pages of cases">
          <span className="cases-pager-range" role="status">
            {page.offset + 1}–{page.offset + rows.length} of {page.matched}
          </span>
          <button
            type="button"
            className="btn-secondary-modern"
            disabled={page.page <= 1 || pending}
            onClick={() => go({ page: page.page - 1 }, "push")}
          >
            <ChevronLeft style={{ width: 13, height: 13 }} /> Previous
          </button>
          <span className="cases-pager-page">
            Page {page.page} of {page.pageCount}
          </span>
          <button
            type="button"
            className="btn-secondary-modern"
            disabled={page.page >= page.pageCount || pending}
            onClick={() => go({ page: page.page + 1 }, "push")}
          >
            Next <ChevronRight style={{ width: 13, height: 13 }} />
          </button>
        </nav>
      )}

      {/* The PDF is named after the file number when there is one, else the
          plate, else just "report": never "to be issued", an id fragment
          or any other generated code. */}
      {previewReport && (
        <PdfPreviewModal
          reportId={previewReport.id}
          reportCode={(previewReport.report_id || "").trim() || previewReport.plate_number || "report"}
          isOpen={true}
          onClose={() => setPreviewReport(null)}
          trigger={null}
        />
      )}
    </div>
  );
}
