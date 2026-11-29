#!/usr/bin/env node
/**
 * Checks the everyday-friction fixes (owner, 26 Nov 2026; plans
 * 2026-11-26-system-check/product-ux.md H1-H7, M1, M3, M4, M6):
 *
 *   B1 unsaved case edits: in-app links ask first (lib/leaveGuard.ts), the
 *      wizard and the case page share the guard, ?tab= links don't ask;
 *   B2 the sticky Save all bar (components/SaveAllBar.tsx), Ctrl+S, each
 *      tab's own Save registered with the store, "Save all and sign off";
 *   B3 the PDF preview shows "Preparing PDF…" (the API no longer makes the
 *      PDF when a case opens, and versions / no-stores it: test_friction_api.py);
 *   B4 a failed list says so with Try again; the sidebar light is real;
 *   B5 plain error pages; the company AI key asks before it is removed and
 *      a failed load isn't "Not set up";
 *   B6 fetched downloads with "Preparing…"; the duplicate-plate warning;
 *      the signature pad takes touch and pen; "Confirm all prices (N)"
 *      lists the lines first.
 *
 *   node apps/dashboard/scripts/check-friction.mjs
 *
 * Unit checks on the helpers (synthetic data only), then static checks on
 * the source. Prints one line per check and exits 1 if any fails. Needs Node
 * with built-in type stripping (22.18+ / 24) to import the .ts files.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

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

const G = await import("../lib/leaveGuard.ts");
const P = await import("../lib/samePlate.ts");
const D = await import("../lib/download.ts");
const S = await import("../lib/saveAll.ts");
const CD = await import("../lib/caseDrafts.ts");

const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "");

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${String(err.message).split("\n").join("\n     ")}`);
  }
}
async function checkAsync(name, fn) {
  try {
    await fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${String(err.message).split("\n").join("\n     ")}`);
  }
}

// ---- B1: the leave guard ---------------------------------------------------------------

/** A click on a link, as the capture-phase listener sees it. */
function click(href, { attrs = {}, target = "", ...mods } = {}) {
  const link = {
    href: new URL(href, globalThis.window.location.href).href,
    target,
    getAttribute: (k) => (k === "href" ? href : (attrs[k] ?? null)),
    hasAttribute: (k) => k in attrs,
  };
  return { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, ...mods, target: { closest: (sel) => (sel === "a[href]" ? link : null) } };
}
function at(url) {
  const u = new URL(url);
  globalThis.window = { location: { href: u.href, origin: u.origin, pathname: u.pathname } };
}

check("leavingLink: a plain click on an in-app link leaves (sidebar, breadcrumb, Back to cases)", () => {
  at("https://carlink.test/reports/abc123?tab=annexA");
  for (const href of ["/reports", "/", "/settings", "https://carlink.test/inbox"]) {
    assert.ok(G.leavingLink(click(href)), href);
  }
});

check("leavingLink: new tab / window, downloads, #hash, other sites and non-links don't ask", () => {
  at("https://carlink.test/reports/abc123");
  assert.equal(G.leavingLink(click("/reports", { ctrlKey: true })), null, "ctrl-click");
  assert.equal(G.leavingLink(click("/reports", { metaKey: true })), null, "cmd-click");
  assert.equal(G.leavingLink(click("/reports", { shiftKey: true })), null, "shift-click");
  assert.equal(G.leavingLink(click("/reports", { button: 1 })), null, "middle click");
  assert.equal(G.leavingLink(click("/reports", { target: "_blank" })), null, "target=_blank");
  assert.equal(G.leavingLink(click("blob:https://carlink.test/x", { attrs: { download: "a.pdf" } })), null, "download");
  assert.equal(G.leavingLink(click("#top")), null, "#hash");
  assert.equal(G.leavingLink(click("https://aistudio.google.com/apikey")), null, "another site");
  assert.equal(G.leavingLink({ button: 0, target: { closest: () => null } }), null, "not a link");
});

check("samePath: the case's own ?tab= links stay on the page; another case or the list doesn't", () => {
  at("https://carlink.test/reports/abc123");
  assert.equal(G.leavingLink(click("/reports/abc123?tab=annexA"), G.samePath), null);
  assert.equal(G.leavingLink(click("/reports/abc123?tab=cover"), G.samePath), null);
  assert.ok(G.leavingLink(click("/reports/zzz999"), G.samePath));
  assert.ok(G.leavingLink(click("/reports"), G.samePath));
  delete globalThis.window;
});

check("the guard: beforeunload plus a capture-phase click listener, confirm() names what is lost", () => {
  const g = code("../lib/leaveGuard.ts");
  assert.match(g, /addEventListener\("beforeunload", beforeUnload\)/);
  assert.match(g, /document\.addEventListener\("click", linkClick, true\)/);
  assert.match(g, /if \(!window\.confirm\(message\)\) \{\s*e\.preventDefault\(\);\s*e\.stopPropagation\(\);/);
});

check("the wizard uses the shared guard, with its own words", () => {
  const w = code("../components/intake/IntakeWizard.tsx");
  assert.match(w, /useLeaveGuard\(unsafeToLeave, `\$\{uploading \? "Photos are still uploading" : "You have unsaved changes"\}\. Leave this page anyway\?`\)/);
  assert.doesNotMatch(w, /beforeunload/, "no second copy of the guard in the wizard");
});

check("the case page: the guard names the unsaved tabs; ?tab= links stay (samePath)", () => {
  const s = code("../lib/caseState.ts");
  assert.match(s, /useLeaveGuard\(anyDirty, `You have unsaved changes to \$\{unsavedText\}\. Leave this page anyway\? This browser tab keeps them for when you come back\.`, samePath\)/);
  assert.match(s, /\.map\(\(k\) => SECTION_NAMES\[k\]\)/);
  assert.doesNotMatch(s, /addEventListener\("beforeunload"/, "the old beforeunload-only guard is gone");
});

// ---- B2: Save all ------------------------------------------------------------------------

/** Fake tabs for runSaveAll: each section's Save as given (true, false,
 * "busy", "throw", or missing), with every call and error recorded. */
function fakeTabs(outcomes, blocked = {}) {
  const calls = [];
  const errors = {};
  const deps = {
    saverOf: (k) =>
      k in outcomes
        ? async (opts) => {
            calls.push([k, opts]);
            if (outcomes[k] === "throw") throw new Error("network");
            return outcomes[k];
          }
        : undefined,
    blocked: (k) => blocked[k] ?? null,
    setError: (k, message) => {
      errors[k] = message;
    },
    titleOf: (k) => ({ cover: "Cover page", annexA: "Annex A", annexB: "Annex B", annexC: "Annex C" })[k],
  };
  return { calls, errors, deps };
}
const ALL = ["cover", "annexA", "annexB", "annexC"];

await checkAsync("saveAll: every tab's own Save, in the tabs' order, each with refresh off", async () => {
  const t = fakeTabs({ cover: true, annexA: true, annexB: true, annexC: true });
  const res = await S.runSaveAll(ALL, t.deps);
  assert.deepEqual(res, { ok: true, failed: [] });
  assert.deepEqual(t.calls.map(([k]) => k), ALL);
  assert.ok(t.calls.every(([, opts]) => opts && opts.refresh === false));
  assert.deepEqual(t.errors, {});
});

await checkAsync("saveAll: only the sections asked for; one refusing doesn't stop the rest", async () => {
  const t = fakeTabs({ cover: true, annexA: false, annexB: true, annexC: true });
  const res = await S.runSaveAll(["annexA", "annexC"], t.deps);
  assert.deepEqual(t.calls.map(([k]) => k), ["annexA", "annexC"]);
  assert.deepEqual(res, { ok: false, failed: ["annexA"] });
  assert.equal(t.errors.annexA, undefined, "a refusal keeps the tab's own error (the tab set it)");
});

await checkAsync("saveAll: a Save that throws, a tab with no Save, a busy tab: each named, the rest still saved", async () => {
  const t = fakeTabs({ cover: "busy", annexA: true, annexB: "throw" });
  const res = await S.runSaveAll(ALL, t.deps);
  assert.deepEqual(t.calls.map(([k]) => k), ["cover", "annexA", "annexB"]);
  assert.deepEqual(res, { ok: false, failed: ["cover", "annexB", "annexC"] });
  assert.equal(t.errors.cover, S.busyText("Cover page"));
  assert.match(t.errors.cover, /busy/);
  assert.equal(t.errors.annexB, S.SAVE_THREW);
  assert.equal(t.errors.annexC, S.NO_SAVER);
});

await checkAsync("saveAll (review H1): Annex A rebuilt under its unsaved lines is never sent; the others are", async () => {
  const t = fakeTabs({ cover: true, annexA: true, annexB: true }, { annexA: S.ANNEX_A_CHANGED });
  const res = await S.runSaveAll(["cover", "annexA", "annexB"], t.deps);
  assert.deepEqual(t.calls.map(([k]) => k), ["cover", "annexB"], "Annex A's Save never ran");
  assert.deepEqual(res, { ok: false, failed: ["annexA"] });
  assert.equal(t.errors.annexA, S.ANNEX_A_CHANGED);
  assert.match(S.ANNEX_A_CHANGED, /open Annex A to review/);
});

check("the store runs runSaveAll, blocking Annex A while annexAChangedUnderDraft (H1), one refresh after", () => {
  const s = code("../lib/caseState.ts");
  assert.match(s, /export const SECTIONS: CaseSection\[\] = \["cover", "annexA", "annexB", "annexC"\];/);
  assert.match(s, /const todo = SECTIONS\.filter\(\(k\) => dirty\[k\]\);/);
  assert.match(s, /result = await runSaveAll\(todo, \{/);
  assert.match(s, /blocked: \(k\) => \(k === "annexA" && latest\.current\.annexAChangedUnderDraft \? ANNEX_A_CHANGED : null\)/);
  assert.match(s, /if \(result\.failed\.length < todo\.length\) onSavedAllRef\.current\?\.\(\);/);
  assert.match(s, /lockAll: savingAll \|\| signingLock,/);
});

check("the API's word (api/parts.py) and the page's for a changed Annex A are the same", () => {
  const py = source("../../bot-service/app/api/parts.py");
  const m = /ANNEX_A_CHANGED = \(\s*"([^"]*)"\s*"([^"]*)"\s*\)/.exec(py);
  assert.ok(m, "ANNEX_A_CHANGED in parts.py");
  assert.equal(m[1] + m[2], S.ANNEX_A_CHANGED);
});

check("each editable tab hands its own Save to the store, says busy, keeps its button, locks during Save all", () => {
  for (const [file, section, fn, button, busy] of [
    ["CoverTab.tsx", "cover", "handleSave", "Save cover page", "coverBusy"],
    ["AnnexATab.tsx", "annexA", "handleSaveAnnexA", "Save Annex A", "annexABusy"],
    ["AnnexBTab.tsx", "annexB", "handleSaveAnnexB", "Save Annex B", "annexBBusy"],
    ["AnnexCTab.tsx", "annexC", "handleSaveAnnexC", "Save Annex C", "annexCBusy"],
  ]) {
    const t = code(`../components/${file}`);
    assert.match(t, new RegExp(`registerSaver\\("${section}", ${fn}\\);\\s*return \\(\\) => registerSaver\\("${section}", null\\);`), file);
    assert.match(t, new RegExp(`const ${fn} = async \\(\\{ refresh = true \\}: \\{ refresh\\?: boolean \\} = \\{\\}\\): Promise<SaveOutcome> =>\\s*\\{\\s*if \\(${busy}\\) return "busy";`), `${file}: busy is said, not a silent false`);
    assert.match(t, new RegExp(`const \\w+Locked = ${busy} \\|\\| store\\.lockAll;`), `${file}: inputs off during Save all / sign-off`);
    assert.ok(t.includes(button), `${file}: its own "${button}" button`);
  }
});

check("Annex A's save sends the table it last had; a 409 annex_a_changed shows the new table under the lines", () => {
  const a = code("../components/AnnexATab.tsx");
  assert.match(a, /saveAnnexAAction\(report\.id, inSections\(annexAItems\)\.map\(fromAnnexRow\), store\.annexABaseline\)/);
  assert.match(a, /if \(res\.code === "annex_a_changed"\) store\.applyAnnexAChanged\(res\.annex_a\);/);
  const api = code("../lib/api.ts");
  assert.match(api, /body: JSON\.stringify\(base \? \{ items, base \} : \{ items \}\)/);
  assert.match(api, /if \(body\?\.code === "annex_a_changed"\) \{/);
});

check("the bar: sticky, names the unsaved tabs, errors per tab, Ctrl+S / Cmd+S, nothing when read-only", () => {
  const b = code("../components/SaveAllBar.tsx");
  assert.match(b, /if \(readOnly \|\| !anyDirty\) return null;/);
  assert.match(b, /SECTION_TITLES\[k\]/);
  assert.match(b, /store\.status\[k\]\.save === "error" && store\.status\[k\]\.error/);
  assert.match(b, /\(e\.ctrlKey \|\| e\.metaKey\)[\s\S]{0,120}e\.key\.toLowerCase\(\) !== "s"/);
  assert.match(b, /e\.preventDefault\(\);\s*if \(anyDirty && !busy\) void saveAll\(\);/);
  assert.match(b, /const busy = anySaving \|\| savingAll \|\| lockAll;/);
  assert.match(b, /document\.addEventListener\("focusin", onFocus\)/, "a focused field is kept above the bar (L9)");
  const app = code("../components/StudioApp.tsx");
  assert.match(app, /<SaveAllBar store=\{store\} onOpenSection=\{showTab\} \/>/);
  assert.match(app, /useCaseState\(report, readOnly, \(\) => router\.refresh\(\)\)/);
  const css = source("../app/globals.css");
  assert.match(css, /\.save-all-bar \{\s*position: sticky;\s*bottom: 12px;/);
  assert.match(css, /html:has\(\.save-all-bar\) \{\s*scroll-padding-bottom: 96px;/);
});

check("sign-off: saved first, every tab locked until it answers, stopped if anything changed meanwhile (M1)", () => {
  const c = code("../components/AnnexCTab.tsx");
  assert.doesNotMatch(c, /Save or discard your changes to \$\{unsaved/, "the old refusal is gone");
  assert.match(c, /const saveFirst = store\.anyDirty;/);
  const lockAt = c.indexOf("store.setSigningLock(true);");
  const countAt = c.indexOf("const editsAtStart = store.editCount();");
  const saveAt = c.indexOf("const saved = await store.saveAll();");
  const recheckAt = c.indexOf("if (store.editCount() !== editsAtStart) {");
  const signAt = c.indexOf("await signOffReportAction(report.id, payload)");
  assert.ok(lockAt > 0 && countAt > lockAt && saveAt > countAt && recheckAt > saveAt && signAt > recheckAt, "lock, count, save, re-check, sign -- in that order");
  assert.match(c, /if \(!saved\.ok\) \{[\s\S]{0,400}stop\(/, "nothing signed if a save refused");
  assert.match(c, /const stop = \(message: string\) => \{\s*setSignOffError\(message\);\s*setIsSigningOff\(false\);\s*store\.setSigningLock\(false\);/);
  assert.match(c, /setIsSigningOff\(false\);\s*store\.setSigningLock\(false\);\s*return;/, "a refused sign-off unlocks the tabs");
  assert.match(c, /store\.anyDirty \? "Save all and sign off" : "Sign off"/);
});

// ---- B3: the PDF -------------------------------------------------------------------------

check("preview: \"Preparing PDF…\" while the server makes it", () => {
  const m = code("../components/PdfPreviewModal.tsx");
  assert.match(m, /Preparing PDF…/);
  assert.doesNotMatch(m, /Loading the PDF…/);
  assert.match(m, /apiFetch\(pdfDownloadUrl\(reportId\), \{ cache: "no-store"/);
});

check("nginx: the case PDF is no-store, photos keep their year", () => {
  const conf = source("../../../infra/nginx.conf");
  const start = conf.indexOf("location ^~ /files/incidents/ {");
  const block = conf.slice(start, conf.indexOf("location ^~ /files/intake/", start));
  assert.match(block, /add_header Cache-Control "private, max-age=31536000, immutable";/);
  assert.match(block, /location ~\* \\\.pdf\$ \{\s*proxy_pass http:\/\/api:8000;\s*proxy_hide_header Cache-Control;\s*add_header Cache-Control "no-store" always;\s*\}/);
});

// ---- B4: failed loads and the status light ---------------------------------------------------

check("a failed case list says so with Try again, never \"No cases yet\"", () => {
  const banner = code("../components/LoadErrorBanner.tsx");
  assert.match(banner, /Couldn&apos;t load \{what\}\./);
  assert.match(banner, /startTransition\(\(\) => router\.refresh\(\)\)/);
  const overview = code("../app/page.tsx");
  assert.match(overview, /\.catch\(\(err\): null => \{[\s\S]{0,200}return null;/);
  assert.match(overview, /const reportsFailed = loaded === null;/);
  assert.ok(overview.indexOf("if (reportsFailed) {") < overview.indexOf("if (reports.length === 0) {"), "checked before the empty state");
  assert.match(overview, /<LoadErrorBanner what="your cases"/);
  const page = code("../app/reports/page.tsx");
  assert.match(page, /return \{ reports: \[\], scope, notice: null, failed: true \};/);
  assert.match(page, /loadFailed=\{Boolean\(list\.failed\)\}/);
  const list = code("../app/reports/ReportsClient.tsx");
  assert.match(list, /\{loadFailed && <LoadErrorBanner what="your cases" \/>\}/);
  assert.match(list, /const emptyListText = loadFailed\s*\? "Couldn't load the cases\. Try again above\."/);
  const analytics = code("../app/analytics/page.tsx");
  assert.match(analytics, /const loadFailed = loadedReports === null \|\| loadedAnalytics === null;/, "either request failing counts");
  assert.match(analytics, /\{loadFailed && <LoadErrorBanner what="the analytics"/);
});

check("sidebar: the light is a real GET /health, on load and every 60 s while visible", () => {
  const side = code("../components/Sidebar.tsx");
  assert.doesNotMatch(side, /API Connected/);
  assert.match(side, /const health = useApiHealth\(\);/);
  assert.match(side, /"Server connected" : health === "down" \? "Server not reachable"/);
  const h = code("../components/useApiHealth.ts");
  assert.match(h, /export const HEALTH_POLL_MS = 60_000;/);
  assert.match(h, /fetchWithTimeout\(`\$\{API_BASE_URL\}\/health`, \{ cache: "no-store" \}/);
  assert.match(h, /if \(document\.visibilityState !== "visible" \|\| inFlight\) return;/);
  assert.match(h, /setInterval\(check, HEALTH_POLL_MS\)/);
  assert.match(h, /body\?\.status === "ok" \? "ok" : "down"/);
});

// ---- B5: wording, the company AI key -----------------------------------------------------------

check("error pages: plain words, real page names, saved work is safe", () => {
  const banned = /Resilience|Anomaly|Triage Console|catastrophic|Root Fault|Root Application|expunged|dossier|Registry|Cases Console|Restart Session|Diagnostics/i;
  for (const rel of ["../app/error.tsx", "../app/not-found.tsx", "../app/global-error.tsx"]) {
    const t = code(rel);
    assert.doesNotMatch(t, banned, rel);
    assert.match(t, /Your saved work is safe/, rel);
    assert.match(t, /Go to Cases/, rel);
  }
  assert.match(code("../app/error.tsx"), /Something went wrong/);
  assert.match(code("../app/global-error.tsx"), /Something went wrong/);
  assert.match(code("../app/not-found.tsx"), /Page not found/);
});

check("company AI key: Remove asks with the last 4 characters; a failed load is not \"Not set up\"", () => {
  const k = code("../app/settings/CompanyAiKeysCard.tsx");
  assert.match(k, /if \(!confirm\(`Remove the company AI key ••••\$\{k\.last4\}/);
  assert.match(k, /lose the AI until another key is added/);
  assert.match(k, /onClick=\{\(\) => void handleRemove\(k\)\}/);
  assert.doesNotMatch(k, /setKeys\("error" in result \? \[\] : result\.keys\)/, "an error is no longer an empty list");
  assert.match(k, /\? \{ ok: false, label: "Couldn't load keys", fail: true \}/);
});

// ---- B6a: downloads ------------------------------------------------------------------------------

check("downloads: fetched with \"Preparing…\" and a readable error, no plain <a href> download links", () => {
  for (const rel of ["../components/StudioApp.tsx", "../components/AnnexCTab.tsx"]) {
    const t = code(rel);
    assert.doesNotMatch(t, /<a href=\{(pdfDownloadUrl|xlsxDownloadUrl)\(/, rel);
    assert.match(t, /useReportDownload\(/, rel);
    assert.match(t, /PREPARING\[kind\]/, rel);
    assert.match(t, /Try again/, rel);
  }
  const hook = code("../components/useReportDownload.ts");
  assert.match(hook, /apiFetch\(url, \{ cache: "no-store" \}\)/);
  assert.match(hook, /if \(!res\.ok\) throw await apiError\(res, FALLBACK\[kind\]\);/);
  assert.match(hook, /a\.download = fileNameFrom\(res\.headers\.get\("Content-Disposition"\)\) \|\| fallbackName\(baseName, kind\);/);
});

check("download names: the API's Content-Disposition first, else <Our Ref> <plate>", () => {
  assert.equal(D.fileNameFrom('attachment; filename="CL 10001 SKA1111A.pdf"'), "CL 10001 SKA1111A.pdf");
  assert.equal(D.fileNameFrom("attachment; filename*=utf-8''CL%2010001%20%E2%80%93.pdf"), "CL 10001 –.pdf");
  assert.equal(D.fileNameFrom("attachment; filename*=UTF-8''a%20b.xlsx; filename=\"fallback.xlsx\""), "a b.xlsx");
  assert.equal(D.fileNameFrom(null), null);
  assert.equal(D.fileNameFrom("inline"), null);
  assert.equal(D.fallbackName("CL 10001 SKA1111A", "pdf"), "CL 10001 SKA1111A.pdf");
  assert.equal(D.fallbackName("CL 10001 SKA1111A", "pdfNoPhotos"), "CL 10001 SKA1111A (no photos).pdf");
  assert.equal(D.fallbackName("A/B:C", "xlsx"), "A-B-C.xlsx");
  assert.equal(D.fallbackName("  ", "pdf"), "report.pdf");
});

// ---- B6b: the duplicate-plate warning ------------------------------------------------------------

check("plate rules (one rule, L1): letters and digits only; under 3 characters isn't asked", () => {
  assert.equal(P.plateKey(" slk 3063-z "), "SLK3063Z");
  assert.equal(P.plateKey("SLK\u00a03063\u2013Z"), "SLK3063Z", "non-breaking space, en dash");
  assert.equal(P.plateKey("slk.3063.z\n"), "SLK3063Z", "dots, a line break");
  assert.equal(P.plateKey("SLK-3063Z"), P.plateKey("slk3063z"));
  assert.equal(P.plateKey(null), "");
  assert.equal(P.MIN_PLATE_CHARS, 3);
  assert.equal(P.samePlateStatus({ status: "intake", signed_off: false }), "Draft, not filed yet");
  assert.equal(P.samePlateStatus({ status: "confirmed", signed_off: false }), "Not signed off");
  assert.equal(P.samePlateStatus({ status: "Signed Off", signed_off: true }), "Signed off");
});

check("the warning: the API's same-plate list, a warning only, on the wizard and the Cover page", () => {
  const api = code("../lib/api.ts");
  assert.ok(api.includes("`${API_BASE_URL}/reports/same-plate?${query}`"), "GET /reports/same-plate");
  const w = code("../components/SamePlateWarning.tsx");
  assert.match(w, /samePlateCases\(key, exclude, controller\.signal\)/);
  assert.match(w, /target="_blank" rel="noopener noreferrer"/, "opens in a new tab: nothing typed is left");
  assert.match(w, /This is only a warning: you can still go ahead\./);
  assert.doesNotMatch(w, /disabled|preventDefault/, "never blocks anything");
  assert.match(code("../components/CoverTab.tsx"), /\{!readOnly && <SamePlateWarning plate=\{cover\.plate_number\} exclude=\{report\.id\} \/>\}/);
  assert.match(code("../components/intake/ReviewStep.tsx"), /<SamePlateWarning plate=\{cover\.plate_number\} exclude=\{draftId\} \/>/);
  assert.match(code("../components/intake/IntakeWizard.tsx"), /\{step === 4 && state && !filing && <SamePlateWarning plate=\{data\.vehicle_info\?\.plate_number\} exclude=\{draftId\} \/>\}/);
});

// ---- B6c: the signature pad ------------------------------------------------------------------------

check("signature pad: pointer events (mouse, touch, pen), touch-action none, captured strokes", () => {
  const c = code("../components/AnnexCTab.tsx");
  for (const h of ["onPointerDown={handlePadDown}", "onPointerMove={handlePadMove}", "onPointerUp={handlePadUp}", "onPointerCancel={handlePadUp}"]) {
    assert.ok(c.includes(h), h);
  }
  assert.doesNotMatch(c, /onMouse(Down|Move|Up|Leave)=/, "no mouse-only handlers");
  assert.match(c, /touchAction: "none"/);
  assert.match(c, /setPointerCapture\?\.\(e\.pointerId\)/);
  // L8: only the first pointer draws (a second finger, a resting palm).
  assert.match(c, /if \(isSigningOff \|\| drawingPointer\.current !== null\) return;/);
  assert.match(c, /if \(!isDrawing \|\| e\.pointerId !== drawingPointer\.current\) return;/);
  assert.match(c, /if \(e\.pointerId !== drawingPointer\.current\) return;\s*drawingPointer\.current = null;/);
  assert.match(c, /Draw with the mouse, a finger or a pen\./);
});

// ---- B6d: Confirm all prices (N) ----------------------------------------------------------------------

check("Confirm all prices (N): lists the N lines first, sends exactly those (M3); Annex C's goes through the list too", () => {
  const a = code("../components/AnnexATab.tsx");
  assert.match(a, /onClick=\{\(\) => setConfirmListOpen\(true\)\}/, "the button opens the list");
  assert.doesNotMatch(a, /onClick=\{\(\) => void handleConfirmAllPrices\(\)\}/, "no one-click confirm");
  assert.match(a, /<ConfirmPricesDialog\s+lines=\{unconfirmedLines\}/);
  assert.match(a, /r\.part_name\.trim\(\) && isPriceUnconfirmed\(r\)/);
  assert.match(a, /\? \[shownLine\(r, i \+ 1, r\._key\)\]/, "each listed line carries its line id (shownLine)");
  assert.match(a, /void handleConfirmAllPrices\(shown\)\.finally/);
  assert.match(a, /const res = await confirmPrices\.confirmAll\(shown\);/);
  const c = code("../components/AnnexCTab.tsx");
  assert.match(c, /onConfirm=\{openConfirmList\}/, "Annex C's button opens the list");
  assert.match(c, /<ConfirmPricesDialog\s+lines=\{savedWaiting\}/);
  assert.match(c, /const res = await confirmPrices\.confirmAll\(shown\);/);
  assert.doesNotMatch(c, /confirmPrices\.confirmAll\(\)/, "never all of them unseen");
  const d = code("../components/PriceSource.tsx");
  assert.match(d, /export function ConfirmPricesDialog/);
  assert.match(d, /formatAmount\(l\.workshop_est\)/, "each line's amount");
  assert.match(d, /sourceWord\(l\.price_source\)/, "where it came from");
  assert.match(d, /`Confirm these \$\{n\}`/);
  assert.match(d, /onClick=\{\(\) => onConfirm\(lines\)\}/, "confirms the lines it showed");
  assert.match(d, /confirmAnnexAPricesAction\(reportId, lines\?\.map\(\(\{ line_id, workshop_est \}\) => \(\{ line_id, workshop_est \}\)\)\)/);
  assert.match(d, /const \{ part_name, qty, qty_text, workshop_est, price_source, line_id \} = row;/, "the API's line id, passed on");
  assert.match(d, /e\.key === "Escape" && !busy\) onCancel\(\)/);
  // L9: focus starts on Cancel, stays in the dialog, goes back after.
  assert.match(d, /cancelRef\.current\?\.focus\(\);/);
  assert.match(d, /<button ref=\{cancelRef\} type="button" className="btn-secondary-modern" onClick=\{onCancel\}/);
  assert.match(d, /if \(before && before\.isConnected\) before\.focus\(\);/);
  assert.match(d, /onKeyDown=\{trapTab\}/);
  const api = code("../lib/api.ts");
  assert.match(api, /body: JSON\.stringify\(\{ lines \}\)/);
});

// ---- Review M2: drafts kept in the browser tab --------------------------------------------------

/** A Storage stand-in. */
function fakeStorage() {
  const m = new Map();
  return {
    m,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => void m.set(k, String(v)),
    removeItem: (k) => void m.delete(k),
  };
}

check("kept drafts: written per case and section, read back, broken ones dropped, cleared", () => {
  const st = fakeStorage();
  const rows = [{ _key: "annex-row-1", part_name: "Rear bumper", _qty: "1", _est: "420" }];
  CD.writeDraft(st, "case-1", "annexA", "sigA", rows, 1000);
  CD.writeDraft(st, "case-1", "annexC", "sigC", { lumpText: "8,700", daysText: "11" }, 2000);
  CD.writeDraft(st, "case-2", "cover", "sigX", { plate_number: "TST 1 A" }, 3000);
  assert.equal(st.m.size, 3);
  assert.ok(st.m.has(CD.draftKey("case-1", "annexA")) && CD.draftKey("case-1", "annexA") !== CD.draftKey("case-2", "annexA"));
  const found = CD.readDrafts(st, "case-1");
  assert.deepEqual(Object.keys(found).sort(), ["annexA", "annexC"]);
  assert.deepEqual(found.annexA.draft, rows);
  assert.equal(found.annexA.base, "sigA");
  assert.equal(found.annexC.at, 2000);
  st.setItem(CD.draftKey("case-1", "annexB"), "{not json");
  st.setItem(CD.draftKey("case-1", "cover"), JSON.stringify({ v: 1, at: 1, base: "b", draft: { plate_number: 5 } }));
  const again = CD.readDrafts(st, "case-1");
  assert.ok(!again.annexB && !again.cover, "a broken or wrong-shaped draft is ignored");
  assert.equal(st.getItem(CD.draftKey("case-1", "annexB")), null, "...and removed");
  CD.clearDraft(st, "case-1", "annexA");
  assert.equal(st.getItem(CD.draftKey("case-1", "annexA")), null);
  assert.deepEqual(CD.readDrafts(null, "case-1"), {}, "no storage: nothing, no error");
  CD.writeDraft(st, "case-9", "cover", "b", { plate_number: "X" });
  st.setItem("other-app-key", "kept");
  const listed = Object.assign(st, { get length() { return st.m.size; }, key: (i) => [...st.m.keys()][i] ?? null });
  CD.clearAllDrafts(listed);
  assert.deepEqual([...st.m.keys()], ["other-app-key"], "signing out clears every kept draft, nothing else");
  const throwing = { getItem: () => { throw new Error("denied"); }, setItem: () => { throw new Error("full"); }, removeItem: () => {} };
  CD.writeDraft(throwing, "c", "cover", "b", {});
  assert.deepEqual(CD.readDrafts(throwing, "c"), {}, "a refusing storage never breaks the page");
  assert.match(CD.draftTime(new Date(2026, 10, 29, 14, 32).getTime(), new Date(2026, 10, 29, 18, 0)), /^14:32$/);
  assert.match(CD.draftTime(new Date(2026, 10, 28, 9, 5).getTime(), new Date(2026, 10, 29, 18, 0)), /28 Nov, 09:05/);
});

check("the store keeps each unsaved section as it is typed, removes it once saved or discarded; the page offers it back", () => {
  const s = code("../lib/caseState.ts");
  assert.match(s, /if \(dirty\[k\]\) \{[\s\S]{0,300}writeDraft\(storage, caseId, k, sectionBase\(s, k\), draft\);/);
  assert.match(s, /\} else if \(kept\.current\.has\(k\)\) \{\s*clearDraft\(storage, caseId, k\);/);
  assert.match(s, /next\.annexAChangedUnderDraft = found\.annexA\?\.base !== annexSignature\(prev\.annexABaseline\);/, "an Annex A draft over a changed table waits for a person (H1)");
  const o = code("../components/DraftRestoreOffer.tsx");
  assert.match(o, /Restore your unsaved changes from \{draftTime\(newest\)\}\?/);
  assert.match(o, /useSyncExternalStore\(noSubscribe, \(\) => true, \(\) => false\)/, "read in the browser only");
  assert.match(o, /SECTIONS\.filter\(\(k\) => found\[k\] && !store\.dirty\[k\]\)/, "never over newer typing");
  const app = code("../components/StudioApp.tsx");
  assert.match(app, /<DraftRestoreOffer\s+store=\{store\}\s+caseId=\{report\.id\}/);
});

// ---- Review Lows ------------------------------------------------------------------------------------

check("L7: signing out with unsaved work asks first, before the session ends", () => {
  const u = code("../components/UserMenu.tsx");
  const askAt = u.indexOf("if (!window.confirm(SIGN_OUT_UNSAVED)) return false;");
  const logoutAt = u.indexOf("/auth/logout");
  assert.ok(askAt > 0 && logoutAt > askAt, "asked before POST /auth/logout");
  const clearAt = u.indexOf("clearAllDrafts(sessionDrafts());");
  assert.ok(clearAt > askAt && clearAt < logoutAt, "kept drafts go with the session");
  const g = code("../lib/leaveGuard.ts");
  assert.match(g, /activeGuards\.add\(token\);/);
  assert.match(g, /if \(leavingOnPurpose\) return;/, "no second prompt once agreed");
});

check("L5: closing a preview that made the PDF fetches the case, so the next open uses the stored file", () => {
  const m = code("../components/PdfPreviewModal.tsx");
  assert.match(m, /if \(!pdfUrl && fetched\.state === "ready"\) router\.refresh\(\);/);
});

// ---- CSS ---------------------------------------------------------------------------------------------

check("globals.css: the friction block once, before the Stage 1 block (still last)", () => {
  const css = source("../app/globals.css");
  const start = "/* ---- Everyday friction (owner, 26 Nov 2026) ---- */";
  const end = "/* ---- end Everyday friction ---- */";
  assert.equal(css.split(start).length, 2);
  assert.equal(css.split(end).length, 2);
  assert.ok(css.indexOf(start) < css.indexOf(end) && css.indexOf(end) < css.indexOf("/* ---- Stage 1: prices ---- */"));
  assert.ok(css.trimEnd().endsWith("/* ---- end Stage 1 ---- */"));
  assert.doesNotMatch(css.slice(css.indexOf(start), css.indexOf(end)), /\.s1-/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL FRICTION CHECKS PASSED");
