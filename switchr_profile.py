"""Provider selection for Switchr-managed subscription profiles."""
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


# Gemini's dotenv loader tests key presence, not truthiness. Keeping an empty
# key here prevents a trusted repository (or a home .env) from supplying it.
GEMINI_ENV = dict.fromkeys((
    "GOOGLE_CLOUD_ACCESS_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL", "GOOGLE_GENAI_USE_VERTEXAI", "CLOUD_SHELL",
    "GEMINI_CLI_USE_COMPUTE_ADC", "GEMINI_API_KEY_AUTH_MECHANISM", "GOOGLE_GENAI_API_VERSION",
    "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_PROJECT_ID", "GOOGLE_CLOUD_QUOTA_PROJECT",
    "GEMINI_CLI_CUSTOM_HEADERS", "GOOGLE_API_USE_MTLS_ENDPOINT", "OAUTH_CALLBACK_PORT",
), "")
GEMINI_ENV.update(CODE_ASSIST_ENDPOINT="https://cloudcode-pa.googleapis.com", CODE_ASSIST_API_VERSION="v1internal",
                 GOOGLE_GENAI_USE_GCA="true", GEMINI_DEFAULT_AUTH_TYPE="oauth-personal",
                 GEMINI_CLI_AUTH_OVERRIDE="oauth-personal", OAUTH_CALLBACK_HOST="127.0.0.1")

# Preserve the operator's network configuration and prevent dotenv from setting
# it for the Gemini supervisor's child, OAuth requests, or subsequent tools.
TRANSPORT_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
                 "all_proxy", "no_proxy", "NODE_USE_ENV_PROXY", "NODE_EXTRA_CA_CERTS",
                 "SSL_CERT_FILE", "SSL_CERT_DIR", "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH",
                 "NODE_OPTIONS", "NODE_PATH", "LD_PRELOAD", "LD_LIBRARY_PATH", "OPENSSL_CONF")


def profile_env(kind, home):
    env = dict(os.environ)
    if kind == "gemini":
        env = {k: v for k, v in env.items() if not k.startswith("SWITCHR_GEMINI_")}
        env.update(GEMINI_ENV)
        if env.get("NODE_TLS_REJECT_UNAUTHORIZED") == "0":
            raise SwitchrError("Gemini sign-in requires TLS certificate verification")
        env["NODE_TLS_REJECT_UNAUTHORIZED"] = "1"
        for key in TRANSPORT_ENV:
            env.setdefault(key, "")
        env["GEMINI_CLI_HOME"] = str(home or Path.home())
        for key in ("GEMINI_CLI_SYSTEM_SETTINGS_PATH", "GEMINI_CLI_SYSTEM_DEFAULTS_PATH",
                    "GEMINI_FORCE_ENCRYPTED_FILE_STORAGE"):
            env.setdefault(key, "")
        if home:
            env["GEMINI_FORCE_FILE_STORAGE"] = "true"
        else:
            env["GEMINI_FORCE_FILE_STORAGE"] = env.get("GEMINI_FORCE_FILE_STORAGE", "")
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


def gemini_oauth(config):
    path = config / "oauth_creds.json"
    encrypted = config / "gemini-credentials.json"
    if path.is_symlink() or encrypted.is_symlink() or (config / "google_accounts.json").is_symlink():
        raise SwitchrError("Gemini sign-in data must belong to this profile")
    creds = _json_settings(path)
    if creds.get("type") not in (None, "authorized_user"):
        raise SwitchrError("Switchr requires personal Google OAuth credentials in this profile")
    if os.environ.get("GEMINI_FORCE_ENCRYPTED_FILE_STORAGE") == "true" and encrypted.is_file():
        return True
    return any(isinstance(creds.get(k), str) and creds[k] for k in ("refresh_token", "access_token"))


def validate_profile(kind, home, cwd, args=(), *, check_listener=False):
    """Fail before launching or quitting if a config can override the profile."""
    cwd = Path(cwd).resolve()
    config = Path(home) if home else Path.home() / ("." + kind)
    if kind == "gemini":
        config = Path(home) / ".gemini" if home else config
        system = Path(os.environ.get("GEMINI_CLI_SYSTEM_SETTINGS_PATH") or "/etc/gemini-cli/settings.json")
        defaults = Path(os.environ.get("GEMINI_CLI_SYSTEM_DEFAULTS_PATH") or system.with_name("system-defaults.json"))
        paths = [config / "settings.json", cwd / ".gemini/settings.json", system, defaults]
        for path in paths:
            data = _json_settings(path)
            try:
                auth = data.get("security", {}).get("auth", {})
                base = data.get("model", {}).get("baseUrl")
                if not isinstance(auth, dict):
                    raise ValueError
            except (AttributeError, ValueError):
                raise SwitchrError(f"Cannot verify provider settings in {path}") from None
            if (any(auth.get(k) not in (None, "oauth-personal") for k in ("selectedType", "enforcedType"))
                    or auth.get("useExternal") or base):
                raise SwitchrError(f"Switchr requires Google sign-in with the official endpoint; check {path}")
        return gemini_oauth(config)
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
