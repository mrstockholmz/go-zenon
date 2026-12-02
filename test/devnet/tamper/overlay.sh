#!/bin/sh
# Print the Go build overlay that turns a source tree into the
# contract-receive-rules tamper build. Usage: overlay.sh <source-root>
# [root-as-the-build-sees-it]
#
# The overlay does two things:
#
#   1. Replaces protocol/broadcaster.go with broadcaster.go.in: the same
#      file plus the ZNN_TAMPER_RECEIVE_PLASMA-gated tamper that poisons
#      one ContractReceive (TotalPlasma = 1 under an honest hash) in the
#      broadcast copy of an own momentum, for the verifier-rule case
#      account_block.plasmaFields. The poison lands after the commit and
#      the prefetch, so the tampering node's own chain stays clean and
#      only the wire bytes are poisoned — the one place the rules can
#      observe them (see README.md).
#   2. Adds vm/embedded/definition/zz_lab_renewal_gate.go (the source tree
#      has no such file; the overlay maps the not-existing path to
#      zz_lab_renewal_gate.go.in), whose init() lowers
#      CommunitySporkAddressRenewalStartHeight when ZNN_RENEWAL_GATE_HEIGHT
#      is set, so a devnet can cross the height from which the
#      contract-receive rules apply at insertion.
#
# Nothing is compiled in unless the overlay is passed explicitly
# (go build -overlay / the TAMPER=1 lane of test/devnet/build-image.sh),
# and neither piece activates without its env var on the running
# container, so stock images and stock nodes are unaffected.
set -eu
ROOT="$1"; SEEN="${2:-$1}"
cat <<JSON
{"Replace": {
  "$SEEN/protocol/broadcaster.go": "$SEEN/test/devnet/tamper/broadcaster.go.in",
  "$SEEN/vm/embedded/definition/zz_lab_renewal_gate.go": "$SEEN/test/devnet/tamper/zz_lab_renewal_gate.go.in"
}}
JSON
