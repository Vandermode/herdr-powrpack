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
    this.spaceFolder = space?.folder;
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
    // The tmux list is sufficient for reconnecting. Agent discovery can
    // start a login shell, so let the menu respond before it completes.
    if (this.remote) cx.spawn(async cx => {
      this.sessionData = await this.listSessions(on);
      this.refreshSessions();
      cx.notify();
    });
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
      this.agentsReady = true;
      this.refreshSessions();
      cx.notify();
    });
  }

  refreshSessions() {
    if (!this.sessionData) return;
    try {
      this.sessions = persistentRows(this.failed ? [] : this.agents, this.sessionData,
        alias => protectedAccount("codex", alias, theme()));
    } catch { this.sessionError = "Invalid response from herdr-safe."; }
  }

  async listSessions(on) {
    try {
      const [cmd, ...args] = helper("list");
      const result = await exec(cmd, args, { on, timeout: 8000 });
      if (result.code === 0) {
        const data = JSON.parse(result.stdout);
        if (Array.isArray(data?.sessions)) {
          const pin = data.sharedCodex;
          // A space can retain its creation directory after the user changes projects.
          // An explicit machine-local space ID takes precedence over that stale folder.
          const matches = pin?.space === undefined ? pin?.folder === this.spaceFolder :
            typeof pin.space === "string" && /^sp[a-zA-Z0-9_-]{1,80}$/.test(pin.space) &&
            this.spaceId === this.machine + "/" + pin.space;
          if (this.remote && matches && typeof pin?.folder === "string" && pin.folder.startsWith("/") &&
              typeof pin.thread === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(pin.thread) &&
              ["ready", "joined", "busy", "offline", "unavailable"].includes(pin.state)) {
            this.sharedCodex = { folder: pin.folder, thread: pin.thread, state: pin.state,
              label: typeof pin.label === "string" ? pin.label.slice(0, 100) : "" };
          }
          return data;
        }
        throw new Error("Invalid tmux response");
      }
      this.sessionError = result.stderr.startsWith("herdr-safe: ")
        ? result.stderr.slice(12, 220).trim() : "Install herdr-safe on this machine and check tmux.";
    } catch { this.sessionError = "Cannot reach the remote tmux server."; }
    return null;
  }

  get useTmux() { return this.remote && !this.standard; }

  get tasks() { return detachedTasks(this.sessions); }

  get agentHeading() { return this.useTmux ? "Start an agent · tmux" : "Start an agent"; }

  get extraHeight() {
    return this.remote ? 62 + (this.sharedCodex ? 31 : 0) + (this.tasks.length ? 32 + this.tasks.reduce((n, row) => n + (row.threadTitle ? 46 : 31), 0) : 0) : 0;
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
    if (k === "S" && this.sharedCodex) {
      this.showShared(true, cx);
      return true;
    }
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
    const mode = h_flex().id("launch-mode").h(31).px(9).gap(10).rounded(7).items_center().flex_none()
      .text_color(t.foreground).hover(s => s.bg(t.selected)).on_click((_, cx) => this.toggleMode(cx))
      .child(svg("icons/shell.svg").size(14).text_color(t.foreground))
      .child(div().flex_1().child(this.standard ? "Use tmux" : "Use standard launch"))
      .child(div().text_size(11).text_color(t.dim).child("N"));
    if (!this.sharedCodex) return mode;
    const status = { busy: "In use", ready: "Ready", joined: "Join", offline: "Offline", unavailable: "Unavailable" };
    return v_flex().flex_none().w_full().child(h_flex().id("shared-codex").h(31).px(9).gap(10)
      .rounded(7).items_center().text_color(t.foreground).hover(s => s.bg(t.selected))
      .on_click((_, cx) => this.showShared(true, cx))
      .child(this.sessionIcon({ icon: "codex" }))
      .child(div().flex_1().child("Codex · shared"))
      .child(div().text_size(11).text_color(t.dim).child(status[this.sharedCodex.state]))
      .child(div().text_size(11).text_color(t.dim).child("S"))).child(mode);
  }

  showShared(visible, cx) {
    this.sharedVisible = visible;
    cx.notify();
  }

  launchShared() {
    const pin = this.sharedCodex, space = spaces().find(s => s.active);
    if (!pin || !["ready", "joined"].includes(pin.state) || !this.remote || !this.spaceId ||
        space?.id !== this.spaceId || space.machine !== this.machine || space.folder !== this.spaceFolder) return;
    const argv = [...protectedAccount("codex", "main", theme()), "--shared", "--resume", pin.thread];
    closeOverlay(props().overlay);
    run("tab.new", { space: space.id, folder: pin.folder, argv, name: "tmux · Codex · shared" });
  }

  renderShared() {
    const pin = this.sharedCodex, t = theme(), canOpen = ["ready", "joined"].includes(pin.state);
    const message = {
      busy: "Open in a separate client. Let its jobs finish, then quit Codex there and reopen this menu. Detaching keeps the thread locked.",
      offline: "Check the main Codex server on this machine, then reopen this menu.",
      unavailable: "The saved thread is missing, archived or in a different project.",
      ready: "Resume this thread on the same server as Codex desktop and Remote.",
      joined: "Join the same thread already open on the Codex server."
    };
    const button = (id, label, action) => h_flex().id(id).h(31).px(9).items_center()
      .border(1).border_color(t.border).rounded(6).cursor_pointer().hover(s => s.bg(t.selected))
      .on_click((_, cx) => action(cx)).child(label);
    return v_flex().id("shared-thread").track_focus(this.handle).w_full().p(13).gap(9)
      .text_size(13).bg(t.popover).text_color(t.foreground)
      .on_key_down((e, cx) => {
        if (e.key !== "enter" && e.key !== "escape") return;
        cx.stop_propagation();
        if (e.key === "escape") this.showShared(false, cx);
        else if (canOpen && !e.is_held && !Object.values(e.modifiers).some(Boolean)) this.launchShared();
      })
      .child(div().font_semibold().text_size(15).child("Codex · shared"))
      .child(div().truncate().child(pin.label || pin.thread))
      .child(div().text_color(t.dim).truncate().child("main · " + this.machine))
      .child(div().child(message[pin.state]))
      .child(h_flex().w_full().items_center()
        .child(button("shared-back", "Back", cx => this.showShared(false, cx))).child(div().flex_1())
        .when(canOpen, el => el.child(button("shared-open", "Open thread  ↵", () => this.launchShared()))));
  }

  reconnectRows() {
    const tasks = this.tasks;
    if (!tasks.length) return [];
    // New launch choices go below the targets that are already clickable.
    return [...tasks.map((row, i) => this.resumeRow("resume-" + i, row, true)),
      div().flex_none().px(9).pt(6).pb(3).text_size(11).text_color(theme().dim).child(this.agentHeading)];
  }

  resumeRow(id, row, compact = false) {
    const name = compact && row.name.length > 26 ? row.shortName : row.name;
    const t = theme();
    // Separate hit targets. The end button must never fire the resume action.
    const launch = h_flex().id(id).min_w(0).flex_1().h_full().px(9).gap(10).rounded(7).items_center()
      .hover(s => s.bg(t.selected)).cursor_pointer().tooltip(row.threadTitle || row.name)
      .on_click(() => { closeOverlay(props().overlay); this.openSession(row); })
      .child(this.sessionIcon(row).flex_none())
      .child(v_flex().min_w(0).flex_1()
        .child(div().truncate().text_color(t.foreground).child(row.threadTitle || name))
        .when(Boolean(row.threadTitle), el => el.child(div().truncate().text_size(11).text_color(t.muted).child(name))))
      .child(div().flex_none().text_size(11).text_color(t.dim).child(row.hint));
    const end = (_e, cx) => {
      cx.stop_propagation();
      if (!row.end || this.confirm) return;
      this.confirm = row;
      this.handle.focus();
      cx.notify();
    };
    return h_flex().h(row.threadTitle ? 46 : 31).w_full().flex_none().items_center().child(launch)
      .when(Boolean(row.end), el => el.child(h_flex().id("end-" + id).size(24).flex_none().mr(3)
        .items_center().justify_center().rounded(6).cursor_pointer().text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.blocked))
        .accessibility_label("End session " + row.name).tooltip("End session · " + row.name)
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation()).on_click(end)
        .child(svg("mods/pane/close.svg").size(13))));
  }

  sameSpace() {
    const active = spaces().find(s => s.active);
    return Boolean(this.spaceId && active?.id === this.spaceId && (active.machine ?? null) === this.machine);
  }

  dismissEnd(cx) {
    if (this.ending) return;
    this.confirm = null;
    this.endError = false;
    cx.notify();
  }

  endDetached(cx) {
    if (!this.confirm || this.ending || this.endError) return;
    const { name, token } = this.confirm.end;
    if (!this.remote || !this.sameSpace() || !this.sessions?.resume.some(
      row => row.end?.name === name && row.end.token === token)) {
      this.endError = true;
      cx.notify();
      return;
    }
    this.ending = true;
    cx.notify();
    cx.spawn(async cx => {
      try {
        const [cmd, ...args] = helper("end-detached", name, token);
        const res = await exec(cmd, args, { on: this.machine, timeout: 20000 });
        const data = res.code === 0 && JSON.parse(res.stdout);
        if (data.ended !== true || data.session !== name || data.token !== token) throw new Error("Changed");
        // Keep the menu open for another cleanup. Reassign R only after
        // the server confirms that this exact session has ended.
        this.sessionData.sessions = this.sessionData.sessions.filter(s => s.name !== name);
        this.refreshSessions();
        this.confirm = null;
      } catch {
        this.endError = true;
      }
      this.ending = false;
      cx.notify();
    });
  }

  renderEnd() {
    const row = this.confirm, t = theme(), canEnd = !this.ending && !this.endError;
    const button = (id, label, action, danger) => h_flex().id(id).h(31).px(9).items_center()
      .border(1).border_color(t.border).rounded(6).cursor_pointer().hover(s => s.bg(t.hover))
      .accessibility_label(label).text_color(danger ? t.blocked : t.foreground)
      .on_click((_e, cx) => action(cx)).child(label);
    return v_flex().id("end-detached").track_focus(this.handle).w_full().p(13).gap(8)
      .text_size(13).bg(t.popover).text_color(t.foreground)
      .on_key_down((e, cx) => {
        if (e.key !== "enter" && e.key !== "escape") return;
        cx.stop_propagation();
        if (e.key === "escape") this.dismissEnd(cx);
        else if (canEnd && !e.is_held && !Object.values(e.modifiers).some(Boolean)) this.endDetached(cx);
      })
      .child(div().font_semibold().text_size(15).child("End this session?"))
      .when(Boolean(row.threadTitle), el => el.child(div().truncate().tooltip(row.threadTitle).child(row.threadTitle)))
      .child(div().child(row.name))
      .child(div().text_color(t.muted).truncate().child(row.end.program + " · " + this.machine))
      .child(div().child(this.ending ? "Waiting for the session to exit…" : this.endError ?
        "Could not confirm the exit. Reopen the menu to check the session." :
        "Closes tmux and may interrupt running work. Separate background jobs can keep running."))
      .when(!this.ending, el => el.child(h_flex().w_full().mt(4).items_center()
        .child(button("cancel-end", this.endError ? "Dismiss" : "Cancel", cx => this.dismissEnd(cx)))
        .child(div().flex_1())
        .when(canEnd, buttons => buttons.child(button("confirm-end", "End session  ↵", cx => this.endDetached(cx), true)))));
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
    if (this.sharedVisible) return this.renderShared();
    if (this.confirm) return this.renderEnd();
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
        .child(label(resume.length ? "Reconnect on this machine" : "No persistent sessions yet"))
        .children(resume.map((row, i) => this.resumeRow("attach" + i, row)))
        .when(resume.some(row => row.hint === "Attached"),
          el => el.child(label("Opening an attached session shares its terminal.")))
        .child(div().h(1).mx(8).my(5).bg(t.border))
        .child(label("Start a new session"))
        .children(rows("start", start))
        .when(!this.agentsReady, el => el.child(label("Checking installed agents…")))
        .when(this.failed, el => el.child(label("Agent lookup failed. You can still reconnect."))));
  }

  launch(agent, space) {
    if (agent.unavailable || !Array.isArray(agent.run) || !agent.run.length) return;
    const all = spaces();
    if (space?.id !== this.spaceId || !this.sameSpace()) return;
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
