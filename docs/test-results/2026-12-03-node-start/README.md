# O-5 + O-8 node-start cases (L7) — 2026-12-03

Driver: `test/devnet/node-start-check.py` (single containers from
`go-zenon-devnet:o5`, built from branch head `5a6d3d4` = base `abe1fa6` +
test-only commits; binary commit-verified at build). No devnet network, no
p2p ports; host ports 38021/38022. Fixture:
`test/devnet/node-start/keyfile-v0.0.10.json` (written by the v0.0.10
wallet code at `c3e0e88`; see the README there). Two full passes: `run1/`,
`run2/` — every arm PASS in both (`result.json` per run; `<arm>.log` =
container stdout/stderr, `<arm>.zenon.log` = the node's file log via
`docker exec`, empty for arms whose container had already exited).

## O-5 — key files (#186, #207, #258)

| arm | result | evidence |
|---|---|---|
| compat: v0.0.10-written keyfile under dev | **opens** — RPC up, producer unlocked, no `unable to` line | run1/compat.log |
| wrongpass (control) | exit 1, `the key store could not be decrypted with the provided password` | run1/wrongpass.log |
| malformed nonce (2 bytes) | exit 1, `the provided key store could not be found in the data directory` | run1/nonce.log |
| wrong baseAddress | exit 1, `unable to open KeyFile. Its base address does not match its key` | run1/baseaddress.log |
| truncated file (200 B) | exit 1, same not-found line | run1/truncated.log |
| wrong version (2) | exit 1, same not-found line | run1/version.log |

No panic in any arm. The compat + wrongpass pair discriminates the unlock
path: the same wallet bytes start the node with the right password and
refuse with the wrong one.

**Finding (diagnostics, not safety):** a keyfile that exists but fails the
shape checks (nonce/version/cipher/KDF/JSON) is reported as *missing*, not
corrupt. The manager's wallet-dir scan discards the per-file `ReadKeyFile`
error (`wallet/manager.go`: `keyFile, _ := ReadKeyFile(absFilePath)`), so
`GetKeyFile` returns `ErrKeyStoreNotFound` and that is all the operator
sees — stderr and the file log alike. The specific
`ErrKeyFileInvalidNonce`/`ErrKeyFileInvalidVersion` values added by #186
fire only at the `ReadKeyFile` unit level; no node-start path surfaces
them. The baseAddress (#258) and wrong-password errors do surface
verbatim, because those files pass the shape scan and fail later, in
`Decrypt`.

Coverage recorded (`E6:O-5`): `wallet.ErrKeyFileAddressMismatch`,
`wallet.ErrKeyStoreNotFound` — the two errors the node actually surfaces.
The swallowed `ErrKeyFileInvalid*` rows are deliberately **not** recorded:
no live path reaches them.

## O-8 — spork-address binding (#286)

| start | result |
|---|---|
| first, stock genesis (`SporkAddress` z1qq9n7f…) | starts; file log `binding chain database to genesis spork address … z1qq9n7f…` |
| same datadir, same genesis | starts (binding matches) |
| same datadir, genesis with `SporkAddress` → z1qqvwzz… | **refused**, exit 1: `database was initialized with z1qq9n7f… but the genesis config has z1qqvwzz…. Restore SporkAddress z1qq9n7f… in the genesis config, or remove the database manually to start a new chain: the genesis spork address differs from the one this database was initialized with` |
| fresh datadir, changed genesis (control) | starts; binds to z1qqvwzz… — the changed genesis is valid, the refusal is the binding |

The changed genesis keeps the stock height-1 momentum hash (the hash does
not commit to the spork address), so the refusal is purely the node-local
binding — exactly the #286 mechanism.

**Framework gap (for the PR description):** `chain.ErrSporkAddressMismatch`
has no row in `test/inventory/coverage.tsv` and cannot be derived by
`test/inventory/inventory.sh`: its sed matches only indented var-block
entries, while `chain/chain.go` declares it as a top-level one-line
`var ErrSporkAddressMismatch = errors.New(…)`. O-8 therefore records no
token; every other declared error in a one-line top-level `var` is
invisible to the inventory the same way.

## Reproduce

    IMAGE=go-zenon-devnet:o5 test/devnet/build-image.sh   # or any dev image
    python3 test/devnet/node-start-check.py --case all --out <evidence-dir>
