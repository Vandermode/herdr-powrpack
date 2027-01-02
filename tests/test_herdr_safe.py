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
from types import SimpleNamespace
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

    def fixture(self, kind="codex"):
        label = "codex-secondary" if kind == "codex" else kind
        name = self.name.replace("codex-secondary", label)
        cmd = "agy" if kind == "gemini" else kind
        self.row = dict(tty="/dev/pts/5", address="t2", client=103, pid=701, session=name,
                        birth="130", started="141", pane="%7", kind=kind,
                        alias="secondary" if kind == "codex" else None)
        self.info = dict(address="t2", state="live", pid=101, created_ms=456,
                         foreground=dict(pid=103, name="tmux: client"))
        self.stamp = f"100_$4_{name}_123_%7_701_1_1_0_0_0_1_/dev/pts/5_{cmd}"

    def target(self, rows=None):
        with patch.object(self.safe, "terminal", return_value=self.info), \
                patch.object(self.safe, "verified_clients", return_value=[self.row] if rows is None else rows), \
                patch.object(subprocess, "check_output", return_value=self.stamp):
            return self.safe.close_target("t2", "101")

    def test_end_only_verified_single_agent_in_unchanged_pane(self):
        for kind in ("claude", "gemini", "codex"):
            self.fixture(kind)
            preview = self.target()
            self.row["threadTitle"] = "title changes; #{session_name}"
            target = self.target()
            self.assertEqual(preview[2], target[2])
            with patch.object(subprocess, "check_output", return_value=b"") as send, \
                    patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                    patch.object(Path, "read_text", side_effect=FileNotFoundError):
                self.safe.end_session(*target, preview[2])
                args = send.call_args.args[0]
                self.assertEqual(args[:6], self.safe.tmux("if-shell", "-F", "-t", "%7"))
                self.assertIn("#{session_attached_list}", args[6])
                self.assertIn(self.stamp, args[6])
                self.assertEqual(args[7], "kill-pane -t %7")
                self.assertNotIn("title changes", str(args))

    def test_end_refuses_stale_foreground_or_reused_client_identity(self):
        self.fixture()
        preview = self.target()
        for obj, key, new in [(self.row, "birth", "145"), (self.row, "started", "211"),
                              (self.info, "created_ms", 991)]:
            before = obj[key]
            obj[key] = new
            current = self.target()
            with patch.object(subprocess, "check_output") as send, self.assertRaises(ValueError):
                self.safe.end_session(*current, preview[2])
            send.assert_not_called()
            obj[key] = before
        with self.assertRaises(ValueError):
            self.target([self.row, self.row])
        self.info["foreground"]["pid"] = 104
        with self.assertRaises(ValueError):
            self.target()

    def shell_target(self, *, foreground=701, birth="141", command="bash", launch=None, tty="/dev/pts/6",
                     session=701, attached="new", flags="1_1_0_0_0_1"):
        self.fixture("shell")
        name = self.row["session"]
        self.info["argv"] = ["sh", "-c", "...", "herdr-safe", attached, "shell" if attached == "new" else name]
        stamp = self.stamp.removesuffix("shell").replace("1_1_0_0_0_1", flags) + command
        launch = launch or f"/usr/bin/python3 -I {self.safe.__file__} inside 2f746d70 shell"

        def process(path):
            pid = path.parent.name
            start = birth if pid == str(foreground) else "141"
            return f"{pid} (a ) job) S 50 {pid} {session} 10 {foreground} " + "0 " * 13 + start

        with patch.object(self.safe, "terminal", return_value=self.info), \
                patch.object(self.safe, "verified_clients", return_value=[self.row]), \
                patch.object(subprocess, "check_output", side_effect=[f"701 {tty} {launch}\n", stamp]), \
                patch.object(self.safe.os, "stat", return_value=SimpleNamespace(st_rdev=10, st_uid=os.getuid())), \
                patch.object(Path, "stat", return_value=SimpleNamespace(st_uid=os.getuid())), \
                patch.object(Path, "read_text", process):
            return self.safe.close_target("t2", "101")

    def test_end_login_shell_reattached_zsh_and_manually_started_agent(self):
        for command, pid, mode in [("bash", 701, "new"), ("zsh", 801, "attach"), ("codex", 809, "share")]:
            with self.subTest(command=command):
                target = self.shell_target(command=command, foreground=pid, attached=mode)
                self.assertEqual(target[0]["kind"], "shell")
                with patch.object(subprocess, "check_output", return_value=b"") as send, \
                        patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                        patch.object(Path, "read_text", side_effect=FileNotFoundError):
                    self.safe.end_session(*target, target[2])
                self.assertEqual(send.call_args.args[0][7], "kill-pane -t %7")

    def test_shell_checks_original_launcher_tty_and_unchanged_foreground(self):
        for opts in (dict(launch="/bin/bash"), dict(attached="other"), dict(tty="/dev/null"),
                     dict(session=702), dict(birth="999"), dict(command="a,#{b}"),
                     dict(flags="1_1_0_0_0_2"), dict(flags="1_2_0_0_0_1"),
                     dict(launch=f"/usr/bin/python3 -I {self.safe.__file__} inside 2f codex")):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.shell_target(**opts)
        token = self.shell_target(foreground=801, command="python3")[2]
        for opts in [dict(foreground=802), dict(foreground=801, birth="900")]:
            target = self.shell_target(command="python3", **opts)
            with patch.object(subprocess, "check_output") as send, self.assertRaises(ValueError):
                self.safe.end_session(*target, token)
            send.assert_not_called()

    def test_close_fails_closed_for_extra_windows_panes_links_clients_or_wrong_tty(self):
        self.fixture()
        base = self.stamp
        for flags in ("2_1_0_0_0_1", "1_2_0_0_0_1", "1_1_1_0_0_1", "1_1_0_1_0_1", "1_1_0_0_1_1",
                      "1_1_0_0_0_0", "1_1_0_0_0_2"):
            self.stamp = base.replace("1_1_0_0_0_1", flags)
            with self.assertRaises(ValueError):
                self.target()
        for stamp in (base.replace("/pts/5", "/pts/7"), base.replace("%7", "%8"),
                      base.replace("_codex", "_bash"), base + "\nextra"):
            self.stamp = stamp
            with self.assertRaises(ValueError):
                self.target()
        self.stamp = base
        target = self.target()
        with patch.object(subprocess, "check_output", return_value=b"refused\n"), self.assertRaises(ValueError):
            self.safe.end_session(*target, target[2])

    def test_close_never_interprets_untrusted_identifiers(self):
        self.fixture()
        for field in ("pane", "session", "tty"):
            with patch.dict(self.row, {field: self.row[field] + "; kill-server"}), self.assertRaises(ValueError):
                self.target()
        for address, owner in (("-a", "2"), ("server/t1", "2"), ("t2", "-1"), ("t2", "101;sh")):
            with patch.object(self.safe, "terminal") as lookup, self.assertRaises(ValueError):
                self.safe.close_target(address, owner)
            lookup.assert_not_called()

    def detached(self, stamp=None, value="Title", launch=None):
        if stamp is None:
            stamp = f"100_$1_{self.name}_123_%7_701_1_1_0_0_0_0__codex"
        if launch is None:
            launch = f"/usr/bin/python3 -I {self.safe.__file__} inside 2f746d70 codex secondary"
        return f"{stamp}\t/dev/pts/5\t{launch}\t{value}\n".encode()

    def test_resume_titles_are_optional_and_only_queried_for_detached_agents(self):
        for value, valid in (("Research", True), ("two\nlines", False), ("\033]0;color", False),
                             ("x" * 513, False), ("", False)):
            rows = [dict(name=self.name, id="$1", attached=False), dict(name=self.name, id="$2", attached=True)]
            with patch.object(self.safe, "sessions", return_value=rows), \
                    patch.object(subprocess, "check_output", return_value=self.detached(value=value)) as query, \
                    patch.object(self.safe, "pane_job", return_value=("32", "701", "95")):
                data = self.safe.menu_sessions()
                self.assertEqual(data[0].get("threadTitle"), value if valid else None)
                self.assertEqual(len(data[0]["endToken"]), 64)
                self.assertNotIn("threadTitle", data[1])
                self.assertNotIn("endToken", data[1])
                self.assertEqual(query.call_count, 1)

    def test_end_detached_rechecks_identity_foreground_and_empty_client_list(self):
        s = self.safe
        row = dict(name=self.name, id="$1", attached=False)
        with patch.object(s, "sessions", return_value=[row]), \
                patch.object(s, "pane_job", return_value=("32", "701", "95")) as job, \
                patch.object(subprocess, "check_output", return_value=self.detached()) as tmux, \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            token = s.menu_sessions()[0]["endToken"]
            for field, new in [("attached", True), ("id", "$2")]:
                with patch.dict(row, {field: new}), self.assertRaises(ValueError):
                    s.end_detached(self.name, token)
            for old, new in [(b"_0__codex", b"_1_/dev/pts/1_codex"), (b"_1_1_0_0", b"_1_2_0_0"),
                             (b"_1_1_0_0", b"_1_1_1_0"), (b"_1_1_0_0", b"_1_1_0_1"),
                             (b"%7_", b"%8_"), (b"codex secondary", b"codex main"),
                             (b"__codex", b"__codex,#{pid}"), (b"_123_", b"_124_")]:
                tmux.return_value = self.detached().replace(old, new)
                with self.subTest(change=new), self.assertRaises(ValueError):
                    s.end_detached(self.name, token)
            tmux.return_value = self.detached()
            for changed in (("33", "701", "95"), ("32", "702", "95"), ("32", "701", "96")):
                job.return_value = changed
                with self.assertRaises(ValueError):
                    s.end_detached(self.name, token)
            self.assertTrue(all(c.args[0][2] == "display-message" for c in tmux.call_args_list))
            job.return_value = ("32", "701", "95")
            tmux.side_effect = [self.detached(), b"refused\n"]
            with self.assertRaises(ValueError):
                s.end_detached(self.name, token)
            tmux.side_effect = [self.detached(value="Different title #{pid}"), b""]
            with patch.object(Path, "read_text", side_effect=FileNotFoundError):
                receipt = s.end_detached(self.name, token)
            self.assertEqual(receipt, dict(session=self.name, token=token, ended=True))
            sent = tmux.call_args.args[0]
            self.assertEqual(sent[:6], s.tmux("if-shell", "-F", "-t", "%7"))
            self.assertIn("_1_1_0_0_0_0__codex", sent[6])
            self.assertNotIn("Different title", sent[6])
            self.assertEqual(sent[7], "kill-pane -t %7")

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

    def test_separate_server_needs_a_private_directory_and_independent_login(self):
        safe, status = self.safe, script("status")
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, HOME=td, TMUX="other", TMUX_TMPDIR="/tmp"), \
                patch.object(safe, "check_group") as check, patch.object(safe, "check_server") as verify, \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"")) as run:
            safe.select_server()
            self.assertNotIn("TMUX", os.environ)
            self.assertNotIn("TMUX_TMPDIR", os.environ)
            with self.assertRaisesRegex(ValueError, "opt in"):
                safe.start_private()
            run.assert_not_called()
            path = Path(td) / ".local/state/herdr-powrpack/private-tmux"
            path.mkdir(mode=0o700, parents=True)
            safe.select_server()
            self.assertEqual(os.environ["TMUX_TMPDIR"], str(path))
            check.side_effect = ValueError("login")
            with self.assertRaisesRegex(ValueError, "login"):
                safe.start_private()
            run.assert_not_called()
            check.side_effect = None
            safe.start_private()
            check.assert_called_with("self")
            verify.assert_called_once_with()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], safe.tmux("has-session"))
            run.return_value = subprocess.CompletedProcess([], 1, b"")
            safe.start_private()
            self.assertEqual(run.call_args.args[0], [safe.TMUX, "-f", "/dev/null", "new-session", "-d",
                                                    "-s", "anchor", "/usr/bin/sleep", "infinity"])
            os.environ["TMUX_TMPDIR"] = "/tmp"
            status.tmux_output("list-clients")
            self.assertEqual(run.call_args.kwargs["env"]["TMUX_TMPDIR"], str(path))
            path.chmod(0o755)
            for lookup in (safe.select_server, lambda: status.tmux_output("list-clients")):
                with self.assertRaises(ValueError):
                    lookup()
            path.rmdir()
            path.symlink_to(td)
            with self.assertRaises(ValueError):
                safe.select_server()

    def test_history_is_explicit_and_never_a_task_or_latest_session(self):
        s = self.safe
        uid = "12345678-1234-1234-1234-123456789abc"
        for kind, alias, expected in [
            ("codex", "secondary", ["run", "codex", "secondary", "--", "resume", uid]),
            ("claude", None, ["run-default", "claude", "--", "--resume", uid]),
            ("gemini", None, ["run-default", "gemini", "--", "--conversation", uid]),
        ]:
            self.assertEqual(s.command(kind, alias, uid)[1:], expected)
        for kind, history in [("shell", uid), ("grok", uid), ("watch", uid), ("claude", ""),
                              ("claude", "--continue"), ("gemini", uid + " task"), ("codex", "latest")]:
            with self.assertRaises(ValueError):
                s.start(kind, "secondary" if kind == "codex" else None, history)
        row = dict(name=self.name, id="$1", attached=False)
        launch = f"/usr/bin/python3 -I {s.__file__} inside 2f746d70 codex secondary --resume "
        with patch.object(s, "pane_job", return_value=("32", "701", "95")), \
                patch.object(subprocess, "check_output") as lookup:
            lookup.return_value = self.detached(launch=launch + uid)
            self.assertEqual(s.detached_target(row)[0]["pid"], 701)
            lookup.return_value = self.detached(launch=launch + "--last")
            with self.assertRaises(ValueError):
                s.detached_target(row)

    def test_shared_codex_pins_project_and_only_joins_the_listener(self):
        import fcntl
        import socket
        import sqlite3

        s = self.safe
        uid = "12345678-1234-1234-1234-123456789abc"
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener, \
                patch.object(s, "main_home", return_value=Path(tmp)), patch.object(os, "getcwd", return_value=tmp):
            home = Path(tmp)
            root = home / ".codex"
            pin = home / ".config/herdr-switchr/shared-codex.json"
            pin.parent.mkdir(parents=True, mode=0o700)
            pin.write_text(json.dumps(dict(version=1, folder=tmp, thread=uid)))
            pin.chmod(0o644)
            self.assertIsNone(s.shared_entry())
            pin.chmod(0o600)
            self.assertEqual(s.shared_entry()["state"], "offline")
            cli = root / "packages/app-server-daemon/releases/test/bin/codex"
            cli.parent.mkdir(parents=True)
            cli.touch(mode=0o700)
            (root / "packages/app-server-daemon/current").symlink_to("releases/test")
            db = sqlite3.connect(root / "state_5.sqlite")
            db.execute("CREATE TABLE threads(id TEXT, name TEXT, cwd TEXT, archived INTEGER)")
            db.execute("INSERT INTO threads VALUES (?, 'Example', ?, 0)", (uid, tmp))
            db.commit()
            db.close()
            sock = root / "app-server-control/app-server-control.sock"
            sock.parent.mkdir(mode=0o700)
            listener.bind(str(sock))
            sock.chmod(0o600)
            self.assertEqual(s.shared_entry()["state"], "offline")
            listener.listen()
            lock = root / "thread-writer-locks" / (uid + ".lock")
            lock.parent.mkdir()
            lock.touch()
            self.assertEqual(s.shared_entry()["state"], "ready")
            launch = [str(cli), "--remote", "unix://", "resume", uid]
            self.assertEqual(s.command("codex", "main", uid, True), launch)
            picker = pin.with_name("codex-resume.json")
            picker.touch(mode=0o600)
            self.assertEqual(s.command("codex", "main", uid, True),
                             [str(s.BIN / "herdr-switchr"), "run", "--shared-main",
                              "codex", "main", "--", "resume", uid])
            picker.unlink()
            with lock.open() as fd:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.assertEqual(s.shared_entry()["state"], "joined")
                self.assertEqual(s.command("codex", "main", uid, True), launch)
            # A separate writer with no listener must never be evicted, even
            # if the menu previously reported that the thread was ready.
            script = ("import fcntl,sys; f=open(sys.argv[1]); fcntl.flock(f,fcntl.LOCK_EX); "
                      "print('locked',flush=True); sys.stdin.readline()")
            with subprocess.Popen([sys.executable, "-I", "-c", script, str(lock)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as writer:
                self.assertEqual(writer.stdout.readline(), b"locked\n")
                self.assertEqual(s.shared_entry()["state"], "busy")
                with self.assertRaisesRegex(ValueError, "still open"):
                    s.start("codex", "main", uid, True)
                self.assertIsNone(writer.poll())
                self.assertTrue(lock.exists())
                writer.communicate(b"\n", timeout=3)
            self.assertEqual(s.shared_entry()["state"], "ready")
            for kind, account, target in [("codex", "secondary", uid), ("claude", "main", uid),
                                          ("codex", "main", None), ("codex", "main", uid[:-1] + "0")]:
                with self.assertRaises(ValueError):
                    s.command(kind, account, target, True)
            with patch.object(os, "getcwd", return_value="/elsewhere"), self.assertRaises(ValueError):
                s.command("codex", "main", uid, True)
            pin.write_text(json.dumps(dict(version=1, folder=tmp, thread=uid, space="sp123")))
            self.assertEqual(s.shared_entry()["space"], "sp123")
            pin.write_text(json.dumps(dict(version=1, folder=tmp, thread=uid, space="remote/sp123")))
            self.assertIsNone(s.shared_entry())
            pin.write_text(json.dumps(dict(version=1, folder="/elsewhere", thread=uid)))
            self.assertEqual(s.shared_entry()["state"], "unavailable")
            pin.write_text(json.dumps(dict(version=1, folder=tmp, thread="--last")))
            self.assertIsNone(s.shared_entry())

    def test_shared_detached_launcher_requires_main_and_exact_id(self):
        s = self.safe
        self.name = self.name.replace("secondary", "main")
        row = dict(name=self.name, id="$1", attached=False)
        prefix = f"/usr/bin/python3 -I {s.__file__} inside 2f746d70 codex main --shared"
        with patch.object(s, "pane_job", return_value=("32", "701", "95")), \
                patch.object(subprocess, "check_output") as lookup:
            lookup.return_value = self.detached(launch=prefix + " --resume 12345678-1234-1234-1234-123456789abc")
            self.assertEqual(s.detached_target(row)[0]["pid"], 701)
            for suffix in ("", " --resume --last"):
                lookup.return_value = self.detached(launch=prefix + suffix)
                with self.assertRaises(ValueError):
                    s.detached_target(row)

    def test_recovery_binds_exact_core_terminal_server_and_pane(self):
        s = self.safe
        row = dict(name=self.name, id="$2", attached=False)
        pid = os.getpid()
        stamp = f"{pid} $2 {self.name} 100 0 1 1 0 0 0 %12 {pid}"
        with patch.object(subprocess, "check_output", return_value=stamp) as probe:
            key = s.recovery_key(row, "t1")
            self.assertNotEqual(key, s.recovery_key(row, "t2"))
            probe.return_value = stamp.replace("%12", "%15")
            self.assertNotEqual(key, s.recovery_key(row, "t1"))
            for change in ("1 1 1 0 0 0", "0 2 1 0 0 0", "0 1 2 0 0 0", "0 1 1 1 0 0", "0 1 1 0 1 0"):
                probe.return_value = stamp.replace("0 1 1 0 0 0", change)
                with self.assertRaises(ValueError):
                    s.recovery_key(row, "t1")

    def test_native_resume_arms_once_and_refuses_stale_or_shared_targets(self):
        import base64
        import hashlib
        s = self.safe
        row = dict(name=self.name, id="$2", attached=False)
        token = "fixture-only-token-for-osc7577"
        key = "a" * 64
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, HC_TERMINAL_ID="t2"), \
                patch.object(s, "sessions", return_value=[row]), patch.object(os, "isatty", return_value=True), \
                patch.object(s, "tab_context") as context, patch.object(s, "recovery_key", return_value=key) as identity, \
                patch.object(os, "write", return_value=1) as send, patch.object(os, "execv", side_effect=SystemExit) as run:
            path = Path(folder) / "t2"
            context.return_value = path, 200, [20, "10"]
            os.environ["OSC7577_TOKEN"] = token
            with self.assertRaises(SystemExit):
                s.attach(self.name)
            self.assertNotIn("OSC7577_TOKEN", os.environ)
            report = send.call_args.args[1].decode()
            self.assertNotIn(token, path.read_text() + report)
            self.assertTrue(report.startswith("\x1b]7577;") and report.endswith("\x1b\\"))
            body, mac = report[len("\x1b]7577;"):-2].split(":mac=")
            self.assertEqual(mac, hashlib.sha256((body + ":" + token).encode()).hexdigest())
            argv = [base64.b64decode(a).decode() for a in body.split(":argv=")[1].split(",")]
            self.assertEqual(argv, [str(Path(s.__file__).resolve()), "recover", self.name, key])
            run.reset_mock()
            for created, owner, current in [(200, 20, key), (201, 21, key), (200, 21, "b" * 64)]:
                context.return_value = path, created, [owner, "10"]
                identity.return_value = current
                os.environ["OSC7577_TOKEN"] = token
                with self.assertRaises(ValueError):
                    s.attach(self.name, expected=key)
            run.assert_not_called()
            row["attached"] = True
            with self.assertRaises(ValueError):
                s.attach(self.name, expected=key)
            with self.assertRaises(SystemExit):
                s.attach(self.name, share=True)
            self.assertEqual(send.call_count, 1)

    def test_second_loss_recovers_but_an_intentional_detach_forgets(self):
        s = self.safe
        key = "b" * 64
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, HC_TERMINAL_ID="t2"), \
                patch.object(s, "tab_context") as context, patch.object(s, "check_server"), patch.object(s, "attach") as attach:
            path = Path(folder) / "t2"
            s.remember_tab(path, 200, [20, "10"], self.name, key)
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            context.return_value = path, 200, [21, "30"]
            s.restore_tab()
            attach.assert_called_once_with(self.name, expected=key)
            context.return_value = path, 200, [20, "10"]
            s.restore_tab()
            self.assertFalse(path.exists())
            self.assertEqual(attach.call_count, 1)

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
            self.assertEqual(execute.call_args.args[1][1:], ["run", "codex", "secondary"])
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

    def test_herdr_display_uses_own_size_and_only_known_color_flags(self):
        with patch.dict(os.environ, COLORTERM="truecolor", TERM="screen"), \
                patch.object(os, "get_terminal_size", return_value=os.terminal_size((105, 32))):
            self.assertEqual(self.safe.display_options(), ["-e", "COLORTERM=truecolor", "-x", "105", "-y", "32"])
            os.environ["COLORTERM"] = "unknown; bad"
            self.assertEqual(self.safe.display_options(), ["-x", "105", "-y", "32"])
            with patch.dict(sys.modules, {"curses": None}):
                self.safe.configure_term()
            self.assertEqual(os.environ["TERM"], "screen")

    def test_status_bar_changes_only_in_the_new_session(self):
        with patch.object(self.safe, "attach"), patch.object(subprocess, "check_output", return_value="$39\n"), \
                patch.object(subprocess, "run") as run:
            self.safe.start("claude", None)
        self.assertEqual([c.args[0] for c in run.call_args_list], [
            self.safe.tmux("set-option", "-t", "$39", "destroy-unattached", "off"),
            self.safe.tmux("set-option", "-t", "$39", "status", "off")])

    def test_antigravity_enables_tmux_scrollback_only_on_its_new_session(self):
        for alias in (None, "secondary"):
            with self.subTest(alias=alias), patch.object(self.safe, "attach") as attach, \
                    patch.object(subprocess, "check_output", return_value="$39\n"), \
                    patch.object(subprocess, "run") as run:
                self.safe.start("gemini", alias)
                self.assertEqual([c.args[0] for c in run.call_args_list], [
                    self.safe.tmux("set-option", "-t", "$39", "destroy-unattached", "off"),
                    self.safe.tmux("set-option", "-t", "$39", "status", "off"),
                    self.safe.tmux("set-option", "-t", "$39", "mouse", "on")])
                self.assertEqual(self.safe.SESSION.fullmatch(attach.call_args.args[0])[2], "gemini")

    def test_private_antigravity_wheel_preserves_existing_bindings_and_mouse_apps(self):
        stock = rb'''bind-key -T root WheelUpPane if-shell -F "#{||:#{pane_in_mode},#{mouse_any_flag}}" "send -M" "copy-mode -e"
bind-key -T copy-mode WheelUpPane select-pane \; send-keys -X -N 5 scroll-up
bind-key -T copy-mode WheelDownPane select-pane \; send-keys -X -N 5 scroll-down
bind-key -T copy-mode-vi WheelUpPane select-pane \; send-keys -X -N 5 scroll-up
bind-key -T copy-mode-vi WheelDownPane select-pane \; send-keys -X -N 5 scroll-down
'''
        with patch.dict(os.environ, TMUX_TMPDIR="/tmp"), \
                patch.object(subprocess, "check_output", return_value=stock) as query, \
                patch.object(subprocess, "run") as run:
            self.safe.configure_antigravity_wheel()
            query.assert_not_called()
            os.environ["TMUX_TMPDIR"] = str(Path.home() / ".local/state/herdr-powrpack/private-tmux")
            query.return_value = stock.replace(b"-N 5", b"-N 7", 1)
            self.safe.configure_antigravity_wheel()
            run.assert_not_called()
            query.return_value = stock
            self.safe.configure_antigravity_wheel()
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], self.safe.tmux("source-file", "-"))
            rules = run.call_args.kwargs["input"].decode().splitlines()
            self.assertEqual(len(rules), 5)
            self.assertIn("#{mouse_any_flag}}' { send -M }", rules[0])
            self.assertIn("'#{history_size}' { copy-mode -e ; send-keys -X -N 1 scroll-up }", rules[0])
            for rule in rules:
                self.assertIn("herdr-*--gemini--", rule)
                self.assertIn("#{==:#{pane_current_command},agy}", rule)
                self.assertIn("#{==:#{window_panes},1}", rule)
            for rule in rules[1:]:
                direction = "up" if "WheelUpPane" in rule else "down"
                self.assertIn("send-keys -X -N 1 scroll-" + direction, rule)
                self.assertIn("select-pane ; send-keys -X -N 5 scroll-" + direction, rule)

    def test_mouse_failure_still_attaches_antigravity_and_resume_preserves_options(self):
        with patch.object(subprocess, "check_output", return_value="$39\n"), \
                patch.object(subprocess, "run", side_effect=[None, None, subprocess.TimeoutExpired("tmux", 3)]), \
                patch.object(self.safe, "attach") as attach, contextlib.redirect_stderr(io.StringIO()) as warnings:
            self.safe.start("gemini", None)
        self.assertIn("Antigravity mouse scrolling", warnings.getvalue())
        name = attach.call_args.args[0]
        with patch.object(self.safe, "sessions", return_value=[dict(name=name, attached=False)]), \
                patch.object(subprocess, "run") as run, patch.object(os, "execv", side_effect=SystemExit), \
                self.assertRaises(SystemExit):
            self.safe.attach(name)
        run.assert_not_called()

    def test_codex_display_is_scoped_to_the_launching_pane_before_exec(self):
        safe = self.safe
        for alias in ("main", "secondary"):
            name = self.name.replace("secondary", alias)
            target = f"{os.getpid()} $39 {name}\n"
            colors = "25272c,ffffff" if alias == "main" else "fafafe,101018"
            with patch.dict(os.environ, TMUX_PANE="%82", HERDR_TMUX_COLORS=colors), patch.object(safe, "check_group"), \
                    patch.object(safe, "status_pipe"), patch.object(safe, "configure_term"), \
                    patch.object(subprocess, "check_output", return_value=target), \
                    patch.object(subprocess, "run") as run, patch.object(os, "execv", side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    safe.inside(os.getcwdb().hex(), "codex", alias)
                self.assertNotIn("HERDR_TMUX_COLORS", os.environ)
                fg, bg = colors.split(",")
                run.assert_called_once_with(safe.tmux(
                    "set-option", "-t", "$39", "mouse", "on", ";",
                    "select-pane", "-t", "%82", "-P", f"fg=#{fg},bg=#{bg}"), check=True, timeout=3)
                run.reset_mock()
                with self.assertRaises(SystemExit):
                    safe.inside(os.getcwdb().hex(), "claude", None)
                run.assert_not_called()

    def test_codex_palette_only_accepts_two_rgb_values(self):
        for invalid in ["", "bad", "#fff,#000", "123456,abcdef;bad", "123456,abcdef\n", "#{pane_title}"]:
            self.assertEqual(self.safe.terminal_colors(invalid), "25272c,ffffff")
        with patch.dict(os.environ, HERDR_TMUX_COLORS="e0E0e0,101010"), patch.object(self.safe, "attach"), \
                patch.object(subprocess, "check_output", return_value="$18\n") as start, patch.object(subprocess, "run"):
            self.safe.start("codex", "main")
            self.assertIn("HERDR_TMUX_COLORS=e0E0e0,101010", start.call_args.args[0])
            self.safe.start("claude", None)
            self.assertNotIn("HERDR_TMUX_COLORS=e0E0e0,101010", start.call_args.args[0])

    def test_codex_display_skips_stale_and_unmanaged_targets(self):
        pid = os.getpid()
        for pane, target in [("", f"{pid} $39 {self.name}"), ("%8;bad", f"{pid} $39 {self.name}"),
                             ("%8", f"{pid + 1} $39 {self.name}"), ("%8", f"{pid} mysession {self.name}"),
                             ("%8", f"{pid} $39 personal"), ("%8", f"{pid} $39 {self.name[:-1]}"),
                             ("%8", f"{pid} $39 {self.name.replace('secondary', 'main')}"), ("%8", "")]:
            with patch.dict(os.environ, TMUX_PANE=pane), \
                    patch.object(subprocess, "check_output", return_value=target), \
                    patch.object(subprocess, "run") as run:
                self.safe.configure_codex("secondary")
                run.assert_not_called()

    def test_display_probe_failure_does_not_block_codex(self):
        with patch.dict(os.environ, TMUX_PANE="%8"), \
                patch.object(subprocess, "check_output", side_effect=subprocess.TimeoutExpired("tmux", 3)), \
                contextlib.redirect_stderr(io.StringIO()) as warnings:
            self.safe.configure_codex("main")
        self.assertIn("scrolling or colors", warnings.getvalue())

    def test_installer_refuses_unrelated_target_before_writing(self):
        with tempfile.TemporaryDirectory() as path:
            self.safe.BIN = Path(path)
            (Path(path) / "herdr-safe").write_text("original")
            with self.assertRaises(ValueError):
                self.safe.install()
            self.assertFalse((Path(path) / "herdr-watch").exists())

    def test_paper_theme_is_optional_idempotent_and_leaves_user_files_alone(self):
        import plistlib
        with tempfile.TemporaryDirectory() as path, patch.object(Path, "home", return_value=Path(path)), \
                contextlib.redirect_stdout(io.StringIO()):
            root = Path(path) / ".codex"
            root.mkdir()
            self.safe.install_theme()
            self.safe.install_theme()
            theme = root / "themes/herdr-paper-v1.tmTheme"
            settings = plistlib.loads(theme.read_bytes())["settings"]
            self.assertEqual(settings[0]["settings"]["background"], "#ffffff")
            self.assertFalse((root / "config.toml").exists())
            theme.write_text("personal")
            with self.assertRaises(ValueError):
                self.safe.install_theme()
            self.assertEqual(theme.read_text(), "personal")
            theme.unlink()
            theme.symlink_to(root / "elsewhere")
            with self.assertRaises(ValueError):
                self.safe.install_theme()
            self.assertFalse((root / "elsewhere").exists())


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux helpers")
class StatusTest(unittest.TestCase):
    def setUp(self):
        self.s = script("status")

    def test_shell_only_available_to_close_verifier(self):
        name = "herdr-project--shell--abcdef123456"
        listing = f"{name} 301 /dev/pts/11 %2 401 1 1\n".encode()
        args = b"tmux\0-N\0attach-session\0-E\0-t\0=" + name.encode()
        with patch.object(self.s, "tmux_output", return_value=listing), \
                patch.object(self.s, "process", return_value=(Path("/proc/301"), "42", True)) as process, \
                patch.object(Path, "samefile", return_value=True), \
                patch.object(self.s.os, "readlink", return_value="/dev/pts/11"), \
                patch.object(Path, "read_bytes", side_effect=[args, b"HC_TERMINAL_ID=t3\0", args + b"-other"]):
            for opts in ({}, {"describe": True}, {"identify": True}):
                self.assertEqual(list(self.s.clients(**opts)), [])
            process.assert_not_called()
            row, = self.s.clients(for_close=True)
            self.assertEqual((row["session"], row["kind"], row["address"]), (name, "shell", "t3"))
            self.assertEqual(list(self.s.clients(for_close=True)), [])

    def test_shared_panes_use_one_optional_query_and_do_not_delay_later_badges(self):
        def client(line, *, for_close=False):
            return dict(pane="%8" if "first" in line else "%9", kind="codex", pid=9, started="4")
        with patch.object(self.s, "tmux_output", return_value=b"first a\nfirst b\nother c\n"), \
                patch.object(self.s, "client", client), \
                patch.object(self.s.time, "monotonic", side_effect=[1, 1.2, 1.9]), \
                patch.object(self.s, "describe_pane", side_effect=lambda r, n: r.update(threadTitle="Demo")) as read:
            rows = list(self.s.clients(describe=True))
            self.assertEqual(read.call_count, 1)
            self.assertEqual([r.get("threadTitle") for r in rows], ["Demo", "Demo", None])
            self.assertEqual(len(list(self.s.clients(identify=True))), 3)
            self.assertEqual(read.call_count, 1)

    def test_only_single_line_titles_from_the_verified_pane_are_metadata(self):
        name = "herdr-project--claude--abcdef123456"
        prefix = (name + " %7 44 ").encode()
        def describe(raw):
            row = dict(kind="claude", pane="%7", pid=44)
            with patch.object(self.s, "tmux_output", return_value=raw):
                self.s.describe_pane(row, name)
            return row
        self.assertEqual(describe(prefix + "✳ 检查进度\n".encode())["threadTitle"], "✳ 检查进度")
        for invalid in (b"", b"\x1b]52;c;bad\x07", b"two\nlines", b"\xff", b"x"*513,
                        "fake\u202etitle".encode(), self.s.socket.gethostname().encode()):
            self.assertNotIn("threadTitle", describe(prefix + invalid + b"\n"))
        for other in (b"other %7 44 ", prefix.replace(b"44", b"45"), prefix.replace(b"%7", b"%8")):
            self.assertNotIn("threadTitle", describe(other + b"Unrelated\n"))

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

    def test_parked_job_requires_unique_pane_worker_and_validated_live_identity(self):
        s = self.s
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            root = Path(folder)
            sessions = root / "sessions"
            sessions.mkdir()
            job = root / "jobs/abcdef12/state.json"
            job.parent.mkdir(parents=True)
            parent = root / "42"
            parent.mkdir()
            (parent / "environ").write_bytes(b"CLAUDE_CONFIG_DIR=" + os.fsencode(root) + b"\0")
            (parent / "exe").touch()
            (sessions / "42.json").write_text(json.dumps(dict(pid=42, procStart="55", cwd="/project",
                 kind="interactive", status="idle", parkedJobId="12345678")))
            worker = dict(kind="bg", cwd="/project", jobId="abcdef12", sessionId="live", name="Task A",
                          procStart="77", pid=81)
            state = dict(cwd="/project", daemonShort="abcdef12", sessionId="live", name="Task A", state="working")
            job.write_text(json.dumps(state))
            pane = stack.enter_context(patch.object(s, "tmux_output", return_value=b"%1 42 1 Task A\n"))
            stack.enter_context(patch.object(s, "process", return_value=(parent, "77", True)))
            path = sessions / "81.json"
            path.write_text(json.dumps(worker))
            def sample():
                return s.claude_snapshot(parent, "55", "%1")

            self.assertEqual(sample(), ("working", True))
            self.assertEqual(s.claude_snapshot(parent, "56", "%1"), (None, False))
            for diff in [dict(procStart="78"), dict(pid=88), dict(unwatched=True), dict(jobId="../wrong"),
                         dict(jobId="12345678"), dict(cwd="/other"), dict(sessionId="other")]:
                path.write_text(json.dumps({**worker, **diff}))
                self.assertEqual(sample(), (None, True), diff)
            path.write_text(json.dumps(worker))
            for lines in [b"%2 42 1 Task A\n", b"%1 41 1 Task A\n", b"%1 42 0 Task A\n",
                          b"%1 42 1 Task B\n", b"%1 42 1 Task A\n%2 49 1 Task A\n"]:
                pane.return_value = lines
                self.assertEqual(sample(), (None, True))
            pane.return_value = b"%1 42 1 Task A\n"
            job.write_text(json.dumps({**state, "state": "done"}))
            self.assertEqual(sample(), ("idle", True))
            # The title gains a star on completion. The daemon's worker and
            # job records retain their original names, even for a blocked turn.
            pane.return_value = "%1 42 1 \u2733 Task A\n".encode()
            for reported, expected in [("blocked", "blocked"), ("working", "working"), ("done", "idle")]:
                job.write_text(json.dumps({**state, "state": reported}))
                self.assertEqual(sample(), (expected, True))
            job.write_text(json.dumps({**state, "name": "\u2733 Task A"}))
            self.assertEqual(sample(), (None, True))
            job.write_text(json.dumps(state))
            for title in ("other Task A", "\u2733  Task A", "\u2733 \u2733 Task A", "Task A extra",
                          "\u2733 Task A\n%2 50 1 Task A", "Task A\n%2 50 1 \u2733 Task A"):
                pane.return_value = ("%1 42 1 " + title + "\n").encode()
                self.assertEqual(sample(), (None, True), title)
            pane.return_value = "%1 42 1 \u2733 Task A\n".encode()
            (sessions / "82.json").write_text(json.dumps({**worker, "pid": 82, "name": "\u2733 Task A"}))
            self.assertEqual(sample(), (None, True))
            pane.return_value = b"%1 42 1 Task A\n"
            (sessions / "82.json").write_text(json.dumps({**worker, "pid": 82}))
            self.assertEqual(sample(), (None, True))

    def test_busy_worker_beats_stale_completion_but_not_a_newer_end_or_real_prompt(self):
        def turn(worker, job=None):
            return self.s.ClaudeTurn().observe(worker, job)

        worker = {"status": "busy", "statusUpdatedAt": 1798233198890}
        job = {"state": "done", "lastTerminalAt": "2026-12-25T21:09:25.000Z",
               "updatedAt": "2026-12-25T21:13:25.000Z"}
        self.assertEqual(turn(worker, job), "working")
        self.assertEqual(turn(dict(worker, status="waiting_for_input"), job), "blocked")
        self.assertEqual(turn(dict(worker, status="error"), job), "error")
        self.assertEqual(turn(worker, {"state": "idle", "updatedAt": "2026-12-26T00:13:18.889+03:00"}),
                         "working")
        self.assertEqual(turn(worker, dict(job, lastTerminalAt="2026-12-25T21:13:18.890Z")), "idle")
        self.assertEqual(turn(worker, dict(job, lastTerminalAt="2026-12-25T21:13:19Z")), "idle")
        for invalid in (False, None, "1798233198890", -1):
            self.assertEqual(turn(dict(worker, statusUpdatedAt=invalid), job), "idle")
        for invalid in ("bad", "2026-12-25T21:09:25", 123):
            self.assertEqual(turn(worker, dict(job, lastTerminalAt=invalid)), "idle")
        for state in ("blocked", "error", "working"):
            self.assertEqual(turn(worker, dict(job, state=state)), state)
        self.assertEqual(turn({"status": "shell"}, {"state": "working"}), "working")
        self.assertEqual(turn({"status": "shell"}), "idle")
        self.assertEqual(turn({"status": "busy"}), "working")
        self.assertEqual(turn({"status": "waiting_for_input"}), "blocked")

    def test_suggested_reply_after_a_finished_turn_is_not_a_live_prompt(self):
        s = self.s
        stamp = "2026-12-26T12:00:00Z"
        updated = s.job_time_ms(stamp)
        job = dict(state="blocked", tempo="blocked", updatedAt=stamp, needs="Review next steps",
                   needsAsk={"id": "prompt-1", "text": "Review next steps"},
                   inFlight={"tasks": 0, "queued": 0, "kinds": [], "drainableMonitors": 0},
                   output={"result": "Finished"}, suggestedReply="Continue")
        worker = {"status": "idle", "statusUpdatedAt": updated + 55}
        turn = s.ClaudeTurn()
        self.assertEqual(turn.observe(worker, job), "idle")
        self.assertEqual(turn.observe(dict(worker, status="busy", statusUpdatedAt=updated + 500), job),
                         "working")
        self.assertEqual(turn.observe(dict(worker, statusUpdatedAt=updated + 900), job), "idle")

        for status in ("waiting_for_input", "blocked", "shell", "unknown"):
            self.assertEqual(turn.observe(dict(worker, status=status), job), "blocked")
        for age in (updated - 1, None, False):
            self.assertEqual(turn.observe(dict(worker, statusUpdatedAt=age), job), "blocked")
        for patch_data in (dict(updatedAt="invalid"), dict(needsAsk=None), dict(needs="New question"),
                           dict(output={}), dict(suggestedReply=""), dict(inFlight=None),
                           dict(inFlight={"tasks": 1, "queued": 0}), dict(inFlight={"tasks": 0, "queued": 1})):
            self.assertEqual(turn.observe(worker, dict(job, **patch_data)), "blocked")
        self.assertEqual(turn.observe(worker, dict(job, state="error")), "error")
        for kind in ("permission", "question", "auth"):
            tracker = s.ClaudeTracker()
            snapshot = tracker.turn.observe(worker, job), True
            prompt = "blocked:kind=" + kind
            self.assertEqual(tracker.reconcile(snapshot, "idle", [prompt], True), [prompt])
            self.assertEqual(tracker.reconcile(snapshot, prompt, [], True), [])
            self.assertEqual(tracker.reconcile(("working", True), prompt, ["working"], True), ["working"])

    def test_resumed_worker_with_a_cleared_request_beats_a_lingering_block(self):
        s = self.s
        tracker = s.ClaudeTracker()
        start = s.job_time_ms("2026-12-26T12:00:00Z")
        worker = dict(status="busy", statusUpdatedAt=start, promptedAt=start - 27)
        # The daemon updates its tempo and clears the question after the worker
        # starts, but can keep the old state for the whole of the next turn.
        active = dict(state="blocked", tempo="active", updatedAt="2026-12-26T12:00:00.063Z")

        def relay(session, job, previous, events=()):
            return tracker.reconcile((tracker.turn.observe(session, job), True), previous, events, True)

        self.assertEqual(relay(worker, active, "blocked", ["idle"]), ["working"])
        self.assertEqual(relay(worker, active, "working", ["blocked"]), [])
        prompt = "blocked:kind=permission"
        self.assertEqual(relay(worker, active, "working", [prompt]), [prompt])
        self.assertEqual(relay(worker, active, prompt), [])
        self.assertEqual(relay(worker, active, prompt, ["working"]), ["working"])
        finished = dict(worker, status="idle", statusUpdatedAt=start + 34101)
        end = dict(active, tempo="idle", updatedAt="2026-12-26T12:00:34.043Z")
        self.assertEqual(relay(finished, end, "working"), ["idle"])
        self.assertEqual(relay(finished, dict(end, state="done"), "idle"), [])

        for status in ("waiting_for_input", "blocked", "shell", "idle", "unknown"):
            self.assertEqual(tracker.turn.observe(dict(worker, status=status), active), "blocked")
        for change in (dict(needs="Confirm"), dict(needsAsk={"id": "ask-1"}), dict(tempo="blocked"),
                       dict(updatedAt="invalid"), dict(tempo=None)):
            self.assertEqual(tracker.turn.observe(worker, dict(active, **change)), "blocked")
        self.assertEqual(tracker.turn.observe(dict(worker, statusUpdatedAt=None), active), "blocked")
        self.assertEqual(tracker.turn.observe(worker, dict(active, state="error")), "error")

    def test_fast_turn_during_slow_job_refresh(self):
        track = self.s.ClaudeTracker()
        job = {"state": "done", "updatedAt": "2026-12-25T21:09:25.000Z"}
        worker = {"status": "shell"}
        state, events = "idle", []
        for second in range(40):
            if second == 1:
                worker.update(status="busy", statusUpdatedAt=1798233198890)
            if second == 31:
                job["state"] = "working"
            if second == 34:
                worker["status"] = "shell"
            if second == 36:
                job.update(state="done", updatedAt="2026-12-25T21:13:55.000Z")
            snapshot = track.turn.observe(worker, job), True
            for change in track.reconcile(snapshot, state, ["idle"], True):
                events.append((second, change))
                state = change
        self.assertEqual(events, [(1, "working"), (36, "idle")])

    def test_worker_finishes_before_daemon_sees_start(self):
        tracker = self.s.ClaudeTurn()
        busy = {"status": "busy", "statusUpdatedAt": 1798233198890, "sessionId": "one", "pid": 1}
        shell = dict(busy, status="shell", statusUpdatedAt=1798233200000)
        old = {"state": "done", "lastTerminalAt": "2026-12-25T21:09:25.000Z"}
        self.assertEqual(tracker.observe(busy, old), "working")
        self.assertEqual(tracker.observe(shell, old), "working")
        self.assertEqual(tracker.observe(shell, {"state": "working"}), "working")
        self.assertEqual(tracker.observe(shell, old), "working")
        self.assertEqual(tracker.observe(shell, dict(old, lastTerminalAt="2026-12-25T21:13:55Z")), "idle")
        self.assertEqual(tracker.observe(busy, old), "working")
        self.assertEqual(tracker.observe(dict(shell, sessionId="two"), old), "idle")

    def test_active_rewrite_of_previous_done_is_not_a_new_completion(self):
        s = self.s
        turn = s.ClaudeTurn()
        start = s.job_time_ms("2026-12-26T12:00:00Z")
        busy = dict(status="busy", statusUpdatedAt=start)
        active = dict(state="done", tempo="active", updatedAt="2026-12-26T12:00:00.073Z")
        self.assertEqual(turn.observe(busy, active), "working")
        self.assertEqual(turn.observe(dict(busy, status="shell", statusUpdatedAt=start + 500), active),
                         "working")
        self.assertEqual(turn.observe(busy, dict(active, lastTerminalAt=active["updatedAt"])), "idle")
        for patch_data in (dict(tempo="idle"), dict(tempo=None), dict(needs="Confirm"),
                           dict(needsAsk={"id": "ask-1"}), dict(updatedAt="bad")):
            self.assertEqual(turn.observe(busy, dict(active, **patch_data)), "idle")
        self.assertEqual(turn.observe(dict(busy, statusUpdatedAt=None), active), "idle")
        self.assertEqual(turn.observe(busy, active), "working")
        self.assertEqual(turn.observe(dict(busy, status="idle", statusUpdatedAt=start + 17993),
                                      dict(active, tempo="idle", updatedAt="2026-12-26T12:00:17.926Z")),
                         "idle")

    def test_background_shell_tasks_can_outlive_the_turn(self):
        tracker = self.s.ClaudeTurn()
        session = {"status": "busy", "statusUpdatedAt": 1798233198890}
        job = {"state": "working", "tempo": "idle", "updatedAt": "2026-12-25T21:18:50.320Z",
               "inFlight": {"tasks": 5, "queued": 0}}
        self.assertEqual(tracker.observe(session, job), "working")
        session.update(status="shell", statusUpdatedAt=1798233530389)
        self.assertEqual(tracker.observe(session, dict(job, tempo="active")), "working")
        self.assertEqual(tracker.observe(session, job), "idle")
        self.assertEqual(tracker.observe(session, dict(job, state="blocked")), "blocked")
        self.assertEqual(tracker.observe(dict(session, status="waiting_for_input"), job), "blocked")
        session.update(status="busy", statusUpdatedAt=1798233531390)
        self.assertEqual(tracker.observe(session, job), "working")
        session.update(status="shell", statusUpdatedAt=1798233532500)
        sequence = [tracker.observe(session, job),
                    tracker.observe(session, dict(job, tempo="active", updatedAt="2026-12-25T21:18:53Z")),
                    tracker.observe(session, dict(job, updatedAt="2026-12-25T21:18:54Z"))]
        self.assertEqual(sequence, ["working", "working", "idle"])

    def test_parked_frontend_never_reports_a_spurious_completion(self):
        track = self.s.ClaudeTracker().reconcile
        self.assertEqual(track(("working", True), "idle", ["idle"], True), ["working"])
        self.assertEqual(track(("working", True), "working", ["idle", "working"], True), [])
        self.assertEqual(track(("working", True), "working", ["idle", "working:progress=61"], True),
                         ["working:progress=61"])
        self.assertEqual(track((None, True), "working", ["idle"], True), [])
        self.assertEqual(track((None, False), "working", ["done"], True), [])
        for _ in range(60):
            self.assertEqual(track((None, True), "working", [], True), [])
        self.assertEqual(track(("blocked", True), "working", ["blocked:kind=permission"], True),
                         ["blocked:kind=permission"])
        self.assertEqual(track(("working", True), "blocked", [], True), ["working"])
        self.assertEqual(track(("idle", True), "working", [], True), ["idle"])
        self.assertEqual(track(("working", False), "idle", [], True), ["working"])
        self.assertEqual(track(("idle", False), "working", [], True), [])

    def test_session_reader_ignores_links_and_malformed_data(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "one.json"
            target.write_text('{"test": 1}')
            link = Path(folder) / "two.json"
            link.symlink_to(target)
            self.assertEqual(self.s.record(link), {})
            self.assertEqual(self.s.record(target, 2), {})
            target.write_text("[0]")
            self.assertEqual(self.s.record(target), {})

    def test_prompt_precedes_job_update_even_during_lookup_throttle(self):
        for kind in ("permission", "auth", "question"):
            tracker = self.s.ClaudeTracker()
            prompt = "blocked:kind=" + kind
            with patch.object(self.s, "claude_snapshot", return_value=("idle", True)) as sample:
                def update(at, state, events):
                    return tracker.update(None, "55", "%1", at, state, events, True)

                self.assertEqual(update(1, "idle", []), [])
                self.assertEqual(update(1.1, "idle", [prompt]), [prompt])
                self.assertEqual(update(3, prompt, []), [])
                sample.return_value = (None, True)
                self.assertEqual(update(4, prompt, []), [])
                sample.return_value = ("blocked", True)
                self.assertEqual(update(5, prompt, []), [])
                sample.return_value = ("working", True)
                self.assertEqual(update(6, prompt, []), ["working"])
                self.assertEqual(update(6.1, "working", [prompt]), [prompt])
                self.assertEqual(update(6.2, prompt, ["working"]), ["working"])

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
