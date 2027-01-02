#!/usr/bin/python3 -I
"""Start and reattach only Herdr-managed sessions on an independent Linux tmux server."""
import argparse
import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time


TMUX = "/usr/bin/tmux"
BIN = Path.home() / ".local/bin"
SESSION = re.compile(r"herdr-([A-Za-z0-9_-]{1,28})--(shell|claude|gemini|grok|watch|codex-[a-z0-9][a-z0-9-]{0,23})--([0-9a-f]{12})")


def tmux(*args):
    # Never let a missing server be replaced by one in Herdr's own cgroup.
    return [TMUX, "-N", *args]


def select_server():
    # Opt in by creating this private directory from an independent SSH
    # login. Never follow a nested client's socket or change the default.
    os.environ.pop("TMUX", None)
    os.environ.pop("TMUX_TMPDIR", None)
    path = Path.home() / ".local/state/herdr-powrpack/private-tmux"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("The private tmux directory must be owned by you and mode 0700.")
    if len(os.fsencode(path / f"tmux-{os.getuid()}" / "default")) >= 108:
        raise ValueError("The private tmux socket path is too long.")
    os.environ["TMUX_TMPDIR"] = str(path)


def check_group(pid):
    proc = Path("/proc") / str(pid)
    if proc.stat().st_uid != os.getuid():
        raise ValueError("Unexpected tmux owner.")
    group = (proc / "cgroup").read_text().splitlines()
    if not any(re.fullmatch(r"0::/user.slice/user-\d+\.slice/session-[\w-]+\.scope", line) for line in group):
        raise ValueError("tmux needs an independent login session outside the Herdr services.")


def check_server():
    result = subprocess.run(tmux("display-message", "-p", "#{pid}"), capture_output=True, text=True, timeout=5)
    if result.returncode or not result.stdout.strip().isdigit():
        if os.environ.get("TMUX_TMPDIR"):
            raise ValueError("In a separate SSH login run ~/.local/bin/herdr-safe start-private, then reopen +.")
        raise ValueError("Start tmux from a separate SSH login first: tmux new -d -s anchor")
    check_group(int(result.stdout))
    exit_on_detach = subprocess.check_output(tmux("show-options", "-sv", "exit-unattached"), timeout=5)
    if exit_on_detach.strip() != b"off":
        raise ValueError("tmux exit-unattached must be off to keep sessions running.")


def start_private():
    # Only a direct request from a login scope can start a new daemon.
    # Never adopt, stop or change another server, even on a double click.
    check_group("self")
    if not os.environ.get("TMUX_TMPDIR"):
        raise ValueError("First opt in with a private-tmux directory. See the persistent sessions guide.")
    if subprocess.run(tmux("has-session"), capture_output=True, timeout=5).returncode:
        subprocess.run([TMUX, "-f", "/dev/null", "new-session", "-d", "-s", "anchor",
                        "/usr/bin/sleep", "infinity"], check=True, timeout=8)
    check_server()


def sessions():
    fmt = "#{session_id} #{session_name} #{session_attached} #{session_activity}"
    output = subprocess.check_output(tmux("list-sessions", "-F", fmt), timeout=5)
    found = []
    for line in output.decode(errors="replace").splitlines():
        fields = line.split(" ")
        if (len(fields) != 4 or not re.fullmatch(r"\$\d+", fields[0]) or not SESSION.fullmatch(fields[1])
                or not fields[2].isdigit() or not fields[3].isdigit()):
            continue
        found.append({"id": fields[0], "name": fields[1], "attached": fields[2] != "0", "activity": int(fields[3])})
    return sorted(found, key=lambda s: s["activity"], reverse=True)


def menu_sessions():
    # One bounded lookup per detached task supplies both its display title
    # and, when the pane is verifiable, its identity for a later confirmation.
    rows = sessions()
    deadline = time.monotonic() + .6
    for row in rows:
        if row["attached"] or time.monotonic() >= deadline:
            continue
        try:
            target, _, token = detached_target(row)
            row.update(endToken=token, program=target["program"])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # An old, split or changing session can still be resumed.
    return rows


def verified_clients():
    # Reuse the relay's live /proc, foreground tty, exact attach argv and CLI
    # checks. Neither the desktop badge nor a tmux name authorizes an exit.
    helper = Path(__file__).resolve().with_name("herdr-status")
    st = helper.lstat()
    if helper.is_symlink() or not helper.is_file() or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError("Untrusted status helper.")
    return json.loads(subprocess.check_output(
        ["/usr/bin/python3", "-I", str(helper), "close-clients"], timeout=5))


def terminal(address):
    return json.loads(subprocess.check_output([BIN / "hc", "get", "--json", address], timeout=4))


# Only fixed fields and tightly validated identifiers belong in a tmux format.
# Recheck the pane, client count and links inside tmux's own command queue.
GUARD = ("#{pid}_#{session_id}_#{session_name}_#{session_last_attached}_#{pane_id}_#{pane_pid}_"
         "#{session_windows}_#{window_panes}_#{window_linked}_#{session_grouped}_#{pane_dead}_"
         "#{session_attached}_#{session_attached_list}_#{pane_current_command}")


def shell_identity(row, info):
    # An ordinary shell can run anything (including a nested agent). Verify
    # how Herdr created the pane, independent of the current program or title.
    args = info.get("argv")
    if not isinstance(args, list) or args[-3:] not in (
            ["herdr-safe", "new", "shell"], ["herdr-safe", "attach", row["session"]],
            ["herdr-safe", "share", row["session"]]):
        # Core reports the fallback shell in argv on OSC 7577 recovery.
        # The close verifier already proved the live tmux client, address
        # and foreground PID. Require the helper's recovery marker too.
        if args != ["/bin/bash"] or not row.get("client"):
            raise ValueError("Unknown terminal launcher.")
        env = (Path("/proc") / str(row["client"]) / "environ").read_bytes().split(b"\0")
        if b"HERDR_RECOVERED_SESSION=" + row["session"].encode() not in env:
            raise ValueError("Unknown terminal launcher.")
    raw = subprocess.check_output(tmux("display-message", "-pt", row["pane"],
        "#{pane_pid} #{pane_tty} #{pane_start_command}"), text=True, timeout=3)
    pid, tty, launch = raw.rstrip("\n").split(" ", 2)
    argv = shlex.split(launch)
    if (pid != str(row["pid"]) or not re.fullmatch(r"/dev/pts/[0-9]+", tty)
            or len(argv) != 6 or argv[:4] != ["/usr/bin/python3", "-I", str(Path(__file__).resolve()), "inside"]
            or not re.fullmatch(r"2f(?:[0-9a-f]{2})*", argv[4]) or argv[5] != "shell"):
        raise ValueError("Unknown terminal pane.")

    started, group, birth = pane_job(pid, tty)
    if started != row["started"]:
        raise ValueError("Terminal job changed.")
    return tty, group, birth


def pane_job(pid, tty):
    # Bind confirmation to the foreground job as well as the login shell.
    # A command can finish and another with the same name start in its place.
    device = os.stat(tty).st_rdev

    def job(number):
        proc = Path("/proc") / str(number)
        fields = (proc / "stat").read_text().rsplit(") ", 1)[-1].split()
        if (proc.stat().st_uid != os.getuid() or len(fields) < 20 or fields[0] in ("Z", "X", "x")
                or fields[3] != pid or int(fields[4]) != device or not fields[5].isdecimal()):
            raise ValueError("Terminal job changed.")
        return fields

    root = job(pid)
    group = root[5]
    front = root if group == pid else job(group)
    if front[2] != group or front[5] != group:
        raise ValueError("Terminal job changed.")
    return root[19], group, front[19]


def detached_target(session):
    # No attached Herdr client exists. Verify the original herdr-safe inside
    # launcher, the exact pane, and its foreground job instead. Never pass a
    # display title or an unverified identifier into a tmux command.
    name, sid = session["name"], session["id"]
    match = SESSION.fullmatch(name)
    if (not match or match[2] == "watch" or session["attached"] is not False
            or not re.fullmatch(r"\$[0-9]+", sid)):
        raise ValueError("Not a detached Herdr task.")
    kind, _, alias = match[2].partition("-")
    raw = subprocess.check_output(tmux("display-message", "-pt", sid,
        GUARD + "\t#{pane_tty}\t#{pane_start_command}\t#{pane_title}"),
        timeout=.2, stderr=subprocess.DEVNULL)
    stamp, tty, launch, title = raw.removesuffix(b"\n").split(b"\t", 3)
    stamp, tty = stamp.decode("ascii"), tty.decode("ascii")
    pattern = (r"[0-9]+_" + re.escape(sid) + "_" + re.escape(name) +
               r"_[0-9]*_(%[0-9]+)_([1-9][0-9]*)_1_1_0_0_0_0__([A-Za-z0-9_.+-]{1,64})")
    fields = re.fullmatch(pattern, stamp)
    if not fields or not re.fullmatch(r"/dev/pts/[0-9]+", tty):
        raise ValueError("Session changed or shared.")
    pane, pid, program = fields.groups()
    programs = {"codex": ("codex",), "claude": ("claude",), "gemini": ("agy",), "grok": ("grok", "agent-host")}
    if kind != "shell":
        if program not in programs[kind]:
            raise ValueError("Agent changed.")
        try:
            text = title.decode() if len(title) <= 2048 else ""
        except UnicodeDecodeError:
            text = ""
        if text.isprintable() and 0 < len(text) <= 512 and text.strip() not in ("", socket.gethostname()):
            session["threadTitle"] = text.strip()
    args = shlex.split(launch.decode())
    if len(args) >= 8 and args[-2] == "--resume":
        history_args(kind, args[-1])
        args = args[:-2]
        if kind == "codex" and alias == "main" and args[-1] == "--shared":
            args = args[:-1]
    if (len(args) not in (6, 7) or args[:4] != ["/usr/bin/python3", "-I", str(Path(__file__).resolve()), "inside"]
            or not re.fullmatch(r"2f(?:[0-9a-f]{2})*", args[4]) or args[5] != kind
            or (kind == "codex" and args[6:] != [alias])
            or (len(args) == 7 and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,23}", args[6]))
            or (kind in ("shell", "grok") and len(args) != 6)):
        raise ValueError("Unknown session launcher.")
    started, group, birth = pane_job(pid, tty)
    if int(pid) <= 1 or (kind != "shell" and group != pid):
        raise ValueError("Foreground job changed.")
    row = dict(session=name, pane=pane, pid=int(pid), started=started, kind=kind, program=program)
    identity = ["detached", stamp, tty, started, group, birth]
    return row, stamp, hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def end_detached(name, expected):
    if not SESSION.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Invalid session confirmation.")
    matches = [s for s in sessions() if s["name"] == name]
    if len(matches) != 1:
        raise ValueError("Session changed or already closed.")
    row, stamp, token = detached_target(matches[0])
    end_session(row, stamp, token, expected)
    return dict(session=name, token=token, ended=True)


def close_target(address, owner):
    if not re.fullmatch(r"t[0-9a-z]{1,24}", address) or not re.fullmatch(r"[1-9][0-9]{0,9}", owner):
        raise ValueError("Invalid Herdr terminal.")
    info = terminal(address)
    fg = info.get("foreground") or {}
    if (info.get("address") != address or info.get("state") != "live"
            or info.get("pid") != int(owner) or fg.get("name") != "tmux: client"):
        raise ValueError("Terminal changed.")
    matches = [c for c in verified_clients() if c["address"] == address and c["client"] == fg.get("pid")]
    if len(matches) != 1:
        raise ValueError("No unique managed session for this terminal.")
    row = matches[0]
    name, pane, pid = row["session"], row["pane"], row["pid"]
    match = SESSION.fullmatch(name)
    label = ("codex-" + (row.get("alias") or "")) if row["kind"] == "codex" else row["kind"]
    if (not match or match[2] != label or label == "watch"
            or not re.fullmatch(r"/dev/pts/[0-9]+", row["tty"])
            or not re.fullmatch(r"%[0-9]+", pane) or type(pid) is not int or pid <= 1):
        raise ValueError("Unknown session.")
    shell = shell_identity(row, info) if label == "shell" else None
    stamp = subprocess.check_output(tmux("display-message", "-pt", pane, GUARD),
                                    text=True, timeout=3).strip()
    # The stamp is interpolated into a tmux format. Disallow format syntax,
    # control characters and delimiters even for an arbitrary foreground job.
    program = {"gemini": "agy", "grok": "(?:grok|agent-host)", "shell": r"[A-Za-z0-9_.+-]{1,64}"}.get(
        row["kind"], re.escape(row["kind"]))
    pattern = (r"[0-9]+_\$[0-9]+_" + re.escape(name) + r"_[0-9]+_" + re.escape(pane) +
               f"_{pid}_1_1_0_0_0_1_" + re.escape(row["tty"]) + "_" + program)
    if not re.fullmatch(pattern, stamp):
        raise ValueError("Shared or changed session. Disconnect this tab only.")
    identity = [address, owner, info.get("created_ms"), row["client"], row["birth"],
                row["tty"], row["started"], stamp]
    if shell:
        identity.append(shell)
    token = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return row, stamp, token


def end_session(row, stamp, token, expected):
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or not secrets.compare_digest(token, expected):
        raise ValueError("The session changed. Reopen the close dialog.")
    guard = "#{==:" + GUARD + "," + stamp + "}"
    # session_attached_list is scoped to the target. client_pid in if-shell
    # can refer to an unrelated, more recently active tmux client on 3.2a.
    result = subprocess.check_output(tmux("if-shell", "-F", "-t", row["pane"], guard,
        "kill-pane -t " + row["pane"], "display-message -p refused"), timeout=5)
    # Removing the last pane may also exit an otherwise empty tmux server.
    if result.strip() or not subprocess.run(tmux("has-session", "-t", "=" + row["session"]),
                                            capture_output=True, timeout=3).returncode:
        raise ValueError("Session changed. Check the tab before trying again.")
    # tmux hangs up its PTY. Do not send keystrokes or signal a potentially
    # reused PID. Only report success once the verified pane root has exited.
    path = Path("/proc") / str(row["pid"]) / "stat"
    # Antigravity can take several seconds to finish its cleanup after HUP.
    for _ in range(180):
        try:
            stat = path.read_text().rsplit(") ", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            return
        if stat[19] != row["started"] or stat[0] in ("Z", "X", "x"):
            return
        time.sleep(.05)
    raise ValueError("The pane closed but its process has not exited yet.")


def history_args(kind, history):
    if history is None:
        return []
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", history):
        raise ValueError("Expected a specific saved conversation ID.")
    if kind == "codex":
        return ["resume", history]
    if kind in ("claude", "gemini"):
        return ["--", "--resume" if kind == "claude" else "--conversation", history]
    raise ValueError("This program cannot reopen a saved conversation.")


def main_home():
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def shared_client(home):
    """Use the app's managed CLI, never a PATH shim that adds --no-daemon."""
    package = home / ".codex/packages/app-server-daemon"
    cli = (package / "current/bin/codex").resolve(strict=True)
    info = cli.stat()
    if (not cli.is_relative_to(package / "releases") or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022 or not os.access(cli, os.X_OK)):
        raise ValueError("Unexpected managed Codex executable.")
    return cli


def shared_state(root, thread):
    # Inspect the listener without starting a daemon or handshaking on every menu open.
    sock = (root / "app-server-control/app-server-control.sock").resolve(strict=True)
    for path in (sock, sock.parent):
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Unsafe Codex socket.")
    if not sock.is_socket():
        raise ValueError("Missing Codex socket.")
    with open("/proc/net/unix", errors="replace") as unix:
        listener = next((f[6] for line in unix if len(f := line.split(None, 7)) == 8
                         and f[3:6] == ["00010000", "0001", "01"] and f[7].rstrip("\n") == str(sock)), None)
    if not listener:
        return "offline"

    # A stale lock *file* is normal. Never unlink it or acquire even a brief
    # competing lock. Codex remains authoritative if another client races us.
    lock = root / "thread-writer-locks" / (thread + ".lock")
    try:
        info = lock.lstat()
    except FileNotFoundError:
        return "ready"
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Unexpected Codex lock file.")
    key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    with open("/proc/locks") as locks:
        for line in locks:
            fields = line.split()
            if len(fields) < 6 or fields[5] != key or fields[3] != "WRITE":
                continue
            # A second client of the actual listener can join its own writer.
            for fd in (Path("/proc") / fields[4] / "fd").iterdir():
                try:
                    if os.readlink(fd) == f"socket:[{listener}]":
                        return "joined"
                except FileNotFoundError:
                    continue
            return "busy"
    return "ready"


def shared_entry():
    """One explicit, private project/thread binding. No server URLs or shell strings."""
    home = main_home()
    config = home / ".config/herdr-switchr/shared-codex.json"
    try:
        info, parent = config.lstat(), config.parent.lstat()
        if (not stat.S_ISREG(info.st_mode) or not stat.S_ISDIR(parent.st_mode)
                or info.st_size > 4096 or any(s.st_uid != os.getuid() or s.st_mode & 0o077
                                            for s in (info, parent))):
            return None
        pin = json.loads(config.read_bytes())
        if not isinstance(pin, dict) or pin.get("version") != 1:
            return None
        folder, thread = pin.get("folder"), pin.get("thread")
        if (not isinstance(folder, str) or not folder.startswith("/") or not folder.isprintable()
                or not isinstance(thread, str) or not history_args("codex", thread)):
            return None
    except (OSError, ValueError, RecursionError):
        return None

    entry = dict(folder=folder, thread=thread, state="offline")
    if "space" in pin:
        if not isinstance(pin["space"], str) or not re.fullmatch(r"sp[a-zA-Z0-9_-]{1,80}", pin["space"]):
            return None
        entry["space"] = pin["space"]
    root = home / ".codex"
    try:
        shared_client(home)
        # Never read the transcript or create a missing index.
        with closing(sqlite3.connect((root / "state_5.sqlite").as_uri() + "?mode=ro",
                                     timeout=.2, uri=True)) as db:
            row = db.execute("SELECT cwd, name FROM threads WHERE id=? AND archived=0", (thread,)).fetchone()
        if not row or row[0] != folder:
            return {**entry, "state": "unavailable"}
        if isinstance(row[1], str) and row[1].isprintable():
            entry["label"] = row[1][:100]
        entry["state"] = shared_state(root, thread)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        pass  # An unavailable optional target must not block the regular menu.
    return entry


def command(kind, account=None, history=None, shared=False):
    extra = history_args(kind, history)
    if shared:
        if kind != "codex" or account != "main" or not history:
            raise ValueError("Shared launch requires a pinned main Codex thread.")
        entry = shared_entry()
        if not entry or entry["folder"] != os.getcwd() or entry["thread"] != history:
            raise ValueError("The shared Codex target changed. Reopen the menu.")
        if entry["state"] == "busy":
            raise ValueError("This thread is still open in a standalone client. No session was stopped.")
        if entry["state"] not in ("ready", "joined"):
            raise ValueError("Check the original thread and the main Codex app server on this machine.")
        # Use the same verified picker as numbered launches when opted in.
        # The explicit flag keeps this shortcut on the main server even if
        # the default launch mode changes between discovery and exec.
        if (main_home() / ".config/herdr-switchr/codex-resume.json").is_file():
            return [str(BIN / "herdr-switchr"), "run", "--shared-main", "codex", "main", "--", *extra]
        return [str(shared_client(main_home())), "--remote", "unix://", *extra]
    switchr = str(BIN / "herdr-switchr")
    if kind == "codex":
        if not account or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,23}", account):
            raise ValueError("Select a registered Codex account.")
        return [switchr, "run", "codex", account, *(["--", *extra] if extra else [])]
    if kind in ("claude", "gemini"):
        if account is not None:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,23}", account):
                raise ValueError("Select a registered account.")
            return [switchr, "run", kind, account, *extra]
        return [switchr, "run-default", kind, *extra]
    if account is not None:
        raise ValueError("Unexpected account.")
    if kind == "shell":
        return [pwd.getpwuid(os.getuid()).pw_shell, "-l"]
    if kind == "watch":
        return ["/usr/bin/python3", "-I", str(BIN / "herdr-watch")]
    if kind == "grok":
        return [str(BIN / "grok")]
    raise ValueError("Unsupported program.")


def status_pipe(kind):
    pane = os.environ.get("TMUX_PANE", "")
    if kind == "shell" or kind == "watch" or not re.fullmatch(r"%\d+", pane):
        return
    status = Path(__file__).resolve().with_name("herdr-status")
    if not status.is_file() or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(status)):
        return
    # tmux expands strftime templates in pipe-pane commands, including %1234.
    line = "exec " + shlex.join(["/usr/bin/python3", "-I", str(status), "pipe", pane[1:], str(os.getpid()), kind])
    try:
        # Check ownership of the target and the free pipe in tmux's command queue.
        test = "#{&&:#{==:#{pane_pipe},0},#{==:#{pane_pid}," + str(os.getpid()) + "}}"
        subprocess.run(tmux("if-shell", "-F", "-t", pane, test,
                            "pipe-pane -IO -t " + pane + " " + shlex.quote(line)), check=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        print("Herdr status unavailable. The agent can still run.", file=sys.stderr)


def configure_term():
    if os.environ.get("TERM") not in ("screen", "tmux", "screen-256color"):
        return
    try:
        import curses
    except ImportError:
        return
    try:
        curses.setupterm("tmux-256color", 1)
        if curses.tigetnum("colors") >= 256:
            os.environ["TERM"] = "tmux-256color"
    except curses.error:
        pass  # Keep the server's terminfo on minimal installations.


def terminal_colors(value):
    # Herdr Paper defaults for older launchers. Only allow two RGB values.
    return value if re.fullmatch(r"[0-9a-fA-F]{6},[0-9a-fA-F]{6}", value) else "25272c,ffffff"


def configure_codex(account):
    # Configure the new pane before Codex probes tmux. Reattaching must not
    # reset a running terminal or change options on an unrelated session.
    fg, bg = terminal_colors(os.environ.pop("HERDR_TMUX_COLORS", "")).split(",")
    os.environ.pop("HERDR_CODEX_PAPER", None)
    pane = os.environ.get("TMUX_PANE", "")
    if not re.fullmatch(r"%[0-9]+", pane):
        return
    try:
        fields = subprocess.check_output(tmux("display-message", "-pt", pane,
            "#{pane_pid} #{session_id} #{session_name}"), text=True, timeout=3).strip().split()
        if len(fields) != 3 or fields[0] != str(os.getpid()) or not re.fullmatch(r"\$[0-9]+", fields[1]):
            return
        match = SESSION.fullmatch(fields[2])
        if not match or match[2] != "codex-" + account:
            return
        # Fullscreen Codex checks the session mouse option. Older tmux
        # needs explicit pane colors to answer the OSC 10/11 queries.
        subprocess.run(tmux("set-option", "-t", fields[1], "mouse", "on", ";",
                            "select-pane", "-t", pane, "-P", f"fg=#{fg},bg=#{bg}"),
                       check=True, timeout=3)
        if bg.lower() == "ffffff":
            os.environ["HERDR_CODEX_PAPER"] = "1"
    except (OSError, subprocess.SubprocessError):
        print("Could not configure Codex scrolling or colors.", file=sys.stderr)


def inside(directory, kind, account, history=None, shared=False):
    # Recheck inside the new pane in case the server changed since discovery.
    check_group("self")
    os.chdir(os.fsdecode(bytes.fromhex(directory)))
    argv = command(kind, account, history, shared)
    os.environ["PATH"] = f"{BIN}:/usr/local/bin:/usr/bin:/bin"
    os.environ["PWD"] = os.getcwd()
    configure_term()
    if kind == "codex":
        configure_codex(account)
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "SWITCHR_AGY_PROFILE",
                "OSC7577_TOKEN", "HERDR_RECOVERED_SESSION",
                "HC_TERMINAL", "HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SOCKET", "HC_SESSION", "HC_SCOPE"):
        os.environ.pop(key, None)
    status_pipe(kind)
    if shared:
        # Keep display settings, but never inherit another account's auth,
        # endpoint, proxy or config overrides from a long-lived tmux server.
        env = {k: os.environ[k] for k in ("TERM", "COLORTERM", "TMUX", "TMUX_PANE", "TMUX_TMPDIR",
                                         "LANG", "LC_CTYPE", "PATH", "PWD", "USER", "LOGNAME",
                                         "HERDR_CODEX_PAPER") if k in os.environ}
        env.update(HOME=str(main_home()), CODEX_HOME=str(main_home() / ".codex"))
        os.execve(argv[0], argv, env)
    os.execv(argv[0], argv)


def tab_context(address):
    # Ask the same Core that launched this terminal. Never start a server
    # or look up a matching number on another machine.
    raw = os.environ.get("HC_TERMINAL_SOCKET", "")
    sock = Path(raw)
    if (not re.fullmatch(r"t[0-9a-z]{1,24}", address) or not sock.is_absolute()
            or sock.is_symlink() or not sock.is_socket() or sock.stat().st_uid != os.getuid()):
        raise ValueError("Missing local Herdr socket.")
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(2)
        stream.connect(raw)
        with stream.makefile("rb") as reader:
            for method, params in (("hello", {"generation": 1}), ("terminal.get", {"terminal": address})):
                req = dict(jsonrpc="2.0", id=method, method=method, params=params)
                stream.sendall(json.dumps(req).encode() + b"\n")
                reply = json.loads(reader.readline(1024 * 1024))
                if reply.get("id") != method or not isinstance(reply.get("result"), dict):
                    raise ValueError("Cannot confirm terminal identity.")
    info = reply["result"]
    pid = info.get("pid")
    if (info.get("address") != address or info.get("state") != "live" or not info.get("keep")
            or type(info.get("created_ms")) is not int or pid not in (os.getpid(), os.getppid())):
        raise ValueError("Not the original kept terminal.")
    path = Path(raw + ".herdr-safe")
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError("Unsafe Herdr runtime directory.")
    birth = (Path("/proc") / str(pid) / "stat").read_text().rsplit(") ", 1)[1].split()[19]
    return path / address, info["created_ms"], [pid, birth]


def remember_tab(path, created, owner, name, key):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        json.dump(dict(created=created, owner=owner, name=name, key=key), tmp)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def saved_tab(path, created):
    if (path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077 or path.stat().st_size > 1024):
        raise ValueError("No private recovery record.")
    record = json.loads(path.read_bytes())
    if (not isinstance(record, dict) or record.get("created") != created
            or not isinstance(record.get("name"), str) or not SESSION.fullmatch(record["name"])
            or not isinstance(record.get("key"), str) or not re.fullmatch("[a-f0-9]{64}", record["key"])):
        raise ValueError("Discarded stale recovery record.")
    return record


def restore_tab(forget=False):
    # Core deliberately falls back to a plain shell on closely spaced
    # failures. This path is only entered by the new top-level Bash.
    path, created, owner = tab_context(os.environ.get("HC_TERMINAL_ID", ""))
    record = saved_tab(path, created)
    if record.get("owner") == owner:
        # Normal detach: the launch wrapper exec'd Bash in the same PID.
        path.unlink()
        return
    if forget:
        return
    check_server()
    attach(record["name"], expected=record["key"])


def recovery_key(row, address):
    # Stable across client and holder loss. A new tmux server, pane or
    # terminal must never inherit a resume command just by reusing a name.
    sid = row["id"]
    if row["attached"] or not re.fullmatch(r"\$[0-9]+", sid):
        raise ValueError("Session is already attached or changed.")
    fmt = ("#{pid} #{session_id} #{session_name} #{session_created} #{session_attached} "
           "#{session_windows} #{window_panes} #{window_linked} #{session_grouped} "
           "#{pane_dead} #{pane_id} #{pane_pid}")
    stamp = subprocess.check_output(tmux("display-message", "-pt", sid, fmt),
                                    text=True, timeout=3).rstrip("\n")
    match = re.fullmatch(r"([0-9]+) " + re.escape(sid + " " + row["name"]) +
                         r" [0-9]+ 0 1 1 0 0 0 %[0-9]+ ([0-9]+)", stamp)
    if not match:
        raise ValueError("Session changed, is shared or has multiple panes.")
    identity = [address, stamp, Path("/proc/sys/kernel/random/boot_id").read_text().strip()]
    for pid in match.groups():
        proc = Path("/proc") / pid
        if proc.stat().st_uid != os.getuid():
            raise ValueError("Unexpected process owner.")
        identity.append((proc / "stat").read_text().rsplit(") ", 1)[1].split()[19])
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def report_recovery(row, expected=None):
    # Herdr Core keeps this OSC 7577 record while this PID owns the client.
    # A normal detach ends that PID. A lost holder runs the fixed helper
    # again in the original tab. Never put the token or a prompt in argv.
    address = os.environ.get("HC_TERMINAL_ID", "")
    token = os.environ.pop("OSC7577_TOKEN", "")
    if (not re.fullmatch(r"t[0-9a-z]{1,24}", address) or not os.isatty(0) or not os.isatty(1)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{22,64}", token)):
        if expected is not None:
            raise ValueError("Missing Herdr terminal for recovery.")
        return
    try:
        path, created, owner = tab_context(address)
        key = recovery_key(row, address)
        if expected is not None and (not re.fullmatch(r"[0-9a-f]{64}", expected)
                                     or not secrets.compare_digest(expected, key)):
            raise ValueError("Original session changed. Use Persistent sessions to reconnect.")
        if expected is not None:
            prior = saved_tab(path, created)
            if prior["key"] != expected or prior["name"] != row["name"] or prior.get("owner") == owner:
                raise ValueError("No matching lost terminal.")
        remember_tab(path, created, owner, row["name"], key)
        argv = [str(Path(__file__).resolve()), "recover", row["name"], key]
        encoded = ",".join(base64.b64encode(arg.encode()).decode() for arg in argv)
        body = f"pid={os.getpid()}:time={int(time.time())}:argv={encoded}"
        mac = hashlib.sha256((body + ":" + token).encode()).hexdigest()
        os.write(1, f"\x1b]7577;{body}:mac={mac}\x1b\\".encode())
        if expected is not None:
            os.environ["HERDR_RECOVERED_SESSION"] = row["name"]
    except (ValueError, OSError, subprocess.SubprocessError):
        if expected is not None:
            raise
        # Older cores and nonstandard layouts retain manual reconnect.
        print("Automatic recovery unavailable for this session.", file=sys.stderr)


def attach(name, *, share=False, expected=None):
    if SESSION.fullmatch(name):
        for row in sessions():
            if row["name"] == name:
                if row["attached"] and not share:
                    raise ValueError("Already attached. Use Persistent sessions to explicitly share this terminal.")
                os.environ.pop("HERDR_RECOVERED_SESSION", None)
                if not share and SESSION.fullmatch(name)[2] != "watch":
                    report_recovery(row, expected)
                elif expected is not None:
                    raise ValueError("Cannot restore a shared client or monitor.")
                os.environ.pop("OSC7577_TOKEN", None)
                # Exact name, no detaching other clients or changing their SSH environment.
                os.execv(TMUX, tmux("attach-session", "-E", "-t", "=" + name))
    raise ValueError("That session has ended. Reopen Persistent sessions to refresh.")


def display_options():
    # A detached new-session otherwise starts at 80x24 with the environment
    # of the long-lived tmux server. Only carry over display capabilities.
    flags = []
    if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        flags.extend(["-e", "COLORTERM=truecolor"])
    try:
        cols, rows = os.get_terminal_size(0)
        if cols and rows:
            flags.extend(["-x", str(cols), "-y", str(rows)])
    except OSError:
        pass
    return flags


def configure_antigravity_wheel():
    """Match Herdr's one scroll report per line on its dedicated Linux server."""
    # tmux shares key tables across the server. Never touch the user's default
    # server, or replace even one custom binding in the private one.
    if os.environ.get("TMUX_TMPDIR") != str(Path.home() / ".local/state/herdr-powrpack/private-tmux"):
        return
    forward = "#{||:#{pane_in_mode},#{mouse_any_flag}}"
    agent = ("#{&&:#{m:herdr-*--gemini--????????????,#{session_name}},"
             "#{&&:#{==:#{window_panes},1},#{==:#{pane_current_command},agy}}}")
    root = f'if-shell -F "{forward}" "send -M" "copy-mode -e"'
    stock = [f"bind-key -T root WheelUpPane {root}"]
    query = ["list-keys", "-T", "root", "WheelUpPane"]
    # Consume the first tick too. Entering copy mode alone doesn't move,
    # and entering it with no history would leave the live screen frozen.
    bindings = [
        f"bind-key -T root WheelUpPane if-shell -F '{forward}' {{ send -M }} "
        f"{{ if-shell -F '{agent}' {{ if-shell -F '#{{history_size}}' "
        "{ copy-mode -e ; send-keys -X -N 1 scroll-up } } { copy-mode -e } }"
    ]
    for table in ("copy-mode", "copy-mode-vi"):
        for direction in ("Up", "Down"):
            key = f"Wheel{direction}Pane"
            query.extend([";", "list-keys", "-T", table, key])
            bind = f"bind-key -T {table} {key}"
            action = "scroll-" + direction.lower()
            stock.append(f"{bind} select-pane \\; send-keys -X -N 5 {action}")
            bindings.append(f"{bind} if-shell -F '{agent}' {{ send-keys -X -N 1 {action} }} "
                            f"{{ select-pane ; send-keys -X -N 5 {action} }}")
    try:
        current = subprocess.check_output(tmux(*query), stderr=subprocess.DEVNULL, timeout=3)
        if current.splitlines() == [line.encode() for line in stock]:
            # Fixed tmux commands only. No shell, client or subprocess per tick.
            subprocess.run(tmux("source-file", "-"), input=("\n".join(bindings) + "\n").encode(),
                           check=True, capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        print("Could not tune Antigravity scrolling. Keeping standard wheel handling.", file=sys.stderr)


def start(kind, account, history=None, shared=False):
    command(kind, account, history, shared)
    cwd = Path.cwd()
    folder = re.sub(r"[^A-Za-z0-9_-]", "_", cwd.name)[:28] or "home"
    label = kind + ("-" + account if kind == "codex" else "")
    name = f"herdr-{folder}--{label}--{secrets.token_hex(6)}"
    # tmux takes multiple command arguments as argv. An encoded cwd also
    # avoids tmux interpreting format strings or semicolons in directory names.
    args = ["/usr/bin/python3", "-I", str(Path(__file__).resolve()), "inside", os.getcwdb().hex(), kind]
    if account:
        args.append(account)
    if shared:
        args.append("--shared")
    if history is not None:
        args.extend(["--resume", history])
    display = display_options()
    if kind == "codex":
        colors = terminal_colors(os.environ.get("HERDR_TMUX_COLORS", ""))
        display.extend(["-e", "HERDR_TMUX_COLORS=" + colors])
    sid = subprocess.check_output(tmux("new-session", "-d", "-E", "-P", "-F", "#{session_id}",
                                      *display, "-s", name, *args), text=True, timeout=8).strip()
    if not re.fullmatch(r"\$\d+", sid):
        raise ValueError("tmux did not return a session ID.")
    subprocess.run(tmux("set-option", "-t", sid, "destroy-unattached", "off"), check=True, timeout=5)
    subprocess.run(tmux("set-option", "-t", sid, "status", "off"), check=True, timeout=5)
    if kind == "gemini":
        # Antigravity writes to the normal screen without requesting mouse
        # events. Keep its scrollback in tmux across detach and recovery.
        try:
            subprocess.run(tmux("set-option", "-t", sid, "mouse", "on"), check=True, timeout=3)
            configure_antigravity_wheel()
        except (OSError, subprocess.SubprocessError):
            print("Could not enable Antigravity mouse scrolling.", file=sys.stderr)
    attach(name)


def install_theme():
    """Install only the optional theme. Leave Codex config and logins untouched."""
    source = Path(__file__).resolve().with_name("herdr-paper-v1.tmTheme")
    data = source.read_bytes()
    root = Path.home() / ".codex"
    folder = root / "themes"
    if root.is_symlink() or not root.is_dir() or root.stat().st_uid != os.getuid():
        raise ValueError("Install the theme from the Codex account owner’s home.")
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / source.name
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or target.is_symlink():
        raise ValueError("Unexpected Codex theme path.")
    with tempfile.NamedTemporaryFile(dir=folder) as out:
        out.write(data)
        out.flush()
        try:
            os.link(out.name, target)
        except FileExistsError:
            if not target.is_file() or target.read_bytes() != data:
                raise ValueError("A different Codex theme already uses that name.")
    print(target)


def install():
    BIN.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent
    programs = {}
    for name in ("herdr-watch", "herdr-status", "herdr-safe"):
        data = (source / (name + ".py")).read_text(encoding="utf-8").encode()
        target = BIN / name
        if target.is_symlink() or (target.exists() and
                                   (not target.is_file() or target.read_bytes().splitlines()[:2] != data.splitlines()[:2])):
            raise ValueError(f"An existing program occupies {target}")
        programs[target] = data
    for target, data in programs.items():
        with tempfile.NamedTemporaryFile(dir=BIN, delete=False) as f:
            f.write(data)
        try:
            os.chmod(f.name, 0o700)
            os.replace(f.name, target)
        finally:
            Path(f.name).unlink(missing_ok=True)
        print(target)


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("install")
    actions.add_parser("install-theme")
    actions.add_parser("start-private", help="bring up the opted-in tmux server from an independent SSH login")
    actions.add_parser("restore-tab")
    actions.add_parser("forget-tab")
    actions.add_parser("list")
    for action in ("close-info", "end"):
        sub = actions.add_parser(action)
        sub.add_argument("address")
        sub.add_argument("owner")
        if action == "end":
            sub.add_argument("token")
    sub = actions.add_parser("end-detached")
    sub.add_argument("name")
    sub.add_argument("token")
    sub = actions.add_parser("recover")
    sub.add_argument("name")
    sub.add_argument("key")
    for action in ("attach", "share"):
        actions.add_parser(action).add_argument("name")
    for action in ("new", "inside"):
        sub = actions.add_parser(action)
        if action == "inside":
            sub.add_argument("directory")
        sub.add_argument("kind")
        sub.add_argument("account", nargs="?")
        sub.add_argument("--resume", metavar="UUID")
        sub.add_argument("--shared", action="store_true", help="Join the configured main Codex thread")
    args = parser.parse_args()
    if args.action == "install-theme":
        install_theme()
        return
    if args.action == "install":
        install()
        return
    if args.action == "inside":
        inside(args.directory, args.kind, args.account, args.resume, args.shared)
        return
    select_server()
    if args.action == "start-private":
        start_private()
        configure_antigravity_wheel()
        print("Private tmux ready. Reopen + in Herdr.")
        return
    if args.action in ("restore-tab", "forget-tab"):
        restore_tab(args.action == "forget-tab")
        return
    check_server()
    if args.action == "list":
        results = {"sessions": menu_sessions(), "grok": os.access(BIN / "grok", os.X_OK)}
        if entry := shared_entry():
            results["sharedCodex"] = entry
        print(json.dumps(results))
    elif args.action == "end-detached":
        print(json.dumps(end_detached(args.name, args.token)))
    elif args.action in ("close-info", "end"):
        row, stamp, token = close_target(args.address, args.owner)
        if args.action == "end":
            end_session(row, stamp, token, args.token)
        print(json.dumps({"session": row["session"], "kind": row["kind"], "token": token,
                          "ended": args.action == "end"}))
    elif args.action == "recover":
        attach(args.name, expected=args.key)
    elif args.action in ("attach", "share"):
        attach(args.name, share=args.action == "share")
    else:
        start(args.kind, args.account, args.resume, args.shared)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"herdr-safe: {error}")
