/** The Cases list's search, filters, counts and pages (QA-G12-3).
 *
 * Worked out on the server (app/reports/page.tsx) over EVERY case in the
 * list's scope, so the browser gets one page of rows instead of the whole
 * list: with 300 cases the page was 1.6 MB and took 7 s on a slow phone.
 * The rules are the ones ReportsClient used in the browser before, moved
 * here unchanged: the stage tabs and their counts, the "Filed within" and
 * claim-type dropdowns, the search box (the same text per case), newest
 * first. Search and filters cover all cases, never just the page shown. */
import type { ReportSummary } from "./api";
import {
  formatCarlinkRef,
  getOperationalStage,
  inferInsurerName,
  inferVehicleName,
  inferWorkshopName,
  isAwaitingSignOff,
  matchesDateFilter,
} from "./caseFields";

export type Stage = ReturnType<typeof getOperationalStage>;
export type StageTab = "all" | Stage;
export type DateFilter = "all_time" | "today" | "yesterday" | "this_week" | "this_month";

/** Rows per page. A first visit on a slow phone draws only these. */
export const CASES_PAGE_SIZE = 50;

/** Claim-type filter value for cases with none recorded. A control
 * character, so it can never equal a value someone typed. In the address
 * it is `noclaim=1`. */
export const NO_CLAIM_TYPE = "\u0000none";

export const STAGE_KEYS: readonly StageTab[] = ["all", "intake", "in_survey", "signed"];
export const DATE_KEYS: readonly DateFilter[] = ["all_time", "today", "yesterday", "this_week", "this_month"];

/** What the list shows: the stage tab, the two dropdowns ("" = all claim
 * types), the search box as typed, and the page (from 1). */
export type CasesQuery = {
  q: string;
  stage: StageTab;
  date: DateFilter;
  claim: string;
  page: number;
};

export const DEFAULT_CASES_QUERY: CasesQuery = { q: "", stage: "all", date: "all_time", claim: "", page: 1 };

type Params = Record<string, string | string[] | undefined>;

function one(v: string | string[] | undefined): string | undefined {
  return Array.isArray(v) ? v[0] : v;
}

/** The longest search the list takes (a longer one is cut to this). */
export const CASES_Q_MAX = 200;

/** The claim-type dropdown's option values (review M3). The browser's HTML
 * parser turns a NUL in the page into U+FFFD, so the "not recorded" option
 * can't carry NO_CLAIM_TYPE itself: "" is All, "none" is not recorded, and
 * a recorded type is "=" and the type. Anything else reads as All. */
export const CLAIM_OPTION_NONE = "none";
export function claimOptionValue(claim: string): string {
  if (claim === "") return "";
  return claim === NO_CLAIM_TYPE ? CLAIM_OPTION_NONE : `=${claim}`;
}
export function claimFromOption(value: string): string {
  if (value === CLAIM_OPTION_NONE) return NO_CLAIM_TYPE;
  return value.startsWith("=") ? value.slice(1) : "";
}

/** Whether `v` is a Cases list address on this site, as casesHref writes
 * it: "/reports", then nothing or a query of URL-encoded characters. Used
 * for where a Delete on the list returns to (review M1); anything else
 * (another site, "//host", a backslash, another page) is refused. */
const LIST_HREF = /^\/reports(\?[A-Za-z0-9%._~*&=+-]*)?$/;
export function isCasesListHref(v: unknown): v is string {
  return typeof v === "string" && v.length <= 2000 && LIST_HREF.test(v) && !v.includes("//");
}

/** The list's state from the address (?q=&stage=&date=&claim=|noclaim=1&page=).
 * Anything unknown falls back to the default, as a fresh list would. */
export function parseCasesQuery(params: Params): CasesQuery {
  const stage = one(params.stage);
  const date = one(params.date);
  const claim = (one(params.claim) ?? "").trim();
  const page = Number.parseInt(one(params.page) ?? "", 10);
  return {
    q: (one(params.q) ?? "").slice(0, CASES_Q_MAX),
    stage: (STAGE_KEYS as readonly string[]).includes(stage ?? "") ? (stage as StageTab) : "all",
    date: (DATE_KEYS as readonly string[]).includes(date ?? "") ? (date as DateFilter) : "all_time",
    claim: one(params.noclaim) === "1" ? NO_CLAIM_TYPE : claim,
    page: Number.isFinite(page) && page > 1 ? page : 1,
  };
}

/** The address of the list with this scope and state; defaults are left
 * out, so a plain list is still /reports (or /reports?scope=all). */
export function casesHref(scope: string | null, query: Partial<CasesQuery>): string {
  const p = new URLSearchParams();
  if (scope) p.set("scope", scope);
  if (query.q) p.set("q", query.q);
  if (query.stage && query.stage !== "all") p.set("stage", query.stage);
  if (query.date && query.date !== "all_time") p.set("date", query.date);
  if (query.claim === NO_CLAIM_TYPE) p.set("noclaim", "1");
  else if (query.claim) p.set("claim", query.claim);
  if (query.page && query.page > 1) p.set("page", String(query.page));
  const s = p.toString();
  return s ? `/reports?${s}` : "/reports";
}

/** A case's recorded claim type, trimmed; null when none. */
export function claimTypeOf(r: ReportSummary): string | null {
  return (r.claim_type || "").trim() || null;
}

/** Everything the search box finds a case by, in lower case. The insurer
 * and the old REF- code are searchable though no longer shown;
 * public_reference is the "TG-261030-K7M4" a member of the public was
 * given (release P6); the owner's name and username find someone's cases. */
export function caseSearchText(r: ReportSummary): string {
  const requestedBy = (r.requested_by || "").trim();
  const ownerText = r.owner ? `${r.owner.name} ${r.owner.username}` : "unassigned";
  return [
    r.id,
    formatCarlinkRef(r.id, r.plate_number, r.created_at),
    r.plate_number || "",
    inferVehicleName(r),
    r.location || "",
    inferInsurerName(r),
    inferWorkshopName(r.workshop_assigned),
    ownerText,
    r.public_reference || "",
    r.report_id || "",
    requestedBy,
    claimTypeOf(r) || "",
  ]
    .join(" ")
    .toLowerCase();
}

export type CasesPage = {
  /** This page's cases, newest first. */
  rows: ReportSummary[];
  /** The state the page was worked out for: a claim type no case in the
   * list has any more falls back to all (a filter the dropdown can't show
   * would hide rows with no way to see why); a page past the end is the
   * last one. */
  query: CasesQuery;
  /** Cases in the list (this scope), before any tab or filter. */
  total: number;
  /** Cases that match the tab, the filters and the search. */
  matched: number;
  /** 1-based; pageCount is at least 1. */
  page: number;
  pageCount: number;
  pageSize: number;
  /** Index of rows[0] among the matching cases (0-based). */
  offset: number;
  /** The tabs' counts, over the whole list (filters don't change them). */
  stageCounts: Record<StageTab, number>;
  /** Cases awaiting sign-off, over the whole list. */
  pendingCount: number;
  /** Cases nobody owns, over the whole list. */
  unassignedCount: number;
  /** The claim types recorded on cases in the list, sorted; whether some
   * case has none. */
  claimTypes: { values: string[]; unrecorded: boolean };
  /** Changes when the list's cases do (not when the page or a filter
   * does): what the Unassigned and Inbox chips count again on. */
  listKey: string;
};

/** A short hash of every case's id, owner and status, for listKey. */
function listHash(reports: ReportSummary[]): string {
  let h = 0x811c9dc5;
  for (const r of reports) {
    const s = `${r.id}|${r.owner?.id ?? ""}|${r.status}\n`;
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
  }
  return h.toString(36);
}

/** One page of the list: `reports` is every case in the scope, newest
 * first (GET /reports' order, kept). `now` is for the date filter. */
export function pageCases(
  reports: ReportSummary[],
  asked: CasesQuery,
  pageSize: number = CASES_PAGE_SIZE,
  now: number = Date.now()
): CasesPage {
  const stageCounts: Record<StageTab, number> = { all: reports.length, intake: 0, in_survey: 0, signed: 0 };
  const values = new Set<string>();
  let unrecorded = false;
  let pendingCount = 0;
  let unassignedCount = 0;
  const stages = new Map<ReportSummary, Stage>();
  for (const r of reports) {
    const stage = getOperationalStage(r);
    stages.set(r, stage);
    stageCounts[stage] += 1;
    const ct = claimTypeOf(r);
    if (ct) values.add(ct);
    else unrecorded = true;
    if (isAwaitingSignOff(r.status)) pendingCount += 1;
    if (!r.owner) unassignedCount += 1;
  }
  const claimTypes = { values: Array.from(values).sort((a, b) => a.localeCompare(b)), unrecorded };

  const offered = asked.claim === "" || (asked.claim === NO_CLAIM_TYPE ? unrecorded : values.has(asked.claim));
  const claim = offered ? asked.claim : "";
  const q = asked.q.trim().toLowerCase();
  const matching = reports.filter((r) => {
    if (asked.stage !== "all" && stages.get(r) !== asked.stage) return false;
    if (!matchesDateFilter(r.created_at, asked.date, now)) return false;
    const ct = claimTypeOf(r);
    if (claim === NO_CLAIM_TYPE) {
      if (ct !== null) return false;
    } else if (claim !== "" && ct !== claim) {
      return false;
    }
    if (q && !caseSearchText(r).includes(q)) return false;
    return true;
  });

  const size = Math.max(1, Math.floor(pageSize));
  const pageCount = Math.max(1, Math.ceil(matching.length / size));
  const page = Math.min(Math.max(1, Math.floor(asked.page) || 1), pageCount);
  const offset = (page - 1) * size;
  return {
    rows: matching.slice(offset, offset + size),
    query: { ...asked, claim, page },
    total: reports.length,
    matched: matching.length,
    page,
    pageCount,
    pageSize: size,
    offset,
    stageCounts,
    pendingCount,
    unassignedCount,
    claimTypes,
    listKey: `${reports.length}.${listHash(reports)}`,
  };
}
