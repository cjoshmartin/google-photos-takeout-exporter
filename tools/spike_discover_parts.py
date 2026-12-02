"""Phase 0.1 spike (read-only): find the Takeout export's download links in the signed-in browser.

Does NOT start any download (no attempts are used). Prints current page, sign-in state,
and every /takeout/download link found on takeout.google.com/manage.
Usage: python -I spike_discover_parts.py [CDP_ENDPOINT]
"""
import asyncio
import json
import re
import sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, "/app/src")
from takeout.cdp import CDP  # noqa: E402

MANAGE = "https://takeout.google.com/manage"
JS_LINKS = r"""
(() => Array.from(document.querySelectorAll('a[href]'))
   .map(a => ({href: a.href, text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 120)}))
   .filter(x => /takeout\/download|\/download\?/.test(x.href)))()
"""
JS_TEXT = "document.body ? document.body.innerText.slice(0, 4000) : ''"


async def main(endpoint: str) -> None:
    cdp = CDP(endpoint)
    await cdp.connect()
    tid, sess = await cdp.new_page(MANAGE)
    await asyncio.sleep(12)
    url = await cdp.evaluate(sess, "location.href")
    title = await cdp.evaluate(sess, "document.title")
    print("page:", url, "|", title)
    if re.search(r"accounts\.google\.com|/signin/|/challenge/", url):
        print("STATE: AUTH_REQUIRED (not signed in, or Google wants re-auth)")
    links = await cdp.evaluate(sess, JS_LINKS) or []
    parts = {}
    for l in links:
        q = parse_qs(urlparse(l["href"]).query)
        key = (q.get("j", ["?"])[0], q.get("i", ["?"])[0])
        parts[key] = {"i": q.get("i", ["?"])[0], "j": q.get("j", ["?"])[0][:8] + "…",
                      "host": urlparse(l["href"]).netloc, "path": urlparse(l["href"]).path,
                      "params": sorted(q.keys()), "text": l["text"]}
    print(f"download links found: {len(links)} (unique parts: {len(parts)})")
    for k in sorted(parts, key=lambda k: (k[0], int(k[1]) if k[1].isdigit() else 0)):
        print(json.dumps(parts[k]))
    if not links:
        print("--- page text (first 4000 chars) ---")
        print(await cdp.evaluate(sess, JS_TEXT))
    await cdp.send("Target.closeTarget", {"targetId": tid})
    await cdp.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:9222"))
