import { div, svg } from "gpui-kit";
import { h_flex, v_flex, InputState, Input, ScrollHandle } from "gpui-base";
import { spaces, panes, theme, shared, setShared, openOverlay, closeOverlay, run, exec, notify } from "herdr";
import worker from "./move-worker.js";
import { requestTabClose } from "./session-close.js";

const DRAG = "powr.tabDrag";
const MOD = "switchr-sheet-tabs";
const icon = name => svg("mods/workspace-chrome/" + name + ".svg").size(14).flex_none();

function capture(space, tab) {
  return { machine: space.machine, source: space.id, tab: tab.id,
    terminals: panes().filter(p => p.tab === tab.id && p.terminal).map(p => p.terminal).sort() };
}

export function openTabMenu(space, tab) {
  openOverlay({ mod: MOD, kind: "popup", width: 246, props: { moveTab: capture(space, tab) } });
}

// Spacr can acknowledge a drop, but only the tab strip which saw the original
// press AND the matching release can authorize it. Shared state survives restarts.
export class SheetDrag {
  start(space, tab, e) {
    this.cancel();
    if (e.click_count === 1) this.press = { space, tab, point: e.position };
  }

  cancel() {
    if (this.token && shared(DRAG)?.token === this.token) setShared(DRAG, null);
    this.press = this.token = null;
  }

  track(e) {
    if (!this.press) return;
    if (e.pressed_button !== "left") return this.cancel();
    const { point, space, tab } = this.press;
    if (this.token || Math.hypot(e.position.x - point.x, e.position.y - point.y) < 6) return;
    this.token = Date.now() + "-" + Math.random();
    this.press.request = capture(space, tab);
    setShared(DRAG, { token: this.token, machine: space.machine, source: space.id, until: Date.now() + 30000 });
  }

  release(e, cx) {
    const token = this.token, request = this.press?.request;
    this.press = this.token = null;
    if (!token || !request) return;
    // Window observers can fire before the Space row receives mouse-up.
    cx.timer.after(25, () => {
      const drop = shared(DRAG);
      if (drop?.token !== token) return;
      setShared(DRAG, null);
      if (!drop.target || drop.until < Date.now() || drop.x !== e.position.x || drop.y !== e.position.y) return;
      if (drop.target === request.source) return;
      if (!spaces().some(s => s.id === drop.target && s.machine === request.machine)) {
        notify({ title: "Move to Space", body: "Choose a space on the same machine.", level: "warning" });
        return;
      }
      openOverlay({ mod: MOD, kind: "popup", width: 264, props: { moveTab: request, drop: drop.target } });
    });
  }
}

export class MoveMenu {
  constructor(props, cx) {
    this.overlay = props.overlay;
    this.req = props.moveTab;
    this.page = "menu";
    this.at = 0;
    this.focus = cx.focus_handle();
    this.focus.focus();
    this.scroll = ScrollHandle.new();
    if (props.drop) this.choose(props.drop, cx);
  }

  exit() { closeOverlay(this.overlay); }

  pageTo(page, cx) {
    this.at = 0;
    this.page = page;
    if (page === "new") {
      this.input = InputState.new({ placeholder: "Space name" });
      this.input.on("submit", (_e, cx) => this.choose(null, cx));
      this.input.focus();
    } else this.focus.focus();
    cx.notify();
  }

  source() {
    const r = this.req;
    return spaces().find(s => s.id === r.source && s.machine === r.machine && s.tabs.some(t => t.id === r.tab));
  }

  choose(target, cx, confirmed = false) {
    if (this.page === "busy" || target === this.req.source) return;
    const source = this.source();
    const name = this.input?.value().trim();
    if (!source || (target !== null && !spaces().some(s => s.id === target && s.machine === this.req.machine))) {
      notify({ title: "Move to Space", body: "The tab or space changed. Reopen the menu.", level: "warning" });
      return this.exit();
    }
    if (target === null && (!name || name.length > 100)) {
      this.problem = "Enter a name of 1 to 100 characters.";
      cx.notify();
      return;
    }
    if (source.tabs.length === 1 && !confirmed) {
      this.target = target;
      return this.pageTo("last", cx);
    }
    const request = { ...this.req, target, name, closeEmpty: confirmed };
    this.pageTo("busy", cx);
    cx.spawn(async cx => {
      try {
        const result = await exec("python3", ["-I", "-c", worker, JSON.stringify(request)], { timeout: 18000 });
        const reply = JSON.parse(result.stdout);
        if (reply.error || !reply.target) {
          notify({ title: "Move to Space", body: reply.error || "Could not move this tab.", level: "error" });
          return this.exit();
        }
        if (reply.warning) notify({ title: "Move to Space", body: reply.warning, level: "warning" });
        this.moved = reply.target;
        cx.notify();
        this.wait = cx.timer.after(5000, () => {
          if (!this.finished) {
            notify({ title: "Tab moved", body: "Waiting for Herdr to refresh the layout." });
            this.exit();
          }
        });
      } catch {
        notify({ title: "Move unconfirmed", body: "Check the tab location, Python 3 and the Core connection.", level: "error" });
        this.exit();
      }
    });
  }

  rows() {
    const r = this.req;
    const act = (cmd, args) => () => { this.exit(); run(cmd, args); };
    if (this.page === "menu") return [
      ["Rename", "square-pen", act("tab.rename", { id: r.tab })],
      ["New tab", "plus", act("tab.new", { space: r.source })],
      ["Move to Space", "folder", cx => this.pageTo("spaces", cx), "›"],
      ["Close", "x", () => {
        this.exit();
        requestTabClose(r.machine, r.source, r.tab, r.terminals);
      }, "", true],
    ];
    if (this.page === "last") return [
      ["Cancel", "x", () => this.exit()],
      ["Move tab", "folder", cx => this.choose(this.target, cx, true)],
    ];
    if (this.page === "new") return [["Create and move", "folder-plus", cx => this.choose(null, cx)]];
    const options = spaces().filter(s => s.machine === r.machine);
    return [["Move to Space", "chevron-left", cx => this.pageTo("menu", cx)],
      ...options.map(s => {
        const duplicate = options.some(o => o.id !== s.id && o.name === s.name);
        const here = s.id === r.source;
        return [s.name, here ? "check" : "folder", here ? null : cx => this.choose(s.id, cx),
          duplicate ? "#" + s.index : "", false, s.folder];
      }),
      ["New Space…", "folder-plus", cx => this.pageTo("new", cx), "", true]];
  }

  render(cx) {
    const t = theme();
    const root = v_flex().id("move-menu").w_full().min_h(0).p(5).text_size(12.8).bg(t.popover).text_color(t.foreground);
    if (this.page === "busy") {
      if (this.moved && !this.finished && spaces().some(s => s.id === this.moved && s.tabs.some(t => t.id === this.req.tab))) {
        this.finished = true;
        this.wait?.cancel();
        this.exit();
        run("tab.select", { id: this.req.tab });
      }
      return root.child(h_flex().h(34).items_center().px(9).gap(8)
        .child(icon("spinner").spin(900)).child("Moving tab…"));
    }
    if (this.page === "last") {
      const target = spaces().find(s => s.id === this.target)?.name ?? this.input?.value().trim();
      root.child(div().p(9).font_semibold().truncate().child("Move to " + (target || "space") + "?"))
        .child(div().px(9).pb(7).child("Moving the last tab will close the empty source space."));
    }
    if (this.page === "new") {
      root.child(div().p(8).font_semibold().child("New Space"))
        .child(div().mx(6).mb(6).px(8).h(32).rounded(6).border(1).border_color(t.accent)
          .child(Input.new(this.input).h_full().text_color(t.foreground)));
      if (this.problem) root.child(div().px(7).text_size(11).text_color(t.muted).child(this.problem));
    }
    const items = this.rows();
    const long = items.length > 9;
    if (this.page !== "new") root.track_focus(this.focus).on_key_down((e, cx) => {
      if (e.key === "escape") this.exit();
      else if (e.key === "left" && this.page === "spaces") this.pageTo("menu", cx);
      else if (e.key === "right" && this.page === "menu" && this.at === 2) this.pageTo("spaces", cx);
      else if (e.key === "up" || e.key === "down") {
        do { this.at = (this.at + (e.key === "up" ? items.length - 1 : 1)) % items.length; } while (!items[this.at][2]);
        if (long) this.scroll.scroll_to_item(this.at);
      } else if (e.key === "enter") items[this.at]?.[2]?.(cx);
      else return;
      cx.stop_propagation();
      cx.notify();
    });
    return root.when(long, el => el.h(310).overflow_y_scrollbar().mode("hover").track_scroll(this.scroll))
      .children(items.map(([label, glyph, action, hint, rule, folder], i) =>
        h_flex().id("choice-" + i).flex_none().h(32).px(9).gap(9).items_center().rounded(6)
          .when(rule, el => el.mt(4).border_t_1().border_color(t.border))
          .when(!action, el => el.text_color(t.dim))
          .when(!!folder, el => el.tooltip(folder))
          .when(!!action, el => el.cursor_pointer()
            .when(this.at === i, el => el.bg(t.selected))
            .hover(s => s.bg(t.hover))
            .on_hover((on, cx) => { if (on && this.at !== i) { this.at = i; cx.notify(); } })
            .on_click((_e, cx) => action(cx)))
          .child(icon(glyph).text_color(t.muted))
          .child(div().flex_1().min_w(0).truncate().child(label))
          .when(!!hint, el => el.child(div().text_color(t.dim).child(hint)))));
  }
}
