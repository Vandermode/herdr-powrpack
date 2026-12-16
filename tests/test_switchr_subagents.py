import fcntl
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid
from unittest.mock import patch

import switchr_subagents as trees


class TreeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.folder = self.home / "thread-writer-locks"
        self.folder.mkdir()
        self.pid = os.getpid()
        self.state = sqlite3.connect(self.home / "state_5.sqlite")
        self.addCleanup(self.state.close)
        self.state.executescript("""
            CREATE TABLE threads (id TEXT PRIMARY KEY, source TEXT, agent_path TEXT,
                agent_nickname TEXT, archived INTEGER, created_at_ms INTEGER, updated_at_ms INTEGER);
            CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT, status TEXT);
        """)
        self.history = sqlite3.connect(self.home / "thread_history_1.sqlite")
        self.addCleanup(self.history.close)
        self.history.execute("CREATE TABLE thread_turns (thread_id TEXT, status TEXT, rollout_ordinal INTEGER)")
        self.root = self.thread()

    def thread(self, parent=None, name="fab", state="inProgress", locked=True, updated=None):
        key = str(uuid.uuid4())
        if locked:
            handle = (self.folder / (key + ".lock")).open("wb")
            self.addCleanup(handle.close)
            fcntl.flock(handle, fcntl.LOCK_EX)
        self.state.execute("INSERT INTO threads VALUES (?,?,?,?,0,?,?)",
                           (key, "subagent" if parent else "cli", "/root/" + name if parent else None, "Ada",
                            self.state.total_changes, updated))
        if parent:
            self.state.execute("INSERT INTO thread_spawn_edges VALUES (?,?,'open')", (parent, key))
        self.history.execute("INSERT INTO thread_turns VALUES (?,?,1)", (key, state))
        return key

    def read(self):
        self.state.commit()
        self.history.commit()
        return trees.snapshot(self.home, {self.pid})

    @unittest.skipUnless(Path("/proc/locks").exists(), "Linux writer locks")
    def test_real_writer_locks_and_latest_status(self):
        first = self.thread(self.root)
        self.thread(first, "nested", state="completed", locked=False)
        self.thread(self.root, "doe", state="failed")
        self.thread(self.root, "apps", locked=False)
        self.history.execute("INSERT INTO thread_turns VALUES (?,'interrupted',2)", (first,))
        data = self.read()[self.pid]
        self.assertEqual([(v["depth"], v["name"], v["status"]) for v in data["rows"]],
                         [(1, "apps", "unknown"), (1, "doe", "error"), (1, "fab", "stopped"),
                          (2, "nested", "done")])
        self.assertNotIn(self.root, repr(data))
        self.assertNotIn(first, repr(data))
        self.assertEqual(trees.snapshot(self.home, {self.pid + 1}), {})

    def test_working_first_then_latest_update_within_each_group(self):
        a = self.thread(self.root, "older", updated=50)
        b = self.thread(self.root, "newer", updated=30)
        self.thread(self.root, "finished", state="completed", updated=90)
        self.thread(self.root, "failed", state="failed", updated=60)
        self.thread(self.root, "unverified", locked=False, updated=80)
        with patch.object(trees, "_writers", return_value={self.root: self.pid, a: self.pid, b: self.pid}):
            before = self.read()[self.pid]
            self.assertEqual([r["name"] for r in before["rows"]],
                             ["older", "newer", "finished", "unverified", "failed"])
            self.state.execute("UPDATE threads SET updated_at_ms=100 WHERE id=?", (b,))
            self.assertEqual([r["name"] for r in self.read()[self.pid]["rows"]][:2], ["newer", "older"])
            self.history.execute("INSERT INTO thread_turns VALUES (?,'completed',2)", (b,))
            after = self.read()[self.pid]
            self.assertEqual(before["key"], after["key"])
            self.assertEqual([(r["name"], r["status"]) for r in after["rows"][:3]],
                             [("older", "working"), ("newer", "done"), ("finished", "done")])

    def test_priority_before_limit_excludes_closed_turns(self):
        active = self.thread(self.root, "active", updated=1)
        closed = self.thread(self.root, "closed", updated=20)
        self.state.execute("UPDATE thread_spawn_edges SET status='closed' WHERE child_thread_id=?", (closed,))
        self.thread(self.root, "recent", state="completed", updated=30)
        owners = {key: self.pid for key in [self.root, active, closed]}
        with patch.object(trees, "_writers", return_value=owners), patch.object(trees, "MAX_ROWS", 2):
            self.assertEqual([r["name"] for r in self.read()[self.pid]["rows"]], ["active", "recent"])

    def test_sibling_order_keeps_subtrees_together_and_handles_timestamp_ties(self):
        parent = self.thread(self.root, "parent", state="completed", updated=50)
        self.thread(self.root, "sibling", state="completed", updated=50)
        child = self.thread(parent, "working", updated=10)
        self.thread(parent, "done", state="completed", updated=80)
        with patch.object(trees, "_writers", return_value={self.root: self.pid, child: self.pid}):
            rows = self.read()[self.pid]["rows"]
            self.assertEqual([(r["name"], r["depth"]) for r in rows],
                             [("sibling", 1), ("parent", 1), ("working", 2), ("done", 2)])
            self.assertEqual(self.read()[self.pid]["rows"], rows)

    def test_multiple_parents_are_never_matched_by_name(self):
        active = self.thread(self.root, "fab")
        other = self.thread()
        foreign = self.thread(other, "fab")
        self.thread(self.root, "stale")
        owners = {self.root: self.pid, active: self.pid, other: 555, foreign: 555}
        with patch.object(trees, "_writers", return_value=owners):
            result = self.read()[self.pid]
            self.assertEqual([v["status"] for v in result["rows"]], ["working", "unknown"])
            owners[other] = self.pid
            self.assertEqual(self.read(), {})

    def test_swapped_writer_fails_closed(self):
        agent = self.thread(self.root)
        with patch.object(trees, "_writers", side_effect=[{self.root: self.pid, agent: self.pid}, {}]):
            self.assertEqual(self.read(), {})

    def test_resumed_desktop_root_has_four_active_and_four_completed_children(self):
        owners = {self.root: self.pid}
        for i in range(4):
            self.thread(self.root, f"past-{i}", state="completed", locked=False)
            owners[self.thread(self.root, f"current-{i}")] = self.pid
        review = self.thread()
        owners[review] = self.pid
        self.state.execute("ALTER TABLE threads ADD COLUMN thread_source TEXT")
        self.state.execute("ALTER TABLE threads ADD COLUMN attached_thread_parent_id TEXT")
        self.state.execute("UPDATE threads SET source='vscode', thread_source='user' WHERE id=?", (self.root,))
        self.state.execute("UPDATE threads SET thread_source='guardian_review' WHERE id=?", (review,))
        with patch.object(trees, "_writers", return_value=owners):
            rows = self.read()[self.pid]["rows"]
            self.assertEqual([r["status"] for r in rows], ["working"] * 4 + ["done"] * 4)
            self.state.execute("UPDATE threads SET attached_thread_parent_id=? WHERE id=?", (review, self.root))
            self.assertEqual(self.read(), {})
            self.state.execute("UPDATE threads SET attached_thread_parent_id=NULL, archived=1 WHERE id=?", (self.root,))
            self.assertEqual(self.read(), {})

    def test_legacy_resumed_root_still_requires_unique_ownership_and_no_spawn_parent(self):
        child = self.thread(self.root)
        other = self.thread()
        self.state.execute("UPDATE threads SET source='vscode' WHERE id=?", (self.root,))
        owners = {self.root: self.pid, child: self.pid}
        with patch.object(trees, "_writers", return_value=owners):
            self.assertEqual(self.read()[self.pid]["rows"][0]["status"], "working")
            owners[other] = self.pid
            self.assertEqual(self.read(), {})
            del owners[other]
            self.state.execute("INSERT INTO thread_spawn_edges VALUES (?,?,'open')", (other, self.root))
            self.assertEqual(self.read(), {})

    def test_subagent_without_its_root_lock_is_never_promoted(self):
        child = self.thread(self.root)
        nested = self.thread(child)
        self.state.execute("ALTER TABLE threads ADD COLUMN thread_source TEXT")
        self.state.execute("UPDATE threads SET thread_source='user', source='vscode' WHERE id=?", (child,))
        with patch.object(trees, "_writers", return_value={child: self.pid, nested: self.pid}):
            self.assertEqual(self.read(), {})

    def test_closed_cycle_and_historical_turns_do_not_count_as_running(self):
        child = self.thread(self.root, "one\nline")
        self.state.execute("UPDATE thread_spawn_edges SET status='closed'")
        self.state.execute("INSERT INTO thread_spawn_edges VALUES (?,?,'open')", (child, child))
        with patch.object(trees, "_writers", return_value={self.root: self.pid, child: self.pid}):
            rows = self.read()[self.pid]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["name"], rows[0]["status"]), ("oneline", "closed"))

    def test_unsupported_schema_and_missing_files_do_not_break_badges(self):
        self.thread(self.root)
        with patch.object(trees, "_writers", return_value={self.root: self.pid}):
            self.state.execute("DROP TABLE thread_spawn_edges")
            self.assertEqual(self.read(), {})
            self.assertEqual(trees.snapshot(self.home / "missing", {self.pid}), {})
            self.assertFalse((self.home / "missing").exists())

    def test_different_writer_and_orphan_are_not_added(self):
        child = self.thread(self.root)
        self.thread(str(uuid.uuid4()), "unrelated")
        with patch.object(trees, "_writers", return_value={self.root: self.pid, child: self.pid + 1}):
            self.assertEqual(self.read(), {})

    @unittest.skipUnless(Path("/proc/locks").exists(), "Linux writer locks")
    def test_explicit_resume_keeps_roots_on_one_server_separate(self):
        other = self.thread()
        first = self.thread(self.root, "first")
        self.thread(other, "second")
        inactive = self.thread(locked=False)
        archived = self.thread()
        self.state.execute("UPDATE threads SET archived=1 WHERE id=?", (archived,))
        self.state.commit()
        self.history.commit()
        found = trees.resumed(self.home, {self.root, other, first, inactive, archived})
        self.assertEqual(set(found), {self.root, other})
        self.assertEqual([r["name"] for r in found[self.root][1]["rows"]], ["first"])
        self.assertEqual([r["name"] for r in found[other][1]["rows"]], ["second"])
        self.assertNotEqual(found[self.root][1]["key"], found[other][1]["key"])

    def test_resume_without_history_and_racing_writer(self):
        self.state.commit()
        self.history.close()
        (self.home / "thread_history_1.sqlite").unlink()
        owner = {self.root: self.pid}
        with patch.object(trees, "_writers", return_value=owner):
            self.assertEqual(trees.resumed(self.home, {self.root}), {self.root: (self.pid, None)})
        with patch.object(trees, "_writers", side_effect=[owner, {self.root: self.pid + 1}]):
            self.assertEqual(trees.resumed(self.home, {self.root}), {})
