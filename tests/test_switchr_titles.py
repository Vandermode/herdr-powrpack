import contextlib
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from test_switchr_homes import sandbox, switchr
from test_switchr_move import terminal


class AntigravityTitles(unittest.TestCase):
    key = "12345678-abcd-1234-abcd-123456789abc"
    other = "22345678-abcd-1234-abcd-123456789abc"
    job = ("agy", 111, 10, 42, 1, 2, 42)

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(sandbox())
        self.fds = self.root / "fd"
        self.fds.mkdir()
        stack.enter_context(patch.object(switchr, "_proc_path", side_effect=lambda pid, leaf: self.root / leaf))
        self.stat = stack.enter_context(patch.object(switchr, "_job", return_value=self.job))
        self.base = self.profile(None, "  Fix\nlayout\u202e  ")

    def profile(self, home, title):
        base = switchr.agy_home(home) / ".gemini/antigravity-cli"
        (base / "presence").mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(base / "conversation_summaries.db")) as db:
            db.execute("CREATE TABLE conversation_summaries(conversation_id, title, preview)")
            for key, text in [(self.key, title), (self.other, "Unrelated newer title")]:
                (base / "presence" / (key + ".lock")).touch()
                db.execute("INSERT INTO conversation_summaries VALUES(?,?,?)", (key, text, "private preview"))
            db.commit()
        return base

    def hold(self, base, key, fd="4"):
        (self.fds / fd).symlink_to(base / "presence" / (key + ".lock"))

    def test_which_returns_only_the_open_thread_title(self):
        self.hold(self.base, self.key)
        with patch.object(switchr, "_hc", side_effect=[
                {"terminals": [{"address": "t1", "agent": "antigravity"}]}, terminal(42, "agy")]), \
                patch.object(switchr, "account_of", return_value=("gemini", "main")):
            row = switchr.which()["t1"]
        self.assertEqual(row["threadTitle"], "Fix layout")
        self.assertNotIn("private preview", str(row))
        self.assertNotIn(self.key, str(row))

    def test_identical_ids_are_scoped_to_registered_profile(self):
        work = self.profile(switchr.add("gemini", "work")["home"], "Work title")
        self.hold(work, self.key)
        self.assertIsNone(switchr._agy_title(42, "main"))
        self.assertEqual(switchr._agy_title(42, "work"), "Work title")
        self.assertIsNone(switchr._agy_title(42, "missing"))

    def test_stale_or_multiple_locks_are_not_a_match(self):
        self.assertIsNone(switchr._agy_title(42, "main"))
        self.hold(self.base, self.key)
        self.hold(self.base, self.other, "5")
        self.assertIsNone(switchr._agy_title(42, "main"))

    def test_switch_or_exit_during_lookup_drops_result(self):
        self.hold(self.base, self.key)
        with patch.object(switchr, "_agy_lock", side_effect=[self.key, self.other]):
            self.assertIsNone(switchr._agy_title(42, "main"))
        self.stat.side_effect = [self.job, ("agy", 112, *self.job[2:]), FileNotFoundError()]
        self.assertIsNone(switchr._agy_title(42, "main"))
        self.assertIsNone(switchr._agy_title(42, "main"))

    def test_missing_or_unreadable_index_is_optional(self):
        self.hold(self.base, self.key)
        index = self.base / "conversation_summaries.db"
        index.write_bytes(b"unknown format")
        self.assertIsNone(switchr._agy_title(42, "main"))
        index.unlink()
        self.assertIsNone(switchr._agy_title(42, "main"))
        self.assertFalse(index.exists())
