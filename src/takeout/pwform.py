"""One-time form for saving the Google password into secrets/google-password (root-only, mode 600).

Run as a temporary container (see tools/pwform.sh). It serves HTTPS with the noVNC page's certificate,
answers only on a random one-time path that is sent to your phone via ntfy, saves the password, and
exits. It also exits after 30 minutes if unused. The password is never logged.
"""
from __future__ import annotations

import html
import http.server
import os
import secrets
import ssl
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from .notify import notify
from .signin import PW_FILE

PORT = int(os.environ.get("PWFORM_PORT", "8766"))
CERT_DIR = Path(os.environ.get("WORK", "/work")) / "browser-profile" / "certs"
# Addresses at which your phone can reach the NAS (e.g. its Tailscale and LAN IPs), comma-separated.
HOSTS = [h.strip() for h in os.environ.get("NAS_HOSTS", "").split(",") if h.strip()]
TOKEN = secrets.token_urlsafe(24)
PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Save Google password</title><style>body{{font:17px -apple-system,system-ui,sans-serif;margin:24px;max-width:28em}}
input,button{{font:inherit;width:100%;box-sizing:border-box;padding:12px;margin:8px 0}}button{{background:#1a73e8;color:#fff;border:0;border-radius:8px}}</style></head>
<body>{body}</body></html>"""
FORM = """<h2>Takeout auto sign-in</h2><p>Paste or type your Google password. It is saved to a root-only file on the NAS
and used only to sign the NAS browser back in to Google. This page works once.</p>
<form method="post" autocomplete="off"><input type="password" name="pw" autocomplete="current-password" required autofocus>
<button type="submit">Save password</button></form>"""

done = threading.Event()


def save(pw: str) -> None:
    PW_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = PW_FILE.with_name(".google-password.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(pw)
    os.replace(tmp, PW_FILE)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):                 # log method + status only, never bodies
        sys.stderr.write(f"pwform {self.command} {'ok-path' if self.path == '/' + TOKEN else 'other'} {args[1] if len(args) > 1 else ''}\n")

    def _reply(self, code: int, body: str) -> None:
        data = PAGE.format(body=body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/" + TOKEN or done.is_set():
            return self._reply(404, "<p>Not found.</p>")
        self._reply(200, FORM)

    def do_POST(self):
        if self.path != "/" + TOKEN or done.is_set():
            return self._reply(404, "<p>Not found.</p>")
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        pw = urllib.parse.parse_qs(self.rfile.read(n).decode(), keep_blank_values=True).get("pw", [""])[0]
        if not pw.strip():
            return self._reply(400, FORM.replace("<form", "<p><b>Empty password, try again.</b></p><form"))
        save(pw)
        self._reply(200, "<h2>Saved</h2><p>The NAS will now sign in to Google by itself. You can close this page.</p>")
        self.wfile.flush()
        done.set()


def main() -> None:
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT_DIR / "web-fullchain.pem", CERT_DIR / "web-privkey.pem")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    urls = [f"https://{h}:{PORT}/{TOKEN}" for h in HOSTS]
    notify("Save your Google password for auto sign-in",
           "Open this one-time page (expires in 30 min) and paste your password. "
           f"Away from home: {urls[0]}" + (f" | At home: {urls[1]}" if len(urls) > 1 else ""),
           priority="high", click=urls[0])
    print("pwform: link sent", flush=True)
    ok = done.wait(timeout=30 * 60)
    time.sleep(1)                                      # let the "Saved" page finish sending
    print("pwform: saved" if ok else "pwform: expired unused", flush=True)
    srv.shutdown()


if __name__ == "__main__":
    main()
