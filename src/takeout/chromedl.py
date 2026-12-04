"""Drive Chromium's own download list (chrome://downloads) and watch disk load.

CDP can start and cancel downloads but not resume them. When Google's connection drops, Chromium marks
the download "Failed - Network error" and keeps the partial file; its Resume button continues with a
Range request instead of starting over (a fresh start counts against Google's 5-download limit).
"""
from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cdp import CDP

_ACT = """((guid, action) => { const m=document.querySelector('downloads-manager'); if(!m||!m.shadowRoot) return 'no_page';
  const item=[...m.shadowRoot.querySelectorAll('downloads-item')].find(i=>i.shadowRoot&&i.shadowRoot.textContent.includes(guid));
  if(!item) return 'not_found';
  const els=[...item.shadowRoot.querySelectorAll('cr-button,button,[role=menuitem]')];
  const b=els.find(e=>(e.innerText||e.textContent||'').trim()===action);
  if(!b) return 'no_button:'+els.map(e=>(e.innerText||e.textContent||'').trim()).filter(Boolean).join('/');
  b.click(); return 'clicked'; })"""
_TEXT = """((guid) => { const m=document.querySelector('downloads-manager'); if(!m||!m.shadowRoot) return 'no_page';
  const item=[...m.shadowRoot.querySelectorAll('downloads-item')].find(i=>i.shadowRoot&&i.shadowRoot.textContent.includes(guid));
  return item ? item.shadowRoot.textContent.replace(/\\s+/g, ' ').trim() : ''; })"""


async def _eval_when_ready(cdp: "CDP", sess: str, expr: str):
    """chrome://downloads renders asynchronously; retry until downloads-manager exists (max ~15 s)."""
    res = "no_page"
    for _ in range(15):
        await asyncio.sleep(1)
        res = await cdp.evaluate(sess, expr)
        if res != "no_page":
            return res
    return res


async def download_text(cdp: "CDP", guid: str) -> str:
    """The chrome://downloads entry for `guid` as text, e.g. '... Failed - Network error ...'."""
    tid = (await cdp.send("Target.createTarget", {"url": "chrome://downloads", "background": True}))["targetId"]
    try:
        sess = await cdp.attach(tid)
        res = await _eval_when_ready(cdp, sess, f"{_TEXT}({guid!r})")
        return "" if res == "no_page" else (res or "")
    finally:
        await cdp.send("Target.closeTarget", {"targetId": tid})


async def download_action(cdp: "CDP", guid: str, action: str) -> str:
    """Click `action` ('Resume', 'Pause', 'Cancel') on the chrome://downloads entry for `guid`."""
    tid = (await cdp.send("Target.createTarget", {"url": "chrome://downloads", "background": True}))["targetId"]
    try:
        sess = await cdp.attach(tid)
        return await _eval_when_ready(cdp, sess, f"{_ACT}({guid!r}, {action!r})")
    finally:
        await cdp.send("Target.closeTarget", {"targetId": tid})


def disk_busy(seconds: float = 10.0, disks: tuple[str, ...] = ("sda", "sdb", "sdc", "sdd")) -> dict[str, int]:
    """Percent of time each disk was busy over `seconds` (from /sys/block/<d>/stat, field 10 = io_ticks ms)."""
    def ticks() -> dict[str, int]:
        out = {}
        for d in disks:
            try:
                out[d] = int(open(f"/sys/block/{d}/stat").read().split()[9])
            except (OSError, IndexError, ValueError):
                pass
        return out
    a = ticks()
    time.sleep(seconds)
    b = ticks()
    return {d: min(100, round((b[d] - a[d]) / (seconds * 10))) for d in a if d in b}


async def wait_for_calm_disks(limit: int = 50, need: int = 3, log=None) -> float:
    """Block until the busiest disk stays under `limit`% for `need` consecutive 10 s samples.
    Returns the seconds waited."""
    t0, ok = time.time(), 0
    while ok < need:
        busy = await asyncio.get_running_loop().run_in_executor(None, disk_busy)
        top = max(busy.values() or [0])
        ok = ok + 1 if top < limit else 0
        if log and ok == 0 and int(time.time() - t0) % 300 < 10:
            log.info("waiting for disks to calm down: %s", busy)
    return time.time() - t0
