#!/usr/bin/env node
/**
 * New Intake and the hourly photo budget (system check S-M2): the API now
 * answers an upload past an unvetted account's 60 photos an hour with 429
 * rate_limited and its own words (apps/bot-service/app/api/intake.py
 * upload_intake_photo; scripts/test_intake_photo_budget.py there). The
 * wizard's side (lib/intake.ts):
 *
 *   - a 429 rate_limited is not sent again by itself (it won't clear in
 *     seconds), but stays retryable by hand ("Retry" later), and its tile
 *     says "Hourly limit", not "Server busy";
 *   - a 429 without that code (nginx's own) and the other busy answers are
 *     still sent again as before;
 *   - the API's words are what the tile's tooltip shows (lib/api.ts
 *     DETAIL_FIRST_CODES has rate_limited).
 *
 *   node apps/dashboard/scripts/check-intake-photo-budget.mjs
 *
 * lib/intake.ts is imported with lib/api.ts replaced by a stub (the real one
 * reaches next/navigation, which Node can't load); made-up values only.
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

const API_STUB = `data:text/javascript,${encodeURIComponent(`
export const AI_OFF_CODES = ["ai_key_missing", "ai_quota_used", "ai_key_unreadable", "ai_account_off", "ai_key_invalid"];
export const API_BASE_URL = "/api";
export async function apiFetch() { throw new Error("no network in this check"); }
export function refusalMessage(_code, detail) { return typeof detail === "string" ? detail : null; }
// PR #147's lib/intake.ts imports it too (review M1 of PR #148).
export async function noteSignedOut() {}
`)}`;

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === "./api" && context.parentURL?.endsWith("/lib/intake.ts")) {
      return { url: API_STUB, shortCircuit: true };
    }
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const I = await import("../lib/intake.ts");

const source = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const code = (rel) => source(rel).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$/gm, "");

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${err.message}`);
  }
}

// The API's words for it (app/api/limits.PHOTO_LIMIT), as the wizard gets them.
const WORDS = "You've added a lot of photos in the last hour. Wait a while and try again.";
const hourly = new I.IntakeRequestError(WORDS, 429, { code: "rate_limited" });

check("429 rate_limited: not sent again by itself", () => {
  assert.equal(I.isTransientFailure(hourly), false);
});
check("...but not refused for good: Retry stays on its tile", () => {
  assert.equal(I.isPermanentFailure(hourly), false);
});
check("...and its tile says \"Hourly limit\", the API's words in the tooltip", () => {
  assert.equal(I.uploadFailureReason(hourly), "Hourly limit");
  assert.equal(hourly.message, WORDS);
});

check("a 429 without that code (nginx's own) is still sent again, \"Server busy\"", () => {
  const nginx = new I.IntakeRequestError("Too many requests at once -- the server asked to slow down (429)", 429);
  assert.equal(I.isTransientFailure(nginx), true);
  assert.equal(I.uploadFailureReason(nginx), "Server busy");
});
check("no answer, 503 and 504 are still sent again; 409 and 413 still never", () => {
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", null)), true);
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", 503)), true);
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", 504)), true);
  assert.equal(I.isTransientFailure(new I.IntakeRequestError("x", 409)), false);
  assert.equal(I.isPermanentFailure(new I.IntakeRequestError("x", 413)), true);
  assert.equal(I.isPermanentFailure(new I.IntakeRequestError("x", 507, { code: "disk_full" })), true);
});

check("the API's own words win for rate_limited (lib/api.ts DETAIL_FIRST_CODES)", () => {
  const api = code("../lib/api.ts");
  const set = api.match(/const DETAIL_FIRST_CODES = new Set\(\[([\s\S]*?)\]\);/);
  assert.ok(set, "DETAIL_FIRST_CODES not found");
  assert.match(set[1], /"rate_limited"/);
});
check("the wizard retries only what isTransientFailure allows, and marks Retry by isPermanentFailure", () => {
  const wizard = code("../components/intake/IntakeWizard.tsx");
  assert.match(wizard, /if \(isTransientFailure\(e\) && next\.attempts < UPLOAD_RETRY_DELAYS_MS\.length\)/);
  assert.match(wizard, /status: "failed", error, reason, permanent: isPermanentFailure\(e\)/);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall intake photo budget checks passed");
