#!/usr/bin/env node
/**
 * Small fixes batch 11, the dashboard's part:
 *
 *   c9  "Reported to police" is Yes / No / Not known, Not known by default
 *       (lib/policeReport.ts). Stored as it always was -- true is Yes, false
 *       (the default) Not known -- plus the string "No" for a person's No,
 *       so every case on file reads as before. The case wizard's Parties
 *       step and the edit form offer a select instead of a tick box; the
 *       Case record shows Yes or No, and "Not recorded" for Not known as
 *       before. The API's side: apps/bot-service/scripts/test_small_batch_11.py.
 *
 *   node apps/dashboard/scripts/check-small-batch-11.mjs
 *
 * Unit checks on the helpers (made-up data only), then static checks on the
 * source. Prints one line per check and exits 1 if any fails. Needs Node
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
// The app's own imports name no extension ("../../lib/policeReport").
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const P = await import("../lib/policeReport.ts");
const F = await import("../app/reports/form-payload.ts");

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

// ---- the helpers --------------------------------------------------------------------------------

check("the three answers, Not known first (the default)", () => {
  assert.deepEqual([...P.POLICE_ANSWERS], ["Not known", "Yes", "No"]);
});

check("policeAnswer reads old and new values tolerantly (as the API's schema.police_answer)", () => {
  const cases = [
    [true, "Yes"], [false, "Not known"], [null, "Not known"], [undefined, "Not known"],
    ["Yes", "Yes"], [" yes ", "Yes"], ["ya", "Yes"], ["true", "Yes"],
    ["No", "No"], ["NO", "No"], [" no ", "No"], ["tidak", "No"],
    ["Not known", "Not known"], ["", "Not known"], ["maybe", "Not known"], [1, "Yes"], ["on", "Yes"], ["1", "Yes"],
    [0, "Not known"], [2, "Not known"], ["off", "Not known"],
    [{}, "Not known"],
  ];
  for (const [value, want] of cases) assert.equal(P.policeAnswer(value), want, JSON.stringify(value));
});

check("policeStored: Yes -> true, No -> \"No\", Not known -> false", () => {
  assert.equal(P.policeStored("Yes"), true);
  assert.equal(P.policeStored("No"), "No");
  assert.equal(P.policeStored("Not known"), false);
  assert.equal(P.policeStored(true), true, "an old true stays true");
  assert.equal(P.policeStored(false), false, "an old false stays false");
  assert.equal(P.policeStored(null), false);
});

check("casePoliceAnswer: the Case record's answer, as before for every old case", () => {
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: true } }), "Yes");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: false } }), "Not known",
    "an old unticked box: Not known (shown 'Not recorded'), never No");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: false }, reported_to_authorities: true }),
    "Yes", "the older flat flag still says Yes");
  assert.equal(P.casePoliceAnswer({ reported_to_authorities: true }), "Yes");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: "No" } }), "No");
  assert.equal(P.casePoliceAnswer({}), "Not known");
  assert.equal(P.casePoliceAnswer(null), "Not known");
});

// ---- the edit form's payload --------------------------------------------------------------------

function form(fields) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  return fd;
}

check("the edit form sends each answer as stored; the flat flag only for a Yes", () => {
  for (const [said, stored] of [["Yes", true], ["No", "No"], ["Not known", false]]) {
    const { payload } = F.buildReportPayload(form({ description: "Hit a pole.", reported_to_police: said }));
    assert.equal(payload.police_report.reported_to_police, stored, said);
    assert.equal(payload.reported_to_authorities, stored === true, `${said}: the flat flag`);
  }
});

check("a page loaded before the change (the old tick box) still saves as before", () => {
  let { payload } = F.buildReportPayload(form({ description: "Hit a pole.", reported_to_authorities: "on" }));
  assert.equal(payload.police_report.reported_to_police, true);
  assert.equal(payload.reported_to_authorities, true);
  ({ payload } = F.buildReportPayload(form({ description: "Hit a pole." })));
  assert.equal(payload.police_report.reported_to_police, false, "unticked: false (Not known), as before");
  assert.equal(payload.reported_to_authorities, false);
});

// ---- the source -----------------------------------------------------------------------------------

check("no stored value is tested for truth (a \"No\" would read as Yes)", () => {
  for (const rel of ["../lib/intake.ts", "../components/CaseRecordDrawer.tsx", "../app/reports/form-payload.ts",
                     "../components/intake/PartiesStep.tsx", "../app/reports/ReportForm.tsx"]) {
    const src = code(rel);
    assert.doesNotMatch(src, /Boolean\(\s*police\.reported_to_police\s*\)/, rel);
    assert.doesNotMatch(src, /checked=\{[^}]*reported_to_police/, rel);
    assert.doesNotMatch(src, /reported_to_police\s*\|\|/, rel);
  }
});

check("the wizard's Parties step and the edit form offer the three answers", () => {
  const parties = code("../components/intake/PartiesStep.tsx");
  assert.match(parties, /value=\{policeAnswer\(police\.reported_to_police\)\}/);
  assert.match(parties, /policeStored\(e\.target\.value\)/);
  assert.match(parties, /POLICE_ANSWERS\.map/);
  const edit = code("../app/reports/ReportForm.tsx");
  assert.match(edit, /name="reported_to_police"/);
  assert.match(edit, /defaultValue=\{casePoliceAnswer\(initialData\)\}/);
  assert.doesNotMatch(edit, /name="reported_to_authorities"/, "the old tick box is gone");
});

// lib/intake.ts reaches next/navigation through its imports, so Node can't
// load it here: its save step is checked by its source.
check("the wizard's save keeps each answer as stored; the flat flag only for a Yes", () => {
  const intake = code("../lib/intake.ts");
  assert.match(intake, /const reported = policeStored\(police\.reported_to_police\);/);
  assert.match(intake, /reported_to_authorities: reported === true,/);
  assert.match(intake, /police_report: \{ \.\.\.police, reported_to_police: reported \}/);
});

check("the Case record: Yes or No, \"Not recorded\" for Not known (as before)", () => {
  const drawer = code("../components/CaseRecordDrawer.tsx");
  assert.match(drawer, /const policeSaid = casePoliceAnswer\(d\);/);
  assert.match(drawer, /policeSaid === POLICE_NOT_KNOWN \? null : policeSaid/);
});

check("the API types say what is stored", () => {
  const api = code("../lib/api.ts");
  assert.match(api, /reported_to_police\?: PoliceStored \| null/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall small batch 11 checks passed");
