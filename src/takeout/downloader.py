"""Stage 2: download every Takeout part, strictly one at a time, through the signed-in NAS browser.

Design (PLAN.md §7 Stage 2):
- The browser is a normally launched Chromium you signed into via noVNC; we navigate and watch
  downloads over CDP. When Google asks for the password again, signin.auto_signin types it from a
  root-only file (approved 2026-12-02); anything beyond the plain password page is left to you.
- Google's own per-part "Number of times already downloaded" counter (on the export page) is the
  source of truth for the 5-download limit. We never start a part whose counter is >= MAX_GOOGLE_COUNT.
- A part is only 'verified' after size + zip magic + full CRC check; then it's moved to zips/<name>.
- If auto sign-in isn't possible or fails, we notify and wait. If you finish signing in inside the
  same tab and the download starts by itself, we pick it up.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from pathlib import Path

from .cdp import CDP
from .db import DB
from .notify import notify
from .signin import auto_signin, password_mtime
from .verify import VerifyError, verify_zip

log = logging.getLogger("downloader")

ARCHIVE_URL = os.environ["ARCHIVE_URL"]
CDP_ENDPOINT = os.environ.get("CDP_ENDPOINT", "http://browser:9222")
WORK = Path(os.environ.get("WORK", "/work"))
ZIPS = WORK / "zips"
INCOMING = ZIPS / ".incoming"                       # our view
BROWSER_INCOMING = "/storage/zips/.incoming"        # the browser container's view of the same folder
MAX_GOOGLE_COUNT = int(os.environ.get("MAX_GOOGLE_COUNT", "3"))   # Google allows 5; keep 2 in reserve
STALL_SECS = int(os.environ.get("STALL_SECS", "600"))
NOVNC_URL = os.environ.get("NOVNC_URL", "")            # Tailscale address (works anywhere)
NOVNC_URL_LAN = os.environ.get("NOVNC_URL_LAN", "")    # home network address
AUTH_RE = re.compile(r"accounts\.google\.com|/signin/|/challenge/|ServiceLogin")
COUNT_RE = re.compile(r"(takeout-\S+?\.zip) \(Number of times already downloaded: (\d+)\)")
REMIND_AT = [15 * 60, 60 * 60, 4 * 60 * 60, 12 * 60 * 60]
AUTO_MAX_PER_HOUR = 4                                  # never hammer Google's sign-in


class Downloader:
    def __init__(self, db: DB):
        self.db = db
        self.cdp = CDP(CDP_ENDPOINT)
        self.dl = {"guid": None, "state": None, "received": 0, "total": 0, "last": 0.0, "file": None}
        self.verifying: dict[int, asyncio.Task] = {}
        self.capped: set[int] = set()
        self.auto_attempts: list[float] = []
        self.failures: dict[int, int] = {}           # consecutive download failures per part

    def _start_verify(self, idx: int) -> None:
        async def run():
            try:
                await self.verify_part(idx)
            except Exception as e:   # never let a verify crash kill the download loop
                log.exception("verify crashed for part %d", idx + 1)
                self.db.upsert_part(idx, status="failed", error=f"verify crashed: {e}")
            finally:
                self.verifying.pop(idx, None)
        self.verifying[idx] = asyncio.create_task(run())

    # ---- CDP events -----------------------------------------------------------
    def _on_event(self, method: str, p: dict, _s) -> None:
        if method == "Browser.downloadWillBegin":
            self.dl.update(guid=p["guid"], state="inProgress", file=p.get("suggestedFilename"),
                           received=0, total=0, last=time.time())
            log.info("download began: %s", p.get("suggestedFilename"))
        elif method == "Browser.downloadProgress" and p.get("guid") == self.dl["guid"]:
            self.dl.update(received=p.get("receivedBytes", 0), total=p.get("totalBytes", 0),
                           state=p.get("state"), last=time.time())

    async def start(self) -> None:
        INCOMING.mkdir(parents=True, exist_ok=True)
        await self.cdp.connect()
        self.cdp.on_event(self._on_event)
        await self.cdp.send("Browser.setDownloadBehavior", {
            "behavior": "allowAndName", "downloadPath": BROWSER_INCOMING, "eventsEnabled": True})
        # Start from one clean tab so the noVNC view always shows what the program is doing.
        keep, _ = await self.cdp.new_page("about:blank")
        for p in await self.cdp.pages():
            if p["targetId"] != keep:
                await self.cdp.send("Target.closeTarget", {"targetId": p["targetId"]})

    # ---- export page ------------------------------------------------------------
    async def read_export(self) -> tuple[str, str, list[tuple[str, int]]] | None:
        """Open the export page; return (target, session, [(name, google_count)...]) or None if sign-in needed."""
        tid, sess = await self.cdp.new_page(ARCHIVE_URL)
        await asyncio.sleep(10)
        url = await self.cdp.evaluate(sess, "location.href") or ""
        if AUTH_RE.search(url):
            return tid, sess, []
        txt = re.sub(r"\s+", " ", await self.cdp.evaluate(sess, "document.body.innerText") or "")
        parts = [(n, int(c)) for n, c in COUNT_RE.findall(txt)]
        self.db.set("export_page_text_tail", txt[txt.find("Total size"):][:300])
        for i, (name, cnt) in enumerate(parts):
            row = self.db.part(i)
            fields = {"name": name, "google_count": cnt}
            if row is None:
                fields["status"] = "pending"
            self.db.upsert_part(i, **fields)
        return tid, sess, parts

    async def _try_auto(self, sess: str) -> str:
        """One automatic sign-in attempt, unless the password file is missing, was already rejected,
        or we've tried too often in the last hour."""
        mt = password_mtime()
        if mt is None:
            return "no_password"
        if self.db.get("pw_rejected_mtime") == mt:
            return "skipped: saved password was rejected; waiting for a new one"
        self.auto_attempts = [t for t in self.auto_attempts if time.time() - t < 3600]
        if len(self.auto_attempts) >= AUTO_MAX_PER_HOUR:
            return "skipped: too many automatic attempts this hour"
        self.auto_attempts.append(time.time())
        try:
            res = await auto_signin(self.cdp, sess)
        except Exception as e:
            res = f"unknown: error {type(e).__name__}"
        if res == "rejected":
            self.db.set("pw_rejected_mtime", mt)
        self.db.event("auto_signin", result=res)
        log.info("auto sign-in: %s", res)
        return res

    async def wait_for_signin(self, reason: str, sess: str) -> None:
        """Sign in automatically if possible; otherwise alert you and wait until the tab showing Google's
        sign-in (session `sess`) leaves the sign-in pages, or the download starts by itself."""
        self.db.set("state", "auth_required")
        # Bring the sign-in tab to the front so it's what you see in the NAS browser page.
        for p in await self.cdp.pages():
            if AUTH_RE.search(p["url"]):
                await self.cdp.send("Target.activateTarget", {"targetId": p["targetId"]})
                break
        links = " | ".join(u for u in (NOVNC_URL, NOVNC_URL_LAN) if u)
        t0 = time.time()
        auto = await self._try_auto(sess)
        alerted = False

        def alert(res: str) -> None:
            nonlocal alerted
            alerted = True
            if res.startswith("challenge:"):
                notify("Approve Google's sign-in check",
                       f"Takeout download paused ({reason}). The password went in, but Google wants an extra "
                       f"check. Approve the prompt on your phone, or open the NAS browser. Links: {links}",
                       priority="high", click=NOVNC_URL)
            elif res == "rejected":
                notify("Saved Google password was rejected",
                       f"Takeout download paused ({reason}). Google said wrong password, so automatic sign-in is "
                       f"off until the password is saved again. Sign in yourself: {links}",
                       priority="high", click=NOVNC_URL)
            else:
                why = "" if res == "no_password" else f" Automatic sign-in didn't work ({res})."
                notify("Google sign-in needed",
                       f"Takeout download paused ({reason}).{why} Tap to open the NAS browser and sign in to "
                       f"Google. Links: {links}", priority="high", click=NOVNC_URL)

        if auto != "ok":
            alert(auto)
        reminders = list(REMIND_AT)
        while True:
            await asyncio.sleep(15)
            if self.dl["state"] == "inProgress":      # signed in and the download started by itself
                break
            try:
                cur = await self.cdp.evaluate(sess, "location.href") or ""
            except Exception:
                cur = ""                               # tab closed or navigating; check again
            if cur and not AUTH_RE.search(cur) and "takeout.google.com" in cur:
                break
            # The password was saved while we were waiting: try it now instead of waiting for you.
            if auto == "no_password" and password_mtime() is not None and "/challenge/pwd" in cur:
                auto = await self._try_auto(sess)
                if auto == "ok":
                    continue
                alert(auto)
            if not alerted and time.time() - t0 > 180:  # auto sign-in "worked" but nothing moved on
                alert(f"unknown: still on {cur.split('?')[0][:80]} 3 min after signing in")
            if alerted and reminders and time.time() - t0 > reminders[0]:
                reminders.pop(0)
                notify("Still waiting for Google sign-in",
                       f"Paused for {int((time.time() - t0) / 60)} min. Links: {links}",
                       priority="high", click=NOVNC_URL)
        self.db.set("state", "running")
        self.db.event("signed_in", waited_secs=round(time.time() - t0), reason=reason, auto=auto)
        if alerted:
            notify("Thanks, downloads resumed", f"Signed in after {int((time.time() - t0) / 60)} min.",
                   priority="low")

    # ---- one part -----------------------------------------------------------------
    async def download_part(self, idx: int, n_parts: int, sess: str) -> str:
        href = await self.cdp.evaluate(sess, f"""(() => {{ const a = Array.from(document.querySelectorAll('a[href]'))
            .find(a => /takeout\\/download/.test(a.href) && /^Download (again )?part {idx + 1} of {n_parts}$/.test(a.getAttribute('aria-label')||''));
            return a ? a.href : null; }})()""")
        if not href:
            return "link_not_found"
        self.dl.update(guid=None, state=None, received=0, total=0, last=time.time())
        for f in INCOMING.glob("*.crdownload"):        # leftovers of an interrupted attempt (one download at a time)
            log.info("removing partial download %s (%.1f GB)", f.name, f.stat().st_size / 1e9)
            f.unlink(missing_ok=True)
        row = self.db.part(idx)
        self.db.upsert_part(idx, status="downloading", our_starts=(row["our_starts"] or 0) + 1, error=None)
        self.db.event("download_start", idx=idx, name=row["name"])
        started = time.time()
        await self.cdp.navigate(sess, href)
        last_log = 0.0
        while True:
            await asyncio.sleep(5)
            if self.dl["guid"] is None and time.time() - started > 30:
                cur = await self.cdp.evaluate(sess, "location.href") or ""
                if AUTH_RE.search(cur):
                    self.db.upsert_part(idx, status="auth_required")
                    await self.wait_for_signin(f"part {idx + 1}", sess)
                    if self.dl["guid"] is None:
                        return "auth_retry"             # signed in but download didn't auto-start: retry
                    self.db.upsert_part(idx, status="downloading")
                    started = time.time()
                    continue
                return "no_download_started"
            st = self.dl["state"]
            if st == "completed":
                break
            if st == "canceled":
                return "canceled"
            if self.dl["guid"] and time.time() - self.dl["last"] > STALL_SECS:
                try:
                    await self.cdp.send("Browser.cancelDownload", {"guid": self.dl["guid"]})
                except Exception as e:
                    log.warning("cancel failed: %s", e)
                for f in INCOMING.glob(self.dl["guid"] + "*"):
                    f.unlink(missing_ok=True)
                return "stalled"
            if time.time() - last_log > 60 and self.dl["guid"]:
                el = max(time.time() - started, 1)
                self.db.upsert_part(idx, received_bytes=self.dl["received"], total_bytes=self.dl["total"])
                self.db.set("speed_mb_s", round(self.dl["received"] / el / 1e6, 1))
                last_log = time.time()
        el = max(time.time() - started, 1)
        self.db.upsert_part(idx, status="downloaded", received_bytes=self.dl["received"],
                            total_bytes=self.dl["total"], path=str(INCOMING / self.dl["guid"]))
        self.db.event("download_done", idx=idx, secs=round(el), mb_s=round(self.dl["received"] / el / 1e6, 1))
        return "completed"

    async def verify_part(self, idx: int) -> bool:
        row = self.db.part(idx)
        src = Path(row["path"])
        self.db.upsert_part(idx, status="verifying")
        try:
            info = await asyncio.get_running_loop().run_in_executor(
                None, verify_zip, str(src), row["total_bytes"] or None)
        except (VerifyError, OSError) as e:
            self.db.upsert_part(idx, status="failed", error=f"verify: {e}")
            self.db.event("verify_failed", idx=idx, error=str(e))
            src.unlink(missing_ok=True)
            notify("Part failed verification", f"Part {idx + 1} ({row['name']}): {e}. Will re-download.", "high")
            return False
        dst = ZIPS / row["name"]
        shutil.move(str(src), str(dst))   # same filesystem: rename
        self.db.upsert_part(idx, status="verified", path=str(dst), error=None)
        self.db.event("verified", idx=idx, **info)
        done = sum(1 for p in self.db.parts() if p["status"] in ("verified", "extracted"))
        notify("Takeout part verified", f"Part {idx + 1} of {len(self.db.parts())} ({row['name']}) is on the NAS. "
               f"{done} done.", priority="low")
        return True

    async def adopt_inflight(self) -> None:
        """After a restart of this program (the browser keeps downloading on its own), find the
        download that was in progress instead of starting a new attempt."""
        for p in self.db.parts():
            if p["status"] != "downloading":
                continue
            partials = sorted(INCOMING.glob("*.crdownload"), key=lambda f: f.stat().st_mtime)
            if partials:
                f = partials[-1]
                s0 = f.stat().st_size
                await asyncio.sleep(60)
                if f.exists() and f.stat().st_size > s0:
                    log.info("adopting in-flight download %s for part %d", f.name, p["idx"] + 1)
                    guid = f.name[: -len(".crdownload")]
                    while (INCOMING / f.name).exists():
                        await asyncio.sleep(15)
                    final = INCOMING / guid
                    if final.exists():
                        self.db.upsert_part(p["idx"], status="downloaded", path=str(final),
                                            total_bytes=p["total_bytes"] or final.stat().st_size)
                        continue
                for g in INCOMING.glob("*.crdownload"):
                    g.unlink(missing_ok=True)
            done = [f for f in INCOMING.iterdir() if not f.name.endswith(".crdownload")]
            if done and p["total_bytes"] and any(f.stat().st_size == p["total_bytes"] for f in done):
                f = next(f for f in done if f.stat().st_size == p["total_bytes"])
                self.db.upsert_part(p["idx"], status="downloaded", path=str(f))
            else:
                self.db.upsert_part(p["idx"], status="failed", error="interrupted by restart")

    # ---- main loop ----------------------------------------------------------------
    async def run(self) -> None:
        await self.start()
        await self.adopt_inflight()
        self.db.set("state", "running")
        while True:
            # Verification (CRC check, disk-bound ~7 min per part) runs in the background while the
            # next part downloads. Parts downloaded but not verified (e.g. after a restart) are queued here.
            for p in self.db.parts():
                if (p["status"] in ("downloaded", "verifying") and p["idx"] not in self.verifying
                        and p["path"] and Path(p["path"]).exists()):
                    self._start_verify(p["idx"])
            res = await self.read_export()
            tid, sess, parts = res
            if not parts:
                await self.wait_for_signin("export page", sess)
                await self.cdp.send("Target.closeTarget", {"targetId": tid})
                continue
            rows = self.db.parts()
            todo = [p for p in rows if p["status"] not in ("verified", "extracted", "downloaded", "verifying")
                    and p["idx"] not in self.capped]
            if not todo:
                await self.cdp.send("Target.closeTarget", {"targetId": tid})
                if self.verifying:
                    await asyncio.gather(*self.verifying.values(), return_exceptions=True)
                    continue                      # a failed verify puts its part back in the to-do list
                if self.capped:
                    self.db.set("state", "needs_attention")
                    notify("Downloads finished except some parts",
                           f"Parts {', '.join(str(i + 1) for i in sorted(self.capped))} hit the safety limit "
                           "on Google's 5-download counter and need a manual decision.", priority="high")
                    return
                self.db.set("state", "all_verified")
                notify("All Takeout parts downloaded", f"All {len(parts)} parts are on the NAS and verified.")
                return
            nxt = todo[0]
            if (nxt["google_count"] or 0) >= MAX_GOOGLE_COUNT:
                self.capped.add(nxt["idx"])
                self.db.upsert_part(nxt["idx"], status="failed",
                                    error=f"Google download counter at {nxt['google_count']}/5; not auto-starting")
                notify("Part skipped for safety",
                       f"Part {nxt['idx'] + 1} has used {nxt['google_count']} of Google's 5 downloads. "
                       "Skipping it so the other parts continue; it needs a manual decision.", priority="high")
                await self.cdp.send("Target.closeTarget", {"targetId": tid})
                continue
            result = await self.download_part(nxt["idx"], len(parts), sess)
            await self.cdp.send("Target.closeTarget", {"targetId": tid})
            log.info("part %d result: %s", nxt["idx"] + 1, result)
            if result == "completed":
                self.failures.pop(nxt["idx"], None)
                self._start_verify(nxt["idx"])
            elif result in ("stalled", "canceled", "no_download_started", "link_not_found"):
                n = self.failures[nxt["idx"]] = self.failures.get(nxt["idx"], 0) + 1
                self.db.upsert_part(nxt["idx"], status="failed", error=result)
                self.db.event("download_failed", idx=nxt["idx"], result=result, attempt=n)
                # Alert once, then again only if it keeps failing; back off so we don't hammer Google.
                if n == 1:
                    notify("Download problem", f"Part {nxt['idx'] + 1}: {result}. Retrying.", "default")
                elif n in (4, 10, 30):
                    notify("Download keeps failing", f"Part {nxt['idx'] + 1}: {result}, {n} times in a row. "
                           "Still retrying; I'll need a look.", "high")
                await asyncio.sleep(min(60 * n, 15 * 60))
            # auth_retry: loop again immediately (fresh export page, new attempt)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    db = DB(WORK / "state" / "takeout.db")
    await Downloader(db).run()


if __name__ == "__main__":
    asyncio.run(main())
