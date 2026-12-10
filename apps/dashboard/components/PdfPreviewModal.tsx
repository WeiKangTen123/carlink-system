"use client";

import { useState, useEffect, useRef } from "react";
import { useRouter, usePathname } from "next/navigation";
import { AlertTriangle, FileText, FileDown, Loader2, X } from "lucide-react";
import { pdfDownloadUrl, API_BASE_URL, ApiError, apiError, apiFetch } from "@/lib/api";
import { previewDownloadHref, type PreviewPdf } from "@/lib/download";

/** A PDF fetched from /download: on its way, ready (an object URL), or
 * refused. */
type FetchedPdf = PreviewPdf;

export function PdfPreviewModal({
  reportId,
  pdfUrl,
  reportCode,
  autoOpen = false,
  isOpen: controlledIsOpen,
  onClose: controlledOnClose,
  trigger,
}: {
  reportId: string;
  pdfUrl?: string | null;
  reportCode: string;
  autoOpen?: boolean;
  isOpen?: boolean;
  onClose?: () => void;
  trigger?: React.ReactNode;
}) {
  const [internalIsOpen, setInternalIsOpen] = useState(autoOpen);
  const [wasAutoOpened] = useState(autoOpen);
  const router = useRouter();
  const pathname = usePathname();

  const isControlled = controlledIsOpen !== undefined;
  const isOpen = isControlled ? controlledIsOpen : internalIsOpen;
  const handleClose = () => {
    // The preview just made the PDF (GET .../download stores it): fetch the
    // case again, so the next open shows the stored file instead of asking
    // /download -- each of which is an "exported" line in the case history
    // (review L5).
    if (!pdfUrl && fetched.state === "ready") router.refresh();
    if (isControlled) {
      controlledOnClose?.();
    } else {
      setInternalIsOpen(false);
    }
  };

  useEffect(() => {
    if (autoOpen) {
      router.replace(pathname);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Escape runs the close as it is now (second review L6: the listener kept
  // the first one, whose PDF was still "loading", so it never refreshed).
  const closeRef = useRef(handleClose);
  useEffect(() => {
    closeRef.current = handleClose;
  });
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeRef.current();
    };
    if (isOpen) window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen]);

  // No stored PDF yet (a save drops it, and opening the case no longer
  // makes one): /download makes one first ("Preparing PDF…"), and can
  // refuse (render_limit, render_busy). Fetched here rather than loaded
  // straight into the iframe, which would show the refusal as raw JSON. A
  // stored one comes with ?v=<when it was made>, so the browser never shows
  // the copy from before an edit (the API also sends it no-store).
  const fetchesPdf = isOpen && !pdfUrl;
  const [fetched, setFetched] = useState<FetchedPdf>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!fetchesPdf) return;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    (async () => {
      try {
        const res = await apiFetch(pdfDownloadUrl(reportId), { cache: "no-store", signal: controller.signal });
        if (!res.ok) throw await apiError(res, "Couldn't make the PDF");
        const blob = await res.blob();
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob.type === "application/pdf" ? blob : new Blob([blob], { type: "application/pdf" }));
        setFetched({ state: "ready", url: objectUrl });
      } catch (err) {
        if (controller.signal.aborted) return;
        setFetched({
          state: "failed",
          message: err instanceof ApiError ? err.message : "Couldn't reach the server. Check the connection and try again.",
        });
      }
    })();
    // Closed, another case, or Try again: drop the request and the PDF held
    // in memory, and start the next open from "loading" rather than from a
    // URL that no longer works.
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      setFetched({ state: "loading" });
    };
  }, [fetchesPdf, reportId, attempt]);

  const fetchedUrl = !pdfUrl && fetched.state === "ready" ? fetched.url : null;
  const viewUrl = pdfUrl ? (pdfUrl.startsWith("http") ? pdfUrl : `${API_BASE_URL}${pdfUrl}`) : fetchedUrl;
  // The PDF already fetched for the preview, so Download doesn't ask again
  // -- nor while the preview's own request is still making it: Download
  // waits for that file (null) rather than asking for a second one.
  const downloadUrl = previewDownloadHref(Boolean(pdfUrl), fetched, pdfDownloadUrl(reportId));
  // Named as the API names its downloads (main.py _report_filename): "<Our
  // Ref> <plate>.pdf", else "<plate>.pdf", else "report.pdf" -- the caller
  // passes that text as reportCode; never a generated CIR- or id code.
  // Characters a file name can't carry become "-", spaces are kept.
  const fileName = `${reportCode.replace(/[\\/:*?"<>|\x00-\x1f]+/g, "-").replace(/^[\s.]+|[\s.]+$/g, "") || "report"}.pdf`;

  return (
    <>
      {trigger !== null && (
        trigger !== undefined ? (
          <span onClick={() => isControlled ? undefined : setInternalIsOpen(true)}>
            {trigger}
          </span>
        ) : (
          <button
            type="button"
            onClick={() => setInternalIsOpen(true)}
            className="btn-secondary-modern"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              cursor: "pointer",
            }}
          >
            <FileText style={{ width: 14, height: 14, color: "var(--accent-primary)" }} />
            <span>Preview PDF</span>
          </button>
        )
      )}

      {isOpen && (
        <div
          onClick={handleClose}
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 1000,
            background: "rgba(11, 15, 25, 0.92)",
            backdropFilter: "blur(12px)",
            WebkitBackdropFilter: "blur(12px)",
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            padding: "20px 24px",
          }}
        >
          {/* Modal Header Controls */}
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              width: "100%",
              maxWidth: 1040,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginBottom: 14,
              color: "#ffffff",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              <FileText style={{ width: 20, height: 20, color: "var(--accent-primary)" }} />
              <span style={{ fontSize: 17, fontWeight: 700 }}>
                Report preview{reportCode ? ` — ${reportCode}` : ""}
              </span>
              <span
                style={{
                  fontSize: 11,
                  background: "rgba(255,255,255,0.15)",
                  padding: "3px 10px",
                  borderRadius: 12,
                  color: "#e2e8f0",
                }}
              >
                {wasAutoOpened ? "Just generated" : "As last saved"}
              </span>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              {downloadUrl ? (
                <a
                  href={downloadUrl}
                  download={fileName}
                  className="btn-primary-modern"
                  style={{
                    padding: "8px 16px",
                    fontSize: 12,
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                  }}
                >
                  <FileDown style={{ width: 14, height: 14 }} />
                  <span>Download PDF</span>
                </a>
              ) : (
                // Nothing to save yet: the preview is still making the PDF
                // (Download then saves that same file), or it was refused
                // (Try again below asks once more).
                <button
                  type="button"
                  disabled
                  className="btn-primary-modern"
                  title={fetched.state === "failed" ? "Use Try again below first" : "The PDF is still being made"}
                  style={{
                    padding: "8px 16px",
                    fontSize: 12,
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    opacity: 0.6,
                    cursor: "not-allowed",
                  }}
                >
                  {fetched.state === "failed" ? (
                    <FileDown style={{ width: 14, height: 14 }} />
                  ) : (
                    <Loader2 className="fr-spin" aria-hidden="true" style={{ width: 14, height: 14 }} />
                  )}
                  <span>{fetched.state === "failed" ? "Download PDF" : "Preparing PDF…"}</span>
                </button>
              )}

              <button
                type="button"
                onClick={handleClose}
                style={{
                  background: "rgba(255,255,255,0.12)",
                  border: "none",
                  color: "#fff",
                  width: 32,
                  height: 32,
                  borderRadius: "50%",
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  transition: "background 0.2s",
                }}
                title="Close Modal (ESC)"
              >
                <X style={{ width: 16, height: 16 }} />
              </button>
            </div>
          </div>

          {/* PDF Viewport Frame */}
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              width: "100%",
              maxWidth: 1040,
              height: "82vh",
              borderRadius: 10,
              overflow: "hidden",
              background: viewUrl ? "#ffffff" : "rgba(255, 255, 255, 0.04)",
              boxShadow: "0 25px 60px rgba(0, 0, 0, 0.6)",
              border: "1px solid rgba(255, 255, 255, 0.15)",
            }}
          >
            {viewUrl ? (
              <iframe
                src={viewUrl}
                title={`PDF Preview ${reportCode}`}
                style={{
                  width: "100%",
                  height: "100%",
                  border: "none",
                }}
              />
            ) : (
              <div
                role={fetched.state === "failed" ? "alert" : "status"}
                style={{
                  height: "100%",
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: 12,
                  padding: 24,
                  textAlign: "center",
                  color: "#e2e8f0",
                  fontSize: 14,
                }}
              >
                {fetched.state === "failed" ? (
                  <>
                    <AlertTriangle style={{ width: 28, height: 28, color: "var(--badge-amber-text)" }} />
                    <div style={{ fontWeight: 700, fontSize: 15 }}>Couldn&apos;t show the PDF</div>
                    <div style={{ maxWidth: 440, lineHeight: 1.5, color: "#94a3b8" }}>{fetched.message}</div>
                    <button
                      type="button"
                      onClick={() => setAttempt((n) => n + 1)}
                      style={{
                        background: "rgba(255,255,255,0.12)",
                        border: "none",
                        color: "#fff",
                        padding: "8px 16px",
                        borderRadius: 8,
                        fontSize: 12,
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      Try again
                    </button>
                  </>
                ) : (
                  // Opening a case no longer makes the PDF (H5): after a
                  // change it is made here, on the server, which takes a
                  // few seconds on a case with many photos.
                  <>
                    <Loader2 className="fr-spin" aria-hidden="true" style={{ width: 24, height: 24, color: "#94a3b8" }} />
                    <div style={{ fontWeight: 700, fontSize: 15 }}>Preparing PDF…</div>
                    <div style={{ maxWidth: 440, lineHeight: 1.5, color: "#94a3b8" }}>
                      The PDF is made from the case as last saved. After a change this takes a few seconds, longer with many photos.
                    </div>
                  </>
                )}
              </div>
            )}
          </div>

          <div style={{ marginTop: 10, color: "#94a3b8", fontSize: 12 }}>
            Press <kbd style={{ background: "rgba(255,255,255,0.1)", padding: "2px 6px", borderRadius: 4 }}>ESC</kbd> or click outside to close preview
          </div>
        </div>
      )}
    </>
  );
}
