#!/usr/bin/env node
/**
 * Step 4C, Settings > AI accuracy > "Measure" (admins only): the dashboard's
 * pure rules in lib/measure.ts --
 *   - the API's answer read field by field (an older server's missing
 *     fields, odd values, nameless rows: 0, null or left out, never an
 *     error; only a real true is weak, passing or switchable; a row that
 *     can't be switched carries no key);
 *   - the honest states of the learned links: off, not built, no shadow
 *     data, ready -- always "in shadow", never a word that they are used;
 *   - the auto-pause line (off by default, its rule, once per learned-links
 *     build, its last run's Malaysia day, links left on because they pass
 *     at another level or hit band the cars use, as Knowledge > Learned
 *     links counts passing), who switched ("an admin" / "auto-pause", never
 *     a name), the reasons an admin may pick for each change (the API's
 *     list), which
 *     switch a row offers, the version (with what the read sent), release
 *     and library labels, percent (never rounded up to the 20% bar);
 * and, from the source, that the section sits on the admin-only AI accuracy
 * page, loads and switches through the server actions (never the browser to
 * the API), and shows no case link, id or name.
 *
 *   node apps/dashboard/scripts/check-measure.mjs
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

const M = await import("../lib/measure.ts");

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

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

// Made-up keys and counts, as the API sends them.
const WEAK = {
  pair: "Rear Bumper>Boot Lid",
  trigger_key: "Rear Bumper",
  companion_key: "Boot Lid",
  trigger: "Rear Bumper",
  companion: "Boot Lid",
  kind: "part",
  level: "make_model_body",
  hit: "heavy",
  showings: 12,
  hits: 2,
  hit_rate: 0.1667,
  dismissed: 3,
  passes: false,
  weak: true,
  passing_elsewhere: false,
  switchable: true,
  switch: "on",
  switched_by: null,
};
const TYPED = {
  ...WEAK,
  pair: null,
  trigger_key: null,
  companion_key: null,
  trigger: "Bonnet",
  companion: "Other / Not Listed (a typed name)",
  switchable: false,
  level: "all",
  hit: "any",
};
const OFF = {
  pair: "Bonnet>component:c-0a1b2c3d4e5f6a7b",
  trigger_key: "Bonnet",
  companion_key: "component:c-0a1b2c3d4e5f6a7b",
  trigger: "Bonnet",
  companion: "Other / Not Listed: Made-up Bracket",
  state: "off",
  by: "auto_pause",
  on: "2026-11-30",
  reason: "auto_pause",
  in_build: true,
};
const ANSWER = {
  learned_links: {
    switch: "on",
    shadow: true,
    state: "ready",
    built_at: "2026-11-30T12:00:00+00:00",
    fingerprint: "0123456789abcdef",
    counted_cases: 12,
    measured: 2,
    weak: 1,
    links: [WEAK, TYPED],
    off: [OFF],
    history: [OFF, { ...OFF, state: "on", by: "admin", reason: "checked_fine", in_build: undefined }],
    reasons: { wrong_pair: "The parts don't go together", rarely_right: "Rarely right", checking: "Checking it", checked_fine: "Checked: it is fine", other: "Another reason" },
    reasons_for: { off: ["wrong_pair", "rarely_right", "checking", "other"], on: ["checked_fine", "other"] },
    auto_pause: {
      switch: "off",
      rule: { min_showings: 10, max_rate: 0.2 },
      last_run: null,
      would_pause: 3,
      passing_elsewhere: 0,
      not_switchable: 1,
    },
  },
  components: {
    cases: 14,
    total: 1,
    rows: [
      {
        key: "Rear Bumper",
        component: "Rear Bumper",
        kept: 13,
        removed: 1,
        missed: 0,
        from_suggestion: 0,
        dismissed: 0,
        left: 0,
        cases: 14,
        ai_found: 14,
        hit_rate: 0.9286,
        found_rate: 1,
        suggested: 0,
        suggestion_rate: null,
      },
    ],
  },
  versions: {
    cases: 3,
    groups_total: 2,
    groups: [
      {
        stamped: true,
        version: { profile: "aaaaaaaaaaaa", links: "L1:aaaaaaaa", car_map: null, prompt: "v1", read_hash: "1a2b3c4d", learned_links: null, kits: null },
        library: { from: 1, to: 4 },
        releases: ["v2026.12.05", "v2026.12.01"],
        first_month: "2026-10",
        last_month: "2026-11",
        cases: 2,
        damage: { kept: 5, removed: 1, added: 3 },
        rates: { parts_kept: 0.5556, parts_removed: 0.1111, parts_added: 0.3333 },
        suggestions: { shown: 6, added: 2, dismissed: 3, hit_rate: 0.3333 },
      },
      {
        stamped: false,
        version: null,
        library: null,
        releases: [],
        first_month: "2026-08",
        last_month: "2026-08",
        cases: 1,
        damage: { kept: 1, removed: 0, added: 0 },
        rates: { parts_kept: 1, parts_removed: 0, parts_added: 0 },
        suggestions: { shown: 0, added: 0, dismissed: 0, hit_rate: null },
      },
    ],
  },
};

check("a full answer is read as sent", () => {
  const v = M.normalizeMeasure(ANSWER);
  const ll = v.learned_links;
  assert.equal(ll.state, "ready");
  assert.equal(ll.switch, "on");
  assert.equal(ll.fingerprint, "0123456789abcdef");
  assert.deepEqual([ll.counted_cases, ll.measured, ll.weak], [12, 2, 1]);
  assert.deepEqual(ll.links[0], WEAK);
  assert.deepEqual(ll.links[1], TYPED);
  assert.deepEqual(ll.off[0], OFF);
  assert.equal(ll.history.length, 2);
  assert.equal(ll.history[1].in_build, false);
  assert.deepEqual(ll.auto_pause, ANSWER.learned_links.auto_pause);
  assert.deepEqual(ll.reasons_for, ANSWER.learned_links.reasons_for);
  assert.deepEqual(v.components, ANSWER.components);
  assert.deepEqual(v.versions, ANSWER.versions);
});

check("an empty or odd answer: the links 'off' or 'not built', empty lists, never an error", () => {
  for (const body of [null, undefined, "x", 3, [], {}, { learned_links: "x", components: [], versions: 7 }]) {
    const v = M.normalizeMeasure(body);
    assert.equal(v.learned_links.state, "off");
    assert.equal(v.learned_links.switch, "off");
    assert.deepEqual(v.learned_links.links, []);
    assert.deepEqual(v.learned_links.off, []);
    assert.deepEqual(v.learned_links.reasons, M.REASONS_DEFAULT);
    assert.deepEqual(v.learned_links.reasons_for, M.REASONS_FOR_DEFAULT);
    assert.deepEqual(v.learned_links.auto_pause.rule, M.RULE_DEFAULT);
    assert.equal(v.learned_links.auto_pause.switch, "off");
    assert.deepEqual(v.components.rows, []);
    assert.deepEqual(v.versions.groups, []);
  }
  assert.equal(M.normalizeMeasure({ learned_links: { switch: "on", state: "mystery" } }).learned_links.state, "not_built");
  assert.equal(M.normalizeMeasure({ learned_links: { switch: "off", state: "ready" } }).learned_links.state, "off");
});

check("odd fields: counts 0, rates within 0-100%, only a real true, no key on a row that can't be switched", () => {
  const v = M.normalizeMeasure({
    learned_links: {
      switch: "on",
      state: "ready",
      fingerprint: "<b>x</b>",
      links: [
        { ...WEAK, showings: -4, hits: "2", hit_rate: 3, weak: "true", passes: 1, switch: "OFF?", switched_by: "Pat", passing_elsewhere: 1 },
        { ...WEAK, switchable: "true" },
        { ...WEAK, pair: "" },
        { ...WEAK, trigger: "  " },
        { ...WEAK, companion: null },
        "x",
      ],
      off: [{ ...OFF, trigger_key: null }, { ...OFF, on: "30 Nov", by: "someone", reason: "" }],
      reasons: { wrong_pair: "Wrong", "Bad Code": "x", other: "  " },
      reasons_for: { off: ["wrong_pair", "Bad Code", 3], on: "checked_fine" },
      auto_pause: { switch: "ON", rule: { min_showings: "x", max_rate: -1 }, would_pause: -2, last_run: { paused: "4", at: 5, on: "30 Nov" } },
    },
  });
  const ll = v.learned_links;
  assert.equal(ll.fingerprint, null);
  assert.equal(ll.links.length, 3, "nameless rows left out");
  const [a, b, c] = ll.links;
  assert.deepEqual([a.showings, a.hits, a.hit_rate, a.weak, a.passes, a.switch, a.switched_by, a.passing_elsewhere], [0, 0, 1, false, false, "on", null, false]);
  for (const row of [b, c]) {
    assert.equal(row.switchable, false);
    assert.equal(row.pair, null);
    assert.equal(row.trigger_key, null);
    assert.equal(row.companion_key, null);
  }
  assert.equal(ll.off.length, 1, "a change with no key left out");
  assert.deepEqual([ll.off[0].on, ll.off[0].by, ll.off[0].reason], [null, "admin", "other"]);
  assert.deepEqual(ll.reasons, { wrong_pair: "Wrong" });
  assert.deepEqual(ll.reasons_for, { off: ["wrong_pair"], on: M.REASONS_FOR_DEFAULT.on });
  assert.equal(ll.auto_pause.switch, "off", "only 'on' is on");
  assert.deepEqual(ll.auto_pause.rule, M.RULE_DEFAULT);
  assert.equal(ll.auto_pause.would_pause, 0);
  assert.deepEqual(ll.auto_pause.last_run, { at: null, on: null, weak: 0, paused: 0, already_off: 0, admin_set: 0, passing_elsewhere: 0, not_switchable: 0 });
  const g = M.normalizeMeasure({
    versions: { groups: [{ stamped: true, version: "x" }, { stamped: "yes", version: { profile: "p" } }, { library: { from: 7, to: 2 }, first_month: "Nov", releases: ["v1", 3, " ", "v2", "v3", "v4", "v5", "v6"] }] },
  }).versions.groups;
  assert.deepEqual([g[0].stamped, g[0].version], [false, null]);
  assert.deepEqual([g[1].stamped, g[1].version], [false, null]);
  assert.deepEqual(g[2].library, { from: 2, to: 7 });
  assert.equal(g[2].first_month, null);
  assert.deepEqual(g[2].releases, ["v1", "v2", "v3", "v4", "v5"], "release tags only, at most 5");
  assert.deepEqual(g[0].releases, []);
});

const links = (over) => M.normalizeMeasure({ learned_links: { ...ANSWER.learned_links, ...over } }).learned_links;

check("the honest states: off, not built, no shadow data, ready -- always in shadow, never 'used'", () => {
  const off = M.linksStateText(links({ switch: "off" }));
  assert.match(off.body, /LEARNED_LINKS_REBUILD is off/);
  const nb = M.linksStateText(links({ state: "not_built" }));
  assert.equal(nb.title, "Not built yet");
  assert.doesNotMatch(nb.body, /once a day/);
  const none = M.linksStateText(links({ state: "no_showings", links: [] }));
  assert.equal(none.title, "No shadow data yet");
  const ready = M.linksStateText(links({}));
  assert.equal(ready.title, "2 learned links measured, 1 weak");
  assert.match(ready.body, /From 12 confirmed signed-off cases/);
  for (const s of [none, ready, M.linksStateText(links({ state: "not_built" }))]) {
    assert.match(s.body, /In shadow: nobody sees learned links yet/);
    assert.match(s.body, /not people's answers to a real suggestion/);
  }
  for (const s of [off, none, ready]) {
    assert.doesNotMatch(`${s.title} ${s.body}`, /\b(is|are) (now )?(used|applied)\b|turned on for/i);
  }
});

check("the auto-pause line: off by default, its rule, once per build, what it would pause, its last run", () => {
  const off = M.autoPauseText(links({}).auto_pause);
  assert.match(off, /^The auto-pause is off \(LEARNED_LINKS_AUTO_PAUSE\)/);
  assert.match(off, /at least 10 showings and a hit rate under 20%, once per learned-links build\./);
  assert.match(off, /leaves a link on when the same parts pass at another level or hit band the cars use \(a passing link in Knowledge > Learned links\)/);
  assert.match(off, /It would pause 3 links now\./);
  assert.doesNotMatch(off, /once a day|nightly/);
  const on = M.autoPauseText({
    ...links({}).auto_pause,
    switch: "on",
    would_pause: 0,
    passing_elsewhere: 2,
    last_run: { at: "2026-11-30T17:30:00+00:00", on: "2026-12-01", weak: 4, paused: 1, already_off: 2, admin_set: 1, passing_elsewhere: 2, not_switchable: 0 },
  });
  assert.match(on, /^The auto-pause is on/);
  assert.match(on, /never touches a link an admin switched/);
  assert.match(on, /Last run 2026-12-01 \(Malaysia time\): 1 link paused, 1 left to an admin's switch\./, "the Malaysia day, not the UTC one");
  assert.match(on, /It would pause nothing now\. 2 weak links left on: the same parts pass at another level or hit band the cars use\./);
  assert.doesNotMatch(on, /once a day|nightly/);
  assert.match(M.autoPauseText({ ...links({}).auto_pause, switch: "on" }), /It hasn't run yet\./);
});

check("who, why and which switch: never a name; the reasons fit the change", () => {
  assert.equal(M.byLabel("admin"), "an admin");
  assert.equal(M.byLabel("auto_pause"), "auto-pause");
  assert.equal(M.reasonLabel("auto_pause", M.REASONS_DEFAULT), "Auto-pause: a weak link");
  assert.equal(M.reasonLabel("checking", M.REASONS_DEFAULT), "Checking it");
  assert.equal(M.reasonLabel("mystery", {}), "mystery");
  assert.deepEqual(M.reasonChoices("off", M.REASONS_DEFAULT).map(([c]) => c), ["wrong_pair", "rarely_right", "checking", "other"]);
  assert.deepEqual(M.reasonChoices("on", M.REASONS_DEFAULT).map(([c]) => c), ["checked_fine", "other"]);
  assert.deepEqual(M.reasonChoices("off", { wrong_pair: "Wrong" }), [["wrong_pair", "Wrong"]]);
  // The API's list for each change wins (it refuses any other).
  assert.deepEqual(M.reasonChoices("on", M.REASONS_DEFAULT, { off: ["wrong_pair"], on: ["other"] }).map(([c]) => c), ["other"]);
  for (const code of M.REASONS_FOR_DEFAULT.on) assert.ok(!["wrong_pair", "rarely_right", "checking"].includes(code), code);
  assert.equal(M.switchOffer({ switchable: true, switch: "on" }), "off");
  assert.equal(M.switchOffer({ switchable: true, switch: "off" }), "on");
  assert.equal(M.switchOffer({ switchable: false, switch: "on" }), null);
});

check("the labels: versions, releases, library range, level, percent, plural", () => {
  const [a, none] = M.normalizeMeasure(ANSWER).versions.groups;
  assert.equal(M.versionLabel(a), "profile aaaaaaaaaaaa · link table L1:aaaaaaaa · prompt v1 · read sent 1a2b3c4d");
  assert.equal(M.releasesLabel(a.releases), "releases v2026.12.05, v2026.12.01");
  assert.equal(M.releasesLabel(["v2026.12.06"]), "release v2026.12.06");
  assert.equal(M.releasesLabel([]), "");
  assert.equal(M.versionLabel(none), "No stamp (signed off before stamps were kept)");
  assert.equal(M.versionLabel({ stamped: true, version: { profile: null, links: null, car_map: null, prompt: null, read_hash: null, learned_links: null, kits: null } }), "Everything off or unknown");
  assert.equal(M.libraryLabel({ from: 1, to: 4 }), "library 1–4");
  assert.equal(M.libraryLabel({ from: 5, to: 5 }), "library 5");
  assert.equal(M.libraryLabel(null), "");
  assert.equal(M.levelLabel("make_model_body"), "Make + model + body");
  assert.equal(M.levelLabel("all"), "All cars");
  // Never rounded up: a rate under the 20% bar never reads "20%".
  assert.equal(M.percent(0.1667), "16.6%");
  assert.equal(M.percent(0.1961), "19.6%");
  assert.equal(M.percent(0.1999), "19.9%");
  assert.equal(M.percent(0.2), "20%");
  assert.equal(M.percent(0.29), "29%");
  assert.equal(M.percent(0.4365), "43.6%");
  assert.equal(M.percent(0), "0%");
  assert.equal(M.percent(null), "—");
  assert.equal(M.percent(1.5), "100%");
  assert.equal(M.percent(-1), "0%");
  assert.equal(M.plural(1, "case"), "1 case");
  assert.equal(M.plural(2, "case"), "2 cases");
});

check("the section sits on the admin-only AI accuracy page", () => {
  const page = read("../app/settings/ai-accuracy/page.tsx");
  assert.match(page, /if \(!isAdminUser\(me\)\) return <AdminOnly \/>;/);
  assert.match(page, /<AiAccuracyClient /);
  const client = read("../app/settings/AiAccuracyClient.tsx");
  assert.match(client, /import \{ MeasureSection \} from "\.\/MeasureSection";/);
  assert.match(client, /<MeasureSection \/>/);
});

check("it loads and switches through the server actions, never the browser to the API", () => {
  const section = read("../app/settings/MeasureSection.tsx");
  assert.match(section, /^"use client";/);
  assert.match(section, /import \{ getL1RulesAction, getMeasureAction, setL1RuleSwitchAction, setLinkSwitchAction \} from "\.\/ai-accuracy\/actions";/);
  assert.doesNotMatch(section, /apiFetch|fetch\(/, "the browser never calls the API itself");
  const actions = read("../app/settings/ai-accuracy/actions.ts");
  assert.match(actions, /^"use server";/);
  assert.match(actions, /\/admin\/ai-accuracy\/measure`/);
  assert.match(actions, /\/admin\/link-switches`/);
  assert.match(actions, /return normalizeMeasure\(await res\.json\(\)\);/);
  assert.match(actions, /!\/\^\[a-z_\]\{1,40\}\$\/\.test\(reason\)/, "the reason is a code, never free text");
  assert.match(actions, /key\.length <= 120 && !key\.includes\(">"\)/);
  assert.match(actions, /body: JSON\.stringify\(\{ trigger, companion, state, reason \}\)/);
  for (const fn of ["getMeasureAction", "setLinkSwitchAction"]) {
    const body = actions.slice(actions.indexOf(`export async function ${fn}`));
    assert.match(body.slice(0, 2400), /unstable_rethrow\(err\);/, `${fn} lets a sign-in redirect through`);
  }
});

check("counts only: the section links to no case and names no one; a switch needs a reason", () => {
  const section = read("../app/settings/MeasureSection.tsx");
  assert.doesNotMatch(section, /\/reports\//);
  assert.doesNotMatch(section, /next\/link/);
  assert.doesNotMatch(section, /report_id|our_ref|plate|signed_by|changed_by|user_name|email/);
  assert.match(section, /disabled=\{busy \|\| !reason\}/);
  assert.match(section, /reasonChoices\(to, reasons, reasonsFor\)/, "the reasons the API takes for each change");
  assert.match(section, /Day \(MYT\)/);
  assert.match(section, /days in Malaysia time/);
  assert.match(section, /weak here; passes in Learned links, left on/);
  assert.match(section, /releasesLabel\(g\.releases\)/);
  assert.match(section, /can&apos;t be switched/);
  // Review-l1 L2: keyed by its direction, a row's control starts again (no
  // reason kept for the other change) once the link is switched.
  assert.match(section, /<SwitchControl\s+key=\{offer\}\s+to=\{offer\}/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL MEASURE CHECKS PASSED");
