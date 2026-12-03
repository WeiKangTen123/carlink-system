#!/usr/bin/env node
/**
 * Checks step 3D, "Seed from the price book" (L-library-cycle.md F 3D, G8,
 * C.4): lib/seedLibrary.ts (the admin's choice per item, the other names it
 * keeps, which items may be ticked, the request one group's Approve sends,
 * the lines for items already done), the seeded wordings in the part
 * picker (lib/partPicker.ts: the library part is offered, not the bare
 * wording too) and, from the source, the wiring: the section lives in the
 * admins' tab, its buttons go through the API, nothing of it reaches the AI.
 *
 *   node apps/dashboard/scripts/check-seed-library.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files. All the
 * data is made up.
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

const S = await import("../lib/seedLibrary.ts");
const L = await import("../lib/library.ts");
const P = await import("../lib/partPicker.ts");
const Q = await import("../lib/componentQueue.ts");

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
const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

// A made-up item as GET /admin/components/seed answers it.
const item = (extra = {}) => ({
  id: "0123456789abcdef",
  group: "boot-lid",
  name: "Tail Gate Chrome Strip",
  prints_as: "Tail gate chrome strip",
  prints_as_hatch: null,
  kind: "part",
  side_rule: "none",
  parent_key: "boot-lid",
  area: "rear",
  reports: 2,
  conditions: [],
  state: "new",
  component: null,
  existing: null,
  waiting: 0,
  retired: null,
  problem: null,
  ticked: true,
  aliases: [{ text: "Tailgate chrome strip", why: "another spelling in the price book", problem: null }],
  ...extra,
});

console.log("-- the admin's choice (lib/seedLibrary.ts)");
check("names compare as the API compares them (library.norm)", () => {
  assert.equal(S.norm("  Tail-Gate  chrome, STRIP "), "tail gate chrome strip");
  assert.equal(S.norm(null), "");
});
check("untouched: ticked as the API says, nothing sent but its id", () => {
  const it = item();
  const c = S.initialChoice(it);
  assert.equal(c.ticked, true);
  assert.deepEqual(S.seedPick(it, c), { id: it.id });
  assert.equal(S.renamed(it, c), false);
  assert.equal(S.printsAsShown(it, c), "Tail gate chrome strip");
});
check("other names, untouched: the ones that pass (a refused or known one left out)", () => {
  const it = item({
    aliases: [
      { text: "Tailgate chrome strip", why: "another spelling in the price book", problem: null },
      { text: "Tail gate chrome strp", why: "another spelling in the price book", problem: 'The library already has "Boot Lid Garnish" by that name.' },
    ],
  });
  assert.deepEqual(S.effectiveAliases(it, S.initialChoice(it)), ["Tailgate chrome strip"]);
});
check("renamed: its price-book wording offered first, never the new name, none kept unless ticked", () => {
  const it = item();
  const c = { ...S.initialChoice(it), name: "Tailgate chrome strip" };
  assert.ok(S.renamed(it, c));
  const options = S.aliasChoices(it, c.name).map((o) => o.text);
  assert.deepEqual(options, ["Tail Gate Chrome Strip"], "the variant that is the new name is not offered");
  assert.deepEqual(S.effectiveAliases(it, c), []);
  assert.equal(S.printsAsShown(it, c), "", "how it prints: worked out from the new name");
  assert.deepEqual(S.seedPick(it, c), { id: it.id, name: "Tailgate chrome strip" });
  const ticked = { ...c, aliases: ["tail gate chrome strip"] };
  assert.deepEqual(S.seedPick(it, ticked).aliases, ["Tail Gate Chrome Strip"], "sent as offered");
});
check("ticked other names: only ones still offered and not refused are sent", () => {
  const it = item();
  const c = { ...S.initialChoice(it), aliases: ["Tailgate chrome strip", "Something typed", "Tailgate chrome strip"] };
  assert.deepEqual(S.seedPick(it, c).aliases, ["Tailgate chrome strip"]);
  assert.deepEqual(S.seedPick(it, { ...c, aliases: [] }).aliases, [], "all unticked: an empty list, not the default");
});
check("edits: only what changed is sent (kind, sides, how it prints, tail-gate)", () => {
  const it = item({ prints_as_hatch: "Tail gate strip" });
  const c = { ...S.initialChoice(it), kind: "fitting", side_rule: "sided", prints_as: " Chrome strip ", prints_as_hatch: "" };
  assert.deepEqual(S.seedPick(it, c), { id: it.id, kind: "fitting", side_rule: "sided", prints_as: "Chrome strip" });
  assert.equal(S.hatchShown(it, S.initialChoice(it)), "Tail gate strip");
  assert.equal(S.hatchShown(it, { ...S.initialChoice(it), kind: "panel" }), "", "a new kind: worked out again");
  assert.equal(S.printsAsShown(it, { ...S.initialChoice(it), kind: "panel" }), "");
});
check("a refused name can't be ticked until renamed (or its wording typed); a done item never", () => {
  const it = item({ name: "Mr Testname Door Visor", problem: "A title and a name: a person's name is never a part name.", ticked: false, aliases: [] });
  const c = S.initialChoice(it);
  assert.equal(S.canTick(it, { ...c, ticked: true }), false);
  assert.equal(S.canTick(it, { ...c, name: "Door visor" }), true);
  assert.equal(S.canTick(item({ state: "seeded" }), S.initialChoice(item())), false);
  const renamedOptions = S.aliasChoices(it, "Door visor");
  assert.equal(renamedOptions[0].problem, it.problem, "its old wording as an other name: refused too");
});
check("a group's Approve: the ticked, tickable items in its order; nothing else", () => {
  const a = item({ id: "aaaaaaaaaaaaaaaa", name: "Rear Bumper Clips", aliases: [] });
  const b = item({ id: "bbbbbbbbbbbbbbbb", name: "Rear Bumper Side Retainer", side_rule: "sided", aliases: [] });
  const bad = item({ id: "cccccccccccccccc", name: "Odd Name", problem: "Refused.", ticked: false, aliases: [] });
  const done = item({ id: "dddddddddddddddd", state: "seeded", ticked: false });
  const group = { key: "rear-bumper", items: [a, b, bad, done] };
  const choices = Object.fromEntries([a, b, bad].map((i) => [i.id, S.initialChoice(i)]));
  choices[b.id] = { ...choices[b.id], ticked: false };
  choices[bad.id] = { ...choices[bad.id], ticked: true };
  assert.deepEqual(S.seedRequest(group, choices), { group: "rear-bumper", items: [{ id: a.id }] });
  choices[b.id] = { ...choices[b.id], ticked: true };
  assert.deepEqual(S.seedRequest(group, choices).items.map((p) => p.id), [a.id, b.id]);
});
check("the lines for items done: seeded as, retired (roll forward), removed (no text), in the library as", () => {
  assert.equal(S.doneLine(item({ state: "seeded", component: { key: "k1", name: "Tail Gate Trim", status: "approved", removed: false } })), 'Tail Gate Chrome Strip: seeded as "Tail Gate Trim"');
  assert.match(S.doneLine(item({ state: "seeded", component: { key: "k1", name: "X", status: "retired", removed: false } })), /roll forward under Versions/);
  assert.equal(S.doneLine(item({ state: "seeded", name: "[removed]", component: { key: "k1", name: "[removed]", status: "retired", removed: true } })), "[removed]: seeded, then removed for privacy");
  assert.equal(S.doneLine(item({ state: "in_library", existing: { key: "boot-lid-garnish", name: "Boot Lid Garnish" } })), 'Tail Gate Chrome Strip: in the library already as "Boot Lid Garnish"');
  assert.equal(S.groupLine({ new: 2, seeded: 1, in_library: 0 }), "2 to review · 1 seeded");
  assert.equal(S.groupLine({ new: 0, seeded: 1, in_library: 0, removed: 2 }), "0 to review · 1 seeded · 2 removed for privacy");
  assert.equal(S.decidedLine({ added: 1, skipped: 2, versions: [9], keys: ["k"] }), "1 part added to the library; 2 skipped (seeded or in the library already).");
});

check("a wording removed for privacy earlier (review-3d M2): its own line, no text, never ticked", () => {
  const gone = item({ state: "removed", name: "[removed]", prints_as: "[removed]", ticked: false, aliases: [] });
  assert.equal(S.doneLine(gone), "[removed]: an admin removed this wording for privacy, so it isn't offered");
  assert.equal(S.canTick(gone, { ...S.initialChoice(gone), ticked: true }), false);
  assert.deepEqual(S.seedRequest({ key: "unplaced", items: [gone] }, { [gone.id]: { ...S.initialChoice(gone), ticked: true } }).items, []);
  const renamedAway = item({ state: "seeded", name: "[removed]", component: { key: "k1", name: "Bonnet Underside Pad", status: "approved", removed: false } });
  assert.equal(S.doneLine(renamedAway), '[removed]: seeded as "Bonnet Underside Pad"', "renamed for privacy: the old wording not shown");
});
check("Tick all skips a wording a retired part has (review-3d L3); the admin may tick it by hand; Untick all clears all", () => {
  const plain = item({ id: "aaaaaaaaaaaaaaaa" });
  const retired = item({ id: "bbbbbbbbbbbbbbbb", retired: "Tail Gate Chrome Strip", ticked: false });
  const refused = item({ id: "cccccccccccccccc", problem: "Refused.", ticked: false });
  const off = (it) => ({ ...S.initialChoice(it), ticked: false });
  assert.equal(S.tickAllChoice(plain, off(plain), true).ticked, true);
  assert.equal(S.tickAllChoice(retired, off(retired), true).ticked, false, "left unticked");
  assert.equal(S.tickAllChoice(retired, { ...off(retired), ticked: true }, true).ticked, true, "ticked by hand: kept");
  assert.equal(S.tickAllChoice(refused, off(refused), true).ticked, false, "a refused name: never");
  assert.equal(S.tickAllChoice(retired, { ...off(retired), ticked: true }, false).ticked, false, "Untick all");
  const c = { ...off(plain), name: "Chrome strip", aliases: ["Tailgate chrome strip"] };
  assert.deepEqual({ ...S.tickAllChoice(plain, c, true), ticked: false }, c, "nothing else of the choice changes");
});

console.log("-- the queue and the picker");
check("the versions say what a seeding was; a seed is told apart from a person's part", () => {
  assert.equal(Q.ACTION_LABELS.seeded, "seeded from the price book");
  const run = { version: 9, from_version: 3, count: 7, action: "seeded", component_key: null, component: null, by: "Ada", at: null, to_version: null, reversible: true };
  assert.equal(Q.versionLabel(run), "3–9", "a run of seedings is one line (review-3d L6)");
  assert.equal(Q.decisionLabel(run), "seeded from the price book: 7 parts");
  const one = { ...run, version: 2, from_version: 2, count: 1, action: "rolled_back", to_version: 1 };
  assert.equal(Q.versionLabel(one), "2");
  assert.equal(Q.decisionLabel(one), "rolled back to 1");
  assert.equal(Q.versionLabel({ version: 5 }), "5", "an older answer without from_version");
  assert.equal(Q.canRollBackTo(run, 10), true, "a run's 'Roll back to here' keeps all of it");
  const undo = { ...run, version: 160, from_version: 15, count: 146, action: "rolled_back", to_version: 4 };
  assert.equal(Q.versionLabel(undo), "15–160", "one rollback is one line too (review-3d N3)");
  assert.equal(Q.decisionLabel(undo), "rolled back to 4: 146 changes");
  assert.equal(Q.isSeed({ source: "seed" }), true);
  assert.equal(Q.isSeed({ source: "person" }), false);
});
check("a seeded wording whose part is in the library: the part is offered, not the bare wording too", () => {
  const fit = (key, name, extra = {}) => ({
    key, name, kind: "part", status: "seed", family: null, parent_key: "boot-lid", parent_keys: ["boot-lid"], area: "rear", assembly: null,
    panels: [], sided: false, aliases: [], uses: 2, conditions: [], ...extra,
  });
  const learned = {
    key: "c-made-up-1", name: "Tail Gate Chrome Strip", kind: "part", side_rule: "none", firm_wording: "Tail gate chrome strip",
    firm_wording_hatch: null, area: "rear", zones: { plain: null }, parent_key: "boot-lid", status: "approved", source: "seed",
  };
  const lib = {
    components: [], twins: [], learned: [learned], aliases: [],
    fittings: [
      fit("seed-tail-gate-chrome-strip", "Tail gate chrome strip", { component_key: learned.key, component_status: "approved" }),
      fit("seed-boot-lid-trim-panel", "Boot lid trim panel", { component_key: "c-made-up-2", component_status: "retired" }),
      fit("seed-boot-lid-weatherstrip", "Boot lid weatherstrip"),
    ],
  };
  const keys = P.pickerEntries(lib, { parts: ["Rear Bumper"], car_map_parts: [], car_map_names: false }).map((e) => `${e.type}:${e.key}`);
  assert.ok(keys.includes("learned:c-made-up-1"), keys.join(", "));
  assert.ok(!keys.includes("wording:seed-tail-gate-chrome-strip"), "not the bare wording too");
  assert.ok(keys.includes("wording:seed-boot-lid-trim-panel"), "its part retired: the wording is offered as before");
  assert.ok(keys.includes("wording:seed-boot-lid-weatherstrip"), "not seeded: as before");
  assert.equal(L.seededInLibrary({ component_key: "k", component_status: "approved" }), true);
  assert.equal(L.seededInLibrary({}), false);
});

check("a privacy edit names the price-book wordings it hides from the seed page for good (review-3d N1)", () => {
  assert.equal(Q.bookKey("Wind Deflectors"), "wind deflector");
  assert.equal(Q.bookKey(" wind-DEFLECTOR "), "wind deflector");
  const c = {
    privacy_texts: [
      { text: "Visor Clip", kind: "name" },
      { text: "Door visor", kind: "prints as" },
      { text: "Visor bracket", kind: "other name" },
    ],
    book_texts: ["Door visor", "Visor bracket"],
  };
  assert.deepEqual(Q.hiddenFromSeeding(c, ["Visor Clip", "Visor bracket clip", null]), ["Door visor"], "the wording changed");
  assert.deepEqual(Q.hiddenFromSeeding(c, ["Visor Clip", "Door visor", null]), [], "a name-only edit keeps the wording");
  assert.deepEqual(Q.hiddenFromSeeding(c, ["Visor Clip", "Door visors", null]), [], "its plural is the same wording");
  assert.deepEqual(Q.hiddenFromSeeding(c, ["Visor Clip", "Visor bracket clip", null], ["Visor bracket"]), ["Door visor", "Visor bracket"], "an other name ticked too");
  assert.deepEqual(Q.hiddenFromSeeding({ privacy_texts: c.privacy_texts }, ["X", "Y", null]), [], "none is the price book's: no warning");
});

console.log("-- the wiring (source)");
const knowledge = read("../app/knowledge/KnowledgeClient.tsx");
const tab = read("../app/knowledge/ComponentQueueTab.tsx");
const seedTab = read("../app/knowledge/SeedFromPriceBook.tsx");
const actions = read("../app/knowledge/componentQueueActions.ts");
const api = read("../lib/api.ts");
const libraryTab = read("../app/knowledge/PartsLibraryTab.tsx");
check("admins only: the section is in the admins' tab (the API refuses anyone else)", () => {
  assert.match(knowledge, /\{ id: "components", label: "New components", icon: Boxes, adminOnly: true \}/);
  assert.match(knowledge, /tab === "components" && admin && <ComponentQueueTab \/>/);
  assert.match(tab, /<SeedFromPriceBook busy=\{busy\} onSeeded=\{\(\) => void load\(\)\} \/>/, "and the queue reloads after a seeding");
  assert.ok(!/SeedFromPriceBook/.test(knowledge), "not drawn anywhere else");
});
check("every button goes through the API: the view, and one group's Approve", () => {
  assert.match(seedTab, /getSeedViewAction\(\)/);
  assert.match(seedTab, /seedGroupAction\(group, items\)/);
  assert.match(seedTab, /onApprove=\{\(items\) => void approve\(g\.key, items\)\}/);
  assert.match(seedTab, /onClick=\{\(\) => onApprove\(request\.items\)\}/);
  assert.match(actions, /seedLibraryGroup\(\{ group, items \}\)/);
  assert.match(api, /`\$\{API_BASE_URL\}\/admin\/components\/seed`, \{ cache: "no-store" \}/);
  assert.match(api, /`\$\{API_BASE_URL\}\/admin\/components\/seed`,\s*\{ method: "POST"/);
});
check("the page says what a seed is: a library part, never evidence, no price changed, undone by a rollback", () => {
  assert.match(seedTab, /Seeds never\s+count as evidence that a part is common, and no price changes\./);
  assert.match(seedTab, /Undo with &quot;Roll back to here&quot; under Versions\./);
  assert.match(seedTab, /in staff&apos;s search only \(admins, see-all and\s+sign-off accounts: like the price book, never plain accounts or self-signups\)/, "review-3d H1");
  assert.doesNotMatch(seedTab, /everyone&apos;s search/, "never 'everyone's search'");
  assert.match(seedTab, /To take\s+one seed out later, Retire it under &quot;In the library&quot;\./);
  assert.match(seedTab, /tickAllChoice\(i, choiceOf\(c, i\), on\)/, "Tick all through the rule (review-3d L3)");
  assert.match(tab, /To take a seed out of the library, Retire it\./, "on a seed's card (review-3d M3)");
  assert.match(tab, /\{isSeed\(c\) && c\.status === "approved" && \(/);
  assert.match(tab, /<td>\{versionLabel\(d\)\}<\/td>\s*<td>\{decisionLabel\(d\)\}<\/td>/, "the versions table (review-3d L6)");
  assert.match(tab, /One click of the price-book seeding&apos;s Approve, or one rollback, is one line/, "review-3d N3, N4");
  assert.match(tab, /const hidden = redact\s*\?\s*hiddenFromSeeding\(/, "the privacy edit asks (review-3d N1)");
  assert.match(tab, /also hides \{hidden\.length === 1 \? "it" : "them"\} from &quot;Seed from the price\s+book&quot; for good/);
  assert.match(tab, /\(c\.book_texts \?\? \[\]\)\.includes\(t\.text\)/, "and Remove for privacy marks a price-book wording");
  assert.match(tab, /Seeded from the price book \(\{seeded\.length\}\)/, "seeded parts folded away under the approved ones");
  assert.match(libraryTab, /seededInLibrary\(f\) \?/);
});
check("nothing of the seeding reaches the AI", () => {
  for (const src of [seedTab, read("../lib/seedLibrary.ts")]) assert.doesNotMatch(src, /gemini|annex-suggestions\/ai|askAi/i);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall seed-library checks passed");
