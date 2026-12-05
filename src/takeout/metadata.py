"""Stage 6: write Google's metadata into the staged files that will be placed. Fills only missing fields.

Per file (PLAN.md §7 stage 4, your decisions in §2):
  capture time   images: EXIF DateTimeOriginal/CreateDate/OffsetTimeOriginal from Google's photoTakenTime,
                 converted to local time (time zone from GPS, else DEFAULT_TZ / TZ)
                 videos: QuickTime CreateDate (UTC, per the QuickTime spec) + Keys:CreationDate (local+offset)
  GPS            only if the file has none and Google's is non-zero
  description    only if the file has none
  favorite       XMP Rating = 5 (if no rating yet)
  archived       XMP Subject/keyword 'archived'
  file time      set to the capture time (Synology Photos falls back on it for PNG/GIF)
Formats exiftool cannot write (AVI, MKV, WMV, MPEG, BMP, ...) only get the file time.
The resulting local capture date decides the destination folder (Google Photos/YYYY/MM).
"""
from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .exif import ExifTool
from .extract import STAGING
from .inventory import connect

log = logging.getLogger("metadata")
DEFAULT_TZ = os.environ.get("DEFAULT_TZ") or os.environ.get("TZ") or "UTC"   # for photos without GPS
WRITABLE = {"jpg", "jpeg", "heic", "heif", "png", "tif", "tiff", "webp", "gif", "mp4", "mov", "m4v", "mp",
            "3gp", "arw", "nef", "cr2", "dng", "avif"}
VIDEO = {"mp4", "mov", "m4v", "mp", "3gp", "mkv", "avi", "mpeg", "mpg", "wmv", "webm", "mts", "m2ts"}
ZERO = (None, "", "0000:00:00 00:00:00")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    item_id INTEGER PRIMARY KEY,
    local_dt TEXT,           -- 'YYYY-MM-DD HH:MM:SS' local capture time (decides the folder)
    tz TEXT,
    source TEXT,             -- where local_dt came from: exif | quicktime | google | file_time
    wrote TEXT,              -- JSON list of tags written ([] = nothing missing)
    error TEXT,
    t REAL NOT NULL
);
"""

_tf = None


def _num(v) -> float | None:
    """A GPS value as a number; None when it's missing or not numeric (exiftool gives '' or 'undef' for
    some broken tags)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def tz_for(lat, lon) -> str:
    global _tf
    lat, lon = _num(lat), _num(lon)
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return DEFAULT_TZ
    if _tf is None:
        from timezonefinder import TimezoneFinder
        _tf = TimezoneFinder()
    try:
        return _tf.timezone_at(lng=lon, lat=lat) or DEFAULT_TZ
    except ValueError:                              # out-of-range coordinates
        return DEFAULT_TZ


def _parse(s: str) -> datetime | None:
    """exiftool date 'YYYY:MM:DD HH:MM:SS[.ss][+HH:MM]' -> datetime (aware if an offset is present)."""
    if s in ZERO or not isinstance(s, str):
        return None
    s = s.strip()
    try:
        base = datetime.strptime(s[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    rest = s[19:]
    if rest.startswith("."):
        rest = rest.lstrip(".0123456789")
    if rest[:1] in "+-" and len(rest) >= 6:
        sign = 1 if rest[0] == "+" else -1
        return base.replace(tzinfo=timezone(sign * timedelta(hours=int(rest[1:3]), minutes=int(rest[4:6]))))
    if rest.upper() == "Z":
        return base.replace(tzinfo=timezone.utc)
    return base


def plan_one(item: dict, p: dict) -> tuple[list[str], str | None, str, str]:
    """(exiftool args, local 'YYYY-MM-DD HH:MM:SS' or None, tz name, source)."""
    ext = item["ext"]
    is_video = ext in VIDEO
    flat = _num(p.get("Composite:GPSLatitude"))
    flat = flat if flat is not None else _num(p.get("EXIF:GPSLatitude"))
    flon = _num(p.get("Composite:GPSLongitude"))
    flon = flon if flon is not None else _num(p.get("EXIF:GPSLongitude"))
    has_gps = flat is not None and flon is not None and not (flat == 0 and flon == 0)
    tzname = tz_for(*(flat, flon) if has_gps else (item["lat"], item["lon"]))
    zone = ZoneInfo(tzname)
    g_utc = datetime.fromtimestamp(item["taken_utc"], timezone.utc) if item["taken_utc"] else None
    args: list[str] = []
    local, source = None, "google"

    if is_video:
        qt_local = _parse(p.get("QuickTime:CreationDate"))              # Keys/ItemList, carries an offset
        qt_utc = _parse(p.get("QuickTime:CreateDate"))                   # naive, UTC by spec
        if qt_local and qt_local.tzinfo:
            local, source = qt_local.replace(tzinfo=None), "quicktime"
        elif qt_utc and qt_utc.year > 1970:
            local, source = qt_utc.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None), "quicktime"
        elif g_utc:
            loc = g_utc.astimezone(zone)
            local = loc.replace(tzinfo=None)
            args += [f"-QuickTime:CreateDate={g_utc:%Y:%m:%d %H:%M:%S}",
                     f"-QuickTime:ModifyDate={g_utc:%Y:%m:%d %H:%M:%S}",
                     f"-Keys:CreationDate={loc:%Y:%m:%d %H:%M:%S}{_off(loc)}"]
    else:
        dto = _parse(p.get("EXIF:DateTimeOriginal"))
        if dto:
            local, source = dto.replace(tzinfo=None), "exif"
        elif g_utc:
            loc = g_utc.astimezone(zone)
            local = loc.replace(tzinfo=None)
            stamp = f"{loc:%Y:%m:%d %H:%M:%S}"
            if ext in ("png", "gif", "webp"):
                args += [f"-XMP-exif:DateTimeOriginal={stamp}{_off(loc)}", f"-XMP-xmp:CreateDate={stamp}{_off(loc)}"]
            else:
                args += [f"-EXIF:DateTimeOriginal={stamp}", f"-EXIF:OffsetTimeOriginal={_off(loc)}"]
                if _parse(p.get("EXIF:CreateDate")) is None:
                    args += [f"-EXIF:CreateDate={stamp}", f"-EXIF:OffsetTimeDigitized={_off(loc)}"]

    if not has_gps and item["lat"] is not None:
        lat, lon, alt = item["lat"], item["lon"], item["alt"]
        if is_video:
            coords = f"{lat:.6f}, {lon:.6f}" + (f", {alt:.1f}" if alt else "")
            args += [f"-Keys:GPSCoordinates={coords}", f"-UserData:GPSCoordinates={coords}"]
        else:
            args += [f"-GPSLatitude*={lat:.7f}", f"-GPSLongitude*={lon:.7f}"]
            if alt:
                args += [f"-GPSAltitude*={alt:.1f}"]

    desc = item["description"]
    if desc and not any(p.get(k) for k in ("EXIF:ImageDescription", "XMP:Description", "IPTC:Caption-Abstract")):
        args += [f"-XMP-dc:Description={desc}"] + ([] if is_video else [f"-EXIF:ImageDescription={desc}"])
    if item["favorite"] and not p.get("XMP:Rating") and not p.get("EXIF:Rating"):
        args += ["-XMP-xmp:Rating=5"]
    if item["archived"]:
        subj = p.get("XMP:Subject") or []
        if "archived" not in (subj if isinstance(subj, list) else [subj]):
            args += ["-XMP-dc:Subject+=archived"]

    if local is None and item["dos_time"]:
        local, source = datetime.strptime(item["dos_time"], "%Y-%m-%d %H:%M:%S"), "file_time"
    return args, (f"{local:%Y-%m-%d %H:%M:%S}" if local else None), tzname, source


def _off(dt: datetime) -> str:
    z = dt.strftime("%z")
    return f"{z[:3]}:{z[3:]}" if z else "+00:00"


def run() -> dict:
    c = connect()
    c.executescript(SCHEMA)
    rows = c.execute("""SELECT i.id, i.taken_utc, i.lat, i.lon, i.alt, i.description, i.favorite, i.archived,
                               e.path, e.ext, m.dos_time, p.json FROM decision d
                        JOIN item i ON d.src='item' AND d.ref=i.id JOIN extracted e ON e.item_id=i.id
                        JOIN member m ON m.id=i.member_id LEFT JOIN probe p ON p.src='item' AND p.ref=i.id
                        WHERE d.action IN ('place','review') AND i.id NOT IN (SELECT item_id FROM meta)""").fetchall()
    log.info("metadata for %d files", len(rows))
    tools = [ExifTool() for _ in range(4)]
    t0, stats = time.time(), {"written": 0, "nothing_missing": 0, "not_writable": 0, "errors": 0}

    def work(a):
        n, r = a
        item = dict(r)
        p = json.loads(r["json"] or "{}")
        args, local, tzname, source = plan_one(item, p)
        path = str(STAGING / r["path"])
        err = None
        if args and r["ext"] in WRITABLE:
            out = tools[n % 4].run("-overwrite_original", "-m", *args, path)
            if "1 image files updated" not in out and "1 image files unchanged" not in out:
                err = out.strip()[-300:]
        elif args:
            args = []                                   # can't write this format; file time only
            source += "+not_writable"
        if local:
            ts = datetime.strptime(local, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(tzname)).timestamp()
            os.utime(path, (ts, ts))
        return (r["id"], local, tzname, source, json.dumps([a.split("=")[0] for a in args]), err, time.time())

    try:
        buf: list = []

        def flush():
            # one short transaction per 200 rows: one disk sync instead of 200, and the write lock is held
            # for milliseconds, never while exiftool works (the dashboard needs it to save review choices)
            if buf:
                c.execute("BEGIN")
                c.executemany("INSERT OR REPLACE INTO meta VALUES (?,?,?,?,?,?,?)", buf)
                c.execute("COMMIT")
                buf.clear()
        with ThreadPoolExecutor(4) as ex:
            for i, row in enumerate(ex.map(work, enumerate(rows))):
                buf.append(row)
                if len(buf) >= 200:
                    flush()
                if row[5]:
                    stats["errors"] += 1
                elif "not_writable" in row[3]:
                    stats["not_writable"] += 1
                elif row[4] == "[]":
                    stats["nothing_missing"] += 1
                else:
                    stats["written"] += 1
                if i % 2000 == 1999:
                    log.info("%d / %d (%.1f files/s)", i + 1, len(rows), (i + 1) / (time.time() - t0))
    finally:
        flush()                                   # keep what finished if a file failed
        for t in tools:
            t.close()
    return stats


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(run())
