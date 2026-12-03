/** Step 3D (L-library-cycle.md F 3D, G8, C.4; admins only): "Seed from the
 * price book" -- what GET /admin/components/seed answers (the imported
 * reports' wordings grouped by main part, each new, seeded, in the
 * library already or removed for privacy earlier), the admin's choice per item (ticked, edited, its other
 * names) and the request one group's "Approve" sends. The API
 * (app/parts/seed.py) checks and decides; app/knowledge/SeedFromPriceBook.tsx
 * draws it.
 *
 * Pure, with no imports, so Node loads it: scripts/check-seed-library.mjs. */

/** "removed": a wording an admin removed for privacy (review-3d M2) -- shown
 * with no text, never offered. */
export type SeedState = "new" | "seeded" | "in_library" | "removed";
export type SideRule = "sided" | "none";

/** An other name an item may take: the price book's other spelling of it
 * (or, once renamed, its own wording). problem: why it can't be kept. */
export interface SeedAliasOption {
  text: string;
  why: string;
  problem: string | null;
}

export interface SeedItem {
  /** A fingerprint of its wording (no text): what the API knows it by. */
  id: string;
  group: string;
  name: string;
  prints_as: string;
  prints_as_hatch: string | null;
  kind: string;
  side_rule: SideRule;
  parent_key: string | null;
  area: string | null;
  /** How many imported reports wrote it: shown, never evidence. */
  reports: number;
  conditions: [string, number][];
  state: SeedState;
  /** Seeded: what became of its part (removed for privacy: no text). */
  component: { key: string; name: string | null; status: string | null; removed: boolean } | null;
  /** In the library already: as which part. */
  existing: { key: string; name: string; status?: string | null } | null;
  /** People's parts with this wording waiting in the queue. */
  waiting: number;
  /** A retired part with this wording (its name), not ticked for the admin. */
  retired: string | null;
  /** Why a check refuses its name or wording as it is. */
  problem: string | null;
  ticked: boolean;
  aliases: SeedAliasOption[];
}

export interface SeedGroup {
  /** The main part's key, or "unplaced". */
  key: string;
  name: string;
  area: string | null;
  items: SeedItem[];
  counts: Record<SeedState, number>;
}

export interface SeedDecided {
  added: number;
  skipped: number;
  versions: number[];
  keys: string[];
}

export interface SeedView {
  version: number;
  admin_version?: number;
  /** The imported reports the wordings come from. */
  reports: number;
  counts: Record<SeedState, number>;
  groups: SeedGroup[];
  /** After an Approve: what it did. */
  decided?: SeedDecided;
}

/** The admin's choice for one new item. null: not touched -- the API works
 * it out (how it prints from the name and kind; the other names that pass). */
export interface SeedChoice {
  ticked: boolean;
  name: string;
  kind: string;
  side_rule: SideRule;
  prints_as: string | null;
  prints_as_hatch: string | null;
  aliases: string[] | null;
}

/** One item of POST /admin/components/seed: only what the admin changed. */
export interface SeedPick {
  id: string;
  name?: string;
  prints_as?: string;
  prints_as_hatch?: string;
  kind?: string;
  side_rule?: SideRule;
  aliases?: string[];
}

export interface SeedRequest {
  group: string;
  items: SeedPick[];
}

/** The form names are compared in (app/parts/library.py norm). */
export function norm(text: string | null | undefined): string {
  return String(text ?? "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function initialChoice(item: SeedItem): SeedChoice {
  return {
    ticked: item.ticked,
    name: item.name,
    kind: item.kind,
    side_rule: item.side_rule,
    prints_as: null,
    prints_as_hatch: null,
    aliases: null,
  };
}

/** The admin gave it another name (the API's own test). */
export const renamed = (item: SeedItem, choice: SeedChoice): boolean => Boolean(choice.name.trim()) && norm(choice.name) !== norm(item.name);

/** What the "Prints as" box shows: the price book's wording while the name
 * and kind are as offered; else what the admin typed, or nothing (the API
 * works it out from the new name). */
export function printsAsShown(item: SeedItem, choice: SeedChoice): string {
  if (choice.prints_as !== null) return choice.prints_as;
  return renamed(item, choice) || choice.kind !== item.kind ? "" : item.prints_as;
}

/** The "Tail-gate cars" box: the price book's while nothing it comes from
 * changed; else what the admin typed, or nothing (worked out). */
export function hatchShown(item: SeedItem, choice: SeedChoice): string {
  if (choice.prints_as_hatch !== null) return choice.prints_as_hatch;
  return choice.prints_as !== null || renamed(item, choice) || choice.kind !== item.kind ? "" : (item.prints_as_hatch ?? "");
}

/** The other names it may take, as the API offers them (seed.py
 * _candidates): once renamed, its price-book wording first; never the name
 * itself; each once. */
export function aliasChoices(item: SeedItem, name: string): SeedAliasOption[] {
  const seen = new Set([norm(name)]);
  const out: SeedAliasOption[] = [];
  const texts: SeedAliasOption[] = [
    ...(norm(item.name) !== norm(name) ? [{ text: item.name, why: "the price book's wording", problem: item.problem }] : []),
    ...item.aliases,
  ];
  for (const o of texts) {
    const flat = norm(o.text);
    if (flat && !seen.has(flat)) {
      seen.add(flat);
      out.push(o);
    }
  }
  return out;
}

/** The other names that will be kept: the admin's ticks, or untouched the
 * API's default -- the ones that pass, none once renamed (a rename may be
 * for what the wording held). Only ones still offered. */
export function effectiveAliases(item: SeedItem, choice: SeedChoice): string[] {
  const options = aliasChoices(item, choice.name);
  if (choice.aliases === null) return renamed(item, choice) ? [] : options.filter((o) => !o.problem).map((o) => o.text);
  const offered = new Map(options.filter((o) => !o.problem).map((o) => [norm(o.text), o.text]));
  const out: string[] = [];
  for (const t of choice.aliases) {
    const text = offered.get(norm(t));
    if (text && !out.includes(text)) out.push(text);
  }
  return out;
}

/** May it be ticked: a new item a check doesn't refuse -- or, refused, once
 * the admin renamed it or typed how it prints (the API checks again). */
export function canTick(item: SeedItem, choice: SeedChoice): boolean {
  if (item.state !== "new") return false;
  return !item.problem || renamed(item, choice) || (choice.prints_as !== null && choice.prints_as.trim() !== "");
}

/** "Tick all" / "Untick all" for one item (review-3d L3): Tick all leaves an
 * item a retired part has the wording of as it is -- the admin ticks that
 * one by hand. */
export function tickAllChoice(item: SeedItem, choice: SeedChoice, on: boolean): SeedChoice {
  const ticked = on && canTick(item, choice) && (!item.retired || choice.ticked);
  return { ...choice, ticked };
}

/** One item as POST sends it: its id and only what the admin changed. */
export function seedPick(item: SeedItem, choice: SeedChoice): SeedPick {
  const pick: SeedPick = { id: item.id };
  if (renamed(item, choice)) pick.name = choice.name.trim();
  if (choice.kind !== item.kind) pick.kind = choice.kind;
  if (choice.side_rule !== item.side_rule) pick.side_rule = choice.side_rule;
  if (choice.prints_as !== null && choice.prints_as.trim()) pick.prints_as = choice.prints_as.trim();
  if (choice.prints_as_hatch !== null && choice.prints_as_hatch.trim()) pick.prints_as_hatch = choice.prints_as_hatch.trim();
  if (choice.aliases !== null) pick.aliases = effectiveAliases(item, choice);
  return pick;
}

/** One group's Approve: the ticked items that may be ticked, in its order. */
export function seedRequest(group: Pick<SeedGroup, "key" | "items">, choices: Record<string, SeedChoice>): SeedRequest {
  const items: SeedPick[] = [];
  for (const item of group.items) {
    const choice = choices[item.id];
    if (choice && choice.ticked && canTick(item, choice)) items.push(seedPick(item, choice));
  }
  return { group: group.key, items };
}

/** The line for an item that isn't offered any more. */
export function doneLine(item: SeedItem): string {
  if (item.state === "removed") return "[removed]: an admin removed this wording for privacy, so it isn't offered";
  if (item.state === "in_library") return `${item.name}: in the library already as "${item.existing?.name ?? item.existing?.key ?? "a part"}"`;
  const c = item.component;
  if (!c || c.removed) return c?.removed ? "[removed]: seeded, then removed for privacy" : `${item.name}: seeded`;
  if (c.status === "approved") return `${item.name}: seeded as "${c.name}"`;
  if (c.status === "retired") return `${item.name}: seeded, now retired (roll forward under Versions to bring it back)`;
  if (c.status === null) return `${item.name}: seeded (its part is gone)`;
  return `${item.name}: seeded, now ${c.status}`;
}

/** A group's summary line: what's left to review and what's done. */
export function groupLine(counts: Record<SeedState, number>): string {
  const parts = [`${counts.new} to review`];
  if (counts.seeded) parts.push(`${counts.seeded} seeded`);
  if (counts.in_library) parts.push(`${counts.in_library} in the library already`);
  if (counts.removed) parts.push(`${counts.removed} removed for privacy`);
  return parts.join(" · ");
}

/** What an Approve did, in words. */
export function decidedLine(d: SeedDecided): string {
  const added = `${d.added} part${d.added === 1 ? "" : "s"} added to the library`;
  return d.skipped ? `${added}; ${d.skipped} skipped (seeded or in the library already).` : `${added}.`;
}
