"""Provider selection for Switchr-managed subscription profiles."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess


class SwitchrError(Exception):
    """A refusal safe to show to the user."""


def provider_key(kind, key):
    if kind == "claude":
        return (key.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_", "CLAUDE_CODE_SUBAGENT_MODEL"))
                or key in {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SETTINGS_PATH", "CLAUDE_CODE_MANAGED_SETTINGS_PATH",
                           "CLAUDE_CODE_REMOTE", "CLAUDE_CODE_REMOTE_SESSION_ID", "CLAUDE_CODE_SESSION_ACCESS_TOKEN",
                           "CLAUDE_CODE_WEBSOCKET_URL", "CLAUDE_CODE_ENTRYPOINT"}
                or key in {"CLAUDE_CODE_API_KEY_HELPER_TTL_MS", "CLAUDE_CODE_CUSTOM_OAUTH_URL",
                           "CLAUDE_CODE_OAUTH_CLIENT_ID", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
                           "CLAUDE_CODE_WEBSOCKET_AUTH_FILE_DESCRIPTOR", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
                           "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "CLAUDE_CODE_HOST_PLATFORM",
                           "CLAUDE_CODE_ENVIRONMENT_KIND", "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"})
    return (key.startswith(("OPENAI_", "CHATGPT_"))
            or (key.startswith("CODEX_") and any(word in key for word in
                ("AUTH", "TOKEN", "KEY", "IDENTITY", "ISSUER", "URL", "ENDPOINT", "PROVIDER", "CONFIG_PATH")))
            or key in {"CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_REFRESH_TOKEN_URL_OVERRIDE",
                       "CODEX_REVOKE_TOKEN_URL_OVERRIDE", "CODEX_HOME", "SPIFFE_ENDPOINT_SOCKET"})


AGY_MODEL = "gemini-4-neon-low"


def agy_home(home):
    # Existing Gemini aliases can contain old CLI settings, extensions and chats.
    return Path(home) / "antigravity-home" if home else Path.home()


def agy_token_path(home):
    return agy_home(home) / ".gemini/antigravity-cli/antigravity-oauth-token"


def agy_identity(home):
    path = agy_token_path(home)
    # Refuse links and insecure token files, including on headless hosts.
    if any(part.is_symlink() for part in (path.parent, path.parent.parent, agy_home(home))):
        raise SwitchrError("Unsafe Antigravity profile directory")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise SwitchrError("Cannot verify the Antigravity credential file") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                or st.st_size > 128 * 1024):
            raise SwitchrError("Unsafe Antigravity credential file")
        try:
            data = json.load(f)
            token = data["token"]
            email = data["id_token_email"]
            refresh = token.get("refresh_token")
            usable = isinstance(refresh, str) and bool(refresh)
            if not usable and isinstance(token.get("access_token"), str) and token["access_token"]:
                expiry = datetime.fromisoformat(token["expiry"].replace("Z", "+00:00"))
                usable = expiry > datetime.now(timezone.utc)
            if data.get("auth_method") == "consumer" and isinstance(email, str) and "@" in email:
                return {"email": email.strip().casefold(), "org": None} if usable else None
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
            pass
        raise SwitchrError("Cannot verify the Antigravity Google login")


def profile_env(kind, home):
    env = dict(os.environ)
    if kind == "gemini":
        # agy can silently select ADC, an API key, a gateway, or a shared OS keyring.
        env = {k: v for k, v in env.items() if not k.startswith((
            "AGY_", "ANTIGRAVITY_", "JETSKI_", "GEMINI_", "GOOGLE_", "CLOUD_CODE_", "CLOUDSDK_", "CODE_ASSIST_",
            "SWITCHR_AGY_", "SWITCHR_GEMINI_"))}
        root = agy_home(home)
        env["SWITCHR_AGY_PROFILE"] = str(home or root)
        if home:
            env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / ".config"),
                       XDG_DATA_HOME=str(root / ".local/share"), XDG_CACHE_HOME=str(root / ".cache"),
                       XDG_STATE_HOME=str(root / ".local/state"), XDG_RUNTIME_DIR=str(root / ".runtime"),
                       DBUS_SESSION_BUS_ADDRESS="unix:path=" + str(root / ".runtime/no-keyring"),
                       AGY_CLI_FORCE_FILE_TOKEN_STORAGE="1")
        elif agy_token_path(None).is_file():
            env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        if os.environ.get("SWITCHR_REMOTE") == "1":
            env["ANTIGRAVITY_REMOTE_OOB_AUTH"] = "1"
    else:
        env = {k: v for k, v in env.items() if not provider_key(kind, k)}
        key = "CLAUDE_CONFIG_DIR" if kind == "claude" else "CODEX_HOME"
        if home:
            env[key] = str(home)
        elif kind == "codex":
            env[key] = str(Path.home() / ".codex")
        else:
            env.pop(key, None)
    return env


def _read(path):
    try:
        return path.read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise SwitchrError(f"Cannot verify provider settings in {path}") from None


def _json_settings(path):
    text = _read(path)
    if text is None:
        return {}
    try:
        # Remove JSONC comments without altering quoted strings or URL values.
        token = r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/'
        text = re.sub(token, lambda m: m[0] if m[0][0] == '"' else " ", text)
        text = re.sub(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', lambda m: "" if m[0] == "," else m[0], text)
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise SwitchrError(f"Cannot verify provider settings in {path}")


def _toml(path):
    text = _read(path)
    if text is None:
        return {}
    try:
        try:
            import tomllib
        except ImportError:
            try:
                import tomli as tomllib
            except ImportError:
                from pip._vendor import tomli as tomllib
        return tomllib.loads(text)
    except (ImportError, ValueError):
        raise SwitchrError(f"Cannot verify provider settings in {path}") from None


CODEX_ENDPOINTS = {"openai_base_url": "https://chatgpt.com/backend-api/codex",
                   "chatgpt_base_url": "https://chatgpt.com/backend-api"}


def _proxy_policy_path():
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".config/herdr-switchr/codex-proxy.json"


def verify_proxy_socket(service, port, client_port=0):
    """Verify the listener or the established peer before forwarding any bytes."""
    uid = os.getuid()
    runtime = f"/run/user/{uid}"
    env = {"XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"}
    try:
        pid = int(subprocess.check_output(
            ["/usr/bin/systemctl", "--user", "show", "-p", "MainPID", "--value", service],
            env=env, timeout=3, stderr=subprocess.DEVNULL))
        proc = Path("/proc") / str(pid)
        if pid <= 1 or proc.stat().st_uid != uid:
            raise ValueError
        address = f"0100007F:{port:04X}"
        rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
        peer = f"0100007F:{client_port:04X}" if client_port else "00000000:0000"
        state = "01" if client_port else "0A"
        sockets = [r for r in rows if r[1] == address and r[2] == peer and r[3] == state]
        if len(sockets) == 1 and int(sockets[0][7]) == uid:
            wanted = f"socket:[{sockets[0][9]}]"
            for fd in (proc / "fd").iterdir():
                try:
                    if os.readlink(fd) == wanted:
                        return
                except FileNotFoundError:
                    continue
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    raise SwitchrError("Could not verify that the approved service owns the Codex proxy socket")


def _codex_endpoints(profile, check_listener=False):
    url = profile.get("openai_base_url", CODEX_ENDPOINTS["openai_base_url"])
    if isinstance(url, str) and url.rstrip("/") == CODEX_ENDPOINTS["openai_base_url"]:
        return dict(CODEX_ENDPOINTS), None
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", url) if isinstance(url, str) else None
    if os.environ.get("SWITCHR_REMOTE") != "1" or not match or int(match[1]) > 65535:
        raise SwitchrError("Conflicting Codex provider settings in the account config.toml")
    policy = _proxy_policy_path()
    try:
        for directory in (policy.parents[2], policy.parents[1], policy.parent):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError
        fd = os.open(policy, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 4096):
                raise ValueError
            rule = json.loads(f.read(4097))
        machine = Path("/etc/machine-id").read_text().strip()
        if (not re.fullmatch("[0-9a-f]{32}", machine) or not isinstance(rule, dict)
                or set(rule) != {"url", "service", "machine_id"} or rule["url"] != url or rule["machine_id"] != machine or
                not isinstance(rule["service"], str) or not re.fullmatch(r"[A-Za-z0-9][\w@.-]*\.service", rule["service"])):
            raise ValueError
    except (OSError, ValueError):
        raise SwitchrError("No matching private Switchr trust rule for this Codex proxy") from None
    port = int(match[1])
    if check_listener:
        verify_proxy_socket(rule["service"], port)
    return {**CODEX_ENDPOINTS, "openai_base_url": url}, (rule["service"], port)


def _codex_config(data, endpoints):
    if data.get("model_provider", "openai") != "openai" or data.get("forced_login_method", "chatgpt") != "chatgpt":
        return False
    if data.get("cli_auth_credentials_store", "file") != "file":
        return False
    for key, url in endpoints.items():
        if key in data and data[key] != url and not (url.startswith("https://") and str(data[key]).rstrip("/") == url):
            return False
    providers = data.get("model_providers", {})
    return isinstance(providers, dict) and not providers.get("openai") and not data.get("profile")


def validate_profile(kind, home, cwd, args=(), *, check_listener=False):
    """Fail before launching or quitting if a config can override the profile."""
    cwd = Path(cwd).resolve()
    config = Path(home) if home else Path.home() / ("." + kind)
    if kind == "gemini":
        # Switchr launches the consumer TUI. Subcommands or settings overrides
        # can replace its token directory, endpoint, or application mode.
        for arg in args:
            if arg.startswith("-") and arg.split("=", 1)[0].lstrip("-") in ("settings", "remote-agent", "remote-control"):
                raise SwitchrError("Antigravity account launches use the local Google profile")
        if args and not args[0].startswith("-"):
            raise SwitchrError("Use Antigravity session flags when launching a Switchr account")
        root = agy_home(home) / ".gemini"
        settings = root / "antigravity-cli/settings.json"
        if _json_settings(settings).get("modelProvider") == "gemini":
            raise SwitchrError(f"Remove modelProvider from {settings} to use your Google account")
        config = root / "config/config.json"
        shared = _json_settings(config).get("userSettings", {})
        if not isinstance(shared, dict) or shared.get("enableAdc"):
            raise SwitchrError(f"Disable enableAdc in {config} to use your Google account")
        return agy_identity(home)
    flags = ("--settings", "--setting-sources", "--bare", "--sdk-url", "--environment") if kind == "claude" else (
        "-c", "--config", "-p", "--profile", "--remote", "--remote-auth-token-env", "--oss", "--local-provider",
        "--cd", "-C", "--with-api-key", "--with-access-token")
    for arg in args:
        if arg == "--":
            break
        if arg.split("=", 1)[0] in flags or (kind == "codex" and arg.startswith(("-c", "-p", "-C")) and not arg.startswith("--")):
            raise SwitchrError(f"Switchr cannot verify the provider with option {arg.split('=', 1)[0]}")
    if kind == "claude":
        managed = Path("/etc/claude-code")
        paths = [config / "settings.json", config / "settings.local.json", config / "remote-settings.json",
                 managed / "managed-settings.json", *(managed / "managed-settings.d").glob("*.json")]
        for parent in (cwd, *cwd.parents):
            paths.extend(parent / ".claude" / name for name in ("settings.json", "settings.local.json"))
        for path in paths:
            data = _json_settings(path)
            env = data.get("env", {})
            if (data.get("apiKeyHelper") or data.get("forceLoginMethod") not in (None, "claudeai")
                    or not isinstance(env, dict) or any(provider_key(kind, k) for k in env)):
                raise SwitchrError(f"Conflicting Claude authentication settings in {path}")
    else:
        profile = _toml(config / "config.toml")
        endpoints, proxy = _codex_endpoints(profile, check_listener)
        if not _codex_config(profile, endpoints):
            raise SwitchrError(f"Conflicting Codex provider settings in {config / 'config.toml'}")
        for path in [Path("/etc/codex/config.toml"), Path("/etc/codex/managed_config.toml"),
                     Path("/etc/codex/requirements.toml"),
                     *(p / ".codex/config.toml" for p in (cwd, *cwd.parents))]:
            if not _codex_config(_toml(path), endpoints):
                raise SwitchrError(f"Conflicting Codex provider settings in {path}")
        dotenv = _read(config / ".env") or ""
        for line in dotenv.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            simple = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=\s*[-./\w:@,+ ]*", line)
            if (not simple or simple[1] == "HOME" or provider_key(kind, simple[1])
                    or simple[1].lower().endswith("_proxy")
                    or simple[1] in {"SSL_CERT_FILE", "SSL_CERT_DIR", "CODEX_CA_CERTIFICATE"}):
                raise SwitchrError("Cannot verify credentials and endpoints in the Codex profile .env")
        for private in ("auth.json", "accounts", ".current-account"):
            if (config / private).is_symlink():
                raise SwitchrError("Codex credential storage must belong to the selected profile")
        auth = _json_settings(config / "auth.json")
        other_modes = ("OPENAI_API_KEY", "personal_access_token", "bedrock_api_key", "bedrock_access_keys", "agent_identity")
        if auth.get("auth_mode") not in (None, "chatgpt") or any(auth.get(key) is not None for key in other_modes):
            raise SwitchrError("Switchr requires a ChatGPT login in this Codex profile")
        return endpoints, proxy
