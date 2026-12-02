# Invalid-momentum injector (TEST-PLAN.md X-5, verifier-rule V-4/V-5)

`handler.go.in` is `protocol/handler.go` plus one LAB-ONLY block: with
`ZNN_INJECT_INVALID=<count>` set, the node waits until it is in sync and
then gossips `<count>` crafted momentums, one per frontier advance. Each is
structurally valid (passes the fetcher's structural pre-check) but invalid
in the way `ZNN_INJECT_MODE` selects; the node never inserts a craft
itself.

Modes (`ZNN_INJECT_MODE`, default `producer`):

- `producer` — X-5: empty content, the correct empty-patch changes hash, a
  fresh unelected producer key. The import-time producer check refuses it.
- `changeshash` — V-4 (`momentum.changesHash`): like `producer`, but the
  advertised changes hash is a fixed wrong value. The import-time
  changes-hash check refuses it; that check runs before the producer
  check, so the verdict names the changes hash.
- `bytebound` — V-5 (`momentum.contentByteBound`): the content's prefetched
  blocks exceed the 8 MiB byte bound (9 user-send blocks × 1 MiB data).
  The fetcher's raw pre-check refuses it. `ZNN_INJECT_CONTROL=<n>`
  interleaves n control crafts (same shape, 1 KiB blocks) that pass the
  byte-bound stage and are refused later — the discrimination.

The craft mirrors the frontier momentum's version, so the same build serves
the all-off net (version 1) and a dynamic-plasma net (version 2 with floor
prices).

The X-5 case (`test/e2e/invalidrelay_test.go`) runs this build as a sixth
node on the mixed-version devnet, bootstrapped only to the v0.0.10 nodes.
v0.0.10 propagates a gossiped momentum before importing it (its fetcher
validator is a no-op), so the invalid momentum reaches the dev nodes
through honest v0.0.10 relayers. The case asserts the dev nodes reject it
and no honest relayer is quarantined.

The V-4/V-5 cases (`test/e2e/momentumrules_test.go`) run it on the stock
five-node devnet (all-off and dp-legacy respectively), gossiping directly
to the stock nodes — the item under test is the verifier rule, not the
relay path.

Build the image and run the cases:

```sh
INJECT=1 test/devnet/build-image.sh        # go-zenon-devnet-inject:latest
test/devnet/mixed-up.sh                    # X-5: the mixed devnet (all-off)
E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestInvalidMomentumRelay -v
test/devnet/up.sh all-off                  # V-4
E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestMomentumChangesHashRefused -v
test/devnet/up.sh dp-legacy                # V-5
E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestMomentumContentByteBoundRefused -v
```

Scope, stated honestly:

- The overlay is the LEGACY devp2p handler. On variants where the libp2p
  backend is live (any spork past the libp2p height) the injector's gossip
  does not leave the node; the cases skip there, like the N-5 fault peer.
- The V-5 byte-bound rule exists only under dynamic plasma; V-5 therefore
  runs on the dp-legacy variant (dynamic-plasma at 0, no libp2p). v0.0.10
  does not know the dynamic-plasma spork, so no mixed net can run V-5.
- The overlay is never compiled without `go build -overlay` and never
  activates without the env var; stock images and nodes are unaffected.
- X-5 isolation is network-level, not config-level: devnet discovery tells
  every node about every other node, so on the shared devnet network the
  dev nodes dial the injector inbound and the relay path is not proven.
  The X-5 case therefore attaches the injector and the v0.0.10 nodes to a
  dedicated docker network (the seeders in docker/devnet/inject/config.json
  point at its addresses) and detaches them again when it is done. V-4/V-5
  need no isolation; their injector config (written by the test) bootstraps
  to the stock nodes.
