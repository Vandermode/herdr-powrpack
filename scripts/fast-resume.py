#!/usr/bin/python3 -I
"""Opt in or out of skipping Bash startup work for Herdr tmux reconnects."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


# Return from the sourced rc file only. Bash still runs Herdr's original
# argument vector and starts the usual login shell after the client exits.
# Use POSIX syntax so the guard is harmless when other shells source the file.
MARKER = b"# >>> herdr-safe fast resume >>>"
LEGACY = rb'''# >>> herdr-safe fast resume >>>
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


# A native restore is run by Core inside a non-login shell. For a second
# loss in quick succession, Core may supply only an interactive Bash.
END = b"# <<< herdr-safe fast resume <<<"
GUARD = LEGACY.replace(END, rb'''if [ -n "${BASH_VERSION-}" ] && [ -n "${HC_TERMINAL_ID-}" ] && [ -n "${HC_TERMINAL_SOCKET-}" ] &&
   [ -t 0 ] && [ -t 1 ] && [ -f "$HC_TERMINAL_SOCKET.herdr-safe/$HC_TERMINAL_ID" ] &&
   [ -x "$HOME/.local/bin/herdr-safe" ]; then
    if [ "$#" -eq 2 ] && [ "${BASH_EXECUTION_STRING-}" = '"$1" __resume "$2"; exec "$0" -i' ]; then
        return 0
    fi
    if [ "$#" -eq 0 ] && [ -z "${BASH_EXECUTION_STRING-}" ]; then
        # Startup files can run before interactive job control is enabled.
        # Give tmux its own foreground group for status and close checks.
        set -m
        "$HOME/.local/bin/herdr-safe" restore-tab || :
        if [ -f "$HC_TERMINAL_SOCKET.herdr-safe/$HC_TERMINAL_ID" ]; then
            "$HOME/.local/bin/herdr-safe" forget-tab || :
        fi
    fi
fi
''' + END)


CONDA_OPEN = b"# >>> herdr-safe conda "
CONDA_ELSE = b"# <<< herdr-safe conda <<<\n"
CONDA_END = b"fi # herdr-safe conda\n"
INIT = b"# >>> conda initialize >>>\n"
DONE = b"# <<< conda initialize <<<\n"


def conda_activation(home, prefix):
    """Compile only a standard base activation. Never cache a user's environment."""
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(prefix)) or not prefix.is_relative_to(home):
        raise ValueError("Use a Conda installation inside your home directory.")
    exe = prefix / "bin/conda"
    profile = prefix / "etc/profile.d/conda.sh"
    for p in (exe, profile):
        st = p.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise ValueError("Expected user-owned Conda files.")
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", SHELL="/bin/bash")

    def ask(*args):
        return subprocess.check_output([exe, "shell.bash", *args], env=env, timeout=25, text=True).strip()

    hook = ask("hook")
    if not hook.endswith("\nconda activate base") or hook.removesuffix("conda activate base").strip() != profile.read_text().strip():
        raise ValueError("The Conda hook is customized or does not activate base.")
    env.update(PS1="HERDR_PROMPT", CONDA_SHLVL="0", PATH=f"{prefix}/condabin:/usr/bin:/bin")
    # Compare the real activation against the shape we know how to replay.
    # Only emit fixed paths and literal shell statements. In particular, never
    # eval or save activator output, per-user variables or the installer's PATH.
    expected = [
        "PS1='(base) HERDR_PROMPT'",
        f"export PATH='{prefix}/bin:{env['PATH']}'",
        f"export CONDA_PREFIX='{prefix}'", "export CONDA_SHLVL='1'",
        "export CONDA_DEFAULT_ENV='base'", "export CONDA_PROMPT_MODIFIER='(base) '",
        f"export CONDA_EXE='{exe}'", "export _CE_M=''", "export _CE_CONDA=''",
        f"export CONDA_PYTHON_EXE='{prefix}/bin/python'",
    ]
    files = sorted((prefix / "etc/conda/activate.d").glob("*.sh"))
    if any(not re.fullmatch(r"[a-zA-Z0-9_.-]+", p.name) for p in files):
        raise ValueError("Unsupported Conda activation script name.")
    scripts = [f'. "{p}"' for p in files]
    if ask("activate", "base").splitlines() != expected + scripts:
        raise ValueError("The Conda base activation has changed. Keep the original hook.")
    return [f'. "{profile}"', 'PS1="(base) $PS1"', f'export PATH="{prefix}/bin:$PATH"',
            *expected[2:], *scripts]


def wrap_conda(rc, home, prefix):
    start, marker, tail = rc.partition(INIT)
    block, end, rest = tail.partition(DONE)
    # A custom command between the markers must never disappear in Herdr.
    stock = f"""# !! Contents within this block are managed by 'conda init' !!
__conda_setup="$('{prefix}/bin/conda' 'shell.bash' 'hook' 2> /dev/null)"
if [ $? -eq 0 ]; then
    eval "$__conda_setup"
else
    if [ -f "{prefix}/etc/profile.d/conda.sh" ]; then
        . "{prefix}/etc/profile.d/conda.sh"
    else
        export PATH="{prefix}/bin:$PATH"
    fi
fi
unset __conda_setup
""".encode()
    if rc.count(INIT) != 1 or rc.count(DONE) != 1 or not end or block != stock:
        raise ValueError("Expected one unmodified Conda init block for that prefix in .bashrc.")
    fast = "\n    ".join(conda_activation(home, prefix))
    # Preserve the original block byte-for-byte. SSH, login shells, agents,
    # nested shells and modified Conda installations still use conda init.
    body = f'''if [ -n "${{BASH_VERSION-}}" ] && [ -t 0 ] && [ -t 1 ] && ! shopt -q login_shell &&
   [ -n "${{HC_TERMINAL_ID-}}" ] && [ -S "${{HC_TERMINAL_SOCKET-}}" ] &&
   [ -z "${{BASH_EXECUTION_STRING-}}" ] && [ -z "${{CONDA_SHLVL+x}}" ] && [ -z "${{CONDARC-}}" ] &&
   [ -r "{prefix}/etc/profile.d/conda.sh" ] && [ ! "$HOME/.condarc" -nt "$HOME/.bashrc" ] &&
   [ ! "{prefix}/conda-meta/history" -nt "$HOME/.bashrc" ] &&
   [ ! "{prefix}/etc/profile.d/conda.sh" -nt "$HOME/.bashrc" ] &&
   [ ! "{prefix}/etc/conda/activate.d" -nt "$HOME/.bashrc" ]; then
    {fast}
else
'''.encode()
    checksum = hashlib.sha256(body).hexdigest().encode()
    return (start + CONDA_OPEN + checksum + b" >>>\n" + body + CONDA_ELSE +
            marker + block + end + CONDA_END + rest)


def unwrap_conda(rc):
    if not any(m in rc for m in (CONDA_OPEN, CONDA_ELSE, CONDA_END)):
        return rc
    head, _, rest = rc.partition(CONDA_OPEN)
    check, _, rest = rest.partition(b" >>>\n")
    body, _, rest = rest.partition(CONDA_ELSE)
    original, marker, tail = rest.partition(CONDA_END)
    if (not marker or check != hashlib.sha256(body).hexdigest().encode()
            or not original.startswith(INIT) or not original.endswith(DONE)
            or any(rc.count(m) != 1 for m in (CONDA_OPEN, CONDA_ELSE, CONDA_END))):
        raise ValueError("The Herdr Conda guard was edited. Check .bashrc first.")
    return head + original + tail


def configure(home, enable, conda_prefix=None):
    rc = home / ".bashrc"
    st = rc.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or
            st.st_nlink != 1 or st.st_mode & 0o022):
        raise ValueError("Expected a private, user-owned .bashrc without links")
    current = rc.read_bytes()
    if current.startswith(GUARD):
        original = current[len(GUARD):]
    elif current.startswith(LEGACY):
        original = current[len(LEGACY):]
    else:
        original = current
    if MARKER in original or b"# <<< herdr-safe fast resume <<<" in original:
        raise ValueError("The Herdr block was edited or moved. Check .bashrc first.")
    bare = unwrap_conda(original)
    if not enable:
        updated = bare
    elif conda_prefix is not None:
        updated = GUARD + wrap_conda(bare, home, conda_prefix.resolve(strict=True))
    else:
        updated = GUARD + original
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
    parser.add_argument("--conda-prefix", type=Path, help="Check and reuse standard base activation on plain Herdr Bash startup")
    args = parser.parse_args()
    try:
        saved = configure(Path.home(), args.action == "install", args.conda_prefix)
        print(f"Previous .bashrc saved at {saved}" if saved else "Already configured.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"fast-resume: {exc}\n")
