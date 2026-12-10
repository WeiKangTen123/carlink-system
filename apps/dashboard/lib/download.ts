/** File names for the report downloads (components/useReportDownload.ts),
 * kept apart so scripts/check-friction.mjs can test them. */

/** Which download: the PDF, the PDF without the photo pages, the workbook. */
export type DownloadKind = "pdf" | "pdfNoPhotos" | "xlsx";

/** The file name the API gave (Content-Disposition), or null: RFC 5987's
 * filename*=UTF-8''... first, then a plain filename="...". */
export function fileNameFrom(disposition: string | null): string | null {
  if (!disposition) return null;
  const star = /filename\*\s*=\s*utf-8''([^;]+)/i.exec(disposition);
  if (star) {
    try {
      const name = decodeURIComponent(star[1].trim().replace(/^"|"$/g, ""));
      if (name) return name;
    } catch {
      // fall through to the plain name
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(disposition);
  return plain ? plain[1].trim() || null : null;
}

/** "<Our Ref> <plate>.pdf" from the base the page passes ("report" when it
 * has nothing), for when the header can't be read (local dev runs the API
 * on another origin). Characters a file name can't carry become "-". */
export function fallbackName(base: string, kind: DownloadKind): string {
  const clean = base.replace(/[\\/:*?"<>|\x00-\x1f]+/g, "-").replace(/^[\s.]+|[\s.]+$/g, "") || "report";
  return kind === "xlsx" ? `${clean}.xlsx` : kind === "pdfNoPhotos" ? `${clean} (no photos).pdf` : `${clean}.pdf`;
}

/** The PDF preview (components/PdfPreviewModal.tsx), as its Download PDF
 * button needs it: no stored PDF yet, so the preview is fetching one
 * ("loading"), has it ("ready", an object URL) or was refused ("failed"). */
export type PreviewPdf = { state: "loading" } | { state: "ready"; url: string } | { state: "failed"; message: string };

/** Where the preview's Download PDF points, or null while there is nothing
 * to save yet. A stored PDF: its download (the API serves the stored file,
 * which every save drops or makes again, so it is never from before an
 * edit). No stored PDF: the very file the preview fetched -- never a second
 * GET .../download while the preview's own is still being made (it was
 * refused as render_busy, or made the PDF a second time). */
export function previewDownloadHref(stored: boolean, preview: PreviewPdf, downloadUrl: string): string | null {
  if (stored) return downloadUrl;
  return preview.state === "ready" ? preview.url : null;
}
