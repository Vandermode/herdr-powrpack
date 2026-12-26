import { shared, openOverlay } from "herdr";

// A live, validated pane is not evidence of work or completion. Give it
// a separate focusable row until the native Herdr agent appears.
export function connectedPanes(terminals, panes, agents, records) {
	const seen = new Set(agents.map(a => a.address));
	const names = { codex: "Codex", claude: "Claude Code", gemini: "Antigravity", grok: "Grok" };
	const rows = [];
	for (const t of terminals) {
		const r = records?.[t.address];
		if (!r?.persistent || !r.terminalPid || r.terminalPid !== t.pid || t.state !== "live"
			|| seen.has(t.address) || !Object.hasOwn(names, r.kind)) continue;
		if (!(Array.isArray(t.argv) && t.argv.includes("herdr-safe")) && t.foreground?.name !== "tmux: client") continue;
		const pane = panes.find(p => p.terminal === t.address);
		if (!pane || pane.status) continue;
		seen.add(t.address);
		rows.push({ pane: pane.pane, address: t.address, kind: r.kind,
			name: names[r.kind] + (r.account ? " · " + r.account : "") });
	}
	return rows;
}

// Core addresses include the machine, even when two machines both have a t1.
export function switchrFolderNames(terminals) {
	const names = new Map();
	for (const { address, cwd } of terminals) {
		if (!address || typeof cwd !== "string" || !cwd) continue;
		const path = /^(?:[A-Za-z]:[\\/]|\\\\)/.test(cwd) ? cwd.replace(/\\/g, "/") : cwd;
		const trimmed = path.replace(/\/+$/, "");
		const name = trimmed.slice(trimmed.lastIndexOf("/") + 1);
		names.set(address, /^[A-Za-z]:\/+$/u.test(path) ? cwd : name || "/");
	}
	return names;
}

// Match the menu's generated resume label to this exact session. A custom
// title starting with "tmux · " is still a user title.
function resumeLabel(row) {
	const match = /^herdr-([A-Za-z0-9_-]{1,28})--(codex-[a-z0-9][a-z0-9-]{0,23}|claude|gemini)--([a-f0-9]{12})$/.exec(row.persistentSession);
	if (!match) return null;
	const [, folder, label, id] = match;
	if (label !== (row.kind === "codex" ? "codex-" + row.account : row.kind)) return null;
	const dir = folder.length > 16 ? folder.slice(0, 15) + "…" : folder;
	const app = row.kind === "codex" ? "Codex · " + row.account : row.kind === "claude" ? "Claude Code" : "Gemini (Antigravity)";
	return "tmux · " + dir + " / " + app + " · " + id.slice(0, 6);
}

// Only a matching Switchr launch label may yield to a live thread title.
// A split tab's name belongs to the whole tab, not to each agent in it.
export function switchrAgentTitle(agent, tab, many, row, title) {
	const kind = agent.app === "codex" ? "codex" : agent.app === "claude-code" ? "claude"
		: ["antigravity", "antigravity-cli", "agy"].includes(agent.app) ? "gemini" : null;
	if (!kind) return null;
	if (agent.pane_name) return agent.pane_name;
	const name = kind === "gemini" ? "Antigravity" : kind === "codex" ? "Codex" : "Claude";
	const account = row?.kind === kind && typeof row.account === "string" && row.account;
	const persistent = row?.kind === kind && row.persistent === true;
	const launch = value => account && (value === `${name} · ${account}`
		|| (kind === "gemini" && value === `Gemini · ${account}`));
	const automatic = value => launch(value) || (persistent && (value === resumeLabel(row)
		|| (value.startsWith("tmux · ") && (launch(value.slice(7))
			|| (kind === "claude" && value === "tmux · Claude Code")
			|| (kind === "gemini" && value === "tmux · Gemini (Antigravity)")))));
	const generic = value => value === name || value === agent.program?.name || (persistent && value === "tmux");
	if (!many && tab?.named && tab.name && !generic(tab.name) && !automatic(tab.name)) return tab.name;

	// Herdr strips status marks and rejects paths, program names and shell titles.
	// Always use this agent, even when a different pane leads its tab.
	const source = persistent && kind !== "gemini" && typeof row.threadTitle === "string"
		? { ...agent, title: row.threadTitle } : agent;
	let live = title({ name: "", named: false }, source);
	if (persistent && kind === "codex" && typeof row.folder === "string") {
		const dir = row.folder.split("/").pop();
		if (dir && live?.endsWith(" | " + dir)) live = live.slice(0, -dir.length - 3).trim();
		if (live === dir) live = "";
	}
	if (live && !generic(live) && !automatic(live)) return live;
	if (kind === "gemini" && account && typeof row.threadTitle === "string" && row.threadTitle.trim())
		return row.threadTitle.trim();
	return name;
}

// The account an agent runs on, for the badge in the Agents list. Every agent
// shows its account; none is treated as the usual one.
export function switchrBadge(agent) {
	const where = shared("switchr.where");
	const name = where && where[agent.address];
	return typeof name === "string" && name ? name : null;
}

// The badge's colour: the one picked for the account, as the theme paints it,
// or the accent when none was picked.
const ANSI = { red: "ansi1", green: "ansi2", yellow: "ansi3", blue: "ansi4", magenta: "ansi5", cyan: "ansi6" };
export function switchrColor(agent, t) {
	const colors = shared("switchr.color");
	const slot = ANSI[colors && colors[agent.address]];
	return (slot && t[slot]) || t.accent;
}

// Bind the menu to the right-clicked row even when another pane has focus.
export function switchrMenu(agent) {
	openOverlay({
		mod: "powr", kind: "popup", width: 288, height: 300,
		props: { role: "account", address: agent.address, app: agent.app, pane: agent.pane },
	});
}

const STATES = new Map([
	["working", ["Working", "working"]], ["done", ["Completed", "done"]],
	["stopped", ["Stopped", "muted"]], ["error", ["Failed", "blocked"]],
	["closed", ["Closed", "dim"]], ["unknown", ["Unknown", "dim"]],
]);

// Use the native arrow, but keep disclosure separate from section folding and
// terminal navigation. A new thread in the same pane starts folded again.
export function switchrSubagents(view, agents, snapshot) {
	const expanded = view.expandedSubagents ??= new Set();
	const groups = new Map();
	const present = new Set();
	for (const a of agents) {
		const source = snapshot?.[a.address];
		const tree = a.app === "codex" && source?.kind === "codex" ? source.subagents : null;
		const valid = typeof tree?.key === "string" && tree.key && Array.isArray(tree.rows);
		const key = JSON.stringify([a.address, valid ? tree.key : null]);
		present.add(key);
		const children = valid ? tree.rows.slice(0, 128)
			.filter(r => r && typeof r.name === "string" && STATES.has(r.status))
			.map(r => ({ codex: true, t: r })) : [];
		groups.set(a.address, { key, children });
	}
	for (const key of expanded) if (!present.has(key)) expanded.delete(key);
	return {
		children(a, native) { return native.concat(groups.get(a.address).children); },
		open(a) { return expanded.has(groups.get(a.address).key); },
		toggle(a) {
			const key = groups.get(a.address).key;
			if (expanded.has(key)) expanded.delete(key);
			else expanded.add(key);
		},
		count(subs, states) {
			if (!subs.some(s => s.codex)) return String(subs.length);
			return states.filter(state => state === "working").length + "/" + subs.length;
		},
		// A Codex thread has no Herdr pane. Never pass it to terminal.peek or pane.focus.
		row(t, s, div, h_flex) {
			const r = s.t;
			const [label, color] = STATES.get(r.status);
			const indent = Math.min(5, Math.max(1, Number(r.depth) || 1));
			return h_flex().h(26).pl(15 + 12 * indent).pr(10).items_center().gap(7).flex_none()
				.child(div().w(9).h(13).mt(-9).flex_none().border_l(1.5).border_b(1.5)
					.rounded_bl(5).border_color(t.input))
				.child(div().size(6).rounded(3).flex_none().bg(t[color] ?? t.dim))
				.child(h_flex().min_w(0).flex_1().items_center().gap(5)
					.child(div().min_w(0).truncate().text_size(12.5).text_color(t.foreground).child(r.name))
					.when(typeof r.nickname === "string" && !!r.nickname, el => el.child(
						div().min_w(0).truncate().text_size(11).text_color(t.dim).child("· " + r.nickname))))
				.child(div().flex_none().text_size(11).text_color(t[color] ?? t.dim).child(label));
		},
	};
}
