#!/usr/bin/env node
/**
 * A case filed from Telegram said "Telegram Bot (@carlink_bot)" (case
 * drawer's Channel, the studio's "Filed ... via"): a hard-coded handle that is
 * neither production's bot nor staging's test bot (small fixes batch 6, fix
 * 4). It now says "Telegram". This checks, without a browser:
 *
 * lib/api.ts channelLabel, run here (its TypeScript types stripped):
 *   - "telegram" -> "Telegram", the other channels as before;
 * app/, components/, lib/
 *   - no "@carlink_..." bot handle in the code (comments aside): the real
 *     handle is only ever the one the API reports (bot_username).
 *
 *   node apps/dashboard/scripts/check-channel-label.mjs
 *
 * Prints one line per check and exits 1 if any fails.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const api = readFileSync(join(root, "lib", "api.ts"), "utf8").replace(/\r\n/g, "\n");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed += 1;
};

// ---- channelLabel, run
const fn = (api.match(/export function channelLabel\(channel\?: string \| null\): string \{\n[\s\S]*?\n\}\n/) || [""])[0];
check(fn.length > 0, "lib/api.ts has channelLabel(channel?: string | null): string");
const publicChannel = (api.match(/export const PUBLIC_CHANNEL = "([^"]+)";/) || [])[1];
check(publicChannel === "telegram_public", `PUBLIC_CHANNEL is "telegram_public" (${publicChannel})`);
let channelLabel = () => undefined;
try {
  const js = fn.replace(/^export /, "").replace("(channel?: string | null): string", "(channel)");
  channelLabel = new Function("PUBLIC_CHANNEL", `${js}\nreturn channelLabel;`)(publicChannel);
} catch (err) {
  check(false, `channelLabel runs once its types are stripped (${err.message})`);
}
const want = [
  ["telegram", "Telegram"],
  ["telegram_public", "Telegram (public)"],
  ["whatsapp", "WhatsApp"],
  ["manual", "Surveyor Console"],
  ["email", "email"],
  [null, "Not recorded"],
  [undefined, "Not recorded"],
];
for (const [channel, label] of want) {
  const got = channelLabel(channel);
  check(got === label, `channelLabel(${JSON.stringify(channel)}) is ${JSON.stringify(label)} (${JSON.stringify(got)})`);
}

// ---- no hard-coded bot handle
const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) walk(path);
    else if (/\.(ts|tsx|js|mjs)$/.test(name)) files.push(path);
  }
};
for (const dir of ["app", "components", "lib"]) walk(join(root, dir));
const comment = (line) => /^\s*(\*|\/\/|\/\*)/.test(line);
const handles = [];
for (const path of files) {
  readFileSync(path, "utf8").split(/\r?\n/).forEach((line, i) => {
    if (/@carlink_\w*/.test(line) && !comment(line)) handles.push(`${path.slice(root.length)}:${i + 1}`);
  });
}
check(files.length > 50, `looked through the dashboard's code (${files.length} files)`);
check(handles.length === 0, `no hard-coded @carlink_... bot handle in the code (${handles.join(", ") || "none"})`);

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall channel label checks passed");
