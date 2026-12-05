"""Stage 3e: give staged images the extension that matches their contents.

Google Takeout keeps the uploaded file's name even when Google converted the file: in one real
export, 16k `.heic`, 3k `.png` and every `.arw`/`.nef`/`.cr2`/`.dng` file were really JPEGs. With
the wrong extension, the HEIC/RAW decoders fail (no fingerprint, so no look-alike matching),
exiftool refuses to write metadata ("Not a valid HEIC (looks more like a JPEG)"), and photo apps
may not show the file.

Uses the content type exiftool already recorded in the probe stage (`File:FileType`). Only images
are renamed: MOV/MP4/M4V/3GP share one container format and every tool here reads them either way.
The placement stage names the file after the new extension (IMG_1234.HEIC -> IMG_1234.jpg).
Staging only; nothing in the photo share is touched.
"""
from __future__ import annotations

import json
import logging
import os
import time

from .extract import STAGING, staging_rel
from .inventory import connect

log = logging.getLogger("fixext")

# exiftool File:FileType (detected from the content) -> extension for that format
CONTENT_EXT = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "HEIC": "heic", "HEIF": "heic", "AVIF": "avif",
               "TIFF": "tif", "WEBP": "webp", "Extended WEBP": "webp", "WEBP (lossless)": "webp", "BMP": "bmp"}
# extensions that name the same format
SAME = {"jpeg": "jpg", "jpe": "jpg", "tiff": "tif", "heif": "heic", "hif": "heic"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS renamed (item_id INTEGER PRIMARY KEY, old_ext TEXT NOT NULL, new_ext TEXT NOT NULL,
                                    t REAL NOT NULL);
"""


def family(ext: str) -> str:
    ext = (ext or "").lower()
    return SAME.get(ext, ext)


def run() -> dict:
    c = connect()
    c.executescript(SCHEMA)
    rows = c.execute("""SELECT e.item_id, e.path, e.ext, p.json FROM extracted e
                        JOIN probe p ON p.src='item' AND p.ref=e.item_id""").fetchall()
    todo = []
    for r in rows:
        ft = json.loads(r["json"] or "{}").get("File:FileType")
        new = CONTENT_EXT.get(ft)
        if new and family(r["ext"]) != new:
            todo.append((r["item_id"], r["path"], r["ext"], new))
    log.info("%d staged images have an extension that doesn't match their contents", len(todo))
    moved = 0
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    redo = [(t, sql) for t, sql in (("phash", "DELETE FROM phash WHERE src='item' AND ref=?"),
                                    ("idh", "DELETE FROM idh WHERE src='item' AND ref=?"),
                                    ("meta", "DELETE FROM meta WHERE item_id=? AND error IS NOT NULL"))
            if t in tables]
    c.execute("BEGIN")
    try:
        for i, (item_id, rel, old, new) in enumerate(todo):
            src, dst_rel = STAGING / rel, staging_rel(item_id, new)
            dst = STAGING / dst_rel
            if src.exists():
                os.rename(src, dst)
            elif not dst.exists():                  # neither name: leave it for the extract stage to report
                log.warning("item %d: staged file missing (%s)", item_id, rel)
                continue
            c.execute("UPDATE extracted SET path=?, ext=? WHERE item_id=?", (dst_rel, new, item_id))
            c.execute("INSERT OR IGNORE INTO renamed VALUES (?,?,?,?)", (item_id, old, new, time.time()))
            # results that depended on the old extension are redone by the later stages
            for _, sql in redo:
                c.execute(sql, (item_id,))
            moved += 1
            if i % 500 == 499:
                c.execute("COMMIT")
                c.execute("BEGIN")
                log.info("  %d / %d", i + 1, len(todo))
    finally:
        c.execute("COMMIT")
    by = dict(c.execute("SELECT old_ext || '->' || new_ext, count(*) FROM renamed GROUP BY 1").fetchall())
    return {"renamed_now": moved, "renamed_total": sum(by.values()), **by}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(run())
