import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as tick } from "node:timers/promises";
import vm from "node:vm";
import * as sessions from "../mods/switchr-new-menu/persistent.js";
import * as accounts from "../mods/switchr-new-menu/accounts.js";
import * as machine from "../mods/powr/switchr-machine.js";

const source = readFileSync(new URL("../mods/switchr-new-menu/main.js", import.meta.url), "utf8")
  .replace(/^import [^;]+;/gm, "").replace("export default class SwitchrMenu", "this.Menu = class SwitchrMenu");
const name = "herdr-project--codex-main--123456abcdef";
const ok = data => ({ code: 0, stdout: JSON.stringify(data) });
const list = ok({ sessions: [{ name, attached: false }, { name: name + "!", attached: false }] });
const programs = [{ key: "codex", installed: true, run: ["codex"] }];
const aliases = ok([{ kind: "codex", name: "main" }]);

function fixture(id = "remote/proj") {
  const space = { id, folder: "/project", active: true, machine: "remote" };
  const commands = [], frames = [], pending = [], ends = [], clicks = new Map();
  let keyDown;
  const receipt = Promise.withResolvers();
  function element() {
    let id;
    const node = new Proxy({}, { get: (_, prop) => (...args) => {
      if (prop === "when" && args[0]) args[1](node);
      if (prop === "id") id = args[0];
      if (prop === "on_click") clicks.set(id, args[0]);
      if (prop === "on_key_down") keyDown = args[0];
      return node;
    }});
    return node;
  }
  const tmux = Promise.withResolvers(), agents = Promise.withResolvers(), users = Promise.withResolvers();
  const host = { ...sessions, ...accounts, ...machine, NativeMenu: class {}, theme: () => ({}),
    h_flex: element, v_flex: element, div: element, svg: element, image: element,
    props: () => ({}), checking: () => false, spaces: () => [space], shared: () => ({ switchr: true }),
    knownAgents: () => agents.promise, closeOverlay() {}, run: (key, value) => commands.push([key, value]),
    exec: (_, args, opts) => {
      assert.equal(opts.on, "remote");
      if (args.includes("end-detached")) {
        ends.push(args);
        return receipt.promise;
      }
      return args.includes("herdr-safe") ? tmux.promise : users.promise;
    } };
  vm.runInNewContext(source, host);
  const menu = new host.Menu();
  const cx = { stop_propagation() {}, focus_handle: () => ({ focus() {} }), spawn: task => pending.push(task(cx)),
    notify: () => frames.push([menu.tasks.length, menu.agentChoices().length]) };
  menu.init({}, cx);
  return { menu, cx, tmux, agents, users, space, commands, frames, ends, receipt, clicks,
    click: id => clicks.get(id)({}, cx), key: (key, extra) => keyDown({ key, modifiers: {}, ...extra }, cx),
    done: () => Promise.all(pending) };
}

test("R works as soon as tmux replies, before either program or account discovery", async () => {
  const f = fixture();
  f.tmux.resolve(list);
  await tick();
  assert.deepEqual(f.frames, [[1, 0]]);
  assert.equal(f.menu.remoteKey("r"), true);
  assert.equal(f.commands[0][0], "tab.new");
  assert.deepEqual(f.commands[0][1].argv, sessions.helper("attach", name));
  f.agents.resolve(programs);
  await tick();
  assert.equal(f.menu.agentChoices().length, 0);
  f.users.resolve(aliases);
  await f.done();
  assert.deepEqual(f.frames.at(-1), [1, 1]);
  assert.deepEqual(f.menu.agentChoices()[0].run, sessions.helper("new", "codex", "main"));
  f.space.machine = "another";
  f.menu.openSession(f.menu.tasks[0]);
  assert.equal(f.commands.length, 1);
});

test("accounts arriving first cannot launch without tmux, failed accounts do not block resume", async () => {
  for (const response of [aliases, { code: 1 }]) {
    const f = fixture();
    f.agents.resolve(programs);
    f.users.resolve(response);
    await tick();
    assert.equal(f.menu.remoteKey("R"), false);
    assert.equal(f.menu.agentChoices().length, 0);
    f.tmux.resolve(list);
    await f.done();
    assert.equal(f.menu.tasks.length, 1);
    assert.equal(f.menu.remoteKey("R"), true);
    assert.deepEqual(f.commands[0][1].argv, sessions.helper("attach", name));
    assert.equal(f.menu.agentChoices()[0].unavailable === true, response.code !== 0);
  }
});

const endToken = "3".repeat(64);
const row = { name, threadTitle: "title is display only", attached: false, program: "codex", endToken };
const other = { name: "herdr-other--shell--abcdef123456", attached: false };

test("end button requires explicit confirmation, Esc cancels, success retains the next R target", async () => {
  const f = fixture();
  f.tmux.resolve(ok({ sessions: [row, other] }));
  await tick();
  f.menu.reconnectRows();
  assert.ok(!f.clicks.has("end-resume-1"));
  f.click("end-resume-0");
  f.menu.render();
  f.key("enter", { is_held: true });
  f.key("enter", { modifiers: { control: true } });
  f.key("escape");
  assert.equal(f.menu.confirm, null);
  assert.equal(f.ends.length, 0);
  f.click("end-resume-0");
  f.menu.render();
  f.key("enter");
  f.click("confirm-end");
  assert.equal(f.ends.length, 1);
  assert.deepEqual(Array.from(f.ends[0]), sessions.helper("end-detached", name, endToken).slice(1));
  assert.equal(f.commands.length, 0);
  assert.equal(f.menu.tasks.length, 2);
  f.receipt.resolve(ok({ session: name, token: endToken, ended: true }));
  f.agents.resolve([]);
  await f.done();
  assert.equal(f.menu.confirm, null);
  assert.equal(f.menu.tasks.length, 1);
  assert.equal(f.menu.tasks[0].hint, "R");
  assert.deepEqual(f.menu.tasks[0].run, sessions.helper("attach", other.name));
});

test("changed space or incorrect receipt never removes a row, attached sessions have no end button", async () => {
  for (const changed of [true, false]) {
    const f = fixture();
    f.tmux.resolve(ok({ sessions: [row, { ...row, name: other.name, attached: true }] }));
    f.agents.resolve([]);
    await f.done();
    assert.equal(f.menu.sessions.resume[1].end, undefined);
    f.menu.reconnectRows();
    f.click("end-resume-0");
    f.menu.render();
    if (changed) f.space.id = "remote/other";
    f.click("confirm-end");
    f.receipt.resolve(ok({ session: other.name, token: endToken, ended: true }));
    await f.done();
    assert.equal(f.ends.length, changed ? 0 : 1);
    assert.equal(f.menu.endError, true);
    assert.equal(f.menu.tasks.length, 1);
    assert.equal(f.commands.length, 0);
  }
});

test("S previews the pinned project and Enter joins only an available main thread", async () => {
  const thread = "12345678-1234-1234-1234-123456789abc";
  for (const state of ["busy", "offline", "unavailable", "ready", "joined"]) {
    const f = fixture();
    f.tmux.resolve(ok({ sessions: [], sharedCodex: { state, thread, folder: "/project", label: "--last" } }));
    await tick();
    assert.equal(f.menu.remoteKey("s", f.cx), true);
    f.menu.render();
    assert.equal(f.commands.length, 0);
    f.key("enter", { is_held: true });
    assert.equal(f.commands.length, 0);
    f.key("enter");
    if (state === "ready" || state === "joined") {
      assert.equal(f.commands.length, 1);
      assert.equal(f.commands[0][0], "tab.new");
      assert.equal(f.commands[0][1].folder, "/project");
      assert.deepEqual([...f.commands[0][1].argv],
        [...machine.protectedAccount("codex", "main", {}), "--shared", "--resume", thread]);
    } else {
      assert.equal(f.commands.length, 0);
      assert.equal(f.clicks.has("shared-open"), false);
    }
  }
});

test("the shared shortcut rejects foreign spaces, arbitrary IDs and stale menu targets", async () => {
  const pin = { folder: "/project", state: "ready", thread: "12345678-1234-1234-1234-123456789abc" };
  for (const change of [{ folder: "/other" }, { thread: "--last" }, { state: "unknown" }]) {
    const f = fixture();
    f.tmux.resolve(ok({ sessions: [], sharedCodex: { ...pin, ...change } }));
    await tick();
    assert.equal(f.menu.remoteKey("s", f.cx), false);
  }
  for (const change of [{ machine: "other" }, { folder: "/other" }, { id: "other" }]) {
    const f = fixture();
    f.tmux.resolve(ok({ sessions: [], sharedCodex: pin }));
    await tick();
    f.menu.modeRow();
    f.click("shared-codex");
    f.menu.render();
    Object.assign(f.space, change);
    f.click("shared-open");
    assert.equal(f.commands.length, 0);
  }
});

test("a machine-local space pin overrides a stale folder without leaking into other spaces", async () => {
  const thread = "12345678-1234-1234-1234-123456789abc";
  const result = ok({ sessions: [], sharedCodex: { thread, state: "ready", space: "sp123", folder: "/actual" } });
  const f = fixture("remote/sp123");
  f.tmux.resolve(result);
  await tick();
  assert.equal(f.menu.remoteKey("s", f.cx), true);
  f.menu.render();
  f.key("enter");
  assert.equal(f.commands[0][1].space, "remote/sp123");
  assert.equal(f.commands[0][1].folder, "/actual");
  const other = fixture("remote/sp456");
  other.tmux.resolve(result);
  await tick();
  assert.equal(other.menu.remoteKey("s", other.cx), false);
});
