#!/bin/sh
# X-3 rolling upgrade on the mixed-version devnet: start all five nodes on
# the official v0.0.10 image, then replace one node at a time with the dev
# image (same data volume, so the node keeps its chain and catches up).
# After every step the replaced node must reach the network frontier and
# the whole network must stay on one chain. Production gaps are recorded
# per step so missed slots can be attributed to the restart window.
#
#   test/devnet/mixed-rolling.sh [evidence-dir]
#
# COMPOSE_EXTRA works like in mixed-up.sh (space-separated overlay paths).
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT="${1:-$ROOT/results/mixed-rolling-$(date -u +%Y%m%d-%H%M%S)}"
mkdir -p "$OUT"
V10="${V0010_IMAGE:-go-zenon-devnet:v0.0.10}"
DEV="${DEV_IMAGE:-go-zenon-devnet:latest}"

python3 test/devnet/genesis.py >/dev/null
DEVNET_GENESIS="$ROOT/test/devnet/genesis/all-off.json"
export DEVNET_GENESIS
EXTRA=""
for f in ${COMPOSE_EXTRA:-}; do
  EXTRA="$EXTRA -f $f"
done

# current image per service; everything starts on v0.0.10
PILLAR_IMAGE="$V10"; PILLAR2_IMAGE="$V10"; PILLAR3_IMAGE="$V10"
RPC_IMAGE="$V10"; OBSERVER_IMAGE="$V10"; SYNCNODE_IMAGE="$V10"
export PILLAR_IMAGE PILLAR2_IMAGE PILLAR3_IMAGE RPC_IMAGE OBSERVER_IMAGE SYNCNODE_IMAGE

compose() {
  # shellcheck disable=SC2086
  docker compose -f docker-compose.yml -f test/devnet/compose.mixed.yml $EXTRA "$@"
}

log() { echo "$(date -u +%H:%M:%S) $*" | tee -a "$OUT/events.log"; }

docker compose --profile sync down -v >/dev/null 2>&1 || true
compose up -d --no-build pillar pillar2 pillar3 rpc observer
log "all five nodes on $V10"
python3 test/devnet/mixed-check.py wait --height 30 >> "$OUT/events.log" 2>&1
python3 test/devnet/mixed-check.py check --window 30 > "$OUT/step0-all-v0010.json"
log "baseline (all v0.0.10): $(python3 -c "import json;d=json.load(open('$OUT/step0-all-v0010.json'));print('oneChain',d['oneChain'],'ok',d['ok'],'producers',d['producers'])")"
[ "$(python3 -c "import json;print(json.load(open('$OUT/step0-all-v0010.json'))['ok'])")" = True ] || { log "FAIL at baseline"; exit 1; }

i=0
for svc in pillar pillar2 pillar3 rpc observer; do
  i=$((i + 1))
  var="$(echo "${svc}_IMAGE" | tr a-z A-Z)"
  eval "$var=\"$DEV\""
  export PILLAR_IMAGE PILLAR2_IMAGE PILLAR3_IMAGE RPC_IMAGE OBSERVER_IMAGE SYNCNODE_IMAGE
  log "step $i: replacing $svc with $DEV"
  compose up -d --no-deps --force-recreate "$svc" >/dev/null
  python3 test/devnet/mixed-check.py wait-sync --node "$svc" >> "$OUT/events.log" 2>&1
  python3 test/devnet/mixed-check.py check --window 30 > "$OUT/step$i-$svc.json"
  ok="$(python3 -c "import json;print(json.load(open('$OUT/step$i-$svc.json'))['ok'])")"
  log "step $i: $svc on dev, check ok=$ok"
  [ "$ok" = True ] || { log "FAIL at step $i ($svc)"; exit 1; }
done

python3 test/devnet/mixed-check.py check --window 60 > "$OUT/final.json"
log "final: all five on dev, $(python3 -c "import json;d=json.load(open('$OUT/final.json'));print('oneChain',d['oneChain'],'gaps>15s',d['gapsOver15s'])")"
log "rolling upgrade PASS (evidence in $OUT)"
