"""Zip verification: magic bytes, expected size, and a full CRC check of every member.

The CRC check is split across processes by member so inflate runs on all 4 Atom cores
(the read side is sequential-ish and the disks do ~240 MB/s sequentially).
"""
from __future__ import annotations

import os
import zipfile
from concurrent.futures import ProcessPoolExecutor

CHUNK = 1 << 20


class VerifyError(Exception):
    pass


def check_magic(path: str) -> None:
    with open(path, "rb") as f:
        head = f.read(4)
    if head != b"PK\x03\x04":
        # An HTML sign-in page saved under a .zip name starts with '<!do' or '<htm'.
        raise VerifyError(f"not a zip (starts with {head!r})")


def _crc_worker(args: tuple[str, int, int]) -> tuple[int, int, list[str]]:
    path, start, step = args
    bad: list[str] = []
    n = 0
    total = 0
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()[start::step]
        for info in infos:
            if info.is_dir():
                continue
            try:
                with z.open(info) as fh:   # ZipExtFile raises BadZipFile on CRC mismatch at EOF
                    while chunk := fh.read(CHUNK):
                        total += len(chunk)
            except (zipfile.BadZipFile, OSError, EOFError) as e:
                bad.append(f"{info.filename}: {e}")
            n += 1
    return n, total, bad


def verify_zip(path: str, expected_size: int | None = None, procs: int = 4) -> dict:
    size = os.path.getsize(path)
    if expected_size and size != expected_size:
        raise VerifyError(f"size {size} != expected {expected_size}")
    check_magic(path)
    try:
        with zipfile.ZipFile(path) as z:
            members = len(z.infolist())
    except zipfile.BadZipFile as e:
        raise VerifyError(f"central directory unreadable: {e}") from e
    with ProcessPoolExecutor(procs) as ex:
        results = list(ex.map(_crc_worker, [(path, i, procs) for i in range(procs)]))
    bad = [b for r in results for b in r[2]]
    if bad:
        raise VerifyError(f"{len(bad)} corrupt member(s), e.g. {bad[0]}")
    return {"size": size, "members": members, "files_checked": sum(r[0] for r in results),
            "uncompressed_bytes": sum(r[1] for r in results)}
