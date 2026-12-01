# Mixed-version devnet runs (test plan L5: X-1, X-2, X-3) — 2026-12-01

Host: Debian 13, linux/amd64, docker 26.1.5. Branch `test/mixed-version`
on top of `testing/framework` (`abe1fa6`).

Images:

- dev: `go-zenon-devnet:latest`, built by `test/devnet/build-image.sh` from
  `abe1fa69ab60fdf6e90ba96f80eaf658a8e2a846`
  (`znnd version`: v0.0.10-alphanet-734-gabe1fa6, go1.24.1).
- v0.0.10: `go-zenon-devnet:v0.0.10`, built by
  `test/devnet/build-image-v0010.sh` from the **official v0.0.10 release
  binary** (zenon-network/go-zenon-releases), sha256
  `8c6c2bad66a632be9ae67d53c4cceffab5b2422ae800bd9cfe1ee4315beacd66`
  (GPG-verified release checksum), `znnd version`: v0.0.10, go1.24.1.
  Both images carry the same `docker/devnet` directory, so both versions
  run with identical devnet constants (L5 requirement).

Topology (X-1): the stock five-node devnet on the `all-off` genesis (no
sporks — the only shipped variant both binaries can run; a genesis spork
the binary lacks halts it at enforcement, which is case X-4, covered by
`test/e2e/sporkhalt_test.go`). `pillar`, `pillar3`, `rpc` on dev;
`pillar2`, `observer` on v0.0.10. Both versions produce momentums
(pillar2 = producer `z1qz9zr5…rn2un`) and both follow the chain. The plan's
"6 dev pillars and 6 v0.0.10 pillars" needs a 12-pillar genesis, which the
genesis tooling does not render yet; this run uses the stock 3-pillar
genesis with the producers split across the versions.

## X-1 — one chain, cross-version production and acceptance

`x1-check-initial.json`: all five nodes at the same height with the same
momentum hash, all sync state 2, all three pillars producing, no container
restarts. A dev-produced momentum that v0.0.10 would reject would fork the
v0.0.10 nodes off; identical hashes at the same height on both versions is
the acceptance proof.

Base-function driver: `go test -tags e2e ./test/e2e -run TestLedger`
(E2E_RPC at the dev rpc node) — **PASS, 431 s** on the mixed network
(sends, receives, fused-plasma/PoW cases, and the refusal series, with
v0.0.10 nodes producing and validating throughout).

Soak: `mixed-check.py soak` for 6 hours (the plan's proposed X-1 length),
one check every 30 s, the TestLedger driver every 30 min. **Running at the
time of this commit; the result is appended below and in `x1-soak.jsonl`.**

## X-2 — RPC response diff, dev vs v0.0.10

`x2-diff.json` (`mixed-check.py diff`, dev rpc vs v0.0.10 observer, same
read-only methods on both): **no unintended differences.** Intended ones:

- `embedded.plasma.getVariables` exists only on dev (-32601 on v0.0.10) —
  the Dynamic Plasma variables getter, new on dev.
- dev momentum JSON carries `nextWorkPrice`/`nextFusionPrice` (always 0 on
  an all-off chain); v0.0.10 omits the fields.
- Node-local fields differ as they must: `stats.processInfo` version
  strings, `stats.osInfo` platform facts (the images have different base
  images by design), `stats.networkInfo` own public key, and the pillar
  `currentStats`/`rank`/`weight` epoch accounting (the same node-local
  class the M-1 mainnet differ normalizes).

## X-3 — rolling upgrade, all v0.0.10 → dev one node at a time

`x3-events.log`, `x3-step*.json`, `x3-final.json`
(`mixed-rolling.sh`): all five nodes started on the v0.0.10 image, then
replaced one at a time with the dev image (same data volume). Every
replaced node re-synced to the network frontier in ~6 s (state 2, within 1
of the frontier) and every per-step check passed: one chain, all producers
active, no container exits. The only momentum gaps over 15 s are at
heights 1/2/4 (initial peering after genesis), none in any replacement
window — no fork, no missed slot beyond the restart. Caveat: on the
devnet's 10 s cadence a ~6 s restart does not span a full slot, so this
run cannot show a missed slot at all; the pass criterion is "no missed
slot beyond the restart".

## X-5 — relay of an invalid momentum through v0.0.10 nodes to dev nodes

`x5-invalidrelay.log` (full test output), `x5-node-evidence.log` (the key
node-log lines), test `test/e2e/invalidrelay_test.go` (the findings are in
its doc comment). A sixth node (the injector, dev build + a LAB-ONLY overlay that
activates only with `ZNN_INJECT_INVALID` set) peers **only** with the two
v0.0.10 nodes on a dedicated docker network and gossips 3 structurally
valid but consensus-invalid momentums (fresh unelected producer key, so
the producer-election check rejects them). Pass criteria: no honest peer
quarantined; the invalid momentums on no node's chain; the network back
to one chain.

Result (PASS, 240 s): crafts at heights 4067/4068/4072. Two of the three
crafts were relayed by both v0.0.10 nodes (`propagated momentum to
peers`) and refused by all three dev nodes with the clean
`momentum producer is invalid` verdict, delivered by the v0.0.10 relayer;
the third was relayed and refused by pillar2 but silently dropped by the
dev nodes (arrived mid-sync with an unknown parent — no verdict line, a
normal fetcher behaviour the test asserts around at run level). Zero
`quarantining peer` lines on all five nodes; the canonical momentum at
each craft's height differs from the craft (one craft is hash-identical
to the elected producer's legitimate same-slot momentum — the momentum
hash does not commit to the producer key — and the producer-aware check
confirms the craft itself is not on the chain); one chain 1m21s after
the last injection.

Secondary observation (liveness, not safety): the injection window
correlates with transient production forks on this 10 s-slot 3-producer
devnet (a one-block fork healing in ~1 min, a three-way fork healing in
~5 min across runs); without injection the same net held one chain at
600/600 checks over 6 h. The crafts enter no chain — the forks are
legitimately produced momentums racing while the extra peer and the
refusal/sync churn disturb slot timing. Details in the test's doc comment.

## Not covered here

- X-4 (spork activated on the mixed network): covered by
  `test/e2e/sporkhalt_test.go` (S-4/X-4, PR #19).
