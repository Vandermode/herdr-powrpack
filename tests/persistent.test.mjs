import assert from "node:assert/strict";
import test from "node:test";
import { helper, persistentRows } from "../mods/switchr-new-menu/persistent.js";
import { agentMenu, codexAccounts } from "../mods/switchr-new-menu/accounts.js";

test("protected launches preserve the normal account digits and never run a login", () => {
  const agents = ["codex", "claude", "agy", "grok"].map(key => ({ key, installed: true, name: key }));
  const aliases = ["main", "secondary", "third"].map(name => ({ kind: "codex", name, pending: name === "third" }));
  const launcher = argv => ["ordinary", ...argv];
  const normal = agentMenu(agents, codexAccounts(agents, aliases, launcher), launcher);
  const { start, resume } = persistentRows(normal, { sessions: [], grok: true });
  assert.deepEqual(start.map(r => [r.hint, r.run.slice(4)]), [
    ["0", ["new", "shell"]], ["1", ["new", "codex", "main"]], ["2", ["new", "codex", "secondary"]],
    ["4", ["new", "claude"]], ["5", ["new", "gemini"]], ["6", ["new", "grok"]], ["M", ["new", "watch"]]
  ]);
  assert.equal(resume.length, 0);
  assert.deepEqual(start[2].run.slice(0, 4), ["sh", "-c", 'exec "$HOME/.local/bin/herdr-safe" "$@"', "herdr-safe"]);
});

test("R resumes a detached task, M resumes the monitor, attached sessions require an explicit click", () => {
  const sessions = ["watch", "claude", "codex-secondary", "shell"].map((kind, i) =>
    ({ name: "herdr-LAFA--" + kind + "--abcdef01234" + i, attached: i === 1 }));
  const { start, resume } = persistentRows([], { sessions });
  assert.deepEqual(start.map(row => row.hint), ["0"]);
  assert.deepEqual(resume.map(row => row.hint), ["M", "Attached", "R", ""]);
  assert.deepEqual(resume[2].run, helper("attach", sessions[2].name));
  assert.match(resume[2].name, /LAFA \/ Codex · secondary/);
});

test("exclude unrelated and malformed names and unsupported launchers", () => {
  const bad = ["lafa-safe", "-t", "herdr-LAFA--watch--abcdef123456; touch /tmp/bad",
    "herdr-LAFA--shell--a", "herdr-x--codex-$(id)--abcdef123456"];
  const { start, resume } = persistentRows([{ key: "grok" }, { key: "switchr-codex--;bad" }],
    { sessions: bad.map(name => ({ name, attached: false })) });
  assert.deepEqual(start.map(row => row.hint), ["0", "M"]);
  assert.deepEqual(resume, []);
});
