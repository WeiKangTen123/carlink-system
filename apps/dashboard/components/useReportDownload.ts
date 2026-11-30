"use client";

import { useCallback, useState } from "react";
import { ApiError, apiError, apiFetch } from "@/lib/api";
import { fallbackName, fileNameFrom, type DownloadKind } from "@/lib/download";

export type { DownloadKind } from "@/lib/download";

/** "Preparing PDF…" on the button while it is made. */
export const PREPARING: Record<DownloadKind, string> = {
  pdf: "Preparing PDF…",
  pdfNoPhotos: "Preparing PDF…",
  xlsx: "Preparing Excel…",
};

const FALLBACK: Record<DownloadKind, string> = {
  pdf: "Couldn't make the PDF",
  pdfNoPhotos: "Couldn't make the PDF",
  xlsx: "Couldn't make the Excel file",
};

/** The report's PDF and Excel downloads, fetched the way the PDF preview
 * fetches (components/PdfPreviewModal.tsx) instead of plain links: the
 * button says "Preparing PDF…" while the server makes it (the PDF without
 * photos is rendered on the spot, two at a time), and a refusal is a
 * readable line with Try again -- never a page of raw JSON in place of the
 * app. The file then saves under the API's own name. */
export function useReportDownload(baseName: string) {
  const [busy, setBusy] = useState<DownloadKind | null>(null);
  const [error, setError] = useState<{ kind: DownloadKind; url: string; message: string } | null>(null);

  const download = useCallback(
    async (kind: DownloadKind, url: string): Promise<boolean> => {
      if (busy) return false;
      setBusy(kind);
      setError(null);
      try {
        const res = await apiFetch(url, { cache: "no-store" });
        if (!res.ok) throw await apiError(res, FALLBACK[kind]);
        const blob = await res.blob();
        const objectUrl = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = objectUrl;
        a.download = fileNameFrom(res.headers.get("Content-Disposition")) || fallbackName(baseName, kind);
        document.body.appendChild(a);
        a.click();
        a.remove();
        // Long enough for the browser to start the save.
        window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
        return true;
      } catch (err) {
        setError({
          kind,
          url,
          message: err instanceof ApiError ? err.message : "Couldn't reach the server. Check the connection and try again.",
        });
        return false;
      } finally {
        setBusy(null);
      }
    },
    [busy, baseName]
  );

  const retry = useCallback(() => (error ? download(error.kind, error.url) : Promise.resolve(false)), [error, download]);
  const clearError = useCallback(() => setError(null), []);

  return { busy, error, download, retry, clearError };
}
