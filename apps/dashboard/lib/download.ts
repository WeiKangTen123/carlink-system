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
