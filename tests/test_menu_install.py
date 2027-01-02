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
        (mods / "sheet-tabs/main.js").write_text('''openOverlay({ mod: "new-menu" });
  init(_props, cx) {
  render(cx) {
    this.pressed = c.id;
    run("tab.close", { id: c.id });
    openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } });
    .on_window_mouse_move(e => { if (e.pressed_button !== "left") this.pressed = null; })''')
        (mods / "new-menu/main.js").write_text('agent => run("tab.new", { space: space?.id, argv: agent.run });\n'
                                                '"Could not check installed agents";\n'
                                                'const agent = /^[1-9]$/.test(e.key) ? installed[0] : null;\n'
                                                'if (!agent) return;\n'
                                                'a.installed ? (i < 9 ? String(i + 1) : "") : "not installed", a.installed\n'
                                                '167 + Math.max(1, n);\n'
                                                '.on_key_down((e) => {})\n'
                                                '.child(this.row("terminal", icon))\n'
                                                'this.agents.filter(a => a.installed)\n'
                                                '.child("Start an agent")\n'
                                                '.children(choices.map(makeRow))\n'
                                                '.when(this.failed || this.agents.length === 0, "Checking installed agents…")\n'
                                                '.child(this.row("space", icon))')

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
        self.assertEqual(keys["layout:personal"], {"ctrl-shift-a": "mod.open:switchr-new-menu",
                                                   "alt-shift-a": "mod.open:switchr-resume",
                                                   menu_install.CLOSE_KEY: "switchr-sheet-tabs.close-tab"})
        resume = self.home / "mods/switchr-resume"
        self.assertIn('const LOCAL_SWITCHR = "/my helper";', (resume / "main.js").read_text())
        self.assertTrue((resume / "switchr-machine.js").is_file())
        self.assertEqual(keys["global"]["f7"], "mod.open:new-menu")
        self.assertEqual(json.loads(self.layout.read_text())["content"]["mod"], "switchr-sheet-tabs")
        generated = (self.home / "mods/switchr-new-menu/native-menu.js").read_text()
        for hook in ("this.openPersistent()", "this.remoteKey(e.key, cx)", "this.agentChoices()",
                     "this.reconnectRows()", "this.useTmux ? this.tmuxTerminal()", "this.modeRow()"):
            self.assertIn(hook, generated)
        self.assertLess(generated.index("this.reconnectRows()"), generated.index(".children(choices.map("))

    def test_custom_resume_key_is_preserved(self):
        for scope in ("global", "layout:personal"):
            keys = {scope: {"alt-shift-a": "other.command"}}
            menu_install.bind_resume(keys, "personal")
            self.assertEqual(keys[scope]["alt-shift-a"], "other.command")
            if scope == "global":
                self.assertNotIn("alt-shift-a", keys["layout:personal"])

    def test_concurrent_layout_edit_is_preserved(self):
        def editing(*args):
            self.layout.write_text('{"user_edit":true}')
            return self.check(*args)
        with self.assertRaisesRegex(ValueError, "changed during installation"):
            self.install(editing)
        self.assertEqual(json.loads(self.layout.read_text()), {"user_edit": True})
        self.assertNotIn("layout:personal", json.loads(self.keys.read_text()))

    def test_move_addon_on_both_sheet_versions(self):
        path = self.home / "mods/sheet-tabs/main.js"
        for init in ("init(_props, cx)", "init()"):
            path.write_text(path.read_text().replace("init(_props, cx)", init))
            self.install()
            strip = self.home / "mods/switchr-sheet-tabs"
            self.assertIn("openTabMenu(space, c)", (strip / "main.js").read_text())
            self.assertIn("sheetDrag.release", (strip / "main.js").read_text())
            self.assertTrue((strip / "move-menu.js").is_file())
            self.assertTrue((strip / "session-close.js").is_file())
            self.assertIn("requestTabClose(space.machine", (strip / "main.js").read_text())
            self.assertIn("listenForClose(cx)", (strip / "main.js").read_text())
            self.assertNotIn('run("tab.close"', (strip / "main.js").read_text())
            self.assertIn("doc.set", (strip / "move-worker.js").read_text())
            self.assertNotIn("sheetDrag", path.read_text())

    def test_close_shortcut_only_overrides_the_standard_action_in_the_personal_layout(self):
        key = menu_install.CLOSE_KEY
        for binding in ("tab.close", "other.command", None, ""):
            self.keys.write_text(json.dumps({"global": {key: binding}}))
            self.install()
            self.install()
            keys = json.loads(self.keys.read_text())
            self.assertEqual(keys["global"][key], binding)
            self.assertEqual(keys["layout:personal"].get(key),
                             "switchr-sheet-tabs.close-tab" if binding == "tab.close" else None)

    def test_incompatible_strip_fails_before_publish(self):
        (self.home / "mods/sheet-tabs/main.js").write_text('openOverlay({ mod: "new-menu" });')
        with self.assertRaisesRegex(ValueError, "expected one"):
            self.install()
        self.assertFalse((self.home / "mods/switchr-sheet-tabs").exists())
