<img src="web/public/encodeshelf.svg" width="72" height="72" alt="">

# EncodeShelf

EncodeShelf is a single-owner, self-hosted review queue for media conversions. Browse movies and episodes from configured folders, inspect duplicate versions, send one exact file to a dedicated Tdarr library, and compare the result before approving a replacement. The default Compose configuration mounts the media library read-only.

## What you can do

- Browse movies and episodes by folder, expand duplicate groups, and see which exact file an encode will use.
- Choose an H.264 or HEVC playback preset for your TV or Plex player. Review a smaller candidate with synchronized playback and a draggable wipe before replacing the original. [Playback preset guide](docs/playback-presets.md)
- Set separate locations for Tdarr scratch, staged files, previews, and original backups. The queue identifies the filesystem that is short on space.
- Choose light, dark, or system appearance and one of twelve accent colors.

## Screenshots

These views use generated media. Storage paths and capacities are illustrative. Select an image to see it at full size.

| Library | Review queue |
| --- | --- |
| [![Light-mode library with movies, duplicate versions, and an expandable series](docs/screenshots/library.png)](docs/screenshots/library.png) | [![Dark-mode queue showing original sizes, converted sizes, and potential savings](docs/screenshots/review-queue.png)](docs/screenshots/review-queue.png) |
| **Comparison player** | **Storage and appearance** |
| [![Synchronized wipe across the original and encoded frames of a generated fractal clip](docs/screenshots/comparison.png)](docs/screenshots/comparison.png) | [![Storage selectors, free-space reserves, and accent colors in Settings](docs/screenshots/settings.png)](docs/screenshots/settings.png) |

## Try it with generated media

The installation guide starts a private Tdarr server, a mapped CPU worker, the web app and a generated movie and episode. It includes commands to replace the movie, discard the episode conversion, and recover an interrupted extension change. [Linux deployment and fixture instructions](docs/deployment.md)

For local development, use Linux, Python 3.12 or newer, Node.js, FFmpeg and FFprobe. Run from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
npm --prefix web ci
npm --prefix web run build
python -m pytest -q
npm --prefix web exec -- playwright install chromium
npm --prefix web run test:e2e
docker compose config --quiet
```

The production entry point is `uvicorn encodeshelf.main:application --factory`. Set `ENCODESHELF_CONFIG` to the absolute path of the deployment TOML. It starts one durable worker and serves the built web client and authenticated API from the same origin. [Example configuration](deploy/config.example.toml)

## Review a conversion

1. Sign in and select **Settings → Storage**. Choose Tdarr scratch, staged files, preview cache and original backups from the locations exposed by the deployment. **Check storage** verifies mount identity, access and worker reporting. Set the minimum free space on each filesystem, then save.
2. Open **Library**. Search or sort, expand a show or duplicate group, and check the exact path and edition. **Convert** opens the encode preflight. Unsupported stream or container combinations show a reason. Confirm the plan to create the job.
3. Open **Review Queue**. A waiting job names its limiting location. Review the original and converted sizes and open **Compare** for synchronized playback. The wipe slider accepts arrow keys. A short browser-compatible comparison can be loaded at another timestamp.
4. **Discard conversion** releases job-owned exchange and preview files. **Replace original** opens a confirmation with the source and destination paths and any hardlink warning. A filesystem-only job completes after checking the installed bytes. A Jellyfin-enabled job retains recovery data until the server reports the intended new media source.

Capacity is measured per underlying filesystem. Reservations represent work that still needs space. Existing staged inputs and candidates already reduce measured free space. The worker also checks its scratch, exchange and fresh backing-capacity report during an encode. Settings changes preserve each job's recorded locations. Keep those mounts available until the job and its cleanup finish.

## Metadata and refresh

Choose `provider = "local"`, `"jellyfin"` or `"plex"` independently per media root. Exact mapped file paths join server metadata to the folder inventory. Local NFO files and artwork provide fallback metadata. An unavailable provider can use its cached record for an unchanged file. Movie duplicate groups distinguish verified byte-identical copies, hardlinks, editions and possible title/year matches.

Server keys belong in private deployment files readable by the app UID. These optional TOML entries show the mapping direction. Set the URLs to the installation's own service origins.

```toml
[services.jellyfin]
url = "http://jellyfin.example.invalid:8096"
token_file = "/config/jellyfin-token"
verify = true
mappings = [{ remote = "/Movies", local = "/media" }]

[services.plex]
url = "http://plex.example.invalid:32400"
token_file = "/config/plex-token"
mappings = [{ remote = "/library/movies", local = "/media" }]

[services.seerr]
url = "http://seerr.example.invalid:5055"
token_file = "/config/seerr-api-key"
```

Jellyfin verification can run even when another provider supplied the artwork. On timeout, the queue offers **Retry verification**. **Sync Seerr** becomes available after Jellyfin verification. It requests a full availability sync and coalesces repeated requests.

## Recovery

Keep the SQLite state volume, the original mounts, and their identity markers together when restarting the service. The worker reconciles its durable journal against the filesystem. It can resume a partial copy when the inode and byte prefix match. It verifies the approved content hashes and uses Linux atomic exchange for a same-name replacement and no-clobber publication for a changed extension. The destination filesystem must pass the disposable operation probe.

A **Recovery conflict** leaves the paths claimed and identifies the source, destination, prepared work, displaced file and backup. Stop other writers to those specific paths and preserve every surviving artifact before investigating. A newer file displaced by an atomic exchange can be in the recorded work slot. For an extension change it can be in the holding slot. The job detail endpoint `GET /api/jobs/{job_id}` exposes the recorded fingerprints, reason and recovery paths to the authenticated owner. Inspect the files and their SHA-256 hashes before choosing a version for manual recovery. A conflict requires operator reconciliation. Keep the journal and claims while evidence is unresolved.

For **Jellyfin verification pending**, restore the configured connection and mapping and retry from the queue. For a disconnected staging or preview mount during discard, restore that job's recorded mount so cleanup can resume. Preserve the state database during both operations.

## Compatibility

The isolated end-to-end run exercised Tdarr 2.81.01 with CPU HEVC encoding, Jellyfin 10.11.11 verification, and Seerr 3.5.0 sync. Recovery testing included a process kill during replacement and a concurrent change to the library file. NVIDIA encoding needs verification on a GPU-equipped worker. Plex metadata support has been tested against HTTP fixtures.
