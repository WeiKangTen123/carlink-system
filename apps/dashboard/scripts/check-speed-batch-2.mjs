#!/usr/bin/env node
/**
 * Speed batch 2 of the QA round (plans/2026-12-20-qa, Q3):
 *
 *   QA-G12-3   the Cases list is searched, filtered, counted and paged on
 *              the server (lib/casesList.ts, run by app/reports/page.tsx):
 *              the browser gets one page of 50 rows, not every case (300
 *              cases were 1.6 MB of page and 7 s on a slow phone). The rules
 *              are the ones the list ran in the browser before, unchanged:
 *              checked here against a copy of that code over made-up cases,
 *              for every tab x date x claim type x search combination;
 *   smaller    the case page, New case and the Cases list leave out of their
 *   first      first scripts what isn't drawn at first: the case page's other
 *   script     four tabs, the Case record drawer, the dialogs, the photo
 *              viewer and the part picker; New case's later steps; the PDF
 *              preview. Each loads when first opened, or once the page has
 *              settled; a tab or step whose code is here opens at once, with
 *              no "Loading…" (components/lazyPart.ts, run here in React).
 *              After a `next build` the built entry scripts are checked too;
 *   QA-G12-7   a key typed on the Cover page no longer re-renders Damage
 *              detection (memo, stable props). The render count itself is
 *              measured in the browser smoke (QA-G12-7 there).
 *
 *   node apps/dashboard/scripts/check-speed-batch-2.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files. Made-up
 * data only (TST plates, Leakville).
 */
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const root = new URL("../", import.meta.url);
const read = (rel) => readFileSync(new URL(rel, root), "utf8").replace(/\r\n/g, "\n");
const exists = (rel) => existsSync(new URL(rel, root));

let failed = 0;
const check = (ok, what, detail = "") => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}${!ok && detail ? `\n       ${detail}` : ""}`);
  if (!ok) failed += 1;
};

const L = await import("../lib/casesList.ts");
const F = await import("../lib/caseFields.ts");

// ---------------------------------------------------------------- made-up cases

const NOW = Date.parse("2026-12-20T04:00:00Z");
const STATUSES = ["intake", "draft", "confirmed", "pending", "Under Review", "Signed Off", "certified", "odd status"];
const CLAIMS = ["Own damage", " Own damage ", "Third party", "", null, "Windscreen"];
const PEOPLE = [
  { id: "u-tan", name: "Tan Test", username: "ttest", active: true },
  { id: "u-lim", name: "Lim Test", username: "ltest", active: false },
  { id: "u-ali", name: "Ali Test", username: "atest", active: true },
];
function makeCases(n) {
  return Array.from({ length: n }, (_, i) => ({
    id: `c${i.toString(16).padStart(11, "0")}`,
    type: "Vehicle Collision or Damage",
    status: STATUSES[i % STATUSES.length],
    channel: i % 10 === 3 ? "telegram_public" : "web",
    created_at: new Date(NOW - i * 7 * 3600 * 1000).toISOString(),
    location: `${i} Test Street, Leakville`,
    category: ["Vehicle Collision or Damage"],
    thumbnail_url: null,
    plate_number: i % 9 === 0 ? null : `TST ${1000 + i}`,
    vehicle_name: i % 7 === 0 ? null : `Testmake Model${i % 5}`,
    severity_level: null,
    damage_count: i % 5,
    insurer_name: i % 4 ? `Leakville Insurer ${i % 3}` : null,
    workshop_assigned: i % 6 ? `M/S Test Auto ${i % 4}` : "",
    claim_type: CLAIMS[i % CLAIMS.length],
    owner: i % 5 === 0 ? null : PEOPLE[i % 3],
    public_reference: i % 10 === 3 ? `TG-261201-K${i}` : null,
    report_id: i % 3 ? `CL ${10000 + i}` : null,
    requested_by: i % 4 === 1 ? ` Leakville Branch ${i % 2} ` : null,
  }));
}
const cases = makeCases(130);

// ---------------------------------------------------------------- the old rules

// What app/reports/ReportsClient.tsx did in the browser before this change
// (master 3f12754), copied as it was: the reference the server's rules must
// agree with.
function oldList(reports, { searchTerm, selectedStage, dateFilter, claimTypeFilter }, now) {
  const info = new Map();
  for (const r of reports) {
    const vehicle = F.inferVehicleName(r);
    const workshop = F.inferWorkshopName(r.workshop_assigned);
    const claimType = (r.claim_type || "").trim() || null;
    const requestedBy = (r.requested_by || "").trim() || null;
    const ownerText = r.owner ? `${r.owner.name} ${r.owner.username}` : "unassigned";
    info.set(r, {
      stage: F.getOperationalStage(r),
      claimType,
      searchText: [r.id, F.formatCarlinkRef(r.id, r.plate_number, r.created_at), r.plate_number || "", vehicle, r.location || "",
        F.inferInsurerName(r), workshop, ownerText, r.public_reference || "", r.report_id || "", requestedBy || "", claimType || ""]
        .join(" ").toLowerCase(),
    });
  }
  const values = new Set();
  let unrecorded = false;
  for (const r of reports) {
    const ct = info.get(r).claimType;
    if (ct) values.add(ct);
    else unrecorded = true;
  }
  // The effect that put a claim type no longer offered back to All.
  let claim = claimTypeFilter;
  if (claim !== "all") {
    const offered = claim === L.NO_CLAIM_TYPE ? unrecorded : values.has(claim);
    if (!offered) claim = "all";
  }
  const counts = { all: reports.length, intake: 0, in_survey: 0, signed: 0 };
  for (const r of reports) counts[info.get(r).stage] += 1;
  const q = searchTerm.trim().toLowerCase();
  const rows = reports.filter((r) => {
    const { stage, claimType, searchText } = info.get(r);
    if (selectedStage !== "all" && stage !== selectedStage) return false;
    if (!F.matchesDateFilter(r.created_at, dateFilter, now)) return false;
    if (claim === L.NO_CLAIM_TYPE) {
      if (claimType !== null) return false;
    } else if (claim !== "all" && claimType !== claim) {
      return false;
    }
    if (q && !searchText.includes(q)) return false;
    return true;
  });
  return {
    rows,
    counts,
    pending: reports.filter((r) => F.isAwaitingSignOff(r.status)).length,
    claimTypes: { values: Array.from(values).sort((a, b) => a.localeCompare(b)), unrecorded },
  };
}

// ---------------------------------------------------------------- QA-G12-3: the same rules, on the server

console.log("QA-G12-3: the Cases list's search, filters and counts, worked out on the server");
const SEARCHES = ["", "tst 1120", "TST", "  leakville ", "ali", "ltest", "tg-261201", "cl 100", "own damage", "insurer not recorded",
  "workshop not recorded", "vehicle not recorded", "ref-2026-c0000", "unassigned", "branch 1", "zzz-no-such", "c0000000007"];
const STAGES = ["all", "intake", "in_survey", "signed"];
const DATES = ["all_time", "today", "yesterday", "this_week", "this_month"];
const CLAIM_PICKS = [["", "all"], [L.NO_CLAIM_TYPE, L.NO_CLAIM_TYPE], ["Own damage", "Own damage"], ["Third party", "Third party"],
  ["Gone type", "Gone type"]];
let combos = 0;
const differ = [];
for (const q of SEARCHES)
  for (const stage of STAGES)
    for (const date of DATES)
      for (const [claim, oldClaim] of CLAIM_PICKS) {
        combos += 1;
        const got = L.pageCases(cases, { q, stage, date, claim, page: 1 }, 1000, NOW);
        const want = oldList(cases, { searchTerm: q, selectedStage: stage, dateFilter: date, claimTypeFilter: oldClaim }, NOW);
        const same = JSON.stringify(got.rows.map((r) => r.id)) === JSON.stringify(want.rows.map((r) => r.id))
          && got.matched === want.rows.length
          && JSON.stringify(got.stageCounts) === JSON.stringify(want.counts)
          && got.pendingCount === want.pending
          && JSON.stringify(got.claimTypes) === JSON.stringify(want.claimTypes);
        if (!same && differ.length < 5) differ.push(JSON.stringify({ q, stage, date, claim, got: got.matched, want: want.rows.length }));
      }
check(differ.length === 0, `the same rows, in the same order, with the same tab counts, awaiting count and claim types as the old browser code (${combos} combinations, 130 cases)`,
  differ.join("\n       "));
const someHits = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, q: "leakville insurer 2" }, 1000, NOW).matched;
check(someHits > 0 && someHits < cases.length, `the comparison isn't vacuous: a search matches some cases, not all (${someHits})`);

// Paging.
const all = L.pageCases(cases, L.DEFAULT_CASES_QUERY, undefined, NOW);
check(L.CASES_PAGE_SIZE === 50 && all.pageSize === 50 && all.rows.length === 50 && all.pageCount === 3 && all.total === 130 && all.matched === 130,
  "50 rows a page: 130 cases are 3 pages, the first has 50");
check(JSON.stringify(all.rows.map((r) => r.id)) === JSON.stringify(cases.slice(0, 50).map((r) => r.id)),
  "page 1 keeps GET /reports' order (newest first)");
const p3 = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, page: 3 }, undefined, NOW);
check(p3.page === 3 && p3.offset === 100 && p3.rows.length === 30 && p3.rows[0].id === cases[100].id, "page 3: cases 101-130");
const past = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, page: 99 }, undefined, NOW);
check(past.page === 3 && past.query.page === 3 && past.rows.length === 30, "a page past the end is the last page");
const none = L.pageCases([], L.DEFAULT_CASES_QUERY, undefined, NOW);
check(none.page === 1 && none.pageCount === 1 && none.rows.length === 0 && none.total === 0, "no cases: page 1 of 1, empty");

// Search and filters cover every case, not just the page shown.
check(cases.indexOf(cases[120]) >= 100 && cases[120].plate_number === "TST 1120", "made-up case 121 (TST 1120) is on page 3 of the plain list");
const found = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, q: "tst 1120" }, undefined, NOW);
check(found.matched === 1 && found.rows[0]?.id === cases[120].id && found.page === 1, "a search finds it from page 1 (every case is searched)");
const tg = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, q: "TG-261201-K123" }, undefined, NOW);
check(tg.matched === 1 && tg.rows[0].id === cases[123].id, "...a public reference on page 3 too");
const signedLate = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, stage: "signed", page: 2 }, undefined, NOW);
const wantSigned = cases.filter((r) => F.getOperationalStage(r) === "signed");
check(signedLate.matched === wantSigned.length && signedLate.pageCount === Math.ceil(wantSigned.length / 50)
  && signedLate.rows.every((r) => F.getOperationalStage(r) === "signed"), `a tab pages over all its cases (${wantSigned.length} signed)`);

// Counts and the claim-type list are the whole list's, whatever is filtered.
const filtered = L.pageCases(cases, { q: "zzz-no-such", stage: "signed", date: "today", claim: "Windscreen", page: 2 }, undefined, NOW);
check(filtered.matched === 0 && filtered.rows.length === 0 && JSON.stringify(filtered.stageCounts) === JSON.stringify(all.stageCounts)
  && filtered.total === 130 && filtered.pendingCount === all.pendingCount && filtered.unassignedCount === all.unassignedCount
  && JSON.stringify(filtered.claimTypes) === JSON.stringify(all.claimTypes),
  "filters and search never change the tab counts, the totals or the claim-type list");
check(all.unassignedCount === cases.filter((r) => !r.owner).length && all.unassignedCount > 0, `unassigned counted over the whole list (${all.unassignedCount})`);
const gone = L.pageCases(cases, { ...L.DEFAULT_CASES_QUERY, claim: "Gone type" }, undefined, NOW);
const noneLeft = L.pageCases(cases.filter((r) => (r.claim_type || "").trim()), { ...L.DEFAULT_CASES_QUERY, claim: L.NO_CLAIM_TYPE }, undefined, NOW);
check(gone.query.claim === "" && gone.matched === 130 && noneLeft.query.claim === "",
  "a claim type no case has (or 'not recorded' when every case has one) falls back to All");
check(all.listKey === filtered.listKey && all.listKey === p3.listKey, "listKey doesn't change with the page or a filter (the chips aren't asked again)");
const moved = cases.map((r, i) => (i === 7 ? { ...r, owner: null } : r));
check(L.pageCases(moved, L.DEFAULT_CASES_QUERY, undefined, NOW).listKey !== all.listKey
  && L.pageCases(cases.slice(1), L.DEFAULT_CASES_QUERY, undefined, NOW).listKey !== all.listKey,
  "...and does when a case changes hands or goes");

// The address.
const P = (href) => Object.fromEntries([...new URL(href, "https://carlink.test").searchParams.entries()]);
check(L.casesHref(null, L.DEFAULT_CASES_QUERY) === "/reports" && L.casesHref("all", L.DEFAULT_CASES_QUERY) === "/reports?scope=all",
  "a plain list is still /reports (or /reports?scope=all)");
const trips = [
  { q: "TST 1120 & co %+", stage: "in_survey", date: "this_week", claim: "Own damage", page: 2 },
  { q: "", stage: "intake", date: "all_time", claim: L.NO_CLAIM_TYPE, page: 1 },
  { q: "  spaced ", stage: "all", date: "yesterday", claim: "A&B = C?", page: 7 },
];
check(trips.every((t) => JSON.stringify(L.parseCasesQuery(P(L.casesHref("mine", t)))) === JSON.stringify(t)),
  "every list state survives a trip through the address (scope, q, stage, date, claim / noclaim=1, page)");
check(L.casesHref(null, trips[1]).includes("noclaim=1") && !L.casesHref(null, trips[1]).includes("%00"), "'claim type not recorded' is noclaim=1 in the address");
const odd = L.parseCasesQuery({ stage: "nope", date: "1999", page: "-4", q: ["first", "second"], claim: "  Third party " });
check(JSON.stringify(odd) === JSON.stringify({ q: "first", stage: "all", date: "all_time", claim: "Third party", page: 1 }),
  "an unknown tab, date or page falls back to the default; a repeated one takes the first");
check(L.parseCasesQuery({ q: "x".repeat(500) }).q.length === 200 && L.parseCasesQuery({ page: "abc" }).page === 1, "search capped at 200 characters; page 'abc' is 1");

// Review M3: the dropdown's option values are printable (a NUL in the
// page's HTML reaches the browser as U+FFFD), and map to the list's claim.
const claims = ["", L.NO_CLAIM_TYPE, "Own damage", "none", "=x", "Third party", "A&B = C?"];
check(claims.every((c) => L.claimFromOption(L.claimOptionValue(c)) === c)
  && claims.every((c) => !/[\u0000-\u001f\ufffd]/.test(L.claimOptionValue(c)))
  && L.claimOptionValue(L.NO_CLAIM_TYPE) === L.CLAIM_OPTION_NONE && L.claimOptionValue("none") !== L.CLAIM_OPTION_NONE,
  "claim-type options: printable values that map back exactly (a recorded type called 'none' isn't 'not recorded')");
check(L.claimFromOption("\ufffdnone") === "" && L.claimFromOption("\u0000none") === "",
  "...and the old NUL value, as a browser reads it (U+FFFD), is All, never a filter nobody can see");

// Review M1: Delete on the list returns to the list as it was, never off it.
const goodBack = [L.casesHref(null, L.DEFAULT_CASES_QUERY), ...trips.map((t) => L.casesHref("mine", t)), L.casesHref("all", { q: "tst 1120", stage: "intake", page: 3 })];
const badBack = ["//evil.example/reports", "https://evil.example/reports", "/reports//evil.example", "/\\evil.example", "/reports\\..\\x",
  "/reportsx", "/reports/abc123", "/reports?q=a#frag", "/reports?q=a b", " /reports", "javascript:alert(1)", "/settings", "/reports?next=//evil.example",
  "", null, undefined, 42, { toString: () => "/reports" }, "/reports?" + "a".repeat(2001)];
check(goodBack.every((h) => L.isCasesListHref(h)) && badBack.every((h) => !L.isCasesListHref(h)),
  `a Delete returns only to a Cases list address on this site (${goodBack.length} list addresses taken, ${badBack.length} others refused: other sites, //, backslashes, other pages)`,
  `taken: ${goodBack.filter((h) => !L.isCasesListHref(h))}; let through: ${badBack.filter((h) => L.isCasesListHref(h)).map(String)}`);
const actions = read("app/reports/actions.ts");
check(/const back = formData\.get\("back"\);\s*redirect\(isCasesListHref\(back\) \? back : "\/reports"\);/.test(actions)
  && /\{back && <input type="hidden" name="back" value=\{back\} \/>\}/.test(read("components/DeleteButton.tsx")),
  "...deleteReportAction redirects there (else to /reports); DeleteButton sends it");

// The page and the client.
const clientSrc = read("app/reports/ReportsClient.tsx");
check(/<DeleteButton id=\{r\.id\} status=\{r\.status\} ownerId=\{r\.owner\?\.id \?\? null\} back=\{casesHref\(scope, page\.query\)\} \/>/.test(clientSrc),
  "the list's Delete sends the list's own address (tab, filters, search, page) to come back to");
check(/value=\{claimOptionValue\(shown\.claim\)\}/.test(clientSrc) && /go\(\{ claim: claimFromOption\(e\.target\.value\) \}\)/.test(clientSrc)
  && /<option key=\{ct\} value=\{claimOptionValue\(ct\)\}>/.test(clientSrc) && /<option value=\{CLAIM_OPTION_NONE\}>Claim type not recorded<\/option>/.test(clientSrc)
  && !/NO_CLAIM_TYPE/.test(clientSrc), "the claim-type dropdown uses the printable option values both ways");
check(/maxLength=\{CASES_Q_MAX\}/.test(clientSrc), "the search box takes no more than the list searches (200 characters)");
check(/router\.refresh\(\);\s*setRefreshes\(\(n\) => n \+ 1\);/.test(clientSrc) && /\[admin, activeScope, page\.listKey, refreshes\]/.test(clientSrc),
  "Fill derived asks the Unassigned and Inbox chips again, as a new list always did");
const page = read("app/reports/page.tsx");
check(/const page = pageCases\(list\.reports, parseCasesQuery\(params\)\);/.test(page) && /<ReportsClient page=\{page\} scope=\{list\.scope\}/.test(page)
  && !/initialReports/.test(page), "app/reports/page.tsx pages the list on the server and sends the client one page");
check(!/getAnalyticsSummary/.test(page), "...and no longer fetches the analytics summary the list stopped showing");
const client = read("app/reports/ReportsClient.tsx");
check(!/matchesDateFilter|inferInsurerName|formatCarlinkRef|searchText|\.filter\(\(r\)/.test(client) && /\{rows\.map\(\(r\) => \{/.test(client),
  "ReportsClient filters nothing itself: it draws the server's page (the rules live in lib/casesList.ts only)");
check(/const SEARCH_DELAY_MS = 300;/.test(client) && /window\.setTimeout\(searchNow, SEARCH_DELAY_MS\)/.test(client),
  "the search box asks the server 300 ms after the last key");
check(/useOptimistic\(page\.query/.test(client) && /startTransition\(\(\) => \{\s*showQuery\(next\);/.test(client),
  "a tab or dropdown shows the choice at once and the rows follow (optimistic, in a transition)");
check(/\{page\.pageCount > 1 && \(\s*<nav className="cases-pager"/.test(client) && /go\(\{ page: page\.page \+ 1 \}, "push"\)/.test(client),
  "Previous / Next only when the cases don't fit on one page; a page is its own history entry");
check(/href=\{casesHref\(t\.scope, \{ \.\.\.shown, q: typed, page: 1 \}\)\}/.test(client),
  "My cases / All / Unassigned keep the search and filters, as before");
check(/refreshKey: `\$\{page\.listKey\}\.\$\{refreshes\}`/.test(client) && /\[admin, activeScope, page\.listKey, refreshes\]/.test(client),
  "the Inbox and Unassigned chips are asked again when the list's cases change, not per page or filter");

// ---------------------------------------------------------------- smaller first script

console.log("\nSmaller first script: what isn't drawn at first loads later");
const studio = read("components/StudioApp.tsx");
const wizard = read("components/intake/IntakeWizard.tsx");
const detection = read("components/DamageDetectionTab.tsx");
const partsTable = read("components/DetectedPartsTable.tsx");
const esc = (t) => t.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
// A lazy part: next/dynamic inside lazyPart, with the same module to fetch
// (the prefetch, and Try again after a failure); `floating` for a dialog.
const lazyDyn = (code, mod, name, opts, floating = false) =>
  new RegExp(`const ${name} = lazyPart\\(\\s*dynamic\\(\\(\\) => import\\("${esc(mod)}"\\)\\.then\\(\\(m\\) => m\\.${name}\\)${opts}[^\\n]*\\n\\s*\\(\\) => import\\("${esc(mod)}"\\)\\.then\\(\\(m\\) => m\\.${name}\\),${floating ? "\\s*\\{ floating: true \\}," : ""}\\s*\\);`).test(code);
const floatingLoading = ", \\{ ssr: false, loading: \\(\\) => <PartLoading floating /> \\}\\)";
const staticImport = (code, mod) => new RegExp(`^import \\{(?!\\s*type )[^}]*\\} from "${mod.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")}";`, "m").test(code);
const caseTabs = [["@/components/CoverTab", "CoverTab"], ["@/components/AnnexATab", "AnnexATab"], ["@/components/AnnexBTab", "AnnexBTab"],
  ["@/components/AnnexCTab", "AnnexCTab"]];
const caseDialogs = [["@/components/CaseRecordDrawer", "CaseRecordDrawer"], ["@/components/AssignOwnerDialog", "AssignOwnerDialog"],
  ["@/components/PdfPreviewModal", "PdfPreviewModal"]];
check(caseTabs.every(([m, n]) => lazyDyn(studio, m, n, ", \\{ loading: \\(\\) => <PartLoading /> \\}\\)") && !staticImport(studio, m))
  && caseDialogs.every(([m, n]) => lazyDyn(studio, m, n, floatingLoading, true) && !staticImport(studio, m)),
  "case page: the four other tabs, the drawer and the two dialogs are lazy parts in StudioApp (none imported statically); each says Loading… while its code comes");
check(/import \{ ReopenCaseButton \} from "@\/components\/ReopenCaseButton";/.test(studio) && exists("components/ReopenCaseButton.tsx")
  && /export \{ ReopenCaseButton \};/.test(read("components/AnnexCTab.tsx")),
  "the header's Reopen button has its own file (Annex C's code isn't needed to start a signed-off case)");
check(/useEffect\(\(\) => afterPageSettles\(prefetchCaseParts\), \[\]\);/.test(studio)
  && ["CoverTab", "AnnexATab", "AnnexBTab", "AnnexCTab", "CaseRecordDrawer", "PdfPreviewModal"].every((t) => studio.includes(`void ${t}.prefetch();`)),
  "...and their code is fetched once the page has settled (a tab opened later is ready)");
check(/\{recordOpen && \(\s*<CaseRecordDrawer/.test(studio) && /\{previewMounted && \(\s*<PdfPreviewModal/.test(studio),
  "the drawer is mounted while open (it draws nothing closed); the preview from its first opening on");
check(lazyDyn(detection, "./EvidenceViewer", "EvidenceViewer", floatingLoading, true) && !staticImport(detection, "./EvidenceViewer")
  && /\{viewer !== null && \(\s*<EvidenceViewer/.test(detection)
  && /useEffect\(\(\) => afterPageSettles\(\(\) => void EvidenceViewer\.prefetch\(\)\), \[\]\);/.test(detection),
  "the photo viewer loads on its first opening (it draws nothing closed), or once settled");
check(lazyDyn(partsTable, "./PartPicker", "PartPicker", floatingLoading, true) && !staticImport(partsTable, "./PartPicker")
  && /return readOnly \? undefined : afterPageSettles\(\(\) => void PartPicker\.prefetch\(\)\);/.test(partsTable), "the part picker loads on 'Add part' (or once settled)");
const lazySteps = [["./SortStep", "SortStep"], ["./ReviewStep", "ReviewStep"], ["./PartiesStep", "PartiesStep"]];
const lazyCards = [["./ReviewCheckDialogs", "FilingCheckDialog"], ["@/components/inbox/PublicSenderCard", "PublicSenderCard"]];
check(lazySteps.every(([m, n]) => lazyDyn(wizard, m, n, ", \\{ ssr: false, loading: \\(\\) => <PartLoading /> \\}\\)") && !staticImport(wizard, m))
  && lazyDyn(wizard, "./ReviewCheckDialogs", "FilingCheckDialog", floatingLoading, true)
  && lazyDyn(wizard, "@/components/inbox/PublicSenderCard", "PublicSenderCard", ", \\{ ssr: false \\}\\)")
  && lazyCards.every(([m]) => !staticImport(wizard, m))
  && /import type \{ RevealRequest \} from "\.\/ReviewStep";/.test(wizard),
  "New case: steps 2-4, the filing check and a public sender's card are dynamic imports (step 1 is all the page draws)");
check(/useEffect\(\(\) => afterPageSettles\(prefetchLaterSteps\), \[\]\);/.test(wizard)
  && ["SortStep", "ReviewStep", "PartiesStep", "FilingCheckDialog"].every((t) => wizard.includes(`void ${t}.prefetch();`)), "...fetched once the page has settled");

// lazyPart, run in React: next/dynamic alone shows its "Loading…" on every
// first mount, even with the code fetched long before (the smoke found the
// placeholder where Annex A's lines and the review step should be).
{
  const { createElement } = await import("react");
  const { renderToString } = await import("react-dom/server");
  const { lazyPart } = await import("../components/lazyPart.ts");
  const Lazy = (p) => createElement("i", null, `Loading ${p.n}`);
  const Real = (p) => createElement("b", null, `Annex A ${p.n}`);
  let loads = 0;
  const Part = lazyPart(Lazy, async () => (loads += 1, Real));
  const before = renderToString(createElement(Part, { n: 1 }));
  await Part.prefetch();
  const after = renderToString(createElement(Part, { n: 2 }));
  const Broken = lazyPart(Lazy, () => Promise.reject(new Error("offline")));
  await Broken.prefetch();
  const broken = renderToString(createElement(Broken, { n: 3 }));
  check(before === "<i>Loading 1</i>" && after === "<b>Annex A 2</b>" && loads === 1 && broken === "<i>Loading 3</i>",
    "lazyPart: the next/dynamic part until the code is fetched, then the component itself at once (props passed); a failed fetch leaves next/dynamic to it",
    `before ${before}, after ${after}, loads ${loads}, failed fetch ${broken}`);
  const src = read("components/lazyPart.ts");
  check(/const \[Shown, setShown\] = useState<ComponentType<P>>\(\(\) => ready \?\? Lazy\);/.test(src),
    "...chosen once per mount (a mounted tab is never swapped and remounted, losing what it holds)");
  // Review M2: a part whose code can't be fetched stays in its place (the
  // browser smoke blocks Annex A's code for real: SPEED2-LAZY).
  check(/return createElement\(PartBoundary, \{ floating, onRetry, onClose \}, createElement\(Shown, props\)\);/.test(src)
    && /static getDerivedStateFromError\(error: unknown\): Partial<BoundaryState> \{\s*return \{ failed: true, fetchFailed: isFetchFailure\(error\), dismissed: false \};/.test(src)
    && /setShown\(\(\) => C\);/.test(src),
    "lazyPart: every part sits in its own error boundary (Couldn't load + Try again, which fetches again and then draws the part)");
  // Re-check R2: only a failed download is called a connection problem; a
  // bug while drawing says to save and reload.
  const { isFetchFailure } = await import("../components/lazyPart.ts");
  const chunkErr = Object.assign(new Error("Loading chunk 123 failed."), { name: "ChunkLoadError" });
  const fetchy = [chunkErr, new Error("Failed to load chunk /_next/static/chunks/abc.js from module 42"),
    new TypeError("Failed to fetch dynamically imported module: https://x.test/a.js"),
    new TypeError("error loading dynamically imported module"), new TypeError("Importing a module script failed.")];
  const bugs = [new TypeError("Cannot read properties of undefined (reading 'items')"), new Error("boom"), null, undefined, "x"];
  check(fetchy.every((e) => isFetchFailure(e)) && bugs.every((e) => !isFetchFailure(e)),
    "lazyPart: a failed download (webpack, Turbopack, Chrome/Firefox/Safari words) is told apart from a bug while drawing",
    `fetch ${fetchy.map((e) => isFetchFailure(e))}, bugs ${bugs.map((e) => isFetchFailure(e))}`);
  check(src.includes("check the connection") && src.includes("Save your other changes, then reload the page.")
    && /fetchFailed\s*\?\s*"Couldn't load this part of the page \(check the connection\)/.test(src),
    "...the note says 'check the connection' only for a failed download, else 'save your other changes, then reload'");
  // Re-check R1: a floating note (drawer, dialog, viewer, preview) can be
  // closed with the part's own onClose; a tab's or step's note has no Close.
  check(/const onClose = floating && typeof own === "function"/.test(src)
    && /floating && onClose\s*\?\s*createElement\("button"[^)]*onClick: this\.close[^)]*\}, "Close"\)/.test(src)
    && /close = \(\) => \{\s*this\.setState\(\{ dismissed: true \}\);\s*this\.props\.onClose\?\.\(\);/.test(src),
    "lazyPart: a floating 'Couldn't load' note has Close, which closes the drawer or dialog as its own onClose would");
}
check(lazyDyn(client, "@/components/PdfPreviewModal", "PdfPreviewModal", floatingLoading, true) && !staticImport(client, "@/components/PdfPreviewModal"),
  "Cases list: the PDF preview loads on its first opening");

// The built entry scripts (after `next build`, as CI runs it): the page's
// own first scripts don't carry the code that now loads later, and that
// code is still built (so the marker strings are real).
if (exists(".next/BUILD_ID")) {
  const MARK = {
    SortStep: "Not picked as a key photo",
    ReviewStep: "Left out of Annex A until a part is chosen",
    PartiesStep: "Parties and police",
    CoverTab: "Accident Vehicle Inspection / Assessment Report",
    AnnexATab: "Annex A : Assessment / Adjustment on Spare Parts",
    AnnexBTab: "Annex B : Adjustment on Labour and Spray Painting",
    AnnexCTab: "Annex C : Recommendation",
    CaseRecordDrawer: "Description (AI draft, as recorded)",
    PartPicker: "Or is it one of these parts?",
    EvidenceViewer: "No part is marked on this photo.",
    PdfPreviewModal: "PDF Preview",
  };
  const entry = (route) => {
    const code = read(`.next/server/app/${route}/page_client-reference-manifest.js`);
    const ctx = {};
    ctx.globalThis = ctx;
    vm.runInNewContext(code, ctx);
    const m = Object.values(ctx.__RSC_MANIFEST)[0];
    const files = new Set([...(m.entryJSFiles["[project]/app/layout"] || []), ...(m.entryJSFiles[`[project]/app/${route}/page`] || [])]);
    return [...files].map((f) => read(`.next/${f}`)).join("\n");
  };
  const allChunks = readdirSync(new URL(".next/static/chunks/", root)).filter((f) => f.endsWith(".js"))
    .map((f) => read(`.next/static/chunks/${f}`)).join("\n");
  check(Object.values(MARK).every((s) => allChunks.includes(s)), "the build still has every piece that now loads later (its marker text is in a chunk)",
    Object.entries(MARK).filter(([, s]) => !allChunks.includes(s)).map(([k]) => k).join(", "));
  const newCase = entry("reports/new");
  const inNew = ["SortStep", "ReviewStep", "PartiesStep", "PartPicker", "EvidenceViewer"].filter((k) => newCase.includes(MARK[k]));
  check(newCase.length > 0 && inNew.length === 0, "New case's first scripts carry none of steps 2-4, the part picker or the photo viewer", inNew.join(", "));
  const casePage = entry("reports/[id]");
  const inCase = ["CoverTab", "AnnexATab", "AnnexBTab", "AnnexCTab", "CaseRecordDrawer", "PartPicker", "EvidenceViewer", "PdfPreviewModal"]
    .filter((k) => casePage.includes(MARK[k]));
  check(casePage.length > 0 && inCase.length === 0, "the case page's first scripts carry none of the other tabs, the drawer, the picker, the viewer or the preview",
    inCase.join(", "));
  check(casePage.includes("Remarks for part "), "...but do carry the parts table the page opens on (Damage detection)");
  const list = entry("reports");
  check(list.length > 0 && !list.includes(MARK.PdfPreviewModal), "the Cases list's first scripts don't carry the PDF preview");
} else {
  console.log("(no .next build: the built entry scripts aren't checked; CI builds first)");
}

// ---------------------------------------------------------------- QA-G12-7: typing on the Cover page

console.log("\nQA-G12-7: a key typed on the Cover page doesn't re-render Damage detection");
check(/const DetectionPanel = memo\(DamageDetectionTab\);/.test(studio) && /<DetectionPanel\s+report=\{report\}/.test(studio) && !/<DamageDetectionTab/.test(studio),
  "StudioApp draws Damage detection through memo(DamageDetectionTab)");
const panel = studio.slice(studio.indexOf("<DetectionPanel"), studio.indexOf("/>", studio.indexOf("<DetectionPanel")));
check(/onGoToAnnexA=\{goToAnnexA\}/.test(panel) && /const showTab = useCallback\(\(tab: CaseTab\) => \{/.test(studio)
  && /const goToAnnexA = useCallback\(\(\) => showTab\("annexA"\), \[showTab\]\);/.test(studio),
  "...with stable callbacks (showTab and goToAnnexA memoised)");
check(!/=\{\(\) =>|=\{\[|=\{\{/.test(panel), "...and no prop made afresh on each render (no inline function, array or object)", panel);
check(/const photos = report\.photo_urls \|\| NO_PHOTOS;/.test(studio), "...even with no photos (one shared empty list)");
const caseState = read("lib/caseState.ts");
check(/const setCover = useCallback\(\(patch: Partial<CoverForm>\) => \{\s*edits\.current \+= 1;\s*setS\(\(prev\) => \(\{ \.\.\.prev, cover: \{ \.\.\.prev\.cover, \.\.\.patch \} \}\)\);/.test(caseState),
  "typing still goes straight into the case store (Save, Save all, the unsaved-changes guard and sign-off see every key, as before)");
check(/const applyDamageItems = useCallback\(/.test(caseState), "the store's applyDamageItems (a Damage detection prop) is memoised");

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall checks passed");
