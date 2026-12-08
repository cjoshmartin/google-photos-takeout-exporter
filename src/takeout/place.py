"""Stage 7: put the keepers into /volume1/photo/Google Photos/YYYY/MM and move NAS duplicates to quarantine.

THE ONLY STAGE THAT CHANGES THE PHOTO SHARE. Order of operations:
  1. snapshot of the photo share (host agent) - abort if it fails
  2. stop Synology Photos so nothing half-copied is indexed (your 'pause indexing during import')
  3. copy each keeper (temp name, fsync, size check, rename), owner nasuser:users, mtime kept;
     Live Photo still + video land in the same folder with the same base name;
     a name clash with different content gets ' (2)', ' (3)'... (applied to both halves of a pair)
  4. NAS duplicates: copy to takeout-work/quarantine/<path below /volume1/photo>, verify, then delete
  5. write manifest + undo script; start Synology Photos; index 'Google Photos' (host agent)
Idempotent: placed/quarantined rows are skipped on a re-run. Files waiting for look-alike review are
left in staging and placed by a later run once you've decided.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import time
from pathlib import Path

import xxhash

from .agent import request
from .extract import STAGING
from .fixext import family
from .dedupe import KEEP_FOLDERS, kept_folder
from .inventory import WORK, connect
from .notify import notify
from .probe import PHOTO_ROOT

log = logging.getLogger("place")
DEST = PHOTO_ROOT / "Google Photos"
QUAR = WORK / "quarantine"
OWNER = (int(os.environ.get("PHOTO_UID", "1026")), int(os.environ.get("PHOTO_GID", "100")))
UNDATED = "Undated"

SCHEMA = """
CREATE TABLE IF NOT EXISTS placed (item_id INTEGER PRIMARY KEY, dest TEXT NOT NULL, t REAL NOT NULL);
CREATE TABLE IF NOT EXISTS quarantined (nas_id INTEGER PRIMARY KEY, src TEXT NOT NULL, dest TEXT NOT NULL,
                                        t REAL NOT NULL);
"""


def _copy(src: str, dst: Path) -> str:
    """Copy with fsync; returns xxh3 of what was written. dst must not exist."""
    tmp = dst.with_name(f".takeout-tmp-{os.getpid()}-{dst.name}")
    h = xxhash.xxh3_128()
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        while chunk := fi.read(1 << 20):
            h.update(chunk)
            fo.write(chunk)
        fo.flush()
        os.fsync(fo.fileno())
    st = os.stat(src)
    if os.path.getsize(tmp) != st.st_size:
        tmp.unlink()
        raise IOError(f"size mismatch copying {src}")
    os.utime(tmp, (st.st_atime, st.st_mtime))
    os.chown(tmp, *OWNER)
    os.replace(tmp, dst)
    return h.hexdigest()


def _file_xxh(p: Path) -> str:
    h = xxhash.xxh3_128()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _target_name(fname: str, ext: str) -> str:
    """Original Takeout name, with the extension that matches the contents: extensionless/odd files
    get theirs added, and files Google converted but kept the old name of (a JPEG called IMG_1.HEIC)
    get theirs replaced (IMG_1.jpg)."""
    base, dot, fext = fname.rpartition(".")
    if not dot or fname.lower().endswith(".fullsizerender"):
        return f"{fname}.{ext}"
    if family(fext) != family(ext):
        return f"{base}.{ext}"
    return fname


def _with_suffix(name: str, n: int) -> str:
    i = name.rfind(".")
    return f"{name[:i]} ({n}){name[i:]}" if i > 0 else f"{name} ({n})"


def plan_destinations(c) -> list[dict]:
    """One entry per file to place: item id, source, destination (pairs share folder + suffix)."""
    rows = c.execute("""SELECT i.id, i.fname, i.kind, i.pair_key, e.path, e.ext, e.xxh3, m.local_dt
                        FROM decision d JOIN item i ON d.src='item' AND d.ref=i.id
                        JOIN extracted e ON e.item_id=i.id LEFT JOIN meta m ON m.item_id=i.id
                        WHERE d.action='place' AND i.id NOT IN (SELECT item_id FROM placed)
                        ORDER BY i.pair_key, i.kind""").fetchall()
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["pair_key"] or f"single:{r['id']}", []).append(r)
    out, taken = [], set()
    for members in groups.values():
        still = next((m for m in members if m["kind"] == "image"), members[0])
        ld = still["local_dt"] or next((m["local_dt"] for m in members if m["local_dt"]), None)
        folder = DEST / (f"{ld[:4]}/{ld[5:7]}" if ld else UNDATED)
        names = [_target_name(m["fname"], m["ext"]) for m in members]
        n = 1
        while True:
            cand = names if n == 1 else [_with_suffix(x, n) for x in names]
            clash = False
            for m, name in zip(members, cand):
                p = folder / name
                if str(p).lower() in taken:             # case-insensitive: SMB clients see IMG.jpg = IMG.JPG
                    clash = True
                elif p.exists() and _file_xxh(p) != _file_xxh(STAGING / m["path"]):
                    clash = True
            if not clash:
                break
            n += 1
        for m, name in zip(members, cand):
            taken.add(str(folder / name).lower())
            out.append({"id": m["id"], "src": str(STAGING / m["path"]), "dest": folder / name})
    return out


def run(dry_run: bool = False) -> dict:
    c = connect()
    c.executescript(SCHEMA)
    todo = plan_destinations(c)
    quar = c.execute("""SELECT n.id, n.path FROM decision d JOIN nasfile n ON d.src='nas' AND d.ref=n.id
                        WHERE d.action='quarantine' AND n.id NOT IN (SELECT nas_id FROM quarantined)""").fetchall()
    guarded = [q for q in quar if kept_folder(q["path"])]      # last check: an always-kept folder is never touched
    if guarded:
        log.warning("not quarantining %d files in always-kept folders %s", len(guarded), KEEP_FOLDERS)
        quar = [q for q in quar if not kept_folder(q["path"])]
    total = sum(os.path.getsize(t["src"]) for t in todo)
    log.info("to place: %d files (%.1f GB); to quarantine: %d NAS files", len(todo), total / 1e9, len(quar))
    if dry_run:
        return {"place": len(todo), "place_gb": round(total / 1e9, 1), "quarantine": len(quar),
                "sample": [str(t["dest"]) for t in todo[:10]]}
    if not todo and not quar:
        return {"placed": 0, "quarantined": 0}

    snap = request("snapshot.create", share="photo", desc="takeout before placement")
    if not snap.startswith("ok"):
        raise SystemExit(f"snapshot failed, nothing changed: {snap}")
    log.info("snapshot: %s", snap)
    stopped = request("pkg.stop", package="SynologyPhotos").startswith("ok")
    notify("Copying into Synology Photos", f"{len(todo):,} files ({total / 1e9:.0f} GB). Snapshot {snap[3:]} taken. "
           "Synology Photos is paused until the copy is done.")
    manifest = WORK / "state" / f"placement-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    t0, done_bytes = time.time(), 0
    try:
        with open(manifest, "a") as mf:
            for i, t in enumerate(todo):
                t["dest"].parent.mkdir(parents=True, exist_ok=True)
                for d in (t["dest"].parent, *t["dest"].parent.parents):
                    if d == PHOTO_ROOT:
                        break
                    if d.stat().st_uid != OWNER[0]:
                        os.chown(d, *OWNER)
                if not t["dest"].exists():        # an existing one is identical (checked in planning)
                    _copy(t["src"], t["dest"])
                c.execute("INSERT OR REPLACE INTO placed VALUES (?,?,?)", (t["id"], str(t["dest"]), time.time()))
                mf.write(json.dumps({"op": "place", "item": t["id"], "dest": str(t["dest"])}) + "\n")
                done_bytes += os.path.getsize(t["dest"])
                if i % 1000 == 999:
                    rate = done_bytes / (time.time() - t0)
                    log.info("placed %d / %d (%.0f MB/s, ETA %.1f h)", i + 1, len(todo), rate / 1e6,
                             (total - done_bytes) / rate / 3600)
            for q in quar:
                src = Path(q["path"])
                if not src.exists():
                    continue
                rel = src.relative_to(PHOTO_ROOT)
                dst = QUAR / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst = dst.with_name(_with_suffix(dst.name, int(time.time())))
                h = _copy(str(src), dst)
                if h != _file_xxh(src):
                    raise IOError(f"quarantine copy differs: {src}")
                src.unlink()
                c.execute("INSERT OR REPLACE INTO quarantined VALUES (?,?,?,?)", (q["id"], str(src), str(dst), time.time()))
                mf.write(json.dumps({"op": "quarantine", "nas": q["id"], "from": str(src), "to": str(dst)}) + "\n")
    finally:
        _write_undo(c, manifest)
        if stopped:
            request("pkg.start", package="SynologyPhotos")
    idx = request("photos.index", path=str(DEST))
    n_p = c.execute("SELECT count(*) FROM placed").fetchone()[0]
    n_q = c.execute("SELECT count(*) FROM quarantined").fetchone()[0]
    notify("Copied into Synology Photos", f"{n_p:,} files placed in 'Google Photos', {n_q:,} NAS duplicates in "
           f"quarantine. Indexing: {idx}. Undo script: state/undo-placement.sh")
    return {"placed": n_p, "quarantined": n_q, "index": idx}


def _write_undo(c, manifest: Path) -> None:
    lines = ["#!/bin/sh", "# Undo the Takeout placement: removes placed files, returns quarantined ones.",
             f"# Generated {time.strftime('%Y-%m-%d %H:%M:%S')} from {manifest.name}", "set -u"]
    for r in c.execute("SELECT dest FROM placed"):
        lines.append(f"rm -f -- {shlex.quote(r[0])}")
    for r in c.execute("SELECT src, dest FROM quarantined"):
        lines.append(f"mkdir -p -- {shlex.quote(os.path.dirname(r[0]))} && mv -n -- {shlex.quote(r[1])} {shlex.quote(r[0])}")
    p = WORK / "state" / "undo-placement.sh"
    p.write_text("\n".join(lines) + "\n")
    p.chmod(0o700)


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(run(dry_run="--dry-run" in sys.argv))
