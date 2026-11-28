#!/bin/bash
set -euo pipefail
out="${1:-podcast}"
config="${HOME}/.config/articles2pod/publish.env"
[ -f "$config" ] || { echo "publish.sh: missing $config; create it with PODCAST_DEST=… and PODCAST_BASE_URL=…" >&2; exit 1; }
PODCAST_DEST=""
. "$config"
[ -n "$PODCAST_DEST" ] || { echo "publish.sh: PODCAST_DEST is not set in $config" >&2; exit 1; }
[ -f "$out/feed.xml" ] || { echo "nothing to publish: $out/feed.xml not found" >&2; exit 1; }
rsync -a --mkpath --exclude feed.xml --exclude episodes.json --exclude '*.tmp' "$out/" "$PODCAST_DEST"
# The feed goes last so that no client reads a feed that names an MP3 that has not arrived.
rsync -a "$out/feed.xml" "$PODCAST_DEST"
echo "published: $PODCAST_DEST"
