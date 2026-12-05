#!/usr/bin/env python3
"""Opt-in Linux agent session. Only the dedicated child's private I/O is shared."""

import argparse
import asyncio
import contextlib
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

from powr_session_providers import Agy, AgyACP, Claude, Codex, SessionError
from switchr_proxy import RelayProfile


OPS = {"info": {"op"}, "screen": {"op", "generation"}, "send": {"op", "generation", "text"},
       "interrupt": {"op", "generation"}, "approve": {"op", "generation", "approval_id", "decision"}}


def owned_directory(path):
    st = path.lstat()
    if not (path.is_absolute() and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077):
        raise SessionError("A private user-owned runtime directory is required.")


def core_identity(env):
    raw = env.get("HC_TERMINAL_SOCKET") or env.get("HC_SOCKET", "")
    terminal = env.get("HC_TERMINAL_ID", "")
    if not os.path.isabs(raw) or not re.fullmatch(r"t[0-9a-z]{1,24}", terminal):
        raise SessionError("Launch inside a local Herdr Core terminal.")
    path = Path(raw).resolve(strict=True)
    st = path.stat()
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
        raise SessionError("Core must use a user-owned local socket.")
    return terminal, path, (st.st_dev, st.st_ino)


@contextlib.contextmanager
def session_socket(env, terminal, *, desktop=False):
    runtime = Path(env.get("XDG_RUNTIME_DIR", ""))
    owned_directory(runtime)
    folder = runtime / "powr-sessions"
    folder.mkdir(mode=0o700, exist_ok=True)
    owned_directory(folder)
    if desktop:
        folder = folder / "desktop"
        folder.mkdir(mode=0o700, exist_ok=True)
        owned_directory(folder)
    path = folder / (terminal + ".sock")
    # Serialize stale-endpoint recovery and binding. Never replace a live endpoint.
    lock = os.open(folder / (terminal + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SessionError("A session already owns this terminal ID.") from None
        if os.path.lexists(path):
            st = path.lstat()
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
                raise SessionError("Unexpected object at the session socket path.")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    pass
                else:
                    raise SessionError("A live endpoint already owns this terminal ID.")
            if not os.path.samestat(st, path.lstat()):
                raise SessionError("The session socket changed during startup.")
            path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(path))
            st = path.lstat()
            try:
                path.chmod(0o600)
                listener.listen(8)
                listener.setblocking(False)
                yield listener
            finally:
                with contextlib.suppress(FileNotFoundError):
                    if os.path.samestat(st, path.lstat()):
                        path.unlink()
    finally:
        os.close(lock)


class Session:
    def __init__(self, app, account, env):
        self.terminal, self.core, self.core_id = core_identity(env)
        self.generation = secrets.token_hex(32)
        self.app = app
        self.account = account
        self.history = ""
        self.provider = None
        self.pidfd = None
        self.instance = secrets.token_hex(32)
        self.moving = False
        self.corefd = None
        self.core_peer = None
        self.core_peerfd = None
        self.open = True
        self.workspace = None
        self.workspace_version = None
        self.epoch = None
        self.retired_epochs = set()
        self.folder = Path(env.get("XDG_RUNTIME_DIR", "")) / "powr-sessions"

    @contextlib.asynccontextmanager
    async def read_lease(self, path, *, grant=False):
        owned_directory(path.parent)
        flags = os.O_RDWR | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(path, flags if grant else flags | os.O_CREAT, 0o600)
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1
                    or stat.S_IMODE(st.st_mode) != 0o600):
                raise SessionError("Invalid session lock.")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 1.5
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(min(0.02, remaining))
            current = os.fstat(fd)
            if (not os.path.samestat(current, os.lstat(path)) or current.st_nlink != 1
                    or current.st_uid != os.getuid() or stat.S_IMODE(current.st_mode) != 0o600):
                raise SessionError("Session lock changed.")
            if grant:
                # The gateway holds a POSIX byte-range write lock for its
                # lifetime. An orphan file after a process crash grants nothing.
                try:
                    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0, os.SEEK_SET)
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                else:
                    fcntl.lockf(fd, fcntl.LOCK_UN, 1, 0, os.SEEK_SET)
                    raise SessionError("The session grant owner exited.")
            yield
        finally:
            os.close(fd)

    def reset_binding(self):
        self.generation = secrets.token_hex(32)
        self.history = ""
        self.workspace = None
        if self.provider:
            self.provider.retire_offers()

    async def verify_workspace(self, expected, expected_version, epoch, op):
        if (not isinstance(expected, str) or not expected or expected == "core" or "/" in expected
                or not isinstance(epoch, str) or not re.fullmatch("[a-f0-9]{64}", epoch) or not self.active()):
            raise SessionError("Session workspace unavailable.")
        # Read the desktop's current tree through this Core's own Unix socket.
        # Labels and a requested workspace alone never establish membership.
        r, w = await asyncio.open_unix_connection(f"/proc/self/fd/{self.corefd}", limit=4 * 1024 * 1024)
        async def rpc(method, params):
            w.write((json.dumps({"jsonrpc": "2.0", "id": method, "method": method, "params": params}) + "\n").encode())
            await w.drain()
            result = json.loads(await r.readuntil(b"\n"))
            if result.get("jsonrpc") != "2.0" or result.get("id") != method or "error" in result:
                raise SessionError("Core document unavailable.")
            return result["result"]
        try:
            peer = w.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            pid, uid, _ = struct.unpack("3i", peer)
            if uid != os.getuid() or (self.core_peer is not None and pid != self.core_peer):
                raise SessionError("Core socket peer changed.")
            if self.core_peerfd is None:
                self.core_peerfd = os.pidfd_open(pid)
                self.core_peer = pid
            hello = await rpc("hello", {"generation": 1})
            if hello.get("generation") != 1 or "doc_flock_v1" not in hello.get("features", []):
                raise SessionError("Unsupported Core protocol.")
            result = await rpc("doc.get", {"name": "herdr-app"})
            version, doc = result["version"], result["value"]
            if type(version) is not int or not 0 <= version < 2**64:
                raise SessionError("Invalid workspace version.")
            if self.workspace_version is not None and version != self.workspace_version:
                self.reset_binding()
            self.workspace_version = version
            if type(expected_version) is not int or expected_version != version:
                raise SessionError("The workspace layout changed.")
        finally:
            w.close()
        found = []
        ids = set()
        for space in doc["spaces"]:
            key = space["id"]
            if not isinstance(key, str) or not key or key == "core" or "/" in key or key in ids:
                raise SessionError("Ambiguous workspace document.")
            ids.add(key)
            for tab in space.get("tabs", []):
                nodes = [tab["root"]]
                while nodes:
                    node = nodes.pop()
                    if (node.get("content") or {}).get("terminal") == self.terminal:
                        found.append(key)
                    nodes.extend(node.get("children") or [])
        if found != [expected] or not self.active() or epoch in self.retired_epochs:
            raise SessionError("The terminal does not belong to this workspace.")
        if self.workspace != expected or self.epoch != epoch:
            if op != "info":
                raise SessionError("This share has no active binding.")
            if self.epoch is not None and self.epoch != epoch:
                self.retired_epochs.add(self.epoch)
            self.reset_binding()
            self.workspace, self.epoch = expected, epoch

    def active(self):
        if not self.open or self.pidfd is None or select.select([self.pidfd], [], [], 0)[0]:
            return False
        if self.core_peerfd is not None and select.select([self.core_peerfd], [], [], 0)[0]:
            self.open = False
            return False
        try:
            st = self.core.stat()
            if self.core_id != (st.st_dev, st.st_ino) or os.tcgetpgrp(0) != os.getpgrp():
                self.open = False
        except OSError:
            self.open = False
        return self.open

    def record(self, text):
        if self.workspace is not None and (not self.provider or self.provider.share_turn):
            self.history = (self.history + text)[-24576:]

    def display(self, text):
        self.record(text)
        print(text, end="", flush=True)

    def identity(self):
        return {"generation": self.generation, "app": self.app, "account": self.account,
                "terminal": self.terminal, "core": str(self.core), "workspace": self.workspace,
                "shareEpoch": self.epoch, "workspaceVersion": self.workspace_version,
                "coreDev": self.core_id[0], "coreIno": self.core_id[1]}

    def dispatch(self, req, *, local=False):
        try:
            if not self.active():
                raise SessionError("The agent instance ended or lost its terminal.")
            if not isinstance(req, dict) or not isinstance(req.get("op"), str):
                raise SessionError("Invalid session operation.")
            op = req["op"]
            if op not in OPS or req.keys() != OPS[op]:
                raise SessionError("Invalid session operation.")
            if self.moving and op not in ("info", "screen"):
                raise SessionError("The desktop is changing this account.")
            if op != "info" and req.get("generation") != self.generation:
                raise SessionError("The agent instance changed.")
            p = self.provider
            if op not in ("info", "screen") and p is None:
                raise SessionError("This agent provides read-only output.")
            if op == "send":
                p.send(req["text"])
            elif op == "interrupt":
                if not local and not p.share_turn:
                    raise SessionError("This turn started before the current share.")
                p.interrupt()
            elif op == "approve":
                if not local and not p.supports_approval:
                    raise SessionError("Handle this approval on the desktop.")
                p.decide(req["approval_id"], req["decision"], local=local)
            approval = p.approval() if p else None
            desktop_required = bool(p and p.pending and not approval)
            state = "approval" if approval else "blocked" if desktop_required else p.status if p else "running"
            reply = {"ok": True, **self.identity(), "status": state, "desktopRequired": desktop_required,
                     "capabilities": {"screen": True, "send": bool(p and p.status == "idle" and not p.pending and not self.moving),
                                      "interrupt": bool(p and p.supports_interrupt and p.share_turn and p.status == "working"
                                                        and not self.moving and (not isinstance(p, Codex) or p.turn)),
                                      "approve": bool(p and p.supports_approval)}, "approval": approval}
            if op == "screen":
                reply["text"] = self.history
            return reply
        except (SessionError, BrokenPipeError, ConnectionResetError) as exc:
            return {"ok": False, **self.identity(), "error": str(exc)}

    async def client(self, reader, writer):
        try:
            peer = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", peer)[1] != os.getuid():
                return
            line = await asyncio.wait_for(reader.readuntil(b"\n"), 2)
            req = json.loads(line)
            try:
                if not isinstance(req, dict):
                    raise SessionError("Invalid request.")
                dev, ino = req.pop("coreDev", None), req.pop("coreIno", None)
                if (req.pop("core", None) != str(self.core) or type(dev) is not int or type(ino) is not int
                        or (dev, ino) != self.core_id):
                    raise SessionError("Core identity changed.")
                async with contextlib.AsyncExitStack() as leases:
                    await leases.enter_async_context(self.read_lease(Path(str(self.core) + ".doc-herdr-app.lock")))
                    expected, version = req.pop("workspace", None), req.pop("workspaceVersion", None)
                    epoch = req.pop("shareEpoch", None)
                    op = req.get("op")
                    needs_grant = op in ("approve", "send", "interrupt")
                    token = req.pop("grant", None) if needs_grant else None
                    if not isinstance(op, str) or op not in OPS or req.keys() != OPS[op]:
                        raise SessionError("Invalid session operation.")
                    await asyncio.wait_for(self.verify_workspace(expected, version, epoch, op), 1.5)
                    if needs_grant:
                        if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token):
                            raise SessionError("Missing grant.")
                        await leases.enter_async_context(self.read_lease(self.folder / ".powr-grants" / token, grant=True))
                    reply = self.dispatch(req)
                    reply["workspaceVersion"] = version
                    writer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                    await asyncio.wait_for(writer.drain(), 2)
                    return
            except (ValueError, TypeError, KeyError, AttributeError, OSError, asyncio.TimeoutError,
                    asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                reply = {"ok": False, **self.identity(), "error": "Session workspace unavailable."}
            writer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
            await asyncio.wait_for(writer.drain(), 2)
        except (ValueError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()


async def desktop_input(host):
    reader = asyncio.StreamReader(limit=32768)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(os.dup(0), "rb", buffering=0))
    try:
        while line := await reader.readline():
            session = host.current
            text = line.decode("utf8").rstrip("\r\n")
            if text == ":quit":
                return
            req = {"op": "send", "text": text}
            if text == ":interrupt":
                req = {"op": "interrupt"}
            elif text.startswith((":allow ", ":deny ")):
                decision, _, token = text.partition(" ")
                req = {"op": "approve", "approval_id": token, "decision": decision[1:]}
            reply = session.dispatch({**req, "generation": session.generation}, local=True)
            if not reply["ok"]:
                print(reply["error"], flush=True)
    finally:
        transport.close()


async def race(*coroutines):
    tasks = [asyncio.create_task(c) for c in coroutines]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@contextlib.asynccontextmanager
async def native_agent(session, argv, env, resume, agy_mode=None):
    try:
        async with native_transport(session, argv, env, resume, agy_mode) as channel:
            yield channel
    finally:
        await close_profile(env)


async def close_profile(env):
    if isinstance(env, RelayProfile):
        await asyncio.to_thread(env.close)


@contextlib.asynccontextmanager
async def native_transport(session, argv, env, resume, agy_mode=None):
    proc = None
    def write(msg):
        if proc.stdin.is_closing() or proc.returncode is not None:
            raise SessionError("Agent transport closed.")
        # A transport buffer could finish writing after a layout writer acquires
        # its exclusive lock. Finish the whole native frame on the private pipe
        # before returning. A partial frame is never completed by a later call.
        line = memoryview((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        fd = proc.stdin.get_extra_info("pipe").fileno()
        deadline = time.monotonic() + 0.4
        try:
            while line:
                try:
                    line = line[os.write(fd, line):]
                except BlockingIOError:
                    if not select.select([], [fd], [], max(0, deadline - time.monotonic()))[1]:
                        raise TimeoutError("Agent input pipe is busy.")
        except OSError:
            session.open = False
            proc.stdin.close()
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            raise SessionError("Agent transport closed before confirming dispatch.") from None
    providers = {"agy": AgyACP if agy_mode == "acp" else Agy, "codex": Codex, "claude": Claude}
    p = session.provider = providers[session.app](write, session.display)
    p.resume_id = resume
    p.has_turn = bool(resume)
    if session.app == "codex":
        argv = [*argv, "app-server", "--listen", "stdio://"]
    elif session.app == "claude":
        if resume:
            p.session_id = resume
        argv = [*argv, "-p", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json",
                "--permission-prompt-tool", "stdio", "--disable-slash-commands",
                "--resume" if resume else "--session-id", p.session_id]
    elif agy_mode == "acp":
        # Switchr pins its consumer model. ACP selects it on the created
        # session; the acp subcommand itself does not accept --model.
        if len(argv) == 3 and argv[1] == "--model":
            p.requested_model = argv[2]
            argv = argv[:1]
        argv = [argv[0], "acp", *argv[1:]]
    else:
        argv = [*argv, "--input-format", "stream-json", "--output-format", "stream-json", "--disable-slash-commands"]
    child_env = {**env, "POWR_SHAREABLE_CHILD": session.instance}
    proc = await asyncio.create_subprocess_exec(*argv, env=child_env, stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE, start_new_session=True, limit=2**22)
    async def read():
        while line := await proc.stdout.readline():
            p.event(json.loads(line))
            if p.status == "idle":
                ready.set()
    ready = asyncio.Event()
    reader = None
    try:
        session.pidfd = os.pidfd_open(proc.pid)
        p.start()
        reader = asyncio.create_task(read())
        yield reader, ready
    finally:
        session.open = False
        if reader:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        proc.stdin.close()
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if session.pidfd is not None:
            os.close(session.pidfd)
        if session.core_peerfd is not None:
            os.close(session.core_peerfd)
            session.core_peerfd = None


def agy_transport(binary, env):
    try:
        help_text = subprocess.run([binary, "--help"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, env=env, timeout=5, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    if re.search(rb"(?im)^\s*acp\s+[^\n]*Agent Client Protocol", help_text):
        return "acp"
    if re.search(rb"(?m)^\s*--input-format\b[^\n]*\bstream-json\b", help_text):
        return "stream"
    return None


class NativeHost:
    def __init__(self, session, owner_env, child_env, prepare_move, agy_mode):
        self.current = session
        self.owner_env = owner_env
        self.child_env = child_env
        self.prepare_move = prepare_move
        self.agy_mode = agy_mode
        self.stopped = asyncio.Event()
        self.manager = None
        self.moves = set()
        self.retiring = set()

    def retire(self, manager, startup=None):
        async def close():
            if startup is not None:
                try:
                    await startup
                except (Exception, asyncio.CancelledError):
                    return
            await manager.__aexit__(None, None, None)
        task = asyncio.create_task(close())
        self.retiring.add(task)
        task.add_done_callback(self.retiring.discard)
        return task

    def watch(self, session, reader):
        def ended(task):
            if self.current is session:
                self.stopped.set()
        reader.add_done_callback(ended)

    def mobile(self, reader, writer):
        # The connection captures the actual instance at accept time.
        return self.current.client(reader, writer)

    async def switch(self, source, name):
        p = source.provider
        if not self.prepare_move or source.app == "agy":
            raise SessionError("Antigravity stores conversations per account. Open a new tab on the target account.")
        if source.moving or p.status != "idle" or p.pending or not source.active():
            raise SessionError("Finish the current turn and any pending approval before moving.")
        if not isinstance(name, str) or not re.fullmatch("[a-z0-9][a-z0-9-]{0,23}", name) or name == source.account:
            raise SessionError("Select a different Switchr account.")
        source.moving = True
        env = None
        try:
            saved = (p.thread if source.app == "codex" else p.session_id) if p.has_turn else None
            preparation = asyncio.create_task(asyncio.to_thread(self.prepare_move, source.app, source.account, name,
                                                                saved, self.child_env))
            try:
                argv, env = await asyncio.shield(preparation)
            except asyncio.CancelledError:
                # A relay may already have started in the worker thread.
                _, env = await preparation
                raise
            target = Session(source.app, name, self.owner_env)
            if target.core_id != source.core_id or target.core != source.core or not source.active():
                raise SessionError("Core or terminal changed while validating the target account.")
            target.corefd = source.corefd
            manager = native_agent(target, argv, env, saved)
            startup = asyncio.create_task(manager.__aenter__())
            target_env, env = env, None  # The manager now owns the profile.
            waiter = None
            try:
                reader, ready = await asyncio.shield(startup)
                waiter = asyncio.create_task(ready.wait())
                await asyncio.wait((waiter, reader), timeout=12, return_when=asyncio.FIRST_COMPLETED)
                if (not ready.is_set() or reader.done() or not target.active() or self.current is not source
                        or not source.active() or p.status != "idle" or p.pending):
                    raise SessionError("Could not confirm the target session. The source account remains active.")
                # This switch has no await. No old connection can dispatch to
                # the new provider, including a send queued on a grant lock.
                old_manager = self.manager
                source.open = False
                self.current, self.manager, self.child_env = target, manager, target_env
                self.watch(target, reader)
                retiring = self.retire(old_manager)
                manager = None
            finally:
                if manager is not None:
                    await asyncio.shield(self.retire(manager, startup))
                if waiter:
                    waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)
            await asyncio.shield(retiring)
            print(f"Switched to {name}. Reopen this session on the phone.", flush=True)
        finally:
            await close_profile(env)
            source.moving = False

    async def desktop(self, reader, writer):
        task = asyncio.current_task()
        self.moves.add(task)
        try:
            creds = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", creds)[1] != os.getuid():
                return
            source = self.current
            req = json.loads(await asyncio.wait_for(reader.readuntil(b"\n"), 2))
            base = {"op", "core", "coreDev", "coreIno", "terminal", "pid"}
            op = req.get("op")
            if (op not in ("describe", "move") or req.keys() != (base if op == "describe" else base | {"instance", "target"})
                    or req["core"] != str(source.core) or req["terminal"] != source.terminal
                    or (req["coreDev"], req["coreIno"]) != source.core_id or req["pid"] != os.getpid()
                    or not source.active()):
                raise SessionError("The selected desktop session changed.")
            if op == "move":
                if req["instance"] != source.instance:
                    raise SessionError("The selected agent was replaced.")
                await self.switch(source, req["target"])
            current = self.current
            out = {"ok": True, "instance": current.instance, "app": current.app, "account": current.account,
                   "status": "blocked" if current.provider.pending else current.provider.status}
        except asyncio.CancelledError:
            writer.close()
            self.moves.discard(task)
            raise
        except (Exception, SystemExit) as exc:
            out = {"ok": False, "error": str(exc)}
        try:
            writer.write((json.dumps(out) + "\n").encode())
            await asyncio.wait_for(writer.drain(), 2)
        finally:
            writer.close()
            self.moves.discard(task)

    async def serve(self, argv, listener, admin):
        self.manager = native_agent(self.current, argv, self.child_env, None, self.agy_mode)
        startup = asyncio.create_task(self.manager.__aenter__())
        try:
            reader, _ = await asyncio.shield(startup)
            startup = None
            self.watch(self.current, reader)
            p = self.current.provider
            who = self.current.app + (f" · {self.current.account}" if self.current.account else "")
            controls = ":interrupt or :quit" if p.supports_interrupt else ":quit"
            print(f"{who}   Type a message or {controls}.", flush=True)
            async with (await asyncio.start_unix_server(self.mobile, sock=listener, limit=65536),
                        await asyncio.start_unix_server(self.desktop, sock=admin, limit=4096)):
                await race(self.stopped.wait(), desktop_input(self))
        finally:
            await self.shutdown(startup)

    async def shutdown(self, startup=None):
        for task in list(self.moves):
            task.cancel()
        await asyncio.gather(*self.moves, return_exceptions=True)
        self.retire(self.manager, startup)
        await asyncio.gather(*self.retiring)


async def run_session(host, argv, listener, admin):
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    def stop():
        if not task.cancelling():
            task.cancel()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, stop)
    try:
        await host.serve(argv, listener, admin)
    except asyncio.CancelledError:
        pass
    finally:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            loop.remove_signal_handler(sig)


def launch(app, account, argv, env, *, core_env=None, prepare_move=None):
    if app not in ("codex", "claude", "agy") or not os.isatty(0) or not os.isatty(1):
        raise SessionError("A supported agent and an interactive Linux terminal are required.")
    agy_mode = agy_transport(argv[0], env) if app == "agy" else None
    if app == "agy" and not agy_mode:
        print("This Antigravity version supports desktop use only. Starting its native terminal.", flush=True)
        return os.execvpe(argv[0], argv, env)
    owner_env = env if core_env is None else core_env
    session = Session(app, account, owner_env)
    # Keep the filesystem inode allocated across Core restarts, including when
    # no socket client was connected when the old pathname was unlinked.
    corefd = os.open(session.core, os.O_PATH | os.O_NOFOLLOW)
    try:
        st = os.fstat(corefd)
        if (st.st_dev, st.st_ino) != session.core_id:
            raise SessionError("Core changed during startup.")
        session.corefd = corefd
        with (session_socket(owner_env, session.terminal) as listener,
              session_socket(owner_env, session.terminal, desktop=True) as admin):
            host = NativeHost(session, owner_env, env, prepare_move, agy_mode)
            asyncio.run(run_session(host, argv, listener, admin))
    finally:
        os.close(corefd)
        if session.core_peerfd is not None:
            os.close(session.core_peerfd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=["agy"])
    args = parser.parse_args()
    from switchr import main
    sys.exit(main(["shareable", args.app]))
