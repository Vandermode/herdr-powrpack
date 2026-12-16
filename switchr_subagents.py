"""Read-only Codex CLI subagent metadata for Herdr's Agents list on Linux."""

from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat


THREAD = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TURN_STATES = {"completed": "done", "failed": "error", "interrupted": "stopped"}
MAX_ROWS = 128


def _writers(home, pids):
    """Match Codex's UUID writer lock files by device AND inode, never by cwd."""
    held = {}
    with Path("/proc/locks").open() as locks:
        for line in locks:
            parts = line.split()
            if len(parts) < 6 or parts[1:4] != ["FLOCK", "ADVISORY", "WRITE"]:
                continue
            pid = int(parts[4])
            if pid > 1 and (pids is None or pid in pids):
                major, minor, inode = parts[5].split(":")
                held[(int(major, 16), int(minor, 16), int(inode))] = pid
    owners = {}
    folder = home / "thread-writer-locks"
    if not held or folder.is_symlink():
        return owners
    with os.scandir(folder) as entries:
        for entry in entries:
            key = entry.name.removesuffix(".lock")
            if key == entry.name or not THREAD.fullmatch(key):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
                continue
            pid = held.get((os.major(st.st_dev), os.minor(st.st_dev), st.st_ino))
            if pid:
                owners[key] = pid
    return owners


def _database(path):
    if path.is_symlink() or not path.is_file():
        raise OSError("Missing Codex metadata")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    return db


def _label(value):
    # Agent paths and nicknames only. No session titles, tool output or prompts.
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable()).strip()[:48]


def _latest_turn(history, key):
    turn = history.execute(
        "SELECT status FROM thread_turns WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1",
        (key,)).fetchone()
    return turn[0] if turn else None


def _status(status, opened, owned):
    if status in TURN_STATES:
        return TURN_STATES[status]
    if not opened:
        return "closed"
    if status == "inProgress" and owned:
        return "working"
    return "unknown"


def _children(state, history, root, owners, pid):
    rows = []
    seen = {root}
    # Only a thread held by this CLI can be working. Rank those before LIMIT
    # so an older active task cannot be buried by a long list of completions.
    owned = {key: _latest_turn(history, key) for key, owner in owners.items()
             if key != root and owner == pid}
    running = [key for key, turn in owned.items() if turn == "inProgress"]
    slots = ",".join("?" for _ in running) or "NULL"
    columns = {col[1] for col in state.execute("PRAGMA table_info(threads)")}
    recent = "COALESCE(t.updated_at_ms, t.created_at_ms)" if "updated_at_ms" in columns else "t.created_at_ms"

    def walk(parent, depth):
        if depth > 12 or len(rows) >= MAX_ROWS:
            return
        # Sort siblings at each level. A nested row must follow its own parent.
        children = state.execute(f"""
            SELECT t.id, t.agent_path, t.agent_nickname, e.status
            FROM thread_spawn_edges e JOIN threads t ON t.id = e.child_thread_id
            WHERE e.parent_thread_id = ? AND t.archived = 0
            ORDER BY CASE WHEN e.status='open' AND t.id IN ({slots}) THEN 0 ELSE 1 END,
                     {recent} DESC, t.created_at_ms DESC, t.id LIMIT ?""", (parent, *running, MAX_ROWS))
        for key, path, nickname, edge in children:
            if len(rows) >= MAX_ROWS:
                break
            if key in seen or not THREAD.fullmatch(key) or owners.get(key, pid) != pid:
                continue
            seen.add(key)
            name = _label(path).rstrip("/").rsplit("/", 1)[-1]
            alias = _label(nickname)
            turn = owned[key] if key in owned else _latest_turn(history, key)
            rows.append({"name": name or alias or "Subagent", "depth": depth,
                         "nickname": alias if name and alias != name else "",
                         "status": _status(turn, edge == "open", key in owned)})
            walk(key, depth + 1)

    walk(root, 1)
    return rows


def _roots(state, owners):
    # A thread resumed in the CLI can retain its original client ("vscode").
    # The writer lock identifies the running CLI. Use the thread's role to
    # distinguish its conversation from subagents, reviews and side chats.
    columns = {col[1] for col in state.execute("PRAGMA table_info(threads)")}
    role = "t.source IN ('cli', 'vscode')"
    if "thread_source" in columns:
        role = f"(t.thread_source='user' OR (t.thread_source IS NULL AND {role}))"
    if "attached_thread_parent_id" in columns:
        role += " AND t.attached_thread_parent_id IS NULL"
    query = f"""
        SELECT 1 FROM threads t
        WHERE t.id=? AND t.archived=0 AND t.agent_path IS NULL AND {role}
          AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges e WHERE e.child_thread_id=t.id)"""
    roots = {}
    for key, pid in owners.items():
        if state.execute(query, (key,)).fetchone():
            roots.setdefault(pid, []).append(key)
    return roots


def _group(state, history, root, owners, pid):
    rows = _children(state, history, root, owners, pid)
    if rows:
        token = hashlib.sha256(f"{pid}/{root}".encode()).hexdigest()[:20]
        return {"key": token, "rows": rows}


def resumed(home, keys):
    """Resolve exact CLI resume targets to live root writers, never by title or folder.

    One app server can write multiple independent user threads. Keep them separate.
    The caller must verify which profile owns the server before displaying anything.
    """
    if not keys:
        return {}
    try:
        owners = _writers(home, None)
        wanted = {key: owners[key] for key in keys if key in owners}
        if not wanted:
            return {}
        result = {}
        with closing(_database(home / "state_5.sqlite")) as state:
            state.execute("BEGIN")
            for pid, roots in _roots(state, wanted).items():
                for root in roots:
                    result[root] = (pid, None)
            if not result:
                return {}
            # A missing history index should hide only the child list.
            try:
                with closing(_database(home / "thread_history_1.sqlite")) as history:
                    history.execute("BEGIN")
                    for key, (pid, _) in result.items():
                        result[key] = (pid, _group(state, history, key, owners, pid))
            except (OSError, sqlite3.Error):
                pass
        # Unrelated conversations may be opening and closing during a poll.
        held = _writers(home, {pid for pid, _ in result.values()})
        return {key: value for key, value in result.items() if held.get(key) == value[0]}
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return {}


def snapshot(home, pids):
    """One batch per poll. Missing locks, ambiguous roots or schema changes hide the tree."""
    if not pids:
        return {}
    try:
        owners = _writers(home, pids)
        if not owners:
            return {}
        result = {}
        with closing(_database(home / "state_5.sqlite")) as state, \
                closing(_database(home / "thread_history_1.sqlite")) as history:
            state.execute("BEGIN")
            history.execute("BEGIN")
            for pid, keys in _roots(state, owners).items():
                if len(keys) != 1:
                    continue
                group = _group(state, history, keys[0], owners, pid)
                if group:
                    result[pid] = group
        # A CLI can switch threads without changing PID. Discard a racing poll.
        return result if not result or _writers(home, pids) == owners else {}
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return {}
