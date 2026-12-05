/** Settings > AI accuracy > Measure > "L1 linked-part rules" (admins only;
 * plans/2026-11-23-report-and-parts/L1-switch-plan.md): GET /admin/l1-rules
 * and POST /admin/l1-rule-switches (bot-service app/api/l1_rules.py) --
 *   - every rule of the L1 link table ("L1:rear-bumper>beam": when the Rear
 *     Bumper is listed, suggest the Rear Bumper Beam) with its counts from
 *     the signed-off cases: suggested, added, not damaged, left, the added
 *     rate, and in shadow, worked out and on the signed-off list;
 *   - its off switch (L1_RULE_SWITCHES on the server): a rule switched off
 *     is no longer suggested on new readings nor sent in the linked check;
 *   - the rules off now and the latest changes, by "an admin" and the
 *     Malaysia day, never a name.
 * Rules, part names, counts and days only: no case, no name, no typed text.
 *
 * Pure (no React, no fetching, type-only imports), so scripts/
 * check-l1-switches.mjs can check it with Node alone. The answer is read so
 * that a field an older server leaves out never breaks the page. */
import type { SwitchState } from "./measure";

export type L1Rule = {
  /** "<table version>:<link id>", e.g. "L1:rear-bumper>beam". */
  rule: string;
  parent: string;
  child: string;
  /** attached / behind / opens_with / crush, or null. */
  type: string | null;
  area: string | null;
  suggested: number;
  added: number;
  dismissed: number;
  left: number;
  added_rate: number | null;
  shadow_worked_out: number;
  shadow_on_list: number;
  shadow_rate: number | null;
  switch: SwitchState;
  /** When off: YYYY-MM-DD in Malaysia time and the reason code. */
  on: string | null;
  reason: string | null;
};

export type L1Change = {
  rule: string;
  /** Part names when the rule is in today's table, else null. */
  parent: string | null;
  child: string | null;
  in_table: boolean;
  state: SwitchState;
  /** YYYY-MM-DD in Malaysia time, or null. */
  on: string | null;
  reason: string;
};

export type L1Rules = {
  /** L1_RULE_SWITCHES on the server: off = switches can't be made and none applies. */
  switch: SwitchState;
  /** INTAKE_LINKS on the server: off / shadow / on. */
  links: string;
  /** The table's version, e.g. "L1". */
  table: string | null;
  rules_total: number;
  /** The signed-off cases counted. */
  cases: number;
  /** What a new AI run's stamp says (switch on): "none" or "<n>:<8 hex>". */
  stamp: string | null;
  rules: L1Rule[];
  off: L1Change[];
  history: L1Change[];
  reasons: Record<string, string>;
  reasons_for: Record<SwitchState, string[]>;
};

/** The reason codes (bot-service l1_switches.REASONS, the same as the learned links'). */
export const L1_REASONS_DEFAULT: Record<string, string> = {
  wrong_pair: "The parts don't go together",
  rarely_right: "Rarely right",
  checking: "Checking it",
  checked_fine: "Checked: it is fine",
  other: "Another reason",
};

/** The reasons that fit each change (l1_switches.REASONS_FOR). */
export const L1_REASONS_FOR_DEFAULT: Record<SwitchState, string[]> = {
  off: ["wrong_pair", "rarely_right", "checking", "other"],
  on: ["checked_fine", "other"],
};

/** A rule as the API takes it (l1_switches.RULE_RE): "<version>:<link id>". */
export const RULE_PATTERN = /^[0-9A-Za-z._-]{1,20}:[0-9A-Za-z>._-]{1,80}$/;

/** How many rules the card shows before "Show all". */
export const RULES_SHOWN = 15;

const CODE = /^[a-z_]{1,40}$/;

function isObj(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

function rate(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? Math.min(value, 1) : null;
}

function text(value: unknown, max = 120): string | null {
  return typeof value === "string" && value.trim() ? value.trim().slice(0, max) : null;
}

function day(value: unknown): string | null {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : null;
}

function ruleId(value: unknown): string | null {
  return typeof value === "string" && RULE_PATTERN.test(value) ? value : null;
}

function readRule(raw: unknown): L1Rule[] {
  if (!isObj(raw)) return [];
  const rule = ruleId(raw.rule);
  const parent = text(raw.parent);
  const child = text(raw.child);
  if (!rule || !parent || !child) return [];
  const suggested = count(raw.suggested);
  const worked = count(raw.shadow_worked_out);
  const off = raw.switch === "off";
  return [
    {
      rule,
      parent,
      child,
      type: text(raw.type, 40),
      area: text(raw.area, 40),
      suggested,
      added: Math.min(count(raw.added), suggested),
      dismissed: count(raw.dismissed),
      left: count(raw.left),
      added_rate: rate(raw.added_rate),
      shadow_worked_out: worked,
      shadow_on_list: Math.min(count(raw.shadow_on_list), worked),
      shadow_rate: rate(raw.shadow_rate),
      switch: off ? "off" : "on",
      on: off ? day(raw.on) : null,
      reason: off ? (typeof raw.reason === "string" && CODE.test(raw.reason) ? raw.reason : "other") : null,
    },
  ];
}

function readChange(raw: unknown): L1Change[] {
  if (!isObj(raw)) return [];
  const rule = ruleId(raw.rule);
  if (!rule) return [];
  const inTable = raw.in_table === true;
  return [
    {
      rule,
      parent: inTable ? text(raw.parent) : null,
      child: inTable ? text(raw.child) : null,
      in_table: inTable,
      state: raw.state === "off" ? "off" : "on",
      on: day(raw.on),
      reason: typeof raw.reason === "string" && CODE.test(raw.reason) ? raw.reason : "other",
    },
  ];
}

/** The API's answer, every field checked: a missing or odd value is 0, null
 * or an empty list, never an error. Only a real "on" is on. */
export function normalizeL1Rules(body: unknown): L1Rules {
  const raw = isObj(body) ? body : {};
  const reasons: Record<string, string> = {};
  if (isObj(raw.reasons)) {
    for (const [code, label] of Object.entries(raw.reasons)) {
      const said = text(label);
      if (CODE.test(code) && said) reasons[code] = said;
    }
  }
  const reasonsFor: Record<SwitchState, string[]> = { off: [...L1_REASONS_FOR_DEFAULT.off], on: [...L1_REASONS_FOR_DEFAULT.on] };
  if (isObj(raw.reasons_for)) {
    for (const st of ["off", "on"] as const) {
      const codes = raw.reasons_for[st];
      if (Array.isArray(codes)) {
        const kept = codes.filter((c): c is string => typeof c === "string" && CODE.test(c));
        if (kept.length) reasonsFor[st] = kept;
      }
    }
  }
  const switchOn = raw.switch === "on" ? "on" : "off";
  const stamp = typeof raw.stamp === "string" && /^(none|\d{1,4}:[0-9a-f]{8})$/.test(raw.stamp) ? raw.stamp : null;
  return {
    switch: switchOn,
    links: raw.links === "on" || raw.links === "shadow" ? raw.links : "off",
    table: text(raw.table, 20),
    rules_total: count(raw.rules_total),
    cases: count(raw.cases),
    stamp: switchOn === "on" ? stamp : null,
    rules: Array.isArray(raw.rules) ? raw.rules.flatMap(readRule) : [],
    off: Array.isArray(raw.off) ? raw.off.flatMap(readChange).filter((c) => c.state === "off") : [],
    history: Array.isArray(raw.history) ? raw.history.flatMap(readChange) : [],
    reasons: Object.keys(reasons).length ? reasons : { ...L1_REASONS_DEFAULT },
    reasons_for: reasonsFor,
  };
}

/** A switch change the server action may send: a rule, off / on, a reason
 * code of that change. Free text never goes. */
export function switchRequestOk(rule: unknown, state: unknown, reason: unknown): boolean {
  return (
    typeof rule === "string" &&
    rule.length <= 101 &&
    RULE_PATTERN.test(rule) &&
    (state === "off" || state === "on") &&
    typeof reason === "string" &&
    CODE.test(reason)
  );
}

/** What the card says above its table: a title and a line. Honest about
 * what a switch does and whether this server applies it. */
export function l1StateText(v: Pick<L1Rules, "switch" | "links" | "off" | "stamp">): { title: string; body: string } {
  const what =
    "A rule switched off is no longer suggested on new readings and is not sent in the AI's linked check. Cases already saved keep what they have. Switching it back on restores it.";
  if (v.switch !== "on") {
    const kept = v.off.length ? ` ${v.off.length === 1 ? "1 rule is" : `${v.off.length} rules are`} recorded as off, but nothing applies them while the switch is off.` : "";
    return {
      title: "Rule switches are off on this server",
      body: `L1_RULE_SWITCHES is off: every rule is suggested as before and no switch can be made here.${kept} ${what}`,
    };
  }
  const links = v.links === "off" ? " Linked parts (INTAKE_LINKS) are off on this server, so no rule is suggested at the moment." : "";
  const now = v.off.length ? `${v.off.length === 1 ? "1 rule" : `${v.off.length} rules`} switched off now.` : "Every rule is on.";
  return { title: now, body: `${what}${links}` };
}

/** What the card says when a switch changed nothing (the API's changed:
 * false: the rule already was that way, e.g. switched by another admin). */
export function unchangedText(state: SwitchState): string {
  return `Nothing changed: that rule was already ${state === "off" ? "off" : "on"}.`;
}

/** "Rear Bumper → Rear Bumper Beam", or the rule itself when it isn't in today's table. */
export function changeName(c: Pick<L1Change, "rule" | "parent" | "child" | "in_table">): string {
  return c.in_table && c.parent && c.child ? `${c.parent} → ${c.child}` : c.rule;
}

// The link table's types (bot-service config.LINK_TYPES), as the linked
// check words them (link_check.TYPE_WORDS).
const TYPES: Record<string, string> = {
  attached: "mounted on it",
  behind: "behind it",
  opens_with: "opens with it",
  crush: "in its crush path",
};

/** A link type in words ("behind it"), or the code itself. */
export function typeLabel(type: string | null): string {
  if (!type) return "";
  return TYPES[type] ?? type.replace(/_/g, " ");
}

/** The rules the card shows: all of them, or the first RULES_SHOWN plus any
 * switched off further down (an off rule is always on screen). */
export function rulesToShow(rules: L1Rule[], all: boolean, shown = RULES_SHOWN): L1Rule[] {
  if (all || rules.length <= shown) return rules;
  return rules.filter((r, i) => i < shown || r.switch === "off");
}
