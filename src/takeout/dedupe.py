"""Stage 5: find duplicates among the staged Takeout files and the photo share, and decide what happens.

Nothing is moved here; decisions are written to tables and carried out by the placement stage.

Match types (PLAN.md §2, §19):
  exact        identical bytes (xxh3-128)
  same_pixels  identical image/video data, different metadata (exiftool ImageDataHash, MD5)
               candidates: images with equal 64-bit pHash and equal size; videos with equal size and
               duration (±0.02 s) and the same ContentIdentifier or capture time
  live_motion  the video half of a Live Photo whose still is a duplicate, when the NAS already has a
               video with the same Apple ContentIdentifier (Google sometimes re-wraps MOV as MP4)
  lookalike    64-bit pHash distance ≤ 2 and 256-bit ≤ 6 (test 0.7): NEVER automatic, you decide

Keeper order (your rule): resolution > existing NAS copy > more metadata > original format > oldest.
Actions: Takeout loser -> not placed. NAS loser -> quarantine (copied to takeout-work/quarantine, then
removed from /photo at placement, after a snapshot). Look-alike members -> wait for review.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import xxhash

from .exif import ExifTool
from .extract import STAGING
from .inventory import connect

log = logging.getLogger("dedupe")
LOOK64, LOOK256 = 2, 6
RAW = {"arw", "nef", "cr2", "cr3", "dng", "orf", "rw2", "raf"}
FORMAT_RANK = {**{e: 0 for e in RAW}, "heic": 1, "heif": 1, "png": 2, "tif": 2, "tiff": 2}   # jpeg etc: 3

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


def keeper_key(k: tuple, f: dict) -> tuple:
    w, h = dims(f)
    return (-(w * h), 0 if k[0] == "nas" else 1, -meta_score(f), FORMAT_RANK.get(f["ext"], 3), f["mtime"] or 0,
            f["name"])


def why(k: tuple, f: dict, winner: tuple, fw: dict) -> str:
    a, b = keeper_key(winner, fw), keeper_key(k, f)
    if a[0] != b[0]:
        return f"lower resolution ({dims(f)[0]}x{dims(f)[1]} vs {dims(fw)[0]}x{dims(fw)[1]})"
    if a[1] != b[1]:
        return "a copy already on the NAS is kept"
    if a[2] != b[2]:
        return "less metadata"
    if a[3] != b[3]:
        return f"format ({f['ext']} vs {fw['ext']})"
    return "older copy kept"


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
        ks.sort(key=lambda k: keeper_key(k, F[k]))
        win = ks[0]
        c.execute("INSERT INTO dup_group VALUES (?,?,?,NULL)", (gid, gtype[r], "auto"))
        for k in ks:
            keep = int(k == win)
            c.execute("INSERT INTO dup_member (group_id, src, ref, keeper, why) VALUES (?,?,?,?,?)",
                      (gid, k[0], k[1], keep, None if keep else why(k, F[k], win, F[win])))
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
    imgs = [(k, f) for k, f in F.items() if f["kind"] == "image" and f.get("h64") and k not in action]
    buckets = defaultdict(list)
    for k, f in imgs:
        h = f["h64"]
        for i in range(4):
            buckets[(i, h[i * 4:(i + 1) * 4])].append(k)
    pairs = set()
    big = 0
    for ks in buckets.values():
        if len(ks) > 400:                     # degenerate hashes (blank/black frames): skip, too noisy
            big += 1
            continue
        for i, a in enumerate(ks):
            for b in ks[i + 1:]:
                if a in uf.p and b in uf.p and uf.find(a) == uf.find(b):
                    continue                  # already one automatic group
                # NAS-vs-NAS look-alikes are included too: the whole of /photo is deduped
                if _hamming(F[a]["h64"], F[b]["h64"]) <= LOOK64 and _hamming(F[a]["h256"], F[b]["h256"]) <= LOOK256:
                    pairs.add((min(a, b), max(a, b)))
    luf = UF()
    for a, b in pairs:
        luf.union(a, b)
    lgroups = defaultdict(list)
    for k in luf.p:
        lgroups[luf.find(k)].append(k)
    choices = {r["key"]: json.loads(r["keep"]) for r in c.execute("SELECT key, keep FROM review_choice")}
    pending = 0
    log.info("%d look-alike pairs in %d groups", len(pairs), sum(len(v) > 1 for v in lgroups.values()))
    for ks in lgroups.values():
        if len(ks) < 2:
            continue
        ks.sort(key=lambda k: keeper_key(k, F[k]))
        gid += 1
        key = ",".join(sorted(f"{s}:{r}" for s, r in ks))
        chosen = choices.get(key)
        c.execute("INSERT INTO dup_group VALUES (?,?,?,?)", (gid, "lookalike", "decided" if chosen else "pending", key))
        for k in ks:
            keep = int(k == ks[0]) if chosen is None else int(f"{k[0]}:{k[1]}" in chosen)
            c.execute("INSERT INTO dup_member VALUES (?,?,?,?,?,?)",
                      (gid, k[0], k[1], keep, None if k == ks[0] else why(k, F[k], ks[0], F[ks[0]]), int(k == ks[0])))
            if chosen is None:
                action[k] = ("review", gid)
            elif not keep:
                action[k] = ("drop" if k[0] == "item" else "quarantine", gid)
        pending += chosen is None

    # 6. everything else: Takeout files are placed, NAS files stay
    rows = []
    for k in F:
        a, g = action.get(k, ("place" if k[0] == "item" else "keep", None))
        rows.append((k[0], k[1], a, g))
    c.executemany("INSERT INTO decision VALUES (?,?,?,?)", rows)
    live = follow_live_pairs(c)
    log.info("Live Photo videos following their still: %s", live)
    c.execute("COMMIT")                         # opened before step 3
    out = {f"{s}:{a}": n for s, a, n in c.execute("SELECT src, action, count(*) FROM decision GROUP BY 1, 2")}
    out.update({f"groups:{t}": n for t, n in c.execute("SELECT type, count(*) FROM dup_group GROUP BY 1")})
    out["lookalike_pending"] = pending
    out["degenerate_buckets_skipped"] = big
    out.update({f"live_video:{k}": v for k, v in live.items()})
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

    def aside(g) -> bool:                           # does the kept photo carry the motion already?
        return any(has_motion(k) for k in keepers.get(g, ()))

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
