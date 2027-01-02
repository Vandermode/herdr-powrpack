"""Connect the active personal layout's + button and shortcut to the same menu."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
MENU = "switchr-new-menu"
RESUME = "switchr-resume"
RESUME_KEY = "alt-shift-a"
STRIPS = ("sheet-tabs", "tabs", "journey-tabs")
KEY = "ctrl-shift-a"
CLOSE_KEY = "cmd-w" if sys.platform == "darwin" else "ctrl-shift-w"
MARKER = ".powr-switchr-menu"


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Unsupported Herdr menu source: expected one occurrence of {old!r}")
    return source.replace(old, new, 1)


def add_tab_moves(dest, source):
    """Patch the personal sheet only. Preserve Herdr's selection and tab sorting."""
    imports = ('import { props as moveProps } from "herdr";\n'
               'import { SessionClose, listenForClose, requestTabClose } from "./session-close.js";\n'
               'import { MoveMenu, SheetDrag, openTabMenu } from "./move-menu.js";\n')
    init = 'init(_props, cx) {' if 'init(_props, cx) {' in source else 'init() {'
    source = replace_once(source, init, '''init(_props, cx) {
    if (moveProps()?.closeSession) {
      this.sessionClose = new SessionClose(moveProps(), cx);
      return;
    }
    if (moveProps()?.moveTab) {
      this.moveMenu = new MoveMenu(moveProps(), cx);
      return;
    }
    if (!moveProps()?.overlay) listenForClose(cx);
    this.sheetDrag = new SheetDrag();''')
    source = replace_once(source, '  render(cx) {', '''  render(cx) {
    if (this.sessionClose) return this.sessionClose.render(cx);
    if (this.moveMenu) return this.moveMenu.render(cx);''')
    source = replace_once(source, 'run("tab.close", { id: c.id });',
                          'requestTabClose(space.machine, space.id, c.id);')
    source = replace_once(source, 'this.pressed = c.id;', '''this.pressed = c.id;
          this.sheetDrag.start(space, c, e);''')
    source = replace_once(source, 'openOverlay({ mod: "menu", kind: "popup", width: 200, props: { tab: "tab", target: { id: c.id, space: space.id } } })',
                          'openTabMenu(space, c)')
    source = replace_once(source, '.on_window_mouse_move(e => { if (e.pressed_button !== "left") this.pressed = null; })',
                          '''.on_window_mouse_move(e => {
        if (e.pressed_button !== "left") this.pressed = null;
        this.sheetDrag.track(e);
      })
      .on_window_mouse_up("left", (e, cx) => this.sheetDrag.release(e, cx))''')
    shutil.copy2(ROOT / "mods/switchr-sheet-addon/move-menu.js", dest)
    shutil.copy2(ROOT / "mods/switchr-sheet-addon/session-close.js", dest)
    worker = (ROOT / "tab_move.py").read_text(encoding="utf-8")
    # Herdr exec runs in WSL on Windows. Embed a constant script so it needs no
    # host path translation or additional installation on SSH machines.
    (dest / "move-worker.js").write_text("export default " + json.dumps(worker) + ";\n", encoding="utf-8")
    return imports + source


def write_changed(path, data):
    if path.exists() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def write_config(path, value, original):
    if (path.read_bytes() if path.exists() else None) != original:
        raise ValueError(f"{path.name} changed during installation; run the installer again")
    backup = path.with_suffix(path.suffix + ".before-switchr-menu")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    write_changed(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())


def bind_tab_close(keys, layout):
    section = keys.setdefault("layout:" + layout, {})
    current = section.get(CLOSE_KEY, keys.get("global", {}).get(CLOSE_KEY, "tab.close"))
    if current == "tab.close":
        section[CLOSE_KEY] = "switchr-sheet-tabs.close-tab"


def bind_resume(keys, layout):
    section = keys.setdefault("layout:" + layout, {})
    if RESUME_KEY not in section and RESUME_KEY not in keys.get("global", {}):
        section[RESUME_KEY] = "mod.open:" + RESUME


def stage_resume(stage, local_switchr):
    dest = stage / RESUME
    shutil.copytree(ROOT / "mods" / RESUME, dest)
    shutil.copy2(ROOT / "mods/powr/switchr-machine.js", dest)
    script = dest / "main.js"
    script.write_text(replace_once(script.read_text(encoding="utf-8"), 'const LOCAL_SWITCHR = "herdr-switchr";',
                                   "const LOCAL_SWITCHR = " + json.dumps(str(local_switchr)) + ";"), encoding="utf-8")


def connect(home, layout, herdr_app, local_switchr):
    layout_path = home / "layouts" / (layout + ".json")
    original_layout = layout_path.read_bytes()
    tree = json.loads(original_layout)
    if layout in {"main", "terminals", "win98"}:
        return "Switchr menu needs a personal layout."
    strips = set()

    def visit(node):
        content = node.get("content") or {}
        for name in STRIPS:
            if content.get("mod") in (name, "switchr-" + name):
                strips.add(name)
                content["mod"] = "switchr-" + name
        for child in node.get("children", []):
            visit(child)
    visit(tree)
    if not strips:
        return f"No supported + button in {layout}."

    mods = home / "mods"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        stage_resume(stage, local_switchr)
        menu = stage / MENU
        addon = ROOT / "mods" / MENU
        shutil.copytree(addon, menu)
        shutil.copy2(ROOT / "mods/powr/switchr-machine.js", menu)
        shutil.copy2(mods / "new-menu/mod.json", menu)
        main = menu / "main.js"
        main.write_text(replace_once(main.read_text(encoding="utf-8"), 'const LOCAL_SWITCHR = "herdr-switchr";',
                                     "const LOCAL_SWITCHR = " + json.dumps(str(local_switchr)) + ";"), encoding="utf-8")
        native = (mods / "new-menu/main.js").read_text(encoding="utf-8")
        native = replace_once(native, 'agent => run("tab.new", { space: space?.id, argv: agent.run })',
                              "agent => this.launch(agent, space)")
        native = replace_once(native, '"Could not check installed agents"', '(this.problem || "Could not check installed agents")')
        native = replace_once(native, "const agent = /^[1-9]$/", "const agent = !this.problem && /^[1-9]$/")
        native = replace_once(native, 'a.installed ? (i < 9 ? String(i + 1) : "") : "not installed", a.installed',
                              'a.unavailable ? "N only" : a.installed ? (!this.problem && i < 9 ? String(i + 1) : "") : "not installed", a.installed && !a.unavailable')
        native = replace_once(native, 'if (!agent) return;', 'if (!agent || agent.unavailable) return;')
        native = replace_once(native, "167 + Math.max", "167 + this.extraHeight + Math.max")
        native = replace_once(native, ".on_key_down((e) =>", ".on_key_down((e, cx) =>")
        native = replace_once(native, "const agent = !this.problem", '''if (this.remote && this.remoteKey(e.key, cx)) return;
        const agent = !this.problem''')
        native = replace_once(native, '.child(this.row("terminal",',
                              '.child(this.useTmux ? this.tmuxTerminal() : this.row("terminal",')
        native = replace_once(native, 'this.agents.filter(a => a.installed)',
                              'this.agentChoices().filter(a => a.installed)')
        native = replace_once(native, '.child("Start an agent")',
                              '.child(this.tasks.length ? "Resume on this machine" : this.agentHeading)')
        native = replace_once(native, '.children(choices.map(',
                              '.when(this.remote, el => el.children(this.reconnectRows()))\n        .children(choices.map(')
        native = replace_once(native, '.when(this.failed || this.agents.length === 0,',
                              '.when(this.failed || this.agentChoices().length === 0,')
        native = replace_once(native, '"Checking installed agents…"',
                              '(this.useTmux && this.sessionError ? "tmux unavailable · N for standard launch" : "Checking installed agents…")')
        native = replace_once(native, '.child(this.row("space",', '''.when(this.remote, el => el.child(this.row("persistent",
        svg("icons/tmux.svg").size(14).text_color(t.foreground), "Persistent sessions", () => this.openPersistent(), "T"))
        .child(this.modeRow()))
      .child(this.row("space",''')
        (menu / "native-menu.js").write_text(native, encoding="utf-8")
        for name in sorted(strips):
            dest = stage / ("switchr-" + name)
            shutil.copytree(mods / name, dest, ignore=shutil.ignore_patterns("*.d.ts", "jsconfig.json"))
            script = dest / "main.js"
            source = replace_once(script.read_text(encoding="utf-8"), 'mod: "new-menu"', f'mod: "{MENU}"')
            if name == "sheet-tabs":
                source = add_tab_moves(dest, source)
            script.write_text(source, encoding="utf-8")
        # Validate every generated mod before it becomes reachable from the layout.
        for generated in stage.iterdir():
            target = mods / generated.name
            if target.is_symlink() or (target.exists() and not (target / MARKER).is_file()):
                raise ValueError(f"Existing mod {target.name} belongs to a different installation")
            result = herdr_app("check", str(generated))
            if result.returncode:
                raise ValueError(f"Could not load {generated.name}: {result.stderr or result.stdout}")
        for generated in stage.iterdir():
            target = mods / generated.name
            target.mkdir(exist_ok=True)
            write_changed(target / MARKER, b"switchr-menu\n")
            for item in sorted(generated.rglob("*"), key=lambda path: (path.name == "main.js", path)):
                if item.is_file() and item.suffix != ".ts" and item.name != "jsconfig.json":
                    out = target / item.relative_to(generated)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    write_changed(out, item.read_bytes())

    keys_path = home / "keys.json"
    original_keys = keys_path.read_bytes() if keys_path.exists() else None
    keys = json.loads(original_keys) if original_keys is not None else {}
    section = keys.setdefault("layout:" + layout, {})
    effective = {**keys.get("global", {}), **section}
    if KEY not in effective or effective[KEY] == "mod.open:new-menu":
        section[KEY] = "mod.open:" + MENU
    bind_resume(keys, layout)
    if "sheet-tabs" in strips:
        bind_tab_close(keys, layout)
    for name in strips:
        source = home / "data" / name / "store.json"
        target = home / "data" / ("switchr-" + name) / "store.json"
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            write_changed(target, source.read_bytes())
    if json.loads(original_layout) != tree:
        write_config(layout_path, tree, original_layout)
    if original_keys is None or json.loads(original_keys) != keys:
        write_config(keys_path, keys, original_keys)
    return f"Switchr account menu connected in {layout}."
