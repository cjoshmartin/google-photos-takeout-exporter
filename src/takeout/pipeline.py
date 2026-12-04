"""Run the import stages in order, unattended. Every stage is resumable, so a restart just continues.

Stops before placement: copying into /volume1/photo waits for your explicit go-ahead
(`python -m takeout.place`, started after you've seen the results).
"""
from __future__ import annotations

import json
import logging
import os
import time
import traceback

from . import dedupe, extract, metadata, phash, plan, probe
from .inventory import connect
from .notify import notify

log = logging.getLogger("pipeline")
DASH = " | ".join(f"https://{h.strip()}:8765" for h in os.environ.get("NAS_HOSTS", "").split(",") if h.strip()) \
    or "the dashboard (port 8765)"
STAGES = [("plan", plan.build), ("extract", extract.extract_all), ("probe", probe.probe_all),
          ("phash", phash.phash_all), ("dedupe", dedupe.run), ("metadata", metadata.run)]


def main() -> None:
    c = connect()
    c.execute("CREATE TABLE IF NOT EXISTS stage (name TEXT PRIMARY KEY, result TEXT, t REAL)")
    results = {}
    for name, fn in STAGES:
        t0 = time.time()
        log.info("stage %s: starting", name)
        try:
            res = fn()
        except Exception:
            tb = traceback.format_exc()
            log.error("stage %s failed:\n%s", name, tb)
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
    while True:                     # idle (don't exit: Docker's restart policy would loop the container)
        time.sleep(3600)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    main()
