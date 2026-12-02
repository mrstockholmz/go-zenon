#!/bin/sh
# Drive both arms of the contract-receive-rules case
# (test/e2e/receiverules_test.go, overlay test/devnet/tamper/):
#
#   gate arm:  ZNN_RENEWAL_GATE_HEIGHT=12 on all nodes, tamper at 20 on
#              pillar3 — the poisoned momentum must be refused with
#              "account-block base/total plasma must be zero".
#   stock arm: no gate env, tamper at 20 — the identical poisoned momentum
#              must be accepted everywhere (pre-renewal behavior).
#
# Each arm starts from an empty chain on the all-off genesis with the
# tamper image, runs the go case, and tears the net down. Evidence (go
# test output + coverage rows) lands in the evidence dir.
#
#   test/devnet/receiverules-run.sh
#
# Env:
#   COMPOSE_EXTRA   extra compose files, e.g. a host port remap (the
#                   tamper compose overlay is always added first)
#   E2E_RPC         driver endpoints (default the test's own default)
#   EVIDENCE        evidence dir (default docs/test-results/2026-12-02-receive-rules)
#   SKIP_BUILD=1    reuse an existing go-zenon-devnet-tamper:latest image
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
EVIDENCE="${EVIDENCE:-$ROOT/docs/test-results/2026-12-02-receive-rules}"
mkdir -p "$EVIDENCE"

if [ "${SKIP_BUILD:-0}" != 1 ]; then
  TAMPER=1 test/devnet/build-image.sh
fi

export COMPOSE_EXTRA="test/devnet/compose.tamper.yml ${COMPOSE_EXTRA:-}"

run_arm() {
  arm="$1"; gate="$2"; tamper="$3"
  echo "=== receive-rules arm: $arm (gate='${gate:-off}' tamper-at=$tamper) ==="
  ZNN_RENEWAL_GATE_HEIGHT="$gate" ZNN_TAMPER_RECEIVE_PLASMA="$tamper" \
    DEVNET_IMAGE=go-zenon-devnet-tamper:latest \
    test/devnet/up.sh all-off
  rc=0
  E2E_FAULT=1 E2E_RECEIVERULES_ARM="$arm" \
    E2E_COVERAGE="$EVIDENCE/coverage-$arm.tsv" \
    go test -tags e2e -count=1 ./test/e2e/ -run TestContractReceiveRules -v -timeout 20m \
    > "$EVIDENCE/$arm.log" 2>&1 || rc=$?
  tail -n 25 "$EVIDENCE/$arm.log"
  test/devnet/down.sh >/dev/null 2>&1 || true
  if [ "$rc" != 0 ]; then
    echo "arm $arm FAILED (rc=$rc); full log $EVIDENCE/$arm.log" >&2
    exit "$rc"
  fi
  echo "=== arm $arm PASS ==="
}

run_arm gate 12 20
run_arm stock "" 20
echo "both arms PASS; evidence in $EVIDENCE"
