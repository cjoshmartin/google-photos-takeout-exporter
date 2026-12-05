"""Stage 4b: perceptual hashes for every image (staged Takeout files and the photo share). Read-only.

Same method as Phase 0 test 0.7: JPEG DCT draft decode / HEIC embedded thumbnail / RAW embedded preview,
EXIF rotation applied, 256 px, then 64-bit and 256-bit pHash. Also stores the displayed width x height.
"""
from __future__ import annotations

import io
import logging
import os
import subprocess
import time
from multiprocessing import Pool

from .extract import STAGING
from .inventory import connect

log = logging.getLogger("phash")
PROCS = int(os.environ.get("PHASH_PROCS", "4"))
RAW = {"arw", "nef", "cr2", "cr3", "dng", "orf", "rw2", "raf"}
ORIENT = {2: 0, 3: 3, 4: 1, 5: 4, 6: 5, 7: 6, 8: 2}    # EXIF orientation -> PIL transpose method

SCHEMA = """
CREATE TABLE IF NOT EXISTS phash (
    src TEXT NOT NULL, ref INTEGER NOT NULL,
    h64 TEXT, h256 TEXT, w INTEGER, h INTEGER, err TEXT,
    PRIMARY KEY (src, ref));
"""


def _init():
    global Image, ImageOps, imagehash, pillow_heif
    import imagehash  # noqa: F401
    import pillow_heif
    from PIL import Image, ImageOps  # noqa: F401
    pillow_heif.register_heif_opener()
    Image.MAX_IMAGE_PIXELS = 400_000_000


def _hashes(im) -> tuple[str, str]:
    im = im.convert("RGB")
    im.thumbnail((256, 256))
    return str(imagehash.phash(im)), str(imagehash.phash(im, hash_size=16))


def one(job: tuple[str, int, str]) -> tuple:
    src, ref, path = job
    ext = path.rsplit(".", 1)[-1].lower()
    try:
        with open(path, "rb") as f:
            head = f.read(12)
        is_jpeg, is_isobmff = head[:3] == b"\xff\xd8\xff", head[4:8] == b"ftyp"
        if is_isobmff and ext not in RAW:            # HEIC/HEIF/AVIF, whatever the name says
            hf = pillow_heif.open_heif(path, convert_hdr_to_8bit=True)
            img = hf[hf.primary_index]
            w, h = img.size
            with Image.open(path) as full:
                o = full.getexif().get(0x0112, 1)
            if o in (5, 6, 7, 8):
                w, h = h, w
            if img.info.get("thumbnails"):
                im = img.get_thumbnail(0).to_pillow()
            else:
                im = img.to_pillow()
            if o in ORIENT:
                im = im.transpose(ORIENT[o])
            return (src, ref, *_hashes(im), w, h, None)
        if ext in RAW and not is_jpeg:              # a "RAW" that is really a JPEG goes to Pillow below
            data = subprocess.run(["exiftool", "-b", "-JpgFromRaw", "-PreviewImage", path],
                                  capture_output=True, timeout=60).stdout
            if not data:
                return (src, ref, None, None, None, None, "no embedded preview")
            with Image.open(io.BytesIO(data)) as im:
                im.draft("RGB", (512, 512))
                im = ImageOps.exif_transpose(im)
                return (src, ref, *_hashes(im), None, None, None)   # size comes from exiftool probe
        with Image.open(path) as im:
            w, h = im.size
            o = im.getexif().get(0x0112, 1) if hasattr(im, "getexif") else 1
            if o in (5, 6, 7, 8):
                w, h = h, w
            if im.format == "JPEG":
                im.draft("RGB", (256, 256))
            if getattr(im, "n_frames", 1) > 1:
                im.seek(0)
            im = ImageOps.exif_transpose(im)
            return (src, ref, *_hashes(im), w, h, None)
    except Exception as e:  # noqa: BLE001  (corrupt/unsupported files are recorded, not fatal)
        return (src, ref, None, None, None, None, repr(e)[:200])


def phash_all() -> dict:
    c = connect()
    c.executescript(SCHEMA)
    jobs = [("item", r[0], str(STAGING / r[1])) for r in c.execute(
        "SELECT e.item_id, e.path FROM extracted e JOIN item i ON i.id=e.item_id WHERE i.kind IN ('image','other') "
        "AND e.ext NOT IN ('mp4','mov') AND e.item_id NOT IN (SELECT ref FROM phash WHERE src='item')")]
    jobs += [("nas", r[0], r[1]) for r in c.execute(
        "SELECT id, path FROM nasfile WHERE kind='image' AND id NOT IN (SELECT ref FROM phash WHERE src='nas')")]
    log.info("to hash: %d images", len(jobs))
    t0, done = time.time(), 0
    with Pool(PROCS, initializer=_init) as pool:
        buf = []
        for row in pool.imap_unordered(one, jobs, chunksize=8):
            buf.append(row)
            if len(buf) >= 500:
                c.executemany("INSERT OR REPLACE INTO phash VALUES (?,?,?,?,?,?,?)", buf)
                done += len(buf); buf.clear()
                if done % 5000 < 500:
                    log.info("hashed %d / %d (%.1f img/s)", done, len(jobs), done / (time.time() - t0))
        c.executemany("INSERT OR REPLACE INTO phash VALUES (?,?,?,?,?,?,?)", buf)
        done += len(buf)
    errs = c.execute("SELECT count(*) FROM phash WHERE err IS NOT NULL").fetchone()[0]
    return {"hashed": done, "errors": errs, "seconds": round(time.time() - t0)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(phash_all())
