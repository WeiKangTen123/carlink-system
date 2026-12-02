"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { addComponentAction, previewComponentAction } from "@/app/reports/actions";
import { OUTLINE_KEYS, QUARTER_SHAPES, ZONE_SHAPES, type Shape } from "@/components/ImpactSketch";
import {
  KIND_CHOICES,
  MAX_NAME,
  SIDE_CODES,
  formBlocker,
  formKind,
  formParent,
  formRequest,
  formWording,
  liftSide,
  quickProblem,
  sideOfZone,
  startForm,
  withSideCode,
  zoneChoices,
  zoneForSide,
  type AddComponentResult,
  type ComponentForm,
  type ComponentKind,
  type ComponentPreview,
  type FormSurface,
  type Side,
} from "@/lib/addComponent";
import { didYouMean, pickLabel, pickFor, type PickerEntry } from "@/lib/partPicker";
import { zoneLabel } from "@/lib/vehicleZones";

/** "+ Add new component" (L-library-cycle.md B.4, B.5; step 3B): the
 * guided form the part picker opens when its search finds nothing. Six
 * steps, each pre-filled where the rules can (lib/addComponent.ts) and by
 * the API's preview as the person types -- the name checked (no plate,
 * VIN, name or long number), the main part it belongs to with the reason,
 * the kind from its words, how it prints -- and nothing is asked of the AI.
 * "Add to this case" saves it pending (usable on this case at once, in the
 * person's own search marked "pending") and hands the pick back; a small
 * fitting on a filed case goes on Annex A under its part (D4). */
export type AddComponentFormProps = {
  reportId: string;
  surface: FormSurface;
  /** What was typed in the search. */
  typed: string;
  /** The picker's side toggle (LH / RH only). */
  side: Side | null;
  /** The map panel the picker was opened on. */
  zone: string | null;
  /** A tail-gate car: the wording's tail-gate variant is the one printed. */
  hatch: boolean;
  /** The picker's entries, for "Did you mean" (they pick as the list does). */
  entries: readonly PickerEntry[];
  /** The damage list now: the rows a small fitting may go under. */
  listed: readonly { part?: string | null; other_part_name?: string | null }[];
  /** "Use it": an existing part instead. */
  onUse: (entry: PickerEntry) => void;
  onAdded: (result: AddComponentResult) => void;
  onBack: () => void;
};

const SHAPES: Record<string, Shape> = { ...ZONE_SHAPES, ...QUARTER_SHAPES };
const OUTLINES = [...OUTLINE_KEYS, ...Object.keys(QUARTER_SHAPES)];
// A door's shape stands for its glass too (lib/library PANEL_ALSO).
const SHAPE_OF: Record<string, string> = {
  l_door_glass_front: "l_door_front",
  r_door_glass_front: "r_door_front",
  l_door_glass_rear: "l_door_rear",
  r_door_glass_rear: "r_door_rear",
};

/** The top view, each panel a button: tapping one picks it (B.4 "Where"). */
function PlaceDiagram({ zone, onPick }: { zone: string | null; onPick: (zone: string) => void }) {
  const lit = zone ? (SHAPE_OF[zone] ?? zone) : null;
  return (
    <svg viewBox="0 0 200 400" className="pp-diagram-svg ac-diagram" role="group" aria-label="Where on the car: tap a panel">
      <text x="100" y="14" textAnchor="middle" className="impact-sketch-axis">
        FRONT
      </text>
      <text x="100" y="392" textAnchor="middle" className="impact-sketch-axis">
        REAR
      </text>
      <text x="13" y="206" textAnchor="middle" className="impact-sketch-axis">
        LH
      </text>
      <text x="187" y="206" textAnchor="middle" className="impact-sketch-axis">
        RH
      </text>
      {OUTLINES.filter((k) => SHAPES[k]).map((k) => {
        const s = SHAPES[k];
        return (
          <rect
            key={k}
            x={s.x}
            y={s.y}
            width={s.w}
            height={s.h}
            rx={s.r ?? 0}
            className={`impact-zone ${k === lit ? "unrated pp-lit" : "outline"} ac-zone`}
            onClick={() => onPick(k)}
          >
            <title>{zoneLabel(k)}</title>
          </rect>
        );
      })}
    </svg>
  );
}

export function AddComponentForm({ reportId, surface, typed, side, zone, hatch, entries, listed, onUse, onAdded, onBack }: AddComponentFormProps) {
  const ids = useId();
  const nameRef = useRef<HTMLInputElement>(null);
  const [form, setForm] = useState<ComponentForm>(() => startForm({ typed, side, zone, surface }));
  // The API's last answer, with what it answered (askKey below).
  const [answer, setAnswer] = useState<{ key: string; preview: ComponentPreview } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (patch: Partial<ComponentForm>) => {
    setError(null);
    setForm((f) => ({ ...f, ...patch }));
  };

  useEffect(() => {
    nameRef.current?.focus({ preventScroll: true });
  }, []);

  // The API's preview as the person types (a moment after the last key):
  // the name check, the main parts with their reasons, kind and wording.
  const askName = form.name;
  const askZone = form.noPanel ? null : form.zone;
  // An edited "prints as" is checked (and made plain) too.
  const askWording = form.printsAs;
  // This car's side: the API then checks exactly the texts Add will save.
  const askSide = form.sided ? form.side : null;
  const askKey = JSON.stringify([askName, askZone, askWording, askSide]);
  const quick = quickProblem(askName);
  useEffect(() => {
    if (quick) return;
    let live = true;
    const timer = window.setTimeout(() => {
      void previewComponentAction(reportId, { name: askName, zone: askZone, prints_as: askWording, side: askSide }).then((res) => {
        if (!live) return;
        if ("error" in res) setError(res.error);
        else setAnswer({ key: askKey, preview: res });
      });
    }, 350);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [askKey, askName, askZone, askWording, askSide, quick, reportId]);
  // The answer for what is on the form now; checking while it is on its way.
  const preview = !quick && answer?.key === askKey ? answer.preview : null;
  const checking = !quick && !preview && !error;

  /** The name typed: a side word in it sets the sides (B.4 rule 5). */
  const setName = (name: string) => {
    const named = liftSide(name).side;
    set(named ? { name, sided: true, side: named } : { name });
  };

  const kind = formKind(form, preview);
  const parentKey = formParent(form, preview);
  const wording = formWording(form, preview);
  const blocker = checking ? null : formBlocker(form, preview, surface);
  const suggestions = useMemo(() => (form.name.trim() ? didYouMean(entries, form.name, 3) : []), [entries, form.name]);
  const existingEntry = preview?.existing ? entries.find((e) => e.key === preview.existing?.key) : undefined;
  const rows = listed.map((it, i) => ({ i, label: it.part === "Other / Not Listed" ? it.other_part_name || "Other" : it.part || "" }));
  // A fitting goes under its main part's row when the list has it (B.4:
  // "under Rear bumper fascia (row 3)"), until the person picks another.
  const [rowPicked, setRowPicked] = useState(false);
  const parentName = preview?.parents.find((p) => p.key === parentKey)?.name ?? null;
  const parentRow = rowPicked
    ? form.parentRow
    : (rows.find((r) => parentName && (r.label === parentName || r.label === `Left ${parentName}` || r.label === `Right ${parentName}`))?.i ?? null);

  const save = async () => {
    if (blocker || checking || saving) return;
    setSaving(true);
    setError(null);
    const res = await addComponentAction(reportId, formRequest({ ...form, parentRow }, preview, surface));
    setSaving(false);
    if ("error" in res) setError(res.error);
    else onAdded(res);
  };

  // A panel on one side, for a part with sides: that is this car's side.
  const pickZone = (z: string) => set({ zone: z, noPanel: false, ...(form.sided && sideOfZone(z) ? { side: sideOfZone(z) } : {}) });

  return (
    <div className="pp-dym ac-form">
      <p className="pp-dym-title">
        + Add a new component <span className="intake-chip warn">this case · pending</span>
      </p>
      <p className="intake-muted pp-dym-hint">
        Usable on this case at once; an admin checks it for the library. It never changes what the AI looks for.
      </p>

      <div className="ac-step">
        <label className="ac-label" htmlFor={`${ids}-name`}>
          1 Name
        </label>
        <div className="ac-field">
          <input
            id={`${ids}-name`}
            ref={nameRef}
            type="text"
            className="ac-input"
            value={form.name}
            maxLength={MAX_NAME + 20}
            autoComplete="off"
            spellCheck={false}
            placeholder="e.g. Rear bumper side retainer"
            onChange={(e) => setName(e.target.value)}
            aria-describedby={`${ids}-name-note`}
          />
          <div id={`${ids}-name-note`} role="status" aria-live="polite">
            {(quick ?? preview?.problem) && form.name.trim() && <p className="ac-problem">{quick ?? preview?.problem}</p>}
            {/* The owner's "flexible" rule: harmless punctuation is made plain, and said. */}
            {!quick && !preview?.problem && preview?.note && <p className="intake-muted ac-note">{preview.note}</p>}
            {preview?.existing && (
              <p className="ac-problem">
                The library already has &quot;{preview.existing.name}&quot;.{" "}
                {existingEntry && (
                  <button type="button" className="intake-link" onClick={() => onUse(existingEntry)}>
                    Use it
                  </button>
                )}
              </p>
            )}
          </div>
          {suggestions.length > 0 && !preview?.existing && (
            <div className="ac-dym">
              <span className="intake-muted">Did you mean:</span>
              {suggestions.map((h) => {
                const pick = pickFor(h.entry, form.side);
                return (
                  <span key={h.entry.key} className="ac-dym-item">
                    {pick ? pickLabel(pick) : h.entry.name}
                    {h.entry.kind ? <span className="pp-kind"> ({h.entry.type === "pending" ? "yours, pending" : h.entry.kind})</span> : null}{" "}
                    <button type="button" className="intake-link" onClick={() => onUse(h.entry)}>
                      Use it
                    </button>
                  </span>
                );
              })}
              <span className="intake-muted">…or carry on: it is new.</span>
            </div>
          )}
        </div>
      </div>

      <div className="ac-step">
        <span className="ac-label" id={`${ids}-where`}>
          2 Where
        </span>
        <div className="ac-field ac-where">
          <PlaceDiagram zone={form.noPanel ? null : zoneForSide(form.zone, form.side)} onPick={pickZone} />
          <div className="ac-where-side">
            <select
              aria-labelledby={`${ids}-where`}
              value={form.noPanel ? "" : (zoneForSide(form.zone, form.side) ?? "")}
              disabled={form.noPanel}
              onChange={(e) => (e.target.value ? pickZone(e.target.value) : set({ zone: null }))}
            >
              <option value="">Tap a panel, or pick one…</option>
              {zoneChoices().map((z) => (
                <option key={z.key} value={z.key}>
                  {z.label}
                </option>
              ))}
            </select>
            <label className="ac-check">
              <input type="checkbox" checked={form.noPanel} onChange={(e) => set({ noPanel: e.target.checked })} /> Inside / no panel on the map
            </label>
            {zone && <span className="intake-muted">You started from {zoneLabel(zone)}.</span>}
          </div>
        </div>
      </div>

      <fieldset className="ac-step">
        <legend className="ac-label">3 Belongs to (the main part)</legend>
        <div className="ac-field ac-radios">
          {(preview?.parents ?? []).map((p) => (
            <label key={p.key} className="ac-radio">
              <input type="radio" name={`${ids}-parent`} checked={parentKey === p.key} onChange={() => set({ parentKey: p.key })} /> {p.name}
              <span className="intake-muted"> — {p.reason}</span>
            </label>
          ))}
          <label className="ac-radio">
            <input type="radio" name={`${ids}-parent`} checked={!parentKey} onChange={() => set({ parentKey: "" })} /> none / its own main part
          </label>
          {!preview?.parents.length && !checking && form.name.trim() && <span className="intake-muted">No rule places it: choose none, or check the name.</span>}
        </div>
      </fieldset>

      <fieldset className="ac-step">
        <legend className="ac-label">4 Kind</legend>
        <div className="ac-field ac-radios ac-inline">
          {KIND_CHOICES.map((k) => (
            <label key={k.key} className="ac-radio" title={k.hint}>
              <input type="radio" name={`${ids}-kind`} checked={kind === k.key} onChange={() => set({ kind: k.key as ComponentKind, kindChosen: true })} /> {k.label}
            </label>
          ))}
          {!form.kindChosen && preview?.kind_reason && <span className="intake-muted">Suggested: {preview.kind_reason}.</span>}
        </div>
      </fieldset>

      <fieldset className="ac-step">
        <legend className="ac-label">5 Sides</legend>
        <div className="ac-field ac-radios ac-inline">
          <label className="ac-radio">
            <input type="radio" name={`${ids}-sided`} checked={form.sided} onChange={() => set({ sided: true, side: form.side ?? sideOfZone(form.zone) })} /> Has LH and RH
          </label>
          {form.sided && (
            <span className="rv-segmented" role="group" aria-label="This car's side">
              {(["left", "right"] as Side[]).map((s) => (
                <button key={s} type="button" aria-pressed={form.side === s} onClick={() => set({ side: s, zone: zoneForSide(form.zone, s) })}>
                  {SIDE_CODES[s]}
                </button>
              ))}
            </span>
          )}
          <label className="ac-radio">
            <input type="radio" name={`${ids}-sided`} checked={!form.sided} onChange={() => set({ sided: false, side: null })} /> No side
          </label>
        </div>
      </fieldset>

      <div className="ac-step">
        <label className="ac-label" htmlFor={`${ids}-prints`}>
          6 Prints as
        </label>
        <div className="ac-field">
          <input
            id={`${ids}-prints`}
            type="text"
            className="ac-input"
            value={wording}
            maxLength={120}
            onChange={(e) => set({ printsAs: e.target.value })}
            aria-describedby={`${ids}-prints-note`}
          />
          <span id={`${ids}-prints-note`} className="intake-muted">
            On Annex A: <em>{withSideCode((hatch && form.printsAs === null && preview?.prints_as_hatch) || wording, form) || "—"}</em>
            {preview?.prints_as_hatch && form.printsAs === null ? ` (tail-gate cars: ${preview.prints_as_hatch})` : ""}
            {preview?.prints_as_note ? ` ${preview.prints_as_note}` : ""}
          </span>
        </div>
      </div>

      {kind === "fitting" && surface === "case" && (
        <div className="ac-step">
          <label className="ac-label" htmlFor={`${ids}-row`}>
            Annex A
          </label>
          <div className="ac-field ac-inline">
            <span>Under</span>
            <select
              id={`${ids}-row`}
              value={parentRow ?? ""}
              onChange={(e) => {
                setRowPicked(true);
                set({ parentRow: e.target.value === "" ? null : Number(e.target.value) });
              }}
            >
              <option value="">no part (a line of its own)</option>
              {rows.map((r) => (
                <option key={r.i} value={r.i}>
                  row {r.i + 1}: {r.label}
                </option>
              ))}
            </select>
            <label>
              Qty{" "}
              <input type="number" min={1} max={999} className="ac-qty" value={form.qty} onChange={(e) => set({ qty: Number(e.target.value) || 1 })} />
            </label>
            <span className="intake-muted">Condition Necessary, S/Nett.</span>
          </div>
        </div>
      )}

      <div className="ac-foot">
        <span className="ac-problem" role="status" aria-live="polite">
          {error ?? (form.name.trim() ? blocker : null) ?? (checking ? "Checking the name…" : "")}
        </span>
        <span className="pp-dym-actions">
          <button type="button" className="btn-secondary-modern" onClick={onBack}>
            Back to the search
          </button>
          <button type="button" className="btn-primary-modern" disabled={Boolean(blocker) || checking || saving} onClick={() => void save()}>
            {saving ? "Adding…" : "Add to this case"}
          </button>
        </span>
      </div>
    </div>
  );
}
