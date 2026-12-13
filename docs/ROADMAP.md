# Roadmap: from one migration to a one-click app

This is the working plan for turning this project into something anyone can download from GitHub and
use, including people who have never heard of Docker, SSH or a NAS. It's written in phases so that
work can stop and restart without losing track. Tick the boxes as things get done.

It builds on two older documents and doesn't repeat them:
- [`GENERALIZATION_PLAN.md`](GENERALIZATION_PLAN.md) has the measured facts about Google Takeout,
  sidecars, duplicates and storage hardware. It's still correct; read it for the "why".
- [`../PLAN.md`](../PLAN.md) is the full case study of the first real migration.

Where this roadmap and the generalization plan disagree, **this roadmap wins**. The main change:
the primary product is now a **desktop app** with a one-click download, not a Docker image, and a
NAS becomes optional.

---

## The goal in one paragraph

Someone goes to the GitHub page and clicks one big "Download for Mac" or "Download for Windows"
button. They open the app, and it walks them through everything in plain language:
1. ask Google for their photos
2. choose where the downloads and the finished photos should go: any folder, external drive or
   network share
3. wait, with the app showing progress and time left
4. optionally look over possible duplicates
5. finish

Nothing they already own is changed or deleted unless they say so. Every preference the first user
had hard-coded becomes a setting with a safe default.

## Who we're building for

- **"Grandma":** has a computer and maybe an external drive. Doesn't know what a zip file is. Needs
  one action per step, plain words, big buttons, and a clear answer to "is it working?" and "is it
  done?".
- **Someone using a screen reader:** every screen must work with VoiceOver and NVDA, from the
  keyboard alone, with no step that depends on the clipboard or on seeing an image.
- **The NAS owner:** wants it running on a Synology, Unraid or TrueNAS box overnight, and maybe a
  photo app like Immich or Synology Photos pointed at the result. Served by a Docker edition of the
  same core.

---

## Lessons from the first migration that this plan acts on

Each lesson below points to the phase that handles it.

**Getting the export**
- The current README tells people to **turn off Google 2-Step Verification** so automatic sign-in
  can type a password. That's unacceptable for a general tool. The default must be that the user
  downloads in their own browser and nothing about their Google account changes. → Phase 5
- A 582 GB library arrived as **~720 GB of zips** (16 × 50 GB). Unzipping everything before
  processing needs about 2.2 × the export size in free space. Processing one part at a time, and
  offering to delete each zip once it's fully handled, brings that down to one part plus the
  finished library. → Phase 2

**Placing the files**
- **Two different photos once got the same destination name** (same folder and file stem, for
  example two different shots both called `IMG_1234` in one folder, with different extensions), so 1,307 files were
  silently skipped. The fix:
  - split such groups
  - refuse to overwrite a destination that has different contents
  - check the final count against the plan after every placement

  → Phase 3
- **A better copy that's already in one of the user's own folders** must not be copied again into
  the new folder. → Phase 3 (already fixed in `dedupe.py`, needs tests)
- **"Database is locked" lost a review choice** the user had made. Every saved choice must be
  confirmed on screen, and the database must wait and retry instead of failing. → Phase 3

**The user's preferences**
- **The user's own folders had to be protected by name** (`KEEP_FOLDERS`), and the user's folder
  names ended up as defaults in public code. For everyone else the safe default is simpler: never
  move or quarantine anything in the existing library unless the user turns that on. → Phase 1

**Running for days**
- **Long runs outlive the computer's uptime:** the Mac rebooted mid-project. The app must keep the
  computer awake while working, and pick up where it left off after a restart. → Phase 4
- **The progress page is what users actually look at.** It went missing twice: a port binding was
  lost on Synology's Docker, and placement had no progress view. Progress must cover every stage,
  in bytes and files with time left, and must never depend on a fragile deployment step. → Phases 4
  and 6

**Photo apps on slow hardware**
- On a 4-core Atom NAS, **Synology Photos and Immich each needed days** for 78k–105k items.
- **Immich converting iPhone HDR videos** took 15+ minutes each until conversion was switched off.
- Offloading Immich's face and search work to a laptop made those steps keep pace.

These are settings and advice the app should give, not code to copy. → Phase 7

**Accessibility**
- The review page was built for and tested with a screen reader: headings per group, labelled
  controls, a native dialog for previews, spoken results. That standard carries over to every new
  screen. → Phase 6

---

## Decisions to make before Phase 4

My recommendation is listed first in each.

1. **App shell.**
   - **Recommended: Tauri v2**, with the Python core shipped as a bundled "sidecar" program
     (built with PyInstaller). It gives a small download, a real app window and icon, an updater,
     and installers for Mac, Windows and Linux from GitHub Actions.
   - Alternatives:
     - Electron (simpler web tooling, but a 150 MB+ download)
     - a plain Python program that opens the browser at a local address (easiest to build, but it
       looks and feels like a web page, and "is it still running?" is confusing for grandma)
   - The existing Next.js dashboard becomes the app's interface with little change.
2. **Code signing.**
   - **Recommended: sign and notarize.** An unsigned Mac app is blocked by Gatekeeper, and getting
     past that takes steps grandma can't follow.
   - Mac: the Apple Developer Program costs $99 a year.
   - Windows: Azure Trusted Signing costs about $10 a month. Unsigned, Windows shows a SmartScreen
     warning that can be clicked through but scares people.
3. **Platforms for version 1.**
   - **Recommended: Mac (Apple silicon and Intel) and Windows**, a Linux AppImage on a best-effort
     basis, and the Docker image for NAS boxes.
4. **App name.**
   - "Google Photos Takeout Exporter" is accurate but long, and it uses Google's trademark in a way
     that may need care.
   - Pick a short, friendly name before making installers and icons.

---

## Phase 1: Every preference becomes a setting

**Goal:** nothing in the code is specific to the first user. Every choice that run made lives in one
settings file with a safe default, and can be changed in a Settings screen.

Tasks:
- [ ] One settings file (TOML) in the app's data folder.
  - Environment variables still override it, for Docker.
  - Load and validate it in one module; no other module reads `os.environ` directly.
- [ ] Move every hard-coded value and environment variable into it. Today that's:
  - **Paths:** `WORK` and `PHOTO_ROOT`
  - **Owner IDs:** `PHOTO_UID` and `PHOTO_GID`
  - **Time zone:** `TZ` and `DEFAULT_TZ`
  - **Protected folders:** `KEEP_FOLDERS`
  - **Workers:** `PROBE_PROCS` and `PHASH_PROCS`
  - **Download limits:** `MAX_GOOGLE_COUNT` (and its per-part overrides), `MAX_RESUMES`,
    `DISK_BUSY_LIMIT` and `STALL_SECS`
  - **Notifications and dashboard:** the ntfy URL and token, the dashboard port and password
  - **Browser and sign-in:** the noVNC URLs, `CDP_ENDPOINT`, `AUTO_SIGNIN`, `ARCHIVE_URL` and
    `NAS_HOSTS`
- [ ] Turn the run's fixed choices into settings. Each is listed with its default:
  - **Folder layout:** `Google Photos/{YYYY}/{MM}/{name}`, as a template with a live example.
  - **What happens to Google's edited and original versions:** keep the edited version. Choices:
    edited only, both, or original only.
  - **Albums:** off. Choices: off, or recreate as folders.
  - **Archived items:** include, tagged. **Trash:** skip.
  - **Write Google's dates, places and descriptions into the files:** on, filling only fields that
    are missing.
  - **Default time zone when a photo has no location:** the computer's own time zone.
  - **Folders to check for photos you already have:** none, so only duplicates within the export
    are removed.
    - The user can add any number of folders.
    - The existing library is **read-only by default**: duplicates are skipped on import, and
      nothing already there is ever moved.
    - An advanced, clearly worded option lets the import replace a worse copy in the existing
      library. The replaced copy is quarantined, never deleted, and this turns the `KEEP_FOLDERS`
      list into a folder picker.
  - **Which copy wins** among exact or same-pixel duplicates: best quality. The order is editable,
    and the defaults come from `dedupe.py`.
  - **Look-alikes (possible duplicates):** keep all of them. Choices: keep all, or ask me.
    - Grandma never has to review anything.
    - Reviewing is an option for people who want a tidier library.
  - **Live Photos and motion photos:** keep the still and the video together.
  - **Notifications:**
    - Default: the computer's own notifications.
    - Choices: also send to a phone through ntfy, or by email.
    - Each type can be switched on or off.
- [ ] Remove the first user's values from defaults, docs and examples: folder names, paths, host
      names, archive URL. Add a CI check that fails if known personal values reappear.
- [ ] Settings screen in the web UI.
  - Plain-language labels, with "Advanced" sections collapsed.
  - Each setting says what it does and what changes if you change it.
  - Settings that would change already-finished work show a warning and say what will happen.

**Done when:** a fresh install with no settings file runs end to end with safe defaults, every
setting can be changed in the UI, and a search of the repo finds none of the first user's values.

---

## Phase 2: Storage isn't tied to a NAS

**Goal:** the user picks folders, and the folders can be anywhere: the computer's own disk, an
external drive, or a network share mounted on the computer. There are three locations, each chosen
with a normal folder picker:
1. **Downloads:** where the Takeout zips are, or will be.
2. **Working space:** temporary files. Defaults to a folder next to the downloads.
3. **Finished photos:** where the library ends up.

Tasks:
- [ ] **Folder pickers.** In the desktop app, use the system's own folder dialog. In the Docker
      edition, use mounted volumes with a browsable picker.
- [ ] **Space check before starting:**
  - estimate the needed space from the export size
  - show it in plain words: "You need about 640 GB free on the drive called Photos. It has
    1.2 TB free."
  - refuse to start if there isn't enough, and say what to do about it
- [ ] **Space-saving mode,** on by default when space is tight:
  - process one zip at a time
  - mark a zip "fully handled" only after every file from it is placed and verified
  - then delete it, after one approval up front for this ("Delete each download once its photos
    are safely copied?")
- [ ] **Drive checks.** Detect the drive's file system and its limits, and handle each one:
  - **exFAT/FAT32** (common on external drives):
    - no symlinks, so albums become real folders
    - FAT32 can't hold files over 4 GB, so warn about large videos
  - **Case-insensitive file systems** (Mac and Windows defaults): `IMG_1.JPG` and `img_1.jpg`
    clash, so the name-clash rules must compare names case-insensitively there.
  - **Path length** (Windows 260-character limit):
    - use long-path APIs
    - shorten names that would be too long, and record the original name in the file's metadata
  - **Network shares:**
    - slower, and they can disconnect
    - retry with backoff
    - pause with a clear message ("Can't reach the drive called Photos. Is it plugged in or
      connected?") instead of failing
- [ ] **Drive removed mid-run:** pause, tell the user, and resume when the drive comes back.
- [ ] **Destination adapters** keep the interface from the generalization plan, section 6:
  - **Plain folder** is the default and the only one most people need.
  - **Synology Photos** and **Immich** become optional extras on top of it (Phase 7).

**Done when:** a full synthetic run works with the downloads on one drive and the library on
another, on Mac and Windows, including an exFAT external drive and an SMB share. Unplugging the drive
mid-run pauses cleanly and resumes.

---

## Phase 3: Make the core trustworthy (tests)

**Goal:** the lessons above can never come back, because tests catch them. Most of this is the
testing plan in the generalization plan, section 9, plus the new lessons.

Tasks:
- [ ] Package the core as a library with a stable API.
  - Stages run in order and resume.
  - It can be called by the desktop app, the CLI and the Docker edition alike.
- [ ] Database:
  - SQLite in WAL mode with a busy timeout, and retry on "database is locked"
  - schema migrations
  - every user choice saved in its own transaction and confirmed back to the UI
- [ ] Synthetic Takeout generator covering every quirk in the generalization plan, section 2.2,
      **plus:**
  - two different photos with the same folder and stem (the 1,307-file bug)
  - a better copy already in a protected folder
  - case-only name clashes
  - names that are too long for Windows
- [ ] **Placement reconciliation**, run after every placement and shown to the user:
  - planned = placed + skipped-as-duplicate + quarantined
  - every placed file's hash matches its source
  - any difference stops the run with a plain explanation
- [ ] Never overwrite a file with different contents. Never delete. The undo script is tested by
      running it.
- [ ] Resilience test: kill the process at random points in every stage, restart, and get the same
      final result.
- [ ] Golden tests for the sidecar matcher and the metadata writer; a calibration harness for the
      duplicate thresholds.
- [ ] CI on Mac, Windows and Linux runners.

**Done when:** CI runs the full synthetic export through every stage on all three operating systems,
the resilience test passes, and each bug from the first migration has a test that fails on the old
code.

---

## Phase 4: The desktop app and the one-click download

**Goal:** one download, one install, and the app opens to a welcome screen. No terminal and no extra
software (no Python, Docker, Node or exiftool to install).

Tasks:
- [ ] App shell (Tauri v2, unless the decision above changes) wrapping the existing web UI.
- [ ] Bundle the Python core as a sidecar program (PyInstaller), with exiftool included and its
      version pinned and checksum-verified, as the Docker image does today.
  - Check whether ffmpeg is needed at all; leave it out if exiftool covers video metadata.
- [ ] **Keep the computer awake while working:**
  - a power assertion on Mac, `SetThreadExecutionState` on Windows
  - released when idle or done
- [ ] **Resume after a restart:** start at login while a job is unfinished (asking once), and
      continue where it stopped.
- [ ] **Closing the window** keeps the work going, with a menu-bar or tray icon showing progress.
      Quitting asks first if work is in progress.
- [ ] Local-only API: bind to 127.0.0.1 with a random port and token. Nothing is reachable from
      the network unless the user turns on "view progress from my phone".
- [ ] **GitHub Actions release pipeline:**
  - Mac universal `.dmg` (Apple silicon and Intel), signed and notarized
  - Windows `.exe` installer, signed
  - Linux AppImage
  - multi-arch Docker image
  - checksums file and signed release
- [ ] **Stable download links** that always point to the newest release:
  `releases/latest/download/<App>-mac.dmg` and the same pattern for Windows and Linux.
- [ ] In-app updates through the Tauri updater, which asks before installing.
- [ ] README rewrite: the top of the page is one sentence about what it does, then the download
      buttons, then a link to the getting-started guide. The technical material moves below or into
      `docs/`.

**Done when:** on a fresh Mac and a fresh Windows PC with nothing installed, someone clicks the
download button on GitHub, installs, and reaches the welcome screen without any warnings they have to
work around.

---

## Phase 5: Getting the export without changing your Google account

**Goal:** a guided way to get the Takeout files that works with 2-Step Verification on, using the
user's own browser and their normal sign-in.

Tasks:
- [ ] **Guided request.**
  - The app opens Google Takeout already set to Google Photos only.
  - It explains each choice Google asks for, in plain words:
    - "Choose **.zip** and **50 GB**"
    - "Choose **Send download link via email**"
  - It then waits for the user to say they've done it.
- [ ] **Watch the downloads folder** (default: the computer's own Downloads folder):
  - recognize `takeout-*.zip` parts as they arrive, and ignore partial `.crdownload`/`.part` files
  - verify each part (zip structure and a full CRC check)
  - show "4 of 16 parts downloaded"
  - list missing parts, each with the link to download it again
- [ ] **Download rules shown up front:**
  - Google lets each part be downloaded 5 times
  - the export expires after about 7 days
  - the app counts down the days left and warns early
- [ ] **Already have the zips?** Point the app at the folder and skip ahead.
- [ ] **Remove the 2-Step Verification instructions** and the automatic password typing from the
      default path.
  - `AUTO_SIGNIN` stays only in the Docker edition, behind an explicit advanced opt-in with the
    risks spelled out, or it is removed entirely.
- [ ] **Later, optional "assisted download":**
  - the app opens a separate Chrome window with its own profile, and clicks through the parts for
    the user
  - downloads resume instead of restarting, as `downloader.py` and `chromedl.py` do today
  - the user still signs in themselves, with 2-Step Verification on
- [ ] **Later, optional cloud delivery:** Takeout to Drive, Dropbox or OneDrive, then fetched by the
      app. Unverified; see the generalization plan, section 4.3.

**Done when:** a test user with 2-Step Verification on gets all parts of a real export into the app,
with only their browser and the app's instructions, and never changes any Google security setting.

---

## Phase 6: Instructions and screens a grandmother can follow

**Goal:** someone who has never done anything like this finishes without help, and someone using a
screen reader finishes without sighted help.

Tasks:
- [ ] **In-app guided flow.** One screen per step, one main button per screen, always a "Back"
      button, and always a line saying what happens next and how long it will take:
  1. Welcome
  2. Ask Google for your photos
  3. Choose where things go
  4. Check (space and settings summary)
  5. Working (progress)
  6. Optional: look at possible duplicates
  7. Done (a summary, plus an optional cleanup with an approval for each step)
- [ ] **Progress screen:**
  - one plain sentence on top ("Copying your photos: 41,000 of 78,000. About 6 hours left.")
  - stage details below, for the curious
  - a clear "Everything is fine, you can leave this running" state, and a clear "I need you" state
    with exactly one thing to do
- [ ] **Words:**
  - no jargon on the main path; "zip", "sidecar", "hash", "metadata" and "quarantine" appear only
    under "Advanced"
  - "quarantine" becomes "set aside (not deleted)"
  - reading level about grade 6
- [ ] **`docs/GETTING_STARTED.md`:**
  - the same steps as the app, with a screenshot per step
  - every screenshot has full alt text, and the text alone is enough to follow
  - a "What you'll need" box: a computer, a drive with enough space, about a day, and your Google
    password
  - a "Something went wrong" section organized by what the user sees, not by cause
- [ ] **`docs/FAQ.md`:**
  - "Will this delete anything from Google Photos?" (No.)
  - "Is my data sent anywhere?" (No.)
  - "Can I use my computer meanwhile?"
  - "What if my computer turns off?"
- [ ] **Accessibility:**
  - keyboard-only and VoiceOver/NVDA pass on every screen
  - progress announced politely, not constantly
  - no step needs the clipboard or seeing an image
  - large default text, with the system text size respected
  - high contrast in light and dark modes
- [ ] **Usability test:** two or three non-technical people and one screen reader user, on a small
      real export. Fix what confused them, then test again.

**Done when:** the usability testers finish on their own, and the accessibility pass has no
blockers.

---

## Phase 7: NAS and photo-app extras

**Goal:** what the first migration needed becomes optional, documented extras on top of the plain
folder, without making the simple path harder.

Tasks:
- [ ] **Docker edition:**
  - the same core and UI
  - one `docker-compose.yml` with only the essentials
  - a page on "run it on a Synology (Container Manager), Unraid or TrueNAS"
  - multi-arch builds
- [ ] **Synology extra** (port what's built: host agent, snapshots, pausing Synology Photos while
      copying, indexing).
  - Lesson: on DSM's Docker, never use `docker update`; it wiped the port bindings. Recreate
    containers instead.
- [ ] **Immich extra:**
  - connect with an API key
  - add the finished folder as a read-only external library and start a scan
  - show Immich's own progress
  - recommend settings for weak hardware:
    - turn off video conversion for HDR iPhone video on CPUs without hardware encoding
    - thumbnail concurrency to match the cores
    - optional machine learning on a faster computer
  - or upload through Immich's API instead. Test which keeps dates and Live Photo pairs better
    (generalization plan, open question 4).
- [ ] **People names:** map Google's per-photo names onto the photo app's face groups (design in
      the generalization plan, section 7), Immich first, since that's where the first user ended up.
- [ ] **Phone notifications** through ntfy, for people running it on a NAS overnight.

**Done when:** the Synology and Immich extras pass their contract tests, and the NAS guide takes a
NAS owner from nothing to a running import.

---

## Phase 8: Release and look after it

Tasks:
- [ ] Version 1.0: changelog, release notes in plain language, signed builds.
- [ ] Privacy statement:
  - everything runs on your computer
  - no telemetry
  - nothing is sent anywhere except to Google (to download) and to the services you set up
- [ ] `SECURITY.md`, issue templates ("I'm stuck" in plain language, and a separate bug report), and
      a way to export a log with personal details removed (counts, not file names; no paths with
      names in them).
- [ ] Watch for Takeout changes, such as new sidecar names or layout changes, and keep the synthetic
      generator in step with what real exports contain.

---

## Order of work

- **Phases 1 → 2 → 3 go in order:** settings first, then storage, then tests that lock both in.
- **Phase 4 can start once the decisions above are made.** The release pipeline can be built in
  parallel with Phase 3.
- **Phases 5 and 6 come together:** the guided download is the first half of the guided flow.
- **Phase 7 is separate** and can wait until the plain-folder path is solid.
