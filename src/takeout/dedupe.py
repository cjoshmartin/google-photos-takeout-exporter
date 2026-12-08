"""Stage 5: find duplicates among the staged Takeout files and the photo share, and decide what happens.

Nothing is moved here; decisions are written to tables and carried out by the placement stage.

Match types (PLAN.md §2, §19):
  exact        identical bytes (xxh3-128)
  same_pixels  identical image/video data, different metadata (exiftool ImageDataHash, MD5)
               candidates: images with equal 64-bit pHash and equal size; videos with equal size and
               duration (±0.02 s) and the same ContentIdentifier or capture time
  live_motion  the video half of a Live Photo whose still is a duplicate, when the NAS already has a
               video with the same Apple ContentIdentifier (Google sometimes re-wraps MOV as MP4)
  same_name    a look-alike group that is one photo in several copies: every file has the same name once a
               counter like "(1)", " (2)" or "_1" and the extension are removed, at least one file has the
               plain name, and all were taken in the same second (e.g. DSC_0398.JPG, DSC_0398(1).JPG and
               DSC_0398.NEF). Automatic: the best-quality copy is kept.
  timelapse_copy  a look-alike group of a camera's frames (a time-lapse, burst or sequence) where each frame is
               there twice: the camera's own file and a copy saved again through an iPhone (renamed IMG_1234, same pixels, same second, often
               twice the size). Automatic: the camera's files are kept, so the time-lapse is there once, complete.
  snapchat     a look-alike group with a "Snapchat-..." file and other copies (Snapchat's own saves are named
               like 1411338168473.jpg): automatic, the highest quality is kept; on a tie the Snapchat- file.
  original_name  a look-alike group with one photo under its original name (DSC_0653.JPG) and renamed versions
               of it: "-edited", "_CS_Medium"/"-Large"/"_Thumb", a 13-digit number (1411338168473) or a random name
               (cplA..., a UUID). Automatic: the highest quality is kept (a real RAW, then the most pixels); on a
               tie the original name wins. Several originals that aren't one shot: you decide.
  same_exposure  a look-alike group that is one exposure in several sizes: every file with a capture time has the
               same camera and the same time to the hundredth of a second (EXIF SubSecTimeOriginal; burst shots always
               differ there), files without one have the identical fingerprint, and all have the same aspect ratio.
               Automatic: the highest quality is kept.
  lookalike    64-bit pHash distance ≤ 2 and 256-bit ≤ 6 (test 0.7): you decide (burst shots look alike).
               Frames of a time-lapse are never look-alikes of each other (see find_timelapses), nor are
               GoPro shots of one numbered run taken in different seconds (gopro_sequence). Waiting groups of
               one camera within 5 s that look alike (64-bit ≤ 6) are one burst to review, the best copy of each
               frame suggested. A looser match (64-bit ≤ 4, 256-bit ≤ 16) between files dated a day or more
               apart joins a copy you saved again later; such groups always wait for you.

Keeper order (best quality first; see quality_key): a real RAW file (by its contents: Google's Storage
saver returns "RAW" files that are really JPEGs) > more pixels > lossless (PNG, TIFF) > HEIC/AVIF > JPEG >
other > a file in one of your own NAS folders > for lossy formats the larger file (less compressed) > a copy
already on the NAS > the plain name over a numbered copy > more metadata > older.
Your folders (everything below the photo share's top level except "Google Photos", which placement makes):
a photo there is only set aside for a better one (RAW, pixels, format), and that better one is then put into
your folder in its place (see relocations). Copies as good as the keeper in other folders of yours stay.
Actions: Takeout loser -> not placed. NAS loser -> quarantine (copied to takeout-work/quarantine, then
removed from /photo at placement, after a snapshot). Look-alike members -> wait for review.
Files in KEEP_FOLDERS of the photo share (default: your own folders; see below) are always kept: a group may still set
the other copies aside, but never these (enforce_keep_folders is the last word, also after a review choice).
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import xxhash

from .exif import ExifTool
from .extract import STAGING
from .inventory import connect

log = logging.getLogger("dedupe")
LOOK64, LOOK256 = 2, 6
# a copy re-saved later (resized, recompressed, lightly edited) drifts further; pairs dated a day or more
# apart within these limits are shown to you, never decided automatically
RESAVE64, RESAVE256 = 4, 16
RESAVE_GAP = 86400


def resaved_later(a: tuple, b: tuple, F: dict) -> bool:
    """Dated at least RESAVE_GAP apart: one is a copy saved again later (consecutive shots are close in time)."""
    ta, tb = _seconds(a, F[a]), _seconds(b, F[b])
    return ta is not None and tb is not None and abs(ta - tb) >= RESAVE_GAP
BURST_SECONDS = 5                       # waiting look-alikes this close in time (one camera) are reviewed together
RAW = {"arw", "nef", "cr2", "cr3", "dng", "orf", "rw2", "raf"}
# exiftool File:FileType of camera RAW formats (detected from the contents, never the name)
RAW_TYPES = {"NEF", "NRW", "ARW", "SR2", "SRF", "CR2", "CR3", "CRW", "RAF", "ORF", "ORI", "RW2", "RWL", "PEF", "DNG",
             "SRW", "3FR", "FFF", "IIQ", "X3F", "MRW", "KDC", "DCR", "ERF", "MEF", "MOS", "GPR"}
# then by how much image data the format keeps: lossless, HEIC/AVIF (10-bit), JPEG (8-bit, lossy), the rest
FORMAT_RANK = {"TIFF": 1, "PNG": 1, "HEIC": 2, "HEIF": 2, "AVIF": 2, "JPEG": 3}          # anything else: 4
LOSSY = {"HEIC", "HEIF", "AVIF", "JPEG", "WEBP", "Extended WEBP"}
COUNTER = re.compile(r"\s?\(\d{1,3}\)$")            # "(1)", " (2)": a copy's counter
UNDERSCORE_N = re.compile(r"_\d{1,2}$")                # "_1": a counter only if the name without it is there too
PHOTO_ROOT = "/volume1/photo/"
# folders of the photo share whose files are never set aside, relative to PHOTO_ROOT, ":"-separated
_KEEP_DEFAULT = "SynologyDrive:pimslo:film_photos:go-pro:go-pro-and-sony-camera-before-2021:PhotoLibrary:old_home_videos:HEADSHOTS:example-of-larticulars:videos of me sprialing on my computer"
KEEP_FOLDERS = [d.strip("/") for d in os.environ.get("KEEP_FOLDERS", _KEEP_DEFAULT).split(":") if d.strip("/")]


def kept_folder(path: str) -> str | None:
    """The KEEP_FOLDERS entry this NAS path is in, or None. Case-sensitive, like the file system."""
    rel = path[len(PHOTO_ROOT):] if path.startswith(PHOTO_ROOT) else path
    return next((d for d in KEEP_FOLDERS if rel.startswith(d + "/")), None)


OUR_FOLDERS = {"Google Photos"}                      # made by placement, not by you


def user_folder(path: str) -> str | None:
    """The folder of a NAS file in one of your own folders, else None (loose at the top level of the share,
    in a folder this program makes, or in DSM's @eaDir/#recycle)."""
    if not path.startswith(PHOTO_ROOT):
        return None
    rel = path[len(PHOTO_ROOT):]
    if "/" not in rel:
        return None
    top = rel.split("/", 1)[0]
    if top in OUR_FOLDERS or top.startswith(("@", "#", ".")):
        return None
    return os.path.dirname(path)


def folder_of(k: tuple, f: dict) -> str | None:
    return user_folder(f["path"]) if k[0] == "nas" else None


def always_kept(k: tuple, f: dict) -> bool:
    return k[0] == "nas" and kept_folder(f["path"]) is not None


_kept_cache: tuple = ((), set())


def kept_nas_ids(c) -> set[int]:
    """NAS file ids in KEEP_FOLDERS (cached until the NAS file list changes)."""
    global _kept_cache
    stamp = tuple(c.execute("SELECT count(*), max(id) FROM nasfile").fetchone())
    if _kept_cache[0] != stamp:
        _kept_cache = (stamp, {i for i, p in c.execute("SELECT id, path FROM nasfile") if kept_folder(p)})
    return _kept_cache[1]


def enforce_keep_folders(c, only_groups: set[int] | None = None) -> int:
    """Inside the caller's transaction: every file in KEEP_FOLDERS is a keeper and is kept, whatever a group
    or a review choice says. Returns how many decisions it changed."""
    ids = sorted(kept_nas_ids(c))
    if not ids:
        return 0
    g_sql = "" if only_groups is None else f" AND group_id IN ({','.join(map(str, sorted(only_groups)))})"
    changed = 0
    for i in range(0, len(ids), 900):
        part = ids[i:i + 900]
        q = ",".join("?" * len(part))
        c.execute(f"UPDATE dup_member SET keeper=1 WHERE src='nas' AND keeper=0 AND ref IN ({q}){g_sql}", part)
        changed += c.execute(f"UPDATE decision SET action='keep' WHERE src='nas' AND action<>'keep' AND ref IN ({q})"
                             f"{g_sql}", part).rowcount
    return changed

SCHEMA = """
CREATE TABLE IF NOT EXISTS nashash (id INTEGER PRIMARY KEY, xxh3 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS idh (src TEXT NOT NULL, ref INTEGER NOT NULL, idh TEXT, PRIMARY KEY (src, ref));
DROP TABLE IF EXISTS dup_group;
DROP TABLE IF EXISTS dup_member;
DROP TABLE IF EXISTS decision;
CREATE TABLE dup_group (id INTEGER PRIMARY KEY, type TEXT NOT NULL, status TEXT NOT NULL, note TEXT);
CREATE TABLE dup_member (group_id INTEGER NOT NULL, src TEXT NOT NULL, ref INTEGER NOT NULL,
                         keeper INTEGER NOT NULL, why TEXT,
                         suggested INTEGER,          -- the program's pick (keeper is the current choice)
                         PRIMARY KEY (group_id, src, ref));
CREATE TABLE decision (src TEXT NOT NULL, ref INTEGER NOT NULL, action TEXT NOT NULL, group_id INTEGER,
                       PRIMARY KEY (src, ref));
"""
# review decisions survive re-runs of this stage
KEEP = """CREATE TABLE IF NOT EXISTS review_choice (
    key TEXT PRIMARY KEY,        -- sorted 'src:ref' list of the look-alike group
    keep TEXT NOT NULL,          -- JSON list of 'src:ref' to keep ('all' members = not duplicates)
    t REAL NOT NULL)"""


class UF:
    def __init__(self):
        self.p: dict = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def _xxh(path: str) -> str:
    h = xxhash.xxh3_128()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def load(c) -> dict:
    """All candidate files keyed by (src, ref)."""
    F = {}
    for r in c.execute("""SELECT i.id, i.kind, i.size, i.folder, i.fname, i.taken_utc, i.lat, i.description,
                                 i.pair_key, e.path, e.ext, e.xxh3, p.json FROM item i JOIN extracted e ON e.item_id=i.id
                          LEFT JOIN probe p ON p.src='item' AND p.ref=i.id WHERE i.skip IS NULL"""):
        F[("item", r["id"])] = {"kind": r["kind"] if r["kind"] != "other" else ("video" if r["ext"] in ("mp4", "mov") else "image"),
                                "size": r["size"], "path": str(STAGING / r["path"]), "ext": r["ext"], "xxh3": r["xxh3"],
                                "probe": json.loads(r["json"] or "{}"), "mtime": r["taken_utc"] or 0,
                                "google": (r["taken_utc"] is not None, r["lat"] is not None, r["description"] is not None),
                                "pair": r["pair_key"], "name": f"{r['folder']}/{r['fname']}"}
    for r in c.execute("SELECT n.id, n.path, n.size, n.mtime, n.ext, n.kind, p.json, h.xxh3 FROM nasfile n "
                       "LEFT JOIN probe p ON p.src='nas' AND p.ref=n.id LEFT JOIN nashash h ON h.id=n.id"):
        F[("nas", r["id"])] = {"kind": r["kind"], "size": r["size"], "path": r["path"], "ext": r["ext"],
                               "xxh3": r["xxh3"], "probe": json.loads(r["json"] or "{}"), "mtime": r["mtime"],
                               "google": (False, False, False), "pair": None, "name": r["path"]}
    for r in c.execute("SELECT src, ref, h64, h256, w, h FROM phash WHERE h64 IS NOT NULL"):
        if (k := (r["src"], r["ref"])) in F:
            F[k].update(h64=r["h64"], h256=r["h256"], w=r["w"], h=r["h"])
    return F


def dims(f: dict) -> tuple[int, int]:
    if f.get("w"):
        return f["w"], f["h"]
    p = f["probe"]
    w = p.get("File:ImageWidth") or p.get("QuickTime:ImageWidth") or p.get("EXIF:ImageWidth") or 0
    h = p.get("File:ImageHeight") or p.get("QuickTime:ImageHeight") or p.get("EXIF:ImageHeight") or 0
    return int(w or 0), int(h or 0)


def meta_score(f: dict) -> int:
    p = f["probe"]
    has_date = any(k in p for k in ("EXIF:DateTimeOriginal", "QuickTime:CreationDate")) or \
        (p.get("QuickTime:CreateDate") not in (None, "0000:00:00 00:00:00"))
    has_gps = "Composite:GPSLatitude" in p or "EXIF:GPSLatitude" in p
    has_cam = "EXIF:Model" in p or "QuickTime:Model" in p
    has_desc = any(k in p for k in ("EXIF:ImageDescription", "XMP:Description", "IPTC:Caption-Abstract"))
    g = f["google"]                                    # Google metadata is written into keepers later
    return int(has_date or g[0]) + int(has_gps or g[1]) + int(has_cam) + int(has_desc or g[2])


def file_type(f: dict) -> str:
    return f["probe"].get("File:FileType") or (f.get("ext") or "").upper()


def stem_of(f: dict) -> str:
    name = f["name"].rsplit("/", 1)[-1]
    return (name.rsplit(".", 1)[0] if "." in name else name).lower()


def base_name(f: dict) -> tuple[str, bool]:
    """('dsc_0398', numbered?) for 'Photos from 2018/DSC_0398(1).JPG' (the "(n)" counter only)."""
    stem = stem_of(f)
    base = COUNTER.sub("", stem)
    return base, base != stem


_DTO = re.compile(r"\d{4}:\d\d:\d\d \d\d:\d\d:\d\d")
_OFS = re.compile(r"([+-])(\d\d):?(\d\d)")


def capture_times(k: tuple, f: dict) -> set:
    """Every way this file's capture second can be compared: ('local', 'YYYY:MM:DD HH:MM:SS') from EXIF,
    ('utc', seconds) from Google's time (Takeout files) or from EXIF + its time-zone offset."""
    out = set()
    p = f["probe"]
    dto = p.get("EXIF:DateTimeOriginal")
    if isinstance(dto, str) and _DTO.match(dto) and not dto.startswith("0000"):
        out.add(("local", dto[:19]))
        m = _OFS.match(str(p.get("EXIF:OffsetTimeOriginal") or ""))
        if m:
            sign = 1 if m.group(1) == "+" else -1
            local = datetime.strptime(dto[:19], "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)
            out.add(("utc", int(local.timestamp()) - sign * (int(m.group(2)) * 3600 + int(m.group(3)) * 60)))
    if k[0] == "item" and f.get("mtime"):
        out.add(("utc", int(f["mtime"])))
    return out


def same_second(ta: set, tb: set) -> bool:
    """Taken in the same second: the camera's own times agree when both files have one (Google's time alone
    can be an upload time shared by a whole batch), else any comparable time agrees."""
    la, lb = {t for t in ta if t[0] == "local"}, {t for t in tb if t[0] == "local"}
    if la and lb:
        return bool(la & lb)
    if ta & tb:
        return True
    # one of them has only Google's time, which can be off by the time zone (IMG_6541.PNG taken 00:37:31 local, its
    # copy dated 22:37:31 UTC the day before): a whole number of quarter hours, up to 14 h, apart is the same second
    return any((d := abs(_epoch(x) - _epoch(y))) % 900 == 0 and d <= 14 * 3600 for x in ta for y in tb)


def _epoch(t: tuple) -> int:
    return t[1] if t[0] == "utc" else int(datetime.strptime(t[1], "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


def quality_key(k: tuple, f: dict, compare_size: bool = True) -> tuple:
    """Sort key: the best copy first. compare_size=False for groups of identical image data, where a bigger
    file only means more metadata."""
    ft = file_type(f)
    w, h = dims(f)
    lossy_size = -(f["size"] or 0) if compare_size and ft in LOSSY else 0
    return (0 if ft in RAW_TYPES else 1, -(w * h), FORMAT_RANK.get(ft, 4), 0 if folder_of(k, f) else 1, lossy_size,
            0 if k[0] == "nas" else 1, int(base_name(f)[1]), -meta_score(f), f["mtime"] or 0, f["name"])


def also_kept(k: tuple, ks: list, F: dict, best: tuple) -> bool:
    """Kept beside the group's best copy: in an always-kept folder, or in one of your folders other than the
    best copy's and as good as it (RAW, pixels, format), so no folder of yours loses a photo to a copy elsewhere."""
    if always_kept(k, F[k]):
        return True
    d = folder_of(k, F[k])
    return bool(d) and d != folder_of(best, F[best]) and quality_key(k, F[k])[:3] == quality_key(best, F[best])[:3]


def keeper_key(k: tuple, f: dict) -> tuple:
    return quality_key(k, f)


_FRAME = re.compile(r"^(.*?)(\d+)$")
_DATE_NAME = re.compile(r"(19|20)\d{6}[_-]?$")         # "IMG_20131219_": the number after it is a time of day


def _seconds(k: tuple, f: dict) -> float | None:
    """Capture time in seconds for ordering frames: the camera's local time (+ sub-seconds) when recorded,
    else Google's UTC time. Only differences within one camera's sequence are used."""
    p = f["probe"]
    dto = p.get("EXIF:DateTimeOriginal")
    if isinstance(dto, str) and _DTO.match(dto) and not dto.startswith("0000"):
        t = datetime.strptime(dto[:19], "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        sub = str(p.get("EXIF:SubSecTimeOriginal") or "").strip()
        return t + (float("0." + sub) if sub.isdigit() else 0.0)
    if k[0] == "item" and f.get("mtime"):
        return float(f["mtime"])
    return None


def is_snapchat(f: dict) -> bool:
    return f["name"].rsplit("/", 1)[-1].lower().startswith("snapchat-")


_RENAMED = [re.compile(p, re.I) for p in (
    r"-edited(\(\d+\))?$",                                    # Google Photos' editor
    r"[-_](cs_)?(thumb|small|medium|large)(\(\d+\))?$",       # _CS_Medium, -Large, ...
    r"^1\d{12}(-edited)?(\(\d+\))?$",                         # a millisecond timestamp (Snapchat saves); not 12-digit film scans
    r"^cpl[a-z0-9+_-]{20,}$",                                  # random cplA... names
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",   # UUID names
)]


def renamed(f: dict) -> bool:
    """Not the photo's original name: an edit, a resized export, a timestamp or a random name."""
    return any(p.search(stem_of(f)) for p in _RENAMED)


def same_exposure(ks: list, F: dict) -> bool:
    """One exposure in several sizes (see same_exposure in the module docstring)."""
    def shot(k):
        p = F[k]["probe"]
        d = p.get("EXIF:DateTimeOriginal")
        if not (isinstance(d, str) and _DTO.match(d) and not d.startswith("0000")):
            return None
        return d[:19], str(p.get("EXIF:SubSecTimeOriginal") or "").strip(), p.get("EXIF:Model")
    shots = {k: shot(k) for k in ks}
    timed = {s for s in shots.values() if s}
    if len(timed) != 1 or not next(iter(timed))[1]:
        return False                                   # different moments, or no hundredths to tell bursts apart
    prints = {F[k]["h64"] for k in ks if shots[k]}
    if any(not shots[k] and F[k]["h64"] not in prints for k in ks):
        return False
    ratios = []
    for k in ks:
        w, h = dims(F[k])
        if not w or not h:
            return False
        ratios.append(max(w, h) / min(w, h))
    return max(ratios) - min(ratios) <= 0.01        # same picture, only resized (a crop would change the ratio)


def shot_key(f: dict) -> tuple | None:
    """(camera, camera number, camera second) for a camera-numbered photo (IMG_1234, DSC_0653, not a
    date-time name or a timestamp), else None. A camera gives a number to one shot only."""
    p = f["probe"]
    model, dto = p.get("EXIF:Model"), p.get("EXIF:DateTimeOriginal")
    if not model or not (isinstance(dto, str) and _DTO.match(dto)) or dto.startswith("0000"):
        return None
    b = base_name(f)[0]
    m = _FRAME.match(b)
    if not m or len(m.group(2)) < 3 or _DATETIME_NAME.search(b) or re.fullmatch(r"1\d{12}", b):
        return None
    return str(model), b, dto[:19]


def gopro_sequence(a: tuple, b: tuple, F: dict) -> bool:
    """Two GoPro shots of one run (GOPR3150, GOPR3151), taken in different seconds: a hand-held or interval
    sequence, never duplicates of each other (the irregular intervals keep find_timelapses from seeing it).
    Frames of a GoPro burst share a second and are still compared."""
    fa, fb = F[a], F[b]
    if any("gopro" not in str(f["probe"].get("EXIF:Make") or "").lower() for f in (fa, fb)):
        return False
    ma, mb = _FRAME.match(COUNTER.sub("", stem_of(fa))), _FRAME.match(COUNTER.sub("", stem_of(fb)))
    if not (ma and mb) or ma.group(1) != mb.group(1) or ma.group(2) == mb.group(2):
        return False
    ta, tb = _seconds(a, fa), _seconds(b, fb)
    return ta is not None and tb is not None and int(ta) != int(tb)


_IPHONE_NAME = re.compile(r"^img_\d{4}$")


def resaved_on_iphone(f: dict) -> bool:
    """Another make's photo that went through an iPhone: the iPhone's IMG_1234 name, the camera's EXIF."""
    make = str(f["probe"].get("EXIF:Make") or "")
    return bool(_IPHONE_NAME.match(stem_of(f))) and bool(make) and "apple" not in make.lower()


def timelapse_copies(ks: list, F: dict, tl: dict) -> set | None:
    """The iPhone copies to set aside when a look-alike group is a camera's frames (a time-lapse, a burst, a
    sequence) and iPhone re-saves of them, every copy with the camera's own file of the same frame in the group
    (same second, same size, same picture); else None. The camera's frames are all kept."""
    copies = [k for k in ks if resaved_on_iphone(F[k])]
    originals = [k for k in ks if k not in copies]
    if not copies or not originals:
        return None
    makes = {str(F[k]["probe"].get("EXIF:Make") or "").lower() for k in ks}
    if len(makes) != 1:
        return None                                    # the copies and the frames come from one camera
    for k in copies:
        t = _seconds(k, F[k])
        if t is None or not any(
                (to := _seconds(o, F[o])) is not None and int(to) == int(t) and dims(F[o]) == dims(F[k])
                and _hamming(F[o]["h64"], F[k]["h64"]) <= LOOK64 and _hamming(F[o]["h256"], F[k]["h256"]) <= LOOK256
                for o in originals):
            return None
    return set(copies)


def find_timelapses(F: dict) -> tuple[dict, list]:
    """Frames of time-lapse sequences: {file key: (sequence id, frame number)} and a summary per sequence.

    A sequence is one camera's photos with one name prefix (GoPro "G0042542" -> "g" + 42542, intervalometer
    "DSC_0101" -> "dsc_" + 101) in frame-number order, split where the numbering jumps (> 3) or the gap is
    over 15 minutes. It's a time-lapse when it has 5+ frames over more than 15 s, whose typical (median)
    interval is at least 1 s and 90% of the intervals match it: within ±1 s when the camera records whole seconds (GoPro), else
    within ±0.15 s or ±10%. Faster time-lapses (GoPro 0.5 s: two frames per whole second) count when the
    run averages 0.4-1 s per frame with no pause over 2 s for more than 15 s: a burst is over within ~3 s.
    Bursts and continuous shooting don't qualify (frames well under 0.4 s apart, or bursts separated by
    pauses), nor do a few photos taken by hand one after another (not that regular, or over within
    seconds). Names with a date and time ("IMG_20131219_150413") have no frame counter and are left out. Copies of one frame ("(1)", or the same name in
    Takeout and on the NAS) share its frame number and stay comparable."""
    frames: dict = defaultdict(lambda: defaultdict(list))         # (model, prefix) -> number -> [(t, sub, key)]
    for k, f in F.items():
        if f["kind"] != "image":
            continue
        m = _FRAME.match(COUNTER.sub("", stem_of(f)))
        t = _seconds(k, f)
        if not m or t is None or len(m.group(2)) < 3 or _DATE_NAME.search(m.group(1)):
            continue                                               # need a real frame counter, not a time
        model = str(f["probe"].get("EXIF:Model") or "").strip().lower()
        if not model:                                              # one camera's numbering only
            continue
        has_sub = str(f["probe"].get("EXIF:SubSecTimeOriginal") or "").strip().isdigit()
        frames[(model, m.group(1))][int(m.group(2))].append((t, has_sub, k))
    member: dict = {}
    summary: list = []
    for (model, prefix), nums in frames.items():
        seq = sorted((n, min(t for t, _, _ in v), [k for _, _, k in v], all(s for _, s, _ in v)) for n, v in nums.items())
        runs, cur = [], [seq[0]]
        for prev, nxt in zip(seq, seq[1:]):
            if 0 < nxt[0] - prev[0] <= 3 and 0 <= nxt[1] - prev[1] <= 900:
                cur.append(nxt)
            else:
                runs.append(cur)
                cur = [nxt]
        runs.append(cur)
        for run in runs:
            if len(run) < 5:
                continue
            span = run[-1][1] - run[0][1]
            per = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in zip(run, run[1:])]   # seconds per frame number
            med = sorted(per)[len(per) // 2]
            tol = max(0.15, 0.1 * med) if all(r[3] for r in run) else max(1.0, 0.1 * med)
            regular = sum(abs(x - med) <= tol for x in per) >= 0.9 * len(per)
            avg = span / (run[-1][0] - run[0][0])                  # seconds per frame over the whole run
            fast = 0.4 <= avg < 1.0 and max(per) <= 2.0            # e.g. GoPro 0.5 s: 2 frames every second
            if span > 15 and ((med >= 1.0 and regular) or fast):
                sid = len(summary)
                summary.append({"camera": model, "first": f"{prefix}{run[0][0]}", "frames": len(run),
                                "interval": round(med, 1), "minutes": round(span / 60, 1)})
                for n, _, keys, _ in run:
                    for k in keys:
                        member[k] = (sid, n)
    return member, summary


def same_shot(ks: list, F: dict) -> bool:
    """One photo in several copies (Google re-saved it, or kept a "(1)" copy), decided automatically:
    - the same name apart from a counter ("(1)", " (2)"; "_1" only next to the plain name) and the
      extension, and the plain name is one of them;
    - taken in the same second (each pair of files agrees on at least one comparable capture time);
    - files of the same format and resolution: when the name is a date and time ("2020-06-06_171256 (1).ARW",
      an importer's name for burst frames, every frame of a second gets it), only if their sub-second capture
      times are recorded and identical. A camera's own number (IMG_9854, DSC_0653) is never given to two
      shots, so there the same name in the same second is one moment: an iPhone's HDR and normal versions
      (sub-seconds differ), a screenshot saved twice, a copy Google re-saved. The best quality is kept."""
    stems = [stem_of(F[k]) for k in ks]
    bases = []
    for st in stems:
        b = COUNTER.sub("", st)
        if b == st and UNDERSCORE_N.search(st) and UNDERSCORE_N.sub("", st) in stems:
            b = UNDERSCORE_N.sub("", st)                  # DSC_0779_1 next to DSC_0779
        bases.append(b)
    if len(set(bases)) != 1 or bases[0] not in stems:
        return False
    times = [capture_times(k, F[k]) for k in ks]
    if not all(same_second(times[i], times[j]) for i in range(len(ks)) for j in range(i + 1, len(ks))):
        return False
    forms = [(file_type(F[k]), dims(F[k])) for k in ks]
    if len(set(forms)) == len(forms):
        return True
    if not _DATETIME_NAME.search(bases[0]):
        return True                                    # a camera number: one moment
    # a date-time name: a copy only if the camera's sub-second time is recorded and identical on all
    # (Google's re-saved copies keep it; burst frames in the same second differ or have none)
    subs = [str(F[k]["probe"].get("EXIF:SubSecTimeOriginal") or "").strip() for k in ks]
    return all(subs) and len(set(subs)) == 1


# a date and time in a name (2020-06-06_171256, IMG_20140817_170346, PXL_20210221_194212264, Screenshot_2019-...)
_DATETIME_NAME = re.compile(r"(19|20)\d\d[-_.]?\d\d[-_.]?\d\d[ _.t-]?\d\d[-_.:]?\d\d[-_.:]?\d\d", re.I)


def _fake_raw_note(f: dict) -> str:
    """' (this "NEF" is really a JPEG)' when the name promises a RAW the contents aren't."""
    name_ext = f["name"].rsplit(".", 1)[-1].lower() if "." in f["name"].rsplit("/", 1)[-1] else ""
    ft = file_type(f)
    return f' (this "{name_ext.upper()}" is really a {ft})' if name_ext in RAW and ft not in RAW_TYPES else ""


def why(k: tuple, f: dict, winner: tuple, fw: dict, compare_size: bool = True) -> str:
    a, b = quality_key(winner, fw, compare_size), quality_key(k, f, compare_size)
    if a[0] != b[0]:
        reason = f"the original RAW ({file_type(fw)}) is kept"
    elif a[1] != b[1]:
        reason = f"lower resolution ({dims(f)[0]}x{dims(f)[1]} vs {dims(fw)[0]}x{dims(fw)[1]})"
    elif a[2] != b[2]:
        reason = f"keeps less image data ({file_type(f)} vs {file_type(fw)})"
    elif a[3] != b[3]:
        reason = f"the copy in your folder {os.path.relpath(folder_of(winner, fw), PHOTO_ROOT)} is kept"
    elif a[4] != b[4]:
        reason = f"more compressed ({f['size'] / 1e6:.1f} MB vs {fw['size'] / 1e6:.1f} MB)"
    elif a[5] != b[5]:
        reason = "a copy already on the NAS is kept"
    elif a[6] != b[6]:
        reason = "numbered copy; the one with the plain name is kept"
    elif a[7] != b[7]:
        reason = "less metadata"
    else:
        reason = "older copy kept"
    return reason + _fake_raw_note(f)


def ensure_nas_hashes(c, F: dict) -> None:
    """xxh3 for NAS files whose size matches another file's (only those can be byte-identical)."""
    sizes = defaultdict(int)
    for f in F.values():
        sizes[f["size"]] += 1
    todo = [(k[1], f["path"]) for k, f in F.items() if k[0] == "nas" and not f["xxh3"] and sizes[f["size"]] > 1]
    log.info("hashing %d NAS files whose size matches another file", len(todo))
    t0 = time.time()
    buf: list = []

    def flush():                                  # short transactions: never hold the lock while hashing
        if buf:
            c.execute("BEGIN")
            c.executemany("INSERT OR REPLACE INTO nashash VALUES (?,?)", buf)
            c.execute("COMMIT")
            buf.clear()
    with ThreadPoolExecutor(2) as ex:
        for i, (ref, h) in enumerate(zip([t[0] for t in todo], ex.map(lambda t: _xxh(t[1]), todo))):
            buf.append((ref, h))
            F[("nas", ref)]["xxh3"] = h
            if len(buf) >= 200:
                flush()
            if i % 2000 == 1999:
                log.info("  %d / %d (%.0f files/s)", i + 1, len(todo), (i + 1) / (time.time() - t0))
        flush()


def ensure_idh(c, F: dict, keys: set) -> None:
    have = {(r[0], r[1]): r[2] for r in c.execute("SELECT src, ref, idh FROM idh")}
    todo = [k for k in keys if k not in have]
    log.info("ImageDataHash for %d candidate files", len(todo))
    tools = [ExifTool() for _ in range(4)]
    try:
        batches = [todo[i:i + 20] for i in range(0, len(todo), 20)]

        def work(a):
            n, b = a
            res = {d["SourceFile"]: d.get("File:ImageDataHash") for d in
                   tools[n % 4].json([F[k]["path"] for k in b], "-api", "imagehashtype=MD5", "-ImageDataHash")}
            return [(k[0], k[1], res.get(F[k]["path"])) for k in b]
        t0 = time.time()
        with ThreadPoolExecutor(4) as ex:
            for i, rows in enumerate(ex.map(work, enumerate(batches))):
                c.execute("BEGIN")
                c.executemany("INSERT OR REPLACE INTO idh VALUES (?,?,?)", rows)
                c.execute("COMMIT")
                for s, r, h in rows:
                    have[(s, r)] = h
                if i % 100 == 99:
                    log.info("  %d / %d (%.1f files/s)", (i + 1) * 20, len(todo), (i + 1) * 20 / (time.time() - t0))
    finally:
        for t in tools:
            t.close()
    for k in keys:
        F[k]["idh"] = have.get(k)


def run() -> dict:
    c = connect()
    c.executescript(SCHEMA)
    c.execute(KEEP)
    F = load(c)
    log.info("files: %d staged Takeout, %d in the photo share", sum(k[0] == "item" for k in F),
             sum(k[0] == "nas" for k in F))
    ensure_nas_hashes(c, F)

    uf, gtype = UF(), {}

    def link(a, b, t):
        ra, rb = uf.find(a), uf.find(b)
        if ra != rb:
            uf.union(a, b)
            r = uf.find(a)
            # keep the strongest type for the merged group
            order = ["exact", "same_pixels", "live_motion"]
            ts = [x for x in (gtype.get(ra), gtype.get(rb), t) if x]
            gtype[r] = min(ts, key=order.index)

    # 1. exact
    by_hash = defaultdict(list)
    for k, f in F.items():
        if f["xxh3"]:
            by_hash[f["xxh3"]].append(k)
    for ks in by_hash.values():
        for k in ks[1:]:
            link(ks[0], k, "exact")

    # 2. same pixels: candidates, then ImageDataHash
    cand_pairs = []
    by_img = defaultdict(list)
    for k, f in F.items():
        if f["kind"] == "image" and f.get("h64"):
            by_img[(f["h64"], dims(f))].append(k)
    by_vid = defaultdict(list)
    for k, f in F.items():
        if f["kind"] == "video":
            p = f["probe"]
            d = p.get("QuickTime:Duration")
            if d:
                by_vid[(dims(f), round(float(d) * 50))].append(k)
    for ks in by_img.values():
        cand_pairs += [(ks[0], k) for k in ks[1:] if uf.find(k) != uf.find(ks[0])]
    for ks in by_vid.values():
        for i, a in enumerate(ks):
            pa = F[a]["probe"]
            for b in ks[i + 1:]:
                pb = F[b]["probe"]
                same_id = pa.get("QuickTime:ContentIdentifier") and pa.get("QuickTime:ContentIdentifier") == pb.get("QuickTime:ContentIdentifier")
                same_t = pa.get("QuickTime:CreateDate") and pa.get("QuickTime:CreateDate") == pb.get("QuickTime:CreateDate")
                if (same_id or same_t) and uf.find(a) != uf.find(b):
                    cand_pairs.append((a, b))
    ensure_idh(c, F, {k for p in cand_pairs for k in p})
    for a, b in cand_pairs:
        if F[a].get("idh") and F[a]["idh"] == F[b].get("idh"):
            link(a, b, "same_pixels")

    groups = defaultdict(list)
    for k in F:
        if k in uf.p:
            groups[uf.find(k)].append(k)
    groups = {r: ks for r, ks in groups.items() if len(ks) > 1}
    log.info("%d duplicate groups (exact / same pixels); writing them", len(groups))
    c.execute("BEGIN")

    # 3. keepers and actions for automatic groups
    action: dict[tuple, tuple[str, int | None]] = {}
    gid = 0
    dropped_items: set = set()
    for r, ks in groups.items():
        gid += 1
        ks.sort(key=lambda k: quality_key(k, F[k], compare_size=False))
        win = ks[0]
        c.execute("INSERT INTO dup_group VALUES (?,?,?,NULL)", (gid, gtype[r], "auto"))
        for k in ks:
            keep = int(k == win or also_kept(k, ks, F, win))
            c.execute("INSERT INTO dup_member (group_id, src, ref, keeper, why) VALUES (?,?,?,?,?)",
                      (gid, k[0], k[1], keep, None if k == win else why(k, F[k], win, F[win], compare_size=False)))
            if not keep:
                action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
                if k[0] == "item":
                    dropped_items.add(k)

    # 4. Live Photo motion halves follow their still when the NAS already has that motion video
    nas_cid = defaultdict(list)
    for k, f in F.items():
        if k[0] == "nas" and f["kind"] == "video" and (cid := f["probe"].get("QuickTime:ContentIdentifier")):
            nas_cid[cid].append(k)
    by_pair = defaultdict(list)
    for k, f in F.items():
        if k[0] == "item" and f["pair"]:
            by_pair[f["pair"]].append(k)
    for ks in by_pair.values():
        stills = [k for k in ks if F[k]["kind"] == "image"]
        if not stills or not all(k in dropped_items for k in stills):
            continue
        for v in (k for k in ks if F[k]["kind"] == "video" and k not in action):
            cid = F[v]["probe"].get("QuickTime:ContentIdentifier")
            if cid and nas_cid.get(cid):
                gid += 1
                c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "live_motion", "auto", F[v]["name"]))
                c.execute("INSERT INTO dup_member (group_id, src, ref, keeper, why) VALUES (?,?,?,1,NULL)", (gid, *nas_cid[cid][0]))
                c.execute("INSERT INTO dup_member (group_id, src, ref, keeper, why) VALUES (?,?,?,0,?)",
                          (gid, *v, "motion part of a Live Photo the NAS already has"))
                action[v] = ("drop", gid)

    c.execute("UPDATE dup_member SET suggested=keeper")      # automatic groups: the pick is the choice
    log.info("looking for look-alikes")
    # 5. look-alikes (review only)
    tl, tl_seqs = find_timelapses(F)
    log.info("time-lapses: %d sequences, %d frames (frames of one time-lapse are never look-alikes)",
             len(tl_seqs), len(tl))
    imgs = [(k, f) for k, f in F.items() if f["kind"] == "image" and f.get("h64") and k not in action]
    buckets = defaultdict(list)
    for k, f in imgs:
        h = f["h64"]
        for i in range(4):
            buckets[(i, h[i * 4:(i + 1) * 4])].append(k)
    pairs = set()
    big = 0
    tl_skipped: set = set()
    gp_skipped: set = set()
    loose: set = set()
    decided_in: dict = {}                     # file -> the saved review choice it belongs to
    for (ck,) in c.execute("SELECT key FROM review_choice"):
        for m in ck.split(","):
            s_, r_ = m.split(":")
            decided_in[(s_, int(r_))] = ck
    for ks in buckets.values():
        if len(ks) > 400:                     # degenerate hashes (blank/black frames): skip, too noisy
            big += 1
            continue
        for i, a in enumerate(ks):
            for b in ks[i + 1:]:
                if a in uf.p and b in uf.p and uf.find(a) == uf.find(b):
                    continue                  # already one automatic group
                ta, tb = tl.get(a), tl.get(b)
                if ta and tb and ta[0] == tb[0] and ta[1] != tb[1]:
                    tl_skipped.add((min(a, b), max(a, b)))   # two frames of one time-lapse: not duplicates
                    continue
                if gopro_sequence(a, b, F) and not (decided_in.get(a) and decided_in.get(a) == decided_in.get(b)):
                    gp_skipped.add((min(a, b), max(a, b)))   # two GoPro shots of a run, seconds apart
                    continue
                # NAS-vs-NAS look-alikes are included too: the whole of /photo is deduped
                d64, d256 = _hamming(F[a]["h64"], F[b]["h64"]), _hamming(F[a]["h256"], F[b]["h256"])
                if d64 <= LOOK64 and d256 <= LOOK256:
                    pairs.add((min(a, b), max(a, b)))
                elif d64 <= RESAVE64 and d256 <= RESAVE256 and decided_in.get(a) == decided_in.get(b) \
                        and resaved_later(a, b, F):
                    loose.add((min(a, b), max(a, b)))      # a later re-save: you decide
    # one shot, whatever the fingerprint says (a RAW beside its JPEG, a crop, a re-save): the same camera, the
    # same camera number and the same second on the camera's clock. Not across a choice you've saved.
    by_shot = defaultdict(list)
    for k, f in imgs:
        if (sk := shot_key(f)):
            by_shot[sk].append(k)
    shot_pairs = 0
    for ks in by_shot.values():
        for a in ks[1:]:
            b = ks[0]
            if decided_in.get(a) != decided_in.get(b):
                continue
            if (min(a, b), max(a, b)) not in pairs:
                pairs.add((min(a, b), max(a, b)))
                shot_pairs += 1
    log.info("%d more pairs: one shot by camera, camera number and second; %d looser pairs (re-saves?) for review",
             shot_pairs, len(loose - pairs))
    loose -= pairs
    luf = UF()
    for a, b in pairs | loose:
        luf.union(a, b)
    review_only = {luf.find(a) for a, b in loose}
    lgroups = defaultdict(list)
    for k in luf.p:
        lgroups[luf.find(k)].append(k)
    choices = {r["key"]: json.loads(r["keep"]) for r in c.execute("SELECT key, keep FROM review_choice")}
    pending = same = kept_only = tl_copies = snaps = originals = exposures = 0
    waiting: list = []

    def insert_lookalike(gid: int, subs: list, chosen) -> None:
        """A look-alike group to review (chosen None) or as you decided it. subs: parts sorted best first (one
        frame and its copies each); the best of each part is suggested."""
        ks = [k for sub in subs for k in sub]
        best = {k: sub[0] for sub in subs for k in sub}
        key = ",".join(sorted(f"{s_}:{r_}" for s_, r_ in ks))
        c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "lookalike", "pending" if chosen is None else "decided", key))
        for sub in subs:
            for k in sub:
                b = best[k]
                fixed = always_kept(k, F[k])
                suggest = k == b or also_kept(k, sub, F, b)
                keep = int(suggest) if chosen is None else int(f"{k[0]}:{k[1]}" in chosen or fixed)
                c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)",
                          (gid, k[0], k[1], keep, None if k == b else why(k, F[k], b, F[b]), int(suggest)))
                if fixed:
                    continue                           # kept whatever you choose: no decision needed for it
                if chosen is None:
                    action[k] = ("review", gid)
                elif not keep:
                    action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
    log.info("%d look-alike pairs in %d groups (%d time-lapse frame pairs and %d GoPro sequence pairs left out)",
             len(pairs), sum(len(v) > 1 for v in lgroups.values()), len(tl_skipped), len(gp_skipped))
    for ks in lgroups.values():
        if len(ks) < 2:
            continue
        ks.sort(key=lambda k: keeper_key(k, F[k]))
        if all(always_kept(k, F[k]) for k in ks):
            kept_only += 1
            continue                                   # all in a folder that's always kept: nothing to decide
        gid += 1
        key = ",".join(sorted(f"{s}:{r}" for s, r in ks))
        chosen = choices.get(key)
        if chosen is None and luf.find(ks[0]) in review_only:
            waiting.append(ks)                         # joined by a looser match (a later re-save?): you decide
            continue
        if chosen is None and same_shot(ks, F):        # one photo in several copies: keep the best, no review
            same += 1
            c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "same_name", "auto", key))
            for k in ks:
                keep = int(k == ks[0] or also_kept(k, ks, F, ks[0]))
                c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)",
                          (gid, k[0], k[1], keep, None if k == ks[0] else why(k, F[k], ks[0], F[ks[0]]), keep))
                if not keep:
                    action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
            continue
        aside = timelapse_copies(ks, F, tl) if chosen is None else None
        if aside:                                      # a time-lapse saved twice: keep the camera's files
            tl_copies += 1
            c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "timelapse_copy", "auto", key))
            for k in ks:
                keep = int(k not in aside or always_kept(k, F[k]))
                c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)",
                          (gid, k[0], k[1], keep, None if keep else "the same time-lapse frame saved again through an "
                           "iPhone; the camera's own file is kept", keep))
                if not keep:
                    action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
            continue
        snap = {k for k in ks if is_snapchat(F[k])} if chosen is None else set()
        if snap and len(snap) < len(ks):               # the best quality wins; on a tie, the "Snapchat-" file
            snaps += 1
            best = min(ks, key=lambda k: (*quality_key(k, F[k])[:2], k not in snap, keeper_key(k, F[k])))
            c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "snapchat", "auto", key))
            for k in ks:
                keep = int(k == best or also_kept(k, ks, F, best))
                tie = quality_key(k, F[k])[:2] == quality_key(best, F[best])[:2]
                c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)", (gid, k[0], k[1], keep, None if k == best else (
                    "a copy of a Snapchat photo; the Snapchat- file is kept" if tie and best in snap and k not in snap
                    else why(k, F[k], best, F[best])), keep))
                if not keep:
                    action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
            continue
        orig = sorted((k for k in ks if not renamed(F[k])), key=lambda k: keeper_key(k, F[k])) if chosen is None else []
        # highest quality first (a real RAW, then the most pixels); on a tie the original name beats renamed versions
        by_quality = lambda k: (*quality_key(k, F[k])[:2], renamed(F[k]), keeper_key(k, F[k]))
        if orig and len(orig) < len(ks):
            if len(orig) == 1 or same_shot(orig, F):  # one photo: the original and renamed versions of it
                originals += 1
                best = min(ks, key=by_quality)
                c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "original_name", "auto", key))
                for k in ks:
                    keep = int(k == best or also_kept(k, ks, F, best))
                    tie = quality_key(k, F[k])[:2] == quality_key(best, F[best])[:2]
                    c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)", (gid, k[0], k[1], keep, None if k == best else (
                        "a renamed version; the file with the original name is kept" if tie and renamed(F[k])
                        and not renamed(F[best]) else why(k, F[k], best, F[best])), keep))
                    if not keep:
                        action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
                continue
            ks.sort(key=by_quality)                    # several different shots: you decide
        if chosen is None and same_exposure(ks, F):   # one exposure in several sizes: the highest quality is kept
            exposures += 1
            ks.sort(key=by_quality)
            c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "same_exposure", "auto", key))
            for k in ks:
                keep = int(k == ks[0] or also_kept(k, ks, F, ks[0]))
                c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)",
                          (gid, k[0], k[1], keep, None if k == ks[0] else why(k, F[k], ks[0], F[ks[0]]), keep))
                if not keep:
                    action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
            continue
        if chosen is None:
            waiting.append(ks)                         # shown together with the rest of its burst, below
            continue
        insert_lookalike(gid, [ks], chosen)

    # A burst or a quick sequence: shots from one camera within BURST_SECONDS of each other that look alike
    # are one group to review, not one group per frame (each frame with its copies, which grouping by shot put
    # apart). The best copy of each frame is suggested.
    wuf, owner, by_cam = UF(), {}, defaultdict(list)
    for i, ks in enumerate(waiting):
        wuf.find(i)
        for k in ks:
            owner[k] = i
            p = F[k]["probe"]
            dto, model = p.get("EXIF:DateTimeOriginal"), p.get("EXIF:Model")
            if model and isinstance(dto, str) and _DTO.match(dto) and not dto.startswith("0000"):
                by_cam[str(model)].append((_seconds(k, F[k]), k))
    for shots in by_cam.values():
        shots.sort()
        for x, (ta, a) in enumerate(shots):
            for tb, b in shots[x + 1:]:
                if tb - ta > BURST_SECONDS:
                    break
                if owner[a] != owner[b] and _hamming(F[a]["h64"], F[b]["h64"]) <= 6:
                    wuf.union(owner[a], owner[b])
    clusters = defaultdict(list)
    for i in range(len(waiting)):
        clusters[wuf.find(i)].append(waiting[i])
    bursts = 0
    for subs in clusters.values():
        gid += 1
        key = ",".join(sorted(f"{s_}:{r_}" for sub in subs for s_, r_ in sub))
        chosen = choices.get(key)                      # a burst you've already decided
        insert_lookalike(gid, subs, chosen)
        pending += chosen is None
        bursts += len(subs) > 1

    # 6. everything else: Takeout files are placed, NAS files stay
    rows = []
    for k in F:
        a, g = action.get(k, ("place" if k[0] == "item" else "keep", None))
        rows.append((k[0], k[1], a, g))
    c.executemany("INSERT INTO decision VALUES (?,?,?,?)", rows)
    live = follow_live_pairs(c)
    log.info("Live Photo videos following their still: %s", live)
    forced = enforce_keep_folders(c)
    c.execute("COMMIT")                         # opened before step 3
    out = {f"{s}:{a}": n for s, a, n in c.execute("SELECT src, action, count(*) FROM decision GROUP BY 1, 2")}
    out.update({f"groups:{t}": n for t, n in c.execute("SELECT type, count(*) FROM dup_group GROUP BY 1")})
    out["lookalike_pending"] = pending
    out["same_name_auto"] = same
    out["timelapse_copy_auto"] = tl_copies
    out["snapchat_auto"] = snaps
    out["original_name_auto"] = originals
    out["same_exposure_auto"] = exposures
    out["bursts_shown_together"] = bursts
    out["timelapse_sequences"] = len(tl_seqs)
    out["timelapse_frames"] = len(tl)
    out["gopro_sequence_pairs_left_out"] = len(gp_skipped)
    log.info("look-alikes: %d groups are one photo in several copies, %d a time-lapse frame with its iPhone copy and "
             "%d a Snapchat photo with copies, %d an original with renamed versions, %d one exposure in several sizes "
             "(decided automatically), %d wait for you", same, tl_copies, snaps, originals, exposures, pending)
    out["degenerate_buckets_skipped"] = big
    out["keep_folders"] = {"folders": KEEP_FOLDERS, "files": len(kept_nas_ids(c)), "lookalike_groups_skipped": kept_only,
                           "forced_after_live": forced}
    out.update({f"live_video:{k}": v for k, v in live.items()})
    return out


# --- Your folders: a better copy takes the place of the photo of yours it beat ------------------------------

def relocations(c, only_group: int | None = None) -> list[dict]:
    """For each duplicate group where a file in one of your folders is set aside (quarantine) and nothing kept is
    in that folder: the kept file with the most pixels goes into that folder (unless it is already in another of your folders), under the set-aside file's name
    with its own extension. One per group (the folder of the largest set-aside file). Only files that will be
    placed (Takeout) or are kept (NAS) move. Returns [{group, src, ref, ext, replaces, replaced_path, folder, stem}]."""
    where = "" if only_group is None else f" WHERE m.group_id={int(only_group)}"
    rows = c.execute(f"""SELECT m.group_id, m.src, m.ref, m.keeper, p.w, p.h, n.path, n.ext AS next, e.ext AS iext,
                                d.action FROM dup_member m
                         LEFT JOIN phash p ON p.src=m.src AND p.ref=m.ref
                         LEFT JOIN nasfile n ON m.src='nas' AND n.id=m.ref
                         LEFT JOIN extracted e ON m.src='item' AND e.item_id=m.ref
                         LEFT JOIN decision d ON d.src=m.src AND d.ref=m.ref{where}""").fetchall()
    groups = defaultdict(list)
    for r in rows:
        groups[r["group_id"]].append(r)
    px = lambda r: (r["w"] or 0) * (r["h"] or 0)
    out = []
    for g, ms in groups.items():
        lost = [r for r in ms if r["src"] == "nas" and not r["keeper"] and r["action"] == "quarantine"
                and user_folder(r["path"])]
        kept = [r for r in ms if r["keeper"] and r["action"] in ("place", "keep")]
        if not lost or not kept:
            continue
        target = max(lost, key=px)
        folder = user_folder(target["path"])
        if any(r["src"] == "nas" and user_folder(r["path"]) == folder for r in kept):
            continue                                   # the folder still has the photo
        win = max(kept, key=lambda r: (px(r), r["src"] == "item"))
        if win["src"] == "nas" and user_folder(win["path"]):
            continue                                   # the best copy is already in another of your folders
        name = os.path.basename(target["path"])
        out.append({"group": g, "src": win["src"], "ref": win["ref"], "ext": win["iext"] or win["next"],
                    "replaces": target["ref"], "replaced_path": target["path"], "folder": folder,
                    "stem": name.rsplit(".", 1)[0] if "." in name else name})
    return out


# --- Live Photos: the video half follows the decision about its still ------------------------------------
# Only stills are compared (look-alikes are images), so without this a Live Photo's video would be placed
# on its own (a stray 2-3 s clip) when you set its still aside, or before you've decided about the still.
# A video is only changed when it isn't in a duplicate group of its own (group_id NULL) or when an earlier
# run of this function set it (group_id = its still's group), so re-running it, e.g. after you change a
# choice, recomputes everything from the stills.

def _stem(path: str) -> str:
    d, _, name = path.rpartition("/")
    return f"{d}/{name.rsplit('.', 1)[0]}".lower()


def nas_live_videos(c) -> dict[int, list[int]]:
    """NAS still id -> ids of videos with the same name in the same folder (how Synology Photos pairs them)."""
    stills, videos = defaultdict(list), defaultdict(list)
    for i, path, kind in c.execute("SELECT id, path, kind FROM nasfile WHERE kind IN ('image', 'video')"):
        (stills if kind == "image" else videos)[_stem(path)].append(i)
    return {s: videos[k] for k, ss in stills.items() if k in videos for s in ss}


def _in(c, sql: str, values: list) -> list:
    """Run sql with its one `IN ({})` filled for any number of values (SQLite allows 999 per statement)."""
    out: list = []
    for i in range(0, len(values), 900):
        chunk = values[i:i + 900]
        out += c.execute(sql.format(",".join("?" * len(chunk))), chunk).fetchall()
    return out


_NAS_LIVE: tuple | None = None


def _nas_live_cached(c) -> dict[int, list[int]]:
    """nas_live_videos, kept while the NAS file list is unchanged (the dashboard calls it on every choice)."""
    global _NAS_LIVE
    sig = c.execute("SELECT count(*), max(id) FROM nasfile").fetchone()
    sig = tuple(sig)
    if _NAS_LIVE is None or _NAS_LIVE[0] != sig:
        _NAS_LIVE = (sig, nas_live_videos(c))
    return _NAS_LIVE[1]


def follow_live_pairs(c, only_groups: set[int] | None = None) -> dict:
    """Set each Live Photo video's action from its still's decision. Call inside the caller's transaction.

    Still kept -> video kept. Still waiting for review -> video waits too (so the pair is placed together).
    Still set aside -> video set aside as well, unless the photo kept instead has no Live video of its own:
    then this video is the only copy of the motion and it is kept (counted as 'only_motion_copy').
    only_groups: limit to stills in these groups (after a review choice)."""
    if only_groups is None:                     # whole library (dedupe run)
        act = {(s, r): (a, g) for s, r, a, g in c.execute("SELECT src, ref, action, group_id FROM decision")}
        keepers = defaultdict(list)
        for g, s, r in c.execute("SELECT group_id, src, ref FROM dup_member WHERE keeper=1"):
            keepers[g].append((s, r))
        pair_rows = c.execute("SELECT id, pair_key, kind FROM item WHERE pair_key IS NOT NULL").fetchall()
        nas_pairs = nas_live_videos(c)
    else:                                       # just these groups (a review choice): milliseconds, not seconds
        gl = sorted(only_groups)
        mem = _in(c, "SELECT group_id, src, ref, keeper FROM dup_member WHERE group_id IN ({})", gl)
        keepers = defaultdict(list)
        for g, s, r, k in mem:
            if k:
                keepers[g].append((s, r))
        items = sorted({r for _, s, r, _ in mem if s == "item"})
        pks = sorted({pk for (pk,) in _in(c, "SELECT pair_key FROM item WHERE pair_key IS NOT NULL AND id IN ({})", items)})
        pair_rows = _in(c, "SELECT id, pair_key, kind FROM item WHERE pair_key IN ({})", pks)
        all_nas = _nas_live_cached(c)
        nas_pairs = {r: all_nas[r] for _, s, r, _ in mem if s == "nas" and r in all_nas}
        want = {("item", i) for i, _, _ in pair_rows} | {("nas", r) for _, s, r, _ in mem if s == "nas"} \
            | {("nas", v) for vs in nas_pairs.values() for v in vs}
        act = {}
        for src in ("item", "nas"):
            refs = sorted(r for s_, r in want if s_ == src)
            for s_, r, a, g in _in(c, f"SELECT src, ref, action, group_id FROM decision WHERE src='{src}' AND ref IN ({{}})", refs):
                act[(s_, r)] = (a, g)
    pairs = defaultdict(lambda: ([], []))
    for i, pk, kind in pair_rows:
        pairs[pk][0 if kind == "image" else 1].append(("item", i))
    item_has_video = {s for stills, vids in pairs.values() if vids for s in stills}

    def has_motion(k) -> bool:
        return k in item_has_video if k[0] == "item" else k[1] in nas_pairs

    changes, n = [], defaultdict(int)

    def setv(v, new, still_groups):
        cur = act.get(v)
        if cur is None or cur == new:
            return
        if cur[1] is not None and cur[1] not in still_groups:
            return                                  # the video is in a duplicate group of its own: that decides
        changes.append((new[0], new[1], v[0], v[1]))
        act[v] = new
        n[new[0]] += 1

    def aside(g) -> bool:
        """Set the video aside with its photo? Yes when the photo kept instead carries the motion already, or
        when nothing in the group is kept (you chose Delete all)."""
        return not keepers.get(g) or any(has_motion(k) for k in keepers.get(g, ()))

    for stills, vids in pairs.values():
        st = [act[s] for s in stills if s in act]
        if not st or not vids:
            continue
        groups = {g for _, g in st if g is not None}
        if only_groups is not None and not groups & only_groups:
            continue
        acts = {a for a, _ in st}
        g = min(groups) if groups else None
        if "place" in acts or g is None:
            new = ("place", None)
        elif "review" in acts:
            new = ("review", g)
        elif aside(g):
            new = ("drop", g)
        else:
            new = ("place", None)
            n["only_motion_copy"] += 1
        for v in vids:
            setv(v, new, groups)
    for s, vids in nas_pairs.items():
        a, g = act.get(("nas", s), (None, None))
        if a is None or (only_groups is not None and g not in only_groups):
            continue
        if a == "quarantine" and not aside(g):
            n["only_motion_copy"] += 1
        new = ("quarantine", g) if a == "quarantine" and aside(g) else ("keep", None)
        for v in vids:
            setv(("nas", v), new, {g} if g is not None else set())
    c.executemany("UPDATE decision SET action=?, group_id=? WHERE src=? AND ref=?", changes)
    return dict(n)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(run())
