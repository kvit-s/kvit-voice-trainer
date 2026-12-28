#!/bin/sh
# Add the public application, six Piper voices and Whistle to an unpacked Python.
set -eu
HERE=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
STAGE=$1
OUT=$2
SITE=$3
TAG=$4
DOWNLOADS=$OUT/downloads

echo "== training source"
# Ignore local snapshots, household names and Python caches in a used checkout.
mkdir -p "$STAGE/app"
(cd "$HERE/app" && xargs -d '\n' cp --parents -t "$STAGE/app" < "$HERE/build/app-files.txt")
printf '%s\n' "${REVISION:-${GITHUB_SHA:-source archive}}" > "$STAGE/app/REVISION"
cp "$HERE/NOTICE.md" "$HERE/README.md" "$HERE/example.json" "$HERE/LICENSE" "$STAGE/"

echo "== Piper voices"
sh "$HERE/build/voices.sh" "$DOWNLOADS/voices" "$STAGE/voices"

echo "== Whistle's engine and model"
# Cactus verifies the engine and model against its pinned checksums.
# It looks beside its own code for the engine before going online.
FETCH=$OUT/fetch-env
[ -x "$FETCH/bin/python" ] || uv venv --quiet --python 3.12 "$FETCH"
uv pip install --quiet --python "$FETCH/bin/python" \
    "$(grep '^cactus-compute==' "$HERE/requirements.txt")"
unset CACTUS_WHISTLE_WEIGHTS
XDG_CACHE_HOME="$STAGE/cache" HF_HOME="$DOWNLOADS/huggingface" CACTUS_TELEMETRY=0 \
    DO_NOT_TRACK=1 HF_HUB_DISABLE_TELEMETRY=1 "$FETCH/bin/python" -I - "$SITE" "$TAG" <<'WHISTLE'
import os, sys
from cactus.agent import fetch
site, tag = sys.argv[1:]
engine = fetch.fetch_library(dest_dir=os.path.join(site, "cactus"), tag=tag)
weights = fetch.fetch_weights(fetch.WHISTLE)
for path in (engine, weights):
    os.chmod(path, 0o644)
    print(path)
WHISTLE
