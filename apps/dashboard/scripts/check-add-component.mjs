#!/usr/bin/env node
/**
 * Checks "+ Add new component" (L-library-cycle.md B.4, B.5; step 3B):
 * lib/addComponent.ts (the form's pre-fill, quick checks and request), the
 * person's own pending components in the part picker's search
 * (lib/partPicker.ts), and what a learned component means on a case --
 * "prints as" (lib/reviewChecks.ts printsAs), the 3D marker
 * (lib/findings.ts componentZones, lib/damageLinks.ts buildLinks,
 * lib/vehicleZones.ts resolveZones) -- against the real parts library
 * (bot-service app/parts/library_core.json); and, from the source, the
 * wiring: the picker offers the form only where a page asks for it, the
 * Review step adds a damage row (never a fitting before filing), the case
 * page sends the key with the add, nothing of it reaches the AI.
 *
 *   node apps/dashboard/scripts/check-add-component.mjs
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
// The lib files import each other the bundler's way ("./partSearch", no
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

const A = await import("../lib/addComponent.ts");
const P = await import("../lib/partPicker.ts");
const R = await import("../lib/reviewChecks.ts");
const F = await import("../lib/findings.ts");
const L = await import("../lib/damageLinks.ts");
const Z = await import("../lib/vehicleZones.ts");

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
const OTHER = "Other / Not Listed";
const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

// A pending component as GET /library `pending` and the case read give it.
const spoiler = {
  key: "boot-lid-spoiler-end-cap-a1b2c3",
  name: "Boot Lid Spoiler End Cap",
  kind: "part",
  side_rule: "sided",
  firm_wording: "Boot lid spoiler end cap",
  firm_wording_hatch: "Tail gate spoiler end cap",
  area: "rear",
  zones: { left: "tailgate", right: "tailgate" },
  parent_key: "boot-lid",
  status: "pending",
};
const visor = { ...spoiler, key: "door-visor-d4e5f6", name: "Door Visor", firm_wording: "Door visor", firm_wording_hatch: null, zones: { left: "l_door_front", right: "r_door_front" }, parent_key: "front-door", area: "side" };
const clip = { ...spoiler, key: "rear-bumper-side-retainer-0a0b0c", name: "Rear Bumper Side Retainer", kind: "fitting", firm_wording: "Rear bumper side retainer", firm_wording_hatch: null, zones: { left: "rear_bumper", right: "rear_bumper" }, parent_key: "rear-bumper" };
const plainOne = { ...spoiler, key: "roof-rail-cap-123abc", name: "Roof Rail Cap", side_rule: "none", firm_wording: "Roof rail cap", firm_wording_hatch: null, zones: { plain: "roof" }, parent_key: null, area: "roof" };
const components = { [spoiler.key]: spoiler, [visor.key]: visor, [plainOne.key]: plainOne };

console.log("-- the form (B.4)");
check("the form opens with the typed name, its side lifted (LH, left hand side, R/H)", () => {
  const f = A.startForm({ typed: "rear bumper side retainer LH" });
  assert.equal(f.name, "rear bumper side retainer");
  assert.equal(f.side, "left");
  assert.equal(f.sided, true);
  assert.deepEqual(A.liftSide("left hand side door visor"), { text: "door visor", side: "left" });
  assert.deepEqual(A.liftSide("Sensor bracket R/H"), { text: "Sensor bracket", side: "right" });
});
check("Where, rule 2: the map panel it started on, else the panel the words name", () => {
  assert.equal(A.startForm({ typed: "visor", zone: "r_door_front" }).zone, "r_door_front");
  assert.equal(A.startForm({ typed: "visor", zone: "r_door_front" }).side, "right", "a side panel gives the side");
  assert.equal(A.startForm({ typed: "rear bumper side retainer" }).zone, "rear_bumper");
  assert.equal(A.startForm({ typed: "widget" }).zone, null, "words naming no panel: nothing pre-picked");
});
check("a side panel follows the side chosen (its mirror)", () => {
  assert.equal(A.zoneForSide("l_mirror", "right"), "r_mirror");
  assert.equal(A.zoneForSide("rear_bumper", "left"), "rear_bumper");
  assert.equal(A.mirrorZone("r_taillamp"), "l_taillamp");
});
check("the quick checks answer at once: blank, too long, an e-mail, 3+ digits (however spaced)", () => {
  assert.match(A.quickProblem(""), /Type the component's name/);
  assert.match(A.quickProblem("x".repeat(77)), /76 characters/);
  assert.match(A.quickProblem("clip a@b.com"), /e-mail/);
  assert.match(A.quickProblem("Bracket 12-3"), /3 or more digits/);
  assert.match(A.quickProblem("Bracket 1 2 3"), /3 or more digits/);
  assert.match(A.quickProblem("Bracket 1_2_3"), /3 or more digits/, "any separator (review M4)");
  assert.match(A.quickProblem("Cap 12 left 3"), /3 or more digits/, "split by a side word (review H1)");
  assert.match(A.quickProblem("Cap ¹²³"), /3 or more digits/, "superscript digits");
  assert.equal(A.quickProblem("A pillar trim clip"), null);
  assert.equal(A.quickProblem("Bracket x2"), null, "a short number is the API's to judge");
});
const preview = {
  name: "Rear Bumper Side Retainer",
  side: "left",
  problem: null,
  existing: null,
  kind: "fitting",
  kind_reason: "its words name a small fitting",
  parents: [{ key: "rear-bumper", name: "Rear Bumper", kind: "panel", reason: "the name says \"rear bumper\"", zones: {}, side_rule: "none" }],
  area: "rear",
  prints_as: "Rear bumper side retainer",
  prints_as_hatch: null,
};
check("the kind, main part and wording follow the API's suggestion until the person chooses", () => {
  const f = A.startForm({ typed: "rear bumper side retainer LH" });
  assert.equal(A.formKind(f, preview), "fitting");
  assert.equal(A.formParent(f, preview), "rear-bumper");
  assert.equal(A.formWording(f, preview), "Rear bumper side retainer");
  assert.equal(A.formKind({ ...f, kind: "panel", kindChosen: true }, preview), "panel");
  assert.equal(A.formWording({ ...f, kind: "panel", kindChosen: true }, preview), "Rear bumper side retainer assy", "a panel prints with assy");
  assert.equal(A.formParent({ ...f, parentKey: "" }, preview), null, "none chosen: none");
  assert.equal(A.formWording({ ...f, printsAs: "Rr bumper retainer" }, preview), "Rr bumper retainer", "the person's wording");
  assert.equal(A.withSideCode("Rear bumper side retainer", f), "Rear bumper side retainer LH");
});
check("what blocks Add, in a sentence: the API's refusal, already in the library, side, where", () => {
  const f = A.startForm({ typed: "rear bumper side retainer LH", zone: "rear_bumper" });
  assert.equal(A.formBlocker({ ...f, kind: "part", kindChosen: true }, preview, "review"), null);
  assert.match(A.formBlocker(f, { ...preview, problem: "This looks like a number plate." }, "case"), /number plate/);
  assert.match(A.formBlocker(f, { ...preview, existing: { key: "rear-bumper", name: "Rear Bumper", kind: "panel", status: "core" } }, "case"), /already has "Rear Bumper"/);
  assert.match(A.formBlocker({ ...f, side: null }, preview, "case"), /LH or RH/);
  assert.match(A.formBlocker({ ...f, zone: null }, preview, "case"), /no panel on the map/);
  assert.equal(A.formBlocker({ ...f, zone: null, noPanel: true }, preview, "case"), null, "no panel ticked: fine");
  assert.match(A.formBlocker(f, { ...preview, prints_as_problem: "This looks like a number plate." }, "case"), /How it prints: This looks like a number plate/);
  assert.equal(A.formBlocker(f, { ...preview, note: "We changed '\u2013' to '-'." }, "case"), null, "a note never blocks (flexible)");
  assert.equal(A.quickProblem("Weatherstrip \u2013 rear caf\u00e9"), null, "pasted punctuation and accents: not refused here");
});
check("a small fitting on the Review step: explained, with what to do (D4: Annex A comes at filing)", () => {
  const f = A.startForm({ typed: "rear bumper side retainer LH", zone: "rear_bumper" });
  assert.match(A.formBlocker(f, preview, "review"), /Annex A is made when the case is filed.*case page.*Part/);
  assert.equal(A.formBlocker(f, preview, "case"), null);
});
check("the request: name, kind, sides, this side's zone, main part, wording; a fitting's line on a filed case only", () => {
  const f = { ...A.startForm({ typed: "rear bumper side retainer LH", zone: "rear_bumper" }), parentRow: 0, qty: 2 };
  const onCase = A.formRequest(f, preview, "case");
  assert.deepEqual(onCase, {
    name: "rear bumper side retainer",
    kind: "fitting",
    side_rule: "sided",
    side: "left",
    zone: "rear_bumper",
    parent_key: "rear-bumper",
    prints_as: "Rear bumper side retainer",
    prints_as_hatch: null,
    line: { parent_item_index: 0, qty: 2, condition: "Necessary", nett: true },
  });
  const part = A.formRequest({ ...f, kind: "part", kindChosen: true, noPanel: true }, preview, "review");
  assert.equal(part.line, null);
  assert.equal(part.zone, null, "no panel ticked: no zone");
  const visorReq = A.formRequest({ ...A.startForm({ typed: "door visor", zone: "l_door_front" }), side: "right" }, { ...preview, kind: "part" }, "case");
  assert.equal(visorReq.zone, "r_door_front", "the zone sent is this side's");
});
check("Where offers the map's 31 panels by name", () => {
  const zones = A.zoneChoices();
  assert.equal(zones.length, 31);
  assert.ok(zones.some((z) => z.key === "tailgate" && z.label === "Boot Lid / Tailgate"));
});

console.log("-- the person's own pending components in the search (G3)");
const lib = { components: core.components, twins: core.twins, fittings: [], pending: [spoiler, clip] };
const tax = { body_types: ["SUV", "Sedan"], parts: [...new Set(core.components.filter((c) => c.ai_use === "reader").flatMap((c) => Object.values(c.names)).concat(core.twins.filter((t) => t.ai_use === "reader").map((t) => t.name)))].concat(OTHER) };
const entries = P.pickerEntries(lib, tax);
check("found by typing, marked pending; small fittings wait for step 4A (D4)", () => {
  const e = entries.find((x) => x.key === spoiler.key);
  assert.ok(e && e.type === "pending" && !e.onList);
  assert.ok(!entries.some((x) => x.key === clip.key));
  const view = P.pickerView(entries, "spoiler end cap");
  assert.equal(view.hits[0]?.entry.key, spoiler.key);
  assert.ok(!P.pickerView(entries, "").hits.some((h) => h.entry.key === spoiler.key), "not while browsing the list");
});
check("a pick is a named Other carrying its key, LH / RH last", () => {
  const e = entries.find((x) => x.key === spoiler.key);
  assert.deepEqual(P.pickFor(e, "left"), { part: OTHER, other_part_name: "Boot Lid Spoiler End Cap LH", component_key: spoiler.key });
  assert.deepEqual(P.pickFor(e, null), { part: OTHER, other_part_name: "Boot Lid Spoiler End Cap", component_key: spoiler.key });
});
check("it prints in its own wording on this car (the tail-gate words on a hatch)", () => {
  const e = entries.find((x) => x.key === spoiler.key);
  assert.equal(P.printsAsFor(e, "right", tax, { make: "Honda", model: "Vezel", body_type: "SUV" }), "Tail gate spoiler end cap RH");
  assert.equal(P.printsAsFor(e, "right", tax, { body_type: "Sedan" }), "Boot lid spoiler end cap RH");
});
check("the add row keeps the key with its pick, and only then (the old rows unchanged)", () => {
  const e = entries.find((x) => x.key === spoiler.key);
  const row = P.nextAddRow(null, P.pickFor(e, "left"), { fresh: true, photoLabel: null });
  assert.equal(row.component_key, spoiler.key);
  assert.ok(!("component_key" in P.nextAddRow(null, { part: "Bonnet", other_part_name: null }, { fresh: true, photoLabel: null })));
});

console.log("-- on the case: prints as, the 3D marker (B.5)");
const item = (c, side) => ({ part: OTHER, other_part_name: `${c.name}${side ? ` ${side}` : ""}`, component_key: c.key, human_verified: true });
check("prints as: the component's wording for the body, LH / RH last; an unknown key reads as a named Other", () => {
  const bodies = { body_types: ["SUV", "Sedan"] };
  assert.equal(R.printsAs(item(spoiler, "LH"), bodies, { body_type: "SUV" }, components).text, "Tail gate spoiler end cap LH");
  assert.equal(R.printsAs(item(spoiler, "LH"), bodies, { body_type: "Sedan" }, components).text, "Boot lid spoiler end cap LH");
  assert.equal(R.printsAs(item(plainOne), null, null, components).text, "Roof rail cap");
  assert.equal(R.printsAs({ ...item(spoiler, "LH"), component_key: "gone-000000" }, null, null, components).text, "Boot Lid Spoiler End Cap LH");
  assert.equal(R.printsAs(item(spoiler, "LH"), null, null).text, "Boot Lid Spoiler End Cap LH", "no map: as before");
});
check("the marker goes on its chosen panel, its own side's; both sides when unknown; none without a panel", () => {
  assert.deepEqual(F.componentZones(item(visor, "RH"), components), ["r_door_front"]);
  assert.deepEqual(F.componentZones(item(visor), components), ["l_door_front", "r_door_front"]);
  assert.deepEqual(F.componentZones(item(plainOne), components), ["roof"]);
  assert.deepEqual(F.componentZones(item({ ...plainOne, zones: { plain: null } }), { [plainOne.key]: { ...plainOne, zones: { plain: null } } }), []);
  assert.deepEqual(F.componentZones({ part: "Bonnet" }, components), []);
});
check("findings and the map: the row is marked there, 'placed by hand'; other rows as before", () => {
  const data = { damage_summary: [item(visor, "LH"), { part: "Bonnet" }, { part: OTHER, other_part_name: "Rear air vent" }] };
  const findings = F.buildFindings(data, { components });
  assert.deepEqual(findings[0].zones, ["l_door_front"]);
  assert.equal(findings[0].standIn, F.PLACED_BY_HAND);
  assert.ok(!("zones" in findings[1]) && !("zones" in findings[2]));
  const links = L.buildLinks(findings);
  assert.deepEqual(links.places.get("item:0").zones, ["l_door_front"]);
  assert.equal(links.places.get("item:0").standIn, F.PLACED_BY_HAND);
  assert.deepEqual(links.places.get("item:1").zones, ["bonnet"]);
  assert.deepEqual(links.places.get("item:2").zones, [], "a plain named Other: still no marker");
  assert.deepEqual(JSON.stringify(F.buildFindings(data)), JSON.stringify(F.buildFindings(data, { components: {} })), "no map: as before");
});
check("the table's badges and the 3D model (resolveZones) mark it the same way", () => {
  const rows = [item(spoiler, "RH"), { part: "Left Tail Lamp" }];
  const res = Z.resolveZones(rows, (it) => F.componentZones(it, components));
  assert.deepEqual(res[0]?.keys, ["tailgate"]);
  assert.deepEqual(res[1]?.keys, ["l_taillamp"]);
  assert.equal(Z.resolveZones(rows)[0], null, "without the map: no marker, as before");
});

console.log("-- the wiring (source)");
const picker = read("../components/PartPicker.tsx");
const form = read("../components/AddComponentForm.tsx");
const review = read("../components/intake/ReviewStep.tsx");
const table = read("../components/DetectedPartsTable.tsx");
const tab = read("../components/DamageDetectionTab.tsx");
check("the picker offers '+ Add new component' only where a page asks (addNew), after the list and in the Other confirmation", () => {
  assert.match(picker, /\{ready && addNew && \(\s*<div className="pp-addnew">/);
  assert.match(picker, /\+ Add as a new component/);
  assert.match(picker, /if \(adding && addNew\) \{\s*body = \(\s*<AddComponentForm/);
  assert.match(picker, /addPendingToLibrary\(result\.component\)/, "a new component joins the person's own search at once");
});
check("the form asks the API (no AI) and saves through it; Use it picks the existing part", () => {
  assert.match(form, /previewComponentAction\(reportId,/);
  assert.match(form, /addComponentAction\(reportId, formRequest\(\{ \.\.\.form, parentRow \}, preview, surface\)\)/);
  assert.match(form, /preview\?\.note && <p className="intake-muted ac-note">\{preview\.note\}<\/p>/, "the note shows (flexible)");
  assert.match(form, /prints_as: askWording/, "an edited wording is checked and made plain too");
  assert.match(picker, /onUse=\{\(entry\) => \{\s*setAdding\(false\);\s*choose\(entry, side\);/);
  assert.doesNotMatch(form, /gemini|askAi|annex-suggestions\/ai/i);
});
check("the Review step: surface 'review', the key on the new row, prints as and the map from its components", () => {
  assert.match(review, /addNew=\{\{ reportId: draftId, surface: "review"/);
  assert.match(review, /\.\.\.\(component_key && other_part_name \? \{ component_key(?:, \.\.\.\(typeof component_rev === "number" \? \{ component_rev \} : \{\}\))? \} : \{\}\)/);
  assert.match(review, /printsAs\(item, taxonomy, v, learned\)/);
  assert.match(review, /buildFindings\(listOnly, \{ showDismissed: true, components: learned \}\)/);
  assert.match(review, /\.\.\.\(renamed && it\.component_key (?:&& patch\.component_key === undefined )?\? \{ component_key: null \} : \{\}\)/, "a renamed row drops its key");
});
check("the case page: surface 'case', the key sent with the add (dropped when the name is retyped), a fitting's Annex A applied", () => {
  assert.match(table, /surface: "case"/);
  assert.match(table, /draft\.part === OTHER_PART && draft\.component_key \? \{ component_key: draft\.component_key \}/);
  assert.match(table, /other_part_name: e\.target\.value, component_key: null/);
  assert.match(table, /if \(res\.annex_a\)\s*onApplied\(/);
  assert.match(tab, /resolveZones\(damageEntries, \(item\) => componentZones\(item, learned\)\)/);
});
check("nothing about a learned component is in any AI request the dashboard builds", () => {
  for (const rel of ["../lib/intake.ts", "../components/AnnexSuggestionsPanel.tsx"]) {
    assert.doesNotMatch(read(rel), /component_key|components\b.*preview/, rel);
  }
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall add-component checks passed");
