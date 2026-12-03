/** Step 3C (L-library-cycle.md B.6, D.3): the admin queue of new components
 * and the library's versions -- what GET /admin/components answers, the
 * actions each status allows, and on a case the note an admin's merge
 * leaves ("An admin merged this into X. [Use X] [Keep mine]") with what
 * each button changes. components/ComponentQueueTab.tsx draws the queue;
 * the API (app/parts/component_queue.py) decides.
 *
 * Pure (type-only imports, and partSearch's pure stem), so Node loads it:
 * scripts/check-admin-queue.mjs. */
import type { LearnedComponent } from "./addComponent";
import { stem } from "./partSearch";

export const OTHER_PART = "Other / Not Listed";

export type ComponentStatus = "pending" | "approved" | "merged" | "rejected" | "retired";

/** What a merged component became an other name of (a core part, or an
 * approved learned one): the case read's `merged_into`. */
export interface MergeTarget {
  key: string;
  name: string;
  kind?: string | null;
  status: string;
  side_rule?: string | null;
  /** A core part's canonical names ({left, right} or {plain}); null for a learned one. */
  names?: Record<string, string> | null;
  twin?: string | null;
  firm_wording?: string | null;
}

export interface QueueCase {
  id: string;
  our_ref: string | null;
  draft: boolean;
  signed_off: boolean;
  make: string | null;
}

export interface QueueComponent extends LearnedComponent {
  maker: string | null;
  maker_staff: boolean;
  created_at: string | null;
  cases: QueueCase[];
  uses: number;
  people: number;
  makes: string[];
  close: { key: string; name: string } | null;
  merged_into?: MergeTarget | null;
  /** "Remove for privacy": the texts to tick as personal data (owner, 3 Dec
   * 2026) -- its name, how it prints, earlier texts, other names. */
  privacy_texts?: { text: string; kind: string }[];
  /** Review-3d N1: those of its texts that are price-book wordings --
   * removing one for privacy also hides it from the seed page for good. */
  book_texts?: string[];
  /** Step 3D: false for a part seeded from the price book -- never counted
   * as evidence (the uses above are people's cases only). */
  evidence?: boolean;
}

export interface QueueAlias {
  id: number;
  text: string;
  target_key: string;
  target: string | null;
  kind: string;
  active: boolean;
  version: number | null;
}

export interface QueueDecisionRow {
  /** The line's newest version (a run of seedings: its last). */
  version: number;
  /** Review-3d L6: a run of seedings from the price book by one admin is
   * one line, versions from_version..version (`count` decisions); any other
   * decision is its own line (from_version = version, count 1). */
  from_version?: number;
  count?: number;
  action: string;
  /** null for a run of seedings (many parts). */
  component_key: string | null;
  component: string | null;
  by: string | null;
  at: string | null;
  to_version: number | null;
  reversible: boolean;
}

/** One exact copy of a text removed for privacy, outside the part's own
 * cases (review-3c-collateral-2): nothing clears it unless the admin ticks
 * it. */
export interface CopyItem {
  id: number;
  kind: "line" | "price" | "shared_price" | "observation" | "history" | "accuracy";
  text: string;
  where: string;
  case_id: string | null;
  our_ref: string | null;
  draft: boolean;
}

/** A removal's "Copies found elsewhere" list. gone: copies changed or
 * deleted since they were found (never touched). */
export interface CopyGroup {
  version: number;
  component_key: string;
  items: CopyItem[];
  gone: number;
}

export interface ComponentQueue {
  version: number;
  /** The latest ADMIN decision's version: what a rollback sends as the
   * version the page saw (a person's Add doesn't make the page stale). */
  admin_version?: number;
  /** Removed for privacy but still printed on cases that saved it, each to
   * fix by hand (review-3c-fixes M3). */
  removed?: QueueComponent[];
  /** Exact copies of removed texts elsewhere, per removal, to clear or keep. */
  copies?: CopyGroup[];
  pending: QueueComponent[];
  groups: string[][];
  approved: QueueComponent[];
  others: QueueComponent[];
  aliases: QueueAlias[];
  decisions: QueueDecisionRow[];
  core: { key: string; name: string; kind: string | null; area: string | null }[];
  /** After a decision: the version it made (or a rollback's {version, changed}). */
  decided?: number | { version: number; changed: number; skipped?: number };
}

export type QueueAction = "approve" | "merge" | "edit" | "reject" | "retire";

/** B.6's buttons for a component in this status. */
export function actionsFor(status: string): QueueAction[] {
  if (status === "pending") return ["approve", "merge", "edit", "reject"];
  if (status === "approved") return ["edit", "retire"];
  return [];
}

export const STATUS_LABELS: Record<string, string> = {
  pending: "waiting",
  approved: "in the library",
  merged: "merged",
  rejected: "rejected (its case only)",
  retired: "retired",
};

export const ACTION_LABELS: Record<string, string> = {
  added: "added (pending)",
  moved: "moved with its case",
  approved: "approved",
  merged: "merged",
  edited: "edited",
  rejected: "rejected",
  retired: "retired",
  alias_added: "other name added",
  alias_removed: "other name removed",
  rolled_back: "rolled back",
  redacted: "removed for privacy",
  alias_redacted: "other name removed for privacy",
  copies_cleared: "copies elsewhere cleared (privacy)",
  seeded: "seeded from the price book",
};

/** Step 3D: a part seeded from the price book (source "seed"). */
export const isSeed = (c: Pick<QueueComponent, "source">): boolean => c.source === "seed";

/** The queue's waiting components grouped as the API grouped them (the
 * same wording), each group in the queue's order. */
export function groupedPending(q: Pick<ComponentQueue, "pending" | "groups">): QueueComponent[][] {
  const byKey = new Map(q.pending.map((c) => [c.key, c]));
  const seen = new Set<string>();
  const out: QueueComponent[][] = [];
  for (const keys of q.groups) {
    const group = keys.map((k) => byKey.get(k)).filter((c): c is QueueComponent => Boolean(c));
    group.forEach((c) => seen.add(c.key));
    if (group.length) out.push(group);
  }
  for (const c of q.pending) if (!seen.has(c.key)) out.push([c]);
  return out;
}

/** What a component may be merged into: the core parts and the approved
 * learned ones, never itself. */
export function mergeTargets(q: Pick<ComponentQueue, "core" | "approved">, key: string): { key: string; name: string }[] {
  return [
    ...q.approved.filter((c) => c.key !== key).map((c) => ({ key: c.key, name: `${c.name} (learned)` })),
    ...q.core.map((c) => ({ key: c.key, name: c.name })),
  ];
}

/** One line for a case where a component is used. */
export function caseLine(c: QueueCase): string {
  const state = c.draft ? "draft" : c.signed_off ? "signed off" : "open";
  return `${c.our_ref || c.id} · ${state}${c.make ? ` · ${c.make}` : ""}`;
}

/** "Roll back to here" is offered on every version but the latest. */
export const canRollBackTo = (row: QueueDecisionRow, latest: number) => row.version < latest;

/** The versions table's "Version" cell: a run of seedings as "a–b". */
export function versionLabel(row: Pick<QueueDecisionRow, "version" | "from_version">): string {
  return row.from_version != null && row.from_version !== row.version ? `${row.from_version}–${row.version}` : String(row.version);
}

/** The versions table's "Decision" cell (one seeding click: how many
 * parts; one rollback: how many changes). */
export function decisionLabel(row: Pick<QueueDecisionRow, "action" | "count" | "to_version">): string {
  const label = ACTION_LABELS[row.action] ?? row.action;
  const to = row.to_version != null ? `${label} to ${row.to_version}` : label;
  if ((row.count ?? 1) > 1) return `${to}: ${row.count} ${row.action === "seeded" ? "parts" : "changes"}`;
  return to;
}

/** A text as the API compares a removed one with the price book's
 * wordings (component_queue._book_key): any case, spacing or punctuation,
 * each word's plural stem (partSearch's stem). */
export function bookKey(text: string | null | undefined): string {
  return (String(text ?? "").toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []).map(stem).join(" ");
}

/** The part's own texts (not its other names). */
const OWN_TEXT_KINDS = new Set(["name", "prints as", "prints as on a tail gate", "an earlier text"]);

/** Review-3d N1: what a privacy edit takes away that is a price-book
 * wording -- the part's own texts it no longer has after the edit (`after`:
 * its name and wordings as saved), and the other names ticked with it --
 * so the dialog can say the seed page will hide them for good. */
export function hiddenFromSeeding(
  c: Pick<QueueComponent, "privacy_texts" | "book_texts">,
  after: (string | null | undefined)[],
  alsoTicked: string[] = []
): string[] {
  const book = new Set((c.book_texts ?? []).map(bookKey));
  const keep = new Set(after.map(bookKey).filter(Boolean));
  const own = (c.privacy_texts ?? []).filter((t) => OWN_TEXT_KINDS.has(t.kind)).map((t) => t.text);
  const out: string[] = [];
  const seen = new Set<string>();
  for (const text of [...own, ...alsoTicked]) {
    const key = bookKey(text);
    if (key && book.has(key) && !keep.has(key) && !seen.has(key)) {
      seen.add(key);
      out.push(text);
    }
  }
  return out;
}

// ---- on a case: the merge note (B.6) ------------------------------------------------

type Item = {
  part?: string | null;
  other_part_name?: string | null;
  component_key?: string | null;
  component_kept?: boolean;
  component_rev?: number | null;
  component_seen?: number | null;
};
type Components = Record<string, LearnedComponent & { merged_into?: MergeTarget | null }>;

/** The note on an open case's row whose component an admin merged into
 * another, until the person chose: null when there is none (a signed-off
 * case never shows one). */
export function mergedNote(item: Item, components: Components | null | undefined, locked: boolean): MergeTarget | null {
  if (locked || item.component_kept || !item.component_key) return null;
  const c = components?.[item.component_key];
  return c?.status === "merged" && c.merged_into ? c.merged_into : null;
}

const sideOf = (name: string | null | undefined): "left" | "right" | null => {
  const m = / (LH|RH)$/.exec(String(name ?? "").trim());
  return m ? (m[1] === "LH" ? "left" : "right") : null;
};

/** "Use X": the row's new part. A core X by its canonical name for the
 * row's side (its "(side undetermined)" twin, or the plain name, without
 * one); a learned X as a named Other carrying its key, the side last. */
export function targetPatch(item: Item, target: MergeTarget): { part: string; other_part_name: string | null; component_key: string | null } {
  const side = sideOf(item.other_part_name);
  if (target.names) {
    const name = (side && target.names[side]) || target.names.plain || (!side && target.twin) || target.names.left || target.name;
    return { part: name, other_part_name: null, component_key: null };
  }
  const code = target.side_rule === "sided" && side ? (side === "left" ? " LH" : " RH") : "";
  return { part: OTHER_PART, other_part_name: `${target.name}${code}`, component_key: target.key };
}

/** What a text removed for privacy reads as (components.REDACTED). */
export const REDACTED = "[removed]";

/** The note on an open case's row whose component an admin changed --
 * merged it into another part, renamed it, or changed how it prints
 * (review-3c H1, M2) -- with what its two buttons put on the row. The
 * person chooses; nothing on the row changes by itself. Null: no note (or a
 * signed-off case). */
export interface ComponentNote {
  message: string;
  useLabel: string;
  use: { part?: string; other_part_name?: string | null; component_key?: string | null; component_rev?: number | null };
  keep: { component_kept?: boolean; component_seen?: number };
}

export function componentNote(item: Item, components: Components | null | undefined, locked: boolean): ComponentNote | null {
  const merged = mergedNote(item, components, locked);
  if (merged)
    return {
      message: `An admin merged this into ${merged.name}.`,
      useLabel: `Use ${merged.name}`,
      use: targetPatch(item, merged),
      keep: { component_kept: true },
    };
  if (locked || !item.component_key) return null;
  const c = components?.[item.component_key] as
    | (LearnedComponent & { rev?: number; texts?: ({ name: string; firm_wording: string } | null)[] | null })
    | undefined;
  // A row saved before 3C has no revision: revision 0 (review-3c-fixes L1).
  const rev = typeof item.component_rev === "number" ? item.component_rev : 0;
  if (!c || c.status === "merged" || typeof c.rev !== "number") return null;
  if (rev === c.rev || item.component_seen === c.rev || c.name === REDACTED) return null;
  const old = c.texts?.[rev];
  if (!old) return null;
  const renamed = old.name.toLowerCase() !== c.name.toLowerCase();
  const side = sideOf(item.other_part_name);
  const code = c.side_rule === "sided" && side ? (side === "left" ? " LH" : " RH") : "";
  return {
    message: renamed ? `An admin renamed this part to "${c.name}".` : `An admin changed how this part prints: "${c.firm_wording}".`,
    useLabel: renamed ? "Use the new name" : "Use the new wording",
    use: { other_part_name: `${c.name}${code}`, component_key: c.key, component_rev: c.rev },
    keep: { component_seen: c.rev },
  };
}
