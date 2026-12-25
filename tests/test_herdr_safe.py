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

    def test_protected_account_aliases_are_not_shell_code(self):
        for kind in ("claude", "gemini"):
            self.assertEqual(self.safe.command(kind, "second")[1:], ["run", kind, "second"])
            with self.assertRaises(ValueError):
                self.safe.command(kind, "--settings")

    def test_unsafe_cgroup_and_exit_option(self):
        safe = self.safe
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
class StatusTest(unittest.TestCase):
    def setUp(self):
        self.s = script("status")

    def test_split_frames_nested_fields_and_no_untrusted_output(self):
        raw = (b"shell text\033]7501;?\033\\"
               b"\033]7501;app=codex:state=working:progress=63:msg=secret\a"
               b"\033]7501;state=done:id=child\a"
               b"\033]7501;state=done:app=claude-code\a"
               b"\033]7501;state=error:state=done\a"
               b"\033]7501;state=idle\033]52;c;bad\a"
               b"\033]7501;state=blocked:kind=permission:progress=400\033\\"
               b"\033]7501;state=clear\a")
        for i in range(len(raw) + 1):
            part, a = self.s.reports(b"", raw[:i], "codex")
            _, b = self.s.reports(part, raw[i:], "codex")
            self.assertEqual(a + b, ["?", "working:progress=63", "blocked:kind=permission", "clear"])
        self.assertEqual(self.s.reports(b"", b"\033]7501;state=idle:app=agy\a", "antigravity")[1], ["idle"])
        self.assertFalse(self.s.publish({}, "done\033]52;c;bad"))
        self.assertLess(len(self.s.reports(b"", b"\033]7501;" + b"x" * 9000, "codex")[0]), 8192)

    def test_legacy_checks_process_lifetime(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / "42"
            proc.mkdir()
            (proc / "environ").write_bytes(b"CLAUDE_CONFIG_DIR=" + os.fsencode(tmp) + b"\0")
            (Path(tmp) / "sessions").mkdir()
            (Path(tmp) / "sessions/42.json").write_text('{"pid":42,"procStart":"55","status":"busy"}')
            self.assertIsNone(self.s.claude_status(proc, "56"))
            self.assertEqual(self.s.claude_status(proc, "55"), "working")

    def test_no_clear_after_client_switch(self):
        with patch.object(self.s, "clients", return_value=[{"client":2, "pane":"%3"}]), \
                patch.object(self.s, "publish") as publish:
            self.s.clear([{"client":2, "pane":"%1"}])
            publish.assert_not_called()

    def test_repair_includes_detached_continues_after_exit_and_preserves_existing_pipes(self):
        s = self.s
        listing = b"herdr-foo--claude--123456abcdef %1 10 0 1 1\nherdr-bar--claude--123456abcdef %2 11 1 1 1\nherdr-xyz--claude--123456abcdef %3 12 0 1 1\n"
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(s, "__file__", "/tmp/test-path/herdr-status"), \
                patch.object(s, "process", side_effect=[FileNotFoundError(), (Path(folder), "32", True)]) as proc, \
                patch.object(s, "claude_status", return_value="idle"), \
                patch.object(subprocess, "check_output", return_value=listing), \
                patch.object(subprocess, "run") as launch:
            (Path(folder) / "comm").write_text("claude")
            s.repair()
            self.assertEqual([c.args[0] for c in proc.call_args_list], [10, 12])
            self.assertIn("follow 3 12 claude", launch.call_args.args[0][-1])

    def test_transient_client_timeout_retries_turn(self):
        s = self.s
        owner = {"client":2, "birth":"5", "pid":1, "started":"3", "pane":"%1", "kind":"codex"}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(s, "process", return_value=(Path(folder), "3", True)), \
                patch.object(s, "clients", side_effect=[subprocess.TimeoutExpired("tmux", 3), [owner]]), \
                patch.object(s, "publish", return_value=True) as publish, \
                patch.object(s.time, "monotonic", side_effect=[0, 1, 1, 2, 2, 3]), \
                patch.object(s.select, "select", side_effect=[([0], [], []), ([], [], []), ([0], [], [])]), \
                patch.object(s.os, "read", side_effect=[b"\033]7501;state=working\a\033]7501;state=idle\a", b""]):
            (Path(folder) / "comm").write_text("codex")
            s.forward("%1", 1, "codex", False, {})
            self.assertEqual([c.args[1] for c in publish.call_args_list], ["working", "idle"])

    def test_backpressure_retries_completion_and_clear_for_the_same_client(self):
        s = self.s
        row = {"client":2, "birth":"5", "pid":1, "started":"3", "pane":"%1", "kind":"codex"}
        for event in ("done", "clear"):
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(s, "process", return_value=(Path(folder), "3", True)), \
                    patch.object(s, "clients", return_value=[row]), \
                    patch.object(s, "publish", side_effect=[True, BlockingIOError(), True]) as publish, \
                    patch.object(s.time, "monotonic", side_effect=[0, 1, 1, 2, 2, 3]), \
                    patch.object(s.select, "select", side_effect=[([0], [], []), ([], [], []), ([0], [], [])]), \
                    patch.object(s.os, "read", side_effect=[f"\033]7501;state=working\a\033]7501;state={event}\a".encode(), b""]):
                (Path(folder) / "comm").write_text("codex")
                s.forward("%1", 1, "codex", False, {})
                self.assertEqual([c.args[1] for c in publish.call_args_list], ["working", event, event])

    def test_no_capability_response_to_a_background_process(self):
        s = self.s
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(s, "process", return_value=(Path(folder), "3", False)), \
                patch.object(s.select, "select", return_value=([0], [], [])), \
                patch.object(s.os, "read", side_effect=[b"\033]7501;?\a", b""]), \
                patch.object(s.os, "write") as write:
            (Path(folder) / "comm").write_text("codex")
            s.forward("%1", 1, "codex", False, {})
            write.assert_not_called()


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
