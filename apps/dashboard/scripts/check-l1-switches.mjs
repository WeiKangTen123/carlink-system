#!/usr/bin/env node
/**
 * The L1 rule switches (plans/2026-11-23-report-and-parts/L1-switch-plan.md),
 * Settings > AI accuracy > Measure > "L1 linked-part rules" (admins only):
 * the dashboard's pure rules in lib/l1Rules.ts --
 *   - the API's answer read field by field (an older server's missing
 *     fields, odd values, malformed rules: 0, null or left out, never an
 *     error; only a real "on" is on; no stamp while the switch is off; a
 *     reason is a code, never free text);
 *   - what the card says: the switch off on this server (every rule as
 *     before, no switch offered, the rules recorded off named but not
 *     applied), on (how many are off), linked parts off;
 *   - a change the server action may send (a rule of the API's form, off /
 *     on, a reason code -- never free text); what the card says when a
 *     switch changed nothing;
 *   - the rule names, link types, the rules shown (an off rule always on
 *     screen);
 *   - Measure's "versions side by side" naming the L1 rules off only on a
 *     group whose stamps have it (an older group reads as before);
 * and, from the source, that the card sits in the Measure section on the
 * admin-only AI accuracy page, loads and switches through the server
 * actions (never the browser to the API), offers a switch only while the
 * server's switch is on and only with a reason -- picked again after each
 * switch (review-l1 L2: the control keyed by its direction) --, waits while
 * it loads or switches, says "an admin" (never a name), and links to no
 * case.
 *
 *   node apps/dashboard/scripts/check-l1-switches.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files. No network,
 * no real data.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

const L = await import("../lib/l1Rules.ts");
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

// Made-up counts, as the API sends them.
const BEAM = {
  rule: "L1:rear-bumper>beam",
  parent: "Rear Bumper",
  child: "Rear Bumper Beam",
  type: "behind",
  area: "rear",
  suggested: 4,
  added: 1,
  dismissed: 2,
  left: 1,
  added_rate: 0.25,
  shadow_worked_out: 0,
  shadow_on_list: 0,
  shadow_rate: null,
  switch: "off",
  by: "admin",
  on: "2026-12-01",
  reason: "wrong_pair",
};
const LAMP = {
  rule: "L1:rear-bumper>tail-lamp",
  parent: "Rear Bumper",
  child: "Tail Lamp (left or right)",
  type: "attached",
  area: "rear",
  suggested: 0,
  added: 0,
  dismissed: 0,
  left: 0,
  added_rate: null,
  shadow_worked_out: 3,
  shadow_on_list: 2,
  shadow_rate: 0.6667,
  switch: "on",
  by: null,
  on: null,
  reason: null,
};
const OFF_NOW = { rule: "L1:rear-bumper>beam", parent: "Rear Bumper", child: "Rear Bumper Beam", in_table: true, state: "off", by: "admin", on: "2026-12-01", reason: "wrong_pair" };
const OLD = { rule: "L0:old-rule", parent: null, child: null, in_table: false, state: "off", by: "admin", on: "2026-11-30", reason: "other" };
const ANSWER = {
  switch: "on",
  links: "on",
  table: "L1",
  rules_total: 95,
  cases: 12,
  stamp: "1:e02f0637",
  rules: [BEAM, LAMP],
  off: [OFF_NOW, OLD],
  history: [OFF_NOW, { ...OFF_NOW, state: "on", reason: "checked_fine" }, OLD],
  reasons: { ...L.L1_REASONS_DEFAULT },
  reasons_for: { off: ["wrong_pair", "rarely_right", "checking", "other"], on: ["checked_fine", "other"] },
};

check("the API's answer read as sent", () => {
  const v = L.normalizeL1Rules(ANSWER);
  assert.equal(v.switch, "on");
  assert.equal(v.links, "on");
  assert.deepEqual([v.table, v.rules_total, v.cases, v.stamp], ["L1", 95, 12, "1:e02f0637"]);
  assert.deepEqual(v.rules[0], {
    rule: "L1:rear-bumper>beam", parent: "Rear Bumper", child: "Rear Bumper Beam", type: "behind", area: "rear",
    suggested: 4, added: 1, dismissed: 2, left: 1, added_rate: 0.25, shadow_worked_out: 0, shadow_on_list: 0,
    shadow_rate: null, switch: "off", on: "2026-12-01", reason: "wrong_pair",
  });
  assert.deepEqual([v.rules[1].switch, v.rules[1].on, v.rules[1].reason, v.rules[1].shadow_rate], ["on", null, null, 0.6667]);
  assert.deepEqual(v.off[0], { rule: "L1:rear-bumper>beam", parent: "Rear Bumper", child: "Rear Bumper Beam", in_table: true, state: "off", on: "2026-12-01", reason: "wrong_pair" });
  assert.deepEqual(v.off[1], { rule: "L0:old-rule", parent: null, child: null, in_table: false, state: "off", on: "2026-11-30", reason: "other" });
  assert.deepEqual(v.history.map((c) => c.state), ["off", "on", "off"]);
  assert.deepEqual(v.reasons_for, ANSWER.reasons_for);
  assert.ok(!("by" in v.rules[0]) && !("by" in v.off[0]), "no 'by' field kept: the card always says 'an admin'");
});

check("an older server's answer, or none: zeros and empty lists, never an error", () => {
  for (const body of [null, undefined, "x", 7, [], {}]) {
    const v = L.normalizeL1Rules(body);
    assert.equal(v.switch, "off");
    assert.equal(v.links, "off");
    assert.deepEqual([v.table, v.rules_total, v.cases, v.stamp], [null, 0, 0, null]);
    assert.deepEqual([v.rules, v.off, v.history], [[], [], []]);
    assert.deepEqual(v.reasons, L.L1_REASONS_DEFAULT);
    assert.deepEqual(v.reasons_for, L.L1_REASONS_FOR_DEFAULT);
  }
});

check("odd values: only a real 'on' is on; malformed rules, nameless rows and free-text reasons left out", () => {
  const v = L.normalizeL1Rules({
    switch: "ON",
    links: "maybe",
    stamp: "1:e02f0637",
    rules: [
      { ...BEAM, rule: "rear-bumper>beam" },
      { ...BEAM, rule: "L1:rear bumper>beam" },
      { ...BEAM, rule: "L1:x;drop" },
      { ...BEAM, parent: "" },
      { ...BEAM, suggested: -3, added: 9, dismissed: "2", left: NaN, added_rate: 4, switch: "OFF", reason: "Because I said so" },
      { ...LAMP, switch: "off", reason: "Because I said so", on: "1 Dec" },
      null,
      "L1:rear-bumper>beam",
    ],
    off: [{ ...OFF_NOW, rule: "<script>" }, { ...OFF_NOW, state: "on" }, { ...OLD, parent: "Leaked", child: "Leaked" }],
    history: [{ ...OFF_NOW, reason: "free text here" }],
    reasons: { wrong_pair: "Wrong", "Not A Code": "x", other: "" },
    reasons_for: { off: ["wrong_pair", 7, "Bad Code"], on: "x" },
  });
  assert.equal(v.switch, "off");
  assert.equal(v.links, "off");
  assert.equal(v.stamp, null, "no stamp while the switch is off");
  assert.equal(v.rules.length, 2);
  assert.deepEqual([v.rules[0].suggested, v.rules[0].added, v.rules[0].dismissed, v.rules[0].left, v.rules[0].added_rate, v.rules[0].switch, v.rules[0].reason], [0, 0, 0, 0, 1, "on", null]);
  assert.deepEqual([v.rules[1].switch, v.rules[1].reason, v.rules[1].on], ["off", "other", null]);
  assert.deepEqual(v.off.map((c) => c.rule), ["L0:old-rule"], "only off changes with a rule of the API's form");
  assert.deepEqual([v.off[0].parent, v.off[0].child], [null, null], "a rule not in today's table carries no names");
  assert.equal(v.history[0].reason, "other");
  assert.deepEqual(v.reasons, { wrong_pair: "Wrong" });
  assert.deepEqual(v.reasons_for, { off: ["wrong_pair"], on: L.L1_REASONS_FOR_DEFAULT.on });
  assert.equal(L.normalizeL1Rules({ switch: "on", stamp: "3 rules" }).stamp, null);
  assert.equal(L.normalizeL1Rules({ switch: "on", stamp: "none" }).stamp, "none");
  assert.equal(L.normalizeL1Rules({ links: "shadow" }).links, "shadow");
});

check("a change the server action may send: a rule of the API's form, off / on, a reason code", () => {
  assert.equal(L.switchRequestOk("L1:rear-bumper>beam", "off", "wrong_pair"), true);
  assert.equal(L.switchRequestOk("L1:rear-bumper>beam", "on", "checked_fine"), true);
  assert.equal(L.switchRequestOk("L0:old-rule", "on", "other"), true);
  for (const [rule, state, reason] of [
    ["rear-bumper>beam", "off", "wrong_pair"],
    [" L1:rear-bumper>beam", "off", "wrong_pair"],
    ["L1:rear-bumper>beam;drop", "off", "wrong_pair"],
    ["L1:" + "x".repeat(99), "off", "wrong_pair"],
    ["L1:rear-bumper>beam", "OFF", "wrong_pair"],
    ["L1:rear-bumper>beam", "paused", "wrong_pair"],
    ["L1:rear-bumper>beam", "off", "Because I said so"],
    ["L1:rear-bumper>beam", "off", ""],
    [7, "off", "wrong_pair"],
    ["L1:rear-bumper>beam", "off", null],
  ]) {
    assert.equal(L.switchRequestOk(rule, state, reason), false, `${String(rule)} ${String(state)} ${String(reason)}`);
  }
});

check("what the card says: switch off on the server, on, linked parts off", () => {
  const off = L.l1StateText({ switch: "off", links: "on", off: [], stamp: null });
  assert.equal(off.title, "Rule switches are off on this server");
  assert.match(off.body, /L1_RULE_SWITCHES is off: every rule is suggested as before and no switch can be made here\./);
  assert.doesNotMatch(off.body, /recorded as off/);
  const kept = L.l1StateText({ switch: "off", links: "on", off: [OFF_NOW, OLD], stamp: null });
  assert.match(kept.body, /2 rules are recorded as off, but nothing applies them while the switch is off\./);
  const on = L.l1StateText({ switch: "on", links: "on", off: [OFF_NOW], stamp: "1:e02f0637" });
  assert.equal(on.title, "1 rule switched off now.");
  assert.match(on.body, /no longer suggested on new readings and is not sent in the AI's linked check\. Cases already saved keep what they have\. Switching it back on restores it\./);
  assert.equal(L.l1StateText({ switch: "on", links: "on", off: [], stamp: "none" }).title, "Every rule is on.");
  assert.match(L.l1StateText({ switch: "on", links: "off", off: [], stamp: "none" }).body, /Linked parts \(INTAKE_LINKS\) are off on this server/);
});

check("a switch that changed nothing says so", () => {
  assert.equal(L.unchangedText("on"), "Nothing changed: that rule was already on.");
  assert.equal(L.unchangedText("off"), "Nothing changed: that rule was already off.");
});

check("names, link types, the rules shown (an off rule always on screen)", () => {
  assert.equal(L.changeName(OFF_NOW), "Rear Bumper → Rear Bumper Beam");
  assert.equal(L.changeName(OLD), "L0:old-rule");
  assert.equal(L.typeLabel("behind"), "behind it");
  assert.equal(L.typeLabel("attached"), "mounted on it");
  assert.equal(L.typeLabel("opens_with"), "opens with it");
  assert.equal(L.typeLabel("crush"), "in its crush path");
  assert.equal(L.typeLabel("new_kind"), "new kind");
  assert.equal(L.typeLabel(null), "");
  const many = Array.from({ length: 20 }, (_, i) => ({ ...LAMP, rule: `L1:r${i}`, switch: i === 18 ? "off" : "on" }));
  assert.equal(L.rulesToShow(many, false).length, L.RULES_SHOWN + 1);
  assert.equal(L.rulesToShow(many, false).at(-1).rule, "L1:r18");
  assert.equal(L.rulesToShow(many, true).length, 20);
  assert.equal(L.rulesToShow(many.slice(0, 3), false).length, 3);
});

check("versions side by side: the L1 rules off named only when a group's stamps have them", () => {
  const base = { profile: "aaaaaaaaaaaa", links: "L1:aaaaaaaa", car_map: null, prompt: "v1", read_hash: null, learned_links: null, kits: null };
  const groups = M.normalizeMeasure({
    versions: {
      groups: [
        { stamped: true, version: { ...base, l1_off: "1:e02f0637" }, cases: 2 },
        { stamped: true, version: { ...base, l1_off: "none" }, cases: 1 },
        { stamped: true, version: base, cases: 1 },
        { stamped: true, version: { ...base, l1_off: "drop table" }, cases: 1 },
      ],
    },
  }).versions.groups;
  assert.equal(M.versionLabel(groups[0]), "profile aaaaaaaaaaaa · link table L1:aaaaaaaa · prompt v1 · L1 rules off 1:e02f0637");
  assert.equal(M.versionLabel(groups[1]), "profile aaaaaaaaaaaa · link table L1:aaaaaaaa · prompt v1 · L1 rules off none");
  assert.equal(M.versionLabel(groups[2]), "profile aaaaaaaaaaaa · link table L1:aaaaaaaa · prompt v1");
  assert.deepEqual(groups[2].version, base, "an older group: exactly the keys it had");
  assert.ok(!("l1_off" in groups[3].version), "an odd value left out");
});

check("the card sits in the Measure section on the admin-only AI accuracy page", () => {
  const page = read("../app/settings/ai-accuracy/page.tsx");
  assert.match(page, /if \(!isAdminUser\(me\)\) return <AdminOnly \/>;/);
  const client = read("../app/settings/AiAccuracyClient.tsx");
  assert.match(client, /<MeasureSection \/>/);
  const section = read("../app/settings/MeasureSection.tsx");
  assert.match(section, /function L1RulesCard\(\{ reloadTick \}: \{ reloadTick: number \}\)/);
  assert.match(section, /<L1RulesCard reloadTick=\{l1Tick\} \/>/);
  assert.match(section, /setL1Tick\(\(t\) => t \+ 1\);/, "the section's Reload reloads the card too");
});

check("it loads and switches through the server actions, never the browser to the API", () => {
  const section = read("../app/settings/MeasureSection.tsx");
  assert.match(section, /^"use client";/);
  assert.match(section, /import \{ getL1RulesAction, getMeasureAction, setL1RuleSwitchAction, setLinkSwitchAction \} from "\.\/ai-accuracy\/actions";/);
  assert.doesNotMatch(section, /apiFetch|fetch\(/, "the browser never calls the API itself");
  const actions = read("../app/settings/ai-accuracy/actions.ts");
  assert.match(actions, /^"use server";/);
  assert.match(actions, /\/admin\/l1-rules`/);
  assert.match(actions, /\/admin\/l1-rule-switches`/);
  assert.match(actions, /return normalizeL1Rules\(await res\.json\(\)\);/);
  assert.match(actions, /if \(!switchRequestOk\(rule, state, reason\)\) \{/, "checked before anything is sent");
  assert.match(actions, /body: JSON\.stringify\(\{ rule, state, reason \}\)/);
  for (const fn of ["getL1RulesAction", "setL1RuleSwitchAction"]) {
    const body = actions.slice(actions.indexOf(`export async function ${fn}`));
    assert.match(body.slice(0, 2400), /unstable_rethrow\(err\);/, `${fn} lets a sign-in redirect through`);
  }
});

check("a switch only while the server's switch is on, only with a reason; 'an admin', never a name; no case link", () => {
  const section = read("../app/settings/MeasureSection.tsx");
  const card = section.slice(section.indexOf("function L1RulesCard"), section.indexOf("function ComponentsCard"));
  assert.ok(card.length > 1000, "the card's source found");
  assert.match(card, /const canSwitch = v\?\.switch === "on";/);
  // A comment line may sit between the branch and the control.
  assert.equal((card.match(/\{canSwitch \? \(\s*(?:\/\/[^\n]*\n\s*)*<SwitchControl/g) ?? []).length, 2, "both switch places need the server's switch on");
  assert.match(section, /disabled=\{busy \|\| !reason\}/, "SwitchControl: nothing is sent without a reason");
  assert.match(card, /byLabel\("admin"\)/);
  assert.match(card, /Day \(MYT\)/);
  assert.match(card, /days in Malaysia time/);
  assert.match(card, /not in today&apos;s table/);
  assert.doesNotMatch(card, /\/reports\/|next\/link|report_id|our_ref|plate|signed_by|changed_by|user_name|email|\.by\b/);
});

check("after a switch the row's control starts again: no reason kept for the other direction (review-l1 L2)", () => {
  const section = read("../app/settings/MeasureSection.tsx");
  const card = section.slice(section.indexOf("function L1RulesCard"), section.indexOf("function ComponentsCard"));
  assert.match(card, /<SwitchControl\s+key=\{to\}\s+to=\{to\}/, "the row's control is keyed by its direction");
  assert.match(section, /const \[reason, setReason\] = useState\(""\);/, "a new control starts with no reason");
  assert.match(card, /if \(!res\.changed\) setNote\(unchangedText\(state\)\);/, "a switch that changed nothing says so");
  // Review-l1 N6: a Reload's answer clears that note.
  assert.match(card, /\.then\(\(res\) => \{\s*if \(cancelled\) return;\s*(?:\/\/[^\n]*\n\s*)*setNote\(null\);/, "a Reload clears it");
});

check("it waits while it loads or switches: no switch offered mid-reload (review-l1 N4)", () => {
  const section = read("../app/settings/MeasureSection.tsx");
  const card = section.slice(section.indexOf("function L1RulesCard"), section.indexOf("function ComponentsCard"));
  assert.match(card, /const working = busy \|\| loadedTick !== reloadTick;/);
  assert.match(card, /if \(!cancelled\) setLoadedTick\(reloadTick\);/);
  assert.equal((card.match(/busy=\{working\}/g) ?? []).length, 2);
  assert.doesNotMatch(card, /busy=\{busy\}/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL L1 SWITCH CHECKS PASSED");
