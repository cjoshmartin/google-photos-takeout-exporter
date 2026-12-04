"""Match Google Takeout media files to their JSON sidecars (pure functions; no I/O).

Takeout naming rules handled (seen in this export or documented by others):
  IMG.jpg  <->  IMG.jpg.supplemental-metadata.json            (new style)
  IMG.jpg  <->  IMG.jpg.json                                   (old style)
  IMG(1).jpg <-> IMG.jpg.supplemental-metadata(1).json        ((n) counter moves after the suffix)
  long names: the '.supplemental-metadata' suffix may be cut to '.supplemental-me', '.supp', ...
  IMG-edited.jpg uses IMG.jpg's sidecar (also localised '-bearbeitet', '-modifié', ...)
  IMG.MOV (Live Photo video half) uses IMG.HEIC's / IMG.JPG's sidecar
  PXL_x.MP (Pixel motion video) uses PXL_x.MP.jpg's sidecar
"""
from __future__ import annotations

import re

SUFFIX = ".supplemental-metadata"
EDITED = ("-edited", "-bearbeitet", "-modifié", "-modifie", "-editado", "-modificato", "-bewerkt",
          "-redigerad", "-muokattu", "-edytowane", "-upraveno", "-編集済み", "-편집됨", "-已编辑")
_COUNTER = re.compile(r"^(.*)\((\d+)\)$")


def _splitext(name: str) -> tuple[str, str]:
    i = name.rfind(".")
    return (name, "") if i <= 0 else (name[:i], name[i:])


def media_name_for_sidecar(sidecar_fname: str) -> str | None:
    """The media file name a sidecar file name points at (may itself be truncated)."""
    if not sidecar_fname.lower().endswith(".json"):
        return None
    stem = sidecar_fname[:-5]
    n = None
    if (m := _COUNTER.match(stem)):
        stem, n = m[1], m[2]
    if stem.endswith(SUFFIX):
        stem = stem[: -len(SUFFIX)]
    else:
        for k in range(len(SUFFIX) - 1, 1, -1):         # truncated suffix, at least '.s'
            if stem.endswith(SUFFIX[:k]):
                stem = stem[:-k]
                break
    if not stem:
        return None
    if n is not None:
        b, e = _splitext(stem)
        return f"{b}({n}){e}"
    return stem


def unedited_name(media_fname: str) -> str | None:
    """'IMG-edited.jpg' -> 'IMG.jpg'; also 'IMG-edited(1).jpg' -> 'IMG(1).jpg'. None if not an edited name."""
    b, e = _splitext(media_fname)
    cnt = ""
    if (m := _COUNTER.match(b)):
        b, cnt = m[1], f"({m[2]})"
    for suf in EDITED:
        if b.lower().endswith(suf):
            return f"{b[: -len(suf)]}{cnt}{e}"
    return None


def match_folder(media: list[str], sidecars: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Match media file names to sidecar file names inside one folder.

    media:    media file names in the folder
    sidecars: sidecar file name -> its JSON 'title' (original file name)
    returns:  media name -> (sidecar name, method)
    """
    out: dict[str, tuple[str, str]] = {}
    by_target: dict[str, str] = {}
    prefixes: list[tuple[str, str]] = []
    for s in sidecars:
        t = media_name_for_sidecar(s)
        if t:
            by_target.setdefault(t, s)
            prefixes.append((t, s))
    lower = {k.lower(): v for k, v in by_target.items()}

    for m in media:                                     # 1. direct name
        if m in by_target:
            out[m] = (by_target[m], "name")
        elif m.lower() in lower:
            out[m] = (lower[m.lower()], "name_ci")
    used = {s for s, _ in out.values()}
    for m in media:                                     # 2. truncated names: unique prefix
        if m in out:
            continue
        cands = [s for t, s in prefixes if s not in used and len(t) >= 20 and m.startswith(t)]
        if len(cands) == 1:
            out[m] = (cands[0], "prefix")
            used.add(cands[0])
    titles: dict[str, list[str]] = {}
    for s, title in sidecars.items():
        if s not in used and title:
            titles.setdefault(title, []).append(s)
    for m in media:                                     # 3. JSON title (unique)
        if m not in out and len(titles.get(m, [])) == 1:
            out[m] = (titles[m][0], "title")
    for m in media:                                     # 4. edited copy -> original's sidecar
        if m not in out and (u := unedited_name(m)) and u in out:
            out[m] = (out[u][0], "edited")
    stills = {}
    for m in media:
        b, e = _splitext(m)
        if e.lower() in (".heic", ".jpg", ".jpeg", ".heif", ".png") and m in out:
            stills.setdefault(b.lower(), m)
    for m in media:                                     # 5. Live Photo / motion video half -> still's sidecar
        if m in out:
            continue
        b, e = _splitext(m)
        if e.lower() in (".mov", ".mp4", ".mp", ".m4v"):
            still = stills.get(b.lower())
            method = "live"
            if still is None and e.lower() == ".mp" and f"{m}.jpg" in out:
                still = f"{m}.jpg"
            elif still is None and (cm := _COUNTER.match(b)):
                # Two stills share a name (IMG_1307.HEIC + IMG_1307.JPG), so Google renamed the second
                # video IMG_1307(1).MP4. Any still with the base name carries the same capture data.
                still = stills.get(cm[1].lower())
                method = "live_counter"
            if still:
                out[m] = (out[still][0], method)
    for m in media:                                     # 6. 'X.fullsizerender' / extensionless next to 'X.<ext>'
        if m not in out:
            sib = [s for s in out if s.startswith(m + ".") and "." not in s[len(m) + 1:]]
            if len(sib) == 1:
                out[m] = (out[sib[0]][0], "ext_sibling")
    return out
