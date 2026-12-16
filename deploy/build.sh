#!/bin/sh
# Build the backend image with build provenance (ADR 0001 revision 6, section 3.1).
# The SHA and dirty flag come from this checkout's git; untracked, non-ignored files count
# as dirty. Local builds are BUILD_SOURCE=local, so they are never production-eligible.
# Usage: deploy/build.sh [image-tag]   (default: weekly-intel-backend:local)
set -eu
repo=$(git rev-parse --show-toplevel)
sha=$(git -C "$repo" rev-parse HEAD)
if [ -n "$(git -C "$repo" status --porcelain --untracked-files=normal)" ]; then
    dirty=true
else
    dirty=false
fi
docker build -f "$repo/backend/Dockerfile" \
    --build-arg GIT_SHA="$sha" \
    --build-arg GIT_DIRTY="$dirty" \
    --build-arg BUILD_SOURCE=local \
    -t "${1:-weekly-intel-backend:local}" "$repo"
