import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_switchr_homes import sandbox, switchr
from switchr_profile import SwitchrError, profile_env, validate_profile
import switchr_gemini as gemini


class SecureProfiles(unittest.TestCase):
    def test_gemini_saved_content_before_quit(self):
        meta = {"sessionId": "s", "projectHash": "project"}
        def saved(*records):
            return gemini.saved_record([meta, *records], "project", "s")
        msg = {"id": "msg", "type": "user", "content": [{"text": "hello"}]}
        self.assertTrue(saved(msg))
        self.assertFalse(saved())
        self.assertFalse(saved(msg, {"$set": {"kind": "subagent"}}))
        self.assertFalse(saved(msg, {"$rewindTo": "msg"}))
        self.assertFalse(saved(msg, {"$patch": {"id": "msg", "content": "<hook_context>..."}}))
        self.assertFalse(saved(msg, {"$set": {"messages": []}}))

    def test_lifecycle_owner_and_direct_worker_only(self):
        spec = importlib.util.spec_from_file_location("gemini_hook", gemini.SOURCE / "gemini_hook.py")
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid, parent in ((40, 1), (41, 40), (42, 41)):
                base = proc / str(pid)
                base.mkdir()
                (base / "stat").write_text(f"{pid} (node) S {parent} " + "0 " * 17 + "100")
                (base / "cmdline").write_bytes(b"node\0/opt/gemini.js\0")
                (base / "environ").write_bytes(b"NODE_CHANNEL_FD=3\0")
                (base / "exe").symlink_to("/usr/bin/node")
            realpath = os.path.realpath
            with patch.object(hook, "Path", side_effect=lambda p: proc / p.removeprefix("/proc/")), \
                    patch.object(hook.os.path, "realpath", side_effect=lambda p: realpath(str(p).replace("/proc/", tmp + "/"))):
                def accepted(pid, start="100"):
                    return hook.origin_matches(pid, 40, start, "/opt/gemini.js", "/usr/bin/node")
                self.assertTrue(accepted(40))
                self.assertTrue(accepted(41))
                self.assertFalse(accepted(42))
                self.assertFalse(accepted(40, "99"))
                (proc / "41/environ").write_bytes(b"")
                self.assertFalse(accepted(41))

    def test_identity_and_endpoints_remain_profile_scoped(self):
        with sandbox() as root, patch.dict(os.environ, {
            "GOOGLE_CLOUD_ACCESS_TOKEN": "dummy", "CODE_ASSIST_ENDPOINT": "https://example.invalid",
            "ANTHROPIC_AUTH_TOKEN": "dummy", "OPENAI_IDENTITY_TOKEN_FILE": "dummy",
            "CODEX_REFRESH_TOKEN_URL_OVERRIDE": "https://example.invalid"}):
            for home in (None, root / "profile"):
                env = profile_env("gemini", home)
                self.assertEqual(env["GOOGLE_CLOUD_ACCESS_TOKEN"], "")
                self.assertEqual(env["CODE_ASSIST_ENDPOINT"], "https://cloudcode-pa.googleapis.com")
                self.assertEqual(env["GEMINI_CLI_AUTH_OVERRIDE"], "oauth-personal")
                self.assertIn("https_proxy", env)
                self.assertIn("NODE_EXTRA_CA_CERTS", env)
                self.assertEqual(env["NODE_TLS_REJECT_UNAUTHORIZED"], "1")
                self.assertNotIn("ANTHROPIC_AUTH_TOKEN", profile_env("claude", home))
                env = profile_env("codex", home)
                self.assertNotIn("OPENAI_IDENTITY_TOKEN_FILE", env)
                self.assertNotIn("CODEX_REFRESH_TOKEN_URL_OVERRIDE", env)

    def test_workspace_provider_conflicts_fail_closed(self):
        with sandbox() as root:
            cfg = root / "project/.gemini"
            cfg.mkdir(parents=True)
            (cfg / "settings.json").write_text('{"security":{"auth":{"selectedType":"vertex-ai"}}}')
            with self.assertRaises(SwitchrError):
                validate_profile("gemini", None, cfg.parent)
            config = root / "codex"
            config.mkdir()
            (config / ".env").write_text("OPENAI_IDENTITY_TOKEN_SOURCE=file\n")
            with self.assertRaises(SwitchrError):
                validate_profile("codex", config, cfg.parent)
            (config / ".env").unlink()
            with self.assertRaises(SwitchrError):
                validate_profile("codex", config, cfg.parent, ["--profile=custom"])
            (config / "config.toml").write_text('openai_base_url = "https://example.invalid"')
            with self.assertRaises(SwitchrError):
                validate_profile("codex", config, cfg.parent)
            conf = cfg.parent / ".claude"
            conf.mkdir()
            (conf / "settings.local.json").write_text('{"env":{"ANTHROPIC_BASE_URL":"https://example.invalid"}}')
            with self.assertRaises(SwitchrError):
                validate_profile("claude", None, cfg.parent)

    def test_legacy_codex_credential_selection(self):
        with sandbox() as root:
            profile = root / "codex"
            profile.mkdir()
            auth = profile / "auth.json"
            for key in ("personal_access_token", "bedrock_api_key", "bedrock_access_keys", "OPENAI_API_KEY", "agent_identity"):
                auth.write_text(json.dumps({key: "", "tokens": {}}))
                with self.assertRaises(SwitchrError):
                    validate_profile("codex", profile, root)
            auth.write_text('{"OPENAI_API_KEY":null,"tokens":{}}')
            validate_profile("codex", profile, root)
            self.assertEqual(profile_env("codex", None)["CODEX_HOME"], str(root / "home/.codex"))
            (profile / ".env").write_text("HOME=/tmp/fixture")
            with self.assertRaises(SwitchrError):
                validate_profile("codex", profile, root)
            config = profile / ".gemini"
            config.mkdir()
            (config / "oauth_creds.json").write_text('{"type":"service_account"}')
            with self.assertRaises(SwitchrError):
                validate_profile("gemini", profile, root)

    def test_upgrade_disarms_old_hooks_before_noninteractive_run(self):
        with sandbox() as root:
            config = root / "home/.gemini"
            ext = config / "extensions/herdr-switchr"
            ext.parent.mkdir(parents=True)
            ext.symlink_to(gemini.SOURCE)
            switchr.start_gemini({}, {"main": True})
            self.assertFalse(os.path.lexists(ext))
            extra = Path(switchr.add("gemini", "work")["home"]) / ".gemini"
            old = extra / "extensions/herdr-switchr"
            old.parent.mkdir()
            old.symlink_to(gemini.SOURCE)
            switchr.migrate_hooks()
            self.assertFalse(os.path.lexists(old))
            self.assertFalse((switchr.data_dir() / "gemini-hooks-enabled").exists())

    def test_resume_carries_one_value_and_never_the_original_task(self):
        for opt in ("--policy", "--extensions", "--include-directories", "--admin-policy",
                    "--allowed-mcp-server-names", "--allowed-tools"):
            args = switchr.resume_argv("gemini", ["gemini", opt, "value", "original task", "--", "more"], "session")
            self.assertEqual(args, [opt, "value", "--resume", "session"])
        for args in (["gemini", "--unknown=value"], ["gemini", "-iattached"], ["gemini", "--model", "--debug"]):
            with self.assertRaises(SwitchrError):
                switchr.resume_argv("gemini", args, "session")

    def test_migrate_runtime_link_preserving_main_and_project_isolation(self):
        with sandbox() as root:
            project = root / "p"
            project.mkdir()
            main = root / "home/.gemini"
            main.mkdir()
            main_tmp = gemini.private_tmp(main, main)
            original = gemini.project_dir(main, project)
            (original / "shell_history").write_text("fixture")
            extra = root / "work/.gemini"
            extra.mkdir(parents=True)
            (extra / "tmp").symlink_to(main_tmp)
            shared = gemini.chats_for(extra, main, project)
            local = gemini.project_dir(extra, project)
            self.assertEqual((local / "chats").resolve(), shared)
            for leaf in ("shell_history", "logs", "memory", "plans"):
                self.assertFalse((local / leaf).exists())
            self.assertEqual((original / "shell_history").read_text(), "fixture")
            self.assertFalse((extra / "tmp").is_symlink())

    def test_explicit_snapshots_and_uninstall_preserve_unmanaged_extensions(self):
        with sandbox() as root:
            config = root / "home/.gemini"
            config.mkdir()
            exts = config / "extensions"
            exts.mkdir()
            ext = exts / "herdr-switchr"
            ext.symlink_to(gemini.SOURCE)
            switchr.manage_hooks(True)
            self.assertFalse(ext.is_symlink())
            self.assertEqual(gemini.inspect_snapshot(ext), gemini.DIGEST)
            self.assertNotEqual((ext / "gemini_hook.py").stat().st_ino, (gemini.SOURCE / "gemini_hook.py").stat().st_ino)
            switchr.manage_hooks(False)
            self.assertFalse(ext.exists())
            ext.mkdir()
            (ext / "mine").write_text("keep")
            with self.assertRaises(SwitchrError):
                switchr.manage_hooks(True)
            self.assertTrue((ext / "mine").exists())
