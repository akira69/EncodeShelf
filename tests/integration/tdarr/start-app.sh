#!/bin/sh
set -eu
fixture_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
: "${FIXTURE_ROOT:?Use the temp directory printed by start.sh}"
if [ "$(id -u)" -ne 0 ]; then
    export FIXTURE_UID="${FIXTURE_UID:-$(id -u)}" FIXTURE_GID="${FIXTURE_GID:-$(id -g)}"
fi
compose() { docker compose -f "$fixture_dir/compose.yml" -f "$fixture_dir/app.yml" "$@"; }
origin="http://127.0.0.1:${FIXTURE_APP_PORT:-18267}"
python3 "$fixture_dir/../fixture_config.py" "$FIXTURE_ROOT" --origin "$origin" --tdarr http://tdarr:8266
compose build encodeshelf
compose run --rm --no-deps --user 0 encodeshelf chown -R "${FIXTURE_UID:-1000}:${FIXTURE_GID:-1000}" \
    "$FIXTURE_ROOT/app-state" "$FIXTURE_ROOT/media" "$FIXTURE_ROOT/recovery" "$FIXTURE_ROOT/preview"
compose up -d
printf 'EncodeShelf fixture: %s\n' "$origin"
