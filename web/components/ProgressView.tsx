"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText } from "@/lib/api";
import { ago, duration, gb, num, tb } from "@/lib/format";
import type { Progress, Stage, Status } from "@/lib/types";

const REFRESH_SEC = 15;

function headline(s: Status, now: number): string {
  switch (s.kind) {
    case "error":
      return `Stopped with an error (${ago(s.since, now)}). It retries automatically up to 5 times.`;
    case "stopped":
      return `The import isn't running (last sign of life ${ago(s.since, now)}).`;
    case "waiting":
      return "Waiting for you: review the duplicates, then approve copying into Synology Photos.";
    case "stalled":
      return `Running, but no progress for ${s.minutes ?? 0} min.`;
    case "working":
      return `Working: ${s.stage ?? "starting"}`;
    case "placing":
      return `Copying into Synology Photos: ${num(s.done ?? 0)} of ${num(s.total ?? 0)} files`;
    case "quarantining":
      return `Copy done; moving NAS duplicates to quarantine: ${num(s.done ?? 0)} of ${num(s.total ?? 0)}`;
    case "placed":
      return `Done: ${num(s.done ?? 0)} files copied into Synology Photos (${ago(s.since, now)}).`;
    default:
      return "The import hasn't started.";
  }
}

function StatusBanner({ s, now }: { s: Status; now: number }) {
  const head = headline(s, now);
  return (
    <section className={`banner ${s.level}`} aria-labelledby="status-head">
      {/* only the headline is live: it changes when the state does, not on every refresh */}
      <span id="status-head" className="head" role="status" aria-live="polite">
        {head}
      </span>
      {s.kind === "error" && s.error && <div>{s.error}</div>}
      {s.kind === "stopped" && <div>If this lasts, the container stopped; it has to be started again.</div>}
      {s.kind === "stalled" && (
        <div>Large files or a busy disk can do this briefly; if it keeps growing, something is stuck.</div>
      )}
      {s.kind === "waiting" && (
        <div>
          {s.pending ? (
            <Link href="/review">{num(s.pending)} look-alike groups to check</Link>
          ) : (
            "No look-alikes need checking."
          )}
        </div>
      )}
      {(s.kind === "placing" || s.kind === "quarantining") && (
        <div className="small">
          Synology Photos is paused until the copy is done. A snapshot of the photo share was taken first. Last
          file copied {ago(s.progressChanged, now)}.
        </div>
      )}
      {s.kind === "placed" && (
        <div className="small">
          {num(s.quarantined ?? 0)} NAS duplicates are in quarantine (not deleted). Synology Photos is indexing the new
          &ldquo;Google Photos&rdquo; folder; state/undo-placement.sh reverses everything.
        </div>
      )}
      {(s.kind === "working" || s.kind === "stalled") && (
        <div className="small">
          Last progress {ago(s.progressChanged, now)} · last check-in {ago(s.heartbeat, now)}
        </div>
      )}
      {s.previousError && s.level === "ok" && (
        <div className="small">
          Recovered from an error {ago(s.previousError.time, now)}: {s.previousError.error}
        </div>
      )}
    </section>
  );
}

function stageDetail(st: Stage): string {
  if (st.id === "extract") {
    let d = `${gb(st.done)} of ${gb(st.total)} GB · ${num(st.files ?? 0)} of ${num(st.filesTotal ?? 0)} files`;
    if (st.state === "active" && st.rate) d += ` · ${num(st.rate / 1e6)} MB/s · about ${duration(st.eta)} left`;
    return d;
  }
  if (st.id === "dedupe") return st.state === "done" ? "done" : st.state === "active" ? "running" : "after fingerprinting";
  if (st.id === "place") {
    if (!st.files) return st.note ?? "";
    let d = `${gb(st.done)} of ${gb(st.total)} GB · ${num(st.files)} of ${num(st.filesTotal ?? 0)} files`;
    if (st.state === "active" && st.rate) d += ` · ${num(st.rate / 1e6)} MB/s · about ${duration(st.eta)} left`;
    if (st.quarantineTotal) d += ` · then ${num(st.quarantined ?? 0)} of ${num(st.quarantineTotal)} NAS duplicates to quarantine`;
    return d;
  }
  if (!st.total) return "after the step before it";
  return `${num(st.done)} of ${num(st.total)} ${st.unit ?? ""}${st.note ? ` (${st.note})` : ""}`;
}

function StageBar({ st, n }: { st: Stage; n: number }) {
  const pct = st.total ? Math.max(0, Math.min(100, (st.done * 100) / st.total)) : 0;
  const shown = st.state === "done" ? 100 : pct;
  const detail = stageDetail(st);
  const stateText = st.state === "done" ? "done" : st.state === "active" ? `${pct.toFixed(0)}%` : "not started";
  return (
    <li className={`stage ${st.state}`}>
      <div className="row">
        <span>
          {n}. {st.label}
        </span>
        <span className="pct" aria-hidden="true">
          {st.state === "done" ? "✓" : st.state === "active" ? `${pct.toFixed(0)}%` : ""}
        </span>
      </div>
      <div
        className="bar"
        role="progressbar"
        aria-label={`${st.label}: ${stateText}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(shown)}
        aria-valuetext={`${stateText}. ${detail}`}
      >
        <div style={{ width: `${shown.toFixed(1)}%` }} />
      </div>
      <div className="small">{detail}</div>
    </li>
  );
}

export function ProgressView() {
  const [data, setData] = useState<Progress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [fetchedAt, setFetchedAt] = useState<Date | null>(null);
  const inFlight = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    if (inFlight.current) return; // the previous refresh is still running (disk sampling takes ~1 s)
    const ac = new AbortController();
    inFlight.current = ac;
    try {
      setData(await api<Progress>("/api/progress", { signal: ac.signal }));
      setError(null);
      setFetchedAt(new Date());
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) setError(errorText(e));
    } finally {
      inFlight.current = null;
    }
  }, []);

  useEffect(() => {
    void load();
    const id = setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_SEC * 1000);
    const onVisible = () => document.visibilityState === "visible" && void load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
      inFlight.current?.abort();
    };
  }, [load]);

  return (
    <>
      <h1>Import progress</h1>
      {error && (
        <div className="notice err" role="alert">
          {error} {data ? "Showing the last numbers received." : ""}
        </div>
      )}
      {!data && !error && <p aria-busy="true">Loading…</p>}
      {data && (
        <>
          <StatusBanner s={data.status} now={data.now} />

          <section className="card" aria-labelledby="steps-h">
            <h2 id="steps-h">Steps</h2>
            <ol className="stages">
              {data.stages.map((st, i) => (
                <StageBar key={st.id} st={st} n={i + 1} />
              ))}
            </ol>
          </section>

          {data.dupes && (
            <section className="card" aria-labelledby="dupes-h">
              <h2 id="dupes-h">Duplicates</h2>
              <table>
                <tbody>
                  <tr>
                    <th scope="row">New from Google</th>
                    <td className="n">{num(data.dupes.newFromGoogle)}</td>
                  </tr>
                  <tr>
                    <th scope="row">Already on your NAS (skipped)</th>
                    <td className="n">{num(data.dupes.alreadyOnNas)}</td>
                  </tr>
                  <tr>
                    <th scope="row">Your NAS files to quarantine</th>
                    <td className="n">{num(data.dupes.nasToQuarantine)}</td>
                  </tr>
                  <tr>
                    <th scope="row">Look-alikes waiting for you</th>
                    <td className="n">
                      <Link href="/review">{num(data.dupes.lookalikePending)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: identical files</th>
                    <td className="n">
                      <Link href="/auto?type=exact">{num(data.dupes.groups.exact)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: same picture, different metadata</th>
                    <td className="n">
                      <Link href="/auto?type=same_pixels">{num(data.dupes.groups.same_pixels)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: same photo, other copies (best quality kept)</th>
                    <td className="n">
                      <Link href="/auto?type=same_name">{num(data.dupes.groups.same_name ?? 0)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: GoPro frames saved again through an iPhone (camera&apos;s files kept)</th>
                    <td className="n">
                      <Link href="/auto?type=timelapse_copy">{num(data.dupes.groups.timelapse_copy ?? 0)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: Snapchat photos with copies (best quality kept)</th>
                    <td className="n">
                      <Link href="/auto?type=snapchat">{num(data.dupes.groups.snapchat ?? 0)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: originals with renamed versions (best quality kept)</th>
                    <td className="n">
                      <Link href="/auto?type=original_name">{num(data.dupes.groups.original_name ?? 0)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: one exposure in several sizes (best quality kept)</th>
                    <td className="n">
                      <Link href="/auto?type=same_exposure">{num(data.dupes.groups.same_exposure ?? 0)} groups</Link>
                    </td>
                  </tr>
                  <tr>
                    <th scope="row">Automatic: Live Photo videos already on your NAS</th>
                    <td className="n">
                      <Link href="/auto?type=live_motion">{num(data.dupes.groups.live_motion)} groups</Link>
                    </td>
                  </tr>
                </tbody>
              </table>
            </section>
          )}

          <section className="card" aria-labelledby="nas-h">
            <h2 id="nas-h">NAS</h2>
            <p style={{ margin: 0 }}>
              Disks busy:{" "}
              {data.disks.map((d) => (
                <span key={d.name} className={`tag${d.busy >= 90 ? " hot" : ""}`}>
                  {d.name} {d.busy}%{d.busy >= 90 ? " (bottleneck)" : ""}
                </span>
              ))}
            </p>
            <p className="small" style={{ marginBottom: 0 }}>
              A disk at 90–100% is the bottleneck (on this NAS usually the SMR drive). Free space:{" "}
              {tb(data.freeBytes)} of {tb(data.totalBytes)} TB.
            </p>
          </section>

          <section className="card" aria-labelledby="log-h">
            <h2 id="log-h">Recent activity</h2>
            <pre className="log">{data.log.length ? data.log.join("\n") : "No log yet."}</pre>
          </section>

          <p className="small">
            Updated {fetchedAt?.toLocaleTimeString()} · refreshes every {REFRESH_SEC} s while this page is open ·
            import started {ago(data.status.started, data.now)}
          </p>
        </>
      )}
    </>
  );
}
