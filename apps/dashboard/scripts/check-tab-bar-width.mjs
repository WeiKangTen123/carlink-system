#!/usr/bin/env node
/**
 * A case page must fit a phone's width (4 Dec 2026). The tab bar
 * (.case-tab-bar) scrolls sideways on its own, but the tabs' hidden
 * screen-reader text (.review-sr, position: absolute, from ReviewProgress)
 * escaped it while the bar was not positioned: an absolute box is only
 * clipped by a scroll box that sits between it and its containing block. The
 * tabs past the right edge then made the whole page ~690 px wide on a 390 px
 * phone. This checks, without a browser:
 *
 * app/globals.css
 *   - .review-sr is still position: absolute (if it changes, re-check this);
 *   - every rule for .case-tab-bar that sets overflow-x to auto or scroll
 *     also sets a position other than static;
 *   - no other rule sets .case-tab-bar back to position: static.
 * components/ReviewProgress.tsx
 *   - still renders .review-sr (the text this guards).
 *
 *   node apps/dashboard/scripts/check-tab-bar-width.mjs
 *
 * Prints one line per check and exits 1 if any fails. The live check (a
 * phone-width browser on a case page: scrollWidth 390) runs against staging
 * before a release; see the PR.
 */
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const tsx = readFileSync(new URL("../components/ReviewProgress.tsx", import.meta.url), "utf8");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed += 1;
};

// Each "selector { body }" with no nested braces in the body (media queries' inner rules included).
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ sel: m[1].trim(), body: m[2] }));
const names = (r) => r.sel.split(",").map((s) => s.trim());
const position = (body) => (body.match(/(?:^|;|\s)position\s*:\s*([a-z-]+)/) || [])[1];

const sr = rules.filter((r) => names(r).includes(".review-sr"));
check(sr.length > 0 && sr.every((r) => position(r.body) === "absolute"), `.review-sr is position: absolute (${sr.length} rule(s))`);
check(/className="review-sr"/.test(tsx), "ReviewProgress.tsx still renders .review-sr inside the tabs");

const bar = rules.filter((r) => names(r).includes(".case-tab-bar"));
check(bar.length > 0, `found the .case-tab-bar rule(s) (${bar.length})`);
const scrolling = bar.filter((r) => /overflow-x\s*:\s*(auto|scroll)/.test(r.body));
check(scrolling.length > 0, `.case-tab-bar scrolls sideways on its own (overflow-x: auto) (${scrolling.length})`);
for (const r of scrolling) {
  const p = position(r.body);
  check(Boolean(p) && p !== "static", `"${r.sel}" (overflow-x) sets a position, so hidden absolute text stays inside it (${p ?? "none"})`);
}
const reset = rules.filter((r) => names(r).some((n) => /\.case-tab-bar(?![\w-])/.test(n) && !/\s/.test(n.trim())) && position(r.body) === "static");
check(reset.length === 0, `no rule puts .case-tab-bar back to position: static (${reset.length})`);

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall tab-bar width checks passed");
