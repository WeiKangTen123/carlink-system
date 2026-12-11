#!/usr/bin/env node
/**
 * An empty Annex B blocks the sign-off (owner, 10 Dec 2026): Annex B with
 * no lines and no "No labour" is refused for every account, admins too,
 * like the must-haves and the unconfirmed prices. The dashboard's side:
 *   - the sign-off's 409 (lib/prices.ts signOffBlock): labour_missing alone,
 *     with must_have and prices_unconfirmed in one answer, at the top or
 *     inside detail, and from an older server (no field: nothing blocks);
 *   - lib/api.ts signOffReport: the 409 as a MustHaveError with
 *     labourMissing, its code leading as the API's does;
 *   - the review's labour_missing (lib/review.ts labourMissing);
 *   - the Overview's "Needs attention" (lib/attention.ts): "Annex B empty"
 *     on a filed case not signed off, right after "unpriced", opening the
 *     case on its Annex B tab;
 *   - from the source: the sign-off box's block, its button and guard, the
 *     Annex B tab's hint, the card's colour.
 *
 *   node apps/dashboard/scripts/check-annex-b-reminder.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files. No network,
 * no AI, no real data: made-up cases only.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

// apps/dashboard/package.json has no "type" field (Next.js owns it), so Node
// warns MODULE_TYPELESS_PACKAGE_JSON when it loads the ESM .ts files.
process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

// lib/attention.ts reads lib/api.ts, which imports React's cache and Next's
// navigation and headers: outside Next, small stand-ins (nothing here
// renders, redirects or reads a cookie).
const STUBS = {
  react: "export const cache = (fn) => fn;",
  "next/navigation": "export function redirect(to) { throw new Error('redirect ' + to); } export function unstable_rethrow() {}",
  "next/headers": "export async function cookies() { return { get: () => undefined }; } export async function headers() { return new Headers(); }",
};
// The lib files import each other the bundler's way ("./prices", no
// extension); Node needs the file name.
registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const P = await import("../lib/prices.ts");
const R = await import("../lib/review.ts");
const A = await import("../lib/attention.ts");
const API = await import("../lib/api.ts");
const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
/** The source without comments, so a check can't pass on a comment. */
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, "");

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

// ---- The sign-off's 409 ------------------------------------------------------------------------------

const MISSING = [{ label: "Workshop", keys: ["insurance_details.workshop_assigned"] }];
const LINES = [{ index: 2, wording: "Tail lamp LH", price_source: "mine", unit_price: 150 }];
const LABOUR_WORDS = "Annex B is empty: add its lines, or press No labour.";

await check("409 labour_missing alone: labour, no must-haves, no price lines", () => {
  const b = P.signOffBlock({ code: "labour_missing", labour_missing: true, missing: [], lines: [], detail: "Annex B is empty." });
  assert.deepEqual(b.codes, ["labour_missing"]);
  assert.equal(b.labour, true);
  assert.deepEqual(b.missing, []);
  assert.deepEqual(b.prices, []);
  assert.equal(P.signOffBlockMessage(b), "Annex B is empty.", "the API's own words first");
  assert.equal(P.signOffBlockMessage({ ...b, detail: null }), LABOUR_WORDS, "no detail: our sentence");
});

await check("409 code labour_missing without the flag, or the flag without the code: labour either way", () => {
  assert.equal(P.signOffBlock({ code: "labour_missing" }).labour, true);
  const flagged = P.signOffBlock({ code: "must_have", missing: MISSING, labour_missing: true });
  assert.equal(flagged.labour, true);
  assert.ok(flagged.codes.includes("labour_missing") && flagged.codes.includes("must_have"));
});

await check("409 with all three in one answer: missing, lines and labour, whichever code leads", () => {
  for (const code of ["must_have", "prices_unconfirmed", "labour_missing"]) {
    const b = P.signOffBlock({ code, missing: MISSING, lines: LINES, labour_missing: true, detail: "x" });
    assert.deepEqual(b.missing, MISSING, code);
    assert.deepEqual(b.prices, LINES, code);
    assert.equal(b.labour, true, code);
    assert.deepEqual([...b.codes].sort(), ["labour_missing", "must_have", "prices_unconfirmed"], code);
    assert.equal(
      P.signOffBlockMessage({ ...b, detail: null }),
      `1 thing before sign-off: Workshop. 1 price to confirm on Annex A. ${LABOUR_WORDS}`,
      code
    );
  }
  const pricesAndLabour = P.signOffBlock({ code: "prices_unconfirmed", missing: [], lines: LINES, labour_missing: true });
  assert.equal(P.signOffBlockMessage(pricesAndLabour), `1 price to confirm on Annex A. ${LABOUR_WORDS}`);
});

await check("409 labour_missing false, or left out (an older server): no labour block, as before", () => {
  const off = P.signOffBlock({ code: "must_have", missing: MISSING, lines: [], labour_missing: false });
  assert.equal(off.labour, false);
  assert.deepEqual(off.codes, ["must_have"]);
  assert.equal(P.signOffBlockMessage({ ...off, detail: null }), "1 thing before sign-off: Workshop.");
  const old = P.signOffBlock({ code: "prices_unconfirmed", lines: LINES });
  assert.equal(old.labour, false);
  assert.equal(P.signOffBlockMessage(old), "1 price to confirm on Annex A.");
});

await check("409 inside detail (HTTPException(detail={...})) reads the same", () => {
  const b = P.signOffBlock({ detail: { code: "labour_missing", labour_missing: true, detail: "Add Annex B first.", missing: [], lines: [] } });
  assert.equal(b.labour, true);
  assert.equal(b.detail, "Add Annex B first.");
  const both = P.signOffBlock({ detail: { code: "must_have", missing: MISSING, lines: LINES, labour_missing: true } });
  assert.equal(both.labour, true);
  assert.deepEqual(both.missing, MISSING);
  assert.deepEqual(both.prices, LINES);
});

await check("labour_missing: true on another answer (open_items, a lock) is not a sign-off block", () => {
  assert.equal(P.signOffBlock({ code: "open_items", open: 3, labour_missing: true }), null);
  assert.equal(P.signOffBlock({ detail: "Report is signed off and locked.", labour_missing: true }), null);
});

// ---- lib/api.ts signOffReport: the 409 as a MustHaveError ---------------------------------------------

/** signOffReport against a made-up 409 (no network). */
async function refusedWith(body) {
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify(body), { status: 409, headers: { "Content-Type": "application/json" } });
  try {
    await API.signOffReport("case-1", {});
  } catch (err) {
    return err;
  } finally {
    globalThis.fetch = realFetch;
  }
  throw new Error("signOffReport did not throw");
}

await check("signOffReport: 409 labour_missing alone -> MustHaveError, code labour_missing, labourMissing true", async () => {
  const err = await refusedWith({ detail: "Annex B is empty.", code: "labour_missing", missing: [], lines: [], labour_missing: true });
  assert.ok(err instanceof API.MustHaveError, err?.name);
  assert.equal(err.labourMissing, true);
  assert.equal(err.code, "labour_missing");
  assert.equal(err.message, "Annex B is empty.");
  assert.deepEqual(err.missing, []);
  assert.deepEqual(err.unconfirmedPrices, []);
});

await check("signOffReport: the code leads must_have, then prices_unconfirmed, then labour_missing", async () => {
  const all = await refusedWith({ detail: { code: "must_have", missing: MISSING, lines: LINES, labour_missing: true } });
  assert.equal(all.code, "must_have");
  assert.equal(all.labourMissing, true);
  const pricesFirst = await refusedWith({ code: "prices_unconfirmed", missing: [], lines: LINES, labour_missing: true });
  assert.equal(pricesFirst.code, "prices_unconfirmed");
  assert.equal(pricesFirst.labourMissing, true);
  const older = await refusedWith({ code: "must_have", missing: MISSING });
  assert.equal(older.code, "must_have");
  assert.equal(older.labourMissing, false, "an older server: no labour block");
});

// ---- The review --------------------------------------------------------------------------------------

await check("review.labour_missing: true blocks; false, absent or no review does not", () => {
  assert.equal(R.labourMissing({ labour_missing: true }), true);
  assert.equal(R.labourMissing({ labour_missing: false }), false);
  assert.equal(R.labourMissing({}), false, "an older API");
  assert.equal(R.labourMissing(null), false);
  assert.equal(R.labourMissing(undefined), false);
});

// ---- The Overview's "Needs attention" ----------------------------------------------------------------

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
    owner: { id: "u1", username: "tester", name: "Test User" },
    report_id: "CL 00001",
    unpriced_rows: 0,
    needs_you: 0,
    ...over,
  };
}
const kinds = (r) => A.reasonsFor(r, NOW).map((x) => x.kind);

await check("Needs attention: a filed open case with annex_b_empty is listed, worded, opening on Annex B", () => {
  assert.deepEqual(kinds(summary()), [], "the base case lists nothing");
  const reasons = A.reasonsFor(summary({ annex_b_empty: true }), NOW);
  assert.deepEqual(reasons, [{ kind: "labour_missing", text: "Annex B empty: add labour or press No labour" }]);
  const [item] = A.attentionFor([summary({ annex_b_empty: true })], { now: NOW });
  assert.equal(item.href, "/reports/case-1?tab=annexB");
  assert.equal(item.action, "Open");
});

await check("Needs attention: signed off, a draft, false or absent (an older API) -> no Annex B reason", () => {
  for (const status of ["signed off", "certified", "signed"]) {
    assert.deepEqual(kinds(summary({ status, annex_b_empty: true })), [], status);
  }
  assert.ok(!kinds(summary({ status: "intake", annex_b_empty: true })).includes("labour_missing"), "a draft");
  assert.deepEqual(kinds(summary({ annex_b_empty: false })), []);
  assert.deepEqual(kinds(summary({ annex_b_empty: undefined })), []);
  assert.deepEqual(kinds(summary({ annex_b_empty: "yes" })), [], "only a real true counts");
});

await check("Needs attention: Annex B empty comes right after unpriced, before the Our Ref and Needs you", () => {
  const ks = A.REASON_KINDS;
  assert.equal(ks.indexOf("labour_missing"), ks.indexOf("unpriced") + 1);
  const r = summary({ annex_b_empty: true, unpriced_rows: 2, report_id: null, needs_you: 1, reopened: true });
  assert.deepEqual(kinds(r), ["reopened", "unpriced", "labour_missing", "no_our_ref", "needs_you"]);
  // Unpriced leads: the case opens on Annex A; Annex B empty alone opens Annex B.
  const [both] = A.attentionFor([summary({ annex_b_empty: true, unpriced_rows: 1 })], { now: NOW });
  assert.equal(both.href, "/reports/case-1?tab=annexA");
  const sorted = A.attentionFor(
    [summary({ id: "b", annex_b_empty: true }), summary({ id: "a", report_id: null }), summary({ id: "c", unpriced_rows: 1 })],
    { now: NOW }
  ).map((i) => i.report.id);
  assert.deepEqual(sorted, ["c", "b", "a"]);
});

// ---- The screens (from the source) ----------------------------------------------------------------------

await check("sign-off box: the Annex B block after the price lines, blocking the button and the early guard", () => {
  const tsx = code("../components/AnnexCTab.tsx");
  const prices = tsx.indexOf("<PricesToConfirmList");
  const labour = tsx.indexOf("<AnnexBEmptyBox reportId");
  assert.ok(prices > 0 && labour > prices, "AnnexBEmptyBox comes after PricesToConfirmList");
  assert.match(tsx, /\{annexBEmpty && !signOffLocked && <AnnexBEmptyBox reportId=\{report\.id\} unsaved=\{store\.dirty\.annexB\} onOpenTab=\{onOpenTab\} \/>\}/);
  assert.match(tsx, /const annexBEmpty = !isSignedOff && \(refusedLabourMissing \?\? labourMissing\(report\.review\)\)/);
  assert.match(tsx, /refusedLabour\.base === report\.review/, "kept against the review it was refused under");
  assert.match(tsx, /missing\.length > 0 \|\| pricesToConfirm\.length > 0 \|\| annexBEmpty\)\)/, "the button's disabled condition");
  assert.match(tsx, /if \(!saveFirst && annexBEmpty\) \{\s*setSignOffError\("Not signed off: Annex B is empty \(above\)\."\);\s*return;/);
  assert.match(tsx, /annexBEmpty \? "add the Annex B lines, or press No labour there" : ""/, "in the button's First: list");
  assert.match(tsx, /setRefusedLabour\(\{ base: report\.review, missing: res\.labourMissing === true \}\)/);
  assert.match(tsx, /onOpenTab\("annexB"\)/);
  assert.match(tsx, /href=\{`\/reports\/\$\{reportId\}\?tab=annexB`\}/, "the fallback address");
  const raw = source("../components/AnnexCTab.tsx");
  assert.ok(raw.includes("Add the labour and spray-painting lines, or press No labour there if this case has none. Every account needs this before signing off, admins too."));
  assert.ok(raw.includes(">\n          Go to Annex B\n") || raw.includes(">\r\n          Go to Annex B\r\n"), "the Go to Annex B link");
});

await check("Annex B tab: the hint beside No labour while the table is empty", () => {
  const tsx = code("../components/AnnexBTab.tsx");
  const button = tsx.indexOf('{naBusy ? "Saving…" : "No labour"}');
  const hint = tsx.indexOf("Needed before sign-off: add the lines, or press No labour.");
  const naBranch = tsx.indexOf('<ReviewBadge state="na"');
  assert.ok(button > 0 && hint > button && hint < naBranch, "in the needs branch, after the No labour button");
});

await check("Needs attention card: Annex B empty is amber (can't be signed off as it stands)", () => {
  assert.match(code("../components/NeedsAttentionCard.tsx"), /\n\s*labour_missing: AMBER,/);
  assert.match(code("../lib/attention.ts"), /\n\s*labour_missing: "annexB",/);
});

await check("lib/api.ts and actions.ts: the flag from the 409 to the sign-off box", () => {
  assert.match(code("../lib/api.ts"), /annex_b_empty\?: boolean;/);
  assert.match(code("../lib/review.ts"), /labour_missing\?: boolean;/);
  assert.match(code("../app/reports/actions.ts"), /labourMissing: err\.labourMissing \}/);
  assert.match(code("../app/reports/actions.ts"), /labourMissing\?: boolean;/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL ANNEX B REMINDER CHECKS PASSED");
