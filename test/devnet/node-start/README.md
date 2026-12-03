# O-5 fixture: key file written by v0.0.10

`keyfile-v0.0.10.json` is the O-5 compat artifact: a wallet key file
written by the **v0.0.10** wallet code (`KeyStore.Encrypt` + JSON marshal
at commit `c3e0e88`, the v0.0.10 release source), from the **public**
devnet mnemonic that `cmd/devnet-keygen` also uses, with the public devnet
password `devnet`. The base address is the index-0 derivation
`z1qq9n7fpaqd8lpcljandzmx4xtku9w4ftwyg0mq`, the devnet pillar-0 producer —
the same identity as the committed `docker/devnet/pillar/wallet/` key file,
so the pillar role config unlocks it unchanged.

It is not a secret: the seed and password are public in this repository;
only the salt/nonce/ciphertext bytes are new. It exists so the O-5 compat
arm (`test/devnet/node-start-check.py`) can prove that `dev` opens a key
file whose bytes were produced by the old writer, without needing a v0.0.10
toolchain at run time.

Regenerate (only to re-prove provenance):

    git worktree add --detach /tmp/v0010 c3e0e88
    # scratch main: build wallet.KeyStore from the dev mnemonic,
    # ks.Encrypt("devnet"), json.MarshalIndent — see the O-5 design note
    cd /tmp/v0010 && go run <scratch>.go keyfile-v0.0.10.json
