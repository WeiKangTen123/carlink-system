#!/usr/bin/env node
/**
 * Checks step 3C, the admin queue of new components and the library's
 * versions (L-library-cycle.md B.6, D.3): lib/componentQueue.ts (the
 * actions each status allows, the groups, the merge targets, the merge note
 * on a case and what "Use X" puts on the row), the approved components and
 * other names in the part picker's search (lib/partPicker.ts), against the
 * real parts library (bot-service app/parts/library_core.json); and, from
 * the source, the wiring: the tab is admins only, every button goes through
 * the API, the note shows on both the Review step and the case page and
 * never on a signed-off case, nothing of it reaches the AI.
 *
 *   node apps/dashboard/scripts/check-admin-queue.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const Q = await import("../lib/componentQueue.ts");
const P = await import("../lib/partPicker.ts");
const R = await import("../lib/reviewChecks.ts");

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

const bot = new URL("../../bot-service/", import.meta.url);
const core = JSON.parse(readFileSync(new URL("app/parts/library_core.json", bot), "utf8"));
const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const OTHER = "Other / Not Listed";

const comp = (key, name, extra = {}) => ({
  key,
  name,
  kind: "part",
  side_rule: "sided",
  firm_wording: name.toLowerCase().replace(/^./, (c) => c.toUpperCase()),
  firm_wording_hatch: null,
  area: "rear",
  zones: { left: "tailgate", right: "tailgate" },
  parent_key: "boot-lid",
  status: "pending",
  maker: "Olive Owner",
  maker_staff: false,
  created_at: null,
  cases: [],
  uses: 0,
  people: 0,
  makes: [],
  close: null,
  ...extra,
});

console.log("-- the queue (B.6)");
check("the buttons follow the status: waiting -> approve / merge / edit / reject; approved -> edit / retire; the rest none", () => {
  assert.deepEqual(Q.actionsFor("pending"), ["approve", "merge", "edit", "reject"]);
  assert.deepEqual(Q.actionsFor("approved"), ["edit", "retire"]);
  for (const s of ["merged", "rejected", "retired"]) assert.deepEqual(Q.actionsFor(s), []);
});
check("waiting components grouped by the API's wording groups, the rest one each", () => {
  const q = { pending: [comp("c-a", "Spoiler cap"), comp("c-b", "Spoiler caps"), comp("c-c", "Visor")], groups: [["c-a", "c-b"]] };
  assert.deepEqual(Q.groupedPending(q).map((g) => g.map((c) => c.key)), [["c-a", "c-b"], ["c-c"]]);
});
check("merge targets: the approved learned parts and the core, never itself", () => {
  const q = { approved: [comp("c-x", "Spoiler fin", { status: "approved" }), comp("c-a", "Spoiler cap", { status: "approved" })], core: core.components.map((c) => ({ key: c.key, name: c.name })) };
  const t = Q.mergeTargets(q, "c-a");
  assert.ok(t.some((x) => x.key === "c-x") && t.some((x) => x.key === "rear-bumper") && !t.some((x) => x.key === "c-a"));
});
check("where it is used, in one line: Our Ref, open / signed off / draft, make", () => {
  assert.equal(Q.caseLine({ id: "a1", our_ref: "CL 1/26", draft: false, signed_off: true, make: "Honda" }), "CL 1/26 · signed off · Honda");
  assert.equal(Q.caseLine({ id: "a2", our_ref: null, draft: true, signed_off: false, make: null }), "a2 · draft");
});
check("roll back to any version but the latest", () => {
  assert.equal(Q.canRollBackTo({ version: 3 }, 5), true);
  assert.equal(Q.canRollBackTo({ version: 5 }, 5), false);
});

console.log("-- the merge note on a case (B.6)");
const bumper = core.components.find((c) => c.key === "rear-bumper");
const lamp = core.components.find((c) => c.key === "tail-lamp");
const toBumper = { key: "rear-bumper", name: "Rear Bumper", status: "core", names: bumper.names, twin: bumper.twin };
const toLamp = { key: "tail-lamp", name: "Tail Lamp", status: "core", side_rule: "sided", names: lamp.names, twin: lamp.twin };
const components = {
  "c-m": { ...comp("c-m", "Rear diffuser fin"), status: "merged", merged_into: toBumper },
  "c-l": { ...comp("c-l", "Lamp shroud"), status: "merged", merged_into: toLamp },
  "c-p": comp("c-p", "Spoiler cap"),
};
const item = (key, name) => ({ part: OTHER, other_part_name: name, component_key: key });
check("shown on an open case's row whose component was merged, until Keep mine; never on a signed-off case", () => {
  assert.equal(Q.mergedNote(item("c-m", "Rear Diffuser Fin"), components, false)?.key, "rear-bumper");
  assert.equal(Q.mergedNote({ ...item("c-m", "Rear Diffuser Fin"), component_kept: true }, components, false), null);
  assert.equal(Q.mergedNote(item("c-m", "Rear Diffuser Fin"), components, true), null);
  assert.equal(Q.mergedNote(item("c-p", "Spoiler Cap LH"), components, false), null, "a pending one: no note");
  assert.equal(Q.mergedNote({ part: "Bonnet" }, components, false), null);
});
check("Use X: a core part by its canonical name for the row's side; a learned one as a named Other with its key", () => {
  assert.deepEqual(Q.targetPatch(item("c-m", "Rear Diffuser Fin"), toBumper), { part: "Rear Bumper", other_part_name: null, component_key: null });
  assert.equal(Q.targetPatch(item("c-l", "Lamp Shroud LH"), toLamp).part, "Left Tail Lamp");
  assert.equal(Q.targetPatch(item("c-l", "Lamp Shroud"), toLamp).part, lamp.twin ?? "Left Tail Lamp", "no side: the twin");
  const learned = { key: "c-x", name: "Spoiler Fin", status: "approved", side_rule: "sided", names: null };
  assert.deepEqual(Q.targetPatch(item("c-m", "Spoiler Cap RH"), learned), { part: OTHER, other_part_name: "Spoiler Fin RH", component_key: "c-x" });
});

console.log("-- an admin's rename or new wording on a case (review-3c H1, M2)");
const learnedC = {
  ...comp("c-r", "Spoiler End Cover"),
  status: "approved",
  firm_wording: "Spoiler end cover",
  rev: 1,
  texts: [
    { name: "Spoiler End Cap", firm_wording: "Spoiler end cap", firm_wording_hatch: null },
    { name: "Spoiler End Cover", firm_wording: "Spoiler end cover", firm_wording_hatch: null },
  ],
};
const reworded = { ...learnedC, key: "c-w", name: "Spoiler End Cap", firm_wording: "Spoiler end cap moulding", texts: [{ name: "Spoiler End Cap", firm_wording: "Spoiler end cap", firm_wording_hatch: null }, { name: "Spoiler End Cap", firm_wording: "Spoiler end cap moulding", firm_wording_hatch: null }] };
const comps2 = { "c-r": learnedC, "c-w": reworded };
const row = (key, rev, extra = {}) => ({ part: OTHER, other_part_name: "Spoiler End Cap LH", component_key: key, component_rev: rev, ...extra });
check("renamed: the note says so; Use the new name puts the name and revision on the row (the key kept)", () => {
  const note = Q.componentNote(row("c-r", 0), comps2, false);
  assert.match(note.message, /renamed this part to "Spoiler End Cover"/);
  assert.deepEqual(note.use, { other_part_name: "Spoiler End Cover LH", component_key: "c-r", component_rev: 1 });
  assert.deepEqual(note.keep, { component_seen: 1 });
});
check("a new wording only: \"changed how this part prints\"; no note once kept, or on the newest, or locked", () => {
  assert.match(Q.componentNote(row("c-w", 0), comps2, false).message, /changed how this part prints: "Spoiler end cap moulding"/);
  assert.equal(Q.componentNote(row("c-w", 0, { component_seen: 1 }), comps2, false), null);
  assert.equal(Q.componentNote(row("c-r", 1), comps2, false), null);
  assert.equal(Q.componentNote(row("c-r", 0), comps2, true), null);
});
check("prints as: the revision the row keeps; a text removed for privacy prints the row's own name", () => {
  assert.equal(R.printsAs(row("c-r", 0), null, null, comps2).text, "Spoiler end cap LH");
  assert.equal(R.printsAs(row("c-r", 1), null, null, comps2).text, "Spoiler end cover LH");
  const removed = { "c-r": { ...learnedC, texts: [{ name: "[removed]", firm_wording: "[removed]", firm_wording_hatch: null }, learnedC.texts[1]] } };
  assert.equal(R.printsAs(row("c-r", 0), null, null, removed).text, "Spoiler End Cap LH");
});
check("a row saved before 3C (no revision) is revision 0: it gets the note, never follows silently (review-3c-fixes L1)", () => {
  const note = Q.componentNote({ part: OTHER, other_part_name: "Spoiler End Cap LH", component_key: "c-r" }, comps2, false);
  assert.match(note.message, /renamed this part/);
  assert.equal(R.printsAs({ part: OTHER, other_part_name: "Spoiler End Cap LH", component_key: "c-r" }, null, null, comps2).text, "Spoiler end cap LH");
});
check("an old text the case read leaves out (null): no note, the current wording", () => {
  const sparse = { "c-r": { ...learnedC, texts: [null, learnedC.texts[1]] } };
  assert.equal(Q.componentNote(row("c-r", 0), sparse, false), null);
});
check("a merge note comes through the same function", () => {
  assert.match(Q.componentNote(item("c-m", "Rear Diffuser Fin"), components, false).message, /merged this into Rear Bumper/);
});

console.log("-- the search (approved components, other names)");
const tax = { parts: [...new Set(core.components.filter((c) => c.ai_use === "reader").flatMap((c) => Object.values(c.names)).concat(core.twins.filter((t) => t.ai_use === "reader").map((t) => t.name)))].concat(OTHER) };
const approved = { ...comp("c-x", "Spoiler Fin"), status: "approved", firm_wording: "Spoiler fin" };
const lib = { components: core.components, twins: core.twins, fittings: [], pending: [], learned: [approved], aliases: [{ text: "Engine hood lid", target_key: "bonnet", kind: "synonym" }, { text: "Rear wing blade", target_key: "c-x", kind: "merged" }] };
const entries = P.pickerEntries(lib, tax);
check("an approved component is in everyone's search; its pick is a named Other carrying its key", () => {
  const e = entries.find((x) => x.key === "c-x");
  assert.ok(e && e.type === "learned");
  assert.equal(P.pickerView(entries, "spoiler fin").hits[0]?.entry.key, "c-x");
  assert.deepEqual(P.pickFor(e, "left"), { part: OTHER, other_part_name: "Spoiler Fin LH", component_key: "c-x" });
});
check("an other name finds its part: a core one keeps its canonical pick", () => {
  const hit = P.pickerView(entries, "engine hood lid").hits[0];
  assert.equal(hit?.entry.key, "bonnet");
  assert.deepEqual(P.pickFor(hit.entry, null), { part: "Bonnet", other_part_name: null });
  assert.equal(P.pickerView(entries, "rear wing blade").hits[0]?.entry.key, "c-x");
});
check("no learned part or other name: the search is as before", () => {
  const before = P.pickerEntries({ components: core.components, twins: core.twins, fittings: [] }, tax).map((e) => [e.key, e.aliases?.length]);
  const now = P.pickerEntries({ components: core.components, twins: core.twins, fittings: [], learned: [], aliases: [] }, tax).map((e) => [e.key, e.aliases?.length]);
  assert.deepEqual(now, before);
});

console.log("-- the wiring (source)");
const knowledge = read("../app/knowledge/KnowledgeClient.tsx");
const tab = read("../app/knowledge/ComponentQueueTab.tsx");
const actions = read("../app/knowledge/componentQueueActions.ts");
const table = read("../components/DetectedPartsTable.tsx");
const review = read("../components/intake/ReviewStep.tsx");
check("the tab is admins only", () => {
  assert.match(knowledge, /\{ id: "components", label: "New components", icon: Boxes, adminOnly: true \}/);
  assert.match(knowledge, /tab === "components" && admin && <ComponentQueueTab \/>/);
});
check("every button is one API decision (approve, merge, edit, reject, retire, other names, roll back)", () => {
  for (const a of ["decideComponentAction(c.key, action, body)", "addComponentAliasAction(", "removeComponentAliasAction(", "rollbackLibraryAction("])
    assert.ok(tab.includes(a), a);
  assert.match(actions, /decide\(`\/\$\{seg\(key\)\}\/\$\{action\}`/);
  assert.match(tab, /window\.confirm\(`Roll the library back/);
  assert.match(tab, /rollbackLibraryAction\(d\.version, queue\.admin_version \?\? queue\.version\)/, "the stale-page guard: admin decisions only");
  assert.match(tab, /Removed for privacy: still printed on these cases/);
  assert.match(tab, /keep printing the name they saved until someone edits that row/);
});
check("remove for privacy: one other name too, and the dialogs say what is cleared and what isn't (review-3c-privacy)", () => {
  assert.ok(tab.includes("void run(() => redactAliasAction(a.id))"), "the other name's button");
  assert.match(actions, /decide\(`\/aliases\/\$\{seg\(aliasId\)\}\/redact`, \{ body: \{\} \}\)/);
  assert.match(tab, /Removed automatically: in the cases that used this part itself, only what is exactly a text you chose to remove \(any case, spacing or punctuation\) -- a learned price-book line or a price last set there, a part observation or an AI accuracy note worded so, and that phrase in their history entries\./);
  assert.match(tab, /Elsewhere -- the cases of parts merged into it included -- and for texts only taken along \(a removed part's other names, a merged part's texts\), we list exact copies for you to choose; nothing else is touched\./);
  assert.match(tab, /The parts merged into it: their cases and texts are only listed for you, not changed\./);
  assert.match(tab, /the cases of the part it was merged into are only listed, never changed/);
  assert.doesNotMatch(tab, /never touched|holding a word that is no part name/, "no promise the code doesn't keep");
  assert.match(tab, /Not changed: the reports of cases that saved it/);
  assert.match(tab, /with the other names worded as an old\s+name and any you tick below \(a merged part&apos;s name only when ticked\) -- the others stay\. \{isSeed\(c\) \? SEED_KEEPS_PRICES : PRIVACY_CLEARED\}/);
  assert.equal((tab.match(/PRIVACY_CLEARED/g) ?? []).length, 4, "one wording, in all three privacy dialogs");
  // Review-3d M3: a seed's (or its price-book spelling's) removal clears nothing by itself.
  assert.equal((tab.match(/SEED_KEEPS_PRICES/g) ?? []).length, 4, "the seed's wording, in the same three dialogs");
  assert.match(tab, /\(a\.kind === "wording"\s+\? SEED_KEEPS_PRICES \+\s+" A part merged into the seed under the same wording goes too; in that part's own cases only what is exactly this text is cleared\."\s+: PRIVACY_CLEARED\)/);
  assert.match(tab, /\(isSeed\(c\) \? SEED_KEEPS_PRICES : PRIVACY_CLEARED\) \+/);
});
check("copies found elsewhere: listed, nothing ticked for the admin, cleared only when ticked (review-3c-collateral-2)", () => {
  assert.match(tab, /<CopiesList key=\{g\.version\} group=\{g\}/);
  assert.match(tab, /const \[ticked, setTicked\] = useState<number\[\]>\(\[\]\)/, "nothing pre-ticked");
  assert.match(tab, /Clear the \$\{n\} ticked cop\$\{n === 1 \? "y" : "ies"\} for good\? This can't be undone\./);
  assert.match(tab, /clearCopiesAction\(g\.version, ids\)/);
  assert.match(actions, /decide\("\/copies\/clear", \{ body: \{ version, ids \} \}\)/);
  assert.match(tab, /const \[alsoNames, setAlsoNames\] = useState<number\[\]>\(\[\]\)/, "no other name ticked for the admin");
  assert.match(tab, /fields\.redact_aliases = alsoNames/);
  assert.match(tab, /a\.target_key === c\.key && a\.active && a\.text !== "\[removed\]"/, "a rolled-back merge's name is not tickable");
});
check("remove for privacy: the admin ticks which texts hold personal data (owner, 3 Dec 2026)", () => {
  assert.match(tab, /const \[ticked, setTicked\] = useState<string\[\]>\(\[\]\)/, "none ticked for the admin");
  assert.match(tab, /disabled=\{busy \|\| !ticked\.length\}/, "at least one");
  assert.match(tab, /onRedact\(ticked\)/);
  assert.match(actions, /decide\(`\/\$\{seg\(key\)\}\/redact`, \{ body: \{ texts \} \}\)/);
  assert.match(tab, /no case prints it/, "a part removed whole is listed with no case");
});
check("the notes on the case page and the Review step, never on a locked case", () => {
  assert.match(table, /componentNote\(item, components, readOnly\)/);
  assert.match(table, /edit\(idx, item, note\.keep\)/);
  assert.match(review, /componentNote\(item, learned, false\)/);
  assert.match(review, /patch\.component_key === undefined/, "Use X keeps the new key on the Review step");
});
check("nothing of the queue reaches the AI", () => {
  for (const src of [tab, actions, read("../lib/componentQueue.ts")]) assert.doesNotMatch(src, /gemini|annex-suggestions\/ai|askAi/i);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall admin-queue checks passed");
