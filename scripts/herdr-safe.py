#!/usr/bin/python3 -I
"""Start and reattach only Herdr-managed sessions on an independent Linux tmux server."""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import subprocess
import sys
import tempfile


TMUX = "/usr/bin/tmux"
BIN = Path.home() / ".local/bin"
SESSION = re.compile(r"herdr-([A-Za-z0-9_-]{1,28})--(shell|claude|gemini|grok|watch|codex-[a-z0-9][a-z0-9-]{0,23})--([0-9a-f]{12})")


def tmux(*args):
    # Never let a missing server be replaced by one in Herdr's own cgroup.
    return [TMUX, "-N", *args]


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
        raise ValueError("Start tmux from a separate SSH login first: tmux new -d -s anchor")
    check_group(int(result.stdout))
    exit_on_detach = subprocess.check_output(tmux("show-options", "-sv", "exit-unattached"), timeout=5)
    if exit_on_detach.strip() != b"off":
        raise ValueError("tmux exit-unattached must be off to keep sessions running.")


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


def command(kind, account=None):
    switchr = str(BIN / "herdr-switchr")
    if kind == "codex":
        if not account or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,23}", account):
            raise ValueError("Select a registered Codex account.")
        return [switchr, "run", "codex", account, "--", "--no-daemon"]
    if kind in ("claude", "gemini"):
        if account is not None:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,23}", account):
                raise ValueError("Select a registered account.")
            return [switchr, "run", kind, account]
        return [switchr, "run-default", kind]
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


def inside(directory, kind, account):
    # Recheck inside the new pane in case the server changed since discovery.
    check_group("self")
    os.chdir(os.fsdecode(bytes.fromhex(directory)))
    argv = command(kind, account)
    os.environ["PATH"] = f"{BIN}:/usr/local/bin:/usr/bin:/bin"
    os.environ["PWD"] = os.getcwd()
    configure_term()
    if kind == "codex":
        configure_codex(account)
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "SWITCHR_AGY_PROFILE",
                "HC_TERMINAL", "HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SOCKET", "HC_SESSION", "HC_SCOPE"):
        os.environ.pop(key, None)
    status_pipe(kind)
    os.execv(argv[0], argv)


def attach(name, *, share=False):
    if SESSION.fullmatch(name):
        for row in sessions():
            if row["name"] == name:
                if row["attached"] and not share:
                    raise ValueError("Already attached. Use Persistent sessions to explicitly share this terminal.")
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


def start(kind, account):
    command(kind, account)
    cwd = Path.cwd()
    folder = re.sub(r"[^A-Za-z0-9_-]", "_", cwd.name)[:28] or "home"
    label = kind + ("-" + account if kind == "codex" else "")
    name = f"herdr-{folder}--{label}--{secrets.token_hex(6)}"
    # tmux takes multiple command arguments as argv. An encoded cwd also
    # avoids tmux interpreting format strings or semicolons in directory names.
    args = ["/usr/bin/python3", "-I", str(Path(__file__).resolve()), "inside", os.getcwdb().hex(), kind]
    if account:
        args.append(account)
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
    actions.add_parser("list")
    for action in ("attach", "share"):
        actions.add_parser(action).add_argument("name")
    for action in ("new", "inside"):
        sub = actions.add_parser(action)
        if action == "inside":
            sub.add_argument("directory")
        sub.add_argument("kind")
        sub.add_argument("account", nargs="?")
    args = parser.parse_args()
    if args.action == "install-theme":
        install_theme()
        return
    if args.action == "install":
        install()
        return
    if args.action == "inside":
        inside(args.directory, args.kind, args.account)
        return
    os.environ.pop("TMUX", None)
    os.environ.pop("TMUX_TMPDIR", None)
    check_server()
    if args.action == "list":
        print(json.dumps({"sessions": sessions(), "grok": os.access(BIN / "grok", os.X_OK)}))
    elif args.action in ("attach", "share"):
        attach(args.name, share=args.action == "share")
    else:
        start(args.kind, args.account)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"herdr-safe: {error}")
