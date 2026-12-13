import assert from "node:assert/strict";
import test from "node:test";
import { agentCopyOptions, switchrArgv, terminalRoute } from "../mods/powr/switchr-machine.js";

test("the same terminal ID resolves separately on each machine", () => {
  assert.deepEqual(terminalRoute("t2"), {on: null, terminal: "t2"});
  assert.deepEqual(terminalRoute("build/t2"), {on: "build", terminal: "t2"});
  for (const bad of [null, "", "/t2", "a/b/t2", "build/"]) assert.equal(terminalRoute(bad), null);
});

test("copy actions distinguish the receiver's Core from a connected desktop", () => {
  assert.deepEqual(agentCopyOptions("t4b").map(r => r.value), ["t4b"]);
  assert.deepEqual(agentCopyOptions("build-2/t4b").map(r => r.value), ["t4b", "build-2/t4b"]);
  assert.deepEqual(agentCopyOptions("10.0.0.1/t43").map(r => r.value), ["t43", "10.0.0.1/t43"]);
  for (const bad of [null, "", "main", "t0", "folder/t1/more", "t1\n", "dev team/t2", "box/t3;whoami",
    "/root/fab", "dev/label", "t1\nrm", "box\n/t2", "t1/"]) assert.deepEqual(agentCopyOptions(bad), []);
});

test("hc send templates use the correct Core and leave the message to the sender", () => {
  const [same, desktop] = agentCopyOptions("10.0.0.1/t59");
  assert.equal(same.command, "hc send --if idle t59 '<message>'");
  assert.equal(desktop.command, "hc send --if idle 10.0.0.1/t59 '<message>'");
  assert.equal(same.label, "Copy hc send");
  assert.equal(desktop.label, "Copy hc send (desktop)");
  assert.deepEqual(agentCopyOptions("t59").map(r => r.command), [same.command]);
  for (const bad of ["host;echo/t59", "x$(id)/t59", "-x/t59", "lab/t59\n", "lab/t59 'text'"]) {
    assert.deepEqual(agentCopyOptions(bad), []);
  }
});

test("remote commands keep all user arguments separate from shell code", () => {
  const args = ["login", "gemini", "office"];
  assert.deepEqual(switchrArgv("/local/helper", null, args), ["/local/helper", ...args]);
  const remote = switchrArgv("/local/helper", "build", args);
  assert.deepEqual(remote.slice(4), args);
  assert.equal(remote[2], 'exec "$HOME/.local/bin/herdr-switchr" "$@"');
});
