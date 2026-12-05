#!/bin/sh
set -eu
: "${FIXTURE_ROOT:?Set FIXTURE_ROOT to the temporary acceptance directory}"
media="$FIXTURE_ROOT/media"
movie="$media/Movies/Fixture Film (2026)"
episode="$media/Shows/Fixture Series/Season 01"
mkdir -p "$movie" "$episode"

generate() {
    ffmpeg -hide_banner -loglevel error -nostdin -n \
        -f lavfi -i "testsrc2=size=320x180:rate=24:duration=4" \
        -f lavfi -i "sine=frequency=$2:sample_rate=48000:duration=4" \
        -map 0:v -map 1:a -c:v libx264 -threads 2 -preset ultrafast -qp 0 \
        -c:a aac -disposition:v:0 default -disposition:a:0 default \
        -metadata:s:a:0 language=eng -metadata title="$3" "$1"
}

generate "$movie/Fixture Film (2026).mkv" 440 "Fixture Film"
generate "$episode/Fixture Series - S01E01 - Pilot.mkv" 880 "Pilot"
