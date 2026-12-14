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

// Plain words for how sure a match is. The thresholds mirror immich_people.propose: every proposed
// group already has share >= 0.6; "confident" adds share >= 0.8 and 3+ single-face photos.
function sureWords(g: FaceGroup): string {
  if (g.confident) return "Very likely";
  if (g.share >= 0.75) return "Probably";
  return "Maybe";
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
        Immich found the faces in your photos and sorted them into groups, but it doesn&apos;t know anyone&apos;s name.
        Google knows who is in {num(s.photosWithNames)} of your photos, but not which face is which. This page matches
        the two. Immich often splits one person into several groups (for example, as a child and as an adult), so
        each name below can have more than one group.
      </p>
      <h2>How to read each person&apos;s table</h2>
      <ul>
        <li>
          <b>Is this person?</b> Ticked means &quot;yes, this group is them&quot;. The groups we&apos;re sure of are
          already ticked.
        </li>
        <li>
          <b>How sure</b>: Very likely, Probably or Maybe. The percentage counts the photos this face is in that have a
          Google name, and says how many of them have this name.
        </li>
        <li>
          <b>Photos where it&apos;s the only face</b>: photos with just this one face and this one name. These are the
          best proof, because the name can&apos;t belong to anyone else in the photo.
        </li>
        <li>
          <b>Could also be</b>: the second most common name on this face&apos;s photos. A family member often shows up
          here because they&apos;re in a lot of the same photos. If that number is close to the first one, leave the
          group out.
        </li>
      </ul>
      <h2>What happens when you approve</h2>
      <p>
        Below each table is <b>Approve</b>. Nothing changes in Immich until you approve people and then press{" "}
        <b>Apply approved names to Immich</b>. Applying gives the name to the first ticked group and combines the other
        ticked groups into it, so each person becomes one person in Immich. Names can be changed later in Immich, but
        combining groups can&apos;t easily be undone, so leave out any group you&apos;re unsure of.
      </p>
      <p>
        {num(s.matched)} of {num(s.googleNames)} Google names matched {num(s.groups)} Immich groups; {num(s.confident)}{" "}
        of those groups are very likely.
        {s.unmatched.length > 0 &&
          ` ${s.unmatched.length} names had too few photos with just one face to match: ${s.unmatched.join(", ")}.`}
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
            ? `Approve the ${confidentWaiting.length} people whose groups are all very likely`
            : "Everyone who is very likely is approved"}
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
  const firstIncluded = p.groups.find((g) => p.include.includes(g.id))?.id;
  const toggleGroup = (id: string, n: number) => {
    const on = !p.include.includes(id);
    const include = on ? [...p.include, id] : p.include.filter((x) => x !== id);
    // keep the proposal's order: the first included group is the one that gets the name
    const ordered = p.groups.map((g) => g.id).filter((x) => include.includes(x));
    onChange(
      { name: p.name, apply: p.apply && ordered.length > 0, include: ordered },
      on ? `Group ${n} is ${p.name}.` : `Group ${n} left out.`,
    );
  };

  let status: string;
  if (done) status = "Done: named in Immich.";
  else if (p.apply) status = `Approved. ${p.name} will be named in Immich when you press Apply at the top of the page.`;
  else if (p.include.length === 0) status = "Not approved. No groups are ticked.";
  else status = "Not approved yet.";

  return (
    <section className={`card person${p.apply || done ? " approved" : ""}`} aria-labelledby={hid}>
      <h2 id={hid}>{p.name}</h2>
      <p className="person-status">{status}</p>

      {p.result && (
        <p className={p.result.error ? "notice err" : "notice"}>
          {p.result.error
            ? `Problem applying in Immich: ${p.result.error}`
            : `Named in Immich${p.result.merged.length ? `, and ${p.result.merged.length} other group${p.result.merged.length === 1 ? "" : "s"} combined into it` : ""}.`}{" "}
          <a href={immichPerson(p.result.target)} target="_blank" rel="noopener">
            Open {p.name} in Immich (new tab)
          </a>
        </p>
      )}

      <div className="table-scroll">
        <table className="people-table">
          <caption className="vh">Immich face groups that may be {p.name}</caption>
          <thead>
            <tr>
              <th scope="col">Group</th>
              <th scope="col">Is this {p.name}?</th>
              <th scope="col">How sure</th>
              <th scope="col">Photos where it&apos;s the only face</th>
              <th scope="col">Could also be</th>
              <th scope="col">Face</th>
            </tr>
          </thead>
          <tbody>
            {p.groups.map((g, i) => {
              const on = p.include.includes(g.id);
              return (
                <tr key={g.id} className={on ? "on" : undefined}>
                  <th scope="row">
                    Group {i + 1}
                    {g.id === firstIncluded && !done && <span className="small"> (gets the name)</span>}
                    <br />
                    <a className="small" href={immichPerson(g.id)} target="_blank" rel="noopener">
                      Open in Immich<span className="vh"> (new tab)</span>
                    </a>
                  </th>
                  <td>
                    {done ? (
                      on ? "Yes" : "No"
                    ) : (
                      <label className="pick">
                        <input
                          type="checkbox"
                          checked={on}
                          aria-disabled={busy || undefined}
                          onChange={() => !busy && toggleGroup(g.id, i + 1)}
                        />
                        <span>{on ? `Yes, ${p.name}` : "No, leave out"}</span>
                      </label>
                    )}
                  </td>
                  <td>
                    <b className={g.confident ? "sure-hi" : "sure-lo"}>{sureWords(g)}</b>
                    <br />
                    {pct(g.share)} of this face&apos;s named photos say {p.name}
                  </td>
                  <td>
                    {num(g.strong)} agree
                    <br />
                    <span className="small">{num(g.faces)} faces in the group</span>
                  </td>
                  <td>
                    {g.runnerUp ? (
                      <>
                        {g.runnerUp.name}
                        <br />
                        <span className="small">{pct(g.runnerUp.share)} of named photos</span>
                      </>
                    ) : (
                      "No one else"
                    )}
                  </td>
                  <td>
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={`/face/${g.id}`} alt="" width={56} height={56} loading="lazy" className="face" />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {!done && (
        <label className="approve">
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
          <span>
            Approve {p.name}: name the ticked group{p.include.length === 1 ? "" : "s"} {p.name}
            {p.include.length > 1 ? " and combine them into one person" : ""}
            {p.include.length === 0 && <span className="small"> (tick at least one group first)</span>}
          </span>
        </label>
      )}
    </section>
  );
}
