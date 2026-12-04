"""Dashboard + review page. HTTPS (self-signed) + password, LAN/Tailscale only (port 8765).

Pages
  /            progress of every stage
  /review      look-alike groups (you decide; nothing moves until you do)
  /auto        automatic duplicate groups (exact / same pixels / Live Photo motion), for inspection
  /thumb/...   small JPEG thumbnails, cached in takeout-work/thumbs
Decisions are stored in `review_choice` (survives re-running dedupe) and applied to `decision` at once.
"""
from __future__ import annotations

import base64
import hmac
import html
import io
import json
import os
import sqlite3
import ssl
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORK = Path(os.environ.get("WORK", "/work"))
DB = WORK / "state" / "import.db"
THUMBS = WORK / "thumbs"
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
PER_PAGE = 20
STAGING = WORK / "staging"

CSS = """
:root{--bg:#f6f7f9;--fg:#1d2330;--muted:#5d6678;--card:#fff;--line:#dfe3ea;--accent:#2f6fde;--keep:#1f8a4c;--drop:#b3402e}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e9ef;--muted:#9aa3b5;--card:#1d2129;--line:#2d3340;--accent:#6c9cff;--keep:#4fc27f;--drop:#ef7b67}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
header{padding:14px 16px;border-bottom:1px solid var(--line);display:flex;gap:18px;align-items:center;flex-wrap:wrap}
header b{font-size:17px}header a{color:var(--accent);text-decoration:none}main{padding:16px;max-width:1200px;margin:auto}
table{border-collapse:collapse;width:100%}td,th{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;margin:0 0 16px}
.grid{display:flex;gap:12px;flex-wrap:wrap}.m{width:230px;border:2px solid var(--line);border-radius:8px;padding:8px}
.m img{width:100%;height:170px;object-fit:contain;background:#0001;border-radius:4px}.m.keep{border-color:var(--keep)}
.small{font-size:12.5px;color:var(--muted);word-break:break-all}.tag{font-size:12px;padding:1px 6px;border-radius:9px;border:1px solid var(--line)}
button{font:inherit;padding:6px 12px;border-radius:7px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
button.primary{background:var(--accent);color:#fff;border-color:var(--accent)}label{display:block;margin-top:6px}
.pager a{margin-right:10px;color:var(--accent)}
"""


def db() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB), timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


def page(title: str, body: str) -> bytes:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>{CSS}</style></head><body><header><b>Takeout import</b>
<a href="/">Progress</a><a href="/review">Review look-alikes</a><a href="/auto">Automatic duplicates</a></header>
<main>{body}</main></body></html>""".encode()


def _exists(c, name: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


def progress() -> bytes:
    c = db()
    rows = []

    def count(sql: str) -> str:
        try:
            return f"{c.execute(sql).fetchone()[0]:,}"
        except sqlite3.Error:
            return "–"
    planned = count("SELECT count(*) FROM item WHERE skip IS NULL")
    rows.append(("Planned for import", planned))
    for label, table, sql in [("Unzipped", "extracted", "SELECT count(*) FROM extracted"),
                              ("Metadata read", "probe", "SELECT count(*) FROM probe WHERE src='item'"),
                              ("Library files read", "probe", "SELECT count(*) FROM probe WHERE src='nas'"),
                              ("Fingerprinted images", "phash", "SELECT count(*) FROM phash"),
                              ("Metadata written", "meta", "SELECT count(*) FROM meta"),
                              ("Placed in Google Photos", "placed", "SELECT count(*) FROM placed"),
                              ("NAS duplicates in quarantine", "quarantined", "SELECT count(*) FROM quarantined")]:
        rows.append((label, count(sql) if _exists(c, table) else "not started"))
    dec = ""
    if _exists(c, "decision"):
        d = {f"{r[0]}:{r[1]}": r[2] for r in c.execute("SELECT src, action, count(*) FROM decision GROUP BY 1,2")}
        g = {r[0]: r[1] for r in c.execute("SELECT type, count(*) FROM dup_group GROUP BY 1")}
        pend = c.execute("SELECT count(*) FROM dup_group WHERE type='lookalike' AND status='pending'").fetchone()[0]
        dec = f"""<div class="card"><h3>Duplicates</h3><table>
<tr><td>Exact copies (automatic)</td><td>{g.get('exact', 0):,} groups</td></tr>
<tr><td>Same pixels, different metadata (automatic)</td><td>{g.get('same_pixels', 0):,} groups</td></tr>
<tr><td>Live Photo motion already on the NAS (automatic)</td><td>{g.get('live_motion', 0):,}</td></tr>
<tr><td>Look-alikes waiting for you</td><td><a href="/review">{pend:,} groups</a></td></tr>
<tr><td>Takeout files to place / dropped as duplicates / waiting</td><td>{d.get('item:place', 0):,} / {d.get('item:drop', 0):,} / {d.get('item:review', 0):,}</td></tr>
<tr><td>NAS files to quarantine</td><td>{d.get('nas:quarantine', 0):,}</td></tr></table></div>"""
    t = "".join(f"<tr><td>{html.escape(a)}</td><td>{b}</td></tr>" for a, b in rows)
    return page("Takeout import", f'<div class="card"><h3>Stages</h3><table>{t}</table></div>{dec}'
                f'<p class="small">Updated {time.strftime("%Y-%m-%d %H:%M:%S")}</p>')


def _member_info(c, src: str, ref: int) -> dict:
    if src == "item":
        r = c.execute("""SELECT i.folder||'/'||i.fname AS name, i.size, e.path, p.w, p.h, m.local_dt FROM item i
                         JOIN extracted e ON e.item_id=i.id LEFT JOIN phash p ON p.src='item' AND p.ref=i.id
                         LEFT JOIN meta m ON m.item_id=i.id WHERE i.id=?""", (ref,)).fetchone()
        return {"name": r["name"], "origin": "Google Takeout", "size": r["size"], "w": r["w"], "h": r["h"],
                "date": r["local_dt"], "path": str(STAGING / r["path"])}
    r = c.execute("""SELECT n.path, n.size, p.w, p.h, pr.json FROM nasfile n LEFT JOIN phash p ON p.src='nas' AND p.ref=n.id
                     LEFT JOIN probe pr ON pr.src='nas' AND pr.ref=n.id WHERE n.id=?""", (ref,)).fetchone()
    j = json.loads(r["json"] or "{}")
    return {"name": r["path"].replace("/volume1/photo/", ""), "origin": "Already on the NAS", "size": r["size"],
            "w": r["w"], "h": r["h"], "date": j.get("EXIF:DateTimeOriginal") or j.get("QuickTime:CreateDate"),
            "path": r["path"]}


def _group_html(c, g, form: bool) -> str:
    ms = c.execute("SELECT src, ref, keeper, why FROM dup_member WHERE group_id=? ORDER BY keeper DESC", (g["id"],)).fetchall()
    cells = []
    for m in ms:
        info = _member_info(c, m["src"], m["ref"])
        k = f"{m['src']}:{m['ref']}"
        res = f"{info['w']}×{info['h']}" if info["w"] else "?"
        ctl = (f'<label><input type="checkbox" name="keep" value="{k}" {"checked" if m["keeper"] else ""}> keep</label>'
               if form else f'<span class="tag">{"kept" if m["keeper"] else "duplicate"}</span>')
        cells.append(f"""<div class="m {'keep' if m['keeper'] else ''}"><a href="/full/{k}" target="_blank">
<img loading="lazy" src="/thumb/{k}" alt=""></a><div class="small">{html.escape(info['name'])}</div>
<div class="small">{html.escape(info['origin'])} · {res} · {info['size'] / 1e6:.1f} MB · {html.escape(str(info['date'] or 'no date'))}</div>
{f'<div class="small">{html.escape(m["why"])}</div>' if m["why"] else ''}{ctl}</div>""")
    inner = f'<div class="grid">{"".join(cells)}</div>'
    if form:
        inner = f"""<form method="post" action="/decide"><input type="hidden" name="group" value="{g['id']}">{inner}
<p><button class="primary" name="op" value="keep_checked">Keep checked, set the rest aside</button>
<button name="op" value="all">Not duplicates – keep all</button></p></form>"""
    return f'<div class="card"><div class="small">Group {g["id"]} · {html.escape(g["type"])}</div>{inner}</div>'


def review(q: dict) -> bytes:
    c = db()
    if not _exists(c, "dup_group"):
        return page("Review", "<p>Duplicate search hasn't run yet.</p>")
    n = int(q.get("page", ["1"])[0])
    total = c.execute("SELECT count(*) FROM dup_group WHERE type='lookalike' AND status='pending'").fetchone()[0]
    gs = c.execute("SELECT * FROM dup_group WHERE type='lookalike' AND status='pending' ORDER BY id LIMIT ? OFFSET ?",
                   (PER_PAGE, (n - 1) * PER_PAGE)).fetchall()
    head = (f"<p>{total:,} look-alike groups wait for you. The suggested keeper is checked (resolution, then the NAS copy, "
            "then metadata, then format). Burst shots can look alike: uncheck nothing you want to keep, or press "
            "<b>Not duplicates</b>. Files set aside go to quarantine, nothing is deleted.</p>")
    if gs:
        head += f"""<form method="post" action="/decide"><input type="hidden" name="op" value="accept_page">
<input type="hidden" name="groups" value="{','.join(str(g['id']) for g in gs)}">
<button>Accept the suggestion for all {len(gs)} groups on this page</button></form>"""
    pager = f'<p class="pager">{"" if n <= 1 else f"<a href=?page={n - 1}>← previous</a>"}' \
            f'{"" if n * PER_PAGE >= total else f"<a href=?page={n + 1}>next →</a>"}</p>'
    return page("Review look-alikes", head + "".join(_group_html(c, g, True) for g in gs) + pager)


def auto(q: dict) -> bytes:
    c = db()
    if not _exists(c, "dup_group"):
        return page("Automatic duplicates", "<p>Duplicate search hasn't run yet.</p>")
    t = q.get("type", ["exact"])[0]
    n = int(q.get("page", ["1"])[0])
    gs = c.execute("SELECT * FROM dup_group WHERE type=? ORDER BY id LIMIT ? OFFSET ?", (t, PER_PAGE, (n - 1) * PER_PAGE)).fetchall()
    tabs = " ".join(f'<a href="/auto?type={x}">{x.replace("_", " ")}</a>' for x in ("exact", "same_pixels", "live_motion", "lookalike"))
    return page("Automatic duplicates", f"<p class='pager'>{tabs}</p>" + "".join(_group_html(c, g, False) for g in gs)
                + f'<p class="pager"><a href="/auto?type={t}&page={n + 1}">next →</a></p>')


def apply_choice(c, gid: int, keep: list[str]) -> None:
    ms = c.execute("SELECT src, ref FROM dup_member WHERE group_id=?", (gid,)).fetchall()
    key = c.execute("SELECT note FROM dup_group WHERE id=?", (gid,)).fetchone()[0]
    c.execute("BEGIN")
    c.execute("INSERT OR REPLACE INTO review_choice VALUES (?,?,?)", (key, json.dumps(keep), time.time()))
    c.execute("UPDATE dup_group SET status='decided' WHERE id=?", (gid,))
    for m in ms:
        k = f"{m['src']}:{m['ref']}"
        kept = k in keep
        c.execute("UPDATE dup_member SET keeper=? WHERE group_id=? AND src=? AND ref=?", (int(kept), gid, m["src"], m["ref"]))
        act = ("place" if m["src"] == "item" else "keep") if kept else ("drop" if m["src"] == "item" else "quarantine")
        c.execute("UPDATE decision SET action=? WHERE src=? AND ref=?", (act, m["src"], m["ref"]))
    c.execute("COMMIT")


def thumb(key: str) -> bytes | None:
    src, ref = key.split(":")
    THUMBS.mkdir(parents=True, exist_ok=True)
    out = THUMBS / f"{src}-{int(ref)}.jpg"
    if out.exists():
        return out.read_bytes()
    from PIL import Image, ImageOps
    import pillow_heif
    pillow_heif.register_heif_opener()
    info = _member_info(db(), src, int(ref))
    try:
        with Image.open(info["path"]) as im:
            if im.format == "JPEG":
                im.draft("RGB", (480, 480))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((480, 480))
            b = io.BytesIO()
            im.save(b, "JPEG", quality=80)
    except Exception:
        return None
    out.write_bytes(b.getvalue())
    return b.getvalue()


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):            # requests are not logged (paths contain file names)
        pass

    def _auth(self) -> bool:
        a = self.headers.get("Authorization", "")
        if a.startswith("Basic "):
            try:
                _, pw = base64.b64decode(a[6:]).decode().split(":", 1)
                if PASSWORD and hmac.compare_digest(pw, PASSWORD):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="takeout"')
        self.end_headers()
        return False

    def _send(self, body: bytes, ctype: str = "text/html; charset=utf-8", code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if ctype.startswith("text") else "max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._auth():
            return
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/":
                return self._send(progress())
            if u.path == "/review":
                return self._send(review(q))
            if u.path == "/auto":
                return self._send(auto(q))
            if u.path.startswith("/thumb/"):
                b = thumb(u.path[7:])
                return self._send(b, "image/jpeg") if b else self._send(b"", "text/plain", 404)
            if u.path.startswith("/full/"):
                src, ref = u.path[6:].split(":")
                p = _member_info(db(), src, int(ref))["path"]
                if p.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
                    return self._send(Path(p).read_bytes(), "image/jpeg")
                return self._send(thumb(u.path[6:]) or b"", "image/jpeg")
            self._send(b"not found", "text/plain", 404)
        except Exception as e:  # noqa: BLE001
            self._send(page("Error", f"<pre>{html.escape(repr(e))}</pre>"), code=500)

    def do_POST(self):
        if not self._auth():
            return
        n = int(self.headers.get("Content-Length", "0"))
        f = urllib.parse.parse_qs(self.rfile.read(n).decode())
        c = db()
        op = f.get("op", [""])[0]
        if op == "accept_page":
            for gid in f.get("groups", [""])[0].split(","):
                if gid:
                    keep = [f"{r[0]}:{r[1]}" for r in c.execute(
                        "SELECT src, ref FROM dup_member WHERE group_id=? AND keeper=1", (int(gid),))]
                    apply_choice(c, int(gid), keep)
        elif op in ("keep_checked", "all"):
            gid = int(f["group"][0])
            keep = f.get("keep", []) if op == "keep_checked" else [
                f"{r[0]}:{r[1]}" for r in c.execute("SELECT src, ref FROM dup_member WHERE group_id=?", (gid,))]
            if not keep:
                return self._send(page("Review", "<p>Keep at least one file, or press <b>Not duplicates</b>. "
                                       "<a href='/review'>Back</a></p>"), code=400)
            apply_choice(c, gid, keep)
        self.send_response(303)
        self.send_header("Location", self.headers.get("Referer") or "/review")
        self.end_headers()


def main() -> None:
    if not PASSWORD:
        raise SystemExit("DASHBOARD_PASSWORD is not set")
    srv = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("DASHBOARD_PORT", "8765"))), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(WORK / "secrets" / "dash-cert.pem", WORK / "secrets" / "dash-key.pem")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
