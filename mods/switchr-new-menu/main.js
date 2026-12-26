import NativeMenu from "./native-menu.js";
import { checking, spaces, panes, terminals, knownAgents, exec, shared, run, props, openOverlay, closeOverlay, theme } from "herdr";
import { div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { detachedTasks, helper, launchChoices, persistentRows } from "./persistent.js";
import { protectedAccount, switchrArgv } from "./switchr-machine.js";
import { agentMenu, codexAccounts, findLoginTab, hasCodex } from "./accounts.js";

const LOCAL_SWITCHR = "herdr-switchr";

export default class SwitchrMenu extends NativeMenu {
  init(_props, cx) {
    const space = spaces().find(s => s.active);
    this.spaceId = space?.id;
    const on = space?.machine ?? null;
    this.machine = on;
    const enabled = shared("powr.modules")?.switchr === true;
    this.remote = Boolean(on && enabled);
    this.standard = false;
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
      // Fetch the session list in parallel with account discovery. Never expose
      // provisional direct-launch shortcuts while waiting for the remote check.
      const lookup = this.remote ? this.listSessions(on) : null;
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
      if (lookup) {
        const data = await lookup;
        try {
          if (data !== null) this.sessions = persistentRows(this.failed ? [] : this.agents, data,
            alias => protectedAccount("codex", alias, theme()));
        } catch { this.sessionError = "Invalid response from herdr-safe."; }
      }
      cx.notify();
    });
  }

  async listSessions(on) {
    try {
      const [cmd, ...args] = helper("list");
      const result = await exec(cmd, args, { on, timeout: 8000 });
      if (result.code === 0) {
        const data = JSON.parse(result.stdout);
        if (Array.isArray(data?.sessions)) return data;
        throw new Error("Invalid tmux response");
      }
      this.sessionError = result.stderr.startsWith("herdr-safe: ")
        ? result.stderr.slice(12, 220).trim() : "Install herdr-safe on this machine and check tmux.";
    } catch { this.sessionError = "Cannot reach the remote tmux server."; }
    return null;
  }

  get useTmux() { return this.remote && !this.standard; }

  get tasks() { return detachedTasks(this.sessions); }

  get extraHeight() {
    return this.remote ? 62 + (this.tasks.length ? 32 + this.tasks.reduce((n, row) => n + (row.threadTitle ? 46 : 31), 0) : 0) : 0;
  }

  agentChoices() {
    return launchChoices(this.agents, this.sessions, this.useTmux);
  }

  toggleMode(cx) {
    this.standard = !this.standard;
    cx.notify();
  }

  openSession(row) {
    this.launch({ run: row.run, tabName: "tmux · " + row.name }, spaces().find(s => s.active));
  }

  remoteKey(key, cx) {
    const k = key.toUpperCase();
    if (k === "N") {
      this.toggleMode(cx);
      return true;
    }
    if (k === "T") {
      closeOverlay(props().overlay);
      this.openPersistent();
      return true;
    }
    const row = k === "R" ? this.tasks[0] : k === "0" && this.useTmux ? this.sessions?.start[0] : null;
    if (!row) return false;
    closeOverlay(props().overlay);
    this.openSession(row);
    return true;
  }

  tmuxTerminal() {
    const shell = this.sessions?.start[0];
    return this.row("terminal", svg("icons/shell.svg").size(14).text_color(theme().foreground),
      "Terminal · tmux", () => this.openSession(shell), shell ? "0" : "", Boolean(shell));
  }

  modeRow() {
    const t = theme();
    return h_flex().id("launch-mode").h(31).px(9).gap(10).rounded(7).items_center().flex_none()
      .text_color(t.foreground).hover(s => s.bg(t.selected)).on_click((_, cx) => this.toggleMode(cx))
      .child(svg("icons/shell.svg").size(14).text_color(t.foreground))
      .child(div().flex_1().child(this.standard ? "Use tmux" : "Use standard launch"))
      .child(div().text_size(11).text_color(t.dim).child("N"));
  }

  reconnectRows() {
    const tasks = this.tasks;
    if (!tasks.length) return [];
    return [div().px(9).pt(6).pb(3).text_size(11).text_color(theme().dim).child("Resume on this machine"),
      ...tasks.map((row, i) => this.resumeRow("resume-" + i, row, true))];
  }

  resumeRow(id, row, compact = false) {
    const name = compact && row.name.length > 26 ? row.shortName : row.name;
    if (!row.threadTitle) return this.row(id, this.sessionIcon(row), name, () => this.openSession(row), row.hint);
    const t = theme();
    return h_flex().id(id).h(46).flex_none().px(9).gap(10).rounded(7).items_center()
      .hover(s => s.bg(t.selected)).cursor_pointer().tooltip(row.threadTitle)
      .on_click(() => { closeOverlay(props().overlay); this.openSession(row); })
      .child(this.sessionIcon(row).flex_none())
      .child(v_flex().min_w(0).flex_1()
        .child(div().truncate().text_color(t.foreground).child(row.threadTitle))
        .child(div().truncate().text_size(11).text_color(t.muted).child(name)))
      .child(div().text_size(11).text_color(t.dim).child(row.hint));
  }

  sessionIcon(row) {
    return row.icon ? image("icons/" + row.icon + ".svg").size(14)
      : svg(row.monitor ? "icons/tmux.svg" : "icons/shell.svg").size(14).text_color(theme().foreground);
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
    const rows = (group, items) => items.map((row, i) => this.row(group + i,
      this.sessionIcon(row), row.name, () => this.openSession(row), row.hint));
    return root.on_key_down(e => {
      if (e.modifiers.control || e.modifiers.platform || e.modifiers.alt) return;
      const row = [...start, ...resume].find(r => r.hint.length === 1 && r.hint === e.key.toUpperCase());
      if (!row) return;
      closeOverlay(props().overlay);
      this.openSession(row);
    }).child(label("Ctrl+B then D to detach. Exit the program to end it."))
      .child(v_flex().min_h(0).flex_1().overflow_y_scrollbar()
        .children(rows("start", start))
        .when(this.failed, el => el.child(label("Agent lookup failed. You can still reconnect.")))
        .child(div().h(1).mx(8).my(5).bg(t.border))
        .child(label(resume.length ? "Reconnect on this machine" : "No persistent sessions yet"))
        .children(resume.map((row, i) => this.resumeRow("attach" + i, row)))
        .when(resume.some(row => row.hint === "Attached"),
          el => el.child(label("Opening an attached session shares its terminal."))));
  }

  launch(agent, space) {
    if (agent.unavailable || !Array.isArray(agent.run) || !agent.run.length) return;
    const all = spaces();
    const active = all.find(s => s.active);
    if (!this.spaceId || space?.id !== this.spaceId || active?.id !== this.spaceId ||
        (active?.machine ?? null) !== this.machine) return;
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
