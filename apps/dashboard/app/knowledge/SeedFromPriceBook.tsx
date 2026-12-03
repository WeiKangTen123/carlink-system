"use client";

import { useState } from "react";
import { KIND_CHOICES } from "@/lib/addComponent";
import {
  aliasChoices,
  canTick,
  decidedLine,
  doneLine,
  effectiveAliases,
  groupLine,
  hatchShown,
  initialChoice,
  printsAsShown,
  renamed,
  seedRequest,
  tickAllChoice,
  type SeedChoice,
  type SeedGroup,
  type SeedItem,
  type SeedPick,
  type SeedView,
} from "@/lib/seedLibrary";
import { getSeedViewAction, seedGroupAction } from "./componentQueueActions";

const kindLabel = (kind: string) => KIND_CHOICES.find((k) => k.key === kind)?.label ?? kind;

/** Knowledge > New components > "Seed from the price book" (admins only:
 * it lives in the admins' tab and the API refuses anyone else; step 3D):
 * the imported reports' wordings grouped by main part (one item per part:
 * singular and plural folded). The admin unticks or edits an item, then
 * approves the group's ticked ones in one click: each becomes a library
 * part (source "seed", in staff's search only -- the price book's wordings
 * never reach a plain account or a self-signup, review-3d H1), one library
 * version each, undone by "Roll back to here" under Versions. Seeds are
 * never counted as evidence and no price changes. Nothing here reaches the
 * AI. */
export function SeedFromPriceBook({ busy: queueBusy, onSeeded }: { busy: boolean; onSeeded: () => void }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<SeedView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The group just approved stays open when its card is drawn again.
  const [lastGroup, setLastGroup] = useState<string | null>(null);

  const load = async () => {
    setBusy(true);
    const res = await getSeedViewAction();
    setBusy(false);
    if ("error" in res) setError(res.error);
    else {
      setView(res);
      setError(null);
    }
  };

  const approve = async (group: string, items: SeedPick[]) => {
    setBusy(true);
    const res = await seedGroupAction(group, items);
    setBusy(false);
    if ("error" in res) setError(res.error);
    else {
      setView(res);
      setError(null);
      setLastGroup(group);
      onSeeded();
    }
  };

  return (
    <section className="card-glass">
      <div className="cq-head">
        <div>
          <h4 className="cq-section">Seed from the price book</h4>
          <p className="intake-muted">
            The part wordings of the price book&apos;s imported reports, grouped by main part, to start the library with: one item per part
            (singular and plural, or two spellings that tidy alike, are one item, the other its other name). Untick or edit an item, then
            approve a group: each ticked item becomes a library part marked &quot;seed&quot;, in staff&apos;s search only (admins, see-all and
            sign-off accounts: like the price book, never plain accounts or self-signups). Seeds never
            count as evidence that a part is common, and no price changes. Undo with &quot;Roll back to here&quot; under Versions. To take
            one seed out later, Retire it under &quot;In the library&quot;. A wording removed for privacy is never offered again.
          </p>
        </div>
        <button
          type="button"
          className="btn-secondary-modern"
          disabled={busy}
          onClick={() => {
            if (!open && !view) void load();
            setOpen((o) => !o);
          }}
        >
          {open ? "Close" : "Open"}
        </button>
      </div>
      {open && error && (
        <p className="ac-problem" role="alert">
          {error}
        </p>
      )}
      {open && !view && !error && <p className="intake-muted">Loading the price book&apos;s wordings…</p>}
      {open && view && (
        <>
          {view.decided && (
            <p className="intake-muted" role="status">
              {decidedLine(view.decided)}
            </p>
          )}
          <p className="intake-muted">
            From {view.reports} imported report{view.reports === 1 ? "" : "s"}: {groupLine(view.counts)}.
          </p>
          {!view.groups.length && <p className="intake-muted">The price book has no wordings to seed.</p>}
          {view.groups.map((g) => (
            <SeedGroupCard
              key={`${g.key}:${g.counts.new}:${g.counts.seeded}:${g.counts.removed ?? 0}`}
              group={g}
              startOpen={g.key === lastGroup}
              busy={busy || queueBusy}
              onApprove={(items) => void approve(g.key, items)}
            />
          ))}
        </>
      )}
    </section>
  );
}

function SeedGroupCard({
  group,
  startOpen,
  busy,
  onApprove,
}: {
  group: SeedGroup;
  startOpen: boolean;
  busy: boolean;
  onApprove: (items: SeedPick[]) => void;
}) {
  const fresh = group.items.filter((i) => i.state === "new");
  const done = group.items.filter((i) => i.state !== "new");
  const [choices, setChoices] = useState<Record<string, SeedChoice>>(() => Object.fromEntries(fresh.map((i) => [i.id, initialChoice(i)])));
  // An item the page didn't have yet starts as the API offers it.
  const choiceOf = (c: Record<string, SeedChoice>, item: SeedItem) => c[item.id] ?? initialChoice(item);
  const change = (item: SeedItem, patch: Partial<SeedChoice>) => setChoices((c) => ({ ...c, [item.id]: { ...choiceOf(c, item), ...patch } }));
  // Tick all skips a wording a retired part has (review-3d L3): tick it by hand.
  const tickAll = (on: boolean) => setChoices((c) => Object.fromEntries(fresh.map((i) => [i.id, tickAllChoice(i, choiceOf(c, i), on)])));
  const request = seedRequest(group, Object.fromEntries(fresh.map((i) => [i.id, choiceOf(choices, i)])));
  const n = request.items.length;
  return (
    <details className="cq-group" open={startOpen}>
      <summary>
        <strong>{group.name}</strong> <span className="intake-muted">· {groupLine(group.counts)}</span>
      </summary>
      {fresh.map((item) => (
        <SeedItemRow key={item.id} item={item} choice={choiceOf(choices, item)} busy={busy} onChange={(patch) => change(item, patch)} />
      ))}
      {fresh.length > 0 && (
        <div className="cq-actions">
          <button type="button" className="btn-primary-modern" disabled={busy || !n} onClick={() => onApprove(request.items)}>
            Approve the {n} ticked
          </button>
          <button type="button" className="intake-link" disabled={busy} onClick={() => tickAll(true)}>
            Tick all
          </button>
          <button type="button" className="intake-link" disabled={busy} onClick={() => tickAll(false)}>
            Untick all
          </button>
        </div>
      )}
      {done.length > 0 && (
        <ul className="cq-list">
          {done.map((item) => (
            <li key={item.id} className="intake-muted">
              {doneLine(item)}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

function SeedItemRow({
  item,
  choice,
  busy,
  onChange,
}: {
  item: SeedItem;
  choice: SeedChoice;
  busy: boolean;
  onChange: (patch: Partial<SeedChoice>) => void;
}) {
  const [editing, setEditing] = useState(false);
  const tickable = canTick(item, choice);
  const options = aliasChoices(item, choice.name);
  const kept = effectiveAliases(item, choice);
  const prints = printsAsShown(item, choice);
  return (
    <div className="cq-card">
      <div className="cq-card-main">
        <label className="ac-check">
          <input
            type="checkbox"
            checked={choice.ticked && tickable}
            disabled={busy || !tickable}
            onChange={(e) => onChange({ ticked: e.target.checked })}
          />{" "}
          <strong>{choice.name.trim() || item.name}</strong>
        </label>
        <span className="intake-muted">
          {" "}
          · {kindLabel(choice.kind)} · {choice.side_rule === "sided" ? "LH / RH" : "no side"} · prints &quot;{prints || "(from the name)"}
          &quot; · in {item.reports} report{item.reports === 1 ? "" : "s"}
        </span>{" "}
        <button type="button" className="intake-link" disabled={busy} onClick={() => setEditing((e) => !e)}>
          {editing ? "Close" : "Edit"}
        </button>
      </div>
      {item.problem && (
        <p className="cq-note">
          {item.problem} {tickable ? "Renamed: the check runs again when you approve." : "Rename it to tick it."}
        </p>
      )}
      {item.retired && (
        <p className="cq-note">
          A retired part has this wording (&quot;{item.retired}&quot;), so it isn&apos;t ticked. Tick it only to add it again as a new part.
        </p>
      )}
      {item.waiting > 0 && (
        <p className="cq-note">
          {item.waiting} waiting in the queue with this wording: approving this doesn&apos;t decide {item.waiting === 1 ? "it" : "them"} (merge{" "}
          {item.waiting === 1 ? "it" : "them"} into this part after).
        </p>
      )}
      {options.length > 0 && (
        <div className="cq-alias-form">
          <span className="intake-muted">Other names:</span>
          {options.map((o) => (
            <label key={o.text} className="ac-check">
              <input
                type="checkbox"
                checked={kept.includes(o.text)}
                disabled={busy || Boolean(o.problem)}
                onChange={(e) => onChange({ aliases: e.target.checked ? [...kept, o.text] : kept.filter((t) => t !== o.text) })}
              />{" "}
              &quot;{o.text}&quot; <span className="intake-muted">({o.problem ?? o.why})</span>
            </label>
          ))}
          {renamed(item, choice) && choice.aliases === null && <span className="intake-muted">Renamed: none kept unless you tick it.</span>}
        </div>
      )}
      {editing && (
        <div className="cq-edit">
          <label>
            Name <input className="ac-input" value={choice.name} disabled={busy} onChange={(e) => onChange({ name: e.target.value })} />
          </label>
          <label>
            Prints as{" "}
            <input
              className="ac-input"
              value={prints}
              placeholder="(worked out from the name)"
              disabled={busy}
              onChange={(e) => onChange({ prints_as: e.target.value })}
            />
          </label>
          <label>
            Tail-gate cars{" "}
            <input
              className="ac-input"
              value={hatchShown(item, choice)}
              placeholder="(worked out)"
              disabled={busy}
              onChange={(e) => onChange({ prints_as_hatch: e.target.value })}
            />
          </label>
          <label>
            Kind{" "}
            <select value={choice.kind} disabled={busy} onChange={(e) => onChange({ kind: e.target.value })}>
              {KIND_CHOICES.map((k) => (
                <option key={k.key} value={k.key}>
                  {k.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Sides{" "}
            <select value={choice.side_rule} disabled={busy} onChange={(e) => onChange({ side_rule: e.target.value as "sided" | "none" })}>
              <option value="sided">LH and RH</option>
              <option value="none">No side</option>
            </select>
          </label>
          <p className="intake-muted">The main part is the group&apos;s; change it after under &quot;In the library&quot; (Edit fields).</p>
        </div>
      )}
    </div>
  );
}
