# Invalid-momentum injector (TEST-PLAN.md X-5)

`handler.go.in` is `protocol/handler.go` plus one LAB-ONLY block: with
`ZNN_INJECT_INVALID=<count>` set, the node waits until it is in sync and
then gossips `<count>` crafted momentums, one per frontier advance. Each is
structurally valid (passes the fetcher's structural pre-check) but
consensus-invalid: it is signed by a freshly generated key, so its producer
is never the elected one and the import-time producer check rejects it.
The node never inserts the momentum itself.

The X-5 case (`test/e2e/invalidrelay_test.go`) runs this build as a sixth
node on the mixed-version devnet, bootstrapped only to the v0.0.10 nodes.
v0.0.10 propagates a gossiped momentum before importing it (its fetcher
validator is a no-op), so the invalid momentum reaches the dev nodes
through honest v0.0.10 relayers. The case asserts the dev nodes reject it
and no honest relayer is quarantined.

Build the image and run the case:

```sh
INJECT=1 test/devnet/build-image.sh        # go-zenon-devnet-inject:latest
test/devnet/mixed-up.sh                    # the mixed devnet (all-off)
E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestInvalidMomentumRelay -v
```

Scope, stated honestly:

- The overlay is the LEGACY devp2p handler. On variants where the libp2p
  backend is live (any spork past the libp2p height) the injector's gossip
  does not leave the node; the case skips there, like the N-5 fault peer.
- The craft hardcodes momentum version 1 (dynamic plasma off), matching
  the all-off genesis both binaries can run.
- The overlay is never compiled without `go build -overlay` and never
  activates without the env var; stock images and nodes are unaffected.
- Isolation is network-level, not config-level: devnet discovery tells
  every node about every other node, so on the shared devnet network the
  dev nodes dial the injector inbound and the relay path is not proven.
  The case therefore attaches the injector and the v0.0.10 nodes to a
  dedicated docker network (the seeders in docker/devnet/inject/config.json
  point at its addresses) and detaches them again when it is done.
