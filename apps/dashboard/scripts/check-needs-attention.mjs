#!/usr/bin/env node
/**
 * The Overview's "Needs attention" card: each reason opens its own tab
 * (small batch 8). A row used to be one link to the tab of its worst reason
 * only, so a case with unpriced Annex A rows and an empty Annex B opened on
 * Annex A, with no way straight to Annex B. Now:
 *   - lib/attention.ts: reasonHref (the case on one reason's tab; none for a
 *     draft or a reason with no tab of its own), attentionRow's reasons with
 *     their href and tab name, the row's own href still the worst reason's;
 *   - components/NeedsAttentionCard.tsx, drawn for real (react-dom/server):
 *     the plate's link, then one link per reason with a tab, plain pills for
 *     the rest, and no link or button inside another link;
 *   - app/globals.css: the plate's link covers the row, the reason links sit
 *     above it, and the reasons wrap (no overflow on a phone).
 *
 *   node apps/dashboard/scripts/check-needs-attention.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files; the card's
 * .tsx is compiled here with the dashboard's own TypeScript. No network, no
 * AI, no real data: made-up cases only.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

// apps/dashboard/package.json has no "type" field (Next.js owns it), so Node
// warns MODULE_TYPELESS_PACKAGE_JSON when it loads the ESM .ts files.
process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

const require = createRequire(import.meta.url);
const ts = require("typescript");
const ROOT = new URL("../", import.meta.url);

// Outside Next: next/link as a plain <a> (what it renders), and lib/api.ts's
// navigation and headers as small stand-ins (nothing here redirects or reads
// a cookie). React itself is the real one: the card is drawn with it.
const STUBS = {
  "next/link":
    "import { createElement } from 'react';" +
    "export default function Link({ href, prefetch, children, ...rest }) { return createElement('a', { href, ...rest }, children); }",
  "next/navigation": "export function redirect(to) { throw new Error('redirect ' + to); } export function unstable_rethrow() {}",
  "next/headers": "export async function cookies() { return { get: () => undefined }; } export async function headers() { return new Headers(); }",
};
/** "./prices" or "@/lib/attention" as the file it names (.ts or .tsx). */
function fileFor(base) {
  for (const ext of [".ts", ".tsx"]) {
    const url = new URL(`${base.href}${ext}`);
    if (existsSync(fileURLToPath(url))) return url;
  }
  return null;
}
registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    // A stand-in's own import ("react") is found from here.
    if (context.parentURL?.startsWith("data:")) return next(specifier, { ...context, parentURL: import.meta.url });
    if (specifier.startsWith("@/")) {
      const url = fileFor(new URL(specifier.slice(2), ROOT));
      if (url) return next(url.href, context);
    }
    if (specifier.startsWith(".") && !/\.[cm]?[jt]sx?$/.test(specifier) && context.parentURL) {
      const url = fileFor(new URL(specifier, context.parentURL));
      if (url) return next(url.href, context);
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (!url.endsWith(".tsx")) return next(url, context);
    const source = readFileSync(fileURLToPath(url), "utf8");
    const out = ts.transpileModule(source, {
      fileName: fileURLToPath(url),
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    });
    return { format: "module", source: out.outputText, shortCircuit: true };
  },
});

const A = await import("../lib/attention.ts");
const { NeedsAttentionCard } = await import("../components/NeedsAttentionCard.tsx");
const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

let failed = 0;
async function check(name, fn) {
  try {
    await fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${err.message.split("\n").join("\n     ")}`);
  }
}

// ---- Made-up cases -----------------------------------------------------------------------------------

const NOW = Date.parse("2026-12-10T04:00:00Z");
/** A made-up filed case, opened yesterday, with an Our Ref: nothing listed. */
function summary(over = {}) {
  return {
    id: "case-1",
    type: "accident",
    status: "confirmed",
    channel: "web",
    created_at: "2026-12-09T04:00:00Z",
    location: null,
    category: [],
    thumbnail_url: null,
    plate_number: "TEST 1",
    vehicle_name: null,
    severity_level: null,
    damage_count: 3,
    owner: { id: "u1", username: "tester", name: "Test User", active: true },
    report_id: "CL 00001",
    unpriced_rows: 0,
    needs_you: 0,
    ...over,
  };
}
/** Unpriced Annex A rows and an empty Annex B: the case this batch is for. */
const BOTH = summary({ id: "case-both", unpriced_rows: 2, annex_b_empty: true });
/** Every filed reason at once; open 20 days (open long has no tab). */
const ALL = summary({
  id: "case-all",
  plate_number: "TEST 2",
  created_at: "2026-11-20T04:00:00Z",
  reopened: true,
  unpriced_rows: 1,
  annex_b_empty: true,
  report_id: null,
  needs_you: 2,
});
/** A draft the clean-up deletes today, whose AI reading stopped. */
const DRAFT = summary({
  id: "draft-1",
  plate_number: "TEST 3",
  status: "intake",
  report_id: null,
  intake_stage: "failed",
  intake_error_code: "something_unknown",
  draft_deletes_at: "2026-12-10T10:00:00Z",
});

const rowsFor = (reports) => A.attentionFor(reports, { now: NOW }).map((item) => A.attentionRow(item, true));
const byId = (rows, id) => rows.find((r) => r.id === id);

// ---- lib/attention.ts --------------------------------------------------------------------------------

await check("reasonHref: a filed case's reason opens its own tab; open long, and any draft reason, has none", () => {
  const r = summary();
  assert.equal(A.reasonHref(r, "reopened"), "/reports/case-1?tab=annexC");
  assert.equal(A.reasonHref(r, "unpriced"), "/reports/case-1?tab=annexA");
  assert.equal(A.reasonHref(r, "labour_missing"), "/reports/case-1?tab=annexB");
  assert.equal(A.reasonHref(r, "no_our_ref"), "/reports/case-1?tab=cover");
  assert.equal(A.reasonHref(r, "needs_you"), "/reports/case-1?tab=cover");
  assert.equal(A.reasonHref(r, "open_long"), null);
  for (const kind of A.REASON_KINDS) assert.equal(A.reasonHref(DRAFT, kind), null, `draft ${kind}`);
});

await check("attentionHref (the row's own link) is as before: the worst reason's tab, a draft in the wizard", () => {
  assert.equal(A.attentionHref(BOTH, "unpriced"), "/reports/case-both?tab=annexA");
  assert.equal(A.attentionHref(summary(), "open_long"), "/reports/case-1", "no tab of its own: the default tab");
  assert.equal(A.attentionHref(DRAFT, "draft_deleting"), "/reports/new?draft=draft-1");
});

await check("unpriced + Annex B empty: the row opens Annex A, and each reason its own tab (Annex A, Annex B)", () => {
  const row = byId(rowsFor([BOTH]), "case-both");
  assert.equal(row.href, "/reports/case-both?tab=annexA");
  assert.equal(row.action, "Open");
  assert.deepEqual(row.reasons, [
    { kind: "unpriced", text: "2 Annex A rows unpriced", href: "/reports/case-both?tab=annexA", tab: "Annex A" },
    {
      kind: "labour_missing",
      text: "Annex B empty: add labour or press No labour",
      href: "/reports/case-both?tab=annexB",
      tab: "Annex B",
    },
  ]);
});

await check("every filed reason: its own tab, worst first; open long a plain reason (no tab of its own)", () => {
  const row = byId(rowsFor([ALL]), "case-all");
  assert.equal(row.href, "/reports/case-all?tab=annexC", "reopened is the worst");
  assert.deepEqual(
    row.reasons.map((r) => [r.kind, r.href, r.tab]),
    [
      ["reopened", "/reports/case-all?tab=annexC", "Annex C"],
      ["unpriced", "/reports/case-all?tab=annexA", "Annex A"],
      ["labour_missing", "/reports/case-all?tab=annexB", "Annex B"],
      ["no_our_ref", "/reports/case-all?tab=cover", "Cover page"],
      ["needs_you", "/reports/case-all?tab=cover", "Cover page"],
      ["open_long", null, null],
    ]
  );
});

await check("a draft: Resume in the wizard, and no reason of its own links anywhere", () => {
  const row = byId(rowsFor([DRAFT]), "draft-1");
  assert.equal(row.href, "/reports/new?draft=draft-1");
  assert.equal(row.action, "Resume");
  assert.deepEqual(
    row.reasons.map((r) => [r.kind, r.href, r.tab]),
    [
      ["draft_deleting", null, null],
      ["ai_failed", null, null],
    ]
  );
});

await check("the tab names are the case page's own (components/StudioApp.tsx TABS)", () => {
  const studio = source("../components/StudioApp.tsx");
  const tabs = Object.fromEntries([...studio.matchAll(/\{ id: "(\w+)", no: \d+, label: "([^"]+)"/g)].map((m) => [m[1], m[2]]));
  const linked = byId(rowsFor([ALL]), "case-all").reasons.filter((r) => r.href);
  assert.equal(linked.length, 5, "five reasons with a tab of their own");
  for (const reason of linked) {
    const id = new URL(reason.href, "http://x").searchParams.get("tab");
    assert.equal(reason.tab, tabs[id], `${reason.kind}: ?tab=${id}`);
  }
});

// ---- The card, drawn ---------------------------------------------------------------------------------

const html = renderToStaticMarkup(
  createElement(NeedsAttentionCard, { items: rowsFor([BOTH, ALL, DRAFT]), unassigned: 1, expiringSoon: 1 })
);

/** Every tag in order, with its attributes. */
function tags(markup) {
  return [...markup.matchAll(/<(\/?)([a-zA-Z][\w-]*)([^>]*?)(\/?)>/g)].map((m) => ({
    close: m[1] === "/",
    name: m[2].toLowerCase(),
    attrs: m[3],
    selfClosing: m[4] === "/" || ["img", "br", "hr", "input", "path", "circle", "line", "rect"].includes(m[2].toLowerCase()),
    index: m.index,
  }));
}
const attr = (t, name) => (t.attrs.match(new RegExp(`\\s${name}="([^"]*)"`)) || [])[1] ?? null;
// One pass, so "&amp;lt;" reads as "&lt;" and is not decoded twice (CodeQL).
const ENTITIES = { "&amp;": "&", "&quot;": '"', "&#x27;": "'", "&lt;": "<", "&gt;": ">" };
const decode = (s) => s.replace(/&(?:amp|quot|#x27|lt|gt);/g, (e) => ENTITIES[e]);
/** The links, in page order: href, class, title and the words inside. */
function links(markup) {
  const out = [];
  for (const m of markup.matchAll(/<a\s([^>]*)>([\s\S]*?)<\/a>/g)) {
    const t = { attrs: ` ${m[1]}` };
    out.push({
      href: decode(attr(t, "href") ?? ""),
      cls: attr(t, "class") ?? "",
      title: attr(t, "title"),
      // A tag between two words parts them (each piece is a box of its own).
      text: decode(m[2].replace(/<[^>]+>/g, " ")).replace(/\s+/g, " ").trim(),
    });
  }
  return out;
}
/** One row's markup: from its plate's link to its Open / Resume, which ends it. */
function rowHtml(markup, href) {
  const marker = `<a href="${href.replace(/&/g, "&amp;")}" class="attention-row-main"`;
  const start = markup.indexOf(marker);
  assert.ok(start >= 0, `the row whose plate opens ${href}`);
  const end = markup.indexOf('class="attention-row-action"', start);
  assert.ok(end > start, "the row ends with its Open / Resume");
  return markup.slice(start, end);
}

await check("drawn: no link or button inside a link, and none inside a button", () => {
  let inLink = 0;
  let inButton = 0;
  for (const t of tags(html)) {
    if (t.name !== "a" && t.name !== "button") continue;
    if (t.close) {
      if (t.name === "a") inLink -= 1;
      else inButton -= 1;
      continue;
    }
    assert.equal(inLink, 0, `<${t.name}${t.attrs}> inside a link`);
    assert.equal(inButton, 0, `<${t.name}${t.attrs}> inside a button`);
    if (t.name === "a") inLink += 1;
    else inButton += 1;
  }
  assert.equal(inLink, 0);
  assert.equal(inButton, 0);
});

await check("drawn: a row is a plain box (div), not a link around everything", () => {
  const rows = [...html.matchAll(/<(\w+) class="analytics-case-link attention-row"/g)].map((m) => m[1]);
  assert.deepEqual(rows, ["div", "div", "div"]);
});

await check("drawn: unpriced + Annex B empty -> the plate's link (Annex A), then a link to Annex A and one to Annex B", () => {
  const got = links(rowHtml(html, "/reports/case-both?tab=annexA"));
  assert.deepEqual(got, [
    { href: "/reports/case-both?tab=annexA", cls: "attention-row-main", title: null, text: "TEST 1 Vehicle not recorded Test User (@tester)" },
    {
      href: "/reports/case-both?tab=annexA",
      cls: "status-pill attention-reason",
      title: "Open the Annex A tab",
      text: "2 Annex A rows unpriced",
    },
    {
      href: "/reports/case-both?tab=annexB",
      cls: "status-pill attention-reason",
      title: "Open the Annex B tab",
      text: "Annex B empty: add labour or press No labour",
    },
  ]);
});

await check("drawn: every reason with a tab is a link to it; open long a plain pill, not a link", () => {
  const row = rowHtml(html, "/reports/case-all?tab=annexC");
  assert.deepEqual(
    links(row).map((l) => [l.href, l.text]),
    [
      ["/reports/case-all?tab=annexC", "TEST 2 Vehicle not recorded Test User (@tester)"],
      ["/reports/case-all?tab=annexC", "Reopened, not signed off again"],
      ["/reports/case-all?tab=annexA", "1 Annex A row unpriced"],
      ["/reports/case-all?tab=annexB", "Annex B empty: add labour or press No labour"],
      ["/reports/case-all?tab=cover", "No Our Ref yet"],
      ["/reports/case-all?tab=cover", "2 fields need you"],
    ]
  );
  assert.match(row, /<span class="status-pill attention-reason"[^>]*>Open 20 days<\/span>/);
});

await check("drawn: a draft row is one link (Resume, in the wizard); its reasons are plain pills", () => {
  const row = rowHtml(html, "/reports/new?draft=draft-1");
  assert.deepEqual(links(row).map((l) => l.href), ["/reports/new?draft=draft-1"]);
  assert.match(row, /<span class="status-pill attention-reason"[^>]*>Deleted today unless worked on<\/span>/);
  assert.match(row, /<span class="status-pill attention-reason"[^>]*>AI reading stopped<\/span>/);
  const after = html.slice(html.indexOf(row) + row.length);
  assert.match(after, /^class="attention-row-action" aria-hidden="true">Resume /);
});

await check("drawn: Open / Resume is shown but hidden from screen readers (the plate's link is the way in)", () => {
  const actions = [...html.matchAll(/<span class="attention-row-action"([^>]*)>(Open|Resume) /g)];
  assert.equal(actions.length, 3);
  for (const m of actions) assert.match(m[1], /aria-hidden="true"/);
});

await check("drawn: the reasons keep their colours (amber, red), the footer lines still show", () => {
  assert.match(html, /class="status-pill attention-reason" style="background:var\(--badge-amber-bg\)[^"]*" title="Open the Annex B tab"/);
  assert.match(html, /<span class="status-pill attention-reason" style="background:var\(--badge-red-bg\)[^"]*">Deleted today/);
  assert.ok(html.includes("1 case has no owner") && html.includes("1 public report will be deleted within 3 days"));
});

// ---- The CSS ----------------------------------------------------------------------------------------------

const css = source("../app/globals.css").replace(/\/\*[\s\S]*?\*\//g, "");
/** The declarations of every rule naming exactly this selector (media queries' inner rules too). */
function ruleBodies(selector) {
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter((m) => m[1].split(",").map((s) => s.trim().replace(/\s+/g, " ")).includes(selector))
    .map((m) => m[2]);
}
const decl = (bodies, prop) => {
  for (const b of bodies) {
    const m = b.match(new RegExp(`(?:^|;|\\s)${prop}\\s*:\\s*([^;]+)`));
    if (m) return m[1].trim();
  }
  return null;
};

await check("CSS: the plate's link covers its row (the row positioned, the link's ::after over it)", () => {
  assert.equal(decl(ruleBodies(".attention-row"), "position"), "relative");
  const cover = ruleBodies(".attention-row-main::after");
  assert.equal(decl(cover, "position"), "absolute");
  assert.equal(decl(cover, "inset"), "0");
  assert.equal(decl(cover, "content"), '""');
  assert.ok(decl(ruleBodies(".attention-row-main:focus-visible::after"), "outline"), "a focus ring round the row");
});

await check("CSS: the reason links sit above that cover, with a focus ring of their own", () => {
  const above = ruleBodies(".attention-reasons > a.attention-reason");
  assert.equal(decl(above, "position"), "relative");
  assert.ok(Number(decl(above, "z-index")) >= 1, "z-index 1 or more");
  assert.ok(decl(ruleBodies(".attention-reasons > a.attention-reason:focus-visible"), "outline"));
});

await check("CSS: the row, the plate's link and the reasons wrap; no reason is held on one line", () => {
  assert.equal(decl(ruleBodies(".attention-row"), "flex-wrap"), "wrap");
  assert.equal(decl(ruleBodies(".attention-row-main"), "flex-wrap"), "wrap");
  assert.equal(decl(ruleBodies(".attention-row-main"), "min-width"), "0");
  assert.equal(decl(ruleBodies(".attention-reasons"), "flex-wrap"), "wrap");
  for (const sel of [".attention-reasons > .attention-reason", ".attention-reasons > a.attention-reason", ".attention-reason"]) {
    assert.notEqual(decl(ruleBodies(sel), "white-space"), "nowrap", sel);
  }
  assert.ok(!/attention-reason[^>]*white-space:nowrap/.test(html), "no nowrap on a pill");
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL NEEDS ATTENTION CHECKS PASSED");
