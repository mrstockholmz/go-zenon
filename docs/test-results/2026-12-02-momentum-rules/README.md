# Momentum verifier rules V-4 and V-5 — 2026-12-02

Host: Debian 13, linux/amd64, docker 26.1.5. Branch `test/mixed-version`
(`c0673ad` plus the injector modes and the two cases, this commit).

These two runs close the momentum verifier-rule rows `momentum.changesHash`
(V-4) and `momentum.contentByteBound` (V-5) of `test/inventory/coverage.tsv`.
Both reuse the X-5 injector overlay (`test/devnet/inject/`), extended with a
`ZNN_INJECT_MODE` selector (`producer` = the X-5 craft, `changeshash`,
`bytebound`, `bytebound-control`). The injector image for these runs:
`go-zenon-devnet-inject:latest`, `znnd version`
v0.0.10-alphanet-739-gc0673ad+inject, znnd sha256
68f6e8dfcc1612db2109b50933b6d493e9bd30a5c0ee52ac06e00a47e0b6402d.

Both cases are run-level like X-5: a craft that arrives while a node is
mid-sync is dropped silently, so no per-craft guarantee is possible; the
cases assert at least one craft of each kind refused with the expected
verdict, the discriminating control refused with a *different* verdict, no
peer quarantined, the crafts on no chain, and one chain at the end.

## V-4 — changesHash (all-off genesis, `v4-changeshash.log`)

Three `changeshash` crafts (the X-5 producer craft with a fixed wrong
`ChangesHash`, signed by a fresh unelected key) and two `producer`
controls, gossiped to the stock five-node devnet (all sporks off). The
changes-hash check runs before the producer check in
`momentumTransactionVerifier.all()`, so the craft never reaches the
producer verdict.

Result: PASS (142.5 s and 207.8 s, two consecutive runs; run 1 quoted
here). 6 import refusals with
`rejected: momentum changes-hash is different than the one computed`
across pillar, rpc and observer, every one naming the injector peer
`2dc4e022…` as deliverer; 4 control refusals with
`rejected: momentum producer is invalid` and none with the changes-hash
verdict; no `quarantining peer` line on any node; neither craft on any
chain; the five nodes agreed on one chain 17 s after the last injection.

## V-5 — contentByteBound (dp-legacy genesis, `v5-bytebound.log`)

`contentByteBound()` runs inside the fetcher pre-check (`content()` in
`verifier/momentum.go`) and only when the DynamicPlasma spork is active at
the parent momentum — so this case runs on the new `dp-legacy` genesis
variant (`dynamic-plasma` from genesis, legacy transport: the only
DP-active variant the legacy-only injector can join).

Three `bytebound` crafts (DP v2 momentum, one user-send block with ~8.5 MB
`Data`, serialized over the 8 MiB `MaxMomentumContentBytes`, fusion/work
prices set to the 1000 floor so the craft is well-formed otherwise) and
three `bytebound-control` crafts (identical shape, small `Data`). The two
kinds differ only in block size: a fat craft must die at the byte-bound
pre-check, a control craft must pass it and die later — at import, where
the VM refuses the fake blocks' fused plasma.

Result: PASS (112.0 s, 155.0 s and 219.7 s, three consecutive runs). Run
1: 5 pre-check refusals `momentum content is too big` (pillar3, rpc,
observer); 8 control crafts refused past the bound at import with
`rejected: not enough plasma on account`; runs 2 and 3: 8/3 and 7/5 fat vs
control, same verdicts. Every refusal names the injector peer as
deliverer; no `quarantining peer` line; the crafts on no chain; one chain
17 s after the last injection.

## Regression

The injector refactor touches the shared producer path, so X-5
(`TestInvalidMomentumRelay`) was re-run on the mixed net after the change:
PASS (166.7 s) — 3 crafts relayed through [pillar2 observer] to
[pillar pillar3 rpc], no peer quarantined, one chain at height 14
(`x5-regression.log`).

## Files

- `v4-changeshash-run1.log`, `v4-changeshash.log` — V-4 runs 1 and 2.
- `v5-bytebound-run1.log`, `v5-bytebound.log` — V-5 runs 1 and 3 (run 3
  is the token-recording run; run 2 passed with the same verdicts, 8/3).
- `x5-regression.log` — the X-5 re-run after the injector refactor.
- `coverage-run.tsv` — the coverage rows these runs wrote
  (`test/inventory/record.py` input).
