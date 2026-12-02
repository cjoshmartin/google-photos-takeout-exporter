"""Notifications: ntfy push (self-hosted on the NAS) + DSM desktop notification via the host agent queue."""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
import uuid
from pathlib import Path

log = logging.getLogger("notify")

NTFY_URL = os.environ.get("NTFY_URL", "")            # e.g. http://ntfy:80/<topic>
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "")
AGENT_QUEUE = Path(os.environ.get("AGENT_QUEUE", "/work/agent/queue"))
PRIORITY = {"low": "2", "default": "3", "high": "5"}


def notify(title: str, message: str, priority: str = "default", click: str | None = None,
           dsm: bool = True) -> None:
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
    if dsm and AGENT_QUEUE.is_dir():
        req_file = AGENT_QUEUE / f"{time.time():.0f}-{uuid.uuid4().hex[:8]}.json"
        tmp = req_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"action": "notify.dsm", "title": title, "message": message[:200]}))
        tmp.rename(req_file)
