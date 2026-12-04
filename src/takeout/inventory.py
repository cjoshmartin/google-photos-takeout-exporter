"""Stage 3a: index every zip member and read every Google metadata sidecar, without extracting anything.

Read-only on the zips. Writes only /work/state/import.db. Idempotent: a zip already indexed is skipped.

Tables
  member   one row per file in any zip (path inside the zip, size, CRC-32, kind)
  sidecar  the JSON text of each *.json sidecar (101k small files; kept in SQLite instead of on disk)
"""
from __future__ import annotations

import logging
import os
import sqlite3
import unicodedata
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path, PurePosixPath

log = logging.getLogger("inventory")
WORK = Path(os.environ.get("WORK", "/work"))
ZIPS = WORK / "zips"
DB_PATH = WORK / "state" / "import.db"

IMAGE_EXT = {"jpg", "jpeg", "heic", "heif", "png", "gif", "webp", "avif", "tif", "tiff", "bmp",
             "arw", "nef", "cr2", "cr3", "dng", "orf", "rw2", "raf", "fullsizerender"}
VIDEO_EXT = {"mp4", "mov", "m4v", "mp", "3gp", "mkv", "avi", "mpeg", "mpg", "wmv", "mts", "m2ts", "webm"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS zip_done (zip TEXT PRIMARY KEY, members INTEGER, sidecars INTEGER, t REAL);
CREATE TABLE IF NOT EXISTS member (
    id      INTEGER PRIMARY KEY,
    zip     TEXT NOT NULL,
    name    TEXT NOT NULL,          -- path inside the zip, as stored
    npath   TEXT NOT NULL,          -- NFC-normalised path below 'Google Photos/'
    folder  TEXT NOT NULL,          -- first folder below 'Google Photos/' (e.g. 'Photos from 2019' or an album)
    fname   TEXT NOT NULL,          -- file name (NFC)
    ext     TEXT NOT NULL,          -- lower-case extension without the dot
    kind    TEXT NOT NULL,          -- image | video | sidecar | album_meta | other
    size    INTEGER NOT NULL,
    crc     INTEGER NOT NULL,
    dos_time TEXT,                  -- zip entry timestamp (Google sets it to the upload/creation time)
    UNIQUE(zip, name)
);
CREATE INDEX IF NOT EXISTS member_content ON member(size, crc);
CREATE INDEX IF NOT EXISTS member_folder ON member(folder, fname);
CREATE TABLE IF NOT EXISTS sidecar (member_id INTEGER PRIMARY KEY, json TEXT NOT NULL);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), timeout=60, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    return c


def kind_of(fname: str, ext: str) -> str:
    if ext == "json":
        return "album_meta" if fname in ("metadata.json", "print-subscriptions.json", "shared_album_comments.json",
                                         "user-generated-memory-titles.json") else "sidecar"
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    return "other"


def split_path(name: str) -> tuple[str, str, str] | None:
    """('npath', 'folder', 'fname') below 'Google Photos/', or None for anything else (dirs, other products)."""
    p = PurePosixPath(unicodedata.normalize("NFC", name))
    parts = p.parts
    if "Google Photos" not in parts:
        return None
    i = parts.index("Google Photos")
    rest = parts[i + 1:]
    if not rest:
        return None
    folder = rest[0] if len(rest) > 1 else ""
    return "/".join(rest), folder, rest[-1]


def unsafe(name: str) -> str | None:
    """Reason a zip member must never be written to disk (zip-slip etc.), or None."""
    if name.startswith("/") or "\\" in name or any(x in ("..", "") for x in name.rstrip("/").split("/")):
        return "unsafe path"
    return None


def _index_zip(zip_path: str) -> tuple[str, list[tuple], list[tuple[str, str]], list[str]]:
    rows, sidecars, problems = [], [], []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            if (why := unsafe(info.filename)):
                problems.append(f"{info.filename}: {why}"); continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                problems.append(f"{info.filename}: symlink"); continue
            sp = split_path(info.filename)
            if not sp:
                problems.append(f"{info.filename}: outside Google Photos"); continue
            npath, folder, fname = sp
            ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
            k = kind_of(fname, ext)
            dt = "%04d-%02d-%02d %02d:%02d:%02d" % info.date_time
            rows.append((os.path.basename(zip_path), info.filename, npath, folder, fname, ext, k,
                         info.file_size, info.CRC, dt))
            if k == "sidecar":
                if info.file_size > 1_000_000:
                    problems.append(f"{info.filename}: sidecar too large ({info.file_size})"); continue
                sidecars.append((info.filename, z.read(info).decode("utf-8", "replace")))
    return os.path.basename(zip_path), rows, sidecars, problems


def index_all(procs: int = 4) -> dict:
    c = connect()
    done = {r["zip"] for r in c.execute("SELECT zip FROM zip_done")}
    todo = [str(p) for p in sorted(ZIPS.glob("*.zip")) if p.name not in done]
    log.info("indexing %d zip(s), %d already done", len(todo), len(done))
    with ProcessPoolExecutor(procs) as ex:
        for zname, rows, sidecars, problems in ex.map(_index_zip, todo):
            c.execute("BEGIN")
            c.executemany("INSERT OR IGNORE INTO member(zip,name,npath,folder,fname,ext,kind,size,crc,dos_time)"
                          " VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            ids = dict(c.execute("SELECT name, id FROM member WHERE zip=?", (zname,)).fetchall())
            c.executemany("INSERT OR REPLACE INTO sidecar(member_id, json) VALUES (?,?)",
                          [(ids[n], j) for n, j in sidecars])
            c.execute("INSERT OR REPLACE INTO zip_done VALUES (?,?,?,strftime('%s','now'))",
                      (zname, len(rows), len(sidecars)))
            c.execute("COMMIT")
            for p in problems[:20]:
                log.warning("%s: %s", zname, p)
            log.info("%s: %d members, %d sidecars, %d skipped", zname, len(rows), len(sidecars), len(problems))
    return {k: v for k, v in c.execute("SELECT kind, count(*) FROM member GROUP BY kind").fetchall()}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(index_all())
