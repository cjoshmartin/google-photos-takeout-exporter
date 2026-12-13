"""Dashboard server: JSON API + the Next.js web app (static export in web/out). HTTPS (self-signed),
signed-in sessions, LAN/Tailscale only (port 8765).

API (JSON; every route except /api/login and /api/session needs a signed-in session)
  GET  /api/session                     {signedIn}
  POST /api/login   {password}          sets the session cookie (30 days, renewed while in use)
  POST /api/logout                      clears it
  GET  /api/progress                    status, stage bars, duplicates summary, disks, recent log
  GET  /api/review?show=pending|decided&after=<group id>
  POST /api/decide  {op, key, keep[]} | {op: "page", groups: [{key, keep[]}]}   op: keep | all | none | undo | page
                    (none = Delete all: no photo of the group is kept)
  GET  /api/auto?type=exact|same_pixels|same_name|timelapse_copy|snapchat|original_name|same_exposure|live_motion|lookalike&page=N
  GET  /thumb/<src:ref>, /preview/<src:ref> (1600 px WebP, made when first opened), /full/<src:ref> images (thumbnails: 360 px WebP, made ahead of time by a background
                                         worker in review order; cached by the browser for 30 days)
Everything else is a file of the web app. Its pages hold no data; they redirect to /login when signed out.

Choices name a look-alike group by its members (dup_group.note), never by its number: numbers change when
dedupe runs again, so a page loaded earlier can't apply a choice to a different group. Choices are stored
in `review_choice` (survives re-running dedupe) and applied to `decision` at once.

Sign-in: a signed HttpOnly cookie; changing DASHBOARD_PASSWORD signs every device out. Scripts may send
HTTP Basic auth instead. POSTs must be JSON from this site (Origin check + Content-Type).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import mimetypes
import os
import queue
import shutil
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .dedupe import kept_folder, kept_nas_ids, relocations

WORK = Path(os.environ.get("WORK", "/work"))
DB = WORK / "state" / "import.db"
THUMBS = WORK / "thumbs"
STAGING = WORK / "staging"
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
PAGE_SIZE = 20
THUMB_PX = 360          # longest side; cards show images at most 240 x 180 CSS px
THUMB_Q = 60            # WebP quality: small files, still clean at card size
PREVIEW_PX = 1600       # the large preview opened over the review page
PREVIEW_Q = 82
SESSION_DAYS = 30
COOKIE = "takeout_session"
STALL_MIN = 15          # no progress for this long while running -> amber
DEAD_SEC = 180          # no heartbeat for this long -> the pipeline isn't running
RAW = {"arw", "nef", "cr2", "cr3", "dng", "orf", "rw2", "raf"}
VIDEO_EXT = {"mp4", "mov", "m4v", "mp", "3gp", "mkv", "avi", "mpeg", "mpg", "wmv", "webm", "mts", "m2ts"}
ORDER = ["plan", "extract", "probe", "fixext", "phash", "dedupe", "metadata"]
STAGE_NAMES = {"plan": "planning", "extract": "unzipping", "probe": "reading metadata",
               "fixext": "fixing file extensions", "phash": "fingerprinting images",
               "dedupe": "finding duplicates", "metadata": "writing metadata"}
GROUP_TYPES = ["exact", "same_pixels", "same_name", "timelapse_copy", "snapchat", "original_name", "same_exposure", "live_motion", "lookalike"]


def web_root() -> Path | None:
    """WEB_ROOT, else a copy deployed next to the code (tools/deploy.sh), else the one built into the image."""
    for p in (os.environ.get("WEB_ROOT"), str(WORK / "app" / "web" / "out"), "/app/web/out"):
        if p and (Path(p) / "index.html").exists():
            return Path(p).resolve()
    return None


def db() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB), timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


def _exists(c, name: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


def _q(c, sql: str, default=0):
    try:
        r = c.execute(sql).fetchone()
        return r[0] if r and r[0] is not None else default
    except sqlite3.Error:
        return default


def _disk_busy() -> dict[str, int]:
    def ticks():
        out = {}
        for d in ("sda", "sdb", "sdc", "sdd"):
            try:
                out[d] = int(open(f"/sys/block/{d}/stat").read().split()[9])
            except (OSError, IndexError, ValueError):
                pass
        return out
    a = ticks()
    time.sleep(1)
    b = ticks()
    return {d: min(100, (b[d] - a[d]) // 10) for d in a if d in b}


# ----- progress -----------------------------------------------------------------------------------------

def progress() -> dict:
    """Everything the Progress page shows. Times are Unix seconds; the page words them ("3 min ago")."""
    c = db()
    st: dict = {}
    try:
        st = json.loads((WORK / "state" / "pipeline-status.json").read_text())
    except (OSError, ValueError):
        pass
    done_stages = {r[0] for r in c.execute("SELECT name FROM stage")} if _exists(c, "stage") else set()
    if st.get("stage") in ORDER:                 # after a restart, later stages run again: not done yet
        done_stages = set(ORDER[:ORDER.index(st["stage"])])
    now = time.time()

    alive = bool(st) and now - st.get("updated", 0) < DEAD_SEC
    stalled_for = now - st.get("progress_changed", now) if st else 0
    placed = _q(c, "SELECT count(*) FROM placed") if _exists(c, "placed") else 0
    pending = _q(c, "SELECT count(*) FROM dup_group WHERE type='lookalike' AND status='pending'") if _exists(c, "dup_group") else 0
    has_dec = _exists(c, "decision")
    n_place_t = _q(c, "SELECT count(*) FROM decision WHERE src='item' AND action='place'") if has_dec else 0
    # placement runs on its own (python -m takeout.place), so its progress comes from the rows it writes
    last_placed = _q(c, "SELECT max(t) FROM placed") if placed else 0
    n_quar = _q(c, "SELECT count(*) FROM quarantined") if placed and _exists(c, "quarantined") else 0
    n_quar_t = _q(c, "SELECT count(*) FROM decision WHERE src='nas' AND action='quarantine'") if placed and has_dec else 0
    last_quar = _q(c, "SELECT max(t) FROM quarantined") if n_quar else 0
    last_move = max(last_placed or 0, last_quar or 0)
    if placed and placed < n_place_t and now - last_move < STALL_MIN * 60:
        status = {"level": "ok", "kind": "placing", "done": placed, "total": n_place_t}
    elif placed and placed < n_place_t:
        status = {"level": "warn", "kind": "stalled", "minutes": int((now - last_move) // 60)}
    elif placed and n_quar < n_quar_t and now - last_move < STALL_MIN * 60:
        status = {"level": "ok", "kind": "quarantining", "done": n_quar, "total": n_quar_t}
    elif placed and placed >= n_place_t:
        status = {"level": "ok", "kind": "placed", "done": placed, "quarantined": n_quar, "since": last_move}
    elif st.get("state") == "error" or (not alive and st.get("error")):
        status = {"level": "bad", "kind": "error", "error": st.get("error"), "since": st.get("error_time")}
    elif st and not alive:
        status = {"level": "bad", "kind": "stopped", "since": st.get("updated")}
    elif st.get("state") == "waiting_for_you":
        status = {"level": "you", "kind": "waiting", "pending": pending}
    elif stalled_for > STALL_MIN * 60:
        status = {"level": "warn", "kind": "stalled", "minutes": int(stalled_for // 60)}
    elif st:
        status = {"level": "ok", "kind": "working", "stage": STAGE_NAMES.get(st.get("stage"), st.get("stage") or "starting")}
    else:
        status = {"level": "bad", "kind": "never", "since": None}
    if placed:
        status.update(progressChanged=last_move, heartbeat=last_move, started=_q(c, "SELECT min(t) FROM placed"))
    else:
        status.update(progressChanged=st.get("progress_changed"), heartbeat=st.get("updated"), started=st.get("started"))
    if st.get("previous_error"):
        status["previousError"] = {"error": st["previous_error"], "time": st.get("previous_error_time")}

    cur = st.get("stage")

    def state_of(name):
        return "done" if name in done_stages else "active" if name == cur else "todo"

    stages = []
    tot_b = _q(c, "SELECT sum(size) FROM item WHERE skip IS NULL")
    n_items = _q(c, "SELECT count(*) FROM item WHERE skip IS NULL")
    has_ex = _exists(c, "extracted")
    done_b = _q(c, "SELECT sum(i.size) FROM extracted e JOIN item i ON i.id=e.item_id") if has_ex else 0
    n_ex = _q(c, "SELECT count(*) FROM extracted") if has_ex else 0
    recent = _q(c, f"SELECT sum(i.size) FROM extracted e JOIN item i ON i.id=e.item_id WHERE e.t > {now - 900}") if has_ex else 0
    rate = recent / 900 if recent else 0
    stages.append({"id": "extract", "label": "Unzip", "done": done_b, "total": tot_b or 1, "state": state_of("extract"),
                   "unit": "bytes", "files": n_ex, "filesTotal": n_items, "rate": rate,
                   "eta": (tot_b - done_b) / rate if rate and state_of("extract") == "active" else None})
    n_nas = _q(c, "SELECT count(*) FROM nasfile") if _exists(c, "nasfile") else 0
    n_pr = _q(c, "SELECT count(*) FROM probe") if _exists(c, "probe") else 0
    stages.append({"id": "probe", "label": "Read metadata", "done": n_pr, "total": n_ex + n_nas, "state": state_of("probe"),
                   "unit": "files", "note": "Takeout + your library"})
    n_img = _q(c, "SELECT count(*) FROM extracted e JOIN item i ON i.id=e.item_id WHERE i.kind IN ('image','other') "
                  "AND e.ext NOT IN ('mp4','mov')") if has_ex else 0
    n_nimg = _q(c, "SELECT count(*) FROM nasfile WHERE kind='image'") if _exists(c, "nasfile") else 0
    n_ph = _q(c, "SELECT count(*) FROM phash") if _exists(c, "phash") else 0
    stages.append({"id": "phash", "label": "Fingerprint images", "done": n_ph, "total": n_img + n_nimg,
                   "state": state_of("phash"), "unit": "images"})
    stages.append({"id": "dedupe", "label": "Find duplicates", "done": 1 if "dedupe" in done_stages else 0, "total": 1,
                   "state": state_of("dedupe"), "unit": None})
    n_meta_t = _q(c, "SELECT count(*) FROM decision WHERE src='item' AND action IN ('place','review')") if has_dec else 0
    n_meta = _q(c, "SELECT count(*) FROM meta m JOIN decision d ON d.src='item' AND d.ref=m.item_id "
                   "WHERE d.action IN ('place','review')") if _exists(c, "meta") and has_dec else 0
    stages.append({"id": "metadata", "label": "Write metadata", "done": n_meta, "total": n_meta_t,
                   "state": state_of("metadata"), "unit": "files"})
    pl_t = _q(c, "SELECT sum(i.size) FROM decision d JOIN item i ON i.id=d.ref WHERE d.src='item' AND d.action='place'") \
        if has_dec else 0
    pl_b = _q(c, "SELECT sum(i.size) FROM placed p JOIN item i ON i.id=p.item_id") if placed else 0
    pl_rate, pl_eta = 0, None
    if placed and placed < n_place_t and last_placed and now - last_placed < STALL_MIN * 60:
        since = max(now - 900, _q(c, "SELECT min(t) FROM placed"))
        recent = _q(c, f"SELECT sum(i.size) FROM placed p JOIN item i ON i.id=p.item_id WHERE p.t > {since}")
        pl_rate = recent / max(60, now - since) if recent else 0
        pl_eta = (pl_t - pl_b) / pl_rate if pl_rate else None
    pl_state = "done" if n_place_t and placed >= n_place_t else "active" if placed else "todo"
    stages.append({"id": "place", "label": "Copy into Synology Photos", "done": pl_b or 0, "total": pl_t or 1,
                   "state": pl_state, "unit": "bytes", "files": placed, "filesTotal": n_place_t,
                   "rate": pl_rate, "eta": pl_eta, "note": "waits for your OK",
                   "quarantined": n_quar, "quarantineTotal": n_quar_t})

    dupes = None
    if has_dec and "dedupe" in done_stages:
        d = {f"{r[0]}:{r[1]}": r[2] for r in c.execute("SELECT src, action, count(*) FROM decision GROUP BY 1,2")}
        g = {r[0]: r[1] for r in c.execute("SELECT type, count(*) FROM dup_group GROUP BY 1")}
        dupes = {"newFromGoogle": d.get("item:place", 0), "alreadyOnNas": d.get("item:drop", 0),
                 "nasToQuarantine": d.get("nas:quarantine", 0), "lookalikePending": pending,
                 "groups": {t: g.get(t, 0) for t in GROUP_TYPES}}

    du = shutil.disk_usage(str(WORK))
    lines: list[str] = []
    try:
        with open(WORK / "state" / "pipeline.log", "rb") as f:
            f.seek(max(0, os.path.getsize(f.name) - 8000))
            lines = f.read().decode("utf-8", "replace").splitlines()[-12:]
    except OSError:
        pass
    return {"status": status, "stages": stages, "dupes": dupes,
            "disks": [{"name": k, "busy": v} for k, v in _disk_busy().items()],
            "freeBytes": du.free, "totalBytes": du.total,
            "log": [l[11:] if len(l) > 11 else l for l in lines if not l.startswith(" ")],
            "now": now}


# ----- groups -------------------------------------------------------------------------------------------

def _member_info(c, src: str, ref: int) -> dict:
    if src == "item":
        r = c.execute("""SELECT i.folder||'/'||i.fname AS name, i.size, e.path, e.ext, p.w, p.h, m.local_dt FROM item i
                         JOIN extracted e ON e.item_id=i.id LEFT JOIN phash p ON p.src='item' AND p.ref=i.id
                         LEFT JOIN meta m ON m.item_id=i.id WHERE i.id=?""", (ref,)).fetchone()
        live = c.execute("""SELECT 1 FROM item v JOIN item s ON s.pair_key=v.pair_key WHERE s.id=? AND s.kind='image'
                             AND v.kind='video' LIMIT 1""", (ref,)).fetchone()
        return {"name": r["name"], "origin": "takeout", "size": r["size"], "w": r["w"], "h": r["h"],
                "date": r["local_dt"], "path": str(STAGING / r["path"]), "live": bool(live),
                "video": r["ext"] in VIDEO_EXT}
    r = c.execute("""SELECT n.path, n.size, n.kind, p.w, p.h, pr.json FROM nasfile n LEFT JOIN phash p ON p.src='nas' AND p.ref=n.id
                     LEFT JOIN probe pr ON pr.src='nas' AND pr.ref=n.id WHERE n.id=?""", (ref,)).fetchone()
    j = json.loads(r["json"] or "{}")
    stem = r["path"].rsplit(".", 1)[0]
    pat = stem.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
    live = r["kind"] == "image" and c.execute(
        "SELECT 1 FROM nasfile WHERE kind='video' AND path LIKE ? ESCAPE '\\' LIMIT 1", (pat,)).fetchone()
    date = j.get("EXIF:DateTimeOriginal") or j.get("QuickTime:CreateDate")
    if isinstance(date, str) and len(date) >= 19 and date[4] == ":":
        date = date[:10].replace(":", "-") + date[10:19]
    return {"name": r["path"].replace("/volume1/photo/", ""), "origin": "nas", "size": r["size"],
            "w": r["w"], "h": r["h"], "date": date if isinstance(date, str) else None, "path": r["path"],
            "live": bool(live), "video": r["kind"] == "video", "alwaysKept": kept_folder(r["path"])}


def group_json(c, g) -> dict:
    cols = {r[1] for r in c.execute("PRAGMA table_info(dup_member)")}
    sugg = "suggested" if "suggested" in cols else "keeper"
    ms = c.execute(f"SELECT src, ref, keeper, why, {sugg} AS suggested FROM dup_member WHERE group_id=? "
                   "ORDER BY suggested DESC, src, ref", (g["id"],)).fetchall()
    goes = {(r["src"], r["ref"]): r for r in relocations(c, g["id"])} if _exists(c, "decision") else {}
    members = []
    for m in ms:
        info = _member_info(c, m["src"], m["ref"])
        info.pop("path")
        rl = goes.get((m["src"], m["ref"]))
        members.append({"key": f"{m['src']}:{m['ref']}", **info, "why": m["why"], "keeper": bool(m["keeper"]),
                        "suggested": bool(m["suggested"]),
                        "goesInto": rl["folder"].replace("/volume1/photo/", "") if rl else None})
    return {"id": g["id"], "key": g["note"], "type": g["type"], "status": g["status"], "members": members}


def _counts(c) -> dict:
    if not _exists(c, "dup_group"):
        return {"pending": 0, "decided": 0}
    r = dict(c.execute("SELECT status, count(*) FROM dup_group WHERE type='lookalike' GROUP BY 1").fetchall())
    return {"pending": r.get("pending", 0), "decided": r.get("decided", 0)}


def review(q: dict) -> dict:
    c = db()
    if not _exists(c, "dup_group"):
        return {"ready": False, "show": "pending", "groups": [], "counts": _counts(c), "hasMore": False}
    show = "decided" if q.get("show", [""])[0] == "decided" else "pending"
    after = int(q.get("after", ["0"])[0] or 0)
    gs = c.execute("SELECT * FROM dup_group WHERE type='lookalike' AND status=? AND id>? ORDER BY id LIMIT ?",
                   (show, after, PAGE_SIZE + 1)).fetchall()
    if show == "pending":
        try:
            _warm_review(after, 3, priority=0)          # this page first, then the next two
        except sqlite3.Error:
            pass
    return {"ready": True, "show": show, "groups": [group_json(c, g) for g in gs[:PAGE_SIZE]],
            "counts": _counts(c), "hasMore": len(gs) > PAGE_SIZE}


def auto(q: dict) -> dict:
    c = db()
    t = q.get("type", ["exact"])[0]
    t = t if t in GROUP_TYPES else "exact"
    n = max(1, int(q.get("page", ["1"])[0] or 1))
    if not _exists(c, "dup_group"):
        return {"ready": False, "type": t, "groups": [], "counts": {}, "page": n, "hasMore": False}
    gs = c.execute("SELECT * FROM dup_group WHERE type=? ORDER BY id LIMIT ? OFFSET ?",
                   (t, PAGE_SIZE + 1, (n - 1) * PAGE_SIZE)).fetchall()
    counts = dict(c.execute("SELECT type, count(*) FROM dup_group GROUP BY 1").fetchall())
    return {"ready": True, "type": t, "groups": [group_json(c, g) for g in gs[:PAGE_SIZE]],
            "counts": {k: counts.get(k, 0) for k in GROUP_TYPES}, "page": n, "hasMore": len(gs) > PAGE_SIZE}


# ----- choices ------------------------------------------------------------------------------------------

class Refused(Exception):
    """A choice that can't be applied; the message is shown to you and nothing is changed."""


def apply_choices(c, choices: list[tuple[str, list[str] | None]], undo: bool = False,
                  keep_none: bool = False) -> dict[str, str | None]:
    """Record your choice for each look-alike group, named by its exact members (key), or undo it.
    One write transaction (lock taken first, so the checks and the changes see the same tables); a group
    that can't take the choice is skipped. Returns key -> None (applied) or the reason it wasn't.
    keep=None means 'the suggested keepers'."""
    from .dedupe import enforce_keep_folders, follow_live_pairs
    out: dict[str, str | None] = {}
    done = set()
    c.execute("BEGIN IMMEDIATE")
    try:
        for key, keep in choices:
            try:
                done.add(_apply_one(c, key, keep, undo, keep_none))
                out[key] = None
            except Refused as e:
                out[key] = str(e)
        if done:
            follow_live_pairs(c, done)
            enforce_keep_folders(c, done)       # files in an always-kept folder stay, whatever was sent
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    return out


def _apply_one(c, key: str, keep: list[str] | None, undo: bool, keep_none: bool = False) -> int:
    row = c.execute("SELECT id FROM dup_group WHERE type='lookalike' AND note=?", (key,)).fetchone()
    if not row:
        raise Refused("This group isn't there any more: the duplicate search ran again since the page was "
                      "loaded (or is running now). Reload the page; nothing was changed.")
    gid = row[0]
    ms = c.execute("SELECT src, ref, keeper FROM dup_member WHERE group_id=?", (gid,)).fetchall()
    if keep is None and not undo:
        keep = [f"{m['src']}:{m['ref']}" for m in ms if m["keeper"]]
    members = {f"{m['src']}:{m['ref']}" for m in ms}
    moved = []
    for table, col, src in (("placed", "item_id", "item"), ("quarantined", "nas_id", "nas")):
        refs = [m["ref"] for m in ms if m["src"] == src]
        if refs and _exists(c, table):
            moved += c.execute(f"SELECT 1 FROM {table} WHERE {col} IN ({','.join('?' * len(refs))})", refs).fetchall()
    if moved:
        raise Refused("Files of this group were already copied into Synology Photos or quarantined, so the "
                      "choice can't change here any more (state/undo-placement.sh reverses a placement).")
    if undo:
        c.execute("DELETE FROM review_choice WHERE key=?", (key,))
        c.execute("UPDATE dup_group SET status='pending' WHERE id=?", (gid,))
        cols = {r[1] for r in c.execute("PRAGMA table_info(dup_member)")}
        if "suggested" in cols:
            c.execute("UPDATE dup_member SET keeper=COALESCE(suggested, keeper) WHERE group_id=?", (gid,))
        for m in ms:
            c.execute("UPDATE decision SET action='review', group_id=? WHERE src=? AND ref=?", (gid, m["src"], m["ref"]))
    else:
        if keep_none:
            keep = []                                   # Delete all: none of them is kept
        elif not keep:
            raise Refused("Keep at least one photo, or choose Not duplicates or Delete all.")
        if not set(keep) <= members:
            raise Refused("The photos on that page don't belong to this group any more. Reload the page; nothing "
                          "was changed.")
        fixed = {f"nas:{m['ref']}" for m in ms if m["src"] == "nas" and m["ref"] in kept_nas_ids(c)}
        keep = sorted(set(keep) | fixed)               # files in an always-kept folder are never set aside
        c.execute("INSERT OR REPLACE INTO review_choice VALUES (?,?,?)", (key, json.dumps(sorted(keep)), time.time()))
        c.execute("UPDATE dup_group SET status='decided' WHERE id=?", (gid,))
        for m in ms:
            k = f"{m['src']}:{m['ref']}"
            kept = k in keep
            c.execute("UPDATE dup_member SET keeper=? WHERE group_id=? AND src=? AND ref=?", (int(kept), gid, m["src"], m["ref"]))
            act = ("place" if m["src"] == "item" else "keep") if kept else ("drop" if m["src"] == "item" else "quarantine")
            c.execute("UPDATE decision SET action=?, group_id=? WHERE src=? AND ref=?", (act, gid, m["src"], m["ref"]))
    return gid


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def decide(body: dict) -> tuple[int, dict]:
    """POST /api/decide. op: keep {key, keep[]} | all {key} | undo {key} | page {groups: [{key, keep[]}]}
    (a page of groups, each saved exactly as ticked)."""
    op = body.get("op")
    if op == "page":
        groups = body.get("groups")
        if not isinstance(groups, list) or not groups or len(groups) > 200 or not all(
                isinstance(g, dict) and isinstance(g.get("key"), str) and g["key"] and _strs(g.get("keep", [])) for g in groups):
            return 400, {"error": "No groups were named. Reload the page."}
        choices = [(g["key"], g.get("keep", [])) for g in groups]
    else:
        key = body.get("key")
        if not isinstance(key, str) or not key:
            return 400, {"error": "No group was named. Reload the page."}
        if op == "keep":
            keep = body.get("keep", [])
            if not isinstance(keep, list) or not all(isinstance(k, str) for k in keep):
                return 400, {"error": "Bad request."}
            choices = [(key, keep)]
        elif op == "all":
            choices = [(key, [k for k in key.split(",") if k])]
        elif op == "none":
            choices = [(key, [])]
        elif op == "undo":
            choices = [(key, None)]
        else:
            return 400, {"error": "Unknown action."}
    c = db()
    try:
        res = apply_choices(c, choices, undo=op == "undo", keep_none=op == "none")
    except sqlite3.Error as e:
        return 503, {"error": f"The database is busy ({e}). Nothing was saved; try again in a minute."}
    results = []
    for k, err in res.items():
        g = c.execute("SELECT * FROM dup_group WHERE type='lookalike' AND note=?", (k,)).fetchone()
        results.append({"key": k, "ok": err is None, "error": err, "group": group_json(c, g) if g else None})
    return 200, {"results": results, "counts": _counts(c)}


# ----- images -------------------------------------------------------------------------------------------

def _raw_preview(path: str) -> bytes | None:
    try:
        r = subprocess.run(["exiftool", "-b", "-JpgFromRaw", "-PreviewImage", path], capture_output=True, timeout=60)
        return r.stdout or None
    except (OSError, subprocess.SubprocessError):
        return None


def _thumb_path(src: str, ref: int, px: int = THUMB_PX) -> Path:
    return THUMBS / (f"{src}-{int(ref)}.webp" if px == THUMB_PX else f"{src}-{int(ref)}.p{px}.webp")


_gen_guard = threading.Lock()
_gen_locks: dict[str, threading.Lock] = {}
_gen_slots = threading.BoundedSemaphore(2)      # thumbnails made for page requests at once; the background
                                                # worker makes one at a time on its own (memory: 1 GB cap)
_preview_slot = threading.BoundedSemaphore(1)   # large previews decode whole HEICs (24 MP: ~75 MB): one at a time


ORIENT = {2: 0, 3: 3, 4: 1, 5: 5, 6: 4, 7: 6, 8: 2}    # EXIF orientation -> PIL transpose method (as ImageOps.exif_transpose)
try:
    import ctypes
    _LIBC = ctypes.CDLL("libc.so.6")
except (OSError, ImportError):
    _LIBC = None


def _heif_preview(path: str):
    """The small preview stored inside a HEIC (iPhones: 320 px or so), oriented; None if there isn't one.
    Avoids decoding the full 12-48 megapixels just for a thumbnail."""
    from PIL import Image
    import pillow_heif
    hf = pillow_heif.open_heif(path, convert_hdr_to_8bit=True)
    img = hf[hf.primary_index]
    if not img.info.get("thumbnails"):
        return None
    im = img.get_thumbnail(0).to_pillow()
    if max(im.size) < 200:
        return None
    with Image.open(path) as full:                   # reads the header only
        o = full.getexif().get(0x0112, 1)
    return im.transpose(ORIENT[o]) if o in ORIENT else im


def _render_thumb(path: str, px: int = THUMB_PX, q: int = THUMB_Q) -> bytes | None:
    from PIL import Image
    import pillow_heif
    pillow_heif.register_heif_opener()
    pillow_heif.options.DECODE_THREADS = 1      # fewer decode buffers at once (a 24 MP HEIC still takes ~380 MB)
    with open(path, "rb") as f:
        head = f.read(12)
    is_jpeg = head[:3] == b"\xff\xd8\xff"
    if head[4:8] == b"ftyp":
        try:
            pv = _heif_preview(path)
        except Exception:  # noqa: BLE001  (not a HEIF pillow_heif understands: decode it the normal way)
            pv = None
        if pv is not None and max(pv.size) >= px:
            pv = pv.convert("RGB")
            pv.thumbnail((px, px), Image.Resampling.BILINEAR)
            b = io.BytesIO()
            pv.save(b, "WEBP", quality=q, method=4)
            return b.getvalue()
    data = _raw_preview(path) if path.rsplit(".", 1)[-1].lower() in RAW and not is_jpeg else None
    try:
        with Image.open(io.BytesIO(data) if data else path) as im:
            # decode at 1/2 .. 1/8 size (JPEG and MPO, the multi-picture JPEG many cameras and iPhones write;
            # other formats ignore it): a 27 MP camera JPEG took 321 MB decoded in full, ~15 MB this way
            im.draft("RGB", (px, px))
            o = im.getexif().get(0x0112, 1)
            # shrink first, then turn upright: turning the full image first made a second full-size copy
            # (a 24 MP HEIC, which can't be decoded smaller: ~72 MB more)
            im.thumbnail((px, px), Image.Resampling.BILINEAR if px == THUMB_PX else Image.Resampling.LANCZOS,
                         reducing_gap=2.0)
            out = im if im.mode == "RGB" else im.convert("RGB")
            if o in ORIENT:
                out = out.transpose(ORIENT[o])
            b = io.BytesIO()
            out.save(b, "WEBP", quality=q, method=4)
            return b.getvalue()
    finally:
        if px != THUMB_PX and _LIBC:
            _LIBC.malloc_trim(0)                       # give the big decode buffers back to the system


def make_thumb(src: str, ref: int, wait: bool = True, background: bool = False, px: int = THUMB_PX) -> bytes | None:
    """The thumbnail (or, px=PREVIEW_PX, the large preview), made once and kept in THUMBS. A file that can't be
    shown (a video, a broken image) leaves a .none marker so it isn't tried again."""
    out = _thumb_path(src, ref, px)
    if out.exists():
        return out.read_bytes()
    none = out.with_suffix(".none")
    if none.exists():
        return None
    key = f"{src}:{ref}:{px}"
    with _gen_guard:
        lock = _gen_locks.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=wait):
        return None                                  # the other path is making it right now
    try:
        if out.exists():                             # made while we waited
            return out.read_bytes()
        slot = _preview_slot if px != THUMB_PX else None if background else _gen_slots
        if slot:
            slot.acquire()
        try:
            conn = db()
            try:
                info = _member_info(conn, src, int(ref))
            finally:
                conn.close()
            try:
                b = None if info.get("video") else _render_thumb(
                    info["path"], px, THUMB_Q if px == THUMB_PX else PREVIEW_Q)
            except Exception:  # noqa: BLE001  (unreadable files just get no thumbnail)
                b = None
        finally:
            if slot:
                slot.release()
        THUMBS.mkdir(parents=True, exist_ok=True)
        if b is None:
            none.touch()
            return None
        tmp = out.with_suffix(".tmp")
        tmp.write_bytes(b)
        os.replace(tmp, out)
        return b
    finally:
        lock.release()
        with _gen_guard:
            _gen_locks.pop(key, None)


def thumb(key: str) -> bytes | None:
    src, ref = key.split(":")
    return make_thumb(src, int(ref))


def preview(key: str) -> bytes | None:
    src, ref = key.split(":")
    return make_thumb(src, int(ref), px=PREVIEW_PX)


# ----- thumbnails made ahead of time -------------------------------------------------------------------
# One background worker makes the thumbnails of the look-alike groups waiting for review, in the order the
# review page shows them. When a page is opened, its groups and the next two pages jump the queue.
_warm_q: queue.PriorityQueue = queue.PriorityQueue()
_warm_seen: set[str] = set()
_warm_n = 0


def warm(keys: list[str], priority: int) -> None:
    global _warm_n
    for k in keys:
        src, ref = k.split(":")
        p = _thumb_path(src, int(ref))
        if p.exists() or p.with_suffix(".none").exists():
            continue
        if priority > 0 and k in _warm_seen:
            continue                                     # already queued; only page requests re-queue
        _warm_seen.add(k)
        _warm_n += 1
        _warm_q.put((priority, _warm_n, k))


def _warm_worker() -> None:
    while True:
        _, _, k = _warm_q.get()
        try:
            src, ref = k.split(":")
            make_thumb(src, int(ref), wait=False, background=True)
        except Exception:  # noqa: BLE001  (keep going: a missing thumbnail is made on request instead)
            pass


def _warm_review(after: int, pages: int, priority: int) -> None:
    rows = db().execute("""SELECT m.src, m.ref FROM dup_member m JOIN dup_group g ON g.id=m.group_id
                           WHERE g.id IN (SELECT id FROM dup_group WHERE type='lookalike' AND status='pending'
                                          AND id>? ORDER BY id LIMIT ?) ORDER BY g.id""",
                        (after, PAGE_SIZE * pages)).fetchall()
    warm([f"{s}:{r}" for s, r in rows], priority)


def full(key: str) -> tuple[bytes, str] | None:
    """The original for formats every browser shows; otherwise a large JPEG made from it."""
    src, ref = key.split(":")
    path = _member_info(db(), src, int(ref))["path"]
    with open(path, "rb") as f:
        head = f.read(12)
    kind = ("image/jpeg" if head[:3] == b"\xff\xd8\xff" else "image/png" if head[:4] == b"\x89PNG" else
            "image/gif" if head[:3] == b"GIF" else "image/webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else None)
    if kind:
        return Path(path).read_bytes(), kind
    from PIL import Image, ImageOps
    import pillow_heif
    pillow_heif.register_heif_opener()
    data = _raw_preview(path) if path.rsplit(".", 1)[-1].lower() in RAW else None
    try:
        with Image.open(io.BytesIO(data) if data else path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((2400, 2400))
            b = io.BytesIO()
            im.save(b, "JPEG", quality=88)
            return b.getvalue(), "image/jpeg"
    except Exception:
        return None


# ----- sign-in ------------------------------------------------------------------------------------------
_KEY: bytes | None = None
_FAILS: dict[str, list[float]] = {}


def _session_key() -> bytes:
    """Random key kept in state/ (survives restarts), mixed with the password so changing it signs all out."""
    global _KEY
    if _KEY is None:
        p = WORK / "state" / "dash-session.key"
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(32))
        except FileExistsError:
            pass
        _KEY = hmac.new(p.read_bytes(), PASSWORD.encode(), hashlib.sha256).digest()
    return _KEY


def _token(exp: int) -> str:
    return f"{exp}.{hmac.new(_session_key(), str(exp).encode(), hashlib.sha256).hexdigest()}"


def _token_exp(tok: str) -> int | None:
    """Expiry of a valid, unexpired token, else None."""
    try:
        exp = int(tok.split(".", 1)[0])
    except ValueError:
        return None
    return exp if exp > time.time() and hmac.compare_digest(tok, _token(exp)) else None


def _safe_next(n: str) -> str:
    return n if n.startswith("/") and not n.startswith("//") and not n.startswith("/login") else "/"


# ----- people names: Google names -> Immich face groups (see immich_people.py) --------------------------
PEOPLE = WORK / "state" / "people"
_people_lock = threading.Lock()
_people_running = threading.Event()


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _write_json(p: Path, obj) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def _applied_names(applied: dict) -> dict[str, dict]:
    return {r["name"]: r for r in applied.get("results", [])}


def people_view() -> dict:
    prop = _read_json(PEOPLE / "proposals.json", None)
    if prop is None:
        return {"ready": False}
    choices = _read_json(PEOPLE / "choices.json", {})
    done = _applied_names(_read_json(PEOPLE / "applied.json", {}))
    people = []
    for p in prop["people"]:
        c = choices.get(p["name"])
        people.append({
            "name": p["name"], "faces": p["faces"], "allConfident": p["all_confident"],
            "groups": [{"id": g["person_id"], "share": g["share"], "strong": g["strong_votes"], "faces": g["faces"],
                        "photos": g["photos_with_names"], "confident": g["confident"], "runnerUp": g["runner_up"]}
                       for g in p["groups"]],
            "apply": bool(c and c.get("apply")),
            "include": c["include"] if c else [g["person_id"] for g in p["groups"] if g["confident"]],
            "result": done.get(p["name"]),
        })
    s = prop["summary"]
    return {"ready": True, "running": _people_running.is_set(), "people": people,
            "summary": {"googleNames": s["google_names"], "matched": s["names_matched"], "groups": s["groups_proposed"],
                        "confident": s["groups_confident"], "unmatched": s["names_unmatched"],
                        "photosWithNames": s["immich_assets_with_names"]}}


def people_choose(body: dict) -> tuple[int, dict]:
    """body: {"choices": [{"name", "apply": bool, "include": [group ids]}]}; each saved on its own."""
    prop = _read_json(PEOPLE / "proposals.json", None)
    items = body.get("choices")
    if prop is None or not isinstance(items, list) or not items:
        return 400, {"error": "bad request"}
    groups = {p["name"]: {g["person_id"] for g in p["groups"]} for p in prop["people"]}
    with _people_lock:
        if _people_running.is_set():
            return 409, {"error": "Names are being applied to Immich right now. Try again when that's done."}
        done = _applied_names(_read_json(PEOPLE / "applied.json", {}))
        choices = _read_json(PEOPLE / "choices.json", {})
        for c in items:
            name, apply, include = c.get("name"), c.get("apply"), c.get("include")
            if (name not in groups or not isinstance(apply, bool) or not isinstance(include, list)
                    or not set(include) <= groups[name]):
                return 400, {"error": "bad request"}
            if name in done and not done[name].get("error"):
                return 409, {"error": f"{name} was already applied in Immich."}
            choices[name] = {"apply": apply, "include": include}
        _write_json(PEOPLE / "choices.json", choices)
    return 200, people_view()


def people_apply() -> tuple[int, dict]:
    from .immich_people import Immich, apply_people
    with _people_lock:
        if _people_running.is_set():
            return 409, {"error": "Already applying."}
        prop = _read_json(PEOPLE / "proposals.json", None)
        if prop is None:
            return 400, {"error": "No proposals yet."}
        applied = _read_json(PEOPLE / "applied.json", {"results": []})
        done = {n for n, r in _applied_names(applied).items() if not r.get("error")}
        choices = {n: c for n, c in _read_json(PEOPLE / "choices.json", {}).items() if c.get("apply") and n not in done}
        if not choices:
            return 400, {"error": "No approved names are waiting."}
        _people_running.set()

    def run():
        try:
            im = Immich.from_file(WORK / "secrets" / "immich.json")
            results = apply_people(im, prop, choices, log=lambda *_: None)
            with _people_lock:
                cur = _read_json(PEOPLE / "applied.json", {"results": []})
                keep = [r for r in cur.get("results", []) if r["name"] not in {x["name"] for x in results}]
                _write_json(PEOPLE / "applied.json", {"results": keep + [{**r, "at": time.time()} for r in results]})
        finally:
            _people_running.clear()

    threading.Thread(target=run, daemon=True).start()
    return 202, people_view()


def face_thumb(pid: str) -> tuple[bytes, str] | None:
    import re
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", pid):
        return None
    from .immich_people import Immich
    try:
        return Immich.from_file(WORK / "secrets" / "immich.json").call("GET", f"/people/{pid}/thumbnail", raw=True)
    except Exception:  # noqa: BLE001  (merged away, Immich down, ...)
        return None


# ----- HTTP ---------------------------------------------------------------------------------------------
PUBLIC_PAGES = {"/login", "/login.html", "/404", "/404.html"}
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("text/plain", ".txt")


def _is_asset(p: str) -> bool:
    """The web app's own files: hold no data, so they're served signed in or not."""
    if p.startswith("/_next/") or p in PUBLIC_PAGES:
        return True
    return not p.startswith(("/thumb/", "/preview/", "/full/", "/face/", "/api/")) and "." in p.rsplit("/", 1)[-1]


class H(BaseHTTPRequestHandler):
    server_version = "takeout-dashboard"
    sys_version = ""
    protocol_version = "HTTP/1.1"       # keep-alive: a page of thumbnails reuses a few TLS connections
    timeout = 120                       # close idle keep-alive connections

    def setup(self):
        super().setup()
        # send each response at once: with keep-alive, Nagle + delayed ACK otherwise add ~40 ms per image
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def log_message(self, fmt, *args):            # requests are not logged (paths contain file names)
        pass

    # --- auth ---------------------------------------------------------------------------------------
    def _cookie(self) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return ""

    def _authed(self) -> bool:
        """Session cookie (browsers) or HTTP Basic (scripts). Renews a cookie older than a day."""
        self._set_cookie = None
        exp = _token_exp(self._cookie())
        if exp:
            if exp - time.time() < (SESSION_DAYS - 1) * 86400:
                self._set_cookie = self._cookie_header(_token(int(time.time()) + SESSION_DAYS * 86400), SESSION_DAYS * 86400)
            return True
        a = self.headers.get("Authorization", "")
        if a.startswith("Basic "):
            try:
                _, pw = base64.b64decode(a[6:]).decode().split(":", 1)
                return bool(PASSWORD) and hmac.compare_digest(pw.encode(), PASSWORD.encode())
            except Exception:
                return False
        return False

    @staticmethod
    def _cookie_header(value: str, max_age: int) -> str:
        return f"{COOKIE}={value}; Path=/; Max-Age={max_age}; HttpOnly; Secure; SameSite=Lax"

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return origin != "null" and urllib.parse.urlparse(origin).netloc == self.headers.get("Host", "")

    # --- responses ----------------------------------------------------------------------------------
    def _send(self, body: bytes, ctype: str, code: int = 200, cache: str = "no-store", cookie: str | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        if cookie or getattr(self, "_set_cookie", None):
            self.send_header("Set-Cookie", cookie or self._set_cookie)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200, cookie: str | None = None):
        self._send(json.dumps(obj, separators=(",", ":")).encode(), "application/json", code, cookie=cookie)

    def _redirect(self, location: str):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if getattr(self, "_set_cookie", None):
            self.send_header("Set-Cookie", self._set_cookie)
        self.end_headers()

    def _static(self, path: str):
        root = web_root()
        if root is None:
            return self._send(b"The web app isn't built: run `npm ci && npm run build` in web/.", "text/plain", 503)
        rel = urllib.parse.unquote(path).lstrip("/")
        cands = [root / "index.html"] if not rel else [root / rel, root / f"{rel}.html", root / rel / "index.html"]
        f = next((p for p in cands if p.is_file()), None)
        if f is not None:
            f = f.resolve()
            if root not in f.parents:                      # no ../ out of the web root
                f = None
        if f is None:
            nf = root / "404.html"
            return self._send(nf.read_bytes() if nf.exists() else b"not found", "text/html; charset=utf-8", 404)
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/json":
            ctype += "; charset=utf-8"
        cache = "public, max-age=31536000, immutable" if rel.startswith("_next/static/") else "no-cache"
        self._send(f.read_bytes(), ctype, cache=cache)

    # --- routes -------------------------------------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path
        if p == "/api/session":
            return self._json({"signedIn": self._authed()})
        if _is_asset(p):
            return self._static(p)
        authed = self._authed()
        if p.startswith("/api/"):
            if not authed:
                return self._json({"error": "signed out"}, 401)
            try:
                if p == "/api/progress":
                    return self._json(progress())
                if p == "/api/review":
                    return self._json(review(q))
                if p == "/api/auto":
                    return self._json(auto(q))
                if p == "/api/people":
                    return self._json(people_view())
                return self._json({"error": "not found"}, 404)
            except sqlite3.Error as e:
                return self._json({"error": f"The database is busy ({e}). Try again in a minute."}, 503)
        if p.startswith(("/thumb/", "/preview/", "/full/")):
            if not authed:
                return self._send(b"sign in first", "text/plain", 401)
            try:
                if p.startswith(("/thumb/", "/preview/")):
                    b = thumb(p[7:]) if p.startswith("/thumb/") else preview(p[9:])
                    return (self._send(b, "image/webp", cache="private, max-age=2592000, immutable") if b
                            else self._send(b"", "text/plain", 404, cache="private, max-age=3600"))
                r = full(p[6:])
                return self._send(r[0], r[1], cache="private, max-age=86400") if r else self._send(b"", "text/plain", 404)
            except (OSError, ValueError, TypeError, sqlite3.Error):
                return self._send(b"", "text/plain", 404)
        if p.startswith("/face/"):
            if not authed:
                return self._send(b"sign in first", "text/plain", 401)
            r = face_thumb(p[6:])
            return self._send(r[0], r[1], cache="private, max-age=3600") if r else self._send(b"", "text/plain", 404)
        if p in ("/decide", "/logout"):                    # old form targets
            return self._redirect("/review" if p == "/decide" else "/")
        if not authed:
            return self._redirect("/login?" + urllib.parse.urlencode({"next": self.path}))
        return self._static(p)

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        n = int(self.headers.get("Content-Length", "0") or 0)
        if n > 1_000_000:
            return self._json({"error": "too large"}, 413)
        raw = self.rfile.read(n)
        if not self._same_origin() or not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._json({"error": "refused"}, 403)
        try:
            body = json.loads(raw or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self._json({"error": "bad request"}, 400)
        if p == "/api/login":
            return self._login(body)
        if p == "/api/logout":
            return self._json({"ok": True}, cookie=self._cookie_header("", 0))
        if not self._authed():
            return self._json({"error": "signed out"}, 401)
        if p == "/api/decide":
            code, out = decide(body)
            return self._json(out, code)
        if p == "/api/people/choose":
            code, out = people_choose(body)
            return self._json(out, code)
        if p == "/api/people/apply":
            code, out = people_apply()
            return self._json(out, code)
        return self._json({"error": "not found"}, 404)

    def _login(self, body: dict):
        ip, now = self.client_address[0], time.time()
        recent = [t for t in _FAILS.get(ip, []) if now - t < 900]
        if len(recent) >= 10:
            return self._json({"error": "Too many wrong passwords. Try again in 15 minutes."}, 429)
        pw = body.get("password")
        if isinstance(pw, str) and PASSWORD and hmac.compare_digest(pw.encode(), PASSWORD.encode()):
            _FAILS.pop(ip, None)
            return self._json({"ok": True, "next": _safe_next(str(body.get("next") or "/"))},
                              cookie=self._cookie_header(_token(int(now) + SESSION_DAYS * 86400), SESSION_DAYS * 86400))
        _FAILS[ip] = recent + [now]
        time.sleep(1)                                         # slows guessing
        return self._json({"error": "That password isn't right."}, 401)


def _warm() -> None:
    """At start: build the NAS Live Photo index (so the first review choice doesn't wait ~2 s), then queue
    the thumbnails of every look-alike group waiting for review, in review order."""
    try:
        from .dedupe import _nas_live_cached
        _nas_live_cached(db())
    except Exception:  # noqa: BLE001  (no database yet: the first choice builds it instead)
        pass
    try:
        _warm_review(0, 1_000_000, priority=5)
    except sqlite3.Error:
        pass


def main() -> None:
    if not PASSWORD:
        raise SystemExit("DASHBOARD_PASSWORD is not set")
    threading.Thread(target=_warm_worker, daemon=True).start()
    threading.Thread(target=_warm, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("DASHBOARD_PORT", "8765"))), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(WORK / "secrets" / "dash-cert.pem", WORK / "secrets" / "dash-key.pem")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
