"use client";

import { useEffect, useId, useRef, useState } from "react";
import { baseName, memberSummary, originLabel } from "@/lib/format";
import type { Member } from "@/lib/types";

// A large preview over the page (native <dialog>: focus stays inside, Escape closes, the page behind is inert).
// Left/right arrows or the buttons move through the group's photos; the Keep box works here too.

type Props = {
  members: Member[];
  index: number;
  groupId: number;
  choose: boolean; // the group is waiting for a choice: show the Keep box
  checked: string[];
  busy: boolean;
  onToggle?: (memberKey: string) => void;
  onIndex: (i: number) => void;
  onClose: (lastIndex: number) => void;
};

const previewSrc = (m: Member) => `/preview/${m.key}?v=1`;

export function Lightbox({ members, index, groupId, choose, checked, busy, onToggle, onIndex, onClose }: Props) {
  const dlg = useRef<HTMLDialogElement>(null);
  const head = useRef<HTMLHeadingElement>(null);
  const [loaded, setLoaded] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [said, setSaid] = useState("");
  const headId = useId();
  const m = members[index]!;
  const name = baseName(m.name);
  const n = members.length;
  const locked = Boolean(m.alwaysKept);
  const kept = choose ? checked.includes(m.key) || locked : m.keeper;

  useEffect(() => {
    const d = dlg.current;
    if (d && !d.open) d.showModal();
    head.current?.focus(); // the photo's name is read first
    document.documentElement.classList.add("modal-open");
    return () => document.documentElement.classList.remove("modal-open");
  }, []);

  // say where we are when moving between photos (the heading has focus only when the dialog opens)
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    setSaid(`Photo ${index + 1} of ${n}: ${name}${kept ? ", kept" : ""}`);
  }, [index]); // eslint-disable-line react-hooks/exhaustive-deps

  // fetch the neighbours ahead so moving through the group is instant
  useEffect(() => {
    for (const j of [index + 1, index - 1]) {
      const o = members[j];
      if (o && !o.video) new Image().src = previewSrc(o);
    }
  }, [index, members]);

  const go = (d: number) => {
    const j = index + d;
    if (j >= 0 && j < n) onIndex(j);
  };

  return (
    <dialog
      ref={dlg}
      className="lightbox"
      aria-labelledby={headId}
      onClose={() => onClose(index)}
      onClick={(e) => e.target === dlg.current && dlg.current?.close()} // a click on the backdrop
      onKeyDown={(e) => {
        if (e.key === "ArrowRight") go(1);
        else if (e.key === "ArrowLeft") go(-1);
      }}
    >
      <div className="lb">
        <div className="lb-head">
          <h2 id={headId} ref={head} tabIndex={-1}>
            {name}
            <span className="small"> · photo {index + 1} of {n} in group {groupId}</span>
          </h2>
          <button type="button" onClick={() => dlg.current?.close()}>
            Close<span className="vh"> preview</span>
          </button>
        </div>

        <div className="lb-img" aria-busy={!m.video && loaded !== m.key && failed !== m.key}>
          {m.video ? (
            <p className="lb-note">This is a video; open the original to play it.</p>
          ) : failed === m.key ? (
            <p className="lb-note">No preview for this file; open the original instead.</p>
          ) : (
            <>
              {loaded !== m.key && <span className="spin lb-spin" aria-hidden="true" />}
              <img
                key={m.key}
                src={previewSrc(m)}
                alt={`${name}, ${originLabel(m)}, ${memberSummary(m)}`}
                onLoad={() => setLoaded(m.key)}
                onError={() => setFailed(m.key)}
                className={loaded === m.key ? "" : "loading"}
              />
            </>
          )}
        </div>

        <div className="lb-foot">
          <div className="lb-info">
            <div>
              {originLabel(m)} · {memberSummary(m)}
            </div>
            {m.alwaysKept && <span className="tag kept">always kept: in {m.alwaysKept}</span>}
            {m.suggested && <span className="tag kept">suggested keeper</span>}
            {m.live && <span className="tag live">+ Live Photo video goes with it</span>}
            {m.why && !m.alwaysKept && <div className="small">Not suggested: {m.why}</div>}
          </div>
          <div className="lb-actions">
            {choose ? (
              <label className="lb-keep">
                <input
                  type="checkbox"
                  checked={kept}
                  aria-disabled={busy || locked || undefined}
                  onChange={() => !busy && !locked && onToggle?.(m.key)}
                />
                Keep<span className="vh"> {name}</span>
                {locked && <span className="vh">, always kept because it is in {m.alwaysKept}</span>}
              </label>
            ) : (
              <span className={`tag ${m.keeper ? "kept" : "aside"}`}>{m.keeper ? "kept" : "set aside"}</span>
            )}
            <button type="button" onClick={() => go(-1)} aria-disabled={index === 0 || undefined}>
              ← Previous<span className="vh"> photo</span>
            </button>
            <button type="button" onClick={() => go(1)} aria-disabled={index === n - 1 || undefined}>
              Next<span className="vh"> photo</span> →
            </button>
            <a href={`/full/${m.key}`} target="_blank" rel="noopener">
              Original<span className="vh"> of {name}</span>&nbsp;(new tab)
            </a>
          </div>
        </div>
        <p className="vh" aria-live="polite">
          {said}
        </p>
      </div>
    </dialog>
  );
}
