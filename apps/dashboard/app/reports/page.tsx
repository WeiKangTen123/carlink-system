import { unstable_rethrow } from "next/navigation";
import {
  listReports,
  errorCode,
  isCaseScope,
  messageForCode,
  type CaseScope,
  type ReportSummary,
} from "@/lib/api";
import { pageCases, parseCasesQuery } from "@/lib/casesList";
import { ReportsClient } from "./ReportsClient";

type LoadedList = { reports: ReportSummary[]; scope: CaseScope | null; notice: string | null; failed?: boolean };

/** The cases for ?scope= (null: the API's default -- All for admins, My
 * cases for everyone else). Someone who may only see their own cases and
 * asks for more gets their own, with a note saying so. */
async function loadReports(scope: CaseScope | null): Promise<LoadedList> {
  try {
    return { reports: await listReports(scope ?? undefined), scope, notice: null };
  } catch (err) {
    unstable_rethrow(err);
    if (scope && scope !== "mine" && errorCode(err) === "scope_not_allowed") {
      const own = await loadReports("mine");
      return { ...own, notice: messageForCode("scope_not_allowed") };
    }
    console.warn("Failed to load reports:", err);
    // Said on the page ("Couldn't load your cases"), never "No cases yet".
    return { reports: [], scope, notice: null, failed: true };
  }
}

/** The Cases list. Every case in the scope is searched, filtered and
 * counted here, on the server (lib/casesList.ts), and only the page asked
 * for (?page=, 50 rows) goes to the browser (QA-G12-3: with 300 cases the
 * whole list was 1.6 MB of page and 7 s on a slow phone). The tab, the
 * filters and the search are in the address (?stage=&date=&claim=&q=), so
 * they survive a refresh. The analytics summary this page used to fetch
 * is gone: the list stopped showing it. */
export default async function ReportsPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const params = await searchParams;
  const scope = typeof params.scope === "string" && isCaseScope(params.scope) ? params.scope : null;
  const list = await loadReports(scope);
  const page = pageCases(list.reports, parseCasesQuery(params));
  return <ReportsClient page={page} scope={list.scope} notice={list.notice} loadFailed={Boolean(list.failed)} />;
}
