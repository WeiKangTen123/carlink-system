"use client";

import { useEffect, useId, useMemo, useState, type CSSProperties } from "react";
import { ChevronDown, ChevronRight, Plus } from "lucide-react";
import type { FittingCondition } from "@/lib/api";
import { checkFittingLinesAction } from "@/app/reports/actions";
import {
  FITTING_CONDITIONS,
  FITTING_NAME_MAX,
  MAX_FITTINGS,
  checklistRows,
  fittingEntries,
  fittingKey,
  headerCount,
  qtyOf,
  searchFittings,
  withTick,
  withValues,
  type ChecklistRow,
  type FittingEntry,
  type TickedLine,
} from "@/lib/fittings";
import type { PartOffers } from "@/lib/useFittingSuggestions";
import { usePartsLibrary } from "@/lib/usePartsLibrary";

type Props = {
  reportId: string;
  /** The part as shown ("Rear Bumper", "Other: Spoiler"), for labels. */
  partLabel: string;
  /** The ticked lines: an intake item's picks, or a filed case's fitting
   * lines under the part (lib/fittings tickedFromAnnex). */
  ticked: TickedLine[];
  /** This part's offered lines; null while they load. */
  offers: PartOffers | null;
  /** Intake: ticks ride on the draft until filing ("kit" lines are added at
   * filing anyway). Filed: each change is saved at once. */
  intake: boolean;
  readOnly: boolean;
  /** Saves the whole ticked list; answers an error to show, or null. */
  onSave: (next: TickedLine[]) => Promise<string | null> | string | null;
  /** Why the offers couldn't be loaded (review-4a L6), with a way to ask
   * again; the ticked lines still show and save. */
  loadError?: string | null;
  onRetry?: () => void;
};

/** The width the checklist may take inside a table that scrolls sideways
 * (a phone): the scroll box's visible width (clientWidth), less the cell's
 * own padding. The box is sticky at the visible left edge (.fit-box), so at
 * this width its rows and the "Add" button are in view with no sideways
 * swipe. CSS can't read that width from inside the table (a cell's 100% is
 * the table's whole scroll width; 100vw minus a guess missed the page's
 * padding), so it is measured, and again on every resize. null where no
 * ancestor scrolls sideways: the CSS fallback stands. */
function useScrollBoxWidth(box: HTMLElement | null): number | null {
  const [width, setWidth] = useState<number | null>(null);
  useEffect(() => {
    if (!box || typeof ResizeObserver === "undefined") return;
    let scroller: HTMLElement | null = null;
    for (let el = box.parentElement; el; el = el.parentElement) {
      const overflow = getComputedStyle(el).overflowX;
      if (overflow === "auto" || overflow === "scroll") {
        scroller = el;
        break;
      }
    }
    if (!scroller) return;
    const scrollBox = scroller;
    const cell = box.parentElement;
    const measure = () => {
      const style = cell ? getComputedStyle(cell) : null;
      const pad = style ? (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0) : 0;
      const next = Math.floor(scrollBox.clientWidth - pad);
      setWidth(next > 0 ? next : null);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(scrollBox);
    return () => observer.disconnect();
  }, [box]);
  return width;
}

/** "Fittings to renew" under a listed part (step 4A, P-S1; decision D4):
 * a collapsed checklist of the small fittings usually renewed with it --
 * past cases' first (names and qty only, never a price: D3), then a small
 * generic list -- each with qty, condition (Necessary by default) and
 * S/Nett, plus "+ type another fitting…". Ticked lines go on Annex A under
 * the part, never on the damaged-parts list. */
export function FittingsChecklist({ reportId, partLabel, ticked, offers, intake, readOnly, onSave, loadError, onRetry }: Props) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [typedKey, setTypedKey] = useState<string | null>(null);
  const [qtyDraft, setQtyDraft] = useState<Record<string, string>>({});
  // Lines unticked here: a filed case's offers left them out while they
  // were on Annex A, so they stay on the list to tick again.
  const [extra, setExtra] = useState<TickedLine[]>([]);
  const listId = useId();
  const { library } = usePartsLibrary();
  const [boxEl, setBoxEl] = useState<HTMLDivElement | null>(null);
  const visibleWidth = useScrollBoxWidth(boxEl);

  const rows = useMemo(() => checklistRows(ticked, offers?.lines, extra), [ticked, offers, extra]);
  const entries = useMemo(() => {
    const lib = library
      ? [
          ...(library.fittings ?? []).map((f) => ({ key: f.key, name: f.name, aliases: f.aliases.map((a) => a.text), component_key: f.component_key ?? null })),
          ...[...(library.learned ?? []), ...(library.pending ?? [])]
            .filter((c) => c.kind === "fitting")
            .map((c) => ({ key: c.key, name: c.name, component_key: c.key })),
        ]
      : [];
    return fittingEntries(offers?.lines, lib);
  }, [library, offers]);
  const matches: FittingEntry[] = useMemo(() => (typed.trim().length >= 2 ? searchFittings(entries, typed, ticked) : []), [entries, typed, ticked]);
  const pastCases = Math.max(0, ...rows.filter((r) => r.source === "past").map((r) => r.cases ?? 0));
  const locked = readOnly || busy;

  const save = async (next: TickedLine[]) => {
    setBusy(true);
    setError(null);
    const why = await onSave(next);
    setBusy(false);
    if (why) setError(why);
    return !why;
  };

  const tick = async (row: ChecklistRow, on: boolean) => {
    if (locked) return;
    if (on && ticked.length >= MAX_FITTINGS) return setError(`At most ${MAX_FITTINGS} fittings under one part.`);
    const ok = await save(withTick(ticked, row, on));
    if (ok && !on && !intake) setExtra((cur) => [...cur.filter((t) => fittingKey(t.name) !== row.key), { ...row, line_id: null }]);
  };

  const change = (row: ChecklistRow, patch: Partial<Pick<TickedLine, "qty" | "condition" | "nett">>) => {
    if (locked || !row.ticked) return;
    void save(withValues(ticked, row.key, patch));
  };

  const commitQty = (row: ChecklistRow) => {
    const text = qtyDraft[row.key];
    if (text === undefined) return;
    setQtyDraft((d) => {
      const next = { ...d };
      delete next[row.key];
      return next;
    });
    const qty = qtyOf(text);
    if (qty === null) return setError("A qty is more than 0 and at most 999.");
    if (qty !== row.qty) change(row, { qty });
  };

  /** "+ type another fitting…": checked by the name scrub first (a plate,
   * a long number, a person's name is refused, with the reason). */
  const addTyped = async (name = typed, componentKey: string | null = typedKey) => {
    const text = name.trim();
    if (!text || locked) return;
    if (ticked.length >= MAX_FITTINGS) return setError(`At most ${MAX_FITTINGS} fittings under one part.`);
    setBusy(true);
    setError(null);
    const res = await checkFittingLinesAction(reportId, text);
    setBusy(false);
    if ("error" in res) return setError(res.error);
    const line = res.lines[0];
    if (!line) return setError(res.refused[0]?.reason ?? "That name can't go on Annex A.");
    const key = fittingKey(line.name);
    if (ticked.some((t) => fittingKey(t.name) === key)) return setError(`"${line.name}" is ticked already.`);
    const offer = rows.find((r) => r.key === key);
    const next = withTick(
      ticked,
      offer ?? { name: line.name, qty: line.qty, condition: "Necessary", nett: true, key, ticked: false, source: "mine", component_key: componentKey },
      true
    );
    if (await save(line.qty !== 1 && offer ? withValues(next, key, { qty: line.qty }) : next)) {
      setTyped("");
      setTypedKey(null);
    }
  };

  const failed = !offers && Boolean(loadError);
  const count = offers ? headerCount(rows) : ticked.length ? `${ticked.length} ticked` : failed ? "not loaded" : "…";
  if (readOnly && ticked.length === 0) return null;

  return (
    <div
      className="fit-box"
      ref={setBoxEl}
      style={visibleWidth ? ({ "--fit-visible": `${visibleWidth}px` } as CSSProperties) : undefined}
    >
      <button type="button" className="fit-head" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-controls={listId}>
        {open ? <ChevronDown style={{ width: 13, height: 13 }} aria-hidden="true" /> : <ChevronRight style={{ width: 13, height: 13 }} aria-hidden="true" />}
        <span>Fittings to renew</span>
        <span className="fit-count">({count})</span>
      </button>
      {open && (
        <div id={listId} className="fit-body">
          {failed && (
            <div className="fit-error" role="alert">
              The usual fittings couldn&apos;t be loaded: {loadError}{" "}
              {onRetry && (
                <button type="button" className="btn-secondary-modern fit-add-btn" onClick={onRetry}>
                  Try again
                </button>
              )}
            </div>
          )}
          {rows.length === 0 && offers && <div className="fit-note">Nothing usual for this part: type one below.</div>}
          {rows.map((row) => {
            const kitOnly = intake && row.kit && !row.ticked;
            const off = locked || !row.ticked;
            const label = `${row.name} under ${partLabel}`;
            return (
              <div key={row.key} className={`fit-row${row.ticked ? " on" : ""}`}>
                <label className="fit-name">
                  <input
                    type="checkbox"
                    checked={row.ticked || Boolean(kitOnly)}
                    disabled={locked || Boolean(kitOnly)}
                    onChange={(e) => void tick(row, e.target.checked)}
                    aria-label={`Renew ${label}`}
                  />
                  <span>{row.name}</span>
                  {kitOnly && (
                    <span className="fit-tag" title="A line past cases of this make wrote for this part: filing puts it on Annex A with its usual price. Change or remove it there.">
                      added at filing
                    </span>
                  )}
                  {row.source === "generic" && !row.ticked && <span className="fit-tag muted">usual</span>}
                </label>
                <span className="fit-controls">
                  <label className="fit-qty">
                    qty
                    <input
                      type="text"
                      inputMode="decimal"
                      value={qtyDraft[row.key] ?? String(row.qty)}
                      disabled={off || row.priced}
                      title={row.priced ? "A priced line: change its qty on Annex A, with its price" : undefined}
                      onChange={(e) => setQtyDraft((d) => ({ ...d, [row.key]: e.target.value }))}
                      onBlur={() => commitQty(row)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                      }}
                      aria-label={`Qty of ${label}`}
                    />
                  </label>
                  <select
                    value={row.condition}
                    disabled={off}
                    onChange={(e) => change(row, { condition: e.target.value as FittingCondition })}
                    aria-label={`Condition of ${label}`}
                  >
                    {FITTING_CONDITIONS.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                  <label className="fit-nett" title="S/Nett: no discount, on the S/Nett part of Annex A">
                    <input type="checkbox" checked={row.nett} disabled={off} onChange={(e) => change(row, { nett: e.target.checked })} aria-label={`S/Nett: ${label}`} />
                    S/Nett
                  </label>
                </span>
              </div>
            );
          })}
          {!readOnly && (
            <div className="fit-add">
              <div className="fit-type">
                <input
                  type="text"
                  value={typed}
                  maxLength={FITTING_NAME_MAX + 8}
                  placeholder="+ type another fitting…  (x6 for a qty)"
                  disabled={locked}
                  onChange={(e) => {
                    setTyped(e.target.value);
                    setTypedKey(null);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void addTyped();
                    }
                  }}
                  aria-label={`Another fitting under ${partLabel}`}
                />
                <button type="button" className="btn-secondary-modern fit-add-btn" disabled={locked || !typed.trim()} onClick={() => void addTyped()}>
                  <Plus style={{ width: 12, height: 12 }} aria-hidden="true" /> Add
                </button>
              </div>
              {matches.length > 0 && (
                <div className="fit-matches" role="list" aria-label="Matching fittings">
                  {matches.map((m) => (
                    <button
                      key={m.key}
                      type="button"
                      role="listitem"
                      className="fit-match"
                      disabled={locked}
                      onClick={() => {
                        setTypedKey(m.componentKey ?? null);
                        void addTyped(m.name, m.componentKey ?? null);
                      }}
                    >
                      {m.name}
                    </button>
                  ))}
                </div>
              )}
              <span className="fit-note">
                {pastCases > 0 ? `from ${offers?.scope ?? `${pastCases} past case${pastCases === 1 ? "" : "s"}`}` : offers ? "usual starting points" : failed ? "not loaded" : "loading…"}
                {intake ? " · ticked lines go on Annex A under this part when the case is filed" : " · saved on Annex A at once"}
              </span>
            </div>
          )}
          {error && (
            <div className="fit-error" role="alert">
              {error}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
