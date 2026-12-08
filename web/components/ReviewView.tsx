"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useAnnounce } from "@/components/Announcer";
import { GroupCard, headingId, type CardView } from "@/components/GroupCard";
import { api, errorText } from "@/lib/api";
import { num, savedAnnouncement } from "@/lib/format";
import type { Counts, DecideOp, DecideResponse, Group, ReviewResponse } from "@/lib/types";

// Each group saves on its own: pressing a button marks only that group as saving and sends one request;
// you can carry on with the next groups while earlier saves are still on their way.

type Item = {
  group: Group;
  view: CardView;
  busyLabel: string | null;
  error: string | null;
  checked: string[];
};

const keepersOf = (g: Group) => g.members.filter((m) => m.keeper || m.alwaysKept).map((m) => m.key);
const locked = (g: Group, key: string) => Boolean(g.members.find((m) => m.key === key)?.alwaysKept);

export function ReviewView() {
  const params = useSearchParams();
  const show = params.get("show") === "decided" ? "decided" : "pending";
  const announce = useAnnounce();

  const [items, setItems] = useState<Item[]>([]);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [ready, setReady] = useState(true);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [cursor, setCursor] = useState(0); // groups shown have ids > cursor
  const focusNext = useRef<string | null>(null); // element id to focus after the next render
  const listTop = useRef<HTMLHeadingElement>(null);

  const load = useCallback(
    async (after: number, moveFocus: boolean) => {
      setLoading(true);
      setLoadError(null);
      try {
        const r = await api<ReviewResponse>(`/api/review?show=${show}&after=${after}`);
        setItems(
          r.groups.map((g) => ({
            group: g,
            view: show === "decided" ? "decided" : "choose",
            busyLabel: null,
            error: null,
            checked: keepersOf(g),
          })),
        );
        setCounts(r.counts);
        setHasMore(r.hasMore);
        setReady(r.ready);
        setCursor(after);
        if (moveFocus) {
          window.scrollTo({ top: 0 });
          listTop.current?.focus();
        }
      } catch (e) {
        setLoadError(errorText(e));
      } finally {
        setLoading(false);
      }
    },
    [show],
  );

  useEffect(() => {
    void load(0, false);
  }, [load]);

  useEffect(() => {
    if (focusNext.current) {
      document.getElementById(focusNext.current)?.focus({ preventScroll: true }); // never move the page under you
      focusNext.current = null;
    }
  });

  const patch = (key: string, fn: (it: Item) => Item) =>
    setItems((prev) => prev.map((it) => (it.group.key === key ? fn(it) : it)));

  /** The next group still waiting for a choice after `key`, to move focus to once `key` is done. */
  const nextChoosable = (key: string, list: Item[]): string | null => {
    const i = list.findIndex((it) => it.group.key === key);
    const next = list.slice(i + 1).find((it) => it.view === "choose" && !it.busyLabel);
    return next ? headingId(next.group) : null;
  };

  async function send(keys: string[], op: DecideOp, body: object, busyLabel: string) {
    for (const k of keys) patch(k, (it) => ({ ...it, busyLabel, error: null }));
    let res: DecideResponse;
    try {
      res = await api<DecideResponse>("/api/decide", { body: { op, ...body } });
    } catch (e) {
      const msg = `${errorText(e)} Nothing was saved for this group.`;
      for (const k of keys) patch(k, (it) => ({ ...it, busyLabel: null, error: msg }));
      announce(keys.length > 1 ? `${keys.length} groups were not saved.` : "Not saved. " + msg);
      return;
    }
    setCounts(res.counts);
    // where is focus now? if it's still on a group that just finished, move it on (never pull it back)
    const active = document.activeElement;
    const focusedKey = keys.find((k) =>
      Boolean(document.querySelector(`section[data-key="${CSS.escape(k)}"]`)?.contains(active)),
    );
    setItems((prev) => {
      const next = prev.map((it) => {
        const r = res.results.find((x) => x.key === it.group.key);
        if (!r) return it;
        if (!r.ok || !r.group) return { ...it, busyLabel: null, error: r.error ?? "Not saved." };
        const view: CardView = op === "undo" ? "choose" : "saved";
        return { group: r.group, view, busyLabel: null, error: null, checked: keepersOf(r.group) };
      });
      if (focusedKey) {
        const done = res.results.find((x) => x.key === focusedKey);
        const g = next.find((it) => it.group.key === focusedKey)?.group;
        focusNext.current =
          done?.ok && op !== "undo" ? nextChoosable(focusedKey, next) ?? (g ? headingId(g) : null) : g ? headingId(g) : null;
      }
      return next;
    });
    const okResults = res.results.filter((r) => r.ok && r.group);
    const failed = res.results.length - okResults.length;
    if (op === "page") {
      announce(`Saved ${okResults.length} groups as ticked.${failed ? ` ${failed} not saved: see the messages on them.` : ""}`);
    } else if (okResults[0]?.group) {
      announce(op === "undo" ? `Group ${okResults[0].group.id} is back on the waiting list.` : savedAnnouncement(okResults[0].group.id, okResults[0].group.members));
    } else if (res.results[0]?.error) {
      announce(`Not saved: ${res.results[0].error}`);
    }
  }

  const onKeep = (it: Item) => {
    if (it.checked.length === 0) {
      patch(it.group.key, (x) => ({ ...x, error: "Tick at least one photo to keep, or choose Not duplicates." }));
      return;
    }
    void send([it.group.key], "keep", { key: it.group.key, keep: it.checked }, "Saving…");
  };
  const onAll = (it: Item) => void send([it.group.key], "all", { key: it.group.key }, "Saving…");
  const onNone = (it: Item) => void send([it.group.key], "none", { key: it.group.key }, "Deleting…");
  const onUndo = (it: Item) => void send([it.group.key], "undo", { key: it.group.key }, "Undoing…");
  const choosable = items.filter((it) => it.view === "choose" && !it.busyLabel);
  const onSavePage = () => {
    // every group exactly as ticked on screen; one with nothing ticked gets its own message instead
    const empty = choosable.filter((it) => it.checked.length === 0);
    for (const it of empty)
      patch(it.group.key, (x) => ({ ...x, error: "Tick at least one photo to keep, or choose Not duplicates." }));
    const ready = choosable.filter((it) => it.checked.length > 0);
    if (ready.length)
      void send(
        ready.map((it) => it.group.key),
        "page",
        { groups: ready.map((it) => ({ key: it.group.key, keep: it.checked })) },
        "Saving…",
      );
  };
  const toggle = (key: string, member: string) =>
    patch(key, (it) =>
      locked(it.group, member)
        ? it
        : {
            ...it,
            error: null,
            checked: it.checked.includes(member) ? it.checked.filter((k) => k !== member) : [...it.checked, member],
          },
    );

  const lastId = items.length ? items[items.length - 1]!.group.id : cursor;

  /** Move to a group's heading (or the next-page button) and bring it into view: you asked to go on. */
  const goTo = (id: string) => {
    const el = document.getElementById(id);
    if (!el) return false;
    el.focus({ preventScroll: true });
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ block: "start", behavior: still ? "auto" : "smooth" });
    return true;
  };

  // Ctrl+Enter (Cmd+Enter on a Mac): save the group you're in as ticked and go to the next waiting one.
  // A modifier combination, so screen readers pass it through in browse mode too.
  useEffect(() => {
    if (show !== "pending") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;
      e.preventDefault();
      if (e.repeat) return; // holding the keys down must not save group after group
      const section = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>("section[data-key]");
      const here = section ? items.find((it) => it.group.key === section.dataset.key) : undefined;
      const nextId = here ? nextChoosable(here.group.key, items) : choosable[0] ? headingId(choosable[0].group) : null;
      const goOn = () => {
        if (nextId && goTo(nextId)) return;
        if (hasMore && goTo("show-next")) announce("That was the last group waiting on this page.");
        else announce("No more groups waiting on this page.");
      };
      if (!here || here.view !== "choose" || here.busyLabel) {
        // not inside a group that can be saved: only move on, never save a group you aren't on
        if (here) announce(`Group ${here.group.id} is ${here.busyLabel ? "still saving" : "already saved"}.`);
        goOn();
        return;
      }
      onKeep(here); // with nothing ticked this only shows "tick at least one…", and you stay on the group
      if (here.checked.length > 0) goOn();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  return (
    <>
      <h1 ref={listTop} tabIndex={-1}>
        Review look-alikes
      </h1>
      <nav aria-label="Review lists">
        <ul className="tabs">
          <li>
            <Link href="/review" className={show === "pending" ? "active" : undefined} aria-current={show === "pending" ? "page" : undefined}>
              Waiting{counts ? `: ${num(counts.pending)}` : ""}
            </Link>
          </li>
          <li>
            <Link
              href="/review?show=decided"
              className={show === "decided" ? "active" : undefined}
              aria-current={show === "decided" ? "page" : undefined}
            >
              Decided{counts ? `: ${num(counts.decided)}` : ""} (change)
            </Link>
          </li>
        </ul>
      </nav>

      {show === "pending" ? (
        <>
        <p>
          The suggested keeper is ticked (resolution, then the NAS copy, then metadata, then format). Change the
          ticks if you disagree. Burst shots can
          look alike: untick nothing you want to keep, or choose <b>Not duplicates</b>. <b>Delete all</b> keeps none of a group (Undo brings it back). Each group saves on its own, so
          you can move on while earlier ones are still saving. Photos set aside aren't deleted: NAS photos go to
          quarantine, Google copies are simply not copied in. A Live Photo&apos;s video always goes with its photo. Photos in
          your own NAS folders (SynologyDrive, pimslo, film_photos, go-pro, PhotoLibrary and the others) are always kept: they&apos;re ticked and can&apos;t be unticked. A burst or
          quick sequence (shots within 5 seconds) is one group: the best copy of each frame is ticked, so untick the frames
          you don&apos;t want. A copy you saved again
          later (a day or more apart) is put with the original for you to decide.
        </p>
        <p>
          <b>Shortcut:</b> <kbd>Ctrl</kbd>+<kbd>Enter</kbd> (<kbd>⌘</kbd>+<kbd>Enter</kbd> on a Mac) saves the group
          you&apos;re in as ticked and moves to the next waiting group.
        </p>
        </>
      ) : (
        <p>
          Groups you&apos;ve decided. <b>Undo</b> puts a group back on the waiting list; that works until its files have
          been copied into Synology Photos.
        </p>
      )}

      {loadError && (
        <div className="notice err" role="alert">
          {loadError}{" "}
          <button type="button" className="link" onClick={() => void load(cursor, false)}>
            Try again
          </button>
        </div>
      )}
      {loading && items.length === 0 && <p aria-busy="true">Loading…</p>}
      {!loading && !ready && <p>The duplicate search hasn&apos;t run yet.</p>}
      {!loading && ready && items.length === 0 && !loadError && (
        <p>{show === "pending" ? "Nothing is waiting for you. All look-alikes have been decided." : "Nothing decided yet."}</p>
      )}

      {show === "pending" && items.length > 0 && (
        // always shown while groups are on the page, so the list below it never moves
        <div className="actions" style={{ marginBottom: 14 }}>
          <button type="button" onClick={onSavePage} aria-disabled={choosable.length === 0 || undefined}>
            {choosable.length
              ? `Save the ${choosable.length} group${choosable.length === 1 ? "" : "s"} shown as ticked`
              : "All groups shown are saved"}
          </button>
        </div>
      )}

      {items.map((it) => (
        <GroupCard
          key={it.group.key}
          group={it.group}
          view={it.view}
          busyLabel={it.busyLabel}
          error={it.error}
          checked={it.checked}
          onToggle={(m) => toggle(it.group.key, m)}
          onKeep={() => onKeep(it)}
          onAll={() => onAll(it)}
          onNone={() => onNone(it)}
          onUndo={() => onUndo(it)}
        />
      ))}

      {(hasMore || cursor > 0) && (
        <div className="pager">
          {hasMore && (
            <button id="show-next" type="button" className="primary" onClick={() => void load(lastId, true)} disabled={loading}>
              Show the next groups
            </button>
          )}
          {cursor > 0 && (
            <button type="button" onClick={() => void load(0, true)} disabled={loading}>
              Back to the first groups
            </button>
          )}
          {items.some((it) => it.busyLabel) && (
            <span className="small">Saves still on their way finish in the background.</span>
          )}
        </div>
      )}
    </>
  );
}
