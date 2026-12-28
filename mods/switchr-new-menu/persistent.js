// Only the installed helper chooses an executable. Session names are exact,
// machine-local identifiers, never shell source or command lines.
const pattern = /^herdr-([A-Za-z0-9_-]{1,28})--(shell|claude|gemini|grok|watch|codex-[a-z0-9][a-z0-9-]{0,23})--([0-9a-f]{12})$/;
const titles = { shell: "Terminal", claude: "Claude Code", gemini: "Gemini (Antigravity)", grok: "Grok", watch: "Pressure monitor" };
const icons = { codex: "codex", claude: "claude", gemini: "antigravity", grok: "grok" };

export function helper(...args) {
  return ["sh", "-c", 'exec "$HOME/.local/bin/herdr-safe" "$@"', "herdr-safe", ...args];
}

// Match by account key, never by position. Login rows have no tmux equivalent
// and must still go through the original login and duplicate-tab checks.
export function launchChoices(agents, sessions, useTmux) {
  if (!useTmux) return agents;
  if (!sessions) return [];
  return agents.map(agent => {
    if (agent.signIn) return agent;
    const row = sessions.start.find(item => item.key && item.key === agent.key);
    if (row) return { ...agent, run: row.run, tabName: "tmux · " + agent.name };
    // Keep its digit reserved but never start an unprotected agent by accident.
    return { ...agent, run: null, unavailable: true };
  });
}

export function detachedTasks(sessions) {
  return (sessions?.resume ?? []).filter(row => !row.monitor && row.hint !== "Attached");
}

export function persistentRows(agents, data, codexLaunch = alias => helper("new", "codex", alias)) {
  if (!Array.isArray(data?.sessions)) throw new Error("Invalid tmux session list");
  const start = [{ name: "Terminal", run: helper("new", "shell"), hint: "0" }];
  agents.forEach((agent, i) => {
    if (agent.signIn) return;
    const codex = /^switchr-codex-([a-z0-9][a-z0-9-]{0,23})$/.exec(agent.key);
    const kind = agent.key === "gemini-antigravity" ? "gemini" : agent.key;
    if (!codex && !["claude", "gemini"].includes(kind) && !(kind === "grok" && data.grok)) return;
    const run = codex ? codexLaunch(codex[1]) : helper("new", kind);
    start.push({ key: agent.key, name: agent.name, icon: icons[codex ? "codex" : kind], run, hint: i < 9 ? String(i + 1) : "" });
  });
  const resume = [];
  let monitor;
  for (const session of data.sessions) {
    const match = typeof session?.name === "string" && pattern.exec(session.name);
    if (!match || typeof session.attached !== "boolean") continue;
    const [, folder, kind, id] = match;
    const title = titles[kind] ?? "Codex · " + kind.slice(6);
    const dir = folder.length > 16 ? folder.slice(0, 15) + "…" : folder;
    const name = dir + " / " + title + " · " + id.slice(0, 6);
    const label = kind.startsWith("codex-") ? kind.slice(6) : kind === "gemini" ? "Gemini" : title;
    const shortName = dir.slice(0, 8) + " / " + label.slice(0, 10) + " · " + id.slice(0, 5);
    const row = { name, shortName, icon: icons[kind.split("-")[0]], monitor: kind === "watch",
      run: helper(session.attached ? "share" : "attach", session.name), hint: session.attached ? "Attached" : "" };
    if (!session.attached && typeof session.threadTitle === "string" && session.threadTitle.length <= 512 &&
        !/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/.test(session.threadTitle)) {
      row.threadTitle = session.threadTitle.trim();
    }
    // A name/title is never enough to offer termination. Older helpers
    // still supply ordinary reconnect rows without the optional proof.
    if (!session.attached && !row.monitor && typeof session.endToken === "string" &&
        /^[a-f0-9]{64}$/.test(session.endToken) && typeof session.program === "string" &&
        /^[A-Za-z0-9_.+-]{1,64}$/.test(session.program)) {
      row.end = { name: session.name, token: session.endToken, program: session.program };
    }
    if (kind === "watch") {
      monitor = row;
      if (!row.hint) row.hint = "M";
    }
    resume.push(row);
  }
  const recent = resume.find(row => !row.hint);
  if (recent) recent.hint = "R";
  if (!monitor) start.push({ name: "Start pressure monitor", monitor: true, run: helper("new", "watch"), hint: "M" });
  return { start, resume };
}
