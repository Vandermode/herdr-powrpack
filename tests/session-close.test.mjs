import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// Exercise the actual mod callbacks with a deterministic, non-graphical host.
const source = readFileSync(new URL("../mods/switchr-sheet-addon/session-close.js", import.meta.url), "utf8")
  .replace(/import\s+\{[^}]+\}\s+from\s+"[^"]+";/g, "").replaceAll("export ", "");

function fixture(kind = "codex") {
  const tab = { id: "remote/tb1", name: "tmux · test", panes: 1, active: true, status: "working" };
  const space = { id: "remote/sp1", machine: "remote", active: true, name: "Test", tabs: [tab] };
  const pane = { pane: "remote/p1", tab: tab.id, terminal: "remote/t3" };
  const term = { address: pane.terminal, state: "live", pid: 71, created_ms: 500,
    foreground: { name: "tmux: client", pid: 75 }, argv: ["sh", "-c", "...", "herdr-safe", "new", kind] };
  const session = "herdr-test--" + (kind === "codex" ? "codex-main" : kind) + "--123456789abc";
  const record = { persistent: kind !== "shell", terminalPid: term.pid, persistentSession: session, threadTitle: "$(echo title)" };
  const token = "a".repeat(64);
  const calls = [], commands = [], dialogs = [], warnings = [], pending = [], buttons = {};
  let reply = async ended => ({ code: 0, stdout: JSON.stringify({ session, kind, token, ended }) });
  let keyDown, stopped = 0;
  const ctx = {
    stop_propagation() { stopped++; },
    focus_handle: () => ({ focus() {} }), notify() {},
    spawn(f) { pending.push(f(ctx)); }
  };
  function el() {
    let id;
    const node = new Proxy({}, { get: (_, k) => (...args) => {
      if (k === "id") id = args[0];
      if (k === "on_click") buttons[id] = () => args[0]({}, ctx);
      if (k === "on_key_down") keyDown = args[0];
      if (k === "when" && args[0]) args[1](node);
      return node;
    } });
    return node;
  }
  let keys = ["close-tab"];
  const host = {
    checking: () => false, spaces: () => [space], panes: () => [pane], terminals: () => [term],
    shared: () => ({ [term.address]: record }), theme: () => ({}), div: el, h_flex: el, v_flex: el,
    nextCommand: () => keys.length ? Promise.resolve(keys.shift()) : new Promise(() => {}),
    notify: n => warnings.push(n), run: (...args) => commands.push(args),
    openOverlay: spec => dialogs.push(spec), closeOverlay: () => {},
    exec: async (exe, args, opts) => {
      calls.push([exe, args, opts.on]);
      return reply(args[3] === "end");
    }
  };
  const api = new Function(...Object.keys(host), source + "\nreturn {requestTabClose, SessionClose, listenForClose};")(...Object.values(host));
  function request(expected) { api.requestTabClose(space.machine, space.id, tab.id, expected); }
  function open() {
    request();
    return new api.SessionClose(dialogs.at(-1).props, ctx);
  }
  function press(key = "enter", modifiers = {}, is_held = false) {
    const before = stopped;
    keyDown({ key, modifiers, is_held }, ctx);
    assert.equal(stopped, before + 1);
  }
  return { tab, term, pane, space, commands, dialogs, calls, record, ctx, warnings, buttons, press,
    request, open, api, next: () => pending.shift(), setReply: f => { reply = f; } };
}

test("plain Enter confirms a visible End once, with the same checks as a click", async () => {
  for (const kind of ["codex", "claude", "gemini", "grok", "shell"]) {
    const f = fixture(kind);
    const d = f.open();
    d.render(f.ctx);
    f.press();
    await f.next();
    f.press(); // The verified button hasn't rendered yet.
    d.render(f.ctx);
    f.press("enter", {}, true);
    for (const key of ["shift", "control", "alt", "platform", "function"]) f.press("enter", { [key]: true });
    assert.equal(f.calls.length, 1);
    f.press();
    f.press();
    f.buttons.end();
    assert.equal(d.state, "ending");
    await f.next();
    assert.deepEqual(f.calls.map(c => c[1][3]), ["close-info", "end"]);
    assert.deepEqual(f.commands, [["tab.close", { id: f.tab.id }]]);
  }
});

test("a renamed persistent terminal needs no agent badge; a stale reattach never ends a different shell", async () => {
  for (const mode of ["new", "attach", "share", "stale"]) {
    const f = fixture("shell");
    f.tab.name = "My builds";
    if (mode !== "new") f.term.argv.splice(-2, 2, mode === "share" ? "share" : "attach",
      mode === "stale" ? "herdr-test--shell--123456789def" : f.record.persistentSession);
    const d = f.open();
    await f.next();
    d.render(f.ctx);
    if (mode === "stale") {
      assert.equal(d.state, "unverified");
      assert.equal(f.buttons.end, undefined);
      f.press();
      assert.equal(f.calls.length, 1);
    } else {
      assert.equal(d.preview.label, "Terminal");
      assert.equal(d.state, "ready");
      assert.ok(f.buttons.end);
      f.buttons.keep();
      f.press();
      assert.deepEqual(f.commands, [["tab.close", { id: f.tab.id }]]);
      assert.deepEqual(f.calls.map(c => c[1][3]), ["close-info"]);
    }
  }
});

test("Enter cannot end a shared, split, changed or unverified shell", async () => {
  for (const mode of ["shared", "split", "changed", "old-helper", "cancel"]) {
    const f = fixture("shell");
    if (mode === "split") f.tab.panes = 2;
    if (mode === "shared") f.setReply(() => ({ code: 1 }));
    if (mode === "old-helper") f.setReply(() => ({ code: 0, stdout: "{}" }));
    const d = f.open();
    await f.next();
    d.render(f.ctx);
    if (mode === "changed") f.term.foreground.pid++;
    if (mode === "cancel") f.press("escape");
    f.press();
    assert.ok(f.calls.every(c => c[1][3] === "close-info"));
    assert.deepEqual(f.commands, []);
  }
});

test("closing during startup waits only for the original terminal and never queues Enter", async () => {
  for (const mode of ["ready", "replaced", "cancel", "timeout"]) {
    const f = fixture("shell");
    f.term.created_ms = Date.now();
    f.term.foreground = { pid: 71, name: "bash" };
    let tick = 0;
    f.ctx.sleep = async () => {
      if (++tick !== 2 || mode === "timeout") return;
      if (mode === "replaced") f.term.pid++;
      f.term.foreground = { pid: 75, name: "tmux: client" };
    };
    const d = f.open();
    d.render(f.ctx);
    assert.equal(d.state, "checking");
    assert.equal(f.buttons.end, undefined);
    f.press(mode === "cancel" ? "escape" : "enter");
    await f.next();
    assert.deepEqual(f.commands, []);
    if (mode === "ready") {
      assert.equal(d.state, "ready");
      assert.deepEqual(f.calls.map(c => c[1][3]), ["close-info"]);
      d.render(f.ctx);
      f.press();
      await f.next();
      assert.equal(f.calls[1][1][3], "end");
    } else {
      assert.equal(f.calls.length, 0);
      assert.notEqual(d.state, "ready");
    }
  }
  const exited = fixture("shell");
  exited.term.foreground = { pid: 71, name: "bash" };
  exited.request();
  assert.deepEqual(exited.commands, [["tab.close", { id: exited.tab.id }]]);
});

test("Escape, a changed client, and failed verification never let Enter end a session", async () => {
  for (const mode of ["cancel", "changed", "shared", "split", "failed"]) {
    const f = fixture();
    if (mode === "split") f.tab.panes = 2;
    if (mode === "shared") f.setReply(() => ({ code: 1 }));
    if (mode === "failed") f.setReply(() => { throw Error("offline"); });
    const d = f.open();
    await f.next();
    d.render(f.ctx);
    if (mode === "cancel") f.press("escape");
    if (mode === "changed") f.term.foreground.pid++;
    f.press();
    assert.ok(f.calls.every(c => c[1][3] === "close-info"));
    assert.deepEqual(f.commands, []);
  }
});

test("Cancel, keeping a session and direct tabs never call end", async () => {
  const f = fixture();
  const d = f.open();
  d.render(f.ctx);
  assert.equal(f.buttons.end, undefined);
  await f.next();
  d.render(f.ctx);
  f.buttons.cancel(); f.buttons.end();
  assert.deepEqual(f.commands, []);
  const next = f.open();
  await f.next();
  next.render(f.ctx);
  f.buttons.keep(); f.buttons.end();
  assert.deepEqual(f.commands, [["tab.close", { id: f.tab.id }]]);
  assert.deepEqual(f.calls.map(c => c[1][3]), ["close-info", "close-info"]);
  f.space.machine = null;
  f.request();
  assert.equal(f.commands.length, 2);
  const ordinary = fixture();
  ordinary.record.persistent = false;
  ordinary.term.argv = ["codex"];
  ordinary.term.foreground.name = "codex";
  ordinary.request();
  assert.equal(ordinary.commands.length, 1);
  assert.deepEqual(ordinary.dialogs, []);
});

test("keyboard and right-click use the same close flow, stale context menu cannot close a replacement", async () => {
  const f = fixture();
  f.api.listenForClose(f.ctx);
  await Promise.resolve();
  f.request([f.pane.terminal]);
  f.request(["remote/t2"]);
  assert.equal(f.dialogs.length, 2);
  assert.equal(f.dialogs[0].kind, "dialog");
  assert.deepEqual(f.dialogs[0], f.dialogs[1]);
  assert.equal(f.warnings.length, 1);
  assert.deepEqual(f.commands, []);
});

for (const kind of ["claude", "gemini", "codex", "grok", "shell"]) {
  test(kind + " ends only after an explicit click and a matching receipt", async () => {
    const f = fixture(kind);
    const d = f.open();
    await f.next();
    assert.equal(d.state, "ready");
    d.render(f.ctx);
    assert.equal(f.calls.length, 1);
    f.buttons.end(); f.buttons.end(); f.buttons.keep();
    assert.equal(d.state, "ending");
    assert.deepEqual(f.commands, []);
    await f.next();
    assert.deepEqual(f.calls.map(c => [c[0], c[1].slice(3), c[2]]), [
      ["sh", ["close-info", "t3", "71"], "remote"],
      ["sh", ["end", "t3", "71", "a".repeat(64)], "remote"]
    ]);
    assert.deepEqual(f.commands, [["tab.close", { id: "remote/tb1" }]]);
  });
}

test("stale preview, multi-pane tabs, missing helper and a shared session cannot trigger termination", async () => {
  for (const variant of ["changed", "multiple", "offline", "shared"]) {
    const f = fixture();
    if (variant === "multiple") f.tab.panes++;
    if (variant === "offline") f.setReply(() => { throw Error("offline"); });
    if (variant === "shared") f.setReply(() => ({ code: 1 }));
    const d = f.open();
    if (variant === "changed") f.record.persistentSession = "another";
    await f.next();
    d.render(f.ctx);
    assert.equal(f.buttons.end, undefined);
    d.end(f.ctx);
    assert.ok(f.calls.every(c => c[1][3] === "close-info"));
    assert.deepEqual(f.commands, []);
  }
});

test("client or tab replacement before end, during end and missing acknowledgement are safe", async () => {
  for (const variant of ["before", "during", "replaced", "failed"]) {
    const f = fixture();
    const d = f.open();
    await f.next();
    if (variant === "before") f.term.foreground.pid++;
    if (variant === "failed") f.setReply(() => ({ code: 0, stdout: "{}" }));
    d.end(f.ctx);
    if (variant === "during") f.term.foreground.pid++;
    if (variant === "replaced") f.pane.terminal = "remote/t9";
    await f.next();
    if (variant === "before") assert.equal(f.calls.length, 1);
    if (variant === "failed") assert.equal(d.state, "failed");
    assert.deepEqual(f.commands, []);
  }
});
