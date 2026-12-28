#!/usr/bin/python3 -I
"""Herdr status relay for one Switchr tmux pane (Linux, user-owned PTYs only)."""
import argparse
import contextlib
from datetime import datetime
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
SESSION = re.compile(r"herdr-[a-zA-Z0-9_-]{1,28}--(codex-([a-z0-9][a-z0-9-]{0,23})|claude|gemini|grok|shell)--[0-9a-f]{12}")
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


def client(line, *, for_close=False):
    name, cpid, tty, pane, pid, windows, panes = line.split(" ")
    match = SESSION.fullmatch(name)
    if (not match or windows != "1" or panes != "1" or not pid.isdecimal() or not cpid.isdecimal()
            or not re.fullmatch(r"%\d+", pane) or not re.fullmatch(r"/dev/pts/\d+", tty)):
        return None
    # Shells have no agent badge, status relay or notification target. Only
    # the close helper may ask for them, and it verifies the pane launch too.
    if match[1] == "shell" and not for_close:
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
    root, started, _ = process(int(pid))
    if kind != "shell" and (root / "comm").read_text().strip() not in PROGRAMS[kind]:
        return None
    return dict(address=terminal.decode(), client=int(cpid), tty=tty, birth=birth, pane=pane,
                pid=int(pid), started=started, kind=kind, alias=match[2])


def tmux_output(*args, timeout=3):
    env = dict(os.environ)
    for key in ("TMUX", "TMUX_TMPDIR"):
        env.pop(key, None)
    # Same opt-in as herdr-safe. Never silently redirect a missing private
    # server to an unrelated default server.
    path = Path.home() / ".local/state/herdr-powrpack/private-tmux"
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Unsafe private tmux directory.")
        env["TMUX_TMPDIR"] = str(path)
    return subprocess.run([TMUX, "-N", *args], check=True, capture_output=True, env=env, timeout=timeout).stdout


def describe_pane(row, name):
    """Read display metadata only for the already verified Switchr client.

    Keep titles out of list-clients' line protocol and the terminal relay.
    A disappearing pane or malformed title must not hide a valid badge.
    """
    pane = row["pane"]
    if row["kind"] not in ("claude", "codex"):
        return
    try:
        raw = tmux_output("display-message", "-pt", pane,
                          "#{session_name} #{pane_id} #{pane_pid} #{pane_title}", timeout=.2)
        prefix = f"{name} {pane} {row['pid']} ".encode()
        if not raw.startswith(prefix) or len(raw) > len(prefix) + 2049:
            return
        title = raw[len(prefix):].removesuffix(b"\n").decode()
        if (0 < len(title) <= 512 and title.isprintable() and title.strip()
                and title.strip() != socket.gethostname()):
            row["threadTitle"] = title.strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass


def clients(*, describe=False, identify=False, for_close=False):
    listing = tmux_output("list-clients", "-F", FORMAT).decode(errors="replace").splitlines()
    # Keep optional metadata comfortably within Switchr's 5s helper timeout.
    deadline = time.monotonic() + .65 if describe else 0
    cache = {}
    for line in listing:
        with contextlib.suppress(OSError, ValueError, IndexError):
            row = client(line, for_close=for_close)
            if row:
                if describe or identify or for_close:
                    name = line.split(" ", 1)[0]
                    row["session"] = name
                if describe:
                    key = name, row["pane"], row["pid"], row["started"]
                    if key not in cache and time.monotonic() < deadline:
                        describe_pane(row, name)
                        cache[key] = row.get("threadTitle")
                    if cache.get(key):
                        row["threadTitle"] = cache[key]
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


def record(path, limit=65536):
    """Only accept bounded, user-owned JSON files. Never block on a FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(fd)
            if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                return {}
            raw = stream.read(limit + 1)
            data = json.loads(raw) if len(raw) <= limit else None
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def claude_titles(title):
    """Accept a literal name or one Claude title decoration, never a fuzzy match."""
    if not title or len(title) > 512 or not title.isprintable():
        return set()
    names = {title}
    # Claude Code may prepend an eight-spoked asterisk to the live title.
    # Its session and job files continue to contain the undecorated name.
    plain = title.removeprefix("\u2733 ")
    if plain:
        names.add(plain)
    return names


def job_time_ms(value):
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if date.tzinfo is not None:
                return round(date.timestamp() * 1000)
        except (ValueError, OverflowError, OSError):
            pass
    return None


def suggested_followup(job):
    """A finished background turn can offer a reply without opening a prompt."""
    ask, result, flight = job.get("needsAsk"), job.get("output"), job.get("inFlight")
    if not all(isinstance(field, dict) for field in (ask, result, flight)):
        return False
    return (job.get("tempo") == "blocked" and ask.get("text") == job.get("needs")
            and all(isinstance(v, str) and v.strip() for v in
                    (ask.get("id"), ask.get("text"), result.get("result"), job.get("suggestedReply")))
            and flight.get("tasks") == flight.get("queued") == 0
            and not flight.get("kinds") and not flight.get("drainableMonitors"))


class ClaudeTurn:
    """Merge a worker's immediate state with its slower daemon summary."""

    def __init__(self):
        self.source = None
        self.early_ms = 0
        self.early_state = None

    def observe(self, session, job=None):
        # An interactive turn can end with background shell commands still running.
        live = {"idle": "idle", "shell": "idle", "working": "working", "busy": "working",
                "blocked": "blocked", "waiting_for_input": "blocked", "error": "error"}.get(session.get("status"))
        source = None if job is None else tuple(session.get(k) for k in ("sessionId", "jobId", "pid", "procStart"))
        if source != self.source:
            self.source = source
            self.early_ms = 0
            self.early_state = None
        if job is None:
            return live

        summary = {"working": "working", "blocked": "blocked", "error": "error",
                   "done": "idle", "idle": "idle"}.get(job.get("state"))
        changed = session.get("statusUpdatedAt")
        stamped = type(changed) is int and changed > 0
        cleared = job.get("needs") is None and job.get("needsAsk") is None
        active = cleared and job.get("tempo") == "active"
        if summary == "blocked" and stamped and changed >= self.early_ms:
            updated = job_time_ms(job.get("updatedAt"))
            if updated is not None:
                # A completed result can offer an optional follow-up. A fresh
                # worker can also resume before the daemon clears that offer.
                offer = changed >= updated and suggested_followup(job)
                # Once the request disappears the daemon can still write
                # state=blocked *after* the worker resumes. Require matching
                # tempo and worker status, never a timeout or a shell alone.
                idle = cleared and job.get("tempo") == "idle" and updated > self.early_ms
                if live == "working" and (active or (offer and changed > updated)):
                    self.early_ms, self.early_state = changed, live
                    return live
                if session.get("status") == "idle" and (idle or offer):
                    self.early_ms = 0
                    self.early_state = None
                    return "idle"
        if summary in ("blocked", "error", None):
            return summary
        if summary == "working":
            # Background shell tasks can keep the daemon job running long
            # after Claude has reported an idle turn. Require both sources.
            updated = job_time_ms(job.get("updatedAt"))
            if (live == "working" and stamped and job.get("tempo") == "idle"
                    and updated is not None and changed > max(updated, self.early_ms)):
                # The idle marker may belong to the previous turn even
                # though the enclosing job has been running continuously.
                self.early_ms = changed
            if (live == "idle" and stamped and job.get("tempo") == "idle"
                    and not job.get("needs") and updated is not None
                    and min(updated, changed) > self.early_ms):
                self.early_ms = 0
                self.early_state = None
                return "idle"
            if live in ("blocked", "error") and stamped and updated is not None and changed > updated:
                return live
            if self.early_ms:
                self.early_state = "working"
            return summary

        # A previous done can outlast an entire short turn. Never accept it
        # as a *new* completion just because the worker returned to shell.
        ended = job_time_ms(job.get("lastTerminalAt") or job.get("updatedAt"))
        if ended is None:
            return self.early_state or summary
        if active and job.get("lastTerminalAt") is None:
            # A new turn can clear the completion time but keep state=done.
            # Its updatedAt records activity, not the end of the new turn.
            ended = 0
        if ended >= self.early_ms:
            self.early_ms = 0
            self.early_state = None
        if (stamped and changed > max(ended, self.early_ms)
                and live in ("working", "blocked", "error")):
            self.early_ms, self.early_state = changed, live
        return self.early_state or summary


def attached_job(root, proc, pane, parent, turn):
    # parkedJobId identifies the job LEFT BEHIND, not the one being viewed.
    # The pane title contains the attached worker's name. This is
    # only a lookup hint, never an instruction, path, or source of status.
    if not (pane and re.fullmatch(r"%\d+", pane) and parent.get("kind") == "interactive"
            and parent.get("parkedJobId") and parent.get("cwd")):
        return None
    raw = tmux_output("list-panes", "-a", "-F", "#{pane_id} #{pane_pid} #{session_attached} #{pane_title}",
                      "-f", "#{&&:#{==:#{pane_current_command},claude},#{m:herdr-*--claude--*,#{session_name}}}")
    panes = [line.split(" ", 3) for line in raw.decode().splitlines()]
    titles = [row[3] for row in panes if len(row) == 4 and row[:2] == [pane, proc.name] and row[2] != "0"]
    if len(titles) != 1:
        return None
    candidates = claude_titles(titles[0])
    if not candidates or sum(1 for row in panes if len(row) == 4 and
                             candidates.intersection(claude_titles(row[3]))) != 1:
        return None
    matches = []
    for path in (root / "sessions").glob("*.json"):
        if not re.fullmatch(r"[1-9]\d{0,9}", path.stem) or path.stem == proc.name:
            continue
        worker = record(path)
        if (worker.get("kind") != "bg" or not isinstance(worker.get("name"), str)
                or worker["name"] not in candidates
                or worker.get("cwd") != parent["cwd"] or str(worker.get("pid")) != path.stem):
            continue
        try:
            child, birth, _ = process(int(path.stem))
            if birth != str(worker.get("procStart")) or not (child / "exe").samefile(proc / "exe"):
                continue
        except (OSError, ValueError, IndexError):
            continue
        matches.append(worker)
        if len(matches) > 1:
            return None
    if not matches:
        return None
    worker = matches[0]
    job = worker.get("jobId")
    if (not isinstance(job, str) or not re.fullmatch("[a-z0-9]{8}", job)
            or job == parent["parkedJobId"] or worker.get("unwatched") or not worker.get("sessionId")):
        return None
    data = record(root / "jobs" / job / "state.json", 1024 * 1024)
    if (data.get("daemonShort") != job or data.get("sessionId") != worker["sessionId"]
            or data.get("name") != worker["name"] or data.get("cwd") != parent["cwd"]):
        return None
    return turn.observe(worker, data)


def claude_snapshot(proc, started, pane, turn=None):
    # The interactive process can stay idle for a whole attached background
    # turn. Check even after an initial native OSC report from the front end.
    try:
        config = next((os.fsdecode(v[18:]) for v in (proc / "environ").read_bytes().split(b"\0")
                       if v.startswith(b"CLAUDE_CONFIG_DIR=")), str(Path.home() / ".claude"))
        root = Path(config)
        data = record(root / "sessions" / (proc.name + ".json")) if root.is_absolute() else {}
        if str(data.get("procStart")) != started or str(data.get("pid")) != proc.name:
            return None, False
        turn = turn or ClaudeTurn()
        if pane and data.get("parkedJobId"):
            # Missing or ambiguous metadata is not a return to the front end.
            return attached_job(root, proc, pane, data, turn), True
        return turn.observe(data), False
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return None, False


def claude_status(proc, started):
    return claude_snapshot(proc, started, None)[0]


class ClaudeTracker:
    def __init__(self):
        self.turn = ClaudeTurn()
        self.parked = False
        self.uncertain = False
        self.next_lookup = 0
        self.prompt_over = None

    def update(self, proc, started, pane, now, state, events, native):
        # Bound directory scans even if a busy front end emits a stream of OSCs.
        prompt_event = events and (self.prompt_over or events[-1].startswith("blocked:kind="))
        if self.parked and now < self.next_lookup and not prompt_event:
            return []
        self.next_lookup = now + .75
        return self.reconcile(claude_snapshot(proc, started, pane, self.turn), state, events, native)

    def reconcile(self, snapshot, state, events, native):
        observed, parked = snapshot
        previous = self.parked
        if observed or parked:
            self.parked = parked
        self.uncertain = self.parked and not observed
        if not self.parked:
            self.prompt_over = None
            if observed and (not native or previous) and not events and observed != state:
                return [observed]
            return events

        # An explicit permission, question or sign-in request can precede
        # the job file update. Do not let the same old snapshot cancel it.
        if events and events[-1].startswith("blocked:kind="):
            self.prompt_over = observed or "unknown"
            return [events[-1]] if events[-1] != state else []
        if self.prompt_over:
            if events and not events[-1].startswith("blocked"):
                self.prompt_over = None
            elif self.uncertain:
                return []
            elif self.prompt_over == "unknown":
                self.prompt_over = observed
                return []
            elif observed == self.prompt_over:
                return []
            else:
                self.prompt_over = None

        # Core counts working -> clear as an ended turn, even after a long
        # outage. Wait for positive evidence, including when titles collide.
        if self.uncertain:
            return []
        # Front-end frames may contain idle -> working in a single read.
        # Only forward the current job state and matching native details.
        for event in reversed(events):
            if event.split(":")[0] == observed:
                return [event] if event != state else []
        if state and state.split(":")[0] == observed:
            return []
        return [observed]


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
    tracker = ClaudeTracker() if kind == "claude" else None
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
        if tracker:
            events = tracker.update(proc, started, pane, now, state, events, native)
        if not events and now < next_check:
            continue
        next_check = now + (1 if kind == "claude" else 2)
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
                if tracker and tracker.uncertain:
                    # Do not replay a potentially stale state to a new viewer.
                    continue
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
    sub.add_parser("close-clients")
    sub.add_parser("targets")
    sub.add_parser("repair")
    for action in ("pipe", "follow"):
        cmd = sub.add_parser(action)
        cmd.add_argument("pane")
        cmd.add_argument("pid", type=int)
        cmd.add_argument("kind", choices=APPS)
    args = parser.parse_args()
    if args.action == "clients":
        print(json.dumps(list(clients(describe=True))))
    elif args.action == "close-clients":
        print(json.dumps(list(clients(for_close=True))))
    elif args.action == "targets":
        # Notification checks need an instance identity, never the title.
        print(json.dumps([dict(address=c["address"], client=c["client"], app=APPS[c["kind"]],
                              instance=f"{c['session'][-12:]}:{c['pane']}:{c['pid']}:{c['started']}")
                          for c in clients(identify=True)]))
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
