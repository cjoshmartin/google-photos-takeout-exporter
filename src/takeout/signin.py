"""Automatic Google sign-in on the password page (user-approved 2026-12-02, PLAN.md §1).

Chromium won't hand its saved password to CDP input, so the password comes from a root-only file
(`secrets/google-password`, written once through `takeout.pwform`). It is read just before typing and
never logged, returned or stored anywhere else.

Only Google's plain password page is handled. Anything else (phone prompt, captcha, account chooser,
"Wrong password") is reported back so the caller can alert you; we never retry a rejected password.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cdp import CDP

PW_FILE = Path(os.environ.get("WORK", "/work")) / "secrets" / "google-password"

_FIELD = """(() => { const e=[...document.querySelectorAll('input[type=password]')].find(x=>x.offsetWidth&&x.offsetHeight);
  if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2, y:r.y+r.height/2}; })()"""
_FILLED = """(() => { const e=[...document.querySelectorAll('input[type=password]')].find(x=>x.offsetWidth);
  return !!(e && e.value.length > 0); })()"""
_NEXT = """(() => { const b=[...document.querySelectorAll('button')].find(x=>x.offsetWidth && x.innerText.trim()==='Next');
  if(!b) return null; const r=b.getBoundingClientRect(); return {x:r.x+r.width/2, y:r.y+r.height/2}; })()"""
_BLOCKERS = ("Wrong password", "Too many failed attempts", "Couldn't sign you in", "confirm you're not a robot")


def password_mtime() -> float | None:
    try:
        return PW_FILE.stat().st_mtime
    except FileNotFoundError:
        return None


async def _click(cdp: CDP, sess: str, pt: dict) -> None:
    for t in ("mouseMoved", "mousePressed", "mouseReleased"):
        await cdp.send("Input.dispatchMouseEvent", {"type": t, "x": pt["x"], "y": pt["y"],
                       "button": "none" if t == "mouseMoved" else "left", "clickCount": 1}, session=sess)


async def _visible_blocker(cdp: CDP, sess: str) -> str | None:
    txt = await cdp.evaluate(sess, "document.body.innerText") or ""
    return next((b for b in _BLOCKERS if b.lower() in txt.lower()), None)


async def _path(cdp: CDP, sess: str) -> str:
    return await cdp.evaluate(sess, "location.host + location.pathname") or ""


async def auto_signin(cdp: CDP, sess: str) -> str:
    """Try once. Returns 'ok', 'no_password', 'not_password_page:<path>', 'blocked:<text>',
    'rejected', 'challenge:<path>' or 'unknown:<path>'."""
    if password_mtime() is None:
        return "no_password"
    if (blk := await _visible_blocker(cdp, sess)) and blk != "Wrong password":
        return f"blocked:{blk}"
    pt = await cdp.evaluate(sess, _FIELD)
    if not pt:
        return f"not_password_page:{await _path(cdp, sess)}"
    await cdp.send("Page.bringToFront", {}, session=sess)
    await _click(cdp, sess, pt)
    await asyncio.sleep(0.5)
    for typ in ("keyDown", "keyUp"):              # Ctrl+A so we replace anything already in the field
        await cdp.send("Input.dispatchKeyEvent", {"type": typ, "key": "a", "code": "KeyA", "modifiers": 2,
                       "windowsVirtualKeyCode": 65, **({"commands": ["selectAll"]} if typ == "keyDown" else {})},
                       session=sess)
    await cdp.send("Input.insertText", {"text": PW_FILE.read_text().rstrip("\r\n")}, session=sess)
    await asyncio.sleep(0.5)
    if not await cdp.evaluate(sess, _FILLED):
        return f"unknown:{await _path(cdp, sess)} (field stayed empty)"
    nxt = await cdp.evaluate(sess, _NEXT)
    if not nxt:
        return f"unknown:{await _path(cdp, sess)} (no Next button)"
    await _click(cdp, sess, nxt)
    t0 = time.time()
    while time.time() - t0 < 40:
        await asyncio.sleep(2)
        try:
            path = await _path(cdp, sess)
        except Exception:
            continue                                # navigating
        if path and not path.startswith("accounts.google.com"):
            return "ok"
        if "/challenge/pwd" in path:
            if await _visible_blocker(cdp, sess) == "Wrong password":
                return "rejected"
            continue
        if "/challenge/" in path:
            return f"challenge:{path}"
    return f"unknown:{await _path(cdp, sess)}"
