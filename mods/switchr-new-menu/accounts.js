// Keep the launch command and digit on the same row. Each open menu owns one
// snapshot of one machine's programs and account names.
export function isCodexRow(a) {
  return a.key === "codex" || a.key === "switchr-remote-codex" || a.key.startsWith("switchr-codex-");
}

export function hasCodex(agents) {
  const native = agents.find(a => a.key === "codex");
  if (native?.run?.[0] === "codex") return native.installed;
  return agents.some(a => a.installed && (a.key === "codex" || a.key === "switchr-remote-codex"));
}

export function withCodexAccounts(agents, accounts, launcher) {
  const native = agents.find(a => a.key === "codex") ?? agents.find(a => a.key === "switchr-remote-codex");
  const others = agents.filter(a => !isCodexRow(a));
  const names = new Set();
  for (const a of accounts) {
    if (a?.kind !== "codex" || a.pending || typeof a.name !== "string"
        || !/^[a-z0-9][a-z0-9-]{0,23}$/.test(a.name)) continue;
    names.add(a.name);
  }
  if (!names.size) throw new Error("No ready Codex accounts");
  const rows = Array.from(names, name => {
    const title = "Codex · " + name;
    return { ...native, installed: true, key: "switchr-codex-" + name, name: title, tabName: title,
      run: launcher(["run", "codex", name, "--", "--no-daemon"]) };
  });
  // Pin these digits across opens even when Herdr reorders programs by usage.
  const claude = others.find(a => a.key === "claude" && a.installed);
  if (claude && rows.length < 9) return [claude, ...rows, ...others.filter(a => a !== claude)];
  return [...rows, ...others];
}
