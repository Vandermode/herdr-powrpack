#!/usr/bin/env python3
"""Switchr: run each Claude Code / Codex terminal on the account you choose.

The main account is the agent's own folder (~/.claude with ~/.claude.json,
~/.codex) and is never written here. An extra account lives in a folder of its
own under the data directory whose entries are symlinks to the main folder, so
settings, skills, history and projects are shared, except for the login.
"""

import argparse
import json
import os
import base64
import concurrent.futures
import contextlib
import fcntl
import hashlib
import http.client
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

import switchr_gemini as gemini
import switchr_subagents
import powr_session_switch as desktop_session
from switchr_proxy import RelayProfile, start_relay
from switchr_profile import AGY_MODEL, agy_home, agy_token_path, CODEX_ENDPOINTS, SwitchrError, profile_env, validate_profile

# ---------------------------------------------------------------- constants

KINDS = ("claude", "codex", "gemini")
ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "gemini": "SWITCHR_AGY_PROFILE"}
AGENT = {"claude": "claude", "codex": "codex", "gemini": "agy"}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")

# Entries of the main folder that must NOT be shared: each extra home keeps its
# own. Everything else is linked. Settled 2026-11-13 by listing both folders
# on a working machine and asking of each entry: would two agents on different
# accounts, running at once, corrupt it or leak one account into the other?
OWN = {
    "claude": {
        ".credentials.json",  # the login itself
        ".claude.json",  # account identity and per-account caches; main's lives outside ~/.claude
        ".claude.json.lock",  # lock for that file
        "backups",  # backups of .claude.json
        "daemon",  # background process state, one set per running config
        "policy-limits.json",  # organisation policy: differs per account
        "policy-limits.json.signature-iat.json",
        "policy-limits.json.signature.json",
        "policy-limits.json.stamp.json",
        "remote-settings.json",  # organisation-managed settings: differs per account
        "remote-settings.json.signature-iat.json",
        "remote-settings.json.signature.json",
        "remote-settings.json.synced-at",
    },
    "codex": {
        "auth.json",  # the login itself
        "auth.json.lock",  # lock for that file
        "auth.lock",
        "accounts",  # saved logins
        ".current-account",  # which login is active
        "app-server-control",  # live control socket of one running process
        "app-server-daemon",  # background process state
        "ipc",  # sockets between running processes
        "node_repl",  # per-process helper state
        "models_cache.json",  # model list depends on the plan of the account
        "slash_command_usage.json",  # independent interactive clients rewrite this file
    },
}

# Keys of main ~/.claude.json copied into an extra account's own .claude.json,
# so MCP servers, project trust and onboarding carry over without the login.
SHARED_CLAUDE_KEYS = ("mcpServers", "projects", "githubRepoPaths",
                      "hasCompletedOnboarding", "lastOnboardingVersion")


# -------------------------------------------------------------------- paths

def data_dir():
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "switchr"


def main_home(kind):
    return Path.home() / f".{kind}"


def main_claude_json():
    return Path.home() / ".claude.json"


# ----------------------------------------------------------------- registry

def _empty_registry():
    # `main` names the agent's own login folder; `default` is the account new
    # agents start on (None: the one in the agent's own folder). No account
    # ranks above another: "main" only says where its login lives.
    return {"main": dict.fromkeys(KINDS, "main"), "default": dict.fromkeys(KINDS),
            "colors": {kind: {} for kind in KINDS}, "accounts": []}


def load_registry():
    try:
        reg = json.loads((data_dir() / "accounts.json").read_text())
    except (OSError, ValueError):
        return _empty_registry()
    if not isinstance(reg, dict):
        return _empty_registry()
    base = _empty_registry()
    base.update({k: v for k, v in reg.items() if k in base})
    if not isinstance(base["default"], dict):
        base["default"] = _empty_registry()["default"]
    if not isinstance(base["colors"], dict):
        base["colors"] = _empty_registry()["colors"]
    for kind in KINDS:
        if not isinstance(base["colors"].get(kind), dict):
            base["colors"][kind] = {}
    return base


# The colours an account's badge can wear, named after the terminal's own six
# so they follow the theme (the panel maps them to ansi1..ansi6). No colour is
# the theme's accent.
COLORS = ("red", "green", "yellow", "blue", "magenta", "cyan")


def color_of(kind, name, reg=None):
    reg = reg or load_registry()
    found = reg["colors"][kind].get(name)
    return found if found in COLORS else None


def set_color(kind, name, color):
    """Give `name`'s badge one of COLORS, or the accent again with None."""
    _check_kind(kind)
    if color is not None and color not in COLORS:
        raise SwitchrError(f"no colour {color!r}; pick one of {', '.join(COLORS)} or none")
    if account(kind, name) is None:
        raise SwitchrError(f"no {kind} account named {name!r}")
    reg = load_registry()
    if color is None:
        reg["colors"][kind].pop(name, None)
    else:
        reg["colors"][kind][name] = color
    save_registry(reg)


def default_name(kind, reg=None):
    """The account new `kind` agents start on: the one chosen, if it is still there
    and logged in, else the one in the agent's own folder."""
    reg = reg or load_registry()
    chosen = reg["default"].get(kind)
    for entry in reg["accounts"]:
        if entry.get("kind") == kind and entry.get("name") == chosen and (kind == "gemini" or not entry.get("pending")):
            return chosen
    return reg["main"].get(kind, "main")


def set_default(kind, name):
    """Make `name` the account new `kind` agents start on."""
    _check_kind(kind)
    entry = account(kind, name)
    if entry is None:
        raise SwitchrError(f"no {kind} account named {name!r}")
    if entry.get("pending"):
        raise SwitchrError(f"{name!r} is not logged in yet")
    reg = load_registry()
    before = dict(reg["default"])
    reg["default"][kind] = None if entry.get("main") else name
    save_registry(reg)
    try:
        sync_programs()
    except SwitchrError:
        reg["default"] = before
        save_registry(reg)
        raise


def save_registry(reg):
    directory = data_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".accounts-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(reg, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, directory / "accounts.json")
    except BaseException:
        with_suppress_unlink(tmp)
        raise


def with_suppress_unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def account(kind, name):
    reg = load_registry()
    if name == reg["main"].get(kind, "main"):
        return {"kind": kind, "name": name, "home": None, "main": True}
    for entry in reg["accounts"]:
        if entry.get("kind") == kind and entry.get("name") == name:
            return entry
    return None


# ------------------------------------------------------------------- homes

def _guard_home(kind, home):
    """Refuse any home but exactly <data dir>/<kind>/<valid name>: never a main
    folder, never the data directory or a kind's folder (which hold every account)."""
    path = Path(home).resolve()
    data = data_dir().resolve()
    for other in KINDS:
        main = main_home(other).resolve()
        if path == main or main in path.parents:
            raise SwitchrError(f"refusing {path}: it is (or is inside) the main {other} folder")
    if kind not in KINDS or path.parent != data / kind or not NAME_RE.match(path.name):
        raise SwitchrError(f"refusing {path}: not an account folder in {data / kind}")
    return path


def _sync_claude_json(home):
    try:
        main = json.loads(main_claude_json().read_text())
    except (OSError, ValueError):
        return
    if not isinstance(main, dict):
        return
    target = home / ".claude.json"
    try:
        own = json.loads(target.read_text())
        if not isinstance(own, dict):
            own = {}
    except (OSError, ValueError):
        own = {}
    for key in SHARED_CLAUDE_KEYS:
        if key in main:
            own[key] = main[key]
    fd, tmp = tempfile.mkstemp(dir=home, prefix=".claude.json-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(own, handle, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        with_suppress_unlink(tmp)
        raise


FORKED = ".switchr-forked"


def _set_aside(home, link):
    """Move a real file or folder that took a shared link's place into
    <home>/.switchr-forked/<name>.<time>, so the link can be made again."""
    folder = home / FORKED
    folder.mkdir(mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"{link.name}.{stamp}"
    n = 1
    while os.path.lexists(target):
        n += 1
        target = folder / f"{link.name}.{stamp}-{n}"
    os.rename(link, target)
    print(f"switchr: {link.name} in {home} was a copy instead of the shared one; "
          f"kept it as {target} and shared the main one again", file=sys.stderr)


def prepare_home(kind, home):
    """Make `home` an extra account folder that mirrors main except the login."""
    home = Path(home)
    _guard_home(kind, home)
    gemini.directory(data_dir())
    gemini.directory(home.parent)
    gemini.directory(home)
    main = main_home(kind)
    if kind == "gemini":
        root = gemini.directory(agy_home(home))
        for folder in (".runtime", ".config", ".gemini", ".gemini/antigravity-cli"):
            gemini.directory(root / folder)
        return
    for link in home.iterdir():
        if link.is_symlink() and not link.exists():
            link.unlink()
    if main.is_dir():
        for entry in main.iterdir():
            if entry.name in OWN[kind]:
                continue
            link = home / entry.name
            if link.is_symlink():
                if Path(os.readlink(link)) == entry:
                    continue
                link.unlink()
            elif os.path.lexists(link):
                # An agent saved a shared file by writing a new one over the
                # link (Claude's settings.json through /config, Codex's
                # config.toml). Left alone it would differ from main forever.
                _set_aside(home, link)
            link.symlink_to(entry)
    if kind == "claude":
        _sync_claude_json(home)


# ---------------------------------------------------------------- accounts

def _jwt_payload(token):
    try:
        part = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (AttributeError, IndexError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _claude_auth_status(home, cwd=None):
    """Run `claude auth status` for `home` (None = main). The one seam tests stub."""
    env = profile_env("claude", home)
    try:
        out = subprocess.run(["claude", "auth", "status"], env=env, capture_output=True,
                             text=True, cwd=cwd, timeout=15, stdin=subprocess.DEVNULL)
        data = json.loads(out.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return data if isinstance(data, dict) else None


def claude_profile_status(status):
    if not status or type(status.get("loggedIn")) is not bool:
        raise SwitchrError("Could not verify Claude's effective login")
    if (status.get("apiProvider") != "firstParty" or
            (status["loggedIn"] and status.get("authMethod") not in ("claude.ai", "oauth"))):
        raise SwitchrError("Switchr requires a first-party Claude subscription login")
    return status


def identity(kind, home):
    """{"email", "org"} of the login in `home` (None = main), or None when logged out."""
    if kind == "gemini" and home:
        _guard_home(kind, home)
    verified = validate_profile(kind, home, Path.cwd())
    if kind == "gemini":
        return verified
    if kind == "claude":
        status = _claude_auth_status(home)
        if not status or not status.get("loggedIn"):
            return None
        claude_profile_status(status)
        return {"email": status.get("email"), "org": status.get("orgId")}
    try:
        auth = json.loads(((Path(home) if home else main_home("codex")) / "auth.json").read_text())
        tokens = auth["tokens"]
        email = _jwt_payload(tokens["id_token"]).get("email")
        org = tokens.get("account_id")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return {"email": email, "org": org} if email else None


def running_homes():
    """Home path -> pids of this user's processes started with an extra home."""
    found = {}
    uid = os.getuid()
    wanted = {ENV[kind].encode() + b"=" for kind in KINDS}
    wanted.add(b"GEMINI_CLI_HOME=")  # In-use guard for terminals started before the migration.
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            raw = (proc / "environ").read_bytes()
        except OSError:
            continue
        for item in raw.split(b"\0"):
            if any(item.startswith(prefix) for prefix in wanted):
                value = item.split(b"=", 1)[1].decode(errors="replace")
                if value:
                    found.setdefault(value, []).append(int(proc.name))
    return found


def _is_running(entry):
    home = str(entry["home"])
    running = running_homes()
    return bool(running.get(home) or running.get(str(Path(home).resolve())))


def _check_name(name):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SwitchrError(f"{name!r} is not a valid account name "
                           "(lowercase letters, digits and dashes, up to 24, starting with a letter or digit)")


def _check_kind(kind):
    if kind not in KINDS:
        raise SwitchrError(f"unknown kind {kind!r}; use one of {', '.join(KINDS)}")


def _taken(reg, kind, name):
    return name == reg["main"].get(kind, "main") or any(
        e.get("kind") == kind and e.get("name") == name for e in reg["accounts"])


def add(kind, name):
    _check_kind(kind)
    _check_name(name)
    reg = load_registry()
    if _taken(reg, kind, name):
        raise SwitchrError(f"a {kind} account named {name!r} already exists")
    home = data_dir() / kind / name
    _guard_home(kind, home)
    prepare_home(kind, home)
    entry = {"kind": kind, "name": name, "home": str(home), "pending": True}
    reg["accounts"].append(entry)
    save_registry(reg)
    return entry


def _drop(kind, name):
    """Delete an extra account's folder (links only, never what they point at) and entry."""
    reg = load_registry()
    for entry in reg["accounts"]:
        if entry.get("kind") == kind and entry.get("name") == name:
            home = _guard_home(kind, entry["home"])
            reg["accounts"].remove(entry)
            reg["colors"][kind].pop(name, None)
            if reg["default"].get(kind) == name:
                reg["default"][kind] = None
            save_registry(reg)
            if home.is_dir() and not home.is_symlink():
                shutil.rmtree(home)
            return


class DuplicateAntigravityLogin(SwitchrError):
    """A private alias is signed in to an already registered Google account."""


def confirm(kind, name):
    entry = account(kind, name)
    if entry is None or entry.get("main"):
        raise SwitchrError(f"no extra {kind} account named {name!r}")
    pending = bool(entry.get("pending"))

    def refuse(why):
        if kind == "gemini" and found is not None:
            raise DuplicateAntigravityLogin(why)
        if pending and kind != "gemini":
            _drop(kind, name)
        raise SwitchrError(why)

    found = identity(kind, entry["home"])
    if found is None:
        if kind == "gemini" and pending:
            raise SwitchrError(f"Google sign-in for {name!r} is incomplete. Choose Finish login to continue.")
        refuse(f"{kind} account {name!r} is not logged in")
    if found == identity(kind, None):
        refuse(f"{found['email']} is already the main {kind} account")
    for other in load_registry()["accounts"]:
        if other.get("kind") == kind and other.get("name") != name and not other.get("pending") \
                and identity(kind, other["home"]) == found:
            refuse(f"{found['email']} is already the {kind} account {other['name']!r}")
    reg = load_registry()
    for item in reg["accounts"]:
        if item.get("kind") == kind and item.get("name") == name:
            item.pop("pending", None)
            entry = item
    save_registry(reg)
    sync_programs()
    return {**entry, "email": found["email"]}  # the identity seen, so callers need not ask again


def rename(kind, old, new):
    _check_kind(kind)
    _check_name(new)
    reg = load_registry()
    if old == new:
        raise SwitchrError("the new name is the same as the old one")
    if _taken(reg, kind, new):
        raise SwitchrError(f"a {kind} account named {new!r} already exists")
    if old in reg["colors"][kind]:
        reg["colors"][kind][new] = reg["colors"][kind].pop(old)
    if old == reg["main"].get(kind, "main"):
        reg["main"][kind] = new
        save_registry(reg)
        sync_programs()
        return {"kind": kind, "name": new, "home": None, "main": True}
    for entry in reg["accounts"]:
        if entry.get("kind") == kind and entry.get("name") == old:
            old_home = _guard_home(kind, entry["home"])
            new_home = data_dir() / kind / new
            _guard_home(kind, new_home)
            if _is_running(entry):
                raise SwitchrError(f"{old!r} is in use by a running {kind}; close it first")
            if new_home.exists():
                raise SwitchrError(f"{new_home} already exists")
            if old_home.is_dir():
                os.rename(old_home, new_home)
            entry["name"], entry["home"] = new, str(new_home)
            if reg["default"].get(kind) == old:
                reg["default"][kind] = new
            save_registry(reg)
            sync_programs()
            return entry
    raise SwitchrError(f"no {kind} account named {old!r}")


def remove(kind, name):
    _check_kind(kind)
    entry = account(kind, name)
    if entry is None:
        raise SwitchrError(f"no {kind} account named {name!r}")
    if entry.get("main"):
        raise SwitchrError("the main account cannot be removed")
    _guard_home(kind, entry["home"])
    if _is_running(entry):
        raise SwitchrError(f"{name!r} is in use by a running {kind}; close it first")
    _drop(kind, name)
    sync_programs()


def _programs_path():
    base = os.environ.get("HERDR_APP_HOME")
    return (Path(base) if base else Path.home() / ".config" / "herdr-app") / "programs.json"


OWNED_KEY = re.compile(r"^switchr-(?:%s)-" % "|".join(KINDS))
# Both WSL and SSH resolve this on the selected machine. The machine's
# Switchr settings decide whether a new thread uses a shared app server.
CODEX_DEFAULT_RUN = ["sh", "-c", 'exec "$HOME/.local/bin/herdr-switchr" "$@"',
                     "herdr-switchr", "run-default", "codex"]


def _menu_run(script, kind, name):
    return [script, "run", kind, name]


def sync_programs():
    """Make the new-agent menu start on the default account and list every other
    account once, touching nothing else."""
    if os.environ.get("SWITCHR_REMOTE") == "1":
        return  # The Herdr window owns programs.json on the desktop.
    path = _programs_path()
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as error:
        raise SwitchrError(f"cannot read {path}: {error}")
    if not isinstance(data, dict):
        raise SwitchrError(f"{path} is not a JSON object")
    table = data.get("programs")
    table = table if isinstance(table, dict) else {}
    table = {k: v for k, v in table.items() if not OWNED_KEY.match(k)}
    table.setdefault("agy", {"name": "Antigravity CLI", "run": ["agy"]})
    for kind in KINDS:
        table.setdefault(f"switchr-remote-{kind}", {"name": f"{kind.capitalize()} · Switchr",
                                                    "run": ["herdr-switchr", "run-default", kind]})
    remote = table["switchr-remote-gemini"]
    if (isinstance(remote, dict) and remote.get("name") == "Gemini · Switchr"
            and remote.get("run") == ["herdr-switchr", "run-default", "gemini"]):
        remote["name"] = "Gemini · Switchr (Antigravity)"
    script = str(Path(__file__).resolve())
    reg = load_registry()
    for kind in KINDS:
        default = default_name(kind, reg)
        names = [reg["main"].get(kind, "main")] + [
            e["name"] for e in reg["accounts"] if e.get("kind") == kind and not e.get("pending")]
        if kind == "gemini":
            # programs.json covers every machine. Only these local account
            # entries need the WSL launcher; the built-in Gemini stays portable.
            for name in dict.fromkeys([default, *names]):
                key = "switchr-gemini--default" if name == default else f"switchr-gemini-{name}"
                title = f"Gemini · {name}" + (" (default)" if name == default else "")
                table[key] = {"name": title, "run": _menu_run(script, kind, name)}
            continue
        if len(names) > 1:
            for name in names:
                if name != default:
                    table[f"switchr-{kind}-{name}"] = {
                        "name": f"{kind.capitalize()} \u00b7 {name}", "run": _menu_run(script, kind, name)}
        own = table.get(kind) if isinstance(table.get(kind), dict) else None
        ours = bool(own and isinstance(own.get("run"), list) and
                    (own["run"][:1] == [script] or kind == "codex" and own["run"] == CODEX_DEFAULT_RUN))
        if (kind == "codex" and (not own or "run" not in own or ours)
                and sys.platform.startswith("linux") and shared_codex_enabled()):
            table[kind] = {**(own or {}), "run": CODEX_DEFAULT_RUN}
            continue
        if own and "run" in own and not ours:
            if default != reg["main"].get(kind, "main"):
                raise SwitchrError(f"{path} already sets how {kind} starts; Switchr left it alone")
            continue
        if default == reg["main"].get(kind, "main"):
            if ours:
                own = {k: v for k, v in own.items() if k != "run"}
                if own:
                    table[kind] = own
                else:
                    table.pop(kind)
        else:
            table[kind] = {**(own or {}), "run": _menu_run(script, kind, default)}
    data["programs"] = table
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".programs-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with_suppress_unlink(tmp)
        raise


def login(kind, name):
    """Add `name` if new, run the agent's own login in its home, then confirm."""
    _check_kind(kind)
    _check_name(name)
    entry = account(kind, name)
    if entry is not None and entry.get("main"):
        raise SwitchrError("the main account is logged in through the agent itself, not Switchr")
    if entry is not None and not entry.get("pending"):
        if kind != "gemini" or identity(kind, entry["home"]):
            raise SwitchrError(f"{name} is already logged in; remove it first to log in again.")
        # A pre-migration alias must pass duplicate checks before any launch.
        reg = load_registry()
        for item in reg["accounts"]:
            if item["kind"] == kind and item["name"] == name:
                item["pending"] = True
        save_registry(reg)
    login_home = entry["home"] if entry else data_dir() / kind / name
    if entry is None:
        entry = add(kind, name)
    else:
        prepare_home(kind, entry["home"])
    validate_profile(kind, login_home, login_home)
    argv = {"claude": ["claude", "auth", "login"], "codex": ["codex", "login"], "gemini": ["agy", "acp", "--login"]}[kind]
    if kind == "codex" and os.environ.get("SWITCHR_REMOTE") == "1":
        argv.append("--device-auth")
    env = account_environment(kind, entry)
    if kind == "codex":
        argv[1:1] = codex_profile_flags(CODEX_ENDPOINTS)
    if kind == "gemini":
        if identity(kind, login_home):
            try:
                done = confirm(kind, name)
                return f"{kind} account {name!r} is logged in as {done['email']}"
            except DuplicateAntigravityLogin:
                print("This alias has a duplicate login. Use /logout in this private Antigravity profile, "
                      "then sign in with a different account and exit.", flush=True)
                argv = ["agy", "--model", AGY_MODEL]
        else:
            print("Sign in with Google in Antigravity to finish adding the account.", flush=True)
    try:
        result = subprocess.run(argv, env=env, cwd=entry["home"])
    except OSError as error:
        raise SwitchrError(f"cannot start {argv[0]}: {error}")
    if kind == "gemini" and result.returncode != 0:
        raise SwitchrError(f"Antigravity exited with status {result.returncode}. Choose Finish login to retry.")
    done = confirm(kind, name)
    return f"{kind} account {name!r} is logged in as {done['email']}"


# ------------------------------------------------------------------- limits

# Verified live 2026-11-13 (usage); renewal taken from the MIT-licensed
# rcosteira79/herdr-account-switch switcher.py and NOT yet verified live.
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_RENEW_URL = "https://platform.claude.com/v1/oauth/token"
CLAUDE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CODEX_RENEW_URL = "https://auth.openai.com/oauth/token"
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CACHE_SECONDS = 120
RENEW_WITHIN = 300
LOCK_WAIT = 15
# Per request. `list` asks every account at once, so a hung network costs
# about this long (twice with a renewal), not this long per account.
HTTP_TIMEOUT = 4


def _http(request):
    """The one seam for the network: returns the decoded JSON of a reply."""
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as reply:
        return json.loads(reply.read().decode())


def _cred_path(kind, entry):
    base = main_home(kind) if entry.get("main") else Path(entry["home"])
    return base / (".credentials.json" if kind == "claude" else "auth.json")


def _lock_path(kind, entry):
    return Path(entry["home"]) / ".switchr.lock"


@contextlib.contextmanager
def account_lock(kind, entry, wait=LOCK_WAIT):
    """Hold the account's lock; blocks up to `wait` seconds, then refuses."""
    try:
        path = _lock_path(kind, entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a")
    except OSError as error:
        raise SwitchrError(f"cannot open the lock for {kind} account {entry['name']!r}: {error}")
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise SwitchrError(f"{kind} account {entry['name']!r} is busy (lock held)")
                time.sleep(0.1)
        yield
    finally:
        handle.close()  # closing releases the flock


def _read_credentials(kind, entry):
    """(raw file dict, access token, refresh token, expiry in seconds, account id) or None."""
    try:
        raw = json.loads(_cred_path(kind, entry).read_text())
        if kind == "claude":
            oauth = raw["claudeAiOauth"]
            return (raw, oauth["accessToken"], oauth.get("refreshToken"),
                    float(oauth["expiresAt"]) / 1000, None)
        tokens = raw["tokens"]
        access = tokens["access_token"]
        exp = _jwt_payload(access).get("exp")
        return raw, access, tokens.get("refresh_token"), float(exp) if exp else None, tokens.get("account_id")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _main_credentials():
    return {os.path.realpath(main_home("claude") / ".credentials.json"),
            os.path.realpath(main_home("codex") / "auth.json")}


def _write_credentials(path, raw):
    # Switchr never rewrites a main login, even through a link to it.
    if os.path.realpath(path) in _main_credentials():
        raise SwitchrError(f"refusing to write {path}: it is a main account's login")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".cred-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(raw, handle, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with_suppress_unlink(tmp)
        raise


def _post_json(url, body, headers):
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", **headers})
    return _http(request)


def _lifetime(reply):
    try:
        seconds = float(reply.get("expires_in", 3600))
    except (TypeError, ValueError):
        return 3600.0
    return seconds if seconds > 0 else 3600.0


def _renew(kind, entry, creds):
    """Exchange the refresh token for a new pair and store it. True on success."""
    raw, _access, refresh, _exp, _account_id = creds
    if not refresh or entry.get("main"):
        return False
    try:
        if kind == "claude":
            scopes = raw["claudeAiOauth"].get("scopes") or []
            reply = _post_json(CLAUDE_RENEW_URL, {
                "grant_type": "refresh_token", "refresh_token": refresh,
                "client_id": CLAUDE_CLIENT_ID, "scope": " ".join(scopes)},
                {"User-Agent": "axios/1.15.2", "Accept": "application/json, text/plain, */*"})
            oauth = raw["claudeAiOauth"]
            oauth["accessToken"] = reply["access_token"]
            oauth["refreshToken"] = reply.get("refresh_token", refresh)
            oauth["expiresAt"] = int((time.time() + _lifetime(reply)) * 1000)
        else:
            reply = _post_json(CODEX_RENEW_URL, {
                "client_id": CODEX_CLIENT_ID, "grant_type": "refresh_token",
                "refresh_token": refresh, "scope": "openid profile email"},
                {"Accept": "application/json"})
            tokens = raw["tokens"]
            tokens["access_token"] = reply["access_token"]
            tokens["refresh_token"] = reply.get("refresh_token", refresh)
            if reply.get("id_token"):
                tokens["id_token"] = reply["id_token"]
            raw["last_refresh"] = datetime.now(timezone.utc).isoformat()
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError, http.client.HTTPException):
        return False
    try:
        _write_credentials(_cred_path(kind, entry), raw)
    except (OSError, SwitchrError):
        return False
    return True


def _cache_path():
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "switchr" / "usage.json"


def _cache_load():
    try:
        data = json.loads(_cache_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _cache_store(key, value):
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Accounts are asked at once (threads, and the panel and menu as separate
    # processes): read, change and write under one lock, or keys get lost.
    with open(path.parent / ".usage.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _cache_load()
        data[key] = {"at": time.time(), "value": value}
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".usage-")
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(data, handle)
            os.replace(tmp, path)
        except BaseException:
            with_suppress_unlink(tmp)
            raise


def _blank(state):
    return {"session": None, "week": None, "resets": None, "state": state}


def _percent(value):
    return int(round(value)) if isinstance(value, (int, float)) else None


def _parse_claude(reply):
    limits = [i for i in reply.get("limits") or [] if isinstance(i, dict)]
    session = [i for i in limits if i.get("group") == "session" and i.get("percent") is not None]
    weekly = [i for i in limits if i.get("group") == "weekly" and i.get("percent") is not None]
    top = max(weekly, key=lambda i: i["percent"], default=None)
    return {"session": _percent(session[0]["percent"]) if session else None,
            "week": _percent(top["percent"]) if top else None,
            "resets": top.get("resets_at") if top else None, "state": "ok"}


def _parse_codex(reply):
    window = reply.get("rate_limit") or {}
    primary = window.get("primary_window") or {}
    secondary = window.get("secondary_window") or {}
    reset = secondary.get("reset_at")
    resets = datetime.fromtimestamp(reset, timezone.utc).isoformat() if isinstance(reset, (int, float)) else None
    return {"session": _percent(primary.get("used_percent")),
            "week": _percent(secondary.get("used_percent")), "resets": resets, "state": "ok"}


def usage(kind, name, renew=True):
    """What is left on an account: session %, week %, when the week resets, and a state."""
    _check_kind(kind)
    entry = account(kind, name)
    if entry is None:
        raise SwitchrError(f"no {kind} account named {name!r}")
    if kind == "gemini" or os.environ.get("SWITCHR_REMOTE") == "1":
        if identity(kind, entry.get("home")):
            return _blank("signed-in")
        # The native main profile can also authenticate silently with Secret Service.
        return _blank("unknown" if kind == "gemini" and entry.get("main") else "logged-out")
    validate_profile(kind, entry.get("home"), Path.cwd())
    key = f"{kind}/{name}"
    cached = _cache_load().get(key)
    if cached and time.time() - cached.get("at", 0) < CACHE_SECONDS:
        return cached["value"]
    creds = _read_credentials(kind, entry)
    if creds is None:
        return _blank("logged-out")
    expiry = creds[3]
    if expiry is not None and expiry - time.time() < RENEW_WITHIN:
        # Switchr never rewrites the main login; extras only while no agent runs.
        if not renew or entry.get("main") or _is_running(entry):
            return _blank("unknown")
        try:
            with account_lock(kind, entry):
                creds = _read_credentials(kind, entry)  # another renewal may have won
                if creds is None:
                    return _blank("logged-out")
                if creds[3] is not None and creds[3] - time.time() < RENEW_WITHIN:
                    if _is_running(entry):  # an agent started after the first check
                        return _blank("unknown")
                    if not _renew(kind, entry, creds):
                        return _blank("unknown")
                    creds = _read_credentials(kind, entry)
        except (SwitchrError, OSError):
            return _blank("unknown")
        if creds is None:
            return _blank("unknown")
    _raw, access, _refresh, _exp, account_id = creds
    try:
        if kind == "claude":
            reply = _http(urllib.request.Request(CLAUDE_USAGE_URL, headers={
                "Authorization": f"Bearer {access}", "anthropic-beta": "oauth-2025-04-20"}))
            value = _parse_claude(reply)
        else:
            reply = _http(urllib.request.Request(CODEX_USAGE_URL, headers={
                "Authorization": f"Bearer {access}", "chatgpt-account-id": str(account_id),
                "User-Agent": "codex-cli", "Accept": "application/json"}))
            value = _parse_codex(reply)
    except (OSError, ValueError, AttributeError, TypeError, urllib.error.URLError,
            http.client.HTTPException):
        return cached["value"] if cached else _blank("unknown")
    try:
        _cache_store(key, value)
    except OSError:
        pass
    return value


def list_accounts(with_usage=True, kind_filter=None):
    """Every account, main first per kind, each with its usage.

    Without usage nothing goes to the network and `usage` is None. With it,
    every account is asked at once, so one hung account does not hold up the rest."""
    reg = load_registry()
    out = []
    for kind in KINDS:
        if kind_filter and kind != kind_filter:
            continue
        out.append((kind, reg["main"].get(kind, "main"), True, False))
        for entry in reg["accounts"]:
            if entry.get("kind") == kind:
                out.append((kind, entry["name"], False, bool(entry.get("pending"))))

    def safe(row):
        k, n, _m, p = row
        if p:
            return _blank("logged-out")
        try:
            return usage(k, n)
        except Exception:
            return _blank("unknown")
    if not with_usage:
        found = [None] * len(out)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(out))) as pool:
            found = list(pool.map(safe, out))
    defaults = {kind: default_name(kind, reg) for kind in KINDS}
    return [{"kind": k, "name": n, "main": m, "pending": p, "default": n == defaults[k],
             "color": color_of(k, n, reg), "usage": u}
            for (k, n, m, p), u in zip(out, found)]


# ---------------------------------------------------------------- launcher

def launch_argv(kind, name, args):
    """Environment changes and argv for an agent on `name`.

    The environment is a dict of changes; a None value means "remove".
    """
    entry = account(kind, name)
    if entry is None:
        raise SystemExit(f"switchr: no {kind} account named {name!r}")
    if kind == "gemini" and not any(a.startswith("-") and a.split("=", 1)[0].lstrip("-") == "model" for a in args):
        args = ["--model", AGY_MODEL, *args]
    argv = [AGENT[kind], *args]
    if entry.get("main"):
        return {ENV[kind]: None}, argv
    return {ENV[kind]: entry["home"]}, argv


def account_environment(kind, entry):
    return profile_env(kind, entry.get("home"))


def gemini_profiles():
    main = main_home("gemini")
    profiles = [main]
    for entry in load_registry()["accounts"]:
        if entry.get("kind") == "gemini":
            profiles.append(_guard_home("gemini", entry["home"]) / ".gemini")
    return profiles


def migrate_hooks():
    profiles = gemini_profiles()
    if any(os.path.lexists(config / "extensions/herdr-switchr") or (config / "tmp").is_symlink() for config in profiles):
        with gemini.storage_lock(data_dir()):
            for config in profiles:
                gemini.retire_legacy_hook(config)
                if (config / "tmp").is_symlink():
                    gemini.private_tmp(config, main_home("gemini"))


def manage_hooks(enable):
    profiles = gemini_profiles()
    with gemini.storage_lock(data_dir()):
        marker = data_dir() / "gemini-hooks-enabled"
        for config in profiles:
            gemini.private_tmp(config, main_home("gemini"))
            gemini.install_snapshot(config, enable, update=True)
        if enable:
            with tempfile.NamedTemporaryFile(mode="w", dir=marker.parent, delete=False) as f:
                f.write(gemini.DIGEST)
            os.replace(f.name, marker)
        else:
            marker.unlink(missing_ok=True)


def require_gemini_hooks(config):
    enabled = data_dir() / "gemini-hooks-enabled"
    if (not enabled.is_file() or enabled.is_symlink() or enabled.stat().st_uid != os.getuid()
            or enabled.stat().st_mode & 0o022 or enabled.read_text() != gemini.DIGEST):
        raise SwitchrError("Enable the reviewed Gemini hooks with switchr hooks enable")
    gemini.install_snapshot(config, True)


def codex_profile_flags(endpoints):
    flags = ["-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"',
             "-c", 'cli_auth_credentials_store="file"']
    for key, url in endpoints.items():
        flags.extend(["-c", f'{key}="{url}"'])
    return flags


def codex_proxy_environment(env, endpoints):
    if endpoints != CODEX_ENDPOINTS:
        # Both common spellings must bypass forward proxies for the approved listener.
        bypass = ",".join(dict.fromkeys(item.strip() for item in
                          (env.get("no_proxy", "") + "," + env.get("NO_PROXY", "") + ",127.0.0.1").split(",") if item.strip()))
        env["no_proxy"] = env["NO_PROXY"] = bypass


def _codex_setting(filename):
    """Read a private machine-local setting outside the project directory."""
    path = main_home("codex").parent / ".config/herdr-switchr" / filename
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        owner, info = path.parent.lstat(), os.fstat(f.fileno())
        if (not stat.S_ISDIR(owner.st_mode) or not stat.S_ISREG(info.st_mode)
                or any(s.st_uid != os.getuid() or s.st_mode & 0o077 for s in (owner, info))
                or info.st_size > 1024):
            raise SwitchrError("Use a private Switchr directory and Codex setting.")
        try:
            settings = json.loads(f.read(1025))
        except (ValueError, RecursionError):
            settings = None
    if not isinstance(settings, dict):
        raise SwitchrError(f"Invalid Switchr setting in {filename}.")
    return settings


def shared_codex_enabled():
    """Opt in on the machine running Switchr, never through project settings."""
    settings = _codex_setting("codex-launch.json")
    if settings is None:
        return False
    if settings not in ({"version": 1, "mode": "shared"}, {"version": 1, "mode": "standalone"}):
        raise SwitchrError("Invalid Codex launch setting. Check ~/.config/herdr-switchr/codex-launch.json.")
    return settings["mode"] == "shared"


def managed_codex():
    package = main_home("codex") / "packages/app-server-daemon"
    cli = (package / "current/bin/codex").resolve(strict=True)
    info = cli.stat()
    if (not cli.is_relative_to(package / "releases") or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022 or not os.access(cli, os.X_OK)):
        raise SwitchrError("Check the installed Codex app-server package and its permissions.")
    return cli


def codex_resume_client(managed, root):
    """Use a pinned two-profile picker only as the TUI on a shared connection."""
    home = main_home("codex").parent
    if root not in (home / ".codex", data_dir() / "codex/secondary"):
        return managed
    try:
        pin = _codex_setting("codex-resume.json")
        if pin is None:
            return managed
        release, digest = pin.get("release"), pin.get("sha256")
        if (set(pin) != {"version", "release", "sha256"} or pin["version"] != 1
                or not isinstance(release, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release)
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError("invalid picker pin")
        # Keep the native picker in step with Codex. The Herdr overlay
        # continues to use the current managed package after an upgrade.
        if not managed.parent.parent.name.startswith(release + "-"):
            raise ValueError("Codex version changed")
        # Do not invoke the shell launcher. It inserts --no-daemon. The
        # client checks the signed-in account and workspace against its own
        # private profile map before it asks for additional history rows.
        package = home / ".local/share/codex-shared-resume"
        folder = package / release / "bin"
        for directory in (package, folder.parent, folder):
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("insecure picker directory")
        cli = folder / "codex"
        for path in (cli, folder / "resume-profiles.json"):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("insecure picker file")
        if cli.resolve(strict=True) != cli or not os.access(cli, os.X_OK):
            raise ValueError("invalid picker path")
        checksum = hashlib.sha256()
        with cli.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                checksum.update(block)
        if checksum.hexdigest() != digest:
            raise ValueError("picker binary changed")
        return cli
    except (SwitchrError, OSError, ValueError, RuntimeError) as error:
        print(f"Switchr: using the standard Codex picker ({error}). Alt+Shift+A opens both accounts.", file=sys.stderr)
        return managed


def verify_control_home(root):
    # Switchr shares history, never the live server, its socket or credentials.
    for path in (root, root / "app-server-control", root / "app-server-daemon"):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path == root:
                raise
            continue
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & (0o022 if path == root else 0o077)):
            raise SwitchrError("Codex needs a separate, private control directory for each account.")
    sock = root / "app-server-control/app-server-control.sock"
    if sock.exists():
        for path in (sock, sock.resolve().parent):
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise SwitchrError("Unexpected Codex control socket permissions.")
        if not sock.is_socket():
            raise SwitchrError("Expected a Codex control socket.")
        for other in (main_home("codex"), *(data_dir() / "codex").glob("*")):
            if other == root or not other.is_dir() or other.is_symlink():
                continue
            other_sock = other / "app-server-control/app-server-control.sock"
            if other_sock.exists() and sock.samefile(other_sock):
                raise SwitchrError("Two Codex accounts point to the same server. Check CODEX_HOME.")
    return sock


def codex_listener(sock):
    if not sock.is_socket():
        return False
    # A dead listener may leave the socket file behind after a crash.
    target = str(sock.resolve())
    with Path("/proc/net/unix").open(errors="replace") as table:
        for line in table:
            fields = line.split(maxsplit=7)
            if (len(fields) == 8 and fields[3:6] == ["00010000", "0001", "01"]
                    and fields[7].rstrip("\n") == target):
                return True
    return False


def shared_codex_profile(entry, verified):
    # The daemon owns account credentials and provider settings. A per-process
    # relay cannot be transferred to a service with a different lifetime.
    if entry.get("pending") or verified != (CODEX_ENDPOINTS, None):
        raise SwitchrError("Shared Codex requires a signed-in first-party profile without a custom relay.")
    root = Path(entry.get("home") or main_home("codex"))
    if entry.get("home") and root != _guard_home("codex", root):
        raise SwitchrError("Unexpected Codex account home.")
    try:
        auth = (root / "auth.json").lstat()
    except FileNotFoundError:
        raise SwitchrError("Sign in to this Codex account before opening a shared thread.") from None
    if not stat.S_ISREG(auth.st_mode) or auth.st_uid != os.getuid() or auth.st_mode & 0o077:
        raise SwitchrError("Sign in to the selected Codex profile with a private auth file.")
    return root


def codex_history_profiles():
    """Only the two verified Switchr profiles on this machine can own a joinable writer."""
    if not sys.platform.startswith("linux") or not shared_codex_enabled():
        raise SwitchrError("Enable shared Codex on this Linux or WSL host to use Resume.")
    profiles = {}
    for name in ("main", "secondary"):
        entry = account("codex", name)
        if not entry or bool(entry.get("main")) != (name == "main") or entry.get("pending"):
            continue
        try:
            verified = validate_profile("codex", entry.get("home"), Path.home(), (), check_listener=True)
            root = shared_codex_profile(entry, verified)
            if name == "secondary" and root != data_dir() / "codex/secondary":
                continue
            profiles[name] = (root, verify_control_home(root))
        except (SwitchrError, OSError):
            continue
    return profiles


def codex_history():
    from switchr_history import history

    profiles = codex_history_profiles()
    return history(managed_codex(), profiles, default_name("codex"))


def shared_codex_launch(entry, env, args, verified):
    root = shared_codex_profile(entry, verified)
    managed = managed_codex()
    sock = verify_control_home(root)
    # Start from the account's home, outside workspace configuration. The
    # managed start is idempotent. Never restart, pair or enable Remote here.
    service_env = {k: env[k] for k in ("HOME", "PATH", "LANG", "LC_CTYPE", "USER", "LOGNAME",
                                      "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS") if k in env}
    service_env.update(HOME=str(Path.home()), CODEX_HOME=str(root))
    if not codex_listener(sock):
        try:
            subprocess.run([str(managed), "app-server", "daemon", "start"], cwd=Path.home(), env=service_env,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError):
            raise SwitchrError("Could not start this account's Codex app server. Check its installation.") from None
        if not codex_listener(verify_control_home(root)):
            raise SwitchrError("The selected Codex server did not open its private socket.")
    client_env = {k: v for k, v in env.items() if not k.startswith(("CODEX_", "OPENAI_"))}
    client_env.update(service_env)
    paper = client_env.pop("HERDR_CODEX_PAPER", None) == "1"
    display = (["-c", 'tui.theme="herdr-paper-v1"'] if paper and
               (root / "themes/herdr-paper-v1.tmTheme").is_file() else [])
    client = codex_resume_client(managed, root)
    return [str(client), "--remote", "unix://", *display, *args], client_env, entry["name"]


def prepare_agent(kind, name, args, *, shareable=False, moving=False, shared_main=False):
    # Only Switchr's standard interactive launches and explicit saved UUIDs
    # select this route. Custom CLI flags, including --remote, are never forwarded.
    standard = kind == "codex" and not shareable and not moving and (
        not args or len(args) == 2 and args[0] == "resume" and
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", args[1]))
    if shared_main and not (standard and args and sys.platform.startswith("linux")):
        raise SwitchrError("The shared shortcut requires a specific saved Codex thread.")
    shared_server = standard and sys.platform.startswith("linux") and (shared_main or shared_codex_enabled())
    if not shared_server and not shareable and kind == "codex" and "--no-daemon" not in args and (
            standard or os.environ.get("SWITCHR_REMOTE") == "1"):
        args = ["--no-daemon", *args]
    _, argv = launch_argv(kind, name, args)
    entry = account(kind, name)
    if shared_main and not entry.get("main"):
        raise SwitchrError("The shared shortcut requires the main profile.")
    if kind == "gemini" and not entry.get("main") and (entry.get("pending") or not identity(kind, entry["home"])):
        login(kind, name)
        entry = account(kind, name)
    if not entry.get("main"):  # Switchr never renews main, so only extras can race
        try:
            prepare_home(kind, Path(entry["home"]))
            with account_lock(kind, entry):  # wait out a renewal; released before exec
                pass
        except (SwitchrError, OSError) as error:
            raise SystemExit(f"switchr: {error}")
    env = account_environment(kind, entry)
    verified = validate_profile(kind, entry.get("home"), Path.cwd(), args, check_listener=True)
    if shared_server:
        return shared_codex_launch(entry, env, args, verified)
    if kind == "codex":
        endpoints, proxy = verified
        codex_proxy_environment(env, endpoints)
        if proxy:
            if shareable:
                env = RelayProfile(env)
            endpoints["openai_base_url"] = start_relay(*proxy, env)
        argv[1:1] = codex_profile_flags(endpoints)
        # Only the managed white-background launcher opts into this local
        # display preset. No caller-provided -c flag passes profile validation.
        if (env.pop("HERDR_CODEX_PAPER", None) == "1" and os.environ.get("SWITCHR_REMOTE") == "1"
                and not shareable and not moving and args == ["--no-daemon"]
                and (main_home("codex") / "themes" / "herdr-paper-v1.tmTheme").is_file()):
            argv[1:1] = ["-c", 'tui.theme="herdr-paper-v1"']
    if kind == "claude":
        status = claude_profile_status(_claude_auth_status(entry.get("home")))
        if moving and not status["loggedIn"]:
            raise SwitchrError("Sign in on the target Claude account before moving.")
    return argv, env, entry["name"] if kind != "gemini" or verified else None


def prepare_shareable_move(kind, source, name, saved, source_env):
    target = account(kind, name)
    if kind not in ("codex", "claude") or target is None or target.get("pending") or not account(kind, source):
        raise SwitchrError("Select a confirmed Switchr account on this machine.")
    if kind == "codex" and identity(kind, target.get("home")) is None:
        raise SwitchrError("Sign in on the target Codex account before moving.")
    if target.get("home"):
        prepare_home(kind, Path(target["home"]))
    if saved:
        if str(uuid.UUID(saved)) != saved:
            raise SwitchrError("Invalid native conversation identity.")
        store = "sessions" if kind == "codex" else "projects"
        shared = (main_home(kind) / store).resolve()
        source_home = Path(source_env.get(ENV[kind]) or main_home(kind))
        target_home = Path(target.get("home") or main_home(kind))
        if (source_home / store).resolve() != shared or (target_home / store).resolve() != shared:
            raise SwitchrError("The two accounts do not share this conversation store. Use Start for a new tab.")
        pattern = f"*/*/*/rollout-*-{saved}.jsonl" if kind == "codex" else f"*/{saved}.jsonl"
        matches = [path for path in shared.glob(pattern) if path.is_file() and not path.is_symlink()
                   and path.resolve().is_relative_to(shared)]
        if len(matches) != 1 or kind == "codex" and not _codex_rollout_is_main(matches[0], saved):
            raise SwitchrError("Could not verify the saved conversation. The source account remains active.")
    argv, env, _ = prepare_agent(kind, name, [], shareable=True, moving=True)
    return argv, env


def run(kind, name, args, *, shareable=False, shared_main=False):
    argv, env, label = prepare_agent(kind, name, args, shareable=shareable, shared_main=shared_main)
    if shareable:
        from powr_session import SessionError, launch
        try:
            return launch(AGENT[kind], label, argv, env, core_env=os.environ, prepare_move=prepare_shareable_move)
        except SessionError as error:
            raise SwitchrError(str(error)) from None
        finally:
            if isinstance(env, RelayProfile):
                env.close()
    try:
        os.execvpe(argv[0], argv, env)
    except OSError as error:
        raise SystemExit(f"switchr: cannot start {argv[0]}: {error}")


# ------------------------------------------------------- terminals and moves

# Quit command typed into an idle agent. Verified live 2026-11-13 through
# `hc send` into throwaway terminals: Claude Code 2.1.323 exits on `/exit`;
# codex-cli 0.168.0 exits on `/quit` (and prints "codex resume <uuid>").
# `hc send` run from inside a Herdr terminal wraps the text as
# `<hc from="tN">…</hc>`, which the agent reads as a prompt, not a command;
# without HC_TERMINAL_ID in the environment it types the text as is.
QUIT = {"claude": "/exit", "codex": "/quit", "gemini": "/quit"}
SHELLS = {"bash", "zsh", "fish", "sh", "dash"}
HC_AGENTS = {"claude-code": "claude", "codex": "codex", "antigravity": "gemini", "agy": "gemini", "antigravity-cli": "gemini"}
QUIT_WAIT = 20
LAUNCH_WAIT = 30
POLL = 0.25

# Codex session of a running pid, verified live 2026-11-13 on codex-cli
# 0.168.0: no rollout exists until the first message; afterwards the process
# keeps `<CODEX_HOME>/sessions/YYYY/MM/DD/rollout-<time>-<uuid>.jsonl` open,
# and `/quit` printed that same uuid as the one to resume. A process with
# subagents holds their rollouts open too; their first line (`session_meta`)
# carries `parent_thread_id` and a `source` of {"subagent": …}, so they are
# skipped and the newest remaining file wins.
ROLLOUT_RE = re.compile(r"/rollout-[^/]*?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")

_clock = time.monotonic
_sleep = time.sleep


def _hc(args):
    """The one seam for Herdr: run `hc <args> --json` and return its JSON reply."""
    env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
    try:
        out = subprocess.run(["hc", *args, "--json"], env=env, capture_output=True,
                             text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise SwitchrError(f"cannot reach Herdr: {error}")
    if out.returncode != 0:
        text = (out.stderr or out.stdout).strip()
        try:
            text = json.loads(text)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            pass
        raise SwitchrError(text or f"hc {args[0]} failed")
    try:
        return json.loads(out.stdout)
    except ValueError:
        raise SwitchrError(f"hc {args[0]} gave an unreadable reply")


def _proc_path(pid, leaf):
    return Path("/proc") / str(pid) / leaf


def _program(argv0):
    return os.path.basename(str(argv0 or ""))


def agent_kind(foreground):
    """claude / codex for a terminal's foreground program, else None."""
    if not isinstance(foreground, dict):
        return None
    argv = foreground.get("argv") or [None]
    for candidate in (foreground.get("name"), _program(argv[0])):
        if candidate in AGENT.values():
            return next(k for k, v in AGENT.items() if v == candidate)
    return None


def _is_shell(foreground):
    if not isinstance(foreground, dict):
        return True  # nothing in the foreground
    argv = foreground.get("argv") or [None]
    names = (foreground.get("name"), _program(argv[0]))
    return any(isinstance(n, str) and n.lstrip("-") in SHELLS for n in names)


def account_of(pid, kind=None):
    """(kind, account name) of a running agent, from its environment; None if unreadable."""
    try:
        raw = _proc_path(pid, "environ").read_bytes()
        if kind is None:
            argv0 = _proc_path(pid, "cmdline").read_bytes().split(b"\0")[0].decode(errors="replace")
            kind = agent_kind({"argv": [argv0]})
    except OSError:
        return None
    if kind not in KINDS:
        return None
    prefix = ENV[kind].encode() + b"="
    value = ""
    for item in raw.split(b"\0"):
        if item.startswith(prefix):
            value = item[len(prefix):].decode(errors="replace")
    if kind == "gemini" and not value:
        return None  # Only Switchr launches carry this profile marker.
    reg = load_registry()
    if value:
        wanted = os.path.realpath(value)
        for entry in reg["accounts"]:
            if entry.get("kind") == kind and os.path.realpath(entry["home"]) == wanted:
                return kind, entry["name"]
        if kind == "gemini" or os.environ.get("SWITCHR_REMOTE") == "1":
            default_home = Path.home() if kind == "gemini" else main_home(kind)
            if wanted != os.path.realpath(default_home):
                return None
    return kind, reg["main"].get(kind, "main")


def _codex_launch_name(argv):
    """Only the explicit account forms used by the + menu and Switchr Start."""
    if argv[:4] == ["sh", "-c", 'exec "$HOME/.local/bin/herdr-switchr" "$@"', "herdr-switchr"]:
        args = argv[4:]
    elif argv and argv[0] in (
        "herdr-switchr", str(Path.home() / ".local/bin/herdr-switchr"),
        str(Path.home() / ".local/share/herdr-powrpack-wsl/bin/switchr"),
        str(Path(__file__).resolve()),
    ):
        args = argv[1:]
    else:
        return None
    if len(args) < 3 or args[:2] != ["run", "codex"] or args[3:] not in ([], ["--", "--no-daemon"]):
        return None
    name = args[2]
    entry = account("codex", name) if NAME_RE.fullmatch(name) else None
    return name if entry and not entry.get("pending") else None


def _job(pid):
    """Stable parts of Linux proc stat plus the current foreground process group."""
    text = _proc_path(pid, "stat").read_text()
    head, tail = text.rsplit(") ", 1)
    fields = tail.split()
    if fields[0] in ("Z", "X", "x"):
        raise ValueError("Process exited")
    # comm, start ticks, parent, process group, session, controlling tty, foreground group
    return head.split("(", 1)[1], int(fields[19]), *map(int, fields[1:6])


def _codex_launch_badge(info):
    """Display only. A protected Codex can hide its cwd, so Core omits foreground.

    Herdr's original argv survives after the agent exits. The live parent must
    still be waiting in the launch wrapper, which execs a different shell on
    return. Never infer an account from a tab title, cwd or default account.
    """
    pid, argv = info.get("pid"), info.get("argv")
    if (info.get("state") != "live" or (info.get("status") or {}).get("app") != "codex"
            or not isinstance(pid, int) or pid <= 1 or not isinstance(argv, list)
            or not all(isinstance(s, str) for s in argv) or len(argv) < 5
            or argv[:2] != ["sh", "-c"] or argv[3] != "sh"):
        return None
    name = _codex_launch_name(argv[4:])
    if not name:
        return None
    try:
        parent = _job(pid)
        shell, _, _, group, session, tty, fg = parent
        if (shell not in SHELLS or group != pid or session != pid or not tty or fg <= 1 or fg == pid
                or _proc_path(pid, "stat").stat().st_uid != os.getuid()):
            return None
        child = _job(fg)
        if child[0] != "codex" or child[2:] != (pid, fg, session, tty, fg):
            return None
        # Compare the shell's argv as separate words. Never evaluate the command
        # or inspect the protected child's environment, file descriptors or cwd.
        cmd = _proc_path(pid, "cmdline").read_bytes().split(b"\0")
        script = 'command $argv[2..]; exec $argv[1] -li' if shell == "fish" else '"$@"; exec "$0" -li'
        if (os.path.basename(cmd[0]) != os.fsencode(shell)
                or cmd != [cmd[0], b"-lic", os.fsencode(script), cmd[0], *map(os.fsencode, argv[4:]), b""]):
            return None
        if _job(fg) == child and _job(pid) == parent:
            return name, fg, child
    except (OSError, ValueError, IndexError):
        pass
    return None


def _resume_client(info):
    """Only an exact, foreground 'codex resume UUID' in a live interactive shell."""
    pid, argv = info.get("pid"), info.get("argv")
    if (not isinstance(argv, list) or len(argv) != 1 or not isinstance(argv[0], str)
            or _program(argv[0]) not in SHELLS
            or type(pid) is not int or pid <= 1 or info.get("state") != "live"
            or (info.get("status") or {}).get("app") != "codex" or info.get("foreground")):
        return None
    try:
        parent = _job(pid)
        shell, _, _, group, session, tty, fg = parent
        if (shell != _program(argv[0]) or group != pid or session != pid or not tty or fg <= 1 or fg == pid
                or _proc_path(pid, "stat").stat().st_uid != os.getuid()):
            return None
        child = _job(fg)
        if (child[0] != "codex" or child[2:] != (pid, fg, session, tty, fg)
                or _proc_path(fg, ".").stat().st_uid != os.getuid()):
            return None
        # No shell evaluation, environment lookup, prompt or transcript parsing.
        with _proc_path(fg, "cmdline").open("rb") as handle:
            raw = handle.read(4097)
        argv = raw.split(b"\0")
        if (len(raw) > 4096 or len(argv) != 4 or argv[-1] or os.path.basename(argv[0]) != b"codex"
                or argv[1] != b"resume" or not switchr_subagents.THREAD.fullmatch(os.fsdecode(argv[2]))):
            return None
        if _job(fg) == child and _job(pid) == parent:
            return os.fsdecode(argv[2]), parent, child
    except (OSError, ValueError, IndexError):
        pass
    return None


def _daemon_profile(pid, reg):
    """Match the root writer's listening Unix socket to exactly one Codex home.

    The lock directory and thread database are shared between accounts. Only
    app-server-control belongs to the account. Never connect to the control socket.
    """
    if type(pid) is not int or pid <= 1:
        return None
    try:
        job = _job(pid)
        if job[0] != "codex" or _proc_path(pid, ".").stat().st_uid != os.getuid():
            return None
        main = reg["main"].get("codex", "main")
        profiles = [(main, main_home("codex"), False)]
        profiles.extend((a.get("name"), Path(a["home"]), a.get("pending"))
                        for a in reg["accounts"] if a.get("kind") == "codex" and a.get("home"))
        # Kernel table columns: Num RefCount Protocol Flags Type State Inode Path.
        listeners = {}
        with Path("/proc/net/unix").open(errors="replace") as table:
            for line in table:
                parts = line.split(maxsplit=7)
                if len(parts) == 8 and parts[3:6] == ["00010000", "0001", "01"]:
                    listeners.setdefault(parts[7].rstrip("\n"), set()).add(int(parts[6]))
        descriptors = set()
        for fd in _proc_path(pid, "fd").iterdir():
            try:
                target = fd.stat()
                if stat.S_ISSOCK(target.st_mode):
                    descriptors.add(target.st_ino)
            except OSError:
                continue
        matches = []
        for name, home, pending in profiles:
            if home != main_home("codex") and home.parent != data_dir() / "codex":
                return None
            directory = home / "app-server-control"
            sock = directory / "app-server-control.sock"
            if not sock.is_socket():
                continue
            # Codex shortens long Unix socket names via a per-user symlink.
            path = sock.resolve(strict=True)
            candidates = listeners.get(str(path), set()) | listeners.get(str(sock), set())
            if not candidates.intersection(descriptors):
                continue
            if (pending or not isinstance(name, str) or not NAME_RE.fullmatch(name)
                    or home.is_symlink() or directory.is_symlink() or len(candidates) != 1
                    or any(p.lstat().st_uid != os.getuid() for p in (home, directory, sock, path.parent, path))):
                return None
            if sum(alias == name for alias, _, _ in profiles) != 1:
                return None
            matches.append(name)
        if len(matches) == 1 and _job(pid) == job:
            return matches[0]
    except (OSError, ValueError, TypeError, RuntimeError, IndexError, AttributeError, KeyError):
        pass
    return None


def _resumed_rows(clients):
    """Read-only rows. Never use these hints to authorize an account move."""
    if not clients:
        return {}
    matches = switchr_subagents.resumed(main_home("codex"), {client[0] for _, client in clients.values()})
    if not matches:
        return {}
    reg = load_registry()
    profiles = {pid: _daemon_profile(pid, reg) for pid in {p for p, _ in matches.values()}}
    result = {}
    for address, (info, client) in clients.items():
        pid, group = matches.get(client[0], (None, None))
        name = profiles.get(pid)
        if not name or _resume_client(info) != client:
            continue
        row = {"kind": "codex", "account": name, "color": color_of("codex", name, reg),
               "main": name == reg["main"].get("codex", "main"), "launchOnly": True,
               "state": (info.get("status") or {}).get("state")}
        if group:
            row["subagents"] = group
        result[address] = row
    return result


def _agy_lock(pid, directory):
    """A presence file on disk can be stale. Only trust an open descriptor."""
    locks = set()
    for fd in _proc_path(pid, "fd").iterdir():
        try:
            path = Path(os.readlink(fd))
        except FileNotFoundError:
            continue  # unrelated descriptor closed while enumerating
        if path.parent != directory:
            continue
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.lock", path.name):
            return None
        if not fd.samefile(path):
            return None
        locks.add(path.stem)
    return next(iter(locks)) if len(locks) == 1 else None


def _agy_title(pid, name):
    """Look up only the title of the foreground CLI's current conversation."""
    if type(pid) is not int or pid <= 1:
        return None
    try:
        job = _job(pid)
        profile = account("gemini", name)
        if job[0] != "agy" or job[-1] != pid or not profile:
            return None
        root = (agy_home(profile.get("home")) / ".gemini/antigravity-cli").resolve()
        key = _agy_lock(pid, root / "presence")
        db = root / "conversation_summaries.db"
        if not key or db.is_symlink() or not db.is_file() or db.stat().st_uid != os.getuid():
            return None
        with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            rows = conn.execute("SELECT substr(title,1,256) FROM conversation_summaries "
                                "WHERE conversation_id=? AND typeof(title)='text' LIMIT 2", (key,)).fetchall()
        if len(rows) != 1 or _agy_lock(pid, root / "presence") != key or _job(pid) != job:
            return None
        text = re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", rows[0][0])
        return " ".join(text.split()) or None
    except (OSError, ValueError, IndexError, RuntimeError, sqlite3.Error):
        return None  # no procfs, retired process, locked database or different CLI schema


def _persistent_clients():
    """Only the installed, user-owned helper can map a tmux client to its pane."""
    if os.environ.get("SWITCHR_REMOTE") != "1":
        return {}
    helper = Path.home() / ".local/bin/herdr-status"
    try:
        if not helper.is_file() or helper.is_symlink():
            return {}
        st = helper.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o022:
            return {}
        data = subprocess.check_output(["/usr/bin/python3", "-I", str(helper), "clients"],
                                       timeout=5, stderr=subprocess.DEVNULL)
        return {r["address"]: r for r in json.loads(data) if r.get("kind") in (*KINDS, "grok")}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _persistent_account(info, client):
    """Resolve an attached agent for display only. Never move the tmux process."""
    fg = info.get("foreground") or {}
    kind, pid = client["kind"], client["pid"]
    if (info.get("state") != "live" or info.get("address") != client["address"]
            or fg.get("pid") != client["client"] or fg.get("name") != "tmux: client"
            or (info.get("status") and HC_AGENTS.get(info["status"].get("app"), info["status"].get("app")) != kind)):
        return None
    try:
        if (str(_job(pid)[1]) != client["started"] or str(_job(fg["pid"])[1]) != client["birth"]):
            return None
        base = {"kind": kind, "persistent": True, "terminalPid": info.get("pid"),
                "state": (info.get("status") or {}).get("state")}
        if client.get("session"):
            base["persistentSession"] = client["session"]
        if kind in ("codex", "claude") and client.get("threadTitle"):
            base["threadTitle"] = client["threadTitle"]
        if kind == "grok":
            return base
        current = account_of(pid, kind)
        # Codex can disable /proc/environ. In that case the validated managed
        # session's explicit launch alias may label a tab but cannot authorize a move.
        name = current[1] if current else client.get("alias") if kind == "codex" else None
        if not name or not NAME_RE.fullmatch(name) or not account(kind, name):
            return base
        try:
            cwd = os.readlink(_proc_path(pid, "cwd"))
        except OSError:
            cwd = info.get("cwd") or fg.get("cwd")
        reg = load_registry()
        row = {**base, "account": name, "main": name == reg["main"].get(kind, "main"),
               "color": color_of(kind, name, reg), "folder": cwd}
        if kind == "gemini":
            title = _agy_title(pid, name)
            if title:
                row["threadTitle"] = title
        return row
    except (OSError, ValueError, IndexError, SwitchrError):
        return None


def which(kind_filter=None):
    """Map this machine's terminal IDs to their account and status."""
    out = {}
    codex_jobs = {}
    resumed_clients = {}
    listing = _hc(["ls"])
    persistent = _persistent_clients()
    terminals = listing.get("terminals", []) if isinstance(listing, dict) else listing
    for item in terminals or []:
        reported = HC_AGENTS.get(item.get("agent"))
        address = item.get("address")
        if not address or "/" in address:
            continue  # The PID in a qualified terminal belongs to another machine.
        client = persistent.get(address)
        if client and (not kind_filter or client["kind"] == kind_filter):
            with contextlib.suppress(SwitchrError, OSError, ValueError, IndexError):
                row = _persistent_account(_hc(["get", address]), client)
                if row:
                    out[address] = row
                    if row["kind"] == "codex":
                        codex_jobs[address] = (client["pid"], _job(client["pid"]))
            continue
        managed = desktop_session.possible(address)
        if not managed and (not reported or (kind_filter and reported != kind_filter)):
            continue
        try:
            info = _hc(["get", address])
        except SwitchrError:
            continue
        foreground = info.get("foreground") or {}
        if foreground.get("name") == "tmux: client" or "herdr-safe" in (info.get("argv") or []):
            # A failed pane lookup must not turn the outer client's environment
            # into a main-account badge for a different agent inside tmux.
            continue
        if managed:
            try:
                pinned = desktop_session.connect(address, foreground.get("pid"))
                desc = desktop_session.request(pinned, "describe") if pinned else None
            except (ValueError, OSError):
                continue
            if desc and desc.get("ok"):
                kind = "gemini" if desc["app"] == "agy" else desc["app"]
                name = desc["account"]
                if name and (not kind_filter or kind == kind_filter):
                    reg = load_registry()
                    out[address] = {"kind": kind, "account": name, "color": color_of(kind, name, reg),
                                    "main": name == reg["main"].get(kind, "main"), "state": desc["status"],
                                    "instance": desc["instance"]}
                    if kind == "gemini":
                        out[address]["folder"] = foreground.get("cwd")
                continue
        kind = agent_kind(foreground)
        if reported == "gemini" and kind != reported:
            continue
        if reported == "codex" and foreground and _is_shell(foreground):
            continue  # The last OSC status can outlive the CLI that sent it.
        kind = kind or reported
        pid = foreground.get("pid")
        found = account_of(pid, kind) if pid else None
        name = found[1] if found else None
        if not managed and not foreground and reported == "codex" and info.get("address") == address:
            launch = _codex_launch_badge(info)
            if launch:
                name, fg, child = launch
                codex_jobs[address] = (fg, child)
            else:
                client = _resume_client(info)
                if client:
                    resumed_clients[address] = (info, client)
        elif found and kind == "codex" and not managed and info.get("address") == address:
            with contextlib.suppress(OSError, ValueError, IndexError):
                job = _job(pid)
                if job[0] == "codex" and job[-1] == pid:
                    codex_jobs[address] = (pid, job)
        if not name:
            continue
        reg = load_registry()
        out[address] = {"kind": kind, "account": name, "color": color_of(kind, name, reg),
                        "main": name == reg["main"].get(kind, "main"),
                        "state": (info.get("status") or {}).get("state")}
        if not found:
            out[address]["launchOnly"] = True
        if kind == "gemini":
            out[address]["folder"] = foreground.get("cwd")
            title = _agy_title(pid, name)
            if title:
                out[address]["threadTitle"] = title
    trees = switchr_subagents.snapshot(main_home("codex"), {pid for pid, _ in codex_jobs.values()})
    for address, (pid, job) in codex_jobs.items():
        with contextlib.suppress(OSError, ValueError, IndexError):
            if pid in trees and _job(pid) == job:
                out[address]["subagents"] = trees[pid]
    out.update(_resumed_rows(resumed_clients))
    return out


# Options of the installed CLIs, taken from `claude --help` (Claude Code
# 2.1.323) and `codex --help` / `codex resume --help` (codex-cli 0.168.0) on
# 2026-11-13. VALUE takes one value, MANY takes every following word up to the
# next option, MAYBE takes one optional value (Claude's parser then takes a
# following word as that value). DROP is removed with its value(s), because
# it would start or pick another conversation than the one being moved.
# A word that is no option's value is a prompt (or Codex's `resume [ID]`): it
# is already in the conversation and is dropped, never sent again.
CLI_OPTIONS = {
    "gemini": {
        "VALUE": {"-m", "--model", "-p", "--prompt", "-i", "--prompt-interactive", "--approval-mode",
                  "--session-id", "--session-file", "-o", "--output-format", "--include-directories", "--extensions", "-e", "--policy", "--admin-policy",
                 "--allowed-mcp-server-names", "--allowed-tools"},
        "MANY": set(),
        "MAYBE": {"-r", "--resume"},
        "FLAG": {"-d", "--debug", "-s", "--sandbox", "--screen-reader", "--raw-output",
                 "--accept-raw-output-risk", "--skip-trust", "-y", "--yolo"},
        "DROP": {"--session-id", "--session-file", "-r", "--resume", "-p", "--prompt", "-i", "--prompt-interactive"},
    },
    "claude": {
        "VALUE": {"--agent", "--agents", "--append-system-prompt", "--autocompact", "--debug-file",
                  "--effort", "--environment", "--fallback-model", "--input-format", "--json-schema",
                  "--max-budget-usd", "--model", "-n", "--name", "--output-format", "--permission-mode",
                  "--permission-prompts", "--plugin-dir", "--plugin-url",
                  "--remote-control-session-name-prefix", "--session-id", "--setting-sources",
                  "--settings", "--system-prompt", "--system-prompt-snapshot"},
        "MANY": {"--add-dir", "--allowedTools", "--allowed-tools", "--betas", "--disallowedTools",
                 "--disallowed-tools", "--file", "--mcp-config", "--tools"},
        "MAYBE": {"--cloud", "-d", "--debug", "--from-pr", "--prompt-suggestions", "--remote-control",
                  "-r", "--resume", "--teleport", "-w", "--worktree"},
        "FLAG": {"--allow-dangerously-skip-permissions", "--ax-screen-reader", "--bg", "--background",
                 "--bare", "--brief", "--chrome", "-c", "--continue", "--dangerously-skip-permissions",
                 "--desktop", "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections",
                 "--fork-session", "--forward-subagent-text", "-h", "--help", "--ide",
                 "--include-hook-events", "--include-partial-messages", "--no-chrome",
                 "--no-session-persistence", "-p", "--print", "--replay-user-messages", "--restricted",
                 "--safe-mode", "--strict-mcp-config", "--tmux", "--verbose", "-v", "--version"},
        "DROP": {"-r", "--resume", "-c", "--continue", "--session-id", "--from-pr", "--fork-session",
                 "--teleport"},
    },
    "codex": {
        "VALUE": {"-c", "--config", "--enable", "--disable", "--remote", "--remote-auth-token-env",
                  "-m", "--model", "--local-provider", "-p", "--profile", "-s", "--sandbox",
                  "-C", "--cd", "--add-dir", "-a", "--ask-for-approval"},
        "MANY": {"-i", "--image"},
        "MAYBE": set(),
        "FLAG": {"--strict-config", "--oss", "--approve-for-me",
                 "--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust",
                 "--worktree", "--search", "--no-alt-screen", "--no-daemon", "-h", "--help",
                 "-V", "--version", "--last", "--all", "--include-non-interactive"},
        "DROP": {"--last", "--all"},
    },
}


def resume_argv(kind, argv, session):
    """Arguments to start `kind` again on `session` (None: a new conversation):
    the original options minus any resume and minus prompts. Refuses
    (SwitchrError) when an unknown option is followed by a word, since that
    word may be its value or a prompt."""
    table = CLI_OPTIONS[kind]
    args = list(argv[1:])
    if kind == "codex":
        managed = codex_profile_flags(CODEX_ENDPOINTS)
        # Discard only the complete Switchr prefix. A previous relay port is
        # never forwarded to the new account or used as evidence of trust.
        prefix = args[:len(managed)]
        if len(prefix) == len(managed) and re.fullmatch(r'openai_base_url="https?://127\.0\.0\.1:[1-9][0-9]{0,4}/v1"', prefix[7]):
            prefix[7] = managed[7]
        if prefix == managed:
            del args[:len(managed)]
    kept = []
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            break  # everything after is a prompt
        if not arg.startswith("-") or arg == "-":
            continue  # a prompt, or codex's `resume [ID]`
        name, has_value = arg.split("=", 1)[0], "=" in arg
        values = []
        if kind == "gemini":
            if name not in table["VALUE"] | table["MAYBE"] | table["FLAG"]:
                raise SwitchrError(f"unsupported Gemini option {name!r}")
            if name in table["FLAG"] and has_value:
                raise SwitchrError(f"ambiguous Gemini boolean option {name!r}")
            if name in table["VALUE"] and not has_value and (i == len(args) or args[i].startswith("-")):
                raise SwitchrError(f"missing or ambiguous value for {name}")
        if not has_value:
            if name in table["VALUE"]:
                values, i = args[i:i + 1], i + 1
            elif name in table["MANY"]:
                while i < len(args) and not args[i].startswith("-"):
                    values.append(args[i])
                    i += 1
            elif name in table["MAYBE"]:
                if i < len(args) and not args[i].startswith("-"):
                    values, i = [args[i]], i + 1
            elif name not in table["FLAG"] and i < len(args) and not args[i].startswith("-"):
                raise SwitchrError(
                    f"it was started with {name}, an option Switchr does not know, followed by "
                    f"{args[i]!r}; Switchr cannot tell whether that is the option's value or a prompt")
        if name not in table["DROP"]:
            kept += [arg, *values]
    if session is None:
        return kept
    return ["resume", session, *kept] if kind == "codex" else [*kept, "--resume", session]


def _claude_session_id(pid):
    """sessionId from Claude's own record of a running pid (sessions/ is shared by all homes)."""
    try:
        data = json.loads((main_home("claude") / "sessions" / f"{pid}.json").read_text())
    except (OSError, ValueError):
        return None
    value = data.get("sessionId") if isinstance(data, dict) else None
    return value if isinstance(value, str) and value else None


def _codex_rollout_is_main(path, expected_id=None):
    try:
        with open(path) as handle:
            first = json.loads(handle.readline())
        payload = first.get("payload") or {}
    except (OSError, ValueError, AttributeError):
        return False
    if not isinstance(payload, dict):
        return False
    source = payload.get("source")
    if expected_id and (first.get("type") != "session_meta" or payload.get("id") != expected_id):
        return False
    return not payload.get("parent_thread_id") and not (isinstance(source, dict) and "subagent" in source)


def session_of(kind, pid):
    """The conversation a running agent is in, or None when it has none worth resuming."""
    if kind == "claude":
        session = _claude_session_id(pid)
        if not session:
            return None
        # A session nobody has written to yet has no transcript and cannot be resumed.
        projects = main_home("claude") / "projects"
        if not any(projects.glob(f"*/{session}.jsonl")):
            return None
        return session
    try:
        fds = list(_proc_path(pid, "fd").iterdir())
    except OSError:
        return None
    found = []
    remote = os.environ.get("SWITCHR_REMOTE") == "1"
    shared_sessions = (main_home("codex") / "sessions").resolve() if remote else None
    for fd in fds:
        try:
            target = os.readlink(fd)
        except OSError:
            continue
        match = ROLLOUT_RE.search(target)
        if not match:
            continue
        if shared_sessions and not Path(os.path.realpath(target)).is_relative_to(shared_sessions):
            continue
        if not _codex_rollout_is_main(target, match.group(1) if remote else None):
            continue
        try:
            found.append((os.stat(target).st_mtime, match.group(1)))
        except OSError:
            continue
    return max(found)[1] if found else None


def _result(ok, message):
    return {"ok": ok, "message": message}


def process_start(pid):
    return _proc_path(pid, "stat").read_text().rsplit(") ", 1)[1].split()[19]


def _wait(address, done, seconds):
    """Poll `hc get` until done(info) is true: (True, info), or (False, last info) on timeout."""
    deadline = _clock() + seconds
    while True:
        info = _hc(["get", address])
        if done(info):
            return True, info
        if _clock() >= deadline:
            return False, info
        _sleep(POLL)


def move(address, name, *, expected_instance=None):
    """Quit the idle agent in `address` and start it again on account `name`, same conversation."""
    if "/" in address:
        return _result(False, "Run Switchr on the terminal's machine using its local terminal ID.")
    try:
        info = _hc(["get", address])
    except SwitchrError as error:
        return _result(False, f"Could not read that terminal: {error}")
    foreground = info.get("foreground") or {}
    if foreground.get("name") == "tmux: client":
        return _result(False, "Open the other account in a new persistent tab. The original task stays running.")
    foreground_pid = foreground.get("pid")
    try:
        target = desktop_session.connect(address, foreground_pid)
        if target:
            desc = desktop_session.request(target, "describe")
            if not desc.get("ok") or expected_instance is not None and expected_instance != desc.get("instance"):
                return _result(False, "The selected desktop agent changed. Reopen the account menu.")
            result = desktop_session.request(target, "move", instance=desc["instance"], target=name)
            return _result(result["ok"], f"Switched to {name}. Reopen the session on the phone." if result["ok"]
                           else result.get("error", "Could not switch this session."))
        if expected_instance is not None:
            return _result(False, "The selected shareable agent ended.")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return _result(False, f"Could not reach the selected desktop agent: {exc}")
    if isinstance(foreground_pid, int):
        with contextlib.suppress(OSError):
            environ = _proc_path(foreground_pid, "environ").read_bytes().split(b"\0")
            if any(item.startswith(b"POWR_SHAREABLE_CHILD=") for item in environ):
                return _result(False, "Open a new shareable session to change its account.")
    kind = agent_kind(foreground)
    if kind is None:
        return _result(False, "No supported CLI is running in that terminal.")
    if kind == "gemini":
        return _result(False, "Antigravity keeps conversations per account. Use Switchr Start to open the other account.")
    state = (info.get("status") or {}).get("state")
    if state == "working":
        return _result(False, "Still working — try when it has finished.")
    if state == "blocked":
        return _result(False, "It is waiting for an answer — reply to it first, then move it.")
    # "error": the last turn failed, e.g. on a used-up limit; it waits at its prompt.
    if state not in ("idle", "done", "error"):
        return _result(False, "Cannot tell whether it is idle, so it was left alone.")
    target = account(kind, name)
    if target is None:
        return _result(False, f"There is no {kind} account called {name}.")
    if target.get("pending"):
        return _result(False, f"{name} is not logged in yet.")
    pid = foreground.get("pid")
    try:
        source_start = process_start(pid)
    except (OSError, IndexError, ValueError):
        return _result(False, "Could not verify the foreground process lifetime.")
    current = account_of(pid, kind) if pid else None
    if current is None:
        return _result(False, "Could not tell which account it is on, so it was left alone.")
    if current[1] == name:
        return _result(False, f"It is already on {name}.")
    # No conversation yet: it starts again, empty, on the other account.
    project = foreground.get("cwd")
    if not project or not os.path.isabs(project):
        project = os.getcwd()
    session = session_of(kind, pid)
    remote_cli = os.environ.get("SWITCHR_REMOTE") == "1" and kind in ("claude", "codex")
    if remote_cli:
        store = "sessions" if kind == "codex" else "projects"
        shared = (main_home(kind) / store).resolve()
        target_home = Path(target["home"]) if target.get("home") else main_home(kind)
        if not session or (target_home / store).resolve() != shared:
            return _result(False, "No shared saved session could be verified. Use Start to open a new tab.")
        if identity(kind, target.get("home")) is None:
            return _result(False, f"{name} has no confirmed login. Sign in on the target account first.")
    argv = foreground.get("argv") or [AGENT[kind]]
    try:
        args = resume_argv(kind, argv, session)
        target_env = account_environment(kind, target)
        if target.get("home"):
            prepare_home(kind, target["home"])
        verified = validate_profile(kind, target.get("home"), project, args, check_listener=True)
        if kind == "codex" and verified[1]:
            start_relay(*verified[1], target_env, probe=True)
        if kind == "claude" and not claude_profile_status(_claude_auth_status(target.get("home"), project))["loggedIn"]:
            raise SwitchrError("Sign in on the destination Claude account before moving")
    except (OSError, SwitchrError) as error:
        return _result(False, f"Not moved: {error}. Nothing was changed.")
    launcher = os.environ.get("SWITCHR_LAUNCHER") or str(Path(__file__).resolve())
    line = shlex.join([launcher, "run", kind, name, "--", *args])
    try:
        latest = _hc(["get", address])
        fg = latest.get("foreground") or {}
        if (fg.get("pid") != pid or agent_kind(fg) != kind or fg.get("cwd") != foreground.get("cwd")
                or (latest.get("status") or {}).get("state") not in ("idle", "done", "error")
                or process_start(pid) != source_start or account_of(pid, kind) != current
                or session_of(kind, pid) != session):
            return _result(False, "The foreground agent or session changed while checking the target. Try again when idle.")
        _hc(["send", address, QUIT[kind]])
        quit_ok, info = _wait(address, lambda i: _is_shell(i.get("foreground")), QUIT_WAIT)
    except (OSError, IndexError, ValueError, SwitchrError) as error:
        return _result(False, f"Could not quit the agent: {error}")
    if not quit_ok:
        still = info.get("foreground") or {}
        if agent_kind(still) == kind and still.get("pid") == pid:
            # Not "nothing was changed": with unsent text in the input box the
            # quit command is added to it, or sent as a message. No input-clearing
            # key is sent first: none is verified safe in both agents (ctrl+u
            # clears a bash line through `hc keys`, but in Claude Code it is
            # also a scroll key and clears one line at most of a draft).
            return _result(False, f"The agent did not quit within {QUIT_WAIT} seconds and is still "
                                  f"running on its old account. Switchr typed {QUIT[kind]} into it, "
                                  "which may have been added to unsent text in its input box or sent "
                                  "as a message; check the terminal.")
        return _result(False, "The agent quit, but Switchr did not recognise the program now running "
                              f"in the terminal, so it started nothing. To continue on {name}, run: {line}")
    if info.get("state") == "finished":
        return _result(False, "The terminal closed when the agent quit. To continue on "
                              f"{name}, run in a new terminal: {line}")

    def arrived(i):
        fg = i.get("foreground") or {}
        if agent_kind(fg) != kind or not fg.get("pid"):
            return False
        if (account_of(fg["pid"], kind) or (None, None))[1] != name:
            return False
        if remote_cli and kind == "codex":
            return session_of(kind, fg["pid"]) == session
        return kind != "claude" or session is None or _claude_session_id(fg["pid"]) == session

    try:
        _hc(["send", address, line])
        arrived_ok, _info = _wait(address, arrived, LAUNCH_WAIT)
    except SwitchrError as error:
        return _result(False, f"The agent quit but could not be started again: {error}. "
                              f"To continue, run: {line}")
    if not arrived_ok:
        what = "the same conversation" if session else "it"
        return _result(False, f"Started on {name}, but could not confirm {what} "
                              f"within {LAUNCH_WAIT} seconds; check the terminal.")
    return _result(True, f"Moved to {name}, same conversation." if session else f"Moved to {name}.")


# --------------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(prog="switchr")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("codex-history", help="list Codex sessions for the Herdr resume picker")
    writers = sub.add_parser("codex-writers", help="check current Codex writer locks without opening a thread")
    writers.add_argument("ids", nargs="+")
    hooks = sub.add_parser("hooks", help="explicitly install or remove reviewed Gemini status hooks")
    hooks.add_argument("action", choices=("enable", "disable", "migrate"))
    run_cmd = sub.add_parser("run", help="start an agent on an account")
    run_cmd.add_argument("--shared-main", action="store_true", help="resume a main Codex thread on its app server")
    run_cmd.add_argument("kind", choices=KINDS)
    run_cmd.add_argument("name")
    run_cmd.add_argument("args", nargs=argparse.REMAINDER)
    shared = sub.add_parser("shareable", help="start an opt-in session for manual sharing from the desktop")
    shared.add_argument("kind", choices=("codex", "claude", "agy"))
    shared.add_argument("name", nargs="?", help="Switchr account (defaults to this machine's selected account)")
    run_default = sub.add_parser("run-default", help="start the default account on this machine")
    run_default.add_argument("kind", choices=KINDS)
    run_default.add_argument("args", nargs=argparse.REMAINDER)
    add_cmd = sub.add_parser("add", help="create an account folder (not yet logged in)")
    add_cmd.add_argument("kind", choices=KINDS)
    add_cmd.add_argument("name")
    login_cmd = sub.add_parser("login", help="add if needed, log in, then confirm")
    login_cmd.add_argument("kind", choices=KINDS)
    login_cmd.add_argument("name")
    rename_cmd = sub.add_parser("rename", help="rename an account (main too)")
    rename_cmd.add_argument("kind", choices=KINDS)
    rename_cmd.add_argument("old")
    rename_cmd.add_argument("new")
    remove_cmd = sub.add_parser("remove", help="delete an extra account")
    remove_cmd.add_argument("kind", choices=KINDS)
    remove_cmd.add_argument("name")
    list_cmd = sub.add_parser("list", help="list accounts with what is left on each")
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.add_argument("--kind", choices=KINDS)
    list_cmd.add_argument("--no-usage", action="store_true",
                          help="names only: no network, no limits")
    which_cmd = sub.add_parser("which", help="which account each agent terminal is on")
    which_cmd.add_argument("--json", action="store_true")
    which_cmd.add_argument("--kind", choices=KINDS)
    move_cmd = sub.add_parser("move", help="move an idle agent to another account, same conversation")
    move_cmd.add_argument("address")
    move_cmd.add_argument("name")
    move_cmd.add_argument("--instance", help="expected shareable desktop instance")
    move_cmd.add_argument("--json", action="store_true")
    default_cmd = sub.add_parser("default", help="start new agents of a kind on this account")
    default_cmd.add_argument("kind", choices=KINDS)
    default_cmd.add_argument("name")
    color_cmd = sub.add_parser("color", help="the colour of an account's badge")
    color_cmd.add_argument("kind", choices=KINDS)
    color_cmd.add_argument("name")
    color_cmd.add_argument("color", choices=COLORS + ("none",))
    return parser


def main(argv=None):
    options = build_parser().parse_args(argv)
    if options.command == "shareable" and not callable(getattr(os, "pidfd_open", None)):
        return "switchr: Shareable sessions need a Linux Python build with os.pidfd_open."
    if options.command in ("run", "run-default", "shareable"):
        args = getattr(options, "args", [])
        if args and args[0] == "--":
            args = args[1:]
        kind = "gemini" if options.command == "shareable" and options.kind == "agy" else options.kind
        name = getattr(options, "name", None) or default_name(kind)
        if options.command == "shareable" and options.kind == "agy" and name == "default" and not account(kind, name):
            name = default_name(kind)
        try:
            if options.command == "shareable":
                run(kind, name, args, shareable=True)
            elif getattr(options, "shared_main", False):
                run(kind, name, args, shared_main=True)
            else:
                run(options.kind, name, args)
        except (SwitchrError, OSError) as error:
            return f"switchr: {error}"
        return
    try:
        if options.command == "codex-history":
            print(json.dumps(codex_history(), ensure_ascii=False, separators=(",", ":")))
        elif options.command == "codex-writers":
            from switchr_history import writer_status

            print(json.dumps(writer_status(codex_history_profiles(), options.ids), separators=(",", ":")))
        elif options.command == "hooks":
            if options.action == "migrate":
                migrate_hooks()
            else:
                manage_hooks(options.action == "enable")
        elif options.command == "list":
            rows = list_accounts(with_usage=not options.no_usage, kind_filter=options.kind)
            if options.json:
                print(json.dumps(rows))
            else:
                for r in rows:
                    u = r["usage"]
                    if u is None:
                        print(f"{r['kind']:7}{r['name']}")
                    else:
                        print(f"{r['kind']:7}{r['name']:24}{u['state']:11}session {u['session']}  week {u['week']}")
        elif options.command == "which":
            found = which(options.kind)
            if options.json:
                print(json.dumps(found))
            else:
                for address, row in found.items():
                    print(f"{address:8}{row['kind']:7}{row['account']:24}{row['state']}")
        elif options.command == "move":
            result = (move(options.address, options.name, expected_instance=options.instance) if options.instance
                      else move(options.address, options.name))
            print(json.dumps(result) if options.json else f"switchr: {result['message']}")
            return 0 if result["ok"] else 1
        elif options.command == "default":
            set_default(options.kind, options.name)
            print(f"switchr: new {options.kind} agents start on {options.name!r}")
        elif options.command == "color":
            color = None if options.color == "none" else options.color
            set_color(options.kind, options.name, color)
            print(f"switchr: {options.kind} account {options.name!r} wears {color or 'the accent'}")
        elif options.command == "add":
            entry = add(options.kind, options.name)
            print(f"switchr: created {options.kind} account {entry['name']!r}; "
                  f"log in with: switchr login {options.kind} {entry['name']}")
        elif options.command == "login":
            print("switchr:", login(options.kind, options.name))
        elif options.command == "rename":
            rename(options.kind, options.old, options.new)
            print(f"switchr: {options.kind} account {options.old!r} is now {options.new!r}")
        elif options.command == "remove":
            remove(options.kind, options.name)
            print(f"switchr: removed {options.kind} account {options.name!r}")
    except SwitchrError as error:
        return f"switchr: {error}"


if __name__ == "__main__":
    sys.exit(main())
