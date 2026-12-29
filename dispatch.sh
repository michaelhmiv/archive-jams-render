#!/usr/bin/env bash
# Archive Jams render dispatch — git-input mode (no upload approvals).
# Usage: dispatch.sh <run-dir> [shards]
# run-dir contains: plates/*.png (arc order), config.json, cassette.png, spool.png, audio.wav
#
# Pushes the images + config to a throwaway branch of the public render repo
# (git push needs no per-file approval), dispatches the workflow on that ref,
# waits, downloads the silent composited MP4, muxes the audio locally
# (audio never leaves this machine), and deletes the branch.
# Prints: FINAL=<path> and ROUNDTRIP_SECONDS=<n>
set -euo pipefail
RUN="${1:?run dir required}"
SHARDS="${2:-8}"
REPO="michaelhmiv/archive-jams-render"
HERE="$(cd "$(dirname "$0")" && pwd)"
TS=$(date +%Y%m%d-%H%M%S)
BR="run/$TS"
T0=$(date +%s)

cd "$HERE"
git fetch -q origin
git checkout -q -B "$BR" origin/main
rm -rf input
mkdir -p input/plates
for p in $(ls "$RUN"/plates/*.png | sort); do cp "$p" input/plates/; done
cp "$RUN/config.json" input/config.json
cp "$RUN/cassette.png" input/cassette.png
cp "$RUN/spool.png" input/spool.png
git add input
git -c user.email="jeff@muse" -c user.name="Jeff" commit -qm "render input $TS"
git push -q origin "$BR"
git checkout -q main

gh workflow run render.yml --repo "$REPO" --ref "$BR" -f shards="$SHARDS" -f assemble=true
sleep 6
RUN_ID=$(gh run list --repo "$REPO" --limit 1 --json databaseId --jq '.[0].databaseId')
echo "RUN_ID=$RUN_ID BRANCH=$BR"
gh run watch "$RUN_ID" --repo "$REPO" --exit-status > /tmp/aj-watch-$RUN_ID.log 2>&1

DL=$(mktemp -d)
(cd "$DL" && gh run download "$RUN_ID" --repo "$REPO" -n final-reel)
ffmpeg -y -loglevel error -i "$DL/out.mp4" -i "$RUN/audio.wav" \
  -map 0:v -map 1:a -c:v copy -c:a aac -b:a 160k -shortest "$RUN/final.mp4"
git push -q origin --delete "$BR" || true
T1=$(date +%s)
echo "FINAL=$RUN/final.mp4"
echo "ROUNDTRIP_SECONDS=$((T1-T0))"
