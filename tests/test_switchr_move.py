import json
import os
import shlex
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_switchr_homes import sandbox, switchr

SESSION = "d3df825d-4f08-4fb0-8215-b2be4da1fdd5"
SCRIPT = str(Path(switchr.__file__).resolve())


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def terminal(pid, name="claude", argv=None, state="idle", life="live"):
    fg = None if pid is None else {"pid": pid, "name": name, "argv": argv or [name], "cwd": "/w"}
    return {"address": "t1", "state": life, "foreground": fg,
            "status": {"app": "claude-code", "state": state}}


class FakeHc:
    """Scripted `hc`: `gets` is consumed one per `get`; the last one repeats."""

    def __init__(self, gets, pre_quit=None):
        self.gets = [gets[0], pre_quit or gets[0], *gets[1:]]
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[0] == "get":
            return self.gets.pop(0) if len(self.gets) > 1 else self.gets[0]
        if args[0] == "send":
            return {"started": True}
        raise AssertionError(args)

    def sends(self):
        return [c for c in self.calls if c[0] == "send"]


class ResumeArgvTests(unittest.TestCase):
    def test_resume_argv_claude_variants(self):
        cases = {
            ("claude", "--dangerously-skip-permissions", "--resume"):
                ["--dangerously-skip-permissions"],
            ("claude", "-r", "abc", "--model", "x"): ["--model", "x"],
            ("claude", "-c"): [],
            ("/opt/claude/latest/claude", "--resume=abc", "--continue", "--model", "x"):
                ["--model", "x"],
            ("claude", "--resume", "--model", "x"): ["--model", "x"],
        }
        for argv, kept in cases.items():
            self.assertEqual(switchr.resume_argv("claude", list(argv), "S"),
                             [*kept, "--resume", "S"], argv)

    def test_resume_argv_claude_drops_prompts_keeps_values(self):
        cases = {
            ("claude", "--model", "x", "fix X"): ["--model", "x"],
            ("claude", "fix X", "--add-dir", "d"): ["--add-dir", "d"],
            ("claude", "--add-dir", "d1", "d2", "--verbose"): ["--add-dir", "d1", "d2", "--verbose"],
            ("claude", "--model=x", "--resume=abc", "fix X"): ["--model=x"],
            ("claude", "-n", "work", "--", "fix X"): ["-n", "work"],
            ("claude", "--session-id", "u", "--from-pr", "12", "--fork-session",
             "--teleport", "--model", "x"): ["--model", "x"],
            ("claude", "--from-pr", "--verbose"): ["--verbose"],
            ("claude", "--some-new-flag"): ["--some-new-flag"],
            ("claude", "--some-new-flag", "--verbose"): ["--some-new-flag", "--verbose"],
        }
        for argv, kept in cases.items():
            self.assertEqual(switchr.resume_argv("claude", list(argv), "S"),
                             [*kept, "--resume", "S"], argv)

    def test_resume_argv_refuses_unknown_flag_before_a_word(self):
        for kind, argv in (("claude", ["claude", "--some-new-flag", "thing"]),
                           ("codex", ["codex", "--some-new-flag", "thing"])):
            with self.assertRaises(switchr.SwitchrError, msg=argv):
                switchr.resume_argv(kind, argv, "S")

    def test_resume_argv_codex_drops_prompts_keeps_values(self):
        self.assertEqual(switchr.resume_argv("codex", ["codex", "do Y"], "S"), ["resume", "S"])
        self.assertEqual(
            switchr.resume_argv("codex", ["codex", "-m", "x", "--no-daemon", "resume", "old", "do Y"], "S"),
            ["resume", "S", "-m", "x", "--no-daemon"])
        self.assertEqual(
            switchr.resume_argv("codex", ["codex", "--add-dir", "d", "-c", "k=v", "do Y"], "S"),
            ["resume", "S", "--add-dir", "d", "-c", "k=v"])
        self.assertEqual(
            switchr.resume_argv("codex", ["codex", "-i", "a.png", "b.png", "--search", "resume", "--last"], "S"),
            ["resume", "S", "-i", "a.png", "b.png", "--search"])

    def test_resume_argv_codex(self):
        self.assertEqual(switchr.resume_argv("codex", ["codex", "resume", "old", "--no-daemon"], "S"),
                         ["resume", "S", "--no-daemon"])
        self.assertEqual(switchr.resume_argv("codex", ["codex", "resume", "--last"], "S"),
                         ["resume", "S"])
        self.assertEqual(switchr.resume_argv("codex", ["/x/bin/codex", "--approve-for-me"], "S"),
                         ["resume", "S", "--approve-for-me"])


class ProcTests(unittest.TestCase):
    def setUp(self):
        self.proc = tempfile.TemporaryDirectory()
        self.addCleanup(self.proc.cleanup)
        patcher = patch.object(switchr, "_proc_path",
                               side_effect=lambda pid, leaf: Path(self.proc.name) / str(pid) / leaf)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_proc(self, pid, env, cmdline=("claude",)):
        directory = Path(self.proc.name) / str(pid)
        directory.mkdir()
        (directory / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
        (directory / "cmdline").write_bytes(b"\0".join(c.encode() for c in cmdline) + b"\0")
        return directory

    def test_account_of_reads_environ(self):
        with sandbox():
            entry = switchr.add("claude", "bonus")
            self.fake_proc(10, {"PATH": "/bin", "CLAUDE_CONFIG_DIR": entry["home"]})
            self.fake_proc(11, {"PATH": "/bin"})
            self.fake_proc(12, {"CLAUDE_CONFIG_DIR": "/somewhere/else"})
            self.fake_proc(13, {"CODEX_HOME": ""}, cmdline=("/x/bin/codex", "--no-daemon"))
            self.assertEqual(switchr.account_of(10), ("claude", "bonus"))
            self.assertEqual(switchr.account_of(11), ("claude", "main"))
            self.assertEqual(switchr.account_of(12), ("claude", "main"))
            with patch.dict(os.environ, {"SWITCHR_REMOTE": "1"}):
                self.assertIsNone(switchr.account_of(12))
            self.assertEqual(switchr.account_of(13), ("codex", "main"))
            self.assertIsNone(switchr.account_of(99))

    def test_codex_session_of_skips_subagents(self):
        with sandbox() as root:
            day = root / "home" / ".codex" / "sessions" / "2026" / "11" / "13"
            day.mkdir(parents=True)
            main_id = "01a1cfd3-0fc8-7033-8090-a3a5327b53fd"
            sub_id = "01a1d002-39e8-7970-875c-8b3b833466be"
            files = {}
            for uuid, payload in ((main_id, {"id": main_id, "source": "cli"}),
                                  (sub_id, {"id": sub_id, "parent_thread_id": main_id,
                                            "source": {"subagent": {}}})):
                path = day / f"rollout-2026-11-13T07-26-00-{uuid}.jsonl"
                path.write_text(json.dumps({"type": "session_meta", "payload": payload}) + "\n")
                files[uuid] = path
            os.utime(files[main_id], (1, 1))  # the subagent's file is newer
            fd = self.fake_proc(20, {}, cmdline=("codex",)) / "fd"
            fd.mkdir()
            (fd / "3").symlink_to(root / "home" / ".codex" / "state_5.sqlite")
            (fd / "47").symlink_to(files[main_id])
            (fd / "71").symlink_to(files[sub_id])
            self.assertEqual(switchr.session_of("codex", 20), main_id)
            self.assertIsNone(switchr.session_of("codex", 21))

    def test_claude_session_needs_a_transcript(self):
        with sandbox() as root:
            sessions = root / "home" / ".claude" / "sessions"
            sessions.mkdir(parents=True)
            (sessions / "30.json").write_text(json.dumps({"pid": 30, "sessionId": SESSION}))
            self.assertIsNone(switchr.session_of("claude", 30))  # nothing said yet
            project = root / "home" / ".claude" / "projects" / "-w"
            project.mkdir(parents=True)
            (project / f"{SESSION}.jsonl").write_text("{}\n")
            self.assertEqual(switchr.session_of("claude", 30), SESSION)


class MoveTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        def status(home, cwd=None):
            return {"apiProvider": "firstParty", "loggedIn": True, "authMethod": "claude.ai"}
        for name, value in (("_clock", self.clock.time), ("_sleep", self.clock.sleep),
                            ("process_start", lambda pid: str(pid)), ("_claude_auth_status", status)):
            patcher = patch.object(switchr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_move(self, hc, accounts, session=SESSION, name="bonus", sessions=None):
        """`accounts`: pid -> account name; `sessions`: pid -> claude sessionId (default SESSION)."""
        sessions = sessions or {}
        with patch.object(switchr, "_hc", hc), \
                patch.object(switchr, "account_of", side_effect=lambda pid, kind=None: (kind or "claude", accounts.get(pid, "main"))), \
                patch.object(switchr, "session_of", return_value=session), \
                patch.object(switchr, "_claude_session_id", side_effect=lambda pid: sessions.get(pid, SESSION)):
            return switchr.move("t1", name)

    def test_move_refuses_working_and_blocked(self):
        with sandbox():
            switchr.add("claude", "bonus")
            for state in ("working", "blocked", None):
                hc = FakeHc([terminal(100, state=state)])
                result = self.run_move(hc, {})
                self.assertFalse(result["ok"], state)
                self.assertEqual(hc.sends(), [], state)
            hc = FakeHc([terminal(100, state="working")])
            self.assertEqual(self.run_move(hc, {})["message"], "Still working — try when it has finished.")

    def test_busy_after_preflight_never_quits(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([terminal(100)], pre_quit=terminal(100, state="working"))
            self.assertFalse(self.run_move(hc, {})["ok"])
            self.assertEqual(hc.sends(), [])

    def test_move_refuses_same_unknown_and_pending_account(self):
        with sandbox():
            switchr.add("claude", "bonus")  # pending: not logged in yet
            hc = FakeHc([terminal(100)])
            self.assertFalse(self.run_move(hc, {})["ok"])
            self.assertEqual(hc.sends(), [])
            self.confirm_bonus()
            for name, accounts in (("bonus", {100: "bonus"}), ("main", {}), ("nope", {})):
                hc = FakeHc([terminal(100)])
                self.assertFalse(self.run_move(hc, accounts, name=name)["ok"], name)
                self.assertEqual(hc.sends(), [], name)

    def test_move_without_session_starts_fresh(self):
        with sandbox():
            self.confirm_bonus()
            argv = ["claude", "--model", "x", "fix X"]
            hc = FakeHc([
                terminal(100, argv=argv),
                terminal(50, name="bash", argv=["/usr/bin/bash"]),
                terminal(200, argv=["claude"]),
            ])
            result = self.run_move(hc, {200: "bonus"}, session=None, sessions={200: "other"})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["message"], "Moved to bonus.")
            launch = shlex.join([SCRIPT, "run", "claude", "bonus", "--", "--model", "x"])
            self.assertEqual(hc.sends(), [["send", "t1", "/exit"], ["send", "t1", launch]])

    def test_move_takes_an_agent_stopped_by_an_error(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([
                terminal(100, state="error"),
                terminal(50, name="bash", argv=["/usr/bin/bash"]),
                terminal(200, argv=["claude"]),
            ])
            result = self.run_move(hc, {200: "bonus"})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["message"], "Moved to bonus, same conversation.")

    def test_move_gives_up_after_quit_timeout(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([terminal(100, state="done")])  # never returns to the shell
            result = self.run_move(hc, {})
            self.assertFalse(result["ok"])
            # A draft in the input box turns the quit command into a typed or
            # sent message, so "nothing was changed" would be wrong.
            self.assertEqual(result["message"],
                             "The agent did not quit within 20 seconds and is still running on its "
                             "old account. Switchr typed /exit into it, which may have been added to "
                             "unsent text in its input box or sent as a message; check the terminal.")
            self.assertNotIn("nothing was changed", result["message"])
            self.assertEqual(hc.sends(), [["send", "t1", "/exit"]])
            self.assertGreaterEqual(self.clock.now, 20)
            self.assertLess(self.clock.now, 21)

    def test_move_happy_path_sends_one_launch(self):
        with sandbox():
            self.confirm_bonus()
            argv = ["/opt/claude/latest/claude", "--dangerously-skip-permissions", "-c"]
            hc = FakeHc([
                terminal(100, argv=argv),  # first look
                terminal(100, argv=argv),  # still quitting
                terminal(50, name="bash", argv=["/usr/bin/bash"]),  # back at the shell
                terminal(200, name="python3", argv=["python3", SCRIPT]),  # switchr starting
                terminal(200, argv=["claude"]),  # claude, still on the old session
                terminal(200, argv=["claude"]),
            ])
            result = self.run_move(hc, {200: "bonus"})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["message"], "Moved to bonus, same conversation.")
            launch = shlex.join([SCRIPT, "run", "claude", "bonus", "--",
                                 "--dangerously-skip-permissions", "--resume", SESSION])
            self.assertEqual(hc.sends(), [["send", "t1", "/exit"], ["send", "t1", launch]])

    def test_move_refuses_unknown_flag_before_a_word(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([terminal(100, argv=["claude", "--some-new-flag", "thing"])])
            result = self.run_move(hc, {})
            self.assertFalse(result["ok"])
            self.assertIn("--some-new-flag", result["message"])
            self.assertEqual(hc.sends(), [])

    def test_move_accepts_login_shell(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([terminal(100), terminal(50, name="-bash", argv=["-bash"]), terminal(200)])
            self.assertTrue(self.run_move(hc, {200: "bonus"})["ok"])
            self.assertEqual(len(hc.sends()), 2)

    def test_move_reports_unrecognised_shell(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([terminal(100), terminal(50, name="nu", argv=["/usr/bin/nu"])])
            result = self.run_move(hc, {})
            self.assertFalse(result["ok"])
            self.assertIn("quit", result["message"])
            self.assertNotIn("nothing was changed", result["message"])
            self.assertIn(shlex.join([SCRIPT, "run", "claude", "bonus", "--", "--resume", SESSION]),
                          result["message"])
            self.assertEqual(hc.sends(), [["send", "t1", "/exit"]])

    def test_move_waits_for_the_same_conversation(self):
        with sandbox():
            self.confirm_bonus()
            hc = FakeHc([terminal(100), terminal(50, name="bash"), terminal(200)])
            result = self.run_move(hc, {200: "bonus"}, sessions={200: "fresh-one"})
            self.assertFalse(result["ok"])
            self.assertEqual(len(hc.sends()), 2)

    def test_move_codex_uses_quit(self):
        with sandbox():
            switchr.add("codex", "bonus")
            self.confirm_bonus("codex")
            hc = FakeHc([terminal(100, name="codex", argv=["/x/bin/codex", "--no-daemon"]),
                         terminal(50, name="bash"),
                         terminal(200, name="codex")])
            result = self.run_move(hc, {200: "bonus"}, session="01a1d395-9ec6-7f23-84c1-c663a63c59ec")
            self.assertTrue(result["ok"], result)
            self.assertEqual(hc.sends()[0], ["send", "t1", "/quit"])
            self.assertEqual(hc.sends()[1][2], shlex.join(
                [SCRIPT, "run", "codex", "bonus", "--", "resume",
                 "01a1d395-9ec6-7f23-84c1-c663a63c59ec", "--no-daemon"]))

    def confirm_bonus(self, kind="claude"):
        if switchr.account(kind, "bonus") is None:
            switchr.add(kind, "bonus")
        reg = switchr.load_registry()
        for entry in reg["accounts"]:
            entry.pop("pending", None)
        switchr.save_registry(reg)


class ProtectedCodexBadgeTests(unittest.TestCase):
    def setUp(self):
        context = sandbox()
        root = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        reg = switchr.load_registry()
        reg["accounts"] = [{"kind": "codex", "name": "second", "home": str(root / "second")},
                           {"kind": "codex", "name": "pending", "pending": True}]
        reg["colors"]["codex"]["second"] = "blue"
        switchr.save_registry(reg)
        self.proc = root / "proc"
        for pid in (10, 20):
            (self.proc / str(pid)).mkdir(parents=True)
        self.stat(10, "bash", 1)
        self.stat(20, "codex", 10)
        self.info = {"address": "t1", "pid": 10, "state": "live", "name": "Codex · main",
                     "status": {"app": "codex", "state": "working"}}
        self.launch(["sh", "-c", 'exec "$HOME/.local/bin/herdr-switchr" "$@"',
                     "herdr-switchr", "run", "codex", "second", "--", "--no-daemon"])
        self.calls = []
        def hc(args):
            self.calls.append(args)
            if args == ["ls"]:
                return {"terminals": [{"address": "t1", "agent": "codex"},
                                      {"address": "other/t1", "agent": "codex"}]}
            self.assertEqual(args, ["get", "t1"])
            return self.info

        patches = [patch.object(switchr, "_proc_path", lambda pid, leaf: self.proc / str(pid) / leaf),
                   patch.object(switchr, "_hc", hc), patch.object(switchr.desktop_session, "possible", return_value=False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def stat(self, pid, comm, parent, tty=12, fg=20, state="S"):
        (self.proc / str(pid) / "stat").write_text(
            f"{pid} ({comm}) {state} {parent} {pid} 10 {tty} {fg} " + "0 " * 13 + "100")

    def launch(self, args):
        self.info["argv"] = ["sh", "-c", "wrapper", "sh", *args]
        command = ["/bin/bash", "-lic", '"$@"; exec "$0" -li', "/bin/bash", *args, ""]
        (self.proc / "10/cmdline").write_bytes(b"\0".join(map(os.fsencode, command)))

    def test_explicit_launch_ignores_title_preserves_state_color_and_cannot_move(self):
        self.assertEqual(switchr.which(), {"t1": {"kind": "codex", "account": "second", "main": False,
                                                  "color": "blue", "launchOnly": True, "state": "working"}})
        self.info["status"]["state"] = "idle"
        self.assertFalse(switchr.move("t1", "main")["ok"])
        self.assertFalse(any(call[0] == "send" for call in self.calls))
        self.launch([str(Path.home() / ".local/share/herdr-powrpack-wsl/bin/switchr"), "run", "codex", "main"])
        self.assertTrue(switchr.which("codex")["t1"]["main"])
        self.assertEqual(switchr.which("claude"), {})

    def test_reused_shell_and_mismatched_launch_have_no_badge(self):
        self.info["argv"][-3] = "main"
        self.assertEqual(switchr.which(), {})
        self.info["argv"][-3] = "second"
        (self.proc / "10/cmdline").write_bytes(b"/bin/bash\0-li\0")
        self.assertEqual(switchr.which(), {})
        (self.proc / "10/cmdline").unlink()
        self.assertEqual(switchr.which(), {})

    def test_only_the_verified_foreground_gets_the_tree(self):
        tree = {"key": "test", "rows": [{"name": "fab", "depth": 1, "status": "working"}]}
        with patch.object(switchr.switchr_subagents, "snapshot", return_value={20: tree}) as snap:
            row = switchr.which()["t1"]
            self.assertEqual(row["subagents"], tree)
            self.assertTrue(row["launchOnly"])
            self.assertEqual(snap.call_args.args[1], {20})
            self.info["foreground"] = {"name": "bash", "pid": 10}
            self.assertEqual(switchr.which(), {})

    def test_replaced_process_after_metadata_read_keeps_no_tree(self):
        def race(*args):
            self.stat(20, "bash", 10)
            return {20: {"key": "gone", "rows": []}}
        with patch.object(switchr.switchr_subagents, "snapshot", side_effect=race):
            self.assertNotIn("subagents", switchr.which()["t1"])

    def test_unrelated_stale_or_exited_process_has_no_badge(self):
        for comm, parent, tty, fg, state in [("node", 10, 12, 20, "S"), ("codex", 9, 12, 20, "S"),
                                            ("codex", 10, 13, 20, "S"), ("codex", 10, 12, 10, "S"),
                                            ("codex", 10, 12, 20, "Z")]:
            self.stat(20, comm, parent, tty, fg, state)
            self.assertEqual(switchr.which(), {})
        self.stat(20, "codex", 10)
        self.stat(10, "bash", 1, fg=10)
        self.assertEqual(switchr.which(), {})

    def test_pid_reuse_during_check(self):
        parent, child = switchr._job(10), switchr._job(20)
        replacement = (child[0], child[1] + 1, *child[2:])
        with patch.object(switchr, "_job", side_effect=[parent, child, replacement]):
            self.assertEqual(switchr.which(), {})

    def test_no_fallback_for_other_launchers_or_ambiguous_accounts(self):
        for args in (["other", "run", "codex", "main"], ["herdr-switchr", "run-default", "codex"],
                     ["herdr-switchr", "run", "codex", "missing"], ["herdr-switchr", "run", "codex", "pending"],
                     ["herdr-switchr", "run", "codex", "main", "--", "--extra"]):
            self.launch(args)
            self.assertEqual(switchr.which(), {})

    def test_live_core_evidence_takes_priority(self):
        (self.proc / "10/environ").write_bytes(b"HOME=/home/test\0")
        with patch.object(switchr.desktop_session, "possible", return_value=True):
            self.assertEqual(switchr.which(), {})
        for fields in ({"state": "finished"}, {"status": {"app": "other"}}, {"address": "t2"},
                       {"foreground": {"name": "bash", "pid": 10}}):
            with patch.dict(self.info, fields):
                self.assertEqual(switchr.which(), {})
        self.info["foreground"] = {"name": "codex", "pid": 20}
        with patch.object(switchr, "account_of", return_value=("codex", "main")):
            row = switchr.which()["t1"]
            self.assertTrue(row["main"])
            self.assertNotIn("launchOnly", row)

    def resume(self, *args):
        self.info["argv"] = ["/bin/bash"]
        words = ["/bin/codex", "resume", *(args or (SESSION,)), ""]
        (self.proc / "20/cmdline").write_bytes(b"\0".join(map(os.fsencode, words)))

    def test_plain_shell_resume_uses_verified_writer_not_tab_or_default(self):
        self.resume()
        tree = {"key": "opaque", "rows": [{"name": "child", "status": "working"}]}
        with patch.object(switchr.switchr_subagents, "resumed", return_value={SESSION: (30, tree)}) as lookup, \
                patch.object(switchr, "_daemon_profile", return_value="second"):
            row = switchr.which("codex")["t1"]
            lookup.assert_called_once_with(switchr.main_home("codex"), {SESSION})
            self.assertEqual(row, {"kind": "codex", "account": "second", "main": False, "color": "blue",
                                   "launchOnly": True, "state": "working", "subagents": tree})
            self.assertNotIn(SESSION, repr(row))
            self.info["status"]["state"] = "idle"
            self.assertFalse(switchr.move("t1", "main")["ok"])
            self.assertFalse(any(call[0] == "send" for call in self.calls))

    def test_resume_requires_exact_target_and_current_foreground(self):
        with patch.object(switchr.switchr_subagents, "resumed") as lookup:
            for args in [("--last",), ("title",), (SESSION, "prompt"), ("--fork", SESSION)]:
                self.resume(*args)
                self.assertEqual(switchr.which(), {})
            self.resume()
            for change in [{"state": "finished"}, {"address": "other"}, {"argv": ["sh", "-c", "other"]},
                           {"foreground": {"name": "bash", "pid": 10}}]:
                with patch.dict(self.info, change):
                    self.assertEqual(switchr.which(), {})
            self.stat(20, "codex", 10, tty=13)
            self.assertEqual(switchr.which(), {})
            lookup.assert_not_called()

    def test_no_resume_badge_for_missing_writer_unknown_profile_or_replaced_client(self):
        self.resume()
        with patch.object(switchr.switchr_subagents, "resumed", return_value={}) as lookup, \
                patch.object(switchr, "_daemon_profile", return_value=None) as profile:
            self.assertEqual(switchr.which(), {})
            profile.assert_not_called()
            lookup.return_value = {SESSION: (30, None)}
            self.assertEqual(switchr.which(), {})
            def changed(*args):
                self.stat(20, "bash", 10)
                return "second"
            profile.side_effect = changed
            self.assertEqual(switchr.which(), {})


@unittest.skipUnless(Path("/proc/net/unix").exists(), "Linux listener and socket inodes")
class DaemonProfileTests(unittest.TestCase):
    def test_listener_must_belong_to_writer_and_one_active_profile(self):
        pid = os.getpid()
        with sandbox() as root, socket.socket(socket.AF_UNIX) as server, \
                patch.object(switchr, "_job", return_value=("codex", 1, 1, 1, 1, 0, -1)):
            other = switchr.data_dir() / "codex" / "second"
            reg = switchr.load_registry()
            entry = {"name": "second", "kind": "codex", "home": str(other)}
            reg["accounts"].append(entry)
            def link(home):
                path = home / "app-server-control" / "app-server-control.sock"
                path.parent.mkdir(parents=True)
                path.symlink_to(root / "short.sock")
                return path
            link(other)
            server.bind(str(root / "short.sock"))
            self.assertIsNone(switchr._daemon_profile(pid, reg))
            server.listen()
            self.assertEqual(switchr._daemon_profile(pid, reg), "second")
            self.assertIsNone(switchr._daemon_profile(99999999, reg))
            with patch.dict(entry, pending=True):
                self.assertIsNone(switchr._daemon_profile(pid, reg))
            duplicate = link(switchr.main_home("codex"))
            self.assertIsNone(switchr._daemon_profile(pid, reg))
            duplicate.unlink()
            server.close()
            self.assertIsNone(switchr._daemon_profile(pid, reg))


class WhichTests(unittest.TestCase):
    def test_verified_account_keeps_its_own_title_and_session(self):
        client = dict(kind="codex", address="t2", pid=41, started="A", client=35, birth="B",
                      threadTitle="Investigate resize", session="herdr-project--codex-main--012345abcdef")
        info = {"state":"live", "address":"t2", "pid":30, "status":{"app":"codex","state":"idle"},
                "foreground":{"name":"tmux: client","pid":35}}
        with patch.object(switchr, "_job", side_effect=lambda pid: (pid, "A" if pid == 41 else "B")), \
                patch.object(switchr, "account_of", return_value=None):
            row = switchr._persistent_account(info, client)
            self.assertEqual(row["threadTitle"], client["threadTitle"])
            self.assertEqual(row["persistentSession"], client["session"])
            self.assertIsNone(switchr._persistent_account(info, dict(client, started="stale")))
            self.assertIsNone(switchr._persistent_account(info, dict(client, address="other")))

    def test_paper_theme_is_a_fixed_display_override_after_validation(self):
        with tempfile.TemporaryDirectory() as path, patch.object(switchr, "main_home", return_value=Path(path)), \
                patch.object(switchr, "account", return_value={"name":"main","main":True}), \
                patch.object(switchr, "launch_argv", side_effect=lambda k,n,a: ({},["codex",*a])), \
                patch.object(switchr, "validate_profile", return_value=({},None)) as validate, \
                patch.dict(os.environ, SWITCHR_REMOTE="1", HERDR_CODEX_PAPER="1"):
            theme = Path(path) / "themes/herdr-paper-v1.tmTheme"
            flag = 'tui.theme="herdr-paper-v1"'
            def args():
                argv, env, _ = switchr.prepare_agent("codex", "main", ["--no-daemon"])
                self.assertNotIn("HERDR_CODEX_PAPER", env)
                self.assertEqual(validate.call_args.args[3], ["--no-daemon"])
                self.assertIn('model_provider="openai"', argv)
                return argv
            self.assertNotIn(flag, args())
            theme.parent.mkdir()
            theme.touch()
            self.assertIn(flag, args())
            os.environ["HERDR_CODEX_PAPER"] = "other"
            self.assertNotIn(flag, args())
            os.environ.update(SWITCHR_REMOTE="0", HERDR_CODEX_PAPER="1")
            self.assertNotIn(flag, args())

    def test_remote_rollout_requires_matching_recorded_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout.jsonl"
            path.write_text(json.dumps({"type": "session_meta", "payload": {"id": SESSION, "source": "cli"}}))
            self.assertTrue(switchr._codex_rollout_is_main(path, SESSION))
            self.assertFalse(switchr._codex_rollout_is_main(path, "another-session"))

    def test_missing_persistent_mapping_never_uses_the_tmux_clients_account(self):
        listing = {"terminals": [{"address": "t2", "agent": "codex"}]}
        info = {"address":"t2", "foreground":{"name":"tmux: client", "pid":98},
                "status":{"app":"codex", "state":"idle"}}
        with patch.object(switchr, "_hc", side_effect=[listing, info]), \
                patch.object(switchr, "_persistent_clients", return_value={}), \
                patch.object(switchr, "account_of") as account_of:
            self.assertEqual(switchr.which(), {})
            account_of.assert_not_called()

    def test_which_lists_agent_terminals(self):
        listing = {"hidden_finished": 0, "terminals": [
            {"address": "t1", "agent": "claude-code", "state": "live"},
            {"address": "t2", "agent": "bash", "state": "live"},
            {"address": "t3", "agent": "codex", "state": "live"}]}
        gets = {"t1": terminal(100, state="idle"),
                "t3": terminal(300, name="codex", state="working")}

        def hc(args):
            return listing if args[0] == "ls" else gets[args[1]]
        accounts = {100: ("claude", "main"), 300: ("codex", "bonus")}
        with sandbox(), patch.object(switchr, "_hc", hc), \
                patch.object(switchr, "account_of", side_effect=lambda pid, kind=None: accounts[pid]):
            reg = switchr.load_registry()
            reg["colors"]["codex"]["bonus"] = "cyan"
            switchr.save_registry(reg)
            self.assertEqual(switchr.which(), {
                "t1": {"kind": "claude", "account": "main", "color": None, "main": True, "state": "idle"},
                "t3": {"kind": "codex", "account": "bonus", "color": "cyan", "main": False, "state": "working"}})


if __name__ == "__main__":
    unittest.main()

