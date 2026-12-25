#!/usr/bin/python3 -I
"""Herdr status relay for one Switchr tmux pane (Linux, user-owned PTYs only)."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import select
import socket
import stat
import subprocess
import sys
import time


TMUX = "/usr/bin/tmux"
APPS = {"codex": "codex", "claude": "claude-code", "gemini": "antigravity", "grok": "grok"}
PROGRAMS = {"codex": ("codex",), "claude": ("claude",), "gemini": ("agy",), "grok": ("grok", "agent-host")}
STATES = {"idle", "working", "done", "blocked", "error", "clear"}
PREFIX = b"\033]7501;"
REPLY = PREFIX + b"?:states=idle,working,done,blocked,error:kinds=permission,question,auth\033\\"
SESSION = re.compile(r"herdr-[a-zA-Z0-9_-]{1,28}--(codex-([a-z0-9][a-z0-9-]{0,23})|claude|gemini|grok)--[0-9a-f]{12}")
FORMAT = ("#{session_name} #{client_pid} #{client_tty} #{pane_id} #{pane_pid} "
          "#{session_windows} #{window_panes}")


def process(pid):
    proc = Path("/proc") / str(pid)
    if proc.stat().st_uid != os.getuid():
        raise ValueError("Foreign process")
    fields = (proc / "stat").read_text().rsplit(") ", 1)[1].split()
    if fields[0] in ("Z", "X", "x"):
        raise ValueError("Exited")
    return proc, fields[19], fields[2] == fields[5]


def client(line):
    name, cpid, tty, pane, pid, windows, panes = line.split(" ")
    match = SESSION.fullmatch(name)
    if (not match or windows != "1" or panes != "1" or not pid.isdecimal() or not cpid.isdecimal()
            or not re.fullmatch(r"%\d+", pane) or not re.fullmatch(r"/dev/pts/\d+", tty)):
        return None
    proc, birth, front = process(int(cpid))
    if not front or not (proc / "exe").samefile(TMUX) or os.readlink(proc / "fd/1") != tty:
        return None
    # Never follow a client to another session via switch-client. Only the
    # exact attach argv created by herdr-safe may receive a status report.
    args = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    if args[1:] != [b"-N", b"attach-session", b"-E", b"-t", b"=" + name.encode()]:
        return None
    terminal = next((v[15:] for v in (proc / "environ").read_bytes().split(b"\0")
                     if v.startswith(b"HC_TERMINAL_ID=")), b"")
    if not re.fullmatch(rb"t[0-9a-z]{1,24}", terminal):
        return None
    kind = "codex" if match[2] else match[1]
    agent, started, _ = process(int(pid))
    if (agent / "comm").read_text().strip() not in PROGRAMS[kind]:
        return None
    return dict(address=terminal.decode(), client=int(cpid), tty=tty, birth=birth, pane=pane,
                pid=int(pid), started=started, kind=kind, alias=match[2])


def clients():
    env = dict(os.environ)
    for key in ("TMUX", "TMUX_TMPDIR"):
        env.pop(key, None)
    out = subprocess.run([TMUX, "-N", "list-clients", "-F", FORMAT], check=True, capture_output=True, env=env, timeout=3)
    for line in out.stdout.decode(errors="replace").splitlines():
        with contextlib.suppress(OSError, ValueError, IndexError):
            row = client(line)
            if row:
                yield row


def reports(buffer, data, app):
    # Inspect only framed status records. Never forward text, titles, messages,
    # arbitrary escape sequences or nested agent reports to the outer terminal.
    buffer += data
    result = []
    while True:
        start = buffer.find(PREFIX)
        if start < 0:
            return buffer[-(len(PREFIX) - 1):], result
        buffer = buffer[start:]
        end = re.search(rb"[\x07\x1b]", buffer[len(PREFIX):])
        if not end:
            return (buffer if len(buffer) < 8192 else b""), result
        n = len(PREFIX) + end.start()
        if buffer[n:n+1] == b"\x1b" and len(buffer) == n + 1:
            return (buffer if n < 8192 else b""), result
        body, buffer = buffer[len(PREFIX):n], buffer[n:]
        if buffer.startswith(b"\x1b\\"):
            buffer = buffer[2:]
        elif buffer.startswith(b"\x07"):
            buffer = buffer[1:]
        else:
            continue
        if body == b"?":
            result.append("?")
            continue
        if len(body) > 8192 or not body.isascii():
            continue
        pairs = [v.split("=", 1) for v in body.decode().split(":") if "=" in v]
        fields = dict(pairs)
        if len(fields) != len(pairs):
            continue
        state = fields.get("state")
        source = fields.get("app", app)
        if state not in STATES or fields.get("id") or (source != app and not (
                app == "antigravity" and source in ("agy", "antigravity-cli"))):
            continue
        if state == "blocked" and fields.get("kind") in ("permission", "question", "auth"):
            state += ":kind=" + fields["kind"]
        if state.startswith(("working", "blocked")) and re.fullmatch(r"(?:100|[0-9]{1,2})", fields.get("progress", "")):
            state += ":progress=" + fields["progress"]
        result.append(state)


def publish(row, state):
    if not re.fullmatch(r"(?:idle|working|done|blocked|error|clear)(?::kind=(?:permission|question|auth))?(?::progress=(?:100|[0-9]{1,2}))?", state):
        return
    proc, birth, front = process(row["client"])
    if birth != row["birth"] or not front or not (proc / "exe").samefile(TMUX):
        return
    fd = os.open(row["tty"], os.O_WRONLY | os.O_NOFOLLOW | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if (st.st_uid != os.getuid() or not stat.S_ISCHR(st.st_mode) or not os.isatty(fd)
                or not os.path.samestat(st, (proc / "fd/1").stat()) or process(row["client"])[1] != birth):
            return
        app = APPS[row["kind"]]
        fields = "state=clear" if state == "clear" else f"state={state}:app={app}"
        data = PREFIX + fields.encode() + b"\033\\"
        return os.write(fd, data) == len(data)
    finally:
        os.close(fd)


def claude_status(proc, started):
    # Older Claude sessions missed their capability query. Never infer a
    # completion from the screen or use a stale session record after PID reuse.
    try:
        config = next((os.fsdecode(v[18:]) for v in (proc / "environ").read_bytes().split(b"\0")
                       if v.startswith(b"CLAUDE_CONFIG_DIR=")), str(Path.home() / ".claude"))
        path = Path(config) / "sessions" / (proc.name + ".json")
        if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return None
        data = json.loads(path.read_bytes())
        if str(data.get("procStart")) != started or str(data.get("pid")) != proc.name:
            return None
        return {"idle": "idle", "working": "working", "busy": "working", "blocked": "blocked",
                "waiting_for_input": "blocked", "error": "error"}.get(data.get("status"))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def clear(rows):
    old = list(rows)
    if old:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            for row in clients():
                if row in old:
                    with contextlib.suppress(OSError, ValueError, IndexError):
                        publish(row, "clear")


def relay(pane, pid, kind, legacy=False):
    recipients = {}
    try:
        forward(pane, pid, kind, legacy, recipients)
    finally:
        clear(recipients.values())


def repair():
    # Include detached panes, so a pre-upgrade Claude session will also
    # recover its status when the first Herdr client reconnects.
    path = Path(__file__).resolve()
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(path)):
        raise ValueError("Unsupported helper path")
    fmt = "#{session_name} #{pane_id} #{pane_pid} #{pane_pipe} #{session_windows} #{window_panes}"
    listing = subprocess.check_output([TMUX, "-N", "list-panes", "-a", "-F", fmt], timeout=3)
    for line in listing.decode(errors="replace").splitlines():
        fields = line.split(" ")
        if len(fields) != 6 or fields[3:] != ["0", "1", "1"]:
            continue
        name, pane, pid = fields[:3]
        match = SESSION.fullmatch(name)
        if not match or match[1] != "claude" or not re.fullmatch(r"%\d+", pane) or not pid.isdecimal():
            continue
        try:
            proc, started, _ = process(int(pid))
            if (proc / "comm").read_text().strip() != "claude" or not claude_status(proc, started):
                continue
            launch = f"exec /usr/bin/python3 -I {path} follow {pane[1:]} {pid} claude"
            subprocess.run([TMUX, "-N", "run-shell", "-b", "-t", pane, launch + " >/dev/null 2>&1"],
                           check=True, timeout=3)
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            # One task can exit between list-panes and run-shell.
            continue


def forward(pane, pid, kind, legacy, recipients):
    proc, started, _ = process(pid)
    app = APPS[kind]
    buffer = b""
    state = None
    native = False
    next_check = 0
    deadline = time.monotonic() + 20
    pending = []
    retry = {}
    while True:
        timeout = max(0, next_check - time.monotonic())
        changes = []
        if legacy:
            time.sleep(timeout)
        elif select.select([0], [], [], timeout)[0]:
            data = os.read(0, 65536)
            if not data:
                return
            buffer, changes = reports(buffer, data, app)
        now = time.monotonic()
        if not changes and now < next_check:
            continue
        if process(pid)[1] != started:
            return
        if (proc / "comm").read_text().strip() not in PROGRAMS[kind]:
            if now > deadline:
                return
            next_check = now + .25
            continue
        events = pending
        pending = []
        for change in changes:
            if change == "?":
                # The pipe's stdin is the pane output. Its stdout is connected
                # only to the new agent's stdin, never the user's shell.
                if (not legacy and not native and now < deadline and process(pid)[1:] == (started, True)
                        and (proc / "comm").read_text().strip() in PROGRAMS[kind]):
                    os.write(1, REPLY)
                    deadline = 0
            else:
                native = True
                if change != (events[-1] if events else state):
                    events.append(change)
        if not native and kind == "claude":
            observed = claude_status(proc, started)
            if observed and observed != state:
                events.append(observed)
        if not events and now < next_check:
            continue
        next_check = now + (1 if kind == "claude" and not native else 2)
        if not events and not state and not retry:
            continue
        try:
            targets = [c for c in clients() if c["pane"] == pane and c["pid"] == pid
                       and c["kind"] == kind and c["started"] == started]
        except (OSError, subprocess.SubprocessError):
            pending = events[-16:]
            next_check = now + .25
            continue
        active, unsent = {}, {}
        for row in targets:
            key = row["client"], row["birth"]
            updates = (retry.get(key, []) + events)[-16:]
            if not updates and key not in recipients and state:
                # A stale completion must not create another toast on attach.
                updates = ["idle" if state == "done" else state]
            for i, change in enumerate(updates):
                with contextlib.suppress(OSError, ValueError, IndexError):
                    if publish(row, change):
                        continue
                unsent[key] = updates[i:]
                next_check = min(next_check, now + .25)
                break
            active[key] = row
        retry = unsent
        if events:
            state = events[-1] if events[-1] != "clear" else None
        recipients.clear()
        if state or retry:
            recipients.update(active)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("clients")
    sub.add_parser("repair")
    for action in ("pipe", "follow"):
        cmd = sub.add_parser(action)
        cmd.add_argument("pane")
        cmd.add_argument("pid", type=int)
        cmd.add_argument("kind", choices=APPS)
    args = parser.parse_args()
    if args.action == "clients":
        print(json.dumps(list(clients())))
    elif args.action == "repair":
        repair()
    elif re.fullmatch(r"\d+", args.pane) and args.pid > 1:
        if args.action == "follow" and args.kind != "claude":
            raise ValueError("Only existing Claude sessions have a verified status file")
        if args.action == "follow":
            guard = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            guard.bind(f"\0herdr-follow-{os.getuid()}-{args.pid}")
        relay("%" + args.pane, args.pid, args.kind, args.action == "follow")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        sys.exit(1)
