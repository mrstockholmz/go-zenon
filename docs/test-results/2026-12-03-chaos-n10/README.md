# N-10 — 24 h mixed-version chaos soak (2026-12-03 → 2026-12-04)

Case N-10 (L7) from 0x3639/go-zenon#17: long soak with continuous bounded
chaos on the 5-node mixed-version devnet (3× go-zenon v0.0.10 pillars
+ go-zenon-v1 rpc + go-zenon-v1 observer — see test/devnet/compose*.yml).

Runner: `test/devnet/chaos-run.sh 1440 docs/test-results/2026-12-03-chaos-n10`
with `CHAOS_DRIVER_CMD="E2E_RPC=http://localhost:37997 go test -count=1 -tags e2e ./test/e2e -run TestLedger -timeout 15m"`,
`CHAOS_DRIVER_EVERY=1800`. Started 2026-12-03T02:34:11Z, chaos done
2026-12-04T02:33:05Z, settle + final checks after.

## Verdict: PASS (result.json)

chaosRc=0 syncRc=0 checkRc=0 panicLines=0.

## Numbers

- 321 chaos actions, 0 failed: 121 restart, 113 pause, 87 partition
  (pillar 63, pillar2 73, pillar3 56, rpc 65, observer 64 — uniform).
  Sequential, one action in flight, so never more than one pillar down.
- 2,303 soak rounds (30 s): oneChain=true in 1,855; oneChain=false in 11
  rounds, all transient reads taken while a partition/pause action was in
  flight; the run-level invariant held — after the final settle all five
  nodes report the identical hash at the common height 8,275, sync state 2.
- 773 rounds show >15 s production gaps during chaos windows (expected:
  a paused/partitioned pillar removes its slots); production always
  resumed — no permanent stall, no fork.
- Producer rotation over the last 30 rounds: 254/242/254 across the three
  pillar addresses (no pillar starved by the churn).
- Panic/fatal scan over all five node logs: 0 lines.
- TestLedger driver ran every 30 min alongside (soak-driver.log).

## Files

- result.json — verdict line (case, rc's, panicLines, verdict)
- chaos.jsonl — every action + chaos-start/chaos-done events
- soak.jsonl — per-round cluster state (heights, hashes, oneChain,
  syncStates, producers, gapsOver15s, container states)
- soak-driver.log — TestLedger driver output
- restarts-before.txt — container restart counts before the run
- ../2026-12-03-chaos-n10.out — runner stdout (block-buffered, lags)

## Harness notes

- Partition revert pins the container IP (`docker network connect --ip`);
  a plain reconnect reassigns a pool IP and strands the static-IP peering
  (caught by smoke 1, fixed before this run — see
  ../2026-12-03-chaos-n10-smoke1-fail/).
- The 11 transient oneChain=false rounds are why the verdict asserts
  run-level properties (final common-height hash equality, panic scan)
  rather than per-round success.
