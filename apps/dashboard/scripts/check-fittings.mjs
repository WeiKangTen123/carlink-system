#!/usr/bin/env node
/**
 * Checks step 4A's pure parts (plans/2026-11-23-report-and-parts P-parts
 * section 4: P-S1 "Fittings to renew", P-S2 "Paste lines", P-S3 quick
 * conditions), lib/fittings.ts, with made-up lines:
 *   - the paste parser: "x6", "x 6", "×6", bullets and numbering, blank
 *     lines counted, the 50-line cap, a bad qty -- and that its patterns and
 *     limits are the server's (bot-service app/parts/fittings.py);
 *   - a part's fitting lines on a filed case's Annex A (never its main line,
 *     a stale one or another part's), the ticked list and the checklist
 *     (ticked first, offers once, the kit lines, a line unticked just now);
 *   - what is sent: an intake item's picks, a part's lines, a pasted line;
 *   - the type-ahead (the 3A matcher), without a line already ticked;
 *   - P-S3: Necessary and Serviceable one click away, in the dashboard's
 *     list and the server's;
 *   - from the source, the wiring the pure parts can't show (no price in
 *     the checklist, long names wrap, the Review step's row lookup).
 *
 *   node apps/dashboard/scripts/check-fittings.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files.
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

const F = await import("../lib/fittings.ts");
const R = await import("../lib/reviewChecks.ts");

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
const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const PY = read("../../bot-service/app/parts/fittings.py");

// ---------------------------------------------------------------- paste

check("paste: qty forms, a bullet and numbering go, blank lines counted, a name with digits kept", () => {
  const got = F.parsePaste(
    "Tail lamp clips x6\n\n  Rear bumper clips x 10 \nBoot lid emblem ×2\nDoor trim clips X4\nGrille clips×3\n- Bonnet insulator clips\n3. Rear windscreen sealant\nBox6\n"
  );
  assert.deepEqual(
    got.map((p) => [p.line, p.name, p.qty, p.error ?? null]),
    [
      [1, "Tail lamp clips", 6, null],
      [3, "Rear bumper clips", 10, null],
      [4, "Boot lid emblem", 2, null],
      [5, "Door trim clips", 4, null],
      [6, "Grille clips", 3, null],
      [7, "Bonnet insulator clips", 1, null],
      [8, "Rear windscreen sealant", 1, null],
      [9, "Box6", 1, null],
    ]
  );
});
check("paste: a qty of 0 or over 999, a qty with no name; 2.5 taken; Windows line ends", () => {
  const got = F.parsePaste("Clips x0\r\nClips x1000\r\nx6\r\nClips x 2.5");
  assert.deepEqual(got.map((p) => p.error ?? null), ["qty", "qty", "empty", null]);
  assert.equal(got[3].qty, 2.5);
});
check("paste: the first 50 non-blank lines, the rest over the cap", () => {
  const got = F.parsePaste(Array.from({ length: 55 }, (_, i) => `Clip kind ${String.fromCharCode(65 + (i % 26))}`).join("\n\n"));
  assert.equal(got.length, 55);
  assert.equal(got.filter((p) => p.error === "over_limit").length, 5);
  assert.ok(got.slice(0, 50).every((p) => !p.error));
  assert.equal(got[1].line, 3, "blank lines counted in the numbering");
});
check("review-4a L9: a qty with 3 decimals is a qty problem; a lone x is no part (as the server)", () => {
  const got = F.parsePaste("Rear bumper clips x 2.555\nx\nTail lamp clips x 2.25\nO2 sensor clip");
  assert.deepEqual(got.map((p) => [p.name, p.qty, p.error ?? null]), [
    ["Rear bumper clips", 2.555, "qty"], ["x", 1, "short"], ["Tail lamp clips", 2.25, null], ["O2 sensor clip", 1, null],
  ]);
  assert.ok(F.PASTE_REASONS.qty.includes("2 decimals") && F.PASTE_REASONS.short.includes("2 letters"));
  assert.ok(PY.includes(F.PASTE_REASONS.short));
});
check("paste: the same patterns and limits as the server's (app/parts/fittings.py)", () => {
  const src = (name) => {
    const m = new RegExp(`^${name} = re\\.compile\\(r"(.*)"\\)$`, "m").exec(PY);
    assert.ok(m, `${name} in fittings.py`);
    return m[1];
  };
  const ts = read("../lib/fittings.ts");
  const js = (name) => {
    const m = new RegExp(`^const ${name} = /(.*)/;$`, "m").exec(ts);
    assert.ok(m, `${name} in lib/fittings.ts`);
    return m[1];
  };
  assert.equal(js("QTY_TAIL"), src("_QTY_TAIL"));
  assert.equal(js("BULLET"), src("_BULLET"));
  const num = (name) => Number(new RegExp(`^${name} = (\\d+)$`, "m").exec(PY)?.[1]);
  assert.equal(F.MAX_PASTE_LINES, num("MAX_PASTE_LINES"));
  assert.equal(F.MAX_PASTE_CHARS, num("MAX_PASTE_CHARS"));
  assert.equal(F.MAX_FITTINGS, num("MAX_PICKS"));
  assert.equal(F.FITTING_MAX_QTY, num("MAX_QTY"));
  const schema = read("../../bot-service/app/reports/schema.py");
  assert.equal(F.FITTING_NAME_MAX, Number(/^FITTING_NAME_MAX = (\d+)$/m.exec(schema)?.[1]));
});
check("qtyOf: more than 0, at most 999, two decimals; anything else null", () => {
  assert.deepEqual(["6", " 10 ", "2.555", 999, "0", "-1", "1000", "abc", "", null].map(F.qtyOf), [6, 10, 2.56, 999, null, null, null, null, null, null]);
});
check("a pasted line: the person's, unpriced, no part; Necessary and S/Nett unless changed", () => {
  const [c] = F.pasteChoices([{ line: 2, name: "Rear bumper clips", qty: 10 }]);
  assert.equal(c.condition, "Necessary");
  assert.equal(c.nett, true);
  const line = F.pastedAnnexLine(c);
  assert.equal(line.origin, "typed");
  assert.equal(line.source_part, null);
  assert.equal(line.is_net_item, true);
  assert.equal(line.discount_pct, 0);
  assert.equal(line.workshop_est, 0);
  assert.equal(line.kind, undefined, "a pasted line has no part, so no fitting kind");
  const list = F.pastedAnnexLine({ ...c, nett: false, condition: "Serviceable" });
  assert.equal(list.discount_pct, 0.2);
  assert.equal(list.condition, "Serviceable");
});
check("pasted lines already on the table, or twice in the paste: added once", () => {
  const got = F.newPastedLines(
    F.pasteChoices([
      { line: 1, name: "Rear bumper clips", qty: 1 },
      { line: 2, name: "Tail lamp gasket", qty: 1 },
      { line: 3, name: "tail lamp  gasket.", qty: 2 },
    ]),
    ["REAR BUMPER CLIPS"]
  );
  assert.deepEqual(got.map((c) => c.line), [2]);
});

// ---------------------------------------------------------------- the part

const row = (over) => ({
  item_no: "1.0", part_name: "x", condition: "", action: "", qty: 1, workshop_est: 0, discount_pct: 0.2,
  adjusted_cost: 0, is_net_item: false, origin: "typed", source_part: "Rear Bumper", stale: false, ...over,
});
const ANNEX = [
  row({ part_name: "Rear bumper fascia", main: true, condition: "Necessary" }),
  row({ part_name: "Rear bumper clips", kind: "fitting", condition: "Necessary", qty: 8, is_net_item: true, line_id: "a1" }),
  row({ part_name: "Rear bumper side retainer", origin: "history", condition: "Serviceable", workshop_est: 30, line_id: "a2" }),
  row({ part_name: "Rear bumper lower garnish", origin: "history", condition: "" }),
  row({ part_name: "Old clips", kind: "fitting", stale: true }),
  row({ part_name: "Tail lamp gasket LH", kind: "fitting", source_part: "Left Tail Lamp" }),
  row({ part_name: "Hand line", source_part: null, kind: "fitting" }),
];
check("a filed part's fitting lines: kind fitting or a fitting condition; never its main line, a stale one or another part's", () => {
  assert.deepEqual(ANNEX.filter((r) => F.isFittingLine(r, "rear  bumper")).map((r) => r.part_name), ["Rear bumper clips", "Rear bumper side retainer"]);
  const t = F.tickedFromAnnex(ANNEX, "Rear Bumper");
  assert.deepEqual(t, [
    { name: "Rear bumper clips", qty: 8, condition: "Necessary", nett: true, component_key: null, line_id: "a1", priced: false },
    { name: "Rear bumper side retainer", qty: 1, condition: "Serviceable", nett: false, component_key: null, line_id: "a2", priced: true },
  ]);
});
check("review-4a H1: 3B's fitting line from before 4A (no kind, a component's key) is a fitting; a component's main line isn't", () => {
  assert.equal(F.isFittingLine(row({ part_name: "Side bracket", component_key: "side-bracket", main: false, condition: "" }), "Rear Bumper"), true);
  assert.equal(F.isFittingLine(row({ part_name: "Rear spoiler", component_key: "rear-spoiler", main: true }), "Rear Bumper"), false);
});
check("a damage item's source_part and what is asked (an Other by its name; an unconfirmed side)", () => {
  assert.equal(F.sourceOf({ part: "Other / Not Listed", other_part_name: "  Rear  air vent " }), "Other / Not Listed: Rear air vent");
  assert.equal(F.sourceOf({ part: "Rear Bumper", other_part_name: "ignored" }), "Rear Bumper");
  assert.deepEqual(F.askedOf({ part: "Left Tail Lamp", side_inferred: true, human_verified: false }), { part: "Left Tail Lamp", other_part_name: null, unsided: true });
  assert.deepEqual(F.askedOf({ part: "Left Tail Lamp", side_inferred: true, human_verified: true }).unsided, false);
  assert.ok(F.samePart("Other / Not Listed: Rear air vent", "other / not listed:  rear air VENT"));
  assert.ok(!F.samePart("", ""));
});
const OFFERS = [
  { name: "Rear bumper clips", qty: 10, condition: "Necessary", nett: true, source: "past", cases: 3, kit: true },
  { name: "Rear bumper stay", qty: 2, condition: "Necessary", nett: false, source: "past", cases: 1, kit: true },
  { name: "Rear bumper upper retainer", qty: 1, condition: "Necessary", nett: true, source: "generic" },
];
check("the checklist: ticked first (with the offer's cases), then the offers once, then a line unticked just now", () => {
  const ticked = [{ name: "rear bumper clips", qty: 12, condition: "Serviceable", nett: true }, { name: "Spacer", qty: 2, condition: "Necessary", nett: true }];
  const rows = F.checklistRows(ticked, OFFERS, [{ name: "Old seal", qty: 1, condition: "Necessary", nett: true }]);
  assert.deepEqual(rows.map((r) => [r.name, r.ticked, r.source, r.qty, r.kit ?? false]), [
    ["rear bumper clips", true, "past", 12, false],
    ["Spacer", true, "mine", 2, false],
    ["Rear bumper stay", false, "past", 2, true],
    ["Rear bumper upper retainer", false, "generic", 1, false],
    ["Old seal", false, "mine", 1, false],
  ]);
  assert.equal(rows[0].cases, 3);
  assert.equal(F.headerCount(rows), "2 usual · 1 at filing · 2 ticked");
});
check("tick, untick, change; never more than 30", () => {
  const rows = F.checklistRows([], OFFERS);
  let t = F.withTick([], rows[2], true);
  assert.deepEqual(t, [{ name: "Rear bumper upper retainer", qty: 1, condition: "Necessary", nett: true, component_key: null }]);
  t = F.withValues(t, rows[2].key, { qty: 4, condition: "Serviceable", nett: false });
  assert.deepEqual([t[0].qty, t[0].condition, t[0].nett], [4, "Serviceable", false]);
  assert.deepEqual(F.withTick(t, rows[2], false), []);
  const full = Array.from({ length: 30 }, (_, i) => ({ name: `Clip ${String.fromCharCode(65 + (i % 26))}${i >= 26 ? "x" : ""}`, qty: 1, condition: "Necessary", nett: true }));
  assert.equal(F.withTick(full, rows[0], true), full);
});
check("what is sent: an intake item's picks; a filed part's lines (with their ids)", () => {
  const t = [
    { name: "Rear bumper clips", qty: 8, condition: "Necessary", nett: true, line_id: "a1", priced: false, component_key: null },
    { name: "Spacer", qty: 2, condition: "Serviceable", nett: false, component_key: "c-1234567890abcdef" },
  ];
  assert.deepEqual(F.picksOf(t), [
    { name: "Rear bumper clips", qty: 8, condition: "Necessary", nett: true },
    { name: "Spacer", qty: 2, condition: "Serviceable", nett: false, component_key: "c-1234567890abcdef" },
  ]);
  assert.deepEqual(F.linesOf(t)[0], { name: "Rear bumper clips", qty: 8, condition: "Necessary", nett: true, line_id: "a1" });
  assert.deepEqual(F.tickedFromPicks([{ name: "Spacer", qty: 0, condition: "odd", nett: false }]), [
    { name: "Spacer", qty: 1, condition: "Necessary", nett: false, component_key: null },
  ]);
});
check("type-ahead: the 3A matcher over the offers and the library's fittings, without a line already ticked", () => {
  const entries = F.fittingEntries(OFFERS, [
    { key: "w1", name: "Rear bumper clip retainer", aliases: ["bumper fastener"], component_key: "c-00000000000000aa" },
    { key: "w2", name: "Rear bumper clips" },
  ]);
  assert.equal(entries.filter((e) => e.name === "Rear bumper clips").length, 1, "each wording once");
  const hits = F.searchFittings(entries, "bumper cli", [{ name: "Rear bumper clips", qty: 1, condition: "Necessary", nett: true }]);
  assert.deepEqual(hits.map((h) => h.name), ["Rear bumper clip retainer"]);
  assert.equal(hits[0].componentKey, "c-00000000000000aa");
  assert.deepEqual(F.searchFittings(entries, "fastener", []).map((h) => h.name), ["Rear bumper clip retainer"]);
  assert.deepEqual(F.searchFittings(entries, "", []), []);
});

// ---------------------------------------------------------------- P-S3

check("P-S3: Necessary and Serviceable one click away (dashboard and server lists)", () => {
  assert.deepEqual([...R.QUICK_WHOLE_CONDITIONS], ["Necessary", "Serviceable"]);
  const quick = R.quickConditions(["Bent", "Cracked"]);
  assert.ok(quick.includes("Necessary") && quick.includes("Serviceable"));
  const tax = read("../../bot-service/app/reports/taxonomy.py");
  const common = /^FIRM_CONDITION_COMMON: list\[str\] = \[([\s\S]*?)\]/m.exec(tax)?.[1] ?? "";
  assert.ok(common.includes('"Necessary"') && common.includes('"Serviceable"'), "taxonomy.FIRM_CONDITION_COMMON");
  const api = read("../lib/api.ts");
  const fallback = /FALLBACK_CONDITION_COMMON: readonly string\[\] = \[([\s\S]*?)\];/.exec(api)?.[1] ?? "";
  assert.ok(fallback.includes('"Necessary"') && fallback.includes('"Serviceable"'), "lib/api FALLBACK_CONDITION_COMMON");
});

// ---------------------------------------------------------------- the wiring

check("wiring: the checklist under each part (Review step, tab 1), Paste lines on Annex A", () => {
  const review = read("../components/intake/ReviewStep.tsx");
  assert.ok(review.includes("<FittingsChecklist") && review.includes("picksOf(next)"));
  assert.ok(review.includes(':scope > tr[data-row-key]'), "the check before filing finds rows by their key, not every <tr>");
  const tab1 = read("../components/DetectedPartsTable.tsx");
  assert.ok(tab1.includes("<FittingsChecklist") && tab1.includes("saveFittingLinesAction"));
  const annex = read("../components/AnnexATab.tsx");
  assert.ok(annex.includes("<PasteLinesPanel") && annex.includes("handleAddPastedLines"));
});
check("review-4a L1: ticks filing couldn't place are shown on Annex A, ready in Paste lines", () => {
  assert.equal(F.notAddedPaste([{ part: "Rear Bumper", name: "Rear bumper clips", qty: 8 }, { part: "Rear Bumper", name: " Retainer ", qty: 1 }]), "Rear bumper clips x8\nRetainer");
  assert.equal(F.notAddedPaste(null), "");
  const parsed = F.parsePaste(F.notAddedPaste([{ part: "x", name: "Rear bumper clips", qty: 8 }]));
  assert.deepEqual(parsed.map((p) => [p.name, p.qty]), [["Rear bumper clips", 8]]);
  const annex = read("../components/AnnexATab.tsx");
  assert.ok(annex.includes("fittings_not_added") && annex.includes("initialText={notAddedPaste(notAdded)"));
  const panel = read("../components/PasteLinesPanel.tsx");
  assert.ok(panel.includes('useState(initialText ?? "")') && panel.includes("useState(Boolean(initialText))"));
});
check("review-4a L5: tab 1's checklists keyed by their part, never the row number", () => {
  const keys = F.checklistKeys([{ part: "Rear Bumper" }, { part: "Bonnet" }, { part: "rear  bumper" }, { part: "Other / Not Listed", other_part_name: "Rear air vent" }]);
  assert.deepEqual(keys, ["fit:rear bumper", "fit:bonnet", "fit:rear bumper#1", "fit:other / not listed: rear air vent"]);
  // The bumper's row removed: the bonnet's checklist keeps its key (its state stays with it).
  assert.equal(F.checklistKeys([{ part: "Bonnet" }])[0], keys[1]);
  const tab1 = read("../components/DetectedPartsTable.tsx");
  assert.ok(tab1.includes("<tr key={fitKeys[idx]}") && !tab1.includes("key={`fit-${idx}`}"));
});
check("review-4a L6: a failed load says so, with Try again (both checklists)", () => {
  const hook = read("../lib/useFittingSuggestions.ts");
  assert.ok(hook.includes("retry") && hook.includes("[reportId, askedKey, enabled, attempt]"));
  const box = read("../components/FittingsChecklist.tsx");
  assert.ok(box.includes("couldn&apos;t be loaded") && box.includes("Try again") && box.includes('"not loaded"'));
  for (const file of ["../components/DetectedPartsTable.tsx", "../components/intake/ReviewStep.tsx"]) {
    const src = read(file);
    assert.ok(src.includes("loadError=") && src.includes("onRetry={fittingOffers.retry}"), file);
  }
});
check("review-4a L4: changing a row's part on the Review step drops its ticks", () => {
  const review = read("../components/intake/ReviewStep.tsx");
  assert.ok(review.includes("if (partChanged) delete next.fittings;"));
});
check("the checklist and the paste box never show a price (D3)", () => {
  for (const file of ["../components/FittingsChecklist.tsx", "../components/PasteLinesPanel.tsx"]) {
    const src = read(file);
    assert.ok(!/usual_unit_price|workshop_est|book_price|formatSgd|\$\{?money/.test(src), file);
  }
});
check("long names wrap; the box keeps to the visible width", () => {
  const css = read("../app/globals.css");
  const block = css.slice(css.indexOf("Step 4A"), css.indexOf("end Step 4A"));
  assert.ok(/\.fit-name > span:first-of-type \{[^}]*overflow-wrap: anywhere/.test(block));
  // The measured visible width on a phone: scripts/check-fittings-phone.mjs.
  assert.ok(/\.fit-box \{[^}]*max-width: min\(760px, 100%, var\(--fit-visible, calc\(100vw - 56px\)\)\)/.test(block));
  assert.ok(/\.fit-row \{[^}]*flex-wrap: wrap/.test(block));
  assert.ok(/\.paste-box textarea \{[^}]*width: 100%/.test(block));
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall fittings checks passed");
