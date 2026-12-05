import assert from "node:assert/strict";
import test from "node:test";
import { hasCodex, withCodexAccounts } from "../mods/switchr-new-menu/accounts.js";
import { switchrArgv } from "../mods/powr/switchr-machine.js";

const program = (key, installed = true) => ({ key, installed, name: key, run: [key] });
const account = (name, pending = false) => ({ kind: "codex", name, pending });
const remote = args => switchrArgv("/local/switchr", "server", args);

test("the machine's registered accounts have stable digits and explicit launch arguments", () => {
  const programs = ["claude", "codex", "gemini", "switchr-remote-codex", "switchr-codex-local"].map(k => program(k));
  const accounts = [account("main"), account("secondary"), account("main"), account("pending", true),
    { kind: "claude", name: "personal" }, account("-bad"), account("a;bad")];
  for (const agents of [programs, [...programs].reverse()]) {
    const rows = withCodexAccounts(agents, accounts, remote);
    assert.deepEqual(rows.map(a => a.name), ["claude", "Codex · main", "Codex · secondary", "gemini"]);
    assert.deepEqual(rows[2].run, remote(["run", "codex", "secondary", "--", "--no-daemon"]));
    assert.equal(rows[1].name, rows[1].tabName);
  }
});

test("a remote launcher works even when the desktop's native override is unavailable", () => {
  const programs = [{ ...program("codex", false), run: ["/local/switchr.py", "run", "codex", "other"] },
    program("switchr-remote-codex")];
  assert.equal(hasCodex(programs), true);
  assert.equal(hasCodex([program("codex", false)]), false);
  assert.equal(hasCodex([program("codex", false), program("switchr-remote-codex")]), false);
  const rows = withCodexAccounts(programs, [account("remote-only")], remote);
  assert.deepEqual(rows.map(a => [a.installed, a.tabName]), [[true, "Codex · remote-only"]]);
  assert.throws(() => withCodexAccounts(programs, [], remote));
});
