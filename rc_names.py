#!/usr/bin/env python3
"""Remote Control names: a Claude Code session is called the same on claude.ai
as it is in the terminal.

Claude Code 2.1.335 (checked 2026-12-03) leaves the claude.ai title behind in
three cases: a new session is named at random ("goosktop-reactive-melody"); a
resumed session keeps whatever claude.ai last showed, not its /rename title;
and a /rename typed from the phone in a 2.1.334 session never reached
claude.ai. Two pieces fix that:

  rc_names.py hook   SessionStart hook. A new session with no name of its own
                     is named after its Herdr tab (or space), the same way a
                     /rename would. Claude holds that name back until the
                     first message, so the hook also leaves it for the watch,
                     which puts it on claude.ai straight away.
  rc_names.py watch  Runs in the background. Whenever a live session's name
                     (its last /rename, kept in its transcript) differs from
                     its claude.ai title, it sets the title, with the same
                     call and the same login Claude Code itself uses.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import switchr

API = "https://api.anthropic.com/v1/code/sessions/"
POLL = 3
RETRY = 60
RECHECK = 300
PENDING = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "powr" / "rc-names"
# Herdr names a fresh tab "1", "2"... or after its program; those say nothing.
GENERIC_TAB = re.compile(r"^(\d+|terminal|shell|bash|zsh|claude|claude code)$", re.I)


# ------------------------------------------------------------- the name

def herdr_name(where):
    """A session's name from Herdr's "space / tab"; None when there is none."""
    if not isinstance(where, str) or not where.strip():
        return None
    space, _, tab = (part.strip() for part in where.partition(" / "))
    if not tab or GENERIC_TAB.match(tab) or tab == space:
        return space or None
    if not space:
        return tab
    return f"{space} · {tab}"


def hook(stdin=sys.stdin, stdout=sys.stdout, environ=os.environ):
    """SessionStart: name a brand-new, unnamed session after its Herdr tab."""
    try:
        event = json.load(stdin)
    except ValueError:
        return
    if event.get("source") != "startup" or event.get("session_title"):
        return
    terminal = environ.get("HC_TERMINAL_ID")
    if not terminal:
        return
    try:
        info = switchr._hc(["get", terminal])
    except switchr.SwitchrError:
        return
    name = herdr_name((info.get("labels") or {}).get("where"))
    if name:
        session = event.get("session_id")
        if isinstance(session, str) and re.fullmatch(r"[0-9a-f-]{36}", session):
            try:
                PENDING.mkdir(parents=True, exist_ok=True)
                (PENDING / session).write_text(name)
            except OSError:
                pass
        json.dump({"hookSpecificOutput": {"hookEventName": "SessionStart", "sessionTitle": name}}, stdout)


# ------------------------------------------------------------ the watch

def _alive(pid):
    return Path(f"/proc/{pid}").exists()


class Titles:
    """The last /rename of each transcript, reading only what was appended."""

    def __init__(self):
        self.seen = {}  # path -> (bytes read, title)

    def of(self, session):
        """The session's /rename title; before its first message, the name the hook gave it."""
        pending = PENDING / session
        for path in (switchr.main_home("claude") / "projects").glob(f"*/{session}.jsonl"):
            title = self.read(path)
            if title:
                pending.unlink(missing_ok=True)
                return title
        try:
            return pending.read_text().strip() or None
        except OSError:
            return None

    def read(self, path):
        done, title = self.seen.get(path, (0, None))
        try:
            size = path.stat().st_size
            if size < done:
                done, title = 0, None
            if size > done:
                with open(path, "rb") as handle:
                    handle.seek(done)
                    chunk = handle.read(size - done)
                cut = chunk.rfind(b"\n") + 1  # an unfinished last line waits
                for line in chunk[:cut].splitlines():
                    if b'"custom-title"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    value = record.get("customTitle") if isinstance(record, dict) else None
                    if record.get("type") == "custom-title" and isinstance(value, str) and value.strip():
                        title = value.strip()
                done += cut
        except OSError:
            return title
        self.seen[path] = (done, title)
        return title


def token_for(pid):
    """The claude.ai login of the account a running Claude is on, if still valid."""
    found = switchr.account_of(pid, "claude")
    entry = switchr.account("claude", found[1]) if found else None
    creds = switchr._read_credentials("claude", entry) if entry else None
    if not creds or (creds[3] and creds[3] < time.time() + 60):
        return None  # Claude renews its own login; try again later
    return creds[1]


def _call(method, cse, token, body=None):
    request = urllib.request.Request(
        API + cse, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "anthropic-version": "2023-06-01", "User-Agent": "powr-rc-names"})
    with urllib.request.urlopen(request, timeout=15) as reply:
        data = json.loads(reply.read() or b"{}")
    return data.get("session", data) if isinstance(data, dict) else {}


def remote_title(cse, token):
    return _call("GET", cse, token).get("title")


def set_remote_title(cse, token, title):
    _call("PUT", cse, token, {"title": title})


def sync_once(titles, done, wait, now=None):
    """One pass over the live sessions; `done` maps (pid, bridge) to the title
    claude.ai was last seen to show and when, `wait` to when to try again."""
    now = time.time() if now is None else now
    changed = []
    for path in (switchr.main_home("claude") / "sessions").glob("*.json"):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        pid, bridge, session = record.get("pid"), record.get("bridgeSessionId"), record.get("sessionId")
        if not (pid and bridge and session) or not _alive(pid):
            continue
        title = titles.of(session)
        key = (pid, bridge)
        # Asked again now and then: a Claude that sends its own title would
        # otherwise undo the name unseen.
        if not title or wait.get(key, 0) > now or (
                done.get(key, (None, 0))[0] == title and now - done[key][1] < RECHECK):
            continue
        cse = "cse_" + bridge.removeprefix("session_")
        try:
            token = token_for(pid)
            if token is None:
                raise OSError("no valid login")
            if remote_title(cse, token) != title:
                set_remote_title(cse, token, title)
                changed.append((title, cse))
            done[key] = (title, now)
            wait.pop(key, None)
        except (OSError, ValueError, urllib.error.URLError):
            wait[key] = now + RETRY
    live = {(r_pid, r_bridge) for r_pid, r_bridge in done if _alive(r_pid)}
    for key in set(done) - live:
        done.pop(key)
    return changed


def watch():
    titles, done, wait = Titles(), {}, {}
    while True:
        for title, cse in sync_once(titles, done, wait):
            print(f"rc-names: {cse} is now {title!r}", flush=True)
        time.sleep(POLL)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["hook"]:
        return hook()
    if argv == ["watch"]:
        return watch()
    return "usage: rc_names.py hook | watch"


if __name__ == "__main__":
    sys.exit(main())
