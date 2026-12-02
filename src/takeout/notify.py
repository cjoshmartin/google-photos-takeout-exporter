"""Notifications: ntfy push (self-hosted on the NAS).

DSM desktop notifications were dropped: on DSM 7.1 `synodsmnotify` only accepts built-in i18n
string keys, not free text (tested 2026-12-02)."""
from __future__ import annotations

import logging
import os
import urllib.request

log = logging.getLogger("notify")

NTFY_URL = os.environ.get("NTFY_URL", "")            # e.g. http://ntfy:80/<topic>
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "")
PRIORITY = {"low": "2", "default": "3", "high": "5"}


def notify(title: str, message: str, priority: str = "default", click: str | None = None) -> None:
    log.info("NOTIFY [%s] %s: %s", priority, title, message)
    if NTFY_URL:
        req = urllib.request.Request(NTFY_URL, data=message.encode(), method="POST")
        req.add_header("Title", title)
        req.add_header("Priority", PRIORITY.get(priority, "3"))
        if click:
            req.add_header("Click", click)
        if NTFY_TOKEN:
            req.add_header("Authorization", f"Bearer {NTFY_TOKEN}")
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:  # never let a notification failure stop the pipeline
            log.warning("ntfy failed: %s", e)
