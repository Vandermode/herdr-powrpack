// Only the installed helper chooses an executable. Session names are exact,
// machine-local identifiers, never shell source or command lines.
const pattern = /^herdr-([A-Za-z0-9_-]{1,28})--(shell|claude|gemini|grok|watch|codex-[a-z0-9][a-z0-9-]{0,23})--([0-9a-f]{12})$/;
const titles = { shell: "Terminal", claude: "Claude Code", gemini: "Gemini (Antigravity)", grok: "Grok", watch: "Pressure monitor" };
const icons = { codex: "codex", claude: "claude", gemini: "antigravity", grok: "grok" };

export function helper(...args) {
  return ["sh", "-c", 'exec "$HOME/.local/bin/herdr-safe" "$@"', "herdr-safe", ...args];
}

export function persistentRows(agents, data) {
  const start = [{ name: "Terminal", run: helper("new", "shell"), hint: "0" }];
  agents.forEach((agent, i) => {
    if (agent.signIn) return;
    const codex = /^switchr-codex-([a-z0-9][a-z0-9-]{0,23})$/.exec(agent.key);
    const kind = agent.key === "gemini-antigravity" ? "gemini" : agent.key;
    if (!codex && !["claude", "gemini"].includes(kind) && !(kind === "grok" && data.grok)) return;
    const run = codex ? helper("new", "codex", codex[1]) : helper("new", kind);
    start.push({ name: agent.name, icon: icons[codex ? "codex" : kind], run, hint: i < 9 ? String(i + 1) : "" });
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
    const row = { name, icon: icons[kind.split("-")[0]], monitor: kind === "watch",
      run: helper("attach", session.name), hint: session.attached ? "Attached" : "" };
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
