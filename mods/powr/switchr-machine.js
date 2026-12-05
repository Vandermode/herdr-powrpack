// Herdr qualifies remote terminal IDs on the desktop. A helper running on
// the selected machine sees only that machine's local ID and process table.
export function terminalRoute(address) {
  if (typeof address !== "string" || !address) return null;
  const parts = address.split("/");
  if (parts.length > 2 || parts.some(part => !part)) return null;
  return { on: parts.length === 2 ? parts[0] : null, terminal: parts[parts.length - 1] };
}

export function switchrArgv(local, on, args) {
  return on ? ["sh", "-c", 'exec "$HOME/.local/bin/herdr-switchr" "$@"', "herdr-switchr", ...args]
    : [local, ...args];
}
