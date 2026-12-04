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
> can run is in [`docs/GENERALIZATION_PLAN.md`](docs/GENERALIZATION_PLAN.md); contributions welcome.

## What it does

| Stage | What happens | Changes your photo library? |
|---|---|---|
| Download | A Chromium browser in a container (you sign in through a noVNC web page) fetches one Takeout part at a time, verifies it (full CRC), resumes interrupted downloads instead of restarting them, and never uses more than a set number of Google's 5 downloads per part | No |
| Index & plan | Reads the zip listings and Google's JSON sidecars **without extracting**; drops album copies (same size + CRC), skips trashed items and originals that have an `-edited` version, pairs Live Photos | No |
| Extract | Unzips only what's needed into a staging folder outside the photo share | No |
| Read & fingerprint | exiftool metadata and perceptual hashes for every image (staged and already on the NAS) | No |
| Dedupe | **Automatic:** byte-identical files and same-pixel files (exiftool `ImageDataHash`). **You decide:** look-alikes (burst shots look identical to perceptual hashes, so they're never removed automatically) | No |
| Write metadata | Fills only missing fields: capture date (time zone from GPS), GPS, description, favorite → rating 5, archived → keyword | No (staged copies only) |
| Place | **Only after you approve:** snapshot of the photo share, Synology Photos paused, keepers copied to `Google Photos/YYYY/MM/`, NAS duplicates moved to a quarantine folder, undo script written, folder indexed | **Yes** |

Everything is resumable (SQLite state), and notifications go to your phone through a self-hosted
[ntfy](https://ntfy.sh) server. A dashboard (HTTPS + password) shows progress and the duplicate
review page.

## Requirements

- A Synology NAS with the **Docker** package (tested on DSM 7.1.1 with Docker 20.10 / docker-compose 1.28)
  and Btrfs volumes (for snapshots), plus SSH access as an administrator
- Free space of roughly **2.2 × the export size** (zips + staging)
- The **Snapshot Replication** package (used to snapshot the photo share before placement)
- Synology Photos, if that's where the photos should end up
- An ntfy app on your phone; Tailscale (or another VPN) if you want to follow along away from home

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
5. `docker-compose up -d` in `/volume1/takeout-work/deploy`, open the noVNC page (port 5800) and sign
   in to Google. Downloads start on their own.
6. When all parts are verified, start the import pipeline (`python -m takeout.pipeline` in the app
   image). It stops before placement and notifies you; review duplicates on the dashboard (port
   8765), then run `python -m takeout.place` (with `--dry-run` first).

`tools/deploy.sh` shows how the author deployed from a Mac over SSH.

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
password itself (`AUTO_SIGNIN=1` plus a one-time form, `tools/pwform.sh`). It's **off by default** for
good reasons:
- it only works with Google 2-Step Verification turned off, which weakens your account;
- the password sits in a root-only file on the NAS until you delete it;
- Google may treat automated sign-ins as suspicious.

Leave it off unless you understand and accept that. If you use it, turn 2-Step Verification back on
and delete `secrets/google-password` and the browser profile as soon as the downloads finish.

## Lessons worth knowing before you start

- **SMR hard drives** (e.g. Seagate ST4000DM004) can stall for seconds under sustained writes. The
  browser then shows "Failed – Network error" even though the network is fine. The downloader resumes
  instead of restarting, waits for disk load to drop, and you can cap the download rate.
- **Resuming** an interrupted Takeout download from the browser did not count against Google's
  5-download limit in our run (seen once; treat as likely, not guaranteed).
- **Synology Photos indexes every folder in a share** within seconds, including `@`, `#` and `.`
  folders, so staging and quarantine must live in a different share.
- More in [`PLAN.md`](PLAN.md) (the full case study with every measurement) and
  [`docs/GENERALIZATION_PLAN.md`](docs/GENERALIZATION_PLAN.md).

## Repository layout

| Path | Contents |
|---|---|
| `src/takeout/` | Downloader (`downloader.py`, `chromedl.py`, `cdp.py`, `verify.py`), import stages (`inventory.py`, `plan.py`, `sidecars.py`, `extract.py`, `probe.py`, `phash.py`, `dedupe.py`, `metadata.py`, `place.py`), runner, dashboard, notifications |
| `agent/` | Root host agent for DSM (allow-listed actions) |
| `deploy/` | docker-compose project, Chromium policy, example settings |
| `docker/` | App image (exiftool pinned and checksum-verified) |
| `tools/` | Deploy script, Phase 0 measurement scripts, early spikes |
| `docs/` | The generalisation plan |

## License

[MIT](LICENSE). Not affiliated with Google or Synology.
