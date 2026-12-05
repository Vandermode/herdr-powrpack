#!/usr/bin/env python3
"""Install Switchr's per-user launcher on a Linux Herdr machine."""
import os
import platform
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile


def main():
    repo = Path(__file__).resolve().parents[1]
    target = Path.home() / ".local/bin/herdr-switchr"
    marker = "# Managed by herdr-powrpack/scripts/install-remote-switchr.py"
    if target.is_symlink() or (target.exists() and marker not in target.read_text().splitlines()[:2]):
        sys.exit(f"An existing launcher occupies {target}")
    bins = []
    # Prefer Codex's native foreground process so Herdr can identify its PID
    # and verify the open rollout. npm normally interposes a Node launcher.
    codex = shutil.which("codex")
    if codex and Path(codex).resolve().name == "codex.js":
        package = Path(codex).resolve().parents[1]
        arch = platform.machine()
        suffix = {"x86_64": "x64", "aarch64": "arm64"}.get(arch)
        native = package / f"node_modules/@openai/codex-linux-{suffix}/vendor/{arch}-unknown-linux-musl/bin/codex"
        if suffix and native.is_file() and os.access(native, os.X_OK):
            bins.append(str(native.parent))
    for program in ("hc", "claude", "codex", "agy"):
        executable = shutil.which(program)
        if not executable:
            if program != "hc":
                continue
            sys.exit(f"Put {program} on PATH and run the installer again.")
        directory = str(Path(executable).absolute().parent)
        if directory not in bins:
            bins.append(directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Invoking Python explicitly also supports checkouts with CRLF shebangs.
    interpreter = [sys.executable, "-E", "-s", str(repo / "switchr.py")]
    subprocess.run([*interpreter, "hooks", "migrate"], check=True)
    script = "\n".join((
        "#!/bin/sh", marker,
        "export PATH=" + shlex.quote(":".join(bins)) + ':"$PATH"',
        "export SWITCHR_REMOTE=1 NO_BROWSER=true",
        "export SWITCHR_LAUNCHER=" + shlex.quote(str(target)),
        "exec " + shlex.join(interpreter) + ' "$@"', "",
    ))
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as handle:
        handle.write(script)
    os.chmod(handle.name, 0o755)
    os.replace(handle.name, target)
    print(target)


if __name__ == "__main__":
    main()
