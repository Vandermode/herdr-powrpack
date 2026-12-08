import importlib.util
import json
from pathlib import Path
import shlex
import unittest
from types import SimpleNamespace
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / "scripts/macos_agent_notifications.py"
spec = importlib.util.spec_from_file_location("mac_alerts", script)
alerts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alerts)


def record(state, pid=10, address="server/t2", turn=1):
    return dict(address=address, state="live", status=dict(state=state, app="codex"),
                labels=dict(where="LAFA"), created_ms=1234, pid=pid, turn=turn,
                foreground=dict(pid=55, name="codex"))


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.records = {}

    def step(self, frame):
        return [title for _, title in alerts.transitions(self.records, frame)]

    def status(self, state):
        return self.step(dict(method="event", params=dict(terminal="server/t2", type="status",
                              data=dict(status=dict(state=state, app="codex")))))

    def test_remote_turn_and_repeated_requests(self):
        self.assertEqual(self.step(dict(terminals=[record("working")])), [])
        self.assertEqual(self.status("blocked"), ["needs input"])
        self.assertEqual(self.status("blocked"), [])
        self.assertEqual(self.status("working"), [])
        self.assertEqual(self.status("blocked"), ["needs input"])
        self.assertEqual(self.status("working"), [])
        self.assertEqual(self.status("idle"), ["finished a turn"])
        self.assertEqual(self.status("done"), [])

    def test_startup_reconnect_and_replacement(self):
        def snapshot(rec):
            return self.step(dict(method="missed", params=dict(terminals=[rec])))
        self.assertEqual(snapshot(record("blocked")), [])
        self.assertEqual(self.status("working"), [])
        self.assertEqual(snapshot(record("blocked")), ["needs input"])
        self.assertEqual(snapshot(record("blocked")), [])
        self.assertEqual(self.status("working"), [])
        self.assertEqual(snapshot(record("idle", turn=2)), ["finished a turn"])
        self.assertEqual(self.status("done"), [])
        self.assertEqual(snapshot(record("blocked", pid=99)), [])

    def test_click_target_and_private_content(self):
        rec = record("blocked")
        rec["status"]["msg"] = "private prompt text"
        rec["labels"]["where"] = "LAFA's project\n"
        args = SimpleNamespace(notifier="/notifier", desktop="/Herdr App", hc="/hc")
        with patch.object(alerts.subprocess, "run") as run:
            run.return_value.returncode = 0
            alerts.post(args, rec, "needs input")
        cmd = run.call_args.args[0]
        self.assertNotIn("private prompt text", str(cmd))
        self.assertIn("server | LAFA's project ", cmd)
        words = shlex.split(cmd[cmd.index("-execute") + 1])
        self.assertEqual(words[-2], rec["address"])
        self.assertEqual(json.loads(words[-1]), alerts.identity(rec))
        with patch.object(alerts, "current", return_value=rec), patch.object(alerts.subprocess, "run") as focus:
            with patch.object(alerts.sys, "argv", words[words.index(str(script)):]):
                alerts.main()
                focus.assert_called_once_with(["/Herdr App", "do", "agent.focus", "--terminal", "server/t2"], check=True, timeout=8)
                rec["foreground"]["pid"] += 1
                alerts.main()
                self.assertEqual(focus.call_count, 1)


if __name__ == "__main__":
    unittest.main()
