"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Lightbox } from "@/components/Lightbox";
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
  onNone?: () => void;
  onUndo?: () => void;
};

export const headingId = (g: Group) => `group-${g.id}`;

const TYPE_LABEL: Record<Group["type"], string> = {
  exact: "identical files",
  same_pixels: "same picture, different metadata",
  same_name: "same photo, other copies",
  timelapse_copy: "camera frame and its iPhone copy",
  snapchat: "Snapchat photo and its copies",
  original_name: "original and renamed versions",
  same_exposure: "one exposure in several sizes",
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
  onPreview,
  linkRef,
}: {
  m: Member;
  view: CardView;
  checked: boolean;
  disabled: boolean;
  onToggle?: (k: string) => void;
  groupId: number;
  onPreview: () => void;
  linkRef: (el: HTMLAnchorElement | null) => void;
}) {
  const name = baseName(m.name);
  const inputId = `keep-${groupId}-${m.key.replace(":", "-")}`;
  const locked = Boolean(m.alwaysKept); // in a folder that's always kept: ticked, and it stays ticked
  const kept = view === "choose" ? checked || locked : m.keeper;
  return (
    <li className={`m${kept ? " keep" : ""}`}>
      <a
        className="img"
        href={`/full/${m.key}`}
        ref={linkRef}
        aria-label={`Preview ${name}`}
        aria-haspopup="dialog"
        onClick={(e) => {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return; // new tab etc.
          e.preventDefault();
          onPreview();
        }}
      >
        {m.video ? (
          <span className="vthumb" aria-hidden="true">
            video
          </span>
        ) : (
          // 360 px WebP made ahead of time by the server; "v" changes when the thumbnail format does
          <img src={`/thumb/${m.key}?v=2`} alt="" width={240} height={180} loading="lazy" decoding="async" />
        )}
      </a>
      <div className="name">{m.name}</div>
      <div className="small">
        {originLabel(m)} · {memberSummary(m)}
      </div>
      {m.live && <span className="tag live">+ Live Photo video goes with it</span>}
      {m.suggested && <span className="tag kept">suggested keeper</span>}
      {locked && <span className="tag kept">always kept: in {m.alwaysKept}</span>}
      {m.goesInto && m.keeper && <span className="tag kept">goes into your folder {m.goesInto}</span>}
      {m.why && !locked && <div className="small">Not suggested: {m.why}</div>}
      <div className="choice">
      {view === "choose" ? (
        <label htmlFor={inputId}>
          <input
            id={inputId}
            type="checkbox"
            checked={kept}
            aria-disabled={disabled || locked || undefined}
            aria-describedby={locked ? `${inputId}-why` : undefined}
            onChange={() => !disabled && !locked && onToggle?.(m.key)}
          />
          Keep<span className="vh">
            {" "}
            {name}, {originLabel(m)}
          </span>
          {locked && (
            <span id={`${inputId}-why`} className="vh">
              Always kept, because it is in {m.alwaysKept}.
            </span>
          )}
        </label>
      ) : (
        <span className={`tag ${m.keeper ? "kept" : "aside"}`}>
          {m.keeper ? "kept" : view === "view" ? "duplicate" : "set aside"}
        </span>
      )}
      </div>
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

  // Nothing on the page may move while you work further down: a card never gets shorter while it's
  // shown (saving, saved, undone), and the status line below the buttons is always there.
  const ref = useRef<HTMLElement>(null);
  const tallest = useRef(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const h = el.getBoundingClientRect().height;
    if (h < tallest.current) el.style.minHeight = `${tallest.current}px`;
    else tallest.current = h;
  });
  useEffect(() => {
    const reset = () => {
      if (ref.current) ref.current.style.minHeight = "";
      tallest.current = 0;
    };
    window.addEventListener("resize", reset);
    return () => window.removeEventListener("resize", reset);
  }, []);

  const status = (
    <p className={`status${p.error && !busy ? " err" : ""}`} role={p.error && !busy ? "alert" : undefined}>
      {busy ? (
        <>
          <span className="spin" aria-hidden="true" />
          {p.busyLabel}
        </>
      ) : (
        p.error ?? ""
      )}
    </p>
  );

  const saved = view === "saved";
  const [preview, setPreview] = useState<number | null>(null);
  const links = useRef<Record<string, HTMLAnchorElement | null>>({});
  return (
    <section
      ref={ref}
      className={`card group${busy ? " busy" : ""}${saved ? " saved" : ""}`}
      aria-labelledby={hid}
      aria-busy={busy}
      data-key={g.key}
    >
      <div className="gh">
        <h2 id={hid} tabIndex={-1}>
          Group {g.id}: {saved ? "saved" : `${g.members.length} ${g.members.some((m) => m.video) ? "files" : "photos"}`}
        </h2>
        <span className="small">{TYPE_LABEL[g.type]}</span>
      </div>
      {saved && <p className="vh">{savedSummary(g.members)}</p>}
      <ul className="grid" style={{ listStyle: "none", padding: 0 }}>
        {g.members.map((m, i) => (
          <MemberTile
            key={m.key}
            m={m}
            view={view}
            checked={(p.checked ?? []).includes(m.key)}
            disabled={busy}
            onToggle={p.onToggle}
            groupId={g.id}
            onPreview={() => setPreview(i)}
            linkRef={(el) => {
              links.current[m.key] = el;
            }}
          />
        ))}
      </ul>
      {preview !== null && g.members[preview] && (
        <Lightbox
          members={g.members}
          index={preview}
          groupId={g.id}
          choose={view === "choose"}
          checked={p.checked ?? []}
          busy={busy}
          onToggle={p.onToggle}
          onIndex={setPreview}
          onClose={(last) => {
            setPreview(null);
            links.current[g.members[last]?.key ?? ""]?.focus({ preventScroll: true }); // back to that photo
          }}
        />
      )}
      {view !== "view" && (
        <div className="actions">
          {view === "choose" && (
            <>
              <button
                type="button"
                className="primary"
                aria-disabled={busy || undefined}
                aria-keyshortcuts="Control+Enter Meta+Enter"
                onClick={guard(p.onKeep)}
              >
                Keep checked, set the rest aside{forGroup}
              </button>
              <button type="button" aria-disabled={busy || undefined} onClick={guard(p.onAll)}>
                Not duplicates – keep all{forGroup}
              </button>
              <button type="button" className="danger" aria-disabled={busy || undefined} onClick={guard(p.onNone)}>
                Delete all{forGroup}
              </button>
            </>
          )}
          {saved && (
            <>
              <span className="done" aria-hidden="true">
                {g.members.every((m) => !m.keeper) ? "Deleted all ✓" : "Saved ✓"}
              </span>
              <button type="button" aria-disabled={busy || undefined} onClick={guard(p.onUndo)}>
                Undo{forGroup}
              </button>
            </>
          )}
          {view === "decided" && (
            <button type="button" aria-disabled={busy || undefined} onClick={guard(p.onUndo)}>
              Undo – back to waiting{forGroup}
            </button>
          )}
        </div>
      )}
      {view !== "view" && status}
    </section>
  );
}
