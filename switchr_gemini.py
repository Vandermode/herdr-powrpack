"""Gemini profile storage and explicit installation of the lifecycle extension."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from switchr_profile import SwitchrError, _json_settings


SOURCE = Path(__file__).resolve().parent / "gemini-extension"
FILES = ("gemini-extension.json", "hooks/hooks.json", "gemini_hook.py")
# Updated deliberately when reviewing a new hook package.
DIGEST = "45d774405e33b8176b5c1e36c8f3bb85e73a6fc3e0c4f9cca9e0add76309484a"
OWNER = ".switchr-package"


@contextlib.contextmanager
def storage_lock(data):
    directory(data)
    fd = os.open(data / ".gemini-layout.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def directory(path):
    if path.is_symlink():
        raise SwitchrError(f"Unexpected Gemini directory link at {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022:
        raise SwitchrError(f"Unsafe directory ownership or permissions at {path}")
    return path


def private_tmp(config, main):
    directory(config)
    path = config / "tmp"
    if path.is_symlink():
        if config == main or path.readlink() != main / "tmp":
            raise SwitchrError(f"Unknown Gemini runtime link at {path}")
        path.unlink()  # Legacy Switchr link only. Its target stays intact.
    return directory(path)


def initialize_settings(config, main):
    """Give a new extra profile a persistent Google login method across CLI restarts."""
    target = config / "settings.json"
    if os.path.lexists(target):
        return
    settings = {"security": {"auth": {"selectedType": "oauth-personal", "enforcedType": "oauth-personal"}}}
    # These built-in palettes use terminal colors without importing theme files or hooks.
    source = main / "settings.json"
    if not source.is_symlink() and source.is_file():
        try:
            ui = _json_settings(source).get("ui")
            if isinstance(ui, dict) and ui.get("theme") in ("ANSI", "ANSI Light"):
                settings["ui"] = {"theme": ui["theme"]}
        except SwitchrError:
            pass  # The main profile's optional palette need not exist for a fresh login.
    with tempfile.NamedTemporaryFile(mode="w", dir=config) as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
        f.flush()
        # Publish a complete file only if Gemini has not already created its own.
        with contextlib.suppress(FileExistsError):
            os.link(f.name, target)


def project_dir(config, project):
    """Use Gemini's existing registry or ownership markers, including slug collisions."""
    tmp = directory(config / "tmp")
    registry = config / "projects.json"
    name = None
    if registry.exists():
        try:
            name = json.loads(registry.read_text())["projects"].get(str(project))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise SwitchrError(f"Unreadable Gemini project registry in {config}") from None
    if not name:
        for base in (tmp, config / "history"):
            if not base.is_dir() or base.is_symlink():
                continue
            for folder in base.iterdir():
                marker = folder / ".project_root"
                if not folder.is_symlink() and marker.is_file() and not marker.is_symlink() and marker.read_text().strip() == str(project):
                    name = folder.name
                    break
            if name:
                break
    if not name:
        name = "switchr-" + hashlib.sha256(os.fsencode(project)).hexdigest()
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise SwitchrError("Invalid Gemini project directory name")
    history = config / "history" / name / ".project_root"
    if history.is_symlink() or (history.exists() and history.read_text().strip() != str(project)):
        raise SwitchrError("Conflicting Gemini project history ownership")
    folder = directory(tmp / name)
    marker = folder / ".project_root"
    if marker.is_symlink():
        raise SwitchrError("Unexpected project marker link")
    try:
        with marker.open("x") as f:
            f.write(str(project))
    except FileExistsError:
        if marker.read_text().strip() != str(project):
            raise SwitchrError("Gemini project ownership changed")
    return folder


def chats_for(config, main, project):
    project = Path(project).resolve(strict=True)
    private_tmp(main, main)
    shared = directory(project_dir(main, project) / "chats")
    if config != main:
        private_tmp(config, main)
        chats = project_dir(config, project) / "chats"
        try:
            chats.symlink_to(shared, target_is_directory=True)
        except FileExistsError:
            if not chats.is_symlink() or chats.readlink() != shared:
                raise SwitchrError(f"An existing private chats directory occupies {chats}; its contents were preserved")
    return shared


def resumable_message(msg):
    content = msg.get("content", "")
    parts = content if isinstance(content, list) else [content]
    text = "".join(part if isinstance(part, str) else part.get("text", "")
                   for part in parts if isinstance(part, (dict, str))).strip()
    if msg.get("type") == "user":
        return bool(text) and not text.startswith(("/", "?", "<session_context>", "<hook_context>"))
    return msg.get("type") == "gemini" and bool(text or msg.get("toolCalls") or msg.get("thoughts"))


def saved_record(records, project_hash, session):
    meta, messages = {}, {}
    for record in records:
        if "$rewindTo" in record:
            ids = list(messages)
            at = ids.index(record["$rewindTo"]) if record["$rewindTo"] in messages else 0
            for mid in ids[at:]:
                del messages[mid]
        elif "$patch" in record:
            patch = record["$patch"]
            for change in [patch, *patch.get("updates", [])]:
                mid = change.get("id")
                if mid in messages and "content" in change:
                    kind = messages[mid][0]
                    messages[mid] = (kind, resumable_message({"type": kind, "content": change["content"]}))
            for mid in patch.get("removeIds", []):
                messages.pop(mid, None)
            for mid in patch.get("orderIds", []):
                if mid in messages:
                    messages[mid] = messages.pop(mid)
        else:
            data = record.get("$set", record)
            if "$set" in record and "messages" in data:
                messages.clear()
            meta.update({k: data[k] for k in ("sessionId", "projectHash", "kind") if k in data})
            for msg in ([data] if "id" in data else data.get("messages", [])):
                if isinstance(msg.get("id"), str):
                    messages[msg["id"]] = (msg.get("type"), resumable_message(msg))
    return (meta.get("sessionId") == session and meta.get("projectHash") == project_hash
            and meta.get("kind") != "subagent" and any(ok for _, ok in messages.values()))


def saved(chats, project, session):
    project_hash = hashlib.sha256(os.fsencode(project)).hexdigest()
    for p in chats.glob(f"session-*-{session[:8]}.json*"):
        if p.is_symlink() or p.suffix not in (".json", ".jsonl") or not p.is_file():
            continue
        try:
            with p.open() as f:
                records = (json.loads(line) for line in f if line.strip()) if p.suffix == ".jsonl" else [json.load(f)]
                if saved_record(records, project_hash, session):
                    return True
        except (OSError, UnicodeError, ValueError, TypeError, AttributeError):
            continue
    return False


def digest(root):
    total = hashlib.sha256()
    for name in FILES:
        p = root / name
        if p.is_symlink() or p.parent.is_symlink() or not p.is_file():
            raise SwitchrError(f"Invalid hook package at {root}")
        total.update(name.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return total.hexdigest()


def inspect_snapshot(path):
    if not path.is_dir() or path.is_symlink():
        raise SwitchrError(f"Unknown extension at {path}")
    expected = {Path(x) for x in (*FILES, OWNER, "hooks")}
    if {p.relative_to(path) for p in path.rglob("*")} != expected:
        raise SwitchrError(f"Unrecognized files in extension {path}")
    for p in (path, *path.rglob("*")):
        info = p.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise SwitchrError(f"Unsafe hook ownership or permissions at {p}")
    fingerprint = digest(path)
    if (path / OWNER).read_text().strip() != fingerprint:
        raise SwitchrError(f"Modified extension at {path}")
    return fingerprint


def retire_legacy_hook(config):
    ext = config / "extensions" / "herdr-switchr"
    if ext.is_symlink() and ext.readlink() == SOURCE:
        directory(config)
        directory(ext.parent)
        ext.unlink()


def install_snapshot(config, enable, update=False):
    ext = directory(directory(config) / "extensions") / "herdr-switchr"
    # A previous reviewed digest can be added here during a package upgrade.
    managed_versions = {DIGEST}
    exists = os.path.lexists(ext)
    if ext.is_symlink():
        if ext.readlink() != SOURCE:
            raise SwitchrError(f"Existing third-party extension at {ext}")
        if not update:
            raise SwitchrError("Run switchr hooks enable to replace the legacy Gemini hook link")
    elif exists:
        fingerprint = inspect_snapshot(ext)
        if fingerprint not in managed_versions:
            raise SwitchrError(f"Unrecognized hook package at {ext}")
        if enable and fingerprint == DIGEST:
            return
        if not update:
            raise SwitchrError("Hook snapshot changed; run switchr hooks enable to update it")
    if not enable:
        if ext.is_symlink():
            ext.unlink()
        elif exists:
            shutil.rmtree(ext)
        return
    if digest(SOURCE) != DIGEST:
        raise SwitchrError("Hook source differs from the reviewed version")
    with tempfile.TemporaryDirectory(dir=config) as tmp:
        stage = directory(Path(tmp) / "package")
        for name in FILES:
            directory((stage / name).parent)
            dst = stage / name
            dst.write_bytes((SOURCE / name).read_bytes())
            dst.chmod(0o600)
        (stage / OWNER).write_text(DIGEST)
        (stage / OWNER).chmod(0o600)
        if inspect_snapshot(stage) != DIGEST:
            raise SwitchrError("Could not verify the staged hook package")
        previous = Path(tmp) / "previous"
        if exists:
            ext.rename(previous)
        try:
            stage.rename(ext)
        except OSError:
            if exists:
                previous.rename(ext)
            raise
