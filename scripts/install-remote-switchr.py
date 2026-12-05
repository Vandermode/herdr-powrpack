#!/usr/bin/env python3
"""Install Switchr's per-user launcher on a Linux Herdr machine."""
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile


def main():
    repo = Path(__file__).resolve().parents[1]
    target = Path.home() / ".local/bin/herdr-switchr"
    marker = "# Managed by herdr-powrpack/scripts/install-remote-switchr.py"
    if target.is_symlink() or (target.exists() and marker not in target.read_text().splitlines()[:2]):
        sys.exit(f"An existing launcher occupies {target}")
    bins = []
    for program in ("hc", "node", "gemini"):
        executable = shutil.which(program)
        if not executable:
            sys.exit(f"Put {program} on PATH and run the installer again.")
        directory = str(Path(executable).absolute().parent)
        if directory not in bins:
            bins.append(directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    script = "\n".join((
        "#!/bin/sh", marker,
        "export PATH=" + shlex.quote(":".join(bins)) + ':"$PATH"',
        "export SWITCHR_REMOTE=1 NO_BROWSER=true",
        "export SWITCHR_LAUNCHER=" + shlex.quote(str(target)),
        "exec " + shlex.quote(str(repo / "switchr.py")) + ' "$@"', "",
    ))
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as handle:
        handle.write(script)
    os.chmod(handle.name, 0o755)
    os.replace(handle.name, target)
    print(target)


if __name__ == "__main__":
    main()
