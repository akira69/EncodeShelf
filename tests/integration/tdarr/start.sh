#!/bin/sh
# Run from any directory. The fixture reserves localhost ports 18265 and 18266.
set -eu
fixture_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project_dir=$(CDPATH= cd -- "$fixture_dir/../../.." && pwd)
FIXTURE_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/encodeshelf-tdarr.XXXXXX")
export FIXTURE_ROOT
if [ "$(id -u)" -ne 0 ]; then
    export FIXTURE_UID="${FIXTURE_UID:-$(id -u)}" FIXTURE_GID="${FIXTURE_GID:-$(id -g)}"
fi
printf 'Fixture directory: %s\n' "$FIXTURE_ROOT"
compose() { docker compose -f "$fixture_dir/compose.yml" "$@"; }
if [ -n "$(compose ps -aq)" ]; then
    echo "The encodeshelf-tdarr-fixture Compose project already exists." >&2
    exit 1
fi
mkdir -p "$FIXTURE_ROOT/bin" "$FIXTURE_ROOT/server/Tdarr/Plugins/Local" \
    "$FIXTURE_ROOT/configs" "$FIXTURE_ROOT/logs" "$FIXTURE_ROOT/scratch/tdarr" \
    "$FIXTURE_ROOT/exchange/input" "$FIXTURE_ROOT/exchange/output" \
    "$FIXTURE_ROOT/backup" "$FIXTURE_ROOT/preview" "$FIXTURE_ROOT/plugin-deps"
cp "$fixture_dir/loader/package.json" "$fixture_dir/loader/package-lock.json" "$FIXTURE_ROOT/plugin-deps/"
npm ci --prefix "$FIXTURE_ROOT/plugin-deps" --ignore-scripts --no-audit --no-fund
cp "$project_dir/tdarr/Tdarr_Plugin_encodeshelf_HEVC.js" "$FIXTURE_ROOT/server/Tdarr/Plugins/Local/"
install -m 755 "$project_dir/tdarr/ffmpeg-encodeshelf" "$project_dir/tdarr/publish-storage-capacity" "$FIXTURE_ROOT/bin/"
printf 'scratch\n' > "$FIXTURE_ROOT/scratch/.encodeshelf-location"
printf 'staging\n' > "$FIXTURE_ROOT/exchange/.encodeshelf-location"
"$fixture_dir/make-media.sh"
compose up -d
compose exec -T -u 0 tdarr chown "${FIXTURE_UID:-1000}:${FIXTURE_GID:-1000}" /exchange /exchange/input /exchange/output
python3 "$fixture_dir/configure.py"
plugins=/app/Tdarr_Node/assets/app/plugins
compose cp "$FIXTURE_ROOT/plugin-deps/node_modules" "tdarr:$plugins/"
compose cp "$FIXTURE_ROOT/plugin-deps/package.json" "tdarr:$plugins/"
printf 'Tdarr API: http://127.0.0.1:%s\nStop with FIXTURE_ROOT=%s docker compose -f %s/compose.yml down\n' \
    "${FIXTURE_API_PORT:-18266}" "$FIXTURE_ROOT" "$fixture_dir"
