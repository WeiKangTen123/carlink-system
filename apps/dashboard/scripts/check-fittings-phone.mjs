#!/usr/bin/env node
/**
 * Step 4A's "Fittings to renew" checklist must fit a phone (small batch 1,
 * fix 1). It sits in a row of its own inside the parts table, which scrolls
 * sideways on a narrow screen. The box was sticky at the left edge, but its
 * width was capped at calc(100vw - 56px): a guess at the visible width that
 * missed the case page's own padding, so at 390 px the "+ type another
 * fitting…" box's Add button sat past the right edge and needed a sideways
 * swipe. The box now takes the scroll box's measured visible width. This
 * checks, without a browser:
 *
 * app/globals.css
 *   - .fit-box is sticky at left: 0, capped at 760px first (a wide screen
 *     looks as before), then at the measured --fit-visible;
 *   - the rows, the controls and the type box wrap, and the type box's input
 *     may shrink (min-width: 0), so nothing is pushed past the box;
 *   - .annex-table-wrapper still scrolls sideways (overflow-x: auto): the
 *     box the measuring looks for.
 * components/FittingsChecklist.tsx
 *   - the width is measured from the nearest ancestor that scrolls sideways
 *     (overflow-x auto / scroll), its visible clientWidth (never the whole
 *     scrollWidth) less the cell's left and right padding, again on resize
 *     (ResizeObserver, disconnected after), and set on .fit-box as
 *     --fit-visible;
 *   - the hook runs before the component's early `return null`.
 * components/DetectedPartsTable.tsx, components/intake/ReviewStep.tsx
 *   - the checklist is the only child of its cell (the cell whose padding is
 *     taken off), in a .fit-tr row, inside .annex-table-wrapper.
 *
 *   node apps/dashboard/scripts/check-fittings-phone.mjs
 *
 * Prints one line per check and exits 1 if any fails. The live check (a
 * browser at 390 px and at 1642x844 on a case page's tab 1) runs against
 * staging before a release; see the PR.
 */
import { readFileSync } from "node:fs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const css = read("../app/globals.css").replace(/\/\*[\s\S]*?\*\//g, "");
const tsx = read("../components/FittingsChecklist.tsx");
const tab1 = read("../components/DetectedPartsTable.tsx");
const review = read("../components/intake/ReviewStep.tsx");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed += 1;
};

// Each "selector { body }" with no nested braces in the body (media queries' inner rules included).
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ sel: m[1].trim(), body: m[2] }));
const rulesFor = (name) => rules.filter((r) => r.sel.split(",").map((s) => s.trim()).includes(name));
const prop = (body, name) => (body.match(new RegExp(`(?:^|;|\\s)${name}\\s*:\\s*([^;]+)`)) || [])[1]?.trim();
const one = (name) => {
  const found = rulesFor(name);
  check(found.length === 1, `one rule for ${name} (${found.length})`);
  return found[0]?.body ?? "";
};

// ---- app/globals.css
const box = one(".fit-box");
check(prop(box, "position") === "sticky" && prop(box, "left") === "0", ".fit-box is sticky at the visible left edge (left: 0)");
const maxWidth = prop(box, "max-width") ?? "";
check(
  /^min\(\s*760px\s*,\s*100%\s*,\s*var\(\s*--fit-visible\b/.test(maxWidth),
  `.fit-box max-width: 760px first (desktop as before), then the measured --fit-visible (${maxWidth || "none"})`
);
check(!/(?:^|[;\s])width\s*:/.test(box), ".fit-box sets no fixed width");

check(prop(one(".fit-row"), "flex-wrap") === "wrap", ".fit-row wraps (name, then the controls)");
check(prop(one(".fit-controls"), "flex-wrap") === "wrap", ".fit-controls wraps (qty, condition, S/Nett)");
const typeRow = one(".fit-type");
check(prop(typeRow, "flex-wrap") === "wrap" && prop(typeRow, "min-width") === "0", ".fit-type wraps and may shrink, so Add drops below rather than past the edge");
check(prop(one(".fit-type input"), "min-width") === "0", ".fit-type input may shrink (min-width: 0)");
check(
  rulesFor(".annex-table-wrapper").some((r) => /^(auto|scroll)$/.test(prop(r.body, "overflow-x") ?? "")),
  ".annex-table-wrapper scrolls sideways (the box the width is measured from)"
);

// ---- components/FittingsChecklist.tsx
const hook = (tsx.match(/function useScrollBoxWidth\([\s\S]*?\n\}\n/) || [""])[0];
check(hook.length > 0, "FittingsChecklist has useScrollBoxWidth");
check(/getComputedStyle\(el\)\.overflowX/.test(hook) && /"auto"/.test(hook) && /"scroll"/.test(hook), "... it finds the nearest ancestor that scrolls sideways (overflow-x auto / scroll)");
check(/\.clientWidth\b/.test(hook) && !/scrollWidth/.test(hook), "... it measures the visible width (clientWidth), never the whole scroll width");
check(/paddingLeft/.test(hook) && /paddingRight/.test(hook) && /box\.parentElement/.test(hook), "... less the cell's left and right padding");
check(/new ResizeObserver\(/.test(hook) && /\.observe\(/.test(hook) && /\.disconnect\(\)/.test(hook), "... again on every resize (ResizeObserver), disconnected after");
check(/typeof ResizeObserver === "undefined"/.test(hook), "... and does nothing where ResizeObserver is missing (the CSS fallback stands)");
check(/className="fit-box"\s+ref=\{setBoxEl\}/.test(tsx) && /"--fit-visible": `\$\{visibleWidth\}px`/.test(tsx), "the measured width is set on .fit-box as --fit-visible");
const hookCall = tsx.indexOf("useScrollBoxWidth(boxEl)");
const early = tsx.indexOf("if (readOnly && ticked.length === 0) return null;");
check(hookCall > 0 && early > 0 && hookCall < early, "the hook runs before the early return null (hooks keep their order)");

// ---- where the checklist sits
for (const [file, src] of [["DetectedPartsTable.tsx", tab1], ["intake/ReviewStep.tsx", review]]) {
  check(/className="annex-table-wrapper"/.test(src), `${file}: the table is in .annex-table-wrapper`);
  check(/<tr[^>]*className="fit-tr"[^>]*>\s*<td colSpan=\{[^}]+\}>\s*<FittingsChecklist\b/.test(src), `${file}: the checklist is its cell's only child, in a .fit-tr row`);
}

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall fittings phone checks passed");
