#!/usr/bin/python3 -I
"""Opt in or out of skipping Bash startup work for Herdr tmux reconnects."""
import argparse
import os
from pathlib import Path
import stat
import subprocess
import tempfile


# Return from the sourced rc file only. Bash still runs Herdr's original
# argument vector and starts the usual login shell after the client exits.
# Use POSIX syntax so the guard is harmless when other shells source the file.
MARKER = b"# >>> herdr-safe fast resume >>>"
GUARD = rb'''# >>> herdr-safe fast resume >>>
if [ -n "${BASH_VERSION-}" ] && [ -n "${HC_TERMINAL_ID-}" ] && [ "$#" -eq 6 ] &&
   [ -t 0 ] && shopt -q login_shell &&
   [ "${BASH_EXECUTION_STRING-}" = '"$@"; exec "$0" -li' ] &&
   [ "$1" = sh ] && [ "$2" = -c ] &&
   [ "$3" = 'exec "$HOME/.local/bin/herdr-safe" "$@"' ] && [ "$4" = herdr-safe ] &&
   { [ "$5" = attach ] || [ "$5" = share ]; }; then
    case "$6" in herdr-*--*--????????????) return 0 ;; esac
fi
# <<< herdr-safe fast resume <<<

'''


def configure(home, enable):
    rc = home / ".bashrc"
    st = rc.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or
            st.st_nlink != 1 or st.st_mode & 0o022):
        raise ValueError("Expected a private, user-owned .bashrc without links")
    current = rc.read_bytes()
    if current.startswith(GUARD):
        original = current[len(GUARD):]
    else:
        original = current
    if MARKER in original or b"# <<< herdr-safe fast resume <<<" in original:
        raise ValueError("The Herdr block was edited or moved. Check .bashrc first.")
    updated = GUARD + original if enable else original
    if updated == current:
        return None
    subprocess.run(["/bin/bash", "--noprofile", "--norc", "-n"], input=updated,
                   env={"PATH": "/usr/bin:/bin"}, check=True)
    state = home / ".local/state/herdr-powrpack"
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=state, prefix="bashrc.before-", delete=False) as backup:
        backup.write(current)
        backup.flush()
        os.fsync(backup.fileno())
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as staged:
        try:
            staged.write(updated)
            staged.flush()
            os.fchown(staged.fileno(), -1, st.st_gid)
            os.fchmod(staged.fileno(), stat.S_IMODE(st.st_mode))
            os.fsync(staged.fileno())
            if (rc.lstat().st_ctime_ns != st.st_ctime_ns or not os.path.samestat(rc.lstat(), st)
                    or rc.read_bytes() != current):
                raise ValueError(".bashrc changed during installation")
            os.replace(staged.name, rc)
        finally:
            Path(staged.name).unlink(missing_ok=True)
    return Path(backup.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "remove"))
    try:
        saved = configure(Path.home(), parser.parse_args().action == "install")
        print(f"Previous .bashrc saved at {saved}" if saved else "Already configured.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"fast-resume: {exc}\n")
