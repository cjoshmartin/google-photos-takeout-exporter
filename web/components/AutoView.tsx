"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { GroupCard } from "@/components/GroupCard";
import { api, errorText } from "@/lib/api";
import { num } from "@/lib/format";
import type { AutoResponse, GroupType } from "@/lib/types";

const TYPES: { id: GroupType; label: string; about: string }[] = [
  { id: "exact", label: "Identical files", about: "Byte-for-byte the same file. The kept copy is marked." },
  {
    id: "same_pixels",
    label: "Same picture",
    about: "The same image data with different metadata (for example a copy Google re-saved).",
  },
  {
    id: "same_name",
    label: "Same photo, other copies",
    about:
      "One photo in several copies: the same name apart from a number like (1) and the extension, taken in the same " +
      "second. The best-quality copy is kept: a real RAW file first (checked by its contents; Google's “RAW” files " +
      "are often JPEGs), then the most pixels, then lossless (PNG, TIFF) before HEIC before JPEG, then the least " +
      "compressed.",
  },
  {
    id: "timelapse_copy",
    label: "GoPro iPhone copies",
    about:
      "Time-lapses, bursts and sequences that are there twice: the camera's own frames (like G0143001.JPG) and a copy of each frame " +
      "saved again through an iPhone (renamed like IMG_0996.JPG; same picture and second, larger file but not " +
      "sharper). The camera's frames are kept, so each sequence is there once and complete.",
  },
  {
    id: "snapchat",
    label: "Snapchat versions",
    about:
      "Look-alikes with a file named Snapchat-… and other copies (Snapchat saves photos with numbered names like " +
      "1411338168473.jpg). The highest quality is kept; when copies are equally good, the Snapchat- file wins. Groups " +
      "you decided yourself are left as they are.",
  },
  {
    id: "original_name",
    label: "Original names",
    about:
      "Look-alikes with one photo under its original name (like DSC_0653.JPG) and renamed versions of it: " +
      "“-edited”, “_CS_Medium” or “-Large”, a long timestamp number, or a random name. The highest quality is " +
      "kept (a real RAW, then the most pixels); when copies are equally good, the original name wins.",
  },
  {
    id: "same_exposure",
    label: "Same exposure",
    about:
      "One photo in several sizes: the same camera and capture time to the hundredth of a second (burst shots " +
      "always differ there) and the same shape, only resized. The highest quality is kept: a real RAW, then the " +
      "most pixels, then the least compressed.",
  },
  {
    id: "live_motion",
    label: "Live Photo videos",
    about: "The video half of a Live Photo whose photo is already on your NAS, with its video.",
  },
  { id: "lookalike", label: "Look-alikes", about: "Your review decisions, read-only. Change them on the review page." },
];

export function AutoView() {
  const params = useSearchParams();
  const raw = params.get("type");
  const type: GroupType = TYPES.some((t) => t.id === raw) ? (raw as GroupType) : "exact";
  const page = Math.max(1, Number(params.get("page") ?? "1") || 1);
  const [data, setData] = useState<AutoResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const first = useRef(true);

  useEffect(() => {
    let live = true;
    setData(null);
    setError(null);
    api<AutoResponse>(`/api/auto?type=${type}&page=${page}`)
      .then((d) => {
        if (!live) return;
        setData(d);
        if (!first.current) heading.current?.focus(); // a tab or page change: start reading at the top
        first.current = false;
      })
      .catch((e) => live && setError(errorText(e)));
    return () => {
      live = false;
    };
  }, [type, page]);

  const about = TYPES.find((t) => t.id === type)?.about;
  return (
    <>
      <h1 ref={heading} tabIndex={-1}>
        Automatic duplicates
      </h1>
      <nav aria-label="Duplicate types">
        <ul className="tabs">
          {TYPES.map((t) => (
            <li key={t.id}>
              <Link
                href={`/auto?type=${t.id}`}
                className={t.id === type ? "active" : undefined}
                aria-current={t.id === type ? "page" : undefined}
              >
                {t.label}
                {data?.counts[t.id] != null ? `: ${num(data.counts[t.id] ?? 0)}` : ""}
              </Link>
            </li>
          ))}
        </ul>
      </nav>
      <p>{about} Nothing here needs you; it's for checking what the program decided.</p>
      {error && (
        <div className="notice err" role="alert">
          {error}
        </div>
      )}
      {!data && !error && <p aria-busy="true">Loading…</p>}
      {data && !data.ready && <p>The duplicate search hasn&apos;t run yet.</p>}
      {data && data.ready && data.groups.length === 0 && <p>No groups of this kind.</p>}
      {data?.groups.map((g) => <GroupCard key={g.key ?? g.id} group={g} view="view" />)}
      {data && (page > 1 || data.hasMore) && (
        <nav className="pager" aria-label="Pages">
          {page > 1 && <Link href={`/auto?type=${type}&page=${page - 1}`}>← Previous page</Link>}
          <span className="small">Page {page}</span>
          {data.hasMore && <Link href={`/auto?type=${type}&page=${page + 1}`}>Next page →</Link>}
        </nav>
      )}
    </>
  );
}
