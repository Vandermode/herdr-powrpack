"""Report lifecycle events only from the Gemini process launched by Switchr."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid


STATES = {"SessionStart": "idle", "BeforeAgent": "working", "AfterAgent": "done",
          "Notification": "blocked", "AfterTool": "working", "SessionEnd": "clear"}


def process(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
    return int(fields[1]), fields[19]


def emitter():
    """The hook runner spawns a shell and our interpreter, never a shell tool."""
    pid = os.getppid()
    for _ in range(3):
        exe = Path(f"/proc/{pid}/exe").resolve(strict=True).name
        if exe not in {"sh", "dash", "bash", "zsh"}:
            return pid
        pid, _ = process(pid)
    return None


def origin_matches(pid, owner, start, binary, node):
    if pid is None or process(owner)[1] != start:
        return False
    exe = os.path.realpath(f"/proc/{pid}/exe")
    if exe != binary:
        if exe != node:
            return False
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[1:]
        # Gemini's supervisor may insert Node memory/debug flags before the entry point.
        driver = next((a for a in args if a and not a.startswith(b"-")), b"")
        if not driver.startswith(b"/") or os.path.realpath(os.fsdecode(driver)) != binary:
            return False
    if pid == owner:
        return True
    # Gemini's supervisor starts its UI as a direct IPC child. A CLI started
    # through a shell tool is underneath that UI and cannot claim its events.
    if process(pid)[0] != owner:
        return False
    initial = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    return any(x.startswith(b"NODE_CHANNEL_FD=") for x in initial)


def report():
    key = os.environ.get("SWITCHR_GEMINI_RUN", "")
    tty = os.environ.get("SWITCHR_GEMINI_TTY", "")
    if not re.fullmatch("[0-9a-f]{32}", key) or not re.fullmatch(r"/dev/pts/[0-9]+", tty):
        return
    owner = int(os.environ["SWITCHR_GEMINI_PID"])
    start = os.environ["SWITCHR_GEMINI_START"]
    pid = emitter()
    if not origin_matches(pid, owner, start, os.environ["SWITCHR_GEMINI_BINARY"], os.environ["SWITCHR_GEMINI_NODE"]):
        return
    event = json.load(sys.stdin)
    state = STATES.get(event.get("hook_event_name"))
    project = os.path.realpath(os.environ["SWITCHR_GEMINI_PROJECT"])
    if not state or not event.get("cwd") or os.path.realpath(event["cwd"]) != project:
        return
    sid = str(uuid.UUID(event["session_id"]))
    record = {"owner": owner, "start": start, "worker": pid, "worker_start": process(pid)[1],
              "session": sid, "project": project}
    runtime = Path(os.environ["SWITCHR_GEMINI_RUNTIME"])
    session = runtime / (key + ".session")
    if state == "clear":
        if not session.exists() or json.loads(session.read_text()) != record:
            return
        session.unlink()
    else:
        with tempfile.NamedTemporaryFile(mode="w", dir=runtime, delete=False) as tmp:
            json.dump(record, tmp)
        os.replace(tmp.name, session)
    fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        if os.isatty(fd) and os.fstat(fd).st_rdev == os.stat(f"/proc/{owner}/fd/1").st_rdev:
            os.write(fd, f"\033]7501;state={state}:app=gemini\033\\".encode())
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        report()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    print("{}")
