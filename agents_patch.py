"""A local copy of Herdr's Agents list with a Switchr badge and menu.

Herdr's list is its own mod and cannot be decorated from outside, so the
installer clones it (`switchr-agents`) and patches the row presentation. Herdr's code
is never stored in this repo: only these anchors and the small addon.
"""
import json
import re
import shutil
import time
from pathlib import Path

ADDON = Path(__file__).resolve().parent / "mods" / "switchr-agents-addon" / "switchr.js"
COPY = "switchr-agents"

OLD_IMPORT = 'import { switchrBadge, switchrColor, switchrMenu } from "./switchr.js";'
IMPORT = 'import { switchrBadge, switchrColor, switchrMenu, switchrFolderNames } from "./switchr.js";'
MACHINE = '.when(Boolean(machine), el => el.child(div().text_size(10).text_color(t.dim).child(machine)))'
BADGE = '.when(Boolean(switchrBadge(a)), el => el.child(div().flex_none().px(5).rounded(4).border_1().border_color(switchrColor(a, t)).text_size(10).text_color(switchrColor(a, t)).child(switchrBadge(a))))'
CLICK = '.on_click(() => run("pane.focus", { pane: a.pane }))'
MENU = '.on_mouse_down("right", (_e, cx) => { cx.stop_propagation(); switchrMenu(a); })'
HOVER_CLICK = re.compile(r"(\.on_hover\((?:(?!\.on_hover\(|\.on_click\().)*?\)\s*)(" + re.escape(CLICK) + ")", re.S)


class PatchError(Exception):
    pass


def _once(source, anchor, name):
    found = source.count(anchor)
    if found != 1:
        raise PatchError(f"anchor '{name}' is {'missing' if not found else f'present {found} times'}")


def _last_import_end(lines):
    last = None
    for i, line in enumerate(lines):
        if re.match(r"import\b", line):
            last = i
    if last is None:
        raise PatchError("anchor 'import line' is missing")
    while not re.search(r"""["'];?\s*$""", lines[last]) and last + 1 < len(lines):
        last += 1
    return last


def _badges(source):
    if IMPORT in source:
        return source
    snapshot = "const all = terminals();"
    prefix = "full ? a.space_name ||"
    _once(source, snapshot, "terminal snapshot")
    _once(source, prefix, "agent row prefix")
    source = source.replace(snapshot, snapshot + "\n    const folders = switchrFolderNames(all);"
                            "\n    const prefix = a => folders.get(a.address) || a.space_name;")
    source = source.replace(prefix, "full ? prefix(a) ||")
    # Disambiguate automatic tab numbers by the same prefix the row displays.
    source = source.replace(r"${a.space_name}\u0000", r"${prefix(a)}\u0000")
    if OLD_IMPORT in source:
        return source.replace(OLD_IMPORT, IMPORT)
    _once(source, MACHINE, "machine label")
    # The row's click is the one right after its hover; a smaller row above has a click too.
    row = list(HOVER_CLICK.finditer(source))
    if len(row) != 1:
        raise PatchError(f"anchor 'row hover then click' is {'missing' if not row else f'present {len(row)} times'}")
    at = row[0].start(2)
    out = source[:at] + MENU + "\n        " + source[at:]
    out = out.replace(MACHINE, MACHINE + "\n        " + BADGE)
    lines = out.split("\n")
    lines.insert(_last_import_end(lines) + 1, IMPORT)
    return "\n".join(lines)


TREE_IMPORT = 'import { switchrSubagents } from "./switchr.js";'
TITLE_IMPORT = 'import { switchrAgentTitle } from "./switchr.js";'


def patch(source):
    source = _titles(source)
    anchor = ".when(list.length === 0 && !collapsed,"
    if "import { connectedPanes }" in source or anchor not in source:
        return source
    _once(source, anchor, "empty list")
    _once(source, "const rows = collapsed", "connected panes")
    source = source.replace(TITLE_IMPORT, 'import { connectedPanes } from "./switchr.js";\n' + TITLE_IMPORT)
    source = source.replace(anchor, ".when(rows.length === 0 && !collapsed,")
    root = "    return v_flex()\n      .size_full()"
    head, tail = source.split("const rows = collapsed", 1)
    _once(tail, root, "connected panes list")
    tail = tail.replace(root, """    for (const x of connectedPanes(all, panes(), agents(), agentRows)) {
      const iconName = x.kind === "gemini" ? "antigravity" : x.kind;
      const label = [folders.get(x.address), x.name].filter(Boolean).join(" · ");
      rows.push(h_flex().id("attached-" + x.address).h(29).px(8).gap(6).items_center()
        .flex_none().rounded(6).text_color(t.foreground).hover(el => el.bg(t.hover))
        .tooltip(label + " · Connected, no status reported")
        .on_click(() => run("pane.focus", { pane: x.pane }))
        .child(image("icons/" + iconName + ".svg").size(14))
        .when(!collapsed, el => el.child(div().flex_1().truncate().child(label))
          .child(div().text_size(10).text_color(t.dim).child("Connected"))));
    }

""" + root)
    return head + "const rows = collapsed" + tail


def _titles(source):
    source = _tree(_badges(source))
    if TITLE_IMPORT in source:
        return source
    detail = r"const detail = new Map(list.map(a => [a.address, /^\d+$/.test(label(a)) ? null : label(a)]));"
    _once(source, detail, "agent title detail")
    source = source.replace(IMPORT, TITLE_IMPORT + "\n" + IMPORT, 1)
    # Keep Herdr's numeric disambiguation for other programs. A manual name
    # (even a number) or a real thread title is already a meaningful detail.
    source = source.replace(detail, detail + """
    const agentRows = shared("switchr.agents");
    for (const a of list) {
      const text = switchrAgentTitle(a, tabs.get(a.tab), tabCounts.get(a.tab) > 1, agentRows?.[a.address], title);
      if (text !== null) detail.set(a.address, text);
    }""", 1)
    # Older layouts may not have a separate truncating label container.
    box = ".child(h_flex().flex_1().min_w(0).gap(5).items_center()"
    if source.count(box) == 1:
        source = source.replace(box, box + '\n          .id(`agent-title-${a.address}`).when(Boolean(more), el => el.tooltip(more))')
    return source


def _tree(source):
    if TREE_IMPORT in source:
        return source
    # Only the presentation path gets metadata rows. Herdr's terminal tree
    # still drives ordering, pinning, group priority and keyboard navigation.
    changes = (
        (IMPORT, TREE_IMPORT + "\n" + IMPORT),
        ("const withKids = ", 'const subagents = switchrSubagents(this, list, shared("switchr.agents"));\n'
                             "    const withKids = "),
        ("const subs = collapsed ? [] : this.tree(all, a.address);",
         "const subs = collapsed ? [] : subagents.children(a, this.tree(all, a.address));"),
        ("if (this.folded.has(a.address)) return [r];", "if (!subagents.open(a)) return [r];"),
        ("this.subRow(t, s, shown, byPriority)",
         "s.codex ? subagents.row(t, s, div, h_flex) : this.subRow(t, s, shown, byPriority)"),
        ("const open = !this.folded.has(a.address);", "const open = subagents.open(a);"),
        ("open ? this.folded.add(a.address) : this.folded.delete(a.address);", "subagents.toggle(a);"),
        ("this.folded.has(a.address) ? this.folded.delete(a.address) : this.folded.add(a.address);",
         "subagents.toggle(a);"),
        ('.when(!open, (el) => el.child(String(subs.length)))',
         '.flex_none().tooltip(subs.some(s => s.codex) ? "Subagents · running / total" : "Subagents")'
         '\n        .when(!open, (el) => el.child(subagents.count(subs, sts)))'),
    )
    for anchor, replacement in changes:
        _once(source, anchor, "subagents: " + anchor[:32])
        source = source.replace(anchor, replacement, 1)
    return source


POLL = 0.2
WAIT = 10.0


def _sizes(target):
    try:
        return tuple((target / name).stat().st_size for name in ("main.js", "mod.json"))
    except OSError:
        return None


def _wait_for_copy(target):
    """True once main.js and mod.json exist and have stopped changing size."""
    deadline = time.monotonic() + WAIT
    last = None
    while time.monotonic() < deadline:
        now = _sizes(target)
        if now is not None and now == last:
            return True
        last = now
        time.sleep(POLL)
    return False


def _build(target, herdr_app):
    cloned = herdr_app("do", "mod.clone", json.dumps({"name": "agents", "as": COPY}))
    if cloned.returncode:
        return f"Badge not added: Herdr would not copy its Agents list ({(cloned.stderr or cloned.stdout).strip()})."
    if not _wait_for_copy(target):
        return "Badge not added: the copy of Herdr's Agents list did not appear."
    main = target / "main.js"
    try:
        main.write_text(patch(main.read_text()))
    except PatchError as error:
        return f"Badge not available with this Herdr version ({error})."
    shutil.copy2(ADDON, target / "switchr.js")
    check = herdr_app("check", str(target))
    if check.returncode:
        return f"Badge not added: the patched Agents list did not load ({(check.stdout + check.stderr).strip()})."
    return None


def make_copy(home, herdr_app):
    """Clone Herdr's agents list as switchr-agents and patch it.

    Returns (ok, one plain sentence). On ok=False the previous working copy, if
    there was one, is exactly as it was; no partial folder is left behind. The
    old copy waits in <home>/switchr-agents.prev (outside mods/) meanwhile.
    """
    home = Path(home)
    target = home / "mods" / COPY
    aside = home / (COPY + ".prev")
    shutil.rmtree(aside, ignore_errors=True)
    had_old = target.exists()
    if had_old:
        shutil.move(str(target), str(aside))
    try:
        failure = _build(target, herdr_app)
    except Exception as error:  # herdr-app missing, unreadable or unwritable files, ...
        failure = f"Badge not added: {error}."
    if failure is None:
        shutil.rmtree(aside, ignore_errors=True)
        return True, "Agents list with account badge installed."
    shutil.rmtree(target, ignore_errors=True)
    if had_old:
        shutil.move(str(aside), str(target))
    return False, failure
