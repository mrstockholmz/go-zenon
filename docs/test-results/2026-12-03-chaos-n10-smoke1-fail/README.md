# N-10 smoke 1 — FAIL (harness bug, detected by the harness; fixed)

15-minute smoke of `test/devnet/chaos-run.sh` on the mixed devnet
(2026-12-03 01:44:49Z → chaos-done 01:58:43Z, 7 actions: 3 restart,
2 pause, 2 partition, all reported ok by docker).

**Verdict: FAIL — and the failure is the harness's own, caught by the
harness's pass checks.** The two partition reverts used a plain
`docker network connect`, which reassigned IPs from the pool instead of the
containers' static compose IPs (pillar2 .12 → .3, rpc .11 → .2; see
`stranded-ips.txt`). The devnet peers by static IP (BootstrapPeers/Seeders
carry 172.30.0.12/13), so rpc was stranded at height 62 (sync state 3,
unreachable by the others and unable to reach pillar2 at its new address)
and pillar2 re-synced from .3. The final `mixed-check.py check` showed
heights {pillar 103, pillar2 83, pillar3 103, rpc 62, observer 103} with
rpc/pillar2 in state 3 — exactly the "not one settled chain" end state N-10
gates on. One chain was never broken (`oneChain: true` at the common
height throughout; no fork, no panic).

A plain-reconnect IP change was confirmed independently on a throwaway
container/network (`.50` → `.2` after disconnect+connect; `.50` kept with
`connect --ip`). Fix in `chaos.py`: the partition revert (and the exit
sweep) pin the pre-flight IP with `docker network connect --ip`.

Also fixed from this run: the soak's per-round print crashed with
`KeyError: 'commonHeight'` on the new error-round record (the soak died at
01:49:36Z instead of recording rpc's unreachability); the print now uses
`.get()`.

Smoke 2 (`../2026-12-03-chaos-n10-smoke2-pass/`) re-runs with both fixes.
