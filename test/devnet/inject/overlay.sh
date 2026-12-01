#!/bin/sh
# Print the Go build overlay that turns a source tree into the
# invalid-momentum injector build. Usage: overlay.sh <source-root>
# [root-as-the-build-sees-it]
#
# The overlay replaces protocol/handler.go with handler.go.in: the same file
# plus the ZNN_INJECT_INVALID-gated injector for TEST-PLAN.md X-5 (relay of
# an invalid momentum through v0.0.10 nodes to dev nodes). Nothing is
# compiled in unless the overlay is passed explicitly (go build -overlay /
# docker build argument), and the injector only activates when the
# ZNN_INJECT_INVALID env var is set on the running container, so stock
# images and stock nodes are unaffected.
#
# Scope: this is the LEGACY devp2p handler. It only affects peers talking
# the legacy backend, which is what the all-off variant (the only genesis
# both v0.0.10 and dev can run) uses. See README.md in this directory.
set -eu
ROOT="$1"; SEEN="${2:-$1}"
cat <<JSON
{"Replace": {
  "$SEEN/protocol/handler.go": "$SEEN/test/devnet/inject/handler.go.in"
}}
JSON
