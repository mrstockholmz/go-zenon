# N-10 smoke 2 — PASS (fixed harness)

10-minute partition-targeted smoke of `test/devnet/chaos-run.sh` on a fresh
mixed devnet (2026-12-03 02:17:33Z → 02:27Z), run with
`CHAOS_ACTIONS=partition` so the path that failed smoke 1 is exercised on
every action.

4 partition actions (observer 82 s, pillar3 77 s, observer 110 s, rpc 81 s),
all reverted with the pre-flight IP pinned (`docker network connect --ip`).
Every node kept its static compose address through every partition
(verified after each action), all five nodes re-synced to state 2 at height
67 within the 600 s settle window, final `mixed-check.py check` ok, zero
panic/fatal lines in any container log since start. `result.json`:
`{"case": "N-10", "verdict": "PASS", ...}`.

Files: `chaos.jsonl` (actions), `soak.jsonl` (30 s checker rounds,
including error rounds while the rpc node was partitioned — expected, not
gated), `final-check.json`, `<node>.log` (full container logs since start),
`restarts-before/after.txt`, `result.json`.

The 24 h N-10 run uses the default action pool (restart/pause/partition
weighted 3/3/2, gaps 120–300 s); its evidence lands in
`docs/test-results/2026-12-03-chaos-n10/` when collected.
