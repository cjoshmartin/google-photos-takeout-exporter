"""Stage 3b: decide what to import, from the zip index only (no extraction).

One `item` per distinct file content (same size + CRC-32 = same file; album folders hold copies of the
year-folder files). For each item: which zip member to extract, its Google metadata, and whether it is
skipped (and why). Rebuilt from scratch each run; it only reads `member`/`sidecar`.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict

from .inventory import connect
from .sidecars import _COUNTER, match_folder, unedited_name

log = logging.getLogger("plan")

ITEM_SCHEMA = """
DROP TABLE IF EXISTS item;
CREATE TABLE item (
    id          INTEGER PRIMARY KEY,
    member_id   INTEGER NOT NULL,      -- the copy to extract
    kind        TEXT NOT NULL,         -- image | video | other (extensionless: sniffed at extraction)
    fname       TEXT NOT NULL,
    folder      TEXT NOT NULL,
    size        INTEGER NOT NULL,
    crc         INTEGER NOT NULL,
    copies      INTEGER NOT NULL,      -- how many zip members share this content
    sidecar_id  INTEGER,               -- member id of the matched sidecar
    match       TEXT,                  -- name | live | edited | ... | NULL (no sidecar)
    taken_utc   INTEGER,               -- Google photoTakenTime (epoch seconds, UTC)
    lat REAL, lon REAL, alt REAL,      -- Google geoData (NULL when 0,0)
    description TEXT,
    favorite    INTEGER NOT NULL DEFAULT 0,
    archived    INTEGER NOT NULL DEFAULT 0,
    people      TEXT,                  -- JSON list of names (for the Synology People mapping)
    pair_key    TEXT,                  -- Live/motion photo: still and video share this key
    skip        TEXT                   -- NULL = import; else reason
);
CREATE INDEX item_pair ON item(pair_key);
"""

YEAR = "Photos from "


def _rank(folder: str) -> int:
    """Which copy of a file to keep: year folders first, then Archive, then albums; Trash last."""
    if folder.startswith(YEAR):
        return 0
    if folder == "Archive":
        return 1
    if folder == "Trash":
        return 9
    return 2


def _meta(js: str | None) -> dict:
    if not js:
        return {}
    d = json.loads(js)
    g = d.get("geoData") or {}
    lat, lon = g.get("latitude") or 0.0, g.get("longitude") or 0.0
    ts = (d.get("photoTakenTime") or {}).get("timestamp")
    return {
        "taken_utc": int(ts) if ts and str(ts).isdigit() and int(ts) > 0 else None,
        "lat": lat if (lat or lon) else None, "lon": lon if (lat or lon) else None,
        "alt": g.get("altitude") if (lat or lon) else None,
        "description": (d.get("description") or "").strip() or None,
        "favorite": int(bool(d.get("favorited"))),
        "archived": int(bool(d.get("archived"))),
        "trashed": bool(d.get("trashed")),
        "people": [p.get("name") for p in d.get("people") or [] if p.get("name")],
    }


def _base(fname: str) -> str:
    i = fname.rfind(".")
    return (fname if i <= 0 else fname[:i]).lower()


def build(c: sqlite3.Connection | None = None) -> dict:
    c = c or connect()
    if c.execute("SELECT name FROM sqlite_master WHERE name='extracted'").fetchone() and \
            c.execute("SELECT count(*) FROM extracted").fetchone()[0]:
        # item ids are referenced by later stages; rebuilding would scramble them
        log.info("plan already used by extraction; keeping it")
        return {"kept": c.execute("SELECT count(*) FROM item").fetchone()[0]}
    rows = c.execute("SELECT id, folder, fname, kind, size, crc FROM member WHERE kind IN ('image','video') "
                     "OR (kind='other' AND instr(fname, '.')=0)").fetchall()
    side = defaultdict(dict)                     # folder -> sidecar fname -> member id
    for r in c.execute("SELECT id, folder, fname FROM member WHERE kind='sidecar'"):
        side[r["folder"]][r["fname"]] = r["id"]
    sjson = dict(c.execute("SELECT member_id, json FROM sidecar").fetchall())
    titles = {mid: (json.loads(j).get("title") or "") for mid, j in sjson.items()}

    # 1. sidecar per media row (matched inside its own folder)
    by_folder = defaultdict(list)
    for r in rows:
        by_folder[r["folder"]].append(r)
    row_side: dict[int, tuple[int, str]] = {}
    edited_originals: set[tuple[str, str]] = set()     # (folder, original fname) replaced by an edit
    for folder, rs in by_folder.items():
        names = sorted({r["fname"] for r in rs})
        res = match_folder(names, {s: titles.get(mid, "") for s, mid in side[folder].items()})
        for r in rs:
            if r["fname"] in res:
                sname, method = res[r["fname"]]
                row_side[r["id"]] = (side[folder][sname], method)
        nameset = set(names)
        for n in names:
            if (u := unedited_name(n)) and u in nameset:
                edited_originals.add((folder, u))

    # 2. one item per content
    groups = defaultdict(list)
    for r in rows:
        groups[(r["size"], r["crc"])].append(r)
    c.executescript(ITEM_SCHEMA)
    stats = defaultdict(int)
    out = []
    for (size, crc), rs in groups.items():
        rs.sort(key=lambda r: (_rank(r["folder"]), r["folder"], r["fname"]))
        rep = rs[0]
        metas = [(_meta(sjson.get(row_side[r["id"]][0])) if r["id"] in row_side else {}) for r in rs]
        m0 = metas[0] or next((m for m in metas if m), {})
        side0 = row_side.get(rep["id"]) or next((row_side[r["id"]] for r in rs if r["id"] in row_side), (None, None))
        people = sorted({p for m in metas for p in m.get("people", [])})
        archived = int(any(r["folder"] == "Archive" for r in rs) or any(m.get("archived") for m in metas))
        skip = None
        if all(r["folder"] == "Trash" for r in rs) or any(m.get("trashed") for m in metas):
            skip = "trashed"
        elif all((r["folder"], r["fname"]) in edited_originals for r in rs):
            skip = "has_edited_version"
        pair = None
        if rep["kind"] == "image" or side0[1] in ("live", "live_counter"):
            b = _base(rep["fname"])
            if side0[1] == "live_counter" and (cm := _COUNTER.match(b)):
                b = cm[1]                         # IMG_1307(1).MP4 belongs with IMG_1307.HEIC/.JPG
            pair = f"{rep['folder']}/{b}"
        kind = rep["kind"]
        out.append((rep["id"], kind, rep["fname"], rep["folder"], size, crc, len(rs), side0[0], side0[1],
                    m0.get("taken_utc"), m0.get("lat"), m0.get("lon"), m0.get("alt"),
                    next((m["description"] for m in metas if m.get("description")), None),
                    int(any(m.get("favorite") for m in metas)), archived,
                    json.dumps(people) if people else None, pair, skip))
        stats[f"skip:{skip}" if skip else f"import:{kind}"] += 1
        stats["bytes_import" if not skip else "bytes_skip"] += size if not skip else size
    c.execute("BEGIN")
    c.executemany("INSERT INTO item(member_id,kind,fname,folder,size,crc,copies,sidecar_id,match,taken_utc,lat,lon,"
                  "alt,description,favorite,archived,people,pair_key,skip) VALUES "
                  "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", out)
    # a pair key only counts when both a still and a video carry it
    c.execute("""UPDATE item SET pair_key=NULL WHERE pair_key IS NOT NULL AND pair_key NOT IN (
                   SELECT pair_key FROM item WHERE pair_key IS NOT NULL GROUP BY pair_key
                   HAVING sum(kind='image')>=1 AND sum(kind='video')>=1)""")
    c.execute("COMMIT")
    stats["live_pairs"] = c.execute("SELECT count(DISTINCT pair_key) FROM item WHERE pair_key IS NOT NULL").fetchone()[0]
    stats["no_sidecar"] = c.execute("SELECT count(*) FROM item WHERE sidecar_id IS NULL AND skip IS NULL").fetchone()[0]
    return dict(stats)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(build())
