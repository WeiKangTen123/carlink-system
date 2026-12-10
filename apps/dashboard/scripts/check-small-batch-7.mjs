#!/usr/bin/env node
/**
 * Small fixes batch 7, the dashboard's part:
 *
 *   fix 1  the Knowledge page said "Lines with a usual price: 0 of 8" after
 *          a sign-off. By the owner's rule (24 Nov 2026) a case signed off
 *          in Carlink is kept as history and never sets a usual price
 *          (app/parts/history.py price_usable), so its lines have none on
 *          purpose. The page now says so: "history only" for such a line,
 *          the card's note counts them, a signed-off case is tagged "signed
 *          off here" and isn't counted as an imported report
 *          (lib/pastReports.ts; GET /parts-history "learned" and
 *          "history_only": scripts/test_small_batch_7.py);
 *   fix 5  the PDF preview's Download PDF saves the file the preview
 *          fetched, and never asks GET .../download a second time while the
 *          preview's own request is still making the PDF
 *          (lib/download.ts previewDownloadHref).
 *
 *   node apps/dashboard/scripts/check-small-batch-7.mjs
 *
 * Unit checks on the helpers (made-up data only), then static checks on the
 * source. Prints one line per check and exits 1 if any fails. Needs Node
 * with built-in type stripping (22.18+ / 24) to import the .ts files.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

process.removeAllListeners("warning");
process.on("warning", (w) => {
  if (w.code !== "MODULE_TYPELESS_PACKAGE_JSON") console.error(w.stack ?? w.message);
});

const PR = await import("../lib/pastReports.ts");
const D = await import("../lib/download.ts");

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

// ---- fix 1: the Knowledge page's words --------------------------------------------------------

const line = (price, historyOnly) => ({ usual_unit_price: price, history_only: historyOnly });

check("a line only signed-off cases have: \"history only\", not \"no price\"", () => {
  assert.equal(PR.noPriceLabel(line(null, true)), "history only");
  assert.equal(PR.noPriceLabel(line(null, false)), "no price", "an imported line with no price: as before");
  assert.equal(PR.noPriceLabel({}), "no price", "an older API without the field: as before");
  assert.match(PR.HISTORY_ONLY_TITLE, /signed off in Carlink/);
  assert.match(PR.HISTORY_ONLY_TITLE, /never set a usual price/);
});

check("the card's note: \"0 of 8\" after a sign-off says why", () => {
  const eight = Array.from({ length: 8 }, () => line(null, true));
  assert.equal(PR.pricedLinesNote(eight), "Of 8 line wordings: all from cases signed off in Carlink, which never set a usual price");
  const mixed = [line(120, false), line(null, false), line(null, true), line(null, true)];
  assert.equal(PR.pricedLinesNote(mixed), "Of 4 line wordings; 2 only from cases signed off in Carlink, which never set a usual price");
  assert.equal(PR.pricedLinesNote([line(120, false), line(null, false)]), "Of 2 line wordings, per make and model", "none: as before");
  assert.equal(PR.pricedLinesNote([line(null, true)]), "Of 1 line wording: all from cases signed off in Carlink, which never set a usual price");
  assert.equal(PR.pricedLinesNote([]), "Of 0 line wordings, per make and model");
});

check("imported reports and signed-off cases are counted apart", () => {
  assert.deepEqual(PR.pastReportCounts([{ learned: false }, { learned: true }, {}]), { imported: 2, signedOff: 1 });
  assert.deepEqual(PR.pastReportCounts([{ learned: true }]), { imported: 0, signedOff: 1 });
  assert.deepEqual(PR.pastReportCounts([]), { imported: 0, signedOff: 0 });
});

check("the page uses them: the price cell, the card, the case tag, the CSV and the remove question", () => {
  const tab = code("../app/knowledge/PartsHistoryTab.tsx");
  assert.match(tab, /\{noPriceLabel\(l\)\}/);
  assert.match(tab, /title=\{l\.history_only \? HISTORY_ONLY_TITLE : /);
  assert.doesNotMatch(tab, />no price</, "no fixed \"no price\" left");
  assert.match(tab, /\{c\.learned && \(/);
  assert.match(tab, /signed off here/);
  assert.match(tab, /r\.history_only \? "yes" : ""/);
  assert.match(tab, /Signing the case off again adds them back\./);
  assert.match(tab, /Cases signed off in\s+Carlink are listed as history only: signing off never sets a usual price\./);
  const client = code("../app/knowledge/KnowledgeClient.tsx");
  assert.match(client, /: pricedLinesNote\(history\.lines\)/);
  assert.match(client, /\? reportCounts\.imported : "—"/);
  assert.doesNotMatch(client, /Of \$\{history\.lines\.length\} line wordings/);
  const api = source("../lib/api.ts");
  assert.match(api, /learned\?: boolean;/);
  assert.match(api, /history_only\?: boolean;/);
});

// ---- fix 5: the preview's Download PDF --------------------------------------------------------

const URL_DL = "http://localhost:8000/reports/r1/download";

check("Download PDF: the stored PDF's download, else the preview's own file, never a second request", () => {
  assert.equal(D.previewDownloadHref(true, { state: "loading" }, URL_DL), URL_DL, "a stored PDF: served from disk");
  assert.equal(D.previewDownloadHref(false, { state: "loading" }, URL_DL), null, "being made: wait for it");
  assert.equal(D.previewDownloadHref(false, { state: "ready", url: "blob:x" }, URL_DL), "blob:x", "made: the same file");
  assert.equal(D.previewDownloadHref(false, { state: "failed", message: "busy" }, URL_DL), null, "refused: Try again first");
});

check("the preview uses it: a disabled \"Preparing PDF…\" while the PDF is made", () => {
  const m = code("../components/PdfPreviewModal.tsx");
  assert.match(m, /const downloadUrl = previewDownloadHref\(Boolean\(pdfUrl\), fetched, pdfDownloadUrl\(reportId\)\);/);
  assert.doesNotMatch(m, /fetchedUrl \?\? pdfDownloadUrl\(reportId\)/, "the old fallback to a second request");
  assert.match(m, /\{downloadUrl \? \(\s*<a\s+href=\{downloadUrl\}/);
  assert.match(m, /<button\s+type="button"\s+disabled/);
  assert.match(m, /fetched\.state === "failed" \? "Download PDF" : "Preparing PDF…"/);
  // Only one request for the PDF in the preview: its own fetch.
  assert.equal((m.match(/pdfDownloadUrl\(reportId\)/g) || []).length, 2, "the fetch and the stored PDF's link");
});

if (failed) {
  console.log(`\n${failed} check(s) failed`);
  process.exit(1);
}
console.log("\nall small batch 7 dashboard checks passed");
