#!/usr/bin/env bash
# One-shot Archive Jams render dispatch.
# Usage: dispatch.sh <run-dir> [shards]
# run-dir contains: plates/*.png (arc order), config.json, cassette.png, spool.png, audio.wav
# Uploads assets to expiring Muse storage links, dispatches the Actions
# workflow (render + assemble), and prints the run URL. Download the result
# with: gh run download <id> --repo michaelhmiv/archive-jams-render -n final-reel
set -euo pipefail
RUN="${1:?run dir required}"
SHARDS="${2:-8}"
REPO="michaelhmiv/archive-jams-render"

up() { /opt/hatch/bin/remote-storage upload-file --path "$1" | python3 -c 'import sys,json; print(json.load(sys.stdin)["url"])'; }

PLATES=""
for p in $(ls "$RUN"/plates/*.png | sort); do
  U=$(up "$p")
  PLATES="${PLATES:+$PLATES,}$U"
  echo "plate: $p" >&2
done
CASS=$(up "$RUN/cassette.png"); echo "cassette uploaded" >&2
SPOOL=$(up "$RUN/spool.png");   echo "spool uploaded" >&2
AUDIO=$(up "$RUN/audio.wav");   echo "audio uploaded" >&2

gh workflow run render.yml --repo "$REPO" \
  -f plates="$PLATES" \
  -f config="$(cat "$RUN/config.json")" \
  -f shards="$SHARDS" \
  -f assemble=true \
  -f cassette_url="$CASS" \
  -f spool_url="$SPOOL" \
  -f audio_url="$AUDIO"
sleep 6
gh run list --repo "$REPO" --limit 1
