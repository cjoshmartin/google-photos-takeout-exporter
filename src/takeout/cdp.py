"""Minimal Chrome DevTools Protocol client (browser-level websocket).

Only what the downloader needs: open/inspect pages, evaluate JS, control downloads,
read cookies. Deliberately small so it does not depend on Playwright's launch flags
(the browser is a normally launched, human-signed-in Chromium).
"""
from __future__ import annotations

import asyncio
import itertools
import json
import socket
import urllib.request
from typing import Any, Callable

import websockets


class CDPError(RuntimeError):
    pass


class CDP:
    def __init__(self, endpoint: str = "http://127.0.0.1:9222"):
        self.endpoint = endpoint.rstrip("/")
        self._ws = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._listeners: list[Callable[[str, dict, str | None], None]] = []
        self._reader: asyncio.Task | None = None

    # ---- connection -------------------------------------------------------
    async def connect(self) -> None:
        # Chrome rejects DevTools requests whose Host header is a name other than localhost,
        # so resolve a container name like 'browser' to its IP first.
        scheme, rest = self.endpoint.split("//", 1)
        name, _, port = rest.partition(":")
        host = f"{socket.gethostbyname(name)}:{port or '9222'}"
        with urllib.request.urlopen(f"{scheme}//{host}/json/version", timeout=10) as r:
            ws_url = json.load(r)["webSocketDebuggerUrl"]
        # Rewrite the websocket host to the address we actually reached.
        ws_url = "ws://" + host + "/" + ws_url.split("/", 3)[3]
        self._ws = await websockets.connect(ws_url, max_size=64 * 1024 * 1024, ping_interval=20)
        self._reader = asyncio.create_task(self._read_loop())

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self._ws:
            await self._ws.close()

    async def _read_loop(self) -> None:
        async for raw in self._ws:
            msg = json.loads(raw)
            if "id" in msg:
                fut = self._pending.pop(msg["id"], None)
                if fut and not fut.done():
                    if "error" in msg:
                        fut.set_exception(CDPError(msg["error"]))
                    else:
                        fut.set_result(msg.get("result", {}))
            elif "method" in msg:
                for cb in list(self._listeners):
                    cb(msg["method"], msg.get("params", {}), msg.get("sessionId"))

    def on_event(self, cb: Callable[[str, dict, str | None], None]) -> None:
        self._listeners.append(cb)

    async def send(self, method: str, params: dict | None = None, session: str | None = None,
                   timeout: float = 60) -> dict:
        i = next(self._ids)
        msg: dict[str, Any] = {"id": i, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        fut = asyncio.get_running_loop().create_future()
        self._pending[i] = fut
        await self._ws.send(json.dumps(msg))
        return await asyncio.wait_for(fut, timeout)

    # ---- helpers ----------------------------------------------------------
    async def pages(self) -> list[dict]:
        res = await self.send("Target.getTargets")
        return [t for t in res["targetInfos"] if t["type"] == "page"]

    async def attach(self, target_id: str) -> str:
        res = await self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        return res["sessionId"]

    async def new_page(self, url: str) -> tuple[str, str]:
        tid = (await self.send("Target.createTarget", {"url": url}))["targetId"]
        return tid, await self.attach(tid)

    async def evaluate(self, session: str, expression: str) -> Any:
        res = await self.send("Runtime.evaluate",
                              {"expression": expression, "returnByValue": True, "awaitPromise": True},
                              session=session)
        if "exceptionDetails" in res:
            raise CDPError(res["exceptionDetails"])
        return res["result"].get("value")

    async def navigate(self, session: str, url: str) -> None:
        await self.send("Page.enable", session=session)
        await self.send("Page.navigate", {"url": url}, session=session)
