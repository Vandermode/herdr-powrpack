"""macOS Notification Center for local and connected remote Herdr agents."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata


LABEL = "dev.herdr.powrpack.agent-notifications"
LOCATION = Path.home() / "Library/Application Support/Herdr Powr Pack"
AGENT_PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
ADDRESS = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,63}/)?t[0-9a-z]+")


def transitions(records, frame):
    """Yield (terminal, title suffix) once per transition. Seed snapshots quietly."""
    kind = frame.get("method")
    data = frame.get("params", {}) if kind == "missed" else frame
    if "terminals" in data:
        old = records.copy()
        records.clear()
        for rec in data["terminals"]:
            addr = rec["address"]
            if rec.get("state") != "live":
                continue
            records[addr] = rec
            prev = old.get(addr)
            if not prev or (prev.get("created_ms"), prev.get("pid")) != (rec.get("created_ms"), rec.get("pid")):
                continue
            before = (prev.get("status") or {}).get("state")
            after = (rec.get("status") or {}).get("state")
            if after == "blocked" and before != after:
                yield rec, "needs input"
            elif before == "working" and after in ("idle", "done") and rec.get("turn", 0) > prev.get("turn", 0):
                rec["_announced"] = True
                yield rec, "finished a turn"
            elif after == "idle":
                rec["_announced"] = prev.get("_announced", before == "done")
        return
    if kind != "event":
        return
    event = frame["params"]
    addr, change, data = event.get("terminal"), event["type"], event.get("data") or {}
    rec = records.get(addr)
    if change in ("finished", "removed", "lost"):
        records.pop(addr, None)
    elif change in ("created", "restarted") and data.get("state") == "live":
        if rec and change == "created" and rec.get("created_ms") == data.get("created_ms") and rec.get("pid") == data.get("pid"):
            return
        records[addr] = data
        if (data.get("status") or {}).get("state") == "blocked":
            yield data, "needs input"
    elif rec:
        if change == "status":
            before = (rec.get("status") or {}).get("state")
            rec["status"] = data.get("status") or {}
            after = rec["status"].get("state")
            if before == after:
                return
            if after == "blocked":
                rec["_announced"] = False
                yield rec, "needs input"
            elif after == "done" or (after == "idle" and before == "working"):
                if not rec.get("_announced", before == "done"):
                    rec["_announced"] = True
                    yield rec, "finished a turn"
            elif after == "idle" and before == "done":
                rec["_announced"] = True
            elif after != "idle":
                rec["_announced"] = False
        elif change == "foreground":
            rec["foreground"] = data
        elif change in ("labels", "turn"):
            rec[change] = data.get(change)


def identity(rec):
    fg, status = rec.get("foreground") or {}, rec.get("status") or {}
    fields = [rec.get("created_ms"), rec.get("pid"), fg.get("pid"), fg.get("name"), status.get("app")]
    if rec.get("state") == "live" and all(fields):
        return fields


def current(hc, address):
    result = subprocess.run([hc, "get", address], capture_output=True, timeout=8)
    return json.loads(result.stdout) if result.returncode == 0 else {}


def visible(text):
    return "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)[:120]


def post(args, rec, suffix):
    addr = rec["address"]
    if not ADDRESS.fullmatch(addr):
        return
    app = (rec.get("status") or {}).get("app")
    name = {"codex": "Codex", "claude": "Claude Code", "claude-code": "Claude Code",
            "agy": "Antigravity", "antigravity": "Antigravity", "grok": "Grok",
            "hermes": "Hermes", "gemini": "Gemini"}.get(app, "Agent")
    host = addr.split("/")[0] if "/" in addr else "This Mac"
    where = (rec.get("labels") or {}).get("where") or addr
    cmd = [args.notifier, "-title", f"{name} {suffix}", "-message", f"{host} | {visible(where)}",
           "-group", "herdr-" + addr, "-activate", "dev.herdr.app"]
    target = identity(rec)
    if target:
        # Only a matching, still-live process can be focused. No terminal input is sent.
        callback = [sys.executable, str(Path(__file__).resolve()), "--hc", args.hc, "--desktop",
                    args.desktop, "focus", addr, json.dumps(target)]
        env = [k + "=" + os.environ[k] for k in ("HC_HOME", "HERDR_APP_HOME") if k in os.environ]
        cmd += ["-execute", shlex.join(["/usr/bin/env", *env, *callback])]
    result = subprocess.run(cmd, timeout=60, stdin=subprocess.DEVNULL)
    if result.returncode:
        print(f"Notification delivery exited with status {result.returncode}", file=sys.stderr)


def watch(args):
    records = {}
    while True:
        with subprocess.Popen([args.hc, "events", "--json"], stdout=subprocess.PIPE) as events:
            for line in events.stdout:
                try:
                    for rec, suffix in transitions(records, json.loads(line)):
                        post(args, rec, suffix)
                except (ValueError, OSError, subprocess.TimeoutExpired, KeyError) as error:
                    print(f"Notification event failed ({type(error).__name__})", file=sys.stderr)
        time.sleep(3)


def replace(path, payload):
    if path.is_file() and path.read_bytes() == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(payload)
    os.replace(out.name, path)
    return True


def install(args):
    if sys.platform != "darwin":
        raise SystemExit("Install from the logged-in Mac desktop.")
    paths = [shutil.which(item) for item in (args.hc, args.desktop, args.notifier)]
    if not all(paths):
        raise SystemExit("Install hc, herdr-app and terminal-notifier 3 first.")
    watcher = LOCATION / Path(__file__).name
    changed = replace(watcher, Path(__file__).read_bytes())
    argv = [sys.executable, str(watcher), "--hc", paths[0], "--desktop", paths[1], "--notifier", paths[2], "watch"]
    job = {"Label": LABEL, "ProgramArguments": argv, "RunAtLoad": True, "KeepAlive": True,
           "LimitLoadToSessionType": "Aqua", "ThrottleInterval": 10,
           "EnvironmentVariables": {k: os.environ[k] for k in ("HC_HOME", "HERDR_APP_HOME") if k in os.environ}}
    changed = replace(AGENT_PLIST, plistlib.dumps(job)) or changed
    domain = "gui/" + str(os.getuid())
    service = domain + "/" + LABEL
    loaded = subprocess.run(["launchctl", "print", service], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if changed and loaded:
        subprocess.run(["launchctl", "bootout", service], check=True)
    if changed or not loaded:
        subprocess.run(["launchctl", "bootstrap", domain, str(AGENT_PLIST)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hc", default="hc")
    parser.add_argument("--desktop", default="herdr-app")
    parser.add_argument("--notifier", default="terminal-notifier")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("install", "watch"):
        actions.add_parser(name)
    focus = actions.add_parser("focus")
    focus.add_argument("address")
    focus.add_argument("identity", type=json.loads)
    args = parser.parse_args()
    if args.action == "install":
        install(args)
    elif args.action == "watch":
        watch(args)
    elif ADDRESS.fullmatch(args.address) and args.identity and identity(current(args.hc, args.address)) == args.identity:
        subprocess.run([args.desktop, "do", "agent.focus", "--terminal", args.address], check=True, timeout=8)


if __name__ == "__main__":
    main()
