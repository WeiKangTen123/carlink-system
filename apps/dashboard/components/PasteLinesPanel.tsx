"use client";

import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, ClipboardPaste, Plus } from "lucide-react";
import type { AnnexAPartItem, FittingCondition } from "@/lib/api";
import { checkFittingLinesAction } from "@/app/reports/actions";
import {
  FITTING_CONDITIONS,
  MAX_PASTE_CHARS,
  MAX_PASTE_LINES,
  fittingKey,
  newPastedLines,
  parsePaste,
  pasteChoices,
  pastedAnnexLine,
  qtyOf,
  type PasteChoice,
} from "@/lib/fittings";

/** "Paste lines" on Annex A (step 4A, P-S2): one line per row, an optional
 * trailing qty ("Tail lamp clips x6"). Each line is checked by the name
 * scrub first (no plate, VIN, person's name or run of 3+ digits: the
 * refused ones are listed by line number with the reason), then shown with
 * condition Necessary and S/Nett ticked -- both can be changed -- and added
 * to the table as the person's lines, unsaved until "Save Annex A". */
export function PasteLinesPanel({
  reportId,
  tableNames,
  locked,
  onAdd,
  initialText,
}: {
  reportId: string;
  /** The wordings on the table now: a pasted line already there is skipped. */
  tableNames: string[];
  locked: boolean;
  onAdd: (lines: AnnexAPartItem[]) => void;
  /** Lines to start with (open): the ticks filing couldn't place (L1). */
  initialText?: string;
}) {
  const [open, setOpen] = useState(Boolean(initialText));
  const [text, setText] = useState(initialText ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [choices, setChoices] = useState<PasteChoice[] | null>(null);
  const [refused, setRefused] = useState<{ line: number; reason: string }[]>([]);
  const [qtyText, setQtyText] = useState<Record<number, string>>({});
  const counted = useMemo(() => parsePaste(text).length, [text]);
  const have = useMemo(() => new Set(tableNames.map(fittingKey)), [tableNames]);
  const adding = choices ? newPastedLines(choices, tableNames) : [];

  const check = async () => {
    if (locked || !text.trim()) return;
    setBusy(true);
    setError(null);
    const res = await checkFittingLinesAction(reportId, text);
    setBusy(false);
    if ("error" in res) return setError(res.error);
    setChoices(pasteChoices(res.lines));
    setRefused(res.refused);
    setQtyText({});
  };

  const setChoice = (line: number, patch: Partial<Pick<PasteChoice, "qty" | "condition" | "nett">>) =>
    setChoices((cur) => (cur ? cur.map((c) => (c.line === line ? { ...c, ...patch } : c)) : cur));

  const add = () => {
    if (locked || adding.length === 0) return;
    onAdd(adding.map(pastedAnnexLine));
    setText("");
    setChoices(null);
    setRefused([]);
  };

  return (
    <div className="annex-suggest-panel">
      <button type="button" className="annex-suggest-header" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        {open ? <ChevronDown style={{ width: 14, height: 14 }} /> : <ChevronRight style={{ width: 14, height: 14 }} />}
        <ClipboardPaste style={{ width: 14, height: 14, color: "var(--accent-cyan)" }} aria-hidden="true" />
        <span style={{ fontWeight: 700, fontSize: 13 }}>Paste lines</span>
        <span style={{ marginLeft: "auto", fontSize: 11, color: "var(--text-muted)", textAlign: "right" }}>one per row, &quot;x6&quot; for a qty</span>
      </button>
      {open && (
        <div className="paste-box">
          <textarea
            value={text}
            maxLength={MAX_PASTE_CHARS}
            disabled={locked || busy}
            placeholder={"Rear bumper clips x10\nRear bumper side retainer x 2\nTail lamp gasket"}
            onChange={(e) => {
              setText(e.target.value);
              setChoices(null);
              setRefused([]);
            }}
            aria-label="Lines to paste, one per row"
          />
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <button type="button" className="btn-secondary-modern" style={{ fontSize: 12, padding: "5px 12px" }} disabled={locked || busy || !text.trim()} onClick={() => void check()}>
              {busy ? "Checking…" : "Check lines"}
            </button>
            <span className="fit-note">
              {counted} line{counted === 1 ? "" : "s"}
              {counted > MAX_PASTE_LINES ? ` (the first ${MAX_PASTE_LINES} are taken)` : ""}
            </span>
          </div>
          {error && (
            <div className="fit-error" role="alert">
              {error}
            </div>
          )}
          {refused.length > 0 && (
            <div className="paste-refused" role="status">
              {refused.length} line{refused.length === 1 ? "" : "s"} not taken:
              {refused.map((r) => (
                <div key={r.line}>
                  Line {r.line}: {r.reason}
                </div>
              ))}
            </div>
          )}
          {choices && (
            <div className="paste-lines">
              {choices.length === 0 && <div className="fit-note">No line can be added.</div>}
              {choices.map((c) => {
                const already = have.has(fittingKey(c.name));
                return (
                  <div key={c.line} className={`fit-row${already ? "" : " on"}`}>
                    <span className="fit-name" style={{ cursor: "default" }}>
                      <span>{c.name}</span>
                      {already && <span className="fit-tag muted">already on Annex A</span>}
                    </span>
                    <span className="fit-controls">
                      <label className="fit-qty">
                        qty
                        <input
                          type="text"
                          inputMode="decimal"
                          value={qtyText[c.line] ?? String(c.qty)}
                          disabled={locked || already}
                          onChange={(e) => setQtyText((q) => ({ ...q, [c.line]: e.target.value }))}
                          onBlur={() => {
                            const qty = qtyOf(qtyText[c.line]);
                            if (qty !== null) setChoice(c.line, { qty });
                            setQtyText((q) => {
                              const next = { ...q };
                              delete next[c.line];
                              return next;
                            });
                          }}
                          aria-label={`Qty of ${c.name}`}
                        />
                      </label>
                      <select
                        value={c.condition}
                        disabled={locked || already}
                        onChange={(e) => setChoice(c.line, { condition: e.target.value as FittingCondition })}
                        aria-label={`Condition of ${c.name}`}
                      >
                        {FITTING_CONDITIONS.map((v) => (
                          <option key={v} value={v}>
                            {v}
                          </option>
                        ))}
                      </select>
                      <label className="fit-nett" title="S/Nett: no discount, on the S/Nett part of Annex A">
                        <input type="checkbox" checked={c.nett} disabled={locked || already} onChange={(e) => setChoice(c.line, { nett: e.target.checked })} aria-label={`S/Nett: ${c.name}`} />
                        S/Nett
                      </label>
                    </span>
                  </div>
                );
              })}
              <div>
                <button type="button" className="btn-primary-modern" style={{ fontSize: 12, padding: "5px 12px" }} disabled={locked || adding.length === 0} onClick={add}>
                  <Plus style={{ width: 12, height: 12 }} aria-hidden="true" /> Add {adding.length} line{adding.length === 1 ? "" : "s"} to Annex A
                </button>
                <span className="fit-note" style={{ marginLeft: 8 }}>
                  unsaved until Save Annex A
                </span>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
