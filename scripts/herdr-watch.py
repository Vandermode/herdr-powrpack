#!/usr/bin/python3 -I
"""Keep one minute of pressure history in memory and save it around incidents."""
from collections import deque
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import time


ROOT = Path.home() / ".local/state/herdr-watch"
CGROUP = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service")
INTERVAL = 2
BEFORE = 60
AFTER = 90
LIMIT = 10
MAX_BYTES = 4 * 1024 * 1024
LOG_NAME = re.compile(r"incident-\d{8}-\d{6}-[0-9a-f]{8}\.jsonl")


def lines(path):
    try:
        return path.read_text(errors="replace").splitlines()
    except OSError:
        return []


def holders():
    result = []
    for unit in CGROUP.glob("app.slice/hc-hold-*.service"):
        for pid in lines(unit / "cgroup.procs"):
            proc = Path("/proc") / pid
            if lines(proc / "comm") not in (["herdr-core"], ["hc"]):
                continue
            try:
                # A shell can outlive the holder. Record only the holder identity.
                if b"hold" in (proc / "cmdline").read_bytes().split(b"\0")[1:3]:
                    result.append(f"{unit.name}/{pid}")
                    break
            except OSError:
                continue
    return sorted(result)


def sample():
    pressure = {}
    for label, path in (("user", CGROUP / "memory.pressure"), ("memory", Path("/proc/pressure/memory")),
                        ("io", Path("/proc/pressure/io"))):
        for line in lines(path):
            scope, *values = line.split()
            pressure[label + "_" + scope] = dict(item.split("=", 1) for item in values)
    mem = {row.split(":")[0]: int(row.split()[1]) for row in lines(Path("/proc/meminfo"))
           if row.startswith(("MemAvailable:", "Cached:", "SwapFree:", "Dirty:", "Writeback:"))}
    disks = [row.split() for row in lines(Path("/proc/diskstats")) if not row.split()[2].startswith(("loop", "ram"))]
    processes = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            name, _, values = (path / "stat").read_text(errors="replace").rpartition(") ")
            fields = values.split()
            processes.append({"pid": int(path.name), "name": name.partition("(")[2][:32],
                              "rss_pages": int(fields[21]), "major_faults": int(fields[9])})
        except (OSError, IndexError, ValueError):
            continue
    top = sorted(processes, key=lambda p: p["rss_pages"], reverse=True)[:20]
    for process in top:
        for row in lines(Path("/proc") / str(process["pid"]) / "io"):
            if row.startswith(("read_bytes:", "write_bytes:")):
                key, value = row.split()
                process[key.rstrip(":")] = int(value)
    return {"utc": datetime.now(timezone.utc).isoformat(), "memory_kib": mem, "pressure": pressure,
            "disks": disks, "holders": holders(), "processes": top}


def incident(previous, current):
    if previous and set(previous["holders"]) - set(current["holders"]):
        return "holder disappeared"
    for key in ("user_full", "memory_full"):
        now = float(current["pressure"].get(key, {}).get("avg10", 0))
        old = float(previous["pressure"].get(key, {}).get("avg10", 0)) if previous else 0
        if now >= 50 > old:
            return "memory PSI full avg10 reached 50%"
    return None


def open_log():
    name = time.strftime("incident-%Y%m%d-%H%M%S-") + secrets.token_hex(4) + ".jsonl"
    dumps = sorted((p for p in ROOT.glob("incident-*.jsonl")
                    if LOG_NAME.fullmatch(p.name) and not p.is_symlink() and p.is_file()),
                   key=lambda p: p.stat().st_mtime_ns)
    output = (ROOT / name).open("xb")
    for old in dumps[:max(0, len(dumps) + 1 - LIMIT)]:
        old.unlink(missing_ok=True)
    return output


def append(output, item):
    data = (json.dumps(item, separators=(",", ":")) + "\n").encode()
    if len(data) > MAX_BYTES:
        data = b'{"omitted":"sample too large"}\n'
    if output.tell() + len(data) > MAX_BYTES:
        output.close()
        output = open_log()
        print(f"Continued in {output.name}", flush=True)
    output.write(data)
    return output


def capture():
    history = deque(maxlen=BEFORE // INTERVAL)
    output = None
    deadline = 0
    try:
        while True:
            now = time.monotonic()
            current = sample()
            reason = incident(history[-1] if history else None, current)
            if reason:
                current["trigger"] = reason
                if output is None:
                    output = open_log()
                    for item in history:
                        output = append(output, item)
                    print(f"Recording {reason}: {output.name}", flush=True)
                deadline = now + AFTER
            if output:
                output = append(output, current)
                output.flush()
                if now >= deadline:
                    print(f"Saved {output.name}", flush=True)
                    output.close()
                    output = None
            history.append(current)
            time.sleep(max(0.1, INTERVAL - (time.monotonic() - now)))
    finally:
        if output:
            output.close()


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Use a private ~/.local/state/herdr-watch directory (0700).")
    with (ROOT / "watch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Capture is already running. Reconnect to the existing monitor.")
        print(f"Monitoring memory pressure and Herdr holders. Logs: {ROOT}\n"
              "Ctrl+B then D to detach. Ctrl+C to stop.", flush=True)
        try:
            capture()
        except KeyboardInterrupt:
            print("Capture stopped.")


if __name__ == "__main__":
    main()
