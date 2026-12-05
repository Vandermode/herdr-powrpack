import assert from "node:assert/strict";
import test from "node:test";
import { switchrArgv, terminalRoute } from "../mods/powr/switchr-machine.js";

test("the same terminal ID resolves separately on each machine", () => {
  assert.deepEqual(terminalRoute("t2"), {on: null, terminal: "t2"});
  assert.deepEqual(terminalRoute("build/t2"), {on: "build", terminal: "t2"});
  for (const bad of [null, "", "/t2", "a/b/t2", "build/"]) assert.equal(terminalRoute(bad), null);
});

test("remote commands keep all user arguments separate from shell code", () => {
  const args = ["login", "gemini", "office"];
  assert.deepEqual(switchrArgv("/local/helper", null, args), ["/local/helper", ...args]);
  const remote = switchrArgv("/local/helper", "build", args);
  assert.deepEqual(remote.slice(4), args);
  assert.equal(remote[2], 'exec "$HOME/.local/bin/herdr-switchr" "$@"');
});
