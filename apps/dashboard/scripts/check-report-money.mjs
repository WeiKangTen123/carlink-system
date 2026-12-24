#!/usr/bin/env node
/**
 * Report money on the case page, the dashboard's part of the QA report
 * batch (plans/2026-12-20-qa/findings.md #3-#5, #11). The API's, the PDF's
 * and the workbook's side: apps/bot-service/scripts/test_report_money.py and
 * test_same_numbers.py.
 *
 *   QA-G4-2  A W/shop Est. typed with three decimals ("33.333") is taken to
 *            the cent, half a cent up, as the save stores it and the PDF
 *            prints it (lib/annexRows.ts toCents, parseAmount); the
 *            Summary and the letter add up each line to the cent (sumRows).
 *   QA-G4-5  A line's adjusted cost rounds a half cent up, as by hand:
 *            128.70 at 15% is 109.40, not 109.39 (annexAdjustedCost) -- the
 *            API's rule (synthesize_annexes.adjusted_cost).
 *   QA-G4-4  The Summary and the letter show each figure as the PDF does
 *            (summaryFigures): a case whose only figure is an allowed towing
 *            line has an adjusted total and "(not yet assessed)" for the
 *            estimate -- not "S$0.00" and not "(not yet priced)".
 *   QA-G4-8  Money labels (L1): S$ before every figure shown on its own
 *            (priceText), "(S$)" in the price-history CSV, no "RM" read as
 *            a price; the report's own tables keep "($)" in their heads, as
 *            the PDF and the workbook print them.
 *
 *   node apps/dashboard/scripts/check-report-money.mjs
 *
 * Unit checks on the helpers (made-up figures only), then static checks on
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
// The app's own imports name no extension ("./pastReports").
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const AR = await import("../lib/annexRows.ts");
const P = await import("../lib/prices.ts");

const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "");

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${err.message}`);
  }
}

/** By hand, in whole numbers: `cents` at `pct`% off, half a cent up. */
function byHand(cents, pct) {
  const product = cents * (100 - pct); // hundredths of a cent
  return Math.floor((2 * product + 100) / 200) / 100;
}

// ---- QA-G4-2: to the cent ---------------------------------------------------------------------

check("toCents: to the cent, half a cent up, from the digits as typed", () => {
  const cases = [
    [33.333, 33.33], [1.005, 1.01], [2.675, 2.68], [109.395, 109.4], [0.005, 0.01], [0.004, 0],
    [1250.5, 1250.5], [99.999, 100], [-1.005, -1.01], [0, 0], [null, 0], [undefined, 0], [Number.NaN, 0],
    [Number.POSITIVE_INFINITY, 0], [1e-7, 0], [12345678.125, 12345678.13],
  ];
  for (const [value, want] of cases) assert.equal(AR.toCents(value), want, String(value));
});

check('parseAmount: "33.333" is 33.33 (the input stores what the PDF prints)', () => {
  assert.equal(AR.parseAmount("33.333"), 33.33);
  assert.equal(AR.parseAmount("1.005"), 1.01);
  assert.equal(AR.parseAmount("S$1,250.505"), 1250.51);
  assert.equal(AR.parseAmount("12"), 12);
  for (const bad of ["", "abc", "-5", "0"]) assert.equal(AR.parseAmount(bad), 0, bad);
});

check("a line's adjusted cost is worked from the estimate as printed: 33.333 at 20% is 26.66 (33.33 x 0.8)", () => {
  assert.equal(AR.annexAdjustedCost({ workshop_est: 33.333, discount_pct: 0.2, is_net_item: false }), 26.66);
});

check("sumRows adds each line to the cent: three lines of 33.333 are 99.99, as the PDF's total", () => {
  const row = { workshop_est: 33.333, adjusted_cost: 26.667 };
  assert.deepEqual(AR.sumRows([row, row, row]), { est: 99.99, adj: 80.01 });
});

// ---- QA-G4-5: half a cent up ------------------------------------------------------------------

check("half cents round up: 128.70 / 250.10 at 15%, 18.15 at 30%, 24.45 / 2.45 at 10%", () => {
  const cases = [[128.7, 0.15, 109.4], [250.1, 0.15, 212.59], [18.15, 0.3, 12.71], [24.45, 0.1, 22.01], [2.45, 0.1, 2.21]];
  for (const [est, disc, want] of cases) {
    assert.equal(AR.annexAdjustedCost({ workshop_est: est, discount_pct: disc, is_net_item: false }), want, `${est} at ${disc}`);
  }
});

check("every estimate 0.01-999.99 at every rate the page offers: the same as by hand", () => {
  const misses = [];
  for (const [disc] of AR.DISCOUNT_OPTIONS) {
    const pct = Math.round(disc * 100);
    for (let c = 1; c < 100_000; c += 1) {
      const got = AR.annexAdjustedCost({ workshop_est: c / 100, discount_pct: disc, is_net_item: false });
      const want = byHand(c, pct);
      if (got !== want && misses.length < 5) misses.push(`${c / 100} at ${pct}%: ${got} vs ${want}`);
    }
  }
  assert.deepEqual(misses, []);
});

check("a S/Nett line has no discount; an unpriced line is 0", () => {
  assert.equal(AR.annexAdjustedCost({ workshop_est: 45.6, discount_pct: 0.2, is_net_item: true }), 45.6);
  assert.equal(AR.annexAdjustedCost({ workshop_est: 0, discount_pct: 0.2, is_net_item: false }), 0);
  assert.equal(AR.annexAdjustedCost({ workshop_est: 380, discount_pct: 1, is_net_item: false }), 0);
});

// ---- QA-G4-4: what the Summary and the letter show -------------------------------------------

check("towing only (labour adjusted 150, nothing quoted): the total's adjusted cost on its own, no estimate", () => {
  const s = AR.summaryFigures({ est: 0, adj: 0 }, { est: 0, adj: 150 });
  assert.deepEqual(s, { parts: { est: null, adj: null }, labour: { est: null, adj: 150 }, total: { est: null, adj: 150 } });
});

check("towing beside priced parts: the labour's adjusted cost shows, the total adds up (800 / 640 + 150 = 790)", () => {
  const s = AR.summaryFigures({ est: 800, adj: 640 }, { est: 0, adj: 150 });
  assert.deepEqual(s, { parts: { est: 800, adj: 640 }, labour: { est: null, adj: 150 }, total: { est: 800, adj: 790 } });
});

check("nothing priced: every figure blank; disallowed in full: the adjusted 0 beside its estimate", () => {
  assert.deepEqual(AR.summaryFigures({ est: 0, adj: 0 }, { est: 0, adj: 0 }), {
    parts: { est: null, adj: null }, labour: { est: null, adj: null }, total: { est: null, adj: null },
  });
  assert.deepEqual(AR.summaryFigures({ est: 380, adj: 0 }, { est: 120, adj: 0 }), {
    parts: { est: 380, adj: 0 }, labour: { est: 120, adj: null }, total: { est: 500, adj: 0 },
  });
});

check('the letter says "(not yet assessed)", the PDF\'s words', () => {
  assert.equal(AR.NOT_ASSESSED, "(not yet assessed)");
  const tab = code("../components/AnnexCTab.tsx");
  assert.doesNotMatch(tab, /not yet priced/);
  assert.match(tab, /const letterTotal = summaryFigures\(sumRows\(store\.annexABaseline\), sumRows\(store\.annexBBaseline\)\)\.total;/);
  assert.match(tab, /letterTotal\.est != null \? <Var>\{formatSgd\(letterTotal\.est\)\}<\/Var> : <Missing>\{NOT_ASSESSED\}<\/Missing>/);
  assert.match(tab, /letterTotal\.adj != null \? <Var>\{formatSgd\(letterTotal\.adj\)\}<\/Var> : <Missing>\{NOT_ASSESSED\}<\/Missing>/);
});

check("the Annex B tab's Summary shows each figure by the same rules", () => {
  const tab = code("../components/AnnexBTab.tsx");
  assert.match(tab, /const summary = summaryFigures\(sumRows\(store\.annexABaseline\), sumRows\(store\.annexBBaseline\)\);/);
  for (const key of ["parts", "labour", "total"]) {
    for (const col of ["est", "adj"]) assert.match(tab, new RegExp(`\\{cell\\(summary\\.${key}\\.${col}\\)\\}`), `${key}.${col}`);
  }
});

// ---- QA-G4-8: money labels (L1) ---------------------------------------------------------------

check('priceText: S$ before every figure ("S$400", "S$1,250.50")', () => {
  assert.equal(P.priceText(400), "S$400");
  assert.equal(P.priceText(1250.5), "S$1,250.50");
});

check('parseUnitPrice: "RM 80" is no price (all money is S$), "S$80" and "$80" are 80', () => {
  assert.equal(P.parseUnitPrice("RM 80"), null);
  assert.equal(P.parseUnitPrice("rm80"), null);
  assert.equal(P.parseUnitPrice("S$80"), 80);
  assert.equal(P.parseUnitPrice("$80"), 80);
});

check('the price-history CSV says "(S$)", never "(SGD)"', () => {
  const tab = code("../app/knowledge/PartsHistoryTab.tsx");
  assert.doesNotMatch(tab, /\(SGD\)/);
  assert.match(tab, /"Usual unit price \(S\$\)", "Lowest \(S\$\)", "Highest \(S\$\)"/);
});

check("no screen writes a bare $ before a figure (only S$)", () => {
  const files = [
    "../lib/prices.ts", "../lib/pastReports.ts", "../components/AnnexATab.tsx", "../components/AnnexBTab.tsx",
    "../components/AnnexCTab.tsx", "../app/settings/MyPricesClient.tsx", "../app/knowledge/AllUserPricesTab.tsx",
    "../app/knowledge/PartsHistoryTab.tsx",
  ];
  const bare = [];
  for (const f of files) {
    for (const m of code(f).matchAll(/(?<![S\\])\$(?=\$\{|\d)/g)) bare.push(`${f} at ${m.index}`);
  }
  assert.deepEqual(bare, []);
});

check('the report\'s tables on screen keep "($)" in their heads, as the PDF and the workbook print them', () => {
  const a = code("../components/AnnexATab.tsx");
  const b = code("../components/AnnexBTab.tsx");
  assert.match(a, /W\/shop Est\. \(\$\)/);
  assert.match(a, /Adjusted Cost \(\$\)/);
  assert.equal((b.match(/Workshop Est\. \(\$\)/g) || []).length, 2);
  assert.equal((b.match(/Adjusted Cost \(\$\)/g) || []).length, 2);
});

// ---- review round 1 of PR #149 ----------------------------------------------------------------

check("L2: the Annex A tab's own total adds each line to the cent (an old draft's 3 x 33.333 is 99.99, as the Summary)", () => {
  const tab = code("../components/AnnexATab.tsx");
  assert.match(tab, /est: toCents\(annexAItems\.reduce\(\(acc, it\) => acc \+ toCents\(it\.workshop_est \|\| 0\), 0\)\)/);
  assert.match(tab, /adj: toCents\(annexAItems\.reduce\(\(acc, it\) => acc \+ toCents\(rowAdjusted\(it\)\), 0\)\)/);
});

check("L3: an old draft's lump sum of 1234.567 is no unsaved change (compared in cents)", () => {
  const state = code("../lib/caseState.ts");
  assert.match(state, /const lumpSaved = s\.annexCBaseline\.agreed_lump_sum == null \? null : toCents\(s\.annexCBaseline\.agreed_lump_sum\);/);
  assert.match(state, /return lumpValue !== lumpSaved \|\|/);
  // What the comparison sees on open: the text shown for the stored figure, read back, against it in cents.
  assert.equal(AR.parseAmount(String(1234.567)), AR.toCents(1234.567));
});

check('L4: a refused price says why ("in S$", "RM isn\'t accepted"), on My prices and "Use for everyone"', () => {
  assert.match(P.PRICE_REFUSED, /in S\$/);
  assert.match(P.PRICE_REFUSED, /RM isn't accepted/);
  assert.equal(P.promoteBody({ unit_price: 400 }, "RM 80", "").error, P.PROMOTE_PRICE_REFUSED);
  assert.match(P.PROMOTE_PRICE_REFUSED, /in S\$/);
  assert.match(P.PROMOTE_PRICE_REFUSED, /RM isn't accepted/);
  const page = code("../app/settings/MyPricesClient.tsx");
  assert.match(page, /setRowError\(\{ key, text: PRICE_REFUSED \}\)/);
});

check('L5: a price typed in My prices rounds as the Annex inputs do ("1.005" is 1.01)', () => {
  assert.equal(P.parseUnitPrice("1.005"), 1.01);
  assert.equal(P.parseUnitPrice("2.675"), 2.68);
  assert.equal(P.parseUnitPrice("1.005"), AR.parseAmount("1.005"));
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall report money checks passed");
