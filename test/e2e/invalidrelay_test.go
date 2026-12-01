//go:build e2e

package e2e

import (
	"encoding/hex"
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

// TestInvalidMomentumRelay is TEST-PLAN.md X-5: an invalid momentum is
// relayed through v0.0.10 nodes to dev nodes, and no honest peer is
// quarantined for it.
//
// A sixth node (the injector, test/devnet/inject overlay build) bootstraps
// only to the two v0.0.10 nodes of the mixed devnet, so the dev nodes have
// no direct connection to it. Once in sync it gossips three momentums that
// are structurally valid but consensus-invalid (signed by a freshly
// generated, unelected producer key). v0.0.10 propagates a gossiped
// momentum before importing it (its fetcher validator is a no-op), so the
// invalid momentum reaches the dev nodes through the honest v0.0.10
// relayers. The case asserts:
//
//  1. the injector sent the three momentums and talks only to the v0.0.10
//     nodes (so a dev node can only have received them via a relay);
//  2. at least one momentum was relayed by a v0.0.10 node (propagated to
//     peers) and refused on import there;
//  3. at least one momentum was refused by a dev node (fetcher pre-check
//     or import) whose log names a v0.0.10 relayer as the deliverer, and
//     at least one refusal in the run is a consensus verdict on the
//     momentum's content, not a side-chain shape refusal;
//  4. no node quarantined any peer;
//  5. the network settles back to one chain within ten minutes of the
//     last injection, and the crafted momentums are on no node's chain.
//
// Assertions 2 and 3 are run-level, not per-craft: a crafted momentum
// that arrives while its receiver is mid-sync (an unknown parent, or a
// parent the receiver just refused as a side-chain) is dropped without
// any verdict line, so a live network gives no per-craft delivery
// guarantee. The three crafts are redundancy against that timing, not
// three independent requirements.
//
// Two findings the case surfaces (detailed in the PR body):
//
//   - The momentum hash does not commit to the producer key
//     (Momentum.ComputeHash covers only the content fields), so a craft
//     and the elected producer's legitimate momentum for the same slot
//     can be hash-identical. "The invalid hashes are on no node's chain"
//     must therefore be checked producer-aware: the canonical momentum at
//     the craft's height either differs in hash or carries a different
//     (elected) producer.
//   - The injection window correlates with transient production forks on
//     a 10 s-slot, 3-producer devnet (healing ~1–5 min observed; without
//     injection the same net held one chain at 600/600 checks over 6 h).
//     The crafts enter no chain — the forks are legitimately produced
//     momentums racing while the extra peer and the refusal/sync churn
//     disturb slot timing. Liveness, not safety; hence the convergence
//     assertion rather than an absence-of-fork one.
//
// Run it on the mixed-version devnet (all-off; the only variant both
// binaries can run) with the injector image built:
//
//	INJECT=1 test/devnet/build-image.sh   # go-zenon-devnet-inject:latest
//	test/devnet/mixed-up.sh
//	E2E_FAULT=1 go test -tags e2e ./test/e2e/ -run TestInvalidMomentumRelay -v -timeout 30m
//
// (-timeout: the injector's initial sync from the two v0.0.10 peers takes
// minutes on a chain of a few thousand momentums, past go test's 10m
// default.)
//
// E2E_INJECT_IMAGE names the injector image, E2E_DOCKER_NET the container
// prefix, E2E_V0010_NODES / E2E_DEV_NODES the per-version service split
// (defaults match the mixed compose: pillar2,observer on v0.0.10).
func TestInvalidMomentumRelay(t *testing.T) {
	if os.Getenv("E2E_FAULT") != "1" {
		t.Skip("set E2E_FAULT=1; starts an injector container and needs the injector image")
	}
	if live["libp2p"] {
		t.Skip("the injector speaks the legacy devp2p protocol; the libp2p backend is live on this chain")
	}

	image := envOr("E2E_INJECT_IMAGE", "go-zenon-devnet-inject:latest")
	prefix := envOr("E2E_DOCKER_NET", "znnd-devnet")
	injector := prefix + "-inject"
	v0010 := strings.Split(envOr("E2E_V0010_NODES", "pillar2,observer"), ",")
	devs := strings.Split(envOr("E2E_DEV_NODES", "pillar,pillar3,rpc"), ",")
	all := append(append([]string{}, v0010...), devs...)

	if out, err := exec.Command("docker", "image", "inspect", image, "--format", "{{.Id}}").Output(); err != nil {
		t.Skipf("injector image %s not present: %v (%s)", image, err, strings.TrimSpace(string(out)))
	}
	// The injector must reach the v0.0.10 nodes and nothing else, so the
	// relay is the only path to the dev nodes. Config alone cannot do it:
	// the devnet's discovery tells every node about every other node, and
	// the dev nodes dial the injector inbound faster than its seeders
	// connect (observed 2026-12-01: both MaxPeers slots filled by dev
	// nodes within 3 s). So the case puts the injector on its own docker
	// network with only the v0.0.10 nodes attached; the stock inject
	// config's seeders point at the addresses used here.
	x5net := prefix + "-x5"
	x5ips := map[string]string{"pillar2": "172.31.0.12", "observer": "172.31.0.14"}
	if out, err := exec.Command("docker", "network", "create", "--subnet", "172.31.0.0/24", x5net).CombinedOutput(); err != nil && !strings.Contains(string(out), "already exists") {
		t.Fatalf("create %s: %v: %s", x5net, err, strings.TrimSpace(string(out)))
	}
	for _, c := range v0010 {
		ip, ok := x5ips[c]
		if !ok {
			t.Fatalf("no x5 address for v0.0.10 node %s (edit x5ips)", c)
		}
		exec.Command("docker", "network", "disconnect", x5net, prefix+"-"+c).Run() // idempotent
		if out, err := exec.Command("docker", "network", "connect", "--ip", ip, x5net, prefix+"-"+c).CombinedOutput(); err != nil {
			t.Fatalf("connect %s to %s: %v: %s", c, x5net, err, strings.TrimSpace(string(out)))
		}
	}
	defer func() {
		for _, c := range v0010 {
			exec.Command("docker", "network", "disconnect", x5net, prefix+"-"+c).Run()
		}
		exec.Command("docker", "network", "rm", x5net).Run()
	}()

	// Log markers: only lines written after this point are considered.
	marks := map[string]int{}
	for _, c := range all {
		marks[c] = logLines(t, prefix+"-"+c)
	}

	// The injector needs the devnet's genesis (the image bakes the stock
	// one); copy it out of a running container and mount it over.
	tmp, err := os.MkdirTemp("", "x5-genesis")
	if err != nil {
		t.Fatalf("temp dir for the devnet genesis: %v", err)
	}
	defer os.RemoveAll(tmp)
	cp := exec.Command("docker", "cp", prefix+"-pillar:/root/.znn/genesis.json", tmp+"/genesis.json")
	if out, err := cp.CombinedOutput(); err != nil {
		t.Fatalf("copy the devnet genesis out of %s-pillar: %v: %s", prefix, err, strings.TrimSpace(string(out)))
	}
	run := exec.Command("docker", "run", "-d", "--rm", "--name", injector,
		"--network", x5net,
		"-v", tmp+"/genesis.json:/devnet/genesis.json:ro",
		"-e", "ZNND_ROLE=inject",
		"-e", "ZNN_INJECT_INVALID=3",
		image)
	if out, err := run.CombinedOutput(); err != nil {
		t.Fatalf("start injector: %v: %s", err, strings.TrimSpace(string(out)))
	}
	defer func() {
		// The container is --rm, so its log is lost on removal; keep the
		// tail in the test output when the run fails.
		if t.Failed() {
			if logs, err := tryContainerLog(injector); err == nil {
				t.Logf("injector log tail on failure:\n%s", tail(logs, 40))
			}
		}
		exec.Command("docker", "rm", "-f", injector).Run()
	}()

	// Wait for the three injections. The bulk of the wait is the
	// injector's initial sync: from the two v0.0.10 peers it downloads
	// the whole chain at roughly 8 momentums/s (measured on the stock
	// five-node devnet), so a chain of a few thousand momenta takes
	// several minutes before the first injection can happen.
	//
	// Each craft is identified by hash, height and producer address. All
	// three are needed because the momentum hash does not commit to the
	// producer key (see step (6)): a craft can share its hash with the
	// elected producer's legitimate momentum for the same slot.
	type injection struct {
		hash     string
		height   uint64
		producer string
	}
	var injected []injection
	// The injector log renders the identifier, hash and producer as plain
	// hex / z1q…, no 0x prefix, and the message is quoted (momentum"
	// module=...), so no space after it.
	injectRe := regexp.MustCompile(`LAB-ONLY injecting invalid momentum.*Hash:([0-9a-fA-F]{64}) Height:(\d+)\}.*producer=(\S+)`)
	deadline := time.Now().Add(20 * time.Minute)
	for {
		logs, _ := tryContainerLog(injector) // the log file appears a few seconds after start
		injected = injected[:0]
		for _, m := range injectRe.FindAllStringSubmatch(logs, -1) {
			h, err := strconv.ParseUint(m[2], 10, 64)
			if err != nil {
				continue
			}
			injected = append(injected, injection{hash: strings.ToLower(m[1]), height: h, producer: m[3]})
		}
		if strings.Contains(logs, "LAB-ONLY injector done") && len(injected) == 3 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("injector did not finish in time; got %d injections; log tail:\n%s", len(injected), tail(logs, 20))
		}
		time.Sleep(3 * time.Second)
	}
	var injHashes []string
	for _, inj := range injected {
		injHashes = append(injHashes, inj.hash)
	}
	t.Logf("injected momentums: %s", strings.Join(injHashes, ", "))

	// (1) Isolation backstop: the injector is capped at the two v0.0.10
	// peers (MaxPeers 2 on its own docker network), so it can never hand a
	// crafted momentum to a dev node directly. The positive proof of the
	// relay path is in (3): every dev node's refusal names a v0.0.10 peer
	// as the deliverer.
	var netInfo struct {
		NumPeers uint64 `json:"numPeers"`
	}
	rpcCall(t, injector, "stats.networkInfo", &netInfo)
	if netInfo.NumPeers > uint64(len(v0010)) {
		t.Errorf("injector peers with %d nodes, more than the %d v0.0.10 nodes it is confined to — the relay path is not isolated", netInfo.NumPeers, len(v0010))
	}

	// The v0.0.10 nodes' peer-id prefixes (their static devnet keys; see
	// docker/devnet/inject/config.json). A dev node's refusal line names
	// the peer that delivered the momentum; it must be one of these, not
	// the injector.
	relayerIDs := []string{"b552e26e93a04a13", "2ac132862baaa3db"}

	// (2)+(3) Collect the evidence, polling so propagation can settle: a
	// relayer that is momentarily busy (e.g. mid-sync) can forward a
	// crafted momentum to the dev nodes seconds after it arrived. Wait
	// until at least one craft has been relayed and refused by a v0.0.10
	// node and at least one craft has been refused by a dev node. The
	// assertions are run-level, not per-craft: a craft that arrives while
	// its receiver is mid-sync (unknown parent, or a parent the receiver
	// just refused as a side-chain) is dropped without any verdict line
	// (observed 2026-12-01, runs 9 and 11), so no per-craft delivery
	// guarantee exists on a live net. Three crafts are redundancy against
	// exactly that timing, not three independent requirements.
	sawContentVerdict := false
	relayCount := func() (relayedCrafts, devRefusals int) {
		for _, inj := range injected {
			full := strings.TrimPrefix(inj.hash, "0x")
			short := fetcherHash(full)
			for _, c := range v0010 {
				logs := logSince(t, prefix+"-"+c, marks[c])
				if !logLineWith(logs, "propagated momentum to peers", full) {
					continue
				}
				if _, found := refusalLine(logs, short); found {
					relayedCrafts++
				}
			}
			for _, c := range devs {
				if _, found := refusalLine(logSince(t, prefix+"-"+c, marks[c]), short); found {
					devRefusals++
				}
			}
		}
		return relayedCrafts, devRefusals
	}
	evidenceDeadline := time.Now().Add(2 * time.Minute)
	for {
		relayed, refused := relayCount()
		if relayed > 0 && refused > 0 {
			break
		}
		if time.Now().After(evidenceDeadline) {
			t.Log("evidence collection hit the 2m deadline; asserting what is present")
			break
		}
		time.Sleep(3 * time.Second)
	}

	devRefusals := 0
	for _, inj := range injected {
		hash := inj.hash
		full := strings.TrimPrefix(hash, "0x") // propagated line carries the full hash
		short := fetcherHash(full)             // fetcher logs hash[:4] as decimal bytes
		// (2) which v0.0.10 nodes relayed this craft and refused it on
		// import. Logged per craft; asserted run-level below.
		relayedBy := []string{}
		for _, c := range v0010 {
			logs := logSince(t, prefix+"-"+c, marks[c])
			if !logLineWith(logs, "propagated momentum to peers", full) {
				continue
			}
			if line, found := refusalLine(logs, short); found {
				relayedBy = append(relayedBy, c)
				if !strings.Contains(line, "won't insert side-chain") {
					sawContentVerdict = true
				}
			}
		}
		// (3) which dev nodes refused it. Every refusal must name a v0.0.10
		// peer as the deliverer — the relay path, not a direct feed from
		// the injector. The refusal is the fetcher pre-check ("momentum
		// verification failed") or the import itself ("momentum import
		// failed"), depending on where the craft's fields fell relative to
		// the node's frontier on arrival.
		refusedBy := []string{}
		for _, c := range devs {
			line, found := refusalLine(logSince(t, prefix+"-"+c, marks[c]), short)
			if !found {
				continue
			}
			named := false
			for _, id := range relayerIDs {
				if strings.Contains(line, id) {
					named = true
				}
			}
			if !named {
				t.Errorf("%s: refusal of %s does not name a v0.0.10 relayer as the deliverer: %s", c, hash, line)
				continue
			}
			refusedBy = append(refusedBy, c)
			devRefusals++
			if !strings.Contains(line, "won't insert side-chain") {
				sawContentVerdict = true
			}
		}
		t.Logf("craft %s@%d: relayed+refused by v0.0.10 %v; refused by dev %v", hash[:12], inj.height, relayedBy, refusedBy)
	}
	// (2b) the v0.0.10 nodes relay invalid momentums: at least one craft
	// was relayed (propagated to peers) and refused on import by at least
	// one v0.0.10 node.
	if relayed, _ := relayCount(); relayed == 0 {
		t.Errorf("no crafted momentum was relayed by any v0.0.10 node (want a 'propagated momentum to peers' line and a failed import with the hash)")
	}
	// (3b) the relay reached the dev nodes: at least one craft was refused
	// by at least one dev node, delivered by a v0.0.10 relayer.
	if devRefusals == 0 {
		t.Errorf("no dev node refused any crafted momentum — the relay did not reach the dev nodes")
	}
	// (3c) at least one refusal across the run is a verdict on the crafted
	// momentum's content (producer election, timestamp ordering), not the
	// shape refusal a non-longer side-chain gets — otherwise the consensus
	// path was never exercised.
	if !sawContentVerdict {
		t.Errorf("every refusal was a shape refusal; no consensus verdict on the crafted momentums was exercised")
	}

	// (4) no node quarantined anybody — the case's pass criterion. Peer
	// counts are logged for information only: this devnet's steady-state
	// peering is a partial mesh (2–4 peers per node, fluctuating with sync
	// churn, observed 2026-12-01 with zero quarantine lines), so a peer
	// count cannot discriminate a dropped relayer; the no-quarantine
	// guarantee rests on the log check above and on the sustained relay
	// evidence (multiple crafts refused by dev nodes via the same v0.0.10
	// relayer across the injection window).
	for _, c := range all {
		if logs := logSince(t, prefix+"-"+c, marks[c]); strings.Contains(logs, "quarantining peer") {
			t.Errorf("%s: quarantined a peer during the relay window:\n%s", c, tail(logs, 10))
		}
	}
	for _, c := range devs {
		var info struct {
			NumPeers uint64 `json:"numPeers"`
		}
		rpcCall(t, prefix+"-"+c, "stats.networkInfo", &info)
		t.Logf("%s: %d peers after the relay", c, info.NumPeers)
	}

	// (5) the network settles back to one chain past the injections. The
	// check tolerates a transient fork: the injector is an ordinary sync
	// peer to the v0.0.10 nodes, and a producer that syncs from it while
	// it is behind can miss its slot and produce a competing momentum
	// (observed 2026-12-01: a one-block fork resolved within a minute in
	// run 6; a three-way fork — all three producers on divergent frontier
	// views at heights 3999–4001 — healed in about five minutes in run
	// 10). What must hold is convergence, not the absence of a transient
	// fork: poll until every node agrees on the hash at a common height
	// past the injections. Ten minutes is twice the worst healing time
	// observed.
	type frontier struct {
		Height uint64 `json:"height"`
		Hash   string `json:"hash"`
	}
	var lastInject uint64
	for _, inj := range injected {
		if inj.height > lastInject {
			lastInject = inj.height
		}
	}
	commonHeight := uint64(0)
	convergeStart := time.Now()
	convergeDeadline := convergeStart.Add(10 * time.Minute)
	for {
		var minHeight uint64
		for _, c := range all {
			var f frontier
			rpcCall(t, prefix+"-"+c, "ledger.getFrontierMomentum", &f)
			if minHeight == 0 || f.Height < minHeight {
				minHeight = f.Height
			}
		}
		hashes := map[string]string{}
		agree := minHeight > lastInject
		if agree {
			for _, c := range all {
				var list struct {
					List []struct {
						Height uint64 `json:"height"`
						Hash   string `json:"hash"`
					} `json:"list"`
				}
				rpcCall(t, prefix+"-"+c, "ledger.getMomentumsByHeight", &list, minHeight, 1)
				if len(list.List) != 1 {
					agree = false
					break
				}
				hashes[c] = list.List[0].Hash
			}
		}
		if agree {
			for _, c := range all[1:] {
				if hashes[c] != hashes[all[0]] {
					agree = false
					break
				}
			}
		}
		if agree {
			commonHeight = minHeight
			t.Logf("network converged to one chain %s after the last injection (height %d)", time.Since(convergeStart).Round(time.Second), commonHeight)
			break
		}
		if time.Now().After(convergeDeadline) {
			t.Errorf("nodes did not converge to one chain within 10m of the injections; height %d (last injection %d) hashes %v", minHeight, lastInject, hashes)
			break
		}
		time.Sleep(5 * time.Second)
	}

	// (6) the crafted momentums are on no node's chain. The momentum hash
	// does not commit to the producer key (ComputeHash covers only the
	// content fields), so a craft can share its hash with the elected
	// producer's legitimate momentum for the same slot (observed
	// 2026-12-01: a craft and the slot's real production were
	// hash-identical). The craft itself is on the chain only if the
	// canonical momentum at its height carries the craft's producer.
	for _, c := range all {
		for _, inj := range injected {
			var list struct {
				List []struct {
					Height   uint64 `json:"height"`
					Hash     string `json:"hash"`
					Producer string `json:"producer"`
				} `json:"list"`
			}
			rpcCall(t, prefix+"-"+c, "ledger.getMomentumsByHeight", &list, inj.height, 1)
			if len(list.List) != 1 || !strings.EqualFold(list.List[0].Hash, inj.hash) {
				continue // no momentum there, or a different one: the craft is not on this chain
			}
			if list.List[0].Producer == inj.producer {
				t.Errorf("%s: crafted momentum %s (producer %s) is on the chain at height %d", c, inj.hash, inj.producer, inj.height)
			} else {
				t.Logf("%s: craft %s shares its hash with the elected producer's momentum at height %d (producer %s) — the craft itself is not on the chain", c, inj.hash, inj.height, list.List[0].Producer)
			}
		}
	}
	fmt.Printf("X-5: %d invalid momentums relayed through %v to %v; no peer quarantined; one chain at height %d\n",
		len(injected), v0010, devs, commonHeight)
}

// containerLog returns the node's log file contents.
func containerLog(t *testing.T, container string) string {
	t.Helper()
	logs, err := tryContainerLog(container)
	if err != nil {
		t.Fatalf("%s: read node log: %v", container, err)
	}
	return logs
}

// tryContainerLog is containerLog without the fatal, for polls that race
// the node's first log write.
func tryContainerLog(container string) (string, error) {
	out, err := exec.Command("docker", "exec", container, "cat", "/root/.znn/log/zenon.log").Output()
	return string(out), err
}

// logLines returns the number of lines in the node's log file.
func logLines(t *testing.T, container string) int {
	t.Helper()
	out, err := exec.Command("docker", "exec", container, "sh", "-c", "wc -l < /root/.znn/log/zenon.log").Output()
	if err != nil {
		t.Fatalf("%s: count log lines: %v", container, err)
	}
	var n int
	if _, err := fmt.Sscanf(strings.TrimSpace(string(out)), "%d", &n); err != nil {
		t.Fatalf("%s: parse log line count %q: %v", container, strings.TrimSpace(string(out)), err)
	}
	return n
}

// logSince returns the log lines written after line mark.
func logSince(t *testing.T, container string, mark int) string {
	t.Helper()
	out, err := exec.Command("docker", "exec", container, "sh", "-c",
		fmt.Sprintf("tail -n +%d /root/.znn/log/zenon.log", mark+1)).Output()
	if err != nil {
		t.Fatalf("%s: read log since line %d: %v", container, mark, err)
	}
	return string(out)
}

// rpcCall runs one JSON-RPC method on a container's loopback RPC (busybox
// wget ships in the devnet images).
func rpcCall(t *testing.T, container, method string, result interface{}, args ...interface{}) {
	t.Helper()
	if args == nil {
		args = []interface{}{}
	}
	body, err := json.Marshal(map[string]interface{}{
		"jsonrpc": "2.0", "id": 1, "method": method, "params": args,
	})
	if err != nil {
		t.Fatalf("%s %s: marshal: %v", container, method, err)
	}
	out, err := exec.Command("docker", "exec", container, "wget", "-qO-",
		"--post-data="+string(body),
		"--header=Content-Type: application/json", "http://127.0.0.1:35997").Output()
	if err != nil {
		t.Fatalf("%s %s: %v (%s)", container, method, err, strings.TrimSpace(string(out)))
	}
	var envelope struct {
		Result json.RawMessage `json:"result"`
		Error  *struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	if err := json.Unmarshal(out, &envelope); err != nil {
		t.Fatalf("%s %s: decode %s: %v", container, method, strings.TrimSpace(string(out)), err)
	}
	if envelope.Error != nil {
		// getMomentumByHash answers unknown hashes with an error on some
		// versions; the caller treats a nil result as "not on the chain".
		return
	}
	if result != nil && len(envelope.Result) > 0 {
		if err := json.Unmarshal(envelope.Result, result); err != nil {
			t.Fatalf("%s %s: decode result %s: %v", container, method, string(envelope.Result), err)
		}
	}
}

// refusalLine returns the first fetcher refusal line for the momentum with
// the given short (decimal-byte) hash: either the pre-check's "momentum
// verification failed" or the import's "momentum import failed".
func refusalLine(logs, short string) (string, bool) {
	for _, line := range strings.Split(logs, "\n") {
		if !strings.Contains(line, short) {
			continue
		}
		if strings.Contains(line, "momentum import failed") || strings.Contains(line, "momentum verification failed") {
			return line, true
		}
	}
	return "", false
}

// fetcherHash renders the first four bytes of a hex momentum hash the way
// the fetcher logs it: a Go byte array in decimal, e.g. "[58 223 163 109]"
// for a hash starting 3adfa36d. (The "propagated" relay line carries the
// full hex hash; the "momentum import failed" line carries this short form.)
func fetcherHash(hexHash string) string {
	b, err := hex.DecodeString(strings.TrimPrefix(hexHash, "0x"))
	if err != nil || len(b) < 4 {
		return hexHash
	}
	return fmt.Sprintf("[%d %d %d %d]", b[0], b[1], b[2], b[3])
}

// logLineWith reports whether a single log line contains every substring.
func logLineWith(logs string, subs ...string) bool {
	for _, line := range strings.Split(logs, "\n") {
		ok := true
		for _, sub := range subs {
			if !strings.Contains(line, sub) {
				ok = false
				break
			}
		}
		if ok {
			return true
		}
	}
	return false
}

func tail(s string, n int) string {
	lines := strings.Split(strings.TrimRight(s, "\n"), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return strings.Join(lines, "\n")
}
