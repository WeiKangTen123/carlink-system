#!/usr/bin/env node
/**
 * The Overview's "Oldest open cases" rows must fit a phone (small batch 8).
 * A row was one line that never wrapped: on a 390 px phone it ran ~200 px
 * past the card's edge, where the card (overflow: hidden) cut off the
 * "filed Nd ago", the status and Open, and squeezed the vehicle to nothing.
 * The rows now wrap, with the age, status and Open kept together on the
 * right. This checks, without a browser:
 *
 * app/page.tsx (OldestCaseRow)
 *   - the row is .analytics-case-link plus .oldest-case-row;
 *   - "filed ...", the status and Resume/Open sit in one .oldest-case-end,
 *     in that order, and nothing else in the row pushes itself right;
 *   - the vehicle still shrinks with an ellipsis rather than overflowing.
 * app/globals.css
 *   - .oldest-case-row wraps; .oldest-case-end goes right and wraps;
 *   - no .analytics-case-link rule sets flex-wrap (it could undo the wrap).
 *
 *   node apps/dashboard/scripts/check-oldest-cases-wrap.mjs
 *
 * Prints one line per check and exits 1 if any fails. The live check (the
 * Overview at 390 and 1642x844 in a browser: no sideways scroll, nothing in
 * a row past its edge) is run on made-up data before a release; see the PR.
 */
import { readFileSync } from "node:fs";

const strip = (s) => s.replace(/\/\*[\s\S]*?\*\/|\{\/\*[\s\S]*?\*\/\}/g, "").replace(/^\s*\/\/.*$/gm, "");
const page = strip(readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8"));
const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed += 1;
};

// ---- app/page.tsx: OldestCaseRow ----------------------------------------------------------------------

const start = page.indexOf("function OldestCaseRow(");
const next = page.indexOf("\nfunction ", start + 1);
const row = start < 0 ? "" : page.slice(start, next < 0 ? undefined : next);
check(row.length > 0, "found OldestCaseRow in app/page.tsx");
check(/<Link [^>]*className="analytics-case-link oldest-case-row"/.test(row), "the row is .analytics-case-link .oldest-case-row");

const end = row.indexOf('<span className="oldest-case-end">');
const filed = row.indexOf("filed {days");
const status = row.indexOf("{statusLabel(r.status)}");
const action = row.indexOf('{draft ? "Resume" : "Open"}');
const close = row.lastIndexOf("</Link>");
check(end > 0 && end < filed && filed < status && status < action && action < close, "filed, status and Resume/Open are in .oldest-case-end, in that order");
// The span that closes .oldest-case-end: the last </span> before </Link>.
check(row.lastIndexOf("</span>", close) > action, ".oldest-case-end closes after Resume/Open");
check(!/marginLeft:\s*"auto"/.test(row), 'no marginLeft: "auto" left in the row (.oldest-case-end goes right)');
check(
  /overflow:\s*"hidden",\s*textOverflow:\s*"ellipsis",\s*whiteSpace:\s*"nowrap"[^}]*\}\}>\s*\{inferVehicleName\(r\)\}/.test(row),
  "the vehicle still shrinks with an ellipsis"
);

// ---- app/globals.css ------------------------------------------------------------------------------------

// Each "selector { body }" with no nested braces in the body (media queries' inner rules included).
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ sel: m[1].trim(), body: m[2] }));
const names = (r) => r.sel.split(",").map((s) => s.trim());
const decl = (prop, sel) => {
  for (const r of rules.filter((x) => names(x).includes(sel))) {
    const m = r.body.match(new RegExp(`(?:^|;|\\s)${prop}\\s*:\\s*([^;]+)`));
    if (m) return m[1].trim();
  }
  return null;
};

check(decl("flex-wrap", ".oldest-case-row") === "wrap", ".oldest-case-row wraps (flex-wrap: wrap)");
check(decl("margin-left", ".oldest-case-end") === "auto", ".oldest-case-end goes right (margin-left: auto)");
check(decl("flex-wrap", ".oldest-case-end") === "wrap", ".oldest-case-end wraps too (flex-wrap: wrap)");
check(decl("justify-content", ".oldest-case-end") === "flex-end", ".oldest-case-end keeps right on a line of its own");
const undo = rules.filter((r) => names(r).some((n) => /\.analytics-case-link(?![\w-])/.test(n)) && /flex-wrap\s*:/.test(r.body));
check(undo.length === 0, `no .analytics-case-link rule sets flex-wrap (${undo.length})`);

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall oldest-cases wrap checks passed");
