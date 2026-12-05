"use client";

import { baseName, memberSummary, originLabel, savedSummary } from "@/lib/format";
import type { Group, Member } from "@/lib/types";

export type CardView = "choose" | "saved" | "decided" | "view";

export type CardProps = {
  group: Group;
  view: CardView;
  busyLabel?: string | null; // set while a save for this group is on its way
  error?: string | null;
  checked?: string[];
  onToggle?: (memberKey: string) => void;
  onKeep?: () => void;
  onAll?: () => void;
  onUndo?: () => void;
};

export const headingId = (g: Group) => `group-${g.id}`;

const TYPE_LABEL: Record<Group["type"], string> = {
  exact: "identical files",
  same_pixels: "same picture, different metadata",
  live_motion: "Live Photo video",
  lookalike: "look-alike",
};

function MemberTile({
  m,
  view,
  checked,
  disabled,
  onToggle,
  groupId,
}: {
  m: Member;
  view: CardView;
  checked: boolean;
  disabled: boolean;
  onToggle?: (k: string) => void;
  groupId: number;
}) {
  const name = baseName(m.name);
  const inputId = `keep-${groupId}-${m.key.replace(":", "-")}`;
  const kept = view === "choose" ? checked : m.keeper;
  return (
    <li className={`m${kept ? " keep" : ""}`}>
      <a className="img" href={`/full/${m.key}`} target="_blank" rel="noopener" aria-label={`Open ${name} full size (new tab)`}>
        {m.video ? (
          <span className="vthumb" aria-hidden="true">
            video
          </span>
        ) : (
          <img src={`/thumb/${m.key}`} alt="" loading="lazy" decoding="async" />
        )}
      </a>
      <div className="name">{m.name}</div>
      <div className="small">
        {originLabel(m)} · {memberSummary(m)}
      </div>
      {m.live && <span className="tag live">+ Live Photo video goes with it</span>}
      {view === "choose" && m.suggested && <span className="tag kept">suggested keeper</span>}
      {m.why && view === "choose" && <div className="small">Not suggested: {m.why}</div>}
      {view === "choose" ? (
        <label htmlFor={inputId}>
          <input
            id={inputId}
            type="checkbox"
            checked={checked}
            aria-disabled={disabled || undefined}
            onChange={() => !disabled && onToggle?.(m.key)}
          />
          Keep<span className="vh">
            {" "}
            {name}, {originLabel(m)}
          </span>
        </label>
      ) : (
        <span className={`tag ${m.keeper ? "kept" : "aside"}`}>
          {m.keeper ? "kept" : view === "view" ? "duplicate" : "set aside"}
        </span>
      )}
    </li>
  );
}

export function GroupCard(p: CardProps) {
  const { group: g, view } = p;
  const busy = Boolean(p.busyLabel);
  const hid = headingId(g);
  const guard = (fn?: () => void) => () => {
    if (!busy) fn?.();
  };
  const forGroup = <span className="vh"> for group {g.id}</span>;

  const status = busy ? (
    <p className="status">
      <span className="spin" aria-hidden="true" />
      {p.busyLabel}
    </p>
  ) : p.error ? (
    <p className="status err" role="alert">
      {p.error}
    </p>
  ) : null;

  if (view === "saved") {
    return (
      <section className="card group saved" aria-labelledby={hid} aria-busy={busy} data-key={g.key}>
        <div className="gh">
          <h2 id={hid} tabIndex={-1}>
            Group {g.id}: saved
          </h2>
        </div>
        <p style={{ margin: "6px 0 0" }}>{savedSummary(g.members)}</p>
        <div className="actions">
          <button type="button" aria-disabled={busy || undefined} onClick={guard(p.onUndo)}>
            Undo{forGroup}
          </button>
        </div>
        {status}
      </section>
    );
  }

  return (
    <section className={`card group${busy ? " busy" : ""}`} aria-labelledby={hid} aria-busy={busy} data-key={g.key}>
      <div className="gh">
        <h2 id={hid} tabIndex={-1}>
          Group {g.id}: {g.members.length} {g.members.some((m) => m.video) ? "files" : "photos"}
        </h2>
        <span className="small">{TYPE_LABEL[g.type]}</span>
      </div>
      <ul className="grid" style={{ listStyle: "none", padding: 0 }}>
        {g.members.map((m) => (
          <MemberTile
            key={m.key}
            m={m}
            view={view}
            checked={(p.checked ?? []).includes(m.key)}
            disabled={busy}
            onToggle={p.onToggle}
            groupId={g.id}
          />
        ))}
      </ul>
      {view === "choose" && (
        <div className="actions">
          <button type="button" className="primary" aria-disabled={busy || undefined} onClick={guard(p.onKeep)}>
            Keep checked, set the rest aside{forGroup}
          </button>
          <button type="button" aria-disabled={busy || undefined} onClick={guard(p.onAll)}>
            Not duplicates – keep all{forGroup}
          </button>
        </div>
      )}
      {view === "decided" && (
        <div className="actions">
          <button type="button" aria-disabled={busy || undefined} onClick={guard(p.onUndo)}>
            Undo – back to waiting{forGroup}
          </button>
        </div>
      )}
      {status}
    </section>
  );
}
