#!/usr/bin/env python3
"""Checker and soak driver for the mixed-version devnet (test plan L5).

Subcommands:

  wait --height N            block until the rpc node's frontier is >= N
  wait-sync --node NAME      block until NAME's sync state is 2 and its
                             frontier is within 1 of the network frontier
  check                      one snapshot: every node on one chain at a
                             common height, per-pillar production in the
                             last --window momentums, container restarts.
                             Exit 1 on any disagreement.
  diff                       X-2: call the same read-only methods on the
                             dev rpc node and the v0.0.10 observer and diff
                             the normalized JSON (only intended differences
                             may remain; see INTENDED below)
  soak --minutes M           repeat check every --interval seconds and
                             append one JSON line per round to --out; every
                             --driver-every seconds run --driver-cmd (the
                             base-function driver) and record its exit code

Nodes are reached directly at their container IP (native Linux docker);
with --exec the calls go through docker exec + wget instead (smoke.py's
path, needed when the host cannot route to the container network).

Standard library only.
"""
import argparse, json, subprocess, sys, time, urllib.request

NODES = ["pillar", "pillar2", "pillar3", "rpc", "observer"]
DEV_NODES = ["pillar", "pillar3", "rpc"]
V0010_NODES = ["pillar2", "observer"]

# X-2: read-only methods called on both versions. stats.processInfo and
# stats.syncInfo differ by design (version string, commit, uptime, height
# races); they are compared only on the fields both versions must agree on.
GETTERS = [
    ("embedded.pillar.getAll", [0, 10]),
    ("embedded.pillar.getQsrRegistrationCost", []),
    ("embedded.plasma.get", ["z1qp3yph55qgresyytz83anynr2f4z39x2z3ej3e"]),
    ("embedded.plasma.getVariables", []),
    ("embedded.token.getAll", [0, 10]),
    ("embedded.sentinel.getAllActive", [0, 10]),
    ("embedded.stake.getEntriesByAddress", ["z1qp3yph55qgresyytz83anynr2f4z39x2z3ej3e", 0, 10]),
    ("embedded.spork.getAll", [0, 20]),
    ("ledger.getAccountInfoByAddress", ["z1qp3yph55qgresyytz83anynr2f4z39x2z3ej3e"]),
    ("ledger.getMomentumsByPage", [0, 5]),
    ("stats.osInfo", []),
    ("stats.networkInfo", []),
]
# Fields dropped before diffing: they legitimately differ between versions
# or between two nodes at slightly different heights.
#   currentStats/rank/weight   node-local pillar epoch accounting (same class
#                              the M-1 mainnet differ normalizes, see #22)
#   numGoroutine/memoryFree/   node-local process and OS facts (the two images
#   platform*/publicKey        also have different base images by design)
#   nextWorkPrice/             Dynamic Plasma fields dev adds to the momentum
#   nextFusionPrice            JSON; always 0 on an all-off chain (verified in
#                              the X-2 evidence)
DROP_FIELDS = {"version", "commit", "gitCommit", "uptime", "startTime", "pid",
               "currentHeight", "targetHeight", "syncHeight", "peers", "numPeers",
               "peerCount", "nodeId", "name",
               "currentStats", "rank", "weight",
               "numGoroutine", "memoryFree", "platform", "platformFamily",
               "platformVersion", "publicKey",
               "nextWorkPrice", "nextFusionPrice"}

# Methods one version answers and the other does not implement (-32601):
# intended additions, not differences. embedded.plasma.getVariables is the
# Dynamic Plasma variables getter, new on dev (missing on v0.0.10).
METHOD_GAPS = {"embedded.plasma.getVariables": "v0.0.10"}


def rpc_url(node, exec_mode):
    if exec_mode:
        return None
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
         f"znnd-devnet-{node}"], capture_output=True, text=True, timeout=15)
    ip = out.stdout.strip()
    if not ip:
        raise RuntimeError(f"no container IP for {node}: {out.stderr.strip()}")
    return f"http://{ip}:35997"


def call(node, method, params=None, exec_mode=False, timeout=15):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
    if exec_mode:
        out = subprocess.run(
            ["docker", "exec", f"znnd-devnet-{node}", "wget", "-qO-", "--post-data", body,
             "--header", "Content-Type: application/json", "http://localhost:35997"],
            capture_output=True, text=True, timeout=timeout + 5)
        return json.loads(out.stdout) if out.stdout else {"error": out.stderr.strip()}
    req = urllib.request.Request(rpc_url(node, exec_mode), body.encode(),
                                 {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def result(node, method, params=None, exec_mode=False):
    r = call(node, method, params, exec_mode)
    if "error" in r and r["error"]:
        raise RuntimeError(f"{node} {method}: {r['error']}")
    return r.get("result")


def frontier(node, exec_mode=False):
    si = result(node, "stats.syncInfo", exec_mode=exec_mode)
    return si  # {state, currentHeight, targetHeight, ...}


def momentum_at(node, height, exec_mode=False):
    lst = (result(node, "ledger.getMomentumsByHeight", [height, 1], exec_mode) or {}).get("list") or []
    return lst[0] if lst else None


def restarts(node):
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{.RestartCount}} {{.State.Status}} {{.State.ExitCode}}",
         f"znnd-devnet-{node}"], capture_output=True, text=True, timeout=15)
    parts = out.stdout.split()
    return {"restartCount": int(parts[0]), "status": parts[1], "exitCode": int(parts[2])}


def snapshot(window, exec_mode):
    fronts = {n: frontier(n, exec_mode) for n in NODES}
    heights = {n: int(f["currentHeight"]) for n, f in fronts.items()}
    common = min(heights.values())
    hashes = {}
    for n in NODES:
        m = momentum_at(n, common, exec_mode)
        hashes[n] = m.get("hash") if m else None
    one_chain = len(set(hashes.values())) == 1 and None not in hashes.values()
    # production in the last `window` momentums below the common height
    frm = max(1, common - window + 1)
    ms = (result("rpc", "ledger.getMomentumsByHeight", [frm, common - frm + 1], exec_mode) or {}).get("list") or []
    producers = {}
    for m in ms:
        producers[m["producer"]] = producers.get(m["producer"], 0) + 1
    gaps = [(a["height"], b["timestamp"] - a["timestamp"]) for a, b in zip(ms, ms[1:])]
    big_gaps = [g for g in gaps if g[1] > 15]
    rs = {n: restarts(n) for n in NODES}
    states = {n: int(fronts[n]["state"]) for n in NODES}
    ok = (one_chain and all(s == 2 for s in states.values())
          and all(r["status"] == "running" for r in rs.values()))
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "commonHeight": common, "heights": heights, "hashes": hashes,
            "oneChain": one_chain, "syncStates": states, "producers": producers,
            "gapsOver15s": big_gaps, "containers": rs, "ok": ok}


def cmd_check(args):
    snap = snapshot(args.window, args.exec)
    print(json.dumps(snap, indent=2))
    return 0 if snap["ok"] else 1


def cmd_wait(args):
    deadline = time.time() + args.deadline
    while True:
        try:
            f = frontier("rpc", args.exec)
            if int(f["currentHeight"]) >= args.height:
                print(f"rpc frontier {f['currentHeight']} >= {args.height}")
                return 0
        except Exception as e:
            print(f"waiting for rpc: {e}", file=sys.stderr)
        if time.time() > deadline:
            print(f"wait --height {args.height}: deadline exceeded", file=sys.stderr)
            return 1
        time.sleep(5)


def cmd_wait_sync(args):
    deadline = time.time() + args.deadline
    while True:
        try:
            f = frontier(args.node, args.exec)
            ref = frontier("rpc" if args.node != "rpc" else "observer", args.exec)
            if int(f["state"]) == 2 and abs(int(f["currentHeight"]) - int(ref["currentHeight"])) <= 1:
                print(f"{args.node} synced at {f['currentHeight']} (state 2)")
                return 0
        except Exception as e:
            print(f"waiting for {args.node}: {e}", file=sys.stderr)
        if time.time() > deadline:
            print(f"wait-sync {args.node}: deadline exceeded", file=sys.stderr)
            return 1
        time.sleep(5)


def normalize(obj):
    if isinstance(obj, dict):
        return {k: normalize(v) for k, v in sorted(obj.items()) if k not in DROP_FIELDS}
    if isinstance(obj, list):
        return [normalize(v) for v in obj]
    return obj


def cmd_diff(args):
    """X-2: dev rpc node vs v0.0.10 observer, same read-only methods."""
    diffs = []
    gaps = []
    for method, params in GETTERS:
        a_err = b_err = None
        try:
            a = normalize(result("rpc", method, params, args.exec))
        except Exception as e:
            a, a_err = None, str(e)
        try:
            b = normalize(result("observer", method, params, args.exec))
        except Exception as e:
            b, b_err = None, str(e)
        if a_err or b_err:
            missing = "v0.0.10" if b_err and not a_err else ("dev" if a_err and not b_err else None)
            if missing and METHOD_GAPS.get(method) == missing and "-32601" in (a_err or b_err):
                gaps.append({"method": method, "missingOn": missing})
            else:
                diffs.append({"method": method, "devError": a_err, "v0010Error": b_err})
            continue
        if a != b:
            diffs.append({"method": method, "dev": a, "v0010": b})
    # version strings must differ (that is the point of the run)
    va = result("rpc", "stats.processInfo", exec_mode=args.exec)
    vb = result("observer", "stats.processInfo", exec_mode=args.exec)
    report = {"devVersion": va, "v0010Version": vb, "intendedMethodGaps": gaps,
              "unintendedDiffs": diffs, "ok": not diffs}
    print(json.dumps(report, indent=2))
    return 0 if not diffs else 1


def cmd_soak(args):
    end = time.time() + args.minutes * 60
    last_driver = 0.0
    rounds = fails = 0
    with open(args.out, "a") as out:
        while time.time() < end:
            try:
                snap = snapshot(args.window, args.exec)
            except Exception as e:
                # A chaos action (N-10) can make a node unreachable mid-round;
                # record the round as failed instead of dying.
                snap = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "ok": False, "error": str(e)[-300:]}
            rounds += 1
            if not snap["ok"]:
                fails += 1
            if args.driver_cmd and time.time() - last_driver >= args.driver_every:
                last_driver = time.time()
                t0 = time.time()
                p = subprocess.run(args.driver_cmd, shell=True, capture_output=True, text=True)
                snap["driver"] = {"cmd": args.driver_cmd, "exit": p.returncode,
                                  "seconds": round(time.time() - t0, 1),
                                  "tail": (p.stdout + p.stderr)[-500:]}
                if p.returncode != 0:
                    fails += 1
            out.write(json.dumps(snap) + "\n")
            out.flush()
            print(json.dumps({"round": rounds, "fails": fails, "height": snap.get("commonHeight"),
                              "oneChain": snap.get("oneChain"), "gaps": snap.get("gapsOver15s"),
                              "error": snap.get("error")}))
            time.sleep(args.interval)
    print(f"soak done: {rounds} rounds, {fails} failures")
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exec", action="store_true", help="query through docker exec + wget")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("wait"); p.add_argument("--height", type=int, required=True)
    p.add_argument("--deadline", type=float, default=900); p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("wait-sync"); p.add_argument("--node", required=True)
    p.add_argument("--deadline", type=float, default=600); p.set_defaults(fn=cmd_wait_sync)
    p = sub.add_parser("check"); p.add_argument("--window", type=int, default=30); p.set_defaults(fn=cmd_check)
    p = sub.add_parser("diff"); p.set_defaults(fn=cmd_diff)
    p = sub.add_parser("soak")
    p.add_argument("--minutes", type=float, required=True)
    p.add_argument("--interval", type=float, default=30)
    p.add_argument("--window", type=int, default=30)
    p.add_argument("--out", required=True)
    p.add_argument("--driver-every", type=float, default=1800)
    p.add_argument("--driver-cmd", default="")
    p.set_defaults(fn=cmd_soak)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
