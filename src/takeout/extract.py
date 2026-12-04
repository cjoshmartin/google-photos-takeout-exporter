"""Stage 3c: extract the planned items into takeout-work/staging (never into the photo share).

- One zip at a time, members in the zip's physical order (sequential reads/writes suit the SMR disk).
- Each file is written to a temp name, hashed (xxh3-128) while writing, CRC-checked by zipfile, then
  renamed into place. Staging names are '<item id>.<ext>' so odd Takeout names can't cause trouble;
  the real name is restored at placement.
- Extensionless files get their type from their first bytes.
- Resumable: items already in `extracted` are skipped; a half-written temp file is simply rewritten.
- Stops if free space would fall under FREE_FLOOR.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
import zipfile
from pathlib import Path

import xxhash

from .inventory import WORK, ZIPS, connect
from .notify import notify

log = logging.getLogger("extract")
STAGING = WORK / "staging"
FREE_FLOOR = 100 * 10**9
CHUNK = 1 << 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS extracted (
    item_id INTEGER PRIMARY KEY,
    path    TEXT NOT NULL,      -- relative to STAGING
    ext     TEXT NOT NULL,      -- real type extension (sniffed for extensionless files)
    xxh3    TEXT NOT NULL,
    t       REAL NOT NULL
);
"""

MAGIC = [(b"\xff\xd8\xff", "jpg"), (b"\x89PNG", "png"), (b"GIF8", "gif"), (b"RIFF", "webp"),
         (b"II*\x00", "tif"), (b"MM\x00*", "tif")]


def sniff(head: bytes) -> str | None:
    for sig, ext in MAGIC:
        if head.startswith(sig):
            return ext
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"hevc", b"heim", b"heis"):
            return "heic"
        if brand == b"avif":
            return "avif"
        if brand == b"qt  ":
            return "mov"
        return "mp4"
    return None


def staging_rel(item_id: int, ext: str) -> str:
    return f"{item_id // 1000:03d}/{item_id}.{ext}"


def extract_all() -> dict:
    c = connect()
    c.executescript(SCHEMA)
    STAGING.mkdir(parents=True, exist_ok=True)
    todo = c.execute("""SELECT i.id, i.kind, i.fname, i.taken_utc, m.zip, m.name, m.size, m.crc FROM item i
                        JOIN member m ON m.id = i.member_id
                        WHERE i.skip IS NULL AND i.id NOT IN (SELECT item_id FROM extracted)
                        ORDER BY m.zip, m.id""").fetchall()
    total = sum(r["size"] for r in todo)
    log.info("to extract: %d files, %.1f GB", len(todo), total / 1e9)
    if not todo:
        return {"extracted": 0}
    notify("Unzipping started", f"{len(todo):,} files, {total / 1e9:.0f} GB into takeout-work/staging.", "low")
    done_bytes, t0, last_log = 0, time.time(), 0.0
    by_zip: dict[str, list] = {}
    for r in todo:
        by_zip.setdefault(r["zip"], []).append(r)
    for zname, items in by_zip.items():
        need = sum(r["size"] for r in items)
        free = shutil.disk_usage(STAGING).free
        if free - need < FREE_FLOOR:
            notify("Unzipping paused: disk space", f"{free / 1e9:.0f} GB free, {zname} needs {need / 1e9:.0f} GB.", "high")
            raise SystemExit(f"not enough free space for {zname}")
        with zipfile.ZipFile(ZIPS / zname) as z:
            infos = {i.filename: i for i in z.infolist()}
            order = sorted(items, key=lambda r: infos[r["name"]].header_offset)
            for r in order:
                info = infos[r["name"]]
                if info.file_size != r["size"] or info.CRC != r["crc"]:
                    raise RuntimeError(f"{zname}:{r['name']} changed since indexing")
                ext = (r["fname"].rsplit(".", 1)[-1].lower() if "." in r["fname"] else "")
                tmp = STAGING / f".tmp-{r['id']}"
                h = xxhash.xxh3_128()
                head = b""
                with z.open(info) as src, open(tmp, "wb") as dst:   # zipfile raises on CRC mismatch
                    while chunk := src.read(CHUNK):
                        if not head:
                            head = chunk[:16]
                        h.update(chunk)
                        dst.write(chunk)
                if not ext or ext == "fullsizerender" or r["kind"] == "other":
                    ext = sniff(head) or ext or "bin"
                rel = staging_rel(r["id"], ext)
                dest = STAGING / rel
                dest.parent.mkdir(exist_ok=True)
                os.replace(tmp, dest)
                if r["taken_utc"]:
                    os.utime(dest, (r["taken_utc"], r["taken_utc"]))
                c.execute("INSERT OR REPLACE INTO extracted VALUES (?,?,?,?,?)",
                          (r["id"], rel, ext, h.hexdigest(), time.time()))
                done_bytes += r["size"]
                if time.time() - last_log > 60:
                    last_log = time.time()
                    rate = done_bytes / max(1, time.time() - t0)
                    log.info("%.1f / %.1f GB (%.0f MB/s), ETA %.1f h", done_bytes / 1e9, total / 1e9, rate / 1e6,
                             (total - done_bytes) / max(rate, 1) / 3600)
        log.info("%s done", zname)
    n = c.execute("SELECT count(*) FROM extracted").fetchone()[0]
    notify("Unzipping finished", f"{n:,} files in staging ({(time.time() - t0) / 3600:.1f} h).")
    return {"extracted": n}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(extract_all())
