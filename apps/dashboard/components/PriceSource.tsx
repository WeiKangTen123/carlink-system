"use client";

import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { CheckCheck, Tag, Undo2, X } from "lucide-react";
import type { AnnexAPartItem, RememberedPrice } from "@/lib/api";
import { confirmAnnexAPricesAction, undoMyPricesAction } from "@/app/reports/actions";
import { sumRows } from "@/lib/annexRows";
import type { CaseStore } from "@/lib/caseState";
import { formatAmount } from "@/lib/pastReports";
import { priceTag, rememberedToastText, sourceWord, undoneText, type PriceFacts } from "@/lib/prices";

/** Stage 1 ("My prices" and price safety) on a case: the source tag beside
 * an Annex A price, the toast after a save remembered prices, and "Confirm
 * all prices", shared by the Annex A tab and the sign-off box. Nothing
 * shows for a line without a source (old cases, an older server). */

/** "Your price · 23 Nov", "Approved price", "Book · 6 cases · 8 mo", with
 * "old" after 12 months and "check" until the price is confirmed. The
 * tooltip says where it came from and, unless it is the book's, the book
 * price. Shown on the screen only, never printed. */
export function PriceSourceTag({ row }: { row: Partial<PriceFacts> }) {
  // The age depends on today: the server's render and the browser's may
  // differ around midnight, so the text may be put right on the client.
  const tag = priceTag(row);
  if (!tag) return null;
  return (
    <div className="s1-price-tags">
      <span className={`s1-price-tag s1-price-${tag.source}`} title={tag.title} suppressHydrationWarning>
        {tag.text}
      </span>
      {tag.old && (
        <span className="s1-price-old" title="This price is over 12 months old. It still applies; check it is still right.">
          old
        </span>
      )}
      {tag.check && (
        <span className="s1-price-check" title="Not confirmed yet: check it against the workshop's quote, or use Confirm all prices.">
          check
        </span>
      )}
    </div>
  );
}

/** How long the toast's Undo stays up. */
export const PRICE_TOAST_MS = 8000;

export type PriceToastState = { list: RememberedPrice[]; version: number };

/** "Saved as your price for Honda Vezel · Rear bumper fascia ($400).
 * [Undo]" -- or "Saved 3 prices as yours." -- after a save remembered the
 * prices the person typed. Undo puts each back (POST /me/prices/{id}/undo):
 * the price before, or none. Keyed by version, so each save starts fresh. */
export function RememberedPricesToast({ toast, onClose }: { toast: PriceToastState; onClose: () => void }) {
  const [phase, setPhase] = useState<"offer" | "busy" | "done">("offer");
  const [doneText, setDoneText] = useState("");

  useEffect(() => {
    if (phase === "busy") return;
    const t = window.setTimeout(onClose, phase === "done" ? 4000 : PRICE_TOAST_MS);
    return () => window.clearTimeout(t);
  }, [phase, onClose]);

  const undo = async () => {
    setPhase("busy");
    let failed = toast.list.length;
    try {
      failed = (await undoMyPricesAction(toast.list.map((r) => r.id))).failed;
    } catch {
      // The server action itself failed (connection lost): nothing undone.
    }
    setDoneText(undoneText(toast.list, failed));
    setPhase("done");
  };

  return (
    <div className="intake-toast s1-price-toast" role="status" aria-live="polite">
      <Tag style={{ width: 15, height: 15, flexShrink: 0, color: "var(--accent-primary)" }} aria-hidden="true" />
      <span>{phase === "done" ? doneText : rememberedToastText(toast.list)}</span>
      {phase !== "done" && (
        <button type="button" className="intake-toast-undo" onClick={() => void undo()} disabled={phase === "busy"}>
          <Undo2 style={{ width: 14, height: 14 }} /> {phase === "busy" ? "Undoing…" : "Undo"}
        </button>
      )}
      <button type="button" className="intake-icon-btn intake-toast-close" onClick={onClose} aria-label="Close">
        <X style={{ width: 13, height: 13 }} />
      </button>
      {phase === "offer" && (
        <span key={toast.version} className="intake-toast-timer" style={{ animationDuration: `${PRICE_TOAST_MS}ms` }} aria-hidden="true" />
      )}
    </div>
  );
}

/** One line "Confirm all prices (N)" would confirm, as the dialog lists it
 * and sends it back (by line_id, at the amount shown). */
export type ConfirmPriceLine = { key: string; no: number } & Pick<AnnexAPartItem, "part_name" | "qty" | "qty_text" | "workshop_est" | "price_source" | "line_id">;

/** A waiting line as the list shows it: its own line id passed on as the
 * API gave it, never one made here (check-prices-ui). */
export function shownLine(row: Omit<ConfirmPriceLine, "key" | "no">, no: number, key: string): ConfirmPriceLine {
  const { part_name, qty, qty_text, workshop_est, price_source, line_id } = row;
  return { key, no, part_name, qty, qty_text, workshop_est, price_source, line_id };
}

/** "Confirm all prices (N)" first shows the N lines and their amounts
 * (owner, 26 Nov 2026): the sign-off needs each price filled in for the
 * person checked against the workshop's quote, and one click confirming
 * money nobody looked at made that check a habit. [Confirm these N] sends
 * exactly those lines; the API confirms them only if they are still the
 * prices waiting, at those amounts (review M3). Cancel, Escape or a click
 * outside changes nothing. Focus starts on Cancel (Enter never confirms
 * money unseen), stays in the dialog, and goes back where it was. */
export function ConfirmPricesDialog({
  lines,
  busy,
  savesFirst,
  onConfirm,
  onCancel,
}: {
  lines: ConfirmPriceLine[];
  busy: boolean;
  /** Annex A has unsaved changes, which are saved first. */
  savesFirst: boolean;
  onConfirm: (lines: ConfirmPriceLine[]) => void;
  onCancel: () => void;
}) {
  const cardRef = useRef<HTMLDivElement | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    const before = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cancelRef.current?.focus();
    return () => {
      if (before && before.isConnected) before.focus();
    };
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onCancel]);
  // Tab and Shift+Tab go round the dialog's own buttons.
  const trapTab = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Tab" || !cardRef.current) return;
    const items = Array.from(cardRef.current.querySelectorAll<HTMLElement>("button:not([disabled]), [tabindex]:not([tabindex='-1'])"));
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };
  const n = lines.length;
  const total = lines.reduce((acc, l) => acc + (l.workshop_est || 0), 0);
  return (
    <div className="modal-backdrop" onClick={() => !busy && onCancel()}>
      <div
        ref={cardRef}
        className="modal-card confirm-prices-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-prices-title"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={trapTab}
      >
        <h3 id="confirm-prices-title" style={{ fontSize: 16, fontWeight: 800, margin: "0 0 4px" }}>
          Confirm {n === 1 ? "this price" : `these ${n} prices`}?
        </h3>
        <p className="setup-note" style={{ margin: "0 0 10px" }}>
          {n === 1 ? "It was" : "They were"} filled in for you, not typed. Confirm only if {n === 1 ? "it matches" : "they match"} the workshop&apos;s
          quote; otherwise type the quoted price on the line. Only {n === 1 ? "this line is" : "these lines are"} confirmed: if the list changed
          meanwhile, nothing is.
          {savesFirst ? " Your unsaved Annex A changes are saved first." : ""}
        </p>
        <div className="confirm-prices-scroll">
          <table className="confirm-prices-table">
            <thead>
              <tr>
                <th>Line</th>
                <th>Part</th>
                <th style={{ textAlign: "center" }}>Qty</th>
                <th style={{ textAlign: "right" }}>W/shop Est.</th>
                <th>From</th>
              </tr>
            </thead>
            <tbody>
              {lines.map((l) => (
                <tr key={l.key}>
                  <td style={{ fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>{l.no}</td>
                  <td style={{ fontWeight: 600 }}>{l.part_name}</td>
                  <td style={{ textAlign: "center", fontFamily: "var(--font-mono)" }}>{l.qty_text || (l.qty ? String(l.qty) : "1")}</td>
                  <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{l.workshop_est > 0 ? formatAmount(l.workshop_est) : "—"}</td>
                  <td style={{ color: "var(--text-muted)" }}>{sourceWord(l.price_source)}</td>
                </tr>
              ))}
            </tbody>
            {n > 1 && (
              <tfoot>
                <tr>
                  <td colSpan={3} style={{ textAlign: "right" }}>
                    Total
                  </td>
                  <td style={{ textAlign: "right", fontFamily: "var(--font-mono)" }}>{formatAmount(total)}</td>
                  <td />
                </tr>
              </tfoot>
            )}
          </table>
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 16, flexWrap: "wrap" }}>
          <button ref={cancelRef} type="button" className="btn-secondary-modern" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button
            type="button"
            className="btn-primary-modern"
            onClick={() => onConfirm(lines)}
            disabled={busy || n === 0}
            style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
          >
            <CheckCheck aria-hidden="true" style={{ width: 14, height: 14 }} />
            {busy ? "Confirming…" : n === 1 ? "Confirm this price" : `Confirm these ${n}`}
          </button>
        </div>
      </div>
    </div>
  );
}

/** "Confirm all prices" (POST /reports/{id}/annex-a/confirm-prices) on the
 * case's Annex A as saved: the API's answer {annex_a, annex_c, confirmed}
 * replaces the table, its baseline and Annex C as the Annex A save's does,
 * and the case is fetched again. confirmed: how many prices were waiting
 * (null when not sent). The caller makes sure there are no unsaved Annex A
 * changes first. */
export function useConfirmAllPrices(reportId: string, store: CaseStore) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  /** `lines`: the lines the person was shown (ConfirmPricesDialog); only
   * those are confirmed, and none if the waiting prices changed meanwhile
   * (409 prices_changed: the case is fetched again for a fresh list). */
  const confirmAll = async (lines?: ConfirmPriceLine[]): Promise<{ ok: true; confirmed: number | null } | { error: string }> => {
    setBusy(true);
    store.setStatus("annexA", "saving");
    let res: Awaited<ReturnType<typeof confirmAnnexAPricesAction>>;
    try {
      res = await confirmAnnexAPricesAction(reportId, lines?.map(({ line_id, workshop_est }) => ({ line_id, workshop_est })));
    } catch {
      res = { error: "Couldn't reach the server. Check the connection and try again." };
    }
    setBusy(false);
    if ("error" in res) {
      store.setStatus("annexA", "error", res.error);
      router.refresh();
      return { error: res.error };
    }
    const annexC = res.annex_c ? { annex_c: res.annex_c } : {};
    if (res.annex_a) {
      // The API's Annex A as it is: its lines and the totals it worked out.
      store.applySaved("annexA", { annex_a: res.annex_a, ...annexC });
    } else if (res.items) {
      const totals = sumRows(res.items);
      store.applySaved("annexA", {
        annex_a: { items: res.items, total_workshop_est: totals.est, total_adjusted_cost: totals.adj },
        ...annexC,
      });
    } else {
      store.setStatus("annexA", "saved");
    }
    router.refresh();
    return { ok: true, confirmed: res.confirmed };
  };

  return { busy, confirmAll };
}
