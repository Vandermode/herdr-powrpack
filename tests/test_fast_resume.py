"""Exercise the opt-in reconnect guard without running a real agent or tmux."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


configure = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/fast-resume.py"))["configure"]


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
