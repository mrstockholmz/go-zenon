# Fast bridge end-to-end verification — 2026-12-11

## Result

**PASS** at commit `078c327bcbdc49f4cfbd97441f8725b445ce65e8` on branch
`test/bridge-flows-fast`, based on go-zenon dev `e4d3b59`.

The new FB-8..FB-15 cases cover guardians, TSS bootstrap/rotation, locked and
owned wrap/update, unwrap/redeem/revoke, owned mint, TSS halt and the unhalt
window, and emergency/guardian recovery. They use real recoverable secp256k1
signatures and independent ABI digest construction. Only tests, test inventory
and documentation changed; no production code changed.

## Live five-node run

Command (from the branch worktree, on the isolated 379xx port block):

```sh
E2E_RPC='http://localhost:37997,http://localhost:37991' \
E2E_NODES='pillar,pillar2,pillar3,rpc,observer' \
E2E_GENESIS="$PWD/test/devnet/genesis/fast.json" \
E2E_COVERAGE=/home/mrstockholmez/.openclaw/workspace/results/m13-bridge-e2e-20261211/run-fast-2.tsv \
go test -overlay build/fast-overlay.json -tags e2e ./test/e2e/ \
  -run '^TestFastBridgeAdmin$' -count=1 -v -timeout 60m
```

Exit 0. `TestFastBridgeAdmin` passed all 15 subtests in 2,829.96 s (whole
package 2,915.754 s including startup). New cases:

- FB-8 189.24 s; FB-9 260.37 s; FB-10 410.53 s; FB-11 239.31 s;
- FB-12 380.51 s; FB-13 90.12 s; FB-14 209.31 s; FB-15 430.56 s.

All 23 publish-refused blocks were absent from committed lookups and every
node's unconfirmed pool on both RPC endpoints and all five containers. Teardown
found a linked chain on every node and zero logged rollbacks (`down-green.out`,
`logs-green/`). The eight error-histogram classes are accounted for: deliberate
wrong-key Halt/ChangeTss/Unwrap negatives (five each), the recurring pillar
worker `not enough plasma on account` background class, and transient
missing-parent/acknowledgement propagation messages; none is a chain failure.

## Static and inventory checks

- `gofmt`, `git diff --check`: clean.
- `go vet -overlay build/fast-overlay.json -tags e2e ./test/e2e`: clean.
- `go test -overlay build/fast-overlay.json -tags e2e -c ./test/e2e`: compiles.
- `go test ./test/e2e -count=1`: no test files without the e2e tag, compiles.
- `go vet ./test/e2e`: clean; `go build ./...`: clean.
- `test/inventory/record.py run-fast-2.tsv`: merged 119 case/item rows.
- `test/inventory/check.sh`: has-case 227 → 239; open items 312 → 300. The
  script still exits 1 because unrelated open inventory remains (expected).

## Discriminating evidence before the green fixture

`PRIOR-FAILURES.md` records the earlier fixture defects and their controls.
In particular, without transferring the custom ZTS owner to the bridge, the
owned wrap burn succeeded but the redeem Mint receive failed with status 2;
after the ownership transfer, supply and user balance increased by exactly the
expected 7 BOW. The first fresh run also proved that the second-hop payment
assertion can fail: its expectation initially used the outer Redeem selector,
whereas the driver correctly attributes the TokenContract payout to the direct
Mint receive. Changing that selector produced the green run.

## Negative-control production mutation

At the same commit, a scratch build removed only the recovered-pubkey equality
check in `CheckECDSASignature` (wrong keys accepted). The unmodified driver
then failed in **FB-9** at `fast_test.go:1572`: the wrong-old-key rotation
returned status 1 where the test requires status 2. Parent failed at 1,019.57 s,
package exit 1 at 1,113.394 s with `-failfast`; FB-1..FB-8 passed and all 20
publish-refused blocks were absent. This is the expected discriminating red
control, not a product failure. See `e2e-signature-mutation.log`,
`manifest-signature-mutation.txt`, `image-signature-mutation.out`, and
`down-signature-mutation.out`. The mutation exists only in the scratch worktree
`~/worktrees/m13-bridge-e2e-sigmut`, never in the PR branch.
