/**
 * Step 4A (plans/2026-11-23-report-and-parts P-parts section 4, P-S1 and
 * P-S2): the pure parts of "Fittings to renew" under each listed part and
 * "Paste lines" on Annex A. No React, no API call: Node loads this file in
 * scripts/check-fittings.mjs. The server (bot-service app/parts/fittings.py)
 * has the last word on every name: it scrubs what it saves.
 *
 * During intake the ticked lines ride on the damage item (`fittings`,
 * FittingPick) until filing puts them on Annex A under the part (decision
 * D4); on a filed case they ARE Annex A lines -- the part's fitting lines
 * (isFittingLine), saved with PUT /reports/{id}/fittings/{i}.
 */
import type {
  AnnexAPartItem,
  DamageSummaryItem,
  FittingCondition,
  FittingLineIn,
  FittingPartAsked,
  FittingPick,
  FittingSuggestion,
} from "./api";
import { normalize, searchParts, type SearchEntry } from "./partSearch";

export const FITTING_OTHER_PART = "Other / Not Listed";
export const FITTING_NAME_MAX = 80;
export const FITTING_MAX_QTY = 999;
/** Fittings one part may carry (the server's MAX_PICKS). */
export const MAX_FITTINGS = 30;
/** Paste lines: non-blank lines a paste takes, and its characters. */
export const MAX_PASTE_LINES = 50;
export const MAX_PASTE_CHARS = 6000;
export const FITTING_CONDITIONS: readonly FittingCondition[] = ["Necessary", "Serviceable"];

/** One ticked fitting as the checklist holds it: an intake pick, or a filed
 * case's Annex A line under the part (line_id; priced: its W/shop Est. is
 * set, so its qty is changed on Annex A, not here). */
export type TickedLine = {
  name: string;
  qty: number;
  condition: FittingCondition;
  nett: boolean;
  component_key?: string | null;
  line_id?: string | null;
  priced?: boolean;
};

/** A row of the checklist: a ticked line, or an offered one not ticked. */
export type ChecklistRow = TickedLine & {
  key: string;
  ticked: boolean;
  /** "past" / "generic": where an offered line came from; "mine": a line
   * the person ticked that nothing offered (typed, or from Annex A). */
  source: "past" | "generic" | "mine";
  cases?: number;
  /** Intake: the past cases' kit puts it on Annex A at filing anyway. */
  kit?: boolean;
};

/** One key per wording: any letter case, spacing or punctuation ("Rear
 * bumper clips" = "rear bumper  clips."); LH / RH stay apart. */
export function fittingKey(name: string | null | undefined): string {
  return normalize(name);
}

/** A typed qty as the API takes it: more than 0, at most 999, two
 * decimals; null for anything else. */
export function qtyOf(value: string | number | null | undefined): number | null {
  const n = typeof value === "number" ? value : Number(String(value ?? "").trim());
  if (!Number.isFinite(n) || n <= 0 || n > FITTING_MAX_QTY) return null;
  return Math.round(n * 100) / 100;
}

const asCondition = (value: string | null | undefined): FittingCondition => (value === "Serviceable" ? "Serviceable" : "Necessary");

// ---------------------------------------------------------------- paste

export type PastedLine = { line: number; name: string; qty: number; error?: "qty" | "over_limit" | "empty" | "short" };

// A trailing qty: " x6", " x 6", " X6", "×6" (also right after a word, or
// alone on the line); the server reads it the same (fittings._QTY_TAIL).
const QTY_TAIL = /(?:(?:^|(?<=\s))[xX]|×)\s*(\d{1,4}(?:\.\d+)?)\s*$/;
// A leading bullet or "1." / "2)" numbering (fittings._BULLET).
const BULLET = /^\s*(?:[-*\u2022\u00b7]+|\(?\d{1,2}[.)])\s+/;

/** Each non-blank line of a paste, numbered as pasted (blank lines
 * counted): its name and qty (1 unless a trailing "x6"), or why it can't be
 * taken -- a qty of 0 or over 999, a qty with no name, or past the first 50
 * lines. As the server parses it (fittings.parse_paste). */
export function parsePaste(text: string): PastedLine[] {
  const out: PastedLine[] = [];
  String(text ?? "")
    .split(/\r\n|\r|\n/)
    .forEach((raw, i) => {
      let line = raw.split(/\s+/).filter(Boolean).join(" ");
      if (!line) return;
      const number = i + 1;
      if (out.length >= MAX_PASTE_LINES) {
        out.push({ line: number, name: "", qty: 1, error: "over_limit" });
        return;
      }
      line = line.replace(BULLET, "").trim() || line;
      let qty = 1;
      let decimals = 0;
      const m = QTY_TAIL.exec(line);
      if (m) {
        qty = Number(m[1]);
        decimals = (m[1].split(".")[1] ?? "").length;
        line = line.slice(0, m.index).trim();
      }
      const entry: PastedLine = { line: number, name: line, qty };
      if (!line) entry.error = "empty";
      // A lone "x" is no part (review-4a L9); letters as Python's isalpha.
      else if ((line.match(/\p{L}/gu) ?? []).length < 2) entry.error = "short";
      else if (!(qty > 0 && qty <= FITTING_MAX_QTY) || decimals > 2) entry.error = "qty";
      out.push(entry);
    });
  return out;
}

export const PASTE_REASONS: Record<NonNullable<PastedLine["error"]>, string> = {
  over_limit: `Only the first ${MAX_PASTE_LINES} lines are taken at a time: paste the rest separately.`,
  qty: `The qty must be more than 0 and at most ${FITTING_MAX_QTY}, with at most 2 decimals.`,
  empty: "There is a qty but no part's name.",
  short: "A part's name needs at least 2 letters.",
};

/** A pasted line the server took, with what the person chose for it before
 * adding (Necessary and S/Nett unless changed). */
export type PasteChoice = { line: number; name: string; qty: number; condition: FittingCondition; nett: boolean };

export function pasteChoices(lines: { line: number; name: string; qty: number }[]): PasteChoice[] {
  return lines.map((l) => ({ ...l, condition: "Necessary", nett: true }));
}

/** The Annex A line a pasted line becomes: a person's (typed), unpriced,
 * no part of its own; S/Nett at no discount, a list item at the firm's 20%. */
export function pastedAnnexLine(choice: PasteChoice): AnnexAPartItem {
  return {
    item_no: "",
    part_name: choice.name,
    condition: choice.condition,
    action: "",
    qty: choice.qty,
    qty_text: null,
    workshop_est: 0,
    discount_pct: choice.nett ? 0 : 0.2,
    adjusted_cost: 0,
    is_net_item: choice.nett,
    oem_part_number: null,
    prefilled: false,
    origin: "typed",
    source_part: null,
    stale: false,
  };
}

/** The pasted lines not already on the table (by wording), in order, each
 * once. */
export function newPastedLines(choices: PasteChoice[], tableNames: string[]): PasteChoice[] {
  const have = new Set(tableNames.map(fittingKey));
  return choices.filter((c) => {
    const key = fittingKey(c.name);
    if (!key || have.has(key)) return false;
    have.add(key);
    return true;
  });
}

// ---------------------------------------------------------------- the part

/** The source_part a damage item's Annex A lines carry: its part, or for a
 * named Other "Other / Not Listed: <name>" (lib/api damageItemSource; the
 * server's prefill.item_source). */
export function sourceOf(item: Pick<DamageSummaryItem, "part" | "other_part_name">): string {
  const part = (item.part || "").trim();
  const other = part === FITTING_OTHER_PART ? (item.other_part_name || "").split(/\s+/).filter(Boolean).join(" ") : "";
  return other ? `${FITTING_OTHER_PART}: ${other}` : part;
}

/** Review-4a L5: each listed part's checklist key -- its part (sourceOf,
 * any letter case and spacing), a repeat of one part numbered -- so a
 * checklist's state (open, the lines unticked just now) stays with its
 * part when a row above it goes, never passing to the next part. */
export function checklistKeys(items: Pick<DamageSummaryItem, "part" | "other_part_name">[]): string[] {
  const seen = new Map<string, number>();
  return items.map((it) => {
    const k = sourceOf(it).toLowerCase().split(/\s+/).filter(Boolean).join(" ");
    const n = seen.get(k) ?? 0;
    seen.set(k, n + 1);
    return n ? `fit:${k}#${n}` : `fit:${k}`;
  });
}

/** Two source_parts name one part: any letter case and spacing. */
export function samePart(a: string | null | undefined, b: string | null | undefined): boolean {
  const k = (s: string | null | undefined) => (s || "").toLowerCase().split(/\s+/).filter(Boolean).join(" ");
  return Boolean(k(a)) && k(a) === k(b);
}

/** What the suggestions route is asked for a damage item: its part (and an
 * Other's name), and whether its side is still unconfirmed (the AI inferred
 * it and nobody checked: prefill.side_unconfirmed). */
export function askedOf(item: DamageSummaryItem): FittingPartAsked {
  return {
    part: (item.part || "").trim(),
    other_part_name: item.part === FITTING_OTHER_PART ? item.other_part_name || null : null,
    unsided: Boolean(item.side_inferred) && !item.human_verified,
  };
}

/** A filed case's Annex A line the part's checklist shows ticked: under the
 * part (not stale), not its own main line, and a fitting -- kind "fitting",
 * or the firm's fitting condition (Necessary / Serviceable) on a past
 * case's kit line. As the server's fittings.managed. */
export function isFittingLine(row: AnnexAPartItem, source: string): boolean {
  if (!row.source_part || row.stale || !samePart(row.source_part, source)) return false;
  if (row.main) return false;
  const condition = (row.condition || "").trim().toLowerCase();
  // A 3B fitting line from before 4A has no kind: its component's key on a
  // line that isn't the part's own (prefill.is_fitting_row).
  return row.kind === "fitting" || Boolean(row.component_key) || condition === "necessary" || condition === "serviceable";
}

/** The ticked lines of a filed case's part, from its Annex A. */
export function tickedFromAnnex(items: AnnexAPartItem[], source: string): TickedLine[] {
  return items
    .filter((row) => isFittingLine(row, source))
    .map((row) => ({
      name: row.part_name,
      qty: qtyOf(row.qty) ?? 1,
      condition: asCondition(row.condition),
      nett: Boolean(row.is_net_item),
      component_key: row.component_key ?? null,
      line_id: row.line_id ?? null,
      priced: Number(row.workshop_est) > 0,
    }));
}

/** The ticked lines of an intake item, from its picks. */
export function tickedFromPicks(picks: FittingPick[] | null | undefined): TickedLine[] {
  return (picks ?? []).map((p) => ({
    name: p.name,
    qty: qtyOf(p.qty) ?? 1,
    condition: asCondition(p.condition),
    nett: p.nett !== false,
    component_key: p.component_key ?? null,
  }));
}

/** The picks an intake item saves (the server checks them again). */
export function picksOf(ticked: TickedLine[]): FittingPick[] {
  return ticked.map((t) => ({
    name: t.name,
    qty: t.qty,
    condition: t.condition,
    nett: t.nett,
    ...(t.component_key ? { component_key: t.component_key } : {}),
  }));
}

/** The lines PUT /reports/{id}/fittings/{i} takes: the whole ticked list. */
export function linesOf(ticked: TickedLine[]): FittingLineIn[] {
  return ticked.map((t) => ({
    name: t.name,
    qty: t.qty,
    condition: t.condition,
    nett: t.nett,
    ...(t.component_key ? { component_key: t.component_key } : {}),
    ...(t.line_id ? { line_id: t.line_id } : {}),
  }));
}

/** The checklist: the ticked lines first, as ticked (with what an offer
 * says of the same wording), then the offered lines not ticked -- past
 * ones, then generic -- and any `extra` (a line unticked just now, which a
 * filed case's offers leave out while it was on Annex A), each wording once. */
export function checklistRows(ticked: TickedLine[], offered: FittingSuggestion[] | null | undefined, extra: TickedLine[] = []): ChecklistRow[] {
  const offers = new Map<string, FittingSuggestion>();
  for (const o of offered ?? []) {
    const key = fittingKey(o.name);
    if (key && !offers.has(key)) offers.set(key, o);
  }
  const rows: ChecklistRow[] = [];
  const seen = new Set<string>();
  for (const t of ticked) {
    const key = fittingKey(t.name);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const o = offers.get(key);
    rows.push({ ...t, key, ticked: true, source: o ? o.source : "mine", ...(o?.cases ? { cases: o.cases } : {}) });
  }
  for (const o of offered ?? []) {
    const key = fittingKey(o.name);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    rows.push({
      name: o.name,
      qty: qtyOf(o.qty) ?? 1,
      condition: asCondition(o.condition),
      nett: o.nett !== false,
      key,
      ticked: false,
      source: o.source,
      ...(o.cases ? { cases: o.cases } : {}),
      ...(o.kit ? { kit: true } : {}),
    });
  }
  for (const t of extra) {
    const key = fittingKey(t.name);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    rows.push({ name: t.name, qty: t.qty, condition: t.condition, nett: t.nett, component_key: t.component_key ?? null, key, ticked: false, source: "mine" });
  }
  return rows;
}

/** The ticked list with `row` ticked (at the end, with its values) or
 * unticked. Never more than MAX_FITTINGS. */
export function withTick(ticked: TickedLine[], row: ChecklistRow, on: boolean): TickedLine[] {
  const rest = ticked.filter((t) => fittingKey(t.name) !== row.key);
  if (!on) return rest;
  if (rest.length >= MAX_FITTINGS) return ticked;
  return [...rest, { name: row.name, qty: row.qty, condition: row.condition, nett: row.nett, component_key: row.component_key ?? null }];
}

/** The ticked list with one line's values changed. */
export function withValues(ticked: TickedLine[], key: string, patch: Partial<Pick<TickedLine, "qty" | "condition" | "nett">>): TickedLine[] {
  return ticked.map((t) => (fittingKey(t.name) === key ? { ...t, ...patch } : t));
}

/** "Fittings to renew (5 usual · 2 ticked)": the header's count. */
export function headerCount(rows: ChecklistRow[]): string {
  const usual = rows.filter((r) => !r.ticked && !r.kit).length;
  const ticked = rows.filter((r) => r.ticked).length;
  const kit = rows.filter((r) => !r.ticked && r.kit).length;
  const parts = [`${usual} usual`];
  if (kit) parts.push(`${kit} at filing`);
  if (ticked) parts.push(`${ticked} ticked`);
  return parts.join(" · ");
}

// ---------------------------------------------------------------- type-ahead

/** A name the "+ type another fitting…" box may offer: one of this part's
 * offered lines, or a fitting from the parts library (its component when it
 * is one). */
export type FittingEntry = SearchEntry & { componentKey?: string | null };

export function fittingEntries(
  offered: FittingSuggestion[] | null | undefined,
  library: { key: string; name: string; aliases?: (string | null | undefined)[]; component_key?: string | null }[] = []
): FittingEntry[] {
  const out: FittingEntry[] = [];
  const seen = new Set<string>();
  const add = (e: FittingEntry) => {
    const key = fittingKey(e.name);
    if (!key || seen.has(key)) return;
    seen.add(key);
    out.push(e);
  };
  for (const o of offered ?? []) add({ key: `offer:${fittingKey(o.name)}`, name: o.name, uses: o.cases ?? 0 });
  for (const l of library) add({ key: `lib:${l.key}`, name: l.name, aliases: l.aliases ?? [], componentKey: l.component_key ?? null });
  return out;
}

/** The names matching what was typed, best first (the 3A matcher), at most
 * `limit`, without any already ticked. */
export function searchFittings(entries: FittingEntry[], query: string, ticked: TickedLine[], limit = 6): FittingEntry[] {
  const have = new Set(ticked.map((t) => fittingKey(t.name)));
  return searchParts(entries, query)
    .map((h) => h.entry)
    .filter((e) => !have.has(fittingKey(e.name)))
    .slice(0, limit);
}

/** Review-4a L1: the ticks filing couldn't place, as Paste lines text --
 * one line each, "x6" for a qty other than 1. */
export function notAddedPaste(list: { name: string; qty: number }[] | null | undefined): string {
  return (list ?? [])
    .filter((f) => f && typeof f.name === "string" && f.name.trim())
    .map((f) => (Number.isFinite(f.qty) && f.qty !== 1 ? `${f.name.trim()} x${f.qty}` : f.name.trim()))
    .join("\n");
}
