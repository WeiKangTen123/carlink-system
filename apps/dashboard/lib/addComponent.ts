/** "+ Add new component" (L-library-cycle.md B.4, B.5, B.7; step 3B): the
 * guided form's rules, and what a learned component means on a case --
 * how it prints, where its 3D marker goes. components/AddComponentForm.tsx
 * draws the form; the API's app/parts/components.py is the authority (the
 * name check, the main-part suggestions, the wording), this file only
 * pre-fills and mirrors its quickest checks so the form answers at once.
 *
 * A learned component rides on the "Other" slot (A.6 step 2): a damage item
 * with part "Other / Not Listed", other_part_name its name with LH / RH
 * last, and component_key. The case read (GET /reports/{id}, GET
 * /intake/{id}) adds `components`: key -> its wording, kind, zones and
 * status, which "prints as" and the 3D map read here.
 *
 * Pure, with type-only imports from ./api, so Node loads it:
 * scripts/check-add-component.mjs. */
import type { MergeTarget } from "./componentQueue";
import { PLACED_BY_HAND, componentZones, sideOfName } from "./findings";
import { ZONE_LABELS, zoneKeysFor } from "./vehicleZones";

export { PLACED_BY_HAND, componentZones, sideOfName };

/** A learned component as the API answers it (app/parts/components.info). */
export interface LearnedComponent {
  key: string;
  name: string;
  kind: string;
  side_rule: "sided" | "none";
  firm_wording: string;
  firm_wording_hatch: string | null;
  area: string | null;
  /** The 3D zone per side: {left, right} or {plain}; null: no panel. */
  zones: Record<string, string | null>;
  parent_key: string | null;
  /** "pending" until an admin decides (step 3C). */
  status: string;
  source?: string;
  ai_use?: string;
  created_case_id?: string | null;
  version_added?: number | null;
  /** Step 3C: what an admin merged it into (the case read, status "merged"). */
  merged_into?: MergeTarget | null;
  /** Step 3C, the case read: its texts per revision (an admin's edits) and
   * the revision now; a row prints the revision it was picked with
   * (component_rev) until its person takes the new one. */
  rev?: number;
  texts?: ({ name: string; firm_wording: string; firm_wording_hatch: string | null } | null)[] | null;
}

export type ComponentsMap = Record<string, LearnedComponent>;

export interface ComponentParent {
  key: string;
  name: string;
  kind: string | null;
  /** Why it is offered: "the name says ...", "the panel you picked". */
  reason: string;
  zones: Record<string, string | null>;
  side_rule: string | null;
}

/** POST /reports/{id}/components/preview. */
export interface ComponentPreview {
  name: string;
  side: "left" | "right" | null;
  /** Why it can't be saved, in a sentence; null: it can. */
  problem: string | null;
  /** The library entry it already is: "use it". */
  existing: { key: string; name: string; kind: string | null; status: string } | null;
  kind: string;
  kind_reason: string | null;
  parents: ComponentParent[];
  area: string | null;
  prints_as: string;
  prints_as_hatch: string | null;
  /** The owner's "flexible" rule: what the API made plain in the name
   * ("We changed '–' to '-'."), saved that way; null: nothing. */
  note?: string | null;
  /** An edited "prints as": why it can't be saved, and what was made plain. */
  prints_as_problem?: string | null;
  prints_as_note?: string | null;
}

export interface FittingLineRequest {
  parent_item_index: number | null;
  qty: number;
  condition: "Necessary" | "Serviceable";
  nett: boolean;
}

/** POST /reports/{id}/components. */
export interface NewComponentRequest {
  name: string;
  kind: string;
  side_rule: "sided" | "none";
  side: "left" | "right" | null;
  zone: string | null;
  parent_key: string | null;
  prints_as: string | null;
  prints_as_hatch: string | null;
  line?: FittingLineRequest | null;
}

export interface ComponentPick {
  part: string;
  other_part_name: string | null;
  component_key: string;
  /** The revision of its texts it is picked with (step 3C). */
  component_rev?: number;
}

export interface AddComponentResult {
  component: LearnedComponent;
  reused: boolean;
  pick: ComponentPick;
  /** What was made plain before saving ("We changed ..."); null: nothing. */
  note?: string | null;
  /** A fitting put on Annex A (a filed case): the tables as they now are. */
  annex_a?: unknown;
  annex_c?: unknown;
}

/** taxonomy.OTHER_PART. */
export const OTHER_PART = "Other / Not Listed";
/** components.MAX_NAME: LH / RH still fits after it in 80 characters. */
export const MAX_NAME = 76;

export type ComponentKind = "fitting" | "part" | "panel" | "mechanical" | "electrical" | "interior";

/** B.4 step 4, in the form's order. */
export const KIND_CHOICES: { key: ComponentKind; label: string; hint: string }[] = [
  { key: "fitting", label: "Small fitting", hint: "clip, seal, retainer, garnish, badge: an Annex A line under its part" },
  { key: "part", label: "Part", hint: "one priced line of its own" },
  { key: "panel", label: "Panel", hint: "a body panel (prints with \"assy\")" },
  { key: "mechanical", label: "Mechanical", hint: "" },
  { key: "electrical", label: "Electrical", hint: "" },
  { key: "interior", label: "Inside", hint: "" },
];

export type Side = "left" | "right";
export const SIDE_CODES: Record<Side, string> = { left: "LH", right: "RH" };

// ---- the form ---------------------------------------------------------------------

/** Where the form was opened: the Review step (a draft: no Annex A yet) or
 * the case page. */
export type FormSurface = "review" | "case";

export interface ComponentForm {
  name: string;
  /** Has an LH and an RH. */
  sided: boolean;
  /** This case's side (a sided one). */
  side: Side | null;
  kind: ComponentKind;
  /** The person chose the kind: the words no longer change it. */
  kindChosen: boolean;
  /** The 3D zone picked (for this case's side); null: none yet. */
  zone: string | null;
  /** "Inside / no panel on the map" ticked. */
  noPanel: boolean;
  /** The main part it belongs to: a core key, "" for none, null: not chosen yet. */
  parentKey: string | null;
  /** How it prints; null: the suggested wording. */
  printsAs: string | null;
  /** A fitting's Annex A line: under which damage row, how many. */
  parentRow: number | null;
  qty: number;
}

const SIDE_WORD = /^(?:l\.?\/?h\.?s?|r\.?\/?h\.?s?|left|right|near-?side|off-?side|n\/s|o\/s)\.?$/i;
const LEFT_WORD = /^(?:l\.?\/?h\.?s?|left|near-?side|n\/s)\.?$/i;

/** (the words without the ones naming a side, the side they name): as
 * the API's components.lift_side. */
export function liftSide(text: string | null | undefined): { text: string; side: Side | null } {
  const kept: string[] = [];
  let side: Side | null = null;
  let expect: string | null = null;
  for (const raw of String(text ?? "").split(/\s+/).filter(Boolean)) {
    const word = raw.replace(/^[^0-9A-Za-z]+|[^0-9A-Za-z]+$/g, "");
    const key = word.toLowerCase();
    if (expect && key === expect) {
      expect = key === "hand" ? "side" : null;
      continue;
    }
    expect = null;
    if (word && SIDE_WORD.test(word)) {
      side = side ?? (LEFT_WORD.test(word) ? "left" : "right");
      expect = key === "left" || key === "right" ? "hand" : null;
      continue;
    }
    kept.push(raw);
  }
  return { text: kept.join(" "), side };
}

/** The one zone the typed words name (vehicleZones' free-text rules, B.4
 * rule 2's last step), for this side; null when they name none or several. */
export function zoneFromWords(text: string, side: Side | null): string | null {
  const hint = side === "left" ? "l" : side === "right" ? "r" : undefined;
  const match = zoneKeysFor(text, hint);
  return match && match.keys.length === 1 ? match.keys[0] : null;
}

/** A zone on the other side ("l_mirror" <-> "r_mirror"); a middle one is its own. */
export function mirrorZone(zone: string | null): string | null {
  if (!zone) return zone;
  if (zone.startsWith("l_")) return `r_${zone.slice(2)}`;
  if (zone.startsWith("r_")) return `l_${zone.slice(2)}`;
  return zone;
}

/** The zone for this side: a side panel moved to the side chosen. */
export function zoneForSide(zone: string | null, side: Side | null): string | null {
  if (!zone || !side) return zone;
  if (side === "left" && zone.startsWith("r_")) return mirrorZone(zone);
  if (side === "right" && zone.startsWith("l_")) return mirrorZone(zone);
  return zone;
}

/** The side a zone is on, if any. */
export const sideOfZone = (zone: string | null): Side | null => (zone?.startsWith("l_") ? "left" : zone?.startsWith("r_") ? "right" : null);

/** The form as it opens (B.4 rule 2's order): the panel the person started
 * on, else what the typed words name; the side from the words, else the
 * picker's toggle, else the panel's; nothing chosen that they didn't say. */
export function startForm(opts: { typed?: string | null; side?: Side | null; zone?: string | null; surface?: FormSurface }): ComponentForm {
  const lifted = liftSide(opts.typed);
  const side = lifted.side ?? opts.side ?? sideOfZone(opts.zone ?? null);
  const zone = zoneForSide(opts.zone ?? (lifted.text ? zoneFromWords(lifted.text, side) : null), side);
  return {
    name: lifted.text.trim(),
    sided: Boolean(side),
    side,
    kind: "part",
    kindChosen: false,
    zone,
    noPanel: false,
    parentKey: null,
    printsAs: null,
    parentRow: null,
    qty: 1,
  };
}

/** The quickest of the API's name checks, so the form answers before the
 * preview comes back (the API checks again, and more: plates, names). */
export function quickProblem(name: string): string | null {
  const text = name.split(/\s+/).filter(Boolean).join(" ");
  if (!text) return "Type the component's name, for example \"Rear bumper side retainer\".";
  if (text.length > MAX_NAME) return `Keep the name to ${MAX_NAME} characters or fewer: it is a part's name, not a note.`;
  if (text.includes("@")) return "An e-mail address can't go in a component name. Type the part's name only.";
  // Digits anywhere, however split (the API also reads look-alikes: review M4).
  if ((text.normalize("NFKC").match(/\d/g) ?? []).length >= 3)
    return "A component name can't hold 3 or more digits: they could be a plate, VIN, phone or claim number. Type the part's name only; the case keeps its own numbers.";
  return null;
}

/** The kind to show: the person's choice, else what the words suggest. */
export const formKind = (form: ComponentForm, preview: ComponentPreview | null): ComponentKind =>
  form.kindChosen ? form.kind : ((preview?.kind as ComponentKind) ?? form.kind);

/** The main part to show: the person's choice ("" for none), else the first suggestion. */
export const formParent = (form: ComponentForm, preview: ComponentPreview | null): string | null =>
  form.parentKey !== null ? form.parentKey || null : (preview?.parents[0]?.key ?? null);

/** The wording to show: the person's, else the suggested one for the kind
 * shown (a panel's "assy"), the side code last. */
export function formWording(form: ComponentForm, preview: ComponentPreview | null): string {
  if (form.printsAs !== null) return form.printsAs;
  const base = preview?.prints_as ?? "";
  const kind = formKind(form, preview);
  const bare = base.replace(/\s+(assy|assembly)$/i, "");
  return kind === "panel" && bare ? `${bare} assy` : bare;
}

/** "Rear bumper side retainer LH": the wording with this case's side. */
export function withSideCode(wording: string, form: Pick<ComponentForm, "sided" | "side">): string {
  const text = wording.trim();
  return form.sided && form.side ? `${text} ${SIDE_CODES[form.side]}` : text;
}

/** Why "Add to this case" can't go yet, in a sentence; null: it can. */
export function formBlocker(form: ComponentForm, preview: ComponentPreview | null, surface: FormSurface): string | null {
  const quick = quickProblem(form.name);
  if (quick) return quick;
  if (preview?.problem) return preview.problem;
  if (preview?.prints_as_problem) return `How it prints: ${preview.prints_as_problem}`;
  if (preview?.existing) return `The library already has "${preview.existing.name}": use it instead.`;
  if (form.sided && !form.side) return "Choose this car's side: LH or RH.";
  if (!form.noPanel && !form.zone) return "Pick where it is on the car, or tick \"no panel on the map\".";
  if (!formWording(form, preview).trim()) return "Say how it prints on Annex A.";
  return fittingHere(formKind(form, preview), surface);
}

/** A small fitting is an Annex A line under its part (decision D4), and a
 * draft has no Annex A before it is filed: said so, with what to do. */
export function fittingHere(kind: string, surface: FormSurface): string | null {
  return kind === "fitting" && surface === "review"
    ? "A small fitting goes on Annex A under its part, and Annex A is made when the case is filed. Add it from the case page after filing, or choose \"Part\" to list it here now."
    : null;
}

/** What "Add to this case" sends. */
export function formRequest(form: ComponentForm, preview: ComponentPreview | null, surface: FormSurface): NewComponentRequest {
  const kind = formKind(form, preview);
  const wording = formWording(form, preview).trim();
  const suggested = preview?.prints_as ?? "";
  const hatch = preview?.prints_as_hatch ?? null;
  return {
    name: form.name.trim(),
    kind,
    side_rule: form.sided ? "sided" : "none",
    side: form.sided ? form.side : null,
    zone: form.noPanel ? null : zoneForSide(form.zone, form.side),
    parent_key: formParent(form, preview),
    prints_as: wording || null,
    // The tail-gate words follow an edited wording (the API swaps a
    // leading "Boot lid" itself); unedited, the API's own.
    prints_as_hatch: form.printsAs === null || wording === suggested ? hatch : null,
    line: kind === "fitting" && surface === "case" ? { parent_item_index: form.parentRow, qty: form.qty > 0 ? form.qty : 1, condition: "Necessary", nett: true } : null,
  };
}

/** The zones the form's "Where" offers, by the map's areas. */
export function zoneChoices(): { key: string; label: string }[] {
  return Object.entries(ZONE_LABELS).map(([key, label]) => ({ key, label }));
}

// ---- on a case --------------------------------------------------------------------

type ItemLike = { part?: string | null; other_part_name?: string | null; component_key?: string | null };

/** The learned component a damage item or a line is, from the case's map. */
export function componentOf(item: ItemLike | null | undefined, components: ComponentsMap | null | undefined): LearnedComponent | null {
  const key = item?.component_key;
  return key && components ? (components[key] ?? null) : null;
}

/** How a learned component's row prints on Annex A: its wording for the
 * body (the tail-gate words on a hatch), LH / RH last. Null: not one. */
export function componentPrints(item: ItemLike, components: ComponentsMap | null | undefined, hatch: boolean): string | null {
  const c = componentOf(item, components);
  if (!c) return null;
  const wording = (hatch && c.firm_wording_hatch) || c.firm_wording;
  const side = c.side_rule === "sided" ? sideOfName(item.other_part_name) : null;
  return side ? `${wording} ${SIDE_CODES[side]}` : wording;
}

/** The case's components with the ones just added. */
export const withComponent = (map: ComponentsMap | null | undefined, c: LearnedComponent): ComponentsMap => ({ ...(map ?? {}), [c.key]: c });
