#!/usr/bin/env node
/**
 * Step 4B, Knowledge > "Learned links" (shadow, admins only): the
 * dashboard's pure rules in lib/learnedLinks.ts --
 *   - the API's answer read field by field (an older server's missing
 *     fields, odd values, nameless rows: 0, null or left out, never an
 *     error; only a real true passes);
 *   - the state shown: not built, "not enough signed-off cases yet" (with
 *     the count and the minimum), none passing, ready, switch off -- and
 *     never a word that the links are used;
 *   - the context, hit band, reasons, percent and weighted-count labels;
 *   - step 4C: a link switched off says so, and "passing" leaves it out
 *     (an older server: the build's own count);
 * and, from the source, that the tab is admin only in the Knowledge tabs
 * and rendered only for admins, loads through the server action (never the
 * browser to the API), and shows no case link, id or name.
 *
 *   node apps/dashboard/scripts/check-learned-links.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts file. No network,
 * no real data.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

const L = await import("../lib/learnedLinks.ts");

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

const BUILD = {
  version: 1,
  built_at: "2026-11-30T12:00:00+00:00",
  fingerprint: "0123456789abcdef",
  as_of: null,
  thresholds: { min_trigger_cases: 5, min_companion_cases: 3, min_signers: 2, min_wilson: 0.4, decay_after_months: 18, decay_weight: 0.5 },
  cases: { signed_off: 9, counted: 7, decayed: 1, left_out: { not_confirmed: 1, practice: 1, asked: 0, after_as_of: 0 } },
  triggers: 12,
  links: 30,
  passing: 2,
};
const LINK = {
  level: "make_body",
  context: { make: "Alphamotors", model_key: null, body_type: "SUV", impact_end: null },
  trigger: "Rear Bumper",
  hit: "heavy",
  companion: "Tail Lamp",
  kind: "part",
  trigger_cases: 6,
  companion_cases: 5,
  trigger_weight: 5.5,
  companion_weight: 4.5,
  prompted_cases: 1,
  dismissed_cases: 0,
  signers: 2,
  rate: 0.8182,
  wilson_low: 0.4365,
  passes: true,
  why_not: [],
  last_seen: "2026-11-20",
};
const ANSWER = { switch: "on", shadow: true, state: "ready", needed_cases: 5, build: BUILD, top: [LINK] };

check("a full answer is read as sent", () => {
  const v = L.normalizeLearnedLinks(ANSWER);
  assert.equal(v.switch, "on");
  assert.equal(v.state, "ready");
  assert.equal(v.needed_cases, 5);
  assert.deepEqual(v.build.cases, BUILD.cases);
  assert.deepEqual(v.build.thresholds, BUILD.thresholds);
  assert.equal(v.build.fingerprint, "0123456789abcdef");
  assert.equal(v.build.built_at, BUILD.built_at);
  assert.deepEqual([v.build.links, v.build.passing, v.build.triggers], [30, 2, 12]);
  assert.equal(v.top.length, 1);
  // Step 4C's switched_off: false when the server doesn't say (only a real true).
  assert.deepEqual(v.top[0], { ...LINK, switched_off: false });
});

check("4C: a link switched off says so; passing leaves it out", () => {
  const v = L.normalizeLearnedLinks({ ...ANSWER, passing: 1, switched_off: 1, top: [{ ...LINK, switched_off: true }] });
  assert.equal(v.top[0].switched_off, true);
  assert.equal(v.passing, 1);
  assert.equal(v.switched_off, 1);
  const s = L.stateText(v);
  assert.equal(s.title, "1 link pass every rule");
  assert.match(s.body, /1 passing link switched off \(Settings > AI accuracy > Measure\) not counted/);
  assert.equal(L.normalizeLearnedLinks({ ...ANSWER, top: [{ ...LINK, switched_off: "true" }] }).top[0].switched_off, false);
  const old = L.normalizeLearnedLinks(ANSWER);
  assert.equal(old.passing, 2, "an older server: the build's own count");
  assert.equal(old.switched_off, 0);
  assert.doesNotMatch(L.stateText(old).body, /switched off/);
  const tab = readFileSync(new URL("../app/knowledge/LearnedLinksTab.tsx", import.meta.url), "utf8");
  assert.match(tab, /view\?\.passing \?\? build\.passing/);
  assert.match(tab, /switched off/);
});

check("an empty or odd answer is 'not built', empty lists, never an error", () => {
  for (const body of [null, undefined, "x", 3, [], {}, { build: "x", top: "y" }, { state: "ready" }]) {
    const v = L.normalizeLearnedLinks(body);
    assert.equal(v.state, "not_built");
    assert.equal(v.build, null);
    assert.deepEqual(v.top, []);
    assert.equal(v.switch, "on");
    assert.equal(v.needed_cases, 5);
  }
});

check("odd fields: counts 0, rates kept within 0-100%, only a real true passes, nameless rows left out", () => {
  const v = L.normalizeLearnedLinks({
    state: "mystery",
    build: { ...BUILD, fingerprint: "<b>x</b>", cases: { counted: -3, signed_off: "9" }, thresholds: { min_trigger_cases: "x" } },
    top: [
      { ...LINK, passes: "true", rate: 3, wilson_low: -1, why_not: ["wilson", 4, null], last_seen: "20 Nov", kind: "x" },
      { ...LINK, trigger: "  " },
      { ...LINK, companion: null },
      "x",
    ],
  });
  assert.equal(v.state, "none_pass", "an unknown state with a build: none passing, never 'ready'");
  assert.equal(v.build.fingerprint, "");
  assert.equal(v.build.cases.counted, 0);
  assert.equal(v.build.cases.signed_off, 0);
  assert.equal(v.build.thresholds.min_trigger_cases, 5);
  assert.equal(v.top.length, 1);
  const t = v.top[0];
  assert.equal(t.passes, false);
  assert.equal(t.rate, 1);
  assert.equal(t.wilson_low, 0);
  assert.deepEqual(t.why_not, ["wilson"]);
  assert.equal(t.last_seen, null);
  assert.equal(t.kind, "part");
});

check("the switch: only 'off' is off", () => {
  assert.equal(L.normalizeLearnedLinks({ switch: "off" }).switch, "off");
  assert.equal(L.normalizeLearnedLinks({ switch: "OFF?" }).switch, "on");
});

const view = (over) => L.normalizeLearnedLinks({ ...ANSWER, ...over });

check("few cases: an honest 'not enough signed-off cases yet', with the count and the minimum", () => {
  const s = L.stateText(view({ state: "not_enough_cases", build: { ...BUILD, cases: { ...BUILD.cases, counted: 1 }, passing: 0 } }));
  assert.equal(s.title, "Not enough signed-off cases yet");
  assert.match(s.body, /1 confirmed signed-off case so far/);
  assert.match(s.body, /at least 5 cases/);
  assert.match(s.body, /too few to mean anything/);
});

check("the other states, and the switch off", () => {
  assert.equal(L.stateText(L.normalizeLearnedLinks({})).title, "Not built yet");
  assert.equal(L.stateText(view({ state: "none_pass" })).title, "No link passes yet");
  const ready = L.stateText(view({}));
  assert.equal(ready.title, "2 links pass every rule");
  assert.match(ready.body, /From 7 confirmed signed-off cases/);
  const off = L.stateText(view({ switch: "off" }));
  assert.equal(off.title, "The daily rebuild is switched off");
  assert.match(off.body, /LEARNED_LINKS_REBUILD/);
});

check("no state says the links are used", () => {
  for (const state of ["not_built", "not_enough_cases", "none_pass", "ready"]) {
    for (const sw of ["on", "off"]) {
      const s = L.stateText(view({ state, switch: sw }));
      const words = `${s.title} ${s.body}`;
      assert.doesNotMatch(words, /\b(is|are) (now )?(used|applied|suggested)\b|live|turned on for/i, words);
    }
  }
  assert.match(L.stateText(view({})).body, /nothing uses them yet/);
});

check("the labels: context, hit band, reasons, percent, weighted counts", () => {
  assert.equal(L.contextLabel(LINK), "Make + body: Alphamotors SUV");
  assert.equal(
    L.contextLabel({ level: "make_model_body", context: { make: "Alphamotors", model_key: "modelone", body_type: "SUV", impact_end: null } }),
    "Make + model + body: Alphamotors modelone SUV",
  );
  assert.equal(L.contextLabel({ level: "body_end", context: { make: null, model_key: null, body_type: "Sedan", impact_end: "rear" } }), "Body + impact end: Sedan rear hit");
  assert.equal(L.contextLabel({ level: "all", context: {} }), "All cars");
  assert.equal(L.hitLabel("any"), "any hit");
  assert.equal(L.hitLabel("heavy"), "heavy hit or harder");
  for (const r of ["trigger_cases", "companion_cases", "signers", "wilson", "fitting_unguarded"]) {
    assert.notEqual(L.reasonText(r), r, r);
  }
  assert.equal(L.reasonText("mystery"), "mystery");
  assert.equal(L.percent(0.4365), "44%");
  assert.equal(L.percent(1.5), "100%");
  assert.equal(L.percent(-1), "0%");
  assert.equal(L.weight(4.5), "4.5");
  assert.equal(L.weight(5), "5");
  assert.equal(L.plural(1, "case"), "1 case");
  assert.equal(L.plural(2, "case"), "2 cases");
});

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

check("the tab is admin only in Knowledge, and rendered only for admins", () => {
  const client = read("../app/knowledge/KnowledgeClient.tsx");
  assert.match(client, /import \{ LearnedLinksTab \} from "\.\/LearnedLinksTab";/);
  assert.match(client, /\{ id: "learned", label: "Learned links", icon: Waypoints, adminOnly: true \}/);
  assert.match(client, /admin \|\| !t\.adminOnly/);
  assert.match(client, /\{tab === "learned" && admin && <LearnedLinksTab \/>\}/);
});

check("it loads through the server action, never the browser to the API", () => {
  const tab = read("../app/knowledge/LearnedLinksTab.tsx");
  assert.match(tab, /getLearnedLinksAction/);
  assert.doesNotMatch(tab, /apiFetch|fetch\(/, "the browser never calls the API itself");
  const actions = read("../app/knowledge/actions.ts");
  assert.match(actions, /^"use server";/);
  assert.match(actions, /\/admin\/learned-links\?top=50/);
  assert.match(actions, /normalizeLearnedLinks\(await res\.json\(\)\)/);
  assert.match(actions, /unstable_rethrow\(err\);\s*return \{ error: err instanceof Error \? err\.message : "Failed to load the learned links" \}/);
});

check("counts only: the tab links to no case and names no one", () => {
  const tab = read("../app/knowledge/LearnedLinksTab.tsx");
  assert.doesNotMatch(tab, /\/reports\//);
  assert.doesNotMatch(tab, /next\/link/);
  assert.doesNotMatch(tab, /report_id|our_ref|plate|signed_by/);
  assert.match(tab, /nothing uses it yet/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL LEARNED LINKS CHECKS PASSED");
