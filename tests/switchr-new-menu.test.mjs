import assert from "node:assert/strict";
import test from "node:test";
import { hasCodex, codexAccounts, agentMenu, findLoginTab } from "../mods/switchr-new-menu/accounts.js";
import { switchrArgv } from "../mods/powr/switchr-machine.js";

const program = (key, installed = true) => ({ key, installed, name: key, run: [key] });
const account = (name, pending = false) => ({ kind: "codex", name, pending });
const remote = args => switchrArgv("/local/switchr", "server", args);

test("the machine's registered accounts have stable digits and explicit launch arguments", () => {
  const programs = ["claude", "codex", "gemini", "agy", "antigravity", "copilot", "hermes",
    "switchr-remote-codex", "switchr-codex-local", "switchr-remote-gemini"].map(k => program(k));
  const accounts = [account("main"), account("secondary"), account("main"),
    { kind: "claude", name: "personal" }, account("-bad"), account("a;bad")];
  for (const agents of [programs, [...programs].reverse()]) {
    const rows = agentMenu(agents, codexAccounts(agents, accounts, remote), remote);
    assert.deepEqual(rows.map(a => a.name), ["Codex · main", "Codex · secondary", "claude", "Gemini (Antigravity)"]);
    assert.deepEqual(rows[0].run, remote(["run", "codex", "main", "--", "--no-daemon"]));
    assert.deepEqual(rows[1].run, remote(["run", "codex", "secondary", "--", "--no-daemon"]));
    assert.deepEqual(rows[3].run, remote(["run-default", "gemini"]));
    assert.equal(rows[1].name, rows[1].tabName);
  }
});

test("a remote launcher works even when the desktop's native override is unavailable", () => {
  const programs = [{ ...program("codex", false), run: ["/local/switchr.py", "run", "codex", "other"] },
    program("switchr-remote-codex")];
  assert.equal(hasCodex(programs), true);
  assert.equal(hasCodex([program("codex", false)]), false);
  assert.equal(hasCodex([program("codex", false), program("switchr-remote-codex")]), false);
  const rows = codexAccounts(programs, [account("remote-only")], remote);
  assert.deepEqual(rows.map(a => [a.installed, a.tabName]), [[true, "Codex · remote-only"]]);
  assert.throws(() => codexAccounts(programs, [], remote));
});

test("Grok follows the account entries and uses the active machine's native command", () => {
  const grok = { ...program("grok"), name: "Grok", run: ["grok", "--example"], icon: "icons/grok.svg" };
  const codex = program("codex"), claude = program("claude");
  for (const launcher of [null, remote]) {
    assert.deepEqual(agentMenu([grok, claude], [codex], launcher), [codex, claude, grok]);
    assert.deepEqual(agentMenu([{ ...grok, installed: false }], [], launcher), []);
  }
});

test("without Switchr no unmanaged Gemini credential path is offered", () => {
  const codex = program("codex");
  const agy = { ...program("agy"), run: ["agy", "--model", "example"] };
  const rows = agentMenu([program("copilot"), program("claude", false), program("gemini"), agy], [codex], null);
  assert.deepEqual(rows.map(row => row.run), [codex.run]);
  assert.deepEqual(agentMenu([program("gemini")], [], null), []);
});

test("the Antigravity row uses Herdr's full-color icon with either CLI registration", () => {
  for (const key of ["agy", "antigravity"]) {
    const [row] = agentMenu([{ ...program(key), icon: "", tint: true }], [], remote);
    assert.equal(row.icon, "icons/antigravity.svg");
    assert.equal(row.tint, false);
    assert.deepEqual(row.run, remote(["run-default", "gemini"]));
  }
});

test("a pending secondary keeps its digit and starts an explicit sign-in instead of a session", () => {
  const rows = codexAccounts([program("codex")], [account("main"), account("secondary", true)], remote);
  assert.equal(rows[1].name, "Codex · secondary (sign in)");
  assert.equal(rows[1].tabName, "Log in: Codex secondary");
  assert.equal(rows[1].signIn, true);
  assert.deepEqual(rows[1].run, remote(["login", "codex", "secondary"]));
});

const loginArgs = ["login", "codex", "secondary"];
function loginFixture(machine = "server") {
  const prefix = machine === null ? "" : machine + "/";
  const space = { id: prefix + "s1", machine };
  const tab = { id: prefix + "tab8", name: "Renamed tab", panes: 1 };
  const pane = { tab: tab.id, terminal: prefix + "t9" };
  const argv = switchrArgv("/local/switchr", machine, loginArgs);
  const terminal = { address: pane.terminal, state: "live", argv: [...argv] };
  space.tabs = [tab];
  return { space, tab, pane, terminal, argv, machine };
}

test("a renamed login can be reused only by its exact machine, pane, live terminal and full command", () => {
  for (const machine of [null, "server"]) {
    const { space, tab, pane, terminal, argv } = loginFixture(machine);
    assert.deepEqual(findLoginTab([space], [pane], [terminal], machine, argv), { space: space.id, tab: tab.id });
  }
});

test("a matching login title never substitutes for terminal identity", () => {
  const { space, tab, pane, terminal, machine, argv } = loginFixture();
  tab.name = "Log in: Codex secondary";
  const find = (spaces, panes, terminals) => findLoginTab(spaces, panes, terminals, machine, argv);
  assert.equal(find([space], null, [terminal]), null);
  assert.equal(find([space], [pane], []), null);
  assert.equal(find([space], [pane], [terminal, terminal]), null);
  assert.equal(find([{ ...space, machine: "other" }], [pane], [terminal]), null);
  assert.equal(find([{ ...space, tabs: [{ ...tab, panes: 2 }] }], [pane], [terminal]), null);
  assert.equal(find([space], [pane, { ...pane, terminal: null }], [terminal]), null);
  assert.equal(find([space], [{ ...pane, tab: "other" }], [terminal]), null);
  assert.equal(find([space], [{ ...pane, terminal: null }], [terminal]), null);
  assert.equal(find([space], [pane], [{ ...terminal, address: "server/t8" }]), null);
  assert.equal(find([space], [pane], [{ ...terminal, state: "finished" }]), null);
  for (const address of ["t9", "other/t9", "server/", "server/other/t9"]) {
    assert.equal(find([space], [{ ...pane, terminal: address }], [{ ...terminal, address }]), null);
  }
  for (const wrong of [undefined, ["bash"], [...argv, "--extra"], argv.slice(1), ["wrapper", ...argv],
      remote(["login", "codex", "another"]), remote(["run", "codex", "secondary"])]) {
    assert.equal(find([space], [pane], [{ ...terminal, argv: wrong }]), null);
  }
});
