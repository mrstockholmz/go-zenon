# Contract-receive tamper + renewal-gate overlay (verifier-rule `account_block.plasmaFields`)

`broadcaster.go.in` is `protocol/broadcaster.go` plus one LAB-ONLY block,
and `zz_lab_renewal_gate.go.in` is a new file for package
`vm/embedded/definition`; both are compiled only through the build overlay
(`TAMPER=1 test/devnet/build-image.sh`) and activate only through env vars
on the running container.

- `ZNN_TAMPER_RECEIVE_PLASMA=<height>` (all three pillars): the first
  own momentum at or past `<height>` that carries a ContractReceive is
  broadcast with that receive poisoned (`TotalPlasma = 1`; the field is
  serialized but excluded from `ComputeHash`, so the momentum hash, the
  content headers, the changes hash and the producer signature all stay
  honest). The poison is applied to the prefetched broadcast copy in
  `CreateMomentum`, *after* the momentum is committed locally — the
  tampering node's own chain stays clean, and the poison exists only on
  the wire. Fires once per process per pillar.
- `ZNN_RENEWAL_GATE_HEIGHT=<height>` (all nodes): lowers
  `CommunitySporkAddressRenewalStartHeight` so the devnet crosses the
  height from which the contract-receive rules apply at momentum
  insertion. Unset = stock 14,567,887 (the rules never fire on a devnet).

## Why the tamper sits at the broadcast, not at production

The rules refuse a contract receive with non-zero plasma fields when a
momentum is inserted (`verifier/account_block.go`, `plasmaFields`, gated
on the renewal height). A receiver can only observe the poisoned field
if the poisoned bytes reach it — and no tamper at production achieves
that:

- The producer's momentum transaction is built from the VM's changes,
  and for a ContractReceive the VM *regenerates* the receive
  deterministically (`vm/vm.go` `applyBlock` → `generateEmbeddedReceive`)
  and only compares the regenerated `ChangesHash`/hash against the
  supplied block — both exclude the plasma fields, so a poisoned supplied
  block passes and the committed patch carries the regenerated clean
  bytes.
- `CreateMomentum` then broadcasts `store.PrefetchMomentum(...)`, the
  committed bytes, not the `detailed` it was handed. A poisoned detailed
  is discarded before the wire.

So the poison must be applied to the prefetched copy between the commit
and `BroadcastMomentum` — exactly where this overlay puts it. The
receiving side then runs the rule on the wire bytes:
`insertMomentum` → `ApplyBlockInMomentum` → `enoughPlasma` returns early
for embedded addresses (it never rewrites the fields on a receive) → the
regeneration check passes (hash-consistent) → the transaction verifier's
`plasmaFields` sees `TotalPlasma = 1` and refuses with
`ErrABPlasmaMustBeZero` when the gate is crossed.

## What the case asserts

The case (`test/e2e/receiverules_test.go`, driver
`test/devnet/receiverules-run.sh`) runs the stock five-node devnet on the
all-off genesis twice:

- **gate arm** (`ZNN_RENEWAL_GATE_HEIGHT=12`, tamper at 20): at least one
  honest node refuses the poisoned momentum at import with
  `account-block base/total plasma must be zero`, naming the delivering
  peer; no peer is quarantined (the fetcher is built without the
  quarantine hook — gossip deliverers are usually honest relayers); the
  refusal is remembered against the poisoned *bytes*
  (`candidateKey` covers the serialized blocks, so the clean re-serve has
  a different key); the network heals — the refused nodes re-fetch the
  momentum from the producer's clean committed store — and the receive is
  on every chain in its clean canonical form (`usedPlasma == 0`). The
  poison never cements.
- **stock arm** (no gate env, tamper at 20): the identical poisoned
  momentum is accepted by every node — no refusal anywhere. The served
  poison is visible receiver-side: the forced pool insert replaces the
  locally generated clean copy with the served bytes ("a forced insert
  carries the copy the momentum was built from"), which the case asserts
  from the pool's `replacing account-block with different bytes but same
  identifier` log line. The committed receive is still the clean
  canonical form (`usedPlasma == 0`) on every chain: the committed
  account-block bytes come from the applied changes patch, which the VM
  built from the regenerated receive, so the poison never cements even
  below the gate. What the gate changes is that the momentum is refused
  instead of absorbed. Same binary, same tamper, same wire bytes; only
  the gate differs.

Run it:

```sh
TAMPER=1 test/devnet/build-image.sh     # go-zenon-devnet-tamper:latest
test/devnet/receiverules-run.sh         # both arms, evidence in docs/test-results/
```

Scope, stated honestly:

- The tamper sits in the broadcaster, so it is transport-independent;
  the case still runs on the all-off genesis (legacy transport) because
  that is the variant the rest of the lab cases use. A libp2p variant is
  a compose choice, not a code change.
- Only the receive's own plasma field is poisoned. The descendant-binding
  arm of the rules (a descendant's hash/credentials/zero-fields) is
  unit-covered (protocol/zz_sec_descendant_gate_test.go,
  protocol/chain_bridge_extension_rejection_test.go) and its
  state-changing crafts hit the VM regeneration wall; a zero-field
  descendant craft is a possible follow-up with the same overlay.
- The stock arm commits a poisoned receive to the stock net's canonical
  chain. That is the pre-renewal behavior the gate exists to bound,
  reproduced on a throwaway net that is torn down after the run.
