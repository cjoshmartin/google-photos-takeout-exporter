"""Phase 0.1 spike: download ONE Takeout part through the signed-in NAS browser via CDP.

Uses one of the part's 5 Google download attempts. Logs JSON lines to the state dir.
Usage: python -I spike_download_part.py ARCHIVE_URL PART_INDEX(0-based) LOGFILE
Download lands in /storage/zips/.incoming inside the browser container
(= /volume1/takeout-work/zips/.incoming on the NAS).
"""
import asyncio
import json
import re
import sys
import time

sys.path.insert(0, "/app/src")
from takeout.cdp import CDP  # noqa: E402

AUTH_RE = re.compile(r"accounts\.google\.com|/signin/|/challenge/|ServiceLogin")
STALL_SECS = 600


def log(fh, **kw):
    kw["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    fh.write(json.dumps(kw) + "\n")
    fh.flush()
    print(json.dumps(kw), flush=True)


async def main(archive_url: str, idx: int, logfile: str) -> int:
    fh = open(logfile, "a")
    cdp = CDP()
    await cdp.connect()
    state = {"guid": None, "last_progress": time.time(), "done": None, "received": 0, "total": 0}

    def on_event(method, params, _session):
        if method == "Browser.downloadWillBegin":
            state["guid"] = params["guid"]
            log(fh, ev="begin", file=params.get("suggestedFilename"),
                host=re.sub(r"^https?://([^/]+).*", r"\1", params.get("url", "")))
        elif method == "Browser.downloadProgress" and params.get("guid") == state["guid"]:
            state["last_progress"] = time.time()
            state["received"], state["total"] = params.get("receivedBytes", 0), params.get("totalBytes", 0)
            if params.get("state") in ("completed", "canceled"):
                state["done"] = params["state"]

    cdp.on_event(on_event)
    await cdp.send("Browser.setDownloadBehavior",
                   {"behavior": "allowAndName", "downloadPath": "/storage/zips/.incoming", "eventsEnabled": True})

    tid, sess = await cdp.new_page(archive_url)
    await asyncio.sleep(12)
    url = await cdp.evaluate(sess, "location.href")
    if AUTH_RE.search(url):
        log(fh, ev="auth_required", where="archive_page")
        return 2
    # Read Google's own download counter for this part before we start.
    txt = re.sub(r"\s+", " ", await cdp.evaluate(sess, "document.body.innerText") or "")
    counts = re.findall(r"(takeout-\S+?\.zip) \(Number of times already downloaded: (\d+)\)", txt)
    log(fh, ev="counts_before", counts=counts)
    href = await cdp.evaluate(sess, f"""(() => {{ const a = Array.from(document.querySelectorAll('a[href]'))
        .find(a => /takeout\\/download/.test(a.href) && (a.getAttribute('aria-label')||'') === 'Download part {idx + 1} of {len(counts)}');
        return a ? a.href : null; }})()""")
    if not href:
        log(fh, ev="error", msg="part link not found")
        return 3
    log(fh, ev="start", part=idx + 1)
    started = time.time()
    await cdp.navigate(sess, href)

    last_log = 0
    while True:
        await asyncio.sleep(5)
        if state["guid"] is None and time.time() - started > 30:
            cur = await cdp.evaluate(sess, "location.href")
            log(fh, ev="auth_required" if AUTH_RE.search(cur or "") else "no_download_started",
                where=(cur or "")[:80])
            return 2
        if state["done"]:
            break
        if time.time() - state["last_progress"] > STALL_SECS:
            log(fh, ev="stalled", received=state["received"])
            return 4
        if time.time() - last_log > 60 and state["guid"]:
            el = time.time() - started
            log(fh, ev="progress", received_gb=round(state["received"] / 1e9, 2),
                total_gb=round(state["total"] / 1e9, 2), mb_s=round(state["received"] / el / 1e6, 1))
            last_log = time.time()

    el = time.time() - started
    log(fh, ev=state["done"], guid=state["guid"], received=state["received"], total=state["total"],
        secs=round(el), avg_mb_s=round(state["received"] / el / 1e6, 1))
    await cdp.close()
    return 0 if state["done"] == "completed" else 5


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1], int(sys.argv[2]), sys.argv[3])))
