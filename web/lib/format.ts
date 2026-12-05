import type { Member } from "./types";

const nf = new Intl.NumberFormat("en-US");

export const num = (n: number): string => nf.format(Math.round(n));

/** "8 s ago", "12 min ago", "3.1 h ago", relative to the server's clock. */
export function ago(t: number | null | undefined, now: number): string {
  if (!t) return "never";
  const s = Math.max(0, Math.round(now - t));
  if (s < 90) return `${s} s ago`;
  if (s < 5400) return `${Math.floor(s / 60)} min ago`;
  return `${(s / 3600).toFixed(1)} h ago`;
}

export function duration(sec: number | null | undefined): string {
  if (sec == null || sec < 0) return "–";
  const m = Math.floor(sec / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min` : `${m} min`;
}

export const gb = (b: number): string => num(b / 1e9);
export const tb = (b: number): string => (b / 1e12).toFixed(2);
export const mb = (b: number): string => (b / 1e6).toFixed(1);

export const baseName = (name: string): string => name.split("/").pop() ?? name;

export const originLabel = (m: Pick<Member, "origin">): string =>
  m.origin === "takeout" ? "from Google Takeout" : "already on your NAS";

export function memberSummary(m: Member): string {
  const res = m.w && m.h ? `${m.w}×${m.h}` : "size unknown";
  return `${res} · ${mb(m.size)} MB · ${m.date ?? "no date"}`;
}

function joinNames(parts: string[]): string {
  if (parts.length <= 1) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/** "IMG_1.jpg (from Google Takeout) and IMG_2.HEIC (already on your NAS)"; the source is left out when
 * `sameOrigin` (the caller says it once for the whole group). */
export function listMembers(ms: Member[], sameOrigin = false): string {
  return joinNames(
    ms.map((m) => {
      const notes = [sameOrigin ? null : originLabel(m), m.live ? "with its Live Photo video" : null].filter(Boolean);
      return notes.length ? `${baseName(m.name)} (${notes.join(", ")})` : baseName(m.name);
    }),
  );
}

/** What a saved group now does, for its summary on screen. */
export function savedSummary(ms: Member[]): string {
  const kept = ms.filter((m) => m.keeper);
  const aside = ms.filter((m) => !m.keeper);
  if (aside.length === 0) return `Not duplicates: keeping all ${ms.length} photos.`;
  if (kept.length === 0)
    return `Deleting all ${ms.length} photos: none is kept. Google copies aren't copied in; photos already on your NAS go to quarantine.`;
  const origins = new Set(ms.map((m) => m.origin));
  const same = origins.size === 1;
  const where = same ? ` All ${originLabel(ms[0]!)}.` : "";
  return `Keeping ${listMembers(kept, same)}. Setting aside ${listMembers(aside, same)}.${where}`;
}

/** The short sentence a screen reader hears when a save finishes. */
export function savedAnnouncement(id: number, ms: Member[]): string {
  const aside = ms.filter((m) => !m.keeper).length;
  if (aside === 0) return `Group ${id} saved: keeping all ${ms.length}.`;
  if (aside === ms.length) return `Group ${id} saved: deleting all ${ms.length}.`;
  return `Group ${id} saved: keeping ${ms.length - aside}, setting aside ${aside}.`;
}
