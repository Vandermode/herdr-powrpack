import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, spaces, panes, terminals, shared, nextCommand, theme, notify, run,
  openOverlay, closeOverlay, exec } from "herdr";

const LABEL = { shell: "Terminal", codex: "Codex", claude: "Claude Code", gemini: "Antigravity", grok: "Grok" };
const SESSION = /^herdr-[A-Za-z0-9_-]{1,28}--(shell|claude|gemini|grok|codex-([a-z0-9][a-z0-9-]{0,23}))--[0-9a-f]{12}$/;
const changed = () => notify({ title: "Tab changed", body: "Check the tab and try again.", level: "warning" });

// A badge or launcher can suggest showing the dialog. Only the fresh remote
// check can enable End session. No shell code or PID is taken from a tab title.
function capture(machine, source, tab) {
  const space = spaces().find(s => s.machine === machine && s.id === source);
  const current = space?.tabs.find(t => t.id === tab);
  if (!current) return null;
  const group = panes().filter(p => p.tab === tab);
  const all = terminals(), records = shared("switchr.agents");
  const ids = group.map(p => [p.pane, p.terminal]).sort();
  const base = { machine, source, tab, fingerprint: JSON.stringify(ids), space: space.name };
  for (const p of group) {
    const term = all.find(t => t.address === p.terminal);
    if (!term || term.state !== "live" || !term.address.startsWith(machine + "/")) continue;
    const record = records?.[term.address];
    const badge = record?.persistent && record.terminalPid === term.pid ? record : null;
    const args = Array.isArray(term.argv) ? term.argv : [];
    const attached = args.includes("herdr-safe") ? args.find(a => SESSION.test(a)) : undefined;
    const managed = args.includes("herdr-safe") && (attached ||
      (args.includes("new") && args.some(a => Object.hasOwn(LABEL, a))));
    if (!badge && !managed && !(term.foreground?.name === "tmux: client" && current.name.startsWith("tmux · "))) continue;
    // The launcher can still be the foreground shell just after tab.new.
    // Give it time to attach, without treating a later shell prompt as tmux.
    const starting = !!managed && term.foreground?.name !== "tmux: client" &&
      Math.abs(Date.now() - term.created_ms) < 10000;
    if (!starting && term.foreground?.name && term.foreground.name !== "tmux: client") continue;
    const address = term.address.slice(machine.length + 1);
    if (!/^t[0-9a-z]{1,24}$/.test(address) || !Number.isSafeInteger(term.pid) || term.pid < 2) continue;
    return { ...base, address, owner: term.pid, created: term.created_ms, client: term.foreground?.pid,
      multiple: group.length !== 1 || current.panes !== 1, busy: current.status === "working",
      starting, session: badge?.persistentSession || attached, title: badge?.threadTitle };
  }
  return base;
}

export function requestTabClose(machine, source, tab, expected) {
  const req = capture(machine, source, tab);
  if (!req || (expected && JSON.stringify(expected) !== JSON.stringify(
    panes().filter(p => p.tab === tab && p.terminal).map(p => p.terminal).sort()))) return changed();
  if (!machine || !req.address) return run("tab.close", { id: tab });
  openOverlay({ mod: "switchr-sheet-tabs", kind: "dialog", width: 440, props: { closeSession: req } });
}

export function listenForClose(cx) {
  if (checking()) return;
  cx.spawn(async () => {
    for (;;) {
      if (await nextCommand() !== "close-tab") continue;
      const space = spaces().find(s => s.active), tab = space?.tabs.find(t => t.active);
      if (tab) requestTabClose(space.machine, space.id, tab.id);
    }
  });
}

function sameTab(req, afterExit = false) {
  const now = capture(req.machine, req.source, req.tab);
  if (!now || now.fingerprint !== req.fingerprint) return false;
  const term = terminals().find(t => t.address === req.machine + "/" + req.address);
  if (!term || term.pid !== req.owner || term.created_ms !== req.created) return false;
  if (afterExit) return !term.foreground?.pid || term.foreground.pid === req.client ||
    (term.foreground.pid === req.owner && /^(ba|z|fi|da)?sh$/.test(term.foreground.name));
  return now.address === req.address && now.client === req.client && now.multiple === req.multiple &&
    (!req.session || !now.session || req.session === now.session);
}

async function remote(req, preview) {
  const args = ["-c", 'exec "$HOME/.local/bin/herdr-safe" "$@"', "herdr-safe",
    preview ? "end" : "close-info", req.address, String(req.owner)];
  if (preview) args.push(preview.token);
  const res = await exec("sh", args, { on: req.machine, timeout: preview ? 25000 : 10000 });
  if (res.code !== 0) throw new Error("Cannot verify session");
  const data = JSON.parse(res.stdout);
  const match = SESSION.exec(data.session);
  if (!match || data.kind !== (match[2] ? "codex" : match[1]) || !/^[a-f0-9]{64}$/.test(data.token) ||
      data.ended !== Boolean(preview) || (req.session && data.session !== req.session) ||
      (preview && (preview.token !== data.token || preview.session !== data.session))) throw new Error("Changed");
  return { ...data, label: LABEL[data.kind] + (match[2] ? " · " + match[2] : "") };
}

export class SessionClose {
  constructor(props, cx) {
    this.overlay = props.overlay;
    this.req = props.closeSession;
    this.focus = cx.focus_handle();
    this.focus.focus();
    this.state = this.req.multiple ? "multiple" : "checking";
    if (this.req.multiple || checking()) return;
    cx.spawn(async cx => {
      try {
        for (let i = 0; this.req.starting && i < 25; i++) {
          await cx.sleep(100);
          if (this.closed) return;
          const r = this.req, now = capture(r.machine, r.source, r.tab);
          if (!now || now.fingerprint !== r.fingerprint || now.address !== r.address ||
              now.created !== r.created || now.owner !== r.owner || now.multiple ||
              (r.session && r.session !== now.session)) throw new Error("Changed");
          this.req = now;
        }
        if (this.req.starting) throw new Error("Not attached");
        if (!sameTab(this.req)) throw new Error("Changed");
        this.preview = await remote(this.req);
        this.state = sameTab(this.req) ? "ready" : "unverified";
      } catch { this.state = "unverified"; }
      cx.notify();
    });
  }

  exit() { this.closed = true; closeOverlay(this.overlay); }

  keep() {
    if (this.closed || this.state === "ending" || this.state === "failed") return;
    this.exit();
    if (!sameTab(this.req)) return changed();
    run("tab.close", { id: this.req.tab });
  }

  end(cx) {
    if (this.closed || this.state !== "ready" || !this.preview) return;
    if (!sameTab(this.req)) { this.exit(); return changed(); }
    this.state = "ending";
    cx.notify();
    cx.spawn(async cx => {
      try {
        await remote(this.req, this.preview);
      } catch {
        this.state = "failed";
        cx.notify();
        return;
      }
      this.exit();
      // A direct terminal may have vanished already. Herdr's wrapper can
      // also leave the original tab at a shell prompt after tmux exits.
      if (sameTab(this.req, true)) run("tab.close", { id: this.req.tab });
    });
  }

  render(cx) {
    const t = theme(), r = this.req, canEnd = this.state === "ready", shell = this.preview?.kind === "shell";
    const button = (id, label, click, danger = false) => h_flex().id(id).h(32).px(12).rounded(7)
      .items_center().cursor_pointer().border(1).border_color(t.border)
      .text_color(danger ? t.blocked : t.foreground).hover(s => s.bg(t.hover))
      .accessibility_label(danger ? label + " (Enter)" : label).on_click((_e, cx) => click(cx)).child(label)
      .when(danger, el => el.gap(7).child(div().px(4).rounded(4).bg(t.selected)
        .text_color(t.muted).text_size(11).child("Enter")));
    const text = {
      checking: "Checking the remote session…",
      ready: shell ? "End session closes this shell and may interrupt running commands. Detached jobs can keep running."
        : "End session closes tmux and its foreground CLI. Saved history stays on disk.",
      multiple: "This tab has several panes. Closing it keeps tmux running and closes the other panes.",
      unverified: "This session is shared or could not be verified. You can close just this tab.",
      ending: shell ? "Waiting for the remote terminal to exit…" : "Waiting for the remote agent to exit…",
      failed: "Could not confirm the exit. Check the tab and the + menu before retrying."
    };
    const buttons = h_flex().w_full().gap(8).items_center().mt(6);
    if (this.state !== "ending") {
      buttons.child(button("cancel", this.state === "failed" ? "Dismiss" : "Cancel", () => this.exit()))
        .child(div().flex_1());
      if (canEnd) buttons.child(button("end", "End session", cx => this.end(cx), true));
      // Keep the non-destructive target under the pointer throughout lookup.
      if (this.state !== "failed") buttons.child(button("keep", r.multiple ? "Close tab" : "Keep running", () => this.keep()));
    }
    return v_flex().id("session-close").w_full().p(18).gap(10).track_focus(this.focus)
      .bg(t.popover).text_color(t.foreground).text_size(13)
      .on_key_down((e, cx) => {
        if (e.key === "enter") {
          cx.stop_propagation();
          // Only the visible End action can be confirmed. Never queue a press
          // during lookup or accept repeats from the menu that opened us.
          if (canEnd && !e.is_held && !Object.values(e.modifiers).some(Boolean)) this.end(cx);
        } else if (e.key === "escape") {
          cx.stop_propagation();
          if (this.state !== "ending") this.exit();
        }
      })
      .child(div().font_semibold().text_size(15).truncate().child("Close " + (this.preview?.label || "persistent tab") + "?"))
      .child(div().truncate().text_color(t.muted).child([r.space, r.title || r.machine].join(" · ")))
      .when(!shell && r.busy && this.state === "ready", el => el.child(div().font_medium().text_color(t.working)
        .child("This agent is working. Ending it may interrupt this task.")))
      .child(div().child(text[this.state]))
      .when(this.preview?.kind === "claude" && this.state === "ready", el => el.child(div().text_color(t.muted)
        .child("Separate Claude background jobs can keep running.")))
      .when(["checking", "ready", "unverified"].includes(this.state), el => el.child(div().text_color(t.muted)
        .child("Keep running closes this tab only. Reconnect from + → Persistent sessions.")))
      .child(buttons);
  }
}
