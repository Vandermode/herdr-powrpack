"""Forward Gemini lifecycle events to the Herdr terminal that launched it."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid


STATES = {"SessionStart": "idle", "BeforeAgent": "working", "AfterAgent": "done",
          "Notification": "blocked", "AfterTool": "working", "SessionEnd": "clear"}


def report():
    key = os.environ.get("SWITCHR_GEMINI_RUN", "")
    tty = os.environ.get("SWITCHR_GEMINI_TTY", "")
    if not re.fullmatch("[0-9a-f]{32}", key) or not re.fullmatch(r"/dev/pts/[0-9]+", tty):
        return
    event = json.load(sys.stdin)
    state = STATES.get(event.get("hook_event_name"))
    if not state:
        return
    sid = str(uuid.UUID(event["session_id"]))
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    runtime = data / "switchr/runtime"
    runtime.mkdir(parents=True, mode=0o700, exist_ok=True)
    session = runtime / (key + ".session")
    if state == "clear":
        session.unlink(missing_ok=True)
    else:
        with tempfile.NamedTemporaryFile(mode="w", dir=runtime, delete=False) as tmp:
            tmp.write(sid)
        os.replace(tmp.name, session)
    fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        if os.isatty(fd):
            os.write(fd, f"\033]7501;state={state}:app=gemini\033\\".encode())
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        report()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    print("{}")
