"""Herdr's Codex picker. Use each signed-in profile's own history view."""

import concurrent.futures
import contextlib
import json
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import time

from switchr_profile import SwitchrError


THREAD_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def _read_history(cli, root):
    # A transient stdio query never attaches, resumes, signs in or takes a
    # writer lock. No user project is used as cwd. No conversation cache.
    env = dict(HOME=str(Path.home()), CODEX_HOME=str(root), LANG="C.UTF-8",
               PATH="/usr/local/bin:/usr/bin:/bin")
    end = time.monotonic() + 10
    pending = bytearray()

    def send(data):
        proc.stdin.write(json.dumps(data).encode() + b"\n")
        proc.stdin.flush()

    def request(seq, method, params):
        nonlocal pending
        send(dict(id=seq, method=method, params=params))
        while time.monotonic() < end:
            if b"\n" not in pending:
                if (len(pending) > 16 * 1024 * 1024 or
                        not select.select([proc.stdout], [], [], max(0, end - time.monotonic()))[0]):
                    break
                part = os.read(proc.stdout.fileno(), 65536)
                if not part:
                    break
                pending.extend(part)
                continue
            line, _, pending = pending.partition(b"\n")
            msg = json.loads(line)
            if msg.get("id") == seq:
                if isinstance(msg.get("result"), dict):
                    return msg["result"]
                break
        raise ValueError("Incompatible or unresponsive Codex history API")

    with subprocess.Popen([str(cli), "app-server", "--listen", "stdio://"], env=env,
                          cwd=Path.home(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            info = request(1, "initialize", dict(clientInfo=dict(name="herdr_resume", version="1.0"),
                                                 capabilities=dict(experimentalApi=True)))
            if info.get("codexHome") != str(root):
                raise ValueError("Unexpected Codex home")
            send(dict(method="initialized"))
            account = request(2, "account/read", {"refreshToken": False})
            if (account.get("account") or {}).get("type") != "chatgpt":
                raise ValueError("Profile is signed out")
            params = dict(sourceKinds=["cli", "vscode"], modelProviders=[], currentAccountOnly=True,
                          archived=False, useStateDbOnly=True, limit=100, sortKey="updated_at")
            rows = {}
            cursors = set()
            for seq in range(3, 43):
                page = request(seq, "thread/list", params)
                for entry in page["data"]:
                    row = _summary(entry)
                    if row:
                        rows.setdefault(row["id"], row)
                cursor = page.get("nextCursor")
                if not cursor:
                    return rows, False
                if not isinstance(cursor, str) or cursor in cursors:
                    raise ValueError("Invalid Codex history cursor")
                cursors.add(cursor)
                params["cursor"] = cursor
            return rows, True
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()
            try:
                proc.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()


def _summary(entry):
    uid, cwd = entry.get("id"), entry.get("cwd")
    if (not isinstance(uid, str) or not THREAD_ID.fullmatch(uid) or not isinstance(cwd, str)
            or not cwd.startswith("/") or not cwd.isprintable() or len(cwd) > 2048
            or entry.get("source") not in ("cli", "vscode") or entry.get("ephemeral")
            or entry.get("attachedToThreadId") or entry.get("archived")):
        return None
    title = entry.get("name") or entry.get("preview") or uid
    line = str(title).strip().split("\n", 1)[0][:180]
    title = " ".join("".join(c if c.isprintable() else " " for c in line).split())
    return dict(id=uid, folder=cwd, title=title or uid, updated=int(entry.get("updatedAt") or 0))


def _writers(profiles, rows):
    """Distinguish a joinable server from a different writer without touching locks."""
    owners, locks, pids = {}, {}, {}
    paths = {str(sock.resolve()): name for name, (_, sock) in profiles.items() if sock.is_socket()}
    with open("/proc/net/unix", errors="replace") as table:
        for line in table:
            f = line.rstrip("\n").split(None, 7)
            if len(f) == 8 and f[3:6] == ["00010000", "0001", "01"] and f[7] in paths:
                owners["socket:[" + f[6] + "]"] = paths[f[7]]
    with open("/proc/locks") as table:
        for line in table:
            f = line.split()
            if len(f) > 5 and f[3] == "WRITE" and f[4].isdigit():
                locks[f[5]] = f[4]
    for row in rows:
        root = profiles[row["accounts"][0]][0]
        try:
            info = (root / "thread-writer-locks" / (row["id"] + ".lock")).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            row["writer"] = "busy"
            continue
        pid = locks.get(f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}")
        if not pid:
            continue
        if pid not in pids:
            pids[pid] = "busy"
            with contextlib.suppress(OSError):
                for fd in (Path("/proc") / pid / "fd").iterdir():
                    with contextlib.suppress(FileNotFoundError):
                        target = os.readlink(fd)
                        if target in owners:
                            pids[pid] = owners[target]
                            break
        row["writer"] = pids[pid]


def history(cli, profiles, default):
    merged, accounts, limited = {}, [], False
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        queries = {name: pool.submit(_read_history, cli, root) for name, (root, _) in profiles.items()}
        for name, query in queries.items():
            try:
                items, truncated = query.result()
            except (AttributeError, ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
                continue
            accounts.append(name)
            limited |= truncated
            for uid, item in items.items():
                row = merged.setdefault(uid, dict(item, accounts=[]))
                row["accounts"].append(name)
    if not accounts:
        raise SwitchrError("Check the signed-in Codex profiles and the managed app-server installation.")
    rows = sorted(merged.values(), key=lambda item: item["updated"], reverse=True)
    _writers(profiles, rows)
    return dict(accounts=accounts, default=default if default in accounts else accounts[0],
                limited=limited, rows=rows)
