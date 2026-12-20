#!/usr/bin/env node
/**
 * Small fixes batch 11, the dashboard's part:
 *
 *   c9  "Reported to police" is Yes / No / Not known, Not known by default
 *       (lib/policeReport.ts). reported_to_police stays the boolean it
 *       always was, meaning Yes (false, the default, is Not known); a
 *       person's No is false plus said_no: true, which code from before it
 *       reads as Not known -- never as Yes (a rollback is safe). The case
 *       wizard's Parties step and the edit form offer a select instead of a
 *       tick box; the Case record shows Yes or No, and "Not recorded" for
 *       Not known as before. The API's side:
 *       apps/bot-service/scripts/test_small_batch_11.py.
 *
 *   c3  (ANNEX_SENSOR_END on) a parking sensor line worded for the other
 *       end of the car than the case shows is flagged stale by the sync
 *       (Keep or Remove); its note says so, not "part no longer detected"
 *       (lib/annexRows.ts staleNoteText, review R2-L1).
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
const AR = await import("../lib/annexRows.ts");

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

check("policeSectionAnswer reads a stored section: true Yes, said_no No, else Not known", () => {
  const cases = [
    [{ reported_to_police: true }, "Yes"], [{ reported_to_police: false }, "Not known"], [{}, "Not known"],
    [null, "Not known"], [undefined, "Not known"],
    [{ reported_to_police: false, said_no: true }, "No"], [{ said_no: true }, "No"],
    [{ reported_to_police: true, said_no: true }, "Yes"], [{ reported_to_police: false, said_no: false }, "Not known"],
    [{ reported_to_police: "No" }, "No"], [{ reported_to_police: "Not known", said_no: true }, "Not known"],
    [{ reported_to_police: false, said_no: "yes" }, "Not known"],
  ];
  for (const [police, want] of cases) assert.equal(P.policeSectionAnswer(police), want, JSON.stringify(police));
});

check("policeFields: Yes {true, false}, No {false, true}, Not known {false, false}", () => {
  assert.deepEqual(P.policeFields("Yes"), { reported_to_police: true, said_no: false });
  assert.deepEqual(P.policeFields("No"), { reported_to_police: false, said_no: true });
  assert.deepEqual(P.policeFields("Not known"), { reported_to_police: false, said_no: false });
  assert.deepEqual(P.policeFields(true), { reported_to_police: true, said_no: false }, "an old true: Yes");
  assert.deepEqual(P.policeFields(false), { reported_to_police: false, said_no: false }, "an old false: Not known");
  assert.deepEqual(P.policeFields(null), { reported_to_police: false, said_no: false });
});

check("a stored No read the way code from before c9 reads it (a truth test): Not known, never Yes", () => {
  const stored = { police_report: { ...P.policeFields("No") } };
  assert.equal(Boolean(stored.police_report.reported_to_police), false);
  assert.equal(typeof stored.police_report.reported_to_police, "boolean");
});

check("casePoliceAnswer: the Case record's answer, as before for every old case", () => {
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: true } }), "Yes");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: false } }), "Not known",
    "an old unticked box: Not known (shown 'Not recorded'), never No");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: false }, reported_to_authorities: true }),
    "Yes", "the older flat flag still says Yes");
  assert.equal(P.casePoliceAnswer({ reported_to_authorities: true }), "Yes");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: false, said_no: true } }), "No");
  assert.equal(P.casePoliceAnswer({ police_report: { reported_to_police: false, said_no: true }, reported_to_authorities: true }),
    "No", "a person's No stands over the flat flag");
  assert.equal(P.casePoliceAnswer({}), "Not known");
  assert.equal(P.casePoliceAnswer(null), "Not known");
});

// ---- the edit form's payload --------------------------------------------------------------------

function form(fields) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  return fd;
}

check("the edit form sends both fields for each answer; the flat flag only for a Yes", () => {
  for (const [said, yes, no] of [["Yes", true, false], ["No", false, true], ["Not known", false, false]]) {
    const { payload } = F.buildReportPayload(form({ description: "Hit a pole.", reported_to_police: said }));
    assert.equal(payload.police_report.reported_to_police, yes, said);
    assert.equal(payload.police_report.said_no, no, `${said}: said_no`);
    assert.equal(payload.reported_to_authorities, yes, `${said}: the flat flag`);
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

check("every reader goes through lib/policeReport.ts (a No is said_no, not the bool)", () => {
  for (const rel of ["../lib/intake.ts", "../components/CaseRecordDrawer.tsx", "../app/reports/form-payload.ts",
                     "../components/intake/PartiesStep.tsx", "../app/reports/ReportForm.tsx"]) {
    const src = code(rel);
    assert.doesNotMatch(src, /Boolean\(\s*police\.reported_to_police\s*\)/, rel);
    assert.doesNotMatch(src, /checked=\{[^}]*reported_to_police/, rel);
    assert.doesNotMatch(src, /reported_to_police\s*\|\|/, rel);
  }
  const review = code("../lib/fieldReview.ts");
  assert.match(review, /if \(key === POLICE_KEY\) \{\s*const answer = policeSectionAnswer\(data\?\.police_report\);/,
    "the Review step's value: a No is \"No\" (\"you\"), Not known blank");
});

check("the wizard's Parties step and the edit form offer the three answers", () => {
  const parties = code("../components/intake/PartiesStep.tsx");
  assert.match(parties, /value=\{policeSectionAnswer\(police\)\}/);
  assert.match(parties, /setPoliceAnswer\(e\.target\.value as PoliceAnswer\)/);
  assert.match(parties, /police_report: \{ \.\.\.\(d\.police_report \|\| \{\}\), \.\.\.policeFields\(answer\) \}/);
  assert.match(parties, /POLICE_ANSWERS\.map/);
  const edit = code("../app/reports/ReportForm.tsx");
  assert.match(edit, /name="reported_to_police"/);
  assert.match(edit, /defaultValue=\{casePoliceAnswer\(initialData\)\}/);
  assert.doesNotMatch(edit, /name="reported_to_authorities"/, "the old tick box is gone");
});

// lib/intake.ts reaches next/navigation through its imports, so Node can't
// load it here: its save step is checked by its source.
check("the wizard's save sends both fields for the answer; the flat flag only for a Yes", () => {
  const intake = code("../lib/intake.ts");
  assert.match(intake, /const answer = policeSectionAnswer\(police\);/);
  assert.match(intake, /reported_to_authorities: answer === POLICE_YES,/);
  assert.match(intake, /police_report: \{ \.\.\.police, \.\.\.policeFields\(answer\) \}/);
});

check("the Case record: Yes or No, \"Not recorded\" for Not known (as before)", () => {
  const drawer = code("../components/CaseRecordDrawer.tsx");
  assert.match(drawer, /const policeSaid = casePoliceAnswer\(d\);/);
  assert.match(drawer, /policeSaid === POLICE_NOT_KNOWN \? null : policeSaid/);
});

check("the API types say what is stored: the bool as before, and said_no", () => {
  const api = code("../lib/api.ts");
  assert.match(api, /export type PoliceReportDetails = \{\s*reported_to_police\?: boolean;\s*said_no\?: boolean \| null;/);
  assert.doesNotMatch(api, /PoliceStored/);
});

// ---- c3: a stale sensor line's note ----------------------------------------------------------

check("a stale row's note: the sensor still listed, a line for the other end; else its part is gone", () => {
  const parts = [{ part: "Rear Bumper" }, { part: "Parking Sensor" }];
  assert.equal(AR.staleNoteText({ source_part: "Parking Sensor" }, parts), "sensor line for the other end of the car");
  assert.equal(AR.staleNoteText({ source_part: " parking sensor " }, parts), "sensor line for the other end of the car");
  assert.equal(AR.staleNoteText({ source_part: "Parking Sensor" }, [{ part: "Rear Bumper" }]), "part no longer detected");
  assert.equal(AR.staleNoteText({ source_part: "Front Bumper" }, parts), "part no longer detected");
  assert.equal(AR.staleNoteText({ source_part: "Rear Bumper" }, parts), "part no longer detected");
  assert.equal(AR.staleNoteText({ source_part: null }, parts), "part no longer detected");
  assert.equal(AR.staleNoteText({}, []), "part no longer detected");
});

check("the Annex A tab's stale note uses it, with the damage list", () => {
  const tab = code("../components/AnnexATab.tsx");
  assert.match(tab, /<AlertTriangle style=\{\{ width: 11, height: 11 \}\} \/> \{staleNoteText\(item, detected\)\}/);
  assert.match(tab, /const detected = store\.data\.damage_summary \|\| \[\];/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall small batch 11 checks passed");
