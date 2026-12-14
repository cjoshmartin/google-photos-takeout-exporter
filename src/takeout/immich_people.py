"""Carry Google Photos people names over to Immich.

Google Takeout exports the *names* of the people in each photo, but not where their faces are. Immich
finds faces itself and groups them into unnamed "people". This module matches the two up by voting:
for each Immich face group, it counts the Google names on the photos that contain that group's faces,
trusting single-face, single-name photos most. A name that clearly wins is proposed for the group, and
groups that win the same name are proposed for merging.

Nothing is changed in Immich until a proposals file has been reviewed and approved; changes go through
Immich's API, never its database.

Inputs (read-only):
  --import-db   this project's SQLite state (item.people, placed, dup_member, nasfile)
  --faces       CSV exported from Immich: assetId, originalPath, personGroupId ('' = no person), type, visibility
  --assets      CSV exported from Immich: id, originalPath, type, visibility
  --persons     CSV exported from Immich: personGroupId, name, isHidden
  --library-prefix / --immich-prefix: how a library path maps to Immich's originalPath
                (e.g. /volume1/photo -> /mnt/photo)

  python -m takeout.immich_people propose ... --out proposals.json
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

# Voting thresholds (see docs/GENERALIZATION_PLAN.md section 7)
STRONG_WEIGHT = 3.0          # a photo with exactly one face and exactly one name
MAX_WEAK = 3                 # photos with up to this many faces and names vote weakly (1/len(names))
PROPOSE_SHARE, PROPOSE_STRONG = 0.6, 2
CONFIDENT_SHARE, CONFIDENT_STRONG = 0.8, 3


def norm(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def names_by_library_path(db: sqlite3.Connection) -> dict[str, set[str]]:
    """Google names for each file in the library: placed Takeout files, plus the kept copy (often a file
    that was already in the library) for every Takeout file dropped as a duplicate."""
    out: dict[str, set[str]] = defaultdict(set)
    people = {i: set(json.loads(p)) for i, p in db.execute("SELECT id, people FROM item WHERE people IS NOT NULL")}
    placed = dict(db.execute("SELECT item_id, dest FROM placed"))
    nas = dict(db.execute("SELECT id, path FROM nasfile"))
    for i, names in people.items():
        if i in placed:
            out[placed[i]] |= names
    # dropped duplicates: the names go to every keeper of the group(s) the dropped item was in
    groups: dict[int, list[tuple[str, int, int]]] = defaultdict(list)
    for g, src, ref, keeper in db.execute("SELECT group_id, src, ref, keeper FROM dup_member"):
        groups[g].append((src, ref, keeper))
    for members in groups.values():
        names = set().union(*(people.get(ref, set()) for src, ref, k in members if src == "item" and not k))
        if not names:
            continue
        for src, ref, k in members:
            if not k:
                continue
            path = nas.get(ref) if src == "nas" else placed.get(ref)
            if path:
                out[path] |= names
    return out


def propose(args) -> dict:
    db = sqlite3.connect(f"file:{args.import_db}?mode=ro", uri=True)
    lib_names = names_by_library_path(db)
    lp, ip = args.library_prefix.rstrip("/"), args.immich_prefix.rstrip("/")
    to_immich = lambda p: ip + p[len(lp):] if p.startswith(lp + "/") else None  # noqa: E731

    path_names: dict[str, set[str]] = {}
    for p, ns in lib_names.items():
        q = to_immich(p)
        if q:
            path_names[q] = ns

    asset_path, asset_visible = {}, {}
    with open(args.assets, newline="") as f:
        for aid, path, typ, vis in csv.reader(f):
            asset_path[aid] = path
            asset_visible[aid] = vis != "hidden"

    faces_in_asset: dict[str, list[str]] = defaultdict(list)   # assetId -> personGroupIds ('' for unassigned)
    with open(args.faces, newline="") as f:
        for aid, path, pid, typ, vis in csv.reader(f):
            faces_in_asset[aid].append(pid)

    persons = {}
    with open(args.persons, newline="") as f:
        for pid, name, hidden in csv.reader(f):
            persons[pid] = {"name": name, "hidden": hidden == "t"}

    # canonical spelling of each Google name (most common original form)
    spellings: dict[str, Counter] = defaultdict(Counter)
    for ns in path_names.values():
        for n in ns:
            spellings[norm(n)][n] += 1
    display = {k: c.most_common(1)[0][0] for k, c in spellings.items()}

    votes: dict[str, Counter] = defaultdict(Counter)    # person -> norm name -> weight
    strong: dict[str, Counter] = defaultdict(Counter)
    photos: dict[str, int] = Counter()                  # person -> photos with any Google names
    faces_total: dict[str, int] = Counter()
    for aid, pids in faces_in_asset.items():
        for pid in pids:
            if pid:
                faces_total[pid] += 1
        ns = path_names.get(asset_path.get(aid, ""))
        if not ns:
            continue
        ns = {norm(n) for n in ns}
        nf = len(pids)
        for pid in set(pids):
            if not pid:
                continue
            photos[pid] += 1
            if nf == 1 and len(ns) == 1:
                (n,) = ns
                votes[pid][n] += STRONG_WEIGHT
                strong[pid][n] += 1
            elif nf <= MAX_WEAK and len(ns) <= MAX_WEAK:
                for n in ns:
                    votes[pid][n] += 1 / len(ns)

    groups = []
    for pid, c in votes.items():
        total = sum(c.values())
        (top, w), = c.most_common(1)
        share, s = w / total, strong[pid][top]
        if share < PROPOSE_SHARE or s < PROPOSE_STRONG:
            continue
        runner = c.most_common(2)[1] if len(c) > 1 else None
        groups.append({
            "person_id": pid,
            "current_name": persons.get(pid, {}).get("name", ""),
            "name": display[top],
            "share": round(share, 3),
            "strong_votes": s,
            "photos_with_names": photos[pid],
            "faces": faces_total[pid],
            "confident": share >= CONFIDENT_SHARE and s >= CONFIDENT_STRONG,
            "runner_up": {"name": display[runner[0]], "share": round(runner[1] / total, 3)} if runner else None,
        })

    by_name: dict[str, list[dict]] = defaultdict(list)
    for g in groups:
        by_name[norm(g["name"])].append(g)
    people = []
    for key, gs in sorted(by_name.items(), key=lambda kv: -sum(g["faces"] for g in kv[1])):
        gs.sort(key=lambda g: (-g["confident"], -g["faces"]))
        people.append({
            "name": display[key],
            "groups": gs,
            "merge_into": gs[0]["person_id"],
            "faces": sum(g["faces"] for g in gs),
            "all_confident": all(g["confident"] for g in gs),
        })

    # tags: every Immich asset whose file carries Google names (exact, no guessing)
    tags: dict[str, list[str]] = defaultdict(list)
    for aid, path in asset_path.items():
        for n in path_names.get(path, ()):
            tags[display[norm(n)]].append(aid)

    named_google = {display[k] for k in spellings}
    return {
        "summary": {
            "google_names": len(named_google),
            "files_with_names": len(path_names),
            "immich_assets_with_names": sum(1 for p in asset_path.values() if p in path_names),
            "immich_people": len(persons),
            "groups_proposed": len(groups),
            "groups_confident": sum(g["confident"] for g in groups),
            "names_matched": len(people),
            "names_unmatched": sorted(named_google - {p["name"] for p in people}),
        },
        "people": people,
        "tags": {k: sorted(set(v)) for k, v in sorted(tags.items())},
    }


# ----- applying (through Immich's API) ------------------------------------------------------------------
TAG_PARENT = "Google people"


class Immich:
    """Minimal Immich API client. Config: {"url": "http://host:2283", "api_key": "..."}."""

    def __init__(self, url: str, api_key: str):
        self.url, self.key = url.rstrip("/"), api_key

    @classmethod
    def from_file(cls, path: str | Path) -> "Immich":
        c = json.loads(Path(path).read_text())
        return cls(c["url"], c["api_key"])

    def call(self, method: str, path: str, body=None, raw: bool = False):
        import urllib.request
        req = urllib.request.Request(self.url + "/api" + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"x-api-key": self.key, "Accept": "*/*",
                                              **({"Content-Type": "application/json"} if body is not None else {})})
        with urllib.request.urlopen(req, timeout=600) as r:
            data = r.read()
        if raw:
            return data, r.headers.get("Content-Type", "application/octet-stream")
        return json.loads(data) if data else None


def apply_tags(im: Immich, proposals: dict, log=print) -> dict:
    """Tag every asset with the Google names on it, as 'Google people/<name>'. Exact; safe to re-run."""
    tags = proposals["tags"]
    made = im.call("PUT", "/tags", {"tags": [f"{TAG_PARENT}/{n}" for n in tags]})
    ids = {t["value"]: t["id"] for t in made}
    done = 0
    for n, assets in tags.items():
        tid = ids[f"{TAG_PARENT}/{n}"]
        for i in range(0, len(assets), 200):         # small batches: each tagged asset queues sidecar work
            for attempt in range(4):
                try:
                    im.call("PUT", "/tags/assets", {"tagIds": [tid], "assetIds": assets[i:i + 200]})
                    break
                except TimeoutError:
                    if attempt == 3:
                        raise
                    time.sleep(60)               # the server keeps going; tagging again is harmless
        done += len(assets)
        log(f"tagged {len(assets)} photos")
    return {"tags": len(tags), "taggings": done}


def apply_people(im: Immich, proposals: dict, choices: dict, log=print) -> list[dict]:
    """For each approved name: give the name to its main face group and merge the other included groups
    into it. choices: {name: {"apply": bool, "include": [person ids]}}. Returns one result per name."""
    results = []
    for p in proposals["people"]:
        c = choices.get(p["name"]) or {}
        if not c.get("apply"):
            continue
        include = [g["person_id"] for g in p["groups"] if g["person_id"] in set(c.get("include") or [])]
        if not include:
            continue
        r = {"name": p["name"], "target": include[0], "merged": [], "renamed_from": None, "error": None}
        try:
            cur = im.call("GET", f"/people/{include[0]}")
            if cur.get("name") and norm(cur["name"]) != norm(p["name"]):
                raise ValueError(f"that group is already named {cur['name']!r}")
            r["renamed_from"] = cur.get("name") or ""
            im.call("PUT", f"/people/{include[0]}", {"name": p["name"]})
            if include[1:]:
                out = im.call("POST", f"/people/{include[0]}/merge", {"ids": include[1:]})
                # Immich's reply can list the target itself too; count only the groups folded into it
                out = [o for o in out or [] if o.get("id") != include[0]]
                r["merged"] = [o["id"] for o in out if o.get("success")]
                failed = [o for o in out if not o.get("success")]
                if failed:
                    r["error"] = f"{len(failed)} group(s) could not be merged ({failed[0].get('error')})"
        except Exception as e:  # noqa: BLE001  (report per name and carry on)
            r["error"] = r["error"] or str(e)
        results.append(r)
        log(f"{p['name']}: named, {len(r['merged'])} merged" + (f", error: {r['error']}" if r["error"] else ""))
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tags", help="tag photos with their Google names")
    t.add_argument("--proposals", required=True)
    t.add_argument("--immich", required=True, help="JSON file with url and api_key")
    t.add_argument("--only", help="tag just this one name (for a test)")
    p = sub.add_parser("propose")
    p.add_argument("--import-db", required=True)
    p.add_argument("--faces", required=True)
    p.add_argument("--assets", required=True)
    p.add_argument("--persons", required=True)
    p.add_argument("--library-prefix", required=True)
    p.add_argument("--immich-prefix", required=True)
    p.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.cmd == "tags":
        prop = json.loads(Path(a.proposals).read_text())
        if a.only:
            prop["tags"] = {a.only: prop["tags"][a.only]}
        print(apply_tags(Immich.from_file(a.immich), prop, log=lambda *_: None))
    if a.cmd == "propose":
        res = propose(a)
        Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))
        print(json.dumps(res["summary"], indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
