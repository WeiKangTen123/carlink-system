"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { KIND_CHOICES, zoneChoices } from "@/lib/addComponent";
import {
  type CopyGroup,
  STATUS_LABELS,
  actionsFor,
  canRollBackTo,
  caseLine,
  decisionLabel,
  groupedPending,
  hiddenFromSeeding,
  isSeed,
  mergeTargets,
  versionLabel,
  type ComponentQueue,
  type QueueAction,
  type QueueComponent,
} from "@/lib/componentQueue";
import { zoneLabel } from "@/lib/vehicleZones";
import {
  addComponentAliasAction,
  clearCopiesAction,
  decideComponentAction,
  getComponentQueueAction,
  redactAliasAction,
  redactComponentAction,
  removeComponentAliasAction,
  rollbackLibraryAction,
} from "./componentQueueActions";
import { SeedFromPriceBook } from "./SeedFromPriceBook";

/** Knowledge > New components (admins only; L-library-cycle.md B.6, D.3;
 * step 3C): the components people added, waiting for a decision, with
 * where each is used; the library's learned parts; other names; and the
 * versions, each one a "roll back to here". Every button is one decision:
 * a new library version and a history entry (app/parts/component_queue.py).
 * Nothing here reaches the AI. */
export function ComponentQueueTab() {
  const [queue, setQueue] = useState<ComponentQueue | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const res = await getComponentQueueAction();
    if ("error" in res) setError(res.error);
    else {
      setQueue(res);
      setError(null);
    }
  }, []);
  useEffect(() => {
    void getComponentQueueAction().then((res) => {
      if ("error" in res) setError(res.error);
      else setQueue(res);
    });
  }, []);

  /** One decision; the answer is the queue as it now is. */
  const run = async (step: () => Promise<ComponentQueue | { error: string }>) => {
    setBusy(true);
    const res = await step();
    setBusy(false);
    if ("error" in res) setError(res.error);
    else {
      setQueue(res);
      setError(null);
    }
  };

  if (!queue) return <div className="card-glass">{error ? <p className="ac-problem">{error}</p> : <p className="intake-muted">Loading the queue…</p>}</div>;
  const groups = groupedPending(queue);
  const decided = typeof queue.decided === "object" ? queue.decided : null;
  const active = queue.aliases.filter((a) => a.active);
  const seeded = queue.approved.filter(isSeed);
  const added = queue.approved.filter((c) => !isSeed(c));
  const card = (c: QueueComponent) => (
    <ComponentCard
      key={c.key}
      c={c}
      queue={queue}
      busy={busy}
      onDecide={(action, body) => run(() => decideComponentAction(c.key, action, body))}
      onRedact={(texts) => run(() => redactComponentAction(c.key, texts))}
    />
  );

  return (
    <div className="cq">
      <div className="card-glass cq-head">
        <div>
          <h3 className="cq-title">New components</h3>
          <p className="intake-muted">
            Library version {queue.version}. {queue.pending.length} waiting. Approved ones are in everyone&apos;s search; none of them ever reaches the AI.
          </p>
        </div>
        <button type="button" className="btn-secondary-modern" onClick={() => void load()} disabled={busy}>
          <RefreshCw style={{ width: 14, height: 14 }} /> Reload
        </button>
      </div>
      {error && (
        <p className="ac-problem" role="alert">
          {error}
        </p>
      )}
      {decided && (
        <p className="intake-muted" role="status">
          Rolled back: {decided.changed} change{decided.changed === 1 ? "" : "s"} undone.
          {decided.skipped ? ` ${decided.skipped} couldn't be put back: they went with a deleted case (personal data is never restored).` : ""}
        </p>
      )}

      {(queue.removed ?? []).length > 0 && (
        <section className="card-glass">
          <h4 className="cq-section">Removed for privacy: still printed on these cases</h4>
          <p className="intake-muted">
            These cases saved the text before it was removed and still print it on that row. Open each one and rename the row (signed-off
            cases need reopening first; nothing is changed for you). A part removed whole is listed even with no case.
          </p>
          <ul className="cq-list">
            {(queue.removed ?? []).map((c) => (
              <li key={c.key}>
                {c.key} · {STATUS_LABELS[c.status] ?? c.status}:{" "}
                {!c.cases.length && <span className="intake-muted">no case prints it</span>}
                {c.cases.map((k, i) => (
                  <span key={k.id}>
                    {i ? ", " : ""}
                    <Link href={k.draft ? `/intake/${k.id}` : `/reports/${k.id}`}>{caseLine(k)}</Link>
                  </span>
                ))}
              </li>
            ))}
          </ul>
        </section>
      )}

      {(queue.copies ?? []).map((g) => (
        <CopiesList key={g.version} group={g} busy={busy} onClear={(ids) => void run(() => clearCopiesAction(g.version, ids))} />
      ))}

      <section className="card-glass">
        <h4 className="cq-section">Waiting</h4>
        {!groups.length && <p className="intake-muted">Nothing waiting.</p>}
        {groups.map((group) => (
          <div key={group[0].key} className={group.length > 1 ? "cq-group" : undefined}>
            {group.length > 1 && <p className="intake-muted">{group.length} with the same wording</p>}
            {group.map((c) => (
              <ComponentCard
                key={c.key}
                c={c}
                queue={queue}
                busy={busy}
                onDecide={(action, body) => run(() => decideComponentAction(c.key, action, body))}
                onRedact={(texts) => run(() => redactComponentAction(c.key, texts))}
              />
            ))}
          </div>
        ))}
      </section>

      <section className="card-glass">
        <h4 className="cq-section">In the library (approved)</h4>
        {!queue.approved.length && <p className="intake-muted">None yet.</p>}
        {added.map(card)}
        {seeded.length > 0 && (
          <details className="cq-group">
            <summary>
              Seeded from the price book ({seeded.length}) <span className="intake-muted">· never counted as evidence</span>
            </summary>
            {seeded.map(card)}
          </details>
        )}
      </section>

      <SeedFromPriceBook busy={busy} onSeeded={() => void load()} />

      <section className="card-glass">
        <h4 className="cq-section">Other names</h4>
        <AliasForm queue={queue} busy={busy} onAdd={(target, text, kind) => run(() => addComponentAliasAction(target, text, kind))} />
        {!active.length && <p className="intake-muted">None yet.</p>}
        <ul className="cq-list">
          {active.map((a) => (
            <li key={a.id}>
              &quot;{a.text}&quot; → {a.target ?? a.target_key} <span className="intake-muted">({a.kind})</span>{" "}
              <button type="button" className="intake-link" disabled={busy} onClick={() => void run(() => removeComponentAliasAction(a.id))}>
                Remove
              </button>{" "}
              <button
                type="button"
                className="intake-link"
                disabled={busy}
                onClick={() => {
                  if (
                    window.confirm(
                      `Remove the other name "${a.text}" for privacy? Its text becomes "[removed]" for good (no rollback brings it back), ` +
                        "with the part's other names worded the same (and the parts merged under them). " +
                        (a.kind === "merged"
                          ? "It came from merging another part: that part goes too (its own cases count as this name's cases); the cases of the part it was merged into are only listed, never changed. "
                          : "") +
                        (a.kind === "wording"
                          ? SEED_KEEPS_PRICES +
                            " A part merged into the seed under the same wording goes too; in that part's own cases only what is exactly this text is cleared."
                          : PRIVACY_CLEARED)
                    )
                  )
                    void run(() => redactAliasAction(a.id));
                }}
              >
                Remove for privacy
              </button>
            </li>
          ))}
        </ul>
      </section>

      {queue.others.length > 0 && (
        <section className="card-glass">
          <h4 className="cq-section">Merged, rejected and retired</h4>
          <ul className="cq-list">
            {queue.others.map((c) => (
              <li key={c.key}>
                {c.name} · {STATUS_LABELS[c.status] ?? c.status}
                {c.merged_into ? ` into ${c.merged_into.name}` : ""} · on {c.uses} case{c.uses === 1 ? "" : "s"}{" "}
                {(c.privacy_texts ?? []).length > 0 && (
                  <RedactButton c={c} busy={busy} onRedact={(texts) => void run(() => redactComponentAction(c.key, texts))} />
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card-glass">
        <h4 className="cq-section">Versions</h4>
        <p className="intake-muted">
          Rolling back puts every component and other name as it was at that version, by new decisions: nothing is deleted, and cases keep what they printed.
          One click of the price-book seeding&apos;s Approve, or one rollback, is one line (its versions a–b): &quot;Roll back to here&quot; on the line
          below it undoes it whole.
        </p>
        <table className="cq-versions">
          <thead>
            <tr>
              <th>Version</th>
              <th>Decision</th>
              <th>Component</th>
              <th>By</th>
              <th>When</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {queue.decisions.map((d) => (
              <tr key={d.version}>
                <td>{versionLabel(d)}</td>
                <td>{decisionLabel(d)}</td>
                <td>{(d.count ?? 1) > 1 ? "—" : (d.component ?? d.component_key)}</td>
                <td>{d.by ?? "—"}</td>
                <td>{d.at ? new Date(d.at + "Z").toLocaleString() : ""}</td>
                <td>
                  {canRollBackTo(d, queue.version) && (
                    <button
                      type="button"
                      className="intake-link"
                      disabled={busy}
                      onClick={() => {
                        if (window.confirm(`Roll the library back to version ${d.version}? Every later decision is undone by a new one.`))
                          void run(() => rollbackLibraryAction(d.version, queue.admin_version ?? queue.version));
                      }}
                    >
                      Roll back to here
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}

/** Review-3c M5: every text the component had becomes "[removed]" for
 * good; asked first. */

/** Review-3d M3: what a removal for privacy of a part seeded from the price
 * book does instead -- its texts are the price book's own wordings, so
 * nothing is cleared by itself (app/parts/component_queue.py _candidates). */
const SEED_KEEPS_PRICES =
  "Nothing is removed automatically: a seed's texts are the price book's own wordings, so even in the cases that use it every remembered price, learned price-book line, part observation, AI accuracy note and history entry worded so is only listed, for you to choose. To take a seed out of the library, Retire it instead.";

/** What a removal for privacy clears besides the library's own texts, said
 * exactly (review-3c-collateral L3). */
const PRIVACY_CLEARED =
  "Removed automatically: in the cases that used this part itself, only what is exactly a text you chose to remove (any case, spacing or punctuation) -- a learned price-book line or a price last set there, a part observation or an AI accuracy note worded so, and that phrase in their history entries. " +
  "Elsewhere -- the cases of parts merged into it included -- and for texts only taken along (a removed part's other names, a merged part's texts), we list exact copies for you to choose; nothing else is touched.";

/** Review-3c-collateral-2: a removal's exact copies elsewhere, each to
 * tick; nothing is ticked for the admin. */
function CopiesList({ group, busy, onClear }: { group: CopyGroup; busy: boolean; onClear: (ids: number[]) => void }) {
  const [ticked, setTicked] = useState<number[]>([]);
  const toggle = (id: number, on: boolean) => setTicked((t) => (on ? [...t, id] : t.filter((x) => x !== id)));
  const rest = group.items.length - ticked.length;
  return (
    <section className="card-glass">
      <h4 className="cq-section">Copies found elsewhere (version {group.version})</h4>
      <p className="intake-muted">
        The removed text, worded exactly so, in other cases, prices and history. Nothing here was changed. Tick the ones that are the same
        personal data; the others stay as they are.
        {group.gone ? ` ${group.gone} changed or went since: they are not touched.` : ""}
      </p>
      {!group.items.length && <p className="intake-muted">None left to choose.</p>}
      <ul className="cq-list">
        {group.items.map((i) => (
          <li key={i.id}>
            <label className="ac-check">
              <input type="checkbox" checked={ticked.includes(i.id)} disabled={busy} onChange={(e) => toggle(i.id, e.target.checked)} />{" "}
              &quot;{i.text}&quot; <span className="intake-muted">· {i.where}</span>
            </label>{" "}
            {i.case_id && (
              <Link href={i.draft ? `/intake/${i.case_id}` : `/reports/${i.case_id}`}>{i.our_ref || "open the case"}</Link>
            )}
          </li>
        ))}
      </ul>
      <button
        type="button"
        className="btn-secondary-modern"
        disabled={busy}
        onClick={() => {
          const n = ticked.length;
          if (
            window.confirm(
              `Clear the ${n} ticked cop${n === 1 ? "y" : "ies"} for good? This can't be undone. ` +
                `The ${rest} not ticked stay as they are, and this list closes.`
            )
          )
            onClear(ticked);
        }}
      >
        Clear selected
      </button>
    </section>
  );
}

/** "Remove for privacy" (owner, 3 Dec 2026): the admin ticks which of
 * the part's texts hold personal data -- at least one, none ticked for them.
 * Only those become "[removed]"; the part leaves search for good. */
function RedactButton({ c, busy, onRedact }: { c: QueueComponent; busy: boolean; onRedact: (texts: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [ticked, setTicked] = useState<string[]>([]);
  const texts = c.privacy_texts ?? [];
  if (!open)
    return (
      <button type="button" className="intake-link" disabled={busy} onClick={() => setOpen(true)}>
        Remove for privacy
      </button>
    );
  return (
    <fieldset className="cq-edit">
      <legend>Remove &quot;{c.name}&quot; for privacy: tick the texts that hold personal data</legend>
      {texts.map((t) => (
        <label key={t.text} className="ac-check">
          <input
            type="checkbox"
            checked={ticked.includes(t.text)}
            disabled={busy}
            onChange={(e) => setTicked((x) => (e.target.checked ? [...x, t.text] : x.filter((y) => y !== t.text)))}
          />{" "}
          &quot;{t.text}&quot; <span className="intake-muted">({t.kind})</span>
          {(c.book_texts ?? []).includes(t.text) && (
            <span className="intake-muted"> · a price-book wording: removing it also hides it from &quot;Seed from the price book&quot; for good</span>
          )}
        </label>
      ))}
      <p className="intake-muted">
        The ticked texts become &quot;[removed]&quot; for good (a ticked merged part goes whole); the others stay as they are. Either way the
        part leaves search and can&apos;t be approved, merged or edited back.
      </p>
      <button
        type="button"
        className="btn-secondary-modern"
        disabled={busy || !ticked.length}
        onClick={() => {
          if (
            window.confirm(
              `Remove "${c.name}" for privacy, with ${ticked.length} text${ticked.length === 1 ? "" : "s"} ticked? It leaves search for good; the ticked texts become "[removed]", the others stay. ` +
                "The parts merged into it: their cases and texts are only listed for you, not changed. " +
                (isSeed(c) ? SEED_KEEPS_PRICES : PRIVACY_CLEARED) +
                " Not changed: the reports of cases that saved it -- they keep printing the name they saved until someone edits that row (listed afterwards; signed-off ones need reopening)."
            )
          )
            onRedact(ticked);
        }}
      >
        Remove the ticked texts for privacy
      </button>{" "}
      <button type="button" className="intake-link" disabled={busy} onClick={() => setOpen(false)}>
        Cancel
      </button>
    </fieldset>
  );
}

function ComponentCard({
  c,
  queue,
  busy,
  onDecide,
  onRedact,
}: {
  c: QueueComponent;
  queue: ComponentQueue;
  busy: boolean;
  onDecide: (action: QueueAction, body?: Record<string, unknown>) => void;
  onRedact: (texts: string[]) => void;
}) {
  const [into, setInto] = useState("");
  const [editing, setEditing] = useState(false);
  const zones = [...new Set(Object.values(c.zones || {}).filter(Boolean) as string[])];
  const actions = actionsFor(c.status);
  return (
    <div className="cq-card">
      <div className="cq-card-main">
        <strong>{c.name}</strong> <span className="intake-chip">{STATUS_LABELS[c.status] ?? c.status}</span>
        {isSeed(c) && (
          <>
            {" "}
            <span className="intake-chip" title="Seeded from the price book by an admin: never counted as evidence that a part is common">
              seed
            </span>
          </>
        )}
        <span className="intake-muted">
          {" "}
          {c.kind} · {c.side_rule === "sided" ? "LH / RH" : "no side"} · {c.area ?? "no area"} · {zones.length ? zones.map(zoneLabel).join(", ") : "no panel"}
        </span>
      </div>
      <div className="intake-muted">
        Prints &quot;{c.firm_wording}&quot;{c.firm_wording_hatch ? `, tail-gate cars "${c.firm_wording_hatch}"` : ""}
        {c.parent_key ? ` · under ${queue.core.find((p) => p.key === c.parent_key)?.name ?? c.parent_key}` : ""}
      </div>
      <div className="intake-muted">
        On {c.uses} case{c.uses === 1 ? "" : "s"} ({c.people} {c.people === 1 ? "person" : "people"}
        {c.makes.length ? `, ${c.makes.join(", ")}` : ""}) · {isSeed(c) ? "seeded from the price book by" : "added by"} {c.maker ?? "someone"}
        {c.maker && !c.maker_staff && !isSeed(c) ? " (not staff: a self-signup)" : ""}
        {c.close ? ` · close to "${c.close.name}"` : ""}
      </div>
      {c.cases.length > 0 && (
        <ul className="cq-cases">
          {c.cases.map((k) => (
            <li key={k.id}>
              <Link href={k.draft ? `/intake/${k.id}` : `/reports/${k.id}`}>{caseLine(k)}</Link>
            </li>
          ))}
        </ul>
      )}
      <div className="cq-actions">
        {actions.includes("approve") && (
          <button type="button" className="btn-primary-modern" disabled={busy} onClick={() => onDecide("approve")}>
            Approve as new
          </button>
        )}
        {actions.includes("merge") && (
          <span className="cq-merge">
            <select aria-label={`Merge ${c.name} into`} value={into} onChange={(e) => setInto(e.target.value)}>
              <option value="">Merge into…</option>
              {mergeTargets(queue, c.key).map((t) => (
                <option key={t.key} value={t.key}>
                  {t.name}
                </option>
              ))}
            </select>
            <button type="button" className="btn-secondary-modern" disabled={busy || !into} onClick={() => onDecide("merge", { into })}>
              Merge
            </button>
          </span>
        )}
        {actions.includes("edit") && (
          <button type="button" className="btn-secondary-modern" disabled={busy} onClick={() => setEditing((e) => !e)}>
            {editing ? "Close" : "Edit fields"}
          </button>
        )}
        {actions.includes("reject") && (
          <button type="button" className="btn-secondary-modern" disabled={busy} onClick={() => onDecide("reject")}>
            Reject: one-off
          </button>
        )}
        {actions.includes("retire") && (
          <button type="button" className="btn-secondary-modern" disabled={busy} onClick={() => onDecide("retire")}>
            Retire
          </button>
        )}
        {(c.privacy_texts ?? []).length > 0 && <RedactButton c={c} busy={busy} onRedact={onRedact} />}
      </div>
      {isSeed(c) && c.status === "approved" && (
        <p className="cq-note">
          To take a seed out of the library, Retire it. &quot;Remove for privacy&quot; is only for a wording that holds personal data: it clears nothing
          by itself (prices and price-book lines are listed for you).
        </p>
      )}
      {editing && (
        <EditForm
          c={c}
          queue={queue}
          busy={busy}
          onSave={(fields) => {
            onDecide("edit", fields);
            setEditing(false);
          }}
        />
      )}
    </div>
  );
}

function EditForm({ c, queue, busy, onSave }: { c: QueueComponent; queue: ComponentQueue; busy: boolean; onSave: (fields: Record<string, unknown>) => void }) {
  const firstZone = Object.values(c.zones || {}).find(Boolean) ?? "";
  const [name, setName] = useState(c.name);
  const [prints, setPrints] = useState(c.firm_wording);
  const [hatch, setHatch] = useState(c.firm_wording_hatch ?? "");
  const [kind, setKind] = useState(c.kind);
  const [sides, setSides] = useState(c.side_rule);
  const [zone, setZone] = useState(firstZone);
  const [parent, setParent] = useState(c.parent_key ?? "");
  const [redact, setRedact] = useState(false);
  const [alsoNames, setAlsoNames] = useState<number[]>([]);
  const ownNames = queue.aliases.filter((a) => a.target_key === c.key && a.active && a.text !== "[removed]");
  // Review-3d N1: a price-book wording the privacy edit takes away is hidden
  // from the seed page for good -- said before saving.
  // The tail-gate wording after the save: as typed, else worked out again
  // from a new wording (unknown here), else as it is.
  const hatchAfter = hatch !== (c.firm_wording_hatch ?? "") ? hatch : prints !== c.firm_wording ? null : c.firm_wording_hatch;
  const hidden = redact
    ? hiddenFromSeeding(
        c,
        [name, prints, hatchAfter],
        ownNames.filter((a) => alsoNames.includes(a.id)).map((a) => a.text)
      )
    : [];
  const save = () => {
    const fields: Record<string, unknown> = {};
    if (name !== c.name) fields.name = name;
    // The tail-gate wording only when that box was edited: else the API
    // works it out from the new wording (review-3c L7).
    if (prints !== c.firm_wording) fields.prints_as = prints;
    if (hatch !== (c.firm_wording_hatch ?? "")) {
      fields.prints_as = prints;
      fields.prints_as_hatch = hatch || null;
    }
    if (redact) {
      fields.redact_old = true;
      fields.redact_aliases = alsoNames;
    }
    if (kind !== c.kind) fields.kind = kind;
    if (sides !== c.side_rule) fields.side_rule = sides;
    if (zone !== firstZone) fields.zone = zone || null;
    if (parent !== (c.parent_key ?? "")) fields.parent_key = parent || null;
    onSave(fields);
  };
  return (
    <div className="cq-edit">
      <label>
        Name <input className="ac-input" value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <label>
        Prints as <input className="ac-input" value={prints} onChange={(e) => setPrints(e.target.value)} />
      </label>
      <label>
        Tail-gate cars <input className="ac-input" value={hatch} placeholder="(the same)" onChange={(e) => setHatch(e.target.value)} />
      </label>
      <label>
        Kind{" "}
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          {KIND_CHOICES.map((k) => (
            <option key={k.key} value={k.key}>
              {k.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Sides{" "}
        <select value={sides} onChange={(e) => setSides(e.target.value as "sided" | "none")}>
          <option value="sided">LH and RH</option>
          <option value="none">No side</option>
        </select>
      </label>
      <label>
        Where{" "}
        <select value={zone} onChange={(e) => setZone(e.target.value)}>
          <option value="">No panel on the map</option>
          {zoneChoices().map((z) => (
            <option key={z.key} value={z.key}>
              {z.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Belongs to{" "}
        <select value={parent} onChange={(e) => setParent(e.target.value)}>
          <option value="">none / its own main part</option>
          {queue.core.map((p) => (
            <option key={p.key} value={p.key}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      <label className="ac-check">
        <input type="checkbox" checked={redact} onChange={(e) => setRedact(e.target.checked)} /> The old text held personal data: remove the old texts for good (no rollback brings them back), with the other names worded as an old
        name and any you tick below (a merged part&apos;s name only when ticked) -- the others stay. {isSeed(c) ? SEED_KEEPS_PRICES : PRIVACY_CLEARED} Cases that saved it keep
        their row until edited.
      </label>
      {hidden.length > 0 && (
        <p className="cq-note" role="alert">
          &quot;{hidden.join('", "')}&quot; {hidden.length === 1 ? "is a wording" : "are wordings"} of the price book: removing{" "}
          {hidden.length === 1 ? "it" : "them"} for privacy also hides {hidden.length === 1 ? "it" : "them"} from &quot;Seed from the price
          book&quot; for good (never offered again; a seeded part keeps its own name).
        </p>
      )}
      {redact && ownNames.length > 0 && (
        <fieldset className="cq-edit">
          <legend className="intake-muted">Also remove these other names for privacy (none is ticked for you):</legend>
          {ownNames.map((a) => (
            <label key={a.id} className="ac-check">
              <input
                type="checkbox"
                checked={alsoNames.includes(a.id)}
                onChange={(e) => setAlsoNames((t) => (e.target.checked ? [...t, a.id] : t.filter((x) => x !== a.id)))}
              />{" "}
              &quot;{a.text}&quot; <span className="intake-muted">({a.kind})</span>
            </label>
          ))}
        </fieldset>
      )}
      <button type="button" className="btn-primary-modern" disabled={busy} onClick={save}>
        Save the fields
      </button>
    </div>
  );
}

function AliasForm({ queue, busy, onAdd }: { queue: ComponentQueue; busy: boolean; onAdd: (target: string, text: string, kind: "synonym" | "typo") => void }) {
  const [target, setTarget] = useState("");
  const [text, setText] = useState("");
  const [kind, setKind] = useState<"synonym" | "typo">("synonym");
  return (
    <div className="cq-alias-form">
      <select aria-label="The part it names" value={target} onChange={(e) => setTarget(e.target.value)}>
        <option value="">A library part…</option>
        {mergeTargets(queue, "").map((t) => (
          <option key={t.key} value={t.key}>
            {t.name}
          </option>
        ))}
      </select>
      <input className="ac-input" aria-label="The other name" placeholder="Other name, e.g. Engine hood" value={text} onChange={(e) => setText(e.target.value)} />
      <select aria-label="What kind of other name" value={kind} onChange={(e) => setKind(e.target.value as "synonym" | "typo")}>
        <option value="synonym">same thing in other words</option>
        <option value="typo">a misspelling</option>
      </select>
      <span className="intake-muted">A built-in part&apos;s other name is checked by the general rules and your own name only.</span>
      <button
        type="button"
        className="btn-secondary-modern"
        disabled={busy || !target || !text.trim()}
        onClick={() => {
          onAdd(target, text, kind);
          setText("");
        }}
      >
        Add other name
      </button>
    </div>
  );
}
