"""Stage 4a: read (never write) the metadata of every staged Takeout file and every media file already in
/volume1/photo. Feeds the dedupe stage (dimensions, dates, camera, Live Photo IDs) and the metadata
stage (which fields are missing).

Tables
  nasfile  one row per media file in the photo share (path, size, mtime)
  probe    exiftool JSON per file; src = 'item' (staged Takeout file) or 'nas'
"""
from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .exif import ExifTool
from .extract import STAGING
from .inventory import IMAGE_EXT, VIDEO_EXT, connect

log = logging.getLogger("probe")
PHOTO_ROOT = Path(os.environ.get("PHOTO_ROOT", "/volume1/photo"))
SKIP_DIRS = {"@eaDir", "#recycle", "#snapshot", "@tmp", ".DS_Store"}
TAGS = ["-FileType", "-MIMEType", "-ImageWidth", "-ImageHeight", "-Orientation", "-DateTimeOriginal",
        "-SubSecTimeOriginal", "-OffsetTimeOriginal", "-CreateDate", "-ModifyDate", "-GPSLatitude",
        "-GPSLongitude", "-GPSAltitude", "-ImageDescription", "-XMP:Description", "-Caption-Abstract",
        "-Rating", "-Subject", "-Keywords", "-Make", "-Model", "-ContentIdentifier", "-Duration",
        "-QuickTime:CreationDate"]
PROCS = int(os.environ.get("PROBE_PROCS", "4"))
BATCH = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS nasfile (
    id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL,
    ext TEXT NOT NULL, kind TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS probe (
    src TEXT NOT NULL, ref INTEGER NOT NULL, json TEXT NOT NULL, PRIMARY KEY (src, ref));
"""


def scan_nas(c) -> int:
    """Inventory the photo share (media only). Re-scanned each run; ids stay stable by path."""
    n = 0
    c.execute("BEGIN")
    seen = set()
    for root, dirs, files in os.walk(PHOTO_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith("@")]
        for f in files:
            ext = f.rsplit(".", 1)[-1].lower() if "." in f else ""
            kind = "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else None
            if not kind:
                continue
            p = os.path.join(root, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            seen.add(p)
            c.execute("INSERT INTO nasfile(path,size,mtime,ext,kind) VALUES (?,?,?,?,?) ON CONFLICT(path) DO "
                      "UPDATE SET size=excluded.size, mtime=excluded.mtime", (p, st.st_size, st.st_mtime, ext, kind))
            n += 1
    gone = [r[0] for r in c.execute("SELECT path FROM nasfile") if r[0] not in seen]
    c.executemany("DELETE FROM nasfile WHERE path=?", [(p,) for p in gone])
    c.execute("COMMIT")
    log.info("photo share: %d media files (%d no longer present)", n, len(gone))
    return n


def probe_all() -> dict:
    c = connect()
    c.executescript(SCHEMA)
    scan_nas(c)
    jobs = [("item", r[0], str(STAGING / r[1])) for r in c.execute(
        "SELECT item_id, path FROM extracted WHERE item_id NOT IN (SELECT ref FROM probe WHERE src='item')")]
    jobs += [("nas", r[0], r[1]) for r in c.execute(
        "SELECT id, path FROM nasfile WHERE id NOT IN (SELECT ref FROM probe WHERE src='nas')")]
    log.info("to probe: %d files", len(jobs))
    batches = [jobs[i:i + BATCH] for i in range(0, len(jobs), BATCH)]
    tools = [ExifTool() for _ in range(PROCS)]
    t0, done = time.time(), 0

    def work(args):
        k, batch = args
        et = tools[k % PROCS]
        res = {d.get("SourceFile"): d for d in et.json([b[2] for b in batch], *TAGS)}
        return [(src, ref, json.dumps(res.get(path, {"error": "no output"}), separators=(",", ":")))
                for src, ref, path in batch]

    try:
        with ThreadPoolExecutor(PROCS) as ex:
            for rows in ex.map(work, enumerate(batches)):
                c.executemany("INSERT OR REPLACE INTO probe VALUES (?,?,?)", rows)
                done += len(rows)
                if done % 5000 < BATCH:
                    log.info("probed %d / %d (%.1f files/s)", done, len(jobs), done / (time.time() - t0))
    finally:
        for t in tools:
            t.close()
    return {"probed": done, "seconds": round(time.time() - t0)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(probe_all())
