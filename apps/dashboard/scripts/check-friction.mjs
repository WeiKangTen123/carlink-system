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
const AD = await import("../lib/annexADraft.ts");
const AR = await import("../lib/annexRows.ts");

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

check("canGoBack: the Navigation API's answer where there is one, else unknown (third review L1)", () => {
  globalThis.window = { navigation: { canGoBack: false } };
  assert.equal(G.canGoBack(), false, "a case opened in a new tab");
  globalThis.window = { navigation: { canGoBack: true } };
  assert.equal(G.canGoBack(), true);
  globalThis.window = {};
  assert.equal(G.canGoBack(), null, "no Navigation API: the re-arm timer decides");
  delete globalThis.window;
  assert.ok(G.REARM_AFTER_MS >= 300 && G.REARM_AFTER_MS <= 1000);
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
  assert.match(s, /useLeaveGuard\(anyDirty, `You have unsaved changes to \$\{unsavedText\}\. Leave anyway\? They will be lost\.`, samePath, \{ browserBack: true \}\)/);
  assert.doesNotMatch(s, /keeps them/, "no promise that anything is kept");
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

check("a 409 annex_a_changed from the Annex A save shows the new table under the lines", () => {
  const a = code("../components/AnnexATab.tsx");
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
  assert.match(b, /e\.preventDefault\(\);\s*if \(anyDirty && !busy\) void saveAllKeepingFocus\(\);/);
  assert.match(b, /const busy = anySaving \|\| savingAll \|\| lockAll;/);
  assert.match(b, /document\.addEventListener\("focusin", onFocus\)/, "a focused field is kept above the bar (L9)");
  const app = code("../components/StudioApp.tsx");
  assert.match(app, /<SaveAllBar store=\{store\} onOpenSection=\{showTab\} \/>/);
  assert.match(app, /useCaseState\(report, readOnly, \(\) => router\.refresh\(\)\)/);
  const css = source("../app/globals.css");
  assert.match(css, /\.save-all-bar \{\s*position: sticky;\s*bottom: 12px;/);
  assert.match(css, /html:has\(\.save-all-bar\) \{\s*scroll-padding-bottom: 96px;/);
});

check("sign-off: saved first, every tab locked until it answers (always unlocked after), stopped if anything changed (M1, L1)", () => {
  const c = code("../components/AnnexCTab.tsx");
  assert.doesNotMatch(c, /Save or discard your changes to \$\{unsaved/, "the old refusal is gone");
  assert.match(c, /const saveFirst = store\.anyDirty;/);
  const lockAt = c.indexOf("store.setSigningLock(true);");
  const countAt = c.indexOf("const editsAtStart = store.editCount();");
  const tryAt = c.indexOf("try {", countAt);
  const saveAt = c.indexOf("const saved = await store.saveAll();");
  const recheckAt = c.indexOf("if (store.editCount() !== editsAtStart) {");
  const signAt = c.indexOf("await signOffReportAction(report.id, payload)");
  const finallyAt = c.indexOf("} finally {", signAt);
  assert.ok(lockAt > 0 && countAt > lockAt && tryAt > countAt && saveAt > tryAt && recheckAt > saveAt && signAt > recheckAt && finallyAt > signAt,
    "lock, count, try { save, re-check, sign } finally");
  assert.match(c, /\} catch \{\s*setSignOffError\("Not signed off: Carlink's server didn't answer\./, "a throw is said in plain words");
  assert.match(c, /\} finally \{\s*if \(!signed\) \{\s*setIsSigningOff\(false\);\s*store\.setSigningLock\(false\);/, "unlocked on every way out but a signed case");
  assert.match(c, /signed = true;\s*window\.location\.reload\(\);/);
  assert.match(c, /store\.anyDirty \? "Save all and sign off" : "Sign off"/);
});

// ---- H1: Annex A's draft and the table it was started on (lib/annexADraft.ts) ----------------------

/** A server line and a table of them, as the API answers. */
const srvLine = (name, est, extra = {}) => ({
  item_no: "1", part_name: name, condition: "Damaged", action: "Replace", qty: 1, qty_text: null, workshop_est: est,
  discount_pct: 0.2, adjusted_cost: Math.round(est * 0.8 * 100) / 100, is_net_item: false, origin: "detection", source_part: name, stale: false, ...extra,
});
const T1 = [srvLine("Front bumper", 400), srvLine("Grille", 120)];
// Tab 1: Front Bumper changed to Rear Bumper -- the server rebuilt Annex A.
const T2 = [srvLine("Grille", 120), srvLine("Rear bumper", 0)];
const clean = (items) => ({ annexA: items.map(AR.toAnnexRow), annexABaseline: items, annexADraftBase: null, annexAChangedUnderDraft: false });
const typePrice = (s) => AD.editAnnexA(s, (rows) => rows.map((r, i) => (i === 0 ? { ...r, _est: "450", workshop_est: 450, origin: "typed" } : r)));
const sig = (items) => AR.annexSignature(items);

check("Annex A draft: the first edit starts it on the server's table as it is; that is the base every save sends", () => {
  let s = clean(T1);
  assert.equal(AD.annexADirty(s), false);
  assert.equal(sig(AD.annexASaveBase(s)), sig(T1), "no draft: the server's table");
  s = typePrice(s);
  assert.equal(AD.annexADirty(s), true);
  assert.equal(sig(s.annexADraftBase), sig(T1), "started on T1");
  s = AD.editAnnexA(s, (rows) => rows.map((r) => ({ ...r, condition: "Dented" })));
  assert.equal(sig(s.annexADraftBase), sig(T1), "a second edit keeps the start");
  assert.equal(s.annexAChangedUnderDraft, false);
});

check("Annex A draft (scenario A): a part change flags it, and a later tick or severity answer never unflags it", () => {
  let s = typePrice(clean(T1));
  s = AD.serverAnnexA(s, T2); // tab 1's part change: the rebuilt table
  assert.equal(s.annexAChangedUnderDraft, true, "flagged");
  assert.equal(sig(s.annexABaseline), sig(T2), "the page knows the new table");
  assert.equal(s.annexA[0].workshop_est, 450, "the unsaved lines are kept");
  assert.equal(sig(AD.annexASaveBase(s)), sig(T1), "a save still sends the draft's own start (the API then refuses: 409)");
  s = AD.serverAnnexA(s, T2); // a tick / a severity: the same table again
  assert.equal(s.annexAChangedUnderDraft, true, "still flagged after a no-change answer");
  s = AD.serverAnnexA(s, T1); // even a table back to the start
  assert.equal(s.annexAChangedUnderDraft, true, "sticky: only the person clears it");
  assert.equal(sig(AD.annexASaveBase(s)), sig(T1));
});

check("Annex A draft: Keep my lines / Take the new table / a save are what clear it", () => {
  const flagged = AD.serverAnnexA(typePrice(clean(T1)), T2);
  const kept = AD.keepMyAnnexALines(flagged);
  assert.equal(kept.annexAChangedUnderDraft, false);
  assert.equal(sig(AD.annexASaveBase(kept)), sig(T2), "keep: the next save is checked against the table they saw");
  assert.equal(kept.annexA[0].workshop_est, 450, "their lines stay");
  const again = AD.serverAnnexA(kept, [...T2, srvLine("Bracket", 30)]);
  assert.equal(again.annexAChangedUnderDraft, true, "a further change after keeping is caught again");
  const taken = AD.discardAnnexA(flagged);
  assert.equal(taken.annexAChangedUnderDraft, false);
  assert.equal(AD.annexADirty(taken), false);
  assert.equal(taken.annexADraftBase, null);
  assert.equal(sig(taken.annexA.map(AR.fromAnnexRow)), sig(T2), "take: the new table");
  const saved = AD.savedAnnexA(flagged, T2);
  assert.equal(saved.annexAChangedUnderDraft, false);
  assert.equal(saved.annexADraftBase, null);
});

check("Annex A draft: a refused save (409) flags it whatever the page's own comparison says", () => {
  const s = typePrice(clean(T1));
  const refused = AD.refusedAnnexA(s, T1); // the API saw a change the page's signature doesn't
  assert.equal(refused.annexAChangedUnderDraft, true);
  const refusedNew = AD.refusedAnnexA(s, T2);
  assert.equal(refusedNew.annexAChangedUnderDraft, true);
  assert.equal(sig(refusedNew.annexABaseline), sig(T2));
});

check("Annex A draft: with no unsaved lines the page follows the server; an edit back to the table ends the draft", () => {
  let s = AD.serverAnnexA(clean(T1), T2);
  assert.equal(s.annexAChangedUnderDraft, false);
  assert.equal(sig(s.annexA.map(AR.fromAnnexRow)), sig(T2));
  const same = AD.serverAnnexA(s, T2);
  assert.equal(same.annexA, s.annexA, "an unchanged table keeps the rows (and their keys)");
  s = typePrice(clean(T1));
  s = AD.editAnnexA(s, (rows) => rows.map((r, i) => (i === 0 ? { ...r, _est: "400", workshop_est: 400, origin: "detection" } : r)));
  assert.equal(AD.annexADirty(s), false);
  assert.equal(s.annexADraftBase, null, "no draft, no start");
});

check("the store uses these rules: tab-1 answers, refreshes, saves, discards; the Annex A save sends annexASaveBase", () => {
  const s = code("../lib/caseState.ts");
  assert.match(s, /setS\(\(prev\) => editAnnexA\(prev, update\)\);/);
  assert.match(s, /let next: State = serverAnnexA\(\s*\{/, "tab-1 answers");
  assert.match(s, /const a = serverAnnexA\(next, fresh\.annexABaseline, readOnly\);/, "refreshes");
  assert.match(s, /let next: State = savedAnnexA\(/, "saves");
  assert.match(s, /next = discardAnnexA\(next\);/, "discard / take the new table");
  assert.match(s, /refusedAnnexA\(\{ \.\.\.prev, data:/, "a 409");
  assert.match(s, /annexASaveBase: annexASaveBase\(s\),/);
  assert.doesNotMatch(s, /annexAChangedUnderDraft: annexADirty && annexSignature/, "the old recomputed flag is gone");
  const a = code("../components/AnnexATab.tsx");
  assert.match(a, /saveAnnexAAction\(report\.id, inSections\(annexAItems\)\.map\(fromAnnexRow\), store\.annexASaveBase\)/);
  assert.match(a, /onClick=\{\(\) => store\.keepMyAnnexALines\(\)\}>\s*Keep my lines/);
  assert.match(a, /store\.discard\("annexA"\);[\s\S]{0,80}Take the new table/);
  assert.match(a, /disabled=\{!annexADirty \|\| annexALocked \|\| changedUnder\}/, "its own Save waits for the choice");
  assert.match(a, /if \(changedUnder\) \{\s*store\.setStatus\("annexA", "error", ANNEX_A_CHANGED\);\s*return false;/);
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
  // The nested .pdf block, read line by line (no backtracking regex): its
  // first three lines exactly, then only comments and the other (security)
  // headers, never a second Cache-Control (infra/tests/test_nginx_headers.py
  // checks those).
  const pdfStart = block.indexOf("location ~* \\.pdf$ {");
  assert.ok(pdfStart >= 0, "a .pdf location nested in /files/incidents/");
  const pdf = block.slice(pdfStart, block.indexOf("}", pdfStart) + 1);
  const lines = pdf.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
  assert.deepEqual(lines.slice(0, 4), [
    "location ~* \\.pdf$ {",
    "proxy_pass http://api:8000;",
    "proxy_hide_header Cache-Control;",
    'add_header Cache-Control "no-store" always;',
  ]);
  assert.equal(lines.at(-1), "}");
  for (const line of lines.slice(4, -1)) {
    assert.ok(line.startsWith("add_header ") && !line.startsWith("add_header Cache-Control"), line);
  }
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
  assert.match(a, /onClick=\{\(\) => void openConfirmList\(\)\}/, "the button opens the list");
  assert.match(a, /const openConfirmList = async \(\) => \{[\s\S]{0,200}if \(changedUnder\) \{\s*store\.setStatus\("annexA", "error", ANNEX_A_CHANGED\);\s*return;[\s\S]{0,120}if \(annexADirty && !\(await saveDraft\(\)\)\) return;\s*setConfirmListOpen\(true\);/,
    "never over a flagged draft (L3); saved first, then the saved table's list (L2)");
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

// ---- Browser Back / Forward (second review): a guard, nothing stored ---------------------------------

check("Back / Forward asks while there is unsaved work: our own history entry, popstate, no storage", () => {
  const g = code("../lib/leaveGuard.ts");
  assert.match(g, /useBrowserBackGuard\(active && Boolean\(opts\.browserBack\), message\);/);
  assert.match(g, /window\.history\.pushState\(\{ \.\.\.state, \[UNSAVED_ENTRY\]: true \}, "", window\.location\.href\);/, "one entry of our own, same address");
  assert.match(g, /if \(!window\.confirm\(messageRef\.current\)\) \{\s*pushUnsavedEntry\(\);\s*return;\s*\}/, "stay: the entry goes back on top");
  assert.match(g, /pushed\.current = false;\s*leaveOnPurpose\(\);\s*const here = window\.location\.href;\s*window\.history\.back\(\);/,
    "leave: on back, no second prompt");
  assert.match(g, /\} else if \(!active && pushed\.current\) \{[\s\S]{0,400}ownPop\.current = true;\s*window\.history\.back\(\);/, "saved: the entry comes off");
  assert.match(g, /if \(ownPop\.current\) \{\s*ownPop\.current = false;\s*return;/, "its own pop never asks");
  assert.match(g, /if \(!pushed\.current \|\| e\.state === null\) return;/);
  assert.match(g, /leavingOnPurpose = false;/, "a new page's guard asks again");
  // Third review L1: "Leave" with nothing behind the page switches nothing off.
  assert.match(g, /if \(canGoBack\(\) === false\) \{\s*pushUnsavedEntry\(\);\s*return;\s*\}\s*pushed\.current = false;\s*leaveOnPurpose\(\);/,
    "a tab with no earlier page: stays armed, no leave-on-purpose");
  assert.match(g, /window\.setTimeout\(\(\) => \{\s*if \(!mounted\.current \|\| !activeRef\.current \|\| pushed\.current \|\| window\.location\.href !== here\) return;\s*leavingOnPurpose = false;\s*pushUnsavedEntry\(\);\s*pushed\.current = true;\s*\}, REARM_AFTER_MS\);/,
    "a browser that can't say: armed again if still here");
  for (const rel of ["../lib/caseState.ts", "../lib/leaveGuard.ts", "../components/StudioApp.tsx", "../components/UserMenu.tsx"]) {
    assert.doesNotMatch(code(rel), /sessionStorage|localStorage|caseDrafts|DraftRestoreOffer/, `${rel}: no case data in browser storage`);
  }
  assert.ok(!existsSync(new URL("../lib/caseDrafts.ts", import.meta.url)) && !existsSync(new URL("../components/DraftRestoreOffer.tsx", import.meta.url)),
    "the draft store and the restore offer are gone");
  assert.doesNotMatch(code("../components/intake/IntakeWizard.tsx"), /browserBack/, "the wizard is unchanged");
});

// ---- Review Lows ------------------------------------------------------------------------------------

check("L7: signing out with unsaved work asks first, before the session ends", () => {
  const u = code("../components/UserMenu.tsx");
  const askAt = u.indexOf("if (!window.confirm(SIGN_OUT_UNSAVED)) return false;");
  const logoutAt = u.indexOf("/auth/logout");
  assert.ok(askAt > 0 && logoutAt > askAt, "asked before POST /auth/logout");

  const g = code("../lib/leaveGuard.ts");
  assert.match(g, /activeGuards\.add\(token\);/);
  assert.match(g, /if \(leavingOnPurpose\) return;/, "no second prompt once agreed");
});

check("L5 / L6: closing a preview that made the PDF fetches the case -- by Escape too", () => {
  const m = code("../components/PdfPreviewModal.tsx");
  assert.match(m, /if \(!pdfUrl && fetched\.state === "ready"\) router\.refresh\(\);/);
  assert.match(m, /closeRef\.current = handleClose;/);
  assert.match(m, /if \(e\.key === "Escape"\) closeRef\.current\(\);/);
});

check("L8: Save all gives the focus back to the field; the focus scroll leaves dialogs and drawers alone", () => {
  const b = code("../components/SaveAllBar.tsx");
  assert.match(b, /await saveAll\(\);[\s\S]{0,400}again\.focus\(\{ preventScroll: true \}\)/);
  assert.match(b, /CSS\.escape\(label\)/, "found again by its label after the rows are redrawn");
  assert.match(b, /scope\.querySelector<HTMLElement>\(`\[aria-label="\$\{CSS\.escape\(label\)\}"\]`\)/, "...only within its own tab (L5)");
  const app = code("../components/StudioApp.tsx");
  for (const t of ["detection", "cover", "annexA", "annexB", "annexC"]) {
    assert.ok(app.includes(`<div data-case-panel="${t}" style={tabPanelStyle("${t}")}>`), `panel ${t} is marked`);
  }
  assert.match(b, /if \(anyDirty && !busy\) void saveAllKeepingFocus\(\);/);
  assert.match(b, /onClick=\{\(\) => void saveAllKeepingFocus\(\)\}/);
  assert.match(b, /if \(field\.closest\('\[role="dialog"\], \[aria-modal="true"\], \.record-drawer'\)\) return;/);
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
