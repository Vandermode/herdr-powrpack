import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { closeOverlay, exec, props, run, spaces, window } from "herdr";
import { switchrArgv } from "./switchr-machine.js";

// No machine is contacted before the person chooses it. The helper itself
// must already be provisioned against an approved local Core on that host.
function command(machine, args) {
  const shell = ["sh", "-c", 'exec "$HOME/.local/bin/powr-mobile" "$@"', "powr-mobile", ...args];
  if (machine) return exec(shell[0], shell.slice(1), { on: machine, timeout: 12000 });
  if (window()?.platform === "windows") return exec("wsl.exe", ["--exec", ...shell], { timeout: 12000 });
  return exec(shell[0], shell.slice(1), { timeout: 12000 });
}

// Draw the matrix in memory. An invitation never becomes a file in the mod
// directory or an entry in Herdr's persistent shared state.
function qr(rows) {
  const unit = Math.max(2, Math.min(4, Math.floor(250 / rows.length)));
  const block = v_flex().flex_none().bg("#ffffff");
  for (const row of rows) {
    const line = h_flex().h(unit).flex_none();
    for (const run of row.match(/0+|1+/g) ?? []) {
      line.child(div().w(unit * run.length).h(unit).flex_none()
        .bg(run[0] === "1" ? "#000000" : "#ffffff"));
    }
    block.child(line);
  }
  return block;
}

export class MobileRelay {
  constructor() {
    this.machine = undefined;
    this.serial = 0;
    this.workspaces = [];
    this.status = null;
    this.ticket = null;
    this.busy = false;
    this.message = "";
  }
  leave() { this.serial++; this.ticket = null; this.busy = false; }
  async call(args, machine) {
    const r = await command(machine, args);
    if (r.code !== 0) throw new Error(args[0] === "spaces"
      ? "Provision powr-mobile on this machine to select a workspace." : "The relay could not complete this action.");
    return JSON.parse(r.stdout);
  }
  act(args, cx) {
    if (this.busy || this.machine === undefined) return;
    this.busy = true;
    const serial = ++this.serial, machine = this.machine;
    const read = a => this.call(a, machine);
    this.message = "";
    if (args[0] !== "refresh") this.ticket = null;
    cx.notify();
    cx.spawn(async cx => {
      try {
        const result = args[0] === "refresh" ? null : await read(args);
        const status = await read(["status"]);
        const list = status.active ? [] : await read(["spaces"]);
        if (serial !== this.serial) return;
        if (this.ticket && (status.devices ?? []).some(d => !(this.status?.devices ?? []).some(old => old.credential_id === d.credential_id))) this.ticket = null;
        this.status = status;
        this.workspaces = list;
        if (args[0] === "pair") this.ticket = result;
        if (!status.active || Date.parse(this.ticket?.expires ?? "") <= Date.now()) this.ticket = null;
      } catch (error) {
        if (serial !== this.serial) return;
        this.message = error.message;
        this.ticket = null;
      } finally {
        if (serial === this.serial) { this.busy = false; cx.notify(); }
      }
    });
  }
  choose(machine, cx) {
    this.leave(); this.machine = machine; this.status = null; this.workspaces = [];
    this.act(["refresh"], cx);
  }
  render(t, button, switchr) {
    const page = v_flex().id("powr-mobile-controls").flex_1().min_h(0).overflow_y_scroll().gap(8);
    const text = value => div().text_size(12).text_color(t.dim).child(value);
    page.child(button(t, "remote-workspace-open", "Open Remote Workspace", () => {
      const local = spaces().find(s => !s.machine);
      if (local) {
        const overlay = props()?.overlay;
        if (overlay) closeOverlay(overlay);
        run("tab.new", {space:local.id, name:"Remote Control", mod:"remote-control"});
      } else run("mod.open", {name:"remote-control"});
    }));
    const buttons = h_flex().gap(6);
    const machines = [...new Set(["", ...spaces().map(s => s.machine).filter(Boolean)])];
    for (const [i, m] of machines.entries()) {
      buttons.child(button(t, "mobile-host-" + i, (this.machine === m ? "✓ " : "") + (m || "This computer"),
        cx => this.choose(m, cx)));
    }
    page.child(text("Share from a host")).child(buttons);
    if (this.machine === undefined) return page;
    if (this.status?.active) {
      const title = this.status.workspaceName ? this.status.workspaceName + " · " + this.status.workspace : this.status.workspace;
      page.child(text((this.status.ready ? "Sharing " : "Connecting · ") + title));
      const id = this.machine ? this.machine + "/" + this.status.workspace : this.status.workspace;
      const space = spaces().find(s => s.id === id && (s.machine || "") === this.machine);
      if (space) {
        page.child(text("Start a shareable session here"));
        const launches = h_flex().gap(6);
        for (const [kind, name] of [["codex", "Codex"], ["claude", "Claude"], ["agy", "Antigravity"]]) {
          launches.child(button(t, "mobile-launch-" + kind, name, () =>
            run("tab.new", {space: space.id, name, argv: switchrArgv(switchr, this.machine, ["shareable", kind])})));
        }
        page.child(launches);
      }
      const controls = h_flex().gap(6);
      if (this.status.ready) controls.child(button(t, "mobile-pair", "Pair device", cx => this.act(["pair"], cx)));
      page.child(controls.child(button(t, "mobile-stop", "Stop sharing", cx => this.act(["stop"], cx))));
      const ticket = this.ticket;
      if (ticket && Date.parse(ticket.expires) > Date.now()) {
        page.child(button(t, "remote-copy-pairing", "Copy pairing link", cx => {
          if (this.ticket !== ticket || !this.status?.ready || Date.parse(ticket.expires) <= Date.now()) return;
          if (!/^https:\/\/vandermode\.github\.io\/herdr-mobile-relay\/#pair=[A-Za-z0-9_-]+$/.test(ticket.pairing)) return;
          cx.write_to_clipboard(ticket.pairing);
          this.message = "Pairing link copied. Use Pair from Clipboard in Herdr on the other device.";
          cx.notify();
        })).child(qr(ticket.qr));
      }
      for (const d of this.status.devices ?? []) if (!d.revoked) {
        page.child(h_flex().gap(6).child(text(d.name + " · " + d.credential_id.slice(-6)))
          .child(button(t, "mobile-revoke-" + d.credential_id, "Revoke", cx => this.act(["revoke", d.credential_id], cx))));
      }
    } else if (this.workspaces.length) {
      page.child(text("Choose a workspace to share"));
      for (const s of this.workspaces) {
        const id = this.machine ? this.machine + "/" + s.id : s.id;
        const name = s.name || spaces().find(row => row.id === id && (row.machine || "") === this.machine)?.name || "";
        page.child(button(t, "mobile-workspace-" + s.id, (name || "Workspace") + " · " + s.id.slice(-6),
          cx => this.act(name ? ["start", s.id, name] : ["start", s.id], cx)));
      }
    } else if (!this.message && !this.busy) page.child(text("No workspaces on the configured Core."));
    if (this.message) page.child(text(this.message));
    return page;
  }
}
