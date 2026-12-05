/** Knowledge > "Learned links" (step 4B, shadow; admins only): the last
 * daily build of GET /admin/learned-links (bot-service app/api/
 * learned_links.py, app/parts/learned_links.py) -- from signed-off cases a
 * person confirmed, how often a part or fitting was on the final list with
 * another. Counts and part names only: no case, no name. Nothing uses these
 * links yet: not the AI, not the suggestions.
 *
 * Pure (no React, no fetching), so scripts/check-learned-links.mjs can
 * check it with Node alone. The answer is read so that a field an older
 * server leaves out never breaks the tab. */

export type LearnedState = "not_built" | "not_enough_cases" | "none_pass" | "ready";

export type LearnedBuild = {
  /** When it was built (ISO, UTC), or null. */
  built_at: string | null;
  /** 16 hex of the inputs and thresholds: the same evidence, the same value. */
  fingerprint: string;
  /** A fair-test build "as of" a date (ISO), or null. */
  as_of: string | null;
  cases: {
    /** Signed-off cases with observations. */
    signed_off: number;
    /** Of those, the ones counted. */
    counted: number;
    /** Of those counted, older than 18 months (count half). */
    decayed: number;
    left_out: { not_confirmed: number; practice: number; asked: number; after_as_of: number };
  };
  thresholds: {
    min_trigger_cases: number;
    min_companion_cases: number;
    min_signers: number;
    min_wilson: number;
    decay_after_months: number;
    decay_weight: number;
  };
  triggers: number;
  links: number;
  passing: number;
};

export type LearnedLink = {
  level: string;
  context: { make: string | null; model_key: string | null; body_type: string | null; impact_end: string | null };
  trigger: string;
  hit: string;
  companion: string;
  kind: "part" | "fitting";
  trigger_cases: number;
  companion_cases: number;
  trigger_weight: number;
  companion_weight: number;
  prompted_cases: number;
  dismissed_cases: number;
  signers: number;
  rate: number;
  wilson_low: number;
  passes: boolean;
  why_not: string[];
  /** YYYY-MM-DD, or null. */
  last_seen: string | null;
  /** Step 4C: an admin or the auto-pause switched the pair off (Settings >
   * AI accuracy > Measure). Only a real true. */
  switched_off: boolean;
};

export type LearnedLinks = {
  switch: "on" | "off";
  state: LearnedState;
  /** The fewest cases with a trigger a link needs (5). */
  needed_cases: number;
  build: LearnedBuild | null;
  top: LearnedLink[];
  /** Step 4C: the passing links less those switched off (an older server:
   * the build's own count), and how many passing links are switched off. */
  passing: number;
  switched_off: number;
};

const STATES: readonly LearnedState[] = ["not_built", "not_enough_cases", "none_pass", "ready"];

export const THRESHOLD_DEFAULTS: LearnedBuild["thresholds"] = {
  min_trigger_cases: 5,
  min_companion_cases: 3,
  min_signers: 2,
  min_wilson: 0.4,
  decay_after_months: 18,
  decay_weight: 0.5,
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

function readBuild(raw: unknown): LearnedBuild | null {
  if (!isObj(raw)) return null;
  const cases = isObj(raw.cases) ? raw.cases : {};
  const left = isObj(cases.left_out) ? cases.left_out : {};
  const th = isObj(raw.thresholds) ? raw.thresholds : {};
  const thresholds = { ...THRESHOLD_DEFAULTS };
  for (const key of Object.keys(THRESHOLD_DEFAULTS) as Array<keyof typeof THRESHOLD_DEFAULTS>) {
    if (typeof th[key] === "number" && Number.isFinite(th[key]) && (th[key] as number) >= 0) thresholds[key] = th[key] as number;
  }
  const fingerprint = typeof raw.fingerprint === "string" && /^[0-9a-f]{1,64}$/.test(raw.fingerprint) ? raw.fingerprint : "";
  return {
    built_at: text(raw.built_at),
    fingerprint,
    as_of: text(raw.as_of),
    cases: {
      signed_off: count(cases.signed_off),
      counted: count(cases.counted),
      decayed: count(cases.decayed),
      left_out: {
        not_confirmed: count(left.not_confirmed),
        practice: count(left.practice),
        asked: count(left.asked),
        after_as_of: count(left.after_as_of),
      },
    },
    thresholds,
    triggers: count(raw.triggers),
    links: count(raw.links),
    passing: count(raw.passing),
  };
}

function readLink(raw: unknown): LearnedLink[] {
  if (!isObj(raw)) return [];
  const trigger = text(raw.trigger);
  const companion = text(raw.companion);
  if (!trigger || !companion) return [];
  const ctx = isObj(raw.context) ? raw.context : {};
  const day = typeof raw.last_seen === "string" && /^\d{4}-\d{2}-\d{2}$/.test(raw.last_seen) ? raw.last_seen : null;
  return [
    {
      level: text(raw.level) ?? "all",
      context: { make: text(ctx.make), model_key: text(ctx.model_key), body_type: text(ctx.body_type), impact_end: text(ctx.impact_end) },
      trigger,
      hit: text(raw.hit) ?? "any",
      companion,
      kind: raw.kind === "fitting" ? "fitting" : "part",
      trigger_cases: count(raw.trigger_cases),
      companion_cases: count(raw.companion_cases),
      trigger_weight: amount(raw.trigger_weight),
      companion_weight: amount(raw.companion_weight),
      prompted_cases: count(raw.prompted_cases),
      dismissed_cases: count(raw.dismissed_cases),
      signers: count(raw.signers),
      rate: Math.min(amount(raw.rate), 1),
      wilson_low: Math.min(amount(raw.wilson_low), 1),
      // Only a real true passes: a missing field is "not passing".
      passes: raw.passes === true,
      why_not: Array.isArray(raw.why_not) ? raw.why_not.filter((r): r is string => typeof r === "string") : [],
      last_seen: day,
      switched_off: raw.switched_off === true,
    },
  ];
}

/** The API's answer, every field checked: a missing or odd value is 0, null
 * or an empty list, never an error. */
export function normalizeLearnedLinks(body: unknown): LearnedLinks {
  const raw = isObj(body) ? body : {};
  const build = readBuild(raw.build);
  const state = STATES.includes(raw.state as LearnedState) ? (raw.state as LearnedState) : build ? "none_pass" : "not_built";
  return {
    switch: raw.switch === "off" ? "off" : "on",
    state: build ? state : "not_built",
    needed_cases: count(raw.needed_cases) || build?.thresholds.min_trigger_cases || THRESHOLD_DEFAULTS.min_trigger_cases,
    build,
    top: Array.isArray(raw.top) ? raw.top.flatMap(readLink) : [],
    passing: typeof raw.passing === "number" && Number.isFinite(raw.passing) ? count(raw.passing) : (build?.passing ?? 0),
    switched_off: count(raw.switched_off),
  };
}

/** What the tab says above the list: a title and a line. Honest about too
 * few cases; never says a link is used. */
export function stateText(view: LearnedLinks): { title: string; body: string } {
  const counted = view.build?.cases.counted ?? 0;
  if (view.switch === "off") {
    return {
      title: "The daily rebuild is switched off",
      body: "LEARNED_LINKS_REBUILD is off on this server, so the table is kept empty. Nothing else changes.",
    };
  }
  switch (view.state) {
    case "not_built":
      return {
        title: "Not built yet",
        body: "The table is built when the server starts, then once a day.",
      };
    case "not_enough_cases":
      return {
        title: "Not enough signed-off cases yet",
        body: `${plural(counted, "confirmed signed-off case")} so far; a link needs at least ${view.needed_cases} cases with the same part. The counts below are too few to mean anything yet.`,
      };
    case "none_pass":
      return {
        title: "No link passes yet",
        body: `${plural(counted, "confirmed signed-off case")} counted, but no pair of parts meets every rule yet.`,
      };
    default:
      return {
        title: `${plural(view.passing, "link")} pass every rule`,
        body:
          `From ${plural(counted, "confirmed signed-off case")}. In shadow: nobody sees these and nothing uses them yet.` +
          (view.switched_off ? ` ${plural(view.switched_off, "passing link")} switched off (Settings > AI accuracy > Measure) not counted.` : ""),
      };
  }
}

export function plural(n: number, word: string): string {
  return `${n.toLocaleString("en-SG")} ${word}${n === 1 ? "" : "s"}`;
}

const LEVELS: Record<string, string> = {
  make_model_body: "Make + model + body",
  make_body: "Make + body",
  body_end: "Body + impact end",
  all: "All cars",
};

/** The context a link was counted in, e.g. "Make + body: Alphamotors SUV". */
export function contextLabel(link: Pick<LearnedLink, "level" | "context">): string {
  const c = link.context;
  const level = LEVELS[link.level] ?? link.level;
  const parts =
    link.level === "make_model_body"
      ? [c.make, c.model_key, c.body_type]
      : link.level === "make_body"
        ? [c.make, c.body_type]
        : link.level === "body_end"
          ? [c.body_type, c.impact_end ? `${c.impact_end} hit` : null]
          : [];
  const said = parts.filter((p): p is string => !!p).join(" ");
  return said ? `${level}: ${said}` : level;
}

const HITS: Record<string, string> = {
  any: "any hit",
  medium: "medium hit or harder",
  heavy: "heavy hit or harder",
  crush: "crush",
};

export function hitLabel(hit: string): string {
  return HITS[hit] ?? hit;
}

const REASONS: Record<string, string> = {
  trigger_cases: "too few cases with the first part",
  companion_cases: "too few cases with both",
  signers: "signed off by too few people",
  wilson: "rate not sure enough yet",
  fitting_unguarded: "fittings can't be told apart from checklist picks yet",
};

/** Why a link does not pass, in words. */
export function reasonText(reason: string): string {
  return REASONS[reason] ?? reason;
}

/** 0.4365 -> "44%". */
export function percent(value: number): string {
  return `${Math.round(Math.min(Math.max(value, 0), 1) * 100)}%`;
}

/** A weighted count: whole when whole, else one decimal ("4.5"). */
export function weight(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}
