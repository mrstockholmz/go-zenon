#!/bin/sh
# N-10 chaos soak (test plan L7): random restarts, pauses and partitions on
# the mixed-version devnet for MINUTES minutes, then the pass checks:
# one chain at the end (mixed-check.py check) and no panic in any log.
#
#   test/devnet/chaos-run.sh [minutes] [outdir]
#
# Defaults: 1440 minutes (24 h), outdir docs/test-results/<utc-date>-chaos-n10.
# The mixed devnet must be up (test/devnet/mixed-up.sh). A soak checker runs
# alongside and records one JSON line per 30 s round to <outdir>/soak.jsonl;
# the chaos actions go to <outdir>/chaos.jsonl; the verdict to
# <outdir>/result.json. Transient soak failures during chaos windows are
# expected and not gated - the plan's pass criteria are the end state.
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
MINUTES="${1:-1440}"
OUTDIR="${2:-docs/test-results/$(date -u +%Y-%m-%d)-chaos-n10}"
mkdir -p "$OUTDIR"
NODES="pillar pillar2 pillar3 rpc observer"

echo "N-10 chaos soak: $MINUTES minutes, evidence in $OUTDIR"
for n in $NODES; do
  if ! docker inspect -f '{{.State.Running}}' "znnd-devnet-$n" 2>/dev/null | grep -q true; then
    echo "container znnd-devnet-$n is not running - start the mixed devnet first" >&2
    exit 2
  fi
done
START_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
for n in $NODES; do
  docker inspect -f "{{.Name}} {{.RestartCount}}" "znnd-devnet-$n"
done > "$OUTDIR/restarts-before.txt"

# Soak checker alongside the chaos (tolerates unreachable nodes per round).
# Optional base-function traffic during the run (X-1's driver): set
# CHAOS_DRIVER_CMD, e.g. E2E_RPC=http://localhost:37997 go test -count=1 -tags e2e ./test/e2e -run TestLedger
if [ -n "${CHAOS_DRIVER_CMD:-}" ]; then
  python3 test/devnet/mixed-check.py soak --minutes "$MINUTES" --interval 30 \
    --out "$OUTDIR/soak.jsonl" --driver-every "${CHAOS_DRIVER_EVERY:-1800}" \
    --driver-cmd "$CHAOS_DRIVER_CMD" > "$OUTDIR/soak-driver.log" 2>&1 &
else
  python3 test/devnet/mixed-check.py soak --minutes "$MINUTES" --interval 30 \
    --out "$OUTDIR/soak.jsonl" > "$OUTDIR/soak-driver.log" 2>&1 &
fi
SOAK_PID=$!

CHAOS_RC=0
python3 test/devnet/chaos.py --minutes "$MINUTES" --out "$OUTDIR/chaos.jsonl" \
  --min-gap "${CHAOS_MIN_GAP:-120}" --max-gap "${CHAOS_MAX_GAP:-300}" \
  ${CHAOS_SEED:+--seed "$CHAOS_SEED"} ${CHAOS_ACTIONS:+--actions "$CHAOS_ACTIONS"} || CHAOS_RC=$?
wait "$SOAK_PID" || true

# Let every node settle back onto the network, then the pass checks.
SYNC_RC=0
for n in $NODES; do
  python3 test/devnet/mixed-check.py wait-sync --node "$n" --deadline 600 \
    || SYNC_RC=1
done
CHECK_RC=0
python3 test/devnet/mixed-check.py check > "$OUTDIR/final-check.json" || CHECK_RC=1

# No panic in any log since the run started.
PANICS=0
for n in $NODES; do
  docker logs --since "$START_TS" "znnd-devnet-$n" > "$OUTDIR/$n.log" 2>&1 || true
  c=$(grep -ciE 'panic|fatal error' "$OUTDIR/$n.log" || true)
  echo "$n panic/fatal lines: $c"
  PANICS=$((PANICS + c))
done
for n in $NODES; do
  docker inspect -f "{{.Name}} {{.RestartCount}}" "znnd-devnet-$n"
done > "$OUTDIR/restarts-after.txt"

VERDICT=PASS
[ "$CHAOS_RC" -eq 0 ] && [ "$SYNC_RC" -eq 0 ] && [ "$CHECK_RC" -eq 0 ] && [ "$PANICS" -eq 0 ] || VERDICT=FAIL
cat > "$OUTDIR/result.json" <<EOF
{"case": "N-10", "minutes": $MINUTES, "start": "$START_TS",
 "chaosRc": $CHAOS_RC, "syncRc": $SYNC_RC, "checkRc": $CHECK_RC,
 "panicLines": $PANICS, "verdict": "$VERDICT"}
EOF
echo "N-10 verdict: $VERDICT (chaos=$CHAOS_RC sync=$SYNC_RC check=$CHECK_RC panics=$PANICS)"
[ "$VERDICT" = PASS ]
