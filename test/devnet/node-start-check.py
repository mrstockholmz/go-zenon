#!/usr/bin/env python3
"""Node-start cases O-5 and O-8 (test plan L7) on single devnet containers.

O-5 (wallet key files, #186/#207/#258): a key file written by v0.0.10 opens
under dev; a malformed nonce, a wrong baseAddress, a truncated file and a
wrong version each give an error and no panic. The producer unlock path is
node/config.go:parseProducer; any error there exits the process non-zero
with the reason in the log. The v0.0.10 key file is the committed fixture
test/devnet/node-start/keyfile-v0.0.10.json (written by the v0.0.10 wallet
code at c3e0e88 from the public dev mnemonic; see the README next to it).

O-8 (spork-address binding, #286): chain.Init records the genesis spork
address on the first start of a database and refuses a later start under a
different one with ErrSporkAddressMismatch. The genesis momentum hash does
not commit to the spork address, so the changed genesis is the same chain;
the refusal is purely the node-local binding.

Each arm runs one container from the devnet image with a host-mounted
datadir, no published p2p ports and no devnet network, so it can run next
to a live devnet (distinct names o5-*/o8-*, host ports 38021/38022).

    test/devnet/node-start-check.py --case all --out docs/test-results/<dir>

Arms: o5-compat, o5-wrongpass (control), o5-nonce, o5-baseaddress,
o5-truncated, o5-version, o8 (all four O-8 starts in sequence).
Standard library only.
"""
import argparse, json, os, shutil, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DEVNET = os.path.join(ROOT, "docker", "devnet")
FIXTURE = os.path.join(HERE, "node-start", "keyfile-v0.0.10.json")
PRODUCER_KEY_NAME = "z1qq9n7fpaqd8lpcljandzmx4xtku9w4ftwyg0mq"
OTHER_ADDRESS = "z1qqvwzz2xq7q5gwk6uhcddgrpxlfcyzc8rsu82s"  # CommunitySporkAddress
IMAGE = os.environ.get("O5_IMAGE", "go-zenon-devnet:o5")
RPC_PORT = int(os.environ.get("O5_RPC_PORT", "38021"))

# Startup surfaces (stderr, exit 1). The manager's wallet-dir scan discards
# ReadKeyFile shape errors (wallet/manager.go: keyFile, _ := ReadKeyFile), so a
# keyfile with a bad nonce/version or truncated JSON is skipped and the node
# reports it as MISSING, not corrupt: the specific ErrKeyFileInvalid* values
# fire only at the ReadKeyFile unit level. baseAddress and password errors
# surface verbatim from Decrypt.
ERR_NOT_FOUND = "could not be found in the data directory"  # ErrKeyStoreNotFound
ERR_BASE = "base address does not match"   # ErrKeyFileAddressMismatch
ERR_WRONGPASS = "could not be decrypted with the provided password"
ERR_SPORK = "spork address"                # ErrSporkAddressMismatch wrap text


def sh(args, timeout=60):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def rpc_up(port, deadline_s=90):
    """True once the container's HTTP RPC answers ledger.getMomentumsByPage."""
    end = time.time() + deadline_s
    body = json.dumps({"jsonrpc": "2.0", "method": "ledger.getMomentumsByPage",
                       "params": [0, 1], "id": 1}).encode()
    while time.time() < end:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}", data=body,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


def container_state(name):
    out = sh(["docker", "inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", name])
    if out.returncode != 0:
        return None, None
    parts = out.stdout.split()
    return parts[0] == "true", int(parts[1])


def wait_exit(name, deadline_s=90):
    end = time.time() + deadline_s
    while time.time() < end:
        running, code = container_state(name)
        if running is False:
            return code
        time.sleep(2)
    return None


def logs_of(name):
    out = sh(["docker", "logs", name], timeout=30)
    return out.stdout + out.stderr


def file_log_of(name, datadir):
    """The node's own zenon.log (stdout shows only the entrypoint and the
    final stderr error; module logs like the spork-address binding go to
    the file). Read through docker exec: the container writes it as root,
    so the host-mounted copy is not readable by the invoking user. Only
    works while the container runs; stopped arms keep their evidence on
    stderr, which is where the startup errors are printed anyway."""
    running, _ = container_state(name)
    if not running:
        return ""
    out = sh(["docker", "exec", name, "cat", "/root/.znn/log/zenon.log"], timeout=30)
    return out.stdout if out.returncode == 0 else ""


def make_datadir(role, keyfile_bytes=None, password=None, spork_address=None):
    """Host datadir with config.json, genesis.json and (for a producer role)
    wallet/<PRODUCER_KEY_NAME>. Returns the path."""
    d = tempfile.mkdtemp(prefix="o5-")
    with open(os.path.join(DEVNET, role, "config.json")) as f:
        cfg = json.load(f)
    if password is not None and "Producer" in cfg:
        cfg["Producer"]["Password"] = password
    with open(os.path.join(d, "config.json"), "w") as f:
        json.dump(cfg, f, indent=2)
    with open(os.path.join(DEVNET, "genesis.json")) as f:
        genesis = json.load(f)
    if spork_address is not None:
        genesis["SporkAddress"] = spork_address
    with open(os.path.join(d, "genesis.json"), "w") as f:
        json.dump(genesis, f, indent=2)
    if keyfile_bytes is not None:
        os.makedirs(os.path.join(d, "wallet"))
        with open(os.path.join(d, "wallet", PRODUCER_KEY_NAME), "wb") as f:
            f.write(keyfile_bytes)
        os.chmod(os.path.join(d, "wallet", PRODUCER_KEY_NAME), 0o600)
    return d


def run_container(name, datadir):
    sh(["docker", "rm", "-f", name], timeout=30)
    r = sh(["docker", "run", "-d", "--name", name,
            "-p", f"127.0.0.1:{RPC_PORT}:35997",
            "-v", f"{datadir}:/root/.znn", IMAGE], timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"docker run failed: {r.stderr.strip()}")


def craft_keyfile(mutate):
    """The committed v0.0.10 fixture, optionally mutated. mutate gets the
    parsed dict and returns replacement bytes, or None to keep the file as
    raw bytes (truncation)."""
    with open(FIXTURE, "rb") as f:
        raw = f.read()
    if mutate is None:
        return raw
    doc = json.loads(raw)
    out = mutate(doc, raw)
    if out is not None:
        return out
    return json.dumps(doc, indent=2).encode()


def arm(name, expect, datadir, evidence, record):
    """Run one container and judge it. expect:
    {"start": True} -> RPC must answer, no 'unable to' in logs, no panic
    {"start": False, "needle": str} -> exit non-zero, needle in logs, no panic
    Returns (ok, detail)."""
    cname = f"o5-{name}"
    run_container(cname, datadir)
    try:
        if expect["start"]:
            ok = rpc_up(RPC_PORT, deadline_s=120)
            logs = logs_of(cname)
            running, _ = container_state(cname)
            detail = {"rpc": ok, "running": running}
            passed = ok and running and "unable to" not in logs and "panic" not in logs.lower()
            if not passed:
                detail["logtail"] = logs[-2000:]
        else:
            code = wait_exit(cname, deadline_s=120)
            logs = logs_of(cname)
            tail = logs.strip().splitlines()
            detail = {"exitCode": code, "lastline": tail[-1] if tail else ""}
            wantpanic = expect.get("wantpanic", False)
            passed = (code is not None and code != 0
                      and expect["needle"] in logs
                      and (("panic" in logs.lower()) == wantpanic))
            detail["panic"] = "panic" in logs.lower()
            if not passed:
                detail["logtail"] = logs[-2000:]
        with open(os.path.join(evidence, f"{name}.log"), "w") as f:
            f.write(logs)
        with open(os.path.join(evidence, f"{name}.zenon.log"), "w") as f:
            f.write(file_log_of(cname, datadir))
        record(name, passed, detail)
        return passed
    finally:
        sh(["docker", "rm", "-f", cname], timeout=30)


def o5_arms(evidence, record):
    results = {}
    fixture = craft_keyfile(None)

    # compat: v0.0.10-written keyfile opens under dev
    results["o5-compat"] = arm("compat", {"start": True},
                               make_datadir("pillar", fixture), evidence, record)
    # wrongpass control: same wallet, wrong password -> unlock must fail
    results["o5-wrongpass"] = arm("wrongpass", {"start": False, "needle": ERR_WRONGPASS},
                                  make_datadir("pillar", fixture, password="wrong"), evidence, record)
    # malformed nonce: 2 bytes instead of 12 -> scan skips the file -> not-found
    def bad_nonce(doc, raw):
        doc["crypto"]["nonce"] = "0x1234"
    results["o5-nonce"] = arm("nonce", {"start": False, "needle": ERR_NOT_FOUND},
                              make_datadir("pillar", craft_keyfile(bad_nonce)), evidence, record)
    # wrong baseAddress: another valid address -> Decrypt refuses
    def bad_base(doc, raw):
        doc["baseAddress"] = OTHER_ADDRESS
    results["o5-baseaddress"] = arm("baseaddress", {"start": False, "needle": ERR_BASE},
                                    make_datadir("pillar", craft_keyfile(bad_base)), evidence, record)
    # truncated file: first 200 bytes -> JSON decode fails in the scan -> not-found
    results["o5-truncated"] = arm("truncated", {"start": False, "needle": ERR_NOT_FOUND},
                                  make_datadir("pillar", fixture[:200]), evidence, record)
    # wrong version -> scan skips the file -> not-found
    def bad_version(doc, raw):
        doc["version"] = 2
    results["o5-version"] = arm("version", {"start": False, "needle": ERR_NOT_FOUND},
                                make_datadir("pillar", craft_keyfile(bad_version)), evidence, record)
    return results


def v0010_arms(evidence, record):
    """Cross-version control: the same crafted keyfiles under the v0.0.10
    image. v0.0.10 has no nonce-length check (#186) and no baseAddress
    check (#258), so the two arms discriminate: the short nonce panics in
    GCM Open (crypto/cipher: incorrect nonce length given to GCM), and the
    lying baseAddress is accepted and the node starts."""
    results = {}
    fixture = craft_keyfile(None)
    results["v0010-compat"] = arm("v0010-compat", {"start": True},
                                  make_datadir("pillar", fixture), evidence, record)
    results["v0010-wrongpass"] = arm("v0010-wrongpass", {"start": False, "needle": ERR_WRONGPASS},
                                     make_datadir("pillar", fixture, password="wrong"), evidence, record)

    def bad_nonce(doc, raw):
        doc["crypto"]["nonce"] = "0x1234"
    results["v0010-nonce"] = arm("v0010-nonce",
                                 {"start": False, "needle": "incorrect nonce length", "wantpanic": True},
                                 make_datadir("pillar", craft_keyfile(bad_nonce)), evidence, record)

    def bad_base(doc, raw):
        doc["baseAddress"] = OTHER_ADDRESS
    results["v0010-baseaddress"] = arm("v0010-baseaddress", {"start": True},
                                       make_datadir("pillar", craft_keyfile(bad_base)), evidence, record)
    return results


def o8_arms(evidence, record):
    results = {}
    datadir = make_datadir("rpc")  # no Producer; fresh database
    other = make_datadir("rpc", spork_address=OTHER_ADDRESS)

    def start(name, dirpath, expect_start, needle=None, logneedle=None):
        cname = f"o8-{name}"
        run_container(cname, dirpath)
        try:
            if expect_start:
                ok = rpc_up(RPC_PORT, deadline_s=120)
                logs = logs_of(cname)
                running, _ = container_state(cname)
                passed = ok and running and "panic" not in logs.lower()
                detail = {"rpc": ok, "running": running}
            else:
                code = wait_exit(cname, deadline_s=120)
                logs = logs_of(cname)
                tail = logs.strip().splitlines()
                passed = (code is not None and code != 0 and needle in logs
                          and "panic" not in logs.lower())
                detail = {"exitCode": code, "lastline": tail[-1] if tail else ""}
            flog = file_log_of(cname, dirpath)
            if logneedle is not None:
                passed = passed and logneedle in flog
                detail["logneedle"] = logneedle in flog
            with open(os.path.join(evidence, f"o8-{name}.log"), "w") as f:
                f.write(logs)
            with open(os.path.join(evidence, f"o8-{name}.zenon.log"), "w") as f:
                f.write(flog)
            record(f"o8-{name}", passed, detail)
            return passed
        finally:
            sh(["docker", "rm", "-f", cname], timeout=30)

    # first start records the binding (module log names the recorded address)
    results["o8-first"] = start("first", datadir, True,
                                logneedle="binding chain database to genesis spork address")
    # same genesis again: binding matches, starts
    results["o8-same"] = start("same", datadir, True)
    # different spork address on the same database: refused
    shutil.copy(os.path.join(other, "genesis.json"), os.path.join(datadir, "genesis.json"))
    results["o8-different"] = start("different", datadir, False, needle=ERR_SPORK)
    # control: fresh database under the changed genesis starts fine and
    # binds to the OTHER address
    results["o8-fresh-other"] = start("fresh-other", other, True,
                                      logneedle=OTHER_ADDRESS)
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default="all",
                    choices=["all", "o5", "o8"])
    ap.add_argument("--profile", default="dev", choices=["dev", "v0010"],
                    help="dev: the O-5/O-8 cases under the dev image. "
                         "v0010: the O-5 discrimination control under the "
                         "v0.0.10 image (O5_IMAGE=go-zenon-devnet:v0.0.10).")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    if not os.path.exists(FIXTURE):
        sys.exit(f"missing fixture {FIXTURE}")

    lines = []

    def record(name, passed, detail):
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "arm": name, "ok": bool(passed), **detail}
        lines.append(line)
        print(json.dumps(line)[:400], flush=True)

    sweep = sh(["docker", "ps", "-a", "--format", "{{.Names}}"])
    for n in sweep.stdout.split():
        if n.startswith(("o5-", "o8-")):
            sh(["docker", "rm", "-f", n], timeout=30)

    results = {}
    if args.profile == "v0010":
        results.update(v0010_arms(args.out, record))
    else:
        if args.case in ("all", "o5"):
            results.update(o5_arms(args.out, record))
        if args.case in ("all", "o8"):
            results.update(o8_arms(args.out, record))

    ok = all(results.values())
    summary = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "image": IMAGE, "case": args.case, "ok": ok,
               "arms": {k: bool(v) for k, v in results.items()}}
    with open(os.path.join(args.out, "result.json"), "w") as f:
        json.dump({"summary": summary, "arms": lines}, f, indent=2)
    print(json.dumps(summary))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
