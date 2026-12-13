// Herdr qualifies remote terminal IDs on the desktop. A helper running on
// the selected machine sees only that machine's local ID and process table.
export function terminalRoute(address) {
  if (typeof address !== "string" || !address) return null;
  const parts = address.split("/");
  if (parts.length > 2 || parts.some(part => !part)) return null;
  return { on: parts.length === 2 ? parts[0] : null, terminal: parts[parts.length - 1] };
}

// The target Core knows its own terminal by the short ID. A Core on
// the desktop reaches that same terminal through its configured machine.
export function agentCopyOptions(address) {
  const route = terminalRoute(address);
  if (!route || !/^t[1-9][0-9bcdfghjkmnpqrstvwxyz]*$/.test(route.terminal)) return [];
  if (route.on && !/^[a-z0-9][a-z0-9._-]{0,31}$/.test(route.on)) return [];
  // Only validated Core addresses enter shell text. No titles, account names
  // or trailing newline. The command reads output without submitting a prompt.
  const row = (id, label, value, hint) => ({
    id, label, value, hint, command: `hc read --lines 100 ${value}`,
  });
  const rows = [row("id", "Copy hc read", route.terminal,
    route.on ? `Use on ${route.on}` : "Use on this machine")];
  if (route.on) rows.push(row("address", "Copy hc read (desktop)", address,
    "Use from the connected desktop"));
  return rows;
}

export function switchrArgv(local, on, args) {
  return on ? ["sh", "-c", 'exec "$HOME/.local/bin/herdr-switchr" "$@"', "herdr-switchr", ...args]
    : [local, ...args];
}
