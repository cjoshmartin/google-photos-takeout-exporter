"""Ask the host agent (root, DSM Task Scheduler) to run one allow-listed action; wait for its answer."""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

AGENT = Path(os.environ.get("WORK", "/work")) / "agent"


def request(action: str, timeout: float = 600, **params: str) -> str:
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.json"
    tmp = AGENT / "queue" / f".{name}"
    tmp.write_text(json.dumps({"action": action, **params}))
    tmp.rename(AGENT / "queue" / name)                 # the agent only picks up *.json, never a half-written file
    res = AGENT / "done" / f"{name}.result"
    t0 = time.time()
    while time.time() - t0 < timeout:
        if res.exists():
            return res.read_text().strip()
        time.sleep(2)
    return "error: agent did not answer"
