import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


def script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"herdr-{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux helpers")
class SafeTest(unittest.TestCase):
    def setUp(self):
        self.safe = script("safe")
        self.name = "herdr-LAFA--codex-secondary--0123456789ab"

    def test_reject_unsafe_or_missing_server(self):
        safe = self.safe
        self.assertEqual(safe.tmux("list-sessions"), ["/usr/bin/tmux", "-N", "list-sessions"])
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "")):
            with self.assertRaisesRegex(ValueError, "SSH"):
                safe.check_server()
        with patch.object(Path, "read_text", return_value="0::/user.slice/user-42.slice/user@42.service/app.slice/hc-hold-123.service"):
            with self.assertRaisesRegex(ValueError, "independent"):
                safe.check_group("self")
        with patch.object(Path, "read_text", return_value="0::/user.slice/user-42.slice/session-11.scope"), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, str(os.getpid()))), \
                patch.object(subprocess, "check_output", return_value=b"on\n"):
            with self.assertRaisesRegex(ValueError, "exit-unattached"):
                safe.check_server()

    def test_exact_targets_only(self):
        safe = self.safe
        output = f"$1 unrelated 0 8\n$2 {self.name} 0 9\n$3 {self.name};bad 0 10\n".encode()
        with patch.object(subprocess, "check_output", return_value=output), \
                patch.object(os, "execv", side_effect=SystemExit) as execute:
            self.assertEqual([s["name"] for s in safe.sessions()], [self.name])
            for name in ("unrelated", self.name[:-1], self.name + ";bad", self.name.replace("secondary", "main")):
                with self.assertRaises(ValueError):
                    safe.attach(name)
            execute.assert_not_called()
            with self.assertRaises(SystemExit):
                safe.attach(self.name)
            execute.assert_called_once_with(safe.TMUX, safe.tmux("attach-session", "-E", "-t", "=" + self.name))

    def test_launch_uses_argv_and_no_shared_terminal_environment(self):
        safe = self.safe
        for kind, alias in (("codex", "a;bad"), ("codex", "-e"), ("shell", "main"), ("cmd", None)):
            with self.assertRaises(ValueError):
                safe.command(kind, alias)
        with patch.dict(os.environ, HC_TERMINAL_ID="old", HC_SOCKET="old", CODEX_HOME="old"), \
                patch.object(safe, "check_group") as check, patch.object(os, "chdir"), \
                patch.object(os, "execv", side_effect=SystemExit) as execute:
            with self.assertRaises(SystemExit):
                safe.inside(os.getcwdb().hex(), "codex", "secondary")
            check.assert_called_once_with("self")
            self.assertEqual(execute.call_args.args[1][1:], ["run", "codex", "secondary", "--", "--no-daemon"])
            for key in ["HC_TERMINAL_ID", "HC_SOCKET", "CODEX_HOME"]:
                self.assertNotIn(key, os.environ)

    def test_resume_rechecks_for_a_new_client_and_sharing_is_explicit(self):
        safe = self.safe
        with patch.object(safe, "sessions", return_value=[{"name": self.name, "attached": True}]), \
                patch.object(os, "execv", side_effect=SystemExit) as execute:
            with self.assertRaisesRegex(ValueError, "Already attached"):
                safe.attach(self.name)
            execute.assert_not_called()
            with self.assertRaises(SystemExit):
                safe.attach(self.name, share=True)
            execute.assert_called_once_with(safe.TMUX, safe.tmux("attach-session", "-E", "-t", "=" + self.name))

    def test_installer_refuses_unrelated_target_before_writing(self):
        with tempfile.TemporaryDirectory() as path:
            self.safe.BIN = Path(path)
            (Path(path) / "herdr-safe").write_text("original")
            with self.assertRaises(ValueError):
                self.safe.install()
            self.assertFalse((Path(path) / "herdr-watch").exists())


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux helpers")
class WatchTest(unittest.TestCase):
    def setUp(self):
        self.w = script("watch")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.w.ROOT = Path(temp.name)

    @staticmethod
    def sample(second):
        return {"sec": second, "holders": ["unit/1" if second < 70 else "unit/2"],
                "pressure": {"user_full": {"avg10": "50" if second == 76 else "0"}}}

    def test_one_minute_before_and_ninety_seconds_after_last_trigger(self):
        w = self.w
        seconds = iter(range(0, 172, 2))
        now = 0

        def tick(_):
            nonlocal now
            now += 2

        with patch.object(w.time, "sleep", tick), patch.object(w.time, "monotonic", lambda: now), \
                patch.object(w, "sample", lambda: self.sample(next(seconds))), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(StopIteration):
                w.capture()
        log, = w.ROOT.glob("*.jsonl")
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([r["sec"] for r in rows], list(range(10, 167, 2)))
        self.assertEqual([r["sec"] for r in rows if "trigger" in r], [70, 76])

    def test_log_limits_preserve_unrelated_files_and_symlinks(self):
        w = self.w
        w.LIMIT, w.MAX_BYTES = 2, 50
        original = w.ROOT / "incident-notes.jsonl"
        original.write_text("keep")
        link = w.ROOT / "incident-20240101-000000-00000000.jsonl"
        link.symlink_to(original)
        with contextlib.redirect_stdout(io.StringIO()):
            output = w.open_log()
            for i in range(25):
                output = w.append(output, {"n": i})
            output = w.append(output, {"oversized": "x" * 200})
            output.close()
        logs = [p for p in w.ROOT.iterdir() if p not in (link, original)]
        self.assertEqual(len(logs), 2)
        self.assertTrue(all(p.stat().st_size <= w.MAX_BYTES for p in logs))
        self.assertTrue(any("sample too large" in p.read_text() for p in logs))
        self.assertTrue(link.is_symlink())
        self.assertEqual(original.read_text(), "keep")
