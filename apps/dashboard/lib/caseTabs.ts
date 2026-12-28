/** The case page's five tabs, by the names ?tab= uses (components/StudioApp.tsx
 * draws them, with their labels).
 *
 * Plain data and functions, apart from StudioApp ("use client"), so the case
 * page's server code can tell which tab the page opens on and give the same
 * answer as StudioApp (app/reports/[id]/page.tsx preloads the 3D model only
 * when it opens on Damage detection, QA-G12-5). Node loads it too:
 * scripts/check-speed-fixes.mjs. */
export const CASE_TABS = ["detection", "cover", "annexA", "annexB", "annexC"] as const;
export type CaseTab = (typeof CASE_TABS)[number];

/** `value` as one of the five tabs, or null for anything else (a ?tab= from
 * a link is checked here before it opens anything). */
export function asCaseTab(value: string | null | undefined): CaseTab | null {
  return CASE_TABS.find((t) => t === value) ?? null;
}

/** The tab the case page opens on for its ?tab= value: that tab when it names
 * one, else Damage detection (no ?tab=, an unknown name, or ?tab= twice). */
export function openingTab(tab: string | string[] | null | undefined): CaseTab {
  return asCaseTab(typeof tab === "string" ? tab : null) ?? "detection";
}
