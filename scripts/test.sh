#!/usr/bin/env sh
# Build the add-on image, then run every test (unit + integration) inside it.
# Usage: scripts/test.sh [platform]     e.g. scripts/test.sh linux/arm64
# Afterwards the test image is removed, and so are earlier builds of the
# add-on image that this build replaced (they'd otherwise pile up untagged).
set -eu
ROOT="$(dirname "$0")/.."
PLATFORM="${1:-linux/amd64}"
OLD="$(docker images -q bosch_ebike_ldi | sort -u)"

cleanup() {
    docker rmi bosch_ebike_ldi:test >/dev/null 2>&1 || true
    for id in $OLD; do
        # only images no longer tagged (replaced by this build)
        tags="$(docker image inspect -f '{{len .RepoTags}}' "$id" 2>/dev/null || echo 1)"
        [ "$tags" = 0 ] && docker rmi "$id" >/dev/null 2>&1 || true
    done
}
trap cleanup EXIT

docker build --platform "$PLATFORM" -t bosch_ebike_ldi:dev "$ROOT/bosch_ebike_ldi"
docker build --platform "$PLATFORM" -f "$ROOT/tests/Dockerfile.test" \
    -t bosch_ebike_ldi:test "$ROOT"
docker run --rm --platform "$PLATFORM" bosch_ebike_ldi:test
