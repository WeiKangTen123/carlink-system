"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { Box as BoxIcon, ClipboardCheck, Eye, Image as ImageIcon, Link2Off, Plus, Search, Trash2, X } from "lucide-react";
import {
  DAMAGE_REMARKS,
  MAX_OTHER_NAME,
  OTHER_PART,
  cleanPartName,
  conditionWordsOf,
  damageItemSource,
  damagePartLabel,
  fileUrl,
  toDamageRemarks,
  type AnnexAInfo,
  type AnnexAPartItem,
  type AnnexCInfo,
  type DamageItemPatch,
  type DamageItemsResponse,
  type DamageSummaryItem,
  type Taxonomy,
} from "@/lib/api";
import type { AddComponentResult, ComponentsMap } from "@/lib/addComponent";
import { componentNote } from "@/lib/componentQueue";
import { ComponentNote } from "./MergedNote";
import { LazyThumb, afterPageSettles } from "./LazyThumb";
import { lazyPart, PartLoading } from "./lazyPart";
import type { ZoneResolution } from "@/lib/vehicleZones";
import { isSideUndetermined } from "@/lib/vehicleZones";
import { STRIP_DOWN_CHIP, needsStripDownChip } from "@/lib/findings";
import { addDamageItemAction, getTaxonomyAction, patchDamageItemAction, removeDamageItemAction, saveFittingLinesAction } from "@/app/reports/actions";
import { FittingsChecklist } from "./FittingsChecklist";
import { askedOf, checklistKeys, linesOf, tickedFromAnnex, type TickedLine } from "@/lib/fittings";
import { useFittingSuggestions } from "@/lib/useFittingSuggestions";
import { annexLinesByPart } from "@/lib/annexRows";
import { isCarMapPart, partsToPick } from "@/lib/partsList";
import { addRowGap, nextAddRow, type PartPick, type PickerPreset } from "@/lib/partPicker";
import { checkAdd, type AddCheck } from "@/lib/reviewChecks";
import { prefetchPartsLibrary } from "@/lib/usePartsLibrary";
import { AddCheckDialog } from "./intake/ReviewCheckDialogs";
import { severityClass } from "@/lib/caseFields";
import { ConditionPicker } from "./ConditionPicker";
import { ReviewBadge } from "./ReviewBadge";
import { ReviewConfirmButton, ReviewUndoButton } from "./ReviewConfirmButton";
import type { Review } from "@/lib/review";
import { damageCheckDetail, damageState } from "@/lib/reviewRows";

// "Add part" opens it: its code (with the add-a-new-part form) loads then,
// or once the page has settled, not with the case page (QA-G12 speed).
const PartPicker = lazyPart(
  dynamic(() => import("./PartPicker").then((m) => m.PartPicker), { ssr: false, loading: () => <PartLoading floating /> }),
  () => import("./PartPicker").then((m) => m.PartPicker),
  { floating: true },
);

/** damage_summary.photo_reference is "P01", "P02"... in upload order (see schema.py) */
const photoLabel = (index: number) => `P${String(index + 1).padStart(2, "0")}`;
const photoIndexOf = (ref: string | null | undefined): number => {
  if (!ref) return -1;
  const n = parseInt(ref.replace(/\D/g, ""), 10) - 1;
  return Number.isFinite(n) ? n : -1;
};

interface Props {
  reportId: string;
  /** Signed off, or this account may only look: nothing can be changed. */
  readOnly: boolean;
  damageEntries: DamageSummaryItem[];
  zoneResolutions: (ZoneResolution | null)[];
  highlightedDamageIndex: number | null;
  onHotspotClick: (idx: number, item: DamageSummaryItem) => void;
  photos: string[];
  photoThumbs?: string[];
  onSelectPhoto: (idx: number) => void;
  /** Annex A as saved, for the "3 lines, 2 priced" cell per part. */
  annexAItems: AnnexAPartItem[];
  /** The API's answer to any change (parts + re-synced Annex A + totals). */
  onApplied: (res: DamageItemsResponse) => void;
  /** A row was removed: index-keyed state elsewhere (the highlight) is stale. */
  onRemoved?: (idx: number) => void;
  onGoToAnnexA?: () => void;
  /** The case's field review (contract 7); null once signed off, absent
   * from an older API -- then the table is as it was. While it is there,
   * each row shows its state (AI / Check / You) with [✓], and an edit
   * counts as confirming the part, as in the wizard. */
  review?: Review | null;
  /** Contract 9 (section 7.3): a row's [Evidence] opens the evidence viewer
   * on it (its photos, boxes and the AI's words), its [Map] selects it on the
   * 3D damage map. A page that doesn't pass them shows neither. Both work on
   * a locked case too: they only look. */
  onShowEvidence?: (index: number) => void;
  onShowOnMap?: (index: number) => void;
  /** Step 3B: a new component added from the picker ("+ Add new
   * component"): the page keeps it for "prints as" and the 3D marker. */
  onComponentAdded?: (result: AddComponentResult) => void;
  /** Step 3C: the case's learned components, for an admin's merge note. */
  components?: ComponentsMap | null;
  /** Step 3A: the car, for the part picker's "prints as" (tail gate or
   * boot lid). */
  vehicle?: { make?: string | null; model?: string | null; body_type?: string | null } | null;
  /** Step 3A: an add asked for elsewhere on the page -- the map's "+ Add
   * part here" (a zone) or the photo viewer's "Add part seen here" (the
   * photo, linked). A new nonce opens the part picker with its preset; the
   * pick fills the add row, as "+ Add a part" does. */
  addRequest?: AddRequest | null;
}

export type AddRequest = { nonce: number; title: string; preset: PickerPreset | null; photoLabel: string | null };

/** The AI took this part's side from nearby photos, not its own: worth a
 * look until a person has touched the row. The API clears the flag on any
 * edit; a ticked row is hidden too, because the tick is that look. */
const sideInferred = (item: DamageSummaryItem) => Boolean(item.side_inferred) && !item.human_verified;

/** With field review on, an edit counts as the person checking the part,
 * as in the wizard (ReviewStep setItem) -- except on a row whose side the
 * AI only inferred: a new condition, remark or photo says nothing about
 * the side, and a confirmed row prints LH / RH in Annex A. Such a row
 * stays "Check" until [✓] or a change of the part itself. */
const asConfirmed = (item: DamageSummaryItem, body: DamageItemPatch, partChanged: boolean): DamageItemPatch =>
  item.human_verified || (Boolean(item.side_inferred) && !partChanged) ? body : { ...body, human_verified: true };

/** Tab 1's "Detected parts": the damage_summary as an Annex A-shaped table
 * (Item | Vehicle Parts Description | Condition | Remarks | Photo | Annex A
 * | Verified). What is damaged is decided here; what the report lists and at
 * what price is Annex A's (tab 3), so no price shows here. Every change
 * goes straight to PATCH / POST / DELETE damage-items and the API re-syncs
 * Annex A (priced and typed rows kept). From CaseDamageTab.tsx, 2026-11-04:
 * the OEM number and AI confidence columns went (the firm prints neither).
 * 2026-11-06: Condition is the firm's wording (`condition`, damage_type
 * when an older case has none) and Remarks is set here, because both print
 * on the part's main Annex A line. */
export function DetectedPartsTable({
  reportId,
  readOnly,
  damageEntries,
  zoneResolutions,
  highlightedDamageIndex,
  onHotspotClick,
  photos,
  photoThumbs,
  onSelectPhoto,
  annexAItems,
  onApplied,
  onRemoved,
  onGoToAnnexA,
  review,
  onShowEvidence,
  onShowOnMap,
  vehicle,
  addRequest,
  onComponentAdded,
  components,
}: Props) {
  const router = useRouter();
  const [savingIdx, setSavingIdx] = useState<number | "new" | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Which row has its photo picker open (or "new" for the add row).
  const [pickerFor, setPickerFor] = useState<number | "new" | null>(null);
  const [adding, setAdding] = useState<{
    part: string;
    other_part_name: string;
    condition: string;
    remarks: string;
    photo_reference: string;
    component_key?: string | null;
  } | null>(null);
  // Step 3A: the part picker, open; the photo an add from the photo viewer
  // links ("P07"); `fresh`: a new add (not "Change the part"), which starts
  // the add row afresh (review M5).
  type PickerOpen = { title: string; preset: PickerPreset | null; photoLabel: string | null; fresh: boolean };
  const [ownPicker, setPicker] = useState<PickerOpen | null>(null);
  // An add asked for elsewhere (the map, the photo viewer) is open until
  // it is picked or closed: then its nonce is done.
  const [doneRequest, setDoneRequest] = useState<number | null>(null);
  const request = addRequest && !readOnly && addRequest.nonce !== doneRequest ? addRequest : null;
  const picker: PickerOpen | null =
    ownPicker ?? (request ? { title: request.title, preset: request.preset, photoLabel: request.photoLabel, fresh: true } : null);
  const closePicker = () => {
    setPicker(null);
    if (request) setDoneRequest(request.nonce);
  };
  // The parts library for the picker, fetched as the tab opens (review M2);
  // the picker's own code once the page has settled.
  useEffect(() => {
    if (!readOnly) prefetchPartsLibrary();
    return readOnly ? undefined : afterPageSettles(() => void PartPicker.prefetch());
  }, [readOnly]);
  const addRowRef = useRef<HTMLTableRowElement>(null);
  // A pick fills the add row: bring it into view (it may be far below the
  // map) and put the cursor on what comes next -- the name of an Other
  // still to name, else the Condition (review L1).
  const [revealAdd, setRevealAdd] = useState<{ n: number; focus: "name" | "condition" } | null>(null);
  useEffect(() => {
    const row = addRowRef.current;
    if (!revealAdd || !row) return;
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    const label = revealAdd.focus === "name" ? "Name of the new part" : "New part condition";
    row.querySelector<HTMLElement>(`[aria-label="${label}"]`)?.focus({ preventScroll: true });
  }, [revealAdd]);
  /** A pick: the add row's part, exactly as the old part select set it (a
   * named Other with the name typed in the picker); a new add starts the
   * row afresh with only its photo, "Change the part" keeps the rest. */
  const fillAdd = (pick: PartPick, opts: { photoLabel: string | null; fresh: boolean }) => {
    setAdding((cur) => nextAddRow(cur, pick, opts));
    setRevealAdd((r) => ({ n: (r?.n ?? 0) + 1, focus: pick.part === OTHER_PART && !pick.other_part_name ? "name" : "condition" }));
  };
  // "Rear Bumper is already row 3" / "the other side?" before a pick fills
  // the add row, as the Review step asks (review M1). Its "Yes, add" / "Add
  // anyway" adds the part at once, as the Review step does (N13) -- unless
  // the row still lacks something an add needs (an Other's name): then the
  // row is filled and the cursor put there.
  const [addAsk, setAddAsk] = useState<{ check: NonNullable<AddCheck>; go: () => void } | null>(null);
  const pickToAdd = (pick: PartPick, opts: { photoLabel: string | null; fresh: boolean }) => {
    const check = checkAdd(damageEntries, pick.part, pick.other_part_name);
    if (!check) return fillAdd(pick, opts);
    setAddAsk({
      check,
      go: () => {
        const draft = nextAddRow(adding, pick, opts);
        const gap = addRowGap(draft);
        setAdding(draft);
        if (gap) setRevealAdd((r) => ({ n: (r?.n ?? 0) + 1, focus: gap }));
        else void submitAdd(draft);
      },
    });
  };
  // A condition or remark a row was just set to, kept visible while it
  // saves and after a refusal (so the choice isn't silently snapped back).
  const [conditionDraft, setConditionDraft] = useState<Record<number, string>>({});
  const [remarksDraft, setRemarksDraft] = useState<Record<number, string>>({});

  // The controlled vocabulary: the part select and the firm's condition
  // words. Loaded once; an empty part list just leaves the current values
  // as the only options, and the condition words fall back to the built-in
  // copy (also while loading), so a Condition can always be changed.
  const [taxonomy, setTaxonomy] = useState<Taxonomy | null>(null);
  useEffect(() => {
    let cancelled = false;
    void getTaxonomyAction().then((t) => {
      if (!cancelled) setTaxonomy(t);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  // The car map's names join the list only while the server offers them
  // (lib/partsList.ts); a row holding one shows it either way.
  const parts = useMemo(() => partsToPick(taxonomy), [taxonomy]);
  const words = useMemo(() => conditionWordsOf(taxonomy), [taxonomy]);

  // By the rows' source_part (damageItemSource): a named Other's lines are
  // "Other / Not Listed: <name>", so two Others each count their own.
  const linesByPart = useMemo(
    () =>
      annexLinesByPart(
        annexAItems,
        damageEntries.map(damageItemSource)
      ),
    [annexAItems, damageEntries]
  );
  const verifiedCount = damageEntries.filter((item) => item.human_verified).length;

  // Step 4A (P-S1): "Fittings to renew" under each part. On a filed case
  // the ticked lines ARE the part's fitting lines on Annex A (D4): each
  // change is saved at once (PUT .../fittings/{i}) and Annex A follows.
  const askedParts = useMemo(() => damageEntries.map(askedOf), [damageEntries]);
  const fittingOffers = useFittingSuggestions(reportId, askedParts, !readOnly && damageEntries.length > 0);
  // Review-4a L5: each checklist keyed by its part, not its row number.
  const fitKeys = checklistKeys(damageEntries);
  const tickedByPart = useMemo(
    () => damageEntries.map((item) => tickedFromAnnex(annexAItems, damageItemSource(item))),
    [annexAItems, damageEntries]
  );
  const saveFittings = async (idx: number, next: TickedLine[]): Promise<string | null> => {
    if (readOnly) return null;
    const res = await saveFittingLinesAction(reportId, idx, linesOf(next));
    if ("error" in res) return res.error;
    onApplied(res);
    if (review) router.refresh();
    return null;
  };

  /** Runs one damage-items call and hands its answer to the store. An API
   * from before the widened endpoints answers without the parts: then the
   * page is refreshed instead, so nothing shows a change that didn't stick. */
  const run = async (key: number | "new", call: () => Promise<DamageItemsResponse | { error: string }>): Promise<boolean> => {
    setSavingIdx(key);
    setError(null);
    const res = await call();
    setSavingIdx(null);
    if ("error" in res) {
      setError(res.error);
      return false;
    }
    if (Array.isArray(res.damage_summary)) {
      onApplied(res);
      // The case's review (the header's progress, Annex C's open items)
      // is worked out by the API: fetched again after a change.
      if (review) router.refresh();
    } else router.refresh();
    return true;
  };

  const patch = (idx: number, body: DamageItemPatch) => run(idx, () => patchDamageItemAction(reportId, idx, body));
  /** A person's edit of a row: with field review on, it confirms the part too. */
  const edit = (idx: number, item: DamageSummaryItem, body: DamageItemPatch, partChanged = false) =>
    patch(idx, review ? asConfirmed(item, body, partChanged) : body);

  /** [✓] / undo beside the row's review badge: the Verified tick. */
  const setVerified = (idx: number, verified: boolean) => {
    if (readOnly) return;
    void patch(idx, { human_verified: verified });
  };

  const toggleVerified = (idx: number, item: DamageSummaryItem) => {
    if (readOnly) return;
    void patch(idx, { human_verified: !item.human_verified });
  };

  /** Saves one field of a row, keeping the choice shown while it saves; a
   * refusal leaves it shown beside the error instead of snapping back
   * silently. */
  const saveDrafted = async (
    idx: number,
    value: string,
    saved: string,
    setDraft: (update: (s: Record<number, string>) => Record<number, string>) => void,
    body: DamageItemPatch,
    item: DamageSummaryItem
  ) => {
    if (readOnly) return;
    const dropDraft = () =>
      setDraft((s) => {
        const next = { ...s };
        delete next[idx];
        return next;
      });
    // Back to what is saved (after a refusal, say): nothing to send, only
    // the refused choice to stop showing.
    if (value === saved) return dropDraft();
    setDraft((s) => ({ ...s, [idx]: value }));
    if (await edit(idx, item, body)) dropDraft();
  };

  // The API only accepts the firm's words (400 otherwise), which is all the
  // editor offers. damage_type is left as the AI's category.
  const saveCondition = (idx: number, item: DamageSummaryItem, value: string) =>
    saveDrafted(idx, value, item.condition || "", setConditionDraft, { condition: value }, item);

  const saveRemarks = (idx: number, item: DamageSummaryItem, value: string) =>
    saveDrafted(idx, value, item.remarks || "", setRemarksDraft, { remarks: toDamageRemarks(value) }, item);

  const changePart = (idx: number, item: DamageSummaryItem, part: string) => {
    if (readOnly || part === item.part) return;
    void edit(idx, item, { part }, true);
  };

  /** An Other's name, saved when the field is left. Only the name is sent,
   * so nothing else on the row changes; blank clears it. */
  const saveOtherName = (idx: number, item: DamageSummaryItem, value: string) => {
    const name = cleanPartName(value);
    if (readOnly || name === cleanPartName(item.other_part_name)) return;
    void edit(idx, item, { other_part_name: name });
  };

  const linkPhoto = (idx: number, item: DamageSummaryItem, photoIdx: number | null) => {
    setPickerFor(null);
    if (readOnly) return;
    void edit(idx, item, { photo_reference: photoIdx == null ? null : photoLabel(photoIdx) });
  };

  const remove = async (idx: number, item: DamageSummaryItem) => {
    if (readOnly) return;
    if (!confirm(`Remove "${damagePartLabel(item)}" from the detected parts? Its unpriced Annex A lines go too; priced lines are kept and flagged.`)) return;
    const ok = await run(idx, () => removeDamageItemAction(reportId, idx));
    if (ok) {
      // Index-keyed state would now point at the next row.
      setPickerFor(null);
      setConditionDraft({});
      setRemarksDraft({});
      onRemoved?.(idx);
    }
  };

  /** [Add]: the add row as it is, or `draft` (the add check's "Yes, add"). */
  const submitAdd = async (draft: typeof adding = adding) => {
    if (readOnly || !draft || !draft.part.trim()) return;
    const ok = await run("new", () =>
      // No damage_type: the add row asks for the firm's wording only.
      addDamageItemAction(reportId, {
        part: draft.part.trim(),
        other_part_name: draft.part === OTHER_PART ? cleanPartName(draft.other_part_name) : null,
        // Step 3B: a learned component picked or just added.
        ...(draft.part === OTHER_PART && draft.component_key ? { component_key: draft.component_key } : {}),
        condition: draft.condition || null,
        remarks: toDamageRemarks(draft.remarks),
        photo_reference: draft.photo_reference || null,
      })
    );
    if (ok) setAdding(null);
  };

  /** The photo strip under a row: pick the photo this part is on. */
  const photoPicker = (key: number | "new", current: string | null | undefined, onPick: (photoIdx: number | null) => void) => (
    <tr key={`picker-${key}`} className="detected-photo-picker-row">
      <td colSpan={8}>
        <div className="detected-photo-picker">
          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>Which photo shows this part?</span>
          {photos.map((_, i) => {
            const label = photoLabel(i);
            return (
              <button
                key={label}
                type="button"
                className={`detected-photo-choice ${current === label ? "active" : ""}`}
                onClick={() => onPick(i)}
                title={label}
              >
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={fileUrl(photoThumbs?.[i] || photos[i])} alt={label} loading="lazy" decoding="async" />
                <span>{label}</span>
              </button>
            );
          })}
          {current && (
            <button type="button" className="btn-secondary-modern" style={{ fontSize: 11, padding: "4px 10px" }} onClick={() => onPick(null)}>
              <Link2Off style={{ width: 12, height: 12 }} /> Unlink
            </button>
          )}
          <button type="button" className="btn-secondary-modern" style={{ fontSize: 11, padding: "4px 10px" }} onClick={() => setPickerFor(null)}>
            <X style={{ width: 12, height: 12 }} /> Close
          </button>
        </div>
      </td>
    </tr>
  );

  const annexCell = (part: string) => {
    const n = linesByPart.get(part);
    if (!n) return <span style={{ color: "var(--text-muted)" }}>not linked</span>;
    const lines = `${n.lines} line${n.lines === 1 ? "" : "s"}`;
    const priced = n.priced === 0 ? "unpriced" : n.priced === n.lines ? "all priced" : `${n.priced} priced`;
    return (
      <span style={{ color: n.priced === 0 ? "var(--badge-amber-text)" : "var(--text-secondary)" }}>
        {lines}, {priced}
      </span>
    );
  };

  return (
    <div className="card-glass">
      <div className="card-header">
        <div>
          <div className="card-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <ClipboardCheck style={{ width: 16, height: 16, color: "var(--accent-primary)" }} /> Detected parts ({damageEntries.length})
          </div>
          <div className="card-subtitle">
            {readOnly ? "Locked — reopen the report to change the parts" : "Check each part the AI found: its name, condition, remarks and photo. Tick it when verified."}
          </div>
        </div>
        <span
          className={`chip-severity ${verifiedCount === damageEntries.length && damageEntries.length > 0 ? "minor" : "moderate"}`}
          style={{ fontSize: 10 }}
        >
          {verifiedCount} of {damageEntries.length} {review ? "confirmed" : "verified"}
        </span>
      </div>

      {error && <p style={{ fontSize: 12, color: "var(--danger, #ef4444)", marginTop: 0, marginBottom: 12 }}>{error}</p>}

      {damageEntries.length === 0 && !adding ? (
        <p style={{ fontSize: 13, color: "var(--text-muted)", margin: 0 }}>No parts detected.</p>
      ) : (
        <div className="annex-table-wrapper">
          <table className="damage-table-modern detected-parts-table">
            <thead>
              <tr>
                <th style={{ width: 50 }}>Item</th>
                <th>Vehicle Parts Description</th>
                <th>Condition</th>
                <th>Remarks</th>
                <th>Photo</th>
                <th>Annex A</th>
                <th>{review ? "Review" : "Verified"}</th>
                {!readOnly && <th style={{ width: 36 }} aria-label="Remove part" />}
              </tr>
            </thead>
            <tbody>
              {damageEntries.map((item, idx) => {
                const badgeNumber = zoneResolutions[idx]?.badgeNumber ?? idx + 1;
                const verified = Boolean(item.human_verified);
                const photoIdx = photoIndexOf(item.photo_reference);
                const hasPhoto = photoIdx >= 0 && photoIdx < photos.length;
                const condition = conditionDraft[idx] ?? (item.condition || "");
                const remarks = remarksDraft[idx] ?? (item.remarks || "");
                const inVocabulary = parts.includes(item.part);
                const rows = [
                  <tr
                    key={idx}
                    id={`damage-row-${idx}`}
                    onClick={() => onHotspotClick(idx, item)}
                    style={{
                      background: highlightedDamageIndex === idx ? "var(--bg-hover, rgba(56,189,248,0.08))" : undefined,
                      cursor: "pointer",
                      opacity: savingIdx === idx ? 0.6 : 1,
                    }}
                    title="Click to highlight on the 3D blueprint"
                  >
                    <td>
                      <span
                        className={`hotspot-beacon-3d ${severityClass(item.severity) === "severe" ? "severe-spot" : ""}`}
                        style={{ position: "static", width: 20, height: 20, fontSize: 9, flexShrink: 0, display: "inline-flex" }}
                      >
                        {String(badgeNumber).padStart(2, "0")}
                      </span>
                    </td>
                    {/* stopPropagation throughout: the row itself is a click
                        target (highlights the part on the blueprint), so
                        without this, picking a part or ticking the box would
                        also fire the row's own handler. */}
                    <td onClick={(e) => e.stopPropagation()}>
                      {readOnly ? (
                        <strong>{damagePartLabel(item)}</strong>
                      ) : (
                        <>
                          <select
                            className="detected-part-select"
                            value={item.part}
                            disabled={savingIdx === idx}
                            aria-label={`Part ${badgeNumber}`}
                            onChange={(e) => changePart(idx, item, e.target.value)}
                          >
                            {!inVocabulary && (
                              <option value={item.part}>
                                {isCarMapPart(taxonomy, item.part) ? item.part : `${item.part} (as recorded)`}
                              </option>
                            )}
                            {parts.map((p) => (
                              <option key={p} value={p}>
                                {p}
                              </option>
                            ))}
                          </select>
                          {/* What the Other is: Annex A prints and prices it
                              by this name. Keyed on the saved name, so a save
                              shows the name as the API cleaned it. */}
                          {item.part === OTHER_PART && (
                            <input
                              key={`other-${idx}-${item.other_part_name ?? ""}`}
                              className="detected-part-select"
                              style={{ marginTop: 4, fontWeight: 400 }}
                              defaultValue={item.other_part_name ?? ""}
                              maxLength={MAX_OTHER_NAME}
                              placeholder="Name the part…"
                              disabled={savingIdx === idx}
                              aria-label={`Name of part ${badgeNumber}`}
                              onBlur={(e) => saveOtherName(idx, item, e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter") e.currentTarget.blur();
                              }}
                            />
                          )}
                          {(() => {
                            // Step 3C: an admin merged, renamed or reworded its component.
                            const note = componentNote(item, components, readOnly);
                            return note ? (
                              <ComponentNote
                                note={note}
                                disabled={savingIdx === idx}
                                onUse={() => void edit(idx, item, note.use, Boolean(note.use.part))}
                                onKeep={() => void edit(idx, item, note.keep)}
                              />
                            ) : null;
                          })()}
                        </>
                      )}
                      {/* The AI identified the panel but not which side it
                          was on, so no 3D marker is shown -- guessing a side
                          would invent the one fact it couldn't determine. */}
                      {isSideUndetermined(item.part) && (
                        <span className="chip-severity moderate" style={{ fontSize: 9, marginLeft: 6 }} title="Side not identified from the photo — pick the sided part to place it on the blueprint">
                          set side
                        </span>
                      )}
                      {!review && sideInferred(item) && (
                        <span className="chip-severity moderate" style={{ fontSize: 9, marginLeft: 6 }} title="The AI guessed the side from nearby photos; check it">
                          side inferred
                        </span>
                      )}
                      {/* Contract 10: added from a hidden linked part; the
                          chip goes once a person gives it a condition. */}
                      {needsStripDownChip(item) && (
                        <span
                          className="chip-severity moderate lk-strip-chip"
                          style={{ fontSize: 9, marginLeft: 6 }}
                          title="Added from a hidden linked part: check it once the parts come off, then set its condition"
                        >
                          {STRIP_DOWN_CHIP}
                        </span>
                      )}
                    </td>
                    <td onClick={(e) => e.stopPropagation()}>
                      {readOnly ? (
                        <span>{item.condition || item.damage_type || "—"}</span>
                      ) : (
                        <ConditionPicker
                          className="detected-part-select"
                          style={{ minWidth: 140 }}
                          value={condition}
                          fallback={item.damage_type}
                          words={words}
                          disabled={savingIdx === idx}
                          ariaLabel={`Condition of part ${badgeNumber}`}
                          partName={item.part}
                          onChange={(value) => void saveCondition(idx, item, value)}
                        />
                      )}
                    </td>
                    <td onClick={(e) => e.stopPropagation()}>
                      {readOnly ? (
                        <span>{item.remarks || "—"}</span>
                      ) : (
                        <select
                          className="detected-part-select"
                          style={{ minWidth: 96 }}
                          value={remarks}
                          disabled={savingIdx === idx}
                          aria-label={`Remarks for part ${badgeNumber}`}
                          onChange={(e) => void saveRemarks(idx, item, e.target.value)}
                        >
                          <option value="">—</option>
                          {/* A stored remark outside the two (none should
                              exist) still shows rather than reading blank. */}
                          {remarks && !toDamageRemarks(remarks) && <option value={remarks}>{remarks}</option>}
                          {DAMAGE_REMARKS.map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                        </select>
                      )}
                    </td>
                    <td onClick={(e) => e.stopPropagation()}>
                      <div className="detected-photo-cell">
                        {hasPhoto ? (
                          <button type="button" className="detected-photo-thumb" onClick={() => onSelectPhoto(photoIdx)} title={`Show ${item.photo_reference}`}>
                            {/* Asked for only once on screen and the page interactive (QA-G12-4). */}
                            <LazyThumb src={fileUrl(photoThumbs?.[photoIdx] || photos[photoIdx])} alt={item.photo_reference || ""} />
                            <span>{item.photo_reference}</span>
                          </button>
                        ) : (
                          <span style={{ fontSize: 11, color: "var(--text-muted)", display: "inline-flex", alignItems: "center", gap: 4 }}>
                            <ImageIcon style={{ width: 12, height: 12 }} /> {item.photo_reference ? `${item.photo_reference} (missing)` : "not linked"}
                          </span>
                        )}
                        {!readOnly && (
                          <button
                            type="button"
                            className="detected-link-btn"
                            disabled={savingIdx === idx || photos.length === 0}
                            onClick={() => setPickerFor(pickerFor === idx ? null : idx)}
                          >
                            {hasPhoto ? "Change" : "Link"}
                          </button>
                        )}
                        {onShowEvidence && (
                          <button
                            type="button"
                            className="detected-link-btn"
                            onClick={() => onShowEvidence(idx)}
                            aria-label={`Evidence for part ${badgeNumber}: its photos, boxes and the AI's words`}
                            title="Its photos, boxes and why the AI listed it"
                          >
                            <Eye style={{ width: 11, height: 11, verticalAlign: "-1px" }} /> Evidence
                          </button>
                        )}
                        {onShowOnMap && (
                          <button
                            type="button"
                            className="detected-link-btn"
                            onClick={() => onShowOnMap(idx)}
                            aria-label={`Show part ${badgeNumber} on the 3D map`}
                            title="Select it on the 3D damage map"
                          >
                            <BoxIcon style={{ width: 11, height: 11, verticalAlign: "-1px" }} /> Map
                          </button>
                        )}
                      </div>
                    </td>
                    <td onClick={(e) => e.stopPropagation()} style={{ fontSize: 12, whiteSpace: "nowrap" }}>
                      {annexCell(damageItemSource(item))}
                    </td>
                    <td onClick={(e) => e.stopPropagation()}>
                      {review ? (
                        // Field review: AI / Check (low confidence, side
                        // inferred) / You, and [✓] to confirm or undo.
                        <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
                          <ReviewBadge state={damageState(item)} label={damagePartLabel(item)} detail={damageCheckDetail(item)} />
                          {!readOnly &&
                            (verified ? (
                              <ReviewUndoButton label={damagePartLabel(item)} disabled={savingIdx === idx} onClick={() => setVerified(idx, false)} />
                            ) : (
                              <ReviewConfirmButton
                                label={damagePartLabel(item)}
                                disabled={savingIdx === idx}
                                title="Confirm: you checked this part, its side and condition against the photo"
                                onClick={() => setVerified(idx, true)}
                              />
                            ))}
                        </div>
                      ) : (
                        <button
                          type="button"
                          className={`verify-toggle-modern ${verified ? "verified" : ""}`}
                          onClick={() => toggleVerified(idx, item)}
                          disabled={readOnly || savingIdx === idx}
                          style={{ cursor: readOnly ? "default" : "pointer", border: "none" }}
                          title={readOnly ? "Report is locked" : verified ? "Mark as unverified" : "Mark as verified"}
                        >
                          {verified ? "✓ Verified" : "Pending"}
                        </button>
                      )}
                    </td>
                    {!readOnly && (
                      <td onClick={(e) => e.stopPropagation()} style={{ textAlign: "center" }}>
                        <button
                          type="button"
                          className="annex-row-remove"
                          title="Remove this part"
                          aria-label={`Remove part ${badgeNumber}`}
                          disabled={savingIdx === idx}
                          onClick={() => void remove(idx, item)}
                        >
                          <Trash2 style={{ width: 13, height: 13 }} />
                        </button>
                      </td>
                    )}
                  </tr>,
                ];
                if (item.part && (!readOnly || tickedByPart[idx].length > 0)) {
                  rows.push(
                    <tr key={fitKeys[idx]} className="fit-tr">
                      <td colSpan={readOnly ? 7 : 8}>
                        <FittingsChecklist
                          reportId={reportId}
                          partLabel={damagePartLabel(item)}
                          ticked={tickedByPart[idx]}
                          offers={readOnly ? { lines: [], scope: null } : fittingOffers.byIndex[idx] ?? null}
                          loadError={readOnly ? null : fittingOffers.error}
                          onRetry={fittingOffers.retry}
                          intake={false}
                          readOnly={readOnly}
                          onSave={(next) => saveFittings(idx, next)}
                        />
                      </td>
                    </tr>
                  );
                }
                if (pickerFor === idx && !readOnly) rows.push(photoPicker(idx, item.photo_reference, (p) => linkPhoto(idx, item, p)));
                return rows;
              })}

              {adding && !readOnly && (
                <>
                  <tr key="add-row" ref={addRowRef} style={{ opacity: savingIdx === "new" ? 0.6 : 1 }}>
                    <td>
                      <Plus style={{ width: 14, height: 14, color: "var(--text-muted)" }} />
                    </td>
                    <td>
                      {/* Step 3A: the part picker, where the part select was. */}
                      <button
                        type="button"
                        className={`pp-open pp-open-compact ${adding.part ? "is-set" : ""}`}
                        aria-haspopup="dialog"
                        aria-label={adding.part ? `New part: ${adding.part}. Change it` : "Choose the new part"}
                        onClick={() => setPicker({ title: adding.part ? "Change the part" : "Add a part", preset: null, photoLabel: null, fresh: !adding.part })}
                      >
                        <span>{adding.part || "Choose a part…"}</span>
                        <Search style={{ width: 12, height: 12, flexShrink: 0 }} aria-hidden="true" />
                      </button>
                      {adding.part === OTHER_PART && (
                        <input
                          className="detected-part-select"
                          style={{ marginTop: 4, fontWeight: 400 }}
                          value={adding.other_part_name}
                          maxLength={MAX_OTHER_NAME}
                          placeholder="Name the part…"
                          aria-label="Name of the new part"
                          // A new name is another part: a learned component's key goes (3B).
                          onChange={(e) => setAdding({ ...adding, other_part_name: e.target.value, component_key: null })}
                        />
                      )}
                    </td>
                    <td>
                      <ConditionPicker
                        className="detected-part-select"
                        style={{ minWidth: 140 }}
                        value={adding.condition}
                        words={words}
                        placeholder="Condition…"
                        ariaLabel="New part condition"
                        partName={adding.part || undefined}
                        onChange={(value) => setAdding({ ...adding, condition: value })}
                      />
                    </td>
                    <td>
                      <select
                        className="detected-part-select"
                        style={{ minWidth: 96 }}
                        value={adding.remarks}
                        aria-label="New part remarks"
                        onChange={(e) => setAdding({ ...adding, remarks: e.target.value })}
                      >
                        <option value="">—</option>
                        {DAMAGE_REMARKS.map((r) => (
                          <option key={r} value={r}>
                            {r}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <div className="detected-photo-cell">
                        <span style={{ fontSize: 11, color: adding.photo_reference ? "var(--text-primary)" : "var(--text-muted)" }}>
                          {adding.photo_reference || "not linked"}
                        </span>
                        <button type="button" className="detected-link-btn" disabled={photos.length === 0} onClick={() => setPickerFor(pickerFor === "new" ? null : "new")}>
                          {adding.photo_reference ? "Change" : "Link"}
                        </button>
                      </div>
                    </td>
                    <td style={{ fontSize: 12, color: "var(--text-muted)" }}>added after saving</td>
                    <td colSpan={2}>
                      <div style={{ display: "flex", gap: 6 }}>
                        <button type="button" className="btn-primary-modern" style={{ fontSize: 11, padding: "5px 12px" }} disabled={!adding.part || savingIdx === "new"} onClick={() => void submitAdd()}>
                          {savingIdx === "new" ? "Adding…" : "Add"}
                        </button>
                        <button type="button" className="btn-secondary-modern" style={{ fontSize: 11, padding: "5px 12px" }} onClick={() => setAdding(null)}>
                          Cancel
                        </button>
                      </div>
                    </td>
                  </tr>
                  {pickerFor === "new" &&
                    photoPicker("new", adding.photo_reference || null, (p) => {
                      setPickerFor(null);
                      setAdding({ ...adding, photo_reference: p == null ? "" : photoLabel(p) });
                    })}
                </>
              )}
            </tbody>
          </table>
        </div>
      )}

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginTop: 12 }}>
        {!readOnly && !adding ? (
          <button
            type="button"
            className="btn-secondary-modern"
            style={{ fontSize: 11, padding: "6px 12px" }}
            aria-haspopup="dialog"
            onClick={() => setPicker({ title: "Add a part", preset: null, photoLabel: null, fresh: true })}
          >
            <Plus style={{ width: 13, height: 13 }} /> Add a part
          </button>
        ) : (
          <span />
        )}
        <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
          These parts are listed in Annex A.{" "}
          {onGoToAnnexA ? (
            <button type="button" className="link-button" onClick={onGoToAnnexA}>
              Price them in 3 Annex A →
            </button>
          ) : (
            "Price them in 3 Annex A."
          )}
        </span>
      </div>

      {picker && !readOnly && (
        <PartPicker
          title={picker.photoLabel ? `${picker.title} (${picker.photoLabel})` : picker.title}
          taxonomy={taxonomy}
          vehicle={vehicle}
          preset={picker.preset}
          listed={damageEntries}
          addNew={{
            reportId,
            surface: "case",
            onAdded: (res: AddComponentResult) => {
              onComponentAdded?.(res);
              // A small fitting went on Annex A under its part (D4).
              if (res.annex_a)
                onApplied({ damage_summary: damageEntries, annex_a: res.annex_a as AnnexAInfo, annex_c: res.annex_c as AnnexCInfo });
            },
          }}
          onPick={(pick) => {
            const { photoLabel, fresh } = picker;
            closePicker();
            pickToAdd(pick, { photoLabel, fresh });
          }}
          onClose={closePicker}
        />
      )}

      {addAsk && (
        <AddCheckDialog
          check={addAsk.check}
          onAdd={() => {
            const { go } = addAsk;
            setAddAsk(null);
            go();
          }}
          onGoTo={(index) => {
            setAddAsk(null);
            const item = damageEntries[index];
            if (item) onHotspotClick(index, item);
            document.getElementById(`damage-row-${index}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
          }}
          onCancel={() => setAddAsk(null)}
        />
      )}
    </div>
  );
}
