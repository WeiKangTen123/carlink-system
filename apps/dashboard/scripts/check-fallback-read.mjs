#!/usr/bin/env node
/**
 * Checks tab 1's line about the last AI read (lib/lastRead.ts) on synthetic
 * data, for C3 (plans/2026-11-26-system-check): a normal reading's line is
 * word for word as before; a reading whose overall read failed because Google
 * was busy (ai_last_read.fallback, its list from the area reads alone) says so
 * plainly -- no "AI read 0 of N photos", and that the vehicle facts and the
 * description were not read, as the review step's banner says.
 *
 *   node apps/dashboard/scripts/check-fallback-read.mjs
 *
 * Prints one line per check and exits 1 if any fails. Needs Node with
 * built-in type stripping (22.18+ / 24) to import the .ts files.
 */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.startsWith(".") && !/\.[cm]?[jt]s$/.test(specifier) && context.parentURL) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
});

const { lastReadText } = await import("../lib/lastRead.ts");

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`ok   ${name}`);
  } catch (err) {
    failed += 1;
    console.log(`FAIL ${name}\n     ${String(err.message).split("\n").join("\n     ")}`);
  }
}

const when = "27 Feb 10:16";
const read = { at: "2027-02-27T02:16:00Z", photos_read: 14, photos_total: 41, seconds: 47.6, model: "gemini-x" };

check("a normal reading: the line as before (photos read of the total, when, seconds)", () => {
  assert.equal(lastReadText(read, when), "AI read 14 of 41 photos on 27 Feb 10:16 (48 s).");
  assert.equal(lastReadText({ ...read, photos_total: 1, photos_read: 1, seconds: null }, when), "AI read 1 of 1 photo on 27 Feb 10:16.");
  assert.equal(lastReadText({ ...read, fallback: false }, when), "AI read 14 of 41 photos on 27 Feb 10:16 (48 s).");
});

check("a fallback reading: said plainly, never \"AI read 0 of N photos\"", () => {
  const text = lastReadText({ ...read, photos_read: 0, model: null, fallback: true }, when);
  assert.equal(
    text,
    "AI read on 27 Feb 10:16 (48 s) from the area reads only: Google was busy for the overall read, " +
      "so the vehicle facts and the description were not read this time.",
  );
  assert.ok(!/\b0 of\b/.test(text), text);
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall checks passed");
