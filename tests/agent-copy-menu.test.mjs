import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import { agentCopyOptions, terminalRoute } from "../mods/powr/switchr-machine.js";

// Exercise the installed-view code with a fake clipboard. Account discovery
// stays pending and no shell, network or terminal actions are available.
const source = await readFile(new URL("../mods/powr/main.js", import.meta.url), "utf8");
const view = source.replace(/^import [^;]+;/gm, "").replace("export default class Powr", "this.Powr = class Powr");

function popup() {
  const target = { role: "account", address: "lab/t43", app: "codex", pane: "right", overlay: "menu" };
  const live = [{ address: "t43", app: "codex", pane: "left", focused: true }, { ...target }];
  const buttons = new Map(), writes = [], notices = [], closed = [];
  function el() {
    let id;
    const element = new Proxy({}, {get: (_, key) => (...args) => {
      if (key === "id") id = args[0];
      if (key === "on_click") buttons.set(id, args[0]);
      return element;
    }});
    return element;
  }
  const host = { View: class {}, home: () => "/test", props: () => target, agents: () => live,
    shared: () => null, notify: n => notices.push(n), closeOverlay: id => closed.push(id),
    div: el, h_flex: el, v_flex: el, agentCopyOptions, terminalRoute };
  vm.runInNewContext(view, host);
  const cx = { spawn() {}, notify() {}, write_to_clipboard: value => writes.push(value) };
  const panel = new host.Powr();
  panel.init({}, cx);
  function click(id) {
    buttons.clear();
    panel.renderAccountMenu({});
    buttons.get("agent-copy-" + id)({}, cx);
  }
  return { panel, live, writes, notices, closed, click };
}

test("copy uses the right-clicked row while checking, after an error and on launch-only Codex", () => {
  for (const mode of ["loading", "unavailable", "launchOnly"]) {
    const { panel, writes, notices, closed, click } = popup();
    if (mode === "unavailable") panel.menuNote = "Cannot list accounts";
    if (mode === "launchOnly") {
      panel.agent = { kind: "codex", account: "main", launchOnly: true };
      panel.menuAccounts = [];
    }
    click("address");
    assert.deepEqual(writes, ["hc read --lines 100 lab/t43"]);
    assert.equal(notices[0].title, "hc read command copied");
    assert.equal(notices[0].body, writes[0]);
    assert.deepEqual(closed, ["menu"]);
  }
  const { click, writes } = popup();
  click("id");
  assert.deepEqual(writes, ["hc read --lines 100 t43"]);
});

test("closing or replacing the clicked agent leaves the clipboard alone", () => {
  for (const change of [rows => rows.pop(), rows => rows[1].app = "claude-code", rows => rows[1].pane = "new"]) {
    const { live, writes, notices, click } = popup();
    change(live);
    click("id");
    assert.deepEqual(writes, []);
    assert.equal(notices[0].level, "warning");
  }
});
