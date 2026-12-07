// Keep the launch command and digit on the same row. Each open menu owns one
// snapshot of one machine's programs and account names.
export function hasCodex(agents) {
  const native = agents.find(a => a.key === "codex");
  if (native?.run?.[0] === "codex") return native.installed;
  return agents.some(a => a.installed && (a.key === "codex" || a.key === "switchr-remote-codex"));
}

export function codexAccounts(agents, accounts, launcher) {
  const native = agents.find(a => a.key === "codex") ?? agents.find(a => a.key === "switchr-remote-codex");
  const names = new Map();
  for (const a of accounts) {
    if (a?.kind !== "codex" || typeof a.name !== "string"
        || !/^[a-z0-9][a-z0-9-]{0,23}$/.test(a.name)) continue;
    if (!names.has(a.name)) names.set(a.name, a.pending === true);
  }
  if (!names.size) throw new Error("No Codex accounts");
  return Array.from(names, ([name, pending]) => {
    const title = "Codex · " + name;
    if (pending) return { ...native, installed: true, key: "switchr-codex-" + name,
      name: title + " (sign in)", tabName: "Log in: Codex " + name, signIn: true,
      run: launcher(["login", "codex", name]) };
    return { ...native, installed: true, key: "switchr-codex-" + name, name: title, tabName: title,
      run: launcher(["run", "codex", name, "--", "--no-daemon"]) };
  });
}

export function agentMenu(agents, codex, launcher) {
  const installed = key => agents.find(a => a.key === key && a.installed);
  const claude = installed("claude");
  const agy = installed("agy") ?? installed("antigravity");
  const gemini = agy && launcher && { ...agy, key: "gemini-antigravity", name: "Gemini (Antigravity)",
    icon: "icons/antigravity.svg", tint: false, run: launcher(["run-default", "gemini"]) };
  return [...codex, claude, gemini, installed("grok")].filter(Boolean);
}

// Match the terminal that Herdr actually started. Space and tab names can be edited.
export function findLoginTab(spaces, panes, terminals, machine, argv) {
  if (!Array.isArray(argv) || !argv.length || !Array.isArray(panes) || !Array.isArray(terminals)) return null;
  if (machine !== null && (typeof machine !== "string" || !machine)) return null;
  const prefix = machine === null ? "" : machine + "/";
  for (const space of spaces) {
    if (space.machine !== machine || !Array.isArray(space.tabs)) continue;
    for (const tab of space.tabs) {
      if (tab.panes !== 1) continue;
      const children = panes.filter(pane => pane.tab === tab.id);
      if (children.length !== 1) continue;
      const address = children[0].terminal;
      if (typeof address !== "string" || !address.startsWith(prefix)) continue;
      const id = address.slice(prefix.length);
      if (!id || id.includes("/")) continue;
      const matches = terminals.filter(terminal => terminal.address === address);
      if (matches.length !== 1) continue;
      const terminal = matches[0];
      if (terminal.state === "live" && Array.isArray(terminal.argv)
          && terminal.argv.length === argv.length && argv.every((arg, i) => arg === terminal.argv[i])) {
        return { space: space.id, tab: tab.id };
      }
    }
  }
  return null;
}
