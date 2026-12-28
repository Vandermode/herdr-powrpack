"""Exercise the opt-in reconnect guard without running a real agent or tmux."""
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/fast-resume.py"))
configure = module["configure"]


@unittest.skipUnless(sys.platform.startswith("linux"), "Remote Bash login on Linux")
class ResumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.rc = self.home / ".bashrc"
        self.rc.write_bytes(b"echo normal-startup\n")
        self.rc.chmod(0o640)

    def test_only_herdr_reconnect_skips_the_user_rc(self):
        configure(self.home, True)
        (self.home / ".bash_profile").write_text('. "$HOME/.bashrc"\n')
        helper = self.home / ".local/bin/herdr-safe"
        helper.parent.mkdir(exist_ok=True)
        helper.write_text('#!/bin/sh\nprintf "helper %s %s\\n" "$1" "$2"\n')
        helper.chmod(0o700)
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        name = "herdr-project--codex-main--123456abcdef"
        for action, herdr, skip in [("attach", True, True), ("share", True, True),
                                     ("attach", False, False), ("new", True, False)]:
            env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "TERM": "xterm-256color"}
            if herdr:
                env["HC_TERMINAL_ID"] = "t1"
            # /bin/true replaces the post-detach interactive shell for this test.
            cmd = ["/bin/bash", "-lic", '"$@"; exec "$0" -li', "/bin/true",
                   "sh", "-c", 'exec "$HOME/.local/bin/herdr-safe" "$@"', "herdr-safe", action, name]
            result = subprocess.run(cmd, env=env, stdin=slave, start_new_session=True,
                                    capture_output=True, check=True, text=True, timeout=5)
            self.assertEqual("normal-startup" not in result.stdout, skip, action)
            self.assertIn(f"helper {action} {name}", result.stdout)

    def test_opt_in_is_reversible_and_preserves_edits_and_modes(self):
        old = self.rc.read_bytes()
        backup = configure(self.home, True)
        self.assertEqual(backup.read_bytes(), old)
        self.assertEqual(backup.stat().st_mode & 0o077, 0)
        self.assertEqual(self.rc.stat().st_mode & 0o777, 0o640)
        self.assertIsNone(configure(self.home, True))
        self.rc.write_bytes(self.rc.read_bytes() + b"# later edit\n")
        configure(self.home, False)
        self.assertEqual(self.rc.read_bytes(), old + b"# later edit\n")
        self.assertIsNone(configure(self.home, False))
        self.rc.unlink()
        self.rc.symlink_to(backup)
        with self.assertRaises(ValueError):
            configure(self.home, True)

    def conda_fixture(self):
        base = self.home / "anaconda3"
        exe, profile = base / "bin/conda", base / "etc/profile.d/conda.sh"
        exe.parent.mkdir(parents=True)
        profile.parent.mkdir(parents=True)
        exe.touch(mode=0o700)
        profile.write_text('export PATH="' + str(base) + '/condabin:$PATH"\n')
        hook = profile.read_text() + "conda activate base"
        activation = f"""PS1='(base) HERDR_PROMPT'
export PATH='{base}/bin:{base}/condabin:/usr/bin:/bin'
export CONDA_PREFIX='{base}'
export CONDA_SHLVL='1'
export CONDA_DEFAULT_ENV='base'
export CONDA_PROMPT_MODIFIER='(base) '
export CONDA_EXE='{exe}'
export _CE_M=''
export _CE_CONDA=''
export CONDA_PYTHON_EXE='{base}/bin/python'"""
        self.rc.write_text(f"""# >>> conda initialize >>>
# !! Contents within this block are managed by 'conda init' !!
__conda_setup="$('{exe}' 'shell.bash' 'hook' 2> /dev/null)"
if [ $? -eq 0 ]; then
    eval "$__conda_setup"
else
    if [ -f "{profile}" ]; then
        . "{profile}"
    else
        export PATH="{base}/bin:$PATH"
    fi
fi
unset __conda_setup
# <<< conda initialize <<<
""")
        return base, hook, activation

    def test_only_plain_herdr_bash_uses_the_checked_base_activation(self):
        base, hook, activation = self.conda_fixture()
        original = self.rc.read_bytes()
        self.rc.write_bytes(module["LEGACY"] + original)
        with patch.object(subprocess, "check_output", side_effect=[hook, activation]):
            backup = configure(self.home, True, base)
        self.assertEqual(backup.read_bytes(), module["LEGACY"] + original)
        self.assertIsNone(configure(self.home, True))
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(self.home / "test.sock"))
        # Run the generated Bash, with a counter in the original slow path.
        self.rc.write_bytes(self.rc.read_bytes().replace(module["INIT"], module["INIT"] + b"slow=yes\n")
                            + b'echo "${slow:-no} ${CONDA_DEFAULT_ENV:-none} $PATH" > "$HOME/result"\nexit\n')
        env = dict(HOME=str(self.home), TERM="xterm", PATH="/usr/bin:/bin",
                   HC_TERMINAL_SOCKET=sock.getsockname(), HC_TERMINAL_ID="t1")
        for extra, fast in [({}, True), ({"HC_TERMINAL_ID": ""}, False),
                            ({"CONDA_SHLVL": "1"}, False), ({"CONDARC": "/custom"}, False),
                            ({"HC_TERMINAL_SOCKET": "/missing"}, False)]:
            subprocess.run(["/bin/bash", "--noprofile", "-i"], stdin=slave, stdout=slave, stderr=slave,
                           cwd=self.home, env={**env, **extra}, start_new_session=True, timeout=3, check=True)
            result = (self.home / "result").read_text().strip()
            if fast:
                self.assertEqual(result, f"no base {base}/bin:{base}/condabin:/usr/bin:/bin")
            else:
                self.assertTrue(result.startswith("yes "), extra)
        configure(self.home, False)
        self.assertTrue(self.rc.read_bytes().startswith(original.replace(module["INIT"], module["INIT"] + b"slow=yes\n")))

    def test_custom_conda_or_edited_guard_is_never_replaced(self):
        base, hook, activation = self.conda_fixture()
        original = self.rc.read_bytes()
        self.rc.write_bytes(original.replace(module["DONE"], b"echo custom\n" + module["DONE"]))
        with self.assertRaisesRegex(ValueError, "unmodified"):
            configure(self.home, True, base)
        self.rc.write_bytes(original)
        for responses in [["custom"], [hook, activation + "\nexport CUSTOM=value"]]:
            with patch.object(subprocess, "check_output", side_effect=responses), self.assertRaises(ValueError):
                configure(self.home, True, base)
            self.assertEqual(self.rc.read_bytes(), original)
        with patch.object(subprocess, "check_output", side_effect=[hook, activation]):
            configure(self.home, True, base)
        changed = self.rc.read_bytes().replace(b'PS1="(base)', b'PS1="(custom)')
        self.rc.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "edited"):
            configure(self.home, False)
        self.assertEqual(self.rc.read_bytes(), changed)
