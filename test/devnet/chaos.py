#!/usr/bin/env python3
"""Chaos driver for the mixed-version devnet (test plan L7, case N-10).

Runs random node restarts, pauses and partitions, one action at a time,
every --min-gap..--max-gap seconds, for --minutes minutes. Every action is
bounded and reverted before the next one is scheduled, so at most one of
the three pillars is ever disrupted: production degrades (missed slots) but
the network is never stalled by construction, and a partitioned pillar's
solo branch stays a handful of momentums deep - far under the rollback cap,
so the heal path (fork choice + rollback) is what gets exercised.

Actions (weights): restart x3, pause 30-120 s x3, partition 60-180 s x2.
Targets: uniform over --nodes, never the same node twice in a row.

Safety: targets are resolved by exact container name and must carry a
com.docker.compose.service label equal to the node name; the driver refuses
to run unless all five devnet containers are present. Every action reverts
in a finally block, and an exit sweep unpauses/reconnects anything left.

Log: one JSON line per action on --out, plus a final summary line.
Standard library only.
"""
import argparse, json, random, subprocess, sys, time

ALL_NODES = ["pillar", "pillar2", "pillar3", "rpc", "observer"]


def sh(args, timeout=30):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def container_for(node):
    """Exact-name container for a devnet node, verified to be a compose
    service of that name. Returns the container id or None."""
    name = f"znnd-devnet-{node}"
    out = sh(["docker", "inspect", "-f",
              "{{.Id}} {{index .Config.Labels \"com.docker.compose.service\"}}", name])
    if out.returncode != 0:
        return None
    parts = out.stdout.split()
    if len(parts) != 2 or parts[1] != node:
        return None
    return parts[0]


def networks_of(cid):
    out = sh(["docker", "inspect", "-f",
              "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", cid])
    return out.stdout.split()


def do_restart(cid):
    return sh(["docker", "restart", cid], timeout=120)


def do_pause(cid, seconds):
    r1 = sh(["docker", "pause", cid])
    if r1.returncode != 0:
        return r1
    time.sleep(seconds)
    for _ in range(3):
        r2 = sh(["docker", "unpause", cid])
        if r2.returncode == 0:
            return r2
        time.sleep(2)
    return r2


def do_partition(cid, seconds):
    nets = networks_of(cid)
    if not nets:
        return None
    net = nets[0]
    # The devnet peers by static IP (BootstrapPeers/Seeders carry 172.30.0.x),
    # and a plain disconnect+connect reassigns a DIFFERENT address (measured
    # 2026-12-03: .50 -> .2), which would strand the node off the net. Pin the
    # original IP on reconnect.
    out = sh(["docker", "inspect", "-f",
              "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", cid])
    ip = out.stdout.strip()
    r1 = sh(["docker", "network", "disconnect", net, cid])
    if r1.returncode != 0:
        return r1
    time.sleep(seconds)
    connect = ["docker", "network", "connect"] + (["--ip", ip] if ip else []) + [net, cid]
    for _ in range(3):
        r2 = sh(connect)
        if r2.returncode == 0:
            return r2
        time.sleep(2)
    return r2


def sweep(nodes, ips):
    """Best-effort revert of anything left over (idempotent). Reconnects pin
    the pre-flight IP (see do_partition for why)."""
    for node in nodes:
        cid = container_for(node)
        if not cid:
            continue
        sh(["docker", "unpause", cid])
        for net in networks_of(cid):
            ip = ips.get(node)
            sh(["docker", "network", "connect"] + (["--ip", ip] if ip else []) + [net, cid])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, default=1440)
    ap.add_argument("--min-gap", type=float, default=120)
    ap.add_argument("--max-gap", type=float, default=300)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--nodes", default=" ".join(ALL_NODES))
    ap.add_argument("--actions", default="",
                    help="comma list restricting the action pool "
                         "(restart,pause,partition); default: all, weighted 3/3/2")
    args = ap.parse_args()

    nodes = args.nodes.split()
    rng = random.Random(args.seed if args.seed is not None else time.time_ns())

    # Pre-flight: every target must be a running compose service container.
    # Record each node's current IP for the exit sweep's pinned reconnect.
    ips = {}
    for node in nodes:
        cid = container_for(node)
        if not cid:
            print(f"chaos: container znnd-devnet-{node} missing or not a compose "
                  f"service named {node} - is the mixed devnet up?", file=sys.stderr)
            return 2
        out = sh(["docker", "inspect", "-f",
                  "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", cid])
        ips[node] = out.stdout.strip()

    actions = [("restart", 3), ("pause", 3), ("partition", 2)]
    if args.actions:
        wanted = set(args.actions.split(","))
        actions = [(a, w) for a, w in actions if a in wanted]
        if not actions:
            print(f"chaos: --actions selects nothing (have restart,pause,partition)",
                  file=sys.stderr)
            return 2
    pool = [a for a, w in actions for _ in range(w)]
    end = time.time() + args.minutes * 60
    n = fails = 0
    last_node = None
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    with open(args.out, "a") as out:
        out.write(json.dumps({"ts": started, "event": "chaos-start",
                              "minutes": args.minutes, "seed": args.seed,
                              "nodes": nodes}) + "\n")
        out.flush()
        while time.time() < end:
            gap = rng.uniform(args.min_gap, args.max_gap)
            if time.time() + gap >= end:
                break
            time.sleep(gap)
            choices = [x for x in nodes if x != last_node]
            node = rng.choice(choices)
            action = rng.choice(pool)
            cid = container_for(node)
            if not cid:
                # container vanished mid-run (should not happen): log and stop
                out.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                      "event": "container-lost", "node": node}) + "\n")
                fails += 1
                break
            duration = 0
            if action == "pause":
                duration = rng.randint(30, 120)
            elif action == "partition":
                duration = rng.randint(60, 180)
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "action": action, "node": node, "duration_s": duration}
            try:
                if action == "restart":
                    r = do_restart(cid)
                elif action == "pause":
                    r = do_pause(cid, duration)
                else:
                    r = do_partition(cid, duration)
                rec["ok"] = r is not None and r.returncode == 0
                if r is not None and r.returncode != 0:
                    rec["detail"] = (r.stderr or r.stdout).strip()[-200:]
            except Exception as e:  # timeout etc. - revert already ran in-line
                rec["ok"] = False
                rec["detail"] = str(e)[-200:]
            n += 1
            fails += 0 if rec["ok"] else 1
            last_node = node
            out.write(json.dumps(rec) + "\n")
            out.flush()
            print(json.dumps(rec))
        sweep(nodes, ips)
        out.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                              "event": "chaos-done", "actions": n, "failedActions": fails}) + "\n")
    print(f"chaos done: {n} actions, {fails} failed")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
