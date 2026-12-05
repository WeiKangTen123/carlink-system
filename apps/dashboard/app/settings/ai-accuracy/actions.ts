"use server";

import { unstable_rethrow } from "next/navigation";
import { API_BASE_URL, apiError, apiFetch, getAiAccuracy, NO_PROFILE, type AiAccuracy } from "@/lib/api";
import { normalizeObservationSummary, rangeQuery, type ObservationSummary } from "@/lib/observations";
import { normalizeMeasure, type Measure } from "@/lib/measure";
import { normalizeL1Rules, switchRequestOk, type L1Rules } from "@/lib/l1Rules";

/** GET /admin/ai-accuracy for the tab's Try again and its profile picker
 * (admins only; contract 8 L, C1). A server action so the browser never
 * fetches the API directly (CORS), the error as a value so the tab can show
 * it -- as getAiUsageAction does. profile: a detection profile id (hex) or
 * NO_PROFILE, checked here and sent as a query value only; blank: every
 * case. */
export async function getAiAccuracyAction(profile?: string): Promise<AiAccuracy | { error: string }> {
  const picked = typeof profile === "string" ? profile.trim().toLowerCase() : "";
  if (picked && picked !== NO_PROFILE && !/^[0-9a-f]{6,40}$/.test(picked)) {
    return { error: "That isn't a detection profile." };
  }
  try {
    return await getAiAccuracy(undefined, picked || undefined);
  } catch (err) {
    // A redirect to sign-in (lib/api.ts) must reach Next, not become an error message.
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Failed to load AI accuracy" };
  }
}

/** GET /admin/observations/summary for "What people changed" (step 2B;
 * admins only -- the API refuses anyone else): counts of the parts people
 * added, removed and dismissed on signed-off cases, from and to a
 * Singapore date (YYYY-MM-DD, either may be blank). The dates are checked
 * here and sent as query values only. */
export async function getObservationSummaryAction(from?: string, to?: string): Promise<ObservationSummary | { error: string }> {
  const range = rangeQuery(typeof from === "string" ? from : "", typeof to === "string" ? to : "");
  if ("error" in range) return range;
  try {
    const res = await apiFetch(`${API_BASE_URL}/admin/observations/summary${range.query}`, { cache: "no-store" }, { timeoutMs: 15000 });
    if (res.status === 404) return { error: "This server doesn't count what people changed yet." };
    if (!res.ok) throw await apiError(res, "Failed to load what people changed");
    return normalizeObservationSummary(await res.json());
  } catch (err) {
    // A redirect to sign-in (lib/api.ts) must reach Next, not become an error message.
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Failed to load what people changed" };
  }
}

/** GET /admin/ai-accuracy/measure for "Measure" (step 4C; admins only --
 * the API refuses anyone else): the learned links' hit rates and switches,
 * per-component hit rates and the versions side by side. Counts and keys
 * only. */
export async function getMeasureAction(): Promise<Measure | { error: string }> {
  try {
    const res = await apiFetch(`${API_BASE_URL}/admin/ai-accuracy/measure`, { cache: "no-store" }, { timeoutMs: 20000 });
    if (res.status === 404) return { error: "This server doesn't measure learned links yet." };
    if (!res.ok) throw await apiError(res, "Failed to load the measures");
    return normalizeMeasure(await res.json());
  } catch (err) {
    // A redirect to sign-in (lib/api.ts) must reach Next, not become an error message.
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Failed to load the measures" };
  }
}

/** POST /admin/link-switches (step 4C; admins only): one learned link
 * switched off or back on, with a reason code. The keys and the code are
 * checked here and sent as JSON only; the API checks them again (only a
 * pair of the current counts can go off). Returns the learned links as they
 * now are. */
export async function setLinkSwitchAction(
  trigger: string,
  companion: string,
  state: "off" | "on",
  reason: string
): Promise<{ changed: boolean; learned_links: Measure["learned_links"] } | { error: string }> {
  const ok = (key: unknown) => typeof key === "string" && key.length > 0 && key.length <= 120 && !key.includes(">");
  if (!ok(trigger) || !ok(companion) || (state !== "off" && state !== "on") || typeof reason !== "string" || !/^[a-z_]{1,40}$/.test(reason)) {
    return { error: "That switch can't be sent." };
  }
  try {
    const res = await apiFetch(`${API_BASE_URL}/admin/link-switches`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ trigger, companion, state, reason }),
    });
    if (!res.ok) throw await apiError(res, "Failed to switch the link");
    const body: unknown = await res.json().catch(() => null);
    const raw = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
    return { changed: raw.changed === true, learned_links: normalizeMeasure({ learned_links: raw.learned_links }).learned_links };
  } catch (err) {
    // A redirect to sign-in (lib/api.ts) must reach Next, not become an error message.
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Failed to switch the link" };
  }
}

/** GET /admin/l1-rules for Measure's "L1 linked-part rules" (admins only --
 * the API refuses anyone else): every rule of the L1 link table with its
 * counts from the signed-off cases, its off switch, the rules off now and
 * the latest changes. Rules, part names, counts and days only. */
export async function getL1RulesAction(): Promise<L1Rules | { error: string }> {
  try {
    const res = await apiFetch(`${API_BASE_URL}/admin/l1-rules`, { cache: "no-store" }, { timeoutMs: 20000 });
    if (res.status === 404) return { error: "This server can't switch L1 rules yet." };
    if (!res.ok) throw await apiError(res, "Failed to load the L1 rules");
    return normalizeL1Rules(await res.json());
  } catch (err) {
    // A redirect to sign-in (lib/api.ts) must reach Next, not become an error message.
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Failed to load the L1 rules" };
  }
}

/** POST /admin/l1-rule-switches (admins only): one L1 link rule switched
 * off or back on, with a reason code. The rule, the state and the code are
 * checked here (switchRequestOk: never free text) and sent as JSON only; the
 * API checks them again (409 while L1_RULE_SWITCHES is off; only a rule of
 * today's table can go off; the reasons that fit the change). Returns the
 * rules as they now are. */
export async function setL1RuleSwitchAction(
  rule: string,
  state: "off" | "on",
  reason: string
): Promise<{ changed: boolean; l1_rules: L1Rules } | { error: string }> {
  if (!switchRequestOk(rule, state, reason)) {
    return { error: "That switch can't be sent." };
  }
  try {
    const res = await apiFetch(`${API_BASE_URL}/admin/l1-rule-switches`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rule, state, reason }),
    });
    if (!res.ok) throw await apiError(res, "Failed to switch the rule");
    const body: unknown = await res.json().catch(() => null);
    const raw = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
    return { changed: raw.changed === true, l1_rules: normalizeL1Rules(raw.l1_rules) };
  } catch (err) {
    // A redirect to sign-in (lib/api.ts) must reach Next, not become an error message.
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Failed to switch the rule" };
  }
}
