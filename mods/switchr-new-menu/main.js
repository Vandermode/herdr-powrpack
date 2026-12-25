import NativeMenu from "./native-menu.js";
import { checking, spaces, panes, terminals, knownAgents, exec, shared, run, props, openOverlay, closeOverlay, theme } from "herdr";
import { div, image, svg } from "gpui-kit";
import { v_flex } from "gpui-base";
import { helper, persistentRows } from "./persistent.js";
import { switchrArgv } from "./switchr-machine.js";
import { agentMenu, codexAccounts, findLoginTab, hasCodex } from "./accounts.js";

const LOCAL_SWITCHR = "herdr-switchr";

export default class SwitchrMenu extends NativeMenu {
  init(_props, cx) {
    const space = spaces().find(s => s.active);
    this.spaceId = space?.id;
    const on = space?.machine ?? null;
    const enabled = shared("powr.modules")?.switchr === true;
    this.remote = Boolean(on && enabled);
    this.persistent = Boolean(props()?.persistent);
    const launcher = args => switchrArgv(LOCAL_SWITCHR, on, args);
    this.agents = [];
    this.handle = cx.focus_handle();
    this.handle.focus();
    if (checking()) return;
    if (this.persistent && (!this.remote || props().spaceId !== this.spaceId)) {
      this.sessionError = "Reopen this menu in the remote space.";
      return;
    }
    cx.spawn(async cx => {
      // Leave digits unassigned until discovery finishes so an async refresh
      // cannot move an already displayed shortcut to another account.
      let agents = [];
      let codex = [];
      try {
        agents = await knownAgents({ on });
        const native = agents.find(a => a.key === "codex" && a.installed);
        if (native && (!enabled || native.run?.[0] === "codex")) codex = [native];
        if (enabled && hasCodex(agents)) {
          const [cmd, ...args] = launcher(["list", "--kind", "codex", "--no-usage", "--json"]);
          const result = await exec(cmd, args, { on, timeout: 8000 });
          if (result.code !== 0) throw new Error("Account lookup failed");
          codex = codexAccounts(agents, JSON.parse(result.stdout), launcher);
        }
      } catch {
        this.failed = true;
        if (agents.length) {
          this.problem = "Switchr could not list Codex accounts on this machine.";
        }
      }
      this.agents = agentMenu(agents, codex, enabled ? launcher : null);
      if (this.persistent) {
        try {
          const [cmd, ...args] = helper("list");
          const result = await exec(cmd, args, { on, timeout: 8000 });
          if (result.code !== 0) {
            this.sessionError = result.stderr.startsWith("herdr-safe: ")
              ? result.stderr.slice(12, 220).trim() : "Install herdr-safe on this machine and check tmux.";
          } else {
            this.sessions = persistentRows(this.failed ? [] : this.agents, JSON.parse(result.stdout));
          }
        } catch { this.sessionError = "Cannot reach the remote tmux server."; }
      }
      cx.notify();
    });
  }

  openPersistent() {
    if (!this.remote || spaces().find(s => s.active)?.id !== this.spaceId) return;
    openOverlay({ mod: "switchr-new-menu", kind: "dialog", width: 425, height: 425,
      props: { persistent: true, spaceId: this.spaceId } });
  }

  render(cx) {
    if (!this.persistent) return super.render(cx);
    const t = theme();
    const root = v_flex().id("persistent").track_focus(this.handle).size_full().p(12).gap(5)
      .bg(t.popover).text_color(t.foreground).text_size(13);
    const label = text => div().px(9).py(5).text_size(12).text_color(t.dim).child(text);
    root.child(div().px(9).font_semibold().child("Persistent sessions · tmux"));
    if (!this.sessions) return root.child(label(this.sessionError || "Checking the remote tmux server…"));
    const { start, resume } = this.sessions;
    const open = row => this.launch({ run: row.run, tabName: "tmux · " + row.name }, spaces().find(s => s.active));
    const icon = row => row.icon ? image("icons/" + row.icon + ".svg").size(14)
      : svg(row.monitor ? "icons/tmux.svg" : "icons/shell.svg").size(14).text_color(t.foreground);
    const rows = (group, items) => items.map((row, i) => this.row(group + i,
      icon(row), row.name, () => open(row), row.hint));
    return root.on_key_down(e => {
      if (e.modifiers.control || e.modifiers.platform || e.modifiers.alt) return;
      const row = [...start, ...resume].find(r => r.hint.length === 1 && r.hint === e.key.toUpperCase());
      if (!row) return;
      closeOverlay(props().overlay);
      open(row);
    }).child(label("Ctrl+B then D to detach. Exit the program to end it."))
      .child(v_flex().min_h(0).flex_1().overflow_y_scrollbar()
        .children(rows("start", start))
        .when(this.failed, el => el.child(label("Agent lookup failed. You can still reconnect.")))
        .child(div().h(1).mx(8).my(5).bg(t.border))
        .child(label(resume.length ? "Reconnect on this machine" : "No persistent sessions yet"))
        .children(rows("attach", resume))
        .when(resume.some(row => row.hint === "Attached"),
          el => el.child(label("Opening an attached session shares its terminal."))));
  }

  launch(agent, space) {
    const all = spaces();
    if (space?.id !== this.spaceId || all.find(s => s.active)?.id !== this.spaceId) return;
    if (agent.signIn) {
      let login;
      try {
        login = findLoginTab(all, panes(), terminals(), space?.machine, agent.run);
      } catch {
        // If the core snapshot is unavailable, open the explicit login command below.
      }
      if (login) {
        if (login.space !== this.spaceId) run("space.select", { id: login.space });
        run("tab.select", { id: login.tab });
        return;
      }
    }
    run("tab.new", { space: this.spaceId, argv: agent.run, ...(agent.tabName ? { name: agent.tabName } : {}) });
  }
}
