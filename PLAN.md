# Case study: Google Takeout → Synology Photos (DS1815+)

> **What this file is.** The working plan and log from one real migration (~105k photos and videos,
> 672 GB of Takeout zips, a Synology DS1815+ on DSM 7.1). It is written to the owner of that NAS ("you"),
> with personal details replaced by placeholders (`my-nas`, `nasuser`, documentation IP addresses).
> It records every decision, measurement and failure as it happened, so sections disagree with each
> other where the plan changed later: **§17–§20 are the most recent**. For the general design, start
> with [`README.md`](README.md) and [`docs/GENERALIZATION_PLAN.md`](docs/GENERALIZATION_PLAN.md).

Originally written 2026-12-03 from the owner's answers, three research reports, and benchmarks run on
the NAS (`my-nas`, 192.0.2.10) and a Mac mini.

---

## 1. What the program does

1. **Download.** Downloads your Google Photos Takeout export one part at a time, inside a Chromium browser that runs on the NAS. You sign in once through a web page. When one part finishes and passes its check, the next one starts.
2. **Verify and extract.** Checks each zip with a full CRC test, then extracts it on the NAS.
3. **Fix metadata.** Once every part is in, it copies the date, GPS and description from Google's `.json` sidecar files into the photos and videos themselves. Synology Photos can then show them on the right date.
4. **Place.** Moves photos and videos into the Synology Photos location and folder layout you choose on the dashboard after install.
5. **Dedupe.** Finds duplicates across your existing library (`/volume1/photo`) and the imported photos. Losing copies go to a quarantine folder, and a review web page shows each group side by side. Nothing is deleted until you approve it there.
6. **Report.** Runs unattended and pushes notifications to your phone. You're only needed for:
   - signing in to Google, the first time and whenever Google asks again
   - choosing where photos go and how folders are laid out
   - approving the dedupe review

---

## 2. Your decisions (from the Q&A)

| Topic | Decision |
|---|---|
| NAS | DS1815+ `my-nas`, DSM admin `nasuser` |
| Takeout contents | Google Photos only, one account, uploaded at **Original quality** |
| Export | Re-requested with **50 GB .zip parts** (the 2 GB one was cancelled) |
| Download method | Browser on the NAS (Chromium + noVNC web page). Google Drive delivery ruled out because Drive free space < library size |
| Google sign-in | Password + Google phone prompt. **2FA is temporarily OFF; re-enable it when downloads finish (§14)** |
| Re-sign-in prompts | Notify you; you sign in. The program **never types your password** (doing so breaks Google's browser policy and risks your account) |
| Automatic Google sign-in (2026-12-02) | **Yes, you asked for it.** Chromium won't fill its saved password for CDP clicks, so the program types the password from `takeout-work/secrets/google-password` (root-only, 600), saved once through a one-time HTTPS form (`tools/pwform.sh`, link sent via ntfy, closes after use or 30 min). It then presses Next. It only handles Google's plain password page; a phone prompt, captcha, account chooser or "Wrong password" alerts you instead. A rejected password is never retried, and there are at most 4 attempts an hour. Risk: Google may add checks for automated sign-ins, and the file alone opens your account while 2FA is off |
| Saved password in the NAS browser (2026-12-02) | **Yes.** Pasting into the remote browser doesn't work from your phone, so Chromium's password manager is on (policy `PasswordManagerEnabled=true`, leak check off). Chromium fills the password; you still tap Next and approve the prompt. The program never presses anything. Risk accepted: the container has no keyring, so Chromium's "basic" store protects the password only with a key built into Chromium. Anyone who can read `browser-profile` or log into noVNC can read it, and while 2FA is off it alone opens the account |
| Remote sign-in page | LAN + Tailscale only, never exposed to the internet |
| Destination (2026-12-04) | **Shared Space** (`/volume1/photo`), next to the existing library |
| Folder layout (2026-12-04) | **`Google Photos/YYYY/MM/`** inside `/volume1/photo` (date taken) |
| Media types | Photos, videos, Live/Motion photos, screenshots, GIFs, RAW: everything |
| Edited photos | **Edited version only.** Originals that have a `-edited` sibling are skipped |
| Albums | Not recreated. Album folders are used only to find unique files |
| Metadata | Written **into the files** with exiftool, only filling fields that are missing |
| Indexing | Synology Photos indexing paused during import; one re-index at the end |
| Zips | Kept until import and dedupe are finished. If space runs low, delete the oldest verified zip and notify |
| Run schedule | 24/7, full speed |
| Scope | One-time migration (no incremental mode) |
| Dedupe scope | `/volume1/photo` plus the imported photos. Non-media files (zip, psd, prproj, plist, .DS_Store, GoPro .THM/.LRV) are ignored |
| Duplicate types | (a) byte-identical, (b) same pixels with different metadata, (c) same image re-saved/resized/converted. Videos: exact only |
| Duplicate action | Move to quarantine + review page; you approve deletion |
| Dedupe order (2026-12-04) | **Before copying into `/photo`.** Prepared Takeout files are checked against the library and each other in `takeout-work/staging`; only keepers are copied into `Google Photos/YYYY/MM`. A NAS file that loses to a better Takeout copy moves to `takeout-work/quarantine` |
| Google people names (2026-12-04) | **Map them onto Synology Photos People.** Google exports names per photo (no face positions), so after Synology's own face recognition has run on the import, each Synology face group gets the name that dominates Google's names on its photos (single-face/single-name photos weigh most). Existing Synology person with that name → merge; otherwise name the group (creates the person); several groups with one name → merge. Proposals appear on the review page ("approve all confident" + per-group choice), applied through Synology Photos' own API (`SYNO.FotoTeam.Browse.Person` set/merge, `synowebapi --exec … runner=nasuser`, tested read-only). Names are not written into the files |
| Google trash (2026-12-04) | **Skipped** (7 files in `Trash`) |
| "Failed Videos" folder | Imported (51 small videos Google couldn't process; none exist elsewhere) |
| Look-alike matches (2026-12-04) | **Review side by side.** Only byte-identical and same-pixel duplicates are handled automatically; perceptual matches wait for your choice (test 0.7) |
| Keeper order | **Resolution > existing NAS copy > more metadata > original format** |
| Safety | **No backup exists** (confirmed). **Btrfs snapshots** before every step that changes files (Snapshot Replication app) |
| Notifications | Self-hosted **ntfy** on the NAS (phone reaches it via Tailscale). Verified working on your phone. DSM desktop notifications dropped: DSM 7.1's `synodsmnotify` accepts only built-in message keys |
| Background load | Pause **Synology Drive Server** and **Cloud Sync** during dedupe |
| Old Oct-2025 Takeout zips | **Delete now.** The tool permission I'm running under blocked me from deleting it, so you need to run this step (§13, pre-flight) |
| Plan location | This file (local git repo) |
| After downloads (2026-12-04) | Password file and browser profile **deleted** (your call); browser and downloader stopped; the torrent client restarted; speed cap removed |
| Export | **16 parts, 672.65 GB.** Expires ~7 days after creation (≈ Dec 9–10) |
| Build order | **Downloader first**, so all 16 parts are on the NAS before expiry. Then extraction, metadata and dedupe are built and run on the downloaded zips |
| Default time zone (photos without GPS) | America/Chicago |
| exiftool | Pinned version downloaded in the Docker build with a verified checksum |
| Favorites / archived | Favorite → XMP `Rating=5`. Archived → keyword `archived` |
| NAS prerequisites | Claude installs Snapshot Replication and creates the `takeout-work` share via CLI |

---

## 3. What I measured (not guessed)

### 3.1 NAS facts

| Item | Value |
|---|---|
| DSM | **7.1.1-42962 Update 10.** The highest version this model can run (7.2+ not offered for the x15 series) |
| Kernel / glibc | Linux 3.10.108 / glibc 2.26, cgroup v1 |
| CPU | Intel Atom C2538, 4 cores, 2.4 GHz, AES-NI yes, AVX no |
| RAM | **8 GB** (7,973 MB). ~5.3 GB available with media-server apps running |
| Volume | `/volume1` **Btrfs on RAID 5**, 4×4 TB, 11 TB total, **6.0 TB free** |
| Disks | 2× Seagate IronWolf ST4000VN006, 1× WD Red Plus WD40EFPX, **1× Seagate Barracuda ST4000DM004 (SMR)** |
| Network | Only `eth0` connected (1 GbE); eth1–3 down |
| Docker | Synology "Docker" package **20.10.3** + docker-compose **1.28.5**. Container Manager is not available on DSM 7.1. **Seccomp is unsupported on this daemon**, so the glibc ≥ 2.34 `clone3` problem the research warned about **does not occur** (verified: Debian 12 Python threads run fine) |
| Synology Photos | 1.3.4-0340 (highest for DSM 7.1) |
| Installed and relevant | Python 3.12 (SynoCommunity), Perl 5.34, 7z, ffmpeg 7, Git, **Tailscale**, Replication Service. **Not** installed: exiftool, unzip, Snapshot Replication |
| Existing library | `/volume1/photo` (Shared Space): 20,094 files, 839 GB. ~14,468 files loose at the top level |
| Library makeup | mp4 360 GB, *old Takeout zips 271 GB*, mov 102 GB, tif 16 GB, lrv 16 GB, jpg 14.7 GB (5,391), heic 7.8 GB (3,552), png 3.8 GB, ARW+NEF 6.9 GB, gif 1.9 GB |
| Google library size | Earlier export (Oct 2025) had **246 × 2.15 GB ≈ 530 GB**. Expect the new export at **~11–12 parts of 50 GB** |
| Unplanned reboot 2026-12-02 07:33 | **Orderly shutdown** (VMs and packages stopped cleanly), not a crash. The trigger wasn't logged. Not an Atom AVR54 symptom |

### 3.2 Benchmarks

Sample: 890 random images from your library (500 JPG, 300 HEIC, 50 PNG, 40 ARW; 3.13 GB) plus 30 videos (9.9 GB). Disk caches were dropped before every cold-read test.

**Disk and network**

| Test | Result |
|---|---|
| NAS cold read, photos, Drive + Cloud Sync **running**, 1 / 4 / 8 parallel | 16 / 32 / 40 MB/s (5 / 9 / 11 files/s) |
| NAS cold read, photos, Drive + Cloud Sync **paused**, 1 / 4 / 8 parallel | **28 / 40 / 50 MB/s** (8 / 11 / 14 files/s) |
| NAS cold read, videos (large sequential files) | 177 MB/s (with background load) |
| NAS sequential read, 10 GB | 243 MB/s |
| NAS sustained sequential **write**, 30 GB in 5 GB chunks | 214 / 168 / 142 / 178 / 249 / 325 MB/s, **197 MB/s overall**. No SMR collapse for sequential writes |
| Full directory listing of `/volume1/photo`, cold (154k entries incl. thumbnails) | 87 s |
| **Mac reading over NFSv3**, 1 / 4 / 8 parallel | 33 / **55** / 54 MB/s (9 / 15.5 / 15 files/s) |
| **Mac reading over SSH** (tar stream, AES-128-GCM, 1 stream) | 25 MB/s |
| Internet → NAS, Google CDN (dl.google.com, 152 MB) | **96 MB/s** (~770 Mbit/s); 77 MB/s from inside a container |
| Internet → Mac, same file | 107 MB/s |

**CPU**

| Test | NAS (Atom, 4 cores) | Mac (M4, 10 cores) |
|---|---|---|
| SHA-256, per core | 115 MB/s | – |
| MD5, per core | 371 MB/s | – |
| AES-128-GCM, per core (SSH cipher) | 369 MB/s | – |
| Decode + pHash, **JPEG** (DCT draft decode) | **10.7 img/s** | 140 img/s |
| Decode + pHash, **PNG** | 16.1 img/s | 92 img/s |
| Decode + pHash, **HEIC full decode** | **1.8 img/s** | 9.2 img/s |
| pHash from the **HEIC's embedded thumbnail** | **44.6 img/s** | 430 img/s |
| pHash difference, thumbnail vs full decode | median 0, max 2 bits (n=60). Accurate enough | same |
| HEIC files that have an embedded thumbnail | 294 / 300 (98%) | |
| RAW (ARW) with Pillow | unsupported (0/40). Use the embedded JPEG preview via exiftool | |
| Zip extract, 3.06 GB deflate zip (7z or Python, 1 or 4 processes) | **~50 MB/s** (read+write on the same array is the limit) | – |
| Zip CRC verify (`7z t`, cached) | 80 MB/s | – |

**Chromium in Docker on the NAS** (`jlesage/chromium`, Chrome 158)

| Test | Result |
|---|---|
| Starts on Docker 20.10.3 | ✅ Runs `--no-sandbox` inside the container (image default) |
| noVNC web page | ✅ HTTP 200 |
| DevTools (CDP) port | ✅ responds |
| Memory, idle | 305 MB |
| Memory, Google sign-in page open | 483 MB |
| Google served the normal sign-in page | ✅ No "browser not secure" block at the page-load stage. Actually signing in is still a Phase 0 test |

**Could not measure yet:** exiftool `ImageDataHash` speed. Debian 12's exiftool is 12.57 and lacks that feature. Downloading the current exiftool onto the NAS was blocked by the tool permission I'm running under. It runs first in Phase 0 (§11) with a pinned, checksum-verified exiftool.

### 3.3 What the numbers mean

- **The disks are the bottleneck, not CPU or network.** Random photo reads top out at ~50 MB/s whether read on the NAS or by the Mac over NFS (55 MB/s). Pausing Synology Drive Server alone took the disks from ~70% busy at idle to ~10%.
- **HEIC must be hashed from its embedded thumbnail.** That's 25× faster on the NAS, with essentially identical hashes.
- **Downloads will likely outrun extraction.** Google CDN gives ~80–96 MB/s and extraction runs at ~50 MB/s. That's fine, because a part can extract while the next one downloads.
- **Free space isn't a concern.** Peak use is ~550 GB of zips plus ~550 GB extracted, against 6.0 TB free (6.25 TB after the old zips are deleted).

---

## 4. Dedupe: NAS vs Mac (the comparison you asked for)

### 4.1 Options measured

| Option | How it reads files | Measured read speed | CPU for perceptual stage | Mac must stay on? |
|---|---|---|---|---|
| **A. All on NAS** | Local disk | 28–50 MB/s photos, 177+ MB/s videos | JPEG 10.7/s, HEIC-thumb 44.6/s | No |
| B. Mac over **NFSv3** | NFS, 1 GbE | **55 MB/s** (still disk-bound) | JPEG 140/s, HEIC-thumb 430/s | Yes |
| C. Mac over **SSH** (tar/rsync) | SSH stream | 25 MB/s per stream (disk-bound; more streams ≈ NFS) | same as B | Yes |
| D. Mac over **SMB** | SMB3 | Not measured (you chose not to mount SMB). Expected ≤ NFS: same disk cap, and research shows SMB is no better for many small files from macOS | same as B | Yes |
| E. **Hybrid**: NAS hashes locally, Mac does perceptual hashing | NAS local for stages 1–3; Mac pulls only candidates | – | Mac speed on candidates only | Yes, only for the perceptual stage |
| F. Bulk-copy everything to the Mac's external drive, dedupe there | One full copy | ~55 MB/s → 1 TB ≈ 5+ h just to copy, and 1 TB won't fit in 719 GB free | Mac | Yes |

### 4.2 Time estimate for the dedupe pass

These volumes are estimates until the export size is known. Existing media is ~52 GB of images (~11.6k) and ~470 GB of video. Takeout is ~530–550 GB, assumed to have a similar mix (~60k images total).

| Stage | NAS-only (A) | Hybrid (E) |
|---|---|---|
| Inventory | ~2 min | ~2 min (on NAS) |
| Full-file hash + exiftool `ImageDataHash` (reads every byte once) | images ~110 GB ÷ 45 MB/s ≈ **40 min**; videos ~960 GB ÷ 177 MB/s ≈ **90 min** | same (must be local) |
| Perceptual hashing, worst case = every image not already matched (~40k JPEG + ~15k HEIC + ~5k other) | 40k ÷ 10.7 + 15k ÷ 44.6 + 5k ÷ 16 ≈ **~75 min** | transfer limited by disk (~45 MB/s, ~60 GB ≈ 22 min) + Mac CPU (~5 min) ≈ **~30 min** |
| **Total** | **~3.5 h** | **~2.5 h**, needs the Mac awake and an NFS export |

### 4.3 Recommendation: **A, everything on the NAS**

- **It saves ~1 hour at most.** Everything except perceptual hashing is bound by the NAS disks, so the Mac can only speed up that stage. That's about an hour in the worst case, on a one-time job.
- **It's hands-off.** Option A doesn't need the Mac awake, an NFS export, or a network mount that can drop mid-run. That fits your "as hands-off as possible" goal.
- **When to switch to the hybrid:** the program counts perceptual candidates before that stage. If the NAS-side estimate exceeds 4 hours (i.e. more than ~150k candidate images), the dashboard offers the Mac worker. The design keeps that stage behind a simple job interface, but I won't build the Mac worker unless the numbers call for it.
- **Never use SSHFS** (macFUSE on macOS 26 is unstable) **or SMB for bulk reads** (no faster than NFS here, with more tuning pitfalls).

---

## 5. Key constraints the design must respect

1. **DSM 7.1.1 is the ceiling.**
   - Only the legacy Docker package with compose v1 (file format ≤ 3.x).
   - Containers can't call DSM tools, so a small **host agent** does that (§6.4).
2. **Takeout limits (Google help page):**
   - Each part can be downloaded **at most 5 times**.
   - The export **expires in ~7 days**.
   - Google re-checks sign-in **when each download starts**. Reported windows range from ~10 minutes to ~1 hour to every download. 50 GB parts mean only ~12 download starts.
3. **Bot rules.** Use a normally launched, headed Chromium, a human sign-in, and CDP used only to navigate and watch downloads. No auto-typing credentials, no headless browser.
4. **Every part must arrive before metadata work.** A photo and its `.json` can be in different parts, so metadata is merged only after all parts are extracted.
5. **Renames across shares aren't instant.**
   - Every shared folder is its own Btrfs subvolume, and **reflink across shares failed** on this NAS (`cp --reflink`: Invalid argument).
   - Moving a file between shares is a full copy plus delete.
   - So **staging and quarantine live inside the same share as the files they hold**. Then moves are instant, and "undo" is a rename.
6. **Synology Photos 1.3.4 doesn't reliably notice files written by containers or SSH.** The program triggers a re-index at the end, and that helps us: nothing half-imported shows up early.
7. **The Atom AVR54 erratum and no backup.**
   - Every stage is checkpointed and idempotent, so a reboot mid-stage resumes rather than restarts.
   - Snapshots before every step that changes files.
   - The original zips are kept until the very end; they're the backup of the Takeout side.
8. **One disk is SMR.** Sequential writes measured fine (197 MB/s over 30 GB). Avoid heavy random-write bursts (e.g. thousands of small parallel writes); extraction writes files sequentially, one zip at a time.

---

## 6. Architecture

### 6.1 Install method and stack (your research question)

**Ways to run software on DSM 7.1.1:**

| Method | Verdict |
|---|---|
| Container Manager | ❌ Needs DSM 7.2+ |
| **Legacy Docker 20.10.3 + docker-compose 1.28.5** | ✅ **Chosen.** Already installed and verified. Survives DSM updates. Containers bring their own modern glibc, and Chromium works |
| Package Center / SynoCommunity Python 3.12 (native) | ⚠️ Fine for scripts, but no Chromium. Host glibc 2.26 blocks many modern wheels. Runs as a restricted package user |
| Custom .spk package | ❌ Unsigned packages can't run as root on DSM 7; too much effort for a one-time job |
| Entware / opkg | ⚠️ DSM updates wipe `/opt`; fragile |
| Static binaries + Task Scheduler | ✅ Used only for the tiny **host agent** |
| Custom systemd units | ❌ Unsupported; DSM updates may remove them |

**Stack:** Python 3.12 in Docker (Debian 13 "trixie" slim base, pinned by digest). Why Python, measured rather than assumed:

- **The heavy work runs in C either way.** JPEG/HEIC decode uses libjpeg-turbo and libheif via Pillow / pillow-heif. Inflate uses zlib. Hashing uses OpenSSL and xxHash. exiftool is Perl.
- **The bottleneck is disk.** ~50 MB/s random reads, which no language changes.
- **Go/Rust wouldn't help.** They would only cut RAM use (we have ~5 GB free) and make a single binary. Pure-Go JPEG decode is several times slower than libjpeg-turbo.
- **Python has the best libraries for every piece:** pillow-heif embedded thumbnails (the 25× HEIC win), imagehash, zipfile with per-member CRC, a CDP client, FastAPI, SQLite.

**Libraries:**

| Purpose | Library |
|---|---|
| Image decode | Pillow, pillow-heif |
| Perceptual hashing | imagehash |
| Full-file hashing | xxhash (xxh3-128) |
| Timezone from GPS | timezonefinder |
| Dashboard | FastAPI + Jinja + htmx (no frontend build step) |
| Browser control | `websockets` (direct CDP) |
| State | SQLite |
| Metadata | exiftool, pinned version (≥ 13.x) with a verified checksum, run in `-stay_open` batch mode |

### 6.2 Containers (one compose project, `restart: unless-stopped`)

| Container | Image | Exposed | Purpose |
|---|---|---|---|
| `takeout-browser` | `jlesage/chromium` (pinned digest) | **5800** noVNC: HTTPS + password, LAN + Tailscale only. **9222 CDP is never published**, internal network only | The Google browser. Persistent profile in `takeout-work/browser-profile` |
| `takeout-app` | our image | **8765** dashboard (password), LAN + Tailscale | Controller, workers and dashboard in one process |
| `ntfy` | `binwiederhier/ntfy` (pinned) | **8090**, access token, reachable over Tailscale | Push notifications to your phone |

Memory budget: browser ~0.5 GB, app ~0.5–1 GB (4 worker processes), ntfy ~30 MB. That's well inside the ~5.3 GB available. Each container gets a memory limit so the NAS's other apps stay safe.

### 6.3 Folders

```
/volume1/takeout-work/                 ← NEW shared folder (not indexed by Photos)
    zips/            final verified parts  (takeout-…-NNN.zip)
    zips/.incoming/  in-progress downloads
    browser-profile/ Chromium profile (holds your Google session; wiped at the end)
    state/           SQLite DB, logs, manifests, undo scripts
    thumbs/          small review thumbnails for the dedupe page
    agent/           host-agent queue + logs
<destination share>/<staging folder>   ← extraction + metadata work (same share as destination = instant moves)
<each share>/<quarantine folder>       ← dedupe losers (same share as where they were = instant moves)
```

- **Personal Space destination:**
  - staging: `/volume1/homes/nasuser/.takeout-staging`
  - quarantine: `/volume1/homes/nasuser/takeout-quarantine`
  - Both sit outside `Photos/`, so they're never indexed.
- **Shared Space destination:** staging and quarantine must sit inside `/volume1/photo` in a folder Synology Photos ignores. **Which folder names it ignores is Phase 0 test 0.4.** Fallback if no folder name is ignored:
  - stage in `takeout-work` and copy into `/photo` (~1.5 h extra)
  - put quarantine in a **separate `takeout-quarantine` share, reached by copy + delete** (slower but safe, and never indexed)

### 6.4 Host agent

The program in Docker can't run DSM tools such as snapshots, notifications, package stop/start or re-index. So a ~100-line shell script runs as root from **DSM Task Scheduler** (a "Boot-up" trigger, plus a 5-minute watchdog):

- It watches `takeout-work/agent/queue/` for JSON requests.
- It runs **only allow-listed actions**:

  | Action | What it does |
  |---|---|
  | `snapshot.create` / `snapshot.delete` | For `photo` / `homes` (Snapshot Replication API) |
  | `notify.dsm` | `synodsmnotify` |
  | `pkg.stop` / `pkg.start` | **Only** `SynologyDrive` and `CloudSync` |
  | `index.pause` / `index.resume` | Indexing Service conversion |
  | `photos.reindex` | If Phase 0 finds a working API; otherwise the dashboard shows you the one-click location |

- It writes the result back.
- Anything not on the allow-list is rejected and logged.

---

## 7. Pipeline, stage by stage

The whole run is a state machine stored in SQLite. Each stage is **idempotent**: re-running it after a crash or reboot picks up where it stopped. The dashboard shows every stage with progress, ETA and any problems.

### Stage 0: Pre-flight (automatic checks; it won't start until they pass)

- Docker, compose and host agent responding; free space ≥ 2.2 × the expected export size.
- `takeout-work` share exists; destination and layout chosen in the UI; Snapshot Replication installed.
- ntfy test notification received (you tap "got it" on the dashboard).
- Export created date recorded, so expiry is tracked.

### Stage 1: Sign in

1. The dashboard shows a button **"Open Google browser"** (the noVNC page).
2. You sign in at takeout.google.com and open **Manage exports**.
3. The program reads the page, finds every `/takeout/download` link, sorts the parts by index `i`, and saves the export ID `j`, part count, part names and the creation date.

### Stage 2: Download (strictly one part at a time)

For each part:

1. Set Chromium's download folder to `zips/.incoming` with download events on (CDP `Browser.setDownloadBehavior`), then open the part's link.
2. **Sign-in check.** If no download starts within 20 s and the page is `accounts.google.com`, `/signin/` or `/challenge/`:
   - status becomes **AUTH_REQUIRED**
   - **push notification** with a link to the browser page
   - DSM desktop notification
   - reminders at 15 min / 1 h / 4 h, more urgent as the 7-day expiry gets closer
   - it watches every 5 s for you to finish, then continues automatically
3. **Progress watchdog.** It follows CDP `downloadProgress` events. A stall timer resets on every progress event (no fixed timeout). If nothing moves for 10 min, it's treated as an interruption.
4. **Attempt ledger.** Every download start is recorded per part. Google allows 5.
   - The program starts a part **at most 3 times on its own**, keeping 2 attempts in reserve.
   - It then stops and asks you.
   - It never sends probing or speculative requests.
5. **Interruption recovery.** Validated in Phase 0 test 0.2; the cheapest working method becomes the default.
   - (a) Resume Chrome's own partial download.
   - (b) Right after a fresh sign-in, read the browser's cookies (CDP `Network.getCookies` for the download host) and resume with `curl --continue-at -`. A **206** with a matching `Content-Range` is required; any HTML response or 401/403 is treated as AUTH_REQUIRED, never as data.
6. **On completion:**
   - size == `totalBytes`
   - starts with zip magic `PK\x03\x04`
   - **full CRC test** of every member (~80 MB/s → ~10 min per 50 GB)
   - only then is it renamed into `zips/` and marked **VERIFIED**
   - A part failing CRC is redownloaded (counts against the attempt cap).
7. **Expiry guard.** ETA = remaining bytes ÷ measured speed + expected sign-in waits, compared with export-created + 7 days. It warns early.
8. **Pacing.** The next part starts as soon as the previous one is VERIFIED. That matches your "one at a time" requirement. Extraction of part N runs while part N+1 downloads.

### Stage 3: Extract (each verified part, as soon as it's ready)

- **Extract into a single merged staging tree.** Parts share folder names like `Photos from 2019`.
- **Untrusted-archive safety:**
  - reject absolute paths, `..`, symlinks and device entries (zip-slip)
  - normalise Unicode file names
  - cap total extracted size per part
- **Every member is recorded** (part, path, size, CRC) in SQLite. If the same path appears in two parts with different content, both are kept (suffix `~partNNN`) and logged.
- **Space guard.** If free space drops below a 100 GB floor, delete the **oldest VERIFIED and fully extracted** zip and notify you (your rule). With 6 TB free this shouldn't happen.

### Stage 4: Metadata merge (once ALL parts are extracted)

1. **Inventory** media files and `.json` sidecars.
2. **Match each sidecar to its media file.** A tested matcher handles every known Takeout quirk:
   - `name.ext.supplemental-metadata.json` and the old `name.ext.json`
   - **truncated** sidecar names (46/47/51-character cutoffs: `.supplemental-me.json`, `.supplementa.json`…)
   - `(n)` counters placed after the suffix (`IMG(1).jpg` ↔ `IMG.jpg.supplemental-metada(1).json`)
   - `-edited` files using the original's sidecar, including localised suffixes (`-bearbeitet`, `-modifié`, `-editado`, `-modificato`, …)
   - Live/Motion photo video halves sharing the still's sidecar

   Files with no match are **still imported**. Their date comes from EXIF, then the filename pattern, then the file time. They're listed on the dashboard.
3. **Edited-only rule.** If `X-edited.jpg` exists, the original `X.jpg` is not imported. If the edited file lacks date or GPS, those are copied from the original or its sidecar.
4. **Album folders.** These hold copies of files already in `Photos from YYYY`. Copies are found by content hash and dropped. Files that exist *only* in an album folder (e.g. from shared albums) are imported once.
5. **Write metadata, filling only fields that are missing.** exiftool runs as 4 stay-open processes.
   - **Photos:**
     - `DateTimeOriginal`, `CreateDate`, `OffsetTimeOriginal`
     - GPS (only if the sidecar has non-zero coordinates and the file has none)
     - description (`ImageDescription`, `XMP-dc:Description`, `IPTC:Caption-Abstract`)
   - **Videos:** `QuickTime:CreateDate` (stored as UTC, per the QuickTime spec), `Keys:CreationDate` with time zone, GPS.
   - **Time zone.** Google stores UTC only. If GPS exists, the local time zone at that location is used (timezonefinder). Otherwise the default is `America/Chicago` (the NAS's zone), changeable in settings.
   - **File times.** The file's modified time is set to the capture time, which Synology Photos falls back on for PNG/GIF.
   - **Formats exiftool can't write** (e.g. some AVI/MKV/BMP) are left unchanged except for the file time, and logged.
   - **No `_original` backup copies** are kept, since the verified zips are the backup.
6. **Live/Motion photos.** The still and its video keep the same base name in the same folder.

### Stage 5: Place into Synology Photos

1. Snapshot the destination share (host agent) and **pause Photos indexing / conversion**.
2. Move files from staging into the destination using the layout you chose, e.g. `Takeout/2019/07/IMG_1234.HEIC`.
   - On a name collision with different content, add a short suffix.
   - Identical content is left for dedupe.
3. Moves within the same share are instant renames. Every move is logged, and an undo script is generated.

### Stage 6: Dedupe (after placement)

Done after placement, as you asked. Scope is `/volume1/photo` plus the imported files (if Personal Space was chosen). It excludes `@eaDir`, `#recycle`, `#snapshot`, quarantine, staging and non-media files.

1. **Pause Synology Drive Server and Cloud Sync** (host agent) and take a **snapshot**.
2. **Inventory:** path, size, modified time and origin (`existing` vs `takeout`).
3. **One read per file, 4 workers:**
   - xxh3-128 full-file hash
   - then exiftool (warm cache) for `ImageDataHash` (MD5 over image/video data only, ignoring metadata), width × height, orientation, dates, Make/Model, GPS, tag count, `ContentIdentifier` (Live Photo pairing)
4. **Group types (a) and (b).**
   - (a) groups = identical full-file hash.
   - (b) groups = identical `ImageDataHash`. This catches the expected case: Google's copy of your phone photo after exiftool added date or GPS.
   - **Videos:** a full-file or `ImageDataHash` match counts as "exact". The video and audio data are byte-identical, so this is still exact-match only.
5. **Type (c), only for images not already grouped.** Find candidates by capture time (±2 s) and camera; images without a date go through an all-pairs check with a stricter threshold.
   - **JPEG:** DCT draft decode → pHash.
   - **HEIC:** **embedded thumbnail** → pHash.
   - **RAW:** embedded preview → pHash.
   - **PNG/TIFF/GIF:** full decode.
   - EXIF orientation is applied before hashing.
   - A match needs all three: **pHash ≤ T** (T is calibrated on your photos in Phase 0, starting at 4), same block, **and** a 64×64 grayscale mean-difference check. That keeps burst shots out.
6. **Pick the keeper:** Resolution > existing NAS copy > more metadata (tag count, has date, has GPS) > original format (RAW/HEIC over a JPEG copy). Ties go to the oldest modified time.
7. **Quarantine:**
   - Losers move to the quarantine folder **inside their own share**, keeping their relative path.
   - Live/Motion pairs move together.
   - The manifest and an undo script are written.
   - `groups.json` is saved for the review page.
8. Resume Synology Drive Server and Cloud Sync.

### Stage 7: Review (you)

**The dashboard review page shows:**
- each group side by side: thumbnail, size, resolution, format, date, path and origin
- the match type (a/b/c) and the hash distance
- **why** the keeper won

**Bulk actions:**
- "Approve all exact (a)"
- "Approve all same-pixel (b)"
- type (c) is approved per group, or after you've paged through it

**Per-group actions:** swap the keeper, or "not a duplicate" (restores it).

**"Delete approved"** permanently removes approved quarantine files. It's only allowed after the snapshot exists and you've confirmed.

### Stage 8: Finish

1. Resume indexing and trigger the Synology Photos **re-index** (host agent, or the dashboard shows you the button to click).
2. Final report: parts, files imported, sidecar match rate, metadata written, duplicates by type, space reclaimed, problems.
3. **With your approval:**
   - delete the Takeout zips
   - delete the snapshots
   - delete `browser-profile` (signs the NAS out of Google)
4. **Your to-do list appears on the dashboard and in a push notification** (§14).

---

## 8. Failure handling

| Failure | Detection | Response |
|---|---|---|
| Google wants you to sign in again | Redirect to an accounts/challenge page; no download within 20 s | AUTH_REQUIRED + push with link; resumes automatically after you sign in |
| Login page saved as `.zip` | Content type or magic bytes | Discard, AUTH_REQUIRED |
| 5-download limit getting close | Attempt ledger | Stop at 3 automatic tries; ask you. If exhausted: instructions to request a new export (the program can merge parts from two exports by name) |
| Export about to expire | ETA vs created + 7 days | Escalating notifications |
| Stalled or dropped download | Stall timer | Recovery path (§7, stage 2 step 5) |
| Corrupt part | CRC test | Redownload (counts against the attempt cap) |
| Chromium crash / out of memory / stale profile lock | Container health + CDP ping | Restart container, clear `Singleton*` lock files, continue |
| Takeout page layout changes | Link scraping finds 0 links | Fall back to building part URLs by index `i` from a captured link; notify |
| NAS reboot or power loss mid-stage | Stage state in SQLite | Resume from the last checkpoint on boot |
| Disk nearly full | Free-space floor | Delete oldest verified+extracted zip (your rule), notify |
| Zip-slip / bad names | Path validation | Skip the entry, log |
| Sidecar with no match | Matcher | Import anyway with fallback date; listed |
| exiftool write failure | exiftool status | Leave file unchanged, log, continue |
| Host agent not responding | Heartbeat file | Dashboard warning; snapshot-dependent steps refuse to run |
| Synology Drive / Cloud Sync didn't restart | Status check | Retry, then notify |

---

## 9. Dashboard (`http://my-nas:8765`, LAN + Tailscale, password)

- **Status:** current stage, per-part status (attempts used x/5, bytes, speed, verified), ETA vs expiry, free space, CPU/RAM.
- **Actions:** open the Google browser, pause/resume, retry part, choose destination and layout (asked once, before Stage 5).
- **Review:** the dedupe review page (Stage 7).
- **Logs** and the **final report**.

## 10. Notifications (ntfy push + DSM desktop)

| Event | Push |
|---|---|
| Sign-in needed | 🔴 high priority, link to the browser page |
| Part downloaded + verified | 🟢 low priority |
| All parts done / metadata done / placement done | 🟢 |
| Dedupe review ready | 🟡 link to the review page |
| Errors (attempt cap, expiry risk, disk space, agent down) | 🔴 |
| Finished, with your to-do list | 🟢 |

---

## 11. Build phases

### Phase 0: Verification spikes on your NAS (before writing the real program)

Each test has a pass/fail result, and each result changes a specific part of the design.

| # | Test | Pass means | If it fails |
|---|---|---|---|
| 0.1 | Sign in through noVNC; read Manage-exports links; download part 1 via CDP | Design as written (uses 1 of part 1's 5 attempts) | Fall back to Playwright `connectOverCDP`, or manual click with the program watching the download folder |
| 0.2 | Interrupt part 1 at ~1 GB; resume via (a) Chrome, (b) curl Range with CDP cookies | Use the cheapest working method (≤ 2 more attempts on part 1) | Restart-from-zero policy; attempt cap still protects you |
| 0.3 | Log how often Google asks to sign in again during 0.1–0.2 | Calibrates notification timing | – |
| 0.4 | Put a test image in candidate folders inside `/photo` (`#takeout-quarantine`, `@takeout-staging`, `.takeout-staging`) and re-index | Pick the ignored name | Use the separate-share fallback (§6.3) |
| 0.5 | Snapshot Replication: create, list, restore one file, delete a snapshot of `photo` through the host agent | Snapshots enabled | Plain `btrfs subvolume snapshot -r` as fallback, or ask you |
| 0.6 | Pinned exiftool ≥ 13.x: `ImageDataHash` speed on your sample (images + videos, 1 vs 4 processes) | Plug into the estimates | – |
| 0.7 | pHash threshold: your sample re-saved at JPEG q70–95, resized 50/25%, HEIC→JPG (sips on the Mac), vs real burst sequences | Pick the largest threshold with zero false matches | Lower threshold; more groups go to manual review |
| 0.8 | How Synology Photos 1.3.4 shows a HEIC + MOV Live Photo pair placed by file copy | Document the behaviour | Note in the report |
| 0.9 | Synology Photos re-index API from the host agent | Automatic re-index | Dashboard tells you where to click |

### Phase 1: Skeleton
- Repository and compose stack (3 containers).
- SQLite schema and state machine, logging, settings.
- Host agent with allow-list, plus its Task Scheduler entries.
- ntfy wired up, dashboard shell.

### Phase 2: Downloader
- CDP client, link discovery, attempt ledger.
- Sign-in detection, progress watchdog.
- Verify/CRC, expiry guard, recovery path.

### Phase 3: Extractor
- Safe extraction, member manifest, space guard.

### Phase 4: Metadata + placement
- Sidecar matcher with a **fixture test suite** covering every quirk in §7 stage 4.
- Edited-only rule, album handling, exiftool writer, time zones, Live-pair handling.
- Layout engine, undo scripts.

### Phase 5: Dedupe + review
- Hash/exif pass, grouping, perceptual stage, keeper rules.
- Quarantine + undo, review UI, delete-approved flow.

### Phase 6: Rehearsal
1. **Run it on part 1 only, in copy mode, into a test folder** (your library untouched).
2. You check the results in Synology Photos.
3. Then the real run.

### Phase 7: Real run, handover, cleanup (§14)

**Testing throughout:**
- unit tests for the matcher, path safety, keeper selection and time zones
- an integration test with a synthetic Takeout zip built from your sample
- a dedupe **report-only mode** before any move

---

## 12. Time estimate for the real run (machine time)

| Step | Estimate | Assumes |
|---|---|---|
| Download ~550 GB | **~2–3 h** at 50–90 MB/s; **up to ~8 h** if Takeout serves slower than the CDN test | Plus however long you take to answer sign-in prompts |
| CRC verify | ~10 min per part, overlapped with the next download | |
| Extract | ~3 h at 50 MB/s, mostly overlapped with downloads | |
| Metadata merge | ~1 h (only fills missing fields) | exiftool speed to be measured in 0.6 |
| Placement | Minutes (renames) or ~1.5 h (copy fallback for Shared Space) | 0.4 result |
| Dedupe | **~3.5 h** (§4.2) | Drive / Cloud Sync paused |
| **Total** | **~10–14 h unattended**, plus your sign-ins and review | |

---

## 13. Before the first run (your actions)

1. **Delete the old Oct-2025 Takeout zips** (you chose "delete now"; I was blocked from doing it). Either:
   - **File Station:** go to `photo` → delete `google_photos_backup`. It goes to the Recycle Bin; empty that to free the space. Or
   - **SSH:** `sudo rm -rf /volume1/photo/google_photos_backup` (frees ~255 GB immediately).

   It contains only the 128 zips, a `.DS_Store` and a thumbnail folder.
2. Also consider a hidden 8.4 GB partial video file left in the photo share by an interrupted copy. Dedupe ignores it; delete it if the complete video exists elsewhere.
3. When the 50 GB export email arrives, tell me the part count and total size.
4. Install **Snapshot Replication** from Package Center (or let me do it from the command line).
5. Create the `takeout-work` shared folder (or let me do it).
6. Install the **ntfy** app on your phone (iOS/Android); subscribe once the server is up.

## 14. After the run (cleanup checklist; the program reminds you)

- [ ] **Re-enable Google 2-Step Verification** (you turned it off for this)
- [ ] Remove my sudo rule: `sudo cp /etc/sudoers.bak-takeout /etc/sudoers` (restores the original)
- [ ] Remove my SSH key from `~/.ssh/authorized_keys` on the NAS (line ending `claude-takeout-project`), if you want
- [ ] Delete `takeout-work/browser-profile` (Google session **and saved Google password** on the NAS) and sign the NAS browser out at myaccount.google.com → Security → Your devices
- [ ] Start the paused packages again: `synopkg start <torrent-client>`, `synopkg start SynologyDrive`, `synopkg start CloudSync`. the torrent client was paused 2026-12-02 for the downloads and restarted 2026-12-04; all three were paused 2026-12-04 01:10 for the import work at your request
- [ ] Remove the download speed cap: `tc qdisc del dev <browser link> root` (gone anyway if the browser container restarts)
- [ ] Delete `takeout-work/secrets/google-password` (the program's copy of your Google password)
- [ ] Delete every `takeout-work` snapshot taken while the password was saved (from 2026-12-02 on); they contain a copy of the browser profile
- [ ] Optional: change your Google password, since a copy sat on the NAS in Chromium's weakly protected store
- [ ] Delete Takeout zips and snapshots once you're happy (the dashboard asks)
- [ ] Optional: stop/remove the stack (`docker-compose down`), or keep the dashboard for the report
- [ ] Optional: tidy the ~14.5k loose files at the top of `/volume1/photo`. Out of scope for now; say if you want it added

## 15. Changes I made to the NAS during planning (all reverted except where noted)

| Change | State |
|---|---|
| Fixed SSH home: moved `/var/services/homes` (a stray real folder) to `homes.broken-20261202`, linked it to `/volume1/homes`. You created `homes/nasuser` | **Kept** (this is the fix). The old folder can be deleted after a reboot confirms everything is fine |
| SSH key `nas_takeout_ed25519` authorised | Kept for the build |
| Passwordless sudo line appended to `/etc/sudoers` (backup at `/etc/sudoers.bak-takeout`) | Kept for the build; remove per §14 |
| NFS service enabled + read-only export of `photo` to this Mac | **Reverted** (NFS off, read size restored to 8192, export removed) |
| Cloud Sync + Synology Drive Server stopped for benchmarks | **Restarted**, both running |
| Chromium password manager turned on (policy edited in place and reloaded, no restart) | Kept for the downloads; the profile is deleted per §14 |
| Docker images `python:3.12-slim-bookworm`, `takeout-bench`, `jlesage/chromium` pulled | Kept (≈1.5 GB); `jlesage/chromium` will be used |
| `~/takeout-bench` (sample lists + bench scripts, ~1 MB) | Kept for Phase 0 |
| Test files (30 GB write test, 3 GB test zip, Chromium test profile) | **Deleted** |

## 16. Still unknown (each answered in Phase 0 or by the export email)

- Exact export size and part count.
- Real Takeout download speed, versus the 96 MB/s CDN test.
- How often Google asks you to sign in again.
- Whether a resumed download counts as one of the 5 attempts.
- `ImageDataHash` speed.
- Which folder names Synology Photos 1.3.4 ignores.
- The re-index API.
- How Live Photo pairs display.

---

## 17. Phase 0 results so far (2026-12-02, NAS time)

| # | Result |
|---|---|
| 0.1 download via CDP | ✅ **Part 1, 42.5 GB, in 20.5 min (34.6 MB/s)** through the signed-in NAS browser. `Browser.setDownloadBehavior` + `downloadProgress` events work on Chrome 158 |
| Google's counter | ✅ The export page shows **"Number of times already downloaded: N" per zip**. After part 1 it read **1**. Sign-in redirects (5 blocked starts on part 2) left part 2 at **0**, so only real downloads count. The downloader now treats this counter as the source of truth |
| 0.3 sign-in frequency | Google asked for a sign-in when part 2 started, **~35 min after the first sign-in**. Expect roughly **one sign-in per part** at 50 GB parts |
| Verification | ✅ Full CRC of part 1 (17,575 files) passed. It's disk-bound at ~107 MB/s (~7 min/part) and now runs **in the background while the next part downloads** |
| Browser-level sign-in | ❌ "Sign in to Chromium" (sync) hangs on a blank page in open-source Chromium. Disabled by policy (`BrowserSignin=0`); website sign-in works |
| ntfy | ✅ Received on your phone |
| Host agent | ✅ Root-only at `/volume1/@takeout-agent`, DSM boot-up task registered, allow-list tested (`rm -rf /` refused) |
| Snapshots | ✅ Create/delete via `SYNO.Core.Share.Snapshot` tested on `takeout-work` |
| DSM desktop notifications | ❌ `synodsmnotify` on DSM 7.1 accepts only built-in i18n keys; dropped (ntfy covers it) |

**What part 1 contains (file listing only, nothing extracted):**
- 17,575 files.
- Media: jpg 3,045, heic 2,886, mp4 2,743, png 487, mov 401, jpeg 231, **Pixel `.MP` 194**, nef 114, arw 112, gif 11, **`.FULLSIZERENDER` 9** (Apple edit renders), webp 2. Plus 7,339 `.json`.
- Sidecars:
  - all new-style `*.supplemental-metadata.json`
  - **1,145 carry `(n)` counters** after the suffix (`…supplemental-metadata(3).json`)
  - names ≥ 46 characters were **not** truncated in this export
- Only **3 `-edited`** files.
- Folders: **14,730 files are in `Photos from YYYY`**, the rest in a shared/partner album.
- 1,803 base names appear more than once, e.g. Live Photo HEIC+MOV pairs and Pixel `.MP`/`.MP.jpg` pairs.

## 18. Download interruptions on 2026-12-02 (what happened and what changed)

- **Symptom:** part 5 failed 3 times ("Failed - Network error" in Chromium), each fresh start used one of Google's 5 downloads (part 5 is at 3/5).
- **Not the internet or Google:** 0% packet loss to router and internet over 60 s; Google's CDN gave 80-100 MB/s.
- **Cause: the SMR disk.** After ~165 GB of writes, sdd (Seagate ST4000DM004, SMR) sat at 99% busy doing ~8 operations/s while reorganising its shingled tracks. 4 KB synced writes took median 190-490 ms, worst 8.8-14 s. Chromium stops reading when it can't write, and Google drops the stalled connection. A torrent client (~62 MB/s of reads) was adding load. SMART is clean on all four disks; this is SMR behaviour, not a failing disk.
- **Changes:**
  - **the torrent client paused** (`synopkg stop <torrent-client>`) with your OK. **Start it again when downloads finish.**
  - **Resume instead of restart.** Chromium keeps the partial file and its Resume continues with a Range request. **Tested: resuming did not change Google's counter (stayed 3).** The downloader now clicks Resume in chrome://downloads (after waiting for the busiest disk to drop below 85% busy), tracks progress from the file size, and only starts fresh after 5 resumes in a row make no progress. Partial files are kept across program restarts.
  - **Download rate capped at ~11 MB/s** with `tc` (htb 120 Mbit + sfq) on the browser container's host link (`docker1ec0301`), so the SMR disk keeps up. This is lost if the browser container restarts; re-apply or remove at cleanup (`tc qdisc del dev <link> root`).
  - Part 5 may use all 5 of Google's downloads (`MAX_GOOGLE_COUNT_OVERRIDES=5:5`, your call).
  - "Download again part N" links are recognised; repeated failures alert once, then at 4/10/30 failures.


## 19. Phase 0 results, part 2 (2026-12-04, NAS time)

| # | Result | Design change |
|---|---|---|
| 0.4 ignored folders | ❌ **None.** Synology Photos indexed test images within ~10 s in `#takeout-quarantine`, `@takeout-staging`, `.takeout-staging`, a normal folder, and a `root:root 700` folder with ACLs removed. It also notices files written over SSH/containers (§5.6 was too pessimistic) | Extract and fix metadata in `takeout-work/staging`; **copy** finished files into `/volume1/photo/Google Photos/YYYY/MM/`. Quarantine lives in `takeout-work/quarantine` (copy + delete from `/photo`) |
| 0.5 snapshots | ✅ Host agent `snapshot.create` on `photo` took 18 s; a deleted test file came back from `/volume1/@sharesnap/photo/<GMT…>/` with matching MD5; `snapshot.delete` worked | Restore with plain `cp` (not `cp -a`) so the file inherits the share's ACLs |
| 0.6 exiftool `ImageDataHash` | exiftool 13.65 (SHA-256 verified). Images (890, 3.1 GB, cold cache): **1.7 files/s with 1 process, 4.5 files/s with 4** (16 MB/s, CPU-bound). Videos (30, 9.9 GB): 67 / 90 MB/s | Too slow to run on ~106k images (~6.5 h). Run it **only on candidate groups** (same dimensions + pHash distance 0) to confirm "same pixels, different metadata" |
| 0.8 Live Photos | ✅ Synology Photos 1.3.4 already pairs 4,509 Live Photos (`live_additional`, keyed by Apple's ContentIdentifier; HEIC/JPG is the main unit, MOV the secondary) | Place each still + MOV in the **same folder with the same base name**, folder chosen from the still's date; rename both together on a name clash |
| 0.9 re-index | ✅ `synofoto-bin-index-tool -t basic -i <folder>` indexes one folder; `-t basic_reindex` re-checks existence (5 min 22 s for all of `/photo`). Status: `synofoto-bin-check-index-status` | The host agent runs it on `Google Photos/` after placement; nothing for you to click |

| 0.7 pHash threshold | 180 library images (120 JPG + 60 HEIC) re-saved at q95/85/70, resized 50%/25%, HEIC→JPEG: **every copy within 64-bit distance ≤ 2 and 256-bit ≤ 6**. 400 consecutive shots ≤ 10 s apart from the Takeout zips (different photos): **57/400 also within 64-bit ≤ 2; 12/400 within 256-bit ≤ 8**, some bursts at 256-bit 4. Unrelated photos: 0/2000 at 64-bit ≤ 2 | **No threshold separates burst shots from true copies.** Perceptual matches are never moved automatically: they go to the review page side by side, and you decide. Only byte-identical files and same-pixel files (`ImageDataHash`) are quarantined automatically. Candidate rule: 64-bit ≤ 2 **and** 256-bit ≤ 6 (catches 100% of the copies tested) |

**Takeout inventory (all 16 zips, from the zip directories):** 233,001 files: 101,184 `.json`; ~94k images (jpg 50,186, heic 31,174, png 6,468, arw 2,242, jpeg 1,340, nef 1,249, `.MP` 1,141, gif 256, other); ~37.6k videos (mp4 31,191 = 295 GB, mov 6,250 = 203 GB, mkv/avi/mpeg/other ~26 GB). 600 `-edited` files. With the existing library that is **~106k images**, not the ~60k assumed in §4.2, so:
- full-file hashes only for files whose **size matches another file's** (most videos are unique by size, which saves most of ~1.3 TB of reads);
- pHash for all images: ~52k JPEG ÷ 10.7/s + ~34k HEIC ÷ 44.6/s + ~10k other ÷ 16/s ≈ **1 h 45 min**.

**Disk load (2026-12-04):** sdd (SMR) ran at 100% busy while the other three disks were ~40% for the same work. Synology Drive's `syno-cloud-clientd` read ~14 MB/s nonstop. With your OK, Synology Drive, Cloud Sync and the torrent client are paused until the import is done (§14). A backup from another computer was writing over SMB and was left alone.

**Leftover:** an empty folder record `/.takeout-staging` stays in Synology Photos' database after the test (no files; `basic_reindex` didn't clear it). Left as is rather than editing Photos' database by hand.

## 20. Import pipeline as built (2026-12-04)

Order changed from §7 by your decisions (dedupe before placement) and Phase 0 (no hidden folders in `/photo`):

| Stage | Module | Writes | Result so far |
|---|---|---|---|
| Index zips + sidecars (no extraction) | `inventory.py` | `state/import.db` | 233,001 members, 101,152 sidecars, 0 unsafe entries, 6 min |
| Plan | `plan.py`, `sidecars.py` | `item` table | 105,153 files to import (73,826 images, 31,293 videos, 34 extensionless), 582 GB; 471 edited originals + 7 trashed skipped; 22,624 Live pairs; sidecar match 122,899/122,902 |
| Extract | `extract.py` | `takeout-work/staging` | ~45–70 MB/s, one zip at a time |
| Read metadata | `probe.py` | `probe` table | 42 files/s (exiftool stay-open ×4) |
| Fingerprints | `phash.py` | `phash` table | test 0.7 method |
| Duplicates | `dedupe.py` | `dup_group`, `dup_member`, `decision` | exact / same pixels / Live motion automatic; look-alikes to review |
| Write metadata | `metadata.py` | staged files only | fills missing date (tz from GPS via timezonefinder, else America/Chicago), GPS, description, Rating 5, `archived` |
| **Place (waits for your OK)** | `place.py` | `/volume1/photo/Google Photos/YYYY/MM`, `takeout-work/quarantine` | snapshot first, Synology Photos paused during the copy, undo script |
| People mapping (after Synology face recognition) | to build | via Synology Photos API | proposals on the review page |

Runner: container `takeout-pipeline` (`python -m takeout.pipeline`, restart on-failure ×5), stops before placement and notifies.
Dashboard: container `takeout-dashboard`, `https://<NAS>:8765`, self-signed cert, password in `secrets/app.env` (sent once via ntfy).
Host agent additions: `pkg.stop/start SynologyPhotos`, `photos.index` (only `/volume1/photo/Google Photos…`), `photos.status` (reads the index queue count). Previous agent saved as `takeout-agent.sh.bak-20261204`.
