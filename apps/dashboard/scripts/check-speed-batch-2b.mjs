#!/usr/bin/env node
/**
 * Speed batch 2b (staging check of PR #163, Dec 2026). On staging, on Slow 4G
 * over HTTP/1.1 (6 connections per site), the Cases list answered a click
 * at 9.1 s and a case page at 8.0 s. Two causes, two fixes:
 *
 *   list photos   the list's ~30 thumbnails (about 20 KB each) started with
 *                 the page and took all 6 connections until 8.9 s, while a
 *                 small script React needed waited behind them. Now each
 *                 photo is asked for only once the page has settled and the
 *                 photo is near the screen, at low priority, in a 48x36 box
 *                 that holds its place (components/LazyThumb.tsx,
 *                 notBeforeSettled). It doesn't wait for preloads (a case
 *                 page's 3D model preload stays in <head> after an in-app
 *                 move), arrivals are tracked with a PerformanceObserver (a
 *                 full Resource Timing buffer can't stall the wait), and a
 *                 photo already shown is drawn at once. The browser smoke
 *                 (SPEED2B-THUMB, SPEED2B-BACK) checks it in a real browser;
 *   late file     that small script was the error screen's (app/error.tsx):
 *                 Next hands an error screen to React as a reference, not a
 *                 script tag, so its file was asked for only after the
 *                 page's own scripts had run, and React waited for it before
 *                 the page answered a click. The error, global-error and
 *                 loading screens each had a small file of their own. Now
 *                 AppShell imports them, so their code is in the shell's
 *                 first scripts: no late file, and 3 fewer first-load
 *                 requests on every page (case page 21 + 1 late -> 18).
 *
 * Turbopack's chunking options (turbopackChunking: minChunkSize 60-80 KB)
 * were measured too and left out: a case page's scripts arrived about 1 s
 * sooner, but it was usable no sooner (its time after the scripts is CPU:
 * hydration), and New case was 0.4-0.7 s slower (fewer, bigger files can't
 * be compiled while the rest download).
 *
 *   node apps/dashboard/scripts/check-speed-batch-2b.mjs
 *
 * After a `next build` (CI builds first) the built manifests are checked
 * too: on each main page no screen has a file outside the shell's, and the
 * error screens' code is in the shell's files. Prints one line per check;
 * exits 1 if any fails.
 */
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { gzipSync } from "node:zlib";
import vm from "node:vm";

const root = new URL("../", import.meta.url);
const read = (rel) => readFileSync(new URL(rel, root), "utf8").replace(/\r\n/g, "\n");
const exists = (rel) => existsSync(new URL(rel, root));

let failed = 0;
const check = (ok, what, detail = "") => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}${!ok && detail ? `\n       ${detail}` : ""}`);
  if (!ok) failed += 1;
};

// ---------------------------------------------------------------- the Cases list's photos

console.log("The Cases list's photos wait until the page has settled");
const client = read("app/reports/ReportsClient.tsx");
const thumb = read("components/LazyThumb.tsx");
const css = read("app/globals.css");
check(/<span className="cases-thumb">\s*<LazyThumb src=\{fileUrl\(r\.thumbnail_url\)\} alt="" notBeforeSettled root="\.triage-table-wrapper" \/>\s*<\/span>/.test(client)
  && /import \{ LazyThumb \} from "@\/components\/LazyThumb";/.test(client),
  "each row's photo is a LazyThumb that waits for the page to settle, in a .cases-thumb box");
check(!/<img[^>]*thumbnail_url/s.test(client) && !/src=\{fileUrl\(r\.thumbnail_url\)\}\s*alt=""\s*style=/.test(client),
  "...and no plain <img> of a thumbnail is left in the list (the server's HTML has none to start early)");
check(/const \[settled, setSettled\] = useState\(!notBeforeSettled\);/.test(thumb)
  && /if \(settled\) return;\s*return afterPageSettles\(\(\) => setSettled\(true\), \{ preloads: false \}\);\s*\}, \[settled\]\);/.test(thumb),
  "LazyThumb notBeforeSettled: settled only once afterPageSettles has run (the window's load, a quiet moment; no wait for preloads, PR #167 M1)");
check(/if \(near \|\| !settled \|\| !el\) return;/.test(thumb) && /observer\.observe\(el\);\s*return \(\) => observer\.disconnect\(\);\s*\}, \[near, settled, root\]\);/.test(thumb),
  "...and only then watches whether the photo is near the screen (no photo off screen is asked for)");
check(/\{ root: root \? el\.closest\(root\) : null, rootMargin: NEAR, scrollMargin: NEAR \}/.test(thumb),
  "...measured against the list's own scrolling box (root: closest .triage-table-wrapper), so photos lower in it come before they scroll in (L1)");
check(/return <img src=\{src\} alt=\{alt\} decoding="async" fetchPriority="low" onLoad=\{\(\) => shownPhotos\.add\(src\)\} \/>;/.test(thumb)
  && /const shown = useSyncExternalStore\(noSubscribe, \(\) => shownPhotos\.has\(src\), \(\) => false\);\s*const \[nearSeen, setNear\] = useState\(false\);\s*const near = shown \|\| nearSeen;/.test(thumb)
  && /^const shownPhotos = new Set<string>\(\);$/m.test(thumb),
  "every LazyThumb asks at low priority and decodes off the main thread; one already shown in this tab is drawn at once, yet the server's HTML and the first browser render agree (Back to Cases, L2; re-check Low 2)");
check(/loadWhenSettled = false,/.test(thumb) && /if \(near \|\| !loadWhenSettled\) return;\s*return afterPageSettles\(\(\) => setNear\(true\)\);/.test(thumb)
  && /useState\(!notBeforeSettled\)/.test(thumb),
  "the damage map's strip (loadWhenSettled) and the parts table (default) behave as before: notBeforeSettled is off unless asked");
// LazyThumb as the server renders it (compiled with the build's TypeScript,
// run with React's server renderer): the list's photo is an empty box.
{
  const require = createRequire(new URL("package.json", root));
  const ts = require("typescript");
  const js = ts.transpileModule(thumb, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText;
  const mod = { exports: {} };
  new Function("require", "module", "exports", js)(require, mod, mod.exports);
  const React = require("react");
  const { renderToString } = require("react-dom/server");
  const html = renderToString(React.createElement(mod.exports.LazyThumb, { src: "/files/incidents/x/photos/photo_01_thumb.jpg", alt: "", notBeforeSettled: true }));
  check(html === '<span class="lazy-thumb-wait" aria-hidden="true"></span>',
    "with notBeforeSettled the server's HTML has only the empty box: no <img>, no photo address", html);

  // afterPageSettles against a stand-in window, document, Resource Timing,
  // PerformanceObserver and timers (review of PR #167, M1). This module
  // instance is fresh, so its observer is the stand-in below.
  const { afterPageSettles } = mod.exports;
  const keys = ["window", "document", "performance", "PerformanceObserver", "setTimeout", "clearTimeout"];
  const saved = Object.fromEntries(keys.map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  const set = (k, v) => Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });
  const observed = [];
  const link = (href) => ({ href, on: {}, addEventListener(type, fn) { this.on[type] = fn; }, removeEventListener() {} });
  const fake = ({ readyState, links = [], inBuffer = [] }) => {
    const listeners = {};
    const idle = [];
    const timers = [];
    set("window", {
      addEventListener: (type, fn) => { listeners[type] = fn; },
      removeEventListener: () => {},
      requestIdleCallback: (fn) => { idle.push(fn); return idle.length; },
      cancelIdleCallback: () => {},
    });
    set("document", { readyState, querySelectorAll: (sel) => (sel === 'link[rel="preload"]' ? links : []) });
    set("performance", { getEntriesByName: (name) => (inBuffer.includes(name) ? [{ name }] : []) });
    set("setTimeout", (fn, ms) => { timers.push({ fn, ms }); return timers.length; });
    set("clearTimeout", () => {});
    return { listeners, idle, timers };
  };
  try {
    set("PerformanceObserver", class {
      constructor(cb) { this.cb = cb; }
      observe(opts) { observed.push({ cb: this.cb, opts }); }
    });
    // Back on the list from a case page whose 3D model is still coming: its
    // preload link is still in <head>, with no timing entry.
    const model = link("https://carlink.test/assets/vehicles/hatchback.v2.glb");
    let f = fake({ readyState: "complete", links: [model] });
    let ran = 0;
    afterPageSettles(() => { ran += 1; }, { preloads: false });
    check(f.idle.length === 1 && f.timers.length === 0 && !model.on.load,
      "preloads: false (the Cases list): a preload still coming from another page isn't waited for: straight to the idle wait, no 30 s cap");
    f.idle[0]?.();
    check(ran === 1, "...and the photos are asked for at the first quiet moment");
    f = fake({ readyState: "interactive", links: [model] });
    afterPageSettles(() => {}, { preloads: false });
    check(typeof f.listeners.load === "function" && f.idle.length === 0, "...a page still loading: still waits for the window's load first");
    f.listeners.load?.();
    check(f.idle.length === 1, "...then the idle wait (no preload wait)");
    check(observed.length === 1 && observed[0].opts?.type === "resource" && observed[0].opts?.buffered === true,
      "one shared PerformanceObserver (resource entries, buffered) tells which files have arrived");
    // A long session: Resource Timing's buffer is full, so a preload that
    // has arrived has no getEntriesByName entry; the observer saw it.
    const strip = link("https://carlink.test/assets/vehicles/suv.v2.glb");
    observed[0]?.cb({ getEntries: () => [{ name: strip.href, initiatorType: "link" }] });
    f = fake({ readyState: "complete", links: [strip], inBuffer: [] });
    afterPageSettles(() => {});
    check(f.idle.length === 1 && f.timers.length === 0,
      "Resource Timing's buffer full: a preload the observer saw arrive counts as in (no 30 s wait for the damage map's strip)");
    // A photo the page drew (initiatorType "img") isn't kept: only preloads
    // are looked up, and a long session must not keep every photo's address
    // (re-check Low 1). The same address as a preload still counts as coming.
    const asPhoto = link("https://carlink.test/assets/vehicles/mpv.v2.glb");
    observed[0]?.cb({ getEntries: () => [{ name: asPhoto.href, initiatorType: "img" }] });
    f = fake({ readyState: "complete", links: [asPhoto], inBuffer: [] });
    afterPageSettles(() => {});
    check(f.idle.length === 0 && f.timers.some((t) => t.ms === 30000),
      "only files a <link> asked for are kept as arrived (no photo addresses pile up in a long session)");
    const coming = link("https://carlink.test/assets/vehicles/van.v2.glb");
    f = fake({ readyState: "complete", links: [coming] });
    afterPageSettles(() => {});
    check(f.idle.length === 0 && f.timers.some((t) => t.ms === 30000) && typeof coming.on.load === "function",
      "...while one really still coming is still waited for (the case page's own model, by default)");
  } finally {
    for (const k of keys) {
      if (saved[k]) Object.defineProperty(globalThis, k, saved[k]);
      else delete globalThis[k];
    }
  }
}
const box = css.match(/\.cases-thumb img,\n\.cases-thumb \.lazy-thumb-wait \{([^}]*)\}/);
check(Boolean(box) && /width: 48px;/.test(box[1]) && /height: 36px;/.test(box[1]) && /display: block;/.test(box[1])
  && /\.cases-thumb \{\s*display: block;\s*width: 48px;\s*height: 36px;\s*\}/.test(css),
  "the waiting box and the photo are both 48x36 (the row doesn't move when the photo comes)");
check(/style=\{\{ width: 48, height: 36, borderRadius: 4, background: "var\(--surface-hover\)"/.test(client),
  "a case with no photo keeps its 48x36 'No photos' box");

// ---------------------------------------------------------------- the screens' files

console.log("\nThe error, global-error and loading screens ride in the shell's first scripts");
const shell = read("components/AppShell.tsx");
for (const screen of ["error", "global-error", "loading"]) {
  check(new RegExp(`^import "@/app/${screen}";$`, "m").test(shell), `AppShell imports app/${screen}.tsx`);
}
check(/import ReportsLoading from "@\/app\/reports\/loading";/.test(read("app/loading.tsx")),
  "...and app/loading.tsx still brings the Cases screens' skeleton (app/reports/loading.tsx) with it");

// ---------------------------------------------------------------- the build

if (exists(".next/BUILD_ID")) {
  console.log("\nThe build (as CI makes it)");
  const bm = JSON.parse(read(".next/build-manifest.json"));
  const norm = (f) => f.replace(/^\/?_next\//, "").replace(/^\//, "");
  const gz = (f) => gzipSync(readFileSync(new URL(`.next/${f}`, root))).length;
  const manifest = (route) => {
    const ctx = {};
    ctx.globalThis = ctx;
    vm.runInNewContext(read(`.next/server/app/${route ? `${route}/` : ""}page_client-reference-manifest.js`), ctx);
    return Object.values(ctx.__RSC_MANIFEST)[0];
  };
  const files = (set) => [...set].map((f) => read(`.next/${f}`)).join("\n");
  for (const route of ["", "login", "reports", "reports/[id]", "reports/new"]) {
    const name = `/${route}`;
    const m = manifest(route);
    const shellFiles = new Set([...bm.rootMainFiles, ...(m.entryJSFiles["[project]/app/layout"] || [])].map(norm));
    const own = Object.entries(m.entryJSFiles)
      .filter(([k]) => /\/(error|global-error|loading|not-found)$/.test(k))
      .flatMap(([k, list]) => list.map(norm).filter((f) => !shellFiles.has(f)).map((f) => `${k} ${f}`));
    check(own.length === 0, `${name}: no error, loading or not-found screen has a file of its own (nothing asked for late)`, own.join(", "));
    const first = new Set([...shellFiles, ...(m.entryJSFiles[`[project]/app/${route ? `${route}/` : ""}page`] || []).map(norm)]);
    const kb = Math.round([...first].reduce((a, f) => a + gz(f), 0) / 1024);
    console.log(`       (${first.size} first-load scripts, ${kb} KB gzipped)`);
    if (route === "") {
      const code = files(shellFiles);
      check(code.includes("Carlink page error:") && code.includes("Carlink app error:"),
        "the error and global-error screens' code is in the shell's first scripts (their console lines are there)");
    }
  }
} else {
  console.log("\n(no .next build: the built manifests aren't checked; CI builds first)");
}

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall checks passed");
