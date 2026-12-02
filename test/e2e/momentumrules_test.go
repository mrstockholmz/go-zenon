//go:build e2e

package e2e

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"
)

// The two verifier-rule cases that need producer-side fault injection:
// an honest producer never emits a momentum that violates either rule, so
// no chain history covers them. Both reuse the X-5 injector overlay
// (test/devnet/inject) on the stock five-node devnet, the injector
// gossiping directly to the stock nodes — unlike X-5 there is no relay
// isolation, because the item under test is the verifier rule, not the
// relay path.

// injectStockConfig is the injector's config on the stock devnet: the
// stock bootstrap nodes (pillar2/pillar3, the same entries the stock
// pillar config carries) and a wider peer budget so each craft reaches
// several nodes. Mounted over /devnet/inject/config.json in the injector
// container; the entrypoint seeds it into the data dir on first start.
const injectStockConfig = `{
    "DataPath": "/root/.znn",
    "GenesisFile": "/root/.znn/genesis.json",
    "LogLevel": "info",
    "Name": "devnet-inject",
    "Net": {
        "BootstrapPeers": [
            "/ip4/172.30.0.12/tcp/35995/p2p/16Uiu2HAmQroSuHiJbVYRSvdU3HCTGuSsy1a3s4Jzx6LMaTVRiyyW",
            "/ip4/172.30.0.13/tcp/35995/p2p/16Uiu2HAkuhekuWvepiEkfZmsGYmXhsfFmdAbgPKLF3KTPApRGqKk"
        ],
        "ListenHost": "0.0.0.0",
        "ListenPort": 35995,
        "MaxPeers": 3,
        "MaxPendingPeers": 3,
        "MinConnectedPeers": 1,
        "MinPeers": 1,
        "Seeders": [
            "enode://b552e26e93a04a13bf6213377b4e3a07e4e6ee2a74a80989aec3fcd7b9a04f157c65e6a084287d407dfc99d229b745ff91a3823115338b57477c25d356976ef9@172.30.0.12:35995",
            "enode://0417e937b0b16f8b04abf7b32795de64ebb4395a35610cb105d5d40b861f0a77ece61a1262cba06bd0c37cd1a4888ff601f6ba6e22cbe629ecdb0ed9660209a8@172.30.0.13:35995"
        ]
    },
    "RPC": {
        "EnableHTTP": true,
        "EnableWS": true,
        "Endpoints": [],
        "HTTPCors": ["*"],
        "HTTPHost": "0.0.0.0",
        "HTTPPort": 35997,
        "HTTPVirtualHosts": ["*"],
        "WSHost": "0.0.0.0",
        "WSOrigins": ["*"],
        "WSPort": 35998
    },
    "WalletPath": "/root/.znn/wallet"
}`

// injectionRecord is one crafted momentum as the injector logged it.
type injectionRecord struct {
	hash     string
	height   uint64
	producer string
	kind     string
}

// injectLogRe parses the injector's "LAB-ONLY injecting invalid momentum"
// line: the identifier renders as {Hash:<hex> Height:<n>}, and the kind
// field is last.
var injectLogRe = regexp.MustCompile(`LAB-ONLY injecting invalid momentum.*Hash:([0-9a-fA-F]{64}) Height:(\d+)\}.*producer=(\S+).*kind=(\S+)`)

// startStockInjector starts the injector container on the stock devnet's
// docker network with the given mode/count (and control count for
// bytebound), mounting the running net's genesis and the stock inject
// config. It returns the container name; the caller stops it with
// stopInjector.
func startStockInjector(t *testing.T, mode string, count, control int) string {
	t.Helper()
	image := envOr("E2E_INJECT_IMAGE", "go-zenon-devnet-inject:latest")
	prefix := envOr("E2E_DOCKER_NET", "znnd-devnet")
	name := prefix + "-inject-" + mode
	if out, err := exec.Command("docker", "image", "inspect", image, "--format", "{{.Id}}").Output(); err != nil {
		t.Skipf("injector image %s not present: %v (%s)", image, err, strings.TrimSpace(string(out)))
	}
	exec.Command("docker", "rm", "-f", name).Run() // idempotent

	tmp, err := os.MkdirTemp("", "inject-"+mode)
	if err != nil {
		t.Fatalf("temp dir for the injector config: %v", err)
	}
	t.Cleanup(func() { os.RemoveAll(tmp) })
	// The injector needs the running net's genesis (the image bakes the
	// stock one); copy it out of a running container and mount it over.
	cp := exec.Command("docker", "cp", prefix+"-pillar:/root/.znn/genesis.json", tmp+"/genesis.json")
	if out, err := cp.CombinedOutput(); err != nil {
		t.Fatalf("copy the devnet genesis out of %s-pillar: %v: %s", prefix, err, strings.TrimSpace(string(out)))
	}
	if err := os.WriteFile(tmp+"/config.json", []byte(injectStockConfig), 0o600); err != nil {
		t.Fatalf("write the stock inject config: %v", err)
	}
	args := []string{"run", "-d", "--rm", "--name", name,
		"--network", prefix, "--ip", "172.30.0.20",
		"-v", tmp + "/genesis.json:/devnet/genesis.json:ro",
		"-v", tmp + "/config.json:/devnet/inject/config.json:ro",
		"-e", "ZNND_ROLE=inject",
		"-e", "ZNN_INJECT_INVALID=" + strconv.Itoa(count),
		"-e", "ZNN_INJECT_MODE=" + mode,
	}
	if control > 0 {
		args = append(args, "-e", "ZNN_INJECT_CONTROL="+strconv.Itoa(control))
	}
	args = append(args, image)
	if out, err := exec.Command("docker", args...).CombinedOutput(); err != nil {
		t.Fatalf("start injector: %v: %s", err, strings.TrimSpace(string(out)))
	}
	return name
}

// stopInjector removes the injector container, keeping its log tail in the
// test output on failure (the container is --rm, so the log is lost).
func stopInjector(t *testing.T, name string) {
	t.Helper()
	if t.Failed() {
		if logs, err := tryContainerLog(name); err == nil {
			t.Logf("injector %s log tail on failure:\n%s", name, tail(logs, 40))
		}
	}
	exec.Command("docker", "rm", "-f", name).Run()
}

// waitInjections polls the injector log until it reports done and the
// expected number of crafts has been parsed.
func waitInjections(t *testing.T, name string, want int) []injectionRecord {
	t.Helper()
	deadline := time.Now().Add(10 * time.Minute)
	for {
		logs, _ := tryContainerLog(name) // the log file appears a few seconds after start
		var injected []injectionRecord
		for _, m := range injectLogRe.FindAllStringSubmatch(logs, -1) {
			h, err := strconv.ParseUint(m[2], 10, 64)
			if err != nil {
				continue
			}
			injected = append(injected, injectionRecord{hash: strings.ToLower(m[1]), height: h, producer: m[3], kind: m[4]})
		}
		if strings.Contains(logs, "LAB-ONLY injector done") && len(injected) == want {
			return injected
		}
		if time.Now().After(deadline) {
			t.Fatalf("injector did not finish in time; got %d/%d injections; log tail:\n%s", len(injected), want, tail(logs, 20))
		}
		time.Sleep(3 * time.Second)
	}
}

// refusalFor returns the first refusal line (fetcher pre-check or import)
// for the craft with the given hex hash, on any of the given containers.
func refusalFor(t *testing.T, containers []string, marks map[string]int, hash string) (container, line string, found bool) {
	t.Helper()
	short := fetcherHash(strings.TrimPrefix(hash, "0x"))
	for _, c := range containers {
		if l, ok := refusalLine(logSince(t, c, marks[c]), short); ok {
			return c, l, true
		}
	}
	return "", "", false
}

// markLogs records the current log length of every container, so only
// lines written after this point are considered.
func markLogs(t *testing.T, containers []string) map[string]int {
	t.Helper()
	marks := map[string]int{}
	for _, c := range containers {
		marks[c] = logLines(t, c)
	}
	return marks
}

// assertNoQuarantine fails if any container logged a quarantine line after
// the marks.
func assertNoQuarantine(t *testing.T, containers []string, marks map[string]int) {
	t.Helper()
	for _, c := range containers {
		if logs := logSince(t, c, marks[c]); strings.Contains(logs, "quarantining peer") {
			t.Errorf("%s: quarantined a peer during the injection window:\n%s", c, tail(logs, 10))
		}
	}
}

// assertCraftsOnNoChain fails if any crafted momentum is on any node's
// chain. The crafts' hashes commit to their content and changes hash, so
// they cannot collide with the elected producer's momentums (unlike the
// X-5 producer craft); a plain by-hash lookup is discriminating.
func assertCraftsOnNoChain(t *testing.T, containers []string, injected []injectionRecord) {
	t.Helper()
	for _, c := range containers {
		for _, inj := range injected {
			var got json.RawMessage
			rpcCall(t, c, "ledger.getMomentumByHash", &got, inj.hash)
			if len(got) > 0 && string(got) != "null" {
				t.Errorf("%s: crafted momentum %s (kind %s) is on the chain: %s", c, inj.hash, inj.kind, string(got))
			}
		}
	}
}

// awaitConvergence polls until every node agrees on the hash at a common
// height past the last injection, like the X-5 convergence check.
func awaitConvergence(t *testing.T, containers []string, lastInject uint64) {
	t.Helper()
	type frontier struct {
		Height uint64 `json:"height"`
		Hash   string `json:"hash"`
	}
	convergeStart := time.Now()
	convergeDeadline := convergeStart.Add(10 * time.Minute)
	for {
		var minHeight uint64
		for _, c := range containers {
			var f frontier
			rpcCall(t, c, "ledger.getFrontierMomentum", &f)
			if minHeight == 0 || f.Height < minHeight {
				minHeight = f.Height
			}
		}
		hashes := map[string]string{}
		agree := minHeight > lastInject
		if agree {
			for _, c := range containers {
				var list struct {
					List []struct {
						Height uint64 `json:"height"`
						Hash   string `json:"hash"`
					} `json:"list"`
				}
				rpcCall(t, c, "ledger.getMomentumsByHeight", &list, minHeight, 1)
				if len(list.List) != 1 {
					agree = false
					break
				}
				hashes[c] = list.List[0].Hash
			}
		}
		if agree {
			for _, c := range containers[1:] {
				if hashes[c] != hashes[containers[0]] {
					agree = false
					break
				}
			}
		}
		if agree {
			t.Logf("network converged to one chain %s after the last injection (height %d)", time.Since(convergeStart).Round(time.Second), minHeight)
			return
		}
		if time.Now().After(convergeDeadline) {
			t.Errorf("nodes did not converge to one chain within 10m of the injections; height %d (last injection %d) hashes %v", minHeight, lastInject, hashes)
			return
		}
		time.Sleep(5 * time.Second)
	}
}

// TestMomentumChangesHashRefused is the verifier-rule case
// momentum.changesHash (coverage id V-4): a momentum whose advertised
// changes hash does not match the hash of its applied changes is refused
// at import with ErrMChangesHashInvalid, before the producer check runs.
//
// The injector (mode changeshash) gossips three crafts that are the X-5
// shape — empty content, fresh unelected key — but carry a fixed wrong
// changes hash. They pass the fetcher's raw pre-check (it never looks at
// the changes hash) and die at import on the changes-hash check, which
// momentumTransactionVerifier runs before the producer check. A second
// injector run (mode producer) gossips two control crafts with the correct
// empty-patch changes hash: they are refused with the producer verdict,
// not the changes-hash one. The two craft kinds differ only in the
// changes-hash field and draw the two different verdicts, in the order the
// code reads them — that is the discrimination.
//
// Run it on the stock devnet on the all-off genesis (legacy transport):
//
//	INJECT=1 test/devnet/build-image.sh   # go-zenon-devnet-inject:latest
//	test/devnet/up.sh all-off
//	E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestMomentumChangesHashRefused -v -timeout 20m
//
// The case asserts, run-level like X-5 (a craft arriving mid-sync is
// dropped with no verdict line): at least one changes-hash import refusal
// naming the injector as deliverer; at least one producer-verdict refusal
// of a control craft and none for a changes-hash craft; no peer
// quarantined; the crafts on no chain; one chain at the end.
func TestMomentumChangesHashRefused(t *testing.T) {
	t.Run("V-4", testMomentumChangesHashRefused)
}

func testMomentumChangesHashRefused(t *testing.T) {
	if os.Getenv("E2E_FAULT") != "1" {
		t.Skip("set E2E_FAULT=1; starts an injector container and needs the injector image")
	}
	if live["libp2p"] {
		t.Skip("the injector speaks the legacy devp2p protocol; the libp2p backend is live on this chain")
	}
	cover(t, "E1", "verifier-rule", "momentum.changesHash")

	prefix := envOr("E2E_DOCKER_NET", "znnd-devnet")
	nodes := []string{prefix + "-pillar", prefix + "-pillar2", prefix + "-pillar3", prefix + "-rpc", prefix + "-observer"}
	marks := markLogs(t, nodes)

	// (1) three changes-hash crafts.
	inj := startStockInjector(t, "changeshash", 3, 0)
	crafts := waitInjections(t, inj, 3)
	stopInjector(t, inj)
	t.Logf("changes-hash crafts: %v", crafts)

	// (2) two producer control crafts.
	inj = startStockInjector(t, "producer", 2, 0)
	controls := waitInjections(t, inj, 2)
	stopInjector(t, inj)
	t.Logf("producer control crafts: %v", controls)

	// Evidence collection: poll so refusals can settle.
	changesHashRefusals, producerRefusals := 0, 0
	deadline := time.Now().Add(2 * time.Minute)
	for {
		changesHashRefusals, producerRefusals = 0, 0
		for _, c := range nodes {
			for _, inj := range crafts {
				if _, line, found := refusalFor(t, []string{c}, marks, inj.hash); found && strings.Contains(line, "changes-hash is different") {
					changesHashRefusals++
					t.Logf("%s: changes-hash refusal: %s", c, line)
				}
			}
			for _, ctl := range controls {
				if _, line, found := refusalFor(t, []string{c}, marks, ctl.hash); found {
					if strings.Contains(line, "changes-hash is different") {
						t.Errorf("%s: producer control craft %s refused with the changes-hash verdict — the craft kinds are not discriminated: %s", c, ctl.hash, line)
					}
					if strings.Contains(line, "producer is invalid") {
						producerRefusals++
					}
				}
			}
		}
		if changesHashRefusals > 0 && producerRefusals > 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Log("evidence collection hit the 2m deadline; asserting what is present")
			break
		}
		time.Sleep(3 * time.Second)
	}
	if changesHashRefusals == 0 {
		t.Errorf("no node refused a changes-hash craft with the changes-hash verdict")
	}
	if producerRefusals == 0 {
		t.Errorf("no node refused a producer control craft with the producer verdict — the ordering discrimination is missing")
	}

	assertNoQuarantine(t, nodes, marks)
	var all []injectionRecord
	all = append(all, crafts...)
	all = append(all, controls...)
	assertCraftsOnNoChain(t, nodes, all)
	var lastInject uint64
	for _, inj := range all {
		if inj.height > lastInject {
			lastInject = inj.height
		}
	}
	awaitConvergence(t, nodes, lastInject)
	fmt.Printf("V-4: %d changes-hash crafts refused with the changes-hash verdict, %d producer controls with the producer verdict; no peer quarantined\n",
		changesHashRefusals, producerRefusals)
}

// postByteBoundReasons are the refusal reasons that can only come from a
// stage AFTER the byte bound in the raw verifier (content matching, the
// dynamic-plasma price accounting, acknowledgement recency) or from the
// import itself. A control craft refused with one of these provably passed
// the byte-bound stage.
var postByteBoundReasons = []string{
	"momentum import failed",             // the fetcher's import line: the VM refused the fake blocks
	"block price is too small",           // dp.ValidPrice
	"mismatch in momentum fusion price",  // dp next-price accounting
	"mismatch in momentum work price",    // dp next-price accounting
	"gap in previous",                    // content previous-chain consistency
	"stale acknowledgement",              // acknowledgementRecency
	"no matching account-block",          // content header matching
	"not referenced by momentum content", // content header matching
	"exceeded maximum allowed contract",  // contract-block cap
}

// TestMomentumContentByteBoundRefused is the verifier-rule case
// momentum.contentByteBound (coverage id V-5): a momentum whose prefetched
// account blocks exceed MaxMomentumContentBytes (8 MiB, protobuf-serialized)
// is refused by the fetcher's raw pre-check with ErrMContentTooBig, before
// any per-block matching, pricing or VM work. The rule exists only under
// Dynamic Plasma, so the case runs on the dp-legacy genesis variant
// (dynamic-plasma at 0, legacy transport — the injector speaks devp2p, and
// v0.0.10 does not know the spork, so no mixed net can run this).
//
// The injector (mode bytebound) gossips three fat crafts: a version-2
// momentum carrying 9 user-send blocks with 1 MiB of data each (~9 MiB
// serialized — over the 8 MiB bound, under the 10 MiB wire cap), with
// matching content headers. Interleaved it gossips three control crafts:
// identical shape with 1 KiB of data per block. The fat crafts are refused
// at the pre-check with "momentum content is too big"; the control crafts
// pass the byte-bound stage and are refused later (the dynamic-plasma
// price accounting, or the VM rejecting the fake blocks at import) — never
// with the byte-bound reason. Identical structure, only the byte total
// differs: that is the discrimination that attributes the fat crafts'
// refusal to the bound.
//
// Run it on the stock devnet on the dp-legacy genesis variant:
//
//	INJECT=1 test/devnet/build-image.sh   # go-zenon-devnet-inject:latest
//	test/devnet/up.sh dp-legacy
//	E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestMomentumContentByteBoundRefused -v -timeout 20m
//
// Assertions, run-level like X-5: at least one fat craft refused with the
// byte-bound reason; no control craft refused with it; at least one
// control craft refused at a post-byte-bound stage; no peer quarantined;
// the crafts on no chain; one chain at the end.
func TestMomentumContentByteBoundRefused(t *testing.T) {
	t.Run("V-5", testMomentumContentByteBoundRefused)
}

func testMomentumContentByteBoundRefused(t *testing.T) {
	if os.Getenv("E2E_FAULT") != "1" {
		t.Skip("set E2E_FAULT=1; starts an injector container and needs the injector image")
	}
	if live["libp2p"] {
		t.Skip("the injector speaks the legacy devp2p protocol; the libp2p backend is live on this chain")
	}
	cover(t, "E1", "verifier-rule", "momentum.contentByteBound")

	prefix := envOr("E2E_DOCKER_NET", "znnd-devnet")
	nodes := []string{prefix + "-pillar", prefix + "-pillar2", prefix + "-pillar3", prefix + "-rpc", prefix + "-observer"}
	marks := markLogs(t, nodes)

	inj := startStockInjector(t, "bytebound", 3, 3)
	injected := waitInjections(t, inj, 6)
	stopInjector(t, inj)
	var fat, control []injectionRecord
	for _, r := range injected {
		if r.kind == "bytebound-control" {
			control = append(control, r)
		} else {
			fat = append(fat, r)
		}
	}
	t.Logf("fat crafts: %v", fat)
	t.Logf("control crafts: %v", control)
	if len(fat) != 3 || len(control) != 3 {
		t.Fatalf("want 3 fat + 3 control crafts, got %d + %d", len(fat), len(control))
	}

	fatRefusals, controlLateRefusals := 0, 0
	deadline := time.Now().Add(2 * time.Minute)
	for {
		fatRefusals, controlLateRefusals = 0, 0
		for _, c := range nodes {
			for _, f := range fat {
				if _, line, found := refusalFor(t, []string{c}, marks, f.hash); found && strings.Contains(line, "content is too big") {
					fatRefusals++
					t.Logf("%s: byte-bound refusal: %s", c, line)
				}
			}
			for _, ctl := range control {
				_, line, found := refusalFor(t, []string{c}, marks, ctl.hash)
				if !found {
					continue
				}
				if strings.Contains(line, "content is too big") {
					t.Errorf("%s: control craft %s refused with the byte-bound verdict — the discrimination is broken: %s", c, ctl.hash, line)
					continue
				}
				for _, reason := range postByteBoundReasons {
					if strings.Contains(line, reason) {
						controlLateRefusals++
						t.Logf("%s: control craft refused past the byte bound (%s): %s", c, reason, line)
						break
					}
				}
			}
		}
		if fatRefusals > 0 && controlLateRefusals > 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Log("evidence collection hit the 2m deadline; asserting what is present")
			break
		}
		time.Sleep(3 * time.Second)
	}
	if fatRefusals == 0 {
		t.Errorf("no node refused a fat craft with the byte-bound verdict")
	}
	if controlLateRefusals == 0 {
		t.Errorf("no control craft was refused past the byte-bound stage — the discrimination is missing")
	}

	assertNoQuarantine(t, nodes, marks)
	assertCraftsOnNoChain(t, nodes, injected)
	var lastInject uint64
	for _, r := range injected {
		if r.height > lastInject {
			lastInject = r.height
		}
	}
	awaitConvergence(t, nodes, lastInject)
	fmt.Printf("V-5: %d fat crafts refused with the byte-bound verdict, %d control crafts refused past the bound; no peer quarantined\n",
		fatRefusals, controlLateRefusals)
}
