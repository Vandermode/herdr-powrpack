import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_switchr_homes import sandbox, switchr


def fake_jwt(claims):
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'none'})}.{part(claims)}.sig"



class AccountTests(unittest.TestCase):
    def setUp(self):
        self.herdr = tempfile.TemporaryDirectory()
        patcher = patch.dict(os.environ, {"HERDR_APP_HOME": self.herdr.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.herdr.cleanup)

    def test_add_refuses_bad_and_taken_names(self):
        with sandbox():
            for bad in ("", "Work", "-x", "a b", "x" * 25, "../x", "a/b"):
                with self.assertRaises(switchr.SwitchrError, msg=bad):
                    switchr.add("claude", bad)
            with self.assertRaises(switchr.SwitchrError):
                switchr.add("claude", "main")  # taken by the main account
            with self.assertRaises(switchr.SwitchrError):
                switchr.add("unsupported", "ok")
            entry = switchr.add("claude", "work")
            self.assertTrue(entry["pending"])
            self.assertTrue(Path(entry["home"]).is_dir())
            with self.assertRaises(switchr.SwitchrError):
                switchr.add("claude", "work")
            switchr.add("codex", "work")  # same name under another kind is fine

    def test_confirm_refuses_duplicate_identity(self):
        with sandbox():
            switchr.add("codex", "one")
            switchr.add("codex", "two")
            ids = {}
            with patch.object(switchr, "identity", side_effect=lambda kind, home: ids.get(str(home))):
                main_key = "None"
                ids[main_key] = {"email": "m@x", "org": "o"}
                ids[switchr.account("codex", "one")["home"]] = {"email": "m@x", "org": "o"}
                home_one = Path(switchr.account("codex", "one")["home"])
                with self.assertRaises(switchr.SwitchrError):  # same as main
                    switchr.confirm("codex", "one")
                self.assertIsNone(switchr.account("codex", "one"))
                self.assertFalse(home_one.exists())
                # not logged in
                with self.assertRaises(switchr.SwitchrError):
                    switchr.confirm("codex", "two")
                self.assertIsNone(switchr.account("codex", "two"))
            switchr.add("codex", "a")
            switchr.add("codex", "b")
            ha, hb = (switchr.account("codex", n)["home"] for n in "ab")
            ids = {"None": {"email": "m@x", "org": "o"},
                   ha: {"email": "a@x", "org": "o"}, hb: {"email": "a@x", "org": "o"}}
            with patch.object(switchr, "identity", side_effect=lambda kind, home: ids.get(str(home))):
                self.assertFalse(switchr.confirm("codex", "a").get("pending"))
                with self.assertRaises(switchr.SwitchrError):  # same as account a
                    switchr.confirm("codex", "b")
                self.assertIsNone(switchr.account("codex", "b"))
                listed = json.loads((Path(os.environ["HERDR_APP_HOME"]) / "programs.json").read_text())["programs"]
                self.assertIn("switchr-codex-a", listed)
                self.assertNotIn("switchr-codex-b", listed)

    def test_remove_refuses_main(self):
        with sandbox():
            with self.assertRaises(switchr.SwitchrError):
                switchr.remove("claude", "main")

    def test_remove_refuses_while_running(self):
        with sandbox():
            entry = switchr.add("claude", "work")
            with patch.object(switchr, "running_homes", return_value={entry["home"]: [123]}):
                with self.assertRaises(switchr.SwitchrError):
                    switchr.remove("claude", "work")
                with self.assertRaises(switchr.SwitchrError):
                    switchr.rename("claude", "work", "other")
            self.assertTrue(Path(entry["home"]).is_dir())
            with patch.object(switchr, "running_homes", return_value={}):
                switchr.remove("claude", "work")
            self.assertFalse(Path(entry["home"]).exists())
            self.assertIsNone(switchr.account("claude", "work"))

    def test_remove_does_not_delete_what_main_links_to(self):
        with sandbox() as root:
            main = root / "home" / ".claude"
            (main / "skills").mkdir(parents=True)
            (main / "skills" / "keep.md").write_text("x")
            entry = switchr.add("claude", "work")
            self.assertTrue((Path(entry["home"]) / "skills").is_symlink())
            with patch.object(switchr, "running_homes", return_value={}):
                switchr.remove("claude", "work")
            self.assertTrue((main / "skills" / "keep.md").exists())

    def test_rename_main_changes_label_only(self):
        with sandbox() as root:
            main = root / "home" / ".claude"
            main.mkdir()
            switchr.rename("claude", "main", "personal")
            self.assertEqual(switchr.load_registry()["main"]["claude"], "personal")
            self.assertTrue(switchr.account("claude", "personal")["main"])
            self.assertIsNone(switchr.account("claude", "main"))
            self.assertEqual(os.listdir(main), [])
            self.assertEqual(switchr.load_registry()["main"]["codex"], "main")
            with self.assertRaises(switchr.SwitchrError):
                switchr.rename("claude", "personal", "bad name")

    def test_rename_extra_moves_folder(self):
        with sandbox():
            entry = switchr.add("claude", "old")
            (Path(entry["home"]) / "marker").write_text("1")
            with patch.object(switchr, "running_homes", return_value={}):
                new = switchr.rename("claude", "old", "fresh")
                self.assertEqual(new["name"], "fresh")
                self.assertFalse(Path(entry["home"]).exists())
                self.assertEqual((Path(new["home"]) / "marker").read_text(), "1")
                switchr.add("claude", "other")
                with self.assertRaises(switchr.SwitchrError):
                    switchr.rename("claude", "fresh", "other")
            self.assertIsNone(switchr.account("claude", "old"))

    def test_sync_programs_owns_only_its_keys(self):
        with sandbox():
            path = Path(os.environ["HERDR_APP_HOME"]) / "programs.json"
            path.write_text(json.dumps({"programs": {
                "lazygit": {"name": "lazygit", "run": ["lazygit"]},
                "switchr-claude-old": {"name": "x", "run": ["x"]}}, "other": 1}))
            confirmed = switchr.add("claude", "work")
            switchr.add("codex", "pend")  # pending: not listed
            reg = switchr.load_registry()
            for e in reg["accounts"]:
                if e["name"] == "work":
                    e.pop("pending")
            switchr.save_registry(reg)
            switchr.sync_programs()
            data = json.loads(path.read_text())
            self.assertEqual(data["other"], 1)
            self.assertEqual(set(data["programs"]), {"lazygit", "agy", "switchr-gemini--default", "switchr-remote-gemini",
                                                    "switchr-remote-claude", "switchr-remote-codex",
                                                    "switchr-claude-work"})
            self.assertEqual(data["programs"]["switchr-claude-work"], {
                "name": "Claude \u00b7 work",
                "run": [str(Path(switchr.__file__).resolve()), "run", "claude", "work"]})
            self.assertEqual(data["programs"]["lazygit"]["run"], ["lazygit"])

    def confirmed(self, kind, *names):
        for name in names:
            switchr.add(kind, name)
        reg = switchr.load_registry()
        for entry in reg["accounts"]:
            entry.pop("pending", None)
        switchr.save_registry(reg)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux Codex app servers")
    def test_shared_launch_keeps_both_accounts_on_their_own_live_servers(self):
        import contextlib
        import socket

        with sandbox() as d, contextlib.ExitStack() as stack:
            main = d / "home/.codex"
            client = main / "packages/app-server-daemon/releases/test/bin/codex"
            client.parent.mkdir(mode=0o700, parents=True)
            client.touch(mode=0o700)
            (main / "packages/app-server-daemon/current").symlink_to("releases/test")
            settings = d / "home/.config/herdr-switchr/codex-launch.json"
            settings.parent.mkdir(parents=True, mode=0o700)
            settings.write_text('{"version":1,"mode":"shared"}')
            settings.chmod(0o600)
            self.confirmed("codex", "secondary")
            other = Path(switchr.account("codex", "secondary")["home"])
            for i, root in enumerate([main, other]):
                (root / "auth.json").write_text('{"auth_mode":"chatgpt"}')
                (root / "auth.json").chmod(0o600)
                ctl = root / "app-server-control"
                ctl.mkdir(mode=0o700)
                sock = stack.enter_context(socket.socket(socket.AF_UNIX))
                addr = d / f"s{i}"
                sock.bind(str(addr))
                addr.chmod(0o600)
                sock.listen()
                (ctl / "app-server-control.sock").symlink_to(addr)
            switchr.sync_programs()
            table = json.loads((d / "herdr/programs.json").read_bytes())["programs"]
            self.assertEqual(table["codex"]["run"], switchr.CODEX_DEFAULT_RUN)
            self.assertEqual(table["switchr-codex-secondary"]["run"][-3:], ["run", "codex", "secondary"])
            with patch.dict(os.environ, SWITCHR_REMOTE="1", CODEX_HOME="/wrong", OPENAI_API_KEY="untrusted"), \
                    patch.object(switchr.subprocess, "run") as start:
                uid = "12345678-1234-1234-1234-123456789abc"
                for account, root in [("main", main), ("secondary", other)]:
                    for extra in ([], ["resume", uid]):
                        argv, env, label = switchr.prepare_agent("codex", account, extra)
                        self.assertEqual(argv, [str(client), "--remote", "unix://", *extra])
                        self.assertEqual(env["CODEX_HOME"], str(root))
                        self.assertNotIn("OPENAI_API_KEY", env)
                        self.assertEqual(label, account)
                start.assert_not_called()
                # A locally pinned picker can replace only the interactive
                # client. The service and both private sockets stay official.
                enhanced = d / "home/.local/share/codex-shared-resume"
                enhanced.mkdir(mode=0o700, parents=True)
                (enhanced / "1.2.3").mkdir(mode=0o700)
                folder = enhanced / "1.2.3/bin"
                folder.mkdir(mode=0o700)
                tui = folder / "codex"
                tui.write_bytes(b"fixture")
                tui.chmod(0o700)
                profiles = folder / "resume-profiles.json"
                profiles.touch(mode=0o600)
                pin = settings.with_name("codex-resume.json")
                pin.write_text(json.dumps(dict(version=1, release="1.2.3",
                                               sha256=hashlib.sha256(tui.read_bytes()).hexdigest())))
                pin.chmod(0o600)
                versioned = client.parents[2] / "1.2.3-test/bin/codex"
                with patch.object(switchr, "managed_codex", return_value=versioned):
                    for who in ("main", "secondary"):
                        argv, _, _ = switchr.prepare_agent("codex", who, [])
                        self.assertEqual(argv, [str(tui), "--remote", "unix://"])
                    settings.write_text('{"version":1,"mode":"standalone"}')
                    args = ["resume", uid]
                    argv, _, _ = switchr.prepare_agent("codex", "main", args, shared_main=True)
                    self.assertEqual(argv, [str(tui), "--remote", "unix://", *args])
                    with self.assertRaises(switchr.SwitchrError):
                        switchr.prepare_agent("codex", "secondary", args, shared_main=True)
                    settings.write_text('{"version":1,"mode":"shared"}')
                    self.assertEqual(switchr.codex_resume_client(versioned, other.parent / "third"), versioned)
                    with patch.object(sys, "stderr"):
                        self.assertEqual(switchr.codex_resume_client(client, main), client)
                        profiles.chmod(0o644)
                        self.assertEqual(switchr.codex_resume_client(versioned, main), versioned)
                        profiles.chmod(0o600)
                        tui.write_bytes(b"modified")
                        self.assertEqual(switchr.codex_resume_client(versioned, main), versioned)
                pin.unlink()
                direct, _, _ = switchr.prepare_agent("codex", "main", ["--no-daemon"])
                self.assertIn("--no-daemon", direct)
                with self.assertRaises(switchr.SwitchrError):
                    switchr.prepare_agent("codex", "main", ["--remote", "unix:///wrong"])
                with patch.object(switchr, "validate_profile", return_value=({}, ("service", 999))):
                    with self.assertRaises(switchr.SwitchrError):
                        switchr.prepare_agent("codex", "secondary", [])
                # A stale socket must not cause the launcher to fall back to
                # a standalone writer or silently switch to the other profile.
                sock.close()
                with self.assertRaisesRegex(switchr.SwitchrError, "private socket"):
                    switchr.prepare_agent("codex", "secondary", [])
                self.assertEqual(start.call_args.args[0], [str(client), "app-server", "daemon", "start"])
                self.assertEqual(start.call_args.kwargs["env"]["CODEX_HOME"], str(other))
                endpoint = other / "app-server-control/app-server-control.sock"
                endpoint.unlink()
                endpoint.symlink_to(d / "s0")
                with self.assertRaisesRegex(switchr.SwitchrError, "same server"):
                    switchr.prepare_agent("codex", "secondary", [])
                start.assert_called_once()
            settings.chmod(0o644)
            with self.assertRaises(switchr.SwitchrError):
                switchr.shared_codex_enabled()

    def test_default_takes_over_the_plain_menu_entry(self):
        script = str(Path(switchr.__file__).resolve())
        with sandbox():
            path = Path(os.environ["HERDR_APP_HOME"]) / "programs.json"
            path.write_text(json.dumps({"programs": {"claude": {"tile": "#000"}}}))
            self.confirmed("claude", "work")
            self.confirmed("codex", "spare")
            switchr.set_default("claude", "work")
            switchr.set_default("codex", "spare")
            programs = json.loads(path.read_text())["programs"]
            self.assertEqual(programs["claude"], {"tile": "#000", "run": [script, "run", "claude", "work"]})
            self.assertEqual(programs["codex"]["run"], [script, "run", "codex", "spare"])
            self.assertIn("switchr-claude-main", programs)
            self.assertNotIn("switchr-claude-work", programs)
            self.assertEqual([r["name"] for r in switchr.list_accounts(with_usage=False) if r["default"]],
                             ["work", "spare", "main"])
            switchr.set_default("claude", "main")
            programs = json.loads(path.read_text())["programs"]
            self.assertEqual(programs["claude"], {"tile": "#000"})
            self.assertIn("switchr-claude-work", programs)
            self.assertNotIn("switchr-claude-main", programs)

    def test_default_follows_rename_and_falls_back_on_remove(self):
        with sandbox():
            self.confirmed("claude", "work")
            switchr.set_default("claude", "work")
            with patch.object(switchr, "running_homes", return_value={}):
                switchr.rename("claude", "work", "job")
                self.assertEqual(switchr.default_name("claude"), "job")
                switchr.remove("claude", "job")
            self.assertEqual(switchr.default_name("claude"), "main")

    def test_default_leaves_a_run_it_does_not_own(self):
        with sandbox():
            path = Path(os.environ["HERDR_APP_HOME"]) / "programs.json"
            path.write_text(json.dumps({"programs": {"claude": {"run": ["my-claude"]}}}))
            self.confirmed("claude", "work")
            with self.assertRaises(switchr.SwitchrError):
                switchr.set_default("claude", "work")
            self.assertEqual(switchr.default_name("claude"), "main")
            self.assertEqual(json.loads(path.read_text())["programs"]["claude"], {"run": ["my-claude"]})

    def test_color_is_kept_renamed_and_dropped_with_the_account(self):
        with sandbox():
            self.confirmed("claude", "work")
            switchr.set_color("claude", "work", "green")
            switchr.set_color("claude", "main", "blue")
            rows = {r["name"]: r["color"] for r in switchr.list_accounts(with_usage=False)
                    if r["kind"] == "claude"}
            self.assertEqual(rows, {"main": "blue", "work": "green"})
            with patch.object(switchr, "running_homes", return_value={}):
                switchr.rename("claude", "work", "job")
                switchr.rename("claude", "main", "home")
                self.assertEqual(switchr.color_of("claude", "job"), "green")
                self.assertEqual(switchr.color_of("claude", "home"), "blue")
                switchr.remove("claude", "job")
            self.assertEqual(switchr.load_registry()["colors"]["claude"], {"home": "blue"})
            switchr.set_color("claude", "home", None)
            self.assertIsNone(switchr.color_of("claude", "home"))

    def test_color_refuses_an_unknown_colour_or_account(self):
        with sandbox():
            with self.assertRaises(switchr.SwitchrError):
                switchr.set_color("claude", "main", "pink")
            with self.assertRaises(switchr.SwitchrError):
                switchr.set_color("claude", "ghost", "red")

    def test_default_must_be_logged_in(self):
        with sandbox():
            switchr.add("claude", "pend")
            with self.assertRaises(switchr.SwitchrError):
                switchr.set_default("claude", "pend")

    def test_sync_programs_creates_missing_file(self):
        with sandbox():
            switchr.sync_programs()
            programs = json.loads((Path(os.environ["HERDR_APP_HOME"]) / "programs.json").read_text())["programs"]
            self.assertEqual(programs["switchr-gemini--default"]["run"],
                             [str(Path(switchr.__file__).resolve()), "run", "gemini", "main"])
            self.assertEqual(programs["switchr-remote-gemini"]["run"], ["herdr-switchr", "run-default", "gemini"])
            self.assertEqual(programs["agy"], {"name": "Antigravity CLI", "run": ["agy"]})

    def test_guard_refuses_main_inside_main_and_outside_data(self):
        with sandbox() as root:
            (root / "home" / ".claude").mkdir()
            (root / "home" / ".codex").mkdir()
            for kind, bad in (("claude", root / "home" / ".claude"),
                              ("claude", root / "home" / ".claude" / "sub"),
                              ("codex", root / "home" / ".codex"),
                              ("claude", root / "elsewhere"),
                              ("claude", root / "data" / "switchr"),
                              ("claude", root / "data" / "switchr" / "claude"),
                              ("codex", root / "data" / "switchr" / "codex"),
                              ("claude", root / "data" / "switchr" / "codex" / "work"),
                              ("claude", root / "data" / "switchr" / "claude" / "Bad Name"),
                              ("claude", root / "data" / "switchr" / "claude" / "work" / "sub"),
                              ("claude", root / "data" / "switchr" / "gemini" / "work"),
                              ("claude", root / "data")):
                with self.assertRaises(switchr.SwitchrError, msg=str(bad)):
                    switchr.prepare_home(kind, bad)
            self.assertEqual(sorted(os.listdir(root / "home" / ".claude")), [])
            # a registry entry pointing at main must not be removed or renamed
            switchr.save_registry({"main": {"claude": "main", "codex": "main"}, "accounts": [
                {"kind": "claude", "name": "evil", "home": str(root / "home" / ".claude")}]})
            with patch.object(switchr, "running_homes", return_value={}):
                with self.assertRaises(switchr.SwitchrError):
                    switchr.remove("claude", "evil")
                with self.assertRaises(switchr.SwitchrError):
                    switchr.rename("claude", "evil", "fine")
            self.assertTrue((root / "home" / ".claude").is_dir())

    def test_remove_never_wipes_the_kind_folder(self):
        """A registry entry whose home is the folder of every account of a kind."""
        with sandbox() as root:
            switchr.add("claude", "work")
            kind_dir = root / "data" / "switchr" / "claude"
            reg = switchr.load_registry()
            reg["accounts"].append({"kind": "claude", "name": "evil", "home": str(kind_dir)})
            switchr.save_registry(reg)
            with patch.object(switchr, "running_homes", return_value={}):
                with self.assertRaises(switchr.SwitchrError):
                    switchr.remove("claude", "evil")
            self.assertTrue((kind_dir / "work").is_dir())


class IdentityTests(unittest.TestCase):
    def test_codex_identity_from_id_token(self):
        with sandbox() as root:
            home = root / "data" / "switchr" / "codex" / "w"
            home.mkdir(parents=True)
            (home / "auth.json").write_text(json.dumps({"tokens": {
                "id_token": fake_jwt({"email": "a@b.c"}), "account_id": "acct-1"}}))
            self.assertEqual(switchr.identity("codex", home), {"email": "a@b.c", "org": "acct-1"})
            (home / "auth.json").write_text("{}")
            self.assertIsNone(switchr.identity("codex", home))
            (home / "auth.json").unlink()
            self.assertIsNone(switchr.identity("codex", home))

    def test_codex_main_identity_reads_main_folder(self):
        with sandbox() as root:
            (root / "home" / ".codex").mkdir()
            (root / "home" / ".codex" / "auth.json").write_text(json.dumps({"tokens": {
                "id_token": fake_jwt({"email": "m@x"}), "account_id": "o"}}))
            self.assertEqual(switchr.identity("codex", None), {"email": "m@x", "org": "o"})

    def test_claude_identity_uses_home_env_and_logged_in(self):
        with sandbox() as root:
            home = root / "data" / "switchr" / "claude" / "w"
            seen = []

            def fake(h):
                seen.append(h)
                return {"loggedIn": True, "email": "a@b.c", "orgId": "org-1",
                        "authMethod": "claude.ai", "apiProvider": "firstParty"}
            with patch.object(switchr, "_claude_auth_status", fake):
                self.assertEqual(switchr.identity("claude", home), {"email": "a@b.c", "org": "org-1"})
                self.assertEqual(seen, [home])
            with patch.object(switchr, "_claude_auth_status", lambda h: {"loggedIn": False}):
                self.assertIsNone(switchr.identity("claude", home))
            with patch.object(switchr, "_claude_auth_status", lambda h: None):
                self.assertIsNone(switchr.identity("claude", home))


class RunningTests(unittest.TestCase):
    def test_running_homes_finds_a_process_with_the_variable(self):
        with sandbox() as root:
            home = str(root / "data" / "switchr" / "claude" / "w")
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                    env={**os.environ, "CLAUDE_CONFIG_DIR": home})
            try:
                found = switchr.running_homes()
                self.assertIn(proc.pid, found.get(home, []))
            finally:
                proc.kill()
                proc.wait()
            self.assertNotIn(proc.pid, switchr.running_homes().get(home, []))


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.herdr = tempfile.TemporaryDirectory()
        patcher = patch.dict(os.environ, {"HERDR_APP_HOME": self.herdr.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.herdr.cleanup)

    def test_login_adds_runs_agent_login_in_home_then_confirms(self):
        with sandbox():
            calls = []

            def fake_run(argv, env=None, **kw):
                calls.append((argv, env))
                return subprocess.CompletedProcess(argv, 0)
            with patch.object(switchr.subprocess, "run", fake_run), \
                    patch.object(switchr, "identity", return_value={"email": "a@b", "org": "o"}) as ident:
                ident.side_effect = lambda kind, home: None if home is None else {"email": "a@b", "org": "o"}
                message = switchr.login("claude", "work")
            argv, env = calls[0]
            self.assertEqual(argv, ["claude", "auth", "login"])
            self.assertEqual(env["CLAUDE_CONFIG_DIR"], switchr.account("claude", "work")["home"])
            self.assertFalse(switchr.account("claude", "work").get("pending"))
            self.assertIn("work", message)
            self.assertIn("a@b", message)

    def test_login_refuses_an_account_already_logged_in(self):
        with sandbox():
            switchr.add("claude", "bonus")
            reg = switchr.load_registry()
            reg["accounts"][0].pop("pending")
            switchr.save_registry(reg)
            with patch.object(switchr.subprocess, "run") as run:
                with self.assertRaises(switchr.SwitchrError) as raised:
                    switchr.login("claude", "bonus")
            run.assert_not_called()
            self.assertEqual(str(raised.exception),
                             "bonus is already logged in; remove it first to log in again.")
            self.assertIsNotNone(switchr.account("claude", "bonus"))

    def test_login_reports_the_identity_confirm_saw(self):
        """A second identity lookup that comes back empty must not crash login."""
        with sandbox():
            answers = iter([{"email": "a@b", "org": "o"}, None])  # extra, then main

            def ident(kind, home):
                return next(answers, None)
            with patch.object(switchr.subprocess, "run",
                              return_value=subprocess.CompletedProcess([], 0)), \
                    patch.object(switchr, "identity", side_effect=ident):
                message = switchr.login("claude", "work")
            self.assertIn("a@b", message)

    def test_login_refuses_main(self):
        with sandbox():
            with self.assertRaises(switchr.SwitchrError):
                switchr.login("codex", "main")


if __name__ == "__main__":
    unittest.main()
