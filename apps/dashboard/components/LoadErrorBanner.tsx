"use client";

import { useTransition } from "react";
import { useRouter } from "next/navigation";
import { AlertTriangle, RotateCcw } from "lucide-react";

/** "Couldn't load your cases. [Try again]": shown when a page's list
 * couldn't be fetched, in place of an empty state ("No cases yet") that
 * read as if the cases were gone. Try again asks the server for the page
 * again (router.refresh), keeping what is on screen. */
export function LoadErrorBanner({ what, detail }: { what: string; detail?: string }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  return (
    <div className="load-error-banner" role="alert">
      <AlertTriangle aria-hidden="true" style={{ width: 16, height: 16, flexShrink: 0 }} />
      <span>
        <strong>Couldn&apos;t load {what}.</strong> Nothing was lost: Carlink&apos;s server didn&apos;t answer.{detail ? ` ${detail}` : ""}
      </span>
      <button
        type="button"
        className="btn-secondary-modern"
        style={{ fontSize: 12, padding: "5px 12px", marginLeft: "auto" }}
        disabled={pending}
        onClick={() => startTransition(() => router.refresh())}
      >
        <RotateCcw aria-hidden="true" style={{ width: 13, height: 13 }} /> {pending ? "Trying…" : "Try again"}
      </button>
    </div>
  );
}
