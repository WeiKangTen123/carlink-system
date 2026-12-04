#!/usr/bin/env node
/**
 * Step 4D, Knowledge > "Promotion candidates" (read only, admins only): the
 * dashboard's pure rules in lib/promotion.ts --
 *   - the API's answer read field by field (an older server's missing
 *     fields, odd values, nameless rows: 0, null or left out, never an
 *     error; an unknown status is "not yet", never "qualifies"; only a real
 *     true passes or marks a first release; P3 / P4 stay "proposed" unless
 *     the server really says otherwise);
 *   - the state shown: an honest "not enough signed-off cases yet" (with the
 *     count and the ~30), nothing qualifying, candidates -- and never a word
 *     that anything was promoted or is used;
 *   - 4B's switch off: "learned-link counts aren't built yet";
 *   - the status words, chips (green only for "qualifies"), notes and bars;
 *   - review-4d: P4's "waiting" (the ~30 sign-offs; a visible / hidden
 *     mark that can't be recorded yet, so checked by eye) read and shown;
 *     "first release" said to be P4 evidence only (a part may be only P1
 *     today), and only when a row is marked; the empty state says "not enough
 *     signed-off cases" only when that is the reason; 4B's rate, last seen
 *     and prompted / dismissed counts not read;
 * and, from the source, that the tab is admin only in the Knowledge tabs
 * and rendered only for admins, loads through the server action (never the
 * browser to the API), has an honest empty state, and shows no case link,
 * id or name.
 *
 *   node apps/dashboard/scripts/check-promotion.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files. No network,
 * no real data.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
// The lib files import each other the bundler's way ("./learnedLinks", no
// extension); Node needs the file name.
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const P = await import("../lib/promotion.ts");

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

const MISS = { code: "cases", need: 2, text: "needs 2 more signed-off cases where people added it next to Rear Bumper" };
const LINK = {
  level: "make_body",
  context: { make: "Alphamotors", model_key: null, body_type: "SUV", impact_end: null },
  trigger: "Rear Bumper",
  hit: "heavy",
  trigger_weight: 6,
  companion_weight: 5.5,
  signers: 2,
  wilson_low: 0.6461,
  passes: true,
};
const COMPONENT = {
  key: "c-0a1b2c3d4e5f6a01",
  name: "Rear Bumper Retainer Plate",
  kind: "part",
  parent: "Rear Bumper",
  area: "rear",
  now: "P1",
  merged_in: 1,
  added: { cases: 16, weight: 15.5, signers: 4 },
  P2: { status: "qualifies", missing: [], link: LINK },
  P3: { status: "waiting", missing: [], waiting: [{ code: "dismiss_rate", need: null, text: "can only be measured once learned suggestions run in shadow (step 5A)" }], cases: 12, weight: 11.5, signers: 4 },
  P4: { status: "qualifies", missing: [], waiting: [], cases: 15, weight: 15, signers: 4, makes: 3, first_release: true },
};
const VISIBLE = { code: "visible", need: null, text: "whether it is seen without taking a panel off can't be recorded yet" };
const LINKROW = { ...LINK, companion: "Other / Not Listed: Rear Bumper Retainer Plate", kind: "part", status: "qualifies", missing: [] };
const ANSWER = {
  read_only: true,
  state: "ready",
  sign_offs: { signed_off: 34, counted: 31, left_out: { not_confirmed: 2, practice: 1 }, needed: 30 },
  learned_links: { switch: "on", state: "built", built_at: "2026-11-30T12:00:00+00:00", fingerprint: "0123456789abcdef", counted: 31 },
  thresholds: {
    P2: { min_trigger_cases: 5, min_companion_cases: 3, min_signers: 2, min_wilson: 0.4, decay_after_months: 18, decay_weight: 0.5, min_sign_offs: 30, proposed: false },
    P3: { min_cases: 10, min_signers: 3, max_dismiss_rate: 0.5, decay_after_months: 18, decay_weight: 0.5, proposed: true },
    P4: { min_cases: 15, min_signers: 3, min_makes: 2, per_release: 5, kinds: ["panel", "part"], decay_after_months: 18, decay_weight: 0.5, proposed: true },
  },
  summary: { P2: { links: 1, components: 1 }, P3: { qualify: 0, waiting: 1 }, P4: { qualify: 1, waiting: 2, first_release: 1 } },
  approved_unused: 3,
  components: [COMPONENT],
  components_total: 1,
  links: [LINKROW],
};

check("a full answer is read as sent", () => {
  const v = P.normalizePromotion(ANSWER);
  assert.equal(v.state, "ready");
  assert.deepEqual(v.sign_offs, { signed_off: 34, counted: 31, needed: 30, left_out: { not_confirmed: 2, practice: 1 } });
  assert.equal(v.learned_links.state, "built");
  assert.equal(v.learned_links.fingerprint, "0123456789abcdef");
  assert.deepEqual(v.summary, ANSWER.summary);
  assert.equal(v.approved_unused, 3);
  assert.equal(v.components.length, 1);
  const c = v.components[0];
  assert.equal(c.name, COMPONENT.name);
  assert.deepEqual(c.added, COMPONENT.added);
  assert.deepEqual(c.P2.link, LINK);
  assert.deepEqual(c.P3, COMPONENT.P3);
  assert.deepEqual(c.P4, COMPONENT.P4);
  assert.deepEqual(v.links, [LINKROW]);
  assert.equal(v.thresholds.P3.min_cases, 10);
  assert.equal(v.thresholds.P4.per_release, 5);
});

check("an empty or odd answer: not enough cases, empty lists, 4B off, the default bars -- never an error", () => {
  for (const body of [null, undefined, "x", 3, [], {}, { components: "x", links: {} }, { state: "mystery" }]) {
    const v = P.normalizePromotion(body);
    assert.equal(v.state, "not_enough_cases");
    assert.deepEqual(v.components, []);
    assert.deepEqual(v.links, []);
    assert.equal(v.learned_links.state, "off");
    assert.equal(v.sign_offs.counted, 0);
    assert.equal(v.sign_offs.needed, 30);
    assert.deepEqual(v.thresholds, P.BAR_DEFAULTS);
  }
});

check("odd fields: unknown status is 'not yet', only a real true passes or marks a release, nameless rows left out", () => {
  const v = P.normalizePromotion({
    ...ANSWER,
    learned_links: { switch: "ON", state: "weird", fingerprint: "<b>x</b>" },
    thresholds: { P3: { min_cases: "ten", proposed: "no" }, P4: { min_cases: -1, proposed: false } },
    components: [
      { ...COMPONENT, P2: { status: "promoted", missing: [{ code: "x" }, "y", { text: " needs 1 more ", need: 0.4 }], link: { trigger: " " } },
        P4: { ...COMPONENT.P4, status: "QUALIFIES", first_release: "true" }, added: { cases: -2, weight: "3" } },
      { ...COMPONENT, key: " " },
      { ...COMPONENT, name: null },
      "x",
    ],
    links: [{ ...LINKROW, passes: "true", status: "live", rate: 3, wilson_low: -1, kind: "x" }, { ...LINKROW, companion: "" }],
  });
  assert.equal(v.learned_links.state, "off");
  assert.equal(v.learned_links.switch, "off");
  assert.equal(v.learned_links.fingerprint, "");
  assert.equal(v.thresholds.P3.min_cases, 10);
  assert.equal(v.thresholds.P3.proposed, true, "proposed unless a real false");
  assert.equal(v.thresholds.P4.min_cases, 15);
  assert.equal(v.thresholds.P4.proposed, false);
  assert.equal(v.components.length, 1);
  const c = v.components[0];
  assert.equal(c.P2.status, "not_yet");
  assert.deepEqual(c.P2.missing, [{ code: "", need: 1, text: "needs 1 more" }]);
  assert.equal(c.P2.link, null);
  assert.equal(c.P4.status, "not_yet");
  assert.equal(c.P4.first_release, false);
  assert.deepEqual(c.added, { cases: 0, weight: 0, signers: 0 });
  assert.equal(v.links.length, 1);
  const l = v.links[0];
  assert.equal(l.passes, false);
  assert.equal(l.status, "not_yet");
  assert.equal("rate" in l, false, "4B's rate isn't read");
  assert.equal(l.wilson_low, 0);
  assert.equal(l.kind, "part");
});

const view = (over) => P.normalizePromotion({ ...ANSWER, ...over });

check("few cases: an honest 'not enough signed-off cases yet', with the count and the ~30", () => {
  const s = P.stateText(view({ state: "not_enough_cases", sign_offs: { ...ANSWER.sign_offs, counted: 7 } }));
  assert.equal(s.title, "Not enough signed-off cases yet");
  assert.match(s.body, /7 real sign-offs so far, of about 30/);
  assert.match(s.body, /early/);
});

check("the other states", () => {
  assert.equal(P.stateText(view({ state: "none_qualify" })).title, "Nothing qualifies yet");
  const ready = P.stateText(view({}));
  assert.equal(ready.title, "3 candidates for a next step");
  assert.match(ready.body, /From 31 real sign-offs/);
});

check("no state says anything was promoted or is used", () => {
  for (const state of ["not_enough_cases", "none_qualify", "ready"]) {
    const s = P.stateText(view({ state }));
    const words = `${s.title} ${s.body}`;
    assert.doesNotMatch(words, /\b(is|are|was|were|been) (now )?(used|applied|suggested|promoted)\b|\blive\b|turned on/i, words);
    assert.match(words, /changes nothing/);
  }
});

check("4B's switch off: the learned-link counts aren't built yet", () => {
  const off = P.learnedText(view({ learned_links: { switch: "off", state: "off" } }));
  assert.match(off, /aren't built yet/);
  assert.match(off, /LEARNED_LINKS_REBUILD is off/);
  assert.match(P.learnedText(view({ learned_links: { switch: "on", state: "not_built" } })), /aren't built yet/);
  assert.match(P.learnedText(view({})), /last daily build/);
});

check("the status words and chips: green only for 'qualifies'", () => {
  assert.equal(P.statusText("qualifies"), "qualifies");
  assert.equal(P.statusText("waiting"), "counts met, waiting");
  assert.equal(P.statusText("never"), "never");
  assert.equal(P.statusText("not_counted"), "not counted yet");
  assert.equal(P.statusText("mystery"), "not yet");
  assert.equal(P.statusChip("qualifies"), "minor");
  for (const s of ["waiting", "not_yet", "never", "not_counted", "mystery"]) assert.notEqual(P.statusChip(s), "minor", s);
});

check("a rung's notes: what is missing, then what it waits on", () => {
  const v = P.normalizePromotion(ANSWER);
  assert.deepEqual(P.rungNotes(v.components[0].P3), [COMPONENT.P3.waiting[0].text]);
  assert.deepEqual(P.rungNotes({ missing: [MISS], waiting: [] }), [MISS.text]);
});

check("the bars in words, P3 and P4 marked proposed", () => {
  const b = P.barsText(P.BAR_DEFAULTS);
  assert.match(b.P2, /5 cases with the first part, 3 with both, 2 different people and a 95% lower bound of 40%; about 30 real sign-offs/);
  assert.doesNotMatch(b.P2, /proposed/);
  assert.match(b.P3, /^10 cases .*; about 30 real sign-offs overall first \(proposed\)$/);
  assert.match(b.P4, /never a fitting or a hidden part.*15 cases.*2 makes; about 30 real sign-offs overall first; about 5 names a release \(proposed\)$/);
  assert.match(b.P4, /for a new part that can't be recorded yet \u2013 a later step adds the mark, until then check it by eye/, "R-L1");
  assert.doesNotMatch(b.P4, /admin confirms/, "R-L1: no action that doesn't exist");
  assert.match(b.P4, /no LH \/ RH needs both sides read, and its Sides set to "LH and RH"/, "R-L2");
  assert.match(b.P4, /that same side/, "review-4d M2: the same side");
});

check("review-4d: P4 'waiting' is read and said; an older server's P4 without it reads as none", () => {
  const v = P.normalizePromotion({
    ...ANSWER,
    components: [{ ...COMPONENT, P4: { ...COMPONENT.P4, status: "waiting", waiting: [VISIBLE, "x"], first_release: false } }],
  });
  const p4 = v.components[0].P4;
  assert.equal(p4.status, "waiting");
  assert.deepEqual(p4.waiting, [VISIBLE]);
  assert.deepEqual(P.rungNotes(p4), [VISIBLE.text]);
  assert.equal(P.statusChip(p4.status), "moderate", "not green");
  assert.equal(v.summary.P4.waiting, 2);
  const old = P.normalizePromotion({ ...ANSWER, summary: { P4: { qualify: 0 } }, components: [{ ...COMPONENT, P4: { status: "not_yet", missing: [] } }] });
  assert.deepEqual(old.components[0].P4.waiting, []);
  assert.equal(old.summary.P4.waiting, 0);
});

check("review-4d L2: 'first release' is P4 evidence only -- the part may be only P1 today", () => {
  assert.match(P.FIRST_RELEASE_NOTE, /P4 evidence only/);
  assert.match(P.FIRST_RELEASE_NOTE, /only P1 today/);
  assert.doesNotMatch(P.FIRST_RELEASE_NOTE, /\b(is|are|was|were|been) (now )?(used|applied|suggested|promoted)\b|\blive\b|turned on/i);
  // Re-review N1: shown only when a row is marked (nothing can be today).
  assert.equal(P.firstReleaseNote(P.normalizePromotion(ANSWER)), P.FIRST_RELEASE_NOTE);
  const none = P.normalizePromotion({ ...ANSWER, summary: { ...ANSWER.summary, P4: { qualify: 0, waiting: 3, first_release: 0 } },
    components: [{ ...COMPONENT, P4: { ...COMPONENT.P4, status: "waiting", first_release: false } }] });
  assert.equal(P.firstReleaseNote(none), null);
  const tab = readFileSync(new URL("../app/knowledge/PromotionTab.tsx", import.meta.url), "utf8");
  assert.match(tab, /firstReleaseNote\(view\)/);
  assert.doesNotMatch(tab, /\{FIRST_RELEASE_NOTE\}/, "never shown unconditionally");
});

check("re-review R-L1: P4's wait says plainly the visibility can't be recorded yet, never an action that doesn't exist", () => {
  assert.match(P.P4_WAITING_NOTE, /can't be recorded yet \(a later step adds the mark\)/);
  assert.match(P.P4_WAITING_NOTE, /check it by eye when choosing a P4 release/);
  assert.doesNotMatch(P.P4_WAITING_NOTE, /admin confirm/);
  const tab = readFileSync(new URL("../app/knowledge/PromotionTab.tsx", import.meta.url), "utf8");
  assert.match(tab, /waiting \(\{P4_WAITING_NOTE\}\)/);
  assert.doesNotMatch(tab, /admin confirm/);
});

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

check("the tab is admin only in Knowledge, and rendered only for admins", () => {
  const client = read("../app/knowledge/KnowledgeClient.tsx");
  assert.match(client, /import \{ PromotionTab \} from "\.\/PromotionTab";/);
  assert.match(client, /\{ id: "promotion", label: "Promotion candidates", icon: TrendingUp, adminOnly: true \}/);
  assert.match(client, /admin \|\| !t\.adminOnly/);
  assert.match(client, /\{tab === "promotion" && admin && <PromotionTab \/>\}/);
});

check("it loads through the server action, never the browser to the API", () => {
  const tab = read("../app/knowledge/PromotionTab.tsx");
  assert.match(tab, /getPromotionCandidatesAction/);
  assert.doesNotMatch(tab, /apiFetch|fetch\(/, "the browser never calls the API itself");
  const actions = read("../app/knowledge/actions.ts");
  assert.match(actions, /^"use server";/);
  assert.match(actions, /\/admin\/promotion-candidates`/);
  assert.match(actions, /normalizePromotion\(await res\.json\(\)\)/);
  assert.match(actions, /unstable_rethrow\(err\);\s*return \{ error: err instanceof Error \? err\.message : "Failed to load the promotion candidates" \}/);
});

check("read only and counts only: no button that changes anything, no case link, no name", () => {
  const tab = read("../app/knowledge/PromotionTab.tsx");
  assert.doesNotMatch(tab, /\/reports\//);
  assert.doesNotMatch(tab, /next\/link/);
  assert.doesNotMatch(tab, /report_id|our_ref|plate|signed_by|created_case_id/);
  assert.doesNotMatch(tab, /Action\(\s*[^)]/, "the only action called takes no argument (a read)");
  const buttons = [...tab.matchAll(/<button[\s\S]*?<\/button>/g)].map((m) => m[0]);
  assert.ok(buttons.every((b) => /void load\(\)/.test(b)), "every button only reloads");
  assert.match(tab, /Nothing here promotes anything/);
});

check("an honest empty state: 'not enough signed-off cases' only when that is the reason (review-4d L7)", () => {
  const few = P.emptyComponentsText(view({ state: "not_enough_cases", components: [], approved_unused: 0 }));
  assert.equal(few, "Not enough signed-off cases yet: no approved new component has been added on a counted case yet.");
  const many = P.emptyComponentsText(view({ state: "none_qualify", components: [], approved_unused: 2 }));
  assert.equal(many, "No approved new component has been added on a counted case yet. 2 approved components not used yet.");
  const tab = read("../app/knowledge/PromotionTab.tsx");
  assert.match(tab, /\{emptyComponentsText\(view\)\}/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nALL PROMOTION CHECKS PASSED");
