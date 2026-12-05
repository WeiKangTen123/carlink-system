/** Knowledge > "Promotion candidates" (step 4D; admins only): GET
 * /admin/promotion-candidates (bot-service app/api/promotion.py, app/parts/
 * promotion.py) -- which learned links and learned components already have
 * the evidence for the next rung of the promotion ladder, and what each one
 * still misses:
 *
 *   P2  learned suggestions (the owner's switch)
 *   P3  the link table (a code release)
 *   P4  the AI's lists (a code release)
 *
 * READ ONLY: the list promotes nothing. Counts, keys and the library's own
 * names only: no case, no name.
 *
 * Pure (no React, no fetching), so scripts/check-promotion.mjs can check it
 * with Node alone. The answer is read so that a field an older server leaves
 * out never breaks the tab. */

import { plural } from "./learnedLinks";

export type PromotionState = "not_enough_cases" | "none_qualify" | "ready";
export type RungStatus = "qualifies" | "waiting" | "not_yet" | "never" | "not_counted";
export type Rung = "P2" | "P3" | "P4";

/** What a rung still needs: a code, how many (null: not a number), and the
 * server's own sentence ("needs 2 more signed-off cases ..."). */
export type Missing = { code: string; need: number | null; text: string };

export type LinkContext = { make: string | null; model_key: string | null; body_type: string | null; impact_end: string | null };

/** A component's best learned link (step 4B's counts), as the companion. */
export type BestLink = {
  level: string;
  context: LinkContext;
  trigger: string;
  hit: string;
  trigger_weight: number;
  companion_weight: number;
  signers: number;
  wilson_low: number;
  passes: boolean;
};

export type ComponentCandidate = {
  key: string;
  name: string;
  kind: string;
  /** Its main part, as the library names it, or null. */
  parent: string | null;
  area: string | null;
  /** The rung it is on now ("P1": approved). */
  now: string;
  /** Parts an admin merged into it (their cases count for it). */
  merged_in: number;
  added: { cases: number; weight: number; signers: number };
  P2: { status: RungStatus; missing: Missing[]; link: BestLink | null };
  P3: { status: RungStatus; missing: Missing[]; waiting: Missing[]; cases: number; weight: number; signers: number };
  P4: {
    status: RungStatus;
    missing: Missing[];
    /** What it waits on with the counts met: about 30 real sign-offs;
     * whether a new component is seen without taking a panel off, which
     * can't be recorded yet (a later step adds the mark). */
    waiting: Missing[];
    cases: number;
    weight: number;
    signers: number;
    makes: number;
    /** One of the first (about 5) names a release would take: P4 evidence
     * only -- the part may be only P1 today. */
    first_release: boolean;
  };
};

export type LinkCandidate = BestLink & {
  companion: string;
  kind: "part" | "fitting";
  status: RungStatus;
  missing: Missing[];
};

export type Promotion = {
  state: PromotionState;
  sign_offs: { signed_off: number; counted: number; needed: number; left_out: { not_confirmed: number; practice: number } };
  learned_links: { switch: "on" | "off"; state: "off" | "not_built" | "built"; built_at: string | null; fingerprint: string };
  thresholds: {
    P2: { min_trigger_cases: number; min_companion_cases: number; min_signers: number; min_wilson: number; min_sign_offs: number };
    P3: { min_cases: number; min_signers: number; max_dismiss_rate: number; proposed: boolean };
    P4: { min_cases: number; min_signers: number; min_makes: number; per_release: number; proposed: boolean };
  };
  summary: {
    P2: { links: number; components: number };
    P3: { qualify: number; waiting: number };
    P4: { qualify: number; waiting: number; first_release: number };
  };
  approved_unused: number;
  components: ComponentCandidate[];
  components_total: number;
  links: LinkCandidate[];
};

const STATES: readonly PromotionState[] = ["not_enough_cases", "none_qualify", "ready"];
const STATUSES: readonly RungStatus[] = ["qualifies", "waiting", "not_yet", "never", "not_counted"];

export const BAR_DEFAULTS: Promotion["thresholds"] = {
  P2: { min_trigger_cases: 5, min_companion_cases: 3, min_signers: 2, min_wilson: 0.4, min_sign_offs: 30 },
  P3: { min_cases: 10, min_signers: 3, max_dismiss_rate: 0.5, proposed: true },
  P4: { min_cases: 15, min_signers: 3, min_makes: 2, per_release: 5, proposed: true },
};

function isObj(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

/** A non-negative number, fractions kept (weighted counts, rates). */
function amount(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function status(value: unknown): RungStatus {
  // Anything unknown reads as "not yet": never as qualifying.
  return STATUSES.includes(value as RungStatus) ? (value as RungStatus) : "not_yet";
}

function missingList(value: unknown): Missing[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((m) => {
    if (!isObj(m)) return [];
    const said = text(m.text);
    if (!said) return [];
    return [{ code: text(m.code) ?? "", need: typeof m.need === "number" && Number.isFinite(m.need) && m.need > 0 ? Math.ceil(m.need) : null, text: said }];
  });
}

function readContext(raw: unknown): LinkContext {
  const c = isObj(raw) ? raw : {};
  return { make: text(c.make), model_key: text(c.model_key), body_type: text(c.body_type), impact_end: text(c.impact_end) };
}

function readBest(raw: unknown): BestLink | null {
  if (!isObj(raw)) return null;
  const trigger = text(raw.trigger);
  if (!trigger) return null;
  return {
    level: text(raw.level) ?? "all",
    context: readContext(raw.context),
    trigger,
    hit: text(raw.hit) ?? "any",
    trigger_weight: amount(raw.trigger_weight),
    companion_weight: amount(raw.companion_weight),
    signers: count(raw.signers),
    wilson_low: Math.min(amount(raw.wilson_low), 1),
    // Only a real true passes.
    passes: raw.passes === true,
  };
}

function readComponent(raw: unknown): ComponentCandidate[] {
  if (!isObj(raw)) return [];
  const key = text(raw.key);
  const name = text(raw.name);
  if (!key || !name) return [];
  const added = isObj(raw.added) ? raw.added : {};
  const p2 = isObj(raw.P2) ? raw.P2 : {};
  const p3 = isObj(raw.P3) ? raw.P3 : {};
  const p4 = isObj(raw.P4) ? raw.P4 : {};
  return [
    {
      key,
      name,
      kind: text(raw.kind) ?? "part",
      parent: text(raw.parent),
      area: text(raw.area),
      now: text(raw.now) ?? "P1",
      merged_in: count(raw.merged_in),
      added: { cases: count(added.cases), weight: amount(added.weight), signers: count(added.signers) },
      P2: { status: status(p2.status), missing: missingList(p2.missing), link: readBest(p2.link) },
      P3: {
        status: status(p3.status),
        missing: missingList(p3.missing),
        waiting: missingList(p3.waiting),
        cases: count(p3.cases),
        weight: amount(p3.weight),
        signers: count(p3.signers),
      },
      P4: {
        status: status(p4.status),
        missing: missingList(p4.missing),
        waiting: missingList(p4.waiting),
        cases: count(p4.cases),
        weight: amount(p4.weight),
        signers: count(p4.signers),
        makes: count(p4.makes),
        first_release: p4.first_release === true,
      },
    },
  ];
}

function readLink(raw: unknown): LinkCandidate[] {
  const best = readBest(raw);
  if (!best || !isObj(raw)) return [];
  const companion = text(raw.companion);
  if (!companion) return [];
  return [{ ...best, companion, kind: raw.kind === "fitting" ? "fitting" : "part", status: status(raw.status), missing: missingList(raw.missing) }];
}

function readBars(raw: unknown): Promotion["thresholds"] {
  const th = isObj(raw) ? raw : {};
  const out = {
    P2: { ...BAR_DEFAULTS.P2 },
    P3: { ...BAR_DEFAULTS.P3 },
    P4: { ...BAR_DEFAULTS.P4 },
  };
  for (const rung of ["P2", "P3", "P4"] as const) {
    const got = isObj(th[rung]) ? (th[rung] as Record<string, unknown>) : {};
    const bar = out[rung] as Record<string, number | boolean>;
    for (const key of Object.keys(bar)) {
      if (key === "proposed") continue;
      const v = got[key];
      if (typeof v === "number" && Number.isFinite(v) && v >= 0) bar[key] = v;
    }
    // P3 and P4 are proposed unless the server says, for real, they are not.
    if (rung !== "P2") bar.proposed = got.proposed !== false;
  }
  return out;
}

/** The API's answer, every field checked: a missing or odd value is 0,
 * null or an empty list, never an error; an unknown status is "not yet",
 * never "qualifies". */
export function normalizePromotion(body: unknown): Promotion {
  const raw = isObj(body) ? body : {};
  const so = isObj(raw.sign_offs) ? raw.sign_offs : {};
  const left = isObj(so.left_out) ? so.left_out : {};
  const ll = isObj(raw.learned_links) ? raw.learned_links : {};
  const sum = isObj(raw.summary) ? raw.summary : {};
  const s2 = isObj(sum.P2) ? sum.P2 : {};
  const s3 = isObj(sum.P3) ? sum.P3 : {};
  const s4 = isObj(sum.P4) ? sum.P4 : {};
  const thresholds = readBars(raw.thresholds);
  const llState = ll.state === "built" || ll.state === "not_built" ? ll.state : "off";
  const components = Array.isArray(raw.components) ? raw.components.flatMap(readComponent) : [];
  return {
    state: STATES.includes(raw.state as PromotionState) ? (raw.state as PromotionState) : "not_enough_cases",
    sign_offs: {
      signed_off: count(so.signed_off),
      counted: count(so.counted),
      needed: count(so.needed) || thresholds.P2.min_sign_offs,
      left_out: { not_confirmed: count(left.not_confirmed), practice: count(left.practice) },
    },
    learned_links: {
      switch: ll.switch === "on" ? "on" : "off",
      state: llState,
      built_at: text(ll.built_at),
      fingerprint: typeof ll.fingerprint === "string" && /^[0-9a-f]{1,64}$/.test(ll.fingerprint) ? ll.fingerprint : "",
    },
    thresholds,
    summary: {
      P2: { links: count(s2.links), components: count(s2.components) },
      P3: { qualify: count(s3.qualify), waiting: count(s3.waiting) },
      P4: { qualify: count(s4.qualify), waiting: count(s4.waiting), first_release: count(s4.first_release) },
    },
    approved_unused: count(raw.approved_unused),
    components,
    components_total: Math.max(count(raw.components_total), components.length),
    links: Array.isArray(raw.links) ? raw.links.flatMap(readLink) : [],
  };
}

/** What the tab says above the lists: a title and a line. Honest about too
 * few cases; never says anything was promoted or is used. */
export function stateText(view: Promotion): { title: string; body: string } {
  const { counted, needed } = view.sign_offs;
  const changes = "This list changes nothing: P2 is the owner's switch, P3 and P4 are code releases.";
  switch (view.state) {
    case "not_enough_cases":
      return {
        title: "Not enough signed-off cases yet",
        body: `${plural(counted, "real sign-off")} so far, of about ${needed} needed before any learned suggestion. The counts below are early. ${changes}`,
      };
    case "none_qualify":
      return {
        title: "Nothing qualifies yet",
        body: `${plural(counted, "real sign-off")} counted, but no link or component meets every bar for its next step yet. ${changes}`,
      };
    default: {
      const n = view.summary.P2.links + view.summary.P2.components + view.summary.P3.qualify + view.summary.P4.qualify;
      return {
        title: `${plural(n, "candidate")} for a next step`,
        body: `From ${plural(counted, "real sign-off")}. ${changes}`,
      };
    }
  }
}

/** The components list when it is empty (review-4d L7): "not enough
 * signed-off cases" only when that is the reason. */
export function emptyComponentsText(view: Promotion): string {
  const unused = view.approved_unused ? ` ${plural(view.approved_unused, "approved component")} not used yet.` : "";
  const lead = view.state === "not_enough_cases" ? "Not enough signed-off cases yet: no" : "No";
  return `${lead} approved new component has been added on a counted case yet.${unused}`;
}

/** What "first release" means (review-4d L2): P4 evidence only. */
export const FIRST_RELEASE_NOTE =
  "“First release” marks P4 evidence only: a part marked may still be only P1 today (approved, not yet a learned suggestion or in the link table), and it still climbs through P2 and P3 first unless the owner decides otherwise.";

/** The "first release" note, only when a row is marked (re-review N1):
 * today nothing can be, so it would promise what nothing reaches. */
export function firstReleaseNote(view: Promotion): string | null {
  return view.summary.P4.first_release > 0 || view.components.some((c) => c.P4.first_release) ? FIRST_RELEASE_NOTE : null;
}

/** Why P4 parts with the counts met still wait (re-review R-L1): said
 * plainly -- there is nothing to confirm visibility with yet. */
export const P4_WAITING_NOTE =
  "on the sign-offs, or on whether the part is seen without taking a panel off \u2013 that can't be recorded yet (a later step adds the mark), so check it by eye when choosing a P4 release";

/** Where the P2 counts come from (step 4B), in words. */
export function learnedText(view: Promotion): string {
  if (view.learned_links.state === "off") {
    return "Learned-link counts aren't built yet: LEARNED_LINKS_REBUILD is off on this server, so P2 can't be counted.";
  }
  if (view.learned_links.state === "not_built") {
    return "Learned-link counts aren't built yet: they are built when the server starts, then once a day.";
  }
  return "P2 uses the learned links' last daily build (Knowledge > Learned links).";
}

const STATUS_TEXT: Record<RungStatus, string> = {
  qualifies: "qualifies",
  waiting: "counts met, waiting",
  not_yet: "not yet",
  never: "never",
  not_counted: "not counted yet",
};

/** A rung's status in words. */
export function statusText(s: RungStatus): string {
  return STATUS_TEXT[s] ?? "not yet";
}

const STATUS_CHIP: Record<RungStatus, string> = {
  qualifies: "minor",
  waiting: "moderate",
  not_yet: "unrated",
  never: "unrated",
  not_counted: "unrated",
};

/** The chip-severity class of a status (green only for "qualifies"). */
export function statusChip(s: RungStatus): string {
  return STATUS_CHIP[s] ?? "unrated";
}

/** What a rung still needs and waits on, one sentence each. */
export function rungNotes(rung: { missing: Missing[]; waiting?: Missing[] }): string[] {
  return [...rung.missing, ...(rung.waiting ?? [])].map((m) => m.text);
}

const KINDS: Record<string, string> = {
  panel: "panel",
  part: "part",
  mechanical: "mechanical",
  electrical: "electrical",
  interior: "interior",
  fitting: "fitting",
};

export function kindText(kind: string): string {
  return KINDS[kind] ?? kind;
}

/** The bars in one line each, "proposed" where the owner hasn't set them. */
export function barsText(th: Promotion["thresholds"]): Record<Rung, string> {
  const pct = (v: number) => `${Math.round(Math.min(Math.max(v, 0), 1) * 100)}%`;
  const proposed = (p: boolean) => (p ? " (proposed)" : "");
  return {
    P2: `a learned link with ${th.P2.min_trigger_cases} cases with the first part, ${th.P2.min_companion_cases} with both, ${th.P2.min_signers} different people and a 95% lower bound of ${pct(th.P2.min_wilson)}; about ${th.P2.min_sign_offs} real sign-offs overall`,
    P3: `${th.P3.min_cases} cases where people added it next to its main part, ${th.P3.min_signers} people, dismissed under ${pct(th.P3.max_dismiss_rate)} of the time in shadow; about ${th.P2.min_sign_offs} real sign-offs overall first${proposed(th.P3.proposed)}`,
    P4: `a panel or part seen without taking a panel off (never a fitting or a hidden part; for a new part that can't be recorded yet \u2013 a later step adds the mark, until then check it by eye when choosing a P4 release \u2013 and one with no main part can't be checked), ${th.P4.min_cases} cases where people added it and the AI read its area (on the car's side, that same side; a part with no LH / RH needs both sides read, and its Sides set to "LH and RH"), ${th.P4.min_signers} people, ${th.P4.min_makes} makes; about ${th.P2.min_sign_offs} real sign-offs overall first; about ${th.P4.per_release} names a release${proposed(th.P4.proposed)}`,
  };
}
