"""Phase 0 test 0.7: calibrate the perceptual-hash threshold. Read-only: never writes next to any photo.

A. True duplicates: library samples re-encoded in memory (JPEG q70/q85/q95, resized 50%/25%,
   HEIC->JPEG). Distance between the original's hash and each variant's hash.
B. Look-alikes that are NOT duplicates: consecutive shots (IMG_n, IMG_n+1, same folder, taken
   <= 10 s apart) read straight out of the Takeout zips. Bursts are the worst case.
C. Unrelated photos: random pairs, as a baseline.

Hashes use the production method: JPEG DCT draft decode / HEIC embedded thumbnail, EXIF rotation,
then a 64-bit pHash. A 256-bit pHash (hash_size=16) is reported too, as a possible second check.

Usage: python -I t07_phash.py JPG_LIST HEIC_LIST ZIP [ZIP ...]   (env N_SAMPLE, N_PAIRS, PROCS)
"""
from __future__ import annotations

import io
import os
import random
import re
import sys
import zipfile
from collections import defaultdict
from multiprocessing import Pool

import imagehash
import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()
N_SAMPLE = int(os.environ.get("N_SAMPLE", "120"))
N_PAIRS = int(os.environ.get("N_PAIRS", "400"))
PROCS = int(os.environ.get("PROCS", "4"))
ORIENT = {2: Image.FLIP_LEFT_RIGHT, 3: Image.ROTATE_180, 4: Image.FLIP_TOP_BOTTOM,
          5: Image.TRANSPOSE, 6: Image.ROTATE_270, 7: Image.TRANSVERSE, 8: Image.ROTATE_90}


def _hashes(im: Image.Image) -> tuple[str, str]:
    im = im.convert("RGB")
    im.thumbnail((256, 256))
    return str(imagehash.phash(im)), str(imagehash.phash(im, hash_size=16))


def hash_bytes(data: bytes, name: str) -> tuple[str, str] | None:
    """Production-method hashes of an image given as bytes."""
    try:
        if name.lower().endswith((".heic", ".heif")):
            hf = pillow_heif.open_heif(io.BytesIO(data), convert_hdr_to_8bit=True)
            img = hf[hf.primary_index] if hasattr(hf, "primary_index") else hf
            if img.info.get("thumbnails"):
                im = img.get_thumbnail(0).to_pillow()
                with Image.open(io.BytesIO(data)) as full:
                    o = full.getexif().get(0x0112, 1)
                if o in ORIENT:
                    im = im.transpose(ORIENT[o])
                return _hashes(im)
        with Image.open(io.BytesIO(data)) as im:
            if im.format == "JPEG":
                im.draft("RGB", (256, 256))
            return _hashes(ImageOps.exif_transpose(im))
    except Exception:
        return None


def _jpeg(im: Image.Image, q: int) -> bytes:
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=q)
    return b.getvalue()


def variants(path: str) -> list[tuple[str, int, int]]:
    """[(variant, d64, d256)] for one library file."""
    data = open(path, "rb").read()
    ref = hash_bytes(data, path)
    if not ref:
        return []
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        im.load()
    out = []
    vs = {"q95": _jpeg(im, 95), "q85": _jpeg(im, 85), "q70": _jpeg(im, 70),
          "half": _jpeg(im.resize((im.width // 2, im.height // 2), Image.LANCZOS), 90),
          "quarter": _jpeg(im.resize((im.width // 4, im.height // 4), Image.LANCZOS), 90)}
    if path.lower().endswith(".heic"):
        vs = {"heic->jpg": vs["q95"], **vs}
    for k, b in vs.items():
        h = hash_bytes(b, "v.jpg")
        if h:
            out.append((k, imagehash.hex_to_hash(ref[0]) - imagehash.hex_to_hash(h[0]),
                        imagehash.hex_to_hash(ref[1]) - imagehash.hex_to_hash(h[1])))
    return out


def _exif_time(data: bytes) -> str | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            ex = im.getexif().get_ifd(0x8769)
            t, sub = ex.get(0x9003), ex.get(0x9291, "")
            return f"{t}.{sub}" if t else None
    except Exception:
        return None


def _secs(t: str) -> float | None:
    """EXIF 'YYYY:MM:DD HH:MM:SS[.sub]' -> comparable seconds; None if malformed (seen in real files)."""
    try:
        d, h = t.split(" ")[0], t.split(" ")[1].split(".")[0]
        y, mo, da = map(int, d.split(":"))
        hh, mi, ss = map(int, h.split(":"))
    except (ValueError, IndexError):
        return None
    return (((y * 400 + mo * 31 + da) * 24 + hh) * 60 + mi) * 60 + ss


def consecutive_pairs(zips: list[str]) -> list[tuple[str, str, str]]:
    """(zip, member_a, member_b) for IMG_n / IMG_n+1 in the same folder."""
    rx = re.compile(r"^(.*/)([A-Za-z_]*?)(\d{3,5})\.(jpe?g|heic)$", re.I)
    pairs = []
    for z in zips:
        idx = defaultdict(dict)
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                m = rx.match(n)
                if m and "-edited" not in n:
                    idx[(m[1], m[2].upper(), m[4].lower()[:3])][int(m[3])] = n
        for nums in idx.values():
            for k, n in nums.items():
                if k + 1 in nums:
                    pairs.append((z, n, nums[k + 1]))
    random.Random(7).shuffle(pairs)
    return pairs


def pair_job(p: tuple[str, str, str]):
    z, a, b = p
    with zipfile.ZipFile(z) as zf:
        da, db = zf.read(a), zf.read(b)
    ta, tb = _exif_time(da), _exif_time(db)
    sa, sb = (_secs(ta) if ta else None), (_secs(tb) if tb else None)
    if sa is None or sb is None or abs(sa - sb) > 10:
        return None
    ha, hb = hash_bytes(da, a), hash_bytes(db, b)
    if not (ha and hb):
        return None
    return (a.rsplit("/", 1)[-1], b.rsplit("/", 1)[-1], abs(sa - sb), ta == tb,
            imagehash.hex_to_hash(ha[0]) - imagehash.hex_to_hash(hb[0]),
            imagehash.hex_to_hash(ha[1]) - imagehash.hex_to_hash(hb[1]))


def lib_hash(path: str):
    try:
        return hash_bytes(open(path, "rb").read(), path)
    except OSError:
        return None


def dist(label: str, xs: list[int]) -> None:
    xs = sorted(xs)
    if not xs:
        print(f"  {label}: n=0"); return
    q = lambda f: xs[min(len(xs) - 1, int(len(xs) * f))]
    print(f"  {label}: n={len(xs)} min={xs[0]} p01={q(.01)} p05={q(.05)} median={q(.5)} p95={q(.95)} max={xs[-1]}")


def main() -> None:
    jpg_list, heic_list, zips = sys.argv[1], sys.argv[2], sys.argv[3:]
    rnd = random.Random(42)
    jpgs = [l.strip() for l in open(jpg_list) if l.strip()]
    heics = [l.strip() for l in open(heic_list) if l.strip()]
    sample = rnd.sample(jpgs, min(N_SAMPLE, len(jpgs))) + rnd.sample(heics, min(N_SAMPLE // 2, len(heics)))

    with Pool(PROCS) as pool:
        print("A. true duplicates (original vs re-encoded copy)")
        by = defaultdict(lambda: ([], []))
        for res in pool.imap_unordered(variants, sample, chunksize=2):
            for k, d64, d256 in res:
                by[k][0].append(d64); by[k][1].append(d256)
        allA64 = [d for v in by.values() for d in v[0]]
        allA256 = [d for v in by.values() for d in v[1]]
        for k, (d64, d256) in by.items():
            dist(f"{k:9s} 64-bit", d64); dist(f"{k:9s} 256-bit", d256)

        print("B. consecutive shots <= 10 s apart (look-alikes, NOT duplicates)")
        pairs = consecutive_pairs(zips)
        print(f"  candidate consecutive-number pairs in zips: {len(pairs)}")
        resB = [r for r in pool.imap_unordered(pair_job, pairs[: N_PAIRS * 3], chunksize=2) if r][:N_PAIRS]
        B64, B256 = [r[4] for r in resB], [r[5] for r in resB]
        dist("64-bit ", B64); dist("256-bit", B256)
        same_t = [r for r in resB if r[3]]
        print(f"  pairs with identical DateTimeOriginal+SubSec: {len(same_t)}")
        for r in sorted(resB, key=lambda r: r[4])[:8]:
            print(f"    closest: {r[0]} ~ {r[1]}  {r[2]:.0f}s apart  d64={r[4]} d256={r[5]}")

        print("C. unrelated library photos (random pairs)")
        hs = [h for h in pool.map(lib_hash, sample, chunksize=4) if h]
    C64, C256 = [], []
    for _ in range(2000):
        a, b = rnd.sample(hs, 2)
        C64.append(imagehash.hex_to_hash(a[0]) - imagehash.hex_to_hash(b[0]))
        C256.append(imagehash.hex_to_hash(a[1]) - imagehash.hex_to_hash(b[1]))
    dist("64-bit ", C64); dist("256-bit", C256)

    print("Thresholds (64-bit): share of true duplicates caught vs look-alike pairs wrongly matched")
    for t in (2, 4, 6, 8, 10, 12, 14):
        print(f"  <= {t:2d}: caught {sum(d <= t for d in allA64) / max(1, len(allA64)):6.1%}   "
              f"look-alikes {sum(d <= t for d in B64)}/{len(B64)}   unrelated {sum(d <= t for d in C64)}/{len(C64)}")
    print("Thresholds (256-bit):")
    for t in (8, 16, 24, 32, 40, 48):
        print(f"  <= {t:2d}: caught {sum(d <= t for d in allA256) / max(1, len(allA256)):6.1%}   "
              f"look-alikes {sum(d <= t for d in B256)}/{len(B256)}   unrelated {sum(d <= t for d in C256)}/{len(C256)}")


if __name__ == "__main__":
    main()
