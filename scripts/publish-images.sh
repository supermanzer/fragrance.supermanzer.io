#!/usr/bin/env bash
# Build the production images on this machine and push them to GHCR, so the droplet only ever
# pulls (it runs out of RAM building them).
#
#   scripts/publish-images.sh            # build + push :latest and :<git-sha>
#   scripts/publish-images.sh --dry-run  # build for amd64 into the local cache, push nothing
#
# One-time login (needs a classic PAT with write:packages):
#   echo "$GHCR_PAT" | docker login ghcr.io -u supermanzer --password-stdin
#
# Always --platform linux/amd64: the droplet is amd64, an Apple Silicon laptop builds arm64 by
# default, and an arm64 image fails on the droplet with "exec format error".
set -euo pipefail
cd "$(dirname "$0")/.."

OWNER=supermanzer
REPO_URL=https://github.com/supermanzer/fragrance.supermanzer.io
SHA=$(git rev-parse --short HEAD)
[ -z "$(git status --porcelain)" ] || echo "warning: working tree is dirty; :$SHA won't match the pushed image" >&2

MODE=(--push)
[ "${1:-}" = "--dry-run" ] && MODE=()

build() { # <context> <image-name>
  docker buildx build "$1" \
    --platform linux/amd64 \
    --tag "ghcr.io/$OWNER/$2:latest" --tag "ghcr.io/$OWNER/$2:$SHA" \
    --label "org.opencontainers.image.source=$REPO_URL" \
    --label "org.opencontainers.image.revision=$SHA" \
    ${MODE[@]+"${MODE[@]}"}
}

build ./backend  fragrance-backend    # shared by backend, celery-worker and celery-beat
build ./frontend fragrance-frontend
echo "done: ghcr.io/$OWNER/fragrance-{backend,frontend}:{latest,$SHA}"
