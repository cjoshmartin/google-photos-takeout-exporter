"""Dashboard + review page. HTTPS (self-signed) + password, LAN/Tailscale only (port 8765).

Pages
  /            progress of every stage
  /review      look-alike groups (you decide; nothing moves until you do); ?show=decided to change one
  /auto        automatic duplicate groups (exact / same pixels / Live Photo motion), for inspection
  /thumb/...   small JPEG thumbnails, cached in takeout-work/thumbs
Sign-in: a login page sets a signed cookie (30 days, renewed while you use it); changing
DASHBOARD_PASSWORD signs every device out. Scripts may still send HTTP Basic auth.
Decisions are stored in `review_choice` (survives re-running dedupe) and applied to `decision` at once.
Forms name a group by its members (dup_group.note), not its number: numbers change when dedupe runs again,
so an old page can never apply a choice to a different group.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import io
import json
import os
import shutil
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
SESSION_DAYS = 30
COOKIE = "takeout_session"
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
.pager a{margin-right:10px;color:var(--accent)}.tag.live{border-color:var(--accent);color:var(--accent)}
.banner{border-radius:10px;padding:14px;margin:0 0 16px;border:1px solid var(--line);border-left:6px solid var(--muted)}
.banner b{display:block;font-size:16.5px;margin-bottom:2px}.banner.ok{border-left-color:var(--keep)}
.banner.warn{border-left-color:#d4a017}.banner.bad{border-left-color:var(--drop)}.banner.you{border-left-color:var(--accent)}
.stage{margin:0 0 14px}.stage .row{display:flex;justify-content:space-between;font-weight:600}
.stage.todo{opacity:.55}.stage.done .pct{color:var(--keep)}
.bar{height:10px;border-radius:6px;background:var(--line);overflow:hidden;margin:5px 0 3px}
.bar div{height:100%;background:var(--accent);border-radius:6px;transition:width .3s}.stage.done .bar div{background:var(--keep)}
.stage.active .bar div{background:linear-gradient(90deg,var(--accent),#7aa6ff,var(--accent));background-size:200% 100%;animation:mv 2s linear infinite}
@keyframes mv{to{background-position:-200% 0}}@media (prefers-reduced-motion:reduce){.stage.active .bar div{animation:none}}
.tag.hot{border-color:var(--drop);color:var(--drop)}
pre.log{font-size:12px;white-space:pre-wrap;word-break:break-all;margin:0;max-height:260px;overflow:auto}
h3{margin:0 0 10px;font-size:15px}
header a{padding:4px 2px;border-bottom:2px solid transparent}header a.active{color:var(--fg);font-weight:650;border-bottom-color:var(--accent)}
header form{margin:0 0 0 auto}header button.link{border:0;background:none;color:var(--muted);padding:4px 2px}
.pager a.active{color:var(--fg);font-weight:650;text-decoration:underline;text-underline-offset:4px}
.notice{border-radius:8px;padding:10px 12px;margin:0 0 14px;border:1px solid var(--line);border-left:5px solid var(--keep)}
.notice.err{border-left-color:var(--drop)}
.login{max-width:360px;margin:12vh auto 0}.login input[type=password]{width:100%;font:inherit;padding:9px 10px;margin:6px 0 12px;
border:1px solid var(--line);border-radius:7px;background:var(--card);color:var(--fg)}.login button{width:100%;padding:9px}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
"""


def db() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB), timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


NAV = [("/", "Progress"), ("/review", "Review look-alikes"), ("/auto", "Automatic duplicates")]


def _link(href: str, label: str, active: bool) -> str:
    return (f'<a href="{href}" class="active" aria-current="page">{label}</a>' if active
            else f'<a href="{href}">{label}</a>')


def page(title: str, body: str, refresh: int | None = None, active: str | None = None, nav: bool = True) -> bytes:
    """active: the header link of the page being shown ('/', '/review', '/auto')."""
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    links = "".join(_link(h, label, h == active) for h, label in NAV)
    header = (f'<header><b>Takeout import</b>{links}<form method="post" action="/logout">'
              f'<button class="link">Sign out</button></form></header>' if nav else "")
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{meta}<title>{html.escape(title)}</title><style>{CSS}</style></head><body>{header}
<main>{body}</main></body></html>""".encode()


def _notice(q: dict) -> str:
    """A message carried in the URL after a redirect (?notice=...&level=ok|err)."""
    msg = q.get("notice", [""])[0][:600]
    if not msg:
        return ""
    lvl = "err" if q.get("level", [""])[0] == "err" else ""
    return f'<div class="notice {lvl}" role="status">{html.escape(msg)}</div>'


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


def login_page(next_: str, error: str = "") -> bytes:
    err = f'<div class="notice err" role="alert">{html.escape(error)}</div>' if error else ""
    return page("Sign in", f"""<div class="login card"><h3>Takeout import</h3>{err}
<form method="post" action="/login"><input type="hidden" name="next" value="{html.escape(next_)}">
<input class="vh" type="text" name="username" value="takeout" autocomplete="username" tabindex="-1" aria-hidden="true">
<label for="pw">Dashboard password</label><input id="pw" type="password" name="password" autocomplete="current-password"
autofocus required><button class="primary">Sign in</button></form>
<p class="small">You stay signed in on this device for {SESSION_DAYS} days.</p></div>""", nav=False)


def _exists(c, name: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


STALL_MIN = 15          # no progress for this long while running -> amber
DEAD_SEC = 180          # no heartbeat for this long -> the pipeline isn't running


def _ago(t: float | None) -> str:
    if not t:
        return "never"
    s = int(time.time() - t)
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{s // 60} min ago"
    return f"{s / 3600:.1f} h ago"


def _dur(sec: float | None) -> str:
    if sec is None or sec < 0:
        return "–"
    m = int(sec // 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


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


def _bar(label: str, done: float, total: float, detail: str, state: str) -> str:
    pct = 0 if not total else max(0, min(100, done * 100 / total))
    return f"""<div class="stage {state}"><div class="row"><span>{html.escape(label)}</span>
<span class="pct">{'✓' if state == 'done' else f'{pct:.0f}%' if state == 'active' else ''}</span></div>
<div class="bar"><div style="width:{100 if state == 'done' else pct:.1f}%"></div></div>
<div class="small">{detail}</div></div>"""


def progress() -> bytes:
    c = db()
    st = {}
    try:
        st = json.loads((WORK / "state" / "pipeline-status.json").read_text())
    except (OSError, ValueError):
        pass
    done_stages = {r[0] for r in c.execute("SELECT name FROM stage")} if _exists(c, "stage") else set()
    order = ["plan", "extract", "probe", "fixext", "phash", "dedupe", "metadata"]
    if st.get("stage") in order:                 # after a restart, later stages run again: not done yet
        done_stages = set(order[:order.index(st["stage"])])
    now = time.time()

    # ----- overall health -------------------------------------------------------------------
    alive = st and now - st.get("updated", 0) < DEAD_SEC
    stalled_for = now - st.get("progress_changed", now) if st else 0
    placed = _q(c, "SELECT count(*) FROM placed") if _exists(c, "placed") else 0
    pending = _q(c, "SELECT count(*) FROM dup_group WHERE type='lookalike' AND status='pending'") if _exists(c, "dup_group") else 0
    if st.get("state") == "error" or (not alive and st.get("error")):
        level, head = "bad", f"Stopped with an error ({_ago(st.get('error_time'))}). It retries automatically up to 5 times."
        sub = html.escape(st.get("error") or "")
    elif st and not alive:
        level, head = "bad", f"The import isn't running (last sign of life {_ago(st.get('updated'))})."
        sub = "If this lasts, the container stopped; it has to be started again."
    elif st.get("state") == "waiting_for_you":
        level = "you"
        head = "Waiting for you: review the duplicates, then approve copying into Synology Photos."
        sub = f"{pending:,} look-alike groups to check." if pending else "No look-alikes need checking."
    elif stalled_for > STALL_MIN * 60:
        level, head = "warn", f"Running, but no progress for {int(stalled_for // 60)} min."
        sub = "Large files or a busy disk can do this briefly; if it keeps growing something is stuck."
    else:
        names = {"plan": "planning", "extract": "unzipping", "probe": "reading metadata",
                 "fixext": "fixing file extensions", "phash": "fingerprinting images",
                 "dedupe": "finding duplicates", "metadata": "writing metadata"}
        level = "ok"
        head = f"Working: {names.get(st.get('stage'), st.get('stage') or 'starting')}"
        sub = f"Last progress {_ago(st.get('progress_changed'))} · heartbeat {_ago(st.get('updated'))}"
    prev = ""
    if st.get("previous_error") and level == "ok":
        prev = f'<div class="small">Recovered from an error {_ago(st.get("previous_error_time"))}: {html.escape(st["previous_error"])}</div>'
    banner = f'<div class="banner {level}"><b>{head}</b><div>{sub}</div>{prev}</div>'

    # ----- stage bars -------------------------------------------------------------------------
    cur = st.get("stage")

    def state_of(name):
        return "done" if name in done_stages else "active" if name == cur else "todo"

    bars = []
    tot_b = _q(c, "SELECT sum(size) FROM item WHERE skip IS NULL")
    n_items = _q(c, "SELECT count(*) FROM item WHERE skip IS NULL")
    if _exists(c, "extracted"):
        done_b = _q(c, "SELECT sum(i.size) FROM extracted e JOIN item i ON i.id=e.item_id")
        n_ex = _q(c, "SELECT count(*) FROM extracted")
        recent = _q(c, f"SELECT sum(i.size) FROM extracted e JOIN item i ON i.id=e.item_id WHERE e.t > {now - 900}")
        rate = recent / 900 if recent else 0
        eta = (tot_b - done_b) / rate if rate else None
        det = f"{done_b / 1e9:,.0f} of {tot_b / 1e9:,.0f} GB · {n_ex:,} of {n_items:,} files"
        if state_of("extract") == "active":
            det += f" · {rate / 1e6:.0f} MB/s · about {_dur(eta)} left"
        bars.append(_bar("1. Unzip", done_b, tot_b, det, state_of("extract")))
    else:
        bars.append(_bar("1. Unzip", 0, 1, "not started", "todo"))
    n_ex = _q(c, "SELECT count(*) FROM extracted") if _exists(c, "extracted") else 0
    n_nas = _q(c, "SELECT count(*) FROM nasfile") if _exists(c, "nasfile") else 0
    n_pr = _q(c, "SELECT count(*) FROM probe") if _exists(c, "probe") else 0
    bars.append(_bar("2. Read metadata", n_pr, n_ex + n_nas,
                     f"{n_pr:,} of {n_ex + n_nas:,} files (Takeout + your library)" if n_nas else "after unzipping",
                     state_of("probe")))
    n_img = _q(c, "SELECT count(*) FROM extracted e JOIN item i ON i.id=e.item_id WHERE i.kind IN ('image','other') "
                  "AND e.ext NOT IN ('mp4','mov')") if _exists(c, "extracted") else 0
    n_nimg = _q(c, "SELECT count(*) FROM nasfile WHERE kind='image'") if _exists(c, "nasfile") else 0
    n_ph = _q(c, "SELECT count(*) FROM phash") if _exists(c, "phash") else 0
    bars.append(_bar("3. Fingerprint images", n_ph, n_img + n_nimg,
                     f"{n_ph:,} of {n_img + n_nimg:,} images" if n_ph or state_of("phash") != "todo" else "after reading metadata",
                     state_of("phash")))
    bars.append(_bar("4. Find duplicates", 1 if "dedupe" in done_stages else 0, 1,
                     "done" if "dedupe" in done_stages else "running" if cur == "dedupe" else "after fingerprinting",
                     state_of("dedupe")))
    n_meta_t = _q(c, "SELECT count(*) FROM decision WHERE src='item' AND action IN ('place','review')") if _exists(c, "decision") else 0
    n_meta = _q(c, "SELECT count(*) FROM meta") if _exists(c, "meta") else 0
    bars.append(_bar("5. Write metadata", n_meta, n_meta_t,
                     f"{n_meta:,} of {n_meta_t:,} files" if n_meta_t else "after finding duplicates", state_of("metadata")))
    n_place_t = _q(c, "SELECT count(*) FROM decision WHERE src='item' AND action='place'") if _exists(c, "decision") else 0
    bars.append(_bar("6. Copy into Synology Photos", placed, n_place_t or 1,
                     f"{placed:,} of {n_place_t:,} files" if placed else "waits for your OK",
                     "done" if n_place_t and placed >= n_place_t else "active" if placed else "todo"))

    # ----- duplicates summary -----------------------------------------------------------------
    dec = ""
    if _exists(c, "decision") and "dedupe" in done_stages:
        d = {f"{r[0]}:{r[1]}": r[2] for r in c.execute("SELECT src, action, count(*) FROM decision GROUP BY 1,2")}
        g = {r[0]: r[1] for r in c.execute("SELECT type, count(*) FROM dup_group GROUP BY 1")}
        dec = f"""<div class="card"><h3>Duplicates</h3><table>
<tr><td>New from Google</td><td>{d.get('item:place', 0):,}</td></tr>
<tr><td>Already on your NAS (skipped)</td><td>{d.get('item:drop', 0):,}</td></tr>
<tr><td>Your NAS files to quarantine</td><td>{d.get('nas:quarantine', 0):,}</td></tr>
<tr><td>Look-alikes waiting for you</td><td><a href="/review">{pending:,} groups</a></td></tr>
<tr><td>Groups: exact / same pixels / Live motion</td><td>{g.get('exact', 0):,} / {g.get('same_pixels', 0):,} / {g.get('live_motion', 0):,}</td></tr>
</table></div>"""

    # ----- machine ----------------------------------------------------------------------------
    busy = _disk_busy()
    du = shutil.disk_usage(str(WORK))
    disks = " ".join(f'<span class="tag {"hot" if v >= 90 else ""}">{k} {v}%</span>' for k, v in busy.items())
    machine = (f'<div class="card"><h3>NAS</h3><div>Disks busy: {disks}</div>'
               f'<div class="small">A disk at 90–100% is the bottleneck (on this NAS usually the SMR drive). '
               f'Free space: {du.free / 1e12:.2f} TB</div></div>')

    # ----- log --------------------------------------------------------------------------------
    lines = []
    try:
        with open(WORK / "state" / "pipeline.log", "rb") as f:
            f.seek(max(0, os.path.getsize(f.name) - 8000))
            lines = f.read().decode("utf-8", "replace").splitlines()[-12:]
    except OSError:
        pass
    logbox = ('<div class="card"><h3>Recent activity</h3><pre class="log">' +
              html.escape("\n".join(l[11:] if len(l) > 11 else l for l in lines) or "no log yet") + "</pre></div>")

    body = (banner + f'<div class="card">{"".join(bars)}</div>' + dec + machine + logbox +
            f'<p class="small">Updated {time.strftime("%H:%M:%S")} · refreshes every 30 s · '
            f'started {_ago(st.get("started"))}</p>')
    return page("Takeout import", body, refresh=30, active="/")


def _member_info(c, src: str, ref: int) -> dict:
    if src == "item":
        r = c.execute("""SELECT i.folder||'/'||i.fname AS name, i.size, e.path, p.w, p.h, m.local_dt FROM item i
                         JOIN extracted e ON e.item_id=i.id LEFT JOIN phash p ON p.src='item' AND p.ref=i.id
                         LEFT JOIN meta m ON m.item_id=i.id WHERE i.id=?""", (ref,)).fetchone()
        live = c.execute("""SELECT 1 FROM item v JOIN item s ON s.pair_key=v.pair_key WHERE s.id=? AND v.kind='video'
                             LIMIT 1""", (ref,)).fetchone()
        return {"name": r["name"], "origin": "Google Takeout", "size": r["size"], "w": r["w"], "h": r["h"],
                "date": r["local_dt"], "path": str(STAGING / r["path"]), "live": bool(live)}
    r = c.execute("""SELECT n.path, n.size, p.w, p.h, pr.json FROM nasfile n LEFT JOIN phash p ON p.src='nas' AND p.ref=n.id
                     LEFT JOIN probe pr ON pr.src='nas' AND pr.ref=n.id WHERE n.id=?""", (ref,)).fetchone()
    j = json.loads(r["json"] or "{}")
    stem = r["path"].rsplit(".", 1)[0]
    pat = stem.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
    live = c.execute("SELECT 1 FROM nasfile WHERE kind='video' AND path LIKE ? ESCAPE '\\' LIMIT 1", (pat,)).fetchone()
    return {"name": r["path"].replace("/volume1/photo/", ""), "origin": "Already on the NAS", "size": r["size"],
            "w": r["w"], "h": r["h"], "date": j.get("EXIF:DateTimeOriginal") or j.get("QuickTime:CreateDate"),
            "path": r["path"], "live": bool(live)}


def _group_html(c, g, mode) -> str:
    """mode: True / 'form' = choose; 'decided' = show the choice with an undo button; False = read-only."""
    mode = "form" if mode is True else mode
    ms = c.execute("SELECT src, ref, keeper, why FROM dup_member WHERE group_id=? ORDER BY keeper DESC", (g["id"],)).fetchall()
    cells = []
    for m in ms:
        info = _member_info(c, m["src"], m["ref"])
        k = f"{m['src']}:{m['ref']}"
        res = f"{info['w']}×{info['h']}" if info["w"] else "?"
        if mode == "form":
            ctl = f'<label><input type="checkbox" name="keep" value="{k}" {"checked" if m["keeper"] else ""}> keep</label>'
        else:
            ctl = f'<span class="tag">{"kept" if m["keeper"] else "set aside"}</span>'
        live = ('<span class="tag live" title="The Live Photo video goes with this photo">+ Live Photo video</span> '
                if info.get("live") else "")
        cells.append(f"""<div class="m {'keep' if m['keeper'] else ''}"><a href="/full/{k}" target="_blank">
<img loading="lazy" src="/thumb/{k}" alt=""></a><div class="small">{html.escape(info['name'])}</div>
<div class="small">{html.escape(info['origin'])} · {res} · {info['size'] / 1e6:.1f} MB · {html.escape(str(info['date'] or 'no date'))}</div>
{f'<div class="small">{html.escape(m["why"])}</div>' if m["why"] else ''}{live}{ctl}</div>""")
    inner = f'<div class="grid">{"".join(cells)}</div>'
    key = f'<input type="hidden" name="key" value="{html.escape(g["note"] or "")}">'
    if mode == "form":
        inner = f"""<form method="post" action="/decide">{key}{inner}
<p><button class="primary" name="op" value="keep_checked">Keep checked, set the rest aside</button>
<button name="op" value="all">Not duplicates – keep all</button></p></form>"""
    elif mode == "decided":
        inner = f"""<form method="post" action="/decide">{key}{inner}
<p><button name="op" value="undo">Undo – back to waiting for review</button></p></form>"""
    return f'<div class="card"><div class="small">Group {g["id"]} · {html.escape(g["type"])}</div>{inner}</div>'


def review(q: dict) -> bytes:
    c = db()
    if not _exists(c, "dup_group"):
        return page("Review", "<p>Duplicate search hasn't run yet.</p>", active="/review")
    n = int(q.get("page", ["1"])[0])
    show = "decided" if q.get("show", [""])[0] == "decided" else "pending"
    total = c.execute("SELECT count(*) FROM dup_group WHERE type='lookalike' AND status='pending'").fetchone()[0]
    n_dec = c.execute("SELECT count(*) FROM dup_group WHERE type='lookalike' AND status='decided'").fetchone()[0]
    gs = c.execute("SELECT * FROM dup_group WHERE type='lookalike' AND status=? ORDER BY id LIMIT ? OFFSET ?",
                   (show, PER_PAGE, (n - 1) * PER_PAGE)).fetchall()
    tabs = (f'<p class="pager">{_link("/review", f"Waiting: {total:,}", show == "pending")}'
            f'{_link("/review?show=decided", f"Decided: {n_dec:,} (change)", show == "decided")}</p>') + _notice(q)
    if show == "decided":
        head = tabs + ("<p>Groups you've decided. <b>Undo</b> puts a group back on the waiting list; that works until "
                       "its files have been copied into Synology Photos.</p>")
        body = "".join(_group_html(c, g, "decided") for g in gs)
        count = n_dec
    else:
        head = tabs + (f"<p>{total:,} look-alike groups wait for you. The suggested keeper is checked (resolution, then "
                       "the NAS copy, then metadata, then format). Burst shots can look alike: uncheck nothing you want "
                       "to keep, or press <b>Not duplicates</b>. Files set aside go to quarantine, nothing is deleted. "
                       "A Live Photo's video always goes with its photo.</p>")
        if gs:
            keys = "".join(f'<input type="hidden" name="key" value="{html.escape(g["note"] or "")}">' for g in gs)
            head += f"""<form method="post" action="/decide"><input type="hidden" name="op" value="accept_page">{keys}
<button>Accept the suggestion for all {len(gs)} groups on this page</button></form>"""
        body = "".join(_group_html(c, g, "form") for g in gs)
        count = total
    base = "/review?show=decided&" if show == "decided" else "/review?"
    pager = f'<p class="pager">{"" if n <= 1 else f"<a href={base}page={n - 1}>← previous</a>"}' \
            f'{"" if n * PER_PAGE >= count else f"<a href={base}page={n + 1}>next →</a>"}</p>'
    return page("Review look-alikes", head + body + pager, active="/review")


def auto(q: dict) -> bytes:
    c = db()
    if not _exists(c, "dup_group"):
        return page("Automatic duplicates", "<p>Duplicate search hasn't run yet.</p>", active="/auto")
    t = q.get("type", ["exact"])[0]
    n = int(q.get("page", ["1"])[0])
    gs = c.execute("SELECT * FROM dup_group WHERE type=? ORDER BY id LIMIT ? OFFSET ?", (t, PER_PAGE, (n - 1) * PER_PAGE)).fetchall()
    tabs = " ".join(_link(f"/auto?type={x}", x.replace("_", " "), x == t) for x in ("exact", "same_pixels", "live_motion", "lookalike"))
    return page("Automatic duplicates", f"<p class='pager'>{tabs}</p>" + "".join(_group_html(c, g, False) for g in gs)
                + f'<p class="pager"><a href="/auto?type={t}&page={n + 1}">next →</a></p>', active="/auto")


class Refused(Exception):
    """A choice that can't be applied; the message is shown to you and nothing is changed."""


def apply_choices(c, choices: list[tuple[str, list[str] | None]], undo: bool = False) -> list[str]:
    """Record your choice for each look-alike group, named by its exact members (key), or undo it.
    One write transaction (lock taken first, so the checks and the changes see the same tables); a group
    that can't take the choice is skipped and its reason returned. keep=None means 'the suggested keepers'."""
    from .dedupe import follow_live_pairs
    errors, done = [], set()
    c.execute("BEGIN IMMEDIATE")
    try:
        for key, keep in choices:
            try:
                done.add(_apply_one(c, key, keep, undo))
            except Refused as e:
                errors.append(str(e))
        if done:
            follow_live_pairs(c, done)
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    return errors


def _apply_one(c, key: str, keep: list[str] | None, undo: bool) -> int:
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
        if not keep:
            raise Refused("Keep at least one file, or press <b>Not duplicates</b>.")
        if not set(keep) <= members:
            raise Refused("The files on that page don't belong to this group any more. Reload the page; nothing "
                          "was changed.")
        c.execute("INSERT OR REPLACE INTO review_choice VALUES (?,?,?)", (key, json.dumps(sorted(keep)), time.time()))
        c.execute("UPDATE dup_group SET status='decided' WHERE id=?", (gid,))
        for m in ms:
            k = f"{m['src']}:{m['ref']}"
            kept = k in keep
            c.execute("UPDATE dup_member SET keeper=? WHERE group_id=? AND src=? AND ref=?", (int(kept), gid, m["src"], m["ref"]))
            act = ("place" if m["src"] == "item" else "keep") if kept else ("drop" if m["src"] == "item" else "quarantine")
            c.execute("UPDATE decision SET action=?, group_id=? WHERE src=? AND ref=?", (act, gid, m["src"], m["ref"]))
    return gid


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
        """POSTs must come from this dashboard's own pages (with SameSite=Lax this blocks cross-site forms)."""
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return origin is None
        return urllib.parse.urlparse(origin).netloc == self.headers.get("Host", "")

    def _ip(self) -> str:
        return self.client_address[0]

    # --- responses ----------------------------------------------------------------------------------
    def _send(self, body: bytes, ctype: str = "text/html; charset=utf-8", code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if ctype.startswith("text") else "private, max-age=86400")
        if getattr(self, "_set_cookie", None):
            self.send_header("Set-Cookie", self._set_cookie)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, cookie: str | None = None):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if cookie or getattr(self, "_set_cookie", None):
            self.send_header("Set-Cookie", cookie or self._set_cookie)
        self.end_headers()

    def _back(self, **params) -> str:
        """The page the form was on (same host only), without an old notice, plus params."""
        ref = urllib.parse.urlparse(self.headers.get("Referer") or "")
        path = ref.path if ref.netloc in ("", self.headers.get("Host", "")) and ref.path.startswith("/") else "/review"
        if path in ("/decide", "/login", "/logout"):
            path = "/review"
        q = [(k, v) for k, v in urllib.parse.parse_qsl(ref.query) if k not in ("notice", "level")]
        q += [(k, v) for k, v in params.items() if v]
        return path + ("?" + urllib.parse.urlencode(q) if q else "")

    # --- routes -------------------------------------------------------------------------------------
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/login":
            nxt = _safe_next(q.get("next", ["/"])[0])
            return self._redirect(nxt) if self._authed() else self._send(login_page(nxt))
        if not self._authed():
            if u.path.startswith(("/thumb/", "/full/")):
                return self._send(b"sign in first", "text/plain", 401)
            return self._redirect("/login?" + urllib.parse.urlencode({"next": self.path}))
        try:
            if u.path == "/":
                return self._send(progress())
            if u.path == "/review":
                return self._send(review(q))
            if u.path == "/auto":
                return self._send(auto(q))
            if u.path in ("/decide", "/logout"):           # form targets: a reload or reopened tab lands here
                return self._redirect("/review" if u.path == "/decide" else "/")
            if u.path.startswith("/thumb/"):
                b = thumb(u.path[7:])
                return self._send(b, "image/jpeg") if b else self._send(b"", "text/plain", 404)
            if u.path.startswith("/full/"):
                src, ref = u.path[6:].split(":")
                p = _member_info(db(), src, int(ref))["path"]
                if p.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
                    return self._send(Path(p).read_bytes(), "image/jpeg")
                return self._send(thumb(u.path[6:]) or b"", "image/jpeg")
            self._send(page("Not found", '<p>There\'s no page here. <a href="/">Go to Progress</a></p>'), code=404)
        except Exception as e:  # noqa: BLE001
            self._send(page("Error", f"<pre>{html.escape(repr(e))}</pre>"), code=500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length", "0") or 0)
        f = urllib.parse.parse_qs(self.rfile.read(min(n, 1_000_000)).decode(errors="replace"))
        if not self._same_origin():
            return self._send(b"cross-site request refused", "text/plain", 403)
        if u.path == "/login":
            return self._login(f)
        if u.path == "/logout":
            return self._redirect("/login", cookie=self._cookie_header("", 0))
        if not self._authed():
            return self._redirect("/login?" + urllib.parse.urlencode({"next": self._back()}))
        if u.path != "/decide":
            return self._redirect("/")
        c = db()
        op = f.get("op", [""])[0]
        keys = f.get("key", [])
        errors: list[str] = []
        try:
            if not keys:
                errors.append("Nothing was sent. Reload the page.")
            elif op == "accept_page":
                errors = apply_choices(c, [(k, None) for k in keys])
            elif op == "keep_checked":
                errors = apply_choices(c, [(keys[0], f.get("keep", []))])
            elif op == "all":
                errors = apply_choices(c, [(keys[0], [k for k in keys[0].split(",") if k])])
            elif op == "undo":
                errors = apply_choices(c, [(keys[0], None)], undo=True)
        except sqlite3.Error as e:
            errors.append(f"The database is busy (the duplicate search may be running): {e}. "
                          "Try again in a few minutes; nothing was changed.")
        if errors:
            uniq = list(dict.fromkeys(e.replace("<b>", "").replace("</b>", "") for e in errors))
            more = f" ({len(errors)} groups)" if len(errors) > 1 else ""
            return self._redirect(self._back(notice=" ".join(uniq) + more, level="err"))
        done = len(keys) if op == "accept_page" else 1
        msg = ("Put back on the waiting list." if op == "undo"
               else f"Saved {done} group{'s' if done != 1 else ''}.")
        self._redirect(self._back(notice=msg, level="ok"))

    def _login(self, f: dict):
        nxt = _safe_next(f.get("next", ["/"])[0])
        ip, now = self._ip(), time.time()
        recent = [t for t in _FAILS.get(ip, []) if now - t < 900]
        if len(recent) >= 10:
            return self._send(login_page(nxt, "Too many wrong passwords. Try again in 15 minutes."), code=429)
        pw = f.get("password", [""])[0]
        if PASSWORD and hmac.compare_digest(pw.encode(), PASSWORD.encode()):
            _FAILS.pop(ip, None)
            return self._redirect(nxt, cookie=self._cookie_header(_token(int(now) + SESSION_DAYS * 86400),
                                                                  SESSION_DAYS * 86400))
        _FAILS[ip] = recent + [now]
        time.sleep(1)                                         # slows guessing
        return self._send(login_page(nxt, "That password isn't right."), code=401)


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
