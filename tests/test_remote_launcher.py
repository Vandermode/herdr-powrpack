import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "posix", "the remote launcher runs on Linux")
class RemoteLauncherTest(unittest.TestCase):
    def test_crlf_checkout_with_spaces_and_quoted_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            repo = home / "user's checkout"
            installer = repo / "scripts/install-remote-switchr.py"
            installer.parent.mkdir(parents=True)
            shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts" / installer.name, installer)
            (repo / "switchr.py").write_bytes(
                b'#!/usr/bin/env python3\r\nimport json, sys\r\n'
                b'print(json.dumps([sys.flags.ignore_environment, sys.flags.no_user_site, sys.argv[1:]]))\r\n')
            hc = home / "hc"
            hc.write_text("#!/bin/sh\nexit 0\n")
            hc.chmod(0o755)
            env = {**os.environ, "HOME": tmp, "PATH": tmp + os.pathsep + os.defpath}
            log = subprocess.check_output([sys.executable, str(installer)], env=env, text=True)
            self.assertEqual(json.loads(log.splitlines()[0]), [1, 1, ["hooks", "migrate"]])
            args = ["run", "codex", "secondary", "--", "a 'quoted' argument"]
            result = subprocess.check_output([str(home / ".local/bin/herdr-switchr"), *args], env=env, text=True)
            self.assertEqual(json.loads(result), [1, 1, args])
