import assert from "node:assert/strict";
import test from "node:test";
import { detachedTasks, helper, launchChoices, persistentRows } from "../mods/switchr-new-menu/persistent.js";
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
  const choices = launchChoices(normal, { start: [...start].reverse() }, true);
  assert.deepEqual(choices.map(a => a.key), normal.map(a => a.key));
  assert.deepEqual(choices[0].run, helper("new", "codex", "main"));
  assert.deepEqual(choices[1].run, helper("new", "codex", "secondary"));
  assert.equal(choices[1].tabName, "tmux · Codex · secondary");
  assert.equal(choices[2], normal[2]);
  assert.deepEqual(choices[3].run, helper("new", "claude"));
  assert.deepEqual(choices[4].run, helper("new", "gemini"));
  assert.deepEqual(choices[5].run, helper("new", "grok"));
  assert.deepEqual(normal[1].run, launcher(["run", "codex", "secondary", "--", "--no-daemon"]));
});

test("local and explicitly standard launches stay direct, an unchecked remote cannot start a normal task", () => {
  const normal = [{ key: "claude", name: "Claude Code", run: ["claude"] }];
  assert.equal(launchChoices(normal, undefined, false), normal);
  assert.equal(launchChoices(normal, persistentRows(normal, { sessions: [] }), false), normal);
  assert.deepEqual(launchChoices(normal, null, true), []);
  assert.throws(() => persistentRows(normal, { sessions: "not a list" }));
  assert.deepEqual(detachedTasks(undefined), []);
  const available = persistentRows(normal, { sessions: [] });
  assert.deepEqual(launchChoices(normal, available, true)[0].run, helper("new", "claude"));
  const missing = { key: "grok", name: "Grok", installed: true, run: ["grok"] };
  const blocked = launchChoices([missing, ...normal], available, true);
  assert.equal(blocked[0].unavailable, true);
  assert.equal(blocked[0].run, null);
  assert.equal(blocked[1].key, "claude");
  assert.deepEqual(launchChoices([missing], available, false)[0].run, ["grok"]);
});

test("R resumes a detached task, M resumes the monitor, attached sessions require an explicit click", () => {
  const sessions = ["watch", "claude", "codex-secondary", "shell"].map((kind, i) =>
    ({ name: "herdr-LAFA--" + kind + "--abcdef01234" + i, attached: i === 1 }));
  const { start, resume } = persistentRows([], { sessions });
  assert.deepEqual(start.map(row => row.hint), ["0"]);
  assert.deepEqual(resume.map(row => row.hint), ["M", "Attached", "R", ""]);
  assert.deepEqual(resume[2].run, helper("attach", sessions[2].name));
  assert.deepEqual(resume[1].run, helper("share", sessions[1].name));
  assert.match(resume[2].name, /LAFA \/ Codex · secondary/);
  assert.deepEqual(detachedTasks({ resume }), [resume[2], resume[3]]);
});

test("exclude unrelated and malformed names and unsupported launchers", () => {
  const bad = ["lafa-safe", "-t", "herdr-LAFA--watch--abcdef123456; touch /tmp/bad",
    "herdr-LAFA--shell--a", "herdr-x--codex-$(id)--abcdef123456"];
  const { start, resume } = persistentRows([{ key: "grok" }, { key: "switchr-codex--;bad" }],
    { sessions: bad.map(name => ({ name, attached: false })) });
  assert.deepEqual(start.map(row => row.hint), ["0", "M"]);
  assert.deepEqual(resume, []);
});

test("titles distinguish detached sessions but never reach executable arguments or the tab name", () => {
  const name = "herdr-test--codex-main--abcd01234567";
  for (const title of ["Research · test", "x\ny", "title\u202eevil", " \t ", "a".repeat(513)]) {
    const { resume: [row] } = persistentRows([], { sessions: [{ name, attached: false, threadTitle: title }] });
    assert.equal(row.threadTitle, title.startsWith("Research") ? title : undefined);
    assert.deepEqual(row.run, helper("attach", name));
    assert.ok(!row.name.includes(title));
  }
});
