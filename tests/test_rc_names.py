import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_switchr_homes import sandbox, switchr  # noqa: F401  (sets up imports)
import rc_names


class NameTests(unittest.TestCase):
    def test_a_named_tab_carries_its_space(self):
        self.assertEqual(rc_names.herdr_name("exe / daily assistant"), "exe · daily assistant")

    def test_a_generic_tab_gives_way_to_the_space(self):
        for where in ("znajdek / 1", "videmi / terminal", "reef:ptf / reef:ptf"):
            self.assertEqual(rc_names.herdr_name(where), where.split(" / ")[0], where)

    def test_nothing_to_go_on(self):
        self.assertIsNone(rc_names.herdr_name(None))
        self.assertIsNone(rc_names.herdr_name(""))


class HookTests(unittest.TestCase):
    def run_hook(self, event, where="powr / switchr: konta", env=None):
        out = io.StringIO()
        self.pending = Path(tempfile.mkdtemp())
        with patch.object(rc_names.switchr, "_hc", return_value={"labels": {"where": where}}), \
                patch.object(rc_names, "PENDING", self.pending):
            rc_names.hook(io.StringIO(json.dumps(event)), out, env if env is not None else {"HC_TERMINAL_ID": "t1"})
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_a_new_session_is_named_after_its_tab(self):
        self.assertEqual(self.run_hook({"source": "startup"}),
                         {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "sessionTitle": "powr · switchr: konta"}})

    def test_the_name_waits_for_the_watch_before_the_first_message(self):
        session = "18e2a68c-c1a5-4cca-84d1-c1c96ce55035"
        self.run_hook({"source": "startup", "session_id": session})
        self.assertEqual((self.pending / session).read_text(), "powr · switchr: konta")
        titles = rc_names.Titles()
        with patch.object(rc_names, "PENDING", self.pending), sandbox():
            self.assertEqual(titles.of(session), "powr · switchr: konta")

    def test_a_name_given_at_start_is_left_alone(self):
        self.assertIsNone(self.run_hook({"source": "startup", "session_title": "reef:SUW-02"}))

    def test_resume_and_compact_are_left_alone(self):
        for source in ("resume", "compact", "clear"):
            self.assertIsNone(self.run_hook({"source": source}), source)

    def test_outside_herdr_nothing_happens(self):
        self.assertIsNone(self.run_hook({"source": "startup"}, env={}))


class TitlesTests(unittest.TestCase):
    def test_reads_only_what_was_appended_and_the_last_rename_wins(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "s.jsonl"
            path.write_text(json.dumps({"type": "custom-title", "customTitle": "A"}) + "\n")
            titles = rc_names.Titles()
            self.assertEqual(titles.read(path), "A")
            with open(path, "a") as handle:
                handle.write(json.dumps({"type": "user", "text": '"custom-title"'}) + "\n")
                handle.write(json.dumps({"type": "custom-title", "customTitle": "exe"}) + "\n")
                handle.write('{"type": "custom-title", "customTitle": "half')  # still being written
            self.assertEqual(titles.read(path), "exe")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.remote = {"cse_B": "Losowe nazwy"}

    def fake_remote(self, cse, token):
        self.calls.append(("GET", cse))
        return self.remote[cse]

    def fake_set(self, cse, token, title):
        self.calls.append(("PUT", cse, title))
        self.remote[cse] = title

    def run_sync(self, root, done, wait, title="exe", token="t", now=100):
        sessions = root / "home" / ".claude" / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / "7.json").write_text(json.dumps(
            {"pid": 7, "sessionId": "S", "bridgeSessionId": "session_B"}))
        titles = rc_names.Titles()
        with patch.object(rc_names, "_alive", return_value=True), \
                patch.object(titles, "of", return_value=title), \
                patch.object(rc_names, "token_for", return_value=token), \
                patch.object(rc_names, "remote_title", self.fake_remote), \
                patch.object(rc_names, "set_remote_title", self.fake_set):
            return rc_names.sync_once(titles, done, wait, now=now)

    def test_a_rename_reaches_claude_ai_once(self):
        with sandbox() as root:
            done, wait = {}, {}
            self.assertEqual(self.run_sync(root, done, wait), [("exe", "cse_B")])
            self.assertEqual(self.remote["cse_B"], "exe")
            self.calls.clear()
            self.assertEqual(self.run_sync(root, done, wait), [])
            self.assertEqual(self.calls, [])  # nothing asked again while the name stands

    def test_a_title_claude_put_back_is_corrected_on_the_next_check(self):
        with sandbox() as root:
            done, wait = {}, {}
            self.run_sync(root, done, wait)
            self.remote["cse_B"] = "Losowe nazwy"  # the session sent its own title again
            self.assertEqual(self.run_sync(root, done, wait, now=100 + rc_names.RECHECK),
                             [("exe", "cse_B")])

    def test_an_unnamed_session_keeps_claudes_own_title(self):
        with sandbox() as root:
            self.assertEqual(self.run_sync(root, {}, {}, title=None), [])
            self.assertEqual(self.calls, [])

    def test_no_login_waits_a_minute(self):
        with sandbox() as root:
            wait = {}
            self.run_sync(root, {}, wait, token=None)
            self.assertEqual(wait, {(7, "session_B"): 100 + rc_names.RETRY})


if __name__ == "__main__":
    unittest.main()
