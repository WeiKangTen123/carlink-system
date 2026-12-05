/** Settings > AI accuracy > "Measure" (step 4C, K5; admins only): GET
 * /admin/ai-accuracy/measure (bot-service app/api/measure.py) --
 *   - the learned links (shadow) with their showings, hits and hit rate,
 *     their off switches, the switch history and the auto-pause;
 *   - per-component hit rates from the part observations;
 *   - the AI's accuracy grouped by knowledge stamp ("versions side by side").
 * Counts, part and library names, keys and version strings only: no case, no
 * name, no typed text.
 *
 * Pure (no React, no fetching), so scripts/check-measure.mjs can check it
 * with Node alone. The answer is read so that a field an older server leaves
 * out never breaks the page. */

export type SwitchState = "on" | "off";
export type SwitchedBy = "admin" | "auto_pause";
export type LinksState = "off" | "not_built" | "no_showings" | "ready";

export type MeasuredLink = {
  /** "<trigger>><companion>", or null when it can't be switched (a typed
   * name or a fitting's wording). */
  pair: string | null;
  trigger_key: string | null;
  companion_key: string | null;
  trigger: string;
  companion: string;
  kind: "part" | "fitting";
  level: string;
  hit: string;
  showings: number;
  hits: number;
  hit_rate: number | null;
  dismissed: number;
  passes: boolean;
  weak: boolean;
  /** The pair passes at another level or hit band: the auto-pause leaves
   * it on (review-4c L1). */
  passing_elsewhere: boolean;
  switchable: boolean;
  switch: SwitchState;
  switched_by: SwitchedBy | null;
};

export type SwitchChange = {
  pair: string;
  trigger_key: string;
  companion_key: string;
  trigger: string;
  companion: string;
  state: SwitchState;
  by: SwitchedBy;
  /** YYYY-MM-DD in Malaysia time, or null. */
  on: string | null;
  reason: string;
  /** The pair is in the current counts (off list only). */
  in_build: boolean;
};

export type AutoPause = {
  switch: SwitchState;
  rule: { min_showings: number; max_rate: number };
  last_run: {
    at: string | null;
    /** The run's day in Malaysia time. */
    on: string | null;
    weak: number;
    paused: number;
    already_off: number;
    admin_set: number;
    passing_elsewhere: number;
    not_switchable: number;
  } | null;
  would_pause: number;
  passing_elsewhere: number;
  not_switchable: number;
};

export type MeasuredLinks = {
  switch: SwitchState;
  state: LinksState;
  built_at: string | null;
  fingerprint: string | null;
  counted_cases: number | null;
  measured: number;
  weak: number;
  links: MeasuredLink[];
  off: SwitchChange[];
  history: SwitchChange[];
  reasons: Record<string, string>;
  /** The reason codes that fit each change (the API checks them too). */
  reasons_for: Record<SwitchState, string[]>;
  auto_pause: AutoPause;
};

export type ComponentRate = {
  key: string;
  component: string;
  kept: number;
  removed: number;
  missed: number;
  from_suggestion: number;
  dismissed: number;
  left: number;
  cases: number;
  ai_found: number;
  hit_rate: number | null;
  found_rate: number | null;
  suggested: number;
  suggestion_rate: number | null;
};

export type VersionKeys = {
  profile: string | null;
  links: string | null;
  car_map: string | null;
  prompt: string | null;
  /** What the read step sent: 8 hex of its prompt and schema hashes. */
  read_hash: string | null;
  learned_links: string | null;
  kits: string | null;
  /** The L1 rules switched off when its cases were read (L1_RULE_SWITCHES
   * on): "none" or "<n>:<8 hex>". Only on a group whose stamps have it --
   * absent when the switch was off, as before. */
  l1_off?: string;
};

export type VersionGroup = {
  stamped: boolean;
  version: VersionKeys | null;
  library: { from: number; to: number } | null;
  /** The releases its cases were read on, newest first (not split on). */
  releases: string[];
  first_month: string | null;
  last_month: string | null;
  cases: number;
  damage: { kept: number; removed: number; added: number };
  rates: { parts_kept: number | null; parts_removed: number | null; parts_added: number | null };
  suggestions: { shown: number; added: number; dismissed: number; hit_rate: number | null };
};

export type Measure = {
  learned_links: MeasuredLinks;
  components: { cases: number; total: number; rows: ComponentRate[] };
  versions: { cases: number; groups_total: number; groups: VersionGroup[] };
};

/** The rule as the API ships it (link_switches.MIN_SHOWINGS / MAX_RATE). */
export const RULE_DEFAULT = { min_showings: 10, max_rate: 0.2 };

/** The reason codes an admin picks from (link_switches.REASONS). */
export const REASONS_DEFAULT: Record<string, string> = {
  wrong_pair: "The parts don't go together",
  rarely_right: "Rarely right",
  checking: "Checking it",
  checked_fine: "Checked: it is fine",
  other: "Another reason",
};

/** The reasons that fit each change (link_switches.REASONS_FOR). */
export const REASONS_FOR_DEFAULT: Record<SwitchState, string[]> = {
  off: ["wrong_pair", "rarely_right", "checking", "other"],
  on: ["checked_fine", "other"],
};

const LINK_STATES: readonly LinksState[] = ["off", "not_built", "no_showings", "ready"];
const VERSION_FIELDS: Array<Exclude<keyof VersionKeys, "l1_off">> = ["profile", "links", "car_map", "prompt", "read_hash", "learned_links", "kits"];

function isObj(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

/** A rate 0..1, or null (nothing to divide by, or not a number). */
function rate(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? Math.min(value, 1) : null;
}

function text(value: unknown, max = 120): string | null {
  return typeof value === "string" && value.trim() ? value.trim().slice(0, max) : null;
}

function day(value: unknown): string | null {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : null;
}

function month(value: unknown): string | null {
  return typeof value === "string" && /^\d{4}-\d{2}$/.test(value) ? value : null;
}

function switchState(value: unknown): SwitchState {
  return value === "off" ? "off" : "on";
}

function by(value: unknown): SwitchedBy {
  return value === "auto_pause" ? "auto_pause" : "admin";
}

function readLink(raw: unknown): MeasuredLink[] {
  if (!isObj(raw)) return [];
  const trigger = text(raw.trigger);
  const companion = text(raw.companion);
  if (!trigger || !companion) return [];
  const switchable = raw.switchable === true && !!text(raw.pair) && !!text(raw.trigger_key) && !!text(raw.companion_key);
  const showings = count(raw.showings);
  return [
    {
      pair: switchable ? text(raw.pair, 260) : null,
      trigger_key: switchable ? text(raw.trigger_key) : null,
      companion_key: switchable ? text(raw.companion_key) : null,
      trigger,
      companion,
      kind: raw.kind === "fitting" ? "fitting" : "part",
      level: text(raw.level) ?? "all",
      hit: text(raw.hit) ?? "any",
      showings,
      hits: Math.min(count(raw.hits), showings),
      hit_rate: rate(raw.hit_rate),
      dismissed: count(raw.dismissed),
      passes: raw.passes === true,
      // Only a real true: the rule's own word.
      weak: raw.weak === true,
      passing_elsewhere: raw.passing_elsewhere === true,
      switchable,
      switch: switchState(raw.switch),
      switched_by: raw.switched_by === "admin" || raw.switched_by === "auto_pause" ? raw.switched_by : null,
    },
  ];
}

function readChange(raw: unknown): SwitchChange[] {
  if (!isObj(raw)) return [];
  const pair = text(raw.pair, 260);
  const trigger_key = text(raw.trigger_key);
  const companion_key = text(raw.companion_key);
  if (!pair || !trigger_key || !companion_key) return [];
  return [
    {
      pair,
      trigger_key,
      companion_key,
      trigger: text(raw.trigger) ?? trigger_key,
      companion: text(raw.companion) ?? companion_key,
      state: switchState(raw.state),
      by: by(raw.by),
      on: day(raw.on),
      reason: text(raw.reason, 40) ?? "other",
      in_build: raw.in_build === true,
    },
  ];
}

function readAutoPause(raw: unknown): AutoPause {
  const ap = isObj(raw) ? raw : {};
  const rule = isObj(ap.rule) ? ap.rule : {};
  const run = isObj(ap.last_run) ? ap.last_run : null;
  return {
    switch: ap.switch === "on" ? "on" : "off",
    rule: {
      min_showings: count(rule.min_showings) || RULE_DEFAULT.min_showings,
      max_rate: rate(rule.max_rate) ?? RULE_DEFAULT.max_rate,
    },
    last_run: run
      ? {
          at: text(run.at, 40),
          on: day(run.on),
          weak: count(run.weak),
          paused: count(run.paused),
          already_off: count(run.already_off),
          admin_set: count(run.admin_set),
          passing_elsewhere: count(run.passing_elsewhere),
          not_switchable: count(run.not_switchable),
        }
      : null,
    would_pause: count(ap.would_pause),
    passing_elsewhere: count(ap.passing_elsewhere),
    not_switchable: count(ap.not_switchable),
  };
}

function readLinks(raw: unknown): MeasuredLinks {
  const ll = isObj(raw) ? raw : {};
  const reasons: Record<string, string> = {};
  if (isObj(ll.reasons)) {
    for (const [code, label] of Object.entries(ll.reasons)) {
      const said = text(label);
      if (/^[a-z_]{1,40}$/.test(code) && said) reasons[code] = said;
    }
  }
  const reasonsFor: Record<SwitchState, string[]> = { off: [...REASONS_FOR_DEFAULT.off], on: [...REASONS_FOR_DEFAULT.on] };
  if (isObj(ll.reasons_for)) {
    for (const st of ["off", "on"] as const) {
      const codes = ll.reasons_for[st];
      if (Array.isArray(codes)) {
        const kept = codes.filter((c): c is string => typeof c === "string" && /^[a-z_]{1,40}$/.test(c));
        if (kept.length) reasonsFor[st] = kept;
      }
    }
  }
  const switchOn = ll.switch === "on" ? "on" : "off";
  const state = LINK_STATES.includes(ll.state as LinksState) ? (ll.state as LinksState) : switchOn === "on" ? "not_built" : "off";
  return {
    switch: switchOn,
    state: switchOn === "off" ? "off" : state,
    built_at: text(ll.built_at, 40),
    fingerprint: typeof ll.fingerprint === "string" && /^[0-9a-f]{1,64}$/.test(ll.fingerprint) ? ll.fingerprint : null,
    counted_cases: typeof ll.counted_cases === "number" ? count(ll.counted_cases) : null,
    measured: count(ll.measured),
    weak: count(ll.weak),
    links: Array.isArray(ll.links) ? ll.links.flatMap(readLink) : [],
    off: Array.isArray(ll.off) ? ll.off.flatMap(readChange) : [],
    history: Array.isArray(ll.history) ? ll.history.flatMap(readChange) : [],
    reasons: Object.keys(reasons).length ? reasons : { ...REASONS_DEFAULT },
    reasons_for: reasonsFor,
    auto_pause: readAutoPause(ll.auto_pause),
  };
}

function readComponent(raw: unknown): ComponentRate[] {
  if (!isObj(raw)) return [];
  const key = text(raw.key);
  const component = text(raw.component);
  if (!key || !component) return [];
  return [
    {
      key,
      component,
      kept: count(raw.kept),
      removed: count(raw.removed),
      missed: count(raw.missed),
      from_suggestion: count(raw.from_suggestion),
      dismissed: count(raw.dismissed),
      left: count(raw.left),
      cases: count(raw.cases),
      ai_found: count(raw.ai_found),
      hit_rate: rate(raw.hit_rate),
      found_rate: rate(raw.found_rate),
      suggested: count(raw.suggested),
      suggestion_rate: rate(raw.suggestion_rate),
    },
  ];
}

function readGroup(raw: unknown): VersionGroup[] {
  if (!isObj(raw)) return [];
  const v = isObj(raw.version) ? raw.version : null;
  const version = v
    ? (Object.fromEntries(VERSION_FIELDS.map((k) => [k, text(v[k], 40)])) as VersionKeys)
    : null;
  const l1Off = v && typeof v.l1_off === "string" && /^(none|\d{1,4}:[0-9a-f]{8})$/.test(v.l1_off) ? v.l1_off : null;
  if (version && l1Off) version.l1_off = l1Off;
  const lib = isObj(raw.library) ? raw.library : null;
  const from = lib && typeof lib.from === "number" && Number.isFinite(lib.from) ? Math.floor(lib.from) : null;
  const to = lib && typeof lib.to === "number" && Number.isFinite(lib.to) ? Math.floor(lib.to) : null;
  const d = isObj(raw.damage) ? raw.damage : {};
  const r = isObj(raw.rates) ? raw.rates : {};
  const s = isObj(raw.suggestions) ? raw.suggestions : {};
  return [
    {
      stamped: raw.stamped === true && version !== null,
      version: raw.stamped === true ? version : null,
      library: from !== null && to !== null ? { from: Math.min(from, to), to: Math.max(from, to) } : null,
      releases: Array.isArray(raw.releases)
        ? raw.releases.flatMap((r) => {
            const t = text(r, 40);
            return t ? [t] : [];
          }).slice(0, 5)
        : [],
      first_month: month(raw.first_month),
      last_month: month(raw.last_month),
      cases: count(raw.cases),
      damage: { kept: count(d.kept), removed: count(d.removed), added: count(d.added) },
      rates: { parts_kept: rate(r.parts_kept), parts_removed: rate(r.parts_removed), parts_added: rate(r.parts_added) },
      suggestions: { shown: count(s.shown), added: count(s.added), dismissed: count(s.dismissed), hit_rate: rate(s.hit_rate) },
    },
  ];
}

/** The API's answer, every field checked: a missing or odd value is 0, null
 * or an empty list, never an error. */
export function normalizeMeasure(body: unknown): Measure {
  const raw = isObj(body) ? body : {};
  const comps = isObj(raw.components) ? raw.components : {};
  const vers = isObj(raw.versions) ? raw.versions : {};
  return {
    learned_links: readLinks(raw.learned_links),
    components: {
      cases: count(comps.cases),
      total: count(comps.total),
      rows: Array.isArray(comps.rows) ? comps.rows.flatMap(readComponent) : [],
    },
    versions: {
      cases: count(vers.cases),
      groups_total: count(vers.groups_total),
      groups: Array.isArray(vers.groups) ? vers.groups.flatMap(readGroup) : [],
    },
  };
}

export function plural(n: number, word: string): string {
  return `${n.toLocaleString("en-SG")} ${word}${n === 1 ? "" : "s"}`;
}

/** 0.2 -> "20%"; 0.4365 -> "43.6%"; null -> "—". Never rounded up: one
 * decimal, cut down, so a rate under the 20% bar never reads "20%"
 * (0.1999 -> "19.9%"). */
export function percent(value: number | null): string {
  if (value === null) return "—";
  // The small nudge undoes binary fractions (0.29 * 1000 = 289.99999...).
  const tenths = Math.floor(Math.min(Math.max(value, 0), 1) * 1000 + 1e-6);
  return tenths % 10 === 0 ? `${tenths / 10}%` : `${(tenths / 10).toFixed(1)}%`;
}

/** The auto-pause rule in words: "at least 10 showings and a hit rate under 20%". */
export function ruleText(rule: AutoPause["rule"]): string {
  return `at least ${rule.min_showings} showings and a hit rate under ${percent(rule.max_rate)}`;
}

/** What the learned-links card says above its table: a title and a line.
 * Always honest that learned links are in shadow and that a "showing" is a
 * counted case, not a real suggestion. */
export function linksStateText(ll: MeasuredLinks): { title: string; body: string } {
  const shadow =
    "In shadow: nobody sees learned links yet. A showing here is a signed-off case with the first part on the list (so the link would have been shown); a hit, a case with both. These are the learning counts, not people's answers to a real suggestion.";
  switch (ll.state) {
    case "off":
      return {
        title: "Learned links aren't counted on this server",
        body: "LEARNED_LINKS_REBUILD is off, so there is nothing to measure yet. Switches made before still show below.",
      };
    case "not_built":
      return {
        title: "Not built yet",
        body: `The counts are built when the server starts, then daily, and sooner after a signed-off case is deleted or reopened. ${shadow}`,
      };
    case "no_showings":
      return {
        title: "No shadow data yet",
        body: `No learned link has been seen on a signed-off case yet. ${shadow}`,
      };
    default:
      return {
        title: `${plural(ll.measured, "learned link")} measured${ll.weak ? `, ${ll.weak} weak` : ""}`,
        body: `${ll.counted_cases !== null ? `From ${plural(ll.counted_cases, "confirmed signed-off case")}. ` : ""}${shadow} The counts keep only links near the learning bar, so weak links are rare here until learned suggestions are shown (5A).`,
      };
  }
}

/** The auto-pause line: its switch, its rule, its last run and what it would do now. */
export function autoPauseText(ap: AutoPause): string {
  const rule = ruleText(ap.rule);
  const now = ap.would_pause ? ` It would pause ${plural(ap.would_pause, "link")} now.` : " It would pause nothing now.";
  const kept = ap.passing_elsewhere
    ? ` ${plural(ap.passing_elsewhere, "weak link")} left on: the same parts pass at another level or hit band the cars use.`
    : "";
  const when = "once per learned-links build";
  const spares =
    "It leaves a link on when the same parts pass at another level or hit band the cars use (a passing link in Knowledge > Learned links).";
  if (ap.switch !== "on") {
    return `The auto-pause is off (LEARNED_LINKS_AUTO_PAUSE). When on, it switches off learned links with ${rule}, ${when}. ${spares}${now}${kept}`;
  }
  const last = ap.last_run
    ? ` Last run ${ap.last_run.on ?? "—"} (Malaysia time): ${plural(ap.last_run.paused, "link")} paused, ${ap.last_run.admin_set} left to an admin's switch.`
    : " It hasn't run yet.";
  return `The auto-pause is on: it switches off learned links with ${rule}, ${when}. ${spares} It never touches a link an admin switched.${last}${now}${kept}`;
}

/** A switch change's reason in words. */
export function reasonLabel(code: string, reasons: Record<string, string>): string {
  if (code === "auto_pause") return "Auto-pause: a weak link";
  return reasons[code] ?? REASONS_DEFAULT[code] ?? code;
}

/** Who made a change, never a name. */
export function byLabel(value: SwitchedBy): string {
  return value === "auto_pause" ? "auto-pause" : "an admin";
}

/** The reasons an admin may pick for a change to this state (off: why it is
 * bad; on: why it is fine again) -- the API's own list for each change when
 * it sends one; it refuses any other. */
export function reasonChoices(
  state: SwitchState,
  reasons: Record<string, string>,
  reasonsFor: Record<SwitchState, string[]> = REASONS_FOR_DEFAULT,
): Array<[string, string]> {
  const want = reasonsFor[state] ?? REASONS_FOR_DEFAULT[state];
  return want.filter((code) => code in reasons).map((code) => [code, reasons[code]]);
}

/** A switch the page may offer: a switchable pair, the other state. */
export function switchOffer(link: Pick<MeasuredLink, "switchable" | "switch">): SwitchState | null {
  if (!link.switchable) return null;
  return link.switch === "off" ? "on" : "off";
}

const VERSION_NAMES: Record<(typeof VERSION_FIELDS)[number], string> = {
  profile: "profile",
  links: "link table",
  car_map: "car map",
  prompt: "prompt",
  read_hash: "read sent",
  learned_links: "learned links",
  kits: "kits",
};

/** A version group in a few words: "profile 4d84295c6eb2 · link table L1:06bbebfa · prompt v1 · read sent 1a2b3c4d". */
export function versionLabel(group: Pick<VersionGroup, "stamped" | "version">): string {
  if (!group.stamped || !group.version) return "No stamp (signed off before stamps were kept)";
  const v = group.version;
  const said = VERSION_FIELDS.filter((k) => v[k]).map((k) => `${VERSION_NAMES[k]} ${v[k]}`);
  if (v.l1_off) said.push(`L1 rules off ${v.l1_off}`);
  return said.length ? said.join(" · ") : "Everything off or unknown";
}

/** The releases a group's cases were read on: "release v2026.12.05",
 * "releases v2026.12.06, v2026.12.05", or "". */
export function releasesLabel(releases: string[]): string {
  if (!releases.length) return "";
  return `${releases.length === 1 ? "release" : "releases"} ${releases.join(", ")}`;
}

/** The library versions of a group: "library 3-7", "library 5", or "". */
export function libraryLabel(library: VersionGroup["library"]): string {
  if (!library) return "";
  return library.from === library.to ? `library ${library.from}` : `library ${library.from}–${library.to}`;
}

const LEVELS: Record<string, string> = {
  make_model_body: "Make + model + body",
  make_body: "Make + body",
  body_end: "Body + impact end",
  all: "All cars",
};

export function levelLabel(level: string): string {
  return LEVELS[level] ?? level;
}
