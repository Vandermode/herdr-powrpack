const idPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const allowed = name => name === "main" || name === "secondary";
const validWriter = name => name === null || name === "busy" || allowed(name);

export function validate(data) {
  if (!Array.isArray(data?.accounts) || !data.accounts.length || !data.accounts.every(allowed)
      || new Set(data.accounts).size !== data.accounts.length || !data.accounts.includes(data.default)
      || !Array.isArray(data.rows)) throw new Error("Bad Codex history");
  for (const item of data.rows) {
    if (typeof item?.id !== "string" || !idPattern.test(item.id)
        || typeof item.folder !== "string" || !item.folder.startsWith("/") || /[\x00-\x1f]/.test(item.folder)
        || typeof item.title !== "string" || !Number.isFinite(item.updated)
        || !Array.isArray(item.accounts) || item.accounts.length < 1
        || !item.accounts.every(a => data.accounts.includes(a))
        || (item.writer !== undefined && !validWriter(item.writer))) {
      throw new Error("Bad Codex history row");
    }
  }
  return data;
}

export function refreshWriters(rows, status) {
  // A missing value or partial response must never clear an existing lock.
  const writers = status?.writers, accounts = status?.accounts;
  if (!Array.isArray(accounts) || !accounts.length || !accounts.every(allowed)
      || !writers || typeof writers !== "object" || Array.isArray(writers)
      || rows.some(r => !Object.prototype.hasOwnProperty.call(writers, r.id)
        || !validWriter(writers[r.id]) || (allowed(writers[r.id]) && !accounts.includes(writers[r.id])))) {
    throw new Error("Incomplete Codex lock status");
  }
  for (const row of rows) row.writer = writers[row.id];
  return accounts;
}

export function matches(rows, query, folder) {
  const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  const result = rows.filter(r => {
    if (folder && folder !== r.folder) return false;
    const text = [r.title, r.id, r.folder, ...r.accounts].join(" ").toLowerCase();
    return words.every(w => text.includes(w));
  });
  if (words.length === 1 && /^[0-9a-f-]{8,36}$/.test(words[0])) {
    result.sort((a, b) => Number(b.id.startsWith(words[0])) - Number(a.id.startsWith(words[0])));
  }
  return result;
}

export function accountFor(row, data, choice) {
  if (choice) return choice;
  if (row && data.accounts.includes(row.writer)) return row.writer;
  return row?.accounts.length === 1 ? row.accounts[0] : data.default;
}

export function blocked(row, account) {
  if (!row) return "";
  if (row.writer === "busy") return "Locked in another client  ·  Auto-refresh on";
  if (row.writer && row.writer !== account) return "Close on " + row.writer + " to use " + account + "  ·  Auto-refresh on";
  return "";
}
