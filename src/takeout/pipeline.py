"""Run the import stages in order, unattended. Every stage is resumable, so a restart just continues.

Stops before placement: copying into /volume1/photo waits for your explicit go-ahead
(`python -m takeout.place`, started after you've seen the results).

For the dashboard it keeps `state/pipeline-status.json` up to date (current stage, a heartbeat every
30 s, when the work counters last moved, the last error) and logs to `state/pipeline.log`.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sqlite3
import threading
import time
import traceback

from . import dedupe, extract, fixext, metadata, phash, plan, probe
from .inventory import DB_PATH, WORK, connect
from .notify import notify

log = logging.getLogger("pipeline")
DASH = " | ".join(f"https://{h.strip()}:8765" for h in os.environ.get("NAS_HOSTS", "").split(",") if h.strip()) \
    or "the dashboard (port 8765)"
STAGES = [("plan", plan.build), ("extract", extract.extract_all), ("probe", probe.probe_all),
          ("fixext", fixext.run), ("phash", phash.phash_all), ("dedupe", dedupe.run), ("metadata", metadata.run)]
STATUS = WORK / "state" / "pipeline-status.json"
LOG_FILE = WORK / "state" / "pipeline.log"

_status: dict = {"pid": os.getpid(), "started": time.time(), "stage": None, "stage_started": None,
                 "state": "running", "error": None, "error_time": None, "progress": None,
                 "progress_changed": time.time(), "updated": time.time()}
_lock = threading.Lock()


def _write_status() -> None:
    with _lock:
        _status["updated"] = time.time()
        tmp = STATUS.with_suffix(".tmp")
        tmp.write_text(json.dumps(_status))
        os.replace(tmp, STATUS)


def set_status(**kw) -> None:
    with _lock:
        _status.update(kw)
    _write_status()


def _progress_counter() -> int:
    """Rows the stages write plus the log size: it changes whenever a stage makes progress or logs."""
    c = sqlite3.connect(str(DB_PATH), timeout=30)
    total = 0
    for t in ("extracted", "probe", "phash", "idh", "nashash", "decision", "meta"):
        try:
            total += c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        except sqlite3.Error:
            pass
    c.close()
    try:
        total += LOG_FILE.stat().st_size
    except OSError:
        pass
    return total


def _heartbeat() -> None:
    while True:
        try:
            n = _progress_counter()
            with _lock:
                if n != _status["progress"]:
                    _status["progress"], _status["progress_changed"] = n, time.time()
            _write_status()
        except Exception as e:  # noqa: BLE001  (the heartbeat must never kill the pipeline)
            log.warning("heartbeat: %s", e)
        time.sleep(30)


def main() -> None:
    try:                                          # remember why the previous run stopped, if it did
        prev = json.loads(STATUS.read_text())
        if prev.get("error"):
            _status["previous_error"], _status["previous_error_time"] = prev["error"], prev.get("error_time")
        elif prev.get("previous_error"):
            _status["previous_error"], _status["previous_error_time"] = prev["previous_error"], prev.get("previous_error_time")
    except (OSError, ValueError):
        pass
    c = connect()
    c.execute("CREATE TABLE IF NOT EXISTS stage (name TEXT PRIMARY KEY, result TEXT, t REAL)")
    threading.Thread(target=_heartbeat, daemon=True).start()
    results = {}
    for name, fn in STAGES:
        t0 = time.time()
        log.info("stage %s: starting", name)
        set_status(stage=name, stage_started=t0, state="running")
        try:
            res = fn()
        except Exception as e:
            tb = traceback.format_exc()
            log.error("stage %s failed:\n%s", name, tb)
            set_status(state="error", error=f"{name}: {type(e).__name__}: {str(e)[:300]}", error_time=time.time())
            notify(f"Import stopped at '{name}'", tb.strip().splitlines()[-1][:300] + " — the program retries on restart.",
                   "high")
            raise
        results[name] = res
        c.execute("INSERT OR REPLACE INTO stage VALUES (?,?,?)", (name, json.dumps(res), time.time()))
        log.info("stage %s: done in %.0f min: %s", name, (time.time() - t0) / 60, res)
    d = results.get("dedupe", {})
    summary = json.dumps(d, sort_keys=True)
    already = c.execute("SELECT result FROM stage WHERE name='_notified'").fetchone()
    if not already or already[0] != summary:     # restarts don't repeat the same message
        c.execute("INSERT OR REPLACE INTO stage VALUES ('_notified', ?, ?)", (summary, time.time()))
        notify("Ready for your review",
               f"Takeout files ready: {d.get('item:place', 0):,}. Duplicates of photos you already have: "
               f"{d.get('item:drop', 0):,}. NAS duplicates to quarantine: {d.get('nas:quarantine', 0):,}. "
               f"Look-alikes for you to check: {d.get('lookalike_pending', 0):,} groups. Nothing has been copied into "
               f"your photo folder yet. Dashboard: {DASH}")
    log.info("all stages done; waiting for the go-ahead to place files")
    set_status(stage="done", state="waiting_for_you")
    while True:                     # idle (don't exit: Docker's restart policy would loop the container)
        time.sleep(3600)


def setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(), logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2)):
        h.setFormatter(fmt)
        root.addHandler(h)


if __name__ == "__main__":
    setup_logging()
    main()
