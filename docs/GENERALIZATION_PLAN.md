# Plan: a general "Google Photos → your own storage" tool

> **The phased work plan is now [`ROADMAP.md`](ROADMAP.md)**, which wins where the two disagree (it makes a
> desktop app the primary product). This document remains the reference for the measured facts.

Handoff spec for the agent who builds the general version. It is based on one complete real migration
(Google Photos, ~105k unique items / 582 GB, 16 × 50 GB Takeout parts, onto a Synology DS1815+ with
Synology Photos). Everything marked **Measured** or **Observed** happened in that run; anything marked
**Unverified** must be tested before you rely on it. The single-user code lives in `src/takeout/`, and
`PLAN.md` §17–§20 holds the raw findings.

---

## 1. Goal

A program a non-expert can run that:

1. gets their Google Photos library out of Google (Takeout), reliably, inside Takeout's limits;
2. turns the export into **normal media files with their metadata inside them** (dates, GPS,
   descriptions, favorites), not files plus separate JSON sidecars;
3. puts them into a destination they choose (a folder, Synology Photos, Immich, PhotoPrism, …);
4. removes duplicates, both within the export and against what the destination already holds,
   **without ever deleting anything the user hasn't approved**;
5. needs no babysitting while it runs, and tells the user (push notification) only when they're needed.

Non-goals for v1: ongoing sync (this is a one-time migration), editing photos, cloud destinations
(S3/B2).

---

## 2. What we learned (the facts the design rests on)

### 2.1 Google Takeout

| Fact | Status | Consequence |
|---|---|---|
| Each part can be downloaded **at most 5 times**; the export expires **~7 days** after creation | Google help page; observed | Downloads must be careful with attempts and must finish within the week |
| Takeout's "Manage exports" page shows **"Number of times already downloaded: N" per part** | Observed | Treat that counter as the source of truth for the attempt budget |
| A sign-in redirect (HTML instead of the zip) does **not** use an attempt | Observed | Detect it (zip magic bytes) and retry after the user signs in |
| **Resuming** an interrupted download from the browser (HTTP Range) did **not** increase the counter | Observed once (counter stayed at 3) | Always resume; never restart a part from zero unless resuming is impossible |
| Google asks to sign in again roughly **once per part** (~35–60 min) | Observed over 16 parts | Plan for a sign-in per part; make it cheap for the user |
| After the first attempt, the link text changes to **"Download again part N of M"** | Observed | Match both labels |
| Users can pick part size; **50 GB parts** minimise sign-ins | Observed | Recommend 50 GB |
| Takeout can also deliver to Drive / Dropbox / OneDrive / Box | Google UI | A headless path exists (§4.3) |
| The Google Photos Library API no longer gives full-library read access to third-party apps | **Unverified here.** Check Google's current API docs before relying on it either way | Takeout is the only complete, supported export |

### 2.2 What is inside a Photos export

(One real export; expect variations.)

- **Layout:** `Takeout/Google Photos/Photos from YYYY/…`, plus one folder per album, plus `Archive/`,
  `Trash/`, `Failed Videos/`. Album folders held **copies** of year-folder files: 22,555 of 22,566
  files in one shared album were byte-identical to a year-folder file. Detect this with the
  **zip's own size + CRC-32**, with no extraction needed.
- **Albums are not always pure copies.** `Archive/` held **762 files that exist nowhere else**.
  `Trash/` held 7 deleted items. `Failed Videos/` held 51 user videos Google couldn't process, plus
  sidecars whose media was missing.
- **Sidecars:** `name.ext.supplemental-metadata.json` (new style), `name.ext.json` (old style),
  `(n)` counters placed **after** the suffix (`IMG.jpg.supplemental-metadata(1).json` ↔ `IMG(1).jpg`).
  Other people report truncated suffixes on long names; this export had none, but support them.
- **Sidecar fields seen:**
  - every sidecar: `title`, `description`, `photoTakenTime` (UTC epoch), `creationTime`,
    `geoData`, `url`
  - only some: `geoDataExif`, `people` (**names only, no face boxes**), `favorited`, `archived`,
    `trashed`, `googlePhotosOrigin`, `appSource`, `removeResultReason`
- **Edits:** `X-edited.jpg` sits next to `X.jpg` and uses X's sidecar. The suffix is localised
  (`-bearbeitet`, `-modifié`, …).
- **Live Photos:** the still and its video share a base name. Google sometimes delivers the video as
  **MP4 instead of MOV, but keeps Apple's `ContentIdentifier`**. When two stills share a name
  (`IMG_1307.HEIC` + `IMG_1307.JPG`), the second video becomes `IMG_1307(1).MP4`.
- **Pixel Motion Photos:** `PXL_….MP.jpg` (still) and `PXL_….MP` (video).
- **Odd files:** extensionless media (`IMG_5104`), and Apple render files `…fullsizerender` next to
  `…fullsizerender.HEIC` (different content). **Sniff the type from magic bytes.**
- **Malformed EXIF dates exist** (`ValueError` on parse). Every parser must tolerate garbage.
- **Matching result with the rules in `src/takeout/sidecars.py`: 122,899 / 122,902 media files**
  matched to a sidecar. That code is the reference implementation; port it with its tests (§9).

### 2.3 Storage hardware (the part nobody plans for)

- **SMR disks collapse under sustained random writes.** One SMR drive in a RAID 5 sat at 100% busy
  while the other three were at 40%. Small synced writes took up to **14 s**. The browser couldn't
  write fast enough, Google dropped the connection, and the browser reported "Failed – Network
  error". It looked like an internet or Google problem and was neither.
- **What fixed it:**
  - resume instead of restart
  - wait for disk load to fall before resuming
  - cap the download rate (~11 MB/s)
  - pause other disk-heavy apps (sync clients, torrents)
- **Sequential writes were fine** on the same disk (~70 MB/s extracting one zip at a time). Design
  every stage to be sequential: one zip at a time, members in physical order.
- **The general tool should:**
  - measure per-disk busy % (`/sys/block/*/stat` field 10)
  - adapt its own rate
  - tell the user plainly when the disk is the bottleneck and which app is loading it (per-process
    `/proc/*/io`)

### 2.4 Synology Photos specifics (DSM 7.1, Synology Photos 1.3.4)

- **It indexes every folder in a share within ~10 s,** including names starting with `#`, `@` or
  `.`, and folders only root can read. Staging and quarantine **must live outside** the indexed
  share.
- **Indexing tools:** `synofoto-bin-index-tool -t basic -i <folder>` indexes one folder.
  `synofoto-bin-check-index-status` is unreliable (it sometimes prints nothing). Read the
  `index_queue` count from its Postgres database instead (read-only).
- **Live Photos:** they're grouped by `ContentIdentifier` when the still and video share a folder and
  base name.
- **Snapshots:** `synowebapi --exec api=SYNO.Core.Share.Snapshot method=create|delete` works as
  root. Restore = copy out of `/volume1/@sharesnap/<share>/<GMT…>/` with plain `cp` (not `cp -a`), so
  ACLs are inherited.
- **People:** `SYNO.FotoTeam.Browse.Person` has
  `list/set/merge/separate/delete_face/suggest` and works via
  `synowebapi --exec … runner=<dsm user>`. Faces are in the `face` table
  (`id_unit`, `id_person`, bounding box).
- **Duplicate detection:** Synology Photos computes its own `unit.duplicate_hash`, which is unused
  so far but worth evaluating.
- **Containers can't call DSM tools.** A tiny root "host agent" (shell script, allow-listed actions,
  JSON queue files) bridges that gap. See `agent/takeout-agent.sh`.

### 2.5 Duplicate detection (measured on real photos)

- **Copies stay close:** re-saved (q95/85/70), resized (½, ¼) and HEIC→JPEG copies all stayed
  within **64-bit pHash distance ≤ 2 and 256-bit ≤ 6**.
- **Different photos can be just as close:** **57/400 consecutive shots taken ≤ 10 s apart** were
  also within 64-bit ≤ 2. Some bursts were within 256-bit ≤ 4.
- **So no pHash threshold separates bursts from copies.** Automatic action is safe only for:
  - **exact** (same bytes, xxh3-128)
  - **same pixels** (exiftool `ImageDataHash`, which ignores metadata)

  Everything perceptual goes to a **human review page**.
- **`ImageDataHash` is slow:** 4.5 images/s on a 4-core Atom. Compute it only for candidates
  (equal 64-bit pHash + equal dimensions).
- **HEIC:** hash the embedded thumbnail. It's 25× faster and differs by ≤ 2 bits (needs
  **pillow-heif ≥ 1.9**; 1.1 can't read thumbnails).

### 2.6 Tooling traps hit during the build

- **exiftool `-stay_open` with `-q`** suppresses the `{ready}` marker, so the reader deadlocks. Don't
  pass `-q` in batch mode.
- **ffmpeg reads stdin.** Inside a heredoc script it swallowed the rest of the script. Use
  `-nostdin`.
- **Exit-and-restart loops:** a "done" process that exits under a restart policy re-sends its "all
  done" notification forever (630 pushes before it was caught). Long-running workers must idle when
  finished, and every notification must be deduplicated.
- **exiftool.org links its tarballs to SourceForge.** Pin a version and verify the SHA-256 from
  `exiftool.org/checksums.txt`.
- **Python packages:** `timezonefinder` (GPS → zone) and Pillow/pillow-heif/imagehash/xxhash all
  have manylinux wheels and run on an Atom with no AVX.

---

## 3. Product shape

**Recommendation: one Docker image with a web UI, plus a CLI for power users.**

| Option | Verdict |
|---|---|
| Docker image + web UI (port, password, HTTPS) | **Primary.** Runs on NAS boxes (Synology, QNAP, Unraid, TrueNAS), Linux and macOS/Windows with Docker. The download browser can live in the same compose project |
| CLI (`gpexport run …`) | Same core library, for scripting and tests |
| Native desktop app | Later. Packaging Chromium + exiftool per OS is costly; Docker Desktop covers most desktop users |
| Synology .spk package | No: unsigned packages can't run as root on DSM 7, and Docker already works |

**Core principle: a library of pure stages around one SQLite state file, with thin adapters.**

```
 acquisition adapters        core pipeline (pure, resumable)                  destination adapters
 ┌───────────────────┐   ┌──────────────────────────────────────────────┐   ┌──────────────────────┐
 │ drop-folder       │   │ index → plan → extract → probe → fingerprint │   │ plain folder         │
 │ browser (noVNC)   │──▶│ → dedupe → write metadata → [review] → place │──▶│ Synology Photos      │
 │ cloud (rclone)    │   │            state: SQLite, idempotent stages  │   │ Immich (API)         │
 └───────────────────┘   └──────────────────────────────────────────────┘   │ PhotoPrism (folder)  │
                                   ▲                    │                   └──────────────────────┘
                            web UI / CLI           notifications (ntfy, email, Apprise)
```

---

## 4. Acquisition (getting the zips)

Offer three modes. The user picks one in the setup wizard.

### 4.1 Drop folder (default, simplest, no automation of Google)
- The user downloads the parts in their own browser and drops them into a watched folder.
- The program verifies each zip (magic bytes, size, full CRC) as it lands and shows which parts are
  still missing.
- Zero risk to the user's Google account. **Ship this first.**

### 4.2 Assisted browser (what this run used)
- Chromium + noVNC in a container. The user signs in through the noVNC page, on any device.
- The program uses CDP to:
  - read the Manage-exports page (part list, sizes, "times downloaded" counter)
  - click one part at a time
  - watch progress by file size
  - **resume through `chrome://downloads`** when a download fails
- **Guard rails:**
  - a per-part attempt cap below Google's 5 (default 3, user can raise it per part)
  - verify each part before the next starts
  - an expiry guard: ETA vs the 7-day limit
  - rate cap and disk-load wait (§2.3)
- **Sign-in:** notify the user with a link to the noVNC page. Automatic password typing (this run did
  it at the user's explicit request, from a root-only file) should **not** be a default feature:
  - it weakens account security
  - it depends on 2-Step Verification being off
  - it may conflict with Google's policies on automated sign-in

  If included at all, keep it behind an explicit opt-in with the risks spelled out.
- **Keep the Chromium profile root-only and offer to delete it at the end;** it holds a live Google
  session.

### 4.3 Cloud delivery (headless)
- **Unverified for this tool.** Takeout delivers the export to Dropbox / OneDrive / Box / Drive, and
  `rclone` pulls it down with resume and checksums. No sign-in prompts per part, but the user needs
  free cloud space at least the size of the export (often the blocker; it was here).

---

## 5. Pipeline stages (port from `src/takeout/`, generalise)

All state lives in one SQLite file. Every stage is idempotent and resumable, records its result, and
can run with `--dry-run`. IDs created by `plan` must stay stable once later stages reference them.

| # | Stage | Input → output | Notes from this run |
|---|---|---|---|
| 1 | **Index** | zips → `member`, `sidecar` | Read central directories and the JSON sidecars straight from the zips. 233k members in 6 min. Reject zip-slip, symlinks and absolute paths |
| 2 | **Plan** | → `item` (one per unique content) | Dedupe album copies by size+CRC-32. Choose the representative copy (year folder > Archive > album > Trash). Match sidecars. Apply the edited/trash/archived rules. Pair Live/Motion photos |
| 3 | **Extract** | → staging dir | One zip at a time, physical order. Temp file, then rename. Hash while writing. Sniff extensionless files. Free-space floor |
| 4 | **Probe** | → `probe` | exiftool `-stay_open`, 4 workers, JSON, ~42 files/s on the Atom. Also probe the destination's existing library |
| 5 | **Fingerprint** | → `phash` | JPEG draft decode, HEIC thumbnail, RAW preview. EXIF rotation applied. 64- and 256-bit pHash |
| 6 | **Dedupe** | → `dup_group`, `decision` | Exact → same pixels (candidates only) → Live-motion follow-up → look-alikes (review). Keeper policy configurable |
| 7 | **Write metadata** | staged keepers | Fill missing only: date (zone from GPS, else user default), GPS, description, rating, keywords; file mtime. Unwritable formats get mtime only |
| 8 | **Review** (human) | web UI | Look-alike groups side by side; "accept page"; "not duplicates". Choices survive re-runs |
| 9 | **Place** | → destination | Through the destination adapter (§6). Snapshot or backup check first. Quarantine instead of delete. Undo script. Manifest |
| 10 | **People** (optional) | destination's face groups | Map Google names onto the destination's people (§7) |
| 11 | **Finish** | report | Counts, problems, reclaimed space, a cleanup checklist (zips, staging, browser profile, snapshots), each step user-approved |

**Key rules to keep from this run:**
- Dedupe **before** placing, so duplicates never enter the destination library.
- Keeper order (default; make it configurable): resolution > copy already in the library > more
  metadata > original format (RAW/HEIC over JPEG) > oldest.
- A Live Photo is one unit. If its still is a duplicate and the library already has a video with the
  same `ContentIdentifier`, its motion half goes too.
- Videos: exact or same-media-data only. Never perceptual.

---

## 6. Destination adapters

Interface (sketch):

```python
class Destination(Protocol):
    name: str
    def preflight(self) -> list[Problem]           # writable? space? snapshot/backup available?
    def existing_media(self) -> Iterable[Path]     # what to dedupe against
    def snapshot(self) -> str | None               # or None + warning if unsupported
    def pause_indexing(self) -> None; def resume_indexing(self) -> None
    def place(self, src: Path, rel_dest: str) -> Path
    def quarantine(self, path: Path) -> Path       # outside anything the photo app indexes
    def reindex(self, folder: str) -> None
    def people(self) -> PeopleAPI | None           # for the people mapping, if supported
```

| Adapter | Snapshot | Indexing control | People API | Notes |
|---|---|---|---|---|
| **Plain folder** | none (warn; offer dry-run + manifest) | n/a | n/a | Works for PhotoPrism, digiKam, Apple Photos import, etc. |
| **Synology Photos** | Btrfs share snapshot (host agent) | stop/start package; `synofoto-bin-index-tool` | `SYNO.FotoTeam/Foto.Browse.Person` via `synowebapi` | Built and tested here. Personal vs Shared Space differ in paths and API namespace (`Foto` vs `FotoTeam`) |
| **Immich** | none (rely on the user's backup; check one exists) | n/a | REST API (people, faces, albums) | **Unverified.** Use the official upload API or the external-library feature rather than writing into its upload dir |
| **QNAP / Unraid / TrueNAS** | ZFS/Btrfs snapshot if available | n/a | n/a | Folder adapter + snapshot plugin |

**Folder layout:** templated, default `Google Photos/{YYYY}/{MM}/{original name}`. Name clashes get
` (2)`, and both halves of a Live pair get the same suffix.

**Albums:** this user declined them, but the general tool should offer to recreate albums (folder
symlinks for the plain adapter; real albums via the Synology/Immich APIs) from the album folders and
`metadata.json`.

---

## 7. People mapping (Google names → destination people)

Google exports **names per photo, no face positions**. The destination finds faces itself, so the
mapping is statistical:

1. **Wait** for the destination's face recognition to finish on the imported files (poll its queue).
2. **Map** each placed file to the destination's photo record, keeping the Google names. When a
   Takeout file was dropped as a duplicate, its names go to the library copy that was kept.
3. **Vote:** for every destination face group (cluster/person), tally the Google names on the photos
   containing it.
   - photos with exactly one face and one name: weight 3
   - photos with ≤ 3 faces and ≤ 3 names: weight 1/len(names)
   - more than that: ignored
4. **Propose** a name when it wins ≥ 60% with ≥ 2 strong votes. It's "confident" at ≥ 80% and ≥ 3
   strong votes.
   - Existing person with that name (normalised) → **merge** into it.
   - Otherwise → **name** the group.
   - Several groups with the same name → merge them.
5. **Review page:** sample face crops per proposal, "approve all confident", and per-row
   change/skip. Apply through the destination's API, never by writing its database.

This is **designed but not yet built or measured.** Validate the thresholds on a labelled sample
before trusting "approve all confident".

---

## 8. User experience

**Setup wizard:**
1. Where does it run (detects NAS model, disks and free space; flags SMR disks by model number).
2. How to get the export (§4).
3. Destination (§6) and folder layout.
4. Options:
   - edited version only vs both
   - albums
   - default time zone
   - people mapping
   - dedupe scope (export only / also the existing library)
5. Notifications (ntfy/Apprise, test message).
6. Summary with a time estimate, then Start.

**While running:**
- A progress page with one row per stage: count, rate, ETA, and the disk-load bottleneck if any.
- Notifications only for: sign-in needed, a part failing repeatedly, ready for review, finished,
  errors. Each one deduplicated.

**Gates the user must pass:** before the first write into the destination, before quarantine
deletion, and before deleting zips, staging, the browser profile or snapshots.

**Final checklist:**
- restart paused apps
- remove rate caps
- delete the browser profile
- re-enable 2-Step Verification if it was turned off
- delete zips and snapshots when satisfied

---

## 9. Testing strategy

- **Synthetic Takeout generator** (`tests/fixtures/make_takeout.py`) that writes small zips covering
  every quirk in §2.2:
  - `(n)` counters, truncated suffixes, old-style `.json`, `-edited` (+ localised)
  - Live pairs (MOV and MP4), duplicate-name stills, Pixel `.MP`
  - extensionless and `fullsizerender` files
  - album copies, Archive-only, Trash, Failed Videos with missing media
  - malformed EXIF, non-UTF-8 names, zip-slip entries (must be rejected)
- **Golden tests:**
  - for the sidecar matcher (expected mapping per fixture)
  - for the metadata planner. The six cases already exercised by hand: date kept, date filled from
    UTC with offset, video UTC + local, PNG XMP, no-GPS default zone, GPS-derived zone
- **Dedupe calibration harness:** `tools/phase0/t07_phash.py` generalised, so users or CI can
  re-measure thresholds on their own sample.
- **Adapter contract tests:** run every adapter against a temp dir (plain), a Synology test share
  (manual/CI-optional) and an Immich container (CI).
- **End-to-end:** a 2-part synthetic export → plain folder. Assert file count, metadata written, no
  duplicates, the undo script restores the original state.
- **Resilience:** kill the process at random points in each stage, restart, and assert identical
  final state.

---

## 10. Build order for the next agent

| Milestone | Scope | Done when |
|---|---|---|
| M1 Core library | Port `inventory`, `plan`, `sidecars`, `extract`, `probe`, `phash`, `dedupe`, `metadata` into a package with config instead of constants; SQLite schema migrations | Synthetic E2E passes to the plain-folder adapter |
| M2 Web UI + CLI | Wizard, progress, review page (port `dashboard.py`; add CSRF protection and a proper session login), notifications | A non-developer completes the synthetic E2E from the browser |
| M3 Drop-folder acquisition | Watched folder + verification + missing-parts view | Real export processed end to end |
| M4 Synology adapter | Host agent installer (Task Scheduler), snapshots, Photos pause/index, Personal vs Shared Space | Matches what this run did, on a test share |
| M5 Assisted browser acquisition | Port `downloader.py` + `chromedl.py`: attempt budget, resume, disk-aware rate control | 3-part real export downloaded with zero wasted attempts |
| M6 People mapping | §7, Synology first | Thresholds validated on a labelled sample |
| M7 Immich adapter + albums | §6 | Contract tests green |
| M8 Packaging | Multi-arch image (amd64 + arm64), pinned digests, signed releases, docs | Install-to-first-run in < 15 min on a fresh NAS |

---

## 11. Security and privacy requirements

- **Everything runs locally; no telemetry.** The user's files, names, GPS and Google session never
  leave their machines.
- **Web UI:**
  - password or session login
  - HTTPS (self-signed or user certificate)
  - binds to LAN by default; warn loudly if exposed to the internet
- **CDP (browser control) is never published beyond the container network.**
- **Secrets** (UI password, notification tokens, optional Google password) live in root-only files.
  Never logged; logs carry counts, not file names, where possible.
- **Untrusted archives:** reject unsafe paths and symlinks, cap sizes, run parsers with `-I`, never
  execute anything from an export.
- **Never delete without an explicit, specific approval.** Quarantine and an undo script cover every
  move.

---

## 12. Open questions

1. Is HTTP-Range resume always free against the 5-download limit, or did we see one lucky case?
   (Test on a throwaway export.)
2. How do Takeout's naming rules differ for non-English accounts and very old (pre-2015) libraries?
3. Should the tool keep Google's original (unedited) files as well, in a side folder, rather than
   dropping them?
4. Immich: upload API vs external library. Which preserves Live Photo pairing and dates best?
5. People mapping accuracy: what's the precision of the vote at the proposed thresholds?
6. Can Synology's own `duplicate_hash` replace part of our dedupe on Synology targets?

---

## 13. Where things are in this repo

| Path | What it is |
|---|---|
| `PLAN.md` | Full single-user plan, decisions, every measurement (§3, §17–§20) |
| `src/takeout/downloader.py`, `chromedl.py`, `cdp.py`, `verify.py` | Assisted-browser download with resume and attempt budget |
| `src/takeout/inventory.py`, `plan.py`, `sidecars.py` | Index + plan + sidecar matcher (reference behaviour) |
| `src/takeout/extract.py`, `probe.py`, `phash.py`, `dedupe.py`, `metadata.py`, `place.py` | Pipeline stages |
| `src/takeout/dashboard.py`, `pipeline.py`, `notify.py`, `agent.py` | UI, runner, notifications, host-agent client |
| `agent/takeout-agent.sh` | Root host agent for Synology (allow-listed actions) |
| `tools/phase0/` | Calibration scripts (exiftool speed, pHash thresholds) |
| `docker/Dockerfile`, `deploy/docker-compose.yml` | Image (pinned exiftool with checksum) and compose project |
