import { View, div, image } from "gpui-kit";
import { h_flex, v_flex, Input, InputState } from "gpui-base";
import { checking, closeOverlay, exec, focused, props, run, spaces, theme } from "herdr";
import { protectedAccount, switchrArgv } from "./switchr-machine.js";
import { accountFor, blocked, matches, refreshWriters, validate } from "./history.js";

const LOCAL_SWITCHR = "herdr-switchr";
const COUNT = 9;
const HEIGHT = 40;
const SCOPE = "SwitchrResume";
let keysBound = false;

function age(seconds) {
  const m = Math.floor((Date.now() / 1000 - seconds) / 60);
  return m < 1 ? "now" : m < 60 ? m + "m ago" : m < 1440 ? Math.floor(m / 60) + "h ago" : Math.floor(m / 1440) + "d ago";
}

export default class Resume extends View {
  init(_props, cx) {
    const space = spaces().find(s => s.active), focus = focused();
    this.space = space?.id;
    this.on = space?.machine ?? null;
    this.origin = space?.folder;
    const cwd = focus?.space === this.space && focus?.cwd?.startsWith("/") ? focus.cwd : this.origin;
    this.folder = cwd?.startsWith("/") ? cwd : null;
    this.all = !this.folder;
    this.data = { accounts: [], rows: [] };
    this.at = this.top = 0;
    this.query = "";
    this.handle = cx.focus_handle();
    this.input = InputState.new({ placeholder: "Search by title, folder or thread ID…" });
    this.input.on("change", (_e, cx) => {
      this.cancelOpen();
      this.query = this.input.value();
      this.at = this.top = 0;
      cx.notify();
    });
    this.input.on("submit", (_e, cx) => this.open(this.results()[this.at], cx));
    this.input.focus();
    if (checking()) return;
    if (!keysBound) {
      cx.bind_keys([
        { keystroke: "tab", action: "resumeAccount", context: SCOPE },
        { keystroke: "shift-tab", action: "resumeFolder", context: SCOPE }
      ]);
      keysBound = true;
    }
    cx.spawn(async cx => {
      try {
        const [command, ...args] = switchrArgv(LOCAL_SWITCHR, this.on, ["codex-history"]);
        const response = await exec(command, args, { on: this.on, timeout: 15000 });
        if (response.code !== 0) throw new Error("History unavailable");
        this.data = validate(JSON.parse(response.stdout));
        if (!this.data.rows.some(r => r.folder === this.folder)) this.all = true;
        // This timer belongs to the popup. Never repeat the full history query.
        cx.timer.every(2500, cx => {
          if (this.pending || this.finished || !this.here()) return;
          const held = this.results().slice(this.top, this.top + COUNT).filter(r => r.writer);
          if (held.length) this.checkLocks(held, null, cx);
        });
      } catch {
        this.error = "Could not read Codex history. Check Switchr and the signed-in accounts on this machine.";
      }
      this.loaded = true;
      cx.notify();
    });
  }

  results() {
    return matches(this.data.rows, this.query, this.all ? null : this.folder);
  }

  scope(all, cx) {
    this.cancelOpen();
    this.all = all || !this.folder;
    this.at = this.top = 0;
    this.input.focus();
    cx.notify();
  }

  choose(name, cx) {
    this.cancelOpen();
    this.choice = name;
    this.input.focus();
    cx.notify();
  }

  here() {
    const space = spaces().find(s => s.active);
    return this.space && space?.id === this.space && space.folder === this.origin
      && (space.machine ?? null) === this.on;
  }

  cancelOpen() {
    if (this.pending?.name) this.pending = null;
    this.problem = "";
  }

  open(row, cx) {
    if (!row || this.pending?.name || this.finished || !this.here()) return;
    const name = accountFor(row, this.data, this.choice);
    if (this.data.accounts.includes(name)) this.checkLocks([row], name, cx);
  }

  checkLocks(rows, name, cx) {
    // Explicit opens supersede any older poll. Never let a poll launch a tab.
    const request = this.pending = { name };
    const previous = rows.map(r => r.writer);
    if (name) cx.notify();
    cx.spawn(async cx => {
      let accounts;
      try {
        const [command, ...args] = switchrArgv(LOCAL_SWITCHR, this.on, ["codex-writers", ...rows.map(r => r.id)]);
        const reply = await exec(command, args, { on: this.on, timeout: 4500 });
        if (this.pending !== request || this.finished) return;
        if (reply.code !== 0) throw new Error("Lock check failed");
        accounts = refreshWriters(rows, JSON.parse(reply.stdout));
      } catch {
        if (this.pending !== request || this.finished) return;
        this.pending = null;
        this.problem = "Lock status unavailable  ·  Enter to retry";
        cx.notify();
        return;
      }
      this.pending = null;
      if (!name && !this.problem && rows.every((r, i) => r.writer === previous[i])) return;
      this.problem = "";
      const row = rows[0];
      if (name && this.here() && this.results()[this.at] === row) {
        if (!accounts.includes(name)) this.problem = "Account unavailable. Reopen Resume Codex.";
        else if (blocked(row, name)) this.choice = name;
        else {
          cx.notify();
          return this.launch(row, name);
        }
      }
      cx.notify();
    });
  }

  launch(row, name) {
    // Pass only verified IDs and profile names as argv. Never send a title
    // or a command string to the currently focused terminal.
    const argv = this.on
      ? [...protectedAccount("codex", name, theme()), "--resume", row.id]
      : switchrArgv(LOCAL_SWITCHR, null, ["run", "codex", name, "--", "resume", row.id]);
    this.finished = true;
    closeOverlay(props().overlay);
    run("tab.new", { space: this.space, folder: row.folder, argv,
      name: (this.on ? "tmux · " : "") + "Codex · " + name });
  }

  render() {
    const t = theme(), rows = this.results(), names = this.data.accounts;
    this.at = Math.max(0, Math.min(this.at, rows.length - 1));
    this.top = Math.max(0, Math.min(this.at, Math.max(this.top, this.at - COUNT + 1), Math.max(0, rows.length - COUNT)));
    const selected = rows[this.at], account = accountFor(selected, this.data, this.choice);
    const reason = this.pending?.name ? "Checking lock…" : this.problem || blocked(selected, account);
    const chip = (key, text, active, action) => div().id("history-" + key).h(25).flex_none()
      .px(10).rounded(6).flex().items_center().cursor_pointer().text_size(12)
      .bg(active ? t.selected : t.popover).text_color(active ? t.foreground : t.dim)
      .hover(el => el.bg(t.hover)).on_click((_e, cx) => action(cx)).child(text);
    const row = (r, i) => {
      const source = r.accounts.length > 1 ? "shared" : r.accounts[0];
      const owner = r.writer === "busy" ? "Locked" : r.writer ? "Locked by " + r.writer : "";
      return h_flex().id("history-" + r.id).h(HEIGHT).items_center().px(10).gap(10).rounded(7)
        .when(i + this.top === this.at, el => el.bg(t.selected))
        .hover(el => el.bg(t.hover)).cursor_pointer().on_click((_e, cx) => {
          if (this.at !== this.top + i) this.cancelOpen();
          this.at = this.top + i;
          cx.notify();
          this.open(r, cx);
        })
        .child(div().w(72).flex_none().text_size(11.5).text_color(source === "shared" ? t.dim : t.accent).child(source))
        .child(v_flex().flex_1().min_w(0)
          .child(div().truncate().text_color(t.foreground).child(r.title))
          .child(div().truncate().text_size(10.5).text_color(t.dim).child(r.id.slice(0, 8) + "  ·  " + r.folder)))
        .when(!!owner, el => el.child(div().text_size(11).text_color(t.dim).child(owner)))
        .child(div().w(105).flex_none().text_right().text_size(11).text_color(t.dim).child("Updated " + age(r.updated)));
    };
    const empty = this.error || (!this.loaded ? "Reading Codex history…" :
      this.all ? "No matching conversations." : "No matches in this folder. Try All folders.");
    return v_flex().id("switchr-resume").track_focus(this.handle).key_context(SCOPE).w_full().min_h(0)
      .p(16).gap(9).bg(t.popover).text_color(t.foreground).text_size(13)
      .on_action("resumeAccount", (_e, cx) => {
        cx.stop_propagation();
        if (names.length) this.choose(names[(names.indexOf(account) + 1) % names.length], cx);
      })
      .on_action("resumeFolder", (_e, cx) => {
        cx.stop_propagation();
        this.scope(!this.all, cx);
      })
      .on_key_down((e, cx) => {
        const key = e.key;
        if (key === "escape") {
          this.finished = true;
          return closeOverlay(props().overlay);
        }
        if (key === "down") this.at++;
        else if (key === "up") this.at--;
        else if (key === "pagedown") this.at += COUNT;
        else if (key === "pageup") this.at -= COUNT;
        else return;
        this.cancelOpen();
        cx.stop_propagation();
        cx.notify();
      })
      .child(h_flex().items_center().gap(7).h(26)
        .child(image("icons/codex.svg").size(17))
        .child(div().font_semibold().text_size(15).child("Resume Codex"))
        .child(div().flex_1().min_w(0).truncate().text_size(11.5).text_color(t.dim)
          .child(this.folder?.split("/").filter(Boolean).pop() || this.on || "This computer"))
        .when(!!this.folder, el => el.child(chip("here", "This folder", !this.all, cx => this.scope(false, cx))))
        .child(chip("all", "All folders", this.all, cx => this.scope(true, cx)))
        .child(div().ml(6).text_size(11).text_color(t.dim).child("Esc")))
      .child(h_flex().h(36).px(11).items_center().gap(8).border_1().border_color(t.accent).rounded(8).bg(t.background)
        .child(Input.new(this.input).flex_1().h_full().text_color(t.foreground))
        .child(div().text_size(11).text_color(t.dim).child(this.loaded ? String(rows.length) + (this.data.limited ? "+" : "") : "")))
      .child(v_flex().id("history-list").h(COUNT * HEIGHT).min_h(0).overflow_hidden()
        .on_scroll_wheel((e, cx) => {
          this.cancelOpen();
          this.top = Math.max(0, Math.min(this.top - Math.sign(e.delta.y), Math.max(0, rows.length - COUNT)));
          this.at = Math.max(this.top, Math.min(this.at, this.top + COUNT - 1));
          cx.notify();
        })
        .when(!rows.length, el => el.child(div().px(10).py(14).text_color(t.dim).child(empty)))
        .children(rows.slice(this.top, this.top + COUNT).map(row)))
      .child(h_flex().items_center().gap(6).h(28)
        .child(div().text_size(12).text_color(t.dim).child("Open with"))
        .children(names.map(n => chip(n, n, account === n, cx => this.choose(n, cx))))
        .child(div().flex_1().text_right().text_size(11.5).text_color(t.dim).child(reason ||
          (names.length === 1 ? "One account available  ·  Enter open" : "Tab account  ·  Shift Tab folders  ·  ↵ " +
            (selected?.writer === account && account ? "Join" : "Resume")))));
  }
}
