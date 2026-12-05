"""Exercise a patched Linux Core and the installed agent CLIs against a local model."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time

FIXTURE = Path(__file__).resolve().with_name("native_session_fixture.py")


def read_reply(stream):
    return json.loads(stream.readline(2**20))


def core_call(path, method, params):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(str(path))
        with sock.makefile("rb") as replies:
            for name, data in (("hello", {"generation": 1}), (method, params)):
                sock.sendall((json.dumps({"jsonrpc": "2.0", "id": name, "method": name, "params": data}) + "\n").encode())
                reply = read_reply(replies)
                if "error" in reply:
                    raise ValueError(reply["error"])
                if name == "hello":
                    assert "doc_flock_v1" in reply["result"]["features"]
            return reply["result"]


def adapter_call(path, req):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect(str(path))
        sock.sendall((json.dumps(req) + "\n").encode())
        with sock.makefile("rb") as reader:
            return read_reply(reader)


def wait_for(fn, passes, description):
    deadline = time.monotonic() + 18
    last = None
    while time.monotonic() < deadline:
        try:
            last = fn()
            if passes(last):
                return last
        except (OSError, ValueError) as exc:
            last = str(exc)
        time.sleep(0.04)
    raise AssertionError(f"{description}: {last}")


def integrate(core, agy, root, hold):
    runtime = root / "run"
    runtime.mkdir(mode=0o700)
    home = root / "home"
    home.mkdir()
    core_path = runtime / "fixture.sock"
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "SHELL": "/bin/sh", "TERM": "xterm",
           "XDG_RUNTIME_DIR": str(runtime), "HC_SESSION": "fixture", "HC_SOCKET": str(core_path),
           "XDG_STATE_HOME": str(root / "state"), "XDG_CONFIG_HOME": str(root / "config"),
           "XDG_CACHE_HOME": str(root / "cache"), "XDG_DATA_HOME": str(root / "data"), "POWR_TEST_AGY": str(agy)}
    model = subprocess.Popen([sys.executable, str(FIXTURE), "model", str(root)], env=env)
    try:
        wait_for(lambda: (root / "model-port").exists(), bool, "model startup")
        subprocess.run([core, "server", "start"], env=env, cwd=root, check=True, timeout=8)
        terminals = {}
        for app in ("codex", "claude", "agy"):
            terminals[app] = core_call(core_path, "terminal.run", {"argv": [sys.executable, str(FIXTURE), app, str(root)],
                                       "cwd": str(root), "no_parent": True})["address"]
        tabs = [{"id": app, "name": app, "root": {"type": "block", "content": {"terminal": address}}}
                for app, address in terminals.items()]
        layout = {"spaces": [{"id": "ws", "name": "Offline tests", "tabs": tabs}]}
        change = {"name": "herdr-app", "value": layout, "version": 0}
        core_call(core_path, "doc.set", change)
        version = core_call(core_path, "doc.get", {"name": "herdr-app"})["version"]
        if hold:
            print(json.dumps({"root": str(root), "runtime": str(runtime), "adapterDir": str(runtime/"powr-sessions"),
                              "socket": str(core_path), "workspace": "ws", "workspaceVersion": version,
                              "terminals": terminals}), flush=True)
            while not (root / "release").exists():
                time.sleep(0.3)
            return
        st = core_path.stat()
        base = {"core": str(core_path), "coreDev": st.st_dev, "coreIno": st.st_ino, "workspace": "ws",
                "workspaceVersion": version, "shareEpoch": secrets.token_hex(32)}
        directory = runtime / "powr-sessions"
        directory.mkdir(mode=0o700, exist_ok=True)
        grants = directory / ".powr-grants"
        grants.mkdir(mode=0o700)
        token = secrets.token_hex(32)
        grant = grants / token
        fd = os.open(grant, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX, 1, 0)
            bindings = {}
            for app, address in terminals.items():
                path = directory / (address + ".sock")
                def call(op, **args):
                    return adapter_call(path, {**base, "op": op, **args})
                info = wait_for(lambda: call("info"), lambda r: r.get("status") == "idle", app + " initialization")
                gen = info["generation"]
                assert info["shareEpoch"] == base["shareEpoch"] and info["workspaceVersion"] == version
                bindings[app] = gen
                for i in range(2):
                    text = "REQUEST_OFFLINE_APPROVAL" if i == 1 and app != "agy" else "Hello offline agent."
                    assert call("send", generation=gen, grant=token, text=text)["ok"]
                    if text == "REQUEST_OFFLINE_APPROVAL":
                        offer = wait_for(lambda: call("screen", generation=gen), lambda r: r.get("approval"), app + " offer")
                        args = {"generation": gen, "grant": token, "approval_id": offer["approval"]["id"], "decision": "allow"}
                        assert call("approve", **args)["ok"]
                        assert not call("approve", **args)["ok"]
                    result = wait_for(lambda: call("screen", generation=gen), lambda r: r.get("status") == "idle",
                                      app + " turn completion")
                    assert "Offline " in result["text"], result
                print(f"{app}: 2 native turns; approve={info['capabilities']['approve']}", flush=True)
                if app == "agy":
                    assert call("send", generation=gen, grant=token, text="WAIT_OFFLINE_CANCEL")["ok"]
                    wait_for(lambda: call("screen", generation=gen), lambda r: r["capabilities"]["interrupt"], "ACP running")
                    assert call("interrupt", generation=gen, grant=token)["ok"]
                    wait_for(lambda: call("info"), lambda r: r.get("status") == "idle", "ACP cancelled")
                    assert call("send", generation=gen, grant=token, text="Next turn")["ok"]
                    wait_for(lambda: call("info"), lambda r: r.get("status") == "idle", "ACP resumed")
                    print("agy: typed single-turn cancellation and next turn verified.", flush=True)
                    assert call("send", generation=gen, grant=token, text="REQUEST_DESKTOP_APPROVAL")["ok"]
                    blocked = wait_for(lambda: call("screen", generation=gen), lambda r: r.get("desktopRequired"), "ACP permission")
                    assert not blocked["approval"] and blocked["status"] == "blocked"
                    # Read from the local test terminal only. The mobile
                    # snapshot must contain neither the grant nor its token.
                    def decision():
                        screen = subprocess.check_output([core, "read", address], env=env, cwd=root, text=True)
                        return re.findall(r":allow ([0-9a-f]{48})", screen)
                    local_token = wait_for(decision, bool, "desktop-only offer")[-1]
                    assert local_token not in blocked["text"]
                    assert not call("approve", generation=gen, grant=token, approval_id=local_token, decision="allow")["ok"]
                    subprocess.run([core, "send", address, ":allow " + local_token], env=env, cwd=root, check=True,
                                   stdout=subprocess.DEVNULL)
                    wait_for(lambda: call("info"), lambda r: r.get("status") == "idle", "desktop approval")
                    assert (root / "agy-approved-write").read_text() == "desktop approved"
                    print("agy: native desktop-only approval and phone refusal verified.", flush=True)
                    continue
                assert call("send", generation=gen, grant=token, text="REMEMBER_OFFLINE_MARKER")["ok"]
                wait_for(lambda: call("info"), lambda r: r.get("status") == "idle", "source saved")
                switchr = [sys.executable, str(FIXTURE.parents[1] / "switchr.py")]
                rows = subprocess.check_output([*switchr, "which", "--json"], cwd=root, env=env, text=True)
                instance = json.loads(rows)[address]["instance"]
                moved = subprocess.run([*switchr, "move", address, "offline-b", "--instance", instance, "--json"],
                                       cwd=root, env=env, text=True, capture_output=True)
                assert moved.returncode == 0, (moved.stdout, moved.stderr)
                assert not call("send", generation=gen, grant=token, text="old account")["ok"]
                new = call("info")
                assert new["account"] == "offline-b" and new["generation"] != gen
                gen = bindings[app] = new["generation"]
                assert call("send", generation=gen, grant=token, text="RECALL_OFFLINE_CONTEXT")["ok"]
                result = wait_for(lambda: call("screen", generation=gen), lambda r: r.get("status") == "idle", "target resumed")
                assert "Previous context present." in result["text"], result["text"]
                print(f"{app}: desktop account switch, retained conversation and stale-phone rejection verified.", flush=True)
            assert (root / "approved-write").read_text() == "approved once"
            fcntl.flock(fd, fcntl.LOCK_EX)
            grant.unlink()
            fcntl.flock(fd, fcntl.LOCK_UN)
            for app, address in terminals.items():
                path = directory / (address + ".sock")
                stale = {**base, "op": "send", "grant": token, "generation": bindings[app], "text": "revoked"}
                assert not adapter_call(path, stale)["ok"]
                new = {**base, "shareEpoch": secrets.token_hex(32)}
                info = adapter_call(path, {**new, "op": "info"})
                assert info["generation"] != bindings[app]
                assert adapter_call(path, {**new, "op": "screen", "generation": info["generation"]})["text"] == ""
            core_call(core_path, "doc.set", {**change, "version": version})
            assert not adapter_call(path, {**new, "op": "info"})["ok"]
            print("Revocation, epoch reset and real layout revision verified.", flush=True)
        finally:
            os.close(fd)
    finally:
        subprocess.run([core, "server", "stop"], env=env, cwd=root, stdout=subprocess.DEVNULL, timeout=10)
        model.terminate()
        model.wait(timeout=4)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--agy", type=Path, required=True)
    parser.add_argument("--hold", action="store_true", help="serve until a release file is created under the printed root")
    opts = parser.parse_args()
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run in a network namespace containing only loopback.")
    with tempfile.TemporaryDirectory(prefix="native-powr-", dir="/tmp") as scratch:
        integrate(opts.core.resolve(strict=True), opts.agy.resolve(strict=True), Path(scratch), opts.hold)
