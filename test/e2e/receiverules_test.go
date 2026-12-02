//go:build e2e

package e2e

import (
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/zenon-network/go-zenon/common/types"
	"github.com/zenon-network/go-zenon/vm/constants"
	"github.com/zenon-network/go-zenon/vm/embedded/definition"
)

// TestContractReceiveRules is the verifier-rule case
// account_block.plasmaFields: from the community-spork renewal height, a
// contract receive whose BasePlasma/TotalPlasma is non-zero is refused at
// momentum insertion with ErrABPlasmaMustBeZero — even though the field is
// excluded from ComputeHash, so the receive carries an honest hash,
// honest content headers, an honest changes hash and a valid producer
// signature. Below that height the identical momentum is committed as
// every node committed it before the rules existed.
//
// An honest producer never emits such a receive, and no tamper at
// production can put one on the wire: the producing VM regenerates
// contract receives deterministically and the broadcaster re-prefetches
// the committed bytes, so a poisoned block object never leaves the
// producer (see test/devnet/tamper/README.md). The case therefore poisons
// the broadcast copy itself, in the tamper overlay
// (test/devnet/tamper/): whichever pillar broadcasts the first
// receive-bearing momentum at or past the armed height
// (ZNN_TAMPER_RECEIVE_PLASMA) sends it with TotalPlasma = 1 while its own
// committed chain stays clean. The gate overlay lowers
// CommunitySporkAddressRenewalStartHeight (stock 14,567,887, unreachable
// on a devnet) via ZNN_RENEWAL_GATE_HEIGHT so the net can cross it.
//
// The case runs twice, driven by test/devnet/receiverules-run.sh:
//
//	gate arm (ZNN_RENEWAL_GATE_HEIGHT=12, tamper at 20): at least one
//	  honest node refuses the poisoned momentum at import with
//	  "account-block base/total plasma must be zero", naming the
//	  delivering peer; no peer is quarantined (the fetcher has no
//	  quarantine hook); the refusal is remembered against the poisoned
//	  bytes only, so the receivers heal by re-fetching the momentum from
//	  the producer's clean store, and the receive ends on every chain in
//	  its clean canonical form (usedPlasma == 0): the poison never
//	  cements; ordinary contract activity keeps working.
//	stock arm (no gate env, tamper at 20): the identical poisoned
//	  momentum is accepted by every node — no refusal anywhere — and the
//	  receiver-side trace of the served poison is the pool's "replacing
//	  account-block with different bytes but same identifier" line (the
//	  forced insert takes the served bytes into the pool). The committed
//	  receive is still the clean canonical form (usedPlasma == 0): the
//	  committed account-block bytes come from the applied changes patch,
//	  which the VM built from the regenerated receive, so the poison
//	  never cements even below the gate — what the gate changes is that
//	  the momentum is refused instead of absorbed. Same binary, same
//	  tamper, same wire bytes; only the gate differs.
//
// Run it:
//
//	TAMPER=1 test/devnet/build-image.sh   # go-zenon-devnet-tamper:latest
//	test/devnet/receiverules-run.sh       # both arms
//
// The assertions are run-level like X-5/V-4/V-5: a momentum that arrives
// while a node is mid-sync can be dropped with no verdict line, so no
// per-node refusal guarantee is possible; the case asserts at least one
// refusal with the expected verdict on the gate arm and acceptance on
// every node on the stock arm.
func TestContractReceiveRules(t *testing.T) {
	arm := os.Getenv("E2E_RECEIVERULES_ARM")
	if os.Getenv("E2E_FAULT") != "1" || arm == "" {
		t.Skip("set E2E_FAULT=1 and E2E_RECEIVERULES_ARM=gate|stock; driven by test/devnet/receiverules-run.sh")
	}
	if arm != "gate" && arm != "stock" {
		t.Fatalf("E2E_RECEIVERULES_ARM must be gate or stock, got %q", arm)
	}
	if live["libp2p"] {
		t.Skip("the case runs on the all-off genesis (legacy transport)")
	}
	cover(t, "E1", "verifier-rule", "account_block.plasmaFields")

	prefix := envOr("E2E_DOCKER_NET", "znnd-devnet")
	nodes := []string{prefix + "-pillar", prefix + "-pillar2", prefix + "-pillar3", prefix + "-rpc", prefix + "-observer"}
	pillars := []string{prefix + "-pillar", prefix + "-pillar2", prefix + "-pillar3"}
	marks := markLogs(t, nodes)

	// Drive contract activity until a pillar's tamper fires: every stake
	// call produces a contract receive within a few slots, and the first
	// pillar that broadcasts a receive-bearing momentum at or past the
	// armed height poisons that broadcast (once per process).
	kp := newAccount(t, 77, 200, 0, 2000)
	month := constants.StakeTimeUnitSec
	tamperRe := regexp.MustCompile(`LAB-TAMPER receive plasma poisoned.*momentum-height=(\d+).*receive-hash=([0-9a-f]{64})`)
	var tamperedHeight uint64
	var receiveHash, tamperer string
	deadline := time.Now().Add(10 * time.Minute)
	for receiveHash == "" {
		callOK(t, kp, types.StakeContract, definition.ABIStake.PackMethodPanic(definition.StakeMethodName, month), znn, coins(10))
		for _, c := range pillars {
			logs, _ := tryContainerLog(c)
			if m := tamperRe.FindStringSubmatch(logs); m != nil {
				var err error
				tamperedHeight, err = strconv.ParseUint(m[1], 10, 64)
				if err != nil {
					t.Fatalf("parse tampered height %q: %v", m[1], err)
				}
				receiveHash = m[2]
				tamperer = c
				break
			}
		}
		if receiveHash == "" && time.Now().After(deadline) {
			t.Fatalf("no pillar tampered a receive in 10m")
		}
		if receiveHash == "" {
			time.Sleep(5 * time.Second)
		}
	}
	t.Logf("tampered momentum at height %d broadcast by %s carries poisoned receive %s", tamperedHeight, tamperer, receiveHash)

	if arm == "gate" {
		testReceiveRulesGateArm(t, nodes, marks, tamperedHeight, receiveHash)
	} else {
		testReceiveRulesStockArm(t, nodes, marks, tamperedHeight, receiveHash)
	}
}

// testReceiveRulesGateArm asserts the rules fire above the gate: at least
// one honest node refuses the poisoned momentum with the plasma verdict,
// nobody quarantines anybody, the network heals and converges, the receive
// cements everywhere in its clean canonical form (usedPlasma == 0 — the
// poison never reaches a chain), and ordinary activity keeps working above
// the gate.
func testReceiveRulesGateArm(t *testing.T, nodes []string, marks map[string]int, tamperedHeight uint64, receiveHash string) {
	// Evidence collection: poll so refusals can settle. Any node may log
	// the refusal — the tampering pillar never imports its own broadcast,
	// so a refusal line always comes from an honest receiver.
	refusals := 0
	deadline := time.Now().Add(3 * time.Minute)
	for {
		refusals = 0
		for _, c := range nodes {
			for _, line := range strings.Split(logSince(t, c, marks[c]), "\n") {
				if strings.Contains(line, "momentum import failed") && strings.Contains(line, "plasma must be zero") {
					refusals++
					t.Logf("%s: refusal: %s", c, line)
				}
			}
		}
		if refusals > 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Log("evidence collection hit the 3m deadline; asserting what is present")
			break
		}
		time.Sleep(3 * time.Second)
	}
	if refusals == 0 {
		t.Errorf("no honest node refused the poisoned momentum with the plasma verdict")
	}

	// The poisoned block never reached a pool: the refusal fires in
	// ApplyBlockInMomentum, before the forced insert, so no node logs the
	// pool's same-identifier replacement for the poisoned receive.
	for _, c := range nodes {
		if logs := logSince(t, c, marks[c]); strings.Contains(logs, "replacing account-block with different bytes") && strings.Contains(logs, receiveHash) {
			t.Errorf("%s: pool replaced a block for the refused receive %s — the poison reached a pool above the gate", c, receiveHash)
		}
	}

	assertNoQuarantine(t, nodes, marks)
	awaitConvergence(t, nodes, tamperedHeight)

	// The receive cements on every chain in its clean canonical form: the
	// poisoned bytes were refused and remembered under their own key, the
	// clean re-serve from the producer's store was accepted. Poll: healing
	// takes a few slots after the refusal.
	type accountBlock struct {
		Hash       string `json:"hash"`
		UsedPlasma uint64 `json:"usedPlasma"`
		BasePlasma uint64 `json:"basePlasma"`
	}
	deadline = time.Now().Add(3 * time.Minute)
	for {
		clean := 0
		for _, c := range nodes {
			var got *accountBlock
			rpcCall(t, c, "ledger.getAccountBlockByHash", &got, receiveHash)
			if got != nil && got.Hash != "" {
				if got.UsedPlasma != 0 || got.BasePlasma != 0 {
					t.Errorf("%s: receive %s committed with usedPlasma %d basePlasma %d, want the clean 0/0 — the poison cemented above the gate", c, receiveHash, got.UsedPlasma, got.BasePlasma)
					clean++ // counted, but the error is recorded
					continue
				}
				clean++
			}
		}
		if clean == len(nodes) {
			break
		}
		if time.Now().After(deadline) {
			t.Errorf("only %d/%d nodes committed the clean receive %s above the gate", clean, len(nodes), receiveHash)
			break
		}
		time.Sleep(3 * time.Second)
	}
	t.Logf("receive %s committed clean (usedPlasma 0) on all nodes above the gate", receiveHash)

	// Ordinary contract activity keeps working above the gate: a clean
	// stake call (send + contract receive) executes.
	month := constants.StakeTimeUnitSec
	kp := newAccount(t, 78, 100, 0, 2000)
	callOK(t, kp, types.StakeContract, definition.ABIStake.PackMethodPanic(definition.StakeMethodName, month), znn, coins(10))
	fmt.Printf("receive-rules gate arm: %d import refusals with the plasma verdict, receive committed clean on every chain, ordinary activity unaffected; no peer quarantined\n", refusals)
}

// testReceiveRulesStockArm asserts the rules do not fire below the gate:
// the identical poisoned momentum is accepted by every node (no refusal
// anywhere), the served poison is visible receiver-side in the pool's
// same-identifier replacement line, and the committed receive is still
// the clean canonical form — the committed bytes come from the applied
// changes patch, which the VM built from the regenerated receive, so the
// poison never cements. What the gate changes is refusal, not
// canonicalization.
func testReceiveRulesStockArm(t *testing.T, nodes []string, marks map[string]int, tamperedHeight uint64, receiveHash string) {
	// No node refuses the momentum with the plasma verdict below the gate.
	refusals := 0
	for _, c := range nodes {
		for _, line := range strings.Split(logSince(t, c, marks[c]), "\n") {
			if strings.Contains(line, "momentum import failed") && strings.Contains(line, "plasma must be zero") {
				refusals++
				t.Errorf("%s: unexpected refusal below the gate: %s", c, line)
			}
		}
	}

	// The served poison is accepted into the pools: at least one receiver
	// logs the forced insert replacing its clean locally generated copy
	// with the served (poisoned) bytes. Run-level, like the refusal arm.
	replaced := 0
	deadline := time.Now().Add(3 * time.Minute)
	for {
		replaced = 0
		for _, c := range nodes {
			for _, line := range strings.Split(logSince(t, c, marks[c]), "\n") {
				if strings.Contains(line, "replacing account-block with different bytes") && strings.Contains(line, receiveHash) {
					replaced++
					t.Logf("%s: pool took the served poisoned bytes: %s", c, line)
				}
			}
		}
		if replaced > 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Errorf("no node logged the pool replacement for the served poisoned receive %s — no receiver-side proof the poison traveled", receiveHash)
			break
		}
		time.Sleep(3 * time.Second)
	}

	// Every node commits the receive, canonicalized by the VM
	// regeneration: usedPlasma 0, not the served 1. Poll: the momentum
	// propagates within a few slots.
	type accountBlock struct {
		Hash       string `json:"hash"`
		UsedPlasma uint64 `json:"usedPlasma"`
		BasePlasma uint64 `json:"basePlasma"`
	}
	deadline = time.Now().Add(3 * time.Minute)
	for {
		committed := 0
		for _, c := range nodes {
			var got *accountBlock
			rpcCall(t, c, "ledger.getAccountBlockByHash", &got, receiveHash)
			if got != nil && got.Hash != "" {
				committed++
				if got.UsedPlasma != 0 || got.BasePlasma != 0 {
					t.Errorf("%s: receive %s committed with usedPlasma %d basePlasma %d, want the canonical 0/0 (the VM regenerates receives; the served poison must not cement)", c, receiveHash, got.UsedPlasma, got.BasePlasma)
				}
			}
		}
		if committed == len(nodes) {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("only %d/%d nodes committed the receive %s below the gate", committed, len(nodes), receiveHash)
		}
		time.Sleep(3 * time.Second)
	}
	t.Logf("receive %s committed canonical (usedPlasma 0) on all %d nodes below the gate; %d pool replacements of the served poison", receiveHash, len(nodes), replaced)

	// One chain: every node has the same canonical momentum at the
	// tampered height, and it is the one carrying the poisoned receive.
	hashes := map[string]string{}
	for _, c := range nodes {
		var list struct {
			List []struct {
				Height uint64 `json:"height"`
				Hash   string `json:"hash"`
			} `json:"list"`
		}
		rpcCall(t, c, "ledger.getMomentumsByHeight", &list, tamperedHeight, 1)
		if len(list.List) != 1 {
			t.Fatalf("%s: no canonical momentum at tampered height %d", c, tamperedHeight)
		}
		hashes[c] = list.List[0].Hash
	}
	for _, c := range nodes[1:] {
		if hashes[c] != hashes[nodes[0]] {
			t.Errorf("nodes disagree on the canonical momentum at height %d: %v", tamperedHeight, hashes)
			break
		}
	}

	assertNoQuarantine(t, nodes, marks)
	awaitConvergence(t, nodes, tamperedHeight)
	fmt.Printf("receive-rules stock arm: no refusals, %d pool replacements of the served poison, receive committed canonical (usedPlasma 0) on every chain, one chain\n", replaced)
}
