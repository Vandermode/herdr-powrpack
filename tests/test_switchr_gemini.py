import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_switchr_homes import sandbox, switchr
from test_switchr_move import terminal


class GeminiAccounts(unittest.TestCase):
    def credential(self, home, email):
        path = switchr.agy_token_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"auth_method": "consumer", "id_token_email": email,
                                    "token": {"refresh_token": "fixture"}}))
        path.chmod(0o600)
        return path

    def test_both_starts_use_agy_and_gemini_model(self):
        with sandbox(), patch.object(switchr.os, "execvpe") as launch:
            for command in (["run", "gemini", "main"], ["run-default", "gemini"]):
                switchr.main(command)
                binary, argv, env = launch.call_args.args
                self.assertEqual((binary, argv), ("agy", ["agy", "--model", "gemini-4-neon-low"]))
                self.assertEqual(env["SWITCHR_AGY_PROFILE"], str(Path.home()))
            switchr.run("gemini", "main", ["--model", "explicit-model"])
            self.assertEqual(launch.call_args.args[1], ["agy", "--model", "explicit-model"])

    def test_incomplete_login_retries_in_same_isolated_profile(self):
        with sandbox():
            home = Path(switchr.add("gemini", "work")["home"])
            with self.assertRaisesRegex(switchr.SwitchrError, "Finish login"):
                switchr.confirm("gemini", "work")
            with patch.object(switchr.subprocess, "run") as cli:
                cli.return_value.returncode = 1
                with self.assertRaisesRegex(switchr.SwitchrError, "exited with status 1"):
                    switchr.login("gemini", "work")
                self.assertTrue(switchr.account("gemini", "work")["pending"])
                def finish(*args, **kwargs):
                    self.credential(home, "work@example.test")
                    return type("Finished", (), {"returncode": 0})()
                cli.side_effect = finish
                self.assertIn("work@example.test", switchr.login("gemini", "work"))
                self.assertEqual(cli.call_args.args[0], ["agy", "acp", "--login"])
                self.assertEqual(cli.call_args.kwargs["env"]["HOME"], str(switchr.agy_home(home)))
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

    def test_existing_aliases_and_defaults_use_private_antigravity_logins(self):
        with sandbox() as root:
            self.credential(None, "main@example.test")
            entry = switchr.add("gemini", "work")
            other = switchr.add("gemini", "another")
            legacy = Path(entry["home"]) / ".gemini"
            legacy.mkdir()
            (legacy / "google_accounts.json").write_text('{"active":"legacy@example.test"}')
            self.assertIsNone(switchr.identity("gemini", entry["home"]))
            self.credential(entry["home"], "work@example.test")
            switchr.confirm("gemini", "work")
            self.assertIsNone(switchr.identity("gemini", other["home"]))
            self.assertEqual(switchr.usage("gemini", "work")["state"], "signed-in")
            switchr.set_default("gemini", "work")
            with patch.object(switchr.os, "execvpe") as launch:
                switchr.main(["run-default", "gemini"])
                self.assertEqual(launch.call_args.args[2]["HOME"], str(switchr.agy_home(entry["home"])))
            menu = json.loads((root / "herdr/programs.json").read_text())["programs"]
            self.assertEqual(menu["switchr-gemini--default"]["run"][1:], ["run", "gemini", "work"])
            self.assertEqual(menu["switchr-remote-gemini"]["name"], "Gemini · Switchr (Antigravity)")
            switchr.rename("gemini", "work", "office")
            self.assertEqual(switchr.usage("gemini", "office")["state"], "signed-in")
            switchr.remove("gemini", "office")
            self.assertEqual(switchr.identity("gemini", None)["email"], "main@example.test")

    def test_login_status_and_provider_guards(self):
        with sandbox(), patch.dict(os.environ, {"AGY_ADC_AUTH": "true", "AGY_LLM_GATEWAY_URL": "outside",
                                               "GEMINI_API_KEY": "example", "ANTIGRAVITY_APP_DATA_DIR": "/elsewhere"}):
            self.assertEqual(switchr.usage("gemini", "main")["state"], "unknown")
            entry = switchr.add("gemini", "work")
            env = switchr.account_environment("gemini", entry)
            for key in ("AGY_ADC_AUTH", "AGY_LLM_GATEWAY_URL", "GEMINI_API_KEY", "ANTIGRAVITY_APP_DATA_DIR"):
                self.assertNotIn(key, env)
            token = self.credential(entry["home"], "old@example.test")
            data = json.loads(token.read_text())
            data["token"] = {"access_token": "fixture", "expiry": "2000-01-01T00:00:00Z"}
            token.write_text(json.dumps(data))
            self.assertIsNone(switchr.identity("gemini", entry["home"]))
            (token.parent / "settings.json").write_text('{"modelProvider":"gemini"}')
            with self.assertRaisesRegex(switchr.SwitchrError, "modelProvider"):
                switchr.run("gemini", "work", [])

    def test_legacy_process_still_prevents_removing_its_alias(self):
        import subprocess
        import sys
        with sandbox():
            entry = switchr.add("gemini", "work")
            with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                                  env={**os.environ, "GEMINI_CLI_HOME": entry["home"]}) as proc:
                try:
                    with self.assertRaisesRegex(switchr.SwitchrError, "in use"):
                        switchr.remove("gemini", "work")
                finally:
                    proc.terminate()
            self.assertTrue(Path(entry["home"]).is_dir())

    def test_legacy_default_cannot_launch_a_rejected_duplicate(self):
        from types import SimpleNamespace
        with sandbox():
            self.credential(None, "main@example.test")
            extra = switchr.add("gemini", "old")
            reg = switchr.load_registry()
            reg["accounts"][0].pop("pending")
            reg["default"]["gemini"] = "old"
            switchr.save_registry(reg)
            def authorize(*args, **kwargs):
                self.credential(extra["home"], "main@example.test")
                return SimpleNamespace(returncode=0)
            with patch.object(switchr.subprocess, "run", side_effect=authorize), patch.object(switchr.os, "execvpe") as launch:
                with self.assertRaises(switchr.DuplicateAntigravityLogin):
                    switchr.run("gemini", "old", [])
                self.assertTrue(switchr.account("gemini", "old")["pending"])
                self.assertEqual(switchr.default_name("gemini"), "old")
                launch.assert_not_called()
            def different(argv, **kwargs):
                self.assertEqual(argv[0], "agy")
                self.credential(extra["home"], "different@example.test")
                return SimpleNamespace(returncode=0)
            with patch.object(switchr.subprocess, "run", side_effect=different):
                switchr.login("gemini", "old")
            self.assertFalse(switchr.account("gemini", "old").get("pending"))

    def test_existing_registry_and_duplicate_login(self):
        with sandbox():
            switchr.save_registry({"main": {"claude": "personal", "codex": "main"}, "accounts": []})
            self.assertEqual(switchr.default_name("gemini"), "main")
            switchr.add("gemini", "work")
            with patch.object(switchr, "identity", return_value={"email": "same@example.test", "org": None}):
                with self.assertRaisesRegex(switchr.SwitchrError, "already"):
                    switchr.confirm("gemini", "work")
            self.assertTrue(switchr.account("gemini", "work")["pending"])
            self.assertEqual(switchr.default_name("claude"), "personal")

    def test_move_leaves_private_antigravity_conversations_running(self):
        with patch.object(switchr, "_hc", return_value=terminal(10, "agy")) as hc:
            self.assertIn("open the other account", switchr.move("t1", "work")["message"])
            hc.assert_called_once_with(["get", "t1"])
        self.assertIsNone(switchr.agent_kind({"argv": ["gemini"]}))
