#!/usr/bin/env node
/**
 * Analytics on a phone, and its timeline's tooltip (small batch 8).
 *   - The page's two-column grids never stacked: on a 390 px phone each card
 *     was ~140-190 px wide and the chart's dates ran into each other. They
 *     are now .analytics-grid: the same two columns on a wide screen, one
 *     column at 900 px and below (as .case-analysis-split).
 *   - The timeline's tooltip read ": 5 reports": its line has no name, but
 *     recharts still put its " : " separator before the count.
 *   - The timeline's dates ran into each other on a narrow chart: about a
 *     dozen whatever its width. Fewer now when it is narrow (lib/dateRange.ts
 *     timelineTickInterval), the same dozen from 588 px up.
 * This checks:
 *
 * app/analytics/page.tsx
 *   - no inline gridTemplateColumns left; the two grids use the classes.
 * app/globals.css
 *   - .analytics-grid: grid, 1fr 1fr, gap 20px; -even: margin-bottom 20px;
 *     -wide: 1.4fr 1fr (the wide-screen look as before);
 *   - at max-width 900px both go to one column, after those rules.
 * components/charts/TimelineBarChart.tsx and recharts itself
 *   - the Tooltip has separator="" and its formatter names the line "";
 *   - recharts' DefaultTooltipContent, drawn with that formatter, says
 *     "5 reports" with separator "" (and " : 5 reports" without it, which
 *     is why the prop is there).
 * lib/dateRange.ts timelineTickInterval, and the chart's use of it
 *   - wide (or not measured yet): exactly the old interval, ceil(n/12)-1;
 *   - narrow: at most one date per 44 px of axis.
 *
 *   node apps/dashboard/scripts/check-analytics-phone.mjs
 *
 * Prints one line per check and exits 1 if any fails. The live check (the
 * page at 390 and 1642x844 in a browser: no sideways scroll, nothing past a
 * card's edge, the wide screen unchanged) is run on made-up data before a
 * release; see the PR.
 */
import { createRequire, registerHooks } from "node:module";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { readFileSync } from "node:fs";

const require = createRequire(import.meta.url);
// apps/dashboard/package.json has no "type" field (Next.js owns it), so Node
// warns MODULE_TYPELESS_PACKAGE_JSON when it loads the ESM .ts files.
process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
// The lib files import each other the bundler's way ("./api", no extension).
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});
const strip = (s) => s.replace(/\/\*[\s\S]*?\*\/|\{\/\*[\s\S]*?\*\/\}/g, "").replace(/^\s*\/\/.*$/gm, "");
const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const page = strip(read("../app/analytics/page.tsx"));
const chart = strip(read("../components/charts/TimelineBarChart.tsx"));
const css = read("../app/globals.css").replace(/\/\*[\s\S]*?\*\//g, "");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed += 1;
};

// ---- app/analytics/page.tsx ----------------------------------------------------------------------------

check(!/gridTemplateColumns/.test(page), "no inline gridTemplateColumns left on the page (a media query can't reach one)");
const even = page.indexOf('className="analytics-grid analytics-grid-even"');
const wide = page.indexOf('className="analytics-grid analytics-grid-wide"');
check(even > 0 && wide > even, "Parts Demand / Pipeline Age, then Intake Volume / Severity Mix, use the grid classes");

// ---- app/globals.css -------------------------------------------------------------------------------------

// Top-level rules and @media blocks, in file order.
const top = [];
for (let i = 0, depth = 0, start = 0; i < css.length; i += 1) {
  if (css[i] === "{") depth += 1;
  if (css[i] === "}") {
    depth -= 1;
    if (depth === 0) {
      top.push({ text: css.slice(start, i + 1).trim(), at: start });
      start = i + 1;
    }
  }
}
const rulesIn = (text) => [...text.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ sel: m[1].trim(), body: m[2] }));
const names = (r) => r.sel.split(",").map((s) => s.trim());
const decl = (body, prop) => (body.match(new RegExp(`(?:^|;|\\s)${prop}\\s*:\\s*([^;]+)`)) || [])[1]?.trim() ?? null;
const plain = top.filter((t) => !t.text.startsWith("@"));
const base = (sel) => plain.filter((t) => rulesIn(t.text).some((r) => names(r).includes(sel)));

const grid = base(".analytics-grid").map((t) => ({ at: t.at, body: rulesIn(t.text)[0].body }));
check(grid.length === 1, `one .analytics-grid rule (${grid.length})`);
const g = grid[0]?.body ?? "";
check(decl(g, "display") === "grid" && decl(g, "grid-template-columns") === "1fr 1fr" && decl(g, "gap") === "20px", ".analytics-grid: grid, 1fr 1fr, gap 20px (as the inline style was)");
const evenRule = base(".analytics-grid-even")[0];
check(Boolean(evenRule) && decl(rulesIn(evenRule.text)[0].body, "margin-bottom") === "20px", ".analytics-grid-even: margin-bottom 20px");
const wideRule = base(".analytics-grid-wide")[0];
check(Boolean(wideRule) && decl(rulesIn(wideRule.text)[0].body, "grid-template-columns") === "1.4fr 1fr", ".analytics-grid-wide: 1.4fr 1fr");
check(Boolean(wideRule) && wideRule.at > (grid[0]?.at ?? Infinity), ".analytics-grid-wide comes after .analytics-grid (it overrides its columns)");

const phone = top.filter((t) => /^@media\s*\(max-width:\s*900px\)/.test(t.text)).flatMap((t) => rulesIn(t.text.slice(t.text.indexOf("{") + 1)).map((r) => ({ ...r, at: t.at })));
const stack = phone.filter((r) => names(r).includes(".analytics-grid") && names(r).includes(".analytics-grid-wide"));
check(stack.length === 1, "an @media (max-width: 900px) rule names .analytics-grid and .analytics-grid-wide");
const cols = stack[0] ? decl(stack[0].body, "grid-template-columns") : null;
check(cols === "1fr" || cols === "minmax(0, 1fr)", `...and makes them one column (${cols})`);
check(Boolean(stack[0]) && stack[0].at > Math.max(grid[0]?.at ?? Infinity, wideRule?.at ?? Infinity), "...after the wide-screen rules, so it wins");

// ---- The timeline's tooltip -----------------------------------------------------------------------------

const tooltip = chart.slice(chart.indexOf("<Tooltip"), chart.indexOf("/>", chart.indexOf("<Tooltip")));
check(/\bseparator=""/.test(tooltip), 'TimelineBarChart: the Tooltip has separator=""');
check(/return \[`\$\{n\} report\$\{n === 1 \? "" : "s"\}`, ""\]/.test(tooltip), 'TimelineBarChart: its formatter names the line "" (only the count shows)');

const { createElement } = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const { DefaultTooltipContent } = require("recharts");
const formatter = (value) => {
  const n = typeof value === "number" ? value : Number(value ?? 0);
  return [`${n} report${n === 1 ? "" : "s"}`, ""];
};
const words = (props) =>
  renderToStaticMarkup(createElement(DefaultTooltipContent, { payload: [{ value: 5, name: "count", dataKey: "count" }], formatter, label: "2026-12-10", ...props }))
    .replace(/<[^>]+>/g, "|")
    .split("|")
    .filter(Boolean);
check(JSON.stringify(words({ separator: "" })) === JSON.stringify(["2026-12-10", "5 reports"]), `recharts with separator "": ${JSON.stringify(words({ separator: "" }))}`);
check(words({}).includes(" : "), `recharts' own default puts " : " before the count (why the prop is there): ${JSON.stringify(words({}))}`);

// ---- The timeline's axis dates --------------------------------------------------------------------------

const D = await import("../lib/dateRange.ts");
const old = (n) => Math.max(0, Math.ceil(n / 12) - 1);
const counts = [0, 1, 7, 12, 13, 14, 25, 30, 31, 35, 60, 90, 120];
check(
  counts.every((n) => D.timelineTickInterval(n, null) === old(n)) &&
    [588, 700, 792, 1200, 2000].every((w) => counts.every((n) => D.timelineTickInterval(n, w) === old(n))),
  "timelineTickInterval: not measured yet, or 588 px and wider, is exactly the old ceil(n/12)-1"
);
const shown = (n, i) => Math.ceil(n / (i + 1));
check(
  [200, 250, 302, 350, 400, 500, 587].every((w) => counts.every((n) => shown(n, D.timelineTickInterval(n, w)) <= Math.max(2, Math.floor((w - 60) / 44)))),
  "timelineTickInterval: a narrow chart shows at most one date per 44 px of axis (at least 2)"
);
check(D.timelineTickInterval(30, 302) === 5, `30 days on a phone's chart (302 px): every 6th date (${D.timelineTickInterval(30, 302)})`);
check(
  /const \[width, setWidth\] = useState<number \| null>\(null\)/.test(chart) &&
    /onResize=\{\(w\) => setWidth\(w\)\}/.test(chart) &&
    /interval=\{tickInterval\}/.test(chart) &&
    /const tickInterval = timelineTickInterval\(data\.length, width\);/.test(chart),
  "TimelineBarChart: the axis interval comes from timelineTickInterval with the chart's measured width"
);
check(chart.indexOf("useState<number | null>(null)") < chart.indexOf("if (total === 0)"), "TimelineBarChart: the width state comes before the early return (hooks in a fixed order)");

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall analytics phone checks passed");
