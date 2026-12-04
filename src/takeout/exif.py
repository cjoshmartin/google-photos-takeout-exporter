"""exiftool in -stay_open batch mode (one Perl process reused for thousands of files)."""
from __future__ import annotations

import json
import os
import subprocess
import threading


class ExifTool:
    def __init__(self, exe: str = "exiftool"):
        self.p = subprocess.Popen([exe, "-stay_open", "True", "-@", "-", "-common_args", "-charset", "filename=utf8"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  bufsize=0)
        self.lock = threading.Lock()
        self._err: list[bytes] = []
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:                      # keep stderr from filling its pipe and blocking exiftool
        for line in self.p.stderr:
            self._err.append(line)
            del self._err[:-50]

    def run(self, *args: str) -> str:
        with self.lock:
            payload = "\n".join(a.replace("\n", " ") for a in args) + "\n-execute\n"
            self.p.stdin.write(payload.encode())
            out = bytearray()
            while not out.endswith(b"{ready}\n"):
                chunk = os.read(self.p.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("exiftool exited: " + b"".join(self._err[-5:]).decode(errors="replace"))
                out += chunk
            return out[: -len(b"{ready}\n")].decode("utf-8", "replace")

    def json(self, files: list[str], *tags: str) -> list[dict]:
        txt = self.run("-j", "-n", "-G0", "-m", *tags, *files)   # no -q: it suppresses {ready}
        return json.loads(txt) if txt.strip() else []

    def close(self) -> None:
        try:
            self.p.stdin.write(b"-stay_open\nFalse\n")
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
