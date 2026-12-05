# Linux deployment

The root Compose service runs one API process, its background worker, SQLite, the built web client, FFmpeg and FFprobe. It listens on loopback port 8080 by default. Use the production origin in the TOML configuration when placing it behind an HTTPS reverse proxy. EncodeShelf checks that origin on requests that change state.

## Try the isolated deployment first

The fixture requires Docker Compose 2.24.4 or newer, Python, npm and FFmpeg on the host. Install the project's test dependencies for the HTTP acceptance client. The first build downloads the container images, the project's dependencies and Tdarr's pinned classic plugin loader. Runtime traffic stays on a private network. HAProxy publishes the three loopback ports.

```sh
tests/integration/tdarr/start.sh
# Use the directory printed by start.sh.
export FIXTURE_ROOT=/tmp/encodeshelf-tdarr.REPLACE_ME
tests/integration/tdarr/start-app.sh
python tests/integration/acceptance.py "$FIXTURE_ROOT" --kind movies --action replace
python tests/integration/acceptance.py "$FIXTURE_ROOT" --kind shows --action discard
python tests/integration/acceptance.py "$FIXTURE_ROOT" --kind shows --action recover
```

Open the app at `http://127.0.0.1:18267`. The generated password is in `$FIXTURE_ROOT/app-state/password`. The Tdarr UI listens on 18265 and its API on 18266. Set `FIXTURE_WEB_PORT`, `FIXTURE_API_PORT` and `FIXTURE_APP_PORT` before starting to use other ports. Pass the corresponding `--origin` to the acceptance client. Choose a separate `COMPOSE_PROJECT_NAME` for a second instance.

The recovery action transcodes the previously discarded synthetic episode to MP4, confirms its replacement, and kills the fixture app after publication. It checks the persisted journal, both path claims, the original, the installed candidate and the backup before starting the ordinary application again.

To exercise a TV preset, add `--preset plex-hd` or `--preset uhd60` to the replace or discard command on a fresh fixture. The client checks the chosen codec, serves both comparison clips and verifies the resulting file hashes.

The app can replace only the generated media in this fixture. The Tdarr server and mapped node share an internal network and see the exchange and worker scratch. Each fixture run creates separate temporary server, plugin, state and media directories. The supervisor runs the capacity publisher every ten seconds. The classic plugin calls the helper at `/opt/encodeshelf/ffmpeg-encodeshelf`. To shut down this project and keep its files for inspection, use the same environment as at startup.

```sh
docker compose -f tests/integration/tdarr/compose.yml -f tests/integration/tdarr/app.yml down
```

## Configure durable storage

1. Copy `deploy/config.example.toml` to `instance/config/config.toml`. Set the browser origin, Tdarr URL and dedicated library ID. Place the owner password and Tdarr API key in the private files referenced by the TOML. The service UID must be able to read them.
2. Choose existing bind sources for the mounts below. Set the variables in a Compose `.env` file. Configure the numeric `ENCODESHELF_UID` and `ENCODESHELF_GID` to match the worker or grant both identities access to the exchange. Runtime work files may be private to their owner.
3. Place a plain file named `.encodeshelf-location` in each selected mount, containing its configured ID followed by a newline. The example uses `movies`, `staging`, `scratch`, `preview` and `recovery`. The markers belong on the mounted storage itself, so losing a mount also loses its marker.
4. Run `docker compose config --quiet` and `docker compose up --build -d`. Sign in and use **Settings → Storage → Check storage**. Run an isolated encode and verify the candidate, paired previews and original before enabling replacement for any collection.

| Host path variable | App path | Example use |
| --- | --- | --- |
| `ENCODESHELF_CONFIG_DIR` | `/config` | Read-only config, password and API keys |
| `ENCODESHELF_STATE_DIR` | `/state` | Persistent SQLite database, job history and replacement journal |
| `ENCODESHELF_MEDIA_DIR` | `/media` | Read-only collection in the example |
| `ENCODESHELF_EXCHANGE_DIR` | `/exchange` | Shared input copies, reports and candidate output |
| `ENCODESHELF_SCRATCH_DIR` | `/scratch` | Worker SSD, mounted on the node at `/cache` |
| `ENCODESHELF_PREVIEW_DIR` | `/preview` | Generated comparison clips |
| `ENCODESHELF_BACKUP_DIR` | `/recovery` | Recovery copies on storage outside scanned folders |

The example uses `allow_replace = false` and a read-only media bind. To authorize a replacement-capable collection after fixture validation, enable `allow_replace` for the specific root, grant the app UID write access to that directory and use a writable bind for that root. Give the destination room for a same-filesystem replacement file and keep the recovery and state mounts available across restarts.

## Connect a dedicated Tdarr library

Use a mapped Linux node. Install `tdarr/Tdarr_Plugin_encodeshelf_HEVC.js` in the server's local classic plugin directory, sync it to the node and select it as the library's sole plugin. Put the executable `tdarr/ffmpeg-encodeshelf` on each mapped worker. Use Python 3.12 or newer and FFmpeg with libx264 and libx265. The helper tries NVIDIA encoding for the selected codec, then falls back to software. When upgrading, update both the classic plugin and the helper before selecting a new preset. Both accept the original manifest format for staged jobs.

Set the library source to `/exchange/input`, enable folder-to-folder conversion to `/exchange/output`, keep the source copy, and use a dedicated cache folder such as `/cache/tdarr`. Keep the cache folder below the scratch mount so that Tdarr's cleanup leaves the mount marker and worker reservations intact. Disable folder watching and scheduled/startup scans. The app submits exact staged paths. Tdarr must wait for a staged verdict before publishing into the exchange output.

Set these variables on the node and on the server where its plugin is loaded. The two IDs must agree with the app TOML.

```sh
ENCODESHELF_LIBRARY_ID=encodeshelf
ENCODESHELF_WORKER_ID=encodeshelf-node
ENCODESHELF_EXCHANGE=/exchange
ENCODESHELF_SCRATCH=/cache
ENCODESHELF_HELPER=/opt/encodeshelf/ffmpeg-encodeshelf
ENCODESHELF_CAPACITY_REPORT=/exchange/capacity.json
```

Run the supplied publisher on the worker at intervals shorter than 45 seconds, under its service UID. The application checks the report's worker ID, volume ID, mapping and freshness before staging. If a backing pool is more constrained than the scratch filesystem, mount it on the worker and pass `--backing-path /path/to/pool` as well.

```sh
tdarr/publish-storage-capacity --worker-id encodeshelf-node --volume-id scratch \
  --scratch /cache --exchange /exchange=staging --output /exchange/capacity.json
```

For a remote node, arrange mapped mounts that expose the chosen scratch and exchange to the app and worker as configured. Keep original media, backups and application credentials outside the Tdarr mounts. For installations with unrelated Tdarr workflows, check the impact of global options such as automatic verdicts before connecting. The fixture configuration script is deliberately limited to its dedicated server.

For device-mapper thin provisioning, run the same publisher on the storage host with `--thin-pool <target> --volume-id scratch --output <report-file>`. It reads the thin-pool table and status to compute free physical data blocks. Mount that report read-only on the node and add `--backing-report <report-file>` to its normal publisher command. Keep both samples within 45 seconds. This mode needs host read access to device-mapper. The application and encoder container do not need that access.
