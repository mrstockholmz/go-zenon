#!/bin/sh
# Start the mixed-version devnet (test plan L5, case X-1): pillar, pillar3
# and rpc on the dev image, pillar2 and observer on the official v0.0.10
# image, on the all-off genesis (no sporks - the only shipped variant both
# binaries can run). Always starts from an empty chain.
#
#   test/devnet/mixed-up.sh
#   test/devnet/down.sh            # teardown (does not use the overlay)
#
# Extra overlay files (for example a host-specific port remap) can be
# passed through COMPOSE_EXTRA as a space-separated list of paths:
#   COMPOSE_EXTRA=/path/compose-ports.yml test/devnet/mixed-up.sh
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
python3 test/devnet/genesis.py >/dev/null
DEVNET_GENESIS="$ROOT/test/devnet/genesis/all-off.json"
export DEVNET_GENESIS
EXTRA=""
for f in ${COMPOSE_EXTRA:-}; do
  EXTRA="$EXTRA -f $f"
done
docker compose --profile sync down -v >/dev/null 2>&1 || true
# shellcheck disable=SC2086
docker compose -f docker-compose.yml -f test/devnet/compose.mixed.yml $EXTRA up -d --no-build pillar pillar2 pillar3 rpc observer
DEV_ID="$(docker image inspect -f '{{.Id}}' "${PILLAR_IMAGE:-go-zenon-devnet:latest}" | cut -c8-19)"
V10_ID="$(docker image inspect -f '{{.Id}}' "${PILLAR2_IMAGE:-go-zenon-devnet:v0.0.10}" | cut -c8-19)"
echo "mixed devnet up on genesis variant 'all-off'"
echo "  dev image:    $DEV_ID (pillar, pillar3, rpc)"
echo "  v0.0.10 image: $V10_ID (pillar2, observer)"
