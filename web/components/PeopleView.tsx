"use client";

import { useCallback, useEffect, useState } from "react";
import { useAnnounce } from "@/components/Announcer";
import { api, errorText } from "@/lib/api";
import { num } from "@/lib/format";
import type { FaceGroup, PeopleChoice, PeopleResponse, PersonProposal } from "@/lib/types";

// Google names -> Immich face groups. Every tick saves on its own; nothing reaches Immich until
// "Apply approved names" is pressed and confirmed.

type Ready = Extract<PeopleResponse, { ready: true }>;

const pct = (x: number) => `${Math.round(x * 100)}%`;
const immichPerson = (id: string) => `http://${window.location.hostname}:2283/people/${id}`;
const isDone = (p: PersonProposal) => Boolean(p.result && !p.result.error);

function groupText(g: FaceGroup, name: string, i: number): string {
  const runner = g.runnerUp ? ` Next most likely: ${g.runnerUp.name}, ${pct(g.runnerUp.share)}.` : "";
  return (
    `Group ${i + 1}: ${pct(g.share)} of its photos with Google names say ${name}; ` +
    `${num(g.strong)} photos with only this face agree; ${num(g.faces)} faces in all.` +
    (g.confident ? " Confident." : " Not confident: check it.") +
    runner
  );
}

export function PeopleView() {
  const announce = useAnnounce();
  const [data, setData] = useState<Ready | null>(null);
  const [notReady, setNotReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null); // a person's name, or "*" for bulk/apply

  const load = useCallback(async () => {
    try {
      const r = await api<PeopleResponse>("/api/people");
      if (!r.ready) setNotReady(true);
      else setData(r);
      setError(null);
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // while Immich is being updated, check back every few seconds and say when it's done
  useEffect(() => {
    if (!data?.running) return;
    const t = setInterval(async () => {
      const r = await api<PeopleResponse>("/api/people").catch(() => null);
      if (r && r.ready) {
        setData(r);
        if (!r.running) {
          const failed = r.people.filter((p) => p.result?.error).length;
          announce(`Done applying names to Immich.${failed ? ` ${failed} had a problem: see the messages on them.` : ""}`);
        }
      }
    }, 3000);
    return () => clearInterval(t);
  }, [data?.running, announce]);

  async function choose(choices: PeopleChoice[], who: string, said: string) {
    setSaving(who);
    try {
      const r = await api<PeopleResponse>("/api/people/choose", { body: { choices } });
      if (r.ready) setData(r);
      announce(said);
    } catch (e) {
      announce(`Not saved. ${errorText(e)}`);
      setError(errorText(e));
    } finally {
      setSaving(null);
    }
  }

  async function applyAll() {
    if (!data) return;
    const todo = data.people.filter((p) => p.apply && !isDone(p) && p.include.length > 0);
    const merges = todo.reduce((n, p) => n + Math.max(0, p.include.length - 1), 0);
    const ok = window.confirm(
      `Apply ${todo.length} name${todo.length === 1 ? "" : "s"} to Immich? ` +
        `This names ${todo.length} face group${todo.length === 1 ? "" : "s"}` +
        (merges ? ` and combines ${merges} more group${merges === 1 ? "" : "s"} into them. Combining can't easily be undone.` : ".") +
        " Names can be changed later in Immich.",
    );
    if (!ok) return;
    setSaving("*");
    try {
      const r = await api<PeopleResponse>("/api/people/apply", { body: {} });
      if (r.ready) setData(r);
      announce("Applying names to Immich. This page says when it's done.");
    } catch (e) {
      setError(errorText(e));
      announce(`Not started. ${errorText(e)}`);
    } finally {
      setSaving(null);
    }
  }

  if (notReady) {
    return (
      <>
        <h1>Name people</h1>
        <p>The matching hasn&apos;t been run yet.</p>
      </>
    );
  }
  if (!data) {
    return (
      <>
        <h1>Name people</h1>
        {error ? (
          <div className="notice err" role="alert">
            {error}{" "}
            <button type="button" className="link" onClick={() => void load()}>
              Try again
            </button>
          </div>
        ) : (
          <p aria-busy="true">Loading…</p>
        )}
      </>
    );
  }

  const s = data.summary;
  const busy = saving !== null || data.running;
  const open = data.people.filter((p) => !isDone(p));
  const confidentWaiting = open.filter((p) => p.allConfident && !p.apply);
  const approved = open.filter((p) => p.apply && p.include.length > 0);
  const doneCount = data.people.length - open.length;

  return (
    <>
      <h1>Name people from Google Photos</h1>
      <p>
        Google&apos;s export says who is in {num(s.photosWithNames)} of your photos, but not where their faces are. Immich
        found the faces and sorted them into groups. This page matches the two: for each Immich group, it counts the
        Google names on the photos that group appears in, trusting photos with just one face and one name the most.
      </p>
      <p>
        Approve a name to give it to its main group and to combine the other ticked groups into it, so each person ends
        up as one person in Immich. Nothing changes in Immich until you press <b>Apply approved names</b>. Names can be
        changed later in Immich; combining groups can&apos;t easily be undone, so untick any group you&apos;re unsure of.
      </p>
      <p>
        {num(s.matched)} of {num(s.googleNames)} Google names matched {num(s.groups)} Immich groups; {num(s.confident)}{" "}
        of those matches are confident.
        {s.unmatched.length > 0 &&
          ` ${s.unmatched.length} names had too few photos with one face to match: ${s.unmatched.join(", ")}.`}
      </p>

      {error && (
        <div className="notice err" role="alert">
          {error}
        </div>
      )}

      <div className="actions" style={{ marginBottom: 14 }}>
        <button
          type="button"
          onClick={() =>
            void choose(
              confidentWaiting.map((p) => ({ name: p.name, apply: true, include: p.groups.map((g) => g.id) })),
              "*",
              `Approved ${confidentWaiting.length} names.`,
            )
          }
          aria-disabled={busy || confidentWaiting.length === 0 || undefined}
          disabled={busy || confidentWaiting.length === 0}
        >
          {confidentWaiting.length
            ? `Approve the ${confidentWaiting.length} names whose matches are all confident`
            : "All confident names are approved"}
        </button>
        <button
          type="button"
          className="primary"
          onClick={() => void applyAll()}
          aria-disabled={busy || approved.length === 0 || undefined}
          disabled={busy || approved.length === 0}
        >
          {data.running ? "Applying to Immich…" : `Apply ${approved.length} approved name${approved.length === 1 ? "" : "s"} to Immich`}
        </button>
      </div>
      <p className="small" role="status">
        {data.running
          ? "Applying names to Immich now."
          : `${approved.length} approved and waiting; ${doneCount} already applied in Immich.`}
      </p>

      {data.people.map((p) => (
        <PersonCard
          key={p.name}
          p={p}
          busy={busy || saving === p.name}
          onChange={(c, said) => void choose([c], p.name, said)}
        />
      ))}
    </>
  );
}

function PersonCard({
  p,
  busy,
  onChange,
}: {
  p: PersonProposal;
  busy: boolean;
  onChange: (c: PeopleChoice, said: string) => void;
}) {
  const done = isDone(p);
  const hid = `person-${p.groups[0]?.id ?? p.name}`;
  const toggleGroup = (id: string) => {
    const include = p.include.includes(id) ? p.include.filter((x) => x !== id) : [...p.include, id];
    // keep the proposal's order: the first included group is the one that gets the name
    const ordered = p.groups.map((g) => g.id).filter((x) => include.includes(x));
    onChange({ name: p.name, apply: p.apply && ordered.length > 0, include: ordered }, `Saved ${p.name}.`);
  };

  return (
    <section className="card" aria-labelledby={hid}>
      <h2 id={hid}>{p.name}</h2>
      <p>
        {num(p.faces)} faces in {p.groups.length} Immich group{p.groups.length === 1 ? "" : "s"}.{" "}
        {p.allConfident ? "All matches are confident." : "Some matches are not confident: check them."}
      </p>

      {p.result && (
        <p className={p.result.error ? "notice err" : "notice"}>
          {p.result.error
            ? `Problem applying in Immich: ${p.result.error}`
            : `Applied in Immich: named${p.result.merged.length ? `, and ${p.result.merged.length} other group${p.result.merged.length === 1 ? "" : "s"} combined into it` : ""}.`}{" "}
          <a href={immichPerson(p.result.target)} target="_blank" rel="noopener">
            Open {p.name} in Immich (new tab)
          </a>
        </p>
      )}

      {!done && (
        <label className="lb-keep">
          <input
            type="checkbox"
            checked={p.apply}
            aria-disabled={busy || p.include.length === 0 || undefined}
            onChange={() =>
              !busy &&
              p.include.length > 0 &&
              onChange(
                { name: p.name, apply: !p.apply, include: p.include },
                p.apply ? `${p.name} is no longer approved.` : `${p.name} approved.`,
              )
            }
          />
          Approve the name {p.name}
          {p.include.length === 0 && <span className="small"> (tick at least one group first)</span>}
        </label>
      )}

      <ul className="stages">
        {p.groups.map((g, i) => (
          <li key={g.id}>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={`/face/${g.id}`} alt="" width={64} height={64} loading="lazy" style={{ borderRadius: 8, verticalAlign: "middle", marginRight: 8 }} />
            {done ? (
              <span>{groupText(g, p.name, i)}</span>
            ) : (
              <label>
                <input
                  type="checkbox"
                  checked={p.include.includes(g.id)}
                  aria-disabled={busy || undefined}
                  onChange={() => !busy && toggleGroup(g.id)}
                />{" "}
                Include. {groupText(g, p.name, i)}
              </label>
            )}{" "}
            <a href={immichPerson(g.id)} target="_blank" rel="noopener">
              Open group {i + 1}<span className="vh"> of {p.name}</span> in Immich (new tab)
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}
