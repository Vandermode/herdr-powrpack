import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest

import menu_install


class MenuInstallTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.layout = self.home / "layouts/personal.json"
        self.layout.parent.mkdir()
        self.layout.write_text('{"type":"block","content":{"mod":"sheet-tabs"}}')
        self.keys = self.home / "keys.json"
        self.keys.write_text('{"global":{"f7":"mod.open:new-menu","ctrl-shift-a":"mod.open:new-menu"}}')
        mods = self.home / "mods"
        for name in ("new-menu", "sheet-tabs"):
            (mods / name).mkdir(parents=True)
            (mods / name / "mod.json").write_text("{}")
        (mods / "sheet-tabs/main.js").write_text('openOverlay({ mod: "new-menu" });')
        (mods / "new-menu/main.js").write_text('agent => run("tab.new", { space: space?.id, argv: agent.run });\n'
                                                '"Could not check installed agents";\n'
                                                'const agent = /^[1-9]$/.test(e.key) ? installed[0] : null;\n'
                                                'i < 9 ? String(i + 1) : "";')

    @staticmethod
    def check(*args):
        return CompletedProcess(args, 0, "", "")

    def install(self, check=None):
        menu_install.connect(self.home, "personal", check or self.check, "/my helper")

    def test_reinstall_keeps_other_keys_and_panel_state(self):
        old = self.home / "data/sheet-tabs/store.json"
        old.parent.mkdir(parents=True)
        old.write_text('{"panels":1}')
        self.install()
        saved = self.home / "data/switchr-sheet-tabs/store.json"
        self.assertEqual(old.read_bytes(), saved.read_bytes())
        saved.write_text('{"panels":2}')
        self.install()
        self.assertEqual(saved.read_text(), '{"panels":2}')
        keys = json.loads(self.keys.read_text())
        self.assertEqual(keys["layout:personal"], {"ctrl-shift-a": "mod.open:switchr-new-menu"})
        self.assertEqual(keys["global"]["f7"], "mod.open:new-menu")
        self.assertEqual(json.loads(self.layout.read_text())["content"]["mod"], "switchr-sheet-tabs")

    def test_concurrent_layout_edit_is_preserved(self):
        def editing(*args):
            self.layout.write_text('{"user_edit":true}')
            return self.check(*args)
        with self.assertRaisesRegex(ValueError, "changed during installation"):
            self.install(editing)
        self.assertEqual(json.loads(self.layout.read_text()), {"user_edit": True})
        self.assertNotIn("layout:personal", json.loads(self.keys.read_text()))
