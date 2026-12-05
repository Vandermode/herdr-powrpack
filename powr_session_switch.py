"""Switchr's local management client. The phone protocol has no account operations."""

import json
import os
from pathlib import Path
import re
import socket
import stat
import struct


def directory():
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "powr-sessions/desktop"


def possible(address):
    return bool(re.fullmatch(r"t[0-9a-z]{1,24}", address or "")) and (directory() / (address + ".sock")).is_socket()


def connect(address, foreground_pid):
    if not isinstance(foreground_pid, int) or foreground_pid <= 1 or not re.fullmatch(r"t[0-9a-z]{1,24}", address):
        return None
    # Read only the launch environment for the foreground PID reported by
    # this Core. The kernel credential of the Unix listener must be that PID.
    try:
        env = dict(v.split(b"=", 1) for v in Path(f"/proc/{foreground_pid}/environ").read_bytes().split(b"\0") if b"=" in v)
        core = Path(os.fsdecode(env[b"HC_TERMINAL_SOCKET"])).resolve(strict=True)
        if env[b"HC_TERMINAL_ID"] != address.encode():
            return None
        st = core.stat()
        folder = Path(os.fsdecode(env[b"XDG_RUNTIME_DIR"])) / "powr-sessions/desktop"
        path = folder / (address + ".sock")
        if not path.is_socket():
            return None
        for p in (folder.parent.parent, folder.parent, folder):
            info = p.lstat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077 or not stat.S_ISDIR(info.st_mode):
                raise ValueError("Invalid Switchr management directory.")
        return path, {"core": str(core), "coreDev": st.st_dev, "coreIno": st.st_ino,
                      "terminal": address, "pid": foreground_pid}
    except (FileNotFoundError, PermissionError, KeyError, ProcessLookupError):
        return None


def request(connection, op, **params):
    path, identity = connection
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(45 if op == "move" else 2)
        sock.connect(str(path))
        peer = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", peer)[:2] != (identity["pid"], os.getuid()):
            raise ValueError("The desktop agent was replaced.")
        sock.sendall((json.dumps({**identity, "op": op, **params}) + "\n").encode())
        with sock.makefile("rb") as response:
            return json.loads(response.readline(8192))
