#!/usr/bin/env node
/**
 * The slow-link speed fixes of the QA round (plans/2026-12-20-qa, Q3):
 *
 *   QA-G12-12 / G1-8  the web fonts are served from our own site: no Google
 *                     Fonts @import (render-blocking, 0.6-0.8 s of each first
 *                     visit, and every visitor's address sent to Google); the
 *                     same families, weights, subsets and unicode ranges, from
 *                     app/fonts with their OFL licences;
 *   QA-G12-4          photo thumbnails ask for their file only once the page is
 *                     interactive and the photo is near the screen
 *                     (components/LazyThumb): the server's HTML has no <img>
 *                     for them, so ~30 of them no longer queue ahead of the
 *                     script React needs (a first click at 9.5 s on Slow 4G);
 *                     the sideways photo strip loads the rest once the page
 *                     has settled (load event, then idle);
 *   QA-G12-5          a case page asks for that case's 3D model (one of the
 *                     five, the one the map will draw) with its first data, and
 *                     the map's wrapper for the model it is about to draw, not
 *                     after the three.js chunk; with the request mode three's
 *                     own fetch uses, so the file is downloaded once (the 3D
 *                     map took 25 s on a first visit).
 *
 *   node apps/dashboard/scripts/check-speed-fixes.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files. After a
 * `next build` (as CI runs it) it also checks the built CSS. The timings
 * themselves: apps/bot-service/scripts/measure_speed.py (the PR has the
 * before/after numbers); the browser smoke checks the same in a real browser
 * (QA-G12-12, and the preload, fetched once, in QA-G1-3b).
 */
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

// apps/dashboard/package.json has no "type" field (Next.js owns it), so Node
// warns MODULE_TYPELESS_PACKAGE_JSON when it loads the ESM .ts files.
process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
// The lib files import each other the bundler's way ("./vehicleZones").
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const require = createRequire(import.meta.url);
const root = new URL("../", import.meta.url);
const read = (rel) => readFileSync(new URL(rel, root), "utf8").replace(/\r\n/g, "\n");
const exists = (rel) => existsSync(new URL(rel, root));

let failed = 0;
const check = (ok, what, detail = "") => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}${!ok && detail ? `\n       ${detail}` : ""}`);
  if (!ok) failed += 1;
};

// ---------------------------------------------------------------- fonts (QA-G12-12)

console.log("QA-G12-12: the web fonts come from our own site");
const css = read("app/globals.css");
check(!/@import\s+url\(\s*['"]?https?:/i.test(css), "globals.css @imports no stylesheet from another site");

// Nothing in the app's own code names Google's font hosts any more.
const sources = [];
const walk = (rel) => {
  for (const e of readdirSync(new URL(rel, root), { withFileTypes: true })) {
    const path = `${rel}${e.name}`;
    if (e.isDirectory()) walk(`${path}/`);
    else if (/\.(tsx?|css|mjs)$/.test(e.name) && path !== "scripts/check-speed-fixes.mjs") sources.push(path);
  }
};
["app/", "components/", "lib/"].forEach(walk);
const google = sources.filter((p) => /fonts\.(googleapis|gstatic)\.com/.test(read(p)));
check(google.length === 0, `no file in app/, components/ or lib/ names fonts.googleapis.com / fonts.gstatic.com (${sources.length} files)`,
  google.join(", "));

const faces = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)].map((m) => {
  const get = (prop) => (m[1].match(new RegExp(`${prop}:\\s*([^;]+);`)) || [])[1]?.trim();
  return { family: get("font-family"), style: get("font-style"), weight: get("font-weight"), display: get("font-display"),
    src: get("src"), range: get("unicode-range") };
});
// What the Google stylesheet served for this page's request (normal style,
// weights 400-800): these subsets, in this order (a later rule wins where
// two ranges overlap, as Google orders them).
const WANT = {
  "'Plus Jakarta Sans'": ["plus-jakarta-sans", ["cyrillic-ext", "vietnamese", "latin-ext", "latin"]],
  "'JetBrains Mono'": ["jetbrains-mono", ["cyrillic-ext", "cyrillic", "greek", "vietnamese", "latin-ext", "latin"]],
};
const LATIN = "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD";
for (const [family, [slug, subsets]] of Object.entries(WANT)) {
  const mine = faces.filter((f) => f.family === family);
  const got = mine.map((f) => (f.src?.match(new RegExp(`url\\(\\./fonts/${slug}-([a-z-]+)-wght-normal\\.woff2\\)`)) || [])[1]);
  check(JSON.stringify(got) === JSON.stringify(subsets), `${family}: one @font-face per subset, Google's order (${subsets.join(", ")})`,
    JSON.stringify(got));
  check(mine.every((f) => f.style === "normal" && f.weight === "400 800" && f.display === "swap"),
    `${family}: normal style, weights 400-800, font-display swap (as the Google stylesheet)`);
  check(mine.every((f) => /^url\(\.\/fonts\/[a-z-]+\.woff2\) format\('woff2'\)$/.test(f.src ?? "")),
    `${family}: each src is one of our own woff2 files (app/fonts), nothing else`);
  check(mine.find((f) => f.src?.includes("-latin-wght"))?.range === LATIN, `${family}: the latin subset's unicode-range is Google's`);
  for (const f of mine) {
    const file = f.src.match(/url\(\.\/([^)]+)\)/)[1];
    const ok = exists(`app/${file}`) && readFileSync(new URL(`app/${file}`, root)).subarray(0, 4).toString("latin1") === "wOF2";
    if (!ok) check(false, `app/${file} is there and is a woff2 font`);
  }
}
check(faces.length === 10, `10 @font-face rules in all (${faces.length})`);
check(/--font-sans:\s*'Plus Jakarta Sans',/.test(css) && /--font-mono:\s*'JetBrains Mono',/.test(css),
  "--font-sans / --font-mono still name the same two families (the look is unchanged)");
const credit = exists("app/fonts/CREDIT.txt") ? read("app/fonts/CREDIT.txt") : "";
check(["OFL-PlusJakartaSans.txt", "OFL-JetBrainsMono.txt"].every((f) => exists(`app/fonts/${f}`) && /SIL OPEN FONT LICENSE Version 1\.1/.test(read(`app/fonts/${f}`))),
  "both families' SIL Open Font Licence texts are next to the files");
check(/Plus Jakarta Sans Project Authors/.test(credit) && /JetBrains Mono Project Authors/.test(credit)
  && /Google Fonts' woff2 subsets as packaged by\s+Fontsource \(npm, v5\.3\.1\)/.test(credit),
  "app/fonts/CREDIT.txt names the fonts' copyright holders and where the files come from");
// Each committed font file is byte for byte the one CREDIT.txt lists.
const listed = Object.fromEntries([...credit.matchAll(/^ {2}([0-9a-f]{64}) {2}([a-z-]+\.woff2)$/gm)].map((m) => [m[2], m[1]]));
const woff2 = readdirSync(new URL("app/fonts/", root)).filter((f) => f.endsWith(".woff2")).sort();
const sha256 = (f) => createHash("sha256").update(readFileSync(new URL(`app/fonts/${f}`, root))).digest("hex");
const wrong = woff2.filter((f) => listed[f] !== sha256(f));
check(woff2.length === 10 && Object.keys(listed).length === 10 && wrong.length === 0,
  `the 10 woff2 files match their sha256 in CREDIT.txt (${woff2.length} files, ${Object.keys(listed).length} listed)`, wrong.join(", "));

if (exists(".next/BUILD_ID")) {
  // The build turns url(./fonts/...) into content-hashed files of its own.
  const chunks = new URL(".next/static/chunks/", root);
  const built = readdirSync(chunks).filter((f) => f.endsWith(".css")).map((f) => readFileSync(new URL(f, chunks), "utf8"));
  const withFaces = built.filter((c) => c.includes("@font-face"));
  // Relative to the stylesheet (Turbopack writes ../media/<name>.<hash>.woff2).
  const urls = withFaces.flatMap((c) => [...c.matchAll(/url\(["']?([^)"']+\.woff2)["']?\)/g)].map((m) => m[1]))
    .map((u) => new URL(u, "https://carlink.test/_next/static/chunks/"));
  check(withFaces.length > 0 && urls.length === 10
    && urls.every((u) => u.origin === "https://carlink.test" && u.pathname.startsWith("/_next/static/media/")),
    `the built CSS serves the 10 font files from our own /_next/static/media/ (${urls.length})`, urls.slice(0, 3).join(", "));
  check(urls.length > 0 && urls.every((u) => existsSync(new URL(`.next${u.pathname.slice("/_next".length)}`, root))),
    "each of them is in the build");
  check(!built.some((c) => /fonts\.(googleapis|gstatic)\.com/.test(c)), "no built stylesheet names a Google Fonts host");
} else {
  console.log("note: no build in .next (run `next build` first, as CI does): the built CSS was not checked");
}

// ---------------------------------------------------------------- thumbnails (QA-G12-4)

console.log("\nQA-G12-4: thumbnails wait until the page is interactive and they are near the screen");
// LazyThumb rendered as the server renders it: compiled from its .tsx with
// the TypeScript the build has, then run with React's server renderer.
const ts = require("typescript");
const lazySrc = read("components/LazyThumb.tsx");
const js = ts.transpileModule(lazySrc, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
}).outputText;
const mod = { exports: {} };
new Function("require", "module", "exports", js)(require, mod, mod.exports);
const React = require("react");
const { renderToString } = require("react-dom/server");
const html = renderToString(React.createElement(mod.exports.LazyThumb, { src: "/files/intake/x/photos/photo_00_thumb.jpg", alt: "P01" }));
check(!/<img\b/.test(html) && !html.includes("photo_00_thumb"), "LazyThumb's server HTML has no <img> and no photo address", html);
check(/<span class="lazy-thumb-wait" aria-hidden="true"><\/span>/.test(html), "it holds the place with an empty span.lazy-thumb-wait", html);
const lazyCode = lazySrc.replace(/^\s*\/\/.*$/gm, "").replace(/\/\*[\s\S]*?\*\//g, "");
check(/const \[near, setNear\] = useState\(\(\) => shownPhotos\.has\(src\)\)/.test(lazyCode) && /new IntersectionObserver\(/.test(lazyCode)
  && /if \(entries\.some\(\(e\) => e\.isIntersecting\)\) setNear\(true\)/.test(lazyCode),
  "in the browser the img comes once an IntersectionObserver says it is near the screen (after hydration: effects run then)");
check(/if \(near\) \{[\s\S]*?<img src=\{src\} alt=\{alt\} decoding="async" fetchPriority="low" onLoad=\{\(\) => shownPhotos\.add\(src\)\} \/>/.test(lazyCode),
  "then a plain <img src alt decoding=async>, asked for at low priority (speed batch 2b; one already shown in this tab is drawn at once)");
check(!/<img\b/.test(renderToString(React.createElement(mod.exports.LazyThumb, { src: "/t.jpg", alt: "", loadWhenSettled: true }))),
  "with loadWhenSettled too, the server's HTML has no <img>");
check(/useEffect\(\(\) => \{\s*if \(near \|\| !loadWhenSettled\) return;\s*return afterPageSettles\(\(\) => setNear\(true\)\);\s*\}, \[near, loadWhenSettled\]\);/.test(lazyCode),
  "loadWhenSettled: the img also comes once the page has settled (afterPageSettles, from an effect: after hydration)");

// afterPageSettles, run against a stand-in window, document, preload links,
// Resource Timing and timers.
{
  const { afterPageSettles } = mod.exports;
  const keys = ["window", "document", "performance", "setTimeout", "clearTimeout"];
  const saved = Object.fromEntries(keys.map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  const set = (k, v) => Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });
  const link = (href) => {
    const on = {};
    return { href, on, addEventListener: (type, fn) => { on[type] = fn; }, removeEventListener: (type, fn) => { if (on[type] === fn) delete on[type]; } };
  };
  const fake = ({ readyState, withIdle = true, links = [], arrived = [] }) => {
    const listeners = {};
    const idle = [];
    const timers = [];
    const w = {
      addEventListener: (type, fn) => { listeners[type] = fn; },
      removeEventListener: (type, fn) => { if (listeners[type] === fn) delete listeners[type]; },
    };
    if (withIdle) {
      w.requestIdleCallback = (fn, opts) => { idle.push({ fn, opts }); return idle.length; };
      w.cancelIdleCallback = (id) => { idle[id - 1].cancelled = true; };
    }
    set("window", w);
    set("document", { readyState, querySelectorAll: (sel) => (sel === 'link[rel="preload"]' ? links : []) });
    set("performance", { getEntriesByName: (name) => (arrived.includes(name) ? [{ name }] : []) });
    set("setTimeout", (fn, ms) => { timers.push({ fn, ms }); return timers.length; });
    set("clearTimeout", (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; });
    return { listeners, idle, timers };
  };
  try {
    let ran = 0;
    const model = link("https://carlink.test/assets/vehicles/hatchback.v2.glb");
    let f = fake({ readyState: "interactive", links: [model] });
    afterPageSettles(() => { ran += 1; });
    check(ran === 0 && typeof f.listeners.load === "function" && f.idle.length === 0,
      "afterPageSettles, page still loading: waits for the window's load event (nothing asked for yet)");
    f.listeners.load();
    check(ran === 0 && f.idle.length === 0 && typeof model.on.load === "function" && typeof model.on.error === "function",
      "after load: still waits while a preloaded file (the 3D model) is on its way");
    model.on.load();
    check(ran === 0 && f.idle.length === 1 && f.idle[0].opts?.timeout === 2000 && f.timers[0]?.cleared === true,
      "once it has arrived: one requestIdleCallback (at most 2 s)");
    f.idle[0].fn();
    check(ran === 1, "and runs when the browser is idle");

    ran = 0;
    const done = link("https://carlink.test/_next/static/media/x.woff2");
    f = fake({ readyState: "complete", links: [done], arrived: [done.href] });
    const cancel = afterPageSettles(() => { ran += 1; });
    check(!f.listeners.load && !done.on.load && f.idle.length === 1,
      "page already loaded, its preloads already in (e.g. opened from the Cases list): straight to the idle wait");
    cancel();
    check(f.idle[0].cancelled === true, "the returned function cancels it (unmount)");

    ran = 0;
    const stuck = link("https://carlink.test/assets/vehicles/suv.v2.glb");
    f = fake({ readyState: "complete", links: [stuck] });
    afterPageSettles(() => { ran += 1; });
    check(f.timers.length === 1 && f.timers[0].ms === 30000 && f.idle.length === 0, "a preload that never arrives: waited for at most 30 s ...");
    f.timers[0].fn();
    f.idle[0]?.fn();
    stuck.on.load?.();
    check(ran === 1, "... then the photos come anyway, once");

    const err = link("https://carlink.test/assets/vehicles/van.v2.glb");
    f = fake({ readyState: "complete", links: [err] });
    afterPageSettles(() => {});
    err.on.error();
    check(f.idle.length === 1, "a preload that fails counts as done");

    const gone = link("https://carlink.test/assets/vehicles/mpv.v2.glb");
    f = fake({ readyState: "loading", withIdle: false, links: [gone] });
    const cancel2 = afterPageSettles(() => {});
    check(typeof f.listeners.load === "function", "no requestIdleCallback (Safari): still waits for load ...");
    f.listeners.load();
    gone.on.load();
    check(f.timers.some((x) => x.ms === 500 && !x.cleared), "... and the preloads, then a 0.5 s timer in place of the idle wait");
    cancel2();
    check(f.timers.every((x) => x.cleared), "cancelling clears it");
    f = fake({ readyState: "loading", links: [gone] });
    afterPageSettles(() => {})();
    check(!f.listeners.load, "cancelling before load removes the load listener");
  } finally {
    for (const k of keys) {
      if (saved[k]) Object.defineProperty(globalThis, k, saved[k]);
      else delete globalThis[k];
    }
  }
}

const panel = read("components/DamageMapPanel.tsx");
const strip = panel.slice(panel.indexOf("const StripThumb = memo("));
check(/<LazyThumb src=\{info\.thumb\} alt="" loadWhenSettled \/>/.test(strip) && !/<img\b/.test(strip.slice(0, strip.indexOf("</button>"))),
  "the damage map's sideways photo strip (StripThumb) uses LazyThumb with loadWhenSettled, no <img> of its own");
const table = read("components/DetectedPartsTable.tsx");
check(/className="detected-photo-thumb"[\s\S]{0,400}?<LazyThumb src=\{fileUrl\(photoThumbs\?\.\[photoIdx\] \|\| photos\[photoIdx\]\)\}/.test(table)
  && !/<img src=\{fileUrl\(photoThumbs\?\.\[photoIdx\]/.test(table),
  "the parts table's row thumbnail uses LazyThumb");
check(/\.dmap-thumb img,\n\.dmap-thumb \.lazy-thumb-wait \{\n  width: 100%;\n  height: 100%;/.test(css)
  && /\.detected-photo-thumb img,\n\.detected-photo-thumb \.lazy-thumb-wait \{\n  width: 44px;\n  height: 32px;/.test(css),
  "the placeholder has the thumbnail's size (the same CSS rule), so nothing moves when the photo arrives");

// ---------------------------------------------------------------- the 3D model (QA-G12-5)

console.log("\nQA-G12-5: a case page asks for its own 3D model early, once");
const { MODEL_PATHS, caseModelPath } = await import("../lib/vehicleModels.ts");
check(Object.keys(MODEL_PATHS).length === 5 && Object.values(MODEL_PATHS).every((p) => /^\/assets\/vehicles\/[a-z]+\.v\d+\.glb$/.test(p) && exists(`public${p}`)),
  "MODEL_PATHS (lib/vehicleModels.ts): the five model files, each in public/assets/vehicles");
check(!/^import (?!type )(?![^;]*from "\.\/vehicleZones";)/m.test(read("lib/vehicleModels.ts")),
  "lib/vehicleModels.ts imports only lib/vehicleZones at run time (no three.js in the page's first scripts)");
const cases = [
  [{ vehicle_info: { body_type: "Hatchback", make: "Testmake", model: "Testhatch" } }, "hatchback"],
  [{ vehicle_info: { body_type: "SUV" } }, "suv"],
  [{ vehicle_info: { body_type: "Commercial Van" } }, "van"],
  [{ vehicle_info: { make: "Honda", model: "Jazz" } }, "hatchback"],
  [{ vehicle_info: { make: "Testmake" }, vehicle_details: "x" }, "sedan"],
  [{ vehicle_info: null, vehicle_details: "Toyota Alphard" }, "mpv"],
  [{ vehicle_info: { make: "Toyota", model: "Vellfire", body_type: "Sedan" } }, "sedan"],
  [{}, "sedan"],
  [null, "sedan"],
];
for (const [data, want] of cases) {
  check(caseModelPath(data) === MODEL_PATHS[want], `caseModelPath(${JSON.stringify(data)}) is the ${want}`, caseModelPath(data));
}

// The same choice as the page: if either of these changes, caseModelPath
// must change with it (a preload of the wrong model is a wasted download).
const code = (src) => src.replace(/^\s*\/\/.*$/gm, "").replace(/\/\*[\s\S]*?\*\//g, "");
const studio = read("components/StudioApp.tsx");
check(/const vehicleName = \[v\?\.make, v\?\.model\]\.filter\(Boolean\)\.join\(" "\) \|\| d\.vehicle_details \|\| "Vehicle not recorded";/.test(studio)
  && /const v = d\.vehicle_info;/.test(studio), "StudioApp still names the vehicle as caseModelPath does");
check(/bodyType=\{detectBodyType\(vehicleName, data\.vehicle_info\?\.body_type\)\}/.test(read("components/DamageDetectionTab.tsx")),
  "DamageDetectionTab still picks the map's body type as caseModelPath does");
const panelCode = code(panel);
check(/const archetype = detectBodyType\("", bodyType\);/.test(panelCode)
  && /<MapStage modelUrl=\{MODEL_PATHS\[archetype\]\}>[\s\S]{0,200}?<DamageBlueprint3D\s+archetype=\{archetype\}/.test(panelCode),
  "DamageMapPanel draws that body type, and its MapStage is given that archetype's model");
const blueprint = code(read("components/VehicleBlueprint3D.tsx"));
check(/import \{ MODEL_PATHS \} from "@\/lib\/vehicleModels";/.test(blueprint) && !/const MODEL_PATHS/.test(blueprint)
  && /const modelUrl = MODEL_PATHS\[archetype\] \|\| MODEL_PATHS\.sedan;/.test(blueprint) && /useGLTF\(modelUrl\)/.test(blueprint),
  "the 3D map loads its model from the same MODEL_PATHS (useGLTF(MODEL_PATHS[archetype]))");
check(!/useGLTF\.preload\(/.test(blueprint), "and no useGLTF.preload() of all five");

// Which tab the page opens on: one helper for the server page and StudioApp.
const { CASE_TABS, openingTab } = await import("../lib/caseTabs.ts");
for (const [tab, want] of [[undefined, "detection"], ["detection", "detection"], ["annexA", "annexA"], ["cover", "cover"],
  ["annexC", "annexC"], ["foo", "detection"], ["", "detection"], ["AnnexA", "detection"], [["annexA", "cover"], "detection"]]) {
  check(openingTab(tab) === want, `?tab=${JSON.stringify(tab)} opens ${want}`, openingTab(tab));
}
const studioTabs = [...studio.matchAll(/\{ id: "(\w+)", no: \d+, label:/g)].map((m) => m[1]);
check(JSON.stringify(studioTabs) === JSON.stringify(CASE_TABS), "lib/caseTabs.ts CASE_TABS are StudioApp's five tabs, in order", studioTabs.join(","));
const studioCode = code(studio);
check(/import \{ openingTab, type CaseTab \} from "@\/lib\/caseTabs";/.test(studioCode)
  && (studioCode.match(/openingTab\(initialTab\)/g) || []).length === 2 && !/function asCaseTab/.test(studioCode),
  "StudioApp opens the tab openingTab(initialTab) gives (no tab logic of its own)");
const page = code(read("app/reports/[id]/page.tsx"));
check(/import \{ preload \} from "react-dom";/.test(page) && /import \{ caseModelPath \} from "@\/lib\/vehicleModels";/.test(page)
  && /import \{ openingTab \} from "@\/lib\/caseTabs";/.test(page)
  && /if \(openingTab\(tab\) === "detection"\) \{\s*preload\(caseModelPath\(report\.data\), \{ as: "fetch", crossOrigin: "anonymous" \}\);\s*\}/.test(page)
  && /initialTab=\{typeof tab === "string" \? tab : undefined\}/.test(page),
  "the case page preloads caseModelPath(report.data) as a CORS fetch, only when it opens on Damage detection (openingTab, as StudioApp)");
check((page.match(/preload\(/g) || []).length === 1 && page.indexOf("preload(") > page.indexOf('report.status === "intake"'),
  "once, after the redirects (a draft or an untaken public report preloads nothing)");

const stage = panelCode.slice(panelCode.indexOf("function MapStage("), panelCode.indexOf("function useCoarsePointer("));
check(/import \{ preload \} from "react-dom";/.test(panelCode) && /import \{ MODEL_PATHS \} from "@\/lib\/vehicleModels";/.test(panelCode)
  && !/^import \{[^}]*\} from "\.\/VehicleBlueprint3D";/m.test(panelCode),
  "DamageMapPanel takes preload() and MODEL_PATHS from react-dom and lib (still only types from VehicleBlueprint3D)");
check(/function MapStage\(\{ children, modelUrl \}: \{ children: ReactNode; modelUrl: string \}\)/.test(stage)
  && /const \[seen, setSeen\] = useState\(false\);\s*if \(seen\) preload\(modelUrl, \{ as: "fetch", crossOrigin: "anonymous" \}\);/.test(stage)
  && /\{seen \? children : /.test(stage),
  "MapStage preloads the model it draws while rendering, once seen (before the map's own fetch; never in the server's HTML)");
// A preload is used only by a request of the same mode and credentials:
// three's FileLoader (drei useGLTF -> three-stdlib GLTFLoader) fetches with
// credentials 'same-origin', which is what crossOrigin "anonymous" asks for.
const three = read("node_modules/three/build/three.core.js");
check(three.includes("credentials: this.withCredentials ? 'include' : 'same-origin',"),
  "three's FileLoader fetches with credentials 'same-origin' (matches the preload's crossorigin=anonymous)");
const gltf = read("node_modules/three-stdlib/loaders/GLTFLoader.js");
check(/const loader = new FileLoader\(this\.manager\);[\s\S]{0,300}loader\.setWithCredentials\(this\.withCredentials\);/.test(gltf),
  "drei's GLTFLoader loads through that FileLoader (withCredentials false by default)");

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall checks passed");
