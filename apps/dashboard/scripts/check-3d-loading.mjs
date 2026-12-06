#!/usr/bin/env node
/**
 * The 3D map's "Loading 3D asset…" text must not be a drei <Html> used as the
 * Canvas's Suspense fallback. With React 19.3 and @react-three/fiber 9.8,
 * unmounting that fallback when the model resolved threw "Failed to execute
 * 'removeChild' on 'Node'" on every case page (staging, 6 Dec 2026, PR #94).
 * The text is now a plain overlay on the stage, shown until ModelReady (inside
 * the Suspense boundary) says the model is showing. This checks, without a
 * browser, in components/VehicleBlueprint3D.tsx:
 *   - no Suspense fallback in the file is an <Html>; the map's is {null};
 *   - <ModelReady onChange={setModelReady} /> sits inside the map's Suspense;
 *   - ModelReady reports true in a layout effect and false in its clean-up;
 *   - "Loading 3D asset…" is rendered after </Canvas>, only while !modelReady,
 *     and "No damaged parts recorded yet" only once the model is ready.
 *
 *   node apps/dashboard/scripts/check-3d-loading.mjs
 *
 * Prints one line per check and exits 1 if any fails. The live check (the
 * browser console on a staging case page) is in the PR.
 */
import { readFileSync } from "node:fs";

const src = readFileSync(new URL("../components/VehicleBlueprint3D.tsx", import.meta.url), "utf8")
  .replace(/\r\n/g, "\n")
  // Whole-line // comments first: one holds "/assets/*", which would otherwise
  // open a block comment and swallow real code up to the next "*/".
  .replace(/^\s*\/\/.*$/gm, "")
  .replace(/\/\*[\s\S]*?\*\//g, "");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed += 1;
};

// Every fallback={...} prop, up to its matching brace.
const fallbacks = [];
for (const m of src.matchAll(/fallback=\{/g)) {
  let depth = 1;
  let i = m.index + m[0].length;
  while (i < src.length && depth > 0) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") depth -= 1;
    i += 1;
  }
  fallbacks.push(src.slice(m.index + m[0].length, i - 1).trim());
}
check(fallbacks.length >= 1, `the file has a Suspense fallback (${fallbacks.length})`);
check(fallbacks.every((f) => !/<Html\b/.test(f)), "no Suspense fallback is an <Html>");

const map = src.slice(src.indexOf("export function DamageBlueprint3D"));
const suspense = map.match(/<React\.Suspense\s+fallback=\{([^}]*)\}>([\s\S]*?)<\/React\.Suspense>/);
check(Boolean(suspense), "the map has a <React.Suspense> around the model");
check(suspense && suspense[1].trim() === "null", "the map's Suspense fallback is {null}");
check(suspense && /<ModelReady\s+onChange=\{setModelReady\}\s*\/>/.test(suspense[2]), "<ModelReady onChange={setModelReady} /> is inside the map's Suspense");
check(suspense && /<VehicleModel\b/.test(suspense[2]), "the model is inside the same Suspense");

const readyAt = src.indexOf("function ModelReady(");
const ready = readyAt < 0 ? null : [null, src.slice(readyAt, src.indexOf("\n}\n", readyAt))];
check(Boolean(ready), "ModelReady is defined");
check(
  ready && /useLayoutEffect\(\(\)\s*=>\s*\{\s*onChange\(true\);\s*return\s*\(\)\s*=>\s*onChange\(false\);\s*\},\s*\[onChange\]\)/.test(ready[1]),
  "ModelReady: onChange(true) in a layout effect, onChange(false) in its clean-up",
);
check(/const \[modelReady, setModelReady\] = useState\(false\)/.test(map), "the map starts with modelReady = false");

const after = map.slice(map.indexOf("</Canvas>"));
check(map.includes("</Canvas>"), "the map has a </Canvas>");
check(/\{!modelReady && \([\s\S]*?Loading 3D asset…[\s\S]*?\)\}/.test(after), '"Loading 3D asset…" shows after </Canvas> while !modelReady');
check(!map.slice(0, map.indexOf("</Canvas>")).includes("Loading 3D asset"), '"Loading 3D asset…" is not inside the Canvas');
check(/\{modelReady && marks\.length === 0 && /.test(after), '"No damaged parts recorded yet" shows only once the model is ready');

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall checks passed");
