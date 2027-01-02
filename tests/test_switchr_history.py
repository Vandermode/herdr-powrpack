import unittest
from pathlib import Path
from unittest.mock import patch

import switchr_history as index


class HistoryTest(unittest.TestCase):
    def test_export_only_interactive_session_summaries(self):
        item = dict(id="12345678-1234-1234-1234-123456789012", cwd="/project", source="cli",
                    name="Example\x1b title", updatedAt=4, preview="unrelated content", turns=[{}])
        self.assertEqual(index._summary(item), dict(id=item["id"], folder="/project", updated=4,
                                                   title="Example title"))
        for changed in [dict(archived=True), dict(ephemeral=True), dict(source="exec"),
                        dict(attachedToThreadId=item["id"]), dict(id="--flag"), dict(cwd="relative")]:
            self.assertIsNone(index._summary({**item, **changed}))

    def test_merge_by_id_preserves_different_threads_with_the_same_title(self):
        def fixtures(_cli, profile):
            rows = {uid: dict(id=uid, title="same", updated=i)
                    for i, uid in enumerate(["old", profile.name])}
            return rows, False

        profiles = {name: (Path(name), None) for name in ("main", "secondary")}
        with patch.object(index, "_read_history", fixtures), patch.object(index, "_writers"):
            result = index.history("codex", profiles, "secondary")
        self.assertEqual(result["default"], "secondary")
        self.assertEqual([r["accounts"] for r in result["rows"]],
                         [["main"], ["secondary"], ["main", "secondary"]])
