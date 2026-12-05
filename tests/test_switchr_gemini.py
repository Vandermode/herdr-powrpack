import json
import os
import shlex
import unittest
from pathlib import Path
from unittest.mock import patch

from test_switchr_homes import sandbox, switchr
from test_switchr_move import terminal


class GeminiAccounts(unittest.TestCase):
    def test_new_profile_persists_google_auth_and_only_inherits_ansi_palette(self):
        with sandbox():
            main = switchr.main_home("gemini")
            main.mkdir()
            (main / "settings.json").write_text('{"ui":{"theme":"ANSI Light"},"hooks":{"example":[]}}')
            home = Path(switchr.add("gemini", "work")["home"])
            settings = home / ".gemini/settings.json"
            self.assertEqual(json.loads(settings.read_text()), {
                "security": {"auth": {"selectedType": "oauth-personal", "enforcedType": "oauth-personal"}},
                "ui": {"theme": "ANSI Light"}})
            settings.write_text('{"ui":{"theme":"Default Light"}}')
            switchr.prepare_home("gemini", home)
            self.assertEqual(settings.read_text(), '{"ui":{"theme":"Default Light"}}')
            (main / "settings.json").write_text('{"ui":{"theme":"/tmp/custom-theme.json"}}')
            fresh = Path(switchr.add("gemini", "other")["home"]) / ".gemini/settings.json"
            self.assertNotIn("ui", json.loads(fresh.read_text()))

    def test_incomplete_google_identity_keeps_pending_login_and_cached_credentials(self):
        with sandbox():
            home = Path(switchr.add("gemini", "work")["home"])
            config = home / ".gemini"
            creds = config / "oauth_creds.json"
            creds.write_text('{"refresh_token":"test-only"}')
            with self.assertRaisesRegex(switchr.SwitchrError, "Finish login"):
                switchr.confirm("gemini", "work")
            self.assertTrue(switchr.account("gemini", "work")["pending"])
            self.assertTrue(creds.is_file())
            (config / "google_accounts.json").write_text('{"active":"work@example.test"}')
            with patch.object(switchr.subprocess, "run") as cli:
                cli.return_value.returncode = 1
                with self.assertRaisesRegex(switchr.SwitchrError, "exited with status 1"):
                    switchr.login("gemini", "work")
                self.assertTrue(switchr.account("gemini", "work")["pending"])
                cli.return_value.returncode = 0
                self.assertIn("work@example.test", switchr.login("gemini", "work"))
                self.assertEqual(cli.call_args.args[0], ["gemini"])
            self.assertFalse(switchr.account("gemini", "work").get("pending"))

    def test_remote_dashboard_lists_all_three_without_polling_providers(self):
        with sandbox(), patch.dict(os.environ, {"SWITCHR_REMOTE": "1"}), \
                patch.object(switchr, "identity", return_value={"email": "test@example.test"}), \
                patch.object(switchr, "_http", side_effect=AssertionError("remote quota request")):
            rows = switchr.list_accounts()
            self.assertEqual([(r["kind"], r["usage"]["state"]) for r in rows],
                             [(k, "signed-in") for k in ("claude", "codex", "gemini")])

    def test_remote_codex_login_and_run(self):
        with sandbox(), patch.dict(os.environ, {"SWITCHR_REMOTE": "1"}):
            entry = switchr.add("codex", "work")
            with patch.object(switchr.subprocess, "run") as proc, \
                    patch.object(switchr, "confirm", return_value={"email": "test@example.test"}):
                switchr.login("codex", "work")
                flags = switchr.codex_profile_flags(switchr.CODEX_ENDPOINTS)
                self.assertEqual(proc.call_args.args[0], ["codex", *flags, "login", "--device-auth"])
                self.assertEqual(proc.call_args.kwargs["env"]["CODEX_HOME"], entry["home"])
            with patch.object(switchr.os, "execvpe") as launch:
                switchr.run("codex", "work", [])
                self.assertEqual(launch.call_args.args[1], ["codex", *flags, "--no-daemon"])
                self.assertEqual(launch.call_args.args[2]["CODEX_HOME"], entry["home"])

    def test_server_lists_only_its_gemini_accounts_and_leaves_desktop_menu_alone(self):
        with sandbox() as root, patch.dict(os.environ, {"SWITCHR_REMOTE": "1"}):
            switchr.add("gemini", "work")
            rows = switchr.list_accounts(with_usage=False, kind_filter="gemini")
            self.assertEqual([(row["kind"], row["name"]) for row in rows], [("gemini", "main"), ("gemini", "work")])
            switchr.sync_programs()
            self.assertFalse((root / "herdr/programs.json").exists())
            with patch.object(switchr, "run") as launch:
                switchr.main(["run-default", "gemini", "--", "--version"])
                launch.assert_called_once_with("gemini", "main", ["--version"])

    def test_qualified_pid_is_never_looked_up_on_this_machine(self):
        with patch.object(switchr, "_hc") as hc:
            self.assertFalse(switchr.move("server/t1", "work")["ok"])
            hc.assert_not_called()
            hc.return_value = {"terminals": [{"address": "server/t1", "agent": "gemini"},
                                             {"address": "t2", "agent": "claude-code"}]}
            self.assertEqual(switchr.which("gemini"), {})
            hc.assert_called_once_with(["ls"])

    def test_two_accounts_keep_credentials_private_and_share_sessions(self):
        with sandbox() as root:
            main = switchr.main_home("gemini")
            main.mkdir()
            (main / "oauth_creds.json").write_text('{"refresh_token":"fixture"}')
            (main / "google_accounts.json").write_text('{"active":"main@example.test"}')
            entry = switchr.add("gemini", "work")
            config = Path(entry["home"]) / ".gemini"
            self.assertFalse((config / "tmp").is_symlink())
            shared = switchr.gemini.chats_for(config, main, Path.cwd())
            self.assertEqual((switchr.gemini.project_dir(config, Path.cwd()) / "chats").resolve(), shared)
            self.assertNotEqual((config / "tmp").resolve(), main / "tmp")
            self.assertFalse((config / "oauth_creds.json").exists())
            self.assertFalse((config / "google_accounts.json").exists())
            (config / "google_accounts.json").write_text('{"active":"work@example.test"}')
            self.assertIsNone(switchr.identity("gemini", entry["home"]))
            (config / "oauth_creds.json").write_text('{"refresh_token":"fixture"}')
            switchr.confirm("gemini", "work")
            self.assertEqual(switchr.usage("gemini", "work")["state"], "signed-in")
            switchr.set_default("gemini", "work")
            menu = json.loads((root / "herdr/programs.json").read_text())["programs"]
            self.assertEqual(menu["switchr-gemini--default"]["run"][1:], ["run", "gemini", "work"])
            self.assertNotIn("gemini", menu)
            self.assertIn("switchr-gemini-main", menu)
            with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": "/elsewhere"}):
                env = switchr.account_environment("gemini", entry)
                self.assertEqual(env["GEMINI_CLI_HOME"], entry["home"])
                self.assertEqual(env["GOOGLE_APPLICATION_CREDENTIALS"], "")
                self.assertEqual(env["GEMINI_FORCE_FILE_STORAGE"], "true")
            switchr.rename("gemini", "work", "office")
            switchr.remove("gemini", "office")
            self.assertTrue((main / "tmp").is_dir())
            self.assertEqual(switchr.identity("gemini", None)["email"], "main@example.test")

    def test_existing_registry_and_duplicate_login(self):
        with sandbox():
            switchr.save_registry({"main": {"claude": "personal", "codex": "main"}, "accounts": []})
            self.assertEqual(switchr.default_name("gemini"), "main")
            switchr.add("gemini", "work")
            with patch.object(switchr, "identity", return_value={"email": "same@example.test", "org": None}):
                with self.assertRaisesRegex(switchr.SwitchrError, "already"):
                    switchr.confirm("gemini", "work")
            self.assertIsNone(switchr.account("gemini", "work"))
            self.assertEqual(switchr.default_name("claude"), "personal")

    def test_move_uses_active_session_and_drops_original_prompt(self):
        sid = "01234567-89ab-4cde-8fab-0123456789ab"
        calls = []
        source = terminal(10, "gemini", ["gemini", "-m", "sample", "-i", "old prompt"])
        infos = iter([source, source,
                      terminal(11, "bash"), terminal(12, "gemini")])

        def fake_hc(args):
            calls.append(args)
            if args[0] == "get":
                info = next(infos)
                info["foreground"]["cwd"] = str(Path.cwd())
                return info
            return {}

        with sandbox(), patch.object(switchr, "_hc", side_effect=fake_hc), \
                patch.object(switchr, "account", return_value={"name": "work"}), \
                patch.object(switchr, "identity", return_value={"email": "fixture@example.invalid"}), \
                patch.object(switchr, "_gemini_record", return_value=sid), \
                patch.object(switchr, "require_gemini_hooks"), \
                patch.object(switchr, "process_start", return_value="123"), \
                patch.object(switchr.gemini, "saved", return_value=True), \
                patch.object(switchr, "account_of", side_effect=lambda pid, kind: (kind, "main" if pid == 10 else "work")):
            self.assertTrue(switchr.move("t1", "work")["ok"])
        self.assertEqual(shlex.split(calls[-2][2])[1:], ["run", "gemini", "work", "--", "-m", "sample", "--resume", sid])
