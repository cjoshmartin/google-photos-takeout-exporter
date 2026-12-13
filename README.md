# Google Photos Takeout Exporter

**Data export for Google Photos via Google Takeout**, into your own storage (a Synology NAS with
Synology Photos today).

Google Photos has no "download everything" button; the supported way to get a full copy of your
library is a **Google Takeout** export, which arrives as many large zip files plus JSON metadata
files that most photo apps can't read. This project turns that export into a normal photo library.

Move a whole Google Photos library onto a Synology NAS: download the Google Takeout export, unzip it on the
NAS, write Google's dates/GPS/descriptions into the files, remove duplicates against what's already on
the NAS, and place everything where Synology Photos shows it. The run is unattended; you're only asked
to sign in to Google and to approve anything that would change or remove existing files.

> **Status: works for one real migration, not yet a polished product.** It moved ~105k photos and
> videos (16 × 50 GB Takeout parts) onto a DS1815+ running DSM 7.1. It's built for a Synology NAS
> with Docker and expects you to be comfortable with SSH. The plan for turning it into a tool anyone
> can run, in phases (a one-click desktop app, no NAS required, every preference a setting), is in
> [`docs/ROADMAP.md`](docs/ROADMAP.md); the measured facts behind it are in
> [`docs/GENERALIZATION_PLAN.md`](docs/GENERALIZATION_PLAN.md). Contributions welcome.

## What it does

| Stage | What happens | Changes your photo library? |
|---|---|---|
| Download | A Chromium browser in a container (you sign in through a noVNC web page) fetches one Takeout part at a time, verifies it (full CRC), resumes interrupted downloads instead of restarting them, and never uses more than a set number of Google's 5 downloads per part | No |
| Index & plan | Reads the zip listings and Google's JSON sidecars **without extracting**; drops album copies (same size + CRC), skips trashed items and originals that have an `-edited` version, pairs Live Photos | No |
| Extract | Unzips only what's needed into a staging folder outside the photo share | No |
| Read & fingerprint | exiftool metadata and perceptual hashes for every image (staged and already on the NAS) | No |
| Dedupe | **Automatic:** byte-identical files, same-pixel files (exiftool `ImageDataHash`), and one photo in several copies (`IMG_1.JPG`, `IMG_1(1).JPG`, `IMG_1.NEF`: the same camera number taken in the same second by the camera's clock, found by name even when a crop or RAW changes the fingerprint), keeping the best-quality copy: a real RAW (by contents) > more pixels > lossless > HEIC > JPEG > less compressed. Frames of a time-lapse, and GoPro shots of one numbered run taken seconds apart, are never duplicates of each other, but a time-lapse saved twice (the camera's frames plus copies re-saved through an iPhone as `IMG_1234.JPG`) keeps only the camera's frames. A look-alike with a `Snapchat-…` file keeps the best quality, the Snapchat file on a tie. A look-alike with a file under its original name and renamed versions of it (`-edited`, `_CS_Medium`/`-Large`, a 13-digit timestamp, a random name) keeps the best quality, the original on a tie. One exposure in several sizes (same camera and capture time to 1/100 s, same aspect ratio) keeps the best quality. A photo in one of your own NAS folders wins unless another copy is better (RAW, pixels, format); then the better copy is put into that folder in its place (the old one quarantined), and copies as good in your other folders are all kept. Files in `KEEP_FOLDERS` of the photo share (colon-separated folder names, e.g. `SynologyDrive:pimslo`) are always kept. **You decide:** a copy saved again later (dated a day or more apart, a looser picture match), and other look-alikes (burst shots look identical to perceptual hashes) | No |
| Write metadata | Fills only missing fields: capture date (time zone from GPS), GPS, description, favorite → rating 5, archived → keyword | No (staged copies only) |
| Place | **Only after you approve:** snapshot of the photo share, Synology Photos paused, keepers copied to `Google Photos/YYYY/MM/`, NAS duplicates moved to a quarantine folder, undo script written, folder indexed | **Yes** |

Everything is resumable (SQLite state), and notifications go to your phone through a self-hosted
[ntfy](https://ntfy.sh) server. A dashboard (HTTPS, sign in once per device) shows live progress and
the duplicate review, where each group saves on its own in the background so you can keep going. It's
a Next.js + TypeScript app built to static files and served, with a small JSON API, by the Python
dashboard; it works with a screen reader (headings per group, labelled controls, spoken results).

## Requirements

- A Synology NAS with the **Docker** package (tested on DSM 7.1.1 with Docker 20.10 / docker-compose 1.28)
  and Btrfs volumes (for snapshots), plus SSH access as an administrator
- Free space of roughly **2.2 × the export size** (zips + staging)
- The **Snapshot Replication** package (used to snapshot the photo share before placement)
- Synology Photos, if that's where the photos should end up
- An ntfy app on your phone; Tailscale (or another VPN) if you want to follow along away from home
- **Google 2-Step Verification turned off for the duration of the download** (see below)

## Before you start: turn off Google 2-Step Verification

**You will have to turn off 2-Step Verification (2FA) on your Google Account while the Takeout
download runs.** Google makes you sign in again roughly once per 50 GB part, so a large library means
a dozen or more sign-ins over a day. Automatic sign-in (`AUTO_SIGNIN=1`, see
[below](#automatic-sign-in-off-by-default)) is what makes the download hands-off, and it can only type
a password: it cannot answer a phone prompt or a code. With 2-Step Verification on, every part waits
until you approve the sign-in yourself.

Turning it off weakens your account, so do it right before the download starts and **turn it back on
as soon as the last part is verified.** Use a strong, unique Google password while it's off.

### Turn it off

On a computer (steps from [Google's help page](https://support.google.com/accounts/answer/1064203)):

1. Go to your Google Account: [myaccount.google.com](https://myaccount.google.com).
2. Open **Security** ("Security & sign-in"), then select **2-Step Verification**. Google may ask you to
   sign in again.
3. Select **Turn off**.
4. In the confirmation pop-up, select **Turn off** again.

Google also recommends that you:
- **destroy your backup codes** for this account (new ones are issued when you turn 2FA back on);
- **remove app passwords you no longer use**: **Security** → **How you sign in to Google** →
  **App passwords** → **Remove**.

You may not be able to turn it off if your account is a **Google Workspace** (work or school) account
whose administrator requires 2-Step Verification, or if you're enrolled in Google's **Advanced
Protection Program**. In that case leave `AUTO_SIGNIN=0` and approve each sign-in yourself through
the noVNC page (port 5800); the download still works, it just needs you once per part.

Even with 2-Step Verification off, Google sometimes asks you to confirm a sign-in on your phone
("Is it you trying to sign in?"). The program notices and sends you a notification; approve it on
your phone or in the noVNC page, and the download continues.

### Turn it back on when the download is done

1. [myaccount.google.com](https://myaccount.google.com) → **Security** → **2-Step Verification** →
   **Turn on**, and follow the prompts.
2. Save the new backup codes somewhere safe.
3. On the NAS, delete the saved password and the browser's Google session:
   `/volume1/takeout-work/secrets/google-password` and `/volume1/takeout-work/browser-profile`.
4. Optionally change your Google password, since it was stored on the NAS during the download.

## Setup (outline)

1. Create a shared folder `takeout-work` (not indexed by Synology Photos) and copy this repo to
   `/volume1/takeout-work/app`.
2. Copy `deploy/secrets.example/*.env` to `/volume1/takeout-work/secrets/` and fill them in
   (`chmod 600`, owned by root). Copy `deploy/.env.example` to `/volume1/takeout-work/deploy/.env`.
3. Install the host agent: copy `agent/takeout-agent.sh` to a root-only folder and add a DSM Task
   Scheduler **boot-up** task that runs it as root. Containers can't call DSM tools; the agent runs a
   short allow-list of actions for them (snapshots, pausing named packages, indexing one folder).
4. In Google Takeout, export **Google Photos only** with **50 GB** parts, then put the "Manage
   exports" URL into `secrets/app.env`.
5. [Turn off 2-Step Verification](#before-you-start-turn-off-google-2-step-verification), set
   `AUTO_SIGNIN=1` in `deploy/.env`, and run `tools/pwform.sh` to save your Google password through
   the one-time form it sends to your phone.
6. `docker-compose up -d` in `/volume1/takeout-work/deploy`, open the noVNC page (port 5800) and sign
   in to Google once. Downloads start on their own; when everything is verified, turn 2-Step
   Verification back on.
7. When all parts are verified, start the import pipeline (`python -m takeout.pipeline` in the app
   image). It stops before placement and notifies you; review duplicates on the dashboard (port
   8765), then run `python -m takeout.place` (with `--dry-run` first).

`tools/deploy.sh` shows how the author deployed from a Mac over SSH (it builds the web app locally,
so it needs Node 20.9 or newer there; the Docker image build needs nothing extra).

## Safety

- Nothing in your photo share is touched until the placement stage, and that waits for your go-ahead.
- Placement takes a Btrfs snapshot first and aborts if that fails.
- Nothing is deleted: NAS duplicates go to `takeout-work/quarantine`, and `state/undo-placement.sh`
  reverses the placement.
- Zips are untrusted input: unsafe paths, symlinks and oversized sidecars are rejected.
- The browser's DevTools port is bound to the NAS only; the dashboard, noVNC page and ntfy are meant
  for your LAN/VPN. **Do not forward these ports on your router.**

### Automatic sign-in (off by default)

Google asks you to sign in again roughly once per 50 GB part. The downloader can type your Google
password itself (`AUTO_SIGNIN=1` plus a one-time form, `tools/pwform.sh`). It's needed for a
hands-off download, but it's **off by default** so that nobody turns it on without knowing that:
- it only works with Google 2-Step Verification turned off, which weakens your account
  ([how to turn it off and back on](#before-you-start-turn-off-google-2-step-verification));
- the password sits in a root-only file on the NAS until you delete it;
- it only handles Google's plain password page; a phone prompt, captcha or "wrong password" sends you
  a notification instead, and a rejected password is never retried;
- Google may treat automated sign-ins as suspicious.

When the downloads finish, turn 2-Step Verification back on and delete `secrets/google-password` and
the browser profile.

## Lessons worth knowing before you start

- **SMR hard drives** (e.g. Seagate ST4000DM004) can stall for seconds under sustained writes. The
  browser then shows "Failed – Network error" even though the network is fine. The downloader resumes
  instead of restarting, waits for disk load to drop, and you can cap the download rate.
- **Resuming** an interrupted Takeout download from the browser did not count against Google's
  5-download limit in our run (seen once; treat as likely, not guaranteed).
- **Takeout file extensions can't be trusted.** Google keeps the uploaded name even after converting
  the file: in our export 16k `.heic`, 3k `.png` and every `.arw`/`.nef`/`.cr2`/`.dng` file was
  really a JPEG (22k of 74k images). The pipeline renames them from their contents (`fixext` stage,
  `IMG_1234.HEIC` → `IMG_1234.jpg`) before fingerprinting and writing metadata.
- **Synology Photos indexes every folder in a share** within seconds, including `@`, `#` and `.`
  folders, so staging and quarantine must live in a different share.
- More in [`PLAN.md`](PLAN.md) (the full case study with every measurement) and
  [`docs/GENERALIZATION_PLAN.md`](docs/GENERALIZATION_PLAN.md).

## Repository layout

| Path | Contents |
|---|---|
| `src/takeout/` | Downloader (`downloader.py`, `chromedl.py`, `cdp.py`, `verify.py`), import stages (`inventory.py`, `plan.py`, `sidecars.py`, `extract.py`, `probe.py`, `fixext.py`, `phash.py`, `dedupe.py`, `metadata.py`, `place.py`), runner, dashboard server + JSON API (`dashboard.py`), notifications |
| `web/` | Dashboard web app: Next.js + TypeScript, static export (`npm ci && npm run build` → `web/out`; the Docker build does this for you) |
| `agent/` | Root host agent for DSM (allow-listed actions) |
| `deploy/` | docker-compose project, Chromium policy, example settings |
| `docker/` | App image (exiftool pinned and checksum-verified) |
| `tools/` | Deploy script, Phase 0 measurement scripts, early spikes |
| `docs/` | The roadmap (phased plan) and the generalisation plan (measured facts) |

## License

[MIT](LICENSE). Not affiliated with Google or Synology.
