"""Stage 7: put the keepers into /volume1/photo/Google Photos/YYYY/MM and move NAS duplicates to quarantine.

THE ONLY STAGE THAT CHANGES THE PHOTO SHARE. Order of operations:
  1. snapshot of the photo share (host agent) - abort if it fails
  2. stop Synology Photos so nothing half-copied is indexed (your 'pause indexing during import')
  3. copy each keeper (temp name, fsync, size check, rename), owner nasuser:users, mtime kept;
     Live Photo still + video land in the same folder with the same base name;
     a name clash with different content gets ' (2)', ' (3)'... (applied to both halves of a pair)
     a better copy of a photo in one of your folders goes into that folder instead, under the old file's name
     (the old file is quarantined first; see dedupe.relocations); a better NAS file loose at the top level is
     moved there the same way, one from another folder of yours is copied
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
from .dedupe import KEEP_FOLDERS, kept_folder, relocations, user_folder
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
CREATE TABLE IF NOT EXISTS relocated (nas_id INTEGER PRIMARY KEY, dest TEXT NOT NULL, t REAL NOT NULL);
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
    # a "pair" is folder + name stem, so two different photos Google gave the same name land in one; their
    # names would collide inside the pair (the second copy was skipped as "already there"): place them singly
    for k in [k for k, ms in groups.items() if len(ms) > 1]:
        names = [_target_name(m["fname"], m["ext"]).lower() for m in groups[k]]
        if len(set(names)) < len(names) or sum(m["kind"] == "image" for m in groups[k]) > 1:
            for m in groups.pop(k):
                groups[f"single:{m['id']}"] = [m]
    reloc = {r["ref"]: r for r in relocations(c) if r["src"] == "item"}
    out, taken = [], set()
    for members in groups.values():
        still = next((m for m in members if m["kind"] == "image"), members[0])
        rl = next((reloc[m["id"]] for m in members if m["id"] in reloc), None)
        if rl:                                          # into your folder, in place of the photo it beat
            folder = Path(rl["folder"])
            names = [f"{rl['stem']}.{m['ext']}" for m in members]
            replaced = {p.lower() for p in [rl["replaced_path"], *_nas_live_paths(c, rl["replaces"], aside_only=True)]}
        else:
            ld = still["local_dt"] or next((m["local_dt"] for m in members if m["local_dt"]), None)
            folder = DEST / (f"{ld[:4]}/{ld[5:7]}" if ld else UNDATED)
            names = [_target_name(m["fname"], m["ext"]) for m in members]
            replaced = set()
        n = 1
        while True:
            cand = names if n == 1 else [_with_suffix(x, n) for x in names]
            clash = False
            for m, name in zip(members, cand):
                p = folder / name
                if str(p).lower() in taken:             # case-insensitive: SMB clients see IMG.jpg = IMG.JPG
                    clash = True
                elif str(p).lower() in replaced:        # quarantined just before this file is copied
                    continue
                elif p.exists() and _file_xxh(p) != _file_xxh(STAGING / m["path"]):
                    clash = True
            if not clash:
                break
            n += 1
        for m, name in zip(members, cand):
            taken.add(str(folder / name).lower())
            out.append({"id": m["id"], "src": str(STAGING / m["path"]), "dest": folder / name,
                        "replaces": (rl["replaces"], rl["replaced_path"]) if rl else None})
    return out


def _nas_live_paths(c, nas_id: int, aside_only: bool = False) -> list[str]:
    """Paths of the Live Photo video beside a NAS still (same folder and name); aside_only: only those set to
    go to quarantine with it."""
    r = c.execute("SELECT path FROM nasfile WHERE id=?", (nas_id,)).fetchone()
    stem = r["path"].rsplit(".", 1)[0]
    rows = c.execute("""SELECT n.path, d.action FROM nasfile n LEFT JOIN decision d ON d.src='nas' AND d.ref=n.id
                        WHERE n.kind='video' AND n.path LIKE ? ESCAPE '\\'""",
                     (stem.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%",)).fetchall()
    return [p for p, a in rows if not aside_only or a == "quarantine"]


def _quarantine(c, mf, nas_id: int, path: str) -> None:
    """Copy a NAS file to quarantine, verify, delete it from the photo share; recorded for undo."""
    src = Path(path)
    if not src.exists() or c.execute("SELECT 1 FROM quarantined WHERE nas_id=?", (nas_id,)).fetchone():
        return
    if kept_folder(path):
        log.warning("not quarantining %s: always-kept folder", path)
        return
    dst = QUAR / src.relative_to(PHOTO_ROOT)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst = dst.with_name(_with_suffix(dst.name, int(time.time())))
    h = _copy(str(src), dst)
    if h != _file_xxh(src):
        raise IOError(f"quarantine copy differs: {src}")
    src.unlink()
    c.execute("INSERT OR REPLACE INTO quarantined VALUES (?,?,?,?)", (nas_id, str(src), str(dst), time.time()))
    mf.write(json.dumps({"op": "quarantine", "nas": nas_id, "from": str(src), "to": str(dst)}) + "\n")


def plan_nas_relocations(c) -> list[dict]:
    """Kept NAS files that go into one of your folders in place of a photo they beat: one loose at the top
    level is moved (copied, then the original quarantined), one from another folder of yours is copied."""
    out, taken = [], set()
    for r in relocations(c):
        if r["src"] != "nas" or c.execute("SELECT 1 FROM relocated WHERE nas_id=?", (r["ref"],)).fetchone():
            continue
        src = c.execute("SELECT path FROM nasfile WHERE id=?", (r["ref"],)).fetchone()["path"]
        name, n = f"{r['stem']}.{r['ext']}", 1
        while True:
            p = Path(r["folder"]) / (name if n == 1 else _with_suffix(name, n))
            if str(p).lower() not in taken and (str(p).lower() == r["replaced_path"].lower() or not p.exists()):
                break
            n += 1
        taken.add(str(p).lower())
        out.append({"nas": r["ref"], "src": src, "dest": p, "replaces": (r["replaces"], r["replaced_path"]),
                    "move": user_folder(src) is None})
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
    nas_moves = plan_nas_relocations(c)
    into = [t for t in todo if t["replaces"]] + nas_moves
    total = sum(os.path.getsize(t["src"]) for t in todo)
    log.info("to place: %d files (%.1f GB), %d of them into your folders in place of a lesser copy; NAS files "
             "moved/copied into your folders: %d; to quarantine: %d NAS files", len(todo), total / 1e9,
             len(into) - len(nas_moves), len(nas_moves), len(quar))
    if dry_run:
        return {"place": len(todo), "place_gb": round(total / 1e9, 1), "quarantine": len(quar),
                "into_your_folders": len(into), "into_sample": [f"{t['dest']} (replaces {t['replaces'][1]})" for t in into[:10]],
                "sample": [str(t["dest"]) for t in todo[:10]]}
    if not todo and not quar and not nas_moves:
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
                if t["replaces"]:                 # your folder's lesser copy goes to quarantine first
                    _quarantine(c, mf, *t["replaces"])
                    for vp in _nas_live_paths(c, t["replaces"][0], aside_only=True):
                        _quarantine(c, mf, c.execute("SELECT id FROM nasfile WHERE path=?", (vp,)).fetchone()[0], vp)
                if not t["dest"].exists():        # an existing one is identical (checked in planning)
                    _copy(t["src"], t["dest"])
                elif _file_xxh(t["dest"]) != _file_xxh(Path(t["src"])):
                    raise IOError(f"{t['dest']} exists with other contents; not placing {t['src']}")
                c.execute("INSERT OR REPLACE INTO placed VALUES (?,?,?)", (t["id"], str(t["dest"]), time.time()))
                mf.write(json.dumps({"op": "place", "item": t["id"], "dest": str(t["dest"])}) + "\n")
                done_bytes += os.path.getsize(t["dest"])
                if i % 1000 == 999:
                    rate = done_bytes / (time.time() - t0)
                    log.info("placed %d / %d (%.0f MB/s, ETA %.1f h)", i + 1, len(todo), rate / 1e6,
                             (total - done_bytes) / rate / 3600)
            for t in nas_moves:                   # better NAS copies into your folders
                _quarantine(c, mf, *t["replaces"])
                if not t["dest"].exists():
                    _copy(t["src"], t["dest"])
                c.execute("INSERT OR REPLACE INTO relocated VALUES (?,?,?)", (t["nas"], str(t["dest"]), time.time()))
                mf.write(json.dumps({"op": "relocate", "nas": t["nas"], "from": t["src"], "dest": str(t["dest"])}) + "\n")
                if t["move"]:                     # loose at the top level: it now lives in your folder
                    _quarantine(c, mf, t["nas"], t["src"])
            for q in quar:
                _quarantine(c, mf, q["id"], q["path"])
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
    for r in c.execute("SELECT dest FROM placed UNION ALL SELECT dest FROM relocated"):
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
